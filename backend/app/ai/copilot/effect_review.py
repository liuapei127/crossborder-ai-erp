"""Read-only Copilot plan comparisons and observations of approved, executed actions."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from typing import Any

from sqlalchemy import and_, func, or_, select, tuple_
from sqlalchemy.orm import Session

from app.ai.agents.sales_ads.ad_optimization.rules_and_options import collect_post_approval_reviews
from app.core.security import UserContext
from app.domains.procurement import decision
from app.models.entities import (
    AIActionDraft, AuditLog, InventoryBalance, Listing, PurchaseOrder, PurchaseOrderItem,
    PurchaseReceipt, PurchaseReceiptItem, SKU,
)


@contextmanager
def _read_only(db):
    with db.no_autoflush:
        if db.new or db.dirty or db.deleted:
            raise RuntimeError("只读核对需要无待写入变更的会话")
        yield
        if db.new or db.dirty or db.deleted:
            raise RuntimeError("只读核对禁止修改业务数据")


def _identifier(value, label, length):
    if not isinstance(value, str) or not value.strip() or len(value) > length:
        raise ValueError(f"请核对{label}")
    return value.strip()


def _filters(user, sku_code, store_id):
    if store_id is not None:
        store_id = _identifier(store_id, "店铺", 40)
        user.require_store_access(store_id)
    if sku_code is not None:
        sku_code = _identifier(sku_code, "SKU", 64).upper()
    return sku_code, store_id


def verify_handoff_plan(
    db: Session,
    user: UserContext,
    *,
    sku_code: str,
    store_id: str | None = None,
    warehouse_id: str | None = None,
    expected_plan_hash: str | None = None,
    expected_qty: int | None = None,
    sales_window_days: int = 7,
    target_cover_days: int = 30,
    transit_days: int = 15,
) -> dict[str, Any]:
    user.require_module_access("procurement")
    user.require_scenario("smart_replenishment")
    user.require_roles(["admin", "buyer", "approver"])
    if not user.can_view_cost or not user.can_view_money:
        raise PermissionError("无补货成本或金额查看权")
    sku_code, store_id = _filters(user, sku_code, store_id)
    if not sku_code:
        raise ValueError("请指定 SKU")
    if warehouse_id is not None:
        warehouse_id = _identifier(warehouse_id, "仓库", 40)
        user.require_warehouse_access(warehouse_id)
    if expected_plan_hash is not None:
        expected_plan_hash = _identifier(expected_plan_hash, "原方案指纹", 64)
    if expected_qty is not None and (type(expected_qty) is not int or expected_qty < 0):
        raise ValueError("原建议量必须为非负整数")
    if type(sales_window_days) is not int or sales_window_days not in (7, 14, 30):
        raise ValueError("销量窗口仅支持 7、14、30 天")
    if type(target_cover_days) is not int or not 1 <= target_cover_days <= 180:
        raise ValueError("目标覆盖天数必须为 1 至 180 的整数")
    if type(transit_days) is not int or not 0 <= transit_days <= 90:
        raise ValueError("头程天数必须为 0 至 90 的整数")
    params = dict(sku_code=sku_code, store_id=store_id, warehouse_id=warehouse_id,
                  sales_window_days=sales_window_days, target_cover_days=target_cover_days, transit_days=transit_days)
    with _read_only(db):
        _, _, inputs, scope = decision.resolve_inputs(db, user, params)
        plan = decision.prepare(db, user, inputs, scope)

    live_plan_hash = str(plan.get("plan_hash") or "")
    live_qty = int(plan.get("recommended_qty") or 0)
    qty_delta = live_qty - expected_qty if expected_qty is not None else None
    hash_changed = bool(expected_plan_hash and live_plan_hash and expected_plan_hash != live_plan_hash)
    qty_changed = expected_qty is not None and live_qty != expected_qty
    changed = hash_changed or qty_changed
    blocks = list(plan.get("blocks") or [])
    notes = []
    if expected_plan_hash and live_plan_hash:
        notes.append("方案指纹已变化，请重新核对供需和成本依据。" if hash_changed else "方案指纹未变化。")
    else:
        notes.append("缺少可比方案指纹，仅展示当前方案。")
    if qty_delta is not None:
        notes.append(f"原建议 {expected_qty} 件 → 最新 {live_qty} 件（{qty_delta:+d} 件）")
    else:
        notes.append(f"未提供原建议量，最新建议 {live_qty} 件。")
    notes.extend(f"阻塞项 · {block}" for block in blocks)
    return dict(
        **params, read_only=True, expected_plan_hash=expected_plan_hash, live_plan_hash=live_plan_hash,
        expected_qty=expected_qty, live_qty=live_qty, qty_delta=qty_delta, hash_changed=hash_changed,
        qty_changed=qty_changed, changed=changed, requires_reconfirm=bool(changed or blocks),
        blocks=blocks, diff_notes=notes, estimated_amount=plan.get("estimated_amount"),
        currency=plan.get("currency"), data_as_of=plan.get("data_as_of"), decision_date=plan.get("decision_date"),
    )


def _global_stores(user):
    return user.role == "admin" or "*" in user.allowed_store_ids


def _listed(db, user, code, store_id):
    query = select(Listing.id).join(SKU, Listing.sku_id == SKU.id).where(
        Listing.store_id.in_(user.allowed_store_ids), SKU.sku_code == code)
    if store_id:
        query = query.where(Listing.store_id == store_id)
    return db.scalar(query.limit(1)) is not None


def _purchase_scope(draft, po, sku, user, store_id):
    """Check both the saved decision scope and the actual receiving warehouse."""
    try:
        payload = json.loads(draft.payload_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    inputs = payload.get("inputs", {})
    scope = payload.get("scope", {})
    if not isinstance(inputs, dict) or not isinstance(scope, dict):
        return None
    if (payload.get("sku_id", sku.id) != sku.id or payload.get("sku_code", sku.sku_code) != sku.sku_code
            or inputs.get("sku_code", sku.sku_code) != sku.sku_code):
        return None
    stores = scope.get("stores", [])
    warehouses = scope.get("warehouses", [])
    selling = payload.get("selling_store_ids", [])
    if any(not isinstance(ids, list) or not all(isinstance(v, str) and v for v in ids)
           for ids in (stores, warehouses, selling)):
        return None
    if not all(user.can_access_store(s) for s in stores + selling):
        return None
    for wid in [*warehouses, po.warehouse_id, payload.get("warehouse_id"), inputs.get("warehouse_id")]:
        if wid is not None and (not isinstance(wid, str) or not wid or not user.can_access_warehouse(wid)):
            return None
    if warehouses and po.warehouse_id not in warehouses:
        return None
    owner = inputs.get("store_id") or payload.get("store_id")
    if owner:
        if (not isinstance(owner, str) or not user.can_access_store(owner)
                or (payload.get("store_id") and payload["store_id"] != owner)
                or (stores and owner not in stores) or (selling and selling != [owner])):
            return None
    else:
        candidates = selling or stores
        if len(candidates) == 1:
            owner = candidates[0]
        elif not candidates and not _global_stores(user):
            return None  # A shared SKU alone cannot establish ownership of this PO.
    if store_id and owner != store_id:
        return None
    return {"store_id": owner, "warehouse_id": po.warehouse_id}


def _purchases(db, user, sku_code, store_id, limit):
    # Current gateway stores po_no for create_purchase_order. Older create_po references may use the id.
    stmt = (select(AIActionDraft, PurchaseOrder, SKU, AuditLog)
            .join_from(AIActionDraft, PurchaseOrder, or_(
                PurchaseOrder.po_no == AIActionDraft.executed_ref_id,
                PurchaseOrder.id == AIActionDraft.executed_ref_id))
            .join(PurchaseOrderItem, PurchaseOrderItem.po_id == PurchaseOrder.id)
            .join(SKU, SKU.id == PurchaseOrderItem.sku_id)
            .join(AuditLog, and_(AuditLog.resource_id == AIActionDraft.id,
                                 AuditLog.resource_type == "ai_action_draft",
                                 AuditLog.action == "ai.draft_approve_and_execute", AuditLog.result == "success"))
            .where(AIActionDraft.action_type.in_(("create_po", "create_purchase_order")),
                   AIActionDraft.status == "executed",
                   or_(PurchaseOrder.source_draft_id.is_(None), PurchaseOrder.source_draft_id == AIActionDraft.id))
            .order_by(AuditLog.created_at.desc(), AIActionDraft.id, SKU.id, AuditLog.id))
    if sku_code:
        stmt = stmt.where(SKU.sku_code == sku_code)
    if user.role != "admin" and "*" not in user.allowed_warehouse_ids:
        stmt = stmt.where(PurchaseOrder.warehouse_id.in_(user.allowed_warehouse_ids))
    visible = {}
    for draft, po, sku, log in db.execute(stmt):
        if draft.id in visible:
            continue
        scope = _purchase_scope(draft, po, sku, user, store_id)
        if scope is None:
            continue
        if not _global_stores(user) and not _listed(db, user, sku.sku_code, scope["store_id"]):
            continue
        visible[draft.id] = draft, po, sku, log, scope
        if len(visible) == limit:
            break
    return list(visible.values())


def _procurement_reviews(db, user, sku_code, store_id, limit, today):
    purchases = _purchases(db, user, sku_code, store_id, limit)
    if not purchases:
        return []
    order_lines = [(po.id, sku.id) for _, po, sku, _, _ in purchases]
    receiving = [(po.id, sku.id, po.warehouse_id) for _, po, sku, _, _ in purchases]
    line, receipt, item = PurchaseOrderItem, PurchaseReceipt, PurchaseReceiptItem
    # Aggregate independently so partial receipts never multiply ordered quantities.
    ordered = {(oid, sid): int(qty) for oid, sid, qty in db.execute(
        select(line.po_id, line.sku_id, func.sum(line.ordered_qty)).where(tuple_(line.po_id, line.sku_id).in_(order_lines))
        .group_by(line.po_id, line.sku_id))}
    received = {(oid, sid, wid): (int(qty), int(passed)) for oid, sid, wid, qty, passed in db.execute(
        select(receipt.po_id, item.sku_id, receipt.warehouse_id, func.sum(item.received_qty), func.sum(item.passed_qty))
        .join_from(receipt, item, item.receipt_id == receipt.id)
        .join(line, and_(line.id == item.po_item_id, line.po_id == receipt.po_id, line.sku_id == item.sku_id))
        .where(tuple_(receipt.po_id, item.sku_id, receipt.warehouse_id).in_(receiving), receipt.status == "posted")
        .group_by(receipt.po_id, item.sku_id, receipt.warehouse_id))}
    balances = {}
    if user.can_access_module("inventory"):
        pairs = [(sid, wid) for _, sid, wid in receiving]
        balances = {(b.sku_id, b.warehouse_id): b.available for b in db.scalars(
            select(InventoryBalance).where(tuple_(InventoryBalance.sku_id, InventoryBalance.warehouse_id).in_(pairs)))}
    results = []
    for draft, po, sku, log, scope in purchases:
        day = log.created_at.date()
        qty = ordered[po.id, sku.id]
        total, passed = received.get((po.id, sku.id, po.warehouse_id), (0, 0))
        current = balances.get((sku.id, po.warehouse_id))
        if (today - day).days < 3:
            status, note = "observing", "审批生效不足 3 天，继续观察收货与上架进度。"
        elif not total:
            status, note = "pending_receipt", "尚无已过账收货记录，暂不判断补货效果。"
        else:
            status, note = "comparable", "已收到货且生效满 3 天，可核对到货与质检进度。"
        deltas = [f"订购 {qty} 件，已收货 {total} 件，其中合格 {passed} 件。"]
        if current is not None:
            deltas.append(f"收货仓当前可用库存 {current} 件。")
        results.append(dict(
            domain="procurement", draft_id=draft.id, action_type=draft.action_type, title=draft.title,
            sku_code=sku.sku_code, **scope, approved_by=log.user_id, effective_date=day.isoformat(),
            executed_ref_id=draft.executed_ref_id, currency=po.currency, status=status,
            change_summary=f"生成采购单 {po.po_no}，订购 {qty} 件", observation_note=note, delta_notes=deltas,
            before_metrics={}, after_metrics=dict(po_no=po.po_no, po_status=po.status, ordered_qty=qty,
                                                  received_qty=total, passed_qty=passed, current_available=current),
            confounders=["受大促波动、退款变化、物流上架时效与同期其他批次影响，库存改善不等同于单次补货建议的独立收益。"],
        ))
    return results


def collect_copilot_effect_reviews(
    db: Session,
    user: UserContext,
    *,
    sku_code: str | None = None,
    store_id: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("复盘条数必须为 1 至 50 的整数")
    sku_code, store_id = _filters(user, sku_code, store_id)
    today = datetime.now(timezone.utc).date()
    items = []
    caveats = ["仅复盘当前授权范围内已审批执行的记录。同期指标变化不能证明某次操作带来的独立收益。"]
    with _read_only(db):
        if sku_code and not _global_stores(user) and not _listed(db, user, sku_code, store_id):
            raise PermissionError("该 SKU 不在授权店铺范围")
        if user.can_access_module("ads") and user.can_view_money:
            # Agent 05 has its own 30-draft scan cap and no limit keyword. Apply the caller cap after merging.
            reviews = collect_post_approval_reviews(db, user, store_id=store_id, sku_code=sku_code)
            caveats.append("广告复盘在最近 30 笔已执行广告草稿中按授权范围筛选。")
            for row in reviews:
                items.append(dict(**row, domain="ads", confounders=[
                    row["causality_caveat"], "归因滞后、大盘流量、竞品出价和同期促销都可能影响对比结果。",
                ]))
        if user.can_access_module("procurement") and user.can_view_money and user.can_view_cost:
            items.extend(_procurement_reviews(db, user, sku_code, store_id, limit, today))
    items.sort(key=lambda row: row["effective_date"], reverse=True)
    items = items[:limit]
    counts = {domain: sum(row["domain"] == domain for row in items) for domain in ("ads", "procurement")}
    return dict(as_of=today.isoformat(), counts=dict(total=len(items), **counts), caveats=caveats, items=items)
