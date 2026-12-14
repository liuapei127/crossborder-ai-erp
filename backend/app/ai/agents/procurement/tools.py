from __future__ import annotations

"""
【采购供应链 AI 模块】采购供应链 + 供应商评估工具与 Agent 注册：
- 只读工具：get_supplier_scorecard / get_replenishment_calculation
- Agent 02：供应商评估（P1/P2 轻量）
- Agent 10 / 11 / 12 由 app/ai/graphs/ 中的三个 LangGraph StateGraph 实现并注册到 agent_registry。
"""

from datetime import date
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.domains.procurement.service import compute_replenishment_plan
from app.models.entities import Supplier


@tool_registry.register(
    name="get_supplier_scorecard",
    owner="procurement",
    domain="procurement",
    description="查询供应商交期、准时率、质检合格率及规则评分",
)
def get_supplier_scorecard(db: Session, user: UserContext, supplier_id: str | None = None) -> dict:
    stmt = select(Supplier)
    if supplier_id:
        stmt = stmt.where(Supplier.id == supplier_id)
    rows = db.execute(stmt).scalars().all()
    items = []
    for s in rows:
        on_time = float(s.on_time_rate)
        qc = float(s.qc_pass_rate)
        lead_score = max(0.0, 100.0 - (s.lead_time_days - 10) * 2.5)
        composite = round(on_time * 45 + qc * 35 + (lead_score / 100.0) * 20, 1)
        items.append({
            "supplier_id": s.id,
            "code": s.code,
            "name": s.name,
            "lead_time_days": s.lead_time_days,
            "on_time_rate": on_time,
            "qc_pass_rate": qc,
            "rule_score": composite,
            "risk_flag": "watch" if on_time < 0.90 or s.lead_time_days >= 18 else "healthy",
        })
    return {"items": items}


@tool_registry.register(
    name="get_replenishment_calculation",
    owner="procurement",
    domain="procurement",
    mode="calc",
    description="运行确定性智能补货公式，计算日均销量、覆盖天数、有效在途与建议采购量",
)
def get_replenishment_calculation(
    db: Session,
    user: UserContext,
    sku_code: str = "SKU-A100",
    target_cover_days: int = 30,
    sales_window_days: int = 7,
    warehouse_id: str | None = None,
    transit_days: int = 0,
) -> dict:
    return compute_replenishment_plan(db, sku_code=sku_code, target_cover_days=target_cover_days,
                                      sales_window_days=sales_window_days, warehouse_id=warehouse_id, user=user,
                                      transit_days=transit_days)


@agent_registry.register(
    scenario_key="supplier_evaluation",
    agent_id="Agent 02",
    name="供应商评估",
    owner="procurement",
    priority="P1/P2",
    tech_stack=["Rule Scoring", "LangChain", "Qwen"],
    description="结合交期、准时率、质检合格率做规则评分与风险摘要（样本不足时标注待核实）",
)
def run_agent_02(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    data = get_supplier_scorecard(db, user, supplier_id=params.get("supplier_id"))
    watch = [x for x in data["items"] if x["risk_flag"] == "watch"]
    fallback = (
        f"【演示数据】已基于规则权重（准时率45% + 质检35% + 交期20%）评估 {len(data['items'])} 家供应商："
        f"广州轻旅与深圳优品综合表现良好；义乌智造厨卫厂交期偏长（20天）且准时率 85%，建议列为关注并核实近期交付样本。"
    )
    summary, model_used = invoke_qwen_text(
        "你是跨境供应链采购经理。请基于规则评分表输出简洁供应商表现摘要与待核实风险点，样本不足时不做绝对排名。",
        f"供应商评分：{data}",
        fast=True,
        fallback_text=fallback,
    )
    findings = [
        FindingItem(
            title=f"{w['name']} 交付周期偏长（{w['lead_time_days']}天 / 准时率 {int(w['on_time_rate']*100)}%）",
            severity="medium",
            detail=f"综合规则分 {w['rule_score']}，建议设置更早的补货提前期或备选供应商。",
        )
        for w in watch
    ]
    evidence = [
        EvidenceItem(
            source_type="domain_tool",
            source_id="get_supplier_scorecard",
            metric=f"{x['code']}_score",
            value=x["rule_score"],
            calculation_note=f"lead_time={x['lead_time_days']}d, on_time={x['on_time_rate']}, qc={x['qc_pass_rate']}",
        )
        for x in data["items"]
    ]
    return AIScenarioResponse(
        scenario="supplier_evaluation",
        agent_id="Agent 02",
        owner="procurement",
        summary=summary,
        findings=findings,
        recommendations=[RecommendationItem(action="为长交期 SKU 引入第二备选供应商询价", priority="P2", rationale="降低单源延误风险")],
        evidence=evidence,
        data_as_of=date.today().isoformat(),
        confidence=0.78,
        limitations=["演示阶段历史交付批次样本有限，不构成正式年度供应商评级"],
        graph_trace=[GraphStepTrace(node="score_suppliers", summary="按确定性权重计算供应商评分"), GraphStepTrace(node="qwen_summary", summary=model_used)],
        model_used=model_used,
    )
