"""Render deterministic + Qwen-assisted Agent 07 AIScenarioResponse with full backward compatibility."""
from __future__ import annotations

from typing import Any

from app.ai.schemas import (
    AIScenarioResponse,
    AnswerClaim,
    EvidenceCheck,
    EvidenceItem,
    FindingItem,
    GraphStepTrace,
    RecommendationItem,
)
from app.core.security import UserContext
from .remediation import build_carrier_inquiry_drafts, build_delivery_variance_review


def _build_qc_alerts(facts: dict[str, Any]) -> tuple[list[FindingItem], list[EvidenceItem]]:
    """Mirror existing QC & pending return alerts so warehouse-scoped regression checks stay exact."""
    findings: list[FindingItem] = []
    evidence: list[EvidenceItem] = []
    for row in facts["holds"]:
        label = f"{row['sku_code']}@{row['warehouse_code']}"
        findings.append(
            FindingItem(
                title=f"{label} 待复检",
                severity="medium",
                sku_code=row["sku_code"],
                detail=f"{row['stock_pool']} 待检 {row['inspection_hold']} 件，未计入可用库存。",
            )
        )
        evidence.append(
            EvidenceItem(
                source_type="domain_tool",
                source_id="get_sku_inventory",
                metric=f"{label}_inspection_hold",
                value=row["inspection_hold"],
                unit="件",
            )
        )
    for ret in facts["pending_returns"]:
        findings.append(
            FindingItem(
                title=f"{ret['return_no']} 退货待处理",
                severity="medium",
                sku_code=ret["sku_code"],
                detail=f"{ret['warehouse_id']} 待收 {ret['remaining_qty']} 件，已收待检 {ret['hold_qty']} 件。",
            )
        )
        evidence.append(
            EvidenceItem(
                source_type="erp_table",
                source_id=ret["return_no"],
                metric="pending_rma_qty",
                value=ret["remaining_qty"] + ret["hold_qty"],
                unit="件",
                calculation_note="待收与已收待检合计，已收待检包含在仓库待检数中",
            )
        )
    return findings, evidence


def render_logistics_response(
    *,
    user: UserContext,
    scope_ctx: dict[str, Any],
    facts: dict[str, Any],
    remediation: dict[str, Any],
    tool_results: dict[str, Any],
    restricted_tools: list[dict[str, str]],
    run_meta: dict[str, Any],
    model_notes: dict[str, Any],
    trace: list[dict[str, str]],
) -> AIScenarioResponse:
    """Assemble AIScenarioResponse with backward-compatible evidence/findings and structured logistics_analysis."""
    findings, evidence = _build_qc_alerts(facts)
    evidence_checks: list[EvidenceCheck] = []
    claims: list[AnswerClaim] = []
    missing_items: list[str] = []
    limitations: list[str] = [
        f"【演示数据】业务基准日 {facts['as_of']}（{'演示默认日期' if facts['as_of_is_demo_default'] else '指定业务日'}）；"
        "ETA 与轨迹均为模拟记录，不代表真实承运商或 Amazon 实仓实时数据。",
        "分析全程只读，不会自动修改 ETA、确认签收、创建调拨/采购草稿或联系承运商。",
    ]

    if not user.can_view_money:
        limitations.append("当前岗位无金额查看权限，所有运费报价与增量费用均已隐藏。")
    if restricted_tools:
        limitations.append("权限受限项：" + "；".join(r["reason"] for r in restricted_tools))
    if run_meta.get("snapshot_changed"):
        limitations.append("调查期间检测到货件、轨迹或库存数据发生并发变更，建议刷新页面并重新诊断。")
    if run_meta.get("fallback_reason"):
        limitations.append(f"模型降级说明：{run_meta['fallback_reason']}")
    if facts["duplicate_shipments_skipped"] > 0:
        limitations.append(f"已自动去重 {facts['duplicate_shipments_skipped']} 条重复去重键货件记录。")

    # Keep canonical 1-evidence-per-active-shipment structure (exact backward compatibility with test_wave2_inventory!)
    risks = 0
    unknown = 0
    delay_stockout_count = 0
    delayed_safe_count = 0
    planned_gap_only_count = 0

    for idx, shp in enumerate(facts["active_shipments"], start=1):
        eid = f"SHP-{idx}"
        gap = shp["stockout_gap_days"]
        label = f"{shp['sku_code']}@{shp['warehouse_code']} {shp['shipment_no']}"
        eta = shp["estimated_eta"] or "待确认"
        cover_txt = f"{shp['cover_days']}" if shp["cover_days"] is not None else "未知"
        evidence.append(
            EvidenceItem(
                evidence_id=eid,
                scope=f"{shp['sku_code']}@{shp['warehouse_code']}",
                as_of=facts["as_of"],
                source_type="domain_tool",
                source_id="get_shipment_eta_risks",
                metric=f"{shp['shipment_no']}_stockout_gap_days",
                value=gap,
                unit="天",
                calculation_note=(
                    f"{label} {shp['stock_pool']}，剩余在途 {shp['remaining_qty']} 件（已发 {shp['shipped_qty']}/实收 {shp['received_qty']}），"
                    f"计划 ETA {shp['planned_eta'] or '缺失'} → 最新 ETA {eta}，"
                    f"销量截至 {shp['sales_through'] or '未知'}，窗口 {facts['sales_window_days']} 天，决策 {facts['as_of']}，"
                    f"可售日 {shp['sellable_date'] or '待核'}，连续覆盖缺口按等待减覆盖计算，与逐日缺件量分列。覆盖 {cover_txt} 天，阶段：{shp['fulfillment_stage_label']}"
                ),
            )
        )

        tl_class = shp["timeline_risk_classification"]
        anomaly_tags = "、".join(a["label"] for a in shp["anomalies"])
        if gap is None:
            unknown += 1
            if tl_class == "balance_unknown":
                detail = "目的仓库存余额缺失，覆盖天数未知。补齐余额后重算，暂不评估损失与运费收益。"
            elif shp["eta_pending"]:
                detail = f"ETA 待确认，无法计算断货空窗；{anomaly_tags or '请向承运商核实最新到仓日'}。"
            else:
                detail = f"缺少销量或仓库余额，覆盖天数未知；{anomaly_tags or '不臆测断货日期'}。"
            findings.append(
                FindingItem(
                    evidence_ids=[eid],
                    title=label,
                    severity="medium",
                    detail=detail,
                    sku_code=shp["sku_code"],
                )
            )
            missing_items.append(f"{shp['shipment_no']}：{'ETA 缺失' if shp['eta_pending'] else '销量或库存覆盖缺失'}")
        elif tl_class == "delay_induced_stockout":
            risks += 1
            delay_stockout_count += 1
            detail = (
                f"当前覆盖 {shp['site_cover_days'] if shp['site_cover_days'] is not None else shp['cover_days']} 天，"
                f"预计 {eta} 到达（延误 {shp['delay_days']} 天），联合推演预计首次断货 {shp['first_stockout_date']}，"
                f"延误新增缺货 {shp['delay_added_shortage_qty']} 件（总缺口 {shp['total_shortage_qty']} 件），"
                f"预计恢复 {shp['recovery_date'] or '窗口内未恢复'}。"
                + (f" 异常：{anomaly_tags}。" if anomaly_tags else "")
            )
            findings.append(
                FindingItem(
                    evidence_ids=[eid],
                    title=label,
                    severity="high",
                    detail=detail,
                    sku_code=shp["sku_code"],
                )
            )
        elif tl_class == "planned_baseline_stockout":
            risks += 1
            planned_gap_only_count += 1
            detail = (
                f"当前覆盖 {shp['site_cover_days'] if shp['site_cover_days'] is not None else shp['cover_days']} 天，"
                f"预计 {eta} 到达，单票连续覆盖缺口 {gap} 天。逐日联合推演窗口内总缺口 {shp['total_shortage_qty']} 件（"
                f"本次延误新增 {shp['delay_added_shortage_qty']} 件），首次断货 {shp['first_stockout_date']}。"
            )
            findings.append(
                FindingItem(
                    evidence_ids=[eid],
                    title=label,
                    severity="high",
                    detail=detail,
                    sku_code=shp["sku_code"],
                )
            )
        elif tl_class == "delayed_stock_sufficient":
            delayed_safe_count += 1
            detail = (
                f"虽较原计划延误 {shp['delay_days']} 天（预计 {eta} 到仓），但目的仓当前可售库存充足"
                f"（覆盖 {shp['site_cover_days']} 天），联合推演窗口内预计不发生断货，无需盲目加急。"
            )
            findings.append(
                FindingItem(
                    evidence_ids=[eid],
                    title=f"{label} · 延误但不缺货",
                    severity="low",
                    detail=detail,
                    sku_code=shp["sku_code"],
                )
            )
        elif shp["anomalies"]:
            findings.append(
                FindingItem(
                    evidence_ids=[eid],
                    title=f"{label} · 轨迹/履约提示",
                    severity="medium" if any(a["severity"] == "high" for a in shp["anomalies"]) else "low",
                    detail=f"{shp['fulfillment_stage_label']}；{anomaly_tags}。",
                    sku_code=shp["sku_code"],
                )
            )

        for gap_msg in shp["evidence_gaps"]:
            if gap_msg not in missing_items:
                missing_items.append(gap_msg)

    # Reconciliation & demand quality notes
    for issue in facts["reconciliation_issues"]:
        limitations.append(issue["note"])
    for tl in facts["timelines"]:
        if tl["cross_site_diff_note"]:
            limitations.append(tl["cross_site_diff_note"])
        if tl["demand"].get("missing_days"):
            limitations.append(f"{tl['sku_code']}@{tl['warehouse_code']}：{tl['demand']['note']}")
        if tl["demand"].get("stale"):
            limitations.append(f"{tl['sku_code']}@{tl['warehouse_code']} 销量数据已超过 7 天未更新，请更新后复核。")
        if tl["demand"].get("is_manual_assumption"):
            limitations.append(f"{tl['sku_code']}@{tl['warehouse_code']}：{tl['demand']['note']}")

    # Evidence checks
    shp_eids = [e.evidence_id for e in evidence if e.evidence_id]
    if facts["active_shipments"]:
        any_missing_eta = any(s["eta_pending"] for s in facts["active_shipments"])
        any_conflict = any(
            "carrier_warehouse_conflict" in s["anomaly_codes"] or "arrived_not_shelved" in s["anomaly_codes"]
            for s in facts["active_shipments"]
        )
        any_stale = any(
            "stale_tracking" in s["anomaly_codes"] or "no_tracking_nodes" in s["anomaly_codes"]
            for s in facts["active_shipments"]
        )
        evidence_checks.append(
            EvidenceCheck(
                need="在途货件 ETA 与轨迹状态",
                status="conflict" if any_conflict else ("missing" if any_missing_eta else ("stale" if any_stale else "supported")),
                evidence_ids=shp_eids[:4],
            )
        )
        any_no_sales = any(not tl["simulation"]["calculable"] for tl in facts["timelines"])
        any_stale_sales = any(tl["demand"].get("stale") or tl["demand"].get("missing_days") for tl in facts["timelines"])
        evidence_checks.append(
            EvidenceCheck(
                need="分站日需求与多票联合断货推演",
                status="missing" if any_no_sales else ("stale" if any_stale_sales else "supported"),
                evidence_ids=shp_eids[:4],
            )
        )
        evidence_checks.append(
            EvidenceCheck(
                need="库存余额在途与货件剩余量对账",
                status="missing" if any(t["initial_available"] is None for t in facts["timelines"]) else
                       "conflict" if facts["reconciliation_issues"] else "supported",
                evidence_ids=shp_eids[:4],
            )
        )
        if user.can_view_money:
            any_quote = any(q["comparable"] for q in remediation["freight_quotes"])
            evidence_checks.append(
                EvidenceCheck(
                    need="同币种应急运价与增量成本",
                    status="supported" if any_quote else "missing",
                    evidence_ids=shp_eids[:2],
                )
            )

    # Recommendations (deterministic feasibility + optional model priority rationale)
    recommendations: list[RecommendationItem] = []
    for comp in remediation["comparisons"]:
        choice_code = comp["default_recommended_option"]
        # Honor Qwen's validated recommendation only if it's in feasible options for the primary pair
        model_choice = model_notes.get("recommended_option_code")
        feasible_codes = {o["option_code"] for o in comp["options"] if o["feasible"]}
        if comp is remediation["comparisons"][0] and model_choice in feasible_codes:
            choice_code = model_choice
        chosen = next((o for o in comp["options"] if o["option_code"] == choice_code), comp["options"][0])
        prio: str = (
            "P0"
            if (comp["delay_added_shortage_qty"] or 0) > 0 or (comp["baseline_shortage_qty"] or 0) > 0
            else ("P1" if choice_code != "wait_as_is" else "P2")
        )
        action_prefix = f"{comp['sku_code']}@{comp['warehouse_code']}：{chosen['option_name']}"
        if chosen["remedy_qty"] > 0 and chosen["option_code"] in ("partial_expedite", "warehouse_transfer", "switch_channel"):
            action_prefix += f"（建议核对 {chosen['remedy_qty']} 件，最晚行动日 {chosen['latest_action_date'] or facts['as_of']}）"
        recommendations.append(
            RecommendationItem(
                evidence_ids=shp_eids[:2],
                action=action_prefix,
                priority=prio,  # type: ignore[arg-type]
                rationale=chosen["rationale"],
                requires_approval=chosen["option_code"] in ("partial_expedite", "warehouse_transfer", "switch_channel"),
            )
        )

    if unknown > 0 and not any("补齐" in r.action for r in recommendations):
        recommendations.append(
            RecommendationItem(
                evidence_ids=shp_eids[:2],
                action=("补齐目的仓库存余额后重新测算" if any(t["initial_available"] is None for t in facts["timelines"])
                        else "向承运商补齐缺失 ETA 并核实站点近期有效销量"),
                priority="P1",
                rationale="资料不足时无法准确测算断货窗口，不臆测到货日与缺件数",
                requires_approval=False,
            )
        )
    if not facts["active_shipments"] and (facts["holds"] or facts["pending_returns"]):
        recommendations.append(
            RecommendationItem(
                action="优先清点授权仓库的待复检与待收退货包裹，核实后走正规质检过账",
                priority="P1",
                rationale="当前授权范围内暂无在途 FBA 头程货件，存在待检及退货待办",
                requires_approval=False,
            )
        )

    # Claims grounded strictly in evidence_ids
    if shp_eids:
        claims.append(
            AnswerClaim(
                kind="fact",
                text=(
                    f"授权范围内共监测 {len(facts['active_shipments'])} 票活跃 FBA 在途货件："
                    f"延误新增断货 {delay_stockout_count} 票，原计划已缺口 {planned_gap_only_count} 票，"
                    f"延误但库存充足 {delayed_safe_count} 票，资料待补 {unknown} 票。"
                ),
                evidence_ids=shp_eids[:4],
            )
        )
        if recommendations:
            claims.append(
                AnswerClaim(
                    kind="recommendation",
                    text=f"优先动作：{recommendations[0].action}（{recommendations[0].rationale}）。",
                    evidence_ids=shp_eids[:2],
                )
            )

    # Build carrier inquiry drafts & post-arrival review
    inquiry_drafts = build_carrier_inquiry_drafts(facts)
    delivery_review = (
        tool_results["inspect_delivery_review"]["review"]
        if "inspect_delivery_review" in tool_results
        else build_delivery_variance_review(facts)
    )
    agent12_recon = (
        tool_results["inspect_transfer_and_replenishment_options"]["agent12_reconciliation"]
        if "inspect_transfer_and_replenishment_options" in tool_results
        else {"status": "not_run", "reason": "本轮未触发 Agent 12 对账工具", "items": []}
    )

    # Deep-link navigation hints filtered strictly by user permissions
    navigation_links: list[dict[str, Any]] = []
    if user.can_access_module("logistics"):
        navigation_links.append({
            "label": "前往轨迹与异常详情",
            "module": "logistics",
            "tab": "tracking",
            "ref_id": facts["active_shipments"][0]["id"] if facts["active_shipments"] else None,
        })
    if user.can_access_module("inventory"):
        navigation_links.append({
            "label": "前往库存仓储（Agent 06）",
            "module": "inventory",
            "tab": None,
            "ref_id": scope_ctx["sku_code"] or (facts["active_shipments"][0]["sku_code"] if facts["active_shipments"] else None),
        })
    if user.can_access_module("procurement") and user.can_view_cost and user.can_view_money:
        navigation_links.append({
            "label": "前往智能补货（Agent 12）",
            "module": "procurement",
            "tab": "replenishment",
            "ref_id": scope_ctx["sku_code"] or (facts["active_shipments"][0]["sku_code"] if facts["active_shipments"] else None),
        })

    # Structured evidence ledger inside logistics_analysis (rich detail without bloating response.evidence)
    evidence_ledger: list[dict[str, Any]] = []
    for e in evidence:
        evidence_ledger.append(e.model_dump(mode="json"))
    for tname, tres in tool_results.items():
        evidence_ledger.append({
            "evidence_id": f"TOOL:{tname}",
            "source_type": "investigation_tool",
            "source_id": tname,
            "metric": tname,
            "value": tres.get("summary", ""),
            "as_of": facts["as_of"],
        })

    # Build clear Chinese summary grounded in verified facts + validated Qwen interpretation
    summary_parts = [
        f"【演示数据 · 基准日 {facts['as_of']}】授权范围内共巡检 {len(facts['active_shipments'])} 票活跃 FBA 在途货件"
        f"（已排除 {len(facts['excluded_non_supply'])} 票销售履约/取消/未发运单据，另有 {len(facts['pending_returns'])} 张待处理退货单与 {len(facts['holds'])} 项待复检库存）。"
    ]
    if facts["active_shipments"]:
        summary_parts.append(
            f"多票联合时间线测算：延误新增断货 {delay_stockout_count} 票，原计划已缺口 {planned_gap_only_count} 票，"
            f"延误但库存充足 {delayed_safe_count} 票，资料不足待补 {unknown} 票。"
        )
        top = facts["active_shipments"][0]
        summary_parts.append(
            f"首要关注 {top['shipment_no']}（{top['sku_code']} → {top['warehouse_code']}，剩余在途 {top['remaining_qty']} 件，"
            f"计划 {top['planned_eta'] or '缺失'} → 预计 {top['estimated_eta'] or '待确认'}，{top['timeline_risk_label']}）。"
        )
    else:
        summary_parts.append("当前筛选与授权仓库范围内无活跃 FBA 在途货件。")

    if model_notes.get("recommendation_reason"):
        summary_parts.append(f"决策建议：{model_notes['recommendation_reason']}")
    if model_notes.get("risk_highlight"):
        summary_parts.append(f"风险提示：{model_notes['risk_highlight']}")
    if run_meta.get("snapshot_changed"):
        summary_parts.append("注意：推理期间底层货件或库存已变更，请刷新后重查。")

    # Confidence calculation
    confidence = 0.90
    if unknown > 0 or missing_items:
        confidence -= 0.18
    if facts["reconciliation_issues"]:
        confidence -= 0.10
    if run_meta.get("run_mode") == "partial" or run_meta.get("snapshot_changed"):
        confidence -= 0.10
    confidence = round(max(0.35, min(0.95, confidence)), 2)

    answer_status = (
        "partial"
        if (unknown > 0 or run_meta.get("run_mode") == "partial" or run_meta.get("snapshot_changed") or bool(restricted_tools))
        else "answered"
    )

    # Full structured logistics_analysis payload
    logistics_analysis = {
        "as_of": facts["as_of"],
        "as_of_is_demo_default": facts["as_of_is_demo_default"],
        "inventory_as_of": facts["inventory_as_of"],
        "horizon_days": scope_ctx["horizon_days"],
        "arrival_buffer_days": scope_ctx["arrival_buffer_days"],
        "sales_window_days": scope_ctx["sales_window_days"],
        "cost_visible": user.can_view_money,
        "filters": {
            "sku_code": scope_ctx["sku_code"],
            "warehouse_id": scope_ctx["warehouse_id"],
            "store_id": scope_ctx["store_id"],
            "carrier": scope_ctx["carrier"],
            "focus_shipment_no": scope_ctx["focus_shipment_no"],
        },
        "overview": {
            "active_shipment_count": len(facts["active_shipments"]),
            "active_remaining_qty": sum(s["remaining_qty"] for s in facts["active_shipments"]),
            "delay_induced_stockout_count": delay_stockout_count,
            "planned_gap_only_count": planned_gap_only_count,
            "delayed_safe_count": delayed_safe_count,
            "unknown_count": unknown,
            "excluded_non_supply_count": len(facts["excluded_non_supply"]),
            "holds_count": len(facts["holds"]),
            "pending_returns_count": len(facts["pending_returns"]),
            "reconciliation_issue_count": len(facts["reconciliation_issues"]),
        },
        "priority_queue": facts["active_shipments"],
        "excluded_non_supply": facts["excluded_non_supply"],
        "timelines": facts["timelines"],
        "remediation_comparisons": remediation["comparisons"],
        "freight_quotes": remediation["freight_quotes"],
        "carrier_inquiry_drafts": inquiry_drafts,
        "delivery_review": delivery_review,
        "agent12_reconciliation": agent12_recon,
        "restricted_tools": restricted_tools,
        "navigation_links": navigation_links,
        "evidence_ledger": evidence_ledger,
        "model_notes": model_notes,
        "run_meta": run_meta,
    }

    graph_trace = [
        GraphStepTrace(node=t["node"], status=t.get("status", "ok"), summary=t["summary"])
        for t in trace
    ]

    return AIScenarioResponse(
        logistics_analysis=logistics_analysis,
        answer_status=answer_status,  # type: ignore[arg-type]
        evidence_checks=evidence_checks,
        claims=claims,
        missing_items=missing_items,
        success=True,
        demo=True,
        scenario="logistics_eta_risk",
        agent_id="Agent 07",
        owner="inventory",
        summary="\n".join(summary_parts),
        findings=findings,
        recommendations=recommendations,
        evidence=evidence,
        data_as_of=facts["as_of"],
        confidence=confidence,
        requires_approval=False,
        draft_ref=None,
        limitations=limitations,
        graph_trace=graph_trace,
        model_used=run_meta["model_used"],
    )
