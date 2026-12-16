"""Supply events and lost-sales simulations. Read only, no inventory postings."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING

from sqlalchemy import select

from .packing import round_order
from app.models.entities import FbaShipmentPlan, FbaShipmentPlanItem, Shipment


def locked_batches(db, sku_id, warehouses, user, store_id):
    """Only approved reservations. The shipment takes over the moment a plan ships."""
    stmt = (select(FbaShipmentPlan, FbaShipmentPlanItem).join(FbaShipmentPlanItem)
            .where(FbaShipmentPlanItem.sku_id == sku_id, FbaShipmentPlan.status == "approved",
                   FbaShipmentPlan.to_warehouse_id.in_(list(warehouses)))
            .order_by(FbaShipmentPlanItem.id).execution_options(populate_existing=True))
    for plan, line in db.execute(stmt):
        if (store_id and plan.store_id != store_id) or (user and not user.can_access_store(plan.store_id)):
            continue
        qty = line.planned_qty - line.shipped_qty
        if qty > 0:
            yield plan, qty


def inbound_batches(db, sku_id, balances):
    """A transfer's plan line and shipment refer to the same goods. Never add the pool twice."""
    by_warehouse = defaultdict(list)
    ids = [b.warehouse_id for b in balances]
    shipments = db.scalars(select(Shipment).where(
        Shipment.warehouse_id.in_(ids), Shipment.sku_id == sku_id,
        Shipment.shipment_type == "fba_inbound", Shipment.status.in_(("shipped", "delayed"))
    ).order_by(Shipment.id).execution_options(populate_existing=True)).all()
    prefix = "fba-shipment:"
    line_ids = [s.request_key[len(prefix):] for s in shipments if s.request_key.startswith(prefix)]
    lines = {line.id: line for line in db.scalars(select(FbaShipmentPlanItem).where(
        FbaShipmentPlanItem.id.in_(line_ids), FbaShipmentPlanItem.sku_id == sku_id
    ).execution_options(populate_existing=True))} if line_ids else {}
    for shipment in shipments:
        qty = shipment.qty
        if shipment.request_key.startswith(prefix):
            line = lines.get(shipment.request_key[len(prefix):])
            qty = max(0, line.shipped_qty - line.received_qty) if line else 0
        by_warehouse[shipment.warehouse_id].append(
            (shipment.shipment_no, qty, shipment.estimated_eta))
    return by_warehouse


def simulate(initial, demand, days, arrivals):
    """Day 1 is the next selling day. Start-of-day arrivals, then sales. No backorders."""
    balance = initial
    # Integer forecast paths already use cumulative rounding at the store level.
    path = demand if isinstance(demand, list) else None
    if path is not None and len(path) != days:
        raise ValueError("逐日需求与推演天数不一致")
    rate = Decimal(str(demand)) if path is None else None
    total = previous = 0
    rows, gaps = [], []
    for day in range(1, days + 1):
        cumulative = (previous + path[day - 1] if path is not None else
                      int((rate * day).to_integral_value(rounding=ROUND_CEILING)))
        need, previous = cumulative - previous, cumulative
        incoming = arrivals.get(day, 0)
        balance += incoming
        lost = max(0, need - balance)
        balance = max(0, balance - need)
        total += lost
        if lost:
            if not gaps or gaps[-1]["end"] != day - 1:
                gaps.append({"start": day, "end": day, "qty": 0})
            gaps[-1]["end"] = day
            gaps[-1]["qty"] += lost
        rows.append(dict(day=day, demand=need, incoming=incoming, available=balance, lost=lost))
    return dict(first_gap=gaps[0]["start"] if gaps else None, lost_qty=total,
                gap_days=sum(g["end"] - g["start"] + 1 for g in gaps), gaps=gaps,
                ending=balance, daily=rows)


def post_arrival_shortage(baseline, purchase_day, safety_stock):
    """One delivery can cover later deficits and restore the buffer, not recover earlier lost sales."""
    post_gap = sum(row["lost"] for row in baseline["daily"] if row["day"] >= purchase_day)
    return post_gap + max(0, safety_stock - baseline["ending"])


def compare_supply(plan, *, transit_override=None):
    """Compare hypothetical routes, keeping confirmed overseas arrivals unchanged."""
    if not plan["has_overseas_scope"] or not plan["daily_sales"]:
        return None
    overseas = [w for w in plan["warehouse_breakdown"] if w["warehouse_type"] != "local_cn"]
    if len(overseas) != 1:
        return None  # No mapping to allocate store demand among multiple markets yet.
    # When testing a route, keep the original observation horizon, order size and confirmed ETAs.
    transit = plan["transit_days"] if transit_override is None else transit_override
    purchase_day = max(1, plan["lead_time_days"] + transit)
    horizon = plan["total_lead_time_days"] + plan["target_cover_days"]
    start = date.fromisoformat(plan["decision_date"])
    confirmed = defaultdict(int)
    for event in plan["supply_events"]:
        if event["warehouse_id"] == overseas[0]["warehouse_id"] and event["included"]:
            confirmed[max(1, (date.fromisoformat(event["eta"]) - start).days)] += event["qty"]

    from app.domains.inventory.demand import daily_path
    path = daily_path(plan["sales_window_qty"], plan["actual_sample_days"], horizon)

    def scenario(name, transfer=0, buy=0, forward=False):
        arrivals = confirmed.copy()
        if transfer:
            arrivals[max(1, transit)] += transfer
        if buy:
            arrivals[purchase_day] += buy
        if forward:
            for event in plan["supply_events"]:
                if event["domestic"] and event["included"]:
                    day = (date.fromisoformat(event["eta"]) - start).days + transit
                    arrivals[max(1, day)] += event["qty"]
        return dict(name=name, transfer_qty=transfer, purchase_qty=buy,
                    **simulate(plan["overseas_available"], path, horizon, arrivals))

    transfer = max(0, plan["domestic_available"])
    buy = plan["recommended_qty"]
    cases = [scenario("仅已确认海外供给")]
    if transfer:
        cases.append(scenario("调拨国内现货", transfer=transfer))
    if buy:
        cases.append(scenario("仅新增采购", buy=buy))
    if transit_override is not None or any(e["domestic"] and e["included"] for e in plan["supply_events"]) or (transfer and buy):
        cases.append(scenario("现货、国内到货转运及采购", transfer, buy, True))
    # Compare the legacy coverage target with a lost-sales target. Keep the latter read-only.
    baseline = scenario("转运后不新增采购", transfer, forward=True)
    shortage = post_arrival_shortage(baseline, purchase_day, plan["safety_stock"])
    shadow = round_order(shortage, plan["moq"], plan["packing"]["multiple"])
    extra = scenario("按日缺口试算", transfer, shadow, True)
    if shadow != buy:
        cases.append(extra)
    return dict(warehouse=overseas[0]["warehouse_name"], days=horizon,
                shadow_qty=shadow, shadow_shortage=shortage, safety_stock=plan["safety_stock"], purchase_day=purchase_day,
                pre_arrival_lost=sum(row["lost"] for row in baseline["daily"] if row["day"] < purchase_day),
                end_date=(start + timedelta(days=horizon)).isoformat(), scenarios=cases)


def overdue_scenarios(plan):
    """Sensitivity only. None of these dates is a supplier confirmation."""
    if not plan["overdue_qty"]:
        return []
    today = date.fromisoformat(plan["decision_date"])
    horizon = plan["total_lead_time_days"] + plan["target_cover_days"]
    rows = []
    for label, delay in (("立即到货", 0), ("再延 7 天", 7), ("本期未到", None)):
        events, count = [], 0
        for event in plan["supply_events"]:
            e = event.copy()
            if e["reason"] == "已逾期" and delay is not None:
                e["eta"] = (today + timedelta(days=delay)).isoformat()
                if delay + (plan["transit_days"] if e["domestic"] else 0) <= horizon:
                    e.update(included=True, reason="")
                    count += e["qty"]
            events.append(e)
        gap = max(0, plan["net_shortage"] - count)
        qty = round_order(gap, plan["moq"], plan["packing"]["multiple"])
        projection = compare_supply({**plan, "supply_events": events, "recommended_qty": qty})
        rows.append(dict(name=label, included_qty=count, qty=qty,
                         lost_before_purchase=projection["pre_arrival_lost"] if projection else None))
    return rows
