from __future__ import annotations

"""
【商品中心 AI 模块】商品中心与多平台 Listing：
- 只读工具：get_sku_catalog
- Agent 01：商品资料复核（LangGraph 调查，未知属性留空）
- Agent 03：Listing 优化（标题/五点/关键词草稿，不直接覆盖正式 Listing）
"""

from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse
from app.core.security import UserContext
from app.domains.catalog.service import CatalogScope


@tool_registry.register(
    name="get_sku_catalog",
    owner="catalog",
    domain="catalog",
    description="查询 SKU 主档、成本、售价及用户权限范围内的店铺 Listing 映射",
)
def get_sku_catalog(db: Session, user: UserContext, sku_code: str | None = None) -> dict:
    user.require_module_access("catalog")
    return {"items": CatalogScope(db, user).sku_items(sku_code, include_listings=True)}


@agent_registry.register(
    scenario_key="product_enrichment",
    agent_id="Agent 01",
    name="商品资料生成",
    owner="catalog",
    priority="P1",
    tech_stack=["LangGraph", "LangChain", "Qwen"],
    description="比对供应商规格、实测与站点证据，逐字段复核补全",
)
def run_agent_01(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    from app.ai.graphs.product_enrichment_graph import run
    return run(db, user, params, invoke_qwen_text)


@agent_registry.register(
    scenario_key="listing_optimization",
    agent_id="Agent 03",
    name="Listing 优化",
    owner="catalog",
    priority="P1",
    tech_stack=["LangGraph", "LangChain", "Qwen"],
    description="检查 Amazon Listing 标题/五点并生成优化草稿",
)
def run_agent_03(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    from app.ai.graphs.listing_optimization_graph import run
    return run(db, user, params, invoke_qwen_text)
