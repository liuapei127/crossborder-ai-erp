"""售后额度、按原币核算与业务单据交接。金额在计算期间保持 Decimal。"""
from collections import Counter, defaultdict
import hashlib
from datetime import date
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, selectinload

from app.core.audit import write_audit_log
from app.core.security import UserContext
from app.domains.system.router import create_handoff_todo
from app.models.entities import (
    CashLedgerEntry, FinancialTransaction, HandoffTodo, PaymentRequest, Refund, ReturnOrder,
    SalesOrder, SettlementBatch, SKU, utcnow,
)

DEMO_DATE = date(2026, 12, 11)
PAID = {"paid", "partially_shipped", "shipped", "delivered"}
ZERO = Decimal("0.00")
REFUND_POLICIES = {
    "POL-RO-01": "低货值破损免退回例外（单件 ≤ $25 且附破损实拍凭证）",
    "POL-RO-02": "物流签收丢件核实例外（承运商书面确认丢件或超期未妥投）",
    "POL-RO-03": "管理员/财务特批客诉止损例外（需附工单凭证与审批理由）",
}


class RefundEvidence(BaseModel):
    """Store structured exception evidence in the existing TEXT column without a schema migration."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    policy_code: str
    proof: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1)

    @field_validator("policy_code")
    @classmethod
    def known_policy(cls, code: str) -> str:
        if code not in REFUND_POLICIES:
            raise ValueError("仅退款政策无效")
        return code


class _StoredRefundEvidence(RefundEvidence):
    # Keep the original application for audit. Clients may only supply RefundEvidence.
    previous: dict | None = None


def refund_details(refund: Refund, *, require_evidence=False) -> dict:
    raw = refund.reason or ""
    if refund.refund_type != "refund_only_exception":
        return {"reason": refund.reason}
    try:
        # Previous forms joined the full policy label, proof and reason with middle dots.
        if raw.startswith("POL-RO-"):
            code, _, rest = raw.partition(" · ")
            label, _, rest = rest.partition(" · ")
            proof, _, reason = rest.partition(" · ")
            if label != REFUND_POLICIES.get(code):
                raise ValueError("仅退款政策无法识别")
            evidence = RefundEvidence(policy_code=code, proof=proof, reason=reason)
        else:
            evidence = _StoredRefundEvidence.model_validate_json(raw)
    except ValueError as exc:
        if require_evidence:
            raise HTTPException(400, "仅退款政策、凭证或理由不完整，不能批准或确认退款") from exc
        return {"reason": raw, "evidence_complete": False}
    return {**evidence.model_dump(exclude={"previous"}), "evidence_complete": True}


def supplement_refund_evidence(db, user, refund: Refund, evidence: RefundEvidence):
    if refund.refund_type != "refund_only_exception":
        raise HTTPException(400, "只有例外仅退款可补证")
    if refund_details(refund)["evidence_complete"]:
        raise HTTPException(409, "退款资料已齐全，请刷新单据")
    stored = _StoredRefundEvidence(**evidence.model_dump(), previous={
        "reason": refund.reason, "approved_by": refund.approved_by, "status": refund.status,
    })
    refund.reason = stored.model_dump_json()
    refund.status, refund.approved_by = "requested", None
    # A pending and an approved refund already reserve the same amount.
    open_task = db.scalar(select(HandoffTodo.id).where(
        HandoffTodo.ref_id.in_((refund.id, refund.refund_no)), HandoffTodo.target_role == "finance",
        HandoffTodo.status == "open",
    ))
    if not open_task:
        handoff(db, user, refund, "finance", "rma", f"{refund.refund_no} 已补证，待重新审核")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex}"


def number(prefix: str) -> str:
    return f"{prefix}-{DEMO_DATE:%Y%m%d}-{uuid4().hex[:10].upper()}"


def visible(stmt, model, user: UserContext):
    if user.role != "admin" and "*" not in user.allowed_store_ids:
        stmt = stmt.where(model.store_id.in_(user.allowed_store_ids))
    return stmt


def document(db: Session, model, key, user: UserContext, *, number_field=None, lock=False):
    stmt = select(model).where(model.id == key if number_field is None else
                               (model.id == key) | (number_field == key))
    if lock:
        # SQLite 忽略 FOR UPDATE，须在读取额度/状态前取得写锁，直至业务事务提交。
        conn = db.connection()
        if conn.dialect.name == "sqlite" and not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None:
        raise HTTPException(404, "单据不存在")
    if hasattr(row, "store_id"):
        user.require_store_access(row.store_id)
    return row


def handoff(db, user, row, role, module, title, *, warehouse_id=None):
    # 仓库质检工作台与期初待办均按退货单号追踪，不能用内部 ID 代替。
    is_return = isinstance(row, ReturnOrder)
    create_handoff_todo(
        db, title=title, target_role=role, target_module=module, source_role=user.role,
        source_user_id=user.user_id, ref_type="return_order" if is_return else row.__tablename__,
        ref_id=row.return_no if is_return else row.id,
        store_id=getattr(row, "store_id", None), warehouse_id=warehouse_id,
    )


def close_todos(db, *refs, role=None):
    # 兼容按单号或主键关联的交接。
    stmt = update(HandoffTodo).where(HandoffTodo.ref_id.in_(refs), HandoffTodo.status == "open")
    if role:
        stmt = stmt.where(HandoffTodo.target_role == role)
    db.execute(stmt.values(status="done", is_read=True, resolved_at=utcnow()))


def fields(row):
    result = {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name != "request_key"}
    if isinstance(row, Refund):
        result.update(refund_details(row))
    return result


def receipt(row, **extra):
    return {"demo": True, **fields(row), **extra}


def commit(db, user, row, action, *, audit_detail=None, **extra):
    write_audit_log(db, user_id=user.user_id, action=action, resource_type=row.__tablename__,
                    resource_id=row.id, detail=audit_detail or f"status={row.status}")
    db.commit()
    return receipt(row, **extra)


def require_shipped_exception(order, sku_id):
    if order.status not in ("shipped", "partially_shipped", "delivered") or not any(
            line.shipped_qty > 0 and line.sku_id == sku_id for line in order.items):
        raise HTTPException(400, "例外仅退款要求所选商品已有发货记录，未发货请从销售订单申请取消退款")


def cancellation_order(db, user, refund):
    order = document(db, SalesOrder, refund.order_id, user, lock=True)
    if (order.status != "cancel_pending" or any(i.shipped_qty for i in order.items)
            or paid_amount(order) != refund.amount or order.currency != refund.currency):
        raise HTTPException(409, "订单状态、发货量或金额已变更，不能继续取消退款")
    return order


def paid_amount(order):
    if order.status not in PAID and order.status != "cancel_pending":
        return ZERO
    return sum((line.unit_price * line.ordered_qty for line in order.items), ZERO)


def inspected_qty(ret):
    return max(0, min(ret.received_qty - (ret.hold_qty or 0),
                      ret.qc_sellable_qty + ret.qc_damaged_qty))


def sync_return_tasks(db, user, ret):
    if ret.received_qty == ret.requested_qty and not ret.hold_qty:
        close_todos(db, ret.id, ret.return_no, role="warehouse")
    if inspected_qty(ret) and not db.scalar(select(HandoffTodo.id).where(
            HandoffTodo.ref_id.in_([ret.return_no, ret.id]), HandoffTodo.target_role == "finance",
            HandoffTodo.status == "open")):
        handoff(db, user, ret, "finance", "rma", f"{ret.return_no} 已质检 {inspected_qty(ret)} 件，请核对退款")


def refundable_summary(db: Session, order: SalesOrder, *, exclude_refund=None):
    paid = paid_amount(order)
    refunds = db.scalars(select(Refund).where(Refund.order_id == order.id))
    amounts = defaultdict(Decimal)
    committed = defaultdict(Decimal)
    for refund in refunds:
        if refund.id == exclude_refund:
            continue
        if refund.return_id and refund.status in {"requested", "approved", "refunded"}:
            committed[refund.return_id] += refund.amount
        if refund.currency != order.currency:
            raise HTTPException(400, "退款币种与原单不符，请先核对")
        amounts[refund.status] += refund.amount
        if order.status == "cancelled" and refund.refund_type == "cancel_refund" and refund.status == "refunded":
            paid = refund.amount
    refunded = amounts["refunded"]
    pending = amounts["requested"] + amounts["approved"]
    used = Counter()
    limits = {}
    lines = sorted(order.items, key=lambda item: item.id)
    remaining = max(ZERO, paid - refunded - pending)
    for ret in db.scalars(select(ReturnOrder).where(
        ReturnOrder.order_id == order.id, ReturnOrder.status.not_in(("cancelled", "rejected", "voided")),
    ).order_by(ReturnOrder.requested_at, ReturnOrder.id)):
        skip = used[ret.sku_id]
        used[ret.sku_id] += ret.requested_qty
        if ret.status != "received":
            continue
        # Allocate shipped units in the same order as the per-line returnable quantities.
        qty = inspected_qty(ret)
        value = ZERO
        for line in lines:
            if line.sku_id != ret.sku_id:
                continue
            offset = min(skip, line.shipped_qty)
            skip -= offset
            count = min(qty, line.shipped_qty - offset)
            value += line.unit_price * count
            qty -= count
        limits[ret.id] = max(ZERO, min(remaining, value - committed[ret.id]))

    # 退货单按 SKU 引用订单。同一 SKU 有多行时，按行依次抵扣，不能重复扣减。
    codes = dict(db.execute(select(SKU.id, SKU.sku_code).where(
        SKU.id.in_([item.sku_id for item in order.items]))).all())
    items = []
    for line in lines:
        taken = min(used[line.sku_id], line.shipped_qty)
        used[line.sku_id] -= taken
        items.append({"order_item_id": line.id, "sku_id": line.sku_id, "sku_code": codes[line.sku_id],
                      "ordered_qty": line.ordered_qty, "shipped_qty": line.shipped_qty,
                      "unit_price": line.unit_price, "returnable_qty": line.shipped_qty - taken})
    return {"demo": True, "order_id": order.id, "order_no": order.order_no, "store_id": order.store_id,
            "currency": order.currency, "paid_amount": paid, "refunded_amount": refunded,
            "pending_hold_amount": pending, "remaining_refundable": remaining, "return_limits": limits,
            "items": items}


def require_inspected_refund(db, user, refund):
    order = document(db, SalesOrder, refund.order_id, user, lock=True)
    ret = document(db, ReturnOrder, refund.return_id, user, lock=True)
    limit = refundable_summary(db, order, exclude_refund=refund.id)["return_limits"].get(ret.id, ZERO)
    if (ret.order_id != order.id or ret.sku_id != refund.sku_id or ret.store_id != order.store_id
            or refund.currency != order.currency or refund.amount > limit):
        raise HTTPException(400, "原单或退货质检额度已变化，请核对后重新申请")


def select_sku(summary, payload, default=None):
    items = [line for line in summary["items"]
             if (not payload.sku_id or line["sku_id"] == payload.sku_id)
             and (not payload.sku_code or line["sku_code"] == payload.sku_code)
             and (not payload.order_item_id or line["order_item_id"] == payload.order_item_id)
             and (not default or line["sku_id"] == default)]
    if len({line["sku_id"] for line in items}) != 1:
        raise HTTPException(400, "请选择原订单中的一个 SKU，退货与退款必须匹配")
    return items[0]["sku_id"], sum(line["returnable_qty"] for line in items)


def order_profits(db: Session, user: UserContext):
    orders = visible(select(SalesOrder), SalesOrder, user).options(selectinload(SalesOrder.items))
    orders = orders.where(SalesOrder.status.in_(PAID)).order_by(SalesOrder.order_date.desc(), SalesOrder.id)
    booked = defaultdict(lambda: defaultdict(Decimal))
    for txn in db.scalars(visible(select(FinancialTransaction), FinancialTransaction, user).where(
        FinancialTransaction.ref_type == "sales_order",
    )):
        booked[txn.ref_id, txn.sku_id, txn.store_id, txn.currency][txn.txn_type] += txn.amount
    for rf in db.scalars(visible(select(Refund), Refund, user).where(Refund.status == "refunded")):
        booked[rf.order_id, rf.sku_id, rf.store_id, rf.currency]["refund"] += rf.amount

    skus = {sku.id: sku for sku in db.scalars(select(SKU))}
    items = []
    for order in db.scalars(orders):
        lines = defaultdict(list)
        for line in order.items:
            lines[line.sku_id].append(line)
        for sku_id, group in lines.items():
            sku = skus[sku_id]
            entries = booked[order.id, sku_id, order.store_id, order.currency]
            revenue = entries.get("revenue", sum(line.ordered_qty * line.unit_price for line in group))
            cogs = entries.get("cogs")
            if cogs is None and sku.currency == order.currency and sku.unit_cost is not None:
                cogs = sum(line.ordered_qty for line in group) * sku.unit_cost
            fee = entries.get("platform_fee", (revenue * Decimal("0.15")).quantize(Decimal("0.01")))
            refund = entries["refund"]
            items.append({
                "order_id": order.id, "order_no": order.order_no, "store_id": order.store_id,
                "sku_id": sku_id, "sku_code": sku.sku_code, "currency": order.currency,
                "revenue": revenue, "cogs": cogs, "platform_fee": fee, "refund": refund,
                "order_profit": revenue - cogs - fee - refund if cogs is not None else None,
                "estimated": not {"revenue", "cogs", "platform_fee"}.issubset(entries),
                "missing_cost": cogs is None,
            })
    return {"demo": True, "items": items, "formula": "订单利润 = 收入 - COGS - 平台费用 - 已确认退款",
            "notice": "未入账订单按原单、同币种 SKU 成本及 15% 平台费估算，缺少同币种成本时不计算利润。广告费未分摊。"}


def ledger(db: Session, user: UserContext):
    txns = visible(select(FinancialTransaction), FinancialTransaction, user).order_by(
        FinancialTransaction.txn_date.desc(), FinancialTransaction.id.desc())
    paid = list(db.scalars(select(PaymentRequest).where(PaymentRequest.status == "paid")
                           .order_by(PaymentRequest.paid_at.desc())))
    totals = defaultdict(lambda: dict.fromkeys(
        ("revenue", "cogs", "platform_fee", "ad_spend", "refund", "payments"), ZERO))
    recent = []
    for txn in db.scalars(txns):
        totals[txn.currency][txn.txn_type] += txn.amount
        if len(recent) < 100:
            recent.append(fields(txn))
    for payment in paid:
        totals[payment.currency]["payments"] += payment.amount
    return {"demo": True, "totals_by_currency": totals, "transactions": recent,
            "paid_payment_requests": [fields(row) for row in paid]}


def settle_batch(db, user, batch_id, *, ads_only=False):
    """Two entry points must lock the same batch before classifying its cash movement."""
    user.require_action("refund")
    batch = document(db, SettlementBatch, batch_id, user, number_field=SettlementBatch.batch_no, lock=True)
    ad = batch.batch_type == "ad_billing"
    if ads_only and not ad:
        raise HTTPException(400, "仅支持广告账单")
    if ad:
        user.require_roles(("finance", "admin"))
    elif batch.batch_type != "platform_settlement":
        raise HTTPException(400, "未知结算类型，请核对原单")
    if batch.status == "reconciled":
        return batch, True
    batch.status, batch.confirmed_by = "reconciled", user.user_id
    record_cash_entry(
        db, user=user, direction="outflow" if ad else "inflow",
        category="ad_billing" if ad else "settlement_receipt", amount=batch.settled_amount,
        currency=batch.currency, ref_type="ad_billing" if ad else "settlement_batch",
        ref_id=batch.batch_no, store_id=batch.store_id, counterparty=batch.store_id, note=batch.period_label,
    )
    close_todos(db, batch.id, batch.batch_no)
    write_audit_log(db, user_id=user.user_id, action="ads.billing_confirm" if ad else "finance.settlement.confirm",
                    resource_type=batch.__tablename__, resource_id=batch.id, detail=batch.batch_no)
    db.commit()
    return batch, False


def record_cash_entry(
    db: Session,
    *,
    user: UserContext,
    direction: str,
    category: str,
    amount: Decimal,
    currency: str,
    ref_type: str,
    ref_id: str,
    store_id: str | None = None,
    counterparty: str = "",
    payment_ref: str | None = None,
    note: str = "",
    entry_date: date | None = None,
) -> CashLedgerEntry:
    """记录资金流水/银行日记账（按业务单据+类别幂等），与毛利表严格分离。"""
    existing = db.scalar(select(CashLedgerEntry).where(
        CashLedgerEntry.ref_type == ref_type,
        CashLedgerEntry.ref_id == ref_id,
        CashLedgerEntry.category == category,
    ))
    if existing:
        return existing
    # One bank receipt can fund one posting, including an explicitly allocated group.
    # The existing primary key also arbitrates simultaneous submissions on different requests.
    entry_id = new_id("cl")
    if category == "supplier_payment" and payment_ref:
        entry_id = "pay-" + hashlib.sha256(payment_ref.strip().casefold().encode()).hexdigest()[:36]
    entry = CashLedgerEntry(
        id=entry_id,
        entry_no=number("CL"),
        direction=direction,
        category=category,
        amount=amount,
        currency=currency,
        ref_type=ref_type,
        ref_id=ref_id,
        store_id=store_id,
        counterparty=counterparty[:120],
        payment_ref=payment_ref,
        operator_id=user.user_id,
        note=(note or "")[:255],
        entry_date=entry_date or DEMO_DATE,
    )
    db.add(entry)
    return entry


def cash_ledger(
    db: Session,
    user: UserContext,
    *,
    direction: str | None = None,
    category: str | None = None,
    currency: str | None = None,
) -> dict:
    stmt = select(CashLedgerEntry)
    if user.role != "admin" and "*" not in user.allowed_store_ids:
        stmt = stmt.where(or_(CashLedgerEntry.store_id.is_(None),
                              CashLedgerEntry.store_id.in_(user.allowed_store_ids)))
    if direction:
        stmt = stmt.where(CashLedgerEntry.direction == direction)
    if category:
        stmt = stmt.where(CashLedgerEntry.category == category)
    if currency:
        stmt = stmt.where(CashLedgerEntry.currency == currency)
    rows = list(db.scalars(stmt.order_by(CashLedgerEntry.entry_date.desc(), CashLedgerEntry.created_at.desc())))
    totals: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {"inflow": ZERO, "outflow": ZERO, "net_cash_flow": ZERO}
    )
    for row in rows:
        totals[row.currency][row.direction] += row.amount
        totals[row.currency]["net_cash_flow"] = totals[row.currency]["inflow"] - totals[row.currency]["outflow"]
    return {
        "demo": True,
        "notice": "资金流水表仅核算实际现金收付（采购付款、平台回款、退款、运费、广告账单），与店铺+SKU 经营毛利表独立。",
        "totals_by_currency": totals,
        "items": [fields(row) for row in rows],
    }
