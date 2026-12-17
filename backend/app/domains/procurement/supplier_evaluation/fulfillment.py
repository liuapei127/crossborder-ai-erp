"""Deterministic credential-based supplier fulfillment, concentration, trends, and Agent 09 batch trace."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import UserContext
from app.models.entities import (
    PurchaseOrder,
    PurchaseOrderChange,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    ReturnOrder,
    SKU,
    SalesOrder,
    Supplier,
    SupplierQuote,
)

COMMITTED_PO_STATUSES = ("approved", "partially_received", "received", "closed")
UNCOMMITTED_PO_STATUSES = ("draft", "submitted")
CANCELLED_PO_STATUSES = ("cancelled", "rejected")


def _dec_pct(num: int | Decimal, den: int | Decimal) -> float | None:
    if not den:
        return None
    val = (Decimal(num) * Decimal(100)) / Decimal(den)
    return float(val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _dec_rate(num: int | Decimal, den: int | Decimal) -> float | None:
    if not den:
        return None
    val = Decimal(num) / Decimal(den)
    return float(val.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def _money_str(val: Decimal) -> str:
    return str(val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _parse_date(val: Any) -> date | None:
    if not val:
        return None
    if isinstance(val, date):
        return val
    try:
        return date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


def _empty_metrics() -> dict[str, Any]:
    return {
        "total_po_count": 0,
        "committed_po_count": 0,
        "due_po_count": 0,
        "not_due_count": 0,
        "missing_expected_date_count": 0,
        "uncommitted_count": 0,
        "cancelled_count": 0,
        "on_time_full_count": 0,
        "partial_on_time_count": 0,
        "late_full_count": 0,
        "overdue_unreceived_count": 0,
        "short_closed_count": 0,
        "promise_change_count": 0,
        "total_ordered_qty": 0,
        "due_ordered_qty": 0,
        "total_received_qty": 0,
        "on_time_received_qty": 0,
        "short_delivery_qty": 0,
        "passed_qty": 0,
        "damaged_qty": 0,
        "hold_qty": 0,
        "qc_total_qty": 0,
        "delay_days_sum": 0,
        "delay_samples": 0,
        "po_amount_by_currency": {},
    }


def _finalize_metrics(raw: dict[str, Any]) -> dict[str, Any]:
    due = raw["due_po_count"]
    qc_total = raw["qc_total_qty"]
    qc_inspected = raw["passed_qty"] + raw["damaged_qty"]
    avg_delay = (
        float((Decimal(raw["delay_days_sum"]) / Decimal(raw["delay_samples"])).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        if raw["delay_samples"] > 0
        else None
    )
    sufficient = due >= 3 and qc_total >= 50
    return {
        **{k: v for k, v in raw.items() if k not in {"delay_days_sum", "delay_samples", "po_amount_by_currency"}},
        "po_amount_by_currency": {c: _money_str(v) for c, v in sorted(raw["po_amount_by_currency"].items())},
        "observed_on_time_full_rate": _dec_rate(raw["on_time_full_count"], due),
        "observed_on_time_qty_rate": _dec_rate(raw["on_time_received_qty"], raw["due_ordered_qty"]),
        "observed_qc_pass_rate": _dec_rate(raw["passed_qty"], qc_total),
        "observed_qc_inspected_pass_rate": _dec_rate(raw["passed_qty"], qc_inspected),
        "observed_defect_rate": _dec_rate(raw["damaged_qty"], qc_total),
        "avg_delay_days": avg_delay,
        "sample_sufficiency": "sufficient" if sufficient else "insufficient",
        "sample_sufficiency_note": (
            f"已到期订单 {due} 笔、质检样本 {qc_total} 件，样本较充分"
            if sufficient
            else f"样本不足（已到期承诺订单 {due} 笔，质检样本 {qc_total} 件；待检 {raw['hold_qty']} 件不计良品），不做绝对排名"
        ),
        "numerators_denominators": {
            "on_time_full_po": f"{raw['on_time_full_count']}/{due}",
            "on_time_qty": f"{raw['on_time_received_qty']}/{raw['due_ordered_qty']}",
            "qc_pass_of_received": f"{raw['passed_qty']}/{qc_total}",
            "qc_pass_of_inspected": f"{raw['passed_qty']}/{qc_inspected}",
        },
    }


def _classify_po_and_lines(
    po: PurchaseOrder,
    items: list[PurchaseOrderItem],
    receipts_by_item: dict[str, list[tuple[PurchaseReceipt, PurchaseReceiptItem]]],
    changes: list[PurchaseOrderChange],
    sku_codes: dict[str, str],
    as_of: date,
) -> dict[str, Any]:
    ordered_qty = sum(i.ordered_qty for i in items)
    po_amount = sum((Decimal(i.ordered_qty) * i.unit_cost for i in items), Decimal(0))
    received_qty = 0
    on_time_received_qty = 0
    passed_qty = 0
    damaged_qty = 0
    hold_qty = 0
    receipt_nos: set[str] = set()
    last_receipt_date: date | None = None
    reconciliation_gaps: list[str] = []

    for item in items:
        r_pairs = receipts_by_item.get(item.id, [])
        item_rcpt_qty = 0
        for rcpt, ritem in r_pairs:
            receipt_nos.add(rcpt.receipt_no)
            rdate = rcpt.received_at.date() if isinstance(rcpt.received_at, datetime) else rcpt.received_at
            if last_receipt_date is None or rdate > last_receipt_date:
                last_receipt_date = rdate
            item_rcpt_qty += ritem.received_qty
            passed_qty += ritem.passed_qty
            damaged_qty += ritem.damaged_qty
            hold_qty += ritem.hold_qty
            if po.expected_date is not None and rdate <= po.expected_date:
                on_time_received_qty += ritem.received_qty
        # Guard against POItem.received_qty without receipt rows (historical/partial import)
        if item.received_qty > item_rcpt_qty:
            reconciliation_gaps.append(
                f"{sku_codes.get(item.sku_id, item.sku_id)} 主表已收 {item.received_qty} 件，收货明细仅 {item_rcpt_qty} 件"
            )
            received_qty += item.received_qty
        else:
            received_qty += item_rcpt_qty

    promise_changed = False
    original_expected: date | None = None
    change_nos: list[str] = []
    for ch in changes:
        change_nos.append(ch.change_no)
        try:
            before = json.loads(ch.before_json or "{}")
            after = json.loads(ch.after_json or "{}")
        except ValueError:
            before, after = {}, {}
        b_exp = _parse_date(before.get("expected_date"))
        a_exp = _parse_date(after.get("expected_date"))
        if b_exp != a_exp:
            promise_changed = True
            if original_expected is None:
                original_expected = b_exp

    expected = po.expected_date
    delay_days: int | None = None
    short_qty = 0
    if po.status in CANCELLED_PO_STATUSES:
        bucket = "cancelled"
    elif po.status in UNCOMMITTED_PO_STATUSES:
        bucket = "uncommitted"
    elif expected is None:
        bucket = "missing_expected_date"
    elif po.status == "closed" and received_qty < ordered_qty:
        bucket = "short_closed"
        short_qty = max(0, ordered_qty - received_qty)
        if last_receipt_date and last_receipt_date > expected:
            delay_days = (last_receipt_date - expected).days
        elif as_of > expected:
            delay_days = (as_of - expected).days
    elif on_time_received_qty >= ordered_qty and ordered_qty > 0:
        bucket = "on_time_full"
        delay_days = 0
    elif expected >= as_of and received_qty < ordered_qty:
        bucket = "not_due_yet"
    elif on_time_received_qty > 0:
        bucket = "partial_on_time"
        if last_receipt_date and last_receipt_date > expected:
            delay_days = (last_receipt_date - expected).days
        elif received_qty < ordered_qty and as_of > expected:
            delay_days = (as_of - expected).days
        else:
            delay_days = 0
        if received_qty < ordered_qty and expected < as_of:
            short_qty = max(0, ordered_qty - received_qty)
    elif received_qty >= ordered_qty and ordered_qty > 0:
        if last_receipt_date is not None:
            bucket = "late_full" if last_receipt_date > expected else "on_time_full"
            delay_days = max(0, (last_receipt_date - expected).days)
        else:
            bucket = "missing_receipt_detail"
    elif expected < as_of:
        bucket = "overdue_unreceived"
        delay_days = (as_of - expected).days
        short_qty = max(0, ordered_qty - received_qty)
    else:
        bucket = "not_due_yet"

    is_due = bucket in ("on_time_full", "partial_on_time", "late_full", "overdue_unreceived", "short_closed")

    if bucket == "on_time_full" and damaged_qty == 0 and hold_qty == 0 and not promise_changed:
        polarity = "support"
    elif bucket in ("partial_on_time", "late_full", "overdue_unreceived", "short_closed", "missing_receipt_detail") or damaged_qty > 0 or hold_qty > 0 or promise_changed:
        polarity = "oppose"
    else:
        polarity = "neutral"

    return {
        "po_id": po.id,
        "po_no": po.po_no,
        "supplier_id": po.supplier_id,
        "warehouse_id": po.warehouse_id,
        "status": po.status,
        "currency": po.currency,
        "order_date": po.order_date.isoformat(),
        "expected_date": expected.isoformat() if expected else None,
        "original_expected_date": original_expected.isoformat() if original_expected else None,
        "last_receipt_date": last_receipt_date.isoformat() if last_receipt_date else None,
        "sku_ids": [i.sku_id for i in items],
        "sku_codes": [sku_codes.get(i.sku_id, i.sku_id) for i in items],
        "ordered_qty": ordered_qty,
        "received_qty": received_qty,
        "on_time_received_qty": on_time_received_qty,
        "short_qty": short_qty,
        "passed_qty": passed_qty,
        "damaged_qty": damaged_qty,
        "hold_qty": hold_qty,
        "po_amount": po_amount,
        "bucket": bucket,
        "is_due": is_due,
        "delay_days": delay_days,
        "promise_changed": promise_changed,
        "change_nos": change_nos,
        "receipt_nos": sorted(receipt_nos),
        "reconciliation_gaps": reconciliation_gaps,
        "polarity": polarity,
    }


def _accumulate(target: dict[str, Any], row: dict[str, Any]) -> None:
    target["total_po_count"] += 1
    b = row["bucket"]
    if row["status"] in COMMITTED_PO_STATUSES:
        target["committed_po_count"] += 1
        target["total_ordered_qty"] += row["ordered_qty"]
        target["total_received_qty"] += row["received_qty"]
        curr = row["currency"]
        target["po_amount_by_currency"][curr] = target["po_amount_by_currency"].get(curr, Decimal(0)) + row["po_amount"]
    if b == "cancelled":
        target["cancelled_count"] += 1
    elif b == "uncommitted":
        target["uncommitted_count"] += 1
    elif b == "missing_expected_date":
        target["missing_expected_date_count"] += 1
    elif b == "not_due_yet":
        target["not_due_count"] += 1
    if row["is_due"]:
        target["due_po_count"] += 1
        target["due_ordered_qty"] += row["ordered_qty"]
        target["on_time_received_qty"] += row["on_time_received_qty"]
        if row["delay_days"] is not None:
            target["delay_days_sum"] += row["delay_days"]
            target["delay_samples"] += 1
    if b == "on_time_full":
        target["on_time_full_count"] += 1
    elif b == "partial_on_time":
        target["partial_on_time_count"] += 1
    elif b == "late_full":
        target["late_full_count"] += 1
    elif b == "overdue_unreceived":
        target["overdue_unreceived_count"] += 1
    elif b == "short_closed":
        target["short_closed_count"] += 1
    target["short_delivery_qty"] += row["short_qty"]
    target["passed_qty"] += row["passed_qty"]
    target["damaged_qty"] += row["damaged_qty"]
    target["hold_qty"] += row["hold_qty"]
    target["qc_total_qty"] += row["passed_qty"] + row["damaged_qty"] + row["hold_qty"]
    if row["promise_changed"]:
        target["promise_change_count"] += 1


def _compute_trends(po_rows: list[dict[str, Any]], as_of: date, period_days: int | None) -> dict[str, Any]:
    span = period_days or 60
    half = max(7, span // 2)
    split_date = as_of - timedelta(days=half - 1)
    prior_raw, recent_raw = _empty_metrics(), _empty_metrics()
    for row in po_rows:
        odate = date.fromisoformat(row["order_date"])
        if odate >= split_date:
            _accumulate(recent_raw, row)
        else:
            _accumulate(prior_raw, row)
    prior = _finalize_metrics(prior_raw)
    recent = _finalize_metrics(recent_raw)

    def _direction(prev_val: float | None, curr_val: float | None, higher_is_better: bool = True) -> str:
        if prev_val is None or curr_val is None:
            return "insufficient_samples"
        diff = curr_val - prev_val
        if abs(diff) < 0.02:
            return "stable"
        if higher_is_better:
            return "improving" if diff > 0 else "deteriorating"
        return "deteriorating" if diff > 0 else "improving"

    return {
        "split_date": split_date.isoformat(),
        "prior": prior,
        "recent": recent,
        "delivery_trend": _direction(prior["observed_on_time_full_rate"], recent["observed_on_time_full_rate"], True),
        "quality_trend": _direction(prior["observed_qc_pass_rate"], recent["observed_qc_pass_rate"], True),
        "overdue_note": (
            f"近期已到期订单中逾期未收 {recent['overdue_unreceived_count']} 笔，前期 {prior['overdue_unreceived_count']} 笔"
        ),
    }


def _compute_concentration(
    db: Session,
    suppliers: list[Supplier],
    po_rows: list[dict[str, Any]],
    sku: SKU | None,
) -> dict[str, Any]:
    sup_names = {s.id: s.name for s in suppliers}
    qty_by_sup: dict[str, int] = {}
    amt_by_curr_sup: dict[str, dict[str, Decimal]] = {}
    for row in po_rows:
        if row["status"] not in COMMITTED_PO_STATUSES:
            continue
        if sku and sku.id not in row["sku_ids"]:
            continue
        sid = row["supplier_id"]
        qty_by_sup[sid] = qty_by_sup.get(sid, 0) + row["ordered_qty"]
        c_map = amt_by_curr_sup.setdefault(row["currency"], {})
        c_map[sid] = c_map.get(sid, Decimal(0)) + row["po_amount"]

    total_qty = sum(qty_by_sup.values())
    qty_shares = []
    hhi_qty = Decimal(0)
    for sid, qty in sorted(qty_by_sup.items(), key=lambda kv: (-kv[1], kv[0])):
        share = (Decimal(qty) * Decimal(100) / Decimal(total_qty)) if total_qty else Decimal(0)
        hhi_qty += share * share
        qty_shares.append({
            "supplier_id": sid,
            "supplier_name": sup_names.get(sid, sid),
            "ordered_qty": qty,
            "share_pct": float(share.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        })

    amount_shares_by_currency: dict[str, list[dict[str, Any]]] = {}
    for curr, cmap in sorted(amt_by_curr_sup.items()):
        tot = sum(cmap.values(), Decimal(0))
        amount_shares_by_currency[curr] = [
            {
                "supplier_id": sid,
                "supplier_name": sup_names.get(sid, sid),
                "amount": _money_str(amt),
                "share_pct": float(((amt * Decimal(100)) / tot).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if tot else 0.0,
            }
            for sid, amt in sorted(cmap.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

    top1_pct = qty_shares[0]["share_pct"] if qty_shares else 0.0
    if not qty_shares:
        risk_level = "unknown"
        risk_note = "所选范围暂无已生效采购单，无法计算采购集中度。"
    elif top1_pct >= 70.0:
        risk_level = "high"
        risk_note = f"单一供应商采购数量占比达 {top1_pct:.2f}%（≥70%），存在高集中度依赖风险。"
    elif top1_pct >= 50.0:
        risk_level = "medium"
        risk_note = f"第一供应商采购数量占比 {top1_pct:.2f}%（50%-70%），建议储备第二有效报价。"
    else:
        risk_level = "low"
        risk_note = f"第一供应商采购数量占比 {top1_pct:.2f}%，集中度处于可控区间。"

    alternatives: list[dict[str, Any]] = []
    if sku:
        stmt = (
            select(SupplierQuote, Supplier)
            .join(Supplier, Supplier.id == SupplierQuote.supplier_id)
            .where(SupplierQuote.sku_id == sku.id)
            .order_by(Supplier.id, SupplierQuote.version_no.desc())
        )
        seen: set[str] = set()
        for q, sup in db.execute(stmt):
            if sup.id in seen:
                continue
            seen.add(sup.id)
            if sup.status != "active" or q.unit_cost <= 0 or q.moq < 1 or q.lead_time_days < 1:
                continue
            alternatives.append({
                "supplier_id": sup.id,
                "supplier_name": sup.name,
                "quote_version": q.version_no,
                "unit_cost": float(q.unit_cost),
                "currency": q.currency,
                "lead_time_days": q.lead_time_days,
                "moq": q.moq,
                "is_default": sup.id == sku.default_supplier_id,
            })

    return {
        "scope_label": sku.sku_code if sku else "全部可见采购单",
        "total_committed_qty": total_qty,
        "qty_shares": qty_shares,
        "amount_shares_by_currency": amount_shares_by_currency,
        "top1_qty_share_pct": top1_pct,
        "hhi_qty": float(hhi_qty.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if qty_shares else None,
        "risk_level": risk_level,
        "risk_note": risk_note,
        "alternatives": alternatives,
    }


def _collect_agent09_quality_trace(
    db: Session,
    user: UserContext,
    sku: SKU | None,
    as_of: date,
    authorized_wh_ids: list[str],
    *,
    store_id=None,
    supplier_id=None,
    period_start=None,
) -> dict[str, Any]:
    """Read-only compatibility with Agent 09 batch-level return traceability."""
    has_access = (
        all(user.can_access_module(m) for m in ("rma", "sales", "inventory", "logistics", "procurement"))
        and (user.role == "admin" or bool(user.allowed_warehouse_ids))
    )
    if not has_access:
        return {
            "status": "restricted",
            "attributed_to_supplier_defect_rate": False,
            "reason": "当前岗位缺少售后或全链路追溯模块权限，未拉取退货批次关联；供应商次品率仅依据采购收货质检凭证。",
            "confirmed_links": [],
            "unattributed_returns": [],
        }

    end_dt = datetime.combine(as_of, time.max, tzinfo=timezone.utc)
    stmt = (
        select(ReturnOrder, SalesOrder, SKU.sku_code)
        .join(SalesOrder, SalesOrder.id == ReturnOrder.order_id)
        .join(SKU, SKU.id == ReturnOrder.sku_id)
        .where(ReturnOrder.requested_at <= end_dt)
        .order_by(ReturnOrder.requested_at.desc(), ReturnOrder.id)
    )
    if user.role != "admin" and "*" not in user.allowed_store_ids:
        stmt = stmt.where(ReturnOrder.store_id.in_(user.allowed_store_ids))
    if sku is not None:
        stmt = stmt.where(ReturnOrder.sku_id == sku.id)

    from app.ai.agents.finance_rma.return_intelligence import trace
    from app.ai.agents.finance_rma.return_intelligence.feedback import Feedback

    stmt = stmt.where(SalesOrder.store_id == ReturnOrder.store_id)
    if user.role != "admin" and "*" not in user.allowed_warehouse_ids:
        stmt = stmt.where(ReturnOrder.warehouse_id.in_(user.allowed_warehouse_ids))
    if store_id:
        stmt = stmt.where(ReturnOrder.store_id == store_id)
    if period_start:
        stmt = stmt.where(ReturnOrder.requested_at >= period_start)
    # Use the same native manifest, resale chain and optional legacy WMS checks as 09.
    rows = [Feedback(eid=r.id, number=r.return_no, order=so.order_no, sku=code,
                     store=r.store_id, source="return", text="", status=r.status,
                     reason=r.reason_category, damaged=r.qc_damaged_qty, requested=r.requested_qty,
                     reported_at=r.requested_at, day=r.requested_at.date())
            for r, so, code in db.execute(stmt)]
    chains = trace.trace_rows(db, user, rows)
    po_numbers = {c.purchase_order for c in chains if c.purchase_order}
    origins = dict(db.execute(select(PurchaseOrder.po_no, PurchaseOrder.supplier_id).where(
        PurchaseOrder.po_no.in_(po_numbers), PurchaseOrder.warehouse_id.in_(authorized_wh_ids))).all())
    confirmed_links, unattributed_returns = [], []
    for row in rows:
        common = dict(return_no=row.number, order_no=row.order, sku_code=row.sku, reason_category=row.reason)
        matching = [c for c in chains if row.eid in c.refs]
        units = {}
        for c in matching:
            for unit in c.returned or []:
                if unit.ref == row.eid and unit.status == "已确认":
                    units[c.batch_no] = units.get(c.batch_no, 0) + unit.quantity
        # A single verified shipment origin is a lead, never proof of a faulty return.
        # Multiple origins require a verified serial for each returned unit.
        unique = bool(matching) and all(c.status == "已确认" for c in matching) and len(
            {c.batch_no for c in matching}) == 1
        linked = set()
        for c in matching:
            supplier = origins.get(c.purchase_order)
            if not supplier or (supplier_id and supplier_id != supplier) or c.status != "已确认":
                continue
            if (not unique and c.batch_no not in units) or c.batch_no in linked:
                continue
            linked.add(c.batch_no)
            note = (f"已核对 {units[c.batch_no]} 件退件序列号" if c.batch_no in units
                    else "仅确认发货来源，退件序列号待核实")
            confirmed_links.append(dict(**common, batch_no=c.batch_no, receipt_no=c.receipt,
                po_no=c.purchase_order, supplier_id=supplier, supplier_name=c.supplier,
                qc_damaged_qty=row.damaged if unique else None,
                note=note + "，不代表供应商责任。"))
        if not linked:
            unattributed_returns.append(dict(**common, requested_qty=row.requested, qc_damaged_qty=row.damaged,
                note="未核实唯一来源或缺少本范围内的逐件凭证，不计入供应商缺陷率"))
    return {
        "status": "verified_available" if confirmed_links else "no_batch_allocation",
        "attributed_to_supplier_defect_rate": False,
        "reason": (f"本范围核实 {len(confirmed_links)} 条发货批次线索，"
                   f"{len(unattributed_returns)} 笔退货未匹配。售后线索不计入供应商缺陷率。"),
        "confirmed_links": confirmed_links,
        "unattributed_returns": unattributed_returns[:20],
    }


def evaluate_suppliers_from_records(
    db: Session,
    user: UserContext,
    scope_ctx: dict[str, Any],
    *,
    focus_supplier_id: str | None = None,
) -> dict[str, Any]:
    """Compute master vs observed supplier fulfillment, concentration, trends, and quality trace."""
    req = scope_ctx["req"]
    as_of: date = scope_ctx["anchor_date"]
    period_days: int | None = req.period_days
    sku: SKU | None = scope_ctx["sku"]
    authorized_wh_ids: list[str] = scope_ctx["scoped_warehouse_ids"]
    end_dt = datetime.combine(as_of, time.max, tzinfo=timezone.utc)

    sup_stmt = select(Supplier).order_by(Supplier.code)
    target_supplier = focus_supplier_id or req.supplier_id
    if target_supplier:
        sup_stmt = sup_stmt.where(Supplier.id == target_supplier)
    suppliers = db.scalars(sup_stmt).all()
    if not suppliers:
        raise ValueError(f"供应商不存在: {target_supplier}")

    po_stmt = select(PurchaseOrder).where(
        PurchaseOrder.warehouse_id.in_(authorized_wh_ids),
        PurchaseOrder.order_date <= as_of,
    ).order_by(PurchaseOrder.order_date.desc(), PurchaseOrder.id)
    if period_days is not None:
        period_start = as_of - timedelta(days=period_days - 1)
        po_stmt = po_stmt.where(PurchaseOrder.order_date >= period_start)
    else:
        period_start = None
    if target_supplier:
        po_stmt = po_stmt.where(PurchaseOrder.supplier_id == target_supplier)

    pos = db.scalars(po_stmt).all()
    po_ids = [p.id for p in pos]

    items_by_po: dict[str, list[PurchaseOrderItem]] = {}
    all_sku_ids: set[str] = set()
    if po_ids:
        for item in db.scalars(select(PurchaseOrderItem).where(PurchaseOrderItem.po_id.in_(po_ids)).order_by(PurchaseOrderItem.id)):
            items_by_po.setdefault(item.po_id, []).append(item)
            all_sku_ids.add(item.sku_id)

    sku_codes: dict[str, str] = {}
    if all_sku_ids:
        for s_id, s_code in db.execute(select(SKU.id, SKU.sku_code).where(SKU.id.in_(all_sku_ids))):
            sku_codes[s_id] = s_code

    receipts_by_item: dict[str, list[tuple[PurchaseReceipt, PurchaseReceiptItem]]] = {}
    if po_ids:
        rcpt_stmt = (
            select(PurchaseReceipt, PurchaseReceiptItem)
            .join(PurchaseReceiptItem, PurchaseReceiptItem.receipt_id == PurchaseReceipt.id)
            .where(
                PurchaseReceipt.po_id.in_(po_ids),
                PurchaseReceipt.status == "posted",
                PurchaseReceipt.received_at <= end_dt,
            )
            .order_by(PurchaseReceipt.received_at, PurchaseReceipt.id)
        )
        for rcpt, ritem in db.execute(rcpt_stmt):
            receipts_by_item.setdefault(ritem.po_item_id, []).append((rcpt, ritem))

    changes_by_po: dict[str, list[PurchaseOrderChange]] = {}
    if po_ids:
        for ch in db.scalars(
            select(PurchaseOrderChange)
            .where(PurchaseOrderChange.po_id.in_(po_ids), PurchaseOrderChange.created_at <= end_dt)
            .order_by(PurchaseOrderChange.created_at, PurchaseOrderChange.id)
        ):
            changes_by_po.setdefault(ch.po_id, []).append(ch)

    po_rows: list[dict[str, Any]] = []
    raw_by_sup: dict[str, dict[str, Any]] = {s.id: _empty_metrics() for s in suppliers}
    raw_sku_by_sup: dict[str, dict[str, Any]] = {s.id: _empty_metrics() for s in suppliers}

    for po in pos:
        items = items_by_po.get(po.id, [])
        row = _classify_po_and_lines(
            po,
            items,
            receipts_by_item,
            changes_by_po.get(po.id, []),
            sku_codes,
            as_of,
        )
        po_rows.append(row)
        _accumulate(raw_by_sup.setdefault(po.supplier_id, _empty_metrics()), row)
        if sku is not None and any(i.sku_id == sku.id for i in items):
            sku_items = [i for i in items if i.sku_id == sku.id]
            sku_row = _classify_po_and_lines(
                po,
                sku_items,
                receipts_by_item,
                changes_by_po.get(po.id, []),
                sku_codes,
                as_of,
            )
            _accumulate(raw_sku_by_sup.setdefault(po.supplier_id, _empty_metrics()), sku_row)

    supplier_cards: list[dict[str, Any]] = []
    for s in suppliers:
        obs = _finalize_metrics(raw_by_sup[s.id])
        sku_obs = _finalize_metrics(raw_sku_by_sup[s.id]) if sku is not None else None
        sup_vouchers = [
            {
                "po_id": r["po_id"],
                "po_no": r["po_no"],
                "warehouse_id": r["warehouse_id"],
                "status": r["status"],
                "order_date": r["order_date"],
                "expected_date": r["expected_date"],
                "original_expected_date": r["original_expected_date"],
                "last_receipt_date": r["last_receipt_date"],
                "sku_codes": r["sku_codes"],
                "ordered_qty": r["ordered_qty"],
                "received_qty": r["received_qty"],
                "passed_qty": r["passed_qty"],
                "damaged_qty": r["damaged_qty"],
                "hold_qty": r["hold_qty"],
                "bucket": r["bucket"],
                "delay_days": r["delay_days"],
                "promise_changed": r["promise_changed"],
                "receipt_nos": r["receipt_nos"],
                "change_nos": r["change_nos"],
                "polarity": r["polarity"],
                "reconciliation_gaps": r["reconciliation_gaps"],
            }
            for r in po_rows
            if r["supplier_id"] == s.id
        ]
        risk_reasons: list[str] = []
        if s.status != "active":
            risk_reasons.append("供应商已停用")
        if obs["overdue_unreceived_count"] > 0:
            risk_reasons.append(f"存在 {obs['overdue_unreceived_count']} 笔到期未收采购单")
        if obs["short_closed_count"] > 0:
            risk_reasons.append(f"存在 {obs['short_closed_count']} 笔短装结案")
        if obs["hold_qty"] > 0:
            risk_reasons.append(f"有 {obs['hold_qty']} 件待检库存（不计入良品）")
        if obs["damaged_qty"] > 0:
            risk_reasons.append(f"历史收货累计次品 {obs['damaged_qty']} 件")
        if obs["missing_expected_date_count"] > 0:
            risk_reasons.append(f"有 {obs['missing_expected_date_count']} 笔订单缺失承诺交期")
        if obs["promise_change_count"] > 0:
            risk_reasons.append(f"存在 {obs['promise_change_count']} 笔承诺交期变更记录")
        if float(s.on_time_rate) < 0.90 or s.lead_time_days >= 18:
            risk_reasons.append(f"主档交期 {s.lead_time_days} 天 / 主档准时率 {float(s.on_time_rate):.0%}")

        if s.status != "active":
            risk_flag = "disabled"
        elif obs["overdue_unreceived_count"] > 0 or (obs["observed_qc_pass_rate"] is not None and obs["observed_qc_pass_rate"] < 0.90) or float(s.on_time_rate) < 0.88:
            risk_flag = "high"
        elif risk_reasons:
            risk_flag = "watch"
        else:
            risk_flag = "healthy"

        supplier_cards.append({
            "supplier_id": s.id,
            "code": s.code,
            "name": s.name,
            "status": s.status,
            "master": {
                "lead_time_days": s.lead_time_days,
                "on_time_rate": float(s.on_time_rate),
                "qc_pass_rate": float(s.qc_pass_rate),
                "currency": s.currency,
            },
            "observed": obs,
            "sku_observed": sku_obs,
            "risk_flag": risk_flag,
            "risk_reasons": risk_reasons,
            "supporting_vouchers": [v for v in sup_vouchers if v["polarity"] == "support"][:10],
            "opposing_vouchers": [v for v in sup_vouchers if v["polarity"] == "oppose"][:10],
            "vouchers": sup_vouchers[:20],
        })

    concentration = _compute_concentration(db, suppliers, po_rows, sku)
    trends = _compute_trends(po_rows, as_of, period_days)
    # New returns keep their real UTC timestamps even in a frozen procurement
    # demo. Only the unfiltered, all-history trace may include these later events.
    trace_end = as_of
    if settings.local_demo and req.as_of is None and period_days is None:
        trace_end = max(as_of, datetime.now(timezone.utc).date())
    quality_trace = _collect_agent09_quality_trace(
        db, user, sku, trace_end, authorized_wh_ids, store_id=scope_ctx["effective_store_id"],
        supplier_id=target_supplier, period_start=period_start)
    if trace_end != as_of and quality_trace["status"] != "restricted":
        quality_trace["reason"] = f"退件追溯截至 {trace_end}，采购统计截至 {as_of}。" + quality_trace["reason"]

    all_sufficient = all(c["observed"]["sample_sufficiency"] == "sufficient" for c in supplier_cards)
    return {
        "stat_unit": "采购单（含明细行汇总，分批收货不重复计单）",
        "date_anchor": f"下单日期 <= {as_of.isoformat()}" + (f"，统计近 {period_days} 天（自 {period_start.isoformat()} 起）" if period_start else "（全部可见历史）"),
        "as_of": as_of.isoformat(),
        "period_days": period_days,
        "period_start": period_start.isoformat() if period_start else None,
        "scoped_warehouses": authorized_wh_ids,
        "warehouse_scope_restricted": scope_ctx["excluded_warehouse_restricted"],
        "warehouse_scope_note": (
            f"当前仅统计授权仓库（{', '.join(authorized_wh_ids)}）的采购单与收货记录，未包含未授权仓库数据。"
            if scope_ctx["excluded_warehouse_restricted"]
            else f"已覆盖全部活跃仓库（{', '.join(authorized_wh_ids)}）。"
        ),
        "absolute_ranking_suppressed": not all_sufficient,
        "suppliers": supplier_cards,
        "concentration": concentration,
        "trends": trends,
        "quality_trace": quality_trace,
    }
