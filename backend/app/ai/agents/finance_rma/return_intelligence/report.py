from collections import Counter
from datetime import date, timedelta

from pydantic import BaseModel

from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, RecommendationItem
from .model import TRACE, REFUNDS
from .volume import LIMIT
from .semantics import classify, THEMES
from .trace import allowed


class Metrics(BaseModel):
    returns: int | None
    requested: int | None
    damaged: int | None
    pending: int | None
    reviews: int | None
    negative: int | None
    tickets: int | None
    orders: int | None
    unlinked: int | None
    reasons: dict[str, int]


def independent(rows):
    return len({(r.store, r.order) for r in rows if r.order})


def metrics(rows, source, warehouse):
    ret = [r for r in rows if r.source == "return"]
    qc = [r.damaged for r in ret if r.damaged is not None]
    reviews = [r for r in rows if r.source == "review"]
    count = lambda src, n: n if rows and source in (src, "all") else None
    return Metrics(returns=count("return", len(ret)) if warehouse else None,
                   requested=sum(r.requested for r in ret) if ret else None,
                   damaged=sum(qc) if qc else None, pending=len(ret)-len(qc) if ret else None,
                   reviews=count("review", len(reviews)),
                   negative=sum(r.rating <= 2 for r in reviews) if reviews else None,
                   tickets=count("ticket", sum(r.source == "ticket" for r in rows)),
                   orders=independent(rows) if rows else None,
                   unlinked=sum(not r.order for r in rows) if rows else None,
                   reasons=dict(Counter(r.reason for r in ret)))


def report(user, scope, base, state, model):
    rows, start, end = base["rows"], base["start"], base["end"]
    now, before = [r for r in rows if r.day >= start], [r for r in rows if r.day < start]
    latest = max((r.day for r in rows), default=None)
    stale = bool(latest and (date.today()-latest).days > 7)
    warnings = list(state["warnings"])
    limits = ["按反馈发生日分期，质检与退款为查询时状态。无完整销量分母，不计算退货率。",
              "独立订单按店铺及原单去重，未关联反馈不折算买家。主题可重叠，买家自述不能证明缺陷或责任。",
              "原文仅保留受控问题词，省略号表示遮蔽，中文为主题释义。无覆盖完成标记，空期不推算增幅。"]
    if user.role != "admin" and "*" not in user.allowed_warehouse_ids:
        limits.append("退货和批次仅覆盖授权仓库，其他仓库受限。")
    if stale:
        warnings.append("最近反馈距今超过 7 天，数据过期，请更新后复核。")
    if any(r.source == "return" and r.damaged is None for r in now):
        limits.append("实收次品只汇总数量可核平且已检的退件，未收、全待检或数量冲突的单据列为质检未核。")
    if not now:
        warnings.append("本期无可用反馈，请检查范围或补齐数据。")
    if not before:
        limits.append("上期无记录，趋势待核。")
    if any(not r.order for r in now):
        limits.append("未关联记录缺少可核对的同店原单或 SKU 行，请补充订单与商品标签；评价没有订单外键。")
    available = allowed(user)
    for tool, title in [(TRACE, "发货与采购批次"), (REFUNDS, "退款明细")]:
        if tool not in available:
            limits.append(title + "权限受限，请由授权岗位核实。")
        elif tool not in state["results"] and now:
            limits.append(title + ("查询未执行。" if tool in state["eligible"] else "缺少可核验关联。"))
    totals = base.get("totals", {})
    if totals:
        warnings.append("两期超过 36 条。按来源与期间轮流抽取各组最新反馈，主题、批次和退款只核查样本，不能外推。")
    evidence, findings, recs = [], [], []
    for key, group, left in (("本期", now, start), ("上期", before, start-timedelta(days=scope.days))):
        window = f"{left} ~ {left+timedelta(days=scope.days-1)}"
        counts = metrics(group, scope.source, user.role == "admin" or bool(user.allowed_warehouse_ids))
        full = totals.get(group is now)
        value = counts.model_dump()
        if full:
            for name, src in [("reviews", "review"), ("tickets", "ticket"), ("returns", "return")]:
                if value[name] is not None:
                    value[name] = full[src]
            for name in ("requested", "damaged", "negative", "orders", "unlinked", "reasons"):
                value[name] = full[name]
            if full["return"]:
                value["pending"] = full["return"] - full["inspected"]
            value.update(total=full["total"], sampled=full["sampled"], unanalyzed=full["unanalyzed"],
                         omitted=full["omitted"])
            limits.append(f"{key}全量 {full['total']} 条，抽样 {full['sampled']} 条，未分析 {full['unanalyzed']} 条。"
                          + "、".join(f"{src} {n}" for src, n in full["omitted"].items()))
        elif group and (len(group) == LIMIT or totals):
            value.update(total=len(group), sampled=len(group), unanalyzed=0, omitted={})
        evidence.append(EvidenceItem(evidence_id="P1" if group is now else "P2", metric=key,
            source_id="get_return_insights", source_type="domain_tool", value=value, time_range=window))
    labels = {}
    source_names = {"return": "退货", "review": "评价", "ticket": "工单"}
    for r in rows:
        topics, low, conflict = classify(r.text, state["labels"].get(r.eid))
        labels[r.eid] = (topics, low)
        if conflict:
            warnings.append(f"{r.eid} 模型与否定或安全规则冲突，已保守修正，请复核。")
        value = r.model_dump(mode="json", exclude={"eid", "subject", "number"}, exclude_none=True)
        if not user.can_access_module("sales"):
            value.pop("order", None)
            if r.order:
                value["order"] = "已关联（原单号受限）"
        value.update(meaning="、".join(THEMES[t][0] for t in topics), review=low)
        evidence.append(EvidenceItem(evidence_id=r.eid, source_type="erp_table", source_id=r.number,
            metric="反馈", time_range="本期" if r.day >= start else "上期", value=value))
    for i, chain in enumerate(state["results"].get(TRACE, []), 1):
        evidence.append(EvidenceItem(evidence_id=f"L{i}", source_type="domain_tool", source_id=TRACE,
                                     metric="批次追溯", value=chain.model_dump(exclude_none=True)))
    for i, rf in enumerate(state["results"].get(REFUNDS, []), 1):
        evidence.append(EvidenceItem(evidence_id=f"R{i}", source_type="erp_table", source_id=rf["number"],
            metric="已退款", value=rf["amount"], currency=rf["currency"], calculation_note=rf["ref"]))
    if REFUNDS in state["results"] and not state["results"][REFUNDS]:
        limits.append("未找到与本期退货逐单匹配的已退款凭证。")
    for topic, (title, action, _) in THEMES.items():
        group = [r for r in now if topic in labels[r.eid][0]]
        prev = [r for r in before if topic in labels[r.eid][0]]
        if not group and not prev:
            continue
        ids = [r.eid for r in group+prev]
        n, p = independent(group), independent(prev)
        qualifiers = []
        if n < 3:
            qualifiers.append("不足 3 笔独立订单")
        if any(labels[r.eid][1] for r in group):
            qualifiers.append("分类待核")
        if stale:
            qualifiers.append("反馈过期")
        review_note = "、".join(qualifiers) + "，人工复核" if qualifiers else "多单集中，抽样核查"
        mix = "、".join(f"{source_names[k]} {v}" for k,v in Counter(r.source for r in group).items())
        shared = len({r.key for r in group if r.order and
                      len({s.source for s in group if s.key == r.key}) > 1})
        trend = (f"上期 {p} 单，变化 {n-p:+d} 单" if n and p else
                 f"上期 {p if before else '—'} 单，独立样本不足以比较")
        severity = "high" if topic == "safety" or (n >= 3 and topic not in {"other", "remorse", "delivery"}) else "medium"
        detail = (f"本期 {len(group)} 条（{mix}），确认 {n} 单，未关联 {sum(not r.order for r in group)} 条。"
                  f"同单同品跨来源 {shared} 组。{trend}。{review_note}。" if group else
                  f"仅上期有记录，{len(prev)} 条，确认 {p} 单。本期缺少匹配证据，不能断定问题已消失。")
        findings.append(FindingItem(title=title, severity=severity if group else "info", sku_code=scope.sku_code,
                                    detail=("抽样范围：" if totals else "") + detail, evidence_ids=ids))
        if group:
            recs.append(RecommendationItem(action=action, priority="P0" if severity == "high" else "P1",
                        rationale=f"{title} · 核对 " + "、".join(r.eid for r in group[:3]),
                        evidence_ids=[r.eid for r in group]))
    def priority(finding):
        related = [r for r in now if r.eid in finding.evidence_ids]
        return ({"high": 0, "medium": 1, "info": 2}[finding.severity], -independent(related), -len(related))
    findings.sort(key=priority)
    summary = (f"【演示数据】本期 {len(now)} 条反馈，确认 {independent(now)} 笔独立订单，"
               f"{sum(not r.order for r in now)} 条未关联。优先核查{findings[0].title}。"
               if now else "【演示数据】本期无可用反馈。")
    if True in totals:
        full = totals[True]
        summary = (f"【演示数据】本期 {full['total']} 条反馈，确认 {full['orders']} 笔独立订单，"
                   f"{full['unlinked']} 条未关联。评价 {full['review']} 条，低星 {full['negative'] or 0} 条。"
                   f"抽样 {full['sampled']} 条，未分析 {full['unanalyzed']} 条。")
    quality = min(0.9 if state["labels"] and not warnings else 0.55,
                  0.45 if stale or independent(now) < 3 else 0.9)
    result = AIScenarioResponse(scenario="return_insights", agent_id="Agent 09", owner="finance_rma",
        summary=summary, findings=findings, recommendations=recs, evidence=evidence,
        data_as_of=latest.isoformat() if latest else "无记录", confidence=quality if now else 0,
        limitations=warnings + limits, graph_trace=state["trace"], model_used=model,
        answer_status="partial" if warnings else "answered", missing_items=warnings)
    if len(result.model_dump_json().encode()) > 63000:
        # MySQL TEXT limits the archived response. Drop whole optional trace
        # records, never cut a chain in half or leave dangling topic references.
        extra = [item for item in result.evidence if item.metric in ("批次追溯", "已退款")]
        warning = f"审计容量受限，另有 {len(extra)} 条批次或退款明细需按来源缩小范围复核。"
        result.evidence = [item for item in result.evidence if item.metric not in ("批次追溯", "已退款")]
        result.answer_status = "partial"
        result.confidence = min(result.confidence, 0.45)
        if len(result.model_dump_json().encode()) > 62000:
            warning = "证据超出审计容量，仅保留两期全量指标。请按来源查看分类、批次与退款明细。"
            result.evidence = result.evidence[:2]
            result.findings = []
            result.recommendations = []
        result.limitations.append(warning)
        result.missing_items.append(warning)
    return result
