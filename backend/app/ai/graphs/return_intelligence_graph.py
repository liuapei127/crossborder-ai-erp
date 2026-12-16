"""Bounded model-selected evidence checks, with a distinct deterministic fallback."""
from time import monotonic
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.ai.agents.finance_rma.return_intelligence import feedback, model, trace
from app.ai.agents.finance_rma.return_intelligence.report import report
from app.ai.agents.finance_rma.return_intelligence.semantics import classify
from app.ai.registry import tool_registry
from app.ai.schemas import GraphStepTrace
from app.core.config import settings


class State(TypedDict):
    labels: dict
    eligible: dict
    results: dict
    attempts: list[str]
    pending: str
    warnings: list[str]
    trace: list[GraphStepTrace]
    auto: bool


def step(node, summary, status="ok"):
    return GraphStepTrace(node=node, summary=summary, status=status)


def failure(exc):
    return "超时" if "timeout" in type(exc).__name__.lower() else "服务异常或结构、工具、引用无效"


def investigate(db, user, params):
    scope = feedback.parse(params)
    bind = db.get_bind()
    user.require_module_access("rma")
    with Session(bind) as reader:
        base = tool_registry.invoke("get_return_insights", reader, user, **scope.model_dump())
    rows = base["rows"]
    current = [r for r in rows if r.day >= base["start"]]
    available = {}
    for name in trace.allowed(user):
        ids = [r.eid for r in current if r.order and (name == model.TRACE or r.source == "return")]
        if ids:
            available[name] = ids
    deadline = monotonic() + min(35, settings.llm_timeout_seconds)
    initial = State(labels={}, eligible=available, attempts=[], results={}, pending="", warnings=[],
                    auto=scope.mode == "auto" and settings.qwen_enabled and bool(rows),
                    trace=[step("get_return_insights", f"两期 {len(rows)} 条，已按权限取数并遮蔽原文")])
    if rows and not initial["auto"]:
        initial["warnings"].append((f"未配置可用模型（{settings.channel_status}）" if scope.mode == "auto" else "已选择规则模式") +
                                   "，语义归类与工具选择使用规则，需人工复核。")

    def classify_node(state):
        if not state["auto"]:
            return {"trace": state["trace"] + [step("rules", f"规则检查 {len(rows)} 条")]}
        try:
            labels = model.label({r.eid: r.text for r in rows}, deadline-monotonic())
            if monotonic() >= deadline:
                raise TimeoutError
            return {"labels": labels, "trace": state["trace"] + [step("qwen_label", f"校验通过 {len(labels)} 条")]}
        except Exception as exc:
            warning = f"Qwen 分类{failure(exc)}，已降级规则，语义和取证顺序待复核。"
            return {"auto": False, "warnings": [warning], "trace": state["trace"] +
                    [step("qwen_label", warning, "fallback"), step("rules", f"规则检查 {len(rows)} 条")]}

    def plan(state):
        options = {k: v for k, v in available.items() if k not in state["attempts"]}
        if not options:
            return {"pending": ""}
        if not state["auto"]:
            return {"pending": next(iter(options))}
        payload = dict(available=options,
            samples={r.eid: dict(topics=classify(r.text, state["labels"][r.eid])[0], source=r.source,
                                  qc_damage=r.damaged) for r in current},
            checked={k: ([c.status for c in v] if k == model.TRACE else len(v))
                     for k, v in state["results"].items()})
        try:
            choice = model.decide(payload, deadline-monotonic())
            if monotonic() >= deadline:
                raise TimeoutError
            if choice.tool == "finish":
                if not state["results"] or choice.evidence_id not in payload["samples"]:
                    raise ValueError
                pending = ""
            else:
                if choice.evidence_id not in options.get(choice.tool, []):
                    raise ValueError
                pending = choice.tool
            return {"pending": pending, "trace": state["trace"] +
                    [step("qwen_select", f"{choice.evidence_id} · {choice.tool}")]}
        except Exception as exc:
            warning = f"Qwen 取证决策{failure(exc)}，未完成自主调查，剩余查询按规则执行。"
            return {"auto": False, "pending": next(iter(options)), "warnings": state["warnings"] + [warning],
                    "trace": state["trace"] + [step("qwen_select", warning, "fallback")]}

    def check(state):
        name = state["pending"]
        if name not in available or name in state["attempts"]:
            raise ValueError("售后取证范围无效")
        out = {"attempts": state["attempts"] + [name]}
        try:
            with Session(bind) as reader:
                results = tool_registry.invoke(name, reader, user, scope=scope.model_dump())
            out["results"] = {**state["results"], name: results}
            out["trace"] = state["trace"] + [step(name, f"返回 {len(results)} 条 · " +
                                                   ("模型选择" if state["auto"] else "规则选择"))]
        except PermissionError:
            raise
        except Exception:
            warning = f"{name} 查询失败，证据待补。"
            out.update(warnings=state["warnings"] + [warning], trace=state["trace"] + [step(name, warning, "failed")])
        return out

    graph = StateGraph(State)
    graph.add_node("classify", classify_node)
    graph.add_node("plan", plan)
    graph.add_node("check", check)
    graph.add_edge(START, "classify")
    graph.add_edge("classify", "plan")
    graph.add_conditional_edges("plan", lambda s: "check" if s["pending"] else END)
    graph.add_edge("check", "plan")
    state = graph.compile().invoke(initial, {"recursion_limit": 9})
    with Session(bind) as reader:
        totals = {}
        fresh, start, end = feedback.collect(reader, user, scope, totals=totals)
        if totals != base["totals"] or (fresh, start, end) != (rows, base["start"], base["end"]):
            raise ValueError("反馈已变化，请重新分析")
    state["trace"].append(step("recheck", "两期反馈与关联订单复核一致"))
    used = settings.model_label(settings.llm_model) if state["labels"] else "deterministic-fallback"
    if not rows:
        used = "no-data"
    if state["labels"] and not state["auto"]:
        used += " + rules"
    return report(user, scope, base, state, used)
