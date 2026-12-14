from __future__ import annotations

"""
【商品中心 AI 模块】商品中心与多平台 Listing：
- 只读工具：get_sku_catalog
- Agent 01：商品资料生成（LangChain Structured Output / 草稿，未知属性留空）
- Agent 03：Listing 优化（标题/五点/关键词草稿，不直接覆盖正式 Listing）
"""

from datetime import date
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.models.entities import Listing, Product, SKU, Store


@tool_registry.register(
    name="get_sku_catalog",
    owner="catalog",
    domain="catalog",
    description="查询 SKU 主档、成本、售价及用户权限范围内的店铺 Listing 映射",
)
def get_sku_catalog(db: Session, user: UserContext, sku_code: str | None = None) -> dict:
    stmt = select(SKU, Product).join(Product, SKU.product_id == Product.id)
    if sku_code:
        stmt = stmt.where(SKU.sku_code == sku_code)
    rows = db.execute(stmt).all()
    listings = db.execute(select(Listing, Store).join(Store, Listing.store_id == Store.id)).all()

    items = []
    for sku, prod in rows:
        sku_listings = [
            {
                "store_code": st.store_code,
                "marketplace": st.marketplace,
                "asin": lst.asin,
                "msku": lst.msku,
                "title": lst.title,
            }
            for lst, st in listings
            if lst.sku_id == sku.id and user.can_access_store(st.id)
        ]
        items.append({
            "sku_code": sku.sku_code,
            "product_name": prod.name,
            "category": prod.category,
            "title": sku.title,
            "unit_cost": float(sku.unit_cost),
            "sale_price": float(sku.sale_price),
            "currency": sku.currency,
            "listings": sku_listings,
        })
    return {"items": items}


@agent_registry.register(
    scenario_key="product_enrichment",
    agent_id="Agent 01",
    name="商品资料生成",
    owner="catalog",
    priority="P1",
    tech_stack=["LangChain", "Qwen", "Pydantic Structured Output"],
    description="基于可信商品信息抽取属性并生成描述草稿，未知参数留空不编造",
)
def run_agent_01(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    sku_code = params.get("sku_code", "SKU-A100")
    data = get_sku_catalog(db, user, sku_code=sku_code)
    if not data["items"]:
        return AIScenarioResponse(
            success=False,
            scenario="product_enrichment",
            agent_id="Agent 01",
            owner="catalog",
            summary=f"未找到 SKU {sku_code}，无法生成商品资料草稿。",
            data_as_of=date.today().isoformat(),
            confidence=0.2,
            limitations=["缺少商品主档数据"],
        )
    sku = data["items"][0]
    fallback = (
        f"【演示数据】已基于 {sku['sku_code']}（{sku['title']}）生成结构化商品资料草稿："
        f"类目={sku['category']}，售价={sku['sale_price']} {sku['currency']}。"
        f"检测到包装尺寸、毛重、材质认证参数尚未录入，已按规范留空待人工补齐。"
    )
    summary, model_used = invoke_qwen_text(
        "你是跨境电商商品资料专家。仅基于给定数据整理商品资料草稿，未知参数必须留空并列出缺失项，严禁编造尺寸或认证。",
        f"SKU 数据：{sku}",
        fast=True,
        fallback_text=fallback,
    )
    return AIScenarioResponse(
        scenario="product_enrichment",
        agent_id="Agent 01",
        owner="catalog",
        summary=summary,
        findings=[
            FindingItem(title="属性完整度待补齐", severity="medium", detail="缺少精确长宽高(cm)与包装毛重，易引发买家尺寸退货。", sku_code=sku_code)
        ],
        recommendations=[
            RecommendationItem(action="核对供应商实物尺寸并补录 SKU 属性草稿", priority="P1", rationale="避免详情页尺寸描述模糊导致退货", requires_approval=True)
        ],
        evidence=[
            EvidenceItem(source_type="domain_tool", source_id="get_sku_catalog", metric="sku_title", value=sku["title"], currency=sku["currency"])
        ],
        data_as_of=date.today().isoformat(),
        confidence=0.84,
        requires_approval=True,
        limitations=["演示数据，仅生成草稿不自动写入正式商品主档"],
        graph_trace=[GraphStepTrace(node="load_sku_catalog", summary=f"加载 {sku_code} 主档"), GraphStepTrace(node="qwen_enrich", summary=f"生成资料草稿 ({model_used})")],
        model_used=model_used,
    )


@agent_registry.register(
    scenario_key="listing_optimization",
    agent_id="Agent 03",
    name="Listing 优化",
    owner="catalog",
    priority="P1",
    tech_stack=["LangChain", "Qwen"],
    description="检查 Amazon Listing 标题/五点并生成优化草稿",
)
def run_agent_03(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    sku_code = params.get("sku_code", "SKU-A100")
    data = get_sku_catalog(db, user, sku_code=sku_code)
    sku = data["items"][0] if data["items"] else None
    if not sku or not sku["listings"]:
        return AIScenarioResponse(
            success=False,
            scenario="listing_optimization",
            agent_id="Agent 03",
            owner="catalog",
            summary=f"当前账号无权查看或未找到 {sku_code} 的店铺 Listing。",
            data_as_of=date.today().isoformat(),
            confidence=0.2,
            limitations=["无匹配 Listing 或无店铺权限"],
        )
    lst = sku["listings"][0]
    fallback = (
        f"【演示数据】针对 {lst['store_code']} 站点 ASIN {lst['asin']}（{lst['title']}）的 Listing 优化建议草稿："
        f"建议在标题与五点第一条显式加入精确尺寸与适用桌面宽度区间，减少尺寸不符退货；同时补充高频场景词（Home Office / Desk Storage）。"
    )
    summary, model_used = invoke_qwen_text(
        "你是 Amazon Listing 优化专家。请基于现有 Listing 给出标题、五点与关键词优化草稿，不编造不存在的认证或功能。",
        f"Listing 信息：{lst}",
        fast=True,
        fallback_text=fallback,
    )
    return AIScenarioResponse(
        scenario="listing_optimization",
        agent_id="Agent 03",
        owner="catalog",
        summary=summary,
        findings=[FindingItem(title="五点要点缺少尺寸与使用边界说明", severity="medium", detail=f"ASIN {lst['asin']} 当前五点偏简略。", sku_code=sku_code)],
        recommendations=[RecommendationItem(action="更新 Listing 五点草稿并提交运营复核", priority="P1", rationale="降低因尺寸误解导致的退货率", requires_approval=True)],
        evidence=[EvidenceItem(source_type="domain_tool", source_id="get_sku_catalog", metric="listing_asin", value=lst["asin"], calculation_note=lst["store_code"])],
        data_as_of=date.today().isoformat(),
        confidence=0.82,
        requires_approval=True,
        limitations=["不直接调用 Amazon SP-API 修改线上 Listing，仅生成草稿"],
        graph_trace=[GraphStepTrace(node="fetch_listing", summary=f"读取 {lst['asin']}"), GraphStepTrace(node="qwen_optimize", summary=f"生成优化建议 ({model_used})")],
        model_used=model_used,
    )
