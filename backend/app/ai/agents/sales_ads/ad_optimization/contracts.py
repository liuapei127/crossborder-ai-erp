"""Strict Pydantic v2 contracts and request validation for Agent 05."""
from __future__ import annotations

from datetime import date
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.models.entities import AdCampaign, Listing, SKU

AllowedTool = Literal[
    "inspect_ad_keywords",
    "inspect_ad_inventory_eta",
    "inspect_ad_profit_breakeven",
    "inspect_ad_rules_and_reviews",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AdDecisionInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    store_id: str | None = Field(default=None, min_length=1, max_length=40)
    sku_code: str | None = Field(default=None, min_length=1, max_length=64)
    campaign_id: str | None = Field(default=None, min_length=1, max_length=40)
    ad_type: Literal["ALL", "SP", "SB", "SD"] = "ALL"
    currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")
    attribution_window: str | None = Field(default=None, max_length=24)
    sales_window_days: int = Field(default=7, ge=1, le=30)
    as_of: date | None = Field(default=None, ge=date(1900, 1, 1))
    question: str = Field(default="", max_length=600)
    analysis_mode: Literal["auto", "quick", "rules"] = "auto"


class PlannerDecision(StrictModel):
    decision: Literal["investigate", "finish"]
    checks: list[AllowedTool] = Field(default_factory=list, max_length=2)
    focus_campaign_id: str | None = Field(default=None, max_length=40)
    focus_sku_code: str | None = Field(default=None, max_length=64)
    evidence_ids: list[str] = Field(default_factory=list, max_length=16)
    selected_action_codes: list[str] = Field(default_factory=list, max_length=12)
    focus_note: str = Field(default="", max_length=240)


class AdTypeSubtotal(BaseModel):
    ad_type: str
    spend: float
    attributed_sales: float
    clicks: int
    orders: int
    acos_pct: float | None = None
    roas: float | None = None
    campaign_count: int


class CurrencyWindowGroup(BaseModel):
    group_key: str
    store_id: str
    store_name: str
    marketplace: str
    currency: str
    attribution_window: str
    date_range: str | None = None
    prev_date_range: str | None = None
    spend: float
    attributed_sales: float
    clicks: int
    orders: int
    impressions: int
    acos_pct: float | None = None
    roas: float | None = None
    cpc: float | None = None
    ctr_pct: float | None = None
    cvr_pct: float | None = None
    cpa: float | None = None
    prev_spend: float
    prev_attributed_sales: float
    prev_acos_pct: float | None = None
    prev_roas: float | None = None
    campaign_count: int
    attribution_maturity_note: str
    zero_denominator_notes: list[str] = Field(default_factory=list)
    ad_type_subtotals: list[AdTypeSubtotal] = Field(default_factory=list)


class BreakEvenEstimate(BaseModel):
    sku_code: str
    store_id: str
    currency: str
    visibility: Literal["visible", "restricted", "unavailable"]
    status: Literal["estimated", "restricted", "unavailable"]
    revenue: float | None = None
    cogs: float | None = None
    platform_fee: float | None = None
    refund: float | None = None
    booked_ad_spend: float | None = None
    booked_contribution_profit: float | None = None
    pre_ad_contribution_profit: float | None = None
    break_even_acos_pct: float | None = None
    actual_acos_pct: float | None = None
    acos_headroom_pct: float | None = None
    profitable_under_pre_ad: bool | None = None
    formula: str
    assumptions: list[str] = Field(default_factory=list)
    excluded_costs: list[str] = Field(default_factory=list)
    scope_note: str
    gaps: list[str] = Field(default_factory=list)


class InventoryLinkage(BaseModel):
    sku_code: str
    store_id: str
    warehouse_id: str | None = None
    visibility: Literal["visible", "restricted", "missing"]
    available: int | None = None
    on_hand: int | None = None
    reserved: int | None = None
    damaged: int | None = None
    inspection_hold: int | None = None
    avg_daily_sales: float | None = None
    fba_cover_days: float | None = None
    inbound: int | None = None
    inbound_eta: str | None = None
    timely_inbound: int | None = None
    projected_cover_days: float | None = None
    stockout_gap_days: float | None = None
    delayed_shipments: list[str] = Field(default_factory=list)
    domestic_available: int | None = None
    is_stale: bool = False
    stale_reason: str | None = None
    updated_at: str | None = None
    current_stock_risk: Literal["critical", "low", "healthy", "slow_moving", "unknown"] = "unknown"
    historical_stockout_detected: bool = False
    historical_stockout_note: str | None = None
    allow_scale_up: bool = False
    summary_note: str


class NegativeCandidate(BaseModel):
    keyword_id: str
    campaign_id: str
    campaign_name: str | None = None
    store_id: str
    sku_code: str
    term_type: str
    keyword_text: str
    match_type: str
    clicks: int
    spend: float
    orders: int
    attributed_sales: float
    currency: str
    status: str
    eligible_for_negative: bool
    protection_reason: str | None = None
    rule_code: str | None = None
    attribution_delay_note: str | None = None


class ActionAlternative(BaseModel):
    action_code: str
    action_type: Literal["maintain", "decrease_budget", "scale_up", "negative_keywords"]
    label: str
    recommended: bool
    feasibility: Literal["recommended", "viable", "blocked", "not_meaningful"]
    rationale: str
    counter_arguments: list[str] = Field(default_factory=list)
    suggested_budget: float | None = None
    budget_delta_note: str | None = None
    utilization_note: str | None = None
    keyword_ids: list[str] = Field(default_factory=list)


class BudgetDraftPrefill(BaseModel):
    campaign_id: str
    campaign_name: str
    store_id: str
    currency: str
    current_daily_budget: float
    suggested_daily_budget: float
    reason: str
    caveat: str


class NegativeDraftPrefill(BaseModel):
    store_id: str
    campaign_id: str
    keyword_ids: list[str]
    keywords: list[str]
    total_term_spend: float
    currency: str
    reason: str
    caveat: str


class CampaignDecision(BaseModel):
    campaign_id: str
    campaign_name: str
    store_id: str
    store_name: str
    sku_id: str
    sku_code: str
    ad_type: str
    status: str
    currency: str
    attribution_window: str
    date_range: str | None = None
    prev_date_range: str | None = None
    daily_budget: float
    period_budget_cap: float
    avg_daily_spend: float | None = None
    budget_utilization_pct: float | None = None
    budget_binding: bool = False
    budget_utilization_note: str
    spend: float | None
    attributed_sales: float | None
    clicks: int | None
    orders: int | None
    impressions: int | None
    acos_pct: float | None = None
    roas: float | None = None
    cpc: float | None = None
    ctr_pct: float | None = None
    cvr_pct: float | None = None
    cpa: float | None = None
    prev_spend: float | None
    prev_attributed_sales: float | None
    prev_acos_pct: float | None = None
    prev_roas: float | None = None
    attribution_note: str
    zero_denominator_notes: list[str] = Field(default_factory=list)
    waste_score: float = 0.0
    waste_rank: int = 1
    severity: Literal["high", "medium", "low", "info"] = "info"
    recommended_action: Literal["maintain", "decrease_budget", "scale_up", "negative_keywords"]
    recommended_action_label: str
    priority: Literal["P0", "P1", "P2"] = "P1"
    review_after_days: int = 7
    stop_conditions: list[str] = Field(default_factory=list)
    key_evidence_ids: list[str] = Field(default_factory=list)
    counter_arguments: list[str] = Field(default_factory=list)
    alternatives: list[ActionAlternative] = Field(default_factory=list)
    break_even: BreakEvenEstimate
    inventory: InventoryLinkage
    negative_candidates: list[NegativeCandidate] = Field(default_factory=list)
    protected_keywords: list[NegativeCandidate] = Field(default_factory=list)
    prefill_budget_draft: BudgetDraftPrefill | None = None
    prefill_negative_draft: NegativeDraftPrefill | None = None


class ReviewWindowMetrics(BaseModel):
    date_range: str | None = None
    days_with_data: int = 0
    spend: float | None = None
    attributed_sales: float | None = None
    avg_daily_spend: float | None = None
    clicks: int | None = None
    orders: int | None = None
    acos_pct: float | None = None
    roas: float | None = None


class PostApprovalReviewItem(BaseModel):
    draft_id: str
    action_type: str
    title: str
    store_id: str
    campaign_id: str | None = None
    campaign_name: str | None = None
    sku_code: str | None = None
    currency: str | None = None
    approved_by: str | None = None
    effective_at: str
    effective_date: str
    change_summary: str
    status: Literal["comparable", "observing", "insufficient_data"]
    before_metrics: ReviewWindowMetrics
    after_metrics: ReviewWindowMetrics
    delta_notes: list[str] = Field(default_factory=list)
    observation_note: str
    causality_caveat: str


class RunMeta(BaseModel):
    run_mode: Literal["model", "rules", "partial"]
    model_used: str
    fallback_reason: str | None = None
    unfinished_items: list[str] = Field(default_factory=list)
    rounds: int = 0
    model_calls: int = 0
    tools_called: list[str] = Field(default_factory=list)
    snapshot_changed: bool = False
    prompt_version: str = "ad-opt-v3"


class AdOptimizationPayload(BaseModel):
    scope: dict[str, Any]
    currency_groups: list[CurrencyWindowGroup] = Field(default_factory=list)
    campaigns: list[CampaignDecision] = Field(default_factory=list)
    negative_candidates: list[NegativeCandidate] = Field(default_factory=list)
    protected_keywords: list[NegativeCandidate] = Field(default_factory=list)
    post_approval_reviews: list[PostApprovalReviewItem] = Field(default_factory=list)
    keyword_report_note: str
    profit_visibility: Literal["visible", "restricted"]
    inventory_visibility: Literal["visible", "restricted"]
    billing_alerts: list[dict[str, Any]] = Field(default_factory=list)
    data_freshness_notes: list[str] = Field(default_factory=list)
    run_meta: RunMeta


def parse_ad_request(params: dict[str, Any]) -> AdDecisionInput:
    clean = dict(params or {})
    if "sku_code" in clean and isinstance(clean["sku_code"], str):
        clean["sku_code"] = clean["sku_code"].strip().upper() or None
    if "currency" in clean and isinstance(clean["currency"], str):
        clean["currency"] = clean["currency"].strip().upper() or None
    if "ad_type" in clean and isinstance(clean["ad_type"], str):
        clean["ad_type"] = clean["ad_type"].strip().upper()
    if "days" in clean and "sales_window_days" not in clean:
        clean["sales_window_days"] = clean["days"]
    return AdDecisionInput.model_validate(clean)


def _sku_in_authorized_stores(db: Session, user: UserContext, sku_code: str) -> bool:
    if user.role == "admin" or "*" in user.allowed_store_ids:
        return True
    stmt = (
        select(Listing.store_id)
        .join(SKU, SKU.id == Listing.sku_id)
        .where(SKU.sku_code == sku_code.upper(), Listing.store_id.in_(user.allowed_store_ids))
    )
    return db.scalar(stmt.limit(1)) is not None


def validate_ad_scope(db: Session, user: UserContext, req: AdDecisionInput) -> AdDecisionInput:
    """Enforce RBAC, store/SKU/campaign boundaries, and question/filter consistency."""
    user.require_module_access("ads")
    if not user.can_view_money:
        raise PermissionError("当前岗位无金额查看权，不能执行广告投放分析")

    store_id = req.store_id
    currency = req.currency
    sku_code = req.sku_code
    campaign_id = req.campaign_id
    days = req.sales_window_days

    if store_id:
        user.require_store_access(store_id)

    if campaign_id:
        camp = db.get(AdCampaign, campaign_id)
        if not camp:
            raise ValueError(f"广告活动不存在：{campaign_id}")
        user.require_store_access(camp.store_id)
        if store_id and camp.store_id != store_id:
            raise ValueError("所选广告活动与当前店铺不一致")
        store_id = camp.store_id
        sku = db.get(SKU, camp.sku_id)
        if sku and sku_code and sku.sku_code.upper() != sku_code.upper():
            raise ValueError("所选广告活动与指定 SKU 不一致")

    q = req.question or ""
    if q:
        for pattern, sid, cur in (
            (r"美国|美站|美区|AMZ-US", "store-amz-us", "USD"),
            (r"英国|英站|英区|AMZ-UK", "store-amz-uk", "GBP"),
        ):
            if re.search(pattern, q, re.I):
                user.require_store_access(sid)
                if store_id and store_id != sid:
                    raise ValueError("问题中的站点与所选店铺范围冲突")
                if currency and currency != cur:
                    raise ValueError("问题中的站点与所选币种冲突")
                store_id = sid

        for pattern, cur in ((r"美元|\bUSD\b", "USD"), (r"英镑|\bGBP\b", "GBP")):
            if re.search(pattern, q, re.I):
                if currency and currency != cur:
                    raise ValueError("问题中的币种与所选范围冲突")
                if cur == "GBP" and not user.can_access_store("store-amz-uk"):
                    raise PermissionError("当前账号无权访问英镑/英国站广告数据")
                if cur == "USD" and not user.can_access_store("store-amz-us"):
                    raise PermissionError("当前账号无权访问美元/美国站广告数据")
                currency = cur

        # Check explicit SKU mentions in question for unauthorized scope
        codes = set(re.findall(r"SKU-[A-Z0-9_-]+", q.upper()))
        codes.update("SKU-" + c for c in re.findall(r"(?<![A-Z0-9_-])(A\d{3})(?![A-Z0-9])", q.upper()))
        for code in sorted(codes):
            if not _sku_in_authorized_stores(db, user, code):
                raise PermissionError(f"该 SKU（{code}）不在授权店铺范围")
        # Note: Do not force narrowing multi-campaign store question like
        # "美国站哪些活动浪费预算？如果 A100 快断货还该加投吗？" to single SKU
        # when the question also asks about multiple campaigns!
        asks_multi = bool(re.search(r"哪些活动|全部活动|所有活动|活动排名|哪个活动", q))
        if len(codes) == 1 and not sku_code and not asks_multi:
            sku_code = next(iter(codes))
        elif sku_code and codes and sku_code.upper() not in codes and not asks_multi:
            raise ValueError("问题中的 SKU 与当前筛选范围不一致")

    if sku_code and not _sku_in_authorized_stores(db, user, sku_code):
        raise PermissionError(f"该 SKU（{sku_code}）不在授权店铺范围")

    return req.model_copy(
        update={
            "store_id": store_id,
            "currency": currency,
            "sku_code": sku_code,
            "campaign_id": campaign_id,
            "sales_window_days": days,
        }
    )
