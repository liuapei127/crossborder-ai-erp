from __future__ import annotations

"""
【商品中心 AI 模块】商品中心与多平台 Listing：
- 只读工具：get_sku_catalog
- Agent 01：商品资料生成（LangChain Structured Output / 草稿，未知属性留空）
- Agent 03：Listing 优化（标题/五点/关键词草稿，不直接覆盖正式 Listing）
"""

from datetime import date

from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.domains.catalog.service import CatalogScope


@tool_registry.register(
    name="get_sku_catalog",
    owner="catalog",
    domain="catalog",
    description="查询 SKU 主档、成本、售价及用户权限范围内的店铺 Listing 映射",
)
def get_sku_catalog(db: Session, user: UserContext, sku_code: str | None = None) -> dict:
    return {"items": CatalogScope(db, user).sku_items(sku_code, include_listings=True)}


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
    sku_code = params.get("sku_code")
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
    sku_code = sku["sku_code"]
    fields = {"box_cm": "包装尺寸(cm)", "weight_g": "毛重(g)", "material": "材质"}
    specs = "，".join(f"{label}={sku['specs'].get(key) or '待补齐'}" for key, label in fields.items())
    missing = any(not sku["specs"].get(key) for key in fields)

    customs_fields = {
        "hs_code": "HS 编码",
        "declared_name": "申报品名",
        "declared_value": "申报价值",
        "origin_country": "原产国",
    }
    missing_customs = [label for key, label in customs_fields.items() if not sku.get(key)]
    carton_fields = {
        "carton_qty": "装箱数",
        "carton_length_cm": "外箱长",
        "carton_width_cm": "外箱宽",
        "carton_height_cm": "外箱高",
        "carton_weight_kg": "外箱毛重",
    }
    missing_carton = [label for key, label in carton_fields.items() if not sku.get(key)]
    pending_compliance = [
        f"{mkt}({val})"
        for mkt, val in (sku.get("visible_compliance") or {}).items()
        if "待补齐" in str(val)
    ]

    findings = [
        FindingItem(
            title="商品规格待补齐" if missing else "商品规格待复核",
            severity="medium" if missing else "info",
            detail=specs,
            sku_code=sku_code,
        )
    ]
    if missing_customs:
        findings.append(
            FindingItem(
                title="报关资料缺失",
                severity="high",
                detail=f"待补齐：{'、'.join(missing_customs)}",
                sku_code=sku_code,
            )
        )
    if missing_carton:
        findings.append(
            FindingItem(
                title="外箱装箱参数缺失",
                severity="medium",
                detail=f"待补齐：{'、'.join(missing_carton)}",
                sku_code=sku_code,
            )
        )
    if pending_compliance:
        findings.append(
            FindingItem(
                title="目标站点合规待补齐",
                severity="medium",
                detail=f"待核验：{'、'.join(pending_compliance)}",
                sku_code=sku_code,
            )
        )

    recommendations = [
        RecommendationItem(
            action="核对供应商实物尺寸并补录 SKU 属性草稿",
            priority="P1",
            rationale="避免详情页尺寸描述模糊导致退货",
            requires_approval=True,
        )
    ]
    if missing_customs or missing_carton:
        recommendations.append(
            RecommendationItem(
                action="补齐报关与外箱装箱参数后再安排头程发货",
                priority="P0" if missing_customs else "P1",
                rationale="缺失 HS 编码/申报要素或箱规会影响头程计费与清关",
                requires_approval=True,
            )
        )

    fallback = (
        f"【演示数据】已基于 {sku['sku_code']}（{sku['title']}）生成结构化商品资料草稿："
        f"类目={sku['category']}，售价={sku['sale_price']} {sku['currency']}。"
        f"{specs}。请按实物复核。"
    )
    summary, model_used = invoke_qwen_text(
        "你是跨境电商商品资料专家。仅基于给定数据整理商品资料草稿，开头注明【演示数据】，请用简洁的 Markdown 分组小节与表格展示（基础信息表、规格与包装表、报关与合规表、缺失项清单），未知或为空的字段必须填「缺失」并列出缺失项，严禁编造尺寸、报关参数或认证。若 cost_masked=True，说明「当前岗位无成本查看权（已脱敏）」，不得将其归类为数据缺失。",
        f"SKU 数据：{sku}",
        fast=True,
        fallback_text=fallback,
    )
    return AIScenarioResponse(
        scenario="product_enrichment",
        agent_id="Agent 01",
        owner="catalog",
        summary=summary,
        findings=findings,
        recommendations=recommendations,
        evidence=[
            EvidenceItem(source_type="domain_tool", source_id="get_sku_catalog", metric="sku_title", value=sku["title"], currency=sku["currency"])
        ],
        data_as_of=date.today().isoformat(),
        confidence=0.84,
        requires_approval=True,
        limitations=["演示数据，仅生成文本资料草稿供人工在商品中心复核补录，不自动写入正式商品主档，也不生成审批台执行草稿"],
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
    sku_code = params.get("sku_code")
    data = get_sku_catalog(db, user, sku_code=sku_code)
    sku = data["items"][0] if data["items"] else None
    store_id = params.get("store_id")
    if store_id:
        user.require_store_access(store_id)
    listings = [row for row in sku["listings"] if not store_id or row["store_id"] == store_id] if sku else []
    if not listings:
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
    sku_code = sku["sku_code"]
    lst = listings[0]
    fallback = (
        f"【演示数据】针对 {sku_code} 在 {lst['store_code']} 站点 ASIN {lst['asin']}（{lst['title']}）的 Listing 优化建议草稿："
        f"建议在五点中明确{sku['category']}的材质与适用范围，按实物核对尺寸，区分商品与包装规格。"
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
        findings=[FindingItem(title="核对五点与规格", severity="info", detail=f"ASIN {lst['asin']} 当前版本 {lst['version_label']}。", sku_code=sku_code)],
        recommendations=[RecommendationItem(action="更新 Listing 五点草稿并提交运营复核", priority="P1", rationale="降低因尺寸误解导致的退货率", requires_approval=True)],
        evidence=[EvidenceItem(source_type="domain_tool", source_id="get_sku_catalog", metric="listing_asin", value=lst["asin"], calculation_note=lst["store_code"])],
        data_as_of=date.today().isoformat(),
        confidence=0.82,
        requires_approval=True,
        limitations=["不直接调用 Amazon SP-API 修改线上 Listing，仅生成草稿"],
        graph_trace=[GraphStepTrace(node="fetch_listing", summary=f"读取 {lst['asin']}"), GraphStepTrace(node="qwen_optimize", summary=f"生成优化建议 ({model_used})")],
        model_used=model_used,
    )
