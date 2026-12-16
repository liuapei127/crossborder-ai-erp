"""Bounded tool routing. A model may prioritise verified gaps, never supply values."""
import json
import re
from datetime import date
from time import monotonic

from fastapi import HTTPException
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from app.ai.agents.catalog.product_enrichment.extract import Input
from app.ai.agents.catalog.product_enrichment.facts import (
    CHECKS, LINKS, authorize, compare, finish, snapshot,
)
from app.ai.schemas import AIScenarioResponse


def run(db, user, params, invoke):
    start = monotonic()
    authorize(user)
    if params.get("warehouse_id"):
        user.require_warehouse_access(params["warehouse_id"])
    if params.get("store_id") is not None:
        user.require_store_access(params["store_id"])
    try:
        options = Input.model_validate(params.get("extra", {}))
    except ValidationError:
        raise HTTPException(422, "商品附加参数只接受 sources 和 rules，请检查资料类型、名称和大小") from None
    code = (params.get("sku_code") or "").strip()
    store = params.get("store_id")
    base = dict(scenario="product_enrichment", agent_id="Agent 01", owner="catalog",
                data_as_of=date.today().isoformat())
    if not code:
        return AIScenarioResponse(**base, answer_status="clarify", confidence=0,
                                  summary="【演示数据】请选择内部 SKU 后再核对商品资料。")
    _, item = snapshot(db, user, code, store)
    db.rollback()
    preview, fields = compare(item, options.sources)
    notes = ["演示数据 · 仅检查凭证完整性，不判定合规或能否装箱。实测须由审核人核实。",
             "未标日期的资料时效未知。未映射的站点不代表已有 Listing。"]
    if item["cost_masked"]:
        notes.append("成本受限，未作为缺失项")
    if not item["packs_visible"]:
        notes.append("供应商订货约定受限，未用装箱数或默认值替代")
    if item["restricted"]:
        notes.append("非授权站点证据受限")
    if not item["listings"]:
        notes.append("所选范围暂无 Listing 映射")
    trace = []

    def step(node, text, at, status="ok"):
        trace.append(dict(node=node, status=status, summary=f"{text} · {round((monotonic()-at)*1000)} ms"))

    step("catalog_snapshot", "比对主档、授权站点和输入资料", start)
    pending = list(CHECKS)
    labels = {"weigh": "复核净毛重和整箱重量", "dimensions": "核对实测、包装与变体", "documents": "核对申报和站点凭证"}
    actions = []
    models = []
    degraded = options.rules
    if degraded:
        notes.append("手动选择规则核对，未调用模型")

    def group(key):
        if key.endswith("_cm") or key == "material":
            return "dimensions"
        if "weight" in key or key in {"carton_qty", "multiple", "moq"}:
            return "weigh"
        return "documents"

    def plan(state):
        nonlocal degraded
        if degraded:
            return {"tool": pending[0]}
        at = monotonic()
        label = "模型超时或不可用"
        gaps = {}
        for k, f in fields.items():
            if f["restricted"] or group(k) not in pending:
                continue
            reason = ("conflict" if f["conflict"] else
                      "missing" if f["missing"] and f["candidate"] is None else "verify")
            gaps[k] = dict(tool=group(k), ref=f["evidence"][0]["id"], reason=reason,
                           candidate_available=f["candidate"] is not None, issues=bool(f["issues"]))
        payload = dict(sku=code if re.fullmatch("SKU-[A-Z0-9-]{1,24}", code) else "SKU",
                       unit_cost=None, fields=gaps, remaining=pending, completed=[a["tool"] for a in actions],
                       conflicts=[k for k, f in fields.items() if f["conflict"]])
        try:
            raw, label = invoke(
                "你是商品资料审核员。根据缺口和已核对结果，从 remaining 选下一项只读工具。"
                "weigh 查净重毛重装箱，dimensions 查商品和包装，documents 查报关和站点。"
                "优先检查冲突，其次缺证、候选待核。选择对应字段，原样复制其 tool、ref、reason，"
                "另加 priority 字段（仅 P0、P1 或 P2）。四个字段只可输出一个 JSON 对象，"
                "不要包含 candidate_available、issues、字段名或其他内容。禁止选择已完成的工具。",
                str(payload), fast=True, timeout=max(1, min(12, 25 - (at-start))), fallback_text="{}")
            if not label.startswith(('qwen:', 'mock:')) or monotonic()-start > 26:
                step("plan", label + " · 模型不可用或超时", at, "fallback")
                degraded = True
                notes.append("规则降级：模型未配置、不可用或超时")
                return {"tool": pending[0]}
            result = json.loads(raw.strip().removeprefix("```json").removesuffix("```"))
            if set(result) != {"tool", "ref", "reason", "priority"}:
                raise ValueError
            key = result["ref"].removeprefix("M-")
            gap = gaps[key]
            tool = result["tool"]
            reason = gap["reason"]
            if (tool not in pending or gap["ref"] != result["ref"] or result["reason"] != reason
                    or result["priority"] not in ("P0", "P1", "P2")):
                raise ValueError
            if tool != group(key):
                raise ValueError
            models.append(label)
            step("plan", f"{label} · {tool} · {result['ref']}", at)
            return result
        except Exception:
            degraded = True
            step("plan", label + " · 未通过校验", at, "fallback")
            notes.append("规则降级：工具、证据或解释无效，剩余检查由代码完成")
            return {"tool": pending[0]}

    def inspect(state):
        tool = state["tool"]
        pending.remove(tool)
        at = monotonic()
        authorize(user)
        CHECKS[tool](fields)
        conflicts = [f["label"] for k, f in fields.items() if group(k) == tool and f["conflict"]]
        step(tool, ("模型选择 · " if "ref" in state else "规则 · ") + labels[tool]
             + (" · 冲突 " + "、".join(conflicts) if conflicts else " · 未发现已知冲突"), at)
        if "ref" in state:
            actions.append(state)
        return state

    graph = StateGraph(dict)
    graph.add_node("plan", plan)
    graph.add_node("inspect", inspect)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "inspect")
    graph.add_conditional_edges("inspect", lambda _: "plan" if pending and len(actions) < 2 and not degraded else END)
    graph.compile().invoke({}, {"recursion_limit": 6})
    for tool in pending.copy():
        inspect({"tool": tool})
    at = monotonic()
    _, fresh = snapshot(db, user, code, store)
    if fresh["fingerprint"] != item["fingerprint"] or date.today().isoformat() != base["data_as_of"]:
        raise HTTPException(409, "调查期间主档、站点或日期变化，请重新核查")
    step("recheck", "复核授权范围与主档指纹", at)
    needed, letter = finish(fields, item)
    evidence = []
    findings = []
    for key, f in fields.items():
        refs = []
        for entry in f["evidence"]:
            refs.append(entry["id"])
            evidence.append(dict(evidence_id=entry["id"], source_type="erp_table" if entry["kind"] == "master" else "domain_tool",
                                 source_id="skus" if entry["kind"] == "master" else entry["file"],
                                 heading=entry["position"], metric=key, value=entry["value"],
                                 unit=f["unit"] or None))
        if f["state"] not in {"已记录", "受限"}:
            findings.append(dict(title=f["label"] + " · " + f["state"], sku_code=code,
                                 detail="；".join(f["issues"]) or ("请复核来源" if f["adoptable"] else "请补充原始凭证"),
                                 severity="high" if f["conflict"] else "medium", evidence_ids=refs))
    recs = []
    for action in actions:
        key = action["ref"][2:]
        reason = {"conflict": "来源冲突，复测后再采纳", "missing": "主档缺项，先索取凭证", "verify": "复核原始凭证及适用范围"}
        field = fields[key]
        recs.append(dict(action=labels[action["tool"]], priority="P0" if field["conflict"] else action["priority"],
                         rationale=field["label"] + " · " + reason["conflict" if field["conflict"] else action["reason"]],
                         evidence_ids=[e["id"] for e in field["evidence"]], requires_approval=True))
    if not recs:
        recs.append(dict(action="逐项复核后更新本地主档", priority="P1", rationale="按补料清单核对实物与原始凭证",
                         requires_approval=True))
    conflicts = sum(f["conflict"] for f in fields.values())
    eligible = sum(f["adoptable"] for f in fields.values())
    report = dict(sku_id=item["id"], sku_code=code, store_id=store, fingerprint=item["fingerprint"],
                  preview=preview, fields=fields, letter=letter, links=LINKS)
    return AIScenarioResponse(**base, product_analysis=report,
                              summary=f"【演示数据】{code} · 可补 {eligible} 项，冲突 {conflicts} 项，待核及补料 {len(needed)} 项。"
                                      + (" 优先" + recs[0]["action"] + "。" if actions else ""),
                              findings=findings, recommendations=recs, evidence=evidence, missing_items=needed,
                              confidence=.45 if conflicts or degraded else .6 if needed else .8, requires_approval=True,
                              graph_trace=trace, limitations=notes,
                              model_used=models[0] if models and not degraded else "deterministic-fallback")
