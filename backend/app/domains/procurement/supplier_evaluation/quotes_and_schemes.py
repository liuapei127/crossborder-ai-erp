"""Latest-version quote comparison, constraints, cost breakdown, and deterministic multi-scheme planner."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.domains.procurement import limits, packing
from app.domains.procurement.projection import compare_supply
from app.domains.procurement.strategy import StrategyOptions, strategy as agent12_strategy
from app.models.entities import (
    ExchangeRateVersion,
    FreightBill,
    SKU,
    Supplier,
    SupplierQuote,
)


def _money(val: Decimal) -> float:
    return float(val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _fx_rate(
    db: Session,
    from_curr: str,
    to_curr: str,
    as_of: date,
) -> tuple[Decimal | None, str | None]:
    if from_curr == to_curr:
        return Decimal("1"), None
    direct = db.scalar(
        select(ExchangeRateVersion)
        .where(
            ExchangeRateVersion.base_currency == from_curr,
            ExchangeRateVersion.quote_currency == to_curr,
            ExchangeRateVersion.status == "active",
            ExchangeRateVersion.effective_from <= as_of,
        )
        .order_by(ExchangeRateVersion.effective_from.desc(), ExchangeRateVersion.created_at.desc())
        .limit(1)
    )
    if direct and direct.rate > 0:
        return direct.rate, direct.version_no
    inverse = db.scalar(
        select(ExchangeRateVersion)
        .where(
            ExchangeRateVersion.base_currency == to_curr,
            ExchangeRateVersion.quote_currency == from_curr,
            ExchangeRateVersion.status == "active",
            ExchangeRateVersion.effective_from <= as_of,
        )
        .order_by(ExchangeRateVersion.effective_from.desc(), ExchangeRateVersion.created_at.desc())
        .limit(1)
    )
    if inverse and inverse.rate > 0:
        return (Decimal("1") / inverse.rate), inverse.version_no
    return None, None


def _resolve_freight_unit(
    db: Session,
    scope_ctx: dict[str, Any],
    sku: SKU,
    target_currency: str,
    agent12_report: dict[str, Any] | None,
) -> tuple[Decimal | None, str, str]:
    req = scope_ctx["req"]
    if req.freight_per_unit is not None:
        return Decimal(req.freight_per_unit), "用户假设单件运费", "assumption"

    if agent12_report and agent12_report.get("standard_rate") is not None and agent12_report.get("currency") == target_currency:
        return (
            Decimal(str(agent12_report["standard_rate"])),
            agent12_report.get("rate_source") or "Agent 12 匹配运费",
            "estimate",
        )

    store_id = scope_ctx["effective_store_id"]
    if store_id and target_currency == sku.currency:
        bill = db.scalar(
            select(FreightBill)
            .where(
                FreightBill.store_id == store_id,
                FreightBill.sku_code == sku.sku_code,
                FreightBill.currency == target_currency,
                FreightBill.qty > 0,
                FreightBill.quote_amount > 0,
                FreightBill.status.in_(("booked", "approved_pending_book", "pending_approval")),
            )
            .order_by(FreightBill.created_at.desc(), FreightBill.id)
            .limit(1)
        )
        if bill:
            rate = (bill.quote_amount / Decimal(bill.qty)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            return rate, f"历史物流账单 {bill.bill_no} ({bill.channel_code}，非实时运价)", "estimate"

    return None, "缺头程运费报价（未计入总成本，不得默认为免费）", "missing"


def _solve_bounded_exact(
    candidates: list[dict[str, Any]],
    required_qty: int,
    effective_budget: Decimal | None,
    *,
    require_min_suppliers: int = 1,
) -> dict[str, Any] | None:
    """Deterministic search for feasible integer-multiple allocations respecting per-supplier capacity."""
    n = len(candidates)
    if n == 0 or n < require_min_suppliers:
        return None

    # Build bounded discrete options per supplier (always keeping key multiples).
    options_per_sup: list[list[int]] = []
    for c in candidates:
        step = c["packing"]["multiple"]
        min_q = packing.round_order(c["moq"], c["moq"], step)
        cap = c["packing"]["capacity"]
        max_q = cap if cap is not None else packing.round_order(required_qty, c["moq"], step)
        if effective_budget is not None and c["unit_cost_dec"] > 0:
            max_by_budget = (int(effective_budget // c["unit_cost_dec"]) // step) * step
            max_q = min(max_q, max_by_budget)
        if max_q < min_q:
            options_per_sup.append([0])
            continue

        grid: set[int] = {0, min_q, max_q}
        # Add evenly spaced multiples + target-aligned multiples around required_qty.
        total_steps = (max_q - min_q) // step
        if total_steps <= 80:
            grid.update(range(min_q, max_q + 1, step))
        else:
            stride = max(1, total_steps // 40)
            grid.update(range(min_q, max_q + 1, step * stride))
            for frac in (0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.7, 0.75, 0.8, 1.0):
                q_cand = packing.round_order(max(min_q, int(required_qty * frac)), c["moq"], step)
                if min_q <= q_cand <= max_q:
                    grid.add(q_cand)
                q_floor = max(min_q, (int(required_qty * frac) // step) * step)
                if min_q <= q_floor <= max_q:
                    grid.add(q_floor)
        # Also include exact remainder-filling amounts relative to other suppliers' capacities.
        for other in candidates:
            if other is c:
                continue
            rem = required_qty - (other["packing"]["capacity"] or 0)
            if rem > 0:
                for q_rem in (
                    (rem // step) * step,
                    packing.round_order(rem, c["moq"], step),
                ):
                    if min_q <= q_rem <= max_q:
                        grid.add(q_rem)
        options_per_sup.append(sorted(grid))

    best_feasible: tuple[tuple[Any, ...], list[int]] | None = None
    best_partial: tuple[tuple[Any, ...], list[int]] | None = None

    # Depth-first bounded search (small supplier count per SKU, typically <= 6).
    ordered_idx = sorted(range(n), key=lambda i: (candidates[i]["unit_cost_dec"], candidates[i]["stage_days"]))
    # Cap candidate pool to top 6 ordered suppliers to keep search strictly bounded.
    search_idx = ordered_idx[:6]
    m = len(search_idx)
    suffix_max = [0] * (m + 1)
    for k in range(m - 1, -1, -1):
        suffix_max[k] = suffix_max[k + 1] + max(options_per_sup[search_idx[k]])

    chosen = [0] * n

    def dfs(pos: int, qty_sum: int, cost_sum: Decimal, sup_count: int) -> None:
        nonlocal best_feasible, best_partial
        if effective_budget is not None and cost_sum > effective_budget:
            return
        if pos == m:
            if qty_sum == 0 or sup_count < require_min_suppliers:
                return
            shortage = max(0, required_qty - qty_sum)
            over = max(0, qty_sum - required_qty)
            if shortage == 0:
                score = (over, cost_sum, sup_count)
                if best_feasible is None or score < best_feasible[0]:
                    best_feasible = (score, chosen.copy())
            else:
                score = (shortage, cost_sum, -qty_sum)
                if best_partial is None or score < best_partial[0]:
                    best_partial = (score, chosen.copy())
            return

        idx = search_idx[pos]
        if qty_sum + suffix_max[pos] < required_qty and best_feasible is not None:
            return
        if sup_count + (m - pos) < require_min_suppliers:
            return
        # If already >= required_qty, only 0 makes sense (never add unnecessary suppliers/over-purchase).
        opts = [0] if qty_sum >= required_qty else options_per_sup[idx]
        unit_c = candidates[idx]["unit_cost_dec"]
        for q in opts:
            if q > 0 and effective_budget is not None and cost_sum + (Decimal(q) * unit_c) > effective_budget:
                continue
            chosen[idx] = q
            dfs(pos + 1, qty_sum + q, cost_sum + (Decimal(q) * unit_c), sup_count + (1 if q > 0 else 0))
        chosen[idx] = 0

    dfs(0, 0, Decimal(0), 0)
    picked = best_feasible[1] if best_feasible else (best_partial[1] if best_partial else None)
    if picked is None:
        return None
    total_qty = sum(picked)
    return {
        "feasible": best_feasible is not None,
        "quantities": picked,
        "total_qty": total_qty,
        "shortage_qty": max(0, required_qty - total_qty),
        "over_purchase_qty": max(0, total_qty - required_qty),
    }


def _build_allocation_row(
    cand: dict[str, Any],
    qty: int,
    freight_unit: Decimal | None,
    effective_budget: Decimal | None,
) -> dict[str, Any]:
    goods = (Decimal(qty) * cand["unit_cost_dec"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    freight_amt = (
        (Decimal(qty) * freight_unit).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if freight_unit is not None
        else None
    )
    total_known = (goods + freight_amt) if freight_amt is not None else None
    budget_pct = (
        float(((goods * Decimal(100)) / effective_budget).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        if effective_budget and effective_budget > 0
        else None
    )
    boxes = packing.boxes(cand["packing"], qty)
    return {
        "supplier_id": cand["supplier_id"],
        "supplier_name": cand["name"],
        "quote_id": cand["quote_id"],
        "quote_version": cand["version"],
        "qty": qty,
        "unit_cost": cand["unit_cost"],
        "currency": cand["quote_currency"],
        "moq": cand["moq"],
        "packing_multiple": cand["packing"]["multiple"],
        "packing_source": cand["packing"]["source"],
        "batch_capacity": cand["packing"]["capacity"],
        "boxes": boxes,
        "goods_amount": _money(goods),
        "freight_amount": _money(freight_amt) if freight_amt is not None else None,
        "total_known_cost": _money(total_known) if total_known is not None else None,
        "budget_share_pct": budget_pct,
        "lead_time_days": cand["lead_time_days"],
        "transit_days": cand["transit_days"],
        "stage_days": cand["stage_days"],
        "supplier_delivery_date": cand["supplier_delivery_date"],
        "domestic_arrival_date": cand["domestic_arrival_date"],
        "overseas_sellable_date": cand["overseas_sellable_date"],
        "risk_flag": cand["risk_flag"],
        "risk_reasons": cand["risk_reasons"],
    }


def compare_quotes_and_plan_schemes(
    db: Session,
    user: UserContext,
    scope_ctx: dict[str, Any],
    fulfillment_data: dict[str, Any],
) -> dict[str, Any] | None:
    """Compare latest quotes on SKU and generate deterministic schemes & constraints."""
    sku: SKU | None = scope_ctx["sku"]
    if sku is None:
        return None

    req = scope_ctx["req"]
    anchor: date = scope_ctx["anchor_date"]
    target_stage: str = req.target_stage
    transit_days: int = scope_ctx["effective_transit_days"]
    required_qty: int | None = scope_ctx["effective_qty"]
    required_days: int | None = scope_ctx["required_days"]
    target_currency: str = scope_ctx["effective_currency"] or sku.currency

    # Map supplier fulfillment cards for quick lookup.
    sup_cards = {c["supplier_id"]: c for c in fulfillment_data["suppliers"]}

    # Query ALL SupplierQuote rows for SKU ordered by latest version per supplier.
    stmt = (
        select(SupplierQuote, Supplier)
        .join(Supplier, Supplier.id == SupplierQuote.supplier_id)
        .where(SupplierQuote.sku_id == sku.id)
        .order_by(Supplier.id, SupplierQuote.version_no.desc())
    )
    seen_suppliers: set[str] = set()
    active_quotes: list[dict[str, Any]] = []
    eliminated_suppliers: list[dict[str, Any]] = []
    currencies_seen: set[str] = set()

    for q, sup in db.execute(stmt):
        if sup.id in seen_suppliers:
            continue
        seen_suppliers.add(sup.id)

        if sup.status != "active":
            eliminated_suppliers.append({
                "supplier_id": sup.id,
                "supplier_name": sup.name,
                "quote_version": q.version_no,
                "reason": f"供应商已停用（最新报价 V{q.version_no} 作废，不退用旧版本）",
            })
            continue
        if q.unit_cost <= 0 or q.moq < 1 or q.lead_time_days < 1:
            eliminated_suppliers.append({
                "supplier_id": sup.id,
                "supplier_name": sup.name,
                "quote_version": q.version_no,
                "reason": f"最新报价 V{q.version_no} 单价/MOQ/交期无效（不回退旧版）",
            })
            continue

        currencies_seen.add(q.currency)
        fx_rate, fx_ver = _fx_rate(db, q.currency, target_currency, anchor)
        if q.currency != target_currency and fx_rate is None:
            eliminated_suppliers.append({
                "supplier_id": sup.id,
                "supplier_name": sup.name,
                "quote_version": q.version_no,
                "reason": f"报价币种 {q.currency} 与目标币种 {target_currency} 不一致，且缺少生效汇率，不做跨币种价格排名",
            })
            continue

        pack = packing.describe(sku, sup.id)
        card = sup_cards.get(sup.id)
        sup_deliv = anchor + timedelta(days=q.lead_time_days)
        dom_arrival = sup_deliv
        os_sellable = dom_arrival + timedelta(days=transit_days)
        stage_days = q.lead_time_days if target_stage in ("supplier_delivery", "domestic_arrival") else (q.lead_time_days + transit_days)

        eff_unit_cost = (q.unit_cost * fx_rate).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) if fx_rate else q.unit_cost
        obs = card["observed"] if card else None
        master_qc = float(sup.qc_pass_rate)
        master_ot = float(sup.on_time_rate)
        obs_qc = obs["observed_qc_pass_rate"] if obs and obs["qc_total_qty"] > 0 else None
        obs_ot = obs["observed_on_time_full_rate"] if obs and obs["due_po_count"] > 0 else None

        active_quotes.append({
            "supplier_id": sup.id,
            "code": sup.code,
            "name": sup.name,
            "quote_id": q.id,
            "version": q.version_no,
            "quote_currency": q.currency,
            "target_currency": target_currency,
            "fx_version": fx_ver,
            "raw_unit_cost": float(q.unit_cost),
            "unit_cost": float(eff_unit_cost.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "unit_cost_dec": eff_unit_cost,
            "moq": q.moq,
            "lead_time_days": q.lead_time_days,
            "transit_days": transit_days,
            "stage_days": stage_days,
            "supplier_delivery_date": sup_deliv.isoformat(),
            "domestic_arrival_date": dom_arrival.isoformat(),
            "overseas_sellable_date": os_sellable.isoformat(),
            "packing": pack,
            "master_on_time_rate": master_ot,
            "master_qc_pass_rate": master_qc,
            "observed_on_time_rate": obs_ot,
            "observed_qc_pass_rate": obs_qc,
            "due_po_count": obs["due_po_count"] if obs else 0,
            "qc_total_qty": obs["qc_total_qty"] if obs else 0,
            "sample_sufficiency": obs["sample_sufficiency"] if obs else "insufficient",
            "risk_flag": card["risk_flag"] if card else "watch",
            "risk_reasons": card["risk_reasons"] if card else [],
            "deadline_met": required_days is None or stage_days <= required_days,
            "delay_over_deadline_days": max(0, stage_days - required_days) if required_days is not None else 0,
        })

    if sku.default_supplier_id and sku.default_supplier_id not in seen_suppliers:
        def_sup = db.get(Supplier, sku.default_supplier_id)
        eliminated_suppliers.append({
            "supplier_id": sku.default_supplier_id,
            "supplier_name": def_sup.name if def_sup else sku.default_supplier_id,
            "quote_version": None,
            "reason": "默认供应商暂无有效报价版本（不可凭商品默认成本冒充最新报价）",
        })

    # Also collect Agent 12 read-only strategy/offers if replenishment context is available or compatible.
    agent12_report: dict[str, Any] | None = None
    repl_plan = scope_ctx["repl_plan"]
    if repl_plan and not repl_plan.get("blocks"):
        try:
            proj = compare_supply(repl_plan)
            agent12_report = agent12_strategy(
                db,
                scope_ctx["scoped_user"],
                sku,
                repl_plan,
                proj,
                StrategyOptions(currency=repl_plan["currency"]),
            )
        except Exception:
            agent12_report = None

    freight_unit, freight_source, freight_kind = _resolve_freight_unit(
        db, scope_ctx, sku, target_currency, agent12_report
    )

    # Check warehouse monthly budget cap if receiving warehouse is specified.
    warehouse_budget_info: dict[str, Any] | None = None
    warehouse_available: Decimal | None = None
    receiving_id = scope_ctx["effective_receiving_id"]
    if receiving_id:
        lim = limits.summary(db, scope_ctx["scoped_user"], receiving_id, target_currency, anchor)
        warehouse_budget_info = {
            "warehouse_id": receiving_id,
            "currency": target_currency,
            "month": lim["month"],
            "cap": float(lim["amount"]) if lim["amount"] is not None else None,
            "reserved": float(lim["reserved"]),
            "spent": float(lim["spent"]),
            "available": float(lim["available"]) if lim["available"] is not None else None,
        }
        if lim["available"] is not None:
            warehouse_available = Decimal(str(lim["available"]))

    user_budget: Decimal | None = Decimal(req.budget) if req.budget is not None else None
    effective_budget_candidates = [x for x in (user_budget, warehouse_available) if x is not None]
    effective_budget = min(effective_budget_candidates) if effective_budget_candidates else None

    multi_currency_blocked = False
    if req.currency is None and len(currencies_seen) > 1:
        # Check if all seen currencies have valid FX to target_currency.
        if any(_fx_rate(db, c, target_currency, anchor)[0] is None for c in currencies_seen):
            multi_currency_blocked = True

    if scope_ctx["entry_mode"] != "comparison" or required_qty is None or required_qty <= 0:
        return {
            "sku_code": sku.sku_code,
            "sku_title": sku.title,
            "entry_mode": scope_ctx["entry_mode"],
            "target_currency": target_currency,
            "multi_currency_blocked": multi_currency_blocked,
            "quotes": active_quotes,
            "eliminated_suppliers": eliminated_suppliers,
            "freight_unit": float(freight_unit) if freight_unit is not None else None,
            "freight_source": freight_source,
            "freight_kind": freight_kind,
            "warehouse_budget": warehouse_budget_info,
            "effective_budget": float(effective_budget) if effective_budget is not None else None,
            "schemes": [],
            "excluded_costs": _excluded_costs(freight_unit),
            "facts_vs_estimates": _provenance_buckets(
                scope_ctx, freight_unit, freight_source, freight_kind, warehouse_budget_info
            ),
        }

    # Precompute single-supplier rounded evaluation for each active quote.
    for q in active_quotes:
        step = q["packing"]["multiple"]
        cap = q["packing"]["capacity"]
        rounded = packing.round_order(required_qty, q["moq"], step)
        over = max(0, rounded - required_qty)
        goods = (Decimal(rounded) * q["unit_cost_dec"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        freight_amt = (
            (Decimal(rounded) * freight_unit).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if freight_unit is not None
            else None
        )
        total_known = (goods + freight_amt) if freight_amt is not None else None

        blockers: list[str] = []
        if not q["deadline_met"]:
            blockers.append(
                f"交期超限（需 {q['stage_days']} 天 > 目标 {required_days} 天，超 {q['delay_over_deadline_days']} 天）"
            )
        if cap is not None and rounded > cap:
            blockers.append(f"超出单批产能（取整后 {rounded} 件 > 单批上限 {cap} 件）")
        if effective_budget is not None and goods > effective_budget:
            blockers.append(
                f"超出预算上限（货款 {target_currency} {goods:.2f} > 可用预算 {target_currency} {effective_budget:.2f}）"
            )

        # Max deliverable qty respecting packing, MOQ, capacity, and budget (independent of deadline).
        max_cap = cap if cap is not None else rounded
        if effective_budget is not None and q["unit_cost_dec"] > 0:
            max_cap = min(max_cap, (int(effective_budget // q["unit_cost_dec"]) // step) * step)
        min_valid = packing.round_order(q["moq"], q["moq"], step)
        max_deliverable = min(rounded, max_cap) if max_cap >= min_valid else 0

        q["single_eval"] = {
            "allocated_qty": rounded,
            "over_purchase_qty": over,
            "goods_amount": _money(goods),
            "freight_amount": _money(freight_amt) if freight_amt is not None else None,
            "total_known_cost": _money(total_known) if total_known is not None else None,
            "feasible": not blockers,
            "blockers": blockers,
            "max_deliverable_qty": max_deliverable,
        }

    # Build the 4 required schemes.
    schemes: list[dict[str, Any]] = []
    feasible_singles = [q for q in active_quotes if q["single_eval"]["feasible"]]

    def _make_single_scheme(
        code: str,
        name: str,
        key_fn,
        rationale_fn,
    ) -> dict[str, Any]:
        if feasible_singles:
            best = min(feasible_singles, key=key_fn)
            se = best["single_eval"]
            alloc = _build_allocation_row(best, se["allocated_qty"], freight_unit, effective_budget)
            a12_link = _match_agent12_offer(agent12_report, best["supplier_id"], se["allocated_qty"], repl_plan)
            return {
                "scheme_code": code,
                "scheme_name": name,
                "feasible": True,
                "currency": target_currency,
                "requested_qty": required_qty,
                "allocated_qty": se["allocated_qty"],
                "deliverable_qty": se["allocated_qty"],
                "shortage_qty": 0,
                "over_purchase_qty": se["over_purchase_qty"],
                "total_goods_amount": se["goods_amount"],
                "total_freight_amount": se["freight_amount"],
                "total_known_cost": se["total_known_cost"],
                "budget_used_pct": alloc["budget_share_pct"],
                "max_stage_days": best["stage_days"],
                "expected_dates": {
                    "supplier_delivery_date": best["supplier_delivery_date"],
                    "domestic_arrival_date": best["domestic_arrival_date"],
                    "overseas_sellable_date": best["overseas_sellable_date"],
                },
                "allocations": [alloc],
                "blocking_reasons": [],
                "negotiation_conditions": [],
                "rationale": rationale_fn(best),
                "execution_mode": "agent12_handoff_ready" if a12_link["supported"] else "trial_only",
                "agent12_link": a12_link,
            }

        # Infeasible: summarize exact blockers and max deliverable qty across active quotes.
        if not active_quotes:
            return {
                "scheme_code": code,
                "scheme_name": name,
                "feasible": False,
                "currency": target_currency,
                "requested_qty": required_qty,
                "allocated_qty": 0,
                "deliverable_qty": 0,
                "shortage_qty": required_qty,
                "over_purchase_qty": 0,
                "total_goods_amount": 0.0,
                "total_freight_amount": None,
                "total_known_cost": None,
                "budget_used_pct": None,
                "max_stage_days": None,
                "expected_dates": None,
                "allocations": [],
                "blocking_reasons": ["无符合目标币种的有效供应商报价"],
                "negotiation_conditions": ["请先补录有效报价或核实供应商启用状态"],
                "rationale": "当前无可用报价，无法生成单供应商采购方案。",
                "execution_mode": "trial_only",
                "agent12_link": {"supported": False, "reason": "无可行单供应商方案"},
            }

        closest = min(active_quotes, key=key_fn)
        se = closest["single_eval"]
        deliv = se["max_deliverable_qty"] if closest["deadline_met"] else 0
        allocs = [_build_allocation_row(closest, deliv, freight_unit, effective_budget)] if deliv > 0 else []
        neg: list[str] = []
        if not closest["deadline_met"]:
            neg.append(f"需与 {closest['name']} 协商交期缩短 {closest['delay_over_deadline_days']} 天（当前 {closest['stage_days']} 天）")
        if closest["packing"]["capacity"] and se["allocated_qty"] > closest["packing"]["capacity"]:
            neg.append(f"需将单批产能上限从 {closest['packing']['capacity']} 件扩至 {se['allocated_qty']} 件，或改用多供应商分单")
        if effective_budget is not None and se["goods_amount"] > float(effective_budget):
            short_money = Decimal(str(se["goods_amount"])) - effective_budget
            neg.append(f"需追加预算 {target_currency} {short_money:.2f}，或协商降价/缩减需求量")
        return {
            "scheme_code": code,
            "scheme_name": name,
            "feasible": False,
            "currency": target_currency,
            "requested_qty": required_qty,
            "allocated_qty": deliv,
            "deliverable_qty": deliv,
            "shortage_qty": max(0, required_qty - deliv),
            "over_purchase_qty": 0,
            "total_goods_amount": allocs[0]["goods_amount"] if allocs else 0.0,
            "total_freight_amount": allocs[0]["freight_amount"] if allocs else None,
            "total_known_cost": allocs[0]["total_known_cost"] if allocs else None,
            "budget_used_pct": allocs[0]["budget_share_pct"] if allocs else None,
            "max_stage_days": closest["stage_days"],
            "expected_dates": {
                "supplier_delivery_date": closest["supplier_delivery_date"],
                "domestic_arrival_date": closest["domestic_arrival_date"],
                "overseas_sellable_date": closest["overseas_sellable_date"],
            },
            "allocations": allocs,
            "blocking_reasons": se["blockers"],
            "negotiation_conditions": neg,
            "rationale": f"按该策略首选 {closest['name']}，但受硬约束限制不可整单满足：{'；'.join(se['blockers'])}。",
            "execution_mode": "trial_only",
            "agent12_link": {"supported": False, "reason": "方案未通过硬约束，不可带入拟单"},
        }

    schemes.append(_make_single_scheme(
        "lowest_cost",
        "最低成本方案",
        lambda q: (q["unit_cost_dec"], q["single_eval"]["goods_amount"], q["stage_days"], q["supplier_id"]),
        lambda q: f"在满足交期、包装与预算前提下货款最低：{q['name']} V{q['version']} 单价 {target_currency} {q['unit_cost']:.2f}。",
    ))
    schemes.append(_make_single_scheme(
        "fastest_delivery",
        "最快交付方案",
        lambda q: (q["stage_days"], -((q["observed_on_time_rate"] if q["observed_on_time_rate"] is not None else q["master_on_time_rate"])), q["unit_cost_dec"], q["supplier_id"]),
        lambda q: f"交付周期最短：{q['name']} V{q['version']} 合计 {q['stage_days']} 天（工厂 {q['lead_time_days']}d + 头程 {q['transit_days']}d）。",
    ))
    schemes.append(_make_single_scheme(
        "quality_first",
        "质量优先方案",
        lambda q: (
            -(q["observed_qc_pass_rate"] if q["observed_qc_pass_rate"] is not None and q["qc_total_qty"] >= 20 else q["master_qc_pass_rate"]),
            -(q["observed_on_time_rate"] if q["observed_on_time_rate"] is not None and q["due_po_count"] >= 2 else q["master_on_time_rate"]),
            q["stage_days"],
            q["unit_cost_dec"],
            q["supplier_id"],
        ),
        lambda q: (
            f"质量与履约最稳健：{q['name']}（"
            + (f"实测质检合格率 {q['observed_qc_pass_rate']:.1%}" if q["observed_qc_pass_rate"] is not None else f"主档质检 {q['master_qc_pass_rate']:.1%}，实测样本不足")
            + "）。"
        ),
    ))

    # Scheme 4: Multi-supplier split-order scheme.
    deadline_pool = [q for q in active_quotes if q["deadline_met"]]
    split_res = _solve_bounded_exact(
        deadline_pool,
        required_qty,
        effective_budget,
        require_min_suppliers=2 if len(deadline_pool) >= 2 else 1,
    )
    if split_res is None and len(deadline_pool) >= 2:
        # Fallback check if 2 suppliers couldn't fit budget/MOQ, check if 1 supplier can.
        split_res = _solve_bounded_exact(deadline_pool, required_qty, effective_budget, require_min_suppliers=1)

    if split_res and split_res["total_qty"] > 0:
        allocs = [
            _build_allocation_row(deadline_pool[i], qty, freight_unit, effective_budget)
            for i, qty in enumerate(split_res["quantities"])
            if qty > 0
        ]
        tot_goods = sum((Decimal(str(a["goods_amount"])) for a in allocs), Decimal(0))
        tot_freight = (
            sum((Decimal(str(a["freight_amount"])) for a in allocs), Decimal(0))
            if all(a["freight_amount"] is not None for a in allocs)
            else None
        )
        tot_known = (tot_goods + tot_freight) if tot_freight is not None else None
        max_stage = max(a["stage_days"] for a in allocs)
        slowest = max(allocs, key=lambda a: a["stage_days"])
        split_feasible = split_res["feasible"] and len(allocs) >= 2
        blockers: list[str] = []
        neg: list[str] = []
        if not split_res["feasible"]:
            blockers.append(f"受限于交期、单批产能、包装倍数或预算，多供应商最多可交付 {split_res['total_qty']} 件（仍缺 {split_res['shortage_qty']} 件）")
            if effective_budget is not None:
                neg.append("核实是否可提高本次采购预算或调整各家单批产能")
        elif len(allocs) < 2:
            blockers.append("当前仅 1 家有效且交期合规的供应商，无法形成多供应商分单")
            neg.append("需引入至少 1 家交期合规的备选供应商报价")
        schemes.append({
            "scheme_code": "split_order",
            "scheme_name": "多供应商分单方案",
            "feasible": split_feasible,
            "currency": target_currency,
            "requested_qty": required_qty,
            "allocated_qty": split_res["total_qty"],
            "deliverable_qty": split_res["total_qty"],
            "shortage_qty": split_res["shortage_qty"],
            "over_purchase_qty": split_res["over_purchase_qty"],
            "total_goods_amount": _money(tot_goods),
            "total_freight_amount": _money(tot_freight) if tot_freight is not None else None,
            "total_known_cost": _money(tot_known) if tot_known is not None else None,
            "budget_used_pct": float(((tot_goods * Decimal(100)) / effective_budget).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if effective_budget and effective_budget > 0 else None,
            "max_stage_days": max_stage,
            "expected_dates": {
                "supplier_delivery_date": slowest["supplier_delivery_date"],
                "domestic_arrival_date": slowest["domestic_arrival_date"],
                "overseas_sellable_date": slowest["overseas_sellable_date"],
            },
            "allocations": allocs,
            "blocking_reasons": blockers,
            "negotiation_conditions": neg,
            "rationale": (
                f"按 {len(allocs)} 家供应商组合分单，合计 {split_res['total_qty']} 件，每家均严守 MOQ、包装倍数与单批产能上限（未通过多批拆分绕过单批产能）。"
                if split_feasible
                else f"分单试算合计可交付 {split_res['total_qty']} 件，未完全满足分单目标：{'；'.join(blockers)}。"
            ),
            "execution_mode": "trial_only",
            "agent12_link": {
                "supported": False,
                "reason": "仅试算 · Agent 12 当前单次草稿仅支持单供应商建单，多供应商分单需按各家分配逐笔确认",
            },
        })
    else:
        split_blockers = (
            ["无交期合规供应商"]
            if not deadline_pool
            else ["在交期、MOQ、包装倍数与预算约束下，没有任何可执行的供应商组合"]
        )
        schemes.append({
            "scheme_code": "split_order",
            "scheme_name": "多供应商分单方案",
            "feasible": False,
            "currency": target_currency,
            "requested_qty": required_qty,
            "allocated_qty": 0,
            "deliverable_qty": 0,
            "shortage_qty": required_qty,
            "over_purchase_qty": 0,
            "total_goods_amount": 0.0,
            "total_freight_amount": None,
            "total_known_cost": None,
            "budget_used_pct": None,
            "max_stage_days": None,
            "expected_dates": None,
            "allocations": [],
            "blocking_reasons": split_blockers,
            "negotiation_conditions": ["放宽到货交期、追加预算或下调起订量后重新试算"],
            "rationale": "；".join(split_blockers),
            "execution_mode": "trial_only",
            "agent12_link": {"supported": False, "reason": "仅试算 · 当前无可行分单组合"},
        })

    return {
        "sku_code": sku.sku_code,
        "sku_title": sku.title,
        "entry_mode": scope_ctx["entry_mode"],
        "target_currency": target_currency,
        "multi_currency_blocked": multi_currency_blocked,
        "required_qty": required_qty,
        "qty_source": scope_ctx["qty_source"],
        "required_days": required_days,
        "target_stage": target_stage,
        "transit_days": transit_days,
        "transit_source": scope_ctx["transit_source"],
        "user_budget": float(user_budget) if user_budget is not None else None,
        "warehouse_budget": warehouse_budget_info,
        "effective_budget": float(effective_budget) if effective_budget is not None else None,
        "freight_unit": float(freight_unit) if freight_unit is not None else None,
        "freight_source": freight_source,
        "freight_kind": freight_kind,
        "quotes": active_quotes,
        "eliminated_suppliers": eliminated_suppliers,
        "schemes": schemes,
        "excluded_costs": _excluded_costs(freight_unit),
        "facts_vs_estimates": _provenance_buckets(
            scope_ctx, freight_unit, freight_source, freight_kind, warehouse_budget_info
        ),
        "agent12_context": {
            "linked": repl_plan is not None,
            "recommendation_id": scope_ctx["rec"].id if scope_ctx["rec"] else None,
            "recommended_qty": repl_plan["recommended_qty"] if repl_plan else None,
            "plan_hash": repl_plan["plan_hash"] if repl_plan else None,
            "blocks": repl_plan["blocks"] if repl_plan else [],
        },
    }


def _match_agent12_offer(
    agent12_report: dict[str, Any] | None,
    supplier_id: str,
    qty: int,
    repl_plan: dict[str, Any] | None,
) -> dict[str, Any]:
    if not repl_plan or not agent12_report:
        return {
            "supported": False,
            "reason": "未从 Agent 12 补货建议带入或 Agent 12 当前存在阻塞项，仅可在本页试算",
        }
    offer = next((o for o in agent12_report.get("offers", []) if o["supplier_id"] == supplier_id), None)
    if not offer:
        return {"supported": False, "reason": "Agent 12 当前同币种报价策略未匹配该供应商"}
    case = next((c for c in offer.get("cases", []) if c["qty"] == qty and c.get("cost_complete")), None)
    if not case:
        return {
            "supported": False,
            "reason": f"Agent 12 策略试算方案中无 {qty} 件对应完整成本 choice_id（不伪造 choice_id），需经复核确认或回补货页重选",
        }
    return {
        "supported": True,
        "plan_hash": repl_plan["plan_hash"],
        "choice_id": case["choice_id"],
        "options": agent12_report["options"],
        "route": case["route"],
        "order_date": case["order_date"],
    }


def _excluded_costs(freight_unit: Decimal | None) -> list[str]:
    items = ["关税/清关杂费", "目的港查验及滞港费", "平台销售佣金与 FBA 仓储费"]
    if freight_unit is None:
        items.insert(0, "头程运费（缺报价，未计入总成本）")
    return items


def _provenance_buckets(
    scope_ctx: dict[str, Any],
    freight_unit: Decimal | None,
    freight_source: str,
    freight_kind: str,
    warehouse_budget_info: dict[str, Any] | None,
) -> dict[str, list[str]]:
    req = scope_ctx["req"]
    facts = [
        "采购订单行、实收质检分桶（良品/次品/待检）与交期变更留痕",
        "各供应商最新报价版本、MOQ、包装倍数与单批产能设置",
    ]
    if warehouse_budget_info and warehouse_budget_info["cap"] is not None:
        facts.append(
            f"收货仓 {warehouse_budget_info['warehouse_id']} 月度预算余额 {warehouse_budget_info['currency']} {warehouse_budget_info['available']:.2f}"
        )
    estimates = [
        "供应商交货日、国内仓到货日（未含国内段短驳与质检排队）与海外可售日推算",
    ]
    if freight_kind == "estimate" and freight_unit is not None:
        estimates.append(f"头程单件运费：{freight_source}（{float(freight_unit):.2f}）")
    assumptions = []
    if req.required_qty is not None:
        assumptions.append(f"用户试算需求量 {req.required_qty} 件")
    if scope_ctx["required_days"] is not None:
        assumptions.append(f"目标周期 {scope_ctx['required_days']} 天（阶段：{req.target_stage}）")
    if scope_ctx["transit_source"] == "default_estimate":
        assumptions.append(f"默认按头程 {scope_ctx['effective_transit_days']} 天估算海外可售日")
    if req.budget is not None:
        assumptions.append(f"用户试算预算上限 {float(req.budget):.2f}")
    if freight_kind == "assumption" and freight_unit is not None:
        assumptions.append(f"用户假设单件运费 {float(freight_unit):.2f}")
    return {"facts": facts, "estimates": estimates, "assumptions": assumptions}
