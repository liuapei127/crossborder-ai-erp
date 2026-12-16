from __future__ import annotations

"""
【财务与售后 AI 模块】财务分析与售后逆向：
- 只读工具：get_profit_breakdown / get_return_insights
- Agent 08：利润分析与归因（P0 核心：后端确定性差异分解 + Qwen 归因摘要）
- Agent 09：售后与退货洞察（P1 演示：枚举分类聚类 + 质量风险提示）
"""

from collections import Counter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.domains.finance_rma.profit import compute_profit_breakdown
from app.domains.finance_rma import profit_evidence as evidence_tools
from app.domains.finance_rma.service import DEMO_DATE, visible
from app.models.entities import CustomerTicket, ProductReview, ReturnOrder, SKU


@tool_registry.register(
    name="get_profit_breakdown",
    owner="finance_rma",
    domain="finance_rma",
    mode="calc",
    description="按授权店铺和选定等长窗口计算各 SKU的收入、COGS、平台费、广告费、退款及贡献利润差异（按币种隔离）",
)
def get_profit_breakdown(db: Session, user: UserContext, sku_code: str | None = None, days: int = 7,
                         store_id=None, currency=None, as_of=None) -> dict:
    return compute_profit_breakdown(db, user=user, sku_code=sku_code, days=days,
                                    store_id=store_id, currency=currency, as_of=as_of)


for name, handler, description in [
    (evidence_tools.AD, evidence_tools.ad_evidence, "按凭证核对广告活动及归因窗口"),
    (evidence_tools.REFUND, evidence_tools.refund_evidence, "核对已入账退款和退货原因"),
    (evidence_tools.ORDER, evidence_tools.order_evidence, "核对订单行的量价成本差异"),
]:
    tool_registry.register(name=name, owner="finance_rma", domain="finance_rma",
                           mode="calc", description=description)(handler)


@tool_registry.register(
    name="get_return_insights",
    owner="finance_rma",
    domain="finance_rma",
    description="按权限范围统计退货原因、次品数量及客户反馈，关联同店铺可见的评价与工单",
)
def get_return_insights(db: Session, user: UserContext, sku_code: str | None = None) -> dict:
    skus = {k.id: k.sku_code for k in db.execute(select(SKU)).scalars().all()}
    rows = db.execute(select(ReturnOrder)).scalars().all()
    filtered = []
    for r in rows:
        if not user.can_access_store(r.store_id):
            continue
        code = skus.get(r.sku_id, r.sku_id)
        if sku_code and code != sku_code:
            continue
        filtered.append({
            "return_no": r.return_no,
            "sku_code": code,
            "qty": r.requested_qty,
            "qc_damaged_qty": r.qc_damaged_qty,
            "reason_category": r.reason_category,
            "comment": r.customer_comment,
        })
    counts = Counter(x["reason_category"] for x in filtered)
    reviews = [
        {"review_no": r.review_no, "sku_code": skus[r.sku_id], "store_id": r.store_id,
         "topic": r.topic, "rating": r.rating, "content": r.content}
        for r in db.scalars(visible(select(ProductReview), ProductReview, user))
        if not sku_code or skus[r.sku_id] == sku_code
    ]
    tickets = [
        {"ticket_no": t.ticket_no, "sku_code": t.sku_code, "store_id": t.store_id,
         "subject": t.subject, "status": t.status, "message": t.customer_message}
        for t in db.scalars(visible(select(CustomerTicket), CustomerTicket, user))
        if not sku_code or t.sku_code == sku_code
    ]
    return {
        "reviews": reviews,
        "tickets": tickets,
        "sample_count": len(filtered),
        "category_distribution": dict(counts),
        "allowed_enum": ["size_mismatch", "quality_defect", "packaging_damaged", "not_as_described", "buyer_remorse"],
        "samples": filtered,
    }


@agent_registry.register(
    scenario_key="profit_attribution",
    agent_id="Agent 08",
    name="利润分析与归因",
    owner="finance_rma",
    priority="P0",
    tech_stack=["LangChain", "LangGraph", "Qwen", "五项利润桥"],
    description="基于服务端差异分解解释贡献利润变化（明确贡献利润≠最终净利润，严禁跨币种混算）",
)
def run_agent_08(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    from app.ai.graphs.profit_attribution_graph import analyze_profit
    return analyze_profit(db, user, params)


@agent_registry.register(
    scenario_key="return_insights",
    agent_id="Agent 09",
    name="售后与退货洞察",
    owner="finance_rma",
    priority="P1",
    tech_stack=["LangChain", "Qwen", "Enum Classification"],
    description="基于结构化原因枚举统计退货聚类与质量风险提示",
)
def run_agent_09(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    sku_code = params.get("sku_code")
    rma = get_return_insights(db, user, sku_code=sku_code)
    dist = rma["category_distribution"]
    fallback = f"【演示数据】共分析 {rma['sample_count']} 条退货样本，原因分布：{dist}。"
    feedback = f"另核对 {len(rma['reviews'])} 条评价和 {len(rma['tickets'])} 张工单，未计入退货单数。"
    summary, model_used = invoke_qwen_text(
        "你是跨境售后质量分析专家。仅使用允许的退货枚举类别总结样本分布、代表性反馈与改进建议，若样本数较少需标注置信度限制。",
        f"退货统计数据：{rma}",
        fast=True,
        fallback_text=fallback,
    )
    evidence = [
        EvidenceItem(
            source_type="domain_tool",
            source_id="get_return_insights",
            metric=f"reason_{k}",
            value=v,
            unit="单",
            calculation_note=f"总样本量={rma['sample_count']}",
        )
        for k, v in dist.items()
    ]
    for review in rma["reviews"]:
        evidence.append(EvidenceItem(source_type="erp_table", source_id=review["review_no"],
                                     metric="rating", value=review["rating"], unit="星",
                                     calculation_note=f"{review['sku_code']} {review['topic']}"))
    for ticket in rma["tickets"]:
        evidence.append(EvidenceItem(source_type="erp_table", source_id=ticket["ticket_no"],
                                     metric="ticket_status", value=ticket["status"],
                                     calculation_note=ticket["subject"]))
    return AIScenarioResponse(
        scenario="return_insights",
        agent_id="Agent 09",
        owner="finance_rma",
        summary=summary + feedback,
        findings=[
            FindingItem(title="退货原因及买家反馈", detail=f"退货分布：{dist}。{feedback}", sku_code=sku_code)
        ],
        recommendations=[
            RecommendationItem(action="逐单核对评价、工单与质检记录", priority="P1",
                               rationale="同一买家的多次反馈可能对应同一笔退货"),
        ],
        evidence=evidence,
        data_as_of=DEMO_DATE.isoformat(),
        confidence=0.81 if rma["sample_count"] >= 4 else 0.6,
        limitations=["样本量偏小时需人工复核分类结果；退款金额严格由业务规则控制，不由 AI 决定"],
        graph_trace=[GraphStepTrace(node="aggregate_rma_enum", summary=f"统计 {rma['sample_count']} 条退货记录"), GraphStepTrace(node="qwen_cluster", summary=model_used)],
        model_used=model_used,
    )
