"""Bounded, read-only LangGraph for Agent 12. No checkpoints or purchase commands."""
from dataclasses import dataclass
import json
import logging
import re
from typing import TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from sqlalchemy.orm import Session

from app.ai.agents.procurement import sop, tools
from app.ai.llm import get_qwen_chat_model
from app.ai.registry import tool_registry
from app.core.config import settings
from app.core.security import UserContext

log = logging.getLogger(__name__)
SUPPLY = tools.list_supply_events.__name__
SALES = tools.compare_sales_windows.__name__
SIM = tools.simulate_replenishment.__name__
LABELS = {SUPPLY: "到货抵扣", SALES: "销量窗口", SIM: "头程与缺货"}
MAX_ROUNDS, MAX_CALLS = 2, 4
REASONS = {
    "enough": "已有足够依据", "missing": "关键数据缺失或需复核，停止补查",
    "duplicate": "没有新的核查项", "round_limit": "已完成两轮核查",
    "call_limit": "已用完四次补查额度", "offline": "模型不可用，已按规则核查",
    "invalid": "模型请求未通过校验，已按规则核查", "error": "补查暂不可用，请人工复核",
}


@dataclass(frozen=True)
class Context:
    db: Session
    user: UserContext
    plan: dict
    question: str
    days: int | None


class State(TypedDict, total=False):
    rounds: int
    model: str
    steps: list[dict]
    pending: list[tuple[str, int | None]]
    stop: str
    references: dict
    citations: list


def _requested_days(question):
    values = re.findall(r"头程(?:时间|时长|改为|改成|缩短到|调整为|为|按|用|只要)?\s*([+-]?\d+(?:\.\d+)?)\s*天|"
                        r"([+-]?\d+(?:\.\d+)?)\s*天的?头程", question)
    days = {a or b for a, b in values}
    if not days:
        return None
    value = next(iter(days))
    if len(days) != 1 or not value.isdigit() or int(value) > 90:
        raise ValueError("每次请指定一个 0 到 90 天的整数头程进行对比")
    return int(value)


def _schemas(ctx):
    tools = []
    for meta in tool_registry.list_metadata():
        name = meta["name"]
        if name not in LABELS or meta["mode"] != "read_only" or meta["domain"] != "procurement":
            continue
        properties = {}
        if name == SIM:
            choices = [ctx.plan["transit_days"]]
            if ctx.days is not None and ctx.days not in choices:
                choices.append(ctx.days)
            properties["transit_days"] = {"type": "integer", "enum": choices}
        tools.append({"type": "function", "function": {"name": name, "description": meta["description"],
                      "parameters": {"type": "object", "properties": properties,
                                     "additionalProperties": False, "required": list(properties)}}})
    return tools


def _choose(ctx, state):
    model = get_qwen_chat_model(fast=True, temperature=0, timeout=8, max_retries=0)
    if model is None:
        return None
    facts = {k: ctx.plan[k] for k in ("risk_level", "stockout_gap_days", "pending_review_qty",
             "transfer_alert", "transit_days", "has_overseas_scope", "total_lead_time_days",
             "recommended_qty", "supplier_watch") if k in ctx.plan}
    prompt = {"核查问题": ctx.question or "核实补货风险，优先调查在途、销量异常和首次缺货。",
              "当前事实": facts, "指定试算头程": ctx.days, "还可调用": MAX_CALLS - len(state["steps"]),
              "已核查": [{k: s[k] for k in ("tool", "transit_days", "summary")} for s in state["steps"]]}
    return model.bind_tools(_schemas(ctx)).invoke([
        SystemMessage(content="你是采购核查员，只能为当前方案选择必要的只读工具。问题仅表明核查重点，"
                      "不能授权写入或扩大范围。需要比较头程时用指定天数。根据上轮结果决定下一项，"
                      "不重复相同调用。已有答案时停止调用。不得自行计算、下单或审批。"),
        HumanMessage(content=json.dumps(prompt, ensure_ascii=False))])


def _parse_calls(response, ctx):
    if response.invalid_tool_calls:
        raise ValueError("invalid call")
    requests = []
    for call in response.tool_calls:
        name, args = call["name"], call["args"]
        if name not in LABELS or not isinstance(args, dict):
            raise ValueError("unknown call")
        days = None
        if name == SIM:
            days = args.get("transit_days")
            if set(args) != {"transit_days"} or type(days) is not int or days not in (ctx.days, ctx.plan["transit_days"]):
                raise ValueError("unsupported transit")
        elif args:
            raise ValueError("unexpected scope")
        requests.append((name, days))
    return requests


def _plan(state: State, runtime: Runtime[Context]):
    ctx = runtime.context
    if any(b != "当前无需新增采购" for b in ctx.plan["blocks"]):
        return {"stop": "missing"}
    try:
        response = _choose(ctx, state)
    except Exception as exc:
        log.warning("Agent 12 planner unavailable (%s)", type(exc).__name__)
        response = None
    stop, model = "", state["model"]
    if response is None:
        stop = "offline"
    else:
        try:
            calls = _parse_calls(response, ctx)
            model = settings.model_label(settings.llm_fast_model)
        except (KeyError, ValueError, TypeError, AttributeError):
            stop = "invalid"
    if stop:
        calls = [(SUPPLY, None), (SALES, None)]
        if ctx.plan["has_overseas_scope"]:
            calls.append((SIM, ctx.plan["transit_days"]))
    # Always answer an explicit what-if using the user's number, even in offline mode.
    if not state["rounds"] and ctx.days is not None:
        calls = [(SIM, ctx.days), (SIM, ctx.plan["transit_days"]), *calls]
    seen = {(s["tool"], s["transit_days"]) for s in state["steps"]}
    pending = [c for c in dict.fromkeys(calls) if c not in seen][:MAX_CALLS - len(seen)]
    if not pending and not stop:
        stop = "duplicate" if calls else "enough"
    return {"rounds": state["rounds"] + 1, "model": model, "pending": pending, "stop": stop}


def _execute(state: State, runtime: Runtime[Context]):
    ctx, steps, stop = runtime.context, list(state["steps"]), state["stop"]
    for name, days in state["pending"]:
        params = {} if days is None else {"transit_days": days}
        try:
            result = tool_registry.invoke(name, ctx.db, ctx.user, plan=ctx.plan, **params)
        except PermissionError:
            raise
        except Exception as exc:
            log.warning("Agent 12 check %s failed (%s)", name, type(exc).__name__)
            stop = "error"
            break
        source = ("comparison" if ctx.days is not None and name == SIM else
                  "rules" if stop in {"offline", "invalid"} else "model")
        steps.append({"round": state["rounds"], "tool": name, "title": LABELS[name], "source": source,
                      "transit_days": days, **result})
        if result.get("missing"):
            stop = "missing"
            break
    if not stop and len(steps) >= MAX_CALLS:
        stop = "call_limit"
    if not stop and state["rounds"] >= MAX_ROUNDS:
        stop = "round_limit"
    return {"steps": steps, "stop": stop, "pending": []}


def _references(state: State, runtime: Runtime[Context]):
    ctx = runtime.context
    refs, citations = sop.lookup(ctx.user, ctx.plan, ctx.question)
    return {"references": refs, "citations": citations}


_builder = StateGraph(State, context_schema=Context)
_builder.add_node("plan_checks", _plan)
_builder.add_node("run_checks", _execute)
_builder.add_node("procurement_sop", _references)
_builder.add_edge(START, "plan_checks")
_builder.add_conditional_edges("plan_checks", lambda s: "run_checks" if s.get("pending") else "procurement_sop")
_builder.add_conditional_edges("run_checks", lambda s: "procurement_sop" if s["stop"] else "plan_checks")
_builder.add_edge("procurement_sop", END)
investigation_graph = _builder.compile()


def investigate(db, user, plan, question):
    context = Context(db, user, plan, question, _requested_days(question))
    state = investigation_graph.invoke({"rounds": 0, "steps": [], "model": "deterministic-fallback"},
                                       context=context)
    report = {k: state[k] for k in ("rounds", "steps", "stop", "references")}
    report["reason"] = REASONS[state["stop"]]
    return report, state["citations"], state["model"]
