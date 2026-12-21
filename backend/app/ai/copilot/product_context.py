"""Resolve product references from authorized, structured conversation turns.

A product selection contains identifiers and scope only. Never parse SKU codes out of
prose, examples, citations, model plans, or the detail samples of an aggregate.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select

from app.models.entities import Warehouse

from .metrics import requested_stores
from .phrasing import bare_inventory
from .planning import warehouse_ids


COUNTED_GROUP = re.compile(r"[这那]([一二两三四五六七八九十\d]+)(?:款|个)(?:商品|产品|货品|SKU)?", re.I)
GROUP = re.compile(
    COUNTED_GROUP.pattern + "|"
    r"他们|它们|她们|[这那](?:些|几款|几个|几种|批)(?:的?(?:商品|货品|产品|款式|SKU|货))?"
    r"|(?:刚才|上面|上述|上次|上一轮|前面|之前)(?:查到|查出|列出|返回|提到|显示)?的?"
    r"(?:清单|列表|排名|商品|产品|SKU|几款)|其中|这份清单|这份列表|这组商品|这几件商品",
    re.I,
)
# Only destinations whose ref_id is the internal SKU are safe. Orders, shipments,
# campaigns and todos may link to an entirely different identifier.
SKU_LINKS = {
    ("catalog", "master"), ("inventory", "balances"), ("inventory", "age"),
    ("finance", "profit"), ("procurement", "restock"),
}


@dataclass(frozen=True)
class ProductRef:
    code: str
    store_id: str | None = None
    warehouse_code: str | None = None


@dataclass(frozen=True)
class ProductSet:
    members: tuple[ProductRef, ...]
    store_id: str | None
    warehouse_id: str | None
    fba_only: bool
    trace_id: str
    limited: bool
    from_list: bool = False


def _dimension(table, index, key):
    if index >= len(table.details):
        raise ValueError("上轮统计缺少店仓明细，请重新按商品查询。")
    values = {getattr(item, key) for item in table.details[index].items}
    if len(values) != 1 or None in values:
        raise ValueError("上轮统计未能唯一确定店仓，请按单一店仓和商品重新查询。")
    return values.pop()


def _members(result):
    if not result.success or result.answer_status not in {"answered", "partial"}:
        return ()
    if result.copilot_parts:
        selections = [refs for part in result.copilot_parts if (refs := _members(part))]
        # A ranking and its first-place drilldown are different subjects.
        groups = {frozenset(ref.code for ref in refs) for refs in selections}
        if len(groups) > 1 and any(len(group) > 1 for group in groups):
            raise ValueError("上一轮有多组商品，请明确要核对哪一组。")
        return tuple(dict.fromkeys(ref for refs in selections for ref in refs))
    if table := result.sql_result:
        if table.columns.count("SKU") != 1:
            return ()
        pos = table.columns.index("SKU")
        refs = []
        for i, row in enumerate(table.rows):
            if len(row) != len(table.columns) or not row[pos] or row[pos] == "—":
                raise ValueError("上轮统计缺少内部 SKU，请先重新查询商品清单。")
            store = _dimension(table, i, "store_id") if {"店铺", "站点"} & set(table.columns) else None
            wh = _dimension(table, i, "warehouse_code") if "仓库" in table.columns else None
            refs.append(ProductRef(row[pos], store, wh))
        return tuple(dict.fromkeys(refs))
    if not result.record_list:
        return ()
    sales = any(step.node == "tool:get_sku_sales_metrics" for step in result.graph_trace)
    return tuple(dict.fromkeys(
        ProductRef(item.ref_id, item.store_id, item.warehouse_code)
        for item in result.record_list.items
        if (item.module, item.tab) in SKU_LINKS
        or (sales and item.module == "sales" and item.tab == "orders")
    ))


def latest(turns) -> ProductSet | None:
    """Use the latest business subject, never an older matching but unrelated list."""
    for turn in turns:
        result = turn["result"]
        if result.model_used == "history-redacted" or result.answer_status in {"denied", "refused"}:
            break
        if result.route in {"conversation", "execution_history"}:
            continue
        if result.answer_status == "clarify":
            # Older versions treated request words as an unmatched product name.
            retry = (bare_inventory(turn["question"]) and not turn.get("store_id")
                     and not turn.get("warehouse_id") and "未匹配可见商品" in result.summary)
            if GROUP.search(turn["question"]) or retry:
                continue
        members = _members(result)
        if not members:
            break
        if len(members) > 50:
            raise ValueError("上轮商品和店仓组合超过 50 条，请缩小清单范围。")
        stores = requested_stores(turn["question"], turn.get("store_id"))
        whs = warehouse_ids(turn["question"])
        if turn.get("warehouse_id"):
            whs.add(turn["warehouse_id"])
        if len(stores) > 1 or len(whs) > 1:
            raise ValueError("上轮涉及多个站点或仓库，请先明确要沿用的商品范围。")
        return ProductSet(
            members, next(iter(stores), None), next(iter(whs), None),
            bool(re.search(r"FBA|海外仓", turn["question"], re.I)), result.trace_id,
            result.answer_status == "partial" or any("前 10 条" in note for note in result.limitations),
            # A filtered catalog or Top 1 ranking is still a selection. Do not
            # expand it to all products on the next short inventory question.
            from_list=bool(result.sql_result or (
                result.record_list and any(item.module == "catalog" for item in result.record_list.items)
            ) or any(step.node == "resolve_sku" for step in result.graph_trace)),
        )
    return None


def inventory_groups(db, user, products: ProductSet, store_id, warehouse_id):
    """Keep warehouse/SKU pairs intact. Never form a cross product of two lists."""
    if store_id:
        user.require_store_access(store_id)
    if warehouse_id:
        user.require_warehouse_access(warehouse_id)
    wh_codes = {ref.warehouse_code for ref in products.members if ref.warehouse_code}
    wh_map = {}
    if wh_codes:
        wh_map = dict(db.execute(select(Warehouse.code, Warehouse.id).where(Warehouse.code.in_(wh_codes))).all())
    groups = {}
    for ref in products.members:
        if ref.warehouse_code and ref.warehouse_code not in wh_map:
            raise ValueError("上轮仓库已无法确认，请重新查看商品库存。")
        previous_store = ref.store_id or products.store_id
        previous_wh = wh_map.get(ref.warehouse_code) or products.warehouse_id
        if previous_store:
            user.require_store_access(previous_store)
        if previous_wh:
            user.require_warehouse_access(previous_wh)
        if ((store_id and previous_store and previous_store != store_id)
                or (warehouse_id and previous_wh and previous_wh != warehouse_id)):
            continue
        key = (store_id or previous_store, warehouse_id or previous_wh)
        groups.setdefault(key, set()).add(ref.code)
    if not groups:
        raise ValueError("所选店仓与上一轮商品范围没有交集，请先重新查询该店仓的商品。")
    return groups
