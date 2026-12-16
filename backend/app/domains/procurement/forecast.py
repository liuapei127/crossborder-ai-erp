"""Store-level FBA demand from observed selling days. No model-generated quantities."""
from collections import defaultdict
from datetime import timedelta
from fractions import Fraction
from math import ceil
from statistics import pstdev

from sqlalchemy import func, select

from app.models.entities import SalesOrderItem
from .service import eligible_sales

HISTORY = 56


def observations(db, plan, end):
    """A store with another valid FBA sale supplies a zero. A silent day remains unknown."""
    start = end - timedelta(days=HISTORY - 1)
    orders = eligible_sales().subquery()
    rows = db.execute(select(orders.c.store_id, orders.c.order_date, orders.c.fulfillment_channel,
                             SalesOrderItem.sku_id, orders.c.review_status, func.sum(SalesOrderItem.ordered_qty))
        .join(SalesOrderItem, SalesOrderItem.order_id == orders.c.id)
        .where(orders.c.store_id.in_(plan.get("selling_store_ids") or plan["scope"]["stores"]), orders.c.order_date.between(start, end),
               SalesOrderItem.unit_price > 0, SalesOrderItem.ordered_qty > 0)
        .group_by(orders.c.store_id, orders.c.order_date, orders.c.fulfillment_channel,
                  SalesOrderItem.sku_id, orders.c.review_status))
    samples, pending, other = defaultdict(dict), defaultdict(int), 0
    first = {}
    for store, day, channel, sku, review, qty in rows:
        if channel != "fba":
            if sku == plan["sku_id"]:
                other += int(qty)
            continue
        samples[store].setdefault(day, 0)
        if sku == plan["sku_id"]:
            first[store] = min(first.get(store, day), day)
            samples[store][day] += int(qty)
            if review == "pending_verify":
                pending[store] += int(qty)
    from .markets import covered_dates
    for sid, dates in covered_dates(db, plan.get("selling_store_ids") or plan["scope"]["stores"], start, end).items():
        for day in dates:
            samples[sid].setdefault(day, 0)
    return {sid: {day: n for day, n in samples[sid].items() if day >= first[sid]}
            for sid in first}, pending, other


def _average(values):
    # Keep exact ratios until cumulative rounding. A tiny positive drift can add a whole unit.
    return Fraction(sum(values), len(values))


def _fit(series, end):
    recent = [n for day, n in series.items() if 0 <= (end - day).days < 7]
    prior = [n for day, n in series.items() if 7 <= (end - day).days < 14]
    # Do not extrapolate a one-off spike indefinitely. Dampen the trend and cap its effect.
    trend = None
    if len(recent) >= 5 and len(prior) >= 5 and sum(prior):
        trend = _average(recent) / _average(prior) - 1
        base = _average(recent) * (1 + max(Fraction(-1, 5), min(Fraction(1, 5), trend / 2)))
    else:
        base = _average(series.values())
    weekdays = [[n for day, n in series.items() if day.weekday() == i] for i in range(7)]
    factors = None
    if min(map(len, weekdays)) >= 4 and sum(series.values()):
        means = [_average(group) for group in weekdays]
        normal = _average(means)
        factors = [(1 + n / normal) / 2 for n in means]
    return base, trend, factors


def predict(series, end, horizon, options, *, start=None):
    if not series:
        return {"observed": 0, "reason": "缺少该店铺的有效 FBA 销量"}, None
    span = (end - min(series)).days + 1
    info = {"observed": len(series), "missing": span - len(series), "last": max(series).isoformat()}
    if len(series) < 7 or (end - max(series)).days >= 7:
        return {**info, "reason": "不足 7 个观察日或最近一周没有可核实样本"}, None
    base, trend, factors = _fit(series, end)
    # Seven-day holdout, fit exclusively on earlier observations.
    cutoff = end - timedelta(days=7)
    train = {d: n for d, n in series.items() if d <= cutoff}
    test = {d: n for d, n in series.items() if d > cutoff}
    mae = None
    if len(train) >= 7 and len(test) >= 5:
        level, _, weekly = _fit(train, cutoff)
        errors = [abs(level * (weekly[d.weekday()] if weekly else 1) - n) for d, n in test.items()]
        mae = round(float(_average(errors)), 2)
    total, previous, path = Fraction(0), 0, []
    for day in range(1, horizon + 1):
        factor = factors[((start or end) + timedelta(days=day)).weekday()] if factors else 1
        uplift = options.promo_pct if options.promo_start <= day < options.promo_start + options.promo_days else 0
        scale = (100 + uplift) * (100 + options.seasonal_pct) * (100 + options.lost_pct)
        total += base * factor * scale / 1000000
        cumulative = ceil(total)
        path.append(cumulative - previous)
        previous = cumulative
    return {**info, "method": "近两周趋势" if trend is not None else "观察日均值",
            "trend_pct": round(float(trend * 100), 1) if trend is not None else None,
            "weekday": factors is not None, "base_daily": round(float(base), 2), "mae": mae,
            "deviation": round(pstdev(series.values()), 3),
            "qty": sum(path), "next_week": sum(path[:7])}, path
