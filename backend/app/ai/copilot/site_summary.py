"""Combine authorized order and ledger aggregates without joining their detail rows."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
import re

from sqlalchemy import select

from app.ai.registry import tool_registry
from app.ai.runtime.budget import get_active_budget
from app.ai.runtime.runner import verify_user_scope
from app.ai.schemas import AIScenarioResponse
from app.core.security import scheduled_user
from app.domains.finance_rma.profit import EXCLUDED, FORMULA, profit_of
from app.domains.procurement.service import decision_day
from app.models.entities import Store
from .metrics import requested_stores

_TIME = re.compile(r"昨天|昨日|前天|今天|今日|(?:最近|近|过去)(\d{1,3})天")
_GROUP = re.compile(r"(?:各个?|每个?|所有|全部|分|按)(?:站点|站|店铺|门店)|(?:美国|英国|美|英)站")
_SALES = re.compile(r"订单量|订单数|单量|销量|销售额|销售件数|成交额|(?:多少|几)[件单]")
# Only consume a plain period summary. A residual filter, comparison or product
# belongs to the normal planner and must never be silently dropped.
_WORDS = re.compile(
    r"请问|麻烦|帮我|查一下|看一下|看看|查查|查询|统计|汇总|列出|展示|分别|以及|多少|各自|"
    r"卖出|卖|销售|成交|出单|下单|贡献利润|利润|订单|件数|[查按在的了一共各是有和与及几单件呢吗下]"
)


def requested(q, params):
    if any(params.get(k) for k in ("warehouse_id", "sku_code", "query_mode")):
        return None
    text = re.sub(r"[\s，,、。？?！!：:]", "", q)
    periods = list(_TIME.finditer(text))
    if len(periods) != 1 or not _GROUP.search(text) or not _SALES.search(text):
        return None
    rest = _SALES.sub("", _GROUP.sub("", _TIME.sub("", text)))
    if _WORDS.sub("", rest):
        return None
    return periods[0].group(0), int(periods[0].group(1) or 1)


def answer(db, user, q, params, period):
    token, days = period
    if not 1 <= days <= 30:
        raise ValueError("请指定 1 至 30 天的统计周期。")
    if not user.explicit_identity:
        raise PermissionError("请先选择员工身份后再问数。")
    user.require_module_access("sales")
    with_profit = "利润" in q
    if with_profit:
        user.require_module_access("finance")
        if not user.can_view_cost:
            raise PermissionError("当前岗位无权查询利润。")
    selected = requested_stores(q, params.get("store_id"))
    if len(selected) > 1:
        raise ValueError("请核对所选店铺，或使用“各站点”查看全部授权站点。")
    sid = next(iter(selected), None)
    if sid:
        user.require_store_access(sid)
    stores = {s.id: s for s in db.scalars(select(Store))
              if user.can_access_store(s.id) and (not sid or sid == s.id)}
    if not stores:
        raise PermissionError("没有可查询的授权店铺。")
    end = decision_day() - timedelta(days={"今天": 0, "今日": 0, "前天": 2}.get(token, 1))
    start = end - timedelta(days=days - 1)
    span = str(end) if days == 1 else f"{start} 至 {end}"
    by_store = "店铺" in q or "门店" in q
    dimension = "店铺" if by_store else "站点"

    def group(store_id, currency):
        store = stores[store_id]
        return (store.store_code if by_store else store.marketplace, currency)

    order_tool = "get_store_order_totals"
    profit_tool = "get_profit_breakdown"
    active_budget = get_active_budget()
    if active_budget is not None:
        if active_budget.time_exhausted() or active_budget.reads_exhausted():
            stop_code = "time_budget" if active_budget.time_exhausted() else "read_budget"
            reason = (
                "已达到本轮时间预算，未启动站点汇总查询，请稍后重试。"
                if stop_code == "time_budget"
                else f"已达到本轮最多 {active_budget.max_reads} 项只读查询上限，未启动站点汇总查询。"
            )
            missing = ["有效订单", "贡献利润"] if with_profit else ["有效订单"]
            return AIScenarioResponse(
                scenario="global_copilot",
                agent_id="Agent 10",
                owner="core",
                route="erp_cross_domain",
                model_used="local-budget",
                answer_status="clarify",
                summary=f"【演示数据】{reason}",
                confidence=0.0,
                data_as_of=str(end),
                missing_items=missing,
                limitations=[reason],
                graph_trace=[dict(node="budget_guard", status="fallback", summary=f"{reason}（{stop_code}）")],
            )
        active_budget.consume_read()
    orders = tool_registry.invoke(order_tool, db=db, user=user, start=start, end=end, store_id=sid)
    sales = defaultdict(lambda: [0, 0, Decimal(0)])
    profits = defaultdict(Decimal)
    uncertain = set()
    profit_skipped_code: str | None = None
    profit_skipped_reason = ""
    trace = [dict(node="tool:" + order_tool, status="ok", summary=f"{span} 按有效订单去重并汇总件数、销售额")]
    for row in orders:
        values = sales[group(row["store_id"], row["currency"])]
        for i, key in enumerate(("orders", "units", "sales")):
            values[i] += row[key]
    if with_profit:
        active_budget = get_active_budget()
        if active_budget is not None and (active_budget.time_exhausted() or active_budget.reads_exhausted()):
            verify_user_scope(db, user, load_user=scheduled_user)
            profit_skipped_code = "time_budget" if active_budget.time_exhausted() else "read_budget"
            profit_skipped_reason = (
                "已达到本轮时间预算，未执行贡献利润查询，仅保留已完成订单汇总。"
                if profit_skipped_code == "time_budget"
                else f"已达到本轮最多 {active_budget.max_reads} 项只读查询上限，未执行贡献利润查询，仅保留已完成订单汇总。"
            )
            trace.append(
                dict(node="budget_guard", status="fallback", summary=f"{profit_skipped_reason}（{profit_skipped_code}）")
            )
        else:
            if active_budget is not None:
                active_budget.consume_read()
            ledger = tool_registry.invoke(profit_tool, db=db, user=user, days=days, as_of=end, store_id=sid)
            for row in ledger["items"]:
                if "本期无入账记录" in row["issues"]:
                    continue
                key = group(row["store_id"], row["currency"])
                profits[key] += profit_of({k: Decimal(v) for k, v in row["periods"]["current"].items()})
                if any(issue.startswith("本期") for issue in row["issues"]):
                    uncertain.add(key)
            trace.append(dict(node="tool:" + profit_tool, status="ok", summary=f"{span} 按同一期间汇总已入账贡献利润"))

    keys = set(sales) | set(profits) | {group(s.id, s.currency) for s in stores.values()}
    headers = [dimension, "币种", "订单数", "销售件数", "销售额"] + (["贡献利润"] if with_profit else [])
    lines = [f"【演示数据】{span} · 按{dimension}统计", "", "| " + " | ".join(headers) + " |",
             "| " + " | ".join(["---"] * len(headers)) + " |"]
    evidence, notes, missing_items = [], [], []
    for key in sorted(keys, reverse=True):
        name, currency = key
        label = name if by_store else {"US": "美国站", "UK": "英国站"}.get(name, name)
        cells = [label, currency]
        if key in sales:
            count, units, revenue = sales[key]
            cells += [str(count), str(units), f"{revenue:.2f}"]
            evidence.append(dict(source_type="domain_tool", source_id=order_tool, metric="有效订单",
                                 scope=label, currency=currency, time_range=span,
                                 value=f"{count} 单，{units} 件，销售额 {revenue:.2f} {currency}"))
        else:
            cells.extend(["—"] * 3)
            notes.append(f"{label} {currency} 未查到有效订单。")
        if with_profit:
            if profit_skipped_code is not None:
                cells.append("—")
            elif key in profits:
                cells.append(f"{profits[key]:.2f}" + ("（暂估）" if key in uncertain else ""))
                evidence.append(dict(source_type="domain_tool", source_id=profit_tool, metric="贡献利润",
                                     scope=label, currency=currency, time_range=span,
                                     value=cells[-1], calculation_note=FORMULA))
                if key in uncertain:
                    notes.append(f"{label} {currency} 本期流水覆盖不完整，利润为暂估值。")
            else:
                cells.append("—")
                notes.append(f"{label} {currency} 未查到本期财务流水，无法计算利润。")
        lines.append("| " + " | ".join(cells) + " |")
    if profit_skipped_code is not None:
        missing_items.append("贡献利润")
        notes.append(profit_skipped_reason)
    lines += ["", *notes, "按下单日统计有效订单，销售额按订购数量乘成交单价计算。"]
    if with_profit:
        lines.append(f"{FORMULA}。按入账日计算，未计入{'、'.join(EXCLUDED)}。")
    return AIScenarioResponse(scenario="global_copilot", agent_id="Agent 10", owner="core",
                              route="erp_cross_domain", model_used="local-verified-facts",
                              answer_status="partial" if (notes or missing_items) else "answered",
                              summary="\n".join(lines),
                              confidence=0.5 if profit_skipped_code is not None else (0.6 if notes else 0.95),
                              data_as_of=str(end), missing_items=missing_items, limitations=notes,
                              evidence=evidence, graph_trace=trace)
