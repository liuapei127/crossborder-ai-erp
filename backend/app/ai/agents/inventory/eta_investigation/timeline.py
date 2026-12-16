"""Deterministic multi-shipment joint arrival timeline and stockout simulation engine.

Conventions (aligned with procurement/projection.py and Agent 07 benchmark):
- Day 1 is as_of + 1 day (the next selling day).
- Start-of-day arrival becomes sellable (after arrival_buffer_days), then daily demand is deducted.
- Unmet demand is lost (no backorders / no demand carryover).
- Multiple shipments for the same (sku_id, warehouse_id) are merged onto a single timeline BEFORE
  computing stockout windows so overlapping shortage days are NEVER double-counted.
- Planned baseline shortage vs delay-added incremental shortage are separated day-by-day:
  delay_added_lost[d] = max(0, current_lost[d] - planned_lost[d]).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING
from typing import Any


def _run_daily_curve(
    *,
    as_of: date,
    initial_available: int,
    daily_demand: Decimal | list[int],
    horizon_days: int,
    arrivals_by_day: dict[int, int],
    arrivals_detail: dict[int, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Run one deterministic daily inventory simulation curve."""
    balance = max(0, int(initial_available))
    path = daily_demand if isinstance(daily_demand, list) else None
    if path is not None and len(path) != horizon_days:
        raise ValueError("逐日需求序列长度与推演天数不一致")
    rate = Decimal(str(daily_demand)) if path is None else None

    total_lost = 0
    previous_cum = 0
    rows: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = []

    for day in range(1, horizon_days + 1):
        day_date = as_of + timedelta(days=day)
        if path is not None:
            need = max(0, int(path[day - 1]))
        else:
            cum = int((rate * day).to_integral_value(rounding=ROUND_CEILING))
            need, previous_cum = max(0, cum - previous_cum), cum

        opening = balance
        incoming = max(0, int(arrivals_by_day.get(day, 0)))
        before_sales = opening + incoming
        lost = max(0, need - before_sales)
        ending = max(0, before_sales - need)
        balance = ending
        total_lost += lost

        if lost > 0:
            if not windows or windows[-1]["end_day"] != day - 1:
                windows.append({
                    "start_day": day,
                    "end_day": day,
                    "start_date": day_date.isoformat(),
                    "end_date": day_date.isoformat(),
                    "days": 1,
                    "lost_qty": lost,
                })
            else:
                windows[-1]["end_day"] = day
                windows[-1]["end_date"] = day_date.isoformat()
                windows[-1]["days"] += 1
                windows[-1]["lost_qty"] += lost

        rows.append({
            "day": day,
            "date": day_date.isoformat(),
            "opening_available": opening,
            "incoming_qty": incoming,
            "incoming_shipments": (arrivals_detail or {}).get(day, []),
            "demand_qty": need,
            "ending_available": ending,
            "lost_qty": lost,
        })

    first_gap_day = windows[0]["start_day"] if windows else None
    first_gap_date = windows[0]["start_date"] if windows else None
    stockout_days = sum(w["days"] for w in windows)

    # Recovery day: first day after a stockout where incoming supply restores full coverage (lost == 0).
    recovery_day: int | None = None
    recovery_date: str | None = None
    if first_gap_day is not None:
        for row in rows:
            if row["day"] > first_gap_day and row["incoming_qty"] > 0 and row["lost_qty"] == 0:
                recovery_day = row["day"]
                recovery_date = row["date"]
                break

    scheduled_days = [d for d, q in arrivals_by_day.items() if q > 0 and 1 <= d <= horizon_days]
    last_arrival_day = max(scheduled_days) if scheduled_days else None
    if last_arrival_day is None:
        uncovered_demand_qty = total_lost
    else:
        uncovered_demand_qty = sum(r["lost_qty"] for r in rows if r["day"] >= last_arrival_day)

    return {
        "first_stockout_day": first_gap_day,
        "first_stockout_date": first_gap_date,
        "stockout_windows": windows,
        "total_stockout_days": stockout_days,
        "total_shortage_qty": total_lost,
        "recovery_day": recovery_day,
        "recovery_date": recovery_date,
        "last_arrival_day": last_arrival_day,
        "uncovered_demand_qty": uncovered_demand_qty,
        "ending_available": balance,
        "daily": rows,
    }


def _to_date(val: date | str | None) -> date | None:
    if val is None:
        return None
    if isinstance(val, date):
        return val
    return date.fromisoformat(str(val))


def simulate_joint_timeline(
    *,
    as_of: date,
    initial_available: int | None,
    daily_demand: Decimal | float | int | list[int] | None,
    shipments: list[dict[str, Any]],
    horizon_days: int = 30,
    arrival_buffer_days: int = 0,
    extra_arrivals_by_day: dict[int, int] | None = None,
    eta_overrides: dict[str, date | None] | None = None,
) -> dict[str, Any]:
    """Simulate unified multi-shipment supply vs demand for a single (sku_id, warehouse_id).

    Each item in `shipments` should provide:
      - shipment_no: str
      - remaining_qty: int (already net of partial receipts; 0 for delivered/cancelled)
      - planned_eta: date | str | None
      - estimated_eta: date | str | None
      - status: str ("shipped" | "delayed" | ...)
      - arrived_not_shelved: bool (optional)
      - is_focus: bool (optional)
    """
    buffer_days = max(0, int(arrival_buffer_days))
    overrides = eta_overrides or {}

    current_arrivals: dict[int, int] = defaultdict(int)
    current_detail: dict[int, list[dict[str, Any]]] = defaultdict(list)
    planned_arrivals: dict[int, int] = defaultdict(int)

    excluded_shipments: list[dict[str, Any]] = []
    included_shipments: list[dict[str, Any]] = []

    for shp in shipments:
        rem = int(shp.get("remaining_qty", 0) or 0)
        status = str(shp.get("status") or "")
        s_type = str(shp.get("shipment_type") or "fba_inbound")
        sno = str(shp.get("shipment_no") or shp.get("id") or "")
        if s_type != "fba_inbound":
            excluded_shipments.append({"shipment_no": sno, "qty": rem, "reason": f"非 FBA 补给单据({s_type})"})
            continue
        if status in ("delivered", "cancelled", "draft", "ready") or rem <= 0:
            excluded_shipments.append({"shipment_no": sno, "qty": rem, "reason": f"状态 {status} 或剩余在途为 0"})
            continue

        p_eta = _to_date(shp.get("planned_eta"))
        e_eta = overrides[sno] if sno in overrides else _to_date(shp.get("estimated_eta"))
        arrived_not_shelved = bool(shp.get("arrived_not_shelved"))

        if e_eta is None:
            excluded_shipments.append({"shipment_no": sno, "qty": rem, "reason": "缺少预计 ETA，不计入可售供给"})
        else:
            sellable_date = e_eta + timedelta(days=buffer_days)
            day_idx = (sellable_date - as_of).days
            if arrived_not_shelved and day_idx <= 0:
                excluded_shipments.append({
                    "shipment_no": sno,
                    "qty": rem,
                    "reason": "承运已到仓但仓库未签收上架，暂不计入可售",
                })
            elif day_idx <= 0:
                excluded_shipments.append({
                    "shipment_no": sno,
                    "qty": rem,
                    "reason": f"预计可售日 {sellable_date.isoformat()} 已逾期未签收，不自动视作可售",
                })
            elif day_idx > horizon_days:
                excluded_shipments.append({
                    "shipment_no": sno,
                    "qty": rem,
                    "reason": f"预计可售日 {sellable_date.isoformat()} 超出 {horizon_days} 天推演窗口",
                })
            else:
                current_arrivals[day_idx] += rem
                current_detail[day_idx].append({
                    "shipment_no": sno,
                    "qty": rem,
                    "eta": e_eta.isoformat(),
                    "sellable_date": sellable_date.isoformat(),
                    "is_focus": bool(shp.get("is_focus")),
                })
                included_shipments.append({
                    "shipment_no": sno,
                    "qty": rem,
                    "planned_eta": p_eta.isoformat() if p_eta else None,
                    "estimated_eta": e_eta.isoformat(),
                    "sellable_day": day_idx,
                    "sellable_date": sellable_date.isoformat(),
                    "is_focus": bool(shp.get("is_focus")),
                })

        # Planned baseline uses planned_eta if present, else estimated_eta.
        base_eta = p_eta or e_eta
        if base_eta is not None:
            base_sellable = base_eta + timedelta(days=buffer_days)
            base_day = (base_sellable - as_of).days
            if 1 <= base_day <= horizon_days and not (arrived_not_shelved and base_day <= 0):
                planned_arrivals[base_day] += rem

    for d, qty in (extra_arrivals_by_day or {}).items():
        if qty > 0 and 1 <= d <= horizon_days:
            current_arrivals[d] += int(qty)
            current_detail[d].append({
                "shipment_no": "REMEDY-SIM",
                "qty": int(qty),
                "eta": (as_of + timedelta(days=d)).isoformat(),
                "sellable_date": (as_of + timedelta(days=d)).isoformat(),
                "is_focus": False,
            })

    conventions = (
        f"业务基准日 {as_of.isoformat()}，第 1 天为次日 {(as_of + timedelta(days=1)).isoformat()}；"
        f"日初到货加 {buffer_days} 天上架缓冲后计入可售，随后扣减当日需求；缺货需求不结转。"
    )

    if initial_available is None or daily_demand is None or (not isinstance(daily_demand, list) and Decimal(str(daily_demand)) <= 0):
        return {
            "calculable": False,
            "reason": "缺少目的仓库存余额，暂停推演" if initial_available is None else "缺少近期有效销量，不臆测断货日期、缺货件数及恢复日期",
            "as_of": as_of.isoformat(),
            "horizon_days": horizon_days,
            "arrival_buffer_days": buffer_days,
            "initial_available": None if initial_available is None else max(0, int(initial_available)),
            "daily_demand": 0.0 if daily_demand == 0 else None,
            "conventions": conventions,
            "included_shipments": included_shipments,
            "excluded_shipments": excluded_shipments,
            "first_stockout_day": None,
            "first_stockout_date": None,
            "stockout_windows": [],
            "total_stockout_days": None,
            "total_shortage_qty": None,
            "planned_stockout_days": None,
            "planned_shortage_qty": None,
            "delay_added_stockout_days": None,
            "delay_added_shortage_qty": None,
            "delay_added_windows": [],
            "recovery_day": None,
            "recovery_date": None,
            "uncovered_demand_qty": None,
            "ending_available": None,
            "daily_series": [],
        }

    demand_input: Decimal | list[int] = (
        daily_demand if isinstance(daily_demand, list) else Decimal(str(daily_demand))
    )
    current = _run_daily_curve(
        as_of=as_of,
        initial_available=initial_available,
        daily_demand=demand_input,
        horizon_days=horizon_days,
        arrivals_by_day=current_arrivals,
        arrivals_detail=current_detail,
    )
    planned = _run_daily_curve(
        as_of=as_of,
        initial_available=initial_available,
        daily_demand=demand_input,
        horizon_days=horizon_days,
        arrivals_by_day=planned_arrivals,
    )

    delay_added_qty = 0
    delay_added_days = 0
    delay_added_windows: list[dict[str, Any]] = []
    merged_daily: list[dict[str, Any]] = []

    for cur_row, plan_row in zip(current["daily"], planned["daily"]):
        added = max(0, cur_row["lost_qty"] - plan_row["lost_qty"])
        if added > 0:
            delay_added_qty += added
            delay_added_days += 1
            d = cur_row["day"]
            if not delay_added_windows or delay_added_windows[-1]["end_day"] != d - 1:
                delay_added_windows.append({
                    "start_day": d,
                    "end_day": d,
                    "start_date": cur_row["date"],
                    "end_date": cur_row["date"],
                    "days": 1,
                    "lost_qty": added,
                })
            else:
                delay_added_windows[-1]["end_day"] = d
                delay_added_windows[-1]["end_date"] = cur_row["date"]
                delay_added_windows[-1]["days"] += 1
                delay_added_windows[-1]["lost_qty"] += added
        merged_daily.append({
            **cur_row,
            "planned_lost_qty": plan_row["lost_qty"],
            "delay_added_lost_qty": added,
        })

    return {
        "calculable": True,
        "reason": "",
        "as_of": as_of.isoformat(),
        "horizon_days": horizon_days,
        "arrival_buffer_days": buffer_days,
        "initial_available": max(0, int(initial_available)),
        "daily_demand": float(demand_input) if not isinstance(demand_input, list) else round(sum(demand_input) / len(demand_input), 2),
        "conventions": conventions,
        "included_shipments": included_shipments,
        "excluded_shipments": excluded_shipments,
        "first_stockout_day": current["first_stockout_day"],
        "first_stockout_date": current["first_stockout_date"],
        "stockout_windows": current["stockout_windows"],
        "total_stockout_days": current["total_stockout_days"],
        "total_shortage_qty": current["total_shortage_qty"],
        "planned_stockout_days": planned["total_stockout_days"],
        "planned_shortage_qty": planned["total_shortage_qty"],
        "delay_added_stockout_days": delay_added_days,
        "delay_added_shortage_qty": delay_added_qty,
        "delay_added_windows": delay_added_windows,
        "recovery_day": current["recovery_day"],
        "recovery_date": current["recovery_date"],
        "uncovered_demand_qty": current["uncovered_demand_qty"],
        "ending_available": current["ending_available"],
        "daily_series": merged_daily,
    }
