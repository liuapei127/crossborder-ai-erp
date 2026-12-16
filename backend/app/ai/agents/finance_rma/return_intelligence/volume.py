"""High-volume feedback: aggregate scoped documents in SQL, sample only for text and trace."""
from collections import Counter
from datetime import timedelta

from sqlalchemy import case, func, literal, select, union_all

from app.models.entities import SKU, SalesOrder, SalesOrderItem

LIMIT = 36
SOURCES = ("return", "review", "ticket")


def aggregate(db, queries, start, reasons):
    parts = []
    for src, (stmt, ts, model) in queries.items():
        order, damage, requested, reason, negative = [literal(None)] * 5
        if src != "review":
            # Multiple lines on one order must not multiply a ticket or return.
            sku_match = (SalesOrderItem.sku_id == model.sku_id if src == "return" else
                         SalesOrderItem.sku_id.in_(select(SKU.id).where(SKU.sku_code == model.sku_code)
                                                   .correlate(model)))
            valid = select(SalesOrder.id).join(SalesOrderItem).where(
                SalesOrder.id == model.order_id, SalesOrder.store_id == model.store_id,
                sku_match).correlate(model).exists()
            order = case((valid, model.order_id))
        if src == "return":
            hold = func.coalesce(model.hold_qty, 0)
            balanced = (model.status.in_(("received", "closed")) & (model.received_qty > hold)
                        & (model.received_qty <= model.requested_qty) & (model.qc_sellable_qty >= 0)
                        & (model.qc_damaged_qty >= 0) & (hold >= 0)
                        & (model.qc_sellable_qty + model.qc_damaged_qty + hold == model.received_qty))
            damage = case((balanced, model.qc_damaged_qty))
            requested, reason = model.requested_qty, model.reason_category
        elif src == "review":
            negative = case((model.rating <= 2, 1), else_=0)
        parts.append(stmt.with_only_columns(
            case((ts >= start, 1), else_=0).label("current_period"), literal(src).label("source"),
            order.label("oid"), damage.label("damage"), requested.label("requested"),
            reason.label("reason"), negative.label("negative"), maintain_column_froms=True))
    data = union_all(*parts).subquery().c
    expressions = dict(total=func.count(), orders=func.count(data.oid.distinct()),
                       unlinked=func.count() - func.count(data.oid),
                       damage_orders=func.count(case((data.damage > 0, data.oid)).distinct()),
                       negative=func.sum(data.negative), requested=func.sum(data.requested),
                       damaged=func.sum(data.damage), inspected=func.count(data.damage))
    for src in SOURCES:
        expressions[src] = func.count(case((data.source == src, 1)))
    for reason in reasons[:-1]:
        expressions[reason] = func.count(case((data.reason == reason, 1)))
    statement = select(data.current_period, *(expr.label(k) for k, expr in expressions.items()))
    result = {}
    for row in db.execute(statement.group_by(data.current_period)).mappings():
        counts = {k: int(row[k]) if row[k] is not None else None for k in expressions}
        categories = {k: counts.pop(k) for k in reasons[:-1]}
        categories["unclassified"] = counts["return"] - sum(categories.values())
        counts["reasons"] = {k: n for k, n in categories.items() if n}
        result[bool(row["current_period"])] = counts
    return result


def documents(db, queries, start, end, days, totals, reasons):
    """Preserve the old evidence order for small windows, otherwise rotate between strata."""
    scoped = {src: (stmt.where(ts >= start - timedelta(days=days), ts < end + timedelta(days=1)), ts, model)
              for src, (stmt, ts, model) in queries.items()}
    groups = []
    for src, (stmt, ts, model) in scoped.items():
        for current in (True, False):
            q = stmt.where(ts >= start if current else ts < start).order_by(ts.desc(), model.id)
            groups.append([(src, ts, row, code) for row, code in db.execute(q.limit(LIMIT + 1))])
    if sum(map(len, groups)) <= LIMIT:
        return [item for group in groups for item in group]
    selected = [group[i] for i in range(LIMIT) for group in groups if i < len(group)][:LIMIT]
    if totals is not None:
        totals.update(aggregate(db, scoped, start, reasons))
        for current, data in totals.items():
            sampled = Counter(src for src, ts, row, _ in selected if (getattr(row, ts.key).date() >= start) == current)
            data["sampled"] = sum(sampled.values())
            data["unanalyzed"] = data["total"] - data["sampled"]
            data["omitted"] = {src: data[src] - sampled[src] for src in SOURCES if data[src] > sampled[src]}
    return selected
