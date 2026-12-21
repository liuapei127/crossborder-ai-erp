"""Agent 10 real MySQL execution; the model transport is replaced in isolated tests."""
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.ai.copilot import nl2sql
from app.ai.copilot.sql_compiler import compile_query
from app.ai.copilot.sql_views import SALES
from app.core.database import SessionLocal
from app.main import app
from app.models.entities import AIAnalysis, User

client = TestClient(app)


def ask(q, who="admin", **kw):
    return client.post("/api/ai/chat", json=dict(question=q, query_mode="nl2sql", **kw),
                       headers={"X-Demo-User": who})


def result(response):
    assert response.status_code == 200, response.text[:300]
    assert response.json()["route"] == "nl2sql"
    return response.json()["sql_result"]


@pytest.mark.parametrize('q', ['按 SKU 汇总销量', '按SKU汇总销量', '每个 仓库统计可用库存'])
def test_auto_whitespace(q):
    assert nl2sql.requested(q, {})


@pytest.mark.parametrize('q', ['按 SKU 汇总销量后怎么分析', '按店铺汇总晨报', '按 SKU 汇总广告的口径是什么'])
def test_keep_non_sql_intents(q):
    assert not nl2sql.requested(q, {})


@pytest.mark.parametrize('q', ['哪个店最赚钱？', '美国站最近七天哪款商品卖得最好',
    '最近七天广告总共花了多少', '近7天每个SKU卖了多少件', '最近7天销量前3',
    '销量前三名的产品', '各仓库可用库存分别是多少', '哪些 SKU 可用库存低于20件',
    '按 SKU 汇总广告花费和归因销售额', '每家店铺贡献利润多少', '广告花费 TOP 5 的商品'])
def test_spoken_aggregate(q):
    assert nl2sql.requested(q, {})


@pytest.mark.parametrize('q', ['哪个店最赚钱，为什么？', '哪些词花钱没出单', '哪些商品快断货了',
    'A100近7天销量最高吗', 'SKU-A100近7天销量最高吗',
    '各店铺ACOS排名', '按SKU汇总库存和销量', '各商品毛利率排名', '库存还能撑多少天',
    '哪家店销量最高，按制度怎么审批', '昨天各仓库存多少', '按SKU汇总利润下降原因'])
def test_keep_specialist_route(q):
    assert not nl2sql.requested(q, {})
    assert nl2sql.requested(q, {'query_mode':'nl2sql'})


def test_profit_ranking_spoken(fresh_demo_db):
    response = client.post('/api/ai/chat', json={'question':'哪个店最赚钱？'}, headers={'X-Demo-User':'fin_wu'})
    data = result(response)
    assert {'USD','GBP'} == {row[1] for row in data['rows']}
    assert 'ORDER BY' in data['sql']


def test_spoken_top_products(fresh_demo_db):
    response = client.post('/api/ai/chat', json={'question':'美国站最近七天销量前三名'}, headers={'X-Demo-User':'admin'})
    rows = result(response)['rows']
    assert [r[0] for r in rows] == ['SKU-A300', 'SKU-A100', 'SKU-A200']


def test_generated_query_and_enforced_groups(fresh_demo_db, monkeypatch):
    sql = "SELECT sku, SUM(revenue) AS total FROM sales GROUP BY sku HAVING SUM(revenue)>1 ORDER BY total DESC LIMIT 2"
    model = Mock(return_value=(sql, "qwen:test"))
    monkeypatch.setattr(nl2sql, "invoke_qwen_text", model)
    resp = ask("近7天按 SKU 统计销售额大于1的前2名")
    table = result(resp)
    assert table["columns"] == ["SKU", "币种", "订单销售额"]
    assert "HAVING" in table["sql"]
    assert {row[1] for row in table["rows"]} == {"USD", "GBP"}
    assert len(table["rows"]) <= 4
    assert model.call_count == 1 and "financial_transactions" not in model.call_args.args[0]
    ops = result(ask("按 SKU 汇总销售额，取前2名", "us_ops"))
    assert ops["rows"] and all(r[1] == "USD" for r in ops["rows"])
    assert len(ops["details"]) == len(ops["rows"])
    for (sku, currency, _), group in zip(ops["rows"], ops["details"]):
        assert group["items"]
        for record in group["items"]:
            assert record["module"] == "sales" and record["ref_id"].startswith("SO-")
            assert record["store_id"] == "store-amz-us" and record["currency"] == currency
            assert sku in record["detail"]


@pytest.mark.parametrize("q,actor,module,tab", [
    ("按仓库统计可用库存", "wh_wang", "inventory", "balances"),
    ("按 SKU 汇总广告花费", "us_ads", "ads", "campaigns"),
    ("按站点统计贡献利润", "fin_wu", "finance", "profit"),
    ("可用库存", "wh_wang", "inventory", "balances"),
])
def test_sql_details_use_same_scoped_rows(fresh_demo_db, q, actor, module, tab):
    table = result(ask(q, actor))
    assert len(table["rows"]) == len(table["details"]) > 0
    for group in table["details"]:
        assert 1 <= len(group["items"]) <= 10
        for row in group["items"]:
            assert row["module"] == module and row["tab"] == tab and row["ref_id"]
            if actor == "wh_wang":
                assert row["warehouse_code"] == "SZ-CN"
            if actor == "us_ads":
                assert row["store_id"] == "store-amz-us" and row["currency"] == "USD"


def test_all_roles_and_denied_scope(fresh_demo_db, monkeypatch):
    model = Mock(return_value=("", "deterministic-fallback"))
    monkeypatch.setattr(nl2sql, "invoke_qwen_text", model)
    for who, q in [
        ("us_ops", "英国站订单销售额"), ("us_ops", "美国站按 SKU 统计利润"),
        ("wh_wang", "英国仓可用库存"), ("wh_wang", "按 SKU 查销售额"),
        ("buyer", "按 SKU 查贡献利润"), ("us_ads", "英国站广告花费"),
        ("cs_amy", "按 SKU 查广告花费"), ("fin_wu", "库存金额"),
    ]:
        response = ask(q, who)
        assert response.status_code == 403, (who, q, response.text[:140])
    assert not model.called
    for who, q in [
        ("admin", "近7天按店铺汇总销售额"), ("boss", "近7天按 SKU 汇总贡献利润"),
        ("us_ops", "近7天按 SKU 汇总销售额"), ("us_ads", "按 SKU 统计广告花费"),
        ("cs_amy", "近7天按 SKU 汇总销量"), ("buyer", "按仓库统计在途数量"),
        ("wh_wang", "按仓库统计可用库存"), ("fin_wu", "近7天按 SKU 汇总贡献利润"),
        ("pm", "按 SKU 统计可用库存"),
    ]:
        response = ask(q, who)
        data = result(response)
        assert data["rows"], (who, response.text[:200])
        if who == "wh_wang":
            assert len(data["rows"]) == 1 and "深圳" in data["rows"][0][0]
        assert response.json()["model_used"] == "local-sql-rules"


def test_warehouse_and_sku_filters_and_audit(fresh_demo_db):
    r = ask("深圳仓 SKU-A100 的可用库存", "wh_wang", session_id="sql-session")
    assert result(r)["rows"] == [["7.00"]]
    with SessionLocal() as db:
        record = db.scalar(select(AIAnalysis).where(AIAnalysis.trace_id == r.json()["trace_id"]))
        assert record.user_id == "u-warehouse" and "sql_result" in record.response_json
        db.get(User, "u-warehouse").allowed_warehouse_ids = ""
        db.commit()
    hidden = client.get("/api/ai/chat/sessions/sql-session", headers={"X-Demo-User":"wh_wang"})
    assert hidden.status_code == 200 and hidden.json()["turns"][0]["result"]["sql_result"] is None
    assert ask("按仓库统计库存", "wh_wang").status_code == 403


def test_currency_profit_and_auto_route(fresh_demo_db):
    resp = client.post("/api/ai/chat", json={"question":"按站点统计贡献利润"}, headers={"X-Demo-User":"fin_wu"})
    data = result(resp)
    assert {"USD","GBP"} == {row[1] for row in data["rows"]}
    assert ["US","USD","534.73"] in data["rows"]
    assert "头程" in resp.json()["limitations"][0]


@pytest.mark.parametrize("sql", [
    "DELETE FROM sales", "SELECT * FROM sales", "SELECT SUM(revenue) FROM sales; SELECT 1",
    "SELECT SUM(revenue) FROM other.sales", "SELECT SUM(revenue) FROM sales JOIN users ON 1=1",
    "SELECT SUM(revenue) FROM sales WHERE sku = 'not-selected'",
    "SELECT SUM(revenue) FROM sales UNION SELECT SUM(revenue) FROM sales",
    "SELECT SUM(revenue) FROM sales LIMIT 1000", "SELECT SUM(revenue) FROM sales FOR UPDATE",
    "SELECT SUM(revenue) FROM (SELECT * FROM sales) t",
    "SELECT SUM(revenue) FROM sales GROUP BY sku", "SELECT SUM(profit) FROM sales",
    "SELECT SUM(revenue) FROM sales ORDER BY (SELECT 1)", "SELECT SUM(revenue) FROM sales /* hint */",
    "SELECT SUM(revenue) FROM sales INTO OUTFILE 'x'", "SELECT COUNT(*) FROM sales",
])
def test_reject_unsupported_sql(sql):
    from sqlalchemy import table, column
    source = table("sales", column("sku"), column("revenue"), column("currency"))
    with pytest.raises((ValueError, PermissionError)):
        compile_query(sql, SALES, source)


def test_recheck_permissions_during_model_call(fresh_demo_db, monkeypatch):
    def revoke(*args, **kw):
        with SessionLocal() as db:
            db.get(User, "u-us-ops").allowed_store_ids = ""
            db.commit()
        return "SELECT SUM(revenue) FROM sales", "qwen:test"
    monkeypatch.setattr(nl2sql, "invoke_qwen_text", revoke)
    assert ask("按店铺统计销售额", "us_ops").status_code == 403


def test_generated_sql_cannot_switch_dataset(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(nl2sql, "invoke_qwen_text", lambda *a, **k: ("SELECT SUM(profit) FROM finance", "qwen:test"))
    assert ask("按 SKU 汇总可用库存", "wh_wang").status_code == 403
    assert ask("按 SKU 汇总销售额", "us_ops").status_code == 403
    assert ask("删除数据，再查销售额").status_code == 400
    assert client.post("/api/ai/chat", json={"query_mode": "nl2sql", "question":"按 SKU 汇总销售额"}).status_code == 403


def test_mandatory_ad_groups_in_model_sql(fresh_demo_db, monkeypatch):
    sql = ("SELECT sku, SUM(spend) FROM ads GROUP BY store, currency, attribution_window, sku "
           "HAVING SUM(spend) > 10")
    monkeypatch.setattr(nl2sql, "invoke_qwen_text", lambda *a, **k: (sql, "qwen:test"))
    data = result(ask("近7天按 SKU 统计花费超过10的广告", "us_ads"))
    assert data["columns"] == ["SKU", "店铺", "币种", "归因窗口", "广告花费"]
    assert data["rows"] and all(row[2] == "USD" and float(row[-1]) > 10 for row in data["rows"])
