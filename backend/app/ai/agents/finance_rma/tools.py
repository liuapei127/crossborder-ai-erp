from __future__ import annotations

"""
【财务与售后 AI 模块】财务分析与售后逆向：
- 只读工具：get_profit_breakdown / get_return_insights
- Agent 08：利润分析与归因（P0 核心：后端确定性差异分解 + Qwen 归因摘要）
- Agent 09：售后与退货洞察（多语言语义分类与只读质量追溯）
"""

from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text  # noqa: F401 - preserve the legacy module export
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse
from app.core.security import UserContext
from app.domains.finance_rma.profit import compute_profit_breakdown
from app.domains.finance_rma import profit_evidence as evidence_tools
from .return_intelligence import feedback, trace
from .return_intelligence.model import REFUNDS, TRACE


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
def get_return_insights(db: Session, user: UserContext, sku_code: str | None = None,
                        store_id: str | None = None, **filters) -> dict:
    # A store filter alone must preserve the aggregate contract used by Copilot and the brief.
    scope = feedback.parse(dict(sku_code=sku_code, store_id=store_id, **filters))
    totals = {}
    rows, start, end = feedback.collect(db, user, scope, legacy=not filters, totals=totals)
    if filters:
        return dict(rows=rows, start=start, end=end, totals=totals, **feedback.legacy_result([r for r in rows if r.day >= start]))
    return feedback.legacy_result(rows)


tool_registry.register(name=TRACE, owner="finance_rma", domain="finance_rma",
                       description="核实授权订单发货、入库批次、质检与采购来源")(trace.lots)
tool_registry.register(name=REFUNDS, owner="finance_rma", domain="finance_rma",
                       description="按同店订单行和退货单核对已退款凭证")(trace.refunds)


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
    tech_stack=["LangChain", "Qwen", "LangGraph"],
    description="联合退货、评价与工单识别多语言客诉主题并追查批次",
)
def run_agent_09(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    from app.ai.graphs.return_intelligence_graph import investigate
    return investigate(db, user, params)
