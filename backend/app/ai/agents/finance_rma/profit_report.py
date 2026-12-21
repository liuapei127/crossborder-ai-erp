"""Render only reconciled claims. Model-generated prose and numbers are never displayed."""
from decimal import Decimal
import re

from app.ai.schemas import AIScenarioResponse
from app.ai.agents.finance_rma.profit_advice import ledger_plan, synthesis
from app.domains.finance_rma.profit import LABELS, describe, profit_of
from app.domains.finance_rma.profit_evidence import FACTORS, MODULES, AD, REFUND, ORDER
from app.core.config import settings

ACTIONS = {
    "verify_volume_growth": ("确认新增销量能否持续", "对照下一等长周期的订单件数、成交均价和可售库存，确认增长不依赖短期折扣。", "sales"),
    "monitor_unit_margin": ("复查单件收益", "按订单逐期比较成交均价、单位成本和平台费率，定位单件收益的变化。", "sales"),
    "test_conversion": ("小范围验证转化机会", "选一组同类商品作对照，每次只调整一项展示内容，同时跟踪销量、退款和单件贡献。", "sales"),
    "review_refund_lag": ("排查退款入账滞后", "将已确认的退款关联回原订单，检查跨期入账，避免把时间差当成长期收益。", "rma"),
    "track_refund_recurrence": ("跟踪同类退款是否复发", "按订单批次对照退款原因与件数，等退货窗口结束再复查。", "rma"),
    "verify_ad_savings": ("核实广告节省是否伴随销量流失", "比较相同归因窗口的花费和归因销售额，再决定是否延续当前投放。", "ads"),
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
        prefix = f"{target['store_name']} · {target['sku_code']} · {target['currency']} · " if len(groups)>1 else ""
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
        choices = fact.get("chosen_actions", fact["actions"])
        if len(groups) == 1 and reason == "complete":
            choices = [code for code in state["actions"] if eid in refs and code in fact["actions"]]
        for code in choices:
            if code in ACTIONS and code in fact["actions"]:
                candidates.setdefault(index, {})[code] = fact
    for b in report["batches"]:
        score = min(score, 0.75)
        warning = f"{b['batch']} 结算单迟到 {b['delay_hours']}h，店铺快照暂估，覆盖期 {b['period']} 待核"
        gaps.append(warning)
        evidence.append(dict(evidence_id=f"b{len(evidence)+1}", source_type="erp_table", source_id=b["batch"],
                             metric="delay_hours", value=b["delay_hours"], unit="h", calculation_note=warning))
    selected = []
    for i, group in enumerate(groups):
        if not group["comparable"] or reason == "changed":
            continue
        plan = ledger_plan(group)
        label = f"{group['store_name']} · {group['sku_code']} · {group['currency']} · {group['trend']}"
        sources = candidates.get(i, {})
        codes = state["actions"] if len(groups) == 1 and reason == "complete" else list(sources)
        followups = []
        for code in codes:
            if code not in sources:
                continue
            fact = sources[code]
            eid = fact["id"]
            action, why, module = ACTIONS[code]
            selected.append(code)
            group.setdefault("links", []).append(dict(module=module, label=action, evidence_id=eid))
            if Decimal(group["delta"]) >= 0:
                if eid not in plan["evidence_ids"]:
                    plan["evidence_ids"].append(eid)
                    if fact.get("splits"):
                        before, after = fact["groups"]["previous"], fact["groups"]["current"]
                        plan["rationale"] += f" 订单销量 {before['qty']} → {after['qty']} 件。"
                plan["rationale"] += " " + why
            else:
                followups.append(dict(action=f"{label} · {action}", priority="P0" if not followups else "P1",
                                      rationale=why, evidence_ids=[eid]))
        plan["action"] = f"{label} · {plan['action']}"
        if any(b["store_id"] == group["store_id"] and b["currency"] == group["currency"] for b in report["batches"]):
            plan["rationale"] += " 结算仍待核对，以上为暂估，待对账后复查。"
        recs.extend(followups)
        recs.append(plan)
    overview = synthesis(groups)
    if overview:
        lines.append("**综合建议**　" + overview)
    if recs:
        lines.append("**改善建议**\n" + "\n".join(f"- {r['action']}。{r['rationale']}" for r in recs))
    if reason in ("budget", "model_error", "timeout", "tool_error", "changed"):
        gaps.append("数据有变化，已重算账面金额，请重新取证" if reason == "changed"
                    else "自主分析未完成，已降级，仅展示核验通过的内容")
    if len(groups) > 1 and reason != "quick" and len(details) < sum(g["comparable"] for g in groups):
        gaps.append(f"本轮核查了 {len(details)} 组明细，最多三组。其他可比组仅依据账面五项变化，选定商品和店铺可进一步核查。")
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
                             citations=refs, actions=selected, synthesis=overview, policy="profit-v3"))
