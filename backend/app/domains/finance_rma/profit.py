"""Booked contribution profit. Monetary arithmetic stays in Decimal until the legacy API boundary."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import UserContext
from app.domains.finance_rma.service import DEMO_DATE, visible
from app.models.entities import FinancialTransaction as Tx, Listing, SKU, Store

LABELS = {"revenue": "销售净收入", "cogs": "商品成本", "platform_fee": "平台费",
          "ad_spend": "广告费", "refund": "退款"}
ZERO = Decimal("0.00")
FORMULA = "贡献利润 = 销售净收入 - COGS - 平台费用 - 广告费用 - 退款"
EXCLUDED = ["头程物流费", "FBA 长期仓储费", "公司管理与人工费", "税费与汇兑损益"]
NOTICE = "贡献利润不等于最终净利润；不同币种严格分开核算，不可直接相加。"


def check_access(user, store_id=None):
    if not user.can_view_cost or not user.can_view_money:
        raise PermissionError("当前岗位无权查看贡献利润")
    if store_id is not None:
        user.require_store_access(store_id)


def profit_of(values):
    return values["revenue"] - sum(values[k] for k in LABELS if k != "revenue")


def describe(row):
    if not row["comparable"]:
        return "不可归因：" + "、".join(row["issues"])
    ranked = sorted(row["effects"].items(), key=lambda p: -abs(Decimal(p[1])))
    parts = [f"{LABELS[key]}影响 {Decimal(value):+.2f}" for key, value in ranked if Decimal(value)]
    return ("，".join(parts) + " " + row["currency"] if parts else "五项均持平") + (
        "（" + "、".join(row["issues"]) + "）" if row["issues"] else "")


def _period(rows, days, issues, prefix):
    totals = dict.fromkeys(LABELS, ZERO)
    refs = defaultdict(set)
    dates = set()
    for r in rows:
        if r.txn_type not in LABELS:
            issues.append(prefix + "有未知交易类型")
            continue
        dates.add(r.txn_date)
        totals[r.txn_type] += r.amount
        refs[r.txn_type].add((r.ref_type, r.ref_id))
    if not rows:
        issues.append(prefix + "无入账记录")
    for key in ("cogs", "platform_fee"):
        if refs["revenue"] - refs[key]:
            issues.append(prefix + "缺少匹配的" + LABELS[key])
    if rows and len(dates) < days:
        issues.append(prefix + "流水覆盖不足，暂估")
    if rows and not refs["revenue"]:
        issues.append(prefix + "无收入凭证，暂估")
    return totals


def compute_profit_breakdown(db: Session, *, user: UserContext, days: int = 7,
                             sku_code: str | None = None, store_id: str | None = None,
                             currency: str | None = None, as_of: date | None = None) -> dict:
    check_access(user, store_id)
    if not 1 <= days <= 30:
        raise ValueError("分析天数须为 1–30 天")
    if isinstance(as_of, str):
        as_of = date.fromisoformat(as_of)
    if as_of and as_of < date(1900, 1, 1):
        raise ValueError("截止日无效")
    filters = []
    if store_id:
        filters.append(Tx.store_id == store_id)
    if sku_code:
        sku = db.scalar(select(SKU.id).where(SKU.sku_code == sku_code.strip().upper()))
        filters.append(Tx.sku_id == sku)
        listed = visible(select(Listing.id), Listing, user).where(Listing.sku_id == sku)
        if store_id:
            listed = listed.where(Listing.store_id == store_id)
        if not sku or not (db.scalar(listed.limit(1)) or db.scalar(
                visible(select(Tx.id), Tx, user).where(*filters).limit(1))):
            raise PermissionError("该 SKU 不在所选授权店铺范围")
    if currency:
        filters.append(Tx.currency == currency)
    scope = visible(select(Tx.store_id, Tx.currency, func.max(Tx.txn_date)), Tx, user)
    ends = {(sid, cur): as_of or last for sid, cur, last in db.execute(
        scope.where(*filters).group_by(Tx.store_id, Tx.currency))}
    items = []
    sums = defaultdict(lambda: dict.fromkeys([*LABELS, "contribution_profit"], ZERO))
    ranges = set()
    today = DEMO_DATE if settings.demo_mode else date.today()
    for (sid, cur), end in sorted(ends.items()):
        start = end - timedelta(days=days-1)
        prev = start - timedelta(days=days)
        current_range = f"{start} ~ {end}"
        previous_range = f"{prev} ~ {start - timedelta(days=1)}"
        stmt = (select(Tx.txn_date, Tx.txn_type, Tx.ref_type, Tx.ref_id, Tx.amount,
                       SKU.id, SKU.sku_code, SKU.title, Store.store_name)
                .join(SKU, SKU.id == Tx.sku_id).join(Store, Store.id == Tx.store_id)
                .where(*filters, Tx.store_id == sid, Tx.currency == cur, Tx.txn_date.between(prev, end))
                .order_by(Tx.sku_id, Tx.id))
        by_sku = defaultdict(list)
        for r in db.execute(stmt):
            by_sku[r.id].append(r)
        for sku_id, rows in by_sku.items():
            ranges.add((current_range, previous_range))
            issues = []
            now = _period([r for r in rows if r.txn_date >= start], days, issues, "本期")
            old = _period([r for r in rows if r.txn_date < start], days, issues, "上期")
            if not as_of and (today - end).days > 2:
                issues.append("数据超过两天未更新，暂估")
            if not any(r.txn_date == end and r.txn_type == "revenue" for r in rows):
                issues.append("截止日无销售入账，覆盖待核")
            current, previous = profit_of(now), profit_of(old)
            delta = {key: now[key] - old[key] for key in LABELS}
            effects = {key: value if key == "revenue" else -value for key, value in delta.items()}
            residual = current - previous - sum(effects.values())
            if residual:
                issues.append("五项变动无法核平")
            comparable = not issues
            r = rows[0]
            items.append(dict(
                store_id=sid, store_name=r.store_name, sku_id=sku_id, sku_code=r.sku_code, sku_title=r.title,
                currency=cur, as_of=str(end), days=days, recent_range=current_range, prev_range=previous_range,
                comparable=comparable, issues=list(dict.fromkeys(issues)), residual=str(residual),
                effects={key: f"{value or ZERO:.2f}" for key, value in effects.items()},
                periods={label: {k: str(val) for k, val in values.items()}
                         for label, values in (("current", now), ("previous", old))},
                contribution_profit=float(current), prev_contribution_profit=float(previous),
                contribution_margin_pct=float(round(100 * current / now["revenue"], 2))
                if now["revenue"] > 0 and not any("本期缺少" in i for i in issues) else None,
                profit_delta=float(current - previous),
                **{k: float(v) for k, v in now.items()},
                **{k + "_delta": float(v) for k, v in delta.items()}))
            for key, value in now.items():
                sums[cur][key] += value
            sums[cur]["contribution_profit"] += current
    # Never pool figures with different closing dates into one currency total.
    mixed = {c for c in sums if len({r["as_of"] for r in items if r["currency"] == c}) > 1}
    if mixed:
        for c in mixed:
            sums.pop(c)
    recent, previous = next(iter(ranges)) if len(ranges) == 1 else (
        ("各店铺分别截止", "各店铺分别截止") if ranges else ("暂无流水", "暂无流水"))
    return dict(demo=True, recent_range=recent, prev_range=previous, formula=FORMULA, excluded_items=EXCLUDED,
                notice=NOTICE, separate_currencies=sorted(mixed),
                totals_by_currency={c: {k: float(v) for k, v in totals.items()} for c, totals in sums.items()},
                items=items)
