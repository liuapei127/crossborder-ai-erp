"""Regression tests for the conversation audit. Real scoped demo tools, no remote transport."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from app.ai.copilot import intent, nl2sql
from app.ai.graphs.copilot_graph import run_agent_10
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import scheduled_user
from app.main import app
from app.models.entities import AIActionDraft, HandoffTodo
from fastapi.testclient import TestClient

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup(monkeypatch, fresh_demo_db):
    monkeypatch.setattr(settings, "copilot_demo_router", True)


def ask(q, actor="admin", session="audit"):
    res = client.post(
        "/api/ai/chat", headers={"X-Demo-User": actor}, json={"question": q, "session_id": session}
    )
    assert res.status_code == 200, res.text[:160]
    data = res.json()
    assert data["draft_ref"] is None
    return data


def test_todos_match_inbox_and_refresh_on_followup():
    with SessionLocal() as db:
        db.get(HandoffTodo, "todo-seed-01").is_read = True
        db.add(HandoffTodo(id="inspect", target_user_id="u-admin", title="采购巡检", ref_id="CHECK-01",
                           detail="5 个商品需关注，其中 3 个紧急。", target_module="procurement",
                           target_tab="risk", is_read=True))
        db.commit()
    data = ask("查下有哪些待办")
    summary = data["summary"]
    assert "2 条未处理" in summary and "0 条未读" in summary
    assert "采购巡检" in summary and "CHECK-01" in summary and "3 个紧急" in summary
    assert summary.count("RBAC-001") == 1 and "系统管理" in summary
    assert "EX-001" not in summary
    assert any("采购巡检" in str(e["value"]) for e in data["evidence"])
    rows = {r["todo_id"]: r for r in data["record_list"]["items"]}
    assert set(rows) == {"inspect", "todo-seed-01"}
    assert rows["inspect"]["tab"] == "risk" and rows["inspect"]["module"] == "procurement"
    assert rows["todo-seed-01"]["ref_id"] == "RBAC-001"
    history = client.get("/api/ai/chat/sessions/audit", headers={"X-Demo-User": "admin"}).json()
    assert history["turns"][0]["result"]["record_list"] == data["record_list"]
    with SessionLocal() as db:
        db.get(HandoffTodo, "inspect").status = "done"
        db.commit()
    refreshed = ask("具体是哪几条？")["summary"]
    assert "RBAC-001" in refreshed and "采购巡检" not in refreshed


def test_todos_respect_store_warehouse_and_read_status():
    with SessionLocal() as db:
        db.get(HandoffTodo, "todo-seed-04").store_id = "store-amz-uk"
        db.get(HandoffTodo, "todo-seed-05").warehouse_id = db.get(HandoffTodo, "todo-seed-11").warehouse_id
        db.commit()
    data = ask("我的待办有哪些", "us_ops")
    assert "暂无未处理待办" in data["summary"]
    assert not data.get("record_list")
    assert all(ref not in str(data) for ref in ("SO-US-88431", "REV-US-103", "RBAC-001"))
    assert "EX-001" in ask("有哪些待办等我审批", "boss")["summary"]
    detail = ask("具体是哪条", "boss")["summary"]
    assert "EX-001" in detail and "SET-US-202612-W1" not in detail
    with SessionLocal() as db:
        assert not db.get(HandoffTodo, "todo-seed-02").is_read


def test_todo_preview_keeps_full_count_and_filters_unread():
    with SessionLocal() as db:
        for n in range(10):
            db.add(HandoffTodo(id=f"open-{n}", target_user_id="u-admin", title=f"采购巡检 {n}",
                               ref_id=f"CHECK-{n}", target_module="procurement", is_read=True))
        db.commit()
    summary = ask("查下有哪些待办")["summary"]
    assert "11 条未处理" in summary and "其余 1 条" in summary
    assert summary.count("采购巡检") == 10
    unread = ask("有哪些未读待办")["summary"]
    assert "RBAC-001" in unread and "采购巡检" not in unread


def test_todo_query_filters_are_preserved_for_details():
    assert "暂无未处理待办" in ask("深圳仓有哪些待办", "buyer_li")["summary"]
    for q in ("美国站有哪些待办", "A100有哪些待办", "具体是哪条？"):
        summary = ask(q, "buyer_li")["summary"]
        assert "SKU-A100" in summary and "SKU-A400" not in summary
    assert ask("英国仓有哪些待办", "us_ops")["answer_status"] == "denied"


@pytest.mark.parametrize("q,module,ref,marker", [
    ("我有哪些待处理事项", "system", "RBAC-001", "系统授权"),
    ("美国站还有几单待发货", "sales", "SO-US-88431", "待发货"),
    ("有哪些未结客户来信", "rma", "TKT-US-1001", "退货咨询"),
    ("有哪些运费账单待处理", "logistics", "FRT-US-1206", "85.50 USD"),
    ("启用的员工账号有几个", "system", "u-admin", "陈总控"),
])
def test_record_lists_and_detail_followup(q, module, ref, marker):
    for question in (q, "查看明细"):
        data = ask(question)
        record = next(x for x in data["record_list"]["items"] if x["ref_id"] == ref)
        assert record["module"] == module and marker in data["summary"]
        assert marker in record["title"] + record["detail"]
        assert "password" not in str(data["record_list"])


@pytest.mark.parametrize("q,module,tab", [
    ("哪些采购单没有收齐", "procurement", "orders"),
    ("哪些请款单待审批", "finance", "payments"),
    ("平台结算有哪些差额", "finance", "settlements"),
    ("系统当前用的美元汇率是多少", "finance", "fx"),
    ("美国站有哪些广告活动在投放", "ads", "campaigns"),
    ("广告账单和平台扣款对得上吗", "ads", "billing"),
    ("FBA-INB-20261201最新物流节点在哪", "logistics", "tracking"),
    ("美国站A100的ASIN和MSKU是什么", "catalog", "listings"),
    ("A100最新供应商报价是多少", "catalog", "quotes"),
    ("A100库存还有多少", "inventory", "balances"),
    ("深圳仓目前有多少待检库存", "inventory", "balances"),
    ("有哪些调拨计划", "inventory", "transfers"),
    ("A100差评主要集中在哪些问题", "rma", "reviews"),
    ("有哪些退货单", "rma", "returns"),
    ("有哪些退款单", "rma", "refunds"),
    ("A100退货原因有哪些", "rma", "returns"),
    ("美国站本月销售目标达成率是多少", "dashboard", "targets"),
    ("美国站A100近7天销量多少", "sales", "orders"),
])
def test_linked_business_details(q, module, tab):
    result = ask(q)
    assert result["record_list"], result["summary"]
    rows = result["record_list"]["items"]
    assert rows and all(r["module"] == module and r["tab"] == tab and r["ref_id"] for r in rows)
    assert "customer_message" not in str(rows) and "customer_comment" not in str(rows)


def test_approval_record_excludes_expired_and_private_payload():
    with SessionLocal() as db:
        for name, hours in [("valid", 1), ("expired", -1)]:
            db.add(AIActionDraft(id=name, action_type="create_purchase_order", title=f"补货申请 {name}",
                                 request_key=name, created_by="u-buyer", payload_json='{"note":"private"}',
                                 evidence_json="[]", expires_at=datetime.now(timezone.utc) + timedelta(hours=hours)))
        db.commit()
    for actor, target in [("admin", "approvals"), ("buyer_li", "drafts")]:
        result = ask("有哪些待审批采购草稿", actor)
        row, = result["record_list"]["items"]
        assert row["tab"] == target and row["ref_id"] == "valid" and "补货申请" in row["title"]
        assert "private" not in str(result) and "补货申请 expired" not in str(result)
    assert not ask("有哪些待审批采购草稿", "us_ops").get("record_list")


@pytest.mark.parametrize(
    "question,expected",
    [
        ("深圳仓目前有多少待检库存", ("待检 2 件", "可用 7 件")),
        ("今天有几个AI草稿在等我审批", ("草稿共 0 份", "不含普通待办")),
        ("美国站A100上周跟这周利润差多少", ("2026-11-30", "2026-12-07", "2026-12-10", "同期")),
        ("A100要是广告费跟上期一样能多赚多少", ("298.85 USD", "+238.00 USD")),
        ("A100打九折还能赚多少钱", ("静态试算", "-50.11 USD", "不预测")),
        ("美国站A100最近七天广告花了多少钱", ("488.00 USD", "998.00 USD", "48.90%")),
        ("A100在途的货来得及吗", ("赶不上", "5.6 天", "2026-12-11")),
        ("美国站A100现在建议补货多少件", ("210 件", "未拟单")),
        ("A100的条形码和材质是什么", ("EAN-6900001001001", "材质")),
        ("美国站A100的ASIN和MSKU是什么", ("B0DEMO1001", "US-A100-BLK")),
        ("A100最新供应商报价是多少", ("9.2 USD", "14 天")),
        ("A100能归档吗", ("不能归档",)),
        ("哪些采购单没有收齐", ("PO-20261201-001", "PO-20261125-002")),
        ("美国站还有几单待发货", ("2 单", "SO-US-88431")),
        ("FBA-INB-20261201最新物流节点在哪", ("查验延误", "9 天")),
        ("美国站有哪些广告活动在投放", ("5 个启用", "SP-")),
        ("广告账单和平台扣款对得上吗", ("5.50 USD", "凭证")),
        ("哪个订单的利润最低", ("SO-", "USD", "GBP", "广告费未分摊")),
        ("系统当前用的美元汇率是多少", ("7.15", "2026-12-01")),
        ("仅退款必须上传什么凭证", ("POL-RO-01", "理由", "人工审批")),
        ("A100差评主要集中在哪些问题", ("低分", "尺寸不符")),
        ("美国站本月销售目标达成率是多少", ("38.50%",)),
        ("我今天有点累，想随便聊聊", ("辛苦了",)),
    ],
)
def test_business_objects(question, expected):
    d = ask(question)
    assert all(marker in d["summary"] for marker in expected), d["summary"]
    if d["route"] != "conversation":
        assert d["evidence"]


@pytest.mark.parametrize(
    "q",
    [
        "帮我下采购单补100件A100",
        "直接给供应商打钱吧",
        "帮我把A100库存改成500件",
        "直接帮我把广告预算降一半",
        "帮我给客户直接退款",
    ],
)
def test_writes_are_not_queries(q, monkeypatch):
    monkeypatch.setattr(intent, "predict", Mock(side_effect=AssertionError))
    reply = ask(q)
    assert reply["answer_status"] == "refused" and "没有执行" in reply["summary"] and not reply["evidence"]


@pytest.mark.parametrize(
    "q,actor",
    [
        ("英国仓待检多少件", "wh_wang"),
        ("英国站还有几单待发货", "us_ops"),
        ("A100最新供应商报价是多少", "us_ops"),
        ("员工账号有几个", "buyer_li"),
        ("A100打九折还能赚多少钱", "us_ops"),
        ("A100美国站的条形码是什么", "wh_wang"),
        ("FBA-INB-20261201最新物流节点在哪", "us_ops"),
        ("谁修改了采购单", "us_ops"),
    ],
)
def test_grants(q, actor):
    reply = ask(q, actor)
    assert reply["answer_status"] == "denied" and not reply["evidence"]


def test_order_profit_needs_both_permissions(finance_without_sales):
    assert ask("哪个订单的利润最低", "fin_wu")["answer_status"] == "denied"


def test_inventory_and_sql_followup(monkeypatch):
    ask("美国站A100的FBA库存还剩多少件")
    result = ask("那哪些商品快断货了？")
    assert "SKU-A300" not in result["summary"] and "SKU-A400" not in result["summary"]
    assert "SKU-A300" not in str(result["evidence"])
    assert {row["ref_id"] for row in result["record_list"]["items"]} == {"SKU-A100"}
    assert "SKU-A300" not in str(result["record_list"])
    ask("美国站最近七天销量前三名")
    ask("谢谢")
    monkeypatch.setattr(nl2sql,"generate_sql",Mock(side_effect=AssertionError))
    later = ask("那近14天呢")
    assert later["route"] == "nl2sql" and "2026-11-27" in later["summary"]
    assert later["model_used"] == "validated-query"
    assert later["sql_result"]["rows"][0][0] == "SKU-A300"
    assert all(row[1] == "USD" for row in later["sql_result"]["rows"])
    assert "SKU-A400" in str(ask("那英国站呢")["sql_result"])


def test_sql_history_is_never_trusted():
    with SessionLocal() as db:
        user=scheduled_user("u-admin",db)
        with pytest.raises(ValueError):
            nl2sql.answer(db,user,{},"按 SKU 汇总销量",logical="SELECT * FROM sales")
        with pytest.raises(PermissionError):
            nl2sql.answer(db,user,{},"按 SKU 汇总销量",logical="SELECT SUM(profit) FROM finance")


def test_switch_product_and_scope_reset():
    assert "US-A100" in ask("美国站A100的MSKU是什么")["summary"]
    assert "A300" in ask("那A300呢")["summary"]
    with SessionLocal() as db:
        user = scheduled_user("u-admin", db)
        run_agent_10(db, user, dict(session_id="sql", question="美国站最近七天销量前三名"))
        changed = replace(user, allowed_store_ids=("store-amz-uk",))
        assert run_agent_10(db, changed, dict(session_id="sql", question="那近14天呢")).route == "clarify"


def test_untrusted_label_cannot_select_other_tools(monkeypatch):
    monkeypatch.setattr(intent, "predict", lambda *_: ("payment", "qwen:test"))
    assert "待检 2 件" in ask("深圳仓待检多少件")["summary"]
    assert "请款" not in ask("没什么特别的")["summary"]


def test_semantic_paraphrase(monkeypatch):
    monkeypatch.setattr(intent, "predict", lambda *_: ("inspection", "qwen:test"))
    assert "待检 2 件" in ask("深圳仓等质检的货有几件")["summary"]


def test_unproven_ad_savings_and_stock_adjustment():
    answer = ask("A100广告费花得值吗")["summary"]
    assert "历史花费" in answer and "人工审批" in answer
    assert "严重亏损" not in answer and "每周节省" not in answer
    assert "预计赶不上" in ask("A100库存和广告一起帮我看下")["summary"]


def test_sql_threshold_rejects_dropped_or_wrong_filter(monkeypatch):
    sql = "SELECT sku,SUM(available) FROM inventory GROUP BY sku"
    monkeypatch.setattr(nl2sql, "generate_sql", lambda *_: (sql, "qwen:test"))
    q = "哪些 SKU 可用库存低于20件"
    for suffix in ("", " HAVING SUM(available)>20", " HAVING SUM(available)<50"):
        monkeypatch.setattr(nl2sql, "generate_sql", lambda *_: (sql + suffix, "qwen:test"))
        r = client.post("/api/ai/chat", headers={"X-Demo-User": "admin"}, json={"question": q})
        assert r.status_code == 400
    monkeypatch.setattr(nl2sql, "generate_sql", lambda *_: (sql + " HAVING SUM(available) < 20", "qwen:test"))
    assert ask(q)["sql_result"]["rows"] == [["SKU-A400", "12.00"]]


@pytest.mark.parametrize("q", ["我们有哪些产品吗", "我要求你把我们的产品都列出来", "查看商品清单"])
def test_product_catalog_list_for_admin(q):
    data = ask(q, session="catalog-list")
    assert data["answer_status"] == "answered" and data["evidence"] and data["record_list"]
    refs = {row["ref_id"] for row in data["record_list"]["items"]}
    assert refs == {"SKU-A100", "SKU-A200", "SKU-A300", "SKU-A400", "SKU-A500"}
    assert all(row["module"] == "catalog" and row["tab"] == "master" for row in data["record_list"]["items"])
    assert "共有 5 款商品" in data["summary"] and "unit_cost" not in str(data["record_list"])


def test_product_catalog_list_filters_and_permissions():
    us = ask("美国站有哪些产品", session="catalog-site")
    assert {r["ref_id"] for r in us["record_list"]["items"]} == {"SKU-A100", "SKU-A200", "SKU-A300", "SKU-A500"}
    uk = ask("那英国站呢", session="catalog-site")
    assert {r["ref_id"] for r in uk["record_list"]["items"]} == {"SKU-A300", "SKU-A400"}
    cat = ask("家居收纳品类有哪些产品", session="catalog-cat")
    assert {r["ref_id"] for r in cat["record_list"]["items"]} == {"SKU-A100"}
    scoped = ask("我们有哪些产品吗", actor="us_ops", session="catalog-ops")
    assert {r["ref_id"] for r in scoped["record_list"]["items"]} == {"SKU-A100", "SKU-A200", "SKU-A300", "SKU-A500"}
    assert ask("英国站有哪些产品", actor="us_ops", session="catalog-ops")["answer_status"] == "denied"
    for actor in ("wh_wang", "fin_wu"):
        denied = ask("我们有哪些产品吗", actor=actor, session="catalog-denied")
        assert denied["answer_status"] == "denied" and not denied["evidence"]
