from collections import defaultdict
from datetime import date, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from app.core.config import settings
from app.domains.sales_ads import service as svc
from app.models.entities import SKU, Listing, SalesOrder as Order, SalesOrderItem as Line, Store


class Change(BaseModel):
    sku_code: str | None
    daily: list[int | None]
    previous: int | None
    current: int | None
    delta: int | None
    pct: float | None
    onset: date | None
    signal: str


class Report(BaseModel):
    store_id: str
    end: date
    days: int = Field(ge=1, le=30)
    total: Change
    ranking: list[Change]
    missing: list[date]

    @property
    def start(self):
        return self.end - timedelta(days=self.days - 1)

    @property
    def first(self):
        return self.start - timedelta(days=self.days)


def compare(code, daily, start):
    n = len(daily) // 2
    before, after = daily[:n], daily[n:]
    a = None if None in before else sum(before)
    b = None if None in after else sum(after)
    diff = pct = onset = None
    signal = '覆盖不足'
    if a is not None and b is not None:
        diff = b - a
        pct = round(diff * 100 / a, 2) if a else None
        if not a:
            signal = '上期为零，核实新品或恢复' if b else '两期无成交'
        elif not b:
            signal = '记录归零'
        elif a < 10:
            signal = '小基数'
        elif abs(pct) >= 20:
            signal = '明显下降' if diff < 0 else '明显增长'
        else:
            signal = '平稳'
        if diff:
            # First aligned deviation in the same direction as the window change.
            onset = next(start + timedelta(days=i) for i in range(n)
                         if (after[i] - before[i]) * diff > 0)
    return Change(sku_code=code, daily=daily, previous=a, current=b, delta=diff,
                  pct=pct, onset=onset, signal=signal)


def metrics(db, user, sku_code=None, store_id=None, *, days=7, as_of=None):
    user.require_module_access('sales')
    if type(days) is not int or not 1 <= days <= 30:
        raise ValueError('对比周期须为 1 至 30 天')
    end = svc.DEMO_END if settings.demo_mode else date.today() - timedelta(days=1)
    if as_of is not None:
        if not isinstance(as_of, str) or len(as_of) != 10:
            raise ValueError('截止日格式 YYYY-MM-DD')
        end = date.fromisoformat(as_of)
    if end > date.today() or end.year < 2000:
        raise ValueError('截止日超出范围')
    dates = [end - timedelta(days=i) for i in reversed(range(days * 2))]
    ids = svc.store_ids(db, user, store_id)
    if not ids or (store_id is not None and not db.get(Store, store_id)):
        raise PermissionError('没有可查店铺')
    if sku_code is not None:
        listed = select(Listing.store_id).join(SKU, Listing.sku_id == SKU.id).where(
            Listing.store_id.in_(ids), SKU.sku_code == sku_code)
        sold = select(Order.store_id).join(Line).join(SKU, SKU.id == Line.sku_id).where(
            Order.store_id.in_(ids), SKU.sku_code == sku_code)
        ids = sorted(set(db.scalars(listed.union(sold))))
        if not ids or not sku_code.strip():
            raise PermissionError('该店铺范围内无法确认 SKU')
    scope = Order.store_id.in_(ids)
    period = Order.order_date.between(dates[0], end)
    observed = set(db.execute(select(Order.store_id, Order.order_date).where(scope, period).distinct()))
    query = (select(Order.store_id, SKU.sku_code, Order.order_date, Line.ordered_qty)
             .select_from(Order).join(Line).join(SKU, SKU.id == Line.sku_id)
             .where(scope, period, Order.status.in_(svc.SOLD)))
    pending = select(Order).where(scope, or_(Order.status == 'mapping_exception', svc.REVIEW_STATE != 'reviewed'))
    if sku_code:
        query = query.where(SKU.sku_code == sku_code)
        pending = pending.where(Order.status != 'mapping_exception', Order.items.any(
            Line.sku_id.in_(select(SKU.id).where(SKU.sku_code == sku_code))))
    quantities = defaultdict(lambda: defaultdict(int))
    for sid, code, day, qty in db.execute(query):
        quantities[sid, code][day] += qty
    reports, items = [], []
    for sid in sorted(ids):
        missing = [d for d in dates if (sid, d) not in observed]
        codes = [sku_code] if sku_code else sorted(c for s, c in quantities if s == sid)
        ranking = []
        for code in codes:
            daily = [None if d in missing else quantities[sid, code][d] for d in dates]
            row = compare(code, daily, dates[days])
            ranking.append(row)
            recent, prev = row.current, row.previous
            if recent is not None and (recent or prev):
                items.append(dict(store_id=sid, sku_code=code, recent_7d_qty=recent, prev_7d_qty=prev,
                                  daily_avg_7d=svc.ratio(recent, days), change_pct=row.pct, incomplete=bool(missing)))
        total = compare(None, [None if d in missing else sum(r.daily[i] for r in ranking)
                               for i, d in enumerate(dates)], dates[days])
        if not missing and sum(r.delta for r in ranking) != total.delta:
            raise ValueError('SKU 件数核对失败')
        reports.append(Report(store_id=sid, end=end, days=days, total=total, missing=missing,
                              ranking=sorted(ranking, key=lambda r: r.delta or 0)))
    anomalies = [dict(store_id=o.store_id, order_no=o.order_no, status=o.status,
                      review_status=svc.review_state(o), msku_raw=svc.pending_line(o)[0])
                 for o in db.scalars(pending.order_by(Order.order_no))]
    return dict(date_range=f'{dates[days]} ~ {end}', items=items, anomalies=anomalies,
                reports=[r.model_dump(mode='json') for r in reports])
