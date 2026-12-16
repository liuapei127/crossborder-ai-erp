"""Allocate each store's demand and each domestic lot once within the authorized snapshot."""
from collections import defaultdict
from datetime import date, timedelta
from math import ceil, sqrt

from sqlalchemy import func, select

from app.domains.inventory.operations import FBA_SETTLEMENT_STORES
from app.models.entities import Listing, Shipment, Store, Warehouse
from .forecast import HISTORY, observations, predict
from .projection import simulate
from .service import eligible_sales


def split(qty, weights):
    """Largest remainders, stable ties, and exact integer conservation."""
    total = sum(weights.values())
    if not total:
        if qty:
            raise ValueError("缺少分配依据")
        return dict.fromkeys(weights, 0)
    out = {k: qty * n // total for k, n in weights.items()}
    order = sorted(weights, key=lambda k: (-(qty * weights[k] % total), k))
    for key in order[:qty - sum(out.values())]:
        out[key] += 1
    return out


def _routes(db, sku_id, store, balances, end):
    candidates = [wid for wid, row in balances.items()
                  if row["warehouse_type"] == f"fba_{store.marketplace.lower()}"
                  and FBA_SETTLEMENT_STORES.get(wid, store.id) == store.id]
    if len(candidates) <= 1:
        return {wid: 1 for wid in candidates}
    orders = eligible_sales().subquery()
    # Same marketplace alone cannot establish a split across multiple fulfillment centers.
    return {wid: int(qty) for wid, qty in db.execute(
        select(Shipment.warehouse_id, func.sum(Shipment.qty))
        .join(orders, orders.c.id == Shipment.order_id)
        .where(orders.c.store_id == store.id, orders.c.fulfillment_channel == "fba",
               orders.c.order_date.between(end - timedelta(days=HISTORY - 1), end),
               Shipment.sku_id == sku_id, Shipment.warehouse_id.in_(candidates),
               Shipment.shipment_type == "sales_fulfillment", Shipment.status.in_(("shipped", "delivered")),
               Shipment.qty > 0).group_by(Shipment.warehouse_id))}


def network(db, plan, end, horizon, options):
    scope, sku = plan["scope"], plan["sku_id"]
    stores = db.scalars(select(Store).join(Listing, Listing.store_id == Store.id)
        .where(Listing.sku_id == sku, Listing.store_id.in_(scope["stores"]), Listing.listing_status == "active",
               Store.status == "active").distinct().order_by(Store.id)).all()
    active = set(db.scalars(select(Warehouse.id).where(Warehouse.id.in_(scope["warehouses"]),
                                                       Warehouse.status == "active")))
    balances = {w["warehouse_id"]: w for w in plan["warehouse_breakdown"] if w["warehouse_id"] in active}
    start = date.fromisoformat(plan["decision_date"])
    series, pending, excluded = observations(db, plan, end)
    forecasts, destinations, issues = [], {}, []
    if excluded:
        issues.append(f"含 {excluded} 件非 FBA 销量，需另核履约供给")
    if set(series) - {s.id for s in stores}:
        issues.append("有销量的店铺缺少有效上架映射")
    if not stores:
        issues.append("未找到有效店铺及上架商品")
    for store in stores:
        info, path = predict(series.get(store.id), end, horizon, options, start=start)
        info.update(store=store.store_name, store_id=store.id, market=store.marketplace,
                    currency=store.currency, pending=pending[store.id], routes=[])
        forecasts.append(info)
        if path is None:
            issues.append(f"{store.marketplace} · {info['reason']}")
            continue
        weights = _routes(db, sku, store, balances, end)
        if not weights:
            issues.append(f"{store.marketplace} 未匹配唯一授权 FBA 仓或缺少分仓发货依据")
            continue
        quotas = split(sum(path), weights)
        remaining = quotas.copy()
        for wid in sorted(weights):
            row = balances[wid]
            info["routes"].append({"warehouse": row["warehouse_name"], "qty": quotas[wid]})
            destinations.setdefault(wid, {"warehouse": row["warehouse_name"], "warehouse_id": wid,
                "market": store.marketplace, "stores": [], "available": row["available"], "path": [0] * horizon,
                "arrivals": defaultdict(int)})
            destinations[wid]["stores"].append(store.id)
        for day, qty in enumerate(path):
            for wid, amount in split(qty, remaining).items():
                destinations[wid]["path"][day] += amount
                remaining[wid] -= amount

    domestic = []
    for wid, row in balances.items():
        if row["warehouse_type"] == "local_cn" and row["available"] > 0:
            domestic.append((0, wid, "国内现货", row["available"]))
    for e in plan["supply_events"]:
        wid = e["warehouse_id"]
        if not e["included"] or wid not in active or not e["qty"]:
            continue
        day = (date.fromisoformat(e["eta"]) - start).days
        if e["domestic"]:
            domestic.append((day, wid, e["ref"], e["qty"]))
        elif wid in destinations:
            destinations[wid]["arrivals"][max(day, 1)] += e["qty"]
    demand = {wid: sum(r["path"]) for wid, r in destinations.items()}
    if not sum(demand.values()):
        issues.append("没有可分配的预测需求")
    else:
        buffer = plan["safety_stock"]
        if options.adaptive and not issues:
            # Approximate 95% cycle service with independent daily demand and lead time.
            variance = sum(r["deviation"] ** 2 for r in forecasts)
            mean = sum(demand.values()) / horizon
            buffer = ceil(1.645 * sqrt(plan["total_lead_time_days"] * variance +
                                       (mean * options.lead_deviation) ** 2))
        safety = split(buffer, demand)
        for wid, row in destinations.items():
            row.update(demand=demand[wid], safety=safety[wid])
    return forecasts, destinations, sorted(domestic), issues


def allocate(destinations, domestic, transit):
    """Use each lot where the earliest avoidable shortage occurs, then restore safety stock."""
    arrivals = {wid: row["arrivals"].copy() for wid, row in destinations.items()}
    moves = []
    for ready, source, ref, qty in domestic:
        day = max(1, ready + transit)
        remaining = qty
        gaps = defaultdict(dict)
        for wid, r in destinations.items():
            result = simulate(r["available"], r["path"], len(r["path"]), arrivals[wid])
            for line in result["daily"]:
                if line["day"] >= day and line["lost"]:
                    gaps[line["day"]][wid] = line["lost"]
            if day <= len(r["path"]) and result["ending"] < r["safety"]:
                gaps[len(r["path"]) + 1][wid] = r["safety"] - result["ending"]
        assigned = defaultdict(int)
        for deadline in sorted(gaps):
            if remaining <= 0:
                break
            weights = gaps[deadline]
            for wid, amount in split(min(remaining, sum(weights.values())), weights).items():
                if amount:
                    assigned[wid] += amount
                    remaining -= amount
        for wid, amount in assigned.items():
            arrivals[wid][day] += amount
            moves.append(dict(source=source, ref=ref, target=wid, qty=amount, day=day, ready=ready))
    return arrivals, moves
