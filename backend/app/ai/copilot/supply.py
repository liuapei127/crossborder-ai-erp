"""Catalog, order and fulfillment projections. No customer text or supplier contacts."""

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import timedelta

from sqlalchemy import func, select

from app.domains.catalog import media
from app.domains.catalog import router as catalog
from app.domains.catalog.service import CatalogScope, archive_precheck
from app.domains.inventory import operations as inv
from app.domains.sales_ads.service import SOLD
from app.models import entities as m

from .operations import Query, reader


_PRODUCT_LIST = (
    r"^(?!.*(?:库存|断货|滞销|补货|销量|销售|广告|利润|毛利|成本|报价|单价|退款|退货|差评|"
    r"采购|物流|货件|延误|待检|盘点|库龄|仓|FBA|流程|制度|手册|SOP|审批|怎么|如何|你能|你会|你可以|你擅长))"
    r"(?:.*(?:商品|产品|SKU)(?:清单|列表|目录|总表|主档)"
    r"|.*(?:有|在卖|在售)(?:哪些|什么|哪几[款个种]|几[款个种]|多少[款个种]?)(?:在售|的)?(?:商品|产品|SKU)(?:吗|呢|呀|啊)?[？?。！!]?$"
    r"|.*(?:把|将)(?:我们|公司|目前|当前|授权范围内?|全店|全站|[美英]国?站|全部|所有|各个?|在售|的|\s)*(?:商品|产品|SKU)"
    r"(?:都|全部|全|一一)?(?:列出来|列出|列举出来|列举|罗列出来|罗列|展示出来|展示)(?:吧|吗|呢)?[？?。！!]?$"
    r"|.*(?:列出|列举|罗列|展示|看看|看下|查[看下询]?|显示)(?:一下)?(?:我们|公司|目前|当前|授权范围内?|全店|全站|[美英]国?站|全部|所有|各个?|在售|的|\s)*"
    r"(?:商品|产品|SKU)(?:吗|呢|呀|啊)?[？?。！!]?$"
    r"|(?:我们|公司|目前|当前|全店|全站|[美英]国?站)?(?:全部|所有)(?:在售)?(?:的)?(?:商品|产品|SKU)(?:有哪些|是哪些|是什么)?(?:吗|呢)?[？?。！!]?$)"
)


@reader(
    "product",
    "商品清单与档案刊登",
    r"条[形码]|条码|材质|品牌|分类|归档|主图|素材授权|竞品|(?:A\d{3}|SKU-).*(?:ASIN|MSKU|FNSKU|刊登|Listing)|"
    + _PRODUCT_LIST,
    "catalog",
    scopes="sp",
)
def product(c: Query):
    scope = CatalogScope(c.db, c.user)
    if not c.product:
        if re.search(r"归档|竞品|主图|素材|条[形码]|条码|材质|ASIN|MSKU|FNSKU|刊登|Listing", c.q, re.I):
            c.require_product()
        items = scope.sku_items(include_listings=True)
        if c.store:
            items = [i for i in items if any(l["store_id"] == c.store for l in i["listings"])]
        categories = {i["category"] for i in items if i.get("category") and i["category"] in c.q}
        if categories:
            items = [i for i in items if i.get("category") in categories]
        if "在售" in c.q:
            items = [i for i in items if i["status"] == "active"]
        store_label = scope.stores[c.store].store_code if c.store and c.store in scope.stores else c.store
        scope_desc = f"{store_label} " if store_label else "当前授权范围内"
        if categories:
            scope_desc += "、".join(sorted(categories)) + "品类"
        c.fact("skus", "可见商品", f"{scope_desc}共有 {len(items)} 款商品（SKU）。")
        statuses = {"active": "在售", "pending_cost": "待核价", "archived": "已归档", "draft": "草稿"}
        for item in c.preview(items):
            stores = "、".join(
                dict.fromkeys(
                    l["store_code"] for l in item["listings"] if not c.store or l["store_id"] == c.store
                )
            ) or "未刊登"
            c.record(
                "skus",
                "catalog",
                "master",
                item["sku_code"],
                f"{item['sku_code']} · {item['title']}",
                f"品牌 {item['brand'] or '未登记'} · 分类 {item['category'] or '未分类'} · "
                f"状态 {statuses.get(item['status'], item['status'])} · 站点 {stores}",
                store=c.store,
            )
        return
    sku = c.require_product()
    pairs = scope.listing_items([sku.id], c.store)
    if "归档" in c.q:
        report = archive_precheck(c.db, c.user, sku)
        reasons = [r.get("summary", "另有受限业务占用") for r in report["blockers"]]
        c.record(
            "archive_precheck", "catalog", "archive", c.sku, c.sku,
            "可以申请归档。" if report["can_archive"] else "暂不能归档。" + "；".join(reasons[:8]),
        )
    elif "竞品" in c.q:
        if not c.user.can_view_money:
            raise PermissionError("无权查看竞品价格。")
        for sid in {r["store_id"] for r in pairs}:
            items = catalog.snapshots(sku.id, sid, scope)["items"]
            for x in items[:5]:
                c.record(
                    "competitor_snapshots", "catalog", "reviews", c.sku, c.sku,
                    f"{sid} · {x['captured_at']} · {x['asin']} {x['price']} {x['currency']}",
                    currency=x["currency"], store=sid,
                )
            if len({str(x["captured_at"]) for x in items}) < 2:
                c.missing(f"{sid} 缺少两期快照，无法判断价格变化。")
    elif "主图" in c.q or "素材" in c.q:
        if not media.MEDIA_DB.is_file():
            c.missing("尚无素材记录，不能确认使用授权。")
            return
        with closing(sqlite3.connect(media.MEDIA_DB.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for sid in {r["store_id"] for r in pairs}:
                images = db.execute(
                    "SELECT id,state,created FROM artwork WHERE store=? AND sku=? AND kind='主图' ORDER BY id DESC",
                    (sid, sku.id),
                ).fetchall()
                for asset, state, created in c.preview(images):
                    c.record("artwork", "catalog", "media", c.sku, f"{c.sku} · 主图 #{asset}",
                             f"{sid} · {state} · {created}", store=sid)
        c.missing("素材内部审核不能证明外部使用授权，请核对授权书、期限和站点。")
    elif re.search(r"ASIN|MSKU|FNSKU|刊登|Listing", c.q, re.I):
        for row in pairs:
            c.record(
                "listings", "catalog", "listings", c.sku, f"{row['store_code']} · {c.sku}",
                f"ASIN {row['asin']} · MSKU {row['msku']} · FNSKU {row['fnsku'] or '未登记'}",
                store=row["store_id"],
            )
    else:
        item = scope.sku_item(sku)
        attrs = json.loads(sku.attributes_json or "{}")
        material = item["specs"].get("material") or attrs.get("material")
        c.record(
            "skus", "catalog", "master", c.sku, f"{c.sku} · {item['title']}",
            f"品牌 {item['brand'] or '未登记'}，分类 {item['category']}，"
            f"条形码 {item['barcode'] or '未登记'}，材质 {material or '未登记'}。",
        )


@reader("quotes", "供应商报价", r"供应商.*(?:报价|单价)|采购报价|最新报价", "catalog", cost=True, scopes="p")
def quotes(c):
    sku = c.require_product()
    rows = catalog.list_quotes(CatalogScope(c.db, c.user), sku.sku_code)["items"]
    latest = {}
    for r in sorted(rows, key=lambda x: x["version_no"]):
        latest[r["supplier_id"], r["currency"]] = r
    for r in latest.values():
        c.record(
            "supplier_quotes", "catalog", "quotes", c.sku, f"{c.sku} · {r['supplier_name']}",
            f"V{r['version_no']} · {r['unit_cost']} {r['currency']}/件，"
            f"起订 {r['moq']} 件，交期 {r['lead_time_days']} 天，{'已选用' if r['is_selected'] else '未选用'}。",
            currency=r["currency"],
        )


@reader(
    "purchase",
    "采购到货与交期",
    r"采购(?:订)?单.*(?:交期|收[货齐]|未到|延期|逾期|进度|状态|哪些|几[张笔单]|明细)|(?:哪些|几张|未到货|未收齐|逾期|待收货|待审).*采购(?:订)?单|(?<!AP-)PO-[A-Z0-9-]+",
    "procurement",
    scopes="wp",
)
def purchase(c):
    P, L = m.PurchaseOrder, m.PurchaseOrderItem
    stmt = select(P, L, m.SKU.sku_code).join(L, P.id == L.po_id).join(m.SKU, L.sku_id == m.SKU.id).where(P.warehouse_id.in_(c.warehouses))
    code = re.search(r"PO-[A-Z0-9-]+", c.q, re.I)
    if c.ref_ids:
        stmt = stmt.where(P.po_no.in_(c.ref_ids))
    if code:
        stmt = stmt.where(P.po_no == code[0].upper())
    elif re.search("已收齐|全部收货|收货完成|已全部到货", c.q):
        stmt = stmt.where(P.status == "received")
    elif "部分收货" in c.q:
        stmt = stmt.where(P.status == "partially_received")
    elif "待审" in c.q:
        stmt = stmt.where(P.status == "submitted")
    elif re.search("收[货齐]|未到|延期|逾期|交期|超期|待到货|未完成", c.q):
        stmt = stmt.where(P.status.in_(["approved", "partially_received"]), L.received_qty < L.ordered_qty)
        if re.search("未逾期|没有逾期", c.q):
            stmt = stmt.where(P.expected_date >= c.day)
        elif re.search("逾期|延期|超期", c.q):
            stmt = stmt.where(P.expected_date < c.day)
    else:
        for word, status in {"已审批": "approved", "已取消": "cancelled", "已驳回": "rejected", "已结案": "closed", "草稿": "draft"}.items():
            if word in c.q:
                stmt = stmt.where(P.status == status)
                break
    if c.product:
        stmt = stmt.where(L.sku_id == c.product.id)
    phases = {"approved": "已审批待到货", "partially_received": "部分收货", "received": "已收齐",
              "draft": "草稿", "submitted": "待审批", "closed": "已结案", "cancelled": "已取消", "rejected": "已驳回"}
    rows = c.db.execute(stmt.order_by(P.expected_date, P.po_no, L.id)).all()
    c.fact("purchase_orders", "匹配采购单", f"共 {len({p.id for p, _, _ in rows})} 张采购单，{len(rows)} 行商品。")
    for p, line, sku in c.preview(rows):
        days = (p.expected_date - c.day).days if p.expected_date else None
        label = (
            "缺预计日" if days is None else f"已过预计日 {-days} 天" if days < 0 else f"距预计日 {days} 天"
        )
        c.record(
            "purchase_orders", "procurement", "orders", p.po_no, f"{p.po_no} · {sku}",
            f"{phases.get(p.status, p.status)}，已收 {line.received_qty}/{line.ordered_qty} 件，"
            f"预计 {p.expected_date or '未知'}，{label}。",
        )
    if c.records:
        c.notes.append(f"按业务日 {c.day} 核算交期，计划日期不能保证准时到货。")


@reader(
    "orders",
    "销售订单履约",
    r"待发货|没发货|未发货|待出库|(?<!采购)订单.*(?:卡住|冻结|发了没|发货|已发|未发|没发|已送达|已取消|待取消|状态)|"
    r"(?:已发货|已送达|已取消|冻结|待取消)的?(?:销售)?订单|单子卡|SO-[A-Z0-9-]+|销售报表.*(?:更新|截止|截至)|"
    r"(?:批量|导入).*订单.*(?:列|模板|字段)|(?:哪些|几笔|几单|多少)(?:销售)?订单[？?。]?$|销售订单(?:明细|列表)",
    "sales",
    scopes="sp",
)
def orders(c):
    if "导入" in c.q:
        c.fact(
            "BatchPanel",
            "CSV模板",
            "按顺序填写 store_id, platform_order_no, msku, qty, unit_price, paid。"
            "可再加 order_type, reason 两列。每行一单，数量为正整数，paid 用 true 或 false，按店铺和平台订单号去重。",
        )
        return
    O = m.SalesOrder
    stmt = select(O).where(O.store_id.in_(c.stores))
    if c.ref_ids:
        stmt = stmt.where(O.order_no.in_(c.ref_ids))
    if c.product:
        stmt = stmt.where(O.items.any(m.SalesOrderItem.sku_id == c.product.id))
    if "报表" in c.q:
        for sid in c.stores:
            end = c.db.scalar(
                stmt.where(O.store_id == sid, O.status.in_(SOLD)).with_only_columns(func.max(O.order_date))
            )
            if end:
                c.record("sales_orders", "sales", "orders", c.sku or "", sid,
                         f"最新有效订单日期 {end}，不代表平台实际同步时间。", store=sid)
        return
    number = re.search(r"SO-[A-Z0-9-]+", c.q, re.I)
    label = "销售"
    if number:
        label = "指定"
        stmt = stmt.where(O.order_no == number[0].upper())
    elif "卡住" in c.q:
        label = "冻结或取消待处理"
        stmt = stmt.where(
            (O.status == "frozen") | (O.review_status == "frozen") | (O.status == "cancel_pending")
        )
    elif "冻结" in c.q:
        label = "冻结"
        stmt = stmt.where((O.status == "frozen") | (O.review_status == "frozen"))
    elif re.search("待发|没(?:有)?发|未发|待出库|未出库|没出库", c.q):
        label = "待发货（含部分发货）"
        stmt = stmt.where(O.status.in_(["paid", "partially_shipped"]), O.review_status != "frozen")
    else:
        for phrase, status in [("部分发货", "partially_shipped"), ("已送达", "delivered"), ("待取消", "cancel_pending"),
                               ("已取消", "cancelled"), ("已发", "shipped"), ("发货了", "shipped")]:
            if phrase in c.q:
                label = "已发货" if status == "shipped" else phrase
                stmt = stmt.where(O.status == status)
                break
    orders = list(c.db.scalars(stmt.order_by(O.order_date.desc())))
    if number and not orders:
        c.missing("未找到该授权订单。")
        return
    c.fact("sales_orders", label, f"{label}订单共 {len(orders)} 单。")
    statuses = {"paid": "已付款，待发货", "partially_shipped": "部分发货", "frozen": "已冻结",
                "cancel_pending": "待取消", "shipped": "已发货", "delivered": "已送达"}
    for order in c.preview(orders):
        status = "已冻结" if order.review_status == "frozen" else statuses.get(order.status, order.status)
        c.record("sales_orders", "sales", "orders", order.order_no, order.order_no,
                 f"{order.store_id} · {status} · {order.order_date}")


@reader(
    "movements",
    "仓库批次与记录",
    r"盘点|库龄|出库.*(?:什么时候|时间|哪天|日期)|最近.*出库",
    "inventory",
    scopes="wp",
)
def movements(c):
    visible = select(m.Listing.sku_id).where(m.Listing.store_id.in_(c.stores))
    if "盘点" in c.q:
        S, L = m.StocktakeSnapshot, m.StocktakeItem
        stmt = (
            select(S)
            .where(S.warehouse_id.in_(c.warehouses), S.status == "posted")
            .order_by(S.posted_at.desc())
        )
        last = c.db.scalar(stmt.limit(1))
        if not last:
            c.missing("授权仓库尚无已过账盘点，不能判定差异为零。")
            return
        lines = select(L).where(L.stocktake_id == last.id, L.sku_id.in_(visible), L.variance_qty != 0)
        if c.product:
            lines = lines.where(L.sku_id == c.product.id)
        values = [f"{x.sku_id} {x.variance_qty:+} 件" for x in c.db.scalars(lines)]
        c.record(
            "stocktake_items", "inventory", "stocktakes", last.stocktake_no, last.stocktake_no,
            f"{last.posted_at} · " + ("、".join(c.preview(values)) or "可见范围无非零差异"),
        )
    elif "库龄" in c.q:
        B = m.InventoryBatch
        limit = re.search(r"(\d+)\s*天", c.q)
        stmt = (select(B, m.SKU.sku_code, m.Warehouse.code).join(m.SKU, m.SKU.id == B.sku_id)
                .join(m.Warehouse, m.Warehouse.id == B.warehouse_id)
                .where(B.warehouse_id.in_(c.warehouses), B.sku_id.in_(visible), B.qty_remaining > 0))
        if c.product:
            stmt = stmt.where(B.sku_id == c.product.id)
        batches = c.db.execute(stmt.order_by(B.received_date, B.batch_no)).all()
        for row, sku, warehouse in batches:
            age = (c.day - row.received_date).days
            if not limit or age > int(limit[1]) or (age == int(limit[1]) and "以上" in c.q):
                c.record(
                    "inventory_batches", "inventory", "age", sku, f"{row.batch_no} · {sku}",
                    f"{warehouse} · {age} 天，结余 {row.qty_remaining} 件。", warehouse=warehouse,
                )
        if not batches:
            c.missing("授权范围没有未耗尽的批次明细。仓库平均库龄不能用作批次库龄。")
        elif not c.records:
            c.fact("inventory_batches", "批次筛选", "已记录的在库批次中没有符合条件的记录。")
    else:
        T = m.InventoryTransaction
        stmt = select(T).where(T.warehouse_id.in_(c.warehouses), T.sku_id.in_(visible), T.qty_delta < 0)
        if c.product:
            stmt = stmt.where(T.sku_id == c.product.id)
        txn = c.db.scalar(stmt.where(T.txn_type.contains("outbound")).order_by(T.created_at.desc()).limit(1))
        if txn:
            c.record(
                "inventory_transactions", "inventory", "txns", txn.txn_no, txn.txn_no,
                f"{txn.created_at} UTC · {txn.sku_id} · {txn.warehouse_id} · 出库 {abs(txn.qty_delta)} 件。",
            )
        else:
            c.missing("未查到出库过账流水。期初库存与订单日期不能代替实际出库时间。")


@reader("plans", "调拨与发仓计划", r"调拨计划|发仓计划|FBA.*发走|TRF-[A-Z0-9-]+", "inventory", scopes="swp")
def plans(c):
    number = re.search(r"TRF-[A-Z0-9-]+", c.q, re.I)
    states = {"draft": "草稿", "submitted": "待审批", "approved": "已审批", "rejected": "已驳回",
              "shipped": "已发运", "in_transit": "在途", "received": "已收货", "cancelled": "已取消"}
    for p in inv.plans(c.db, c.user):
        if c.ref_ids and p["plan_no"] not in c.ref_ids:
            continue
        if number and p["plan_no"] != number[0].upper():
            continue
        if not number and any(label in c.q and p["status"] != key for key, label in states.items()):
            continue
        if p["store_id"] not in c.stores or (
            c.wh and c.wh not in (p["from_warehouse_id"], p["to_warehouse_id"])
        ):
            continue
        if not all(c.user.can_access_warehouse(p[k]) for k in ("from_warehouse_id", "to_warehouse_id")):
            continue
        for item in p["items"]:
            if c.sku and c.sku != item["sku_code"]:
                continue
            c.record(
                "fba_shipment_plans", "inventory", "transfers", p["plan_no"], f"{p['plan_no']} · {item['sku_code']}",
                f"{states.get(p['status'], p['status'])}，"
                f"计划 {item['planned_qty']} 件，已发 {item['shipped_qty']} 件，预计到仓 {p['planned_eta'] or '待定'}。",
            )
    if not c.records:
        c.missing("未查到可见的发仓计划，库存中的在途数不能代替调拨单。")
    elif "什么时候" in c.q:
        c.missing("计划没有明确的发运时间，预计到仓日不能代替发运日。")


@reader(
    "shipment",
    "物流进度",
    r"FBA-INB-|物流节点|物流轨迹|承运商.*延误|货件.*延误|延误.*货件|运费|物流费|(?:哪些|几票|多少|在途).*货件[？?。]?$",
    "logistics",
    scopes="swp",
)
def shipment(c):
    if "运费" in c.q or "物流费" in c.q:
        if "账单" not in c.q and "对账" not in c.q:
            c.missing("请在物流履约的运费试算中选择路线、渠道，填写箱数、重量和长宽高后核价。")
            return
        F = m.FreightBill
        stmt = select(F).where(F.store_id.in_(c.stores))
        if c.ref_ids:
            stmt = stmt.where(F.bill_no.in_(c.ref_ids))
        if c.sku:
            stmt = stmt.where(F.sku_code == c.sku)
        if "本月" in c.q:
            stmt = stmt.where(F.created_at >= c.day.replace(day=1), F.created_at < c.day + timedelta(days=1))
        if c.wh:
            raise ValueError("运费账单按站点记录，请选择站点。")
        if not c.user.can_view_money:
            raise PermissionError("当前岗位无权查看费用。")
        phases = ("pending_approval", "approved_pending_book")
        if ("待审批" in c.q) != ("待入账" in c.q):
            phases = ("pending_approval",) if "待审批" in c.q else ("approved_pending_book",)
        pending = list(c.db.scalars(stmt.where(F.status.in_(phases))
                                    .order_by(F.created_at.desc(), F.bill_no)))
        c.fact(
            "freight_bills",
            "待处理",
            f"截至业务日 {c.day}，符合条件的待处理账单共 {len(pending)} 张。",
        )
        for bill in c.preview(pending):
            status = "待审批" if bill.status == "pending_approval" else "待入账"
            c.record("freight_bills", "logistics", "bills", bill.bill_no, bill.bill_no,
                     f"{bill.sku_code} · {bill.carrier} · {bill.total_amount} {bill.currency} · {status}",
                     currency=bill.currency)
        return
    from app.domains.inventory.operations import FBA_SETTLEMENT_STORES

    number = re.search(r"FBA-INB-[A-Z0-9-]+", c.q, re.I)
    rows = inv.shipments(c.db, c.user, c.sku, c.wh)
    allowed = set(c.stores)
    rows = [
        r
        for r in rows
        if r["shipment_type"] == "fba_inbound"
        and (not c.ref_ids or r["id"] in c.ref_ids)
        and FBA_SETTLEMENT_STORES.get(r["warehouse_id"]) in allowed
        and (not number or r["shipment_no"] == number[0].upper())
    ]
    if "承运商" in c.q:
        count = Counter(x["carrier"] for x in rows if (x["delay_days"] or 0) > 0)
        if count:
            c.fact(
                "shipments",
                "延误票数",
                "按已有计划与预计到仓日统计延误票数，"
                + "、".join(f"{k} {v} 票" for k, v in count.most_common()),
            )
    if re.search("未延误|没有延误|未延期|准时", c.q) and not number:
        rows = [r for r in rows if r.get("delay_days") is not None and r["delay_days"] <= 0]
    elif "延误" in c.q and not number:
        rows = [r for r in rows if (r["delay_days"] or 0) > 0]
    impact = "库存" in c.q and "延误" in c.q
    if impact:
        c.user.require_module_access("inventory")
        _, balances = inv.balances(c.db, c.user, c.sku, c.wh, today=c.day, store_id=c.store)
        rows = inv.eta_chart(rows, balances, c.day)
        c.notes.append("按目的仓现货和近 7 天销量估算到仓前缺口，未计上架等待。延误不一定导致断货。")
    lead = f"共 {len(rows)} 票匹配的 FBA 头程货件。"
    if impact and rows:
        gaps = sum((row["stockout_gap_days"] or 0) > 0 for row in rows)
        unknown = sum(row["stockout_gap_days"] is None for row in rows)
        lead += f"其中 {gaps} 票预计到仓前会缺货。"
        if unknown:
            lead += f"另有 {unknown} 票缺少判断依据。"
    c.fact("shipments", "匹配货件", lead)
    for row in c.preview(rows):
        node = c.db.scalar(
            select(m.TrackingNode)
            .where(m.TrackingNode.shipment_id == row["id"])
            .order_by(m.TrackingNode.sequence.desc())
            .limit(1)
        )
        late = row["delay_days"]
        delay = "时效未知" if late is None else f"预计延误 {late} 天" if late > 0 else "未见预计延误"
        if impact:
            gap = row["stockout_gap_days"]
            cover = row["cover_days"]
            coverage = f"{cover} 天" if cover is not None else "未知"
            effect = "无法判断到仓前缺口" if gap is None else f"预计到仓前缺口 {gap:g} 天"
            delay += f"，{row['warehouse_code']} 现货覆盖 {coverage}，{effect}"
        c.record(
            "tracking_nodes", "logistics", "tracking", row["id"], f"{row['shipment_no']} · {row['sku_code']}",
            f"{row['carrier']} · "
            f"{node.stage if node else '无跟踪节点'}，预计到仓 {row['estimated_eta'] or '待定'}，{delay}。",
        )
