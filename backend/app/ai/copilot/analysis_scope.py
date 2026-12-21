"""Shared dates, dimensions and explicitly scoped read models for composed business reports."""

import re
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from app.ai.registry import tool_registry
from app.domains.finance_rma.profit import EXCLUDED, FORMULA
from app.domains.inventory.operations import FBA_SETTLEMENT_STORES
from app.domains.sales_ads.service import SOLD
from app.models import entities as m

from .operations import Query

D = Decimal
ONE = timedelta(days=1)
CHINESE = dict(zip("一二三四五六七八九十", range(1, 11)))
CHINESE["两"] = 2


def number(q, pattern, default):
    match = re.search(pattern, q)
    if match:
        text = match.group(1)
        return CHINESE[text] if text in CHINESE else int(text)
    return default


def top(q):
    return number(q, r"(?:前|最高的|最多的|选出|处理|跟进的?)(\d+|[一二两三四五六七八九十])", 3)


def threshold(q):
    return number(q, r"(?:不足|不到|少于|低于|小于|撑不到)(\d+)天", 7)


def label(key):
    store, cur, code = key[:3]
    return f"{store} · {code} · {cur}"


class Report(Query):
    def period(self):
        self.end = self.day - ONE
        self.days = number(self.q, r"(?:近|过去)(\d+|[一二三四五六七八九十])天", 7)
        if "昨天" in self.q or "昨日" in self.q:
            self.days = 1
        if not 1 <= self.days <= 30:
            raise ValueError("支持最近 1 至 30 个完整业务日。")
        self.start = self.end - (self.days - 1) * ONE
        self.prev = self.start - self.days * ONE
        self.span = f"{self.start} 至 {self.end}"
        self.notes.append(f"统计期 {self.span}，环比按此前等长周期。")

    def rows(self, stmt):
        data = self.db.execute(stmt.limit(5001)).all()
        if len(data) > 5000:
            raise ValueError("明细超过本次分析上限，请缩短周期或指定店铺、商品。")
        return data

    def check(self, module, *, money=False, cost=False):
        self.user.require_module_access(module)
        if (
            money
            and not self.user.can_view_money
            or cost
            and not self.user.can_view_cost
        ):
            raise PermissionError("无权查看所需的金额或成本。")

    def query(self, source, **kwargs):
        return tool_registry.invoke(
            source,
            db=self.db,
            user=self.user,
            store_id=self.store,
            sku_code=self.sku,
            **kwargs,
        )

    def sales(self, start=None):
        self.check("sales", money=True)
        O, L = m.SalesOrder, m.SalesOrderItem
        stmt = (
            select(
                O.store_id,
                O.currency,
                m.SKU.sku_code,
                O.order_date,
                O.order_no,
                O.status,
                O.fulfillment_channel,
                L.ordered_qty,
                L.unit_price,
                L.shipped_qty,
            )
            .join(L, L.order_id == O.id)
            .join(m.SKU, m.SKU.id == L.sku_id)
            .where(
                O.store_id.in_(self.stores),
                O.order_date.between(start or self.prev, self.end),
                O.status.in_(SOLD),
            )
            .order_by(O.order_date, O.order_no)
        )
        if self.sku:
            stmt = stmt.where(m.SKU.sku_code == self.sku)
        return self.rows(stmt)

    def sales_pair(self):
        pairs = defaultdict(lambda: [[0, D(0)], [0, D(0)]])
        for row in self.sales():
            item = pairs[row[:3]][int(row.order_date >= self.start)]
            item[0] += row.ordered_qty
            item[1] += row.ordered_qty * row.unit_price
        if not pairs:
            self.missing("授权范围内没有可核对的有效订单。")
        return pairs

    def ledger(self):
        self.check("finance", money=True, cost=True)
        result = self.query("get_profit_breakdown", days=self.days, as_of=self.end)
        self.notes.append(
            FORMULA + "。按入账日统计，未计入" + "、".join(EXCLUDED) + "。"
        )
        return {
            (r["store_id"], r["currency"], r["sku_code"]): r for r in result["items"]
        }

    def stock(self):
        self.check("inventory")
        rows = self.query(
            "get_sku_inventory", warehouse_id=self.wh, decision_date=self.day
        )["items"]
        auth = self.stores
        return [
            r
            for r in rows
            if r["warehouse_type"] == "local_cn"
            or FBA_SETTLEMENT_STORES.get(r["warehouse_id"]) in auth
        ]

    def coverage(self):
        return {
            (FBA_SETTLEMENT_STORES[r["warehouse_id"]], r["sku_code"]): r
            for r in self.stock()
            if r["warehouse_id"] in FBA_SETTLEMENT_STORES
        }

    def advertising(self, campaign=False):
        self.check("ads", money=True)
        A = m.AdDailyFact
        stmt = (
            select(A, m.SKU.sku_code)
            .join(m.SKU, m.SKU.id == A.sku_id)
            .where(
                A.fact_date.between(self.prev, self.end), A.store_id.in_(self.stores)
            )
        )
        if self.sku:
            stmt = stmt.where(m.SKU.sku_code == self.sku)
        data = defaultdict(lambda: [[D(0), D(0), 0, 0, set()] for _ in range(2)])
        for a, sku in self.rows(stmt):
            key = (a.store_id, a.currency, sku, a.attribution_window)
            if campaign:
                key += (a.campaign_id,)
            part = data[key][int(a.fact_date >= self.start)]
            part[0] += a.spend
            part[1] += a.attributed_sales
            part[2] += a.orders
            part[3] += a.clicks
            part[4].add(a.fact_date)
        if not data:
            self.missing("没有可核对的广告日报。")
        return data

    def show(self, source, metric, lines, empty="当前范围无符合条件的记录。"):
        self.fact(
            source,
            metric,
            f"{metric} · {len(lines)} 条" if lines else f"{metric} · {empty}",
        )
        for line in self.preview(lines):
            self.fact(source, metric, "- " + line)
