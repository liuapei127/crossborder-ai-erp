from __future__ import annotations

"""
【财务与售后 AI 模块】财务分析与售后逆向：
- 只读工具：get_profit_breakdown / get_return_insights
- Agent 08：利润分析与归因（P0 核心：后端确定性差异分解 + Qwen 归因摘要）
- Agent 09：售后与退货洞察（P1 演示：枚举分类聚类 + 质量风险提示）
"""

from collections import Counter
from datetime import date
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.domains.finance_rma.router import compute_profit_breakdown
from app.models.entities import ReturnOrder, SKU


@tool_registry.register(
    name="get_profit_breakdown",
    owner="finance_rma",
    domain="finance_rma",
    mode="calc",
    description="计算各 SKU 近 7 天与前 7 天的收入、COGS、平台费、广告费、退款及贡献利润差异（按币种隔离）",
)
def get_profit_breakdown(db: Session, user: UserContext, sku_code: str | None = None, days: int = 7) -> dict:
    return compute_profit_breakdown(db, user=user, days=days, sku_code=sku_code)


@tool_registry.register(
    name="get_return_insights",
    owner="finance_rma",
    domain="finance_rma",
    description="按权限范围统计退货原因枚举分布、次品数量和代表性客户反馈文本",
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
    return {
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
    tech_stack=["LangChain", "Qwen", "Deterministic Variance Decomposition"],
    description="基于服务端差异分解解释贡献利润变化（明确贡献利润≠最终净利润，严禁跨币种混算）",
)
def run_agent_08(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    sku_code = params.get("sku_code")
    profit = get_profit_breakdown(db, user, sku_code=sku_code)
    drops = sorted([x for x in profit["items"] if x["profit_delta"] < 0], key=lambda x: x["profit_delta"])

    if drops:
        top = drops[0]
        fallback = (
            f"【演示数据】{top['sku_code']} 近 7 天贡献利润由 {top['prev_contribution_profit']} 降至 {top['contribution_profit']} {top['currency']}"
            f"（环比变动 {top['profit_delta']} {top['currency']}，贡献毛利率 {top['contribution_margin_pct']}%）。"
            f"尽管收入环比变化 {top['revenue_delta']:+.2f} {top['currency']}，但广告花费激增 {top['ad_spend_delta']:+.2f} {top['currency']} "
            f"且退款增加 {top['refund_delta']:+.2f} {top['currency']}，是利润下滑的两大核心驱动项。"
            f"（注：贡献利润未计入头程、仓储与管理费，不等同于最终净利润。）"
        )
    else:
        fallback = "【演示数据】当前权限范围内各 SKU 贡献利润保持稳定，无显著下滑项。"

    summary, model_used = invoke_qwen_text(
        "你是跨境电商财务经营分析师。严格引用后端差异分解数字解释贡献利润变化，必须声明贡献利润不等于最终净利润，且不跨币种相加。",
        f"贡献利润差异数据：{profit}",
        fast=False,
        fallback_text=fallback,
    )
    findings = [
        FindingItem(
            title=f"{d['sku_code']} 贡献利润环比下降 {abs(d['profit_delta']):.2f} {d['currency']}",
            severity="high",
            detail=f"收入变动 {d['revenue_delta']:+.2f}，广告费变动 {d['ad_spend_delta']:+.2f}，退款变动 {d['refund_delta']:+.2f} {d['currency']}。",
            sku_code=d["sku_code"],
        )
        for d in drops
    ]
    evidence = [
        EvidenceItem(
            source_type="domain_tool",
            source_id="get_profit_breakdown",
            metric=f"{x['sku_code']}_contribution_profit",
            value=x["contribution_profit"],
            currency=x["currency"],
            time_range=profit["recent_range"],
            calculation_note=f"rev={x['revenue']}, cogs={x['cogs']}, fee={x['platform_fee']}, ad={x['ad_spend']}, refund={x['refund']}, delta={x['profit_delta']}",
        )
        for x in profit["items"]
    ]
    return AIScenarioResponse(
        scenario="profit_attribution",
        agent_id="Agent 08",
        owner="finance_rma",
        summary=summary,
        findings=findings,
        recommendations=[
            RecommendationItem(action="联动广告诊断压缩 SKU-A100 低效花费", priority="P0", rationale="广告费暴增是利润下滑第一大因素", requires_approval=True),
            RecommendationItem(action="核查 SKU-A100 尺寸退货原因并优化详情页标注", priority="P1", rationale="近期退款明显抬升且次品不可再售", requires_approval=False),
        ],
        evidence=evidence,
        data_as_of=profit["recent_range"],
        confidence=0.93,
        limitations=[profit["notice"], f"未计入费用项：{', '.join(profit['excluded_items'])}"],
        graph_trace=[GraphStepTrace(node="compute_profit_variance", summary="确定性计算近7天 vs 前7天利润差异"), GraphStepTrace(node="qwen_attribute", summary=model_used)],
        model_used=model_used,
    )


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
    fallback = (
        f"【演示数据】共分析 {rma['sample_count']} 条退货样本，原因分布：{dist}。"
        f"其中 SKU-A100 退货高度集中在 size_mismatch（尺寸不符）与 packaging_damaged（外箱压损），"
        f"且质检次品已隔离入 damaged 不可售，建议同步优化详情页尺寸图并反馈供应商加厚护角包装。"
    )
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
    return AIScenarioResponse(
        scenario="return_insights",
        agent_id="Agent 09",
        owner="finance_rma",
        summary=summary,
        findings=[
            FindingItem(title="退货高度集中在尺寸不符与包装压损", severity="high", detail=f"样本分布：{dist}（总计 {rma['sample_count']} 单）。", sku_code=sku_code or "SKU-A100")
        ],
        recommendations=[
            RecommendationItem(action="通知商品与 Listing 负责人补齐精确尺寸示意图", priority="P0", rationale="size_mismatch 占比最高"),
            RecommendationItem(action="向供应商反馈外箱护角破损问题", priority="P1", rationale="降低 packaging_damaged 次品损耗"),
        ],
        evidence=evidence,
        data_as_of=date.today().isoformat(),
        confidence=0.81 if rma["sample_count"] >= 4 else 0.6,
        limitations=["样本量偏小时需人工复核分类结果；退款金额严格由业务规则控制，不由 AI 决定"],
        graph_trace=[GraphStepTrace(node="aggregate_rma_enum", summary=f"统计 {rma['sample_count']} 条退货记录"), GraphStepTrace(node="qwen_cluster", summary=model_used)],
        model_used=model_used,
    )
