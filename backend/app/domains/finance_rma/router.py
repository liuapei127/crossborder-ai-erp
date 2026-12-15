from __future__ import annotations

"""
【财务与售后业务域】财务分析与售后逆向：
- SKU 贡献利润核算（按币种隔离，显式标注公式与未计入费用项）
- ReturnOrder 退货单与 Refund 退款记录
"""

from collections import Counter
import hashlib
import json
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.audit import write_audit_log
from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.domains.finance_rma import service
from app.domains.finance_rma.service import (
    DEMO_DATE, close_todos, commit, document, fields, handoff, new_id, number, receipt, visible,
)
from app.domains.inventory.service import post_return_inbound
from app.models.entities import (
    AuditLog, CommercialInvoice, CustomerTicket, ExchangeRateVersion, FinancialTransaction, InventoryTransaction,
    PaymentRequest, ProductReview, PurchaseOrder, Refund, ReturnOrder, SalesOrder, SettlementBatch,
    SKU, Store, Supplier, Warehouse, utcnow,
)

router = APIRouter(prefix="/api/finance-rma", tags=["财务分析与售后逆向"])
DISCLAIMER = "本地模拟凭证，不代表真实税务或海关申报"


def scoped_user(user: UserContext = Depends(get_current_user)):
    try:
        yield user
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(409, "单据或幂等键冲突，请核对后重试") from exc


DB = Annotated[Session, Depends(get_db)]
Actor = Annotated[UserContext, Depends(scoped_user)]


def cost_viewer(user: Actor):
    if not user.can_view_cost:
        raise HTTPException(403, "当前岗位无权查看成本及财务数据")
    return user


CostViewer = Annotated[UserContext, Depends(cost_viewer)]
Money = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class OrderSelection(Input):
    order_id: str
    sku_id: str | None = None
    sku_code: str | None = None
    order_item_id: str | None = None


class ReturnApplication(OrderSelection):
    warehouse_id: str | None = None
    requested_qty: int = Field(strict=True, gt=0)
    reason_category: str = Field(default="unclassified", min_length=1, max_length=48)
    customer_comment: str = ""


class Inspection(Input):
    sellable_qty: int = Field(default=0, strict=True)
    damaged_qty: int = Field(default=0, strict=True)
    request_key: str = Field(default_factory=lambda: new_id("qc"), min_length=1, max_length=71)


class RefundApplication(OrderSelection):
    refund_type: Literal["return_refund", "refund_only_exception", "cancel_refund"] = "return_refund"
    policy_code: str = ""
    proof: str = Field(default="", max_length=120)
    return_id: str | None = None
    amount: Money
    currency: Currency | None = None
    reason: str = ""
    request_key: str = Field(min_length=1, max_length=80)


class ReturnReject(Input):
    reason: str = Field(min_length=1, max_length=255)


class ReturnTracking(Input):
    carrier: str = Field(min_length=1, max_length=64)
    tracking_no: str = Field(min_length=1, max_length=80)


class Decision(Input):
    approved: bool = Field(strict=True)


class BindOrder(Input):
    order_id: str


class PaymentApplication(Input):
    purpose: Literal["purchase", "advance", "other"] = "purchase"
    po_id: str | None = None
    supplier_id: str | None = None
    amount: Money
    currency: Currency | None = None
    note: str = ""


class Payment(Input):
    additional_ids: list[str] = Field(default_factory=list, max_length=49)
    total_amount: Money | None = None
    payment_ref: str = Field(min_length=1, max_length=80)


class InvoiceTransition(Input):
    status: Literal["confirmed", "voided", "confirm", "void"] = Field(
        validation_alias=AliasChoices("status", "target_status", "action"))


class Rate(Input):
    base_currency: Currency
    quote_currency: Currency
    rate: Decimal = Field(gt=0, max_digits=18, decimal_places=8)
    effective_from: date


def require_status(row, *allowed):
    if row.status not in allowed:
        raise HTTPException(400, f"当前状态 {row.status} 不允许此操作")


def can_apply(user: UserContext) -> bool:
    return user.can_do_action("refund") or user.can_do_action("ops")


def require_applicant(user):
    if not can_apply(user):
        raise PermissionError("当前岗位无权申请退货或退款")


def compute_profit_breakdown(
    db: Session,
    *,
    user: UserContext,
    days: int = 7,
    sku_code: str | None = None,
) -> dict:
    max_date = db.execute(select(func.max(FinancialTransaction.txn_date))).scalar() or date(2026, 12, 11)
    recent_start = max_date - timedelta(days=days - 1)
    prev_start = recent_start - timedelta(days=days)
    prev_end = recent_start - timedelta(days=1)

    skus = {k.id: k for k in db.execute(select(SKU)).scalars().all()}
    target_sku_id = None
    if sku_code:
        matched = next((k for k in skus.values() if k.sku_code == sku_code), None)
        if not matched:
            raise ValueError(f"未找到 SKU: {sku_code}")
        target_sku_id = matched.id

    def _agg(start_d: date, end_d: date) -> dict[tuple[str, str, str], dict[str, float]]:
        stmt = (
            select(
                FinancialTransaction.store_id,
                FinancialTransaction.sku_id,
                FinancialTransaction.currency,
                FinancialTransaction.txn_type,
                func.sum(FinancialTransaction.amount).label("amt"),
            )
            .where(FinancialTransaction.txn_date >= start_d, FinancialTransaction.txn_date <= end_d)
            .group_by(
                FinancialTransaction.store_id,
                FinancialTransaction.sku_id,
                FinancialTransaction.currency,
                FinancialTransaction.txn_type,
            )
        )
        if target_sku_id:
            stmt = stmt.where(FinancialTransaction.sku_id == target_sku_id)

        result: dict[tuple[str, str, str], dict[str, float]] = {}
        for row in db.execute(stmt).all():
            if not user.can_access_store(row.store_id):
                continue
            key = (row.store_id, row.sku_id, row.currency)
            bucket = result.setdefault(
                key,
                {"revenue": 0.0, "cogs": 0.0, "platform_fee": 0.0, "ad_spend": 0.0, "refund": 0.0},
            )
            bucket[row.txn_type] = round(float(row.amt or 0), 2)
        return result

    recent_map = _agg(recent_start, max_date)
    prev_map = _agg(prev_start, prev_end)

    items = []
    totals_by_currency: dict[str, dict[str, float]] = {}
    for key in sorted(set(recent_map.keys()) | set(prev_map.keys())):
        store_id, sku_id, currency = key
        cur = recent_map.get(key, {"revenue": 0.0, "cogs": 0.0, "platform_fee": 0.0, "ad_spend": 0.0, "refund": 0.0})
        prv = prev_map.get(key, {"revenue": 0.0, "cogs": 0.0, "platform_fee": 0.0, "ad_spend": 0.0, "refund": 0.0})
        cur_profit = round(cur["revenue"] - cur["cogs"] - cur["platform_fee"] - cur["ad_spend"] - cur["refund"], 2)
        prv_profit = round(prv["revenue"] - prv["cogs"] - prv["platform_fee"] - prv["ad_spend"] - prv["refund"], 2)
        margin_pct = round((cur_profit / cur["revenue"]) * 100, 2) if cur["revenue"] > 0 else 0.0

        sku_obj = skus.get(sku_id)
        items.append({
            "store_id": store_id,
            "sku_id": sku_id,
            "sku_code": sku_obj.sku_code if sku_obj else sku_id,
            "sku_title": sku_obj.title if sku_obj else sku_id,
            "currency": currency,
            "revenue": cur["revenue"],
            "cogs": cur["cogs"],
            "platform_fee": cur["platform_fee"],
            "ad_spend": cur["ad_spend"],
            "refund": cur["refund"],
            "contribution_profit": cur_profit,
            "contribution_margin_pct": margin_pct,
            "prev_contribution_profit": prv_profit,
            "profit_delta": round(cur_profit - prv_profit, 2),
            "ad_spend_delta": round(cur["ad_spend"] - prv["ad_spend"], 2),
            "refund_delta": round(cur["refund"] - prv["refund"], 2),
            "revenue_delta": round(cur["revenue"] - prv["revenue"], 2),
        })

        ct = totals_by_currency.setdefault(
            currency,
            {"revenue": 0.0, "cogs": 0.0, "platform_fee": 0.0, "ad_spend": 0.0, "refund": 0.0, "contribution_profit": 0.0},
        )
        for k in ("revenue", "cogs", "platform_fee", "ad_spend", "refund"):
            ct[k] = round(ct[k] + cur[k], 2)
        ct["contribution_profit"] = round(ct["contribution_profit"] + cur_profit, 2)

    return {
        "demo": True,
        "recent_range": f"{recent_start.isoformat()} ~ {max_date.isoformat()}",
        "prev_range": f"{prev_start.isoformat()} ~ {prev_end.isoformat()}",
        "formula": "贡献利润 = 销售净收入 - COGS - 平台费用 - 广告费用 - 退款",
        "excluded_items": ["头程物流费", "FBA 长期仓储费", "公司管理与人工费", "税费与汇兑损益"],
        "notice": "贡献利润不等于最终净利润；不同币种（如 USD 与 GBP）严格分币种汇总，不可直接相加。",
        "totals_by_currency": totals_by_currency,
        "items": items,
    }


@router.get("/profit")
def api_profit_breakdown(
    user: CostViewer,
    days: int = Query(default=7, ge=1, le=30),
    sku_code: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    try:
        return compute_profit_breakdown(db, user=user, days=days, sku_code=sku_code)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/returns")
def list_returns(
    sku_code: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    skus = {k.id: k.sku_code for k in db.execute(select(SKU)).scalars().all()}
    rows = db.execute(select(ReturnOrder).order_by(desc(ReturnOrder.requested_at))).scalars().all()
    items = []
    for r in rows:
        if not user.can_access_store(r.store_id):
            continue
        code = skus.get(r.sku_id, r.sku_id)
        if sku_code and code != sku_code:
            continue
        items.append({
            "id": r.id,
            "return_no": r.return_no,
            "order_id": r.order_id,
            "store_id": r.store_id,
            "sku_id": r.sku_id,
            "sku_code": code,
            "requested_qty": r.requested_qty,
            "received_qty": r.received_qty,
            "warehouse_id": r.warehouse_id,
            "hold_qty": r.hold_qty,
            "authorized_by": r.authorized_by,
            "qc_by": r.qc_by,
            "qc_sellable_qty": r.qc_sellable_qty,
            "qc_damaged_qty": r.qc_damaged_qty,
            "reason_category": r.reason_category,
            "customer_comment": r.customer_comment,
            "return_carrier": r.return_carrier,
            "return_tracking_no": r.return_tracking_no,
            "reject_reason": r.reject_reason,
            "status": r.status,
            "requested_at": r.requested_at.isoformat(),
        })
    result = {"demo": True, "items": items}
    if can_apply(user):
        # A return can predate the sales page. Always resolve its original order by ID.
        ids = {r["order_id"] for r in items}
        orders = db.scalars(visible(select(SalesOrder), SalesOrder, user).where(
            SalesOrder.id.in_(ids)).options(selectinload(SalesOrder.items)))
        codes = dict(db.execute(select(Store.id, Store.store_code)).all())
        result["orders"] = [dict(id=o.id, order_no=o.order_no, store_id=o.store_id,
                                 store_code=codes[o.store_id], status=o.status,
                                 total_amount=service.paid_amount(o), currency=o.currency) for o in orders]
    return result


SUPPLEMENT_STATUSES = ("requested", "approved")


def _refund_list_details(refund: Refund, user: UserContext) -> dict:
    details = service.refund_details(refund)
    details["can_supplement_evidence"] = (
        details.get("evidence_complete") is False and refund.status in SUPPLEMENT_STATUSES and can_apply(user)
    )
    return details


@router.get("/refunds")
def list_refunds(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    skus = {k.id: k.sku_code for k in db.execute(select(SKU)).scalars().all()}
    rows = db.execute(select(Refund).order_by(desc(Refund.created_at))).scalars().all()
    return {
        "demo": True,
        "policies": service.REFUND_POLICIES,
        "items": [
            {
                "id": r.id,
                "refund_no": r.refund_no,
                "sku_id": r.sku_id,
                "refund_type": r.refund_type,
                **_refund_list_details(r, user),
                "approved_by": r.approved_by,
                "confirmed_by": r.confirmed_by,
                "order_id": r.order_id,
                "return_id": r.return_id,
                "sku_code": skus.get(r.sku_id, r.sku_id),
                "store_id": r.store_id,
                "amount": float(r.amount),
                "currency": r.currency,
                "status": r.status,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
            if user.can_access_store(r.store_id)
        ],
    }


@router.get("/orders/{order_id}/refundable-summary")
def refundable_summary(order_id: str, db: DB, user: Actor):
    order = document(db, SalesOrder, order_id, user)
    return {**service.refundable_summary(db, order), "store_code": db.get(Store, order.store_id).store_code}


@router.post("/returns")
def create_return(payload: ReturnApplication, db: DB, user: Actor):
    require_applicant(user)
    order = document(db, SalesOrder, payload.order_id, user, lock=True)
    if order.status not in service.PAID or not any(line.shipped_qty for line in order.items):
        raise HTTPException(400, "未发货订单禁止发起退货")
    sku_id, available = service.select_sku(service.refundable_summary(db, order), payload)
    if payload.requested_qty > available:
        raise HTTPException(400, f"超出可退数量，最多可退 {available} 件")
    warehouse_id = payload.warehouse_id or "wh-sz-cn"
    user.require_warehouse_access(warehouse_id)
    if not db.get(Warehouse, warehouse_id):
        raise HTTPException(400, "退货仓库不存在")
    ret = ReturnOrder(id=new_id("ret"), return_no=number("RMA"), warehouse_id=warehouse_id,
                      order_id=order.id, store_id=order.store_id, sku_id=sku_id,
                      requested_qty=payload.requested_qty, reason_category=payload.reason_category,
                      customer_comment=payload.customer_comment, status="requested")
    db.add(ret)
    return commit(db, user, ret, "rma.return.request", return_id=ret.id)


@router.post("/returns/{return_id}/authorize")
def authorize_return(return_id: str, db: DB, user: Actor):
    user.require_action("ops")
    ret = document(db, ReturnOrder, return_id, user, number_field=ReturnOrder.return_no, lock=True)
    require_status(ret, "requested")
    ret.status, ret.authorized_by = "authorized", user.user_id
    handoff(db, user, ret, "warehouse", "inventory", f"{ret.return_no} 退货待质检", warehouse_id=ret.warehouse_id)
    return commit(db, user, ret, "rma.return.authorize")


@router.post("/returns/{return_id}/reject")
def reject_return(return_id: str, payload: ReturnReject, db: DB, user: Actor):
    user.require_action("ops")
    ret = document(db, ReturnOrder, return_id, user, number_field=ReturnOrder.return_no, lock=True)
    require_status(ret, "requested")
    ret.status = "rejected"
    ret.reject_reason = payload.reason.strip()
    close_todos(db, ret.id, ret.return_no)
    return commit(db, user, ret, "rma.return.reject")


@router.post("/returns/{return_id}/tracking")
def update_return_tracking(return_id: str, payload: ReturnTracking, db: DB, user: Actor):
    user.require_action("ops")
    ret = document(db, ReturnOrder, return_id, user, number_field=ReturnOrder.return_no, lock=True)
    require_status(ret, "authorized", "received")
    ret.return_carrier = payload.carrier.strip()
    ret.return_tracking_no = payload.tracking_no.strip()
    return commit(db, user, ret, "rma.return.tracking")


@router.post("/returns/{return_id}/qc-receive")
def qc_receive(return_id: str, payload: Inspection, db: DB, user: Actor):
    user.require_roles(("warehouse", "admin"))
    user.require_action("stock")
    ret = document(db, ReturnOrder, return_id, user, number_field=ReturnOrder.return_no, lock=True)
    user.require_warehouse_access(ret.warehouse_id)
    total = payload.sellable_qty + payload.damaged_qty
    if total <= 0 or min(payload.sellable_qty, payload.damaged_qty) < 0:
        raise HTTPException(400, "良品和次品数量不得为负，退货入库数量合计必须大于 0")
    keys = [f"{payload.request_key}:{kind}" for kind in ("sellable", "damaged", "hold")]
    prior = list(db.scalars(select(InventoryTransaction).where(InventoryTransaction.request_key.in_(keys))))
    if prior:
        quantities = {txn.request_key: txn.qty_delta for txn in prior}
        if (any(txn.ref_type != "return_order" or txn.ref_id != ret.return_no or txn.sku_id != ret.sku_id
                or txn.warehouse_id != ret.warehouse_id for txn in prior)
                or [quantities.get(key, 0) for key in keys] != [payload.sellable_qty, payload.damaged_qty, 0]):
            raise HTTPException(400, "质检幂等键已用于其他入库或数量")
        return receipt(ret, idempotent_replay=True)
    require_status(ret, "authorized", "received")
    if total > ret.requested_qty - ret.received_qty:
        raise HTTPException(400, f"超出待收数量，最多可收 {ret.requested_qty - ret.received_qty} 件")
    _, balance, replay = post_return_inbound(
        db, user=user, sku_id=ret.sku_id, warehouse_id=ret.warehouse_id, ref_id=ret.return_no,
        sellable_qty=payload.sellable_qty, damaged_qty=payload.damaged_qty, request_key=payload.request_key,
    )
    if replay:
        raise HTTPException(409, "质检幂等键已使用")
    ret.received_qty += total
    ret.qc_sellable_qty += payload.sellable_qty
    ret.qc_damaged_qty += payload.damaged_qty
    ret.status, ret.qc_by = "received", user.user_id
    service.sync_return_tasks(db, user, ret)
    return commit(db, user, ret, "rma.return.qc_receive", idempotent_replay=False, available=balance.available)


def _request_signature(payload: RefundApplication, order: SalesOrder):
    # Store a stable fingerprint on the original request, unaffected by later evidence supplements.
    fields = payload.model_dump(mode="json", exclude={"request_key"})
    fields.update(amount=f"{payload.amount:.2f}", currency=payload.currency or order.currency)
    encoded = json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()
    return "status=requested sha256=" + hashlib.sha256(encoded).hexdigest()


def _check_replay(db, order, payload, prior, signature):
    original = db.scalar(select(AuditLog.detail).where(
        AuditLog.action == "rma.refund.request", AuditLog.resource_id == prior.id))
    if original and "sha256=" in original:
        same = signature == original
    else:
        # Historical applications have no request fingerprint. Match all recoverable fields.
        details = service.refund_details(prior)
        same = (prior.order_id == order.id and prior.amount == payload.amount
                and prior.refund_type == payload.refund_type and prior.return_id == payload.return_id
                and prior.currency == (payload.currency or order.currency)
                and (not payload.sku_id or payload.sku_id == prior.sku_id)
                and not payload.order_item_id and not payload.sku_code
                and (details.get("reason") or "") == payload.reason
                and details.get("policy_code", "") == payload.policy_code
                and details.get("proof", "") == payload.proof)
    if not same:
        raise HTTPException(409, "同一退款编号的订单、金额、明细或凭证已变化，请核对原单")


@router.post("/refunds")
def request_refund(payload: RefundApplication, db: DB, user: Actor):
    require_applicant(user)
    order = document(db, SalesOrder, payload.order_id, user, lock=True)
    signature = _request_signature(payload, order)
    prior = db.scalar(select(Refund).where(Refund.request_key == payload.request_key))
    if prior:
        user.require_store_access(prior.store_id)
        _check_replay(db, order, payload, prior, signature)
        return receipt(prior, refund_id=prior.id, idempotent_replay=True)
    reason = payload.reason
    if payload.refund_type == "refund_only_exception":
        try:
            evidence = service.RefundEvidence(policy_code=payload.policy_code, proof=payload.proof, reason=reason)
        except ValidationError as exc:
            raise HTTPException(400, "例外仅退款须选择有效政策、提供凭证并填写理由") from exc
        reason = evidence.model_dump_json()
    if payload.refund_type != "return_refund" and payload.return_id:
        raise HTTPException(400, "此退款类型不能关联退货单")

    ret = None
    if payload.refund_type == "return_refund":
        if not payload.return_id:
            raise HTTPException(400, "普通退货退款必须关联退货单")
        ret = document(db, ReturnOrder, payload.return_id, user, number_field=ReturnOrder.return_no, lock=True)
        if ret.order_id != order.id or ret.store_id != order.store_id:
            raise HTTPException(400, "退货单与原订单不匹配")
        if ret.status != "received" or not service.inspected_qty(ret):
            raise HTTPException(400, "普通退货未收货质检入库前禁止申请退款")
    if payload.currency and payload.currency != order.currency:
        raise HTTPException(400, "退款币种与原订单不一致")
    summary = service.refundable_summary(db, order)
    if payload.refund_type == "cancel_refund":
        if (order.status != "paid" or not order.items or any(i.shipped_qty for i in order.items)
                or not reason or payload.amount != summary["paid_amount"] or summary["pending_hold_amount"]
                or summary["refunded_amount"] or payload.sku_id or payload.sku_code or payload.order_item_id):
            raise HTTPException(400, "取消退款仅适用于已付款且未发货的整单，须填写原因并按原实收全额申请")
        order.status = "cancel_pending"
        sku_id = order.items[0].sku_id  # The refund header has a required SKU. Posting uses every order line.
    else:
        sku_id, _ = service.select_sku(summary, payload, ret.sku_id if ret else None)
        if payload.refund_type == "refund_only_exception":
            service.require_shipped_exception(order, sku_id)
    remaining = summary["remaining_refundable"]
    if ret and payload.amount > summary["return_limits"].get(ret.id, service.ZERO):
        raise HTTPException(400, "退款超过本退货单已质检可退金额，待检部分须先复检")
    if payload.amount > remaining:
        raise HTTPException(400, f"超出可退余额 {order.currency} {payload.amount - remaining:.2f}，"
                                 f"最多可退 {order.currency} {remaining:.2f}")
    refund = Refund(id=new_id("rf"), refund_no=number("RF"), order_id=order.id, store_id=order.store_id,
                    return_id=ret.id if ret else None, sku_id=sku_id, currency=order.currency,
                    amount=payload.amount, refund_type=payload.refund_type, reason=reason,
                    request_key=payload.request_key, status="requested")
    db.add(refund)
    if ret:
        close_todos(db, ret.id, ret.return_no, role="finance")
    label = "整单取消退款" if refund.refund_type == "cancel_refund" else "退款"
    handoff(db, user, refund, "finance", "rma", f"{refund.refund_no} {label}待审核及确认")
    return commit(db, user, refund, "rma.refund.request", audit_detail=signature,
                  refund_id=refund.id, idempotent_replay=False)


@router.post("/refunds/{refund_id}/evidence")
def supplement_evidence(refund_id: str, payload: service.RefundEvidence, db: DB, user: Actor):
    require_applicant(user)
    refund = document(db, Refund, refund_id, user, number_field=Refund.refund_no, lock=True)
    require_status(refund, *SUPPLEMENT_STATUSES)
    service.supplement_refund_evidence(db, user, refund, payload)
    return commit(db, user, refund, "rma.refund.evidence")


@router.post("/refunds/{refund_id}/decide")
def decide_refund(refund_id: str, payload: Decision, db: DB, user: Actor):
    if not user.can_do_action("refund"):
        user.require_action("final")
    refund = document(db, Refund, refund_id, user, number_field=Refund.refund_no, lock=True)
    require_status(refund, "requested")
    if refund.refund_type == "cancel_refund":
        order = service.cancellation_order(db, user, refund)
        if not payload.approved:
            order.status = "paid"
    if payload.approved:
        if refund.refund_type == "return_refund":
            service.require_inspected_refund(db, user, refund)
        if refund.refund_type == "refund_only_exception":
            service.require_shipped_exception(document(db, SalesOrder, refund.order_id, user, lock=True), refund.sku_id)
        service.refund_details(refund, require_evidence=True)
        refund.status, refund.approved_by = "approved", user.user_id
    else:
        refund.status = "rejected"
        close_todos(db, refund.id, refund.refund_no)
    return commit(db, user, refund, "rma.refund.decide")


@router.post("/refunds/{refund_id}/confirm")
def confirm_refund(refund_id: str, db: DB, user: Actor):
    user.require_action("refund")
    refund = document(db, Refund, refund_id, user, number_field=Refund.refund_no, lock=True)
    require_status(refund, "approved", "refunded")
    if refund.status == "refunded":
        return receipt(refund, idempotent_replay=True)
    details = service.refund_details(refund, require_evidence=True)
    lines = [(refund.sku_id, refund.amount)]
    if refund.refund_type == "cancel_refund":
        order = service.cancellation_order(db, user, refund)
        order.status = "cancelled"
        close_todos(db, order.order_no, order.id)
        lines = [(i.sku_id, i.unit_price * i.ordered_qty) for i in order.items if i.unit_price > 0]
    elif refund.refund_type == "refund_only_exception":
        service.require_shipped_exception(document(db, SalesOrder, refund.order_id, user, lock=True), refund.sku_id)
    elif refund.refund_type == "return_refund":
        service.require_inspected_refund(db, user, refund)
    refund.status, refund.confirmed_by = "refunded", user.user_id
    for sku_id, amount in lines:
        db.add(FinancialTransaction(id=new_id("ft"), txn_type="refund", store_id=refund.store_id,
                                    sku_id=sku_id, ref_type="refund", ref_id=refund.id,
                                    amount=amount, currency=refund.currency, txn_date=DEMO_DATE))
    service.record_cash_entry(
        db, user=user, direction="outflow", category="customer_refund", amount=refund.amount,
        currency=refund.currency, ref_type="refund", ref_id=refund.refund_no,
        store_id=refund.store_id, note=details["reason"],
    )
    close_todos(db, refund.id, refund.refund_no)
    return commit(db, user, refund, "rma.refund.confirm", idempotent_replay=False)


@router.get("/tickets")
def tickets(db: DB, user: Actor):
    stmt = visible(select(CustomerTicket), CustomerTicket, user).order_by(CustomerTicket.created_at.desc())
    return {"demo": True, "items": [fields(row) for row in db.scalars(stmt)]}


class InboxMessage(Input):
    store_id: str
    subject: str = Field(min_length=1, max_length=200)
    customer_message: str = Field(min_length=1, max_length=3000)
    kind: Literal["mail", "feedback"] = "mail"


class ReplyDraft(Input):
    text: str = Field(min_length=1, max_length=3000)


@router.post("/tickets")
def receive_ticket(payload: InboxMessage, db: DB, user: Actor):
    """只在当前演示库模拟来信，不向买家发送消息。"""
    user.require_action("ops")
    user.require_store_access(payload.store_id)
    if db.get(Store, payload.store_id) is None:
        raise HTTPException(404, "店铺不存在")
    row = CustomerTicket(
        id=new_id("ticket"), ticket_no=number("TKT-FB" if payload.kind == "feedback" else "TKT"),
        store_id=payload.store_id, subject=payload.subject, customer_message=payload.customer_message,
        status="evidence_pending",
    )
    db.add(row)
    db.flush()
    return commit(db, user, row, "rma.ticket.receive")


@router.post("/tickets/{ticket_id}/reply-draft")
def save_reply(ticket_id: str, payload: ReplyDraft, db: DB, user: Actor):
    user.require_action("ops")
    ticket = document(db, CustomerTicket, ticket_id, user, number_field=CustomerTicket.ticket_no, lock=True)
    if ticket.status == "resolved":
        raise HTTPException(409, "已办结的工单不可修改回复")
    ticket.ai_reply_draft = payload.text
    return commit(db, user, ticket, "rma.ticket.reply_draft")


@router.post("/tickets/{ticket_id}/bind-order")
def bind_order(ticket_id: str, payload: BindOrder, db: DB, user: Actor):
    user.require_action("ops")
    ticket = document(db, CustomerTicket, ticket_id, user, number_field=CustomerTicket.ticket_no, lock=True)
    order = document(db, SalesOrder, payload.order_id, user)
    if ticket.store_id != order.store_id:
        raise HTTPException(400, "工单和订单必须属于同一店铺")
    if ticket.order_id or ticket.status == "resolved":
        raise HTTPException(400, "工单已绑定或已解决")
    ticket.order_id, ticket.status = order.id, "open"
    if len(order.items) == 1:
        ticket.sku_code = db.get(SKU, order.items[0].sku_id).sku_code
    return commit(db, user, ticket, "rma.ticket.bind_order")


@router.post("/tickets/{ticket_id}/resolve")
def resolve_ticket(ticket_id: str, db: DB, user: Actor):
    user.require_action("ops")
    ticket = document(db, CustomerTicket, ticket_id, user, number_field=CustomerTicket.ticket_no, lock=True)
    ticket.status = "resolved"
    close_todos(db, ticket.id, ticket.ticket_no)
    return commit(db, user, ticket, "rma.ticket.resolve")


@router.get("/reviews")
def reviews(db: DB, user: Actor):
    stmt = select(ProductReview, SKU.sku_code).join(SKU).order_by(ProductReview.created_at.desc())
    return {"demo": True, "items": [{**fields(row), "sku_code": code}
                                    for row, code in db.execute(stmt) if user.can_access_store(row.store_id)]}


@router.get("/aftersales-overview")
def aftersales_overview(db: DB, user: Actor):
    returns = list(db.scalars(visible(select(ReturnOrder), ReturnOrder, user)))
    ticket_status = Counter(db.scalars(visible(select(CustomerTicket.status), CustomerTicket, user)))
    return_status = Counter(ret.status for ret in returns)
    return {"demo": True, "reason_counts": Counter(ret.reason_category for ret in returns),
            "ticket_status_counts": ticket_status, "return_status_counts": return_status,
            "status_counts": ticket_status + return_status}


@router.get("/order-profits")
def order_profits(db: DB, user: CostViewer):
    return service.order_profits(db, user)


@router.get("/settlements")
def settlements(db: DB, user: CostViewer):
    stmt = visible(select(SettlementBatch), SettlementBatch, user).order_by(SettlementBatch.updated_at.desc())
    return {"demo": True, "items": [fields(row) for row in db.scalars(stmt)]}


@router.post("/settlements/{batch_id}/confirm")
def confirm_settlement(batch_id: str, db: DB, user: CostViewer):
    batch, replay = service.settle_batch(db, user, batch_id)
    return receipt(batch, idempotent_replay=replay)


def _po_limit(po):
    if po.status not in ("approved", "partially_received", "received", "closed"):
        raise HTTPException(400, "采购单须已批准，已取消、草稿、驳回或待审批单不可请款或付款")
    return sum((i.unit_cost * (i.received_qty if po.status == "closed" else i.ordered_qty)
                for i in po.items), service.ZERO)


def _committed(db, po_id):
    return db.scalar(select(func.sum(PaymentRequest.amount)).where(
        PaymentRequest.po_id == po_id, PaymentRequest.status != "rejected")) or service.ZERO


def _check_payable(db, user, req):
    if not req.po_id:
        if not req.note.startswith(("独立预付款：", "其他独立款：")):
            raise HTTPException(400, "未关联采购单的历史请款请驳回后按用途重新提交")
        return
    po = document(db, PurchaseOrder, req.po_id, user, lock=True)
    user.require_warehouse_access(po.warehouse_id)
    if req.currency != po.currency or req.supplier_id != po.supplier_id:
        raise HTTPException(400, "采购单的供应商或币种已变化")
    if _committed(db, po.id) > _po_limit(po):
        raise HTTPException(400, "累计请款超过当前采购单可付金额，请重新核对")


@router.get("/payment-requests")
def payment_requests(db: DB, user: CostViewer):
    stmt = (select(PaymentRequest, Supplier, PurchaseOrder.po_no).join_from(PaymentRequest, Supplier)
            .outerjoin(PurchaseOrder, PurchaseOrder.id == PaymentRequest.po_id)
            .order_by(PaymentRequest.created_at.desc()))
    items = [{**fields(req), "supplier_name": supplier.name, "supplier_code": supplier.code, "po_no": po_no}
             for req, supplier, po_no in db.execute(stmt)]
    result = {"demo": True, "items": items}
    if user.can_do_action("refund"):
        orders = db.scalars(select(PurchaseOrder).where(PurchaseOrder.status.in_(
            ("approved", "partially_received", "received", "closed"))).order_by(PurchaseOrder.order_date.desc()))
        reserved = dict(db.execute(select(PaymentRequest.po_id, func.sum(PaymentRequest.amount)).where(
            PaymentRequest.status != "rejected").group_by(PaymentRequest.po_id)).all())
        result["payable_orders"] = [
            dict(id=p.id, po_no=p.po_no, supplier_id=p.supplier_id, currency=p.currency, remaining=amount)
            for p in orders if user.can_access_warehouse(p.warehouse_id)
            and (amount := _po_limit(p) - reserved.get(p.id, service.ZERO)) > 0]
    return result


@router.post("/payment-requests")
def request_payment(payload: PaymentApplication, db: DB, user: CostViewer):
    user.require_action("refund")
    if (payload.purpose == "purchase") != bool(payload.po_id):
        raise HTTPException(400, "采购请款必须选择采购单，独立款项请单独选择用途")
    note = payload.note
    if not payload.po_id:
        if not note:
            raise HTTPException(400, "独立请款必须填写用途说明")
        note = ("独立预付款：" if payload.purpose == "advance" else "其他独立款：") + note
    po = document(db, PurchaseOrder, payload.po_id, user, lock=True) if payload.po_id else None
    if po:
        user.require_warehouse_access(po.warehouse_id)
        if payload.supplier_id and payload.supplier_id != po.supplier_id:
            raise HTTPException(400, "供应商与采购单不一致")
        if payload.currency and payload.currency != po.currency:
            raise HTTPException(400, "请款币种与采购单不一致")
        po_total = _po_limit(po)
        already_requested = _committed(db, po.id)
        if already_requested + payload.amount > po_total:
            remaining_payable = max(Decimal("0.00"), po_total - already_requested)
            raise HTTPException(
                400,
                f"超出采购单可请款余额，PO总额 {po.currency} {po_total:.2f}，"
                f"已请款 {already_requested:.2f}，本次最多可请款 {remaining_payable:.2f}",
            )
    supplier_id = po.supplier_id if po else payload.supplier_id
    if not supplier_id:
        raise HTTPException(400, "请指定供应商或采购单")
    supplier = document(db, Supplier, supplier_id, user)
    if not po and supplier.status != "active":
        raise HTTPException(400, "已停用供应商不能发起独立请款")
    req = PaymentRequest(id=new_id("ap"), req_no=number("REQ"), po_id=payload.po_id, supplier_id=supplier.id,
                         amount=payload.amount, currency=po.currency if po else payload.currency or supplier.currency,
                         status="pending_approval", requested_by=user.user_id, note=note)
    db.add(req)
    handoff(db, user, req, "approver", "finance", f"{req.req_no} {supplier.name} 请款待终审")
    return commit(db, user, req, "finance.payment.request", req_id=req.id)


@router.post("/payment-requests/{req_id}/approve")
def approve_payment(req_id: str, payload: Decision, db: DB, user: CostViewer):
    user.require_action("final")
    req = document(db, PaymentRequest, req_id, user, number_field=PaymentRequest.req_no, lock=True)
    require_status(req, "pending_approval")
    close_todos(db, req.id, req.req_no, role="approver")
    if payload.approved:
        _check_payable(db, user, req)
        req.status, req.approved_by, req.approved_at = "approved_pending_payment", user.user_id, utcnow()
        handoff(db, user, req, "finance", "finance", f"{req.req_no} 终审通过，待登记付款")
    else:
        req.status = "rejected"
    return commit(db, user, req, "finance.payment.approve")


@router.post("/payment-requests/{req_id}/pay")
def pay(req_id: str, payload: Payment, db: DB, user: CostViewer):
    try:
        user.require_action("refund")
    except PermissionError as exc:
        raise HTTPException(403, "审批与付款职责分离，请由财务专员登记付款") from exc
    ids = [req_id, *payload.additional_ids]
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "请款单不能重复选择")
    rows = [document(db, PaymentRequest, key, user, number_field=PaymentRequest.req_no, lock=True)
            for key in sorted(ids)]
    if len({r.id for r in rows}) != len(rows) or len({(r.supplier_id, r.currency) for r in rows}) != 1:
        raise HTTPException(400, "合并付款须为同一供应商、同一币种的不同请款单")
    total = sum((r.amount for r in rows), service.ZERO)
    if (len(rows) > 1 or payload.total_amount is not None) and payload.total_amount != total:
        raise HTTPException(400, "银行回执金额与所选请款合计不符")
    for row in sorted(rows, key=lambda r: r.po_id or ""):
        require_status(row, "approved_pending_payment")
        _check_payable(db, user, row)
    ref = payload.payment_ref
    if db.scalar(select(PaymentRequest.id).where(func.lower(func.trim(PaymentRequest.payment_ref)) == ref.lower())):
        raise HTTPException(409, "此银行回执已登记，请核对原付款")
    req = rows[sorted(ids).index(req_id)]
    supplier = db.get(Supplier, req.supplier_id)
    for row in rows:
        row.status, row.paid_by, row.paid_at = "paid", user.user_id, utcnow()
        row.payment_ref = ref
        close_todos(db, row.id, row.req_no, role="finance")
        if row.id != req.id:
            write_audit_log(db, user_id=user.user_id, action="finance.payment.pay", resource_type=row.__tablename__,
                            resource_id=row.id, detail=f"合并付款 {req.req_no}")
    service.record_cash_entry(
        db, user=user, direction="outflow", category="supplier_payment", amount=total,
        currency=req.currency, ref_type="payment_request", ref_id=req.req_no,
        counterparty=supplier.name if supplier else req.supplier_id, payment_ref=ref,
        note=req.note if len(rows) == 1 else "合并付款 " + "、".join(r.req_no for r in rows),
    )
    return commit(db, user, req, "finance.payment.pay", paid_total=total, paid_count=len(rows))


@router.get("/ledger")
def ledger(db: DB, user: CostViewer):
    return service.ledger(db, user)


@router.get("/cash-ledger")
def get_cash_ledger(
    db: DB,
    user: CostViewer,
    direction: Literal["inflow", "outflow"] | None = Query(default=None),
    category: str | None = Query(default=None),
    currency: str | None = Query(default=None),
):
    return service.cash_ledger(db, user, direction=direction, category=category, currency=currency)


@router.get("/invoices")
def invoices(db: DB, user: CostViewer):
    stmt = visible(select(CommercialInvoice), CommercialInvoice, user).order_by(CommercialInvoice.created_at.desc())
    return {"demo": True, "disclaimer": DISCLAIMER, "items": [fields(row) for row in db.scalars(stmt)]}


@router.post("/invoices")
def draft_invoice(payload: BindOrder, db: DB, user: CostViewer):
    user.require_action("refund")
    order = document(db, SalesOrder, payload.order_id, user)
    rate = db.scalar(select(ExchangeRateVersion).where(
        ExchangeRateVersion.base_currency == order.currency,
        ExchangeRateVersion.status == "active", ExchangeRateVersion.effective_from <= DEMO_DATE,
    ).order_by(ExchangeRateVersion.effective_from.desc(), ExchangeRateVersion.created_at.desc()))
    if not rate:
        raise HTTPException(400, "缺少原单币种的有效汇率版本")
    invoice = CommercialInvoice(
        id=new_id("inv"), invoice_no=number("CI"), order_id=order.id, store_id=order.store_id,
        amount=sum(line.ordered_qty * line.unit_price for line in order.items), currency=order.currency,
        fx_version_no=rate.version_no, status="draft", created_by=user.user_id,
    )
    db.add(invoice)
    return commit(db, user, invoice, "finance.invoice.draft", disclaimer=DISCLAIMER)


@router.post("/invoices/{inv_id}/transition")
def transition_invoice(inv_id: str, payload: InvoiceTransition, db: DB, user: CostViewer):
    user.require_action("refund")
    invoice = document(db, CommercialInvoice, inv_id, user, number_field=CommercialInvoice.invoice_no, lock=True)
    require_status(invoice, "draft")
    invoice.status = "confirmed" if payload.status in ("confirm", "confirmed") else "voided"
    return commit(db, user, invoice, "finance.invoice.transition", disclaimer=DISCLAIMER)


@router.get("/fx-rates")
def fx_rates(db: DB, user: CostViewer):
    stmt = select(ExchangeRateVersion).order_by(ExchangeRateVersion.effective_from.desc())
    return {"demo": True, "items": [fields(row) for row in db.scalars(stmt)]}


@router.post("/fx-rates")
def create_rate(payload: Rate, db: DB, user: CostViewer):
    user.require_action("refund")
    if payload.effective_from < DEMO_DATE:
        raise HTTPException(400, "新汇率仅对未来生效，禁止追溯篡改历史订单")
    if payload.base_currency == payload.quote_currency:
        raise HTTPException(400, "请选择不同的原币和目标币种")
    rate_id = new_id("fx")
    version = f"FX-{payload.base_currency}-{payload.quote_currency}-{payload.effective_from:%Y%m%d}-{rate_id[-8:]}"
    rate = ExchangeRateVersion(id=rate_id, version_no=version, **payload.model_dump(),
                               status="active" if payload.effective_from == DEMO_DATE else "scheduled",
                               is_future_only=True, created_by=user.user_id)
    db.add(rate)
    return commit(db, user, rate, "finance.fx.create")
