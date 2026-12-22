"""销售和广告接口、只读 AI 工具共用的权限范围及指标口径。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import json
import re

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import UserContext
from app.models.entities import (
    AdAutomationRule, AdCampaign, AdDailyFact, AdKeywordFact, InventoryBalance,
    SKU, SalesOrder, SalesOrderItem, Store,
)

SOLD = ("paid", "partially_shipped", "shipped", "delivered")
DEMO_END = date(2026, 12, 10)
WEEK = timedelta(days=7)


def store_ids(db: Session, user: UserContext, store_id=None):
    if store_id is not None:
        user.require_store_access(store_id)
        return [store_id]
    return [s for s in db.scalars(select(Store.id)) if user.can_access_store(s)]


def frozen(order):
    return order.review_status == "frozen" or order.status == "frozen"


def review_state(order: SalesOrder) -> str:
    """冻结优先展示，解冻后仍能识别原来的待核实订单。仅明确审核通过才放行。"""
    if frozen(order):
        return "frozen"
    return "reviewed" if order.review_status == "reviewed" else "pending_verify"


# 与 review_state 同口径，在分页前筛选，也供销售异常诊断使用。
REVIEW_STATE = case(
    (or_(SalesOrder.status == "frozen", SalesOrder.review_status == "frozen"), "frozen"),
    (SalesOrder.review_status == "reviewed", "reviewed"),
    else_="pending_verify",
)


def pending_line(order):
    raw = order.msku_raw
    if not order.items and raw:
        match = re.fullmatch(r"v1:(\d+):(\d+\.\d{2}):(.+)", raw, re.DOTALL)
        if match:
            qty, price, msku = match.groups()
            return msku, int(qty), Decimal(price)
    return raw, 1, Decimal(0)


def ratio(num, den, factor=1):
    return float(round(Decimal(num) * factor / Decimal(den), 2)) if den > 0 else None


@dataclass
class Totals:
    spend: Decimal = Decimal(0)
    attributed_sales: Decimal = Decimal(0)
    clicks: int = 0
    orders: int = 0
    impressions: int = 0

    def add(self, other):
        self.spend += other.spend
        self.attributed_sales += other.attributed_sales
        self.clicks += other.clicks
        self.orders += other.orders
        self.impressions += other.impressions

    def metrics(self):
        return dict(spend=float(self.spend), attributed_sales=float(self.attributed_sales),
                    clicks=self.clicks, orders=self.orders, impressions=self.impressions,
                    acos_pct=ratio(self.spend, self.attributed_sales, 100),
                    roas=ratio(self.attributed_sales, self.spend), cpc=ratio(self.spend, self.clicks),
                    ctr_pct=ratio(self.clicks, self.impressions, 100),
                    cvr_pct=ratio(self.orders, self.clicks, 100), cpa=ratio(self.spend, self.orders))


def split(total, i, n):
    """按最小单位分摊，尾差留在原分组。"""
    return (i + 1) * total // n - i * total // n


# V2.14 原型七天报表与旧版演示库不一致。只替换旧版原始样例，新增/改写的事实原样计入。
# cmp-a200 不在该期 SP 报表中，cmp-a300 使用原型 daily，SB、SD 仅在没有日事实时分摊周额。
DEMO_PET = [(17, 68), (19, 76), (18, 72), (18, 74), (19, 78), (19, 76), (18, 72)]
DEMO_EXTRA = {"cmp-sb-100": (96, 382, 84, 13, 21000), "cmp-sd-300": (66, 310, 61, 17, 13200)}


def weekly_sales(db, ids, start, end):
    return db.execute(
        select(SalesOrder.store_id, SalesOrder.currency, SalesOrder.order_date, SalesOrderItem.sku_id,
               func.sum(SalesOrderItem.ordered_qty), func.sum(SalesOrderItem.ordered_qty * SalesOrderItem.unit_price))
        .join(SalesOrderItem).where(SalesOrder.store_id.in_(ids), SalesOrder.order_date.between(start, end),
                                   SalesOrder.status.in_(SOLD))
        .group_by(SalesOrder.store_id, SalesOrder.currency, SalesOrder.order_date, SalesOrderItem.sku_id)
    )


class AdFacts:
    """只读取授权活动及广告日事实，不加载订单、库存或关键词。"""

    def __init__(self, db, user, store_id=None, ad_type="ALL", days=7, sku_code=None,
                 *, scoped_end=False, currency=None, attribution_window=None, campaign_id=None):
        ids = store_ids(db, user, store_id)
        self.store_ids = ids
        stmt = (select(AdCampaign, SKU.sku_code, Store.marketplace)
                .join(SKU, SKU.id == AdCampaign.sku_id).join(Store, Store.id == AdCampaign.store_id)
                .where(AdCampaign.store_id.in_(ids)).order_by(AdCampaign.id))
        if ad_type != "ALL":
            stmt = stmt.where(AdCampaign.ad_type == ad_type)
        if campaign_id:
            stmt = stmt.where(AdCampaign.id == campaign_id)
        if sku_code:
            stmt = stmt.where(SKU.sku_code == sku_code)
        self.campaigns = {c.id: (c, code, market) for c, code, market in db.execute(stmt)}
        latest = select(func.max(AdDailyFact.fact_date)).where(AdDailyFact.store_id.in_(ids))
        if scoped_end:
            latest = latest.join(AdCampaign, AdCampaign.id == AdDailyFact.campaign_id).where(
                AdCampaign.id.in_(self.campaigns), AdCampaign.sku_id == AdDailyFact.sku_id,
                AdCampaign.store_id == AdDailyFact.store_id)
            if currency:
                latest = latest.where(AdDailyFact.currency == currency)
            if attribution_window:
                latest = latest.where(AdDailyFact.attribution_window == attribution_window)
        self.end = db.scalar(latest)
        self.facts = defaultdict(Totals)
        self.sources = set()
        # 单查与混查使用同一批已授权的演示活动。仅周额分摊可在无日报时提供演示截止日。
        extras = {}
        if (settings.demo_mode and self.end in (None, DEMO_END) and "store-amz-us" in ids
                and currency in (None, "USD") and attribution_window in (None, "7d_click")):
            extras = {
                cid: DEMO_EXTRA[cid] for cid, (c, _, _) in self.campaigns.items()
                if cid in DEMO_EXTRA and c.store_id == "store-amz-us" and c.currency == "USD"
                and c.ad_type == cid[4:6].upper()
            }
        if scoped_end and self.end is None and not extras:
            self.date_range = None
            return
        self.end = self.end or DEMO_END
        self.start = self.end - timedelta(days=days - 1)
        self.date_range = f"{self.start} ~ {self.end}"
        self._load(db, ids, currency, attribution_window, extras)

    def _load(self, db, ids, currency, attribution_window, extras):
        stmt = select(AdDailyFact).where(
            AdDailyFact.store_id.in_(ids), AdDailyFact.campaign_id.in_(self.campaigns.keys()),
            AdDailyFact.fact_date.between(self.start - WEEK, self.end))
        if currency:
            stmt = stmt.where(AdDailyFact.currency == currency)
        if attribution_window:
            stmt = stmt.where(AdDailyFact.attribution_window == attribution_window)
        for f in db.scalars(stmt):
            c = self.campaigns[f.campaign_id][0]
            if (c.store_id, c.sku_id) != (f.store_id, f.sku_id):
                continue
            i = (f.fact_date - DEMO_END).days + 6
            spend, sales = f.spend, f.attributed_sales
            if (settings.demo_mode and 0 <= i < 7 and f.store_id == "store-amz-us"
                    and f.currency == "USD" and f.attribution_window == "7d_click" and c.ad_type == "SP"):
                # 仅识别 seed.py 中按日期、活动顺序生成的旧日事实。
                if c.id == "cmp-a200" and f.id == f"ad-{94 + i * 4:05d}" and (spend, sales) == (12, 52):
                    self.sources.add("V2.14 SP")
                    continue
                if c.id == "cmp-a300" and f.id == f"ad-{95 + i * 4:05d}" and (spend, sales) == (16.5, 84):
                    spend, sales = map(Decimal, DEMO_PET[i])
                    self.sources.add("V2.14 SP")
            self.facts[c.id, f.currency, f.attribution_window, f.fact_date].add(
                Totals(spend, sales, f.clicks, f.orders, f.clicks * (150 + f.fact_date.weekday() * 9)))
        for cid, totals in extras.items():
            if any(k[0] == cid for k in self.facts):
                continue
            c = self.campaigns[cid][0]
            self.sources.add(f"V2.14 {c.ad_type} 周额分摊")
            for i in range(7):
                day = self.end - timedelta(days=6-i)
                self.facts[cid, c.currency, "7d_click", day] = Totals(
                    Decimal(split(totals[0] * 100, i, 7)) / 100, Decimal(split(totals[1] * 100, i, 7)) / 100,
                    *(split(v, i, 7) for v in totals[2:]))

    def metric_rows(self, aggregate=False):
        groups = defaultdict(Totals)
        campaigns = defaultdict(set)
        for (cid, currency, window, day), values in self.facts.items():
            if day < self.start:
                continue
            campaign, code, _ = self.campaigns[cid]
            key = (campaign.store_id, code, currency, window, "" if aggregate else cid)
            groups[key].add(values)
            campaigns[key].add(cid)
        rows = []
        for key, totals in sorted(groups.items()):
            sid, code, currency, window, cid = key
            rows.append(dict(store_id=sid, sku_code=code, currency=currency, attribution_window=window,
                             campaign_id=cid or None, campaign_ids=sorted(campaigns[key]),
                             spend=str(totals.spend), attributed_sales=str(totals.attributed_sales),
                             acos_pct=ratio(totals.spend, totals.attributed_sales, 100),
                             roas=ratio(totals.attributed_sales, totals.spend)))
        return rows


class AdReport(AdFacts):
    """完整报表还需要订单和库存，用于诊断和趋势。"""

    def __init__(self, db, user, store_id=None, ad_type="ALL", days=7, sku_code=None):
        super().__init__(db, user, store_id, ad_type, days, sku_code)
        self.units = defaultdict(int)
        self.sales = defaultdict(Decimal)
        from app.domains.procurement.service import decision_day
        from app.domains.inventory.demand import ad_destination
        self.decision = decision_day()
        self.destinations = {(c.store_id, c.sku_id): ad_destination(db, user, c.store_id, c.sku_id, self.decision)
                             for c, _, _ in self.campaigns.values()}
        sales_start = min(self.start, self.end - timedelta(days=6))
        for sid, currency, day, sku, qty, amount in weekly_sales(db, self.store_ids, sales_start, self.end):
            self.units[sid, currency, day] += qty
            self.sales[sid, currency, day] += amount
        self.stock = {(b.warehouse_id, b.sku_id): b for b in db.scalars(select(InventoryBalance).where(
            InventoryBalance.sku_id.in_([c.sku_id for c, _, _ in self.campaigns.values()])))
            if user.can_access_warehouse(b.warehouse_id)}

    def inventory(self, c, market):
        wh, fact = self.destinations[c.store_id, c.sku_id]
        balance = self.stock.get((wh, c.sku_id))
        qty = fact["qty"] if fact.get("observed") == 7 and fact["rate"] is not None else 0
        available = balance.available if balance else None
        cover = ratio(available * 7, qty) if balance else None
        # 只有预计能在现货售罄前入库的在途可计入放量预估，不改变现货或低库存判定。
        timely = 0
        if cover and balance.inbound_eta and 0 < (balance.inbound_eta - self.decision).days < available * 7 / qty:
            timely = balance.inbound
        return dict(warehouse_id=wh, fba_stock_b=available, avg_daily_sales=ratio(qty, 7) if fact.get("observed") == 7 and fact["rate"] is not None else None,
                    fba_cover_days=cover, low_stock_risk=cover is not None and cover < 7,
                    timely_inbound=timely, projected_cover_days=ratio((available + timely) * 7, qty) if balance else None)

    def campaign_rows(self, include_empty=True):
        now, prev = defaultdict(Totals), defaultdict(Totals)
        for (cid, currency, window, day), values in self.facts.items():
            (now if day >= self.start else prev)[cid, currency, window].add(values)
        if include_empty:
            seen = {key[0] for key in now}
            for cid, (c, _, _) in self.campaigns.items():
                if cid not in seen:
                    now[cid, c.currency, "7d_click"] = Totals()
        items = []
        for key, totals in sorted(now.items()):
            cid, currency, window = key
            c, code, market = self.campaigns[cid]
            metrics = totals.metrics()
            high = (metrics["acos_pct"] or 0) >= 40
            items.append(dict(
                id=cid, campaign_id=cid, store_id=c.store_id, sku_id=c.sku_id, sku_code=code,
                campaign_name=c.campaign_name, status=c.status, daily_budget=float(c.daily_budget),
                ad_type=c.ad_type, bidding_strategy=c.bidding_strategy, dayparting_policy_id=c.dayparting_policy_id,
                currency=currency, attribution_window=window, **metrics, **self.inventory(c, market),
                prev_spend=float(prev[key].spend), prev_attributed_sales=float(prev[key].attributed_sales),
                prev_acos_pct=prev[key].metrics()["acos_pct"], is_anomalous=high,
                flag="high_acos" if high else "normal",
            ))
        return items

    def dashboard(self):
        groups = defaultdict(lambda: defaultdict(Totals))
        for (cid, currency, window, day), values in self.facts.items():
            if day >= self.start:
                groups[self.campaigns[cid][0].store_id, currency, window][day].add(values)
        items, series = [], []
        for (sid, curr, window), by_day in sorted(groups.items()):
            scope = dict(store_id=sid, currency=curr, attribution_window=window)
            total, revenue, units = Totals(), Decimal(0), 0
            for i in range((self.end - self.start).days + 1):
                day = self.start + timedelta(days=i)
                row = by_day[day]
                amount, qty = self.sales[sid, curr, day], self.units[sid, curr, day]
                series.append(dict(date=day, **scope, **store_metrics(row, amount, qty)))
                total.add(row)
                revenue += amount
                units += qty
            items.append(dict(**scope, **store_metrics(total, revenue, units)))
        return dict(demo=True, date_range=self.date_range, items=items, daily_series=sorted(series, key=lambda r: r["date"]),
                    sources=sorted(self.sources), impressions_estimated=True)


def store_metrics(totals, revenue, units):
    return dict(**totals.metrics(), total_store_sales=float(revenue), ad_orders=totals.orders,
                tacos_pct=ratio(totals.spend, revenue, 100), organic_orders=max(0, units - totals.orders),
                organic_sales=float(max(0, revenue - totals.attributed_sales)))


def keywords(db, user, store_id=None, campaign_id=None, sku_code=None):
    stmt = (select(AdKeywordFact, SKU.sku_code).join(SKU, SKU.id == AdKeywordFact.sku_id)
            .where(AdKeywordFact.store_id.in_(store_ids(db, user, store_id))).order_by(AdKeywordFact.id))
    if campaign_id:
        stmt = stmt.where(AdKeywordFact.campaign_id == campaign_id)
    if sku_code:
        stmt = stmt.where(SKU.sku_code == sku_code)
    return [dict(id=k.id, campaign_id=k.campaign_id, store_id=k.store_id, sku_id=k.sku_id, sku_code=code,
                 term_type=k.term_type, keyword_text=k.keyword_text, match_type=k.match_type, bid=float(k.bid),
                 clicks=k.clicks, spend=float(k.spend), orders=k.orders, attributed_sales=float(k.attributed_sales),
                 currency=k.currency, status=k.status, acos_pct=ratio(k.spend, k.attributed_sales, 100),
                 sample_status="small_sample_protected" if k.clicks < 10 else "sufficient")
            for k, code in db.execute(stmt)]


def evaluate(db, user, store_id=None):
    report = AdReport(db, user, store_id)
    campaigns = [c for c in report.campaign_rows(False) if c["status"] == "enabled"]
    active = {c["id"] for c in campaigns}
    terms = [k for k in keywords(db, user, store_id) if k["status"] == "enabled" and k["campaign_id"] in active]
    rules = list(db.scalars(select(AdAutomationRule).where(AdAutomationRule.enabled.is_(True))))
    protected, hits = [], []
    # 小样本底线独立于规则开关，自定义保护规则只可提高阈值。
    minimum = max([10] + [json.loads(r.params_json).get("clicks_lt", 10) for r in rules if r.action_type == "skip"])
    for rule in rules:
        p = json.loads(rule.params_json)
        base = dict(rule_code=rule.rule_code, action_type=rule.action_type)
        if rule.action_type == "skip":
            protected.extend({**base, **k} for k in terms if k["clicks"] < max(10, p.get("clicks_lt", 10)))
        elif rule.action_type == "negative_keyword":
            for k in terms:
                if (k["term_type"] == "search_term" and k["clicks"] >= max(minimum, p.get("min_clicks", 10))
                        and k["orders"] == p.get("orders", 0) and k["spend"] >= p.get("min_spend", 30)
                        and k["currency"] == p.get("currency", k["currency"])):
                    hits.append({**base, **k, "keyword_ids": [k["id"]]})
        elif rule.action_type in ("decrease_budget", "increase_budget"):
            decrease = rule.action_type == "decrease_budget"
            for c in campaigns:
                if c["currency"] != report.campaigns[c["id"]][0].currency:
                    continue
                acos = c["acos_pct"]
                cover = c["fba_cover_days" if decrease else "projected_cover_days"]
                if acos is None or cover is None:
                    continue
                if decrease:
                    match = acos > p.get("acos_gt", 45) and cover < p.get("cover_lt", 7)
                else:
                    match = acos < p.get("acos_lt", 25) and cover >= p.get("cover_gte", 14)
                if match:
                    percent = p.get("percent", 30 if decrease else 20)
                    budget = Decimal(str(c["daily_budget"]))
                    multiplier = 1 + Decimal(str(-percent if decrease else percent)) / 100
                    new = max(0.01, float(round(budget * multiplier, 2)))
                    hit = {**base, **c, "new_budget": new, "cover_used_days": cover}
                    # V2.14 放量按 ACOS 和预计覆盖试算；旧规则的预算利用率另交审批人复核。
                    if not decrease and "utilization_gte" in p:
                        utilization = ratio(Decimal(str(c["spend"])), budget * 7, 100)
                        hit["utilization_pct"] = utilization
                        if utilization is None or utilization < p["utilization_gte"]:
                            hit["review_note"] = f"预算利用率未达到 {p['utilization_gte']}%，请复核放量建议"
                    hits.append(hit)
    return hits, protected
