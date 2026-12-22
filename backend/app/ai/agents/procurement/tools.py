from __future__ import annotations

"""
【采购供应链 AI 模块】采购供应链 + 供应商评估工具与 Agent 注册：
- 只读工具：get_supplier_scorecard / get_replenishment_calculation / 供给、销量与头程核查
- Agent 02：供应商评估（P1/P2 轻量）
- Agent 10 / 11 / 12 由 app/ai/graphs/ 中的三个 LangGraph StateGraph 实现并注册到 agent_registry。
"""

from datetime import date, timedelta
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.registry import BUILTIN_TOOL_CAPABILITIES, agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse
from app.core.security import UserContext
from app.domains.procurement import decision
from app.domains.procurement.projection import compare_supply
from app.domains.procurement.supplier_evaluation.contracts import parse_supplier_request, validate_supplier_scope
from app.domains.procurement.supplier_evaluation.fulfillment import evaluate_suppliers_from_records
from app.models.entities import Supplier


@tool_registry.register(
    name="get_supplier_scorecard",
    owner="procurement",
    domain="procurement",
    description="查询供应商主档交期、准时率、质检合格率及基于真实采购收货凭证的履约评分",
)
def get_supplier_scorecard(
    db: Session,
    user: UserContext,
    supplier_id: str | None = None,
    warehouse_id: str | None = None,
    period_days: int | None = None,
) -> dict:
    req = parse_supplier_request({
        k: v
        for k, v in {
            "supplier_id": supplier_id,
            "warehouse_id": warehouse_id,
            "period_days": period_days,
        }.items()
        if v is not None
    })
    scope_ctx = validate_supplier_scope(db, user, req)
    evaluated = evaluate_suppliers_from_records(db, user, scope_ctx, focus_supplier_id=supplier_id)
    stmt = select(Supplier).order_by(Supplier.code)
    if supplier_id:
        stmt = stmt.where(Supplier.id == supplier_id)
    rows = db.execute(stmt).scalars().all()
    cards_by_id = {c["supplier_id"]: c for c in evaluated["suppliers"]}
    items = []
    for s in rows:
        on_time = float(s.on_time_rate)
        qc = float(s.qc_pass_rate)
        lead_score = max(0.0, 100.0 - (s.lead_time_days - 10) * 2.5)
        composite = round(on_time * 45 + qc * 35 + (lead_score / 100.0) * 20, 1)
        card = cards_by_id.get(s.id)
        obs = card["observed"] if card else None
        master_watch = on_time < 0.90 or s.lead_time_days >= 18
        obs_watch = bool(card and card["risk_flag"] in ("watch", "high", "disabled"))
        items.append({
            "supplier_id": s.id,
            "code": s.code,
            "name": s.name,
            "status": s.status,
            "lead_time_days": s.lead_time_days,
            "on_time_rate": on_time,
            "qc_pass_rate": qc,
            "rule_score": composite,
            "risk_flag": "watch" if (master_watch or obs_watch) else "healthy",
            "master": card["master"] if card else {
                "lead_time_days": s.lead_time_days,
                "on_time_rate": on_time,
                "qc_pass_rate": qc,
                "currency": s.currency,
            },
            "observed": obs,
            "risk_reasons": card["risk_reasons"] if card else [],
        })
    return {"items": items, "warehouse_scope_note": evaluated["warehouse_scope_note"]}


@tool_registry.register(
    name="get_replenishment_calculation",
    owner="procurement",
    domain="procurement",
    mode="calc",
    description="运行确定性智能补货公式，计算日均销量、覆盖天数、有效在途与建议采购量",
    capability=BUILTIN_TOOL_CAPABILITIES["get_replenishment_calculation"],
)
def get_replenishment_calculation(
    db: Session,
    user: UserContext,
    sku_code: str,
    target_cover_days: int = 30,
    sales_window_days: int = 7,
    warehouse_id: str | None = None,
    transit_days: int = 15,
    store_id: str | None = None,
) -> dict:
    _, _, inputs, scope = decision.resolve_inputs(db, user, dict(
        sku_code=sku_code, target_cover_days=target_cover_days, sales_window_days=sales_window_days,
        warehouse_id=warehouse_id, transit_days=transit_days, store_id=store_id))
    return decision.prepare(db, user, inputs, scope)


def _authorize(user, plan):
    user.require_roles(["buyer", "admin", "approver"])
    if not user.can_view_cost or not user.can_view_money or not decision.accessible(user, plan["scope"]):
        raise PermissionError("无权核查此补货范围")


@tool_registry.register(name="list_supply_events", owner="procurement", domain="procurement",
                        description="逐批核对在途货件、采购未收数量、可售时间与抵扣原因")
def list_supply_events(db, user, *, plan):
    _authorize(user, plan)
    rows = []
    for event in plan["supply_events"]:
        eta = date.fromisoformat(event["eta"]) if event["eta"] else None
        if eta and event["domestic"] and plan["has_overseas_scope"]:
            eta += timedelta(days=plan["transit_days"])
        rows.append({**event, "available_on": eta.isoformat() if eta and event["included"] else None})
    summary = (f"货件在途抵扣 {plan['effective_inbound']} 件，已锁待发抵扣 {plan['locked_transfer_qty']} 件，采购单未收抵扣 {plan['open_po_qty']} 件。"
               f"需求 {plan['demand_during_cycle']} 件，含现货的有效供给 {plan['total_supply']} 件，"
               f"净缺口 {plan['net_shortage']} 件。")
    if not plan["demand_scope"]["resolved"]:
        summary = "供需待核，暂不推算缺件与损失。"
    elif plan["stockout_gap_days"]:
        summary += f"首批海外在途到达前连续覆盖缺口约 {plan['continuous_gap_days']} 天，按天向上取整为 {plan['stockout_gap_days']} 天。"
    return {"summary": summary, "events": rows}


@tool_registry.register(name="compare_sales_windows", owner="procurement", domain="procurement",
                        description="比较近 7、14、30 天实际样本、日均销量和待核量")
def compare_sales_windows(db, user, *, plan):
    _authorize(user, plan)
    samples = []
    for window, item in plan["sales_windows"].items():
        days = item["days"]
        label = f"样本 {days} 天，日均 {item['qty'] / days:.2f} 件" if days else "无样本"
        samples.append(f"近 {window} 天{label}")
    samples.append(f"当前窗口含待核 {plan['pending_review_qty']} 件")
    return {"summary": "，".join(samples) + "。"}


@tool_registry.register(name="simulate_replenishment", owner="procurement", domain="procurement",
                        description="固定原采购量、观察期和海外货件 ETA，试算头程变化后的逐日缺口")
def simulate_replenishment(db, user, *, plan, transit_days):
    _authorize(user, plan)
    if type(transit_days) is not int or not 0 <= transit_days <= 90:
        raise ValueError("头程天数须为 0 到 90 的整数")
    projection = compare_supply(plan, transit_override=transit_days)
    if not projection:
        return {"summary": "销量样本不足或未定位到单一海外仓，无法判断缺货时段。", "missing": True}
    combined = next(s for s in projection["scenarios"] if s["name"] == "现货、国内到货转运及采购")
    first = combined["first_gap"]
    message = f"第 {first} 天首次缺货，合计缺货 {combined['gap_days']} 天，预计少卖 {combined['lost_qty']} 件" if first else "预计全程不断货"
    transfer = f"国内现货第 {max(1, transit_days)} 天可售，" if combined["transfer_qty"] else ""
    buy = f"新增采购第 {projection['purchase_day']} 天可售，" if combined["purchase_qty"] else ""
    return {"summary": f"头程 {transit_days} 天，{transfer}{buy}按原建议量和转运假设推演 {projection['days']} 天，{message}。",
            "gaps": combined["gaps"], "lost_qty": combined["lost_qty"], "gap_days": combined["gap_days"]}


@agent_registry.register(
    scenario_key="supplier_evaluation",
    agent_id="Agent 02",
    name="供应商评估",
    owner="procurement",
    priority="P1/P2",
    tech_stack=["LangGraph", "LangChain Tools", "Decimal Costing", "Agent 12/09 Linkage", "Qwen"],
    description="基于真实采购收货凭证、同口径报价约束、集中度与质检趋势，规划采购择案与谈判草案",
)
def run_agent_02(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    from app.ai.graphs.supplier_evaluation_graph import run_supplier_evaluation_graph

    return run_supplier_evaluation_graph(db, user, params)
