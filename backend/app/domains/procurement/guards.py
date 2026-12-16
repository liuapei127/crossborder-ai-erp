"""Serialize changes to procurement commitments, including independent AI drafts."""
import json
from datetime import datetime, timezone

from sqlalchemy import select

from app.models.entities import AIActionDraft, PurchaseOrder, PurchaseOrderItem, SKU


class PlanConflict(ValueError):
    """The caller must review the current plan before trying again."""


def lock_skus(db, sku_ids):
    for sku_id in sorted(set(filter(None, sku_ids))):
        if not db.get(SKU, sku_id, with_for_update=True, populate_existing=True):
            raise ValueError("采购商品不存在")


def pending_ai(db, sku_ids):
    # Callers narrow by market only for explicitly scoped AI decisions.
    rows = db.scalars(select(AIActionDraft).where(
        AIActionDraft.action_type == "create_purchase_order",
        AIActionDraft.status == "pending_approval",
        AIActionDraft.expires_at >= datetime.now(timezone.utc),
    ).execution_options(populate_existing=True))
    for draft in rows:
        payload = json.loads(draft.payload_json)
        if payload.get("sku_id") in sku_ids:
            yield draft, payload


def check_manual_submission(db, sku_ids):
    lock_skus(db, sku_ids)
    if next(pending_ai(db, sku_ids), None):
        raise PlanConflict("同一商品已有待审补货草稿，请先复核或驳回后再提交人工采购单")


def check_manual_commitments(db, sku_id):
    pending = db.scalar(select(PurchaseOrder.id).join(PurchaseOrderItem).where(
        PurchaseOrderItem.sku_id == sku_id,
        PurchaseOrderItem.ordered_qty > PurchaseOrderItem.received_qty,
        PurchaseOrder.status == "submitted",
    ).limit(1))
    if pending:
        raise PlanConflict("同一商品有待审批人工采购单，请先核对后重新诊断")
