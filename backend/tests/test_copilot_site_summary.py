"""Regression for sales quantities being misclassified as remaining inventory."""
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.ai.copilot import demo, site_summary
from app.core.database import SessionLocal
from app.core.security import UserContext
from app.main import app
from app.models.entities import FinancialTransaction, SalesOrderItem

QUESTION = "昨天各站点卖了多少单、多少件，销售额和贡献利润各是多少？"


def test_site_performance_in_chat(fresh_demo_db):
    result = TestClient(app).post("/api/ai/chat", headers={"X-Demo-User": "admin"},
                                  json={"question": QUESTION, "session_id": "site-perf"})
    assert result.status_code == 200
    data = result.json()
    assert data["answer_status"] == "answered"
    assert data["data_as_of"] == "2026-12-10"
    assert "美国站 | USD | 4 | 15 | 323.85 | 76.88" in data["summary"]
    assert "英国站 | GBP | 1 | 4 | 87.96 | 34.77" in data["summary"]
    assert {e["source_id"] for e in data["evidence"]} == {"get_store_order_totals", "get_profit_breakdown"}
    assert not data["record_list"] and "库存" not in data["summary"]


def test_scope_dedup_and_missing_ledger(fresh_demo_db):
    user = UserContext("fin", "fin", "财务", "finance", ("store-amz-us",), (),
                       allowed_modules=("sales", "finance"))
    with SessionLocal() as db:
        db.add(SalesOrderItem(id="extra-site", order_id="so-0066", sku_id="sku-a200",
                              ordered_qty=2, unit_price=Decimal("5.00")))
        db.execute(delete(FinancialTransaction).where(FinancialTransaction.txn_date == date(2026, 12, 10)))
        db.flush()
        result = site_summary.answer(db, user, QUESTION, {}, ("昨天", 1))
        assert "美国站 | USD | 4 | 17 | 333.85 | —" in result.summary
        assert result.answer_status == "partial" and "英国站" not in result.summary
        with pytest.raises(PermissionError):
            site_summary.answer(db, user, "昨天英国站卖了多少件", {}, ("昨天", 1))
        user = UserContext("ops", "ops", "运营", "sales", ("*",), (), allowed_modules=("sales",))
        with pytest.raises(PermissionError):
            site_summary.answer(db, user, QUESTION, {}, ("昨天", 1))


def test_intent_boundaries():
    assert site_summary.requested("昨日各站点的订单数、销量、销售额和贡献利润分别是多少？", {}) == ("昨日", 1)
    assert site_summary.requested("近7天按店铺统计销售额和利润", {}) == ("近7天", 7)
    assert site_summary.requested("昨天各站点卖了多少件？", {})
    assert not site_summary.requested("昨天各站点库存还有多少件？", {})
    assert not site_summary.requested("昨天各站点销售额比前天少了多少？", {})
    assert not site_summary.requested(QUESTION, {"sku_code": "SKU-A100"})
    for q, domain in [("近7天卖了多少件", "sales"), ("库存还有多少件", "stock")]:
        assert demo.resolve(None, None, {"question": q}, None, {}, [])[2]["domain"] == domain
