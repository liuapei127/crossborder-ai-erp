"""Render a joint answer locally. Never use an LLM for numbers or private excerpts."""
from __future__ import annotations

from app.core.security import UserContext
from app.ai.schemas import AnswerClaim, EvidenceCheck

from .evidence import clause_gaps, select_clauses
from .facts import stock_lead
from .metrics import MetricPlan
from .planning import InventoryPlan


def _amount(value, unit: str) -> str:
    if value is None:
        return "未知"
    return f"{value} {unit}" if isinstance(value, int) else f"{float(value):g} {unit}"


def joint_answer(plan: InventoryPlan | MetricPlan, outputs: dict, rag: dict, user: UserContext) -> dict:
    if isinstance(plan, MetricPlan):
        return metric_answer(plan, outputs.get(plan.tool), rag)
    inv = outputs.get("get_sku_inventory", {})
    eta = outputs.get("get_shipment_eta_risks", {})
    as_of = inv.get("as_of") or "未知"
    title = f"【演示数据】{plan.sku_code} · 分仓库存（销量统计截至 {as_of}）"
    facts = []
    evidence, missing, notes = [], [], []
    rows = sorted(inv.get("items", []), key=lambda row: row.get("stock_pool") == "A_LOCAL")
    if rows and all(r.get("stock_pool") == "A_LOCAL" for r in rows):
        title = f"【演示数据】{plan.sku_code} · 国内中转库存（查询基准日 {as_of}）"
    if rows and rows[0].get("sku_title"):
        title = title.replace("【演示数据】", f"【演示数据】{rows[0]['sku_title']} · ", 1)
    if len(rows) > 1 and all("sku_code" in row for row in rows):
        title = title.replace("分仓库存", stock_lead(rows))
    if not rows:
        missing.append("当前授权范围的库存记录" if inv else "实时库存（查询暂不可用）")
    for row in rows:
        wh = row["warehouse_code"]
        available, inbound = row.get("available"), row.get("inbound")
        daily = row.get("daily_sales_7d")
        cover = row.get("cover_days") if daily and daily > 0 else None
        cover_text = _amount(cover, "天")
        if not daily:
            cover_text += "（近 7 天日均销量为零或缺失，无法估算）"
        if available is None or inbound is None or (daily and cover is None):
            missing.append(f"{wh} 的完整库存指标")
        detail = (f"可用 {_amount(available, '件')}，近 7 天日均销量 {_amount(daily, '件')}，"
                  f"现货覆盖 {cover_text}，在途 {_amount(inbound, '件')}")
        if row.get("stock_pool") == "A_LOCAL":
            detail = (f"国内中转，可用 {_amount(available, '件')}，在途 {_amount(inbound, '件')}，"
                      "不分摊 FBA 销量，不计算销售覆盖天数")
        if inbound:
            detail += f"（预计到仓 {row.get('inbound_eta') or '未知'}）"
        eid = f"E{len(evidence) + 1}"
        facts.append(f"{wh} · {detail}。")
        evidence.append(dict(evidence_id=eid, source_type="domain_tool", source_id="get_sku_inventory",
                             scope=f"{plan.sku_code} · {wh}", as_of=as_of,
                             metric=f"{plan.sku_code}@{wh} 可用库存", value=available, unit="件",
                             time_range=as_of, calculation_note=detail))
        if not plan.check_eta or row.get("stock_pool") == "A_LOCAL":
            continue
        shipments = [s for s in eta.get("items", []) if s.get("warehouse_code") == wh]
        if not eta:
            missing.append(f"{wh} 到仓风险查询暂不可用，无法判断能否赶上")
            continue
        if not shipments or not inbound or not row.get("inbound_eta") or cover is None:
            missing.append(f"{wh} 货件、到仓时间或覆盖天数不足，无法判断能否赶上")
            continue
        for number, ship in enumerate(shipments, 1):
            gap = ship.get("stockout_gap_days")
            if gap is None or not ship.get("estimated_eta"):
                missing.append(f"{wh} 有未确认到仓时间的货件，无法判断能否赶上")
                continue
            eid = f"E{len(evidence) + 1}"
            timing = f"预计有 {gap:g} 天缺货空窗" if gap > 0 else "预计可在现货耗尽前或当日到仓"
            # As in logistics-overview, ETA vs. stockout is an inventory fact.
            # Keep identifiers and detailed tracking out of the buyer's answer.
            label = ship["shipment_no"] if user.can_access_module("logistics") else f"在途批次 {number}"
            facts.append(f"{wh} · {label}（物流基准日 {eta['as_of']}）预计 {ship['estimated_eta']} 到仓，{timing}。"
                         "到仓后仍需确认上架时间。")
            evidence.append(dict(evidence_id=eid, source_type="domain_tool", source_id="get_shipment_eta_risks",
                                 scope=f"{plan.sku_code} · {wh} · {label}", as_of=eta.get("as_of"),
                                 metric=f"{wh} {label} 缺货空窗", value=gap, unit="天",
                                 time_range=eta.get("as_of"), calculation_note=ship["estimated_eta"]))
    if plan.check_eta and rows and all(r.get("stock_pool") == "A_LOCAL" for r in rows):
        missing.append("对应的 FBA 目的仓货件，无法判断能否赶上")

    checks = []
    for need, source in (("inventory", "get_sku_inventory"), ("eta", "get_shipment_eta_risks")):
        if need == "eta" and not plan.check_eta:
            continue
        ids = [e["evidence_id"] for e in evidence if e["source_id"] == source]
        incomplete = (any("完整库存指标" in item for item in missing) if need == "inventory"
                      else any("无法判断" in item for item in missing))
        checks.append(EvidenceCheck(need=need, status="supported" if ids and not incomplete else "missing",
                                    evidence_ids=ids))
    if rows:
        notes.append("海外仓按对应站点的有效 FBA 需求估算。国内中转库存和在途不计入 FBA 现货。")
    notes.append("仅提供查询和复核建议，未创建采购单。")
    return _finish(plan, rag, title, facts, evidence, checks, missing, notes, as_of, "inventory")


def _ad_line(plan: MetricPlan, row: dict, period: str) -> tuple[str, str | None]:
    metric = plan.measure.upper()
    ids = row["campaign_ids"] or []
    campaigns = "、".join(ids)
    label = f"{len(ids)} 个活动汇总（{campaigns}）" if plan.aggregate else f"活动 {campaigns}"
    window = row["attribution_window"]
    spend, sales = row["spend"], row["attributed_sales"]
    value = row["acos_pct"] if plan.measure == "acos" else row["roas"]
    if not period or not ids or not window or not row["currency"] or spend is None or sales is None:
        return f"{label} · 统计范围、归因窗口或金额不全，{metric} 不可计算", None
    result = None
    if value is not None and float(spend) > 0 and float(sales) > 0:
        result = f"{value:g}" + ("%" if plan.measure == "acos" else " 倍")
    detail = (f"{label} · {period} · 归因窗口 {window} · {row['currency']}，"
              f"花费 {spend}，归因销售额 {sales}，{metric} {result or '不可计算（花费或销售额非正）'}")
    return detail, result


def _profit_line(row: dict) -> tuple[str, float | None]:
    recent, previous = row["recent_range"], row["prev_range"]
    current, old, delta = row["contribution_profit"], row["prev_contribution_profit"], row["profit_delta"]
    if (not row["comparable"] or not row["currency"] or not recent or not previous or
            not row["as_of"] or None in (current, old, delta)):
        issues = "、".join(row["issues"] or ["账期或金额不完整"])
        return f"{row['currency'] or '币种未知'} · 本期 {recent}，上期 {previous}，{issues}，暂不能确认利润变化", None
    change = f"{'下降' if delta < 0 else '上升'} {abs(delta):.2f}" if delta else "持平"
    return (f"贡献利润 · 本期（{recent}）{current:.2f} {row['currency']}，"
            f"上期（{previous}）{old:.2f} {row['currency']}，{change} {row['currency']}"), delta


def metric_answer(plan: MetricPlan, result: dict | None, rag: dict) -> dict:
    ads = plan.domain == "ads"
    market = {"store-amz-us": "美国站", "store-amz-uk": "英国站"}.get(plan.store_id, plan.store_id)
    label = plan.measure.upper() if ads else "贡献利润变动"
    scope = f"{market} · {plan.sku_code} · 近 {plan.days} 天"
    title = f"【演示数据】{scope} · {label}"
    facts = []
    rows = result["items"] if result else []
    missing, evidence = [], []
    dates = set()
    if not rows:
        missing.append(f"{label}查询暂不可用" if result is None else f"所选范围没有可核实的{label}记录")
    for row in rows:
        eid = f"E{len(evidence) + 1}"
        if ads:
            period = result["date_range"]
            detail, value = _ad_line(plan, row, period)
            row_date = result["as_of"]
        else:
            period = row["recent_range"]
            detail, value = _profit_line(row)
            row_date = row["as_of"]
        dates.add(row_date)
        if value is None:
            missing.append(f"[{eid}] {label}缺少可比依据")
        facts.append(f"{detail}。")
        evidence.append(dict(evidence_id=eid, source_type="domain_tool", source_id=plan.tool,
                             scope=scope, as_of=row_date,
                             metric=f"{plan.sku_code}@{plan.store_id} {label}", currency=row["currency"],
                             value=value if value is not None else "不可计算", time_range=period, calculation_note=detail))
    checks = [EvidenceCheck(need=f"{plan.measure}_value", status="missing" if missing else "supported",
                            evidence_ids=[e["evidence_id"] for e in evidence])]
    notes = []
    if ads:
        if result and result["sources"]:
            notes.append("含演示报表数据：" + "、".join(result["sources"]) + "。")
        notes.append("各币种、归因窗口分别计算。本入口只读，不能修改预算或提交草稿。")
    else:
        notes.append("按各币种的入账日期分别比较等长周期，差额不代表已查明原因。")
    as_of = next(iter(dates)) if len(dates) == 1 else "分币种见各行" if dates else "未知"
    return _finish(plan, rag, title, facts, evidence, checks, missing, notes, as_of or "未知", plan.domain)


def _finish(plan, rag, title, facts, evidence, checks, missing, notes, as_of, domain):
    lines, claims = [title], []
    for text, item in zip(facts, evidence, strict=True):
        eid = item["evidence_id"]
        claims.append(AnswerClaim(kind="fact", text=text, evidence_ids=[eid]))
        lines.append(f"- {text}[{eid}]")
    clauses, rules = select_clauses(plan, rag)
    checks.extend(rules)
    evidence.extend(clauses)
    if clauses:
        lines.append("\n**手册依据与核对步骤**")
        for item in clauses:
            claims.append(AnswerClaim(kind="reference", text=item["value"], evidence_ids=[item["evidence_id"]]))
            lines.append(f"- [{item['evidence_id']}] {item['value']}（{item['metric']}，{item['document_status']}）")
    missing.extend(clause_gaps(plan, rules))
    if rag.get("unavailable") or rag.get("supplement_unavailable"):
        notes.append("知识检索暂不可用或超时，仅展示本轮已核实的依据。")
    if rag.get("rag_backend") == "fallback" or rag.get("partial_fallback"):
        notes.append("向量检索降级，部分或全部依据来自本地检索。")
    if missing:
        lines.append("\n**待核实**　" + "；".join(missing) + "。")
    lines.append("\n" + " ".join(notes))
    status = "refused" if not evidence else "partial" if missing else "answered"
    return dict(summary="\n".join(lines), claims=claims, evidence=evidence, limitations=missing + notes,
                evidence_checks=checks, missing_items=missing,
                answer_status=status, model_used=f"local-{domain}-evidence", data_as_of=as_of,
                confidence={"answered": 0.9, "partial": 0.5, "refused": 0.0}[status])
