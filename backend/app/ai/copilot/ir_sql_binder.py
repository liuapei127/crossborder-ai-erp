"""Bind one aggregate IR to a logical view. Only catalog metadata may be read here."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import re
from typing import Any, Literal

from sqlalchemy import column, select, table
from sqlalchemy.orm import Session

from app.ai.registry import tool_registry
from app.core.security import UserContext
from app.domains.catalog.service import CatalogScope
from app.models.entities import Listing, SKU

from . import nl2sql
from .intent_ir import IntentIR
from .ir_binder import _explicit_entities, _merge
from .metrics import PERIOD, requested_stores
from .planning import sku_codes, warehouse_ids
from .sql_compiler import compile_query
from .sql_views import ADS, DIMENSIONS, FINANCE, INVENTORY, SALES, View


@dataclass(frozen=True)
class BoundSqlQuery:
    status: Literal["ready", "clarify", "fallback"]
    view_name: Literal["sales", "ads", "finance", "inventory"] | None = None
    logical_sql: str | None = None
    question: str = ""
    store_id: str | None = None
    warehouse_id: str | None = None
    sku_code: str | None = None
    sales_window_days: int | None = None
    clarify_message: str = ""
    sources: dict[str, str] = field(default_factory=dict)


_VIEWS = {"sales": SALES, "ads": ADS, "profit": FINANCE, "stock": INVENTORY}
_TOTAL = re.compile(r"总共|一共|合计|总销量|总销售额|总花费|总利润|总可用|总在库")
_UNSUPPORTED = re.compile(r"换算|跨币.*(?:合计|相加)|比较|归因分析|点击率|投入产出比", re.I)
_OPERATORS = {"<", "<=", ">", ">=", "=", "!="}


def _aggregate_request(ir: IntentIR, text: str, params: dict) -> bool:
    if (ir.task_kind != "fact_query" or len(ir.domains) != 1 or ir.domains[0] not in _VIEWS
            or ir.has_condition or ir.condition_threshold_days is not None or ir.needs_decision_review
            or ir.assumptions or ir.filter_logic == "or" or params.get("query_mode")
            or ir.stock_metric in {"coverage_days", "average_age"}
            or len(ir.sku_codes) > 1 or len(ir.product_names) > 1):
        return False
    if (nl2sql._OTHER_INTENT.search(text) or _UNSUPPORTED.search(text)
            or (ir.domains[0] != "ads" and re.search("订单数|订单量", text))):
        return False
    if ir.group_by or ir.top_n is not None or ir.sort_dir or ir.filters or ir.singular_extreme or _TOTAL.search(text):
        return True
    # A model-supplied default SUM alone must not take over an ordinary single-item read.
    if (ir.domains[0] in {"stock", "sales"} and ir.agg == "sum"
            and (ir.sku_codes or ir.product_names or params.get("sku_code") or sku_codes(text))
            and not re.search("求和|汇总|统计", text)):
        return False
    return ir.agg is not None


def _authorize(user: UserContext, view: View, question: str) -> None:
    user.require_module_access(view.module)
    if view == FINANCE and not user.can_view_cost:
        raise PermissionError("当前岗位无权查询成本和利润。")
    if not user.can_view_money and (view != INVENTORY or re.search("金额|单价|售价|销售额|费用|价格|货值", question)):
        raise PermissionError("当前岗位无金额查看权。")
    if user.role != "admin" and not user.allowed_store_ids:
        raise PermissionError("当前账号没有授权店铺。")
    if view == INVENTORY and user.role != "admin" and not user.allowed_warehouse_ids:
        raise PermissionError("当前账号没有授权仓库。")


def _scope(db, user, ir, params, question, sources):
    # Match the explicit references scoped_source will enforce, even if a
    # candidate is missing from the IR. Never let a mismatch hide a denial.
    stores = requested_stores(question, None)
    warehouses = warehouse_ids(question)
    for sid in stores:
        user.require_store_access(sid)
    for wid in warehouses:
        user.require_warehouse_access(wid)
    entities = _explicit_entities(db, user, ir, params, sources)
    for key, refs in (("store_id", stores), ("warehouse_id", warehouses), ("sku_code", sku_codes(question))):
        if not refs:
            continue
        if len(refs) != 1 or (entities[key] and entities[key] not in refs):
            raise ValueError("问题中的商品、店铺或仓库与选择的统计范围不一致。")
        if not entities[key]:
            entities[key] = next(iter(refs))
            sources[key] = "question"
    if entities["sku_code"]:
        entities["sku_code"] = _check_sku(db, user, entities["sku_code"], entities["store_id"])
    return entities


def _check_sku(db: Session, user: UserContext, code: str, store_id: str | None) -> str:
    sku = db.scalar(select(SKU).where(SKU.sku_code == code))
    if sku is None:
        raise ValueError("未找到对应商品，请核对内部 SKU。")
    catalog = CatalogScope(db, user)
    catalog.require_sku(sku)
    listed = select(Listing.id).where(Listing.sku_id == sku.id, Listing.store_id.in_(catalog.stores))
    if store_id:
        listed = listed.where(Listing.store_id == store_id)
    if not db.scalar(listed.limit(1)):
        raise ValueError("该商品在所选授权店铺没有刊登记录，请核对商品和站点。")
    return sku.sku_code


def _window(view, ir, params, question, sources):
    page = params.get("sales_window_days")
    if page is not None and type(page) is not int:
        raise ValueError("请用整数指定统计天数。")
    window = _merge("sales_window_days", page, [ir.sales_window_days], sources)
    # Match scoped_source's treatment of dates, including Chinese day counts
    # and a ranking of dates ("前 N 天") normalized to a LIMIT.
    periods = {int(n) for n in PERIOD.findall(nl2sql.normalize_question(question))}
    if len(periods) > 1 or (periods and window is not None and window not in periods):
        raise ValueError("请指定一个一致的统计周期，并核对页面选择。")
    if window is None and periods:
        window = periods.pop()
        sources["sales_window_days"] = "question"
    if window is None:
        return None
    if view == INVENTORY:
        raise ValueError("库存快照为当前仓库余额，不支持按销量时间窗口统计。")
    if view == FINANCE:
        if not 1 <= window <= 30:
            raise ValueError("财务统计仅支持 1 至 30 天的查询周期。")
    else:
        tool = "get_sku_sales_metrics" if view == SALES else "get_ad_metrics"
        tool_registry.validate_parameters(tool, sales_window_days=window)
    return window


def _logical_sql(view: View, ir: IntentIR) -> str:
    dims = list(dict.fromkeys(ir.group_by))
    for key in dims:
        if key not in view.dimensions:
            raise ValueError(f"{view.title}视图不支持按{DIMENSIONS.get(key, '该维度')}分组。")
    agg = (ir.agg or "sum").lower()
    if view == INVENTORY:
        tool_registry.validate_parameters("get_sku_inventory", agg=agg)
    elif agg != "sum":
        raise ValueError("该统计视图仅支持求和汇总，暂不支持平均值或极值聚合。")

    metrics = list(dict.fromkeys(ir.sql_metrics))
    projections = [f"{agg.upper()}({key})" for key in metrics]
    sql = f"SELECT {', '.join([*dims, *projections])} FROM {view.name}"
    if dims:
        sql += " GROUP BY " + ", ".join(dims)
    predicates = []
    for item in ir.filters:
        if item.field not in metrics:
            raise ValueError("筛选指标也必须列入统计结果，请明确需要展示的指标。")
        value = Decimal(str(item.value))
        number = format(value.normalize(), "f") if value else "0"
        predicates.append(f"{agg.upper()}({item.field}) {item.op} {number}")
    if predicates:
        sql += " HAVING " + " AND ".join(predicates)
    if ir.sort_dir is not None or ir.top_n is not None or ir.singular_extreme:
        sql += f" ORDER BY {projections[0]} {(ir.sort_dir or 'desc').upper()}"
        if ir.top_n is not None or ir.singular_extreme:
            sql += f" LIMIT {ir.top_n if ir.top_n is not None else 1}"

    # Fail closed on the real compiler's dialect and complexity limits. The
    # execution path recompiles against its own freshly authorized source.
    source = table(view.name, *(column(key) for key in (*view.dimensions, *view.measures)))
    try:
        compile_query(sql, view, source)
    except ValueError as exc:
        if any(item.op == "!=" for item in ir.filters):
            raise ValueError("当前只读统计编译器不支持不等于筛选，请明确其他筛选条件。") from exc
        raise
    return sql


def bind_sql_ir(
    db: Session,
    user: UserContext,
    ir: IntentIR,
    *,
    question: str,
    params: dict[str, Any],
) -> BoundSqlQuery:
    """Return one logical aggregate or no executable fields. Never catch permission denials."""
    if ir.is_write_request:
        return BoundSqlQuery("clarify", clarify_message="此入口仅支持只读统计查询，未执行任何写入或变更。")
    if not _aggregate_request(ir, re.sub(r"\s+", "", question), params) or len(sku_codes(question)) > 1:
        return BoundSqlQuery("fallback")
    if ir.ambiguities:
        return BoundSqlQuery("clarify", clarify_message="请明确统计指标、分组维度与查询范围。")

    view = _VIEWS[ir.domains[0]]
    _authorize(user, view, question)
    try:
        sources = {}
        entities = _scope(db, user, ir, params, question, sources)
        if not ir.sql_metrics or any(key not in view.measures for key in ir.sql_metrics):
            return BoundSqlQuery("fallback")
        if any(f.field not in view.measures or f.op not in _OPERATORS
               or type(f.value) not in (int, float, Decimal) or not Decimal(str(f.value)).is_finite()
               for f in ir.filters):
            return BoundSqlQuery("fallback")
        if entities["warehouse_id"] and view != INVENTORY:
            raise ValueError("当前报表没有仓库维度，请改按店铺查询。")
        window = _window(view, ir, params, question, sources)
        sql = _logical_sql(view, ir)
        return BoundSqlQuery("ready", view_name=view.name, logical_sql=sql, question=question,
                             **entities, sales_window_days=window, sources=sources)
    except ValueError as exc:
        return BoundSqlQuery("clarify", clarify_message=str(exc))
