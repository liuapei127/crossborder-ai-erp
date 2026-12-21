"""Agent 10 logical views. Authorization is part of the FROM source, before aggregation."""
from dataclasses import dataclass
from datetime import timedelta
import re

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.ai.copilot.metrics import requested_stores, PERIOD
from app.ai.copilot.planning import sku_codes, warehouse_ids
from app.ai.copilot.phrasing import aggregate_object, product_subject
from app.core.security import UserContext
from app.domains.finance_rma.profit import LABELS, EXCLUDED, FORMULA
from app.domains.inventory.operations import FBA_SETTLEMENT_STORES
from app.domains.sales_ads.service import SOLD
from app.models.entities import (
    AdDailyFact as Ad, FinancialTransaction as Tx, InventoryBalance as Stock,
    Listing, SalesOrder as Order, SalesOrderItem as Line, SKU, Store, Warehouse,
)


@dataclass(frozen=True)
class View:
    name: str
    module: str
    title: str
    measures: dict[str, str]
    dimensions: tuple[str, ...]
    required: tuple[str, ...]
    note: str


COMMON = ("store", "site", "sku", "day", "currency")
DIMENSIONS = dict(store="店铺", site="站点", sku="SKU", day="日期", currency="币种",
                  warehouse="仓库", attribution_window="归因窗口", channel="履约方式")
SALES = View("sales", "sales", "销售订单", dict(revenue="订单销售额", quantity="销量", shipped="已发货件数"),
             (*COMMON, "channel"), ("currency",), "按有效订单的下单日期统计，销售额为订购数量乘以成交单价。")
INVENTORY = View("inventory", "inventory", "库存快照",
                 dict(available="可用库存", on_hand="在库数量", inbound="在途数量", reserved="预留数量",
                      damaged="次品数量", inspection_hold="待检数量"),
                 ("warehouse", "sku"), (), "按当前仓库余额统计，可用库存已扣除预留、待检和次品。")
ADS = View("ads", "ads", "广告日报", dict(spend="广告花费", attributed_sales="广告归因销售额",
            clicks="点击次数", orders="广告订单数"), (*COMMON, "attribution_window"),
           ("store", "currency", "attribution_window"), "按店铺、原币和归因窗口分别汇总。仅含广告日报，不含演示周报的分摊数据。")
FINANCE = View("finance", "finance", "财务流水", {**LABELS, "profit": "贡献利润"}, COMMON,
               ("currency",), FORMULA + "。仅按已入账流水估算，未计入" + "、".join(EXCLUDED) + "。")


def domain(question: str, user: UserContext) -> View:
    if not question or len(question) > 360:
        raise ValueError("请输入 1 至 360 字的统计问题。")
    if re.search(r"删除|修改|更新|写入|清空|建表|密码|密钥|手机号|邮箱|\b(select|insert|update|delete|drop|alter|union|grant|truncate)\b|;|--|/\*", question, re.I):
        raise ValueError("仅接受自然语言的只读统计问题，不接收 SQL、写入指令或个人信息。")
    if re.search(r"成本|利润|采购价|平台费|毛利|进价|退款|账本|财务|入账|profit|cogs|cost", question, re.I):
        view = FINANCE
    elif re.search(r"广告|点击|归因|投放|spend|clicks|acos|roas", question, re.I):
        view = ADS
    elif re.search(r"库存|仓库|可用|可售|在库|在途|待检|次品|预留|inventory|stock", question, re.I):
        view = INVENTORY
    elif re.search(r"销售|销量|订单|成交|发货|sales|revenue", question, re.I):
        view = SALES
    else:
        raise ValueError("请指定销售额、销量、广告花费、库存或贡献利润等统计指标。")
    user.require_module_access(view.module)
    if view == FINANCE and not user.can_view_cost:
        raise PermissionError("当前岗位无权查询成本和利润。")
    if not user.can_view_money and (view != INVENTORY or re.search(r"金额|单价|售价|销售额|费用|价格|货值", question)):
        raise PermissionError("当前岗位无金额查看权。")
    if (re.search(r"汇率|换算|折算|跨币.*(合计|相加)|净利润|毛利|客单价|利润率|acos|roas|tacos|覆盖天数", question, re.I)
            or (view != ADS and re.search("订单数|订单量", question))):
        raise ValueError("该口径暂不支持 SQL 问数，请使用普通 Copilot 查询。")
    return view


def _scope(values, selected, check):
    for value in values:
        check(value)
    if selected:
        check(selected)
        if values and values != {selected}:
            raise ValueError("问题中的筛选条件与当前选择不一致。")
        return {selected}
    return values


def _inventory(user, stores, warehouses, question):
    available = Stock.on_hand - Stock.reserved - Stock.damaged - Stock.inspection_hold
    stmt = select(Warehouse.name.label("warehouse"), SKU.sku_code.label("sku"), Warehouse.code.label("warehouse_code"),
                  case((available > 0, available), else_=0).label("available"),
                  Stock.on_hand, Stock.inbound, Stock.reserved, Stock.damaged, Stock.inspection_hold,
                  Stock.updated_at.label("updated")).select_from(Stock).join(
        SKU, SKU.id == Stock.sku_id).join(Warehouse, Warehouse.id == Stock.warehouse_id)
    if user.role != "admin" and "*" not in user.allowed_warehouse_ids:
        if not user.allowed_warehouse_ids:
            raise PermissionError("当前账号没有授权仓库。")
        stmt = stmt.where(Stock.warehouse_id.in_(user.allowed_warehouse_ids))
    if warehouses:
        stmt = stmt.where(Stock.warehouse_id.in_(warehouses))
    if re.search("FBA|海外仓", question, re.I):
        stmt = stmt.where(Warehouse.warehouse_type.like("fba%"))
    # Restricted stores may only see their listed SKUs and corresponding FBA pools.
    visible = stores or (set() if user.role == "admin" or "*" in user.allowed_store_ids
                         else set(user.allowed_store_ids))
    if visible:
        listed = select(Listing.id).where(Listing.sku_id == Stock.sku_id, Listing.store_id.in_(visible))
        pools = [wh for wh, sid in FBA_SETTLEMENT_STORES.items() if sid in visible]
        stmt = stmt.where(listed.exists(), or_(Stock.warehouse_id.in_(pools),
                          Warehouse.warehouse_type == "local_cn" if not stores else False))
    return stmt


def _facts(view):
    if view == SALES:
        source, day = Order, Order.order_date
        cols = [Order.order_no, Line.id.label("line_id"), Order.fulfillment_channel.label("channel"), Line.ordered_qty.label("quantity"),
                Line.shipped_qty.label("shipped"), (Line.ordered_qty * Line.unit_price).label("revenue")]
        stmt = select(*cols).select_from(Order).join(Line, Line.order_id == Order.id).join(
            SKU, SKU.id == Line.sku_id).where(Order.status.in_(SOLD))
    elif view == ADS:
        source, day = Ad, Ad.fact_date
        stmt = select(Ad.id.label("line_id"), Ad.campaign_id, Ad.attribution_window, Ad.clicks, Ad.orders, Ad.spend,
                      Ad.attributed_sales).select_from(Ad).join(SKU, SKU.id == Ad.sku_id)
    else:
        source, day = Tx, Tx.txn_date
        cols = [case((Tx.txn_type == k, Tx.amount), else_=0).label(k) for k in LABELS]
        profit = case((Tx.txn_type == "revenue", Tx.amount), else_=-Tx.amount)
        stmt = select(Tx.id.label("line_id"), Tx.txn_type, Tx.amount, *cols, profit.label("profit")).select_from(Tx).join(
            SKU, SKU.id == Tx.sku_id).where(Tx.txn_type.in_(LABELS.keys()))
    stmt = stmt.join(Store, Store.id == source.store_id).add_columns(
        Store.store_code.label("store"), Store.marketplace.label("site"), SKU.sku_code.label("sku"),
        source.store_id, source.currency, day.label("day"))
    return stmt, source, day


def scoped_source(db: Session, user: UserContext, view: View, question: str, params: dict):
    stores = _scope(requested_stores(question, None), params.get("store_id"), user.require_store_access)
    warehouses = _scope(warehouse_ids(question), params.get("warehouse_id"), user.require_warehouse_access)
    if user.role != "admin" and not user.allowed_store_ids:
        raise PermissionError("当前账号没有授权店铺。")
    codes = sku_codes(question)
    named_sku = None
    if not codes:
        # The logical SQL never supplies filters. Resolve names in the authorized
        # source, after domain/store/warehouse checks, also on period changes.
        from .demo import product
        subject = aggregate_object(question)
        name = product_subject(subject)
        if name and re.search(r'库存|销量|销售额|广告|利润|在途', subject) and not re.fullmatch(
                r'订单|每家店|哪家店|每仓|可用|可售|当前|最近|各仓|全店|全站|按天|按日|'
                r'(?:待检|预留|次品|在库)(?:数量)?|已发货(?:件数)?|点击数|广告订单数', name):
            if matched := product(db, user, subject, stores):
                codes = {matched}
                named_sku = matched
    if params.get("sku_code"):
        code = params["sku_code"].upper()
        if codes and codes != {code}:
            raise ValueError("请确认要查询的 SKU。")
        codes = {code}
    if codes and user.role != "admin" and "*" not in user.allowed_store_ids:
        visible = set(db.scalars(select(SKU.sku_code).join(Listing, Listing.sku_id == SKU.id).where(
            Listing.store_id.in_(user.allowed_store_ids), SKU.sku_code.in_(codes))))
        if codes - visible:
            raise PermissionError("SKU 不在当前店铺授权范围。")
    if re.search(r"日本|德国|法国|加拿大|澳洲|[日德法加澳]站|MSKU|FNSKU|ASIN", question, re.I):
        raise ValueError("请使用已支持的站点及内部 SKU。")
    periods = {int(n) for n in PERIOD.findall(question)}
    if params.get("sales_window_days") is not None:
        periods.add(params["sales_window_days"])
    if len(periods) > 1 or any(not 1 <= n <= 90 for n in periods):
        raise ValueError("请指定一个 1 至 90 天的周期。")
    if re.search(r"昨日|昨天|今天|今日|[上下本这](?:个)?[月周季年]|\d{4}[-年/]|\d+月", question):
        raise ValueError("请使用近 N 天，截止日为授权数据的最新报表日。")
    if view == INVENTORY:
        if periods:
            raise ValueError("库存为当前快照，不支持历史区间。")
        stmt = _inventory(user, stores, warehouses, question)
    else:
        if warehouses:
            raise ValueError("当前报表没有仓库维度，请改按店铺查询。")
        stmt, source, day = _facts(view)
        if user.role != "admin" and "*" not in user.allowed_store_ids:
            stmt = stmt.where(source.store_id.in_(user.allowed_store_ids))
        if stores:
            stmt = stmt.where(source.store_id.in_(stores))
        currencies = {c for c, pattern in (("USD", "USD|美元|美金"), ("GBP", "GBP|英镑"))
                      if re.search(pattern, question, re.I)}
        if currencies:
            stmt = stmt.where(source.currency.in_(currencies))
    if codes:
        stmt = stmt.where(SKU.sku_code.in_(codes))
    base = stmt.subquery()
    clock = base.c.updated if view == INVENTORY else base.c.day
    end = db.scalar(select(func.max(clock)).prefix_with("/*+ MAX_EXECUTION_TIME(2500) */", dialect="mysql"))
    if end is None:
        return None, "无匹配记录", named_sku
    if view == INVENTORY:
        period = f"库存更新至 {end:%Y-%m-%d %H:%M}"
    else:
        start = end - timedelta(days=next(iter(periods), 7) - 1)
        stmt = stmt.where(day.between(start, end))
        period = f"{start} 至 {end}"
    return stmt.subquery(view.name), period, named_sku
