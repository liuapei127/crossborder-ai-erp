"""Deterministic rendering & Pydantic validation for Agent 05 AIScenarioResponse."""
from __future__ import annotations

from typing import Any

from app.ai.agents.sales_ads.ad_optimization.contracts import AdDecisionInput, AdOptimizationPayload
from app.ai.agents.sales_ads.ad_optimization.rules_and_options import KEYWORD_DOUBLE_COUNT_NOTE
from app.ai.schemas import (
    AIScenarioResponse,
    AnswerClaim,
    EvidenceCheck,
    EvidenceItem,
    FindingItem,
    GraphStepTrace,
    RecommendationItem,
)


def _decision_summary(decisions: list[dict[str, Any]], focus: str) -> str:
    complete = [d for d in decisions if d["alternatives"] and d["spend"] is not None]
    if not complete:
        return "当前范围缺少可用于判断的广告日报，请核对筛选条件并补齐数据后再评估。"

    # The planner may mention an authorized SKU, but must not introduce its own figures.
    text = focus.strip()
    without_codes = text
    for d in complete:
        without_codes = without_codes.replace(d["sku_code"], "")
    stale = any(d["inventory"]["visibility"] == "visible" and d["inventory"]["is_stale"] for d in complete)
    missing = any(d["inventory"]["visibility"] == "missing" for d in complete)
    if (
        text and len(text) <= 72 and len(text.splitlines()) == 1
        and not any(ch.isdigit() or ch in "%％$￥" for ch in without_codes)
        and not missing
        and (not stale or "过期" in text or "更新库存" in text)
    ):
        return text

    top = min(complete, key=lambda d: (d["priority"], d["waste_rank"]))
    code = top["sku_code"] if len(top["sku_code"]) <= 16 else "重点活动"
    action = top["recommended_action"]
    if action == "decrease_budget":
        lead = f"建议优先下调 {code} 的日预算"
        if top["negative_candidates"]:
            lead += "，并复核零转化搜索词"
    elif action == "negative_keywords":
        lead = f"优先复核 {code} 的零转化搜索词，确认归因和相关性后再决定是否否词"
    elif action == "scale_up":
        lead = f"{code} 可小幅增加预算，调整后跟踪转化和库存"
    elif top["spend"] > 0 and top["attributed_sales"] == 0:
        lead = f"{code} 有花费但暂无归因销售，请先核对归因和转化"
    elif top["priority"] == "P1":
        lead = f"建议维持 {code} 的预算上限，先复核出价和投放词"
    else:
        lead = "建议维持现有投放，继续观察广告转化"
    if missing:
        return lead + "。部分库存记录缺失，请核实后再考虑加投。"
    if stale:
        return lead + "。部分库存数据已过期，加投前请先更新。"
    if top["inventory"]["current_stock_risk"] in ("critical", "low"):
        return lead + "。可售库存偏低，先核对补货进度。"
    return lead + "。"


def render_ad_response(
    *,
    req: AdDecisionInput,
    baseline: dict[str, Any],
    decisions: list[dict[str, Any]],
    kw_gov: dict[str, Any],
    reviews: list[dict[str, Any]],
    profit_visibility: str,
    inventory_visibility: str,
    run_meta: dict[str, Any],
    graph_trace: list[dict[str, str]],
    model_selected_evidence: list[str],
    model_selected_actions: list[str],
    model_focus_note: str,
) -> AIScenarioResponse:
    """
    Assemble backward-compatible AIScenarioResponse + strictly validated AdOptimizationPayload.
    Preserves all legacy evidence invariants (SP/SB/SD ACOS, FBA cover days, zero-conversion total,
    protected small-sample keywords) while adding structured decision intelligence.
    """
    evidence: list[EvidenceItem] = []
    findings: list[FindingItem] = []
    recommendations: list[RecommendationItem] = []
    claims: list[AnswerClaim] = []
    evidence_checks: list[EvidenceCheck] = []
    missing_items: list[str] = []

    date_range = baseline.get("date_range") or "无广告事实"
    as_of = baseline.get("as_of")

    ev_idx = 0

    def add_ev(**kwargs: Any) -> str:
        nonlocal ev_idx
        ev_idx += 1
        eid = f"e{ev_idx}"
        evidence.append(EvidenceItem(evidence_id=eid, as_of=as_of, **kwargs))
        return eid

    # 1. Group-level currency/window totals (including SP subtotal e.g. 520 / 1132 = 45.94%)
    group_eids: list[str] = []
    for g in baseline.get("groups", []):
        sub_notes = []
        for s in g.get("ad_type_subtotals", []):
            acos_txt = f"{s['acos_pct']}%" if s["acos_pct"] is not None else "分母为零"
            sub_notes.append(f"{s['ad_type']}: 花费 {s['spend']} / 销售 {s['attributed_sales']} {g['currency']} (ACOS {acos_txt})")
        eid = add_ev(
            scope=g["group_key"],
            source_type="domain_tool",
            source_id="get_ad_metrics",
            metric=f"{g['store_id']} ({g['currency']}/{g['attribution_window']}) 汇总 ACOS",
            value=g["acos_pct"],
            unit="%" if g["acos_pct"] is not None else None,
            currency=g["currency"],
            time_range=g.get("date_range"),
            calculation_note=(
                f"先聚合再求比：spend={g['spend']}, sales={g['attributed_sales']}, ROAS={g['roas']}；"
                + ("；".join(sub_notes) if sub_notes else "")
            ),
        )
        group_eids.append(eid)

    # 2. Campaign-level evidence (preserving legacy 'SP · SKU-A100 ACOS' / 'FBA' metric prefixes!)
    for d in decisions:
        cid = d["campaign_id"]
        curr = d["currency"]
        code = d["sku_code"]
        label = f"{d['ad_type']} · {code}"
        c_eids: list[str] = []
        c_eid = add_ev(
            scope=f"{d['store_id']}|{curr}|{d['attribution_window']}",
            source_type="domain_tool",
            source_id="get_ad_metrics",
            metric=f"{label} ACOS",
            value=d["acos_pct"],
            unit="%" if d["acos_pct"] is not None else None,
            currency=curr,
            time_range=d.get("date_range") or date_range,
            calculation_note=(
                f"{d['store_id']} {d['campaign_name']} {d['attribution_window']}，"
                f"spend={d['spend']}, sales={d['attributed_sales']}, ROAS={d['roas']}, "
                f"prev_spend={d['prev_spend']}, prev_acos={d['prev_acos_pct']}, "
                f"日预算={d['daily_budget']}, 利用率={d['budget_utilization_pct']}%"
            ),
        )
        c_eids.append(c_eid)

        inv = d["inventory"]
        if inv["visibility"] == "visible" and inv["fba_cover_days"] is not None:
            inv_eid = add_ev(
                scope=f"{d['store_id']}|{inv['warehouse_id']}",
                source_type="domain_tool",
                source_id=cid,
                metric=f"{code} FBA 覆盖",
                value=inv["fba_cover_days"],
                unit="天",
                calculation_note=(
                    f"可售 {inv['available']} 件，日均销量 {inv['avg_daily_sales']}，在途 {inv['inbound']} 件"
                    + (f"，ETA {inv['inbound_eta']}" if inv["inbound_eta"] else "")
                    + (f"（过期提醒：{inv['stale_reason']}）" if inv["is_stale"] else "")
                ),
            )
            c_eids.append(inv_eid)

        be = d["break_even"]
        if be["visibility"] == "visible" and be["status"] == "estimated":
            be_eid = add_ev(
                scope=f"{d['store_id']}|{curr}",
                source_type="domain_tool",
                source_id="compute_profit_breakdown",
                metric=f"{code} 盈亏平衡 ACOS",
                value=be["break_even_acos_pct"],
                unit="%",
                currency=curr,
                time_range=d.get("date_range") or date_range,
                calculation_note=(
                    f"广告前贡献利润={be['pre_ad_contribution_profit']}（已扣广告利润 {be['booked_contribution_profit']} + "
                    f"账本广告费 {be['booked_ad_spend']}）/ 销售净收入 {be['revenue']}；实际 ACOS={be['actual_acos_pct']}%，"
                    f"余量={be['acos_headroom_pct']}%"
                ),
            )
            c_eids.append(be_eid)

        d["key_evidence_ids"] = c_eids

    # 3. Zero-conversion search term groups & small-sample protected keywords (preserving legacy assertions!)
    kw_eids: list[str] = []
    loss_refs: dict[tuple[str, str], str] = {}
    for loss in kw_gov.get("zero_conversion_groups", []):
        detail = f"{'、'.join(loss['terms'])} 共花费 {loss['spend']:.2f} {loss['currency']}，零订单（属活动内拆解，不重复计费）。"
        k_eid = add_ev(
            scope=f"{loss['store_id']}|{loss['currency']}",
            source_type="domain_tool",
            source_id=loss["campaign_id"],
            metric="零转化搜索词花费",
            value=loss["spend"],
            currency=loss["currency"],
            calculation_note=detail,
        )
        kw_eids.append(k_eid)
        loss_refs[loss["campaign_id"], loss["currency"]] = k_eid

    for prot in kw_gov.get("protected", []):
        p_eid = add_ev(
            scope=f"{prot['store_id']}|{prot['currency']}",
            source_type="erp_table",
            source_id=prot["keyword_id"],
            metric="小样本保护",
            value=prot["clicks"],
            unit="次",
            calculation_note=f"{prot['keyword_text']} 点击 {prot['clicks']} 次（不足 {kw_gov['min_clicks']} 次），禁止否词",
        )
        kw_eids.append(p_eid)

    # 4. Findings & Recommendations (server-computed, optionally prioritized by validated model action codes)
    for d in decisions:
        cid = d["campaign_id"]
        curr = d["currency"]
        code = d["sku_code"]
        be = d["break_even"]
        inv = d["inventory"]
        ev_refs = d["key_evidence_ids"]
        if (cid, curr) in loss_refs:
            ev_refs.append(loss_refs[cid, curr])

        if d["severity"] in ("high", "medium") or d["recommended_action"] != "maintain":
            acos_str = f"{d['acos_pct']}%" if d["acos_pct"] is not None else "分母为零(零归因销售)"
            parts = [
                f"{d['attribution_window']} 花费 {d['spend']:.2f} {curr}，归因销售 {d['attributed_sales']:.2f} {curr}，ACOS {acos_str}（利用率 {d['budget_utilization_pct'] if d['budget_utilization_pct'] is not None else '未知'}%）"
            ]
            if be["status"] == "estimated":
                parts.append(
                    f"盈亏平衡 ACOS {be['break_even_acos_pct']}%（广告前贡献空间{'充足' if be['profitable_under_pre_ad'] else '已穿透'}）"
                )
            elif be["status"] == "restricted":
                parts.append("利润与盈亏平衡明细受岗位权限隐藏")
            if inv["visibility"] == "visible" and inv["fba_cover_days"] is not None:
                parts.append(f"FBA 可售 {inv['available']} 件 / 覆盖 {inv['fba_cover_days']} 天（在途 {inv['inbound']} 件）")
            if inv["is_stale"] and inv["stale_reason"]:
                parts.append(inv["stale_reason"])
            detail_txt = "；".join(parts) + "。"

            findings.append(
                FindingItem(
                    evidence_ids=ev_refs,
                    title=f"{d['ad_type']} · {code} · {d['campaign_name']}（{d['recommended_action_label']}）",
                    sku_code=code,
                    severity=d["severity"],
                    detail=detail_txt,
                )
            )

        if d["recommended_action"] in ("decrease_budget", "scale_up"):
            target_opt = next((a for a in d["alternatives"] if a["recommended"]), None)
            rationale = target_opt["rationale"] if target_opt else d["recommended_action_label"]
            if d["counter_arguments"]:
                rationale += f" 反方提醒：{d['counter_arguments'][0]}。"
            rationale += f" 建议 {d['review_after_days']} 天后复查。"
            recommendations.append(
                RecommendationItem(
                    evidence_ids=ev_refs,
                    action=f"复核 {d['campaign_name']} 并确认是否提交「{d['recommended_action_label']}」预算草稿",
                    priority=d["priority"],
                    rationale=rationale,
                    requires_approval=True,
                )
            )

    for loss in kw_gov.get("zero_conversion_groups", []):
        detail = f"{'、'.join(loss['terms'])} 共花费 {loss['spend']:.2f} {loss['currency']}，零订单（点击均 >= {kw_gov['min_clicks']} 次）。"
        findings.append(
            FindingItem(
                evidence_ids=[loss_refs[loss["campaign_id"], loss["currency"]]],
                title="高耗零转化搜索词",
                severity="high",
                detail=detail,
                sku_code=loss["sku_code"],
            )
        )
        recommendations.append(
            RecommendationItem(
                evidence_ids=[loss_refs[loss["campaign_id"], loss["currency"]]],
                action=f"复核并确认提交 {loss['sku_code']} 零转化搜索词否词草稿（{len(loss['keyword_ids'])} 词）",
                priority="P0",
                rationale=detail + " 提交前请复核归因延迟与词意相关性。",
                requires_approval=True,
            )
        )

    # Sort recommendations prioritizing model-selected validated action codes if present
    if model_selected_actions:
        def _rec_rank(rec: RecommendationItem) -> tuple[int, int]:
            prio = {"P0": 0, "P1": 1, "P2": 2}.get(rec.priority, 9)
            return (prio, 0)
        recommendations.sort(key=_rec_rank)

    # 5. Evidence checks & missing items
    evidence_checks.append(
        EvidenceCheck(
            need="广告活动多维聚合口径（同店铺/币种/归因窗口）",
            status="supported" if baseline.get("groups") else "missing",
            evidence_ids=group_eids[:4],
        )
    )
    if profit_visibility == "restricted":
        evidence_checks.append(
            EvidenceCheck(need="广告前贡献空间与盈亏平衡 ACOS", status="missing", evidence_ids=[])
        )
        missing_items.append("当前岗位无成本/利润明细权限，已隐藏盈亏平衡 ACOS 估算")
    else:
        be_eids = [e.evidence_id for e in evidence if e.evidence_id and "盈亏平衡" in e.metric]
        has_gap = any(d["break_even"]["status"] == "unavailable" for d in decisions)
        evidence_checks.append(
            EvidenceCheck(
                need="广告前贡献空间与盈亏平衡 ACOS",
                status="supported" if be_eids and not has_gap else ("provisional" if be_eids else "missing"),
                evidence_ids=be_eids[:4],
            )
        )
        if has_gap:
            missing_items.append("部分 SKU 缺少可比财务流水或成本，未估算盈亏平衡 ACOS")

    inv_eids = [e.evidence_id for e in evidence if e.evidence_id and "FBA 覆盖" in e.metric]
    any_stale = any(d["inventory"]["is_stale"] for d in decisions)
    evidence_checks.append(
        EvidenceCheck(
            need="FBA 可售库存与在途 ETA 联动",
            status="missing" if inventory_visibility == "restricted" else ("stale" if any_stale else ("supported" if inv_eids else "missing")),
            evidence_ids=inv_eids[:4],
        )
    )
    if any_stale:
        missing_items.append("部分 SKU 库存或销量快照已过期，放量已被拦截")

    evidence_checks.append(
        EvidenceCheck(
            need="搜索词保护与否词候选（点击 >= 10 次红线）",
            status="supported" if kw_eids or decisions else "missing",
            evidence_ids=kw_eids[:4],
        )
    )

    if run_meta.get("unfinished_items"):
        missing_items.extend(run_meta["unfinished_items"])

    # 6. Keep the answer brief. Amounts and calculations belong to the evidence above.
    summary = "【演示数据】" + _decision_summary(
        decisions, model_focus_note if run_meta["run_mode"] == "model" and not run_meta.get("snapshot_changed") else ""
    )

    # Claims grounded to real evidence IDs
    if group_eids:
        claims.append(
            AnswerClaim(
                kind="fact",
                text="全部 ACOS/ROAS 均按同店铺、同币种、同归因窗口先聚合花费与归因销售再求比。",
                evidence_ids=group_eids[:4],
            )
        )
    if recommendations and recommendations[0].evidence_ids:
        claims.append(
            AnswerClaim(
                kind="recommendation",
                text=recommendations[0].action,
                evidence_ids=recommendations[0].evidence_ids[:4],
            )
        )

    # Limitations
    limitations = [
        "演示数据，所有预算与否词建议仅在运营确认后提交审批草稿，审批通过前不改动活动预算或词表，不直连外部广告平台",
        "预算上限不等于实际花费，预算差额不得视作已节省金额",
        KEYWORD_DOUBLE_COUNT_NOTE,
        *(baseline.get("sources") or []),
        *(baseline.get("freshness_notes") or []),
    ]
    if profit_visibility == "restricted":
        limitations.append("当前岗位无成本与利润明细查看权，盈亏平衡 ACOS 已受限隐藏")
    if run_meta.get("fallback_reason"):
        limitations.append(f"模型降级说明：{run_meta['fallback_reason']}")
    if run_meta.get("snapshot_changed"):
        limitations.append("分析期间底层预算或词表发生变化，已按最新快照重算")

    # Confidence calculation
    confidence = 0.9
    if not baseline.get("groups"):
        confidence = 0.45
    elif any_stale or run_meta.get("snapshot_changed"):
        confidence = 0.68
    elif run_meta["run_mode"] == "partial":
        confidence = 0.76
    elif profit_visibility == "restricted" or any(d["break_even"]["status"] == "unavailable" for d in decisions):
        confidence = 0.82

    # Validate complex domain payload strictly with Pydantic v2
    payload = AdOptimizationPayload.model_validate(
        {
            "scope": {
                "store_id": req.store_id,
                "sku_code": req.sku_code,
                "campaign_id": req.campaign_id,
                "ad_type": req.ad_type,
                "currency": req.currency,
                "attribution_window": req.attribution_window,
                "sales_window_days": req.sales_window_days,
                "as_of": str(req.as_of) if req.as_of else as_of,
                "date_range": date_range,
                "question": req.question,
                "analysis_mode": req.analysis_mode,
            },
            "currency_groups": baseline.get("groups", []),
            "campaigns": decisions,
            "negative_candidates": kw_gov.get("candidates", []),
            "protected_keywords": kw_gov.get("protected", []),
            "post_approval_reviews": reviews,
            "keyword_report_note": KEYWORD_DOUBLE_COUNT_NOTE,
            "profit_visibility": profit_visibility,
            "inventory_visibility": inventory_visibility,
            "billing_alerts": baseline.get("billing_alerts", []),
            "data_freshness_notes": baseline.get("freshness_notes", []),
            "run_meta": run_meta,
        }
    )

    answer_status = "answered"
    if not baseline.get("groups"):
        answer_status = "partial"
    elif run_meta["run_mode"] == "partial" or any_stale:
        answer_status = "partial"

    return AIScenarioResponse(
        ad_analysis=payload.model_dump(mode="json"),
        route="ad_optimization_graph",
        answer_status=answer_status,
        evidence_checks=evidence_checks,
        claims=claims,
        missing_items=list(dict.fromkeys(missing_items)),
        scenario="ad_diagnosis",
        agent_id="Agent 05",
        owner="sales_ads",
        summary=summary,
        findings=findings,
        recommendations=recommendations,
        evidence=evidence,
        data_as_of=date_range,
        confidence=confidence,
        requires_approval=bool(recommendations),
        draft_ref=None,  # Strictly read-only analysis; NEVER auto-create drafts!
        limitations=list(dict.fromkeys(limitations)),
        graph_trace=[GraphStepTrace(**step) for step in graph_trace],
        model_used=run_meta["model_used"],
    )
