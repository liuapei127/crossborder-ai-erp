from __future__ import annotations

"""
【核心 LangGraph #2】Agent 11 经营诊断与每日 AI 晨报（LangGraph 并行扇出 Fan-out / 扇入 Fan-in 工作流）
图结构：
                ┌─> branch_sales_ads (B工具) ─────┐
  START -> init ├─> branch_inventory_eta (C工具) ─┼─> executive_synthesis (Qwen) -> END
                └─> branch_finance_rma (D工具) ───┘
"""

from datetime import date
import operator
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.ai.llm import invoke_qwen_text
from app.ai.registry import agent_registry, tool_registry
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.security import UserContext
from app.domains.finance_rma.profit import describe


class MorningBriefState(TypedDict):
    findings: Annotated[list[dict[str, Any]], operator.add]
    evidence: Annotated[list[dict[str, Any]], operator.add]
    recommendations: Annotated[list[dict[str, Any]], operator.add]
    graph_trace: Annotated[list[dict[str, str]], operator.add]
    summary: str
    model_used: str


def build_morning_brief_graph(db: Session, user: UserContext):
    def init_brief(_state: MorningBriefState) -> dict[str, Any]:
        return {
            "graph_trace": [
                {"node": "init_brief", "status": "ok", "summary": f"以角色 {user.role} 启动并行经营诊断晨报"}
            ]
        }

    def branch_sales_ads(_state: MorningBriefState) -> dict[str, Any]:
        ad = tool_registry.invoke("get_ad_metrics", db=db, user=user)
        anomalies = [x for x in ad["items"] if x["is_anomalous"]]
        findings = [
            {
                "title": f"[广告异常] {a['sku_code']} ACOS 飙升至 {a['acos_pct']}%（前7天 {a['prev_acos_pct']}%）",
                "severity": "high",
                "detail": f"活动 {a['campaign_name']} 花费 {a['prev_spend']}→{a['spend']} {a['currency']}，归因销售 {a['prev_attributed_sales']}→{a['attributed_sales']}。",
                "sku_code": a["sku_code"],
            }
            for a in anomalies
        ]
        evidence = [
            {
                "source_type": "domain_tool",
                "source_id": "get_ad_metrics",
                "metric": f"{a['sku_code']} ACOS",
                "value": f"{a['acos_pct']}%",
                "currency": a["currency"],
                "time_range": ad["date_range"],
                "calculation_note": f"spend={a['spend']}, attributed_sales={a['attributed_sales']}, window={a['attribution_window']}",
            }
            for a in anomalies
        ]
        recs = [
            {
                "action": f"复核 {a['sku_code']} 广告搜索词报告并提交预算优化草稿",
                "priority": "P0",
                "rationale": f"ACOS 高达 {a['acos_pct']}%，严重吞噬贡献利润",
                "requires_approval": True,
            }
            for a in anomalies
        ]
        return {
            "findings": findings,
            "evidence": evidence,
            "recommendations": recs,
            "graph_trace": [{"node": "branch_sales_ads[并行]", "status": "ok", "summary": f"扫描广告活动 {len(ad['items'])} 个，发现异常 {len(anomalies)} 个"}],
        }

    def branch_inventory_eta(_state: MorningBriefState) -> dict[str, Any]:
        inv = tool_registry.invoke("get_sku_inventory", db=db, user=user)
        eta = tool_registry.invoke("get_shipment_eta_risks", db=db, user=user)
        findings: list[dict[str, Any]] = []
        evidence: list[dict[str, Any]] = []
        recs: list[dict[str, Any]] = []

        for x in inv["items"]:
            if x["risk_tag"] == "stockout_critical":
                findings.append({
                    "title": f"[断货急报] {x['sku_code']}@{x['warehouse_code']} 可用仅余 {x['available']} 件（覆盖 {x['cover_days']} 天）",
                    "severity": "high",
                    "detail": f"日均销量 {x['daily_sales_7d']}，在途 {x['inbound']} 件（ETA {x['inbound_eta'] or '未知'}）。",
                    "sku_code": x["sku_code"],
                })
                evidence.append({
                    "source_type": "domain_tool",
                    "source_id": "get_sku_inventory",
                    "metric": f"{x['sku_code']}@{x['warehouse_code']} 覆盖天数",
                    "value": x["cover_days"],
                    "unit": "天",
                    "calculation_note": f"available={x['available']}, daily={x['daily_sales_7d']}",
                })
                recs.append({
                    "action": f"通过 Agent 12 核实 {x['sku_code']} 的断货窗口，再决定是否拟单",
                    "priority": "P0",
                    "rationale": f"当前可用库存仅覆盖 {x['cover_days']} 天",
                    "requires_approval": True,
                })
            elif x["risk_tag"] == "slow_moving_aging":
                findings.append({
                    "title": f"[滞销预警] {x['sku_code']}@{x['warehouse_code']} 库龄达 {x['avg_age_days']} 天",
                    "severity": "medium",
                    "detail": f"可用 {x['available']} 件，按当前日均销量需 {x['cover_days']} 天消化。",
                    "sku_code": x["sku_code"],
                })

        for e in eta["items"]:
            if e["is_stockout_before_eta"]:
                findings.append({
                    "title": f"[物流延误] {e['sku_code']} 货件 {e['shipment_no']} 延误 {e['delay_days']} 天",
                    "severity": "high",
                    "detail": f"预计在到货前出现 {e['potential_stockout_gap_days']} 天断货缺口（ETA {e['estimated_eta']}，模拟值）。",
                    "sku_code": e["sku_code"],
                })

        return {
            "findings": findings,
            "evidence": evidence,
            "recommendations": recs,
            "graph_trace": [{"node": "branch_inventory_eta[并行]", "status": "ok", "summary": f"扫描库存 {len(inv['items'])} 条、在途货件 {len(eta['items'])} 票"}],
        }

    def branch_finance_rma(_state: MorningBriefState) -> dict[str, Any]:
        profit = tool_registry.invoke("get_profit_breakdown", db=db, user=user)
        rma = (tool_registry.invoke("get_return_insights", db=db, user=user)
               if user.can_access_module("rma") else {"sample_count": 0})
        drops = [x for x in profit["items"] if x["comparable"] and x["profit_delta"] < 0]

        findings = [
            {
                "title": f"[利润下滑] {d['sku_code']} 近7天贡献利润环比下降 {abs(d['profit_delta']):.2f} {d['currency']}",
                "severity": "high",
                "detail": describe(d),
                "sku_code": d["sku_code"],
            }
            for d in drops
        ]
        evidence = [
            {
                "source_type": "domain_tool",
                "source_id": "get_profit_breakdown",
                "metric": f"{d['sku_code']} 贡献利润环比",
                "value": d["profit_delta"],
                "currency": d["currency"],
                "time_range": d["recent_range"],
                "calculation_note": f"本期={d['contribution_profit']}, 上期={d['prev_contribution_profit']}",
            }
            for d in drops
        ]
        for row in profit["items"]:
            if not row["comparable"]:
                findings.append(dict(title=f"[利润待核] {row['sku_code']} · {row['currency']}",
                                     severity="medium", detail=describe(row), sku_code=row["sku_code"]))
        if rma["sample_count"] > 0:
            evidence.append({
                "source_type": "domain_tool",
                "source_id": "get_return_insights",
                "metric": "退货原因聚类",
                "value": str(rma["category_distribution"]),
                "unit": f"{rma['sample_count']} 单",
            })

        return {
            "findings": findings,
            "evidence": evidence,
            "recommendations": [],
            "graph_trace": [{"node": "branch_finance_rma[并行]", "status": "ok", "summary": f"分解利润记录 {len(profit['items'])} 条，退货样本 {rma['sample_count']} 条"}],
        }

    def executive_synthesis(state: MorningBriefState) -> dict[str, Any]:
        high_cnt = sum(1 for f in state["findings"] if f["severity"] == "high")
        fallback = (
            f"【演示数据 · 今日 AI 经营晨报】共 {len(state['findings'])} 项关注点，其中高危 {high_cnt} 项。\n"
            + "\n".join(f"{f['title']} · {f['detail']}" for f in state["findings"])
        )
        summary, model_used = invoke_qwen_text(
            "你是跨境电商公司总经理的 AI 经营参谋。请将三大并行域的发现总结为简洁、按 P0/P1 排优的每日晨报，必须保留原币种，严禁虚构指标。",
            f"三大域发现：{state['findings']}\n证据：{state['evidence']}",
            fast=False,
            fallback_text=fallback,
        )
        return {
            "summary": summary,
            "model_used": model_used,
            "graph_trace": [{"node": "executive_synthesis[扇入汇总]", "status": "ok", "summary": f"生成每日经营晨报 ({model_used})"}],
        }

    builder = StateGraph(MorningBriefState)
    builder.add_node("init_brief", init_brief)
    builder.add_node("branch_sales_ads", branch_sales_ads)
    builder.add_node("branch_inventory_eta", branch_inventory_eta)
    builder.add_node("branch_finance_rma", branch_finance_rma)
    builder.add_node("executive_synthesis", executive_synthesis)

    builder.add_edge(START, "init_brief")
    builder.add_edge("init_brief", "branch_sales_ads")
    builder.add_edge("init_brief", "branch_inventory_eta")
    builder.add_edge("init_brief", "branch_finance_rma")
    builder.add_edge("branch_sales_ads", "executive_synthesis")
    builder.add_edge("branch_inventory_eta", "executive_synthesis")
    builder.add_edge("branch_finance_rma", "executive_synthesis")
    builder.add_edge("executive_synthesis", END)
    return builder.compile()


@agent_registry.register(
    scenario_key="morning_brief",
    agent_id="Agent 11",
    name="经营诊断与 AI 晨报",
    owner="core",
    priority="P0",
    tech_stack=["LangGraph Parallel Fan-out/Fan-in", "Tool Registry", "Qwen"],
    description="并行汇总销售/广告、库存/物流、财务/售后三大领域事实，生成带证据的每日经营晨报",
)
def run_agent_11(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    graph = build_morning_brief_graph(db, user)
    final_state: MorningBriefState = graph.invoke({
        "findings": [],
        "evidence": [],
        "recommendations": [],
        "graph_trace": [],
        "summary": "",
        "model_used": "",
    })
    return AIScenarioResponse(
        scenario="morning_brief",
        agent_id="Agent 11",
        owner="core",
        summary=final_state["summary"],
        findings=[FindingItem(**f) for f in final_state["findings"]],
        recommendations=[RecommendationItem(**r) for r in final_state["recommendations"]],
        evidence=[EvidenceItem(**e) for e in final_state["evidence"]],
        data_as_of=date.today().isoformat(),
        confidence=0.91,
        requires_approval=bool(final_state["recommendations"]),
        limitations=[
            "演示模拟数据，范围严格受当前登录账号的店铺/仓库权限约束",
            "贡献利润未包含头程、仓储及管理费用，不等同于最终净利润",
        ],
        graph_trace=[GraphStepTrace(**g) for g in final_state["graph_trace"]],
        model_used=final_state["model_used"],
    )
