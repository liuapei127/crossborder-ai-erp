"""Integration tests for Agent 10 Harness (Window A) + Context Engineering (Window B)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai import chat_history, meter
from app.ai.copilot import context_builder, offers, orchestrator
from app.ai.copilot.observations import project_observations
from app.ai.schemas import StockMetric
from app.core.config import settings
from app.main import app

client = TestClient(app)


def ask(question: str, *, sid: str = "a10-int", actor: str = "admin", status: int = 200, **extra):
    payload = {"question": question, "session_id": sid, **extra}
    res = client.post("/api/ai/chat", headers={"X-Demo-User": actor}, json=payload)
    assert res.status_code == status, res.text[:260]
    return res.json()


@pytest.fixture
def scripted_planner(monkeypatch, fresh_demo_db):
    monkeypatch.setattr(settings, "copilot_demo_router", True)
    monkeypatch.setattr(settings, "model_channel", "mock")
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:1/v1")
    actions: list[dict | None] = []
    prompts: list[dict] = []

    def simulate(system, prompt, **kwargs):
        prompts.append(json.loads(prompt))
        req = meter.active.get()
        step = req.reserve()
        action = actions.pop(0)
        req.record(step, "local-test", 0, 5, "timeout" if action is None else "ok")
        if action is None:
            return "", "deterministic-fallback"
        return json.dumps(action, ensure_ascii=False), "mock:local-test"

    monkeypatch.setattr(orchestrator, "invoke_qwen_text", simulate)
    return actions, prompts


def _main_scenario_plan():
    return {
        "tool": "plan",
        "tasks": [
            {"id": 1, "tool": "stock", "quote": "SKU-A100 美西仓库存"},
            {"id": 2, "tool": "restock", "quote": "测算补货", "gate": 1},
            {"id": 3, "tool": "sales", "quote": "查近 14 天销量", "gate": 1},
        ],
        "next": 1,
    }


def test_import_boundaries_have_no_circular_dependencies():
    root = Path(__file__).resolve().parents[1] / "app" / "ai"
    targets = [
        root / "runtime" / "budget.py",
        root / "runtime" / "audit.py",
        root / "runtime" / "goals.py",
        root / "runtime" / "runner.py",
        root / "copilot" / "context_builder.py",
        root / "copilot" / "observations.py",
    ]
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module)
                imported.update(alias.name for alias in node.names)
        assert not any("orchestrator" in name for name in imported), f"{path.name} imports orchestrator"


def test_single_turn_main_scenario_runs_stock_once_and_skips_redundant_model_calls(scripted_planner):
    actions, prompts = scripted_planner
    q = "查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。"
    actions.append(_main_scenario_plan())

    res = ask(q, sid="main-lt7")
    assert res["demo"] is True
    assert res["answer_status"] == "answered"
    assert not res["draft_ref"]
    assert res["model_audit"]["calls"] == 1
    assert prompts[0]["inventory_rule"] == {
        "scope": "查 SKU-A100 美西仓库存",
        "condition": "可售覆盖不足 7 天",
        "yes": "测算补货",
        "no": "查近 14 天销量",
    }
    assert prompts[0]["observations"] == []
    nodes = [step["node"] for step in res["graph_trace"]]
    assert nodes.count("tool:get_sku_inventory") == 1
    assert nodes.count("condition") == 1
    assert "tool:get_replenishment_calculation" in nodes
    assert "tool:get_sku_sales_metrics" not in nodes
    assert res["copilot_plan"][0]["condition"]["matched"] is True
    assert [step["status"] for step in res["copilot_plan"]] == ["answered", "answered", "skipped"]
    assert "stock_levels" not in str(res)


@pytest.mark.parametrize(
    ("cover_days", "expect_restock", "expect_sales", "expected_status"),
    [
        (6.9, True, False, "answered"),
        (7.0, False, True, "answered"),
        (12.5, False, True, "answered"),
        (None, False, False, "partial"),
    ],
)
def test_main_scenario_cover_days_boundaries_and_prose_independence(
    scripted_planner, monkeypatch, cover_days, expect_restock, expect_sales, expected_status
):
    from app.ai.graphs import copilot_graph

    original_execute = copilot_graph._execute
    sales_args = []

    def patched_execute(db, user, params, selection=None):
        result = original_execute(db, user, params, selection)
        if selection and selection[0] == "stock" and result.stock_levels:
            result.stock_levels[0]["cover_days"] = cover_days
            # Alter displayed summary text to prove conditions never parse prose.
            result.summary = "【演示数据】措辞已完全改写：随便写覆盖 999 天，不要解析这段文字。"
        if selection and selection[0] == "sales":
            sales_args.append(params.get("question", ""))
        return result

    monkeypatch.setattr(copilot_graph, "_execute", patched_execute)

    actions, _ = scripted_planner
    q = "查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。"
    actions.append(_main_scenario_plan())

    res = ask(q, sid=f"main-cover-{cover_days}")
    nodes = [step["node"] for step in res["graph_trace"]]
    assert res["answer_status"] == expected_status
    assert res["model_audit"]["calls"] == 1
    assert nodes.count("tool:get_sku_inventory") == 1
    assert ("tool:get_replenishment_calculation" in nodes) is expect_restock
    assert ("tool:get_sku_sales_metrics" in nodes) is expect_sales
    if expect_sales:
        assert sales_args and "14" in sales_args[0] and "7" not in sales_args[0]
    if cover_days is None:
        assert res["copilot_plan"][0]["condition"]["matched"] is None
        assert all(step["status"] == "blocked" for step in res["copilot_plan"][1:])
    assert not res["draft_ref"]


def test_three_turn_stock_context_and_site_switch_without_uk_listing(scripted_planner):
    _, prompts = scripted_planner

    turn1 = ask("查 SKU-A100 在美西仓的库存", sid="three-turn-a100")
    assert turn1["answer_status"] == "answered"
    assert "FBA-US-ONT8" in turn1["summary"]

    turn2 = ask("它还够卖几天？", sid="three-turn-a100")
    assert turn2["answer_status"] == "answered"
    assert "FBA-US-ONT8" in turn2["summary"] and "3.4" in turn2["summary"]
    assert turn2["model_audit"]["calls"] == 0
    assert any(step["node"] == "resolve_stock_context" for step in turn2["graph_trace"])

    # SKU-A100 is listed on US only; switching to UK must drop US warehouse and clarify.
    turn3 = ask("换英国呢？", sid="three-turn-a100")
    assert turn3["answer_status"] == "clarify"
    assert "没有刊登记录" in turn3["summary"]
    assert "FBA-US-ONT8" not in str(turn3)
    assert not turn3["evidence"]
    assert turn3["model_audit"]["calls"] == 0
    assert not prompts


def test_three_turn_stock_context_site_switch_for_uk_listed_sku(scripted_planner):
    _, prompts = scripted_planner

    turn1 = ask("查 SKU-A300 在美西仓的库存", sid="three-turn-a300")
    assert turn1["answer_status"] == "answered"
    assert "FBA-US-ONT8" in turn1["summary"]

    turn2 = ask("它还够卖几天？", sid="three-turn-a300")
    assert turn2["answer_status"] == "answered"
    assert "FBA-US-ONT8" in turn2["summary"]
    assert turn2["model_audit"]["calls"] == 0

    # SKU-A300 has a UK listing; switching to UK must drop US warehouse and never leak FBA-US-ONT8.
    turn3 = ask("换英国呢？", sid="three-turn-a300")
    assert turn3["answer_status"] in {"answered", "partial"}
    assert "FBA-US-ONT8" not in str(turn3)
    assert "0 件" not in turn3["summary"]
    assert any(step["node"] == "resolve_stock_context" for step in turn3["graph_trace"])
    assert turn3["model_audit"]["calls"] == 0
    assert not prompts


def test_stock_context_permission_denial_ambiguity_and_isolation(scripted_planner):
    actions, _ = scripted_planner

    # US-only operator switching to UK must receive explicit denial, never 0 or clarify.
    ask("查 SKU-A100 在美西仓的库存", sid="ops-uk", actor="us_ops")
    denied = ask("换英国呢？", sid="ops-uk", actor="us_ops")
    assert denied["answer_status"] == "denied" and not denied["evidence"]

    # Page filter conflict clarifies without partial execution.
    ask("查 SKU-A100 在美西仓的库存", sid="admin-conflict", actor="admin")
    conflict = ask("换英国呢？", sid="admin-conflict", actor="admin", store_id="store-amz-us")
    assert conflict["answer_status"] == "clarify" and not conflict["evidence"]

    # Cross-session isolation: fresh session cannot inherit A100 from another session.
    actions.append({"tool": "stock"})
    other_session = ask("它还够卖几天？", sid="brand-new-session", actor="admin")
    assert other_session["answer_status"] == "clarify" and not other_session.get("record_list")

    # Multi-SKU previous turn clarifies instead of guessing the first product.
    actions.extend([{"tool": "stock"}, {"tool": "finish"}])
    ask("查询所有产品的库存", sid="multi-sku")
    ambiguous = ask("它还够卖几天？", sid="multi-sku")
    assert ambiguous["answer_status"] == "clarify" and not ambiguous.get("record_list")

    # Multi-task previous turn clarifies missing task on site switch.
    actions.extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "stock", "quote": "A100美西仓库存"},
                    {"id": 2, "tool": "todos", "quote": "我的待办"},
                ],
            },
            {"tool": "next", "next": 2},
            {"tool": "finish"},
        ]
    )
    ask("查A100美西仓库存，再查我的待办", sid="multi-task")
    multi_clarify = ask("换英国呢？", sid="multi-task")
    assert multi_clarify["answer_status"] == "clarify" and "多项" in multi_clarify["summary"]


def test_single_offer_take_and_single_recent_context_load_per_request(scripted_planner, monkeypatch):
    actions, prompts = scripted_planner
    take_calls = 0
    history_calls = 0
    orig_take = offers.take
    orig_recent = chat_history.recent_context

    def counted_take(*args, **kwargs):
        nonlocal take_calls
        take_calls += 1
        return orig_take(*args, **kwargs)

    def counted_recent(*args, **kwargs):
        nonlocal history_calls
        history_calls += 1
        return orig_recent(*args, **kwargs)

    monkeypatch.setattr(offers, "take", counted_take)
    monkeypatch.setattr(chat_history, "recent_context", counted_recent)

    # Multi-step request exercises stock-context precheck + payload building without double-loading turns or offers.
    actions.extend([{"tool": "todos"}, {"tool": "finish"}])
    res = ask("查一下有哪些待办", sid="single-load")
    assert res["answer_status"] == "answered"
    assert take_calls == 1
    assert history_calls == 1
    assert prompts[0]["history"] == []

    # Confirming an offer consumes it once and never creates a draft; repeating "可以" runs no read.
    take_calls = 0
    actions.append({"tool": "chat", "answer": "我能提供只读查询。", "offers": ["stock"]})
    offer_turn = ask("给点建议吧", sid="offer-once")
    assert offer_turn["follow_up_questions"] and take_calls == 1

    take_calls = 0
    confirmed = ask("可以", sid="offer-once")
    assert confirmed["evidence"] and not confirmed["draft_ref"] and take_calls == 1
    assert confirmed["model_audit"]["calls"] == 0

    take_calls = 0
    actions.append({"tool": "stock"})
    replay = ask("可以", sid="offer-once")
    assert not replay["evidence"] and not replay["draft_ref"] and take_calls == 1


def test_observations_projected_uniformly_and_restock_ok_never_creates_draft(scripted_planner):
    actions, prompts = scripted_planner

    # Seed promotion path uses project_observations cleanly from stock_levels.
    actions.extend(
        [
            {"tool": "stock"},
            {
                "tool": "replan",
                "tasks": [{"id": 2, "tool": "sales", "quote": "销量", "after": [1]}],
                "next": 2,
            },
            {"tool": "finish"},
        ]
    )
    res = ask("A100库存和销量", sid="obs-seed")
    assert res["answer_status"] == "answered"
    first_facts = prompts[1]["observations"][0]["facts"]
    assert first_facts and any("SKU-A100" in line and "可用库存" in line for line in first_facts.values())
    assert "warehouse_id" not in json.dumps(prompts, ensure_ascii=False)
    assert "daily_sales_7d" not in json.dumps(prompts, ensure_ascii=False)

    # Following a restock calculation with "可以" must never create a PO draft.
    actions.append(_main_scenario_plan())
    cond = ask("查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。", sid="restock-ok")
    assert cond["answer_status"] == "answered" and not cond["draft_ref"]
    actions.append({"tool": "restock"})
    after = ask("可以", sid="restock-ok")
    assert not after["draft_ref"] and not after["evidence"]


def test_direct_nl2sql_rag_and_chat_paths_remain_unintercepted(scripted_planner, monkeypatch):
    actions, prompts = scripted_planner

    # Pure knowledge RAG (direct manual request bypasses planner even when RAG citation runs)
    manual = ask("按退货流程手册怎么处理？", sid="compat-manual")
    assert manual["route"] == "knowledge_rag" and prompts == []
    assert all(
        step.get("stage") != "理解问题与选择工具"
        for step in (manual.get("model_audit") or {}).get("steps", [])
    )

    actions.append({"tool": "policy"})
    rag = ask("FNSKU 和 MSKU 的区别是什么？", sid="compat-rag")
    assert rag["route"] == "knowledge_rag"

    # Explicit SQL prefix
    monkeypatch.setattr(
        orchestrator.nl2sql,
        "generate_sql",
        lambda *_: ("SELECT warehouse, SUM(available) FROM inventory GROUP BY warehouse", "mock:local-test"),
    )
    sql = ask("SQL: 按仓库汇总可用库存", sid="compat-sql")
    assert sql["route"] == "nl2sql" and sql["sql_result"]

    # Pure small talk
    actions.append({"tool": "chat", "answer": "你好，请问今天想看什么业务数据？"})
    chat = ask("今天天气不错啊", sid="compat-chat")
    assert chat["route"] == "conversation" and not chat["evidence"]


def test_p1_01_e2e_composite_branch_missing_restock_returns_partial_not_answered(scripted_planner):
    actions, prompts = scripted_planner
    q = "查 SKU-A100 美西仓库存，如果覆盖不足 7 天就查销量并测算补货。"
    actions.extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "stock", "quote": "SKU-A100 美西仓库存"},
                    {"id": 2, "tool": "sales", "quote": "查销量", "gate": 1},
                ],
                "next": 1,
            },
            {"tool": "next", "next": 2},
            {"tool": "finish"},
        ]
    )
    res = ask(q, sid="e2e-composite-missing")
    assert res["answer_status"] == "partial"
    assert "补货" in res["missing_items"]
    assert "补货" in prompts[1]["uncovered"]
    assert any(s["node"] == "harness_summary" and "partial_completed" in s["summary"] for s in res["graph_trace"])


def test_p1_02_e2e_expired_time_budget_never_runs_tool_or_fallback(scripted_planner, monkeypatch):
    from app.ai.runtime import ExecutionBudget

    actions, _ = scripted_planner

    # Case 1: time budget already expired before first planner call -> zero model calls, zero fallback reads.
    now = [100.0]

    def expired_budget():
        b = ExecutionBudget(seconds=1.0, max_reads=6, clock=lambda: now[0])
        now[0] = 105.0
        return b

    monkeypatch.setattr(orchestrator, "_create_budget", expired_budget)
    res = ask("查一下有哪些待办", sid="e2e-expired-r0")
    assert res["answer_status"] == "clarify"
    assert not res["evidence"] and not res.get("record_list")
    assert res["model_audit"]["calls"] == 0
    assert any(s["node"] == "harness_summary" and "time_budget" in s["summary"] for s in res["graph_trace"])

    # Case 2: clock expires during _ask while model returns a valid tool -> zero tool execution, no fallback.
    now2 = [200.0]
    monkeypatch.setattr(
        orchestrator,
        "_create_budget",
        lambda: ExecutionBudget(seconds=5.0, max_reads=6, clock=lambda: now2[0]),
    )
    orig_invoke = orchestrator.invoke_qwen_text

    def slow_invoke(system, prompt, **kwargs):
        out = orig_invoke(system, prompt, **kwargs)
        now2[0] = 206.0
        return out

    monkeypatch.setattr(orchestrator, "invoke_qwen_text", slow_invoke)
    actions.append({"tool": "todos"})
    res2 = ask("查一下有哪些待办", sid="e2e-expired-after-ask")
    assert res2["answer_status"] == "clarify"
    assert not res2["evidence"] and not res2.get("record_list")
    assert not any(s["node"].startswith("tool:") for s in res2["graph_trace"])
    assert any(s["node"] == "harness_summary" and "time_budget" in s["summary"] for s in res2["graph_trace"])


def test_p2_03_e2e_branch_timeout_preserves_stock_and_records_tool_timeout_audit(scripted_planner, monkeypatch):
    from app.ai.graphs import copilot_graph

    original_execute = copilot_graph._execute

    def timeout_on_restock(db, user, params, selection=None):
        if selection and selection[0] == "restock":
            raise TimeoutError("restock timed out")
        return original_execute(db, user, params, selection)

    monkeypatch.setattr(copilot_graph, "_execute", timeout_on_restock)
    actions, _ = scripted_planner
    q = "查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。"
    actions.append(_main_scenario_plan())

    res = ask(q, sid="e2e-branch-timeout")
    assert res["answer_status"] == "partial"
    assert res["evidence"] and not res["draft_ref"]
    assert res["copilot_plan"][0]["status"] == "answered"
    assert res["copilot_plan"][1]["status"] == "blocked"
    assert res["copilot_plan"][2]["status"] == "skipped"
    assert any(s["node"] == "harness_summary" and "tool_timeout" in s["summary"] for s in res["graph_trace"])
    assert "停止原因=completed" not in str(res["graph_trace"])
    assert "allowed_store_ids" not in str(res) and "signature" not in str(res["graph_trace"])


# ---------------------------------------------------------------------------
# V3.0 dual-window integration regressions (Window A orchestrator + Window B context/observations)
# ---------------------------------------------------------------------------


def test_v3_three_turn_metric_and_window_inheritance_across_site_switch_with_uk_balance(
    scripted_planner, monkeypatch
):
    """A300: US stock -> 14d coverage -> UK switch -> average_age -> US switch drops old warehouse."""
    from datetime import date
    from app.domains.inventory import operations as inv_ops

    _, prompts = scripted_planner
    inv_calls: list[dict] = []
    orig_balances = inv_ops.balances

    def balances_with_uk_a300(db, user, sku_code=None, warehouse_id=None, *, today=None, window=7, store_id=None, **kw):
        inv_calls.append(dict(sku_code=sku_code, warehouse_id=warehouse_id, store_id=store_id, window=window))
        if sku_code == "SKU-A300" and (
            warehouse_id == "wh-fba-uk" or (store_id == "store-amz-uk" and warehouse_id is None)
        ):
            uk_row = {
                "id": "inv-a300-uk-demo",
                "sku_id": "sku-a300",
                "sku_code": "SKU-A300",
                "sku_title": "反光防爆冲伸缩宠物牵引绳-5米",
                "warehouse_id": "wh-fba-uk",
                "warehouse_code": "FBA-UK-BHX4",
                "warehouse_name": "Amazon FBA 英国仓（模拟）",
                "warehouse_type": "fba_uk",
                "stock_pool": "B_FBA",
                "on_hand": 26,
                "reserved": 2,
                "inspection_hold": 0,
                "inbound": 10,
                "damaged": 0,
                "available": 24,
                "available_formula": inv_ops.FORMULA,
                "avg_age_days": 15.0,
                "age_bucket": "0-30",
                "inbound_eta": "2026-12-20",
                "recent_daily_sales": 2.0,
                "cover_days": 12.0,
                "sales_window_days": window,
                "sales_through": "2026-12-10",
                "demand_qty": 2 * window,
                "demand_issues": [],
            }
            return date(2026, 12, 10), [uk_row]
        return orig_balances(
            db, user, sku_code, warehouse_id, today=today, window=window, store_id=store_id, **kw
        )

    monkeypatch.setattr(inv_ops, "balances", balances_with_uk_a300)

    # Turn 1: initial US warehouse balance (AVAILABLE)
    t1 = ask("查 SKU-A300 在美西仓的库存", sid="v3-a300-uk")
    assert t1["answer_status"] == "answered"
    assert t1["record_list"]["items"][0]["stock"]["active_metric"] == StockMetric.AVAILABLE.value

    # Turn 2: follow up with 14-day coverage metric
    t2 = ask("它按近 14 天销量还够卖几天？", sid="v3-a300-uk")
    assert t2["answer_status"] == "answered" and t2["model_audit"]["calls"] == 0
    assert t2["record_list"]["items"][0]["stock"]["active_metric"] == StockMetric.COVERAGE_DAYS.value
    assert t2["record_list"]["items"][0]["stock"]["window"] == 14
    assert inv_calls[-1]["warehouse_id"] == "wh-fba-us" and inv_calls[-1]["window"] == 14

    # Turn 3: switch to UK -> inherits COVERAGE_DAYS + 14d window, drops wh-fba-us, leads with UK 12.0d cover.
    t3 = ask("换英国呢？", sid="v3-a300-uk")
    assert t3["answer_status"] == "answered" and t3["model_audit"]["calls"] == 0
    assert inv_calls[-1]["store_id"] == "store-amz-uk"
    assert inv_calls[-1]["warehouse_id"] is None
    assert inv_calls[-1]["window"] == 14
    assert "FBA-US-ONT8" not in str(t3)
    assert "FBA-UK-BHX4" in str(t3)
    assert "12.0 天" in t3["summary"] and t3["record_list"]["heading"].startswith("FBA 现货预计还能卖 12.0 天")
    assert t3["record_list"]["items"][0]["stock"]["active_metric"] == StockMetric.COVERAGE_DAYS.value
    assert t3["record_list"]["items"][0]["stock"]["window"] == 14
    assert any(
        s["node"] == "resolve_stock_context" and "coverage_days" in s["summary"] and "14d" in s["summary"]
        for s in t3["graph_trace"]
    )

    # Turn 4: switch metric to AVERAGE_AGE -> drops 14d coverage window and shows UK avg age.
    t4 = ask("它的平均库龄呢？", sid="v3-a300-uk")
    assert t4["answer_status"] == "answered" and t4["model_audit"]["calls"] == 0
    assert inv_calls[-1]["warehouse_id"] == "wh-fba-uk" and inv_calls[-1]["window"] == 7
    assert t4["record_list"]["items"][0]["stock"]["active_metric"] == StockMetric.AVERAGE_AGE.value
    assert t4["record_list"]["items"][0]["stock"]["age"] == 15.0
    assert t4["record_list"]["heading"].startswith("平均库龄 15.0 天")

    # Turn 5: switch back to US -> inherits AVERAGE_AGE, drops wh-fba-uk, queries US store cleanly.
    t5 = ask("换美国呢？", sid="v3-a300-uk")
    assert t5["answer_status"] == "answered" and t5["model_audit"]["calls"] == 0
    assert inv_calls[-1]["store_id"] == "store-amz-us"
    assert inv_calls[-1]["warehouse_id"] is None
    assert inv_calls[-1]["window"] == 7
    assert "FBA-UK-BHX4" not in str(t5) and "FBA-US-ONT8" in str(t5)
    assert t5["record_list"]["items"][0]["stock"]["active_metric"] == StockMetric.AVERAGE_AGE.value
    assert t5["record_list"]["items"][0]["stock"]["age"] == 21
    assert t5["record_list"]["heading"].startswith("平均库龄")
    assert not prompts


def test_v3_inbound_sku_switch_and_window_conflict_clarification(scripted_planner):
    _, prompts = scripted_planner

    # Inbound metric survives explicit SKU switch while old window/SKU are invalidated cleanly.
    ask("查 SKU-A100 在美西仓的库存", sid="v3-inbound")
    t_in = ask("它在途多少件？", sid="v3-inbound")
    assert t_in["answer_status"] == "answered"
    assert t_in["record_list"]["items"][0]["stock"]["active_metric"] == StockMetric.INBOUND.value
    assert t_in["record_list"]["heading"].startswith("在途")

    t_switch = ask("换 A200 呢？", sid="v3-inbound")
    assert t_switch["answer_status"] == "answered" and t_switch["model_audit"]["calls"] == 0
    assert t_switch["record_list"]["items"][0]["ref_id"] == "SKU-A200"
    assert t_switch["record_list"]["items"][0]["stock"]["active_metric"] == StockMetric.INBOUND.value
    assert t_switch["record_list"]["heading"].startswith("在途")

    # Conflicting page vs question window or unsupported window clarifies with 0 model calls.
    conflict = ask("它按近 30 天销量还够卖几天？", sid="v3-inbound", sales_window_days=14)
    assert conflict["answer_status"] == "clarify" and "7、14 或 30 天" in conflict["summary"]
    assert not conflict["evidence"]

    unsupported = ask("查 SKU-A100 美西仓按近 21 天销量还够卖几天？", sid="v3-window-21")
    assert unsupported["answer_status"] == "clarify" and "7、14 或 30 天" in unsupported["summary"]
    assert not unsupported["evidence"]
    assert not prompts


def test_v3_domestic_stock_pool_and_inspection_structured_observations(scripted_planner):
    actions, prompts = scripted_planner

    # 1. Domestic SZ-CN preserves stock_pool="A_LOCAL" so observations project "现货覆盖不适用" (not "未知").
    actions.extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "stock", "quote": "查深圳仓 SKU-A100 库存"},
                    {"id": 2, "tool": "todos", "quote": "待办", "after": [1]},
                ],
                "next": 1,
            },
            {"tool": "next", "next": 2},
            {"tool": "finish"},
        ]
    )
    res_local = ask("查深圳仓 SKU-A100 库存并看待办", sid="v3-local-pool", actor="wh_wang")
    assert res_local["answer_status"] == "answered"
    local_obs = prompts[1]["observations"][0]["facts"]
    assert any(
        "SZ-CN" in line and "现货覆盖不适用" in line and "待检 2 件" in line
        for line in local_obs.values()
    )

    # 2. Inspection tool populates structured stock_levels (待检/次品/预留) and projects non-empty facts in multi-step.
    actions.clear()
    prompts.clear()
    actions.extend([{"tool": "inspection", "part": 0}, {"tool": "todos", "part": 1}, {"tool": "finish"}])
    res_insp = ask("查深圳仓待检库存，再看我的待办", sid="v3-inspection", actor="admin")
    assert res_insp["route"] == "multi_read" and len(res_insp["copilot_parts"]) == 2
    insp_facts = prompts[1]["observations"][0]["facts"]
    assert insp_facts
    assert any("待检" in line and "次品" in line and "预留" in line for line in insp_facts.values())
    assert "stock_levels" not in str(res_insp)

    # 3. Single inspection turn followed by "哪些还有次品或预留？" stays on inspection scope and preserves wh-sz-cn.
    actions.clear()
    prompts.clear()
    actions.extend([{"tool": "inspection"}, {"tool": "finish"}])
    t_insp = ask("查深圳仓待检库存", sid="v3-insp-follow", actor="admin")
    assert t_insp["answer_status"] == "answered" and "SZ-CN" in t_insp["summary"]

    actions.extend([{"tool": "inspection"}, {"tool": "finish"}])
    t_follow = ask("哪些还有次品或预留？", sid="v3-insp-follow", actor="admin")
    assert t_follow["answer_status"] == "answered"
    assert "SZ-CN" in t_follow["summary"] and "FBA-US-ONT8" not in str(t_follow)
    follow_obs = prompts[-1]["observations"][0]["facts"]
    assert any("SZ-CN" in line and "次品 1 件" in line and "预留 0 件" in line for line in follow_obs.values())


def test_v3_no_duplicate_stock_context_resolution_in_single_request(scripted_planner, monkeypatch):
    actions, _ = scripted_planner
    calls = 0
    orig_resolve = context_builder.resolve_stock_request

    def counted_resolve(**kwargs):
        nonlocal calls
        calls += 1
        return orig_resolve(**kwargs)

    monkeypatch.setattr(orchestrator, "resolve_stock_request", counted_resolve)

    # Cold-start bare reference defers to planner stock guard without resolving a second time.
    actions.append({"tool": "stock"})
    res = ask("查一下这个商品的库存", sid="v3-resolve-once")
    assert res["answer_status"] == "clarify" and not res.get("record_list")
    assert calls == 1

    # Normal non-stock multi-step request also invokes resolve_stock_request at most once.
    calls = 0
    actions.extend([{"tool": "todos"}, {"tool": "finish"}])
    res2 = ask("查一下有哪些待办", sid="v3-resolve-once-todos")
    assert res2["answer_status"] == "answered"
    assert calls == 1


# ---------------------------------------------------------------------------
# V3.0 Round 3 E2E regressions (real tool args, multi-goal, budget, audit)
# ---------------------------------------------------------------------------


def test_r3_e2e_stock_14d_coverage_window_reaches_inventory_tool_and_flips_branch(scripted_planner, monkeypatch):
    """Available=10, 7d sales=7 (cover=10d) vs 14d sales=28 (cover=5d): 14d MUST trigger restock."""
    from datetime import date
    from app.domains.inventory import operations as inv_ops

    actions, _ = scripted_planner
    inv_windows: list[int] = []
    tool_order: list[str] = []
    orig_balances = inv_ops.balances

    def balances_7d_vs_14d(db, user, sku_code=None, warehouse_id=None, *, today=None, window=7, store_id=None, **kw):
        inv_windows.append(window)
        tool_order.append(f"inventory:{window}d")
        if sku_code == "SKU-A100" and warehouse_id == "wh-fba-us":
            qty = 28 if window == 14 else 7
            daily = round(qty / window, 2)
            cover = round(10 / (qty / window), 1)
            row = {
                "id": "inv-a100-fba",
                "sku_id": "sku-a100",
                "sku_code": "SKU-A100",
                "sku_title": "桌面双层金属收纳架-黑色",
                "warehouse_id": "wh-fba-us",
                "warehouse_code": "FBA-US-ONT8",
                "warehouse_name": "Amazon FBA 美西仓（模拟）",
                "warehouse_type": "fba_us",
                "stock_pool": "B_FBA",
                "on_hand": 14,
                "reserved": 4,
                "inspection_hold": 0,
                "inbound": 0,
                "damaged": 0,
                "available": 10,
                "available_formula": inv_ops.FORMULA,
                "avg_age_days": 18,
                "age_bucket": "0-30",
                "inbound_eta": None,
                "recent_daily_sales": daily,
                "cover_days": cover,
                "sales_window_days": window,
                "sales_through": "2026-12-10",
                "demand_qty": qty,
                "demand_issues": [],
            }
            return date(2026, 12, 10), [row]
        return orig_balances(
            db, user, sku_code, warehouse_id, today=today, window=window, store_id=store_id, **kw
        )

    monkeypatch.setattr(inv_ops, "balances", balances_7d_vs_14d)

    from app.ai.registry import tool_registry

    orig_invoke = tool_registry.invoke

    def traced_invoke(name, db, user, **kwargs):
        if name == "get_replenishment_calculation":
            tool_order.append("restock")
        return orig_invoke(name, db=db, user=user, **kwargs)

    monkeypatch.setattr(tool_registry, "invoke", traced_invoke)

    q = "查A100美西仓按近14天销量计算的库存覆盖，如果不足7天就测算补货。"
    actions.append(
        {
            "tool": "plan",
            "tasks": [
                {"id": 1, "tool": "stock", "quote": "A100美西仓按近14天销量计算的库存覆盖"},
                {"id": 2, "tool": "restock", "quote": "测算补货", "gate": 1},
            ],
            "next": 1,
        }
    )
    res = ask(q, sid="r3-14d-cover")
    assert res["answer_status"] == "answered"
    assert not res["draft_ref"]
    assert inv_windows == [14]
    assert tool_order == ["inventory:14d", "restock"]
    assert res["copilot_plan"][0]["condition"]["matched"] is True
    assert [step["status"] for step in res["copilot_plan"]] == ["answered", "answered"]

    # Direct phrasing variants ("算", "过去两周") resolve cleanly with 0 model calls via Window B's
    # resolve_stock_request + parse_stock_window; unsupported 21d clarifies with 0 inventory reads.
    inv_windows.clear()
    actions.clear()
    direct_14 = ask("查 A100 美西仓按近 14 天销量算的库存覆盖", sid="r3-direct-14d")
    assert direct_14["answer_status"] == "answered" and direct_14["model_audit"]["calls"] == 0
    assert inv_windows == [14] and "5.0" in direct_14["summary"]
    assert direct_14["record_list"]["items"][0]["stock"]["window_source"] == "question"

    inv_windows.clear()
    bad_21 = ask("查 A100 美西仓按近 21 天销量算的库存覆盖", sid="r3-direct-21d")
    assert bad_21["answer_status"] == "clarify" and bad_21["model_audit"]["calls"] == 0
    assert inv_windows == []

    # Three distinct time roles in one conditional query: stock=14d, threshold=7d, else-sales=30d.
    inv_windows.clear()
    tool_order.clear()
    actions.clear()
    q_three = "查 A100 美西仓按近 14 天销量计算的库存覆盖，如果不足 7 天就测算补货，否则查近 30 天销量。"
    actions.append(
        {
            "tool": "plan",
            "tasks": [
                {"id": 1, "tool": "stock", "quote": "A100 美西仓按近 14 天销量计算的库存覆盖"},
                {"id": 2, "tool": "restock", "quote": "测算补货", "gate": 1},
                {"id": 3, "tool": "sales", "quote": "查近 30 天销量", "gate": 1},
            ],
            "next": 1,
        }
    )
    res_three = ask(q_three, sid="r3-three-roles")
    assert res_three["answer_status"] == "answered" and not res_three["draft_ref"]
    assert inv_windows == [14] and tool_order == ["inventory:14d", "restock"]
    assert [step["status"] for step in res_three["copilot_plan"]] == ["answered", "answered", "skipped"]


def test_r3_e2e_restock_unsupported_14d_target_clarifies_without_running_30d(scripted_planner, monkeypatch):
    from app.ai.registry import tool_registry

    actions, _ = scripted_planner
    restock_calls = []
    orig_invoke = tool_registry.invoke

    def spy_invoke(name, db, user, **kwargs):
        if name == "get_replenishment_calculation":
            restock_calls.append(kwargs)
        return orig_invoke(name, db=db, user=user, **kwargs)

    monkeypatch.setattr(tool_registry, "invoke", spy_invoke)

    q = "查A100美西仓库存，如果覆盖不足7天，就测算14天的补货量。"
    actions.append(
        {
            "tool": "plan",
            "tasks": [
                {"id": 1, "tool": "stock", "quote": "A100美西仓库存"},
                {"id": 2, "tool": "restock", "quote": "测算14天的补货量", "gate": 1},
            ],
            "next": 1,
        }
    )
    res = ask(q, sid="r3-restock-14d")
    assert restock_calls == []
    assert res["answer_status"] == "partial"
    assert res["copilot_plan"][0]["status"] == "answered"
    assert res["copilot_plan"][1]["status"] == "blocked"
    assert "30 天" in res["copilot_plan"][1]["note"]
    assert "停止原因=completed" not in str(res["graph_trace"])


def test_r3_e2e_same_branch_two_sales_windows_partial_and_replan(scripted_planner, monkeypatch):
    from app.ai.registry import tool_registry

    actions, prompts = scripted_planner
    sales_days: list[int] = []
    orig_invoke = tool_registry.invoke

    def spy_invoke(name, db, user, **kwargs):
        if name == "get_sku_sales_metrics":
            sales_days.append(kwargs.get("days"))
        return orig_invoke(name, db=db, user=user, **kwargs)

    monkeypatch.setattr(tool_registry, "invoke", spy_invoke)

    q = "查A100美西仓库存，如果覆盖不足7天，就查近7天销量和近14天销量。"
    partial_plan = {
        "tool": "plan",
        "tasks": [
            {"id": 1, "tool": "stock", "quote": "A100美西仓库存"},
            {"id": 2, "tool": "sales", "quote": "查近7天销量", "gate": 1},
        ],
        "next": 1,
    }

    # Case A: model omits 14d sales and returns finish -> MUST return partial with 14d missing!
    actions.extend([partial_plan, {"tool": "next", "next": 2}, {"tool": "finish"}])
    res_partial = ask(q, sid="r3-two-sales-partial")
    assert sales_days == [7]
    assert res_partial["answer_status"] == "partial"
    assert any("14" in item for item in res_partial["missing_items"])
    assert any(s["node"] == "harness_summary" and "partial_completed" in s["summary"] for s in res_partial["graph_trace"])

    # Case B: model replans 14d sales -> 7d is NOT re-run; 14d executes with real days=14 -> answered.
    sales_days.clear()
    prompts.clear()
    actions.extend(
        [
            partial_plan,
            {"tool": "next", "next": 2},
            {"tool": "replan", "tasks": [{"id": 3, "tool": "sales", "quote": "近14天销量", "gate": 1}], "next": 3},
            {"tool": "finish"},
        ]
    )
    res_full = ask(q, sid="r3-two-sales-full")
    assert sales_days == [7, 14]
    assert res_full["answer_status"] == "answered"
    assert any(s["node"] == "harness_summary" and "停止原因=completed" in s["summary"] for s in res_full["graph_trace"])


def test_r3_e2e_budget_propagates_to_comparison_confirm_all_and_decision_review(scripted_planner, monkeypatch):
    from app.ai.graphs import copilot_graph
    from app.ai.runtime import ExecutionBudget

    actions, _ = scripted_planner

    # Case A: multi-SKU comparison — item 1 exhausts root budget -> item 2 and review never start.
    now = [100.0]
    monkeypatch.setattr(
        orchestrator,
        "_create_budget",
        lambda: ExecutionBudget(seconds=5.0, max_reads=6, clock=lambda: now[0]),
    )
    seen_skus: list[str] = []
    orig_execute = copilot_graph._execute

    def slow_first_compare(db, user, params, selection=None):
        q_text = params.get("question", "")
        seen_skus.append(q_text)
        res = orig_execute(db, user, params, selection)
        now[0] = 106.0  # exhaust root budget after item 1 completes
        return res

    monkeypatch.setattr(copilot_graph, "_execute", slow_first_compare)
    review_called = False

    def fail_review(*args, **kwargs):
        nonlocal review_called
        review_called = True
        pytest.fail("expired budget must not start decision review")

    monkeypatch.setattr(orchestrator.answer_modes, "review", fail_review)

    comp = ask("对比美国站 A100 和 A300 近7天的广告效率与库存覆盖天数", sid="r3-comp-budget")
    assert len(seen_skus) == 1 and "A100" in seen_skus[0]
    assert not review_called
    assert comp["answer_status"] == "partial"
    assert any("A300" in m for m in comp["missing_items"])
    assert any(s["node"] == "harness_summary" and "time_budget" in s["summary"] for s in comp["graph_trace"])

    # Case B: confirm "全部都查" — item 1 exhausts root budget -> item 2 never starts.
    monkeypatch.setattr(copilot_graph, "_execute", orig_execute)
    now2 = [200.0]
    monkeypatch.setattr(
        orchestrator,
        "_create_budget",
        lambda: ExecutionBudget(seconds=5.0, max_reads=6, clock=lambda: now2[0]),
    )
    actions.append({"tool": "chat", "answer": "可以查库存或待办。", "offers": ["stock", "todos"]})
    offer_res = ask("能帮我看看吗？", sid="r3-confirm-budget")
    assert offer_res["follow_up_questions"]

    confirm_execs: list[str] = []

    def slow_first_confirm(db, user, params, selection=None):
        confirm_execs.append(params.get("question", ""))
        res = orig_execute(db, user, params, selection)
        now2[0] = 206.0
        return res

    monkeypatch.setattr(copilot_graph, "_execute", slow_first_confirm)
    confirmed = ask("全部都查", sid="r3-confirm-budget")
    assert len(confirm_execs) == 1
    assert confirmed["answer_status"] == "partial"
    assert confirmed["missing_items"]
    assert any(s["node"] == "harness_summary" and "time_budget" in s["summary"] for s in confirmed["graph_trace"])

    # Case C: budget expires right before decision review -> review model never called, facts preserved.
    now3 = [300.0]
    monkeypatch.setattr(
        orchestrator,
        "_create_budget",
        lambda: ExecutionBudget(seconds=5.0, max_reads=6, clock=lambda: now3[0]),
    )

    def slow_diag(db, user, params, selection=None):
        res = orig_execute(db, user, params, selection)
        now3[0] = 306.0
        return res

    monkeypatch.setattr(copilot_graph, "_execute", slow_diag)
    monkeypatch.setattr(orchestrator.answer_modes, "needs_review", lambda *a, **kw: True)
    monkeypatch.setattr(orchestrator.answer_modes, "review", fail_review)
    actions.clear()
    actions.extend([{"tool": "stock"}, {"tool": "finish"}])
    diag_res = ask("帮我诊断一下 SKU-A100 美西仓库存风险", sid="r3-review-budget")
    assert diag_res["answer_status"] == "answered"
    assert not review_called
    assert any(
        s["node"] == "decision_review" and s["status"] == "fallback" and "执行预算" in s["summary"]
        for s in diag_res["graph_trace"]
    )


def test_r3_e2e_audit_distinguishes_zero_tool_clarify_multi_tool_and_fallback(scripted_planner, monkeypatch):
    from app.ai.copilot import answer_modes as am

    actions, _ = scripted_planner

    # Control 1: clarify inside execute with 0 real business tool invocations.
    actions.append({"tool": "stock"})
    clarify_res = ask("帮我核查 SKU-Z999 在美西仓的库存情况", sid="r3-audit-zero")
    assert clarify_res["answer_status"] == "clarify"
    assert any(
        s["node"] == "harness_summary" and "读取尝试 1 次，实际业务工具调用 0 次" in s["summary"]
        for s in clarify_res["graph_trace"]
    )

    # Control 2: single execute invoking 2 real domain tools (inventory + ads) -> read_attempts=1, tool_calls=2.
    monkeypatch.setattr(am, "needs_review", lambda *a, **kw: False)
    actions.extend([{"tool": "stock"}, {"tool": "finish"}])
    multi_res = ask("核对美国站 SKU-A100 广告 ACOS 与美西仓库存", sid="r3-audit-multi")
    assert multi_res["answer_status"] == "answered"
    assert any(
        s["node"] == "harness_summary" and "读取尝试 1 次，实际业务工具调用 2 次" in s["summary"]
        for s in multi_res["graph_trace"]
    )

    # Control 3: model unavailable -> fallback executes real inventory tool -> read_attempts=1, tool_calls=1.
    actions.append(None)
    fallback_res = ask("查一下 SKU-A100 在美西仓的滞销或断货风险", sid="r3-audit-fallback")
    assert fallback_res["answer_status"] == "answered"
    assert any(
        s["node"] == "harness_summary" and "读取尝试 1 次，实际业务工具调用 1 次" in s["summary"]
        for s in fallback_res["graph_trace"]
    )


def test_r3_e2e_independent_new_question_not_blocked_by_multitask_history_and_window_source(scripted_planner):
    """Complete new stock question ignores unrelated multi-task history; explicit 7d page source survives."""
    actions, _ = scripted_planner

    # Turn 1: multi-task plan in session.
    actions.extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "stock", "quote": "A100美西仓库存"},
                    {"id": 2, "tool": "todos", "quote": "我的待办"},
                ],
                "next": 1,
            },
            {"tool": "next", "next": 2},
            {"tool": "finish"},
        ]
    )
    t1 = ask("查A100美西仓库存，再查我的待办", sid="r3-indep-new")
    assert t1["answer_status"] == "answered" and len(t1["copilot_plan"]) == 2

    # Turn 2: complete new question MUST NOT be blocked by Turn 1's multi-task history.
    t2 = ask("查 SKU-A300 美西仓按近 14 天销量还够卖几天？", sid="r3-indep-new")
    assert t2["answer_status"] == "answered" and t2["model_audit"]["calls"] == 0
    assert t2["record_list"]["items"][0]["ref_id"] == "SKU-A300"
    assert t2["record_list"]["items"][0]["stock"]["window"] == 14
    assert t2["record_list"]["items"][0]["stock"]["window_source"] == "question"

    # Explicit page 7d vs default 7d are distinguished via CopilotStock.window_source.
    t_page7 = ask("查 SKU-A300 美西仓还够卖几天？", sid="r3-page-7d", sales_window_days=7)
    assert t_page7["answer_status"] == "answered" and t_page7["model_audit"]["calls"] == 0
    assert t_page7["record_list"]["items"][0]["stock"]["window"] == 7
    assert t_page7["record_list"]["items"][0]["stock"]["window_source"] == "page"

    t_def7 = ask("查 SKU-A300 美西仓还够卖几天？", sid="r3-default-7d")
    assert t_def7["answer_status"] == "answered" and t_def7["model_audit"]["calls"] == 0
    assert t_def7["record_list"]["items"][0]["stock"]["window"] == 7
    assert t_def7["record_list"]["items"][0]["stock"]["window_source"] == "default"


def test_r3_e2e_inspection_followup_keeps_prior_pairs_and_excludes_zero_hold_a200(scripted_planner):
    """'只看有待检库存的商品' excludes A200 (hold=0, damaged=2, reserved=6); follow-up must NOT add A200."""
    actions, _ = scripted_planner

    # Turn 1: filter only items with inspection_hold > 0 -> SZ-CN · SKU-A100 only (excludes A200).
    actions.extend([{"tool": "inspection"}, {"tool": "finish"}])
    t1 = ask("只看有待检库存的商品", sid="r3-insp-pairs", actor="admin")
    assert t1["answer_status"] == "answered"
    assert "SKU-A100" in t1["summary"] and "SKU-A200" not in str(t1)

    # Turn 2: follow-up within the fixed inspection result set keeps SZ-CN · SKU-A100 and excludes A200.
    actions.extend([{"tool": "inspection"}, {"tool": "finish"}])
    t2 = ask("其中哪些还有次品？", sid="r3-insp-pairs", actor="admin")
    assert t2["answer_status"] == "answered"
    assert "SKU-A100" in t2["summary"] and "SKU-A200" not in str(t2)

    # Turn 3: damaged AND reserved inside the fixed set -> A100 has reserved=0, A200 must NEVER be pulled in!
    actions.extend([{"tool": "inspection"}, {"tool": "finish"}])
    t3 = ask("哪些商品还有次品和预留？", sid="r3-insp-pairs", actor="admin")
    assert t3["answer_status"] == "answered"
    assert "SKU-A200" not in str(t3)
    assert "未找到符合条件的分仓库存" in t3["summary"]


def test_r3_e2e_per_warehouse_cutoff_date_and_window_preserved_in_observations(scripted_planner, monkeypatch):
    """Per-warehouse sales_through and sales_window_days survive into planner observations independently."""
    from datetime import date
    from app.domains.inventory import operations as inv_ops

    actions, prompts = scripted_planner
    orig_balances = inv_ops.balances

    def balances_two_cutoffs(db, user, sku_code=None, warehouse_id=None, *, today=None, window=7, store_id=None, **kw):
        if sku_code == "SKU-A300" and warehouse_id is None:
            us_row = {
                "id": "inv-a300-fba",
                "sku_id": "sku-a300",
                "sku_code": "SKU-A300",
                "sku_title": "反光防爆冲伸缩宠物牵引绳-5米",
                "warehouse_id": "wh-fba-us",
                "warehouse_code": "FBA-US-ONT8",
                "warehouse_name": "Amazon FBA 美西仓（模拟）",
                "warehouse_type": "fba_us",
                "stock_pool": "B_FBA",
                "on_hand": 68,
                "reserved": 6,
                "inspection_hold": 0,
                "inbound": 80,
                "damaged": 0,
                "available": 62,
                "available_formula": inv_ops.FORMULA,
                "avg_age_days": 21,
                "age_bucket": "0-30",
                "inbound_eta": "2026-12-15",
                "recent_daily_sales": 6.0,
                "cover_days": 10.3,
                "sales_window_days": window,
                "sales_through": "2026-12-09",
                "demand_qty": 6 * window,
                "demand_issues": [],
            }
            uk_row = {
                **us_row,
                "id": "inv-a300-uk",
                "warehouse_id": "wh-fba-uk",
                "warehouse_code": "FBA-UK-BHX4",
                "warehouse_name": "Amazon FBA 英国仓（模拟）",
                "warehouse_type": "fba_uk",
                "available": 24,
                "recent_daily_sales": 2.0,
                "cover_days": 12.0,
                "sales_window_days": window,
                "sales_through": "2026-12-10",
                "demand_qty": 2 * window,
            }
            return date(2026, 12, 9), [us_row, uk_row]
        return orig_balances(
            db, user, sku_code, warehouse_id, today=today, window=window, store_id=store_id, **kw
        )

    monkeypatch.setattr(inv_ops, "balances", balances_two_cutoffs)

    actions.extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "stock", "quote": "查 SKU-A300 按近 14 天销量计算的库存覆盖"},
                    {"id": 2, "tool": "todos", "quote": "我的待办", "after": [1]},
                ],
                "next": 1,
            },
            {"tool": "next", "next": 2},
            {"tool": "finish"},
        ]
    )
    res = ask("查 SKU-A300 按近 14 天销量计算的库存覆盖，再查我的待办", sid="r3-per-wh-cutoff")
    assert res["answer_status"] == "answered"
    obs_lines = list(prompts[1]["observations"][0]["facts"].values())
    assert any("FBA-US-ONT8" in line and "销量窗口 14 天，销量截至 2026-12-09" in line for line in obs_lines)
    assert any("FBA-UK-BHX4" in line and "销量窗口 14 天，销量截至 2026-12-10" in line for line in obs_lines)
    assert "stock_levels" not in str(res)


# ---------------------------------------------------------------------------
# Round 4 end-to-end regressions (#01-#05, #12-#15, #17, #20-#24)
# ---------------------------------------------------------------------------


def test_r4_e2e_01_to_04_mix_14d_sales_restock_and_three_14d_targets(scripted_planner, monkeypatch):
    from app.ai.registry import tool_registry

    actions, _ = scripted_planner
    restock_calls: list[dict] = []
    sales_calls: list[dict] = []
    orig_invoke = tool_registry.invoke

    def spy_invoke(name, **kwargs):
        if name == "get_replenishment_calculation":
            restock_calls.append(dict(kwargs))
        elif name == "get_sku_sales_metrics":
            sales_calls.append(dict(kwargs))
        return orig_invoke(name, **kwargs)

    monkeypatch.setattr(tool_registry, "invoke", spy_invoke)

    # #01: "查近14天销量并测算补货" — BOTH 14d sales AND default 30d/7d restock succeed!
    q_mix = "查 SKU-A100 美西仓库存，如果覆盖不足 7 天就查近 14 天销量并测算补货。"
    actions.extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "stock", "quote": "SKU-A100 美西仓库存"},
                    {"id": 2, "tool": "sales", "quote": "查近 14 天销量", "gate": 1},
                    {"id": 3, "tool": "restock", "quote": "测算补货", "gate": 1},
                ],
                "next": 1,
            },
            {"tool": "next", "next": 2},
            {"tool": "next", "next": 3},
            {"tool": "finish"},
        ]
    )
    res_mix = ask(q_mix, sid="r4-mix-14-restock")
    assert res_mix["answer_status"] == "answered"
    assert len(sales_calls) == 1 and sales_calls[0].get("days") == 14
    assert len(restock_calls) == 1

    # #02, #03, #04: all three unsupported 14d restock targets MUST clarify/partial with 0 restock calls.
    restock_calls.clear()
    cases = [
        ("r4-t02", "测算14天的补货量", "测算14天的补货量"),
        ("r4-t03", "测算补货，目标是14天", "测算补货"),
        ("r4-t04", "测算补货，目标覆盖天数为14天", "测算补货"),
    ]
    for sid, branch_text, quote in cases:
        actions.clear()
        actions.extend(
            [
                {
                    "tool": "plan",
                    "tasks": [
                        {"id": 1, "tool": "stock", "quote": "SKU-A100 美西仓库存"},
                        {"id": 2, "tool": "restock", "quote": quote, "gate": 1},
                    ],
                    "next": 1,
                },
                {"tool": "next", "next": 2},
                {"tool": "finish"},
            ]
        )
        res_t = ask(f"查 SKU-A100 美西仓库存，如果覆盖不足 7 天就{branch_text}。", sid=sid)
        assert res_t["answer_status"] in {"partial", "clarify"}
        assert not restock_calls, f"{sid} must never call get_replenishment_calculation"
        assert "30 天" in res_t["summary"] or any("30 天" in note for note in res_t.get("limitations", []))
        assert not any("库存覆盖" in item for item in res_t.get("missing_items", []))


def test_r4_e2e_05_multi_goal_sql_early_finish_marks_partial(scripted_planner, monkeypatch):
    actions, _ = scripted_planner
    monkeypatch.setattr(
        orchestrator.nl2sql,
        "generate_sql",
        lambda q, v: (
            "SELECT sku, SUM(quantity) FROM sales GROUP BY sku ORDER BY SUM(quantity) DESC LIMIT 3",
            "mock:local-test",
        ),
    )
    q = "美国站近 7 天按 SKU 汇总销量，取前 3 名；美国站近 7 天按 SKU 汇总广告花费，取前 3 名"
    actions.extend(
        [
            {
                "tool": "plan",
                "tasks": [
                    {"id": 1, "tool": "sql", "quote": "美国站近 7 天按 SKU 汇总销量，取前 3 名"},
                ],
                "next": 1,
            },
            {"tool": "finish"},
        ]
    )
    res = ask(q, sid="r4-multi-sql")
    assert res["answer_status"] == "partial"
    assert any("广告花费" in item for item in res["missing_items"])
    assert any(
        s["node"] == "harness_summary" and "partial_completed" in s["summary"]
        for s in res["graph_trace"]
    )


def test_r4_e2e_12_mid_tool_timeout_keeps_partial_not_answered(scripted_planner, monkeypatch):
    from app.ai.registry import tool_registry
    from app.ai.runtime import ExecutionBudget

    actions, _ = scripted_planner
    now = [100.0]
    monkeypatch.setattr(
        orchestrator,
        "_create_budget",
        lambda: ExecutionBudget(seconds=5.0, max_reads=6, clock=lambda: now[0]),
    )
    seen_tools: list[str] = []
    orig_invoke = tool_registry.invoke

    def slow_inventory(name, **kwargs):
        seen_tools.append(name)
        res = orig_invoke(name, **kwargs)
        if name == "get_sku_inventory":
            now[0] = 106.0  # expire budget right after first tool completes
        return res

    monkeypatch.setattr(tool_registry, "invoke", slow_inventory)
    actions.extend([{"tool": "stock"}, {"tool": "finish"}])

    res = ask("核对美国站 SKU-A100 广告 ACOS 与美西仓库存", sid="r4-mid-tool-timeout")
    assert seen_tools == ["get_sku_inventory"]
    assert res["answer_status"] == "partial"
    assert any("广告" in item for item in res["missing_items"])
    assert any("时间预算" in note for note in res["limitations"])
    assert any(
        s["node"] == "harness_summary" and "time_budget" in s["summary"]
        for s in res["graph_trace"]
    )


def test_r4_e2e_13_14_nl2sql_budget_blocks_retry_and_db_select(scripted_planner, monkeypatch):
    from sqlalchemy.orm import Session as OrmSession
    from app.ai.copilot import nl2sql
    from app.ai.runtime import ExecutionBudget

    # #13: budget expires during attempt 0 generating invalid SQL -> 0 retries, 0 DB SELECT.
    now1 = [100.0]
    monkeypatch.setattr(
        orchestrator,
        "_create_budget",
        lambda: ExecutionBudget(seconds=5.0, max_reads=6, clock=lambda: now1[0]),
    )
    gen_calls = 0

    def invalid_and_expire(system, user_prompt, **kwargs):
        nonlocal gen_calls
        gen_calls += 1
        now1[0] = 106.0
        return "SELECT * FROM users", "mock:local-test"

    monkeypatch.setattr(nl2sql, "invoke_qwen_text", invalid_and_expire)
    res_invalid = ask("SQL: 按仓库汇总可用库存", sid="r4-sql-exp-invalid")
    assert gen_calls == 1
    assert res_invalid["sql_result"] is None
    assert res_invalid["answer_status"] == "clarify"
    assert any(
        s["node"] == "harness_summary" and "time_budget" in s["summary"]
        for s in res_invalid["graph_trace"]
    )

    # #14: budget expires during attempt 0 generating valid SQL -> 0 DB SELECT executions.
    now2 = [200.0]
    monkeypatch.setattr(
        orchestrator,
        "_create_budget",
        lambda: ExecutionBudget(seconds=5.0, max_reads=6, clock=lambda: now2[0]),
    )
    gen_calls_2 = 0

    def valid_and_expire(system, user_prompt, **kwargs):
        nonlocal gen_calls_2
        gen_calls_2 += 1
        now2[0] = 206.0
        return "SELECT warehouse, SUM(available) FROM inventory GROUP BY warehouse", "mock:local-test"

    monkeypatch.setattr(nl2sql, "invoke_qwen_text", valid_and_expire)
    reader_selects = 0
    orig_execute = OrmSession.execute

    def spy_sql_execute(self, statement, *args, **kwargs):
        nonlocal reader_selects
        if getattr(self, "autoflush", True) is False and "inventory" in str(statement).lower():
            reader_selects += 1
        return orig_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(OrmSession, "execute", spy_sql_execute)
    res_valid = ask("SQL: 按仓库汇总可用库存", sid="r4-sql-exp-valid")
    assert gen_calls_2 == 1
    assert reader_selects == 0
    assert res_valid["sql_result"] is None
    assert res_valid["answer_status"] == "clarify"
    assert any(
        s["node"] == "harness_summary" and "time_budget" in s["summary"]
        for s in res_valid["graph_trace"]
    )


def test_r4_e2e_15_17_20_22_24_comparison_uk_consistency_sql_confirm_and_audit(scripted_planner, monkeypatch):
    from app.ai.copilot import answer_modes as am

    actions, _ = scripted_planner

    # #15: Normal 2-SKU comparison runs both A100 and A300 without single-SKU stock interception.
    comp_ok = ask("对比美国站 A100 和 A300 近7天的广告效率与库存覆盖天数", sid="r4-comp-normal")
    assert comp_ok["answer_status"] == "answered"
    assert len(comp_ok["copilot_parts"]) == 2
    assert "SKU-A100" in comp_ok["summary"] and "SKU-A300" in comp_ok["summary"]

    # #17: Direct "查英国站 A100 库存" matches US -> "换英国呢？" (no SZ-CN leak), explicit SZ-CN preserved.
    direct_uk = ask("查英国站 A100 库存", sid="r4-uk-direct")
    assert direct_uk["answer_status"] == "clarify"
    assert "没有刊登记录" in direct_uk["summary"]
    assert "SZ-CN" not in direct_uk["summary"]

    ask("查 A100 美西仓库存", sid="r4-uk-follow")
    follow_uk = ask("换英国呢？", sid="r4-uk-follow")
    assert follow_uk["answer_status"] == "clarify"
    assert "没有刊登记录" in follow_uk["summary"]
    assert "SZ-CN" not in follow_uk["summary"]

    explicit_sz = ask("查深圳仓 A100 库存", sid="r4-sz-explicit")
    assert explicit_sz["answer_status"] == "answered"
    assert "SZ-CN" in explicit_sz["summary"]

    # #20-#21: "SQL:" matches "SQL问数：" cleanly; raw SQL is rejected.
    monkeypatch.setattr(
        orchestrator.nl2sql,
        "generate_sql",
        lambda *_: ("SELECT warehouse, SUM(available) FROM inventory GROUP BY warehouse", "mock:local-test"),
    )
    r_short = ask("SQL: 按仓库汇总可用库存", sid="r4-sql-short")
    r_cn = ask("SQL问数：按仓库汇总可用库存", sid="r4-sql-cn")
    assert r_short["route"] == "nl2sql" and r_short["sql_result"]
    assert r_cn["route"] == "nl2sql" and r_cn["sql_result"]
    assert r_short["sql_result"]["rows"] == r_cn["sql_result"]["rows"]

    raw_sql = client.post(
        "/api/ai/chat",
        json={"question": "SQL: SELECT * FROM users", "session_id": "r4-sql-raw"},
        headers={"X-Demo-User": "admin"},
    )
    assert raw_sql.status_code == 400 and not raw_sql.json().get("sql_result")

    # #22-#23: "全部都查" without an active offer must never execute business tools.
    actions.append({"tool": "finish"})
    no_offer = ask("全部都查", sid="r4-no-offer")
    assert no_offer["route"] == "conversation" and not no_offer["evidence"]

    # #24: Single unified harness_summary refreshed at outermost run() exit after decision review.
    orig_review = am.review

    def fake_review(db, user, q, result, **kw):
        req = meter.active.get()
        if req is not None:
            step = req.reserve()
            req.record(step, "review-meter-check", 0, 5, "ok")
        result.answer_mode = "decision"
        result.graph_trace.append(
            orchestrator.GraphStepTrace(node="decision_review", summary="已执行经营建议复核")
        )
        return result

    monkeypatch.setattr(am, "needs_review", lambda *a, **kw: True)
    monkeypatch.setattr(am, "review", fake_review)
    actions.append({"tool": "stock"})
    reviewed = ask("SKU-A100 美西仓库存怎么样，值不值得优先补货？", sid="r4-unified-audit")
    harness_nodes = [s for s in reviewed["graph_trace"] if s["node"] == "harness_summary"]
    assert len(harness_nodes) == 1
    assert "读取尝试 1 次，实际业务工具调用 1 次" in harness_nodes[0]["summary"]
    review_calls = (reviewed.get("model_audit") or {}).get("calls", 0)
    assert review_calls >= 1 and f"模型调用 {review_calls} 次" in harness_nodes[0]["summary"]
    monkeypatch.setattr(am, "review", orig_review)


# ---------------------------------------------------------------------------
# Round 5 deterministic tests (zero mocked models; non-model boundaries only)
# Real Qwen end-to-end checks belong in bailian_demo acceptance runs.
# ---------------------------------------------------------------------------


def test_r5_e26_combine_merges_missing_items_and_dedupes_limitations():
    from app.ai.schemas import AIScenarioResponse

    p1 = AIScenarioResponse(
        scenario="global_copilot",
        agent_id="Agent 10",
        owner="core",
        route="erp_cross_domain",
        answer_status="answered",
        summary="【演示数据】A100 完成",
        data_as_of="2026-12-10",
        model_used="local-router",
        limitations=["归因销售额不等于利润。"],
    )
    p2 = AIScenarioResponse(
        scenario="global_copilot",
        agent_id="Agent 10",
        owner="core",
        route="erp_cross_domain",
        answer_status="partial",
        summary="【演示数据】A300 仅完成库存",
        data_as_of="2026-12-10",
        model_used="local-router",
        missing_items=["广告数据（时间预算耗尽未查询）"],
        limitations=["归因销售额不等于利润。", "已达到本轮时间预算，未启动剩余工具查询。"],
    )
    combined = orchestrator._combine([p1, p2])
    assert combined.answer_status == "partial"
    assert combined.missing_items == ["广告数据（时间预算耗尽未查询）"]
    assert combined.limitations == ["归因销售额不等于利润。", "已达到本轮时间预算，未启动剩余工具查询。"]


def test_r5_e25_tool_timeout_keeps_authorized_inventory_and_discards_on_scope_change(fresh_demo_db, monkeypatch):
    """Non-model fault injection at tool_registry.invoke boundary (no LLM involved)."""
    from dataclasses import replace
    from app.ai.graphs import copilot_graph
    from app.ai.registry import tool_registry
    from app.core.security import scheduled_user
    from app.db.session import SessionLocal

    with SessionLocal() as db:
        user = scheduled_user("u-admin", db)
        orig_fn = tool_registry._tools["get_ad_metrics"].fn

        def raise_timeout(**kw):
            raise TimeoutError("injected ad timeout")

        monkeypatch.setattr(tool_registry._tools["get_ad_metrics"], "fn", raise_timeout)
        res = copilot_graph._execute(
            db, user, {"question": "核对美国站 SKU-A100 广告 ACOS 与美西仓库存", "session_id": "r5-e25"}, ("stock", None)
        )
        assert res.answer_status == "partial"
        assert res.evidence
        assert any("广告" in item for item in res.missing_items)
        assert any("超时" in note for note in res.limitations)

        # Authorization revoked before returning partial state -> must deny and drop retained evidence.
        import app.core.security as sec_mod

        orig_sched = sec_mod.scheduled_user

        def revoke_on_ad(**kw):
            monkeypatch.setattr(sec_mod, "scheduled_user", lambda uid, _db: replace(orig_sched(uid, _db), allowed_store_ids=()))
            raise TimeoutError("injected ad timeout with scope change")

        monkeypatch.setattr(tool_registry._tools["get_ad_metrics"], "fn", revoke_on_ad)
        denied = copilot_graph._execute(
            db, user, {"question": "核对美国站 SKU-A100 广告 ACOS 与美西仓库存", "session_id": "r5-e25-deny"}, ("stock", None)
        )
        assert denied.answer_status == "denied" and not denied.evidence
        monkeypatch.setattr(tool_registry._tools["get_ad_metrics"], "fn", orig_fn)


def test_r5_e28_explicit_sql_respects_exhausted_read_budget(fresh_demo_db, monkeypatch):
    """Non-model budget boundary check: exhausted read_budget stops explicit SQL before generation/DB."""
    from app.ai.copilot import nl2sql
    from app.ai.runtime import ExecutionBudget

    budget = ExecutionBudget(max_reads=1)
    budget.consume_read()
    monkeypatch.setattr(orchestrator, "_create_budget", lambda: budget)

    def forbid_generate(*args, **kwargs):
        pytest.fail("exhausted read_budget must not invoke SQL generation")

    monkeypatch.setattr(nl2sql, "generate_sql", forbid_generate)
    res = ask("SQL: 按仓库汇总可用库存", sid="r5-e28-read-limit")
    assert res["sql_result"] is None
    assert res["answer_status"] == "clarify"
    assert any(s["node"] == "harness_summary" and "read_budget" in s["summary"] for s in res["graph_trace"])


def test_r5_e33_e34_comparison_and_confirm_recheck_scope_on_complete_and_budget_stop(fresh_demo_db, monkeypatch):
    """Non-model authorization-change hook test (same synthetic scope pattern as legacy test)."""
    from dataclasses import replace
    from app.ai.graphs import copilot_graph
    from app.ai.runtime import ExecutionBudget

    compare_q = "对比美国站 A100 和 A300 近7天的广告效率与库存覆盖天数"
    orig_load = orchestrator.scheduled_user
    orig_exec = copilot_graph._execute

    for path in ("complete", "budget_stop"):
        now = [10.0]
        state = {"completed": 0, "refreshed": 0}
        monkeypatch.setattr(
            orchestrator, "_create_budget", lambda n=now: ExecutionBudget(seconds=5.0, clock=lambda: n[0])
        )

        def scope_hook(uid, db, s=state):
            cur = orig_load(uid, db)
            if s["completed"]:
                s["refreshed"] += 1
                return replace(cur, allowed_store_ids=())
            return cur

        def exec_hook(*a, s=state, p=path, n=now, **kw):
            part = orig_exec(*a, **kw)
            s["completed"] += 1
            if p == "budget_stop":
                n[0] = 16.0
            return part

        monkeypatch.setattr(orchestrator, "scheduled_user", scope_hook)
        monkeypatch.setattr(copilot_graph, "_execute", exec_hook)
        res = client.post(
            "/api/ai/chat",
            headers={"X-Demo-User": "admin"},
            json={"question": compare_q, "session_id": f"r5-e33-{path}"},
        )
        assert state["completed"] >= 1 and state["refreshed"] > 0
        assert res.status_code == 403 or res.json().get("answer_status") == "denied"
        if res.status_code == 200:
            assert not res.json().get("evidence")

    # E34: _confirm also rechecks authorization before returning combined results on normal completion.
    monkeypatch.setattr(copilot_graph, "_execute", orig_exec)
    confirm_state = {"completed": 0, "refreshed": 0}

    def confirm_scope(uid, db):
        cur = orig_load(uid, db)
        if confirm_state["completed"]:
            confirm_state["refreshed"] += 1
            return replace(cur, allowed_store_ids=())
        return cur

    def confirm_exec(db, user, args, selection=None):
        confirm_state["completed"] += 1
        return orchestrator.intent.local("ok").model_copy(
            update={"answer_status": "answered", "success": True, "summary": "【演示数据】单项完成"}
        )

    monkeypatch.setattr(orchestrator, "scheduled_user", confirm_scope)
    monkeypatch.setattr(orchestrator.offers, "select", lambda q, *p: (["stock", "todos"], None))
    from app.db.session import SessionLocal

    with SessionLocal() as db:
        admin = orig_load("u-admin", db)
        with pytest.raises(PermissionError):
            orchestrator._confirm(
                db, admin, {"session_id": "r5-e34"}, confirm_exec, (["stock", "todos"], None), "全部都查"
            )
    assert confirm_state["completed"] == 1 and confirm_state["refreshed"] == 1
