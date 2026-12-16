"""Scope the read-only advertising and profit paths before retrieving documents."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.models.entities import Listing, SKU
from .planning import GUIDANCE

ADS = re.compile(r"广告|ACOS|ROAS|预算", re.I)
PROFIT = re.compile(r"利润|毛利")
POLICY = re.compile(
    r"审批|批准|报批|送审|规则|(?:改|调)(?:写|整)?预算|预算调整|扣过|扣除|计入|包含|算进|头程|仓储费|"
    r"怎么[算调]|如何[算调]|目标\s*(?:ACOS|ROAS)", re.I)
_STORES = {"store-amz-us": r"美国|美站|美区|(?<![a-z])US(?![a-z])",
           "store-amz-uk": r"英国|英站|英区|(?<![a-z])UK(?![a-z])"}
_CURRENCIES = {"USD": r"美元|美金|USD", "GBP": r"英镑|GBP", "EUR": r"欧元|EUR", "CNY": r"人民币|CNY"}
PERIOD = re.compile(r"(?:最近|近|过去|前)?\s*(\d+)\s*天(?!\s*(?:点击|归因|浏览))")


class MetricPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    domain: Literal["ads", "profit"]
    sku_code: str
    store_id: str
    days: int = Field(ge=1, le=30)
    currency: str | None = None
    attribution_window: str | None = None
    campaign_id: str | None = None
    ad_type: Literal["SP", "SB", "SD", "ALL"] = "ALL"
    aggregate: bool = False
    measure: Literal["acos", "roas", "profit"]
    needs: tuple[Literal["acos", "roas", "budget", "materials", "approver", "target",
                         "profit_formula", "excluded"], ...]
    require_approved: bool = False

    @property
    def tool(self):
        return "get_ad_metrics" if self.domain == "ads" else "get_profit_breakdown"

    @property
    def topic(self):
        return "广告指标与预算调整规则" if self.domain == "ads" else "财务与贡献利润口径"

    def arguments(self):
        args = dict(sku_code=self.sku_code, store_id=self.store_id, days=self.days, currency=self.currency)
        if self.domain == "ads":
            args.update(metrics_only=True, aggregate=self.aggregate, attribution_window=self.attribution_window,
                        campaign_id=self.campaign_id, ad_type=self.ad_type)
        return args


def requested_stores(q: str, selected: str | None) -> set[str]:
    ids = {sid for sid, pattern in _STORES.items() if re.search(pattern, q, re.I)}
    if selected:
        ids.add(selected)
    return ids


def metric_intent(q: str, *, scoped: bool, previous: dict) -> str | None:
    """Leave plain definitions and Agent 08's attribution questions on their original routes."""
    ads, profit = ADS.search(q), PROFIT.search(q)
    if previous and not (ads or profit) and re.fullmatch(
        r"(?:那|换成|改成|再看|看)?(?:近|最近|过去)?\s*\d+\s*天(?:的)?(?:呢|怎么样)?[？?]?", q
    ):
        return previous["domain"]
    if not scoped or not (GUIDANCE.search(q) or POLICY.search(q)):
        return None
    if profit and ads and re.search(r"ACOS|ROAS|预算|投放", q, re.I):
        return "mixed"
    if profit:
        return "profit"
    if ads:
        return "ads"
    return None


def metric_plan(db: Session, user: UserContext, q: str, domain: str, sku: str, stores: set[str],
                selected_days: int | None, previous: dict) -> MetricPlan:
    if len(stores) > 1 or re.search(r"全店|全站|所有店|各店|跨店|美英|英美|加拿大|日本站|德国站|法国站", q):
        raise ValueError("请明确一个店铺，或核对问题和所选店铺是否一致。")
    sid = next(iter(stores), previous.get("store_id"))
    if not sid:
        stmt = select(Listing.store_id).join(SKU, SKU.id == Listing.sku_id).where(SKU.sku_code == sku)
        choices = {s for s in db.scalars(stmt) if user.can_access_store(s)}
        if len(choices) != 1:
            raise ValueError("请指定一个授权店铺，再核对该 SKU 的报表和口径。")
        sid = choices.pop()
    user.require_store_access(sid)
    if previous.get("store_id") != sid:
        previous = {}
    if re.search(r"昨天|今天|本周|上周|本月|上月|截至|截止|\d{4}[-/年]|\d+月\d+日|近[一二三四五六七八九十]+天", q):
        raise ValueError("支持按最新报表倒推 1–30 天，请用“近 7 天”这样的时间范围。")
    days = {int(n) for n in PERIOD.findall(q)}
    if selected_days is not None:
        days.add(selected_days)
    period = next(iter(days), previous.get("days", 7))
    if len(days) > 1 or not 1 <= period <= 30:
        raise ValueError("请指定一个一致的 1–30 天统计周期。")
    currencies = {c for c, pattern in _CURRENCIES.items() if re.search(pattern, q, re.I)}
    if len(currencies) > 1 or re.search(r"折算|汇率转换|换算为", q):
        raise ValueError("请指定单一币种，或去掉币种条件分组查看，当前不做汇兑。")
    currency = next(iter(currencies), previous.get("currency"))
    approved = bool(re.search(r"正式|已批准|生效|公司统一|强制", q))
    campaign_id, ad_type = None, "ALL"
    if domain == "profit":
        if re.search(r"净利润|毛利|利润率", q) and "贡献利润" not in q:
            raise ValueError("这里可核对贡献利润和未计费用，请确认要查询的利润口径。")
        needs = ["profit_formula", "excluded"]
        measure, window, aggregate = "profit", None, False
    else:
        if re.search(r"TACOS|CTR|CVR|CPC|CPA", q, re.I) or all(s in q.upper() for s in ("ACOS", "ROAS")):
            raise ValueError("请选一个广告指标，当前支持 ACOS 或 ROAS 联合查询。")
        campaigns = set(re.findall(r"cmp-[a-z0-9_-]+", q.lower()))
        types = set(re.findall(r"(?<![A-Z0-9_-])(?:SP|SB|SD)(?![A-Z0-9_-])", q.upper()))
        if len(campaigns) > 1 or len(types) > 1:
            raise ValueError("请指定一个活动编号或广告类型，或去掉限定条件分组查看。")
        if campaigns or types:
            campaign_id, ad_type = next(iter(campaigns), None), next(iter(types), "ALL")
        elif not re.search(r"所有活动|全部活动|各活动", q):
            campaign_id, ad_type = previous.get("campaign_id"), previous.get("ad_type", "ALL")
        windows = set(re.findall(r"\d+d_(?:click|view)", q.lower()))
        windows.update(f"{n}d_click" for n in re.findall(r"(\d+)\s*天点击", q))
        if len(windows) > 1 or (not windows and re.search(r"\d+\s*天(?:归因|浏览)", q)):
            raise ValueError("请指定一个完整归因窗口，如 7d_click，或去掉窗口条件分组查看。")
        window = next(iter(windows), previous.get("attribution_window"))
        measure = "roas" if "ROAS" in q.upper() else "acos" if "ACOS" in q.upper() else previous.get("measure", "acos")
        aggregate = bool(re.search(r"汇总|总体|合计|整体|综合", q) or
                         (previous.get("aggregate") and not re.search(r"逐个|各活动|分活动", q)))
        needs = []
        if re.search(r"预算|审批|送审|报批", q):
            needs.extend(["budget", "materials"])
            if re.search(r"谁|审批人|终审", q):
                needs.append("approver")
        if re.search(r"目标|门槛|阈值|上限|容忍线", q):
            needs.append("target")
        if not needs or re.search(r"怎么[计]?算|公式|口径|如何计算", q):
            needs.append(measure)
    return MetricPlan(domain=domain, sku_code=sku, store_id=sid, days=period, currency=currency,
                      attribution_window=window, aggregate=aggregate, measure=measure,
                      campaign_id=campaign_id, ad_type=ad_type,
                      needs=tuple(needs), require_approved=approved)


def scoped_metrics(plan: MetricPlan, result: dict) -> dict:
    """Discard totals, raw financial entries, and any rows outside the actual plan."""
    rows = []
    for row in result.get("items", []):
        if row.get("sku_code") != plan.sku_code or row.get("store_id") != plan.store_id:
            continue
        if plan.currency and row.get("currency") != plan.currency:
            continue
        if plan.attribution_window and row.get("attribution_window") != plan.attribution_window:
            continue
        if plan.campaign_id and row.get("campaign_ids") != [plan.campaign_id]:
            continue
        if plan.domain == "profit" and row.get("days") != plan.days:
            continue
        fields = ("currency", "campaign_ids", "attribution_window", "spend", "attributed_sales", "acos_pct", "roas"
                  ) if plan.domain == "ads" else (
                      "currency", "as_of", "recent_range", "prev_range", "comparable", "issues",
                      "contribution_profit", "prev_contribution_profit", "profit_delta")
        rows.append({key: row.get(key) for key in fields})
    return dict(items=rows, date_range=result.get("date_range"), as_of=result.get("as_of"),
                sources=result.get("sources", []))
