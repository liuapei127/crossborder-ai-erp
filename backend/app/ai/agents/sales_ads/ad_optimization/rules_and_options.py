"""Keyword negative governance, multi-option strategy comparison, and post-approval reviews."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.ai.agents.sales_ads.ad_optimization.profit_stock import attach_campaign_break_even
from app.core.security import UserContext
from app.domains.sales_ads import service as svc
from app.models.entities import (
    AIActionDraft,
    AdAutomationRule,
    AdCampaign,
    AdDailyFact,
    AuditLog,
    SKU,
)

CAUSALITY_CAVEAT = (
    "同期指标受大盘流量、竞品出价、自然转化与归因窗口延迟影响，前后变化不等同于本次调整的直接收益。"
)
KEYWORD_DOUBLE_COUNT_NOTE = (
    "关键词与买家搜索词报表为活动内部流量拆解，花费已包含在对应广告活动总花费中，严禁与活动报表叠加重复计费。"
)


def _d(val: Any) -> Decimal:
    return Decimal(str(val))


def load_active_rule_config(db: Session) -> dict[str, Any]:
    rules = list(db.scalars(select(AdAutomationRule).where(AdAutomationRule.enabled.is_(True))))
    min_clicks = 10
    neg_rules: list[tuple[str, dict[str, Any]]] = []
    dec_rule: tuple[str, dict[str, Any]] | None = None
    inc_rule: tuple[str, dict[str, Any]] | None = None

    for r in rules:
        p = json.loads(r.params_json or "{}")
        if r.action_type == "skip":
            min_clicks = max(min_clicks, int(p.get("clicks_lt", 10)))
        elif r.action_type == "negative_keyword":
            neg_rules.append((r.rule_code, p))
        elif r.action_type == "decrease_budget" and dec_rule is None:
            dec_rule = (r.rule_code, p)
        elif r.action_type == "increase_budget" and inc_rule is None:
            inc_rule = (r.rule_code, p)

    return {
        "min_clicks": min_clicks,
        "neg_rules": neg_rules,
        "dec_rule": dec_rule,
        "inc_rule": inc_rule,
        "rules_count": len(rules),
    }


def collect_keyword_governance(
    db: Session,
    user: UserContext,
    *,
    store_id: str | None = None,
    campaign_id: str | None = None,
    sku_code: str | None = None,
    campaigns_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Evaluate keyword & search term rows against existing protection rules:
    - clicks < max(10, skip.clicks_lt): strictly protected (9 protected, 10 eligible)
    - only term_type == 'search_term' is eligible for negative keyword draft
    - status must be 'enabled' (already negated/paused excluded)
    - orders == 0 and spend >= min_spend (currency matched)
    """
    cfg = load_active_rule_config(db)
    min_clicks = cfg["min_clicks"]
    neg_rules = cfg["neg_rules"]
    rows = svc.keywords(db, user, store_id=store_id, campaign_id=campaign_id, sku_code=sku_code)

    candidates: list[dict[str, Any]] = []
    protected: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    waste_groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)

    for row in rows:
        cid = row["campaign_id"]
        campaign = (campaigns_by_id or {}).get(cid)
        if campaigns_by_id is not None and (not campaign or not campaign["active_days"] or any(
            campaign[key] != row[key] for key in ("store_id", "sku_code", "currency")
        )):
            continue
        cname = campaign["campaign_name"] if campaign else None
        base_item = {
            "keyword_id": row["id"],
            "campaign_id": cid,
            "campaign_name": cname,
            "store_id": row["store_id"],
            "sku_code": row["sku_code"],
            "term_type": row["term_type"],
            "keyword_text": row["keyword_text"],
            "match_type": row["match_type"],
            "clicks": row["clicks"],
            "spend": row["spend"],
            "orders": row["orders"],
            "attributed_sales": row["attributed_sales"],
            "currency": row["currency"],
            "status": row["status"],
        }

        if row["status"] != "enabled":
            excluded.append(
                {
                    **base_item,
                    "eligible_for_negative": False,
                    "protection_reason": f"当前状态为 {row['status']}（已否词或停用），无需重复提交。",
                    "rule_code": None,
                    "attribution_delay_note": None,
                }
            )
            continue

        if row["clicks"] < min_clicks:
            protected.append(
                {
                    **base_item,
                    "eligible_for_negative": False,
                    "protection_reason": (
                        f"小样本保护：当前仅 {row['clicks']} 次点击（< {min_clicks} 次底线），禁止否词或自动降价。"
                    ),
                    "rule_code": "RULE-SMALL-SAMPLE",
                    "attribution_delay_note": "样本量不足，尚无法判断词效。",
                }
            )
            continue

        if row["term_type"] != "search_term":
            excluded.append(
                {
                    **base_item,
                    "eligible_for_negative": False,
                    "protection_reason": "该词为投放关键词（keyword），非买家搜索词（search_term），建议调整竞价或单独评估而非直接否词。",
                    "rule_code": None,
                    "attribution_delay_note": None,
                }
            )
            continue

        matched_code: str | None = None
        if neg_rules:
            for code, p in neg_rules:
                req_clicks = max(min_clicks, int(p.get("min_clicks", 10)))
                req_orders = int(p.get("orders", 0))
                req_spend = float(p.get("min_spend", 30))
                req_curr = p.get("currency")
                if (
                    row["clicks"] >= req_clicks
                    and row["orders"] == req_orders
                    and row["spend"] >= req_spend
                    and (not req_curr or row["currency"] == req_curr)
                ):
                    matched_code = code
                    break
        else:
            # Fallback baseline threshold if all stop-loss rules were disabled
            if row["orders"] == 0 and row["spend"] >= 30:
                matched_code = "DEFAULT-STOP-LOSS"

        if matched_code:
            item = {
                **base_item,
                "eligible_for_negative": True,
                "protection_reason": None,
                "rule_code": matched_code,
                "attribution_delay_note": "提交否词前请确认近 7 天归因窗口无滞后转化订单，且确认词意与核心卖点无关。",
            }
            candidates.append(item)
            waste_groups[(row["store_id"], row["sku_code"], cid, row["currency"])].append(item)
        else:
            excluded.append(
                {
                    **base_item,
                    "eligible_for_negative": False,
                    "protection_reason": (
                        "已有转化订单" if row["orders"] > 0 else "花费未达止损阈值或币种未命中规则"
                    ),
                    "rule_code": None,
                    "attribution_delay_note": None,
                }
            )

    zero_conversion_groups = [
        {
            "store_id": sid,
            "sku_code": sku,
            "campaign_id": cid,
            "currency": curr,
            "spend": float(sum(_d(t["spend"]) for t in items)),
            "terms": [t["keyword_text"] for t in items],
            "keyword_ids": [t["keyword_id"] for t in items],
        }
        for (sid, sku, cid, curr), items in sorted(waste_groups.items())
    ]

    subtotals = defaultdict(Decimal)
    for group in zero_conversion_groups:
        subtotals[group["store_id"], group["currency"]] += _d(group["spend"])
    return {
        "spend_summary": "、".join(
            f"{store} {currency} {amount:.2f}" for (store, currency), amount in sorted(subtotals.items())
        ),
        "min_clicks": min_clicks,
        "candidates": candidates,
        "protected": protected,
        "excluded": excluded,
        "zero_conversion_groups": zero_conversion_groups,
        "double_count_note": KEYWORD_DOUBLE_COUNT_NOTE,
    }


def _compute_decrease_budget(
    daily_budget: Decimal,
    avg_daily_spend: float | None,
    util_pct: float | None,
    dec_percent: float,
    stock_risk: str,
) -> tuple[float, str, bool]:
    """
    Dynamically calculate suggested daily budget without hardcoded campaign targets or flat overrides.
    Returns (suggested_budget, explanation, is_meaningful).
    """
    base_factor = Decimal("1") - _d(dec_percent) / Decimal("100")
    # If stock is critical and spend is high, tighten slightly more (up to +10% extra cap) based on rule percent
    if stock_risk == "critical":
        effective_pct = min(45.0, max(dec_percent, dec_percent + 5.0))
        base_factor = Decimal("1") - _d(effective_pct) / Decimal("100")
    else:
        effective_pct = dec_percent

    raw_new = max(Decimal("1.00"), (daily_budget * base_factor).quantize(Decimal("0.01")))
    if avg_daily_spend is not None and util_pct is not None and util_pct < 70.0:
        # Spend is well below current budget cap!
        if float(raw_new) >= avg_daily_spend:
            # Cap would still exceed actual daily spend -> warn not meaningful unless anchored below actual spend
            meaningful_cap = max(
                Decimal("1.00"), (_d(avg_daily_spend) * Decimal("0.85")).quantize(Decimal("0.01"))
            )
            return (
                float(meaningful_cap),
                (
                    f"当前预算利用率仅 {util_pct:.2f}%（日均实际花费 {avg_daily_spend:.2f} < 日预算上限 {float(daily_budget):.2f}）；"
                    f"若仅按常规降幅调整仍高于日均消耗则控耗无效，如需硬控日耗需降至 {float(meaningful_cap):.2f} 以下，优先建议通过否词/调出价优化。"
                    "预算上限差额不等于实际已节省金额。"
                ),
                False,
            )

    delta = daily_budget - raw_new
    return (
        float(raw_new),
        (
            f"按启用控流口径（降幅约 {effective_pct:.0f}%）建议将日预算上限从 {float(daily_budget):.2f} 调至 {float(raw_new):.2f}"
            f"（日预算上限下调 {float(delta):.2f}；注意：预算上限差额仅代表支出天花板收窄，不等于已节省金额）。"
        ),
        True,
    )


def _compute_scale_budget(
    daily_budget: Decimal,
    inc_percent: float,
) -> tuple[float, str]:
    factor = Decimal("1") + _d(inc_percent) / Decimal("100")
    new_b = (daily_budget * factor).quantize(Decimal("0.01"))
    delta = new_b - daily_budget
    return (
        float(new_b),
        f"按启用放量规则（上调 {inc_percent:.0f}%）试算谨慎放量至 {float(new_b):.2f}（上限增加 {float(delta):.2f}，须小步验证转化）。",
    )


def build_campaign_decisions(
    db: Session,
    campaigns: list[dict[str, Any]],
    break_even_map: dict[tuple[str, str, str], dict[str, Any]],
    inventory_map: dict[tuple[str, str], dict[str, Any]],
    kw_gov: dict[str, Any],
    evidence_ids_by_campaign: dict[str, list[str]],
) -> list[dict[str, Any]]:
    cfg = load_active_rule_config(db)
    dec_params = cfg["dec_rule"][1] if cfg["dec_rule"] else {"acos_gt": 45, "cover_lt": 7, "percent": 30}
    inc_params = cfg["inc_rule"][1] if cfg["inc_rule"] else {"acos_lt": 25, "cover_gte": 14, "utilization_gte": 85, "percent": 20}
    dec_pct = float(dec_params.get("percent", 30))
    inc_pct = float(inc_params.get("percent", 20))
    acos_gt = float(dec_params.get("acos_gt", 45))
    acos_lt = float(inc_params.get("acos_lt", 25))
    util_gte = float(inc_params.get("utilization_gte", 85))

    neg_by_camp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    prot_by_camp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in kw_gov["candidates"]:
        neg_by_camp[c["campaign_id"]].append(c)
    for p in kw_gov["protected"]:
        prot_by_camp[p["campaign_id"]].append(p)

    decisions: list[dict[str, Any]] = []
    for c in campaigns:
        cid = c["campaign_id"]
        curr = c["currency"]
        base_be = break_even_map[(c["store_id"], c["sku_code"], curr)]
        be = attach_campaign_break_even(base_be, c["acos_pct"])
        inv = inventory_map[(c["store_id"], c["sku_id"])]
        camp_negs = [k for k in neg_by_camp.get(cid, []) if k["currency"] == curr]
        camp_prots = [k for k in prot_by_camp.get(cid, []) if k["currency"] == curr]

        spend = c["spend"]
        sales = c["attributed_sales"]
        acos = c["acos_pct"]
        util = c["budget_utilization_pct"]
        daily_budget_dec = _d(c["daily_budget"])
        stock_risk = inv["current_stock_risk"]
        stock_stale = inv["is_stale"]

        # Profitability awareness (only when break-even is visible & estimated)
        be_estimated = be["status"] == "estimated"
        above_break_even = be_estimated and be["profitable_under_pre_ad"] is False
        high_acos_but_profitable = (
            be_estimated
            and acos is not None
            and acos >= 40.0
            and be["profitable_under_pre_ad"] is True
        )
        zero_sales_with_spend = spend > 0 and sales == 0
        high_acos = (acos is not None and acos >= acos_gt) or zero_sales_with_spend
        low_stock_pressure = stock_risk in ("critical", "low")

        # 1. Build 4 explicit options: maintain / decrease_budget / scale_up / negative_keywords
        dec_budget, dec_note, dec_meaningful = _compute_decrease_budget(
            daily_budget_dec, c["avg_daily_spend"], util, dec_pct, stock_risk
        )
        scale_budget, scale_note = _compute_scale_budget(daily_budget_dec, inc_pct)

        # Evaluate Negative Keywords option
        if camp_negs:
            neg_spend = float(sum(_d(x["spend"]) for x in camp_negs))
            neg_opt = {
                "action_code": f"neg:{cid}",
                "action_type": "negative_keywords",
                "label": f"提交搜索词否词草稿（{len(camp_negs)} 词）",
                "recommended": False,
                "feasibility": "viable",
                "rationale": (
                    f"命中 {len(camp_negs)} 条高耗零转化买家搜索词（合计花费 {neg_spend:.2f} {curr}，均满足点击 >= {kw_gov['min_clicks']} 次且零订单）。"
                ),
                "counter_arguments": [
                    "近 7 天归因窗口可能存在延迟转化订单，否词前请确认搜索词与产品核心卖点无关",
                    "搜索词花费属于活动内部拆解，不可与活动花费重复计算节流空间",
                ],
                "suggested_budget": None,
                "budget_delta_note": None,
                "utilization_note": None,
                "keyword_ids": [x["keyword_id"] for x in camp_negs],
            }
        else:
            neg_opt = {
                "action_code": f"neg:{cid}",
                "action_type": "negative_keywords",
                "label": "否词候选",
                "recommended": False,
                "feasibility": "blocked",
                "rationale": (
                    f"暂无满足条件的买家搜索词否词候选（已保护 {len(camp_prots)} 条点击不足 {kw_gov['min_clicks']} 次的小样本词）。"
                    if camp_prots
                    else "暂无命中规则的高耗零转化买家搜索词。"
                ),
                "counter_arguments": [f"严格执行小样本保护（点击 < {kw_gov['min_clicks']} 次禁止否词）与搜索词类型限定"],
                "suggested_budget": None,
                "budget_delta_note": None,
                "utilization_note": None,
                "keyword_ids": [],
            }

        # Evaluate Decrease Budget option
        dec_counters = [
            "高 ACOS 不应直接自动停投，骤降预算可能导致核心关键词权重和自然排名流失",
            "预算上限调整仅约束最大花费，差额不等于实际已节省金额",
        ]
        if high_acos_but_profitable:
            dec_counters.insert(
                0,
                f"虽然 ACOS 为 {acos:.2f}%，但仍低于盈亏平衡 ACOS（{be['break_even_acos_pct']:.2f}%），广告前贡献空间仍为正（余量 +{be['acos_headroom_pct']:.2f}%）",
            )
        if not dec_meaningful:
            dec_feas = "not_meaningful"
        elif c["status"] != "enabled":
            dec_feas = "blocked"
            dec_counters.append(f"当前活动状态为 {c['status']}，无需降预算")
        elif high_acos or above_break_even or (stock_risk == "critical" and spend > 0):
            dec_feas = "viable"
        else:
            dec_feas = "viable"
        dec_opt = {
            "action_code": f"dec:{cid}",
            "action_type": "decrease_budget",
            "label": f"控流降预算至 {curr} {dec_budget:.2f}",
            "recommended": False,
            "feasibility": dec_feas,
            "rationale": dec_note,
            "counter_arguments": dec_counters,
            "suggested_budget": dec_budget,
            "budget_delta_note": f"日预算上限 {c['daily_budget']:.2f} → {dec_budget:.2f} {curr}（上限差额 {dec_budget - c['daily_budget']:+.2f} {curr}，非已节省金额）",
            "utilization_note": c["budget_utilization_note"],
            "keyword_ids": [],
        }

        # Evaluate Scale Up option
        scale_blockers: list[str] = []
        if c["status"] != "enabled":
            scale_blockers.append(f"活动当前状态为 {c['status']}")
        if stock_stale:
            scale_blockers.append("库存数据过期，核实前禁止盲目加投")
        if inv["visibility"] != "visible":
            scale_blockers.append("缺少可核验的 FBA 库存覆盖，禁止盲目加投")
        if low_stock_pressure or not inv["allow_scale_up"]:
            scale_blockers.append(
                f"当前库存覆盖不足或存在在途缺口（{inv['fba_cover_days']} 天，在途 {inv['inbound']} 件），加投将加速断货"
            )
        if high_acos or above_break_even or zero_sales_with_spend:
            scale_blockers.append("当前广告效率偏弱或归因销售不足，不宜放量")

        if scale_blockers:
            scale_feas = "blocked"
            scale_rationale = "不建议放量：" + "；".join(scale_blockers) + "。"
        elif util is None or util < util_gte:
            scale_feas = "not_meaningful"
            scale_rationale = (
                f"ACOS（{acos}%）与预计库存覆盖（{inv['projected_cover_days']} 天）具备空间，"
                f"但当前预算利用率仅 {util if util is not None else '未知'}%（低于 {util_gte:.0f}% 阈值），"
                "单纯提高预算上限难以转化为有效增量消耗，建议先扩词或优化出价后再评估加预算。"
            )
        elif acos is not None and acos < acos_lt and (not be_estimated or be["profitable_under_pre_ad"]):
            scale_feas = "viable"
            scale_rationale = scale_note + f" 当前预算利用率 {util:.2f}%，库存预计覆盖 {inv['projected_cover_days']} 天。"
        else:
            scale_feas = "not_meaningful"
            scale_rationale = "当前 ACOS 未达放量优效线或缺少充分利润空间，暂不建议加投。"

        scale_opt = {
            "action_code": f"inc:{cid}",
            "action_type": "scale_up",
            "label": f"谨慎放量至 {curr} {scale_budget:.2f}",
            "recommended": False,
            "feasibility": scale_feas,
            "rationale": scale_rationale,
            "counter_arguments": [
                "放量后 CPC 可能抬升并稀释边际转化，需在 3–7 天内复盘 ACOS 与可售覆盖",
                "若在途货件延误，放量会提前触发断货风险",
            ],
            "suggested_budget": scale_budget if scale_feas == "viable" else None,
            "budget_delta_note": (
                f"日预算上限 {c['daily_budget']:.2f} → {scale_budget:.2f} {curr}" if scale_feas == "viable" else None
            ),
            "utilization_note": c["budget_utilization_note"],
            "keyword_ids": [],
        }

        # Evaluate Maintain option
        maint_counters: list[str] = []
        if high_acos or above_break_even:
            maint_counters.append("若维持现状，高 ACOS 或低库存消耗将继续侵蚀贡献空间")
        if camp_negs:
            maint_counters.append(f"存在 {len(camp_negs)} 条零转化搜索词仍在消耗预算")
        if zero_sales_with_spend:
            maint_counters.append("持续花费且零归因销售需要人工核对 Listing 转化与归因延迟")
        maint_opt = {
            "action_code": f"keep:{cid}",
            "action_type": "maintain",
            "label": "维持观察",
            "recommended": False,
            "feasibility": "viable",
            "rationale": (
                f"当前活动花费 {spend:.2f} {curr}、归因销售 {sales:.2f} {curr}，可先保留现有预算上限并持续跟踪归因成熟度与转化。"
            ),
            "counter_arguments": maint_counters or ["持续观察归因成熟与竞品出价变化"],
            "suggested_budget": None,
            "budget_delta_note": None,
            "utilization_note": c["budget_utilization_note"],
            "keyword_ids": [],
        }

        # 2. Pick primary recommended action & priority cleanly from data
        stop_conditions: list[str] = []
        if stock_risk == "critical" and (high_acos or above_break_even) and c["status"] == "enabled":
            if dec_meaningful:
                rec_action = "decrease_budget"
                rec_label = f"优先控预算至 {curr} {dec_budget:.2f}" + ("并同步否词" if camp_negs else "")
                priority = "P0"
                severity = "high"
                review_days = 3
            elif camp_negs:
                rec_action = "negative_keywords"
                rec_label = "优先否词止损（预算未满额）"
                priority = "P0"
                severity = "high"
                review_days = 3
            else:
                rec_action = "decrease_budget"
                rec_label = f"低库存控流并复核出价（参考上限 {curr} {dec_budget:.2f}）"
                priority = "P0"
                severity = "high"
                review_days = 3
            stop_conditions = [
                f"若 {c['sku_code']} FBA 可售覆盖跌破 3 天，立即暂停加价并升级人工复核是否限流",
                "若调整后 3 天内 ACOS 仍高于盈亏平衡线或 45%，复查核心投放词出价与 Listing 转化问题",
            ]
        elif zero_sales_with_spend and c["status"] == "enabled":
            if camp_negs:
                rec_action = "negative_keywords"
                rec_label = "优先否掉零转化搜索词并复核投放"
                priority = "P0"
                severity = "high"
                review_days = 3
            elif dec_meaningful:
                rec_action = "decrease_budget"
                rec_label = f"零归因销售控预算至 {curr} {dec_budget:.2f}"
                priority = "P0"
                severity = "high"
                review_days = 3
            else:
                rec_action = "maintain"
                rec_label = "人工复核零归因原因（勿自动停投）"
                priority = "P1"
                severity = "high"
                review_days = 3
            stop_conditions = [
                "若等待 7d_click 归因成熟后仍连续 3 天零订单且累计花费继续扩大，由运营人工评估暂停或重构词表",
            ]
        elif high_acos_but_profitable and not low_stock_pressure:
            if camp_negs:
                rec_action = "negative_keywords"
                rec_label = "仅否掉零转化词（活动整体仍在盈亏平衡内）"
                priority = "P1"
                severity = "medium"
                review_days = 7
            else:
                rec_action = "maintain"
                rec_label = "维持投放并精细化调优（ACOS 低于盈亏平衡线）"
                priority = "P2"
                severity = "low"
                review_days = 7
            stop_conditions = [
                f"若 ACOS 升破盈亏平衡线（{be['break_even_acos_pct']:.2f}%）或可售覆盖低于 7 天，转入控预算评审",
            ]
        elif (above_break_even or high_acos) and c["status"] == "enabled":
            if camp_negs and not dec_meaningful:
                rec_action = "negative_keywords"
                rec_label = "优先否词止损（花费未触达预算上限）"
                priority = "P0"
                severity = "high"
                review_days = 5
            elif dec_meaningful:
                rec_action = "decrease_budget"
                rec_label = f"控预算至 {curr} {dec_budget:.2f}"
                priority = "P1"
                severity = "high"
                review_days = 5
            else:
                rec_action = "maintain"
                rec_label = "维持上限并人工调优出价/词表（预算未触达上限）"
                priority = "P1"
                severity = "medium"
                review_days = 5
            stop_conditions = [
                "调整后 5–7 天若 ACOS 仍未回落至目标区间，复核落地页转化与高耗词出价",
            ]
        elif camp_negs:
            rec_action = "negative_keywords"
            rec_label = f"清理 {len(camp_negs)} 条零转化搜索词"
            priority = "P1"
            severity = "medium"
            review_days = 7
            stop_conditions = ["若否词后自然与广告总订单显著下滑，核查是否误伤长尾转化词"]
        elif scale_feas == "viable":
            rec_action = "scale_up"
            rec_label = f"谨慎放量至 {curr} {scale_budget:.2f}"
            priority = "P1"
            severity = "info"
            review_days = 7
            stop_conditions = [
                "放量后若 ACOS 升超目标线或预计库存覆盖跌破 14 天，立即回调预算",
            ]
        else:
            rec_action = "maintain"
            rec_label = "维持观察"
            priority = "P2"
            severity = "medium" if low_stock_pressure or stock_stale else "info"
            review_days = 7
            stop_conditions = [
                "若后续 ACOS 突破阈值或可售覆盖跌破 7 天，重新触发投放评估",
            ]

        alternatives = [maint_opt, dec_opt, scale_opt, neg_opt]
        if zero_sales_with_spend and c["active_days"] < c.get("sales_window_days", 7):
            rec_action, rec_label, priority, severity = "maintain", "日报缺失，先补报再核对转化", "P1", "medium"
            stop_conditions = ["补齐本期日事实后重新分析"]
            alternatives, camp_negs = [], []
        elif zero_sales_with_spend:
            rec_label += "（归因已成熟，人工复核）" if c.get("attribution_mature") else "（归因待核，不自动停投）"
        if not c["active_days"]:
            rec_action, rec_label, priority, severity = "maintain", "缺少日事实，待核实", "P1", "info"
            stop_conditions = ["补齐本期日事实后重新分析"]
            alternatives = []
        for alt in alternatives:
            if alt["action_type"] == rec_action:
                alt["recommended"] = True
                if alt["feasibility"] == "viable":
                    alt["feasibility"] = "recommended"

        # Waste ranking score (higher = more urgent waste/risk)
        waste_score = 0.0
        if zero_sales_with_spend:
            waste_score += 80.0 + min(spend, 500.0) / 10.0
        elif acos is not None:
            if be_estimated and be["break_even_acos_pct"] is not None:
                excess = max(0.0, acos - be["break_even_acos_pct"])
                waste_score += excess * 1.5
            elif acos > 40.0:
                waste_score += (acos - 40.0) * 1.2
        if stock_risk == "critical" and spend > 0:
            waste_score += 25.0
        if camp_negs:
            waste_score += min(30.0, sum(x["spend"] for x in camp_negs) / 5.0)
        waste_score = round(waste_score, 2)

        # Operator pre-fill payloads (NEVER auto-created; operator must explicitly confirm!)
        prefill_budget = None
        if c["status"] == "enabled" and rec_action in ("decrease_budget", "scale_up"):
            target_b = dec_budget if rec_action == "decrease_budget" else scale_budget
            prefill_budget = {
                "campaign_id": cid,
                "campaign_name": c["campaign_name"],
                "store_id": c["store_id"],
                "currency": curr,
                "current_daily_budget": c["daily_budget"],
                "suggested_daily_budget": target_b,
                "reason": f"Agent 05 建议（{rec_label}）：{c['campaign_name']} ACOS={acos if acos is not None else '零销售'}%，库存覆盖={inv['fba_cover_days']}天",
                "caveat": "提交后仅生成待审批草稿（AIActionDraft），审批通过前不会改动活动日预算；预算差额不等于已节省金额。",
            }

        prefill_neg = None
        if camp_negs:
            prefill_neg = {
                "store_id": c["store_id"],
                "campaign_id": cid,
                "keyword_ids": [x["keyword_id"] for x in camp_negs],
                "keywords": [x["keyword_text"] for x in camp_negs],
                "total_term_spend": float(sum(_d(x["spend"]) for x in camp_negs)),
                "currency": curr,
                "reason": f"Agent 05 否词候选：{len(camp_negs)} 条搜索词满足点击 >= {kw_gov['min_clicks']} 次且零转化",
                "caveat": "仅覆盖 search_term 且已过滤点击不足 10 次的小样本词；提交后需经人工终审生效。",
            }

        top_counters = next((a["counter_arguments"] for a in alternatives if a["recommended"]), [])

        decisions.append(
            {
                "campaign_id": cid,
                "campaign_name": c["campaign_name"],
                "store_id": c["store_id"],
                "store_name": c["store_name"],
                "sku_id": c["sku_id"],
                "sku_code": c["sku_code"],
                "ad_type": c["ad_type"],
                "status": c["status"],
                "currency": curr,
                "attribution_window": c["attribution_window"],
                "date_range": c["date_range"],
                "prev_date_range": c["prev_date_range"],
                "daily_budget": c["daily_budget"],
                "period_budget_cap": c["period_budget_cap"],
                "avg_daily_spend": c["avg_daily_spend"],
                "budget_utilization_pct": util,
                "budget_binding": c["budget_binding"],
                "budget_utilization_note": c["budget_utilization_note"],
                **{key: c[key] if c["active_days"] else None
                   for key in ("spend", "attributed_sales", "clicks", "orders", "impressions")},
                "acos_pct": acos,
                "roas": c["roas"],
                "cpc": c["cpc"],
                "ctr_pct": c["ctr_pct"],
                "cvr_pct": c["cvr_pct"],
                "cpa": c["cpa"],
                "prev_spend": c["prev_spend"] if c["prev_active_days"] else None,
                "prev_attributed_sales": c["prev_attributed_sales"] if c["prev_active_days"] else None,
                "prev_acos_pct": c["prev_acos_pct"],
                "prev_roas": c["prev_roas"],
                "attribution_note": c["attribution_note"],
                "zero_denominator_notes": c["zero_denominator_notes"] if c["active_days"] else [],
                "waste_score": waste_score,
                "waste_rank": 1,
                "severity": severity,
                "recommended_action": rec_action,
                "recommended_action_label": rec_label,
                "priority": priority,
                "review_after_days": review_days,
                "stop_conditions": stop_conditions,
                "key_evidence_ids": evidence_ids_by_campaign.get(cid, []),
                "counter_arguments": top_counters,
                "alternatives": alternatives,
                "break_even": be,
                "inventory": inv,
                "negative_candidates": camp_negs,
                "protected_keywords": camp_prots,
                "prefill_budget_draft": prefill_budget,
                "prefill_negative_draft": prefill_neg,
            }
        )

    decisions.sort(key=lambda d: (-d["waste_score"], -(d["spend"] or 0.0), d["campaign_id"]))
    for rank, item in enumerate(decisions, start=1):
        item["waste_rank"] = rank
    return decisions


def _agg_window(rows: list[AdDailyFact]) -> dict[str, Any]:
    if not rows:
        return {
            "date_range": None,
            "days_with_data": 0,
            "spend": None,
            "attributed_sales": None,
            "avg_daily_spend": None,
            "clicks": None,
            "orders": None,
            "acos_pct": None,
            "roas": None,
        }
    tot = svc.Totals()
    dates: set[date] = set()
    for r in rows:
        tot.add(svc.Totals(r.spend, r.attributed_sales, r.clicks, r.orders, 0))
        dates.add(r.fact_date)
    d_cnt = len(dates)
    m = tot.metrics()
    return {
        "date_range": f"{min(dates)} ~ {max(dates)}",
        "days_with_data": d_cnt,
        "spend": m["spend"],
        "attributed_sales": m["attributed_sales"],
        "avg_daily_spend": float(round(tot.spend / d_cnt, 2)) if d_cnt > 0 else None,
        "clicks": m["clicks"],
        "orders": m["orders"],
        "acos_pct": m["acos_pct"],
        "roas": m["roas"],
    }


def collect_post_approval_reviews(
    db: Session,
    user: UserContext,
    *,
    store_id: str | None = None,
    campaign_id: str | None = None,
    sku_code: str | None = None,
    window_days: int = 7,
    campaign_scope: set[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Build post-approval review records for executed ad drafts by comparing comparable
    pre-effective and post-effective AdDailyFact windows. Marks 'observing' when
    post-effective data has < 3 days and always warns against naive causal attribution.
    """
    user.require_module_access("ads")
    if not user.can_view_money:
        raise PermissionError("当前岗位无金额查看权")

    allowed_stores = set(svc.store_ids(db, user, store_id))
    drafts = db.scalars(
        select(AIActionDraft)
        .where(
            AIActionDraft.action_type.startswith("ad_", autoescape=True),
            AIActionDraft.status == "executed",
        )
        .order_by(desc(AIActionDraft.created_at))
        .limit(30)
    ).all()

    if not drafts:
        return []

    draft_ids = [d.id for d in drafts]
    exec_logs = {
        log.resource_id: log
        for log in db.scalars(
            select(AuditLog)
            .where(
                AuditLog.resource_type == "ai_action_draft",
                AuditLog.action == "ai.draft_approve_and_execute",
                AuditLog.resource_id.in_(draft_ids),
            )
            .order_by(AuditLog.created_at.desc())
        )
    }

    camps = {
        c.id: (c, code)
        for c, code in db.execute(
            select(AdCampaign, SKU.sku_code).join(SKU, SKU.id == AdCampaign.sku_id)
            .where(AdCampaign.store_id.in_(allowed_stores))
        )
    }

    reviews: list[dict[str, Any]] = []
    for d in drafts:
        payload = json.loads(d.payload_json or "{}")
        evidence = json.loads(d.evidence_json or "[]")
        sid = payload.get("store_id")
        if not sid or sid not in allowed_stores:
            continue

        cid = payload.get("campaign_id")
        if not cid and isinstance(evidence, list) and evidence and isinstance(evidence[0], dict):
            cid = evidence[0].get("campaign_id")

        if campaign_scope is not None and cid not in campaign_scope:
            continue
        camp_pair = camps.get(cid) if cid else None
        if cid and (not camp_pair or camp_pair[0].store_id != sid):
            continue
        cname = camp_pair[0].campaign_name if camp_pair else None
        camp_sku = camp_pair[1] if camp_pair else None
        curr = payload.get("currency") or (camp_pair[0].currency if camp_pair else None)

        if campaign_id and cid != campaign_id:
            continue
        if sku_code and (not camp_sku or camp_sku.upper() != sku_code.upper()):
            continue

        log = exec_logs.get(d.id)
        eff_dt = log.created_at if log else d.created_at
        if eff_dt.tzinfo is None:
            eff_dt = eff_dt.replace(tzinfo=timezone.utc)
        eff_date_str = payload.get("effective_date")
        eff_date = date.fromisoformat(eff_date_str) if eff_date_str else eff_dt.date()

        if d.action_type == "ad_budget_update":
            change_summary = (
                f"日预算上限 {curr or ''} {payload.get('old_budget')} → {curr or ''} {payload.get('new_budget')}"
            )
        elif d.action_type == "ad_negative_keywords":
            kw_count = len(payload.get("keyword_ids") or [])
            change_summary = f"已否词 {kw_count} 条搜索词（{d.executed_ref_id or ''}）"
        elif d.action_type == "ad_dayparting_bind":
            change_summary = f"已绑定分时策略 {payload.get('policy_id')}"
        else:
            change_summary = d.title

        before_start = eff_date - timedelta(days=window_days)
        before_end = eff_date - timedelta(days=1)
        after_start = eff_date
        after_end = eff_date + timedelta(days=window_days - 1)

        before_rows: list[AdDailyFact] = []
        after_rows: list[AdDailyFact] = []
        if cid:
            fact_stmt = select(AdDailyFact).where(
                AdDailyFact.store_id == sid,
                AdDailyFact.campaign_id == cid,
                AdDailyFact.fact_date.between(before_start, after_end),
            )
            if curr:
                fact_stmt = fact_stmt.where(AdDailyFact.currency == curr)
            # Use primary 7d_click window if multiple exist to stay comparable
            all_facts = list(db.scalars(fact_stmt.order_by(AdDailyFact.fact_date)))
            windows = sorted({f.attribution_window for f in all_facts})
            target_win = "7d_click" if "7d_click" in windows else (windows[0] if windows else None)
            for f in all_facts:
                if target_win and f.attribution_window != target_win:
                    continue
                if f.fact_date < eff_date:
                    before_rows.append(f)
                else:
                    after_rows.append(f)

        before_m = _agg_window(before_rows)
        after_m = _agg_window(after_rows)
        delta_notes: list[str] = []

        if after_m["days_with_data"] < 3:
            status = "observing"
            obs_note = (
                f"生效日 {eff_date} 后仅采集到 {after_m['days_with_data']} 天投放事实（少于 3 天），"
                "当前处于「待观察」状态，暂不判定调整收益。"
            )
        elif before_m["days_with_data"] == 0:
            status = "insufficient_data"
            obs_note = f"生效日 {eff_date} 前缺少可比基期数据，仅展示生效后观测结果。"
        else:
            status = "comparable"
            obs_note = (
                f"已按生效日 {eff_date} 对比前 {before_m['days_with_data']} 天与后 {after_m['days_with_data']} 天同币种同窗口指标。"
            )
            if before_m["avg_daily_spend"] is not None and after_m["avg_daily_spend"] is not None:
                diff_s = round(after_m["avg_daily_spend"] - before_m["avg_daily_spend"], 2)
                delta_notes.append(
                    f"日均花费：{before_m['avg_daily_spend']:.2f} → {after_m['avg_daily_spend']:.2f} {curr or ''}（{diff_s:+.2f}）"
                )
            if before_m["acos_pct"] is not None and after_m["acos_pct"] is not None:
                diff_a = round(after_m["acos_pct"] - before_m["acos_pct"], 2)
                delta_notes.append(
                    f"ACOS：{before_m['acos_pct']:.2f}% → {after_m['acos_pct']:.2f}%（{diff_a:+.2f} 个百分点）"
                )
            elif after_m["acos_pct"] is None and (after_m["spend"] or 0) > 0:
                delta_notes.append("生效后归因销售为 0，ACOS 分母为零已置空")

        reviews.append(
            {
                "draft_id": d.id,
                "action_type": d.action_type,
                "title": d.title,
                "store_id": sid,
                "campaign_id": cid,
                "campaign_name": cname,
                "sku_code": camp_sku,
                "currency": curr,
                "approved_by": d.approved_by,
                "effective_at": eff_dt.isoformat(),
                "effective_date": eff_date.isoformat(),
                "change_summary": change_summary,
                "status": status,
                "before_metrics": before_m,
                "after_metrics": after_m,
                "delta_notes": delta_notes,
                "observation_note": obs_note,
                "causality_caveat": CAUSALITY_CAVEAT,
            }
        )

    return reviews
