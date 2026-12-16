"""Partition supply by selling store before calculating coverage or choosing a receiving site."""
from datetime import date, timedelta
import json

from sqlalchemy import func, select

from app.domains.inventory.operations import FBA_SETTLEMENT_STORES
from app.models.entities import AIActionDraft, AuditLog, Listing, SalesOrderItem, Store, ReplenishmentRecommendation


def active_stores(db, sku_id):
    return db.scalars(select(Store).join(Listing, Listing.store_id == Store.id).where(
        Listing.sku_id == sku_id, Listing.listing_status == "active",
        Store.status == "active").distinct().order_by(Store.id)).all()


def serves(warehouse, stores):
    if warehouse.warehouse_type == "local_cn":
        return True
    bound = FBA_SETTLEMENT_STORES.get(warehouse.id)
    return any(warehouse.warehouse_type == f"fba_{s.marketplace.lower()}" and
               (not bound or bound == s.id) for s in stores)


def shares(db, sku_id, stores, today, sales):
    """Only return a store's allocated units to that store. Never expose other sales."""
    if len(stores) < 2:
        return {s.id: 1 for s in stores}
    orders = sales.subquery()
    demand = dict(db.execute(select(orders.c.store_id, func.sum(SalesOrderItem.ordered_qty))
        .join(SalesOrderItem, SalesOrderItem.order_id == orders.c.id)
        .where(orders.c.store_id.in_([s.id for s in stores]), SalesOrderItem.sku_id == sku_id,
               orders.c.order_date.between(today - timedelta(days=29), today),
               SalesOrderItem.unit_price > 0, SalesOrderItem.ordered_qty > 0)
        .group_by(orders.c.store_id)).all())
    return {s.id: int(demand.get(s.id, 0)) if demand else 1 for s in stores}


def portion(qty, weights, visible):
    if not qty or not weights or visible.issuperset(weights):
        return qty
    from .allocation import split
    return sum(n for store, n in split(qty, weights).items() if store in visible)


def owner(db, po):
    if po.source_draft_id:
        draft = db.get(AIActionDraft, po.source_draft_id)
        if draft:
            return json.loads(draft.payload_json).get("inputs", {}).get("store_id")
    if po.source_recommendation_id:
        rec = db.get(ReplenishmentRecommendation, po.source_recommendation_id)
        if rec:
            return json.loads(rec.snapshot_json).get("store_id")
    return None


def covered_dates(db, stores, earliest, latest):
    days = {sid: set() for sid in stores}
    rows = db.execute(select(AuditLog.resource_id, AuditLog.detail).where(
        AuditLog.action == "procurement.sales_import", AuditLog.resource_id.in_(stores)))
    for sid, detail in rows:
        entry = json.loads(detail)
        if entry.get("coverage_end"):
            start = max(earliest, date.fromisoformat(entry["coverage_start"]))
            end = min(latest, date.fromisoformat(entry["coverage_end"]))
            days[sid].update(start + timedelta(days=i) for i in range((end-start).days+1))
    return days


def sales_calendar(db, orders, store_ids, today, first, last, window, sku_id):
    observed = dict(db.execute(select(orders.c.store_id, func.max(orders.c.order_date))
        .group_by(orders.c.store_id)).all())
    covered = covered_dates(db, store_ids, (last or today) - timedelta(days=90), today)
    latest = {sid: max(covered[sid] | ({observed[sid]} if sid in observed else set()), default=None)
              for sid in store_ids}
    through = min(latest.values()) if latest and all(latest.values()) else (None if store_ids else last)
    end = max((d for d in [last, *latest.values()] if d), default=today)
    start = end - timedelta(days=29)
    dates = {sid: set(values) for sid, values in covered.items()}
    for sid, day in db.execute(select(orders.c.store_id, orders.c.order_date)
            .where(orders.c.order_date >= start).distinct()):
        dates.setdefault(sid, set()).add(day)
    beginning = min((d for d in [first, *(min(v) for v in covered.values() if v)] if d), default=end)
    common = set.intersection(*dates.values()) if dates else set()
    windows = {n: {d for d in common if end - timedelta(days=n-1) <= d <= end} for n in (7, 14, 30)}
    period = [end-timedelta(days=i) for i in range(window) if end-timedelta(days=i) >= beginning]
    gaps = {sid: sorted(d.isoformat() for d in period if d not in days) for sid, days in dates.items()}
    gaps = {sid: missing for sid, missing in gaps.items() if missing}
    certified = {sid: set(period).intersection(days) for sid, days in covered.items()}
    if any(certified.values()):
        sold = db.execute(select(orders.c.store_id, orders.c.order_date)
            .join(SalesOrderItem, SalesOrderItem.order_id == orders.c.id)
            .where(orders.c.order_date.in_(period), SalesOrderItem.sku_id == sku_id,
                   SalesOrderItem.unit_price > 0, SalesOrderItem.ordered_qty > 0).distinct())
        for sid, day in sold:
            certified.get(sid, set()).discard(day)
    zero_days = {sid: sorted(day.isoformat() for day in days) for sid, days in certified.items() if days}
    sync_alerts = {}
    for log in db.scalars(select(AuditLog).where(AuditLog.resource_id.in_(store_ids),
            AuditLog.action == "procurement.amazon_report", AuditLog.id.like("sync-%"))):
        info = json.loads(log.detail)
        if info["state"] in ("retry", "failed"):
            sync_alerts[log.resource_id] = info.get("error") or "报告同步失败"
    expires = through + timedelta(days=7) if through else None
    left = (expires-today).days if expires else None
    state = "missing" if left is None else "expired" if left < 0 else "warning" if left <= 2 else "fresh"
    return end, windows, dict(status=state, through=through.isoformat() if through else None, expires=expires.isoformat() if expires else None, days_left=left, gaps=gaps, sync_alerts=sync_alerts,
                              covered_days=len(windows[window]), confirmed_zero_days=zero_days)
