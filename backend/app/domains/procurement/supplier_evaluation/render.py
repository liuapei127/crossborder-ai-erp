"""Deterministic report builder, inquiry/negotiation drafts, and AIScenarioResponse renderer for Agent 02."""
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


def _build_inquiry_drafts(
    scope_ctx: dict[str, Any],
    fulfillment: dict[str, Any],
    quote_report: dict[str, Any] | None,
    inquiry_focus: str,
) -> list[dict[str, Any]]:
    """Build copyable, read-only inquiry & negotiation drafts from verified records."""
    drafts: list[dict[str, Any]] = []
    sku = scope_ctx.get("sku")
    req = scope_ctx["req"]
    cards_by_sup = {c["supplier_id"]: c for c in fulfillment["suppliers"]}

    if quote_report and quote_report.get("quotes"):
        req_qty = quote_report.get("required_qty")
        curr = quote_report["target_currency"]
        req_days = quote_report.get("required_days")
        for q in quote_report["quotes"][:4]:
            card = cards_by_sup.get(q["supplier_id"])
            obs = card["observed"] if card else {}
            points: list[str] = []
            if req_qty:
                points.append(
                    f"1. 需求数量：{req_qty} 件（按贵司起订量 {q['moq']} 件及包装倍数 {q['packing']['multiple']} 件测算"
                    + (f"，当前系统记录单批产能上限 {q['packing']['capacity']} 件" if q["packing"]["capacity"] else "")
                    + "）。"
                )
            points.append(
                f"2. 报价核对：请确认 {sku.sku_code} 最新 V{q['version']} 单价 {curr} {q['unit_cost']:.2f}（含税/出厂条款）有效期。"
            )
            if req_days is not None and not q["deadline_met"]:
                points.append(
                    f"3. 交期压缩：按当前工厂交期 {q['lead_time_days']} 天 + 头程 {q['transit_days']} 天 = {q['stage_days']} 天，"
                    f"超出目标 {req_days} 天 {q['delay_over_deadline_days']} 天，请反馈能否加急排产或分批交货。"
                )
            else:
                points.append(
                    f"3. 交期承诺：请确认工厂交货日 {q['supplier_delivery_date']} 能否写入正式采购单并按期履约。"
                )
            if obs.get("overdue_unreceived_count"):
                points.append(f"4. 历史履约提醒：当前系统尚有 {obs['overdue_unreceived_count']} 笔逾期未收单，请先确认在制进度与产能排期。")
            if obs.get("hold_qty") or obs.get("damaged_qty"):
                points.append(
                    f"5. 质检要求：历史收货累计待检 {obs.get('hold_qty', 0)} 件、次品 {obs.get('damaged_qty', 0)} 件，本批次请随货附出厂全检报告。"
                )
            if inquiry_focus:
                points.append(f"6. 补充重点：{inquiry_focus}")
            body = (
                f"【询价与谈判草案 · 仅内部确认后手工发送，系统未外发】\n"
                f"致：{q['name']}（{q['code']}）\n"
                f"主题：{sku.sku_code}（{sku.title}）采购询价与交期确认\n\n"
                + "\n".join(points)
            )
            drafts.append({
                "supplier_id": q["supplier_id"],
                "supplier_name": q["name"],
                "purpose": "询价与交期/产能谈判草案",
                "read_only": True,
                "content": body,
            })
    else:
        # Overview mode: generate negotiation drafts only for watch/high risk suppliers.
        for c in fulfillment["suppliers"]:
            if c["risk_flag"] not in ("watch", "high"):
                continue
            obs = c["observed"]
            notes = []
            if obs["overdue_unreceived_count"]:
                notes.append(f"- 当前有 {obs['overdue_unreceived_count']} 笔到期未收采购单，请反馈最新出货时间。")
            if obs["hold_qty"] or obs["damaged_qty"]:
                notes.append(f"- 历史收货待检 {obs['hold_qty']} 件、次品 {obs['damaged_qty']} 件，请说明整改与复检安排。")
            if obs["promise_change_count"]:
                notes.append(f"- 历史存在 {obs['promise_change_count']} 次交期变更，后续下单需明确违约/延期预警机制。")
            if not notes:
                notes.append(f"- 主档交期 {c['master']['lead_time_days']} 天、准时率 {c['master']['on_time_rate']:.0%}，请确认旺季备料周期。")
            drafts.append({
                "supplier_id": c["supplier_id"],
                "supplier_name": c["name"],
                "purpose": "履约改进与交期核实沟通草案",
                "read_only": True,
                "content": (
                    f"【供应商履约沟通草案 · 仅复制后手工发送，系统未外发】\n"
                    f"致：{c['name']}（{c['code']}）\n"
                    + "\n".join(notes)
                ),
            })
    return drafts


def _build_counter_examples(
    fulfillment: dict[str, Any],
    quote_report: dict[str, Any] | None,
    model_counter_note: str,
) -> list[dict[str, str]]:
    examples: list[dict[str, str]] = []
    if quote_report and quote_report.get("quotes"):
        quotes = quote_report["quotes"]
        cheapest = min(quotes, key=lambda q: (q["unit_cost"], q["stage_days"]))
        if not cheapest["deadline_met"]:
            examples.append({
                "title": f"最低报价反例：{cheapest['name']} 虽单价最低（{quote_report['target_currency']} {cheapest['unit_cost']:.2f}），但交期不达标",
                "detail": f"预计阶段周期 {cheapest['stage_days']} 天 > 目标 {quote_report['required_days']} 天（超 {cheapest['delay_over_deadline_days']} 天），直接下单将导致断货或错过窗口。",
            })
        elif cheapest["risk_flag"] in ("watch", "high"):
            examples.append({
                "title": f"最低报价风险提示：{cheapest['name']} 存在履约风险项",
                "detail": "；".join(cheapest["risk_reasons"]) or "准时率或待检/逾期指标需复核，不宜仅凭最低单价下单。",
            })
        elif cheapest.get("single_eval") and not cheapest["single_eval"]["feasible"]:
            examples.append({
                "title": f"最低报价约束拦截：{cheapest['name']} 无法整单交付",
                "detail": "；".join(cheapest["single_eval"]["blockers"]),
            })
    for c in fulfillment["suppliers"]:
        if c["opposing_vouchers"]:
            v = c["opposing_vouchers"][0]
            examples.append({
                "title": f"履约反例凭证：{c['name']} · {v['po_no']}",
                "detail": f"状态 {v['status']}，订购 {v['ordered_qty']} / 实收 {v['received_qty']}（良品 {v['passed_qty']}、次品 {v['damaged_qty']}、待检 {v['hold_qty']}），分类 {v['bucket']}。",
            })
    if model_counter_note:
        examples.append({"title": "模型复核反例提示", "detail": model_counter_note})
    return examples[:8]


def _render_summary(
    scope_ctx: dict[str, Any],
    fulfillment: dict[str, Any],
    quote_report: dict[str, Any] | None,
    run_meta: dict[str, Any],
    model_reason: str,
) -> str:
    cards = fulfillment["suppliers"]
    lines = [
        f"【演示数据】Agent 02 供应商评估与采购择案（口径截至 {fulfillment['as_of']} · 统计单位：{fulfillment['stat_unit']}）。",
        fulfillment["warehouse_scope_note"],
    ]

    if scope_ctx["entry_mode"] == "overview":
        active_cnt = sum(1 for c in cards if c["status"] == "active")
        watch_names = [c["name"] for c in cards if c["risk_flag"] in ("watch", "high")]
        lines.append(
            f"当前可见供应商共 {len(cards)} 家（启用 {active_cnt} 家），"
            + (f"重点关注风险供应商：{'、'.join(watch_names)}。" if watch_names else "暂未发现高危履约供应商。")
        )
        for c in cards:
            obs = c["observed"]
            ot = f"{obs['observed_on_time_full_rate']:.1%}" if obs["observed_on_time_full_rate"] is not None else "无到期样本"
            qc = f"{obs['observed_qc_pass_rate']:.1%}" if obs["observed_qc_pass_rate"] is not None else "无收货质检样本"
            lines.append(
                f"- {c['name']}（{c['code']}，{c['status']}）：主档交期 {c['master']['lead_time_days']} 天/准时 {c['master']['on_time_rate']:.0%}/质检 {c['master']['qc_pass_rate']:.0%}；"
                f"实测到期 {obs['due_po_count']} 单、按时足量率 {ot}、实收质检合格率 {qc}（待检 {obs['hold_qty']} 件不计良品，逾期未收 {obs['overdue_unreceived_count']} 单）。"
            )
    elif quote_report:
        lines.append(
            f"目标商品 {quote_report['sku_code']}（{quote_report['sku_title']}）· 有效最新报价 {len(quote_report['quotes'])} 家，淘汰/失效 {len(quote_report['eliminated_suppliers'])} 家。"
        )
        if quote_report["entry_mode"] == "comparison":
            lines.append(
                f"试算需求 {quote_report['required_qty']} 件 · 目标币种 {quote_report['target_currency']} · "
                + (f"目标周期 {quote_report['required_days']} 天（阶段：{quote_report['target_stage']}，头程 {quote_report['transit_days']} 天）" if quote_report["required_days"] is not None else "未限制截止天数")
                + f" · 运费口径：{quote_report['freight_source']}。"
            )
            for s in quote_report["schemes"]:
                if s["feasible"]:
                    alloc_txt = " + ".join(f"{a['supplier_name']} {a['qty']} 件" for a in s["allocations"])
                    lines.append(
                        f"- 【可行】{s['scheme_name']}：{alloc_txt}，货款 {s['currency']} {s['total_goods_amount']:.2f}"
                        + (f"，已知总成本 {s['currency']} {s['total_known_cost']:.2f}" if s["total_known_cost"] is not None else "（缺运费，总成本未含运费）")
                        + f"，最晚阶段周期 {s['max_stage_days']} 天"
                        + ("（仅试算，Agent 12 暂不支持单次多供应商拟单）" if s["execution_mode"] == "trial_only" and s["scheme_code"] == "split_order" else "")
                    )
                else:
                    lines.append(
                        f"- 【不可行】{s['scheme_name']}：{'；'.join(s['blocking_reasons'])}（可交付 {s['deliverable_qty']} 件，缺口 {s['shortage_qty']} 件）。"
                    )
        else:
            lines.append(f"当前参数尚不完整，仅展示报价与历史履约；缺失项：{'、'.join(scope_ctx['missing_items'])}。")

    lines.append(f"集中度与趋势：{fulfillment['concentration']['risk_note']} {fulfillment['trends']['overdue_note']}。")
    lines.append(f"售后批次追溯（Agent 09）：{fulfillment['quality_trace']['reason']}")
    if model_reason:
        lines.append(f"决策结论摘要：{model_reason}")
    if run_meta.get("fallback_reason"):
        lines.append(f"降级说明：{run_meta['fallback_reason']}")
    lines.append("本分析默认只读，不自动创建采购单、修改供应商评分或外发询价。")
    return "\n".join(lines)


def render_supplier_response(
    *,
    scope_ctx: dict[str, Any],
    fulfillment: dict[str, Any],
    quote_report: dict[str, Any] | None,
    run_meta: dict[str, Any],
    graph_trace: list[dict[str, str]],
    model_selected_evidence: list[str],
    model_recommended_scheme: str | None,
    model_reason: str,
    model_counter_note: str,
    model_inquiry_focus: str,
) -> AIScenarioResponse:
    evidence: list[EvidenceItem] = []
    evidence_checks: list[EvidenceCheck] = []
    findings: list[FindingItem] = []
    recommendations: list[RecommendationItem] = []

    idx = 0
    for c in fulfillment["suppliers"]:
        obs = c["observed"]
        idx += 1
        eid = f"EV-SUP-{idx}"
        evidence.append(EvidenceItem(
            evidence_id=eid,
            scope=f"warehouses={','.join(fulfillment['scoped_warehouses'])}",
            as_of=fulfillment["as_of"],
            source_type="domain_tool",
            source_id="get_supplier_scorecard",
            metric=f"{c['code']} 实测履约 vs 主档",
            value={
                "due_po_count": obs["due_po_count"],
                "on_time_full_rate": obs["observed_on_time_full_rate"],
                "qc_pass_rate": obs["observed_qc_pass_rate"],
                "hold_qty": obs["hold_qty"],
                "overdue_unreceived": obs["overdue_unreceived_count"],
                "master_on_time": c["master"]["on_time_rate"],
            },
            time_range=fulfillment["date_anchor"],
            calculation_note=(
                f"{c['name']} · 样本状态={obs['sample_sufficiency']} · 分子分母：按时足量={obs['numerators_denominators']['on_time_full_po']}，"
                f"质检良品={obs['numerators_denominators']['qc_pass_of_received']}（待检 {obs['hold_qty']} 件不计良品）"
            ),
        ))

        if c["risk_flag"] in ("high", "watch", "disabled"):
            findings.append(FindingItem(
                evidence_ids=[eid],
                title=f"{c['name']} 存在供应/履约风险（{c['risk_flag']}）",
                severity="high" if c["risk_flag"] in ("high", "disabled") else "medium",
                detail="；".join(c["risk_reasons"]) or "交付或质量样本需人工复核。",
                sku_code=scope_ctx["sku"].sku_code if scope_ctx["sku"] else None,
            ))

    if quote_report:
        for q in quote_report["quotes"]:
            idx += 1
            eid = f"EV-QT-{idx}"
            evidence.append(EvidenceItem(
                evidence_id=eid,
                as_of=fulfillment["as_of"],
                source_type="erp_table",
                source_id=q["quote_id"],
                metric=f"{q['code']} V{q['version']} 报价与约束",
                value=q["unit_cost"],
                unit=f"/{q['packing']['multiple']}件倍数",
                currency=q["target_currency"],
                calculation_note=(
                    f"MOQ={q['moq']}，包装倍数={q['packing']['multiple']}({q['packing']['source']})，"
                    f"单批产能={q['packing']['capacity'] or '未设'}，工厂交期={q['lead_time_days']}d，头程={q['transit_days']}d"
                ),
            ))
        for elim in quote_report["eliminated_suppliers"]:
            idx += 1
            eid = f"EV-ELIM-{idx}"
            evidence.append(EvidenceItem(
                evidence_id=eid,
                as_of=fulfillment["as_of"],
                source_type="erp_table",
                source_id=elim["supplier_id"],
                metric=f"{elim['supplier_name']} 淘汰/失效报价",
                value=f"V{elim['quote_version']}" if elim["quote_version"] else "无报价",
                calculation_note=elim["reason"],
            ))
            findings.append(FindingItem(
                evidence_ids=[eid],
                title=f"报价淘汰：{elim['supplier_name']}",
                severity="medium",
                detail=elim["reason"],
                sku_code=quote_report["sku_code"],
            ))
        for s in quote_report.get("schemes", []):
            idx += 1
            eid = f"EV-SCH-{idx}"
            evidence.append(EvidenceItem(
                evidence_id=eid,
                as_of=fulfillment["as_of"],
                source_type="formula",
                source_id=f"scheme:{s['scheme_code']}",
                metric=s["scheme_name"],
                value=s["total_goods_amount"] if s["feasible"] else f"不可行(可交 {s['deliverable_qty']} 件)",
                currency=s["currency"],
                calculation_note=s["rationale"],
            ))
            if not s["feasible"]:
                findings.append(FindingItem(
                    evidence_ids=[eid],
                    title=f"{s['scheme_name']} 不可行",
                    severity="high" if s["scheme_code"] == "split_order" else "medium",
                    detail="；".join(s["blocking_reasons"]),
                    sku_code=quote_report["sku_code"],
                ))
        if quote_report.get("multi_currency_blocked"):
            findings.append(FindingItem(
                title="多币种报价缺少有效汇率，未做单一价格排名",
                severity="medium",
                detail="存在不同币种有效报价且缺少当前生效汇率版本，已分币种列示，不做跨币种合并排序。",
                sku_code=quote_report["sku_code"],
            ))

    conc = fulfillment["concentration"]
    idx += 1
    conc_eid = f"EV-CONC-{idx}"
    evidence.append(EvidenceItem(
        evidence_id=conc_eid,
        as_of=fulfillment["as_of"],
        source_type="domain_tool",
        source_id="inspect_concentration_and_trends",
        metric="采购集中度 Top1 数量占比",
        value=conc["top1_qty_share_pct"],
        unit="%",
        calculation_note=conc["risk_note"],
    ))
    if conc["risk_level"] == "high":
        findings.append(FindingItem(
            evidence_ids=[conc_eid],
            title=f"供应商集中度过高（Top1 占比 {conc['top1_qty_share_pct']:.1f}%）",
            severity="medium",
            detail=conc["risk_note"],
            sku_code=scope_ctx["sku"].sku_code if scope_ctx["sku"] else None,
        ))

    qt = fulfillment["quality_trace"]
    idx += 1
    qt_eid = f"EV-QT9-{idx}"
    evidence.append(EvidenceItem(
        evidence_id=qt_eid,
        as_of=fulfillment["as_of"],
        source_type="domain_tool",
        source_id="inspect_quality_batch_trace",
        metric="Agent 09 售后批次追溯",
        value=qt["status"],
        calculation_note=qt["reason"],
    ))

    # Build evidence checks
    evidence_checks.append(EvidenceCheck(
        need="历史履约与质检凭证",
        status="provisional" if fulfillment["absolute_ranking_suppressed"] else "supported",
        evidence_ids=[e.evidence_id for e in evidence if e.evidence_id and e.evidence_id.startswith("EV-SUP-")][:4],
    ))
    if quote_report:
        has_missing_freight = quote_report.get("freight_kind") == "missing"
        evidence_checks.append(EvidenceCheck(
            need="同口径报价与总成本核算",
            status="missing" if not quote_report["quotes"] or has_missing_freight else "supported",
            evidence_ids=[e.evidence_id for e in evidence if e.evidence_id and e.evidence_id.startswith("EV-QT-")][:4],
        ))
    evidence_checks.append(EvidenceCheck(
        need="售后批次质量追溯（Agent 09）",
        status="supported" if qt["status"] == "verified_available" else "missing" if qt["status"] == "no_batch_allocation" else "provisional",
        evidence_ids=[qt_eid],
    ))

    # Recommendations
    if quote_report and quote_report.get("schemes"):
        feasible_schemes = [s for s in quote_report["schemes"] if s["feasible"]]
        if feasible_schemes:
            preferred = next(
                (s for s in feasible_schemes if s["scheme_code"] == model_recommended_scheme),
                feasible_schemes[0],
            )
            recommendations.append(RecommendationItem(
                action=(
                    f"优先复核「{preferred['scheme_name']}」"
                    + ("（可带入 Agent 12 只读复核）" if preferred["execution_mode"] == "agent12_handoff_ready" else "（仅试算，请按分配手工分单或回补货页确认）")
                ),
                priority="P1",
                rationale=preferred["rationale"],
                requires_approval=True,
            ))
        else:
            recommendations.append(RecommendationItem(
                action="当前约束下无整单可行方案，请按待谈条件与供应商协商交期/产能或调整试算预算",
                priority="P0",
                rationale="所有方案均存在硬约束阻塞（详见各方案不可行原因与可交付量）。",
                requires_approval=False,
            ))
    if conc["risk_level"] == "high" or any(c["risk_flag"] in ("high", "watch") for c in fulfillment["suppliers"]):
        recommendations.append(RecommendationItem(
            action="使用下方询价与谈判草案核实备选供应商报价、交付排期及出厂质检方案",
            priority="P1",
            rationale="降低单一供应商依赖与交付延误/待检风险（系统不自动发送外部消息）。",
            requires_approval=False,
        ))

    inquiry_drafts = _build_inquiry_drafts(scope_ctx, fulfillment, quote_report, model_inquiry_focus)
    counter_examples = _build_counter_examples(fulfillment, quote_report, model_counter_note)
    summary = _render_summary(scope_ctx, fulfillment, quote_report, run_meta, model_reason)

    missing_items = list(scope_ctx["missing_items"])
    if quote_report and quote_report.get("freight_kind") == "missing":
        missing_items.append("头程运费报价（未计入总成本，不得默认为免费）")
    if qt["status"] == "restricted":
        missing_items.append("售后与全链路批次追溯权限（仅展示采购收货质检凭证）")

    limitations = [
        "本分析严格只读，不自动创建采购单、调拨单、付款申请或修改供应商主档评分",
        "供应商交货日与国内仓到货日默认按直收推算，未计入国内物流与质检排队时长",
        "待检库存不计入良品；无真实出库批次分配时，客诉/退货不计入供应商缺陷率",
    ]
    if fulfillment["absolute_ranking_suppressed"]:
        limitations.insert(0, "部分或全部供应商历史样本不足（已到期承诺单 < 3 或质检 < 50 件），不作绝对排名")
    if run_meta.get("fallback_reason"):
        limitations.append(run_meta["fallback_reason"])
    if run_meta.get("unfinished_items"):
        limitations.append(f"未完成核查项：{'；'.join(run_meta['unfinished_items'])}")

    claims: list[AnswerClaim] = []
    if evidence:
        first_eid = evidence[0].evidence_id or "EV-SUP-1"
        claims.append(AnswerClaim(
            kind="fact",
            text=f"实测履约指标基于授权仓库（{', '.join(fulfillment['scoped_warehouses'])}）真实采购订单与质检收货单计算。",
            evidence_ids=[first_eid],
        ))
    if recommendations and evidence:
        claims.append(AnswerClaim(
            kind="recommendation",
            text=recommendations[0].action,
            evidence_ids=[evidence[-1].evidence_id or "EV-CONC-1"],
        ))

    if scope_ctx["entry_mode"] == "overview" and missing_items:
        answer_status = "clarify"
    elif scope_ctx["entry_mode"] == "sku_partial" or run_meta["run_mode"] == "partial" or (quote_report and quote_report.get("multi_currency_blocked")):
        answer_status = "partial"
    else:
        answer_status = "answered"

    confidence = 0.88
    if fulfillment["absolute_ranking_suppressed"]:
        confidence = min(confidence, 0.72)
    if missing_items or run_meta.get("fallback_reason"):
        confidence = min(confidence, 0.70)

    supplier_analysis = {
        "entry_mode": scope_ctx["entry_mode"],
        "as_of": fulfillment["as_of"],
        "stat_unit": fulfillment["stat_unit"],
        "date_anchor": fulfillment["date_anchor"],
        "scoped_warehouses": fulfillment["scoped_warehouses"],
        "warehouse_scope_note": fulfillment["warehouse_scope_note"],
        "absolute_ranking_suppressed": fulfillment["absolute_ranking_suppressed"],
        "suppliers": fulfillment["suppliers"],
        "concentration": fulfillment["concentration"],
        "trends": fulfillment["trends"],
        "quality_trace": fulfillment["quality_trace"],
        "quote_comparison": quote_report,
        "recommended_scheme_code": model_recommended_scheme,
        "counter_examples": counter_examples,
        "inquiry_drafts": inquiry_drafts,
        "run_meta": run_meta,
        "model_selected_evidence": model_selected_evidence,
    }

    return AIScenarioResponse(
        supplier_analysis=supplier_analysis,
        answer_status=answer_status,
        evidence_checks=evidence_checks,
        claims=claims,
        missing_items=list(dict.fromkeys(missing_items)),
        scenario="supplier_evaluation",
        agent_id="Agent 02",
        owner="procurement",
        summary=summary,
        findings=findings,
        recommendations=recommendations,
        evidence=evidence,
        data_as_of=fulfillment["as_of"],
        confidence=confidence,
        requires_approval=False,
        draft_ref=None,
        limitations=limitations,
        graph_trace=[GraphStepTrace(**step) for step in graph_trace],
        model_used=run_meta["model_used"],
    )
