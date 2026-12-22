"""Resolve a single read-only inventory or replenishment request. Never invoke a tool."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Literal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.ai import chat_history
from app.ai.registry import tool_registry
from app.ai.schemas import StockMetric
from app.core.security import UserContext
from app.domains.catalog.service import CatalogScope
from app.domains.procurement import markets
from app.models.entities import Listing, SKU, Store, Warehouse

from . import context_builder, demo
from .intent_ir import IntentIR
from .planning import _WAREHOUSES, sku_codes


@dataclass(frozen=True)
class BoundRestockOrStock:
    status: Literal["ready", "clarify", "fallback"]
    tool: Literal["get_replenishment_calculation", "get_sku_inventory"] | None = None
    sku_code: str | None = None
    store_id: str | None = None
    warehouse_id: str | None = None
    sales_window_days: int | None = None
    target_cover_days: int | None = None
    stock_metric: StockMetric | None = None
    clarify_message: str = ""
    sources: dict[str, str] = field(default_factory=dict)


_SITES = {"US": "store-amz-us", "UK": "store-amz-uk"}
_LABELS = {
    "sku_code": "商品 SKU", "store_id": "店铺", "warehouse_id": "仓库",
    "stock_metric": "库存指标", "sales_window_days": "销量窗口", "target_cover_days": "目标覆盖天数",
}


def _warehouse_id(db, candidate: str) -> str:
    # A substring like ONT8 inside an unfamiliar warehouse code is not an alias.
    for key, pattern in _WAREHOUSES.items():
        if candidate == key or re.fullmatch(pattern, candidate, re.I):
            return key
    matches = db.scalars(select(Warehouse.id).where(
        or_(Warehouse.code == candidate.upper(), Warehouse.name == candidate)
    ).limit(2)).all()
    if len(matches) != 1:
        raise ValueError("无法唯一确认仓库，请提供完整仓库名称或仓码。")
    return matches[0]


def _page_sku(value):
    if value is None:
        return None
    if isinstance(value, str):
        token = value.strip().upper()
        codes = sku_codes(token)
        if len(codes) == 1 and (token in codes or f"SKU-{token}" in codes):
            return codes.pop()
    raise ValueError("请核对页面选择的内部 SKU。")


def _merge(key, page, candidates, sources):
    values = {value for value in candidates if value is not None}
    if page is not None:
        values.add(page)
    if len(values) > 1:
        raise ValueError(f"请指定一个一致的{_LABELS[key]}，并核对页面选择。")
    if values:
        sources[key] = "page" if page is not None else "ir"
        return values.pop()
    return None


def _explicit_entities(db, user, ir, params, sources):
    # Check every requested location before merging, so a conflict cannot hide a denial.
    stores = [_SITES[site] for site in ir.sites]
    for key, require in (("store_id", user.require_store_access), ("warehouse_id", user.require_warehouse_access)):
        if params.get(key) is not None:
            if not isinstance(params[key], str) or not params[key].strip():
                raise ValueError(f"请核对页面选择的{_LABELS[key]}。")
            require(params[key])
    for sid in stores:
        user.require_store_access(sid)
    warehouses = []
    for candidate in ir.warehouses:
        wid = _warehouse_id(db, candidate)
        user.require_warehouse_access(wid)
        warehouses.append(wid)

    store = _merge("store_id", params.get("store_id"), stores, sources)
    warehouse = _merge("warehouse_id", params.get("warehouse_id"), warehouses, sources)
    codes = list(ir.sku_codes)
    if ir.product_names:
        user.require_module_access("catalog")
        named = demo.product(db, user, ir.product_names[0] + "的库存", {store} if store else set())
        if not named:
            raise ValueError("无法唯一匹配商品，请提供完整品名、规格或内部 SKU。")
        codes.append(named)
    code = _merge("sku_code", _page_sku(params.get("sku_code")), codes, sources)
    return dict(sku_code=code, store_id=store, warehouse_id=warehouse)


def _check_catalog(db, user, *, sku_code, store_id, warehouse_id, site):
    """Recheck inherited references exactly like current selections, using live catalog data."""
    if store_id:
        user.require_store_access(store_id)
    if warehouse_id:
        user.require_warehouse_access(warehouse_id)
    if not sku_code:
        raise ValueError("请指定一个商品名称或内部 SKU。")
    sku = db.scalar(select(SKU).where(SKU.sku_code == sku_code))
    if sku is None:
        raise ValueError("未找到对应商品，请核对内部 SKU。")
    catalog = CatalogScope(db, user)
    catalog.require_sku(sku)
    if store_id:
        store = catalog.stores.get(store_id)
        if store is None or (site and store.marketplace != site):
            raise ValueError("未找到对应店铺，请核对目标站点。")
        if not db.scalar(select(Listing.id).where(
            Listing.sku_id == sku.id, Listing.store_id == store_id
        ).limit(1)):
            raise ValueError("该商品在目标店铺没有刊登记录，请核对商品和站点。")
        stores = [store]
    else:
        stores = list(db.scalars(select(Store).join(Listing, Listing.store_id == Store.id).where(
            Listing.sku_id == sku.id, Store.id.in_(catalog.stores)
        ).distinct()))
        if not stores:
            raise ValueError("当前授权店铺没有该商品的刊登记录，请核对内部 SKU。")

    if warehouse_id:
        warehouse = db.get(Warehouse, warehouse_id)
        if not warehouse or not markets.serves(warehouse, stores):
            raise ValueError("仓库不存在或不服务该商品的目标店铺，请核对仓库和站点。")
    elif store_id:
        serving = [wh for wh in db.scalars(select(Warehouse))
                   if user.can_access_warehouse(wh.id) and markets.serves(wh, stores)]
        if not serving:
            raise PermissionError("当前账号没有服务目标店铺的授权仓库。")
        if sum(wh.warehouse_type != "local_cn" for wh in serving) > 1:
            raise ValueError("目标店铺对应多个海外履约仓，请指定具体仓库。")
    return sku.sku_code


def _followup(user, question, params, turns, entities, metric, window, sources):
    # Production turns are already scoped by chat_history.recent_context.
    if any(t.get("session_id", params.get("session_id")) != params.get("session_id")
           or ("scope" in t and t["scope"] != chat_history.scope_key(user)) for t in turns):
        raise ValueError("上轮会话或权限范围已变化，请重新指定商品和店仓。")
    # A model echoing the previous SKU is not a new page selection. Let the
    # resolver establish the subject first, then reconcile its SKU with the IR.
    current = {**params, "store_id": entities["store_id"], "warehouse_id": entities["warehouse_id"],
               "active_metric": metric, "sales_window_days": window}
    result = context_builder.resolve_stock_request(question=question, params=current, turns=turns)
    if result["status"] == "not_applicable":
        return None
    if result["status"] != "resolved":
        raise ValueError("无法唯一确认上轮商品、店仓或库存指标，请明确本次查询范围和销量窗口。")
    for key, value in result["bindings"].items():
        if entities.get(key) is not None and entities[key] != value:
            raise ValueError(f"本轮{_LABELS[key]}与上轮范围冲突，请重新指定。")
        entities[key] = value
        if sources.get(key) != "page":
            sources[key] = "previous_turn" if result["sources"][key] == "previous_turn" else "ir"
    if window is not None and window != result["sales_window_days"]:
        raise ValueError("无法确认销量窗口对应的库存指标，请明确是否查询覆盖天数。")
    metric = result["active_metric"]
    window = result["sales_window_days"]
    sources.setdefault("stock_metric", "previous_turn" if result["metric_source"] == "previous_turn" else "ir")
    if window is not None:
        sources.setdefault("sales_window_days", "previous_turn" if result["window_source"] == "previous_turn" else "ir")
    return metric, window


def bind_stock_or_restock_ir(
    db: Session,
    user: UserContext,
    ir: IntentIR,
    *,
    question: str,
    params: dict[str, Any],
    turns: list[dict[str, Any]],
) -> BoundRestockOrStock:
    """Bind server-owned references only. PermissionError must reach the original 403 handler."""
    if ir.is_write_request:
        return BoundRestockOrStock("clarify", clarify_message="此入口仅支持只读查询和补货测算，未执行写入或创建草稿。")
    if (ir.task_kind not in {"fact_query", "followup"} or len(ir.domains) > 1 or ir.has_condition
            or ir.condition_threshold_days is not None or ir.filters or ir.filter_logic
            or len(ir.sku_codes) > 1 or len(ir.product_names) > 1 or ir.group_by or ir.agg
            or ir.top_n or ir.sort_dir or ir.assumptions or ir.needs_decision_review or params.get("query_mode")):
        return BoundRestockOrStock("fallback")
    if ir.ambiguities:
        return BoundRestockOrStock("clarify", clarify_message="请明确商品、店仓和查询指标，并区分销量窗口与目标覆盖天数。")
    if not ir.domains or ir.domains[0] not in {"stock", "restock"}:
        return BoundRestockOrStock("fallback")

    restock = ir.domains[0] == "restock"
    if restock:
        user.require_module_access("procurement")
        user.require_scenario("smart_replenishment")
        # Match procurement.decision.resolve_inputs before returning a ready result.
        user.require_roles(["admin", "buyer", "approver"])
    else:
        user.require_module_access("inventory")
    if user.role != "admin" and not user.allowed_warehouse_ids:
        raise PermissionError("当前账号没有授权仓库。")

    try:
        sources = {}
        entities = _explicit_entities(db, user, ir, params, sources)
        for key in ("sales_window_days", "target_cover_days"):
            if params.get(key) is not None and type(params[key]) is not int:
                raise ValueError(f"请使用整数指定{_LABELS[key]}。")
        window = _merge("sales_window_days", params.get("sales_window_days"), [ir.sales_window_days], sources)
        target = _merge("target_cover_days", params.get("target_cover_days"), [ir.target_cover_days], sources)
        metric = None
        if not restock:
            if target is not None:
                raise ValueError("库存查询不使用补货目标覆盖天数，请明确销量窗口。")
            if params.get("active_metric") is not None and params["active_metric"] not in tuple(StockMetric):
                raise ValueError("请核对页面选择的库存指标。")
            metric = _merge("stock_metric", params.get("active_metric"), [ir.stock_metric], sources)
            if ir.task_kind == "followup" and (not entities["sku_code"] or not entities["warehouse_id"] or not metric):
                resolved = _followup(user, question, params, turns, entities, metric, window, sources)
                if resolved is None:
                    return BoundRestockOrStock("fallback")
                metric, window = resolved
            metric = StockMetric(metric or StockMetric.AVAILABLE)

        entities["sku_code"] = _check_catalog(db, user, **entities, site=ir.sites[0] if ir.sites else None)
        if restock:
            tool = "get_replenishment_calculation"
            tool_registry.validate_parameters(tool, sales_window_days=window, target_cover_days=target)
        else:
            tool = "get_sku_inventory"
            tool_registry.validate_parameters(tool, sales_window_days=window, metric=metric.value)
        return BoundRestockOrStock("ready", tool=tool, **entities, sales_window_days=window,
                                   target_cover_days=target, stock_metric=metric, sources=sources)
    except ValueError as exc:
        return BoundRestockOrStock("clarify", clarify_message=str(exc))
