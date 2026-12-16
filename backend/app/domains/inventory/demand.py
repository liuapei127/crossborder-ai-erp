"""Read-only FBA demand. Resolve the physical network before selecting a destination."""
from collections import defaultdict
from datetime import date, timedelta
from fractions import Fraction
from math import ceil

from sqlalchemy import func, select

from app.models.entities import InventoryBalance, SalesOrder, SalesOrderItem, Shipment, Warehouse


def eligible_sales():
    return select(SalesOrder).where(
        SalesOrder.status.in_(("paid", "partially_shipped", "shipped", "delivered")),
        SalesOrder.review_status.in_(("reviewed", "pending_verify")))


def positive_lines():
    return SalesOrderItem.unit_price > 0, SalesOrderItem.ordered_qty > 0


def fba_orders():
    # Even a calendar observation must have a positive FBA line. A later FBM sale
    # or gift must never shift the cutoff, or establish a zero for another SKU.
    return eligible_sales().where(SalesOrder.fulfillment_channel == "fba",
        SalesOrder.items.any((SalesOrderItem.unit_price > 0) & (SalesOrderItem.ordered_qty > 0)))


def routes(db, sku_id, store, end):
    from app.domains.procurement.markets import serves
    from app.domains.procurement.forecast import HISTORY

    sites = db.scalars(select(Warehouse).join(InventoryBalance).where(
        InventoryBalance.sku_id == sku_id, Warehouse.status == "active",
        Warehouse.warehouse_type == f"fba_{store.marketplace.lower()}"))
    ids = {w.id for w in sites if serves(w, [store])}
    if len(ids) <= 1:
        return dict.fromkeys(ids, 1)
    orders = fba_orders().where(SalesOrder.items.any(
        (SalesOrderItem.sku_id == sku_id) & (SalesOrderItem.unit_price > 0)
        & (SalesOrderItem.ordered_qty > 0))).subquery()
    weights = {wid: int(qty) for wid, qty in db.execute(
        select(Shipment.warehouse_id, func.sum(Shipment.qty))
        .join(orders, orders.c.id == Shipment.order_id)
        .where(orders.c.store_id == store.id,
               orders.c.order_date.between(end - timedelta(days=HISTORY - 1), end),
               Shipment.sku_id == sku_id, Shipment.warehouse_id.in_(ids),
               Shipment.shipment_type == "sales_fulfillment", Shipment.status.in_(("shipped", "delivered")),
               Shipment.qty > 0).group_by(Shipment.warehouse_id))}
    # A missing history for a newly opened warehouse isn't a confirmed zero.
    return weights if weights.keys() == ids else {}


def period(db, sku_id, stores, today, window):
    from app.domains.procurement import markets, allocation

    ids = {s.id for s in stores}
    orders = fba_orders().where(SalesOrder.order_date <= today, SalesOrder.store_id.in_(ids)).subquery()
    first, last = db.execute(select(func.min(orders.c.order_date), func.max(orders.c.order_date))).one()
    end, samples, state = markets.sales_calendar(db, orders, ids, today, first, last, window, sku_id)
    weights = {s.id: routes(db, sku_id, s, end) for s in stores}
    sales = defaultdict(int)
    pending = defaultdict(int)
    for sid, day, status, units in db.execute(select(
            orders.c.store_id, orders.c.order_date, orders.c.review_status, func.sum(SalesOrderItem.ordered_qty))
            .join(SalesOrderItem, SalesOrderItem.order_id == orders.c.id)
            .where(SalesOrderItem.sku_id == sku_id, *positive_lines(),
                   orders.c.order_date >= end - timedelta(days=29))
            .group_by(orders.c.store_id, orders.c.order_date, orders.c.review_status)):
        sales[sid, day] += int(units)
        if status == "pending_verify":
            pending[sid, day] += int(units)
    history = set(db.scalars(select(orders.c.store_id).join(SalesOrderItem,
        SalesOrderItem.order_id == orders.c.id).where(SalesOrderItem.sku_id == sku_id, *positive_lines()).distinct()))

    def units(n, destinations=None, *, unverified=False):
        values = pending if unverified else sales
        total = 0
        for sid in ids:
            qty = sum(values[sid, day] for day in samples[n])
            if destinations is None:
                total += qty
            elif weights[sid]:
                portions = allocation.split(qty, weights[sid])
                total += sum(q for wid, q in portions.items() if wid in destinations)
        return total

    return end, samples, state, weights, history, units


def by_warehouse(db, user, sku_id, warehouses, today, window=7, store_id=None):
    """A physical balance may cover several stores. Partial scope cannot use the entire pool."""
    from app.domains.procurement import markets

    if store_id:
        user.require_store_access(store_id)
    active = markets.active_stores(db, sku_id)
    periods = {}
    out = {}
    for wh in warehouses:
        user.require_warehouse_access(wh.id)
        if not wh.warehouse_type.startswith("fba_"):
            continue
        pool = [s for s in active if markets.serves(wh, [s])]
        stores = [s for s in pool if user.can_access_store(s.id) and (not store_id or s.id == store_id)]
        issues, samples, missing = [], [], set()
        sales, days = defaultdict(int), {}
        if not stores:
            issues.append("无有效站点样本或销售受限")
        elif len(stores) < len(pool):
            issues.append("共享仓仅展示实物余额，部分店铺需求不在范围")
        for s in stores:
            if s.id not in periods:
                periods[s.id] = period(db, sku_id, [s], today, window)
            end, dates, state, weights, history, units = periods[s.id]
            if state["through"]:
                missing.update(str(end - timedelta(days=i)) for i in range(window)
                               if end - timedelta(days=i) not in dates[window])
            if not history and len(state["confirmed_zero_days"].get(s.id, [])) < window:
                issues.append("商品无销售历史，未证实零动销")
            if wh.id not in weights[s.id]:
                issues.append("缺分仓发货依据")
            if state["status"] in ("missing", "expired") or state["sync_alerts"]:
                issues.append("销量过期、同步异常或样本不足")
            samples.append(dict(store=s.id, through=state["through"], status=state["status"],
                                missing=state["gaps"].get(s.id, [])))
            for n in dates:
                sales[str(n)] += units(n, {wh.id})
                days[str(n)] = min(len(dates[n]), days.get(str(n), n))
        through = {s["through"] for s in samples}
        if len(through) > 1:
            issues.append("多店销量截止日不一致")
        count = days.get(str(window), 0)
        if count < window and len(stores) > 1:
            issues.append("共享仓销量样本不完整")
        qty = sales.get(str(window), 0)
        out[wh.id] = dict(missing_days=sorted(missing), samples=samples, issues=list(dict.fromkeys(issues)), sales=dict(sales), days=days,
                          through=next(iter(through)) if len(through) == 1 else None, window=window,
                          qty=qty, observed=count, rate=Fraction(qty, count) if count and not issues else None)
    return out


def daily_path(qty, days, horizon):
    rate = Fraction(qty, days)
    return [ceil(rate * i) - ceil(rate * (i - 1)) for i in range(1, horizon + 1)]


def arrival(today: date, eta: date | None, available, rate, buffer=0):
    sellable = eta + timedelta(days=buffer) if eta else None
    wait = (sellable - today).days if sellable else None
    gap = None
    if wait is not None and wait > 0 and available is not None and rate:
        gap = round(max(0., wait - max(available, 0) / float(rate)), 1)
    return dict(decision_date=str(today), sellable_date=str(sellable) if sellable else None,
                arrival_buffer_days=buffer, eta_days=wait, stockout_gap_days=gap)

def ad_destination(db, user, store_id, sku_id, today, window=7):
    """The ad panel has one destination slot. Prefer a bound site; never pool warehouses."""
    from app.domains.procurement.markets import serves
    from app.domains.inventory.operations import FBA_SETTLEMENT_STORES
    from app.models.entities import Store

    user.require_store_access(store_id)
    store = db.get(Store, store_id)
    candidates = [w for w in db.scalars(select(Warehouse).where(
        Warehouse.status == "active", Warehouse.warehouse_type == f"fba_{store.marketplace.lower()}"))
        if serves(w, [store])]
    bound = [w for w in candidates if FBA_SETTLEMENT_STORES.get(w.id) == store_id]
    sites = bound or candidates
    if len(sites) != 1:
        return None, {}
    wh = sites[0]
    if not user.can_access_warehouse(wh.id):
        return wh.id, {}
    return wh.id, by_warehouse(db, user, sku_id, sites, today, window, store_id)[wh.id]
