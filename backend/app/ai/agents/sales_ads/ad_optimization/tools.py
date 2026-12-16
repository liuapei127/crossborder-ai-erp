"""Read-only whitelisted investigation tools & snapshot fingerprints for Agent 05."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.agents.sales_ads.ad_optimization.contracts import AdDecisionInput
from app.ai.agents.sales_ads.ad_optimization.metrics import collect_ad_baseline
from app.ai.agents.sales_ads.ad_optimization.profit_stock import (
    can_view_inventory_detail,
    can_view_profit_detail,
    compute_break_even_map,
    compute_inventory_map,
)
from app.ai.agents.sales_ads.ad_optimization.rules_and_options import (
    collect_keyword_governance,
    collect_post_approval_reviews,
    load_active_rule_config,
)
from app.core.security import UserContext
from app.models.entities import AdCampaign, AdKeywordFact

TOOL_DESCRIPTIONS: dict[str, str] = {
    "inspect_ad_keywords": "核查授权范围内的买家搜索词与投放关键词，识别点击>=10次零转化否词候选及<10次小样本保护词",
    "inspect_ad_inventory_eta": "核查各活动关联 SKU 的 FBA 可售库存、在途数量与 ETA 缺口、数据过期与历史断货区分",
    "inspect_ad_profit_breakeven": "按贡献利润口径加回广告费计算广告前贡献空间与盈亏平衡 ACOS（仅成本/利润有权限岗位可用）",
    "inspect_ad_rules_and_reviews": "核查启用中的自动化规则参数与已批准广告草稿的生效前后复盘状态",
}


def allowed_tools_for_user(user: UserContext, campaigns: list[dict[str, Any]]) -> list[str]:
    """Return server-enforced whitelisted tools available for this user and scope."""
    if not campaigns:
        return []
    tools = ["inspect_ad_keywords", "inspect_ad_inventory_eta", "inspect_ad_rules_and_reviews"]
    if can_view_profit_detail(user):
        tools.insert(2, "inspect_ad_profit_breakeven")
    return tools


def run_investigation_tool(
    db: Session,
    user: UserContext,
    tool_name: str,
    req: AdDecisionInput,
    baseline: dict[str, Any],
    *,
    focus_campaign_id: str | None = None,
    focus_sku_code: str | None = None,
) -> dict[str, Any]:
    """Execute one whitelisted read-only investigation tool with strict UserContext enforcement."""
    user.require_module_access("ads")
    if not user.can_view_money:
        raise PermissionError("当前岗位无金额查看权")

    campaigns = baseline.get("campaigns") or []
    campaigns_by_id = {c["campaign_id"]: c for c in campaigns}
    valid_cids = set(campaigns_by_id)
    valid_skus = {c["sku_code"] for c in campaigns}

    if focus_campaign_id and focus_campaign_id not in valid_cids:
        raise ValueError(f"非法活动筛选参数：{focus_campaign_id}")
    if focus_sku_code and focus_sku_code.upper() not in valid_skus:
        raise ValueError(f"非法 SKU 筛选参数：{focus_sku_code}")

    if tool_name == "inspect_ad_keywords":
        data = collect_keyword_governance(
            db,
            user,
            store_id=req.store_id,
            campaign_id=req.campaign_id,
            sku_code=req.sku_code,
            campaigns_by_id=campaigns_by_id,
        )
        cand_n = len(data["candidates"])
        prot_n = len(data["protected"])
        spend = f"（花费 {data['spend_summary']}，属活动内部拆解不重复计费）" if cand_n else ""
        summary = (
            f"发现 {cand_n} 条可否词高耗零转化搜索词{spend}，"
            f"另有 {prot_n} 条点击不足 {data['min_clicks']} 次小样本词受保护。"
        )
        actions = [f"neg:{g['campaign_id']}" for g in data["zero_conversion_groups"]]
        return {"tool": tool_name, "data": data, "summary": summary, "actions": actions}

    if tool_name == "inspect_ad_inventory_eta":
        vis, inv_map = compute_inventory_map(
            db, user, campaigns, end_date=baseline["end_date"]
        )
        critical = [v["sku_code"] for v in inv_map.values() if v["current_stock_risk"] == "critical"]
        stale = [v["sku_code"] for v in inv_map.values() if v["is_stale"]]
        if vis == "restricted":
            summary = "当前账号无目标 FBA 仓查看权限，库存覆盖受限，禁止盲目加投。"
        else:
            parts = [f"核查 {len(inv_map)} 组店铺/SKU 库存"]
            if critical:
                parts.append(f"低库存/断货高危：{', '.join(sorted(set(critical)))}")
            if stale:
                parts.append(f"库存数据过期：{', '.join(sorted(set(stale)))}")
            summary = "；".join(parts) + "。"
        actions = [
            f"dec:{c['campaign_id']}"
            for c in campaigns
            if inv_map.get((c["store_id"], c["sku_id"]), {}).get("current_stock_risk") == "critical"
        ]
        return {
            "tool": tool_name,
            "data": {"visibility": vis, "map": inv_map},
            "summary": summary,
            "actions": actions,
        }

    if tool_name == "inspect_ad_profit_breakeven":
        if not can_view_profit_detail(user):
            raise PermissionError("当前岗位无成本与贡献利润查看权限")
        vis, be_map = compute_break_even_map(
            db, user, campaigns, days=req.sales_window_days, as_of=req.as_of
        )
        est = [
            f"{v['sku_code']}({v['currency']}) 盈亏平衡ACOS={v['break_even_acos_pct']}%"
            for v in be_map.values()
            if v["status"] == "estimated"
        ]
        unavail = [v["sku_code"] for v in be_map.values() if v["status"] == "unavailable"]
        summary = (
            ("已估算盈亏平衡 ACOS：" + "；".join(est[:4])) if est else "当前范围无可比财务流水用于估算盈亏平衡 ACOS"
        )
        if unavail:
            summary += f"；数据缺口：{', '.join(sorted(set(unavail)))}"
        return {
            "tool": tool_name,
            "data": {"visibility": vis, "map": be_map},
            "summary": summary + "。",
            "actions": [],
        }

    if tool_name == "inspect_ad_rules_and_reviews":
        cfg = load_active_rule_config(db)
        reviews = collect_post_approval_reviews(
            db,
            user,
            store_id=req.store_id,
            campaign_id=req.campaign_id,
            sku_code=req.sku_code,
            window_days=req.sales_window_days,
            campaign_scope=valid_cids,
        )
        obs = sum(1 for r in reviews if r["status"] == "observing")
        comp = sum(1 for r in reviews if r["status"] == "comparable")
        summary = (
            f"当前启用 {cfg['rules_count']} 条自动化规则（小样本底线 {cfg['min_clicks']} 次点击）；"
            f"已执行广告草稿复盘 {len(reviews)} 条（可比 {comp} 条，待观察 {obs} 条）。"
        )
        return {
            "tool": tool_name,
            "data": {"rule_config": cfg, "reviews": reviews},
            "summary": summary,
            "actions": [],
        }

    raise ValueError(f"未授权或未知工具：{tool_name}")


def snapshot_fingerprint(
    db: Session, user: UserContext, req: AdDecisionInput
) -> str:
    """Compute a lightweight deterministic fingerprint to detect mid-flight budget/keyword mutations."""
    baseline = collect_ad_baseline(
        db,
        user,
        store_id=req.store_id,
        sku_code=req.sku_code,
        campaign_id=req.campaign_id,
        ad_type=req.ad_type,
        days=req.sales_window_days,
        currency=req.currency,
        attribution_window=req.attribution_window,
        as_of=req.as_of,
    )
    cids = [c["campaign_id"] for c in baseline.get("campaigns") or []]
    camp_state = []
    if cids:
        for c in db.scalars(select(AdCampaign).where(AdCampaign.id.in_(cids)).order_by(AdCampaign.id)):
            camp_state.append((c.id, str(c.daily_budget), c.status, c.dayparting_policy_id))
    kw_state = []
    if cids:
        for k in db.scalars(
            select(AdKeywordFact).where(AdKeywordFact.campaign_id.in_(cids)).order_by(AdKeywordFact.id)
        ):
            kw_state.append((k.id, k.status, k.clicks, str(k.spend), k.orders))
    raw = json.dumps(
        {
            "groups": [(g["group_key"], g["spend"], g["attributed_sales"]) for g in baseline.get("groups", [])],
            "camps": camp_state,
            "kws": kw_state,
        },
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
