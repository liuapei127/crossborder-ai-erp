"""售后额度、按原币核算与业务单据交接。金额在计算期间保持 Decimal。"""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from app.core.audit import write_audit_log
from app.core.security import UserContext
from app.domains.system.router import create_handoff_todo
from app.models.entities import (
    FinancialTransaction, HandoffTodo, PaymentRequest, Refund, ReturnOrder, SalesOrder, SKU, utcnow,
)

DEMO_DATE = date(2026, 12, 11)
PAID = {"paid", "partially_shipped", "shipped"}
ZERO = Decimal("0.00")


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
    return {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name != "request_key"}


def receipt(row, **extra):
    return {"demo": True, **fields(row), **extra}


def commit(db, user, row, action, **extra):
    write_audit_log(db, user_id=user.user_id, action=action, resource_type=row.__tablename__,
                    resource_id=row.id, detail=f"status={row.status}")
    db.commit()
    return receipt(row, **extra)


def paid_amount(order):
    if order.status not in PAID:
        return ZERO
    return sum((line.unit_price * line.ordered_qty for line in order.items), ZERO)


def refundable_summary(db: Session, order: SalesOrder):
    paid = paid_amount(order)
    refunds = db.scalars(select(Refund).where(Refund.order_id == order.id))
    amounts = defaultdict(Decimal)
    for refund in refunds:
        if refund.currency != order.currency:
            raise HTTPException(400, "退款币种与原单不符，请先核对")
        amounts[refund.status] += refund.amount
    refunded = amounts["refunded"]
    pending = amounts["requested"] + amounts["approved"]
    used = Counter()
    for ret in db.scalars(select(ReturnOrder).where(
        ReturnOrder.order_id == order.id, ReturnOrder.status.not_in(("cancelled", "rejected", "voided")),
    )):
        used[ret.sku_id] += ret.requested_qty

    # 退货单按 SKU 引用订单。同一 SKU 有多行时，按行依次抵扣，不能重复扣减。
    codes = dict(db.execute(select(SKU.id, SKU.sku_code).where(
        SKU.id.in_([item.sku_id for item in order.items]))).all())
    items = []
    for line in sorted(order.items, key=lambda item: item.id):
        taken = min(used[line.sku_id], line.shipped_qty)
        used[line.sku_id] -= taken
        items.append({"order_item_id": line.id, "sku_id": line.sku_id, "sku_code": codes[line.sku_id],
                      "ordered_qty": line.ordered_qty, "shipped_qty": line.shipped_qty,
                      "unit_price": line.unit_price, "returnable_qty": line.shipped_qty - taken})
    return {"demo": True, "order_id": order.id, "order_no": order.order_no, "store_id": order.store_id,
            "currency": order.currency, "paid_amount": paid, "refunded_amount": refunded,
            "pending_hold_amount": pending, "remaining_refundable": max(ZERO, paid - refunded - pending),
            "items": items}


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
