"""Bind an individual SKU sales or advertising read without invoking a business tool."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.security import UserContext

from .intent_ir import IntentIR
from .ir_binder import _SITES, _warehouse_id
from .ir_sql_binder import _scope, _window
from .metrics import requested_stores
from .planning import GUIDANCE, sku_codes, warehouse_ids
from .sql_views import ADS, SALES


@dataclass(frozen=True)
class BoundMetricQuery:
    status: Literal["ready", "clarify", "fallback"]
    tool: Literal["get_sku_sales_metrics", "get_ad_metrics"] | None = None
    domain: Literal["sales", "ads"] | None = None
    sku_code: str | None = None
    store_id: str | None = None
    sales_window_days: int | None = None
    question: str = ""
    clarify_message: str = ""
    sources: dict[str, str] = field(default_factory=dict)


_SPECIAL_REQUEST = re.compile(
    r"关键词|搜索词|没出单|零转化|加投|预算|该不该|要不要|值不值得|适合|建议|对比|比较|环比|同比|"
    r"走势|趋势|分歧|逐日|每天|上周.*本周|昨日|昨天|今天|今日|前天|截至|截止|[本这上下今去](?:个)?[周月年季]|"
    r"\d+月|\d{4}[-/年]|利润|毛利|成本|退款|退货|库存|补货|待办|晨报", re.I,
)


def _has_warehouse_filter(db, user, ir, question, params):
    """Check every location even on a path that will reject warehouse filters."""
    warehouses = warehouse_ids(question)
    if not (warehouses or ir.warehouses or params.get("warehouse_id")):
        return False
    for store_id in requested_stores(question, None) | {_SITES[site] for site in ir.sites}:
        user.require_store_access(store_id)
    if params.get("store_id"):
        user.require_store_access(params["store_id"])
    for warehouse_id in warehouses:
        user.require_warehouse_access(warehouse_id)
    if params.get("warehouse_id"):
        user.require_warehouse_access(params["warehouse_id"])
    for candidate in ir.warehouses:
        try:
            warehouse_id = _warehouse_id(db, candidate)
        except ValueError:
            # Unknown names still block the read. Check the remaining candidates for denials.
            continue
        user.require_warehouse_access(warehouse_id)
    return True


def bind_metric_ir(
    db: Session,
    user: UserContext,
    ir: IntentIR,
    *,
    question: str,
    params: dict[str, Any],
) -> BoundMetricQuery:
    """Bind only unambiguous individual reports. Let PermissionError reach the 403 handler."""
    if ir.is_write_request:
        return BoundMetricQuery("clarify", clarify_message="此入口仅支持只读查询，未执行任何写入或变更。")
    if (ir.task_kind != "fact_query" or len(ir.domains) != 1 or ir.domains[0] not in {"sales", "ads"}
            or ir.has_condition or ir.condition_threshold_days is not None or ir.needs_decision_review
            or ir.assumptions or params.get("query_mode") or ir.group_by or ir.top_n is not None
            or ir.sort_dir is not None or ir.agg is not None or ir.filters or ir.singular_extreme
            or len(ir.sku_codes) > 1 or len(ir.product_names) > 1 or len(sku_codes(question)) > 1
            or GUIDANCE.search(question) or _SPECIAL_REQUEST.search(question)):
        return BoundMetricQuery("fallback")
    if ir.ambiguities:
        return BoundMetricQuery("clarify", clarify_message="请明确查询的商品、店铺和统计周期。")

    domain = ir.domains[0]
    user.require_module_access(domain)
    if domain == "ads" and not user.can_view_money:
        raise PermissionError("当前岗位无权查看广告金额。")
    if user.role != "admin" and not user.allowed_store_ids:
        raise PermissionError("当前账号没有授权店铺。")
    if _has_warehouse_filter(db, user, ir, question, params):
        return BoundMetricQuery("clarify", clarify_message="销量与广告指标按店铺统计，不支持按仓库筛选，请改按店铺查询。")

    # Share the catalog-only scope and period checks with slice 2. Do not
    # synthesize SQL or replace the original campaign/attribution wording.
    sources = {}
    try:
        entities = _scope(db, user, ir, params, question, sources)
        if not entities["sku_code"]:
            return BoundMetricQuery("fallback")
        store_id = entities["store_id"]
        window = _window(SALES if domain == "sales" else ADS, ir, params, question, sources)
    except ValueError as exc:
        return BoundMetricQuery("clarify", clarify_message=str(exc))

    if domain == "ads" and store_id is None:
        if window is not None and window != 7:
            return BoundMetricQuery("clarify", clarify_message="请同时指定店铺和 SKU，以按所选周期查询广告。")
        return BoundMetricQuery("fallback")
    return BoundMetricQuery(
        "ready", tool="get_sku_sales_metrics" if domain == "sales" else "get_ad_metrics",
        domain=domain, sku_code=entities["sku_code"], store_id=store_id, sales_window_days=window,
        question=question, sources=sources,
    )
