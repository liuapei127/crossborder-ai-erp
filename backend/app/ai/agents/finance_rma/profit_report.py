"""Render only reconciled claims. Model-generated prose and numbers are never displayed."""
from decimal import Decimal
import re

from app.ai.schemas import AIScenarioResponse
from app.domains.finance_rma.profit import LABELS, describe, profit_of
from app.domains.finance_rma.profit_evidence import FACTORS, MODULES, AD, REFUND, ORDER
from app.core.config import settings

ACTIONS = {
    "review_campaign_conversion": ("核查广告活动转化与搜索词", "匹配活动的 ACOS 上升", "ads"),
    "reconcile_ad_spend": ("核对广告报表与入账凭证", "来源存在差异，先确认范围和期间", "ads"),
    "verify_listing_dimensions": ("核对实物尺寸与商品详情页", "尺寸不符退款增加，页面是否标错仍需核实", "rma"),
    "check_packaging": ("检查包装防护", "包装破损退款增加", "rma"),
    "review_refunds": ("复核已确认退款原单", "退款对贡献利润产生负向影响", "rma"),
    "review_order_costs": ("复核订单量价、单位成本与平台费", "订单行已匹配，核查对应项目的变化", "sales"),
}
TITLES = {AD: "广告活动核对", REFUND: "退款原因核对", ORDER: "订单量价核对"}


def render(report, scope, question, state, user):
    lines = ["【演示数据 · 贡献利润分析】"]
    evidence, groups, findings, recs, gaps = [], [], [], [], []
    trace = [dict(node="get_profit_breakdown", summary=f"核对 {len(report['items'])} 组原币流水，前后各 {scope['days']} 天")]
    reason = state["reason"]
    score = 0.95
    for i, row in enumerate(report["items"]):
        cur, sku = row["currency"], row["sku_code"]
        title = f"{row['store_name']} · {sku} · {cur}"
        old, now = [profit_of({k: Decimal(v) for k, v in row["periods"][p].items()})
                    for p in ("previous", "current")]
        delta = now - old
        valid = row["comparable"]
        ids = []
        for k, label in LABELS.items():
            eid = f"e{len(evidence)+1}"
            ids.append(eid)
            before, after = [row["periods"][p][k] for p in ("previous", "current")]
            evidence.append(dict(evidence_id=eid, source_type="domain_tool", source_id="get_profit_breakdown",
                                 metric=f"{sku} {label} · 已入账影响", value=row["effects"][k], currency=cur,
                                 time_range=row["recent_range"], calculation_note=f"{row['store_id']} · {before} → {after} {cur}"))
        group = dict(target_id=f"g{i+1}", store_id=row["store_id"], store_name=row["store_name"],
                     sku_code=sku, currency=cur, previous=str(old), current=str(now), delta=str(delta),
                     effects=row["effects"], periods=row["periods"], residual=row["residual"],
                     recent_range=row["recent_range"], prev_range=row["prev_range"], as_of=row["as_of"],
                     evidence_ids=ids, comparable=valid, issues=row["issues"])
        groups.append(group)
        lines.append(f"**{title}**　{row['prev_range']} 对比 {row['recent_range']}")
        if valid:
            trend = "上升" if delta > 0 else "下降" if delta < 0 else "持平"
            headline = f"贡献利润 {old} → {now} {cur}，{trend}" + (f" {abs(delta)} {cur}" if delta else "")
            if old <= 0 < now:
                headline += "，转为盈利"
            if old >= 0 > now:
                headline += "，转为亏损"
            if re.search(r"排除广告|不计广告|广告费不变|广告.*上期水平", question):
                adjusted = now - Decimal(row["effects"]["ad_spend"])
                group["simulation"] = dict(profit=str(adjusted), delta=str(adjusted-old))
                headline += (f"。静态试算：广告费按上期、其余本期不变，利润 {adjusted} {cur}，"
                             f"较上期 {adjusted-old:+.2f} {cur}，不预测预算调整后的销量")
        else:
            headline = f"已入账小计 {now} {cur}，数据不完整，无法确认贡献利润变化"
            gaps.extend(title + " · " + issue for issue in row["issues"])
            score = 0
        detail = describe(row)
        lines.append(headline + "。" + detail + "。")
        findings.append(dict(title=f"{sku} · {headline}", detail=detail, sku_code=sku, evidence_ids=ids,
                             severity="medium" if not valid else "high" if delta < 0 and (old <= 0 or abs(delta)*5 >= old)
                             else "medium" if delta < 0 else "info"))
        if valid:
            for factor, tool in FACTORS.items():
                if Decimal(row["effects"][factor]) and not user.can_access_module(MODULES[tool]):
                    gaps.append(f"{sku} · 当前岗位无{TITLES[tool]}明细权限，仅展示账面变动")
    if not groups:
        lines.append("所选范围暂无入账记录，无法比较贡献利润。")
        score = 0
    elif len(groups) > 1:
        lines.append("各店铺和币种分别列示，选择单行可继续核查来源。")
    details, candidates = [], {}
    refs = state["references"]
    for key, fact in state["results"].items():
        index, tool = key if isinstance(key, tuple) else (0, key)
        target = groups[index]
        prefix = target["sku_code"] + " · " if len(groups)>1 else ""
        eid = fact["id"]
        details.append(dict(tool=tool, target_id=target["target_id"], title=TITLES[tool], **fact))
        if fact["gaps"]:
            gaps.extend(prefix + gap for gap in fact["gaps"])
            score = min(score, 0.6)
        if fact.get("failed"):
            continue
        evidence.append(dict(evidence_id=eid, source_type="domain_tool", source_id=tool,
                             metric=prefix + TITLES[tool], value=fact["note"], time_range=target["recent_range"],
                             calculation_note="关联凭证 " + "、".join(fact["refs"][:5])))
        lines.append(f"**{prefix}{TITLES[tool]} [{eid}]**　{fact['note']}")
        if len(groups) == 1:
            for code in fact["actions"]:
                candidates[code] = eid
    for b in report["batches"]:
        score = min(score, 0.75)
        warning = f"{b['batch']} 结算单迟到 {b['delay_hours']}h，店铺快照暂估，覆盖期 {b['period']} 待核"
        gaps.append(warning)
        evidence.append(dict(evidence_id=f"b{len(evidence)+1}", source_type="erp_table", source_id=b["batch"],
                             metric="delay_hours", value=b["delay_hours"], unit="h", calculation_note=warning))
    selected = state["actions"] if reason == "complete" else list(candidates)
    for code in selected:
        if code not in candidates or code not in ACTIONS or (refs and candidates[code] not in refs):
            continue
        action, why, module = ACTIONS[code]
        recs.append(dict(action=action, priority="P0" if not recs else "P1", rationale=why,
                         evidence_ids=[candidates[code]]))
        groups[0].setdefault("links", []).append(dict(module=module, label=action, evidence_id=candidates[code]))
    if recs:
        lines.append("**建议顺序**　" + " → ".join(r["action"] for r in recs))
    if reason in ("budget", "model_error", "timeout", "tool_error", "changed"):
        gaps.append("数据有变化，已重算账面金额，请重新取证" if reason == "changed"
                    else "自主分析未完成，已降级，仅展示核验通过的内容")
    if reason == "scan" and details:
        lines.append("按同币种同期间降幅，最多核查三组首要变动。单行分析可进一步取证。")
    if reason == "rules":
        gaps.append("当前使用规则分析，未调用模型")
    gaps = list(dict.fromkeys(gaps))
    if gaps:
        lines.append("**待核与限制**　" + "；".join(gaps))
    trace.extend(state["trace"])
    trace.append(dict(node="verify_evidence", summary=f"核对 {len(evidence)} 条证据，{len(recs)} 项建议"))
    mode = "model" if reason == "complete" else "partial" if state["accepted"] else "rules"
    model = settings.model_label(settings.llm_model) if state["accepted"] else "deterministic-fallback"
    as_of = sorted({g["as_of"] for g in groups})
    return AIScenarioResponse(
        scenario="profit_attribution", agent_id="Agent 08", owner="finance_rma", summary="\n\n".join(lines),
        evidence=evidence, findings=findings, recommendations=recs, data_as_of=" / ".join(as_of) or "暂无数据",
        confidence=score, model_used=model, graph_trace=trace,
        limitations=[report["notice"], report["formula"], "未计入费用项：" + "、".join(report["excluded_items"]),
                     "评分反映数据质量，不代表统计概率", *gaps],
        profit_analysis=dict(scope=scope, groups=groups, details=details, quality=gaps,
                             run_mode=mode, stop_reason=reason, model_calls=state["calls"], rounds=state["rounds"],
                             citations=refs, actions=selected, policy="profit-v2"))
