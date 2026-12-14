"""财务与售后逆向链路，使用独立演示库。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.ai.agents.finance_rma import tools
from app.core.database import SessionLocal
from app.core.security import get_current_user
from app.domains.finance_rma.router import compute_profit_breakdown
from app.main import app
from app.models.entities import (
    AuditLog, FinancialTransaction, HandoffTodo, InventoryBalance, Refund, SalesOrder, SalesOrderItem, User,
)
from app.seed import SZ, US, reset_and_seed

client = TestClient(app)
ROOT = "/api/finance-rma/"


@pytest.fixture(autouse=True)
def fresh_db(monkeypatch):
    reset_and_seed()
    monkeypatch.setattr(tools, "invoke_qwen_text", lambda *a, **kw: (kw["fallback_text"], "demo"))


def api(path, user="fin_wu", body=None, expected=200, *, post=False):
    result = client.request("POST" if post or body is not None else "GET", ROOT + path,
                            headers={"X-Demo-User": user}, json=body)
    assert result.status_code == expected, result.text
    return result.json()


def summary(oid="so-0002", user="cs_amy", expected=200):
    return api(f"orders/{oid}/refundable-summary", user, expected=expected)


def exception(amount=11.01, key="rf-one", **extra):
    return {"order_id": "so-0002", "amount": amount, "request_key": key,
            "refund_type": "refund_only_exception", "reason": "延误赔付", **extra}


def todos(ref, role):
    with SessionLocal() as db:
        return list(db.scalars(select(HandoffTodo).where(
            HandoffTodo.target_role == role, HandoffTodo.ref_id == ref)))


@pytest.mark.parametrize("user", ["us_ops", "wh_wang", "us_ads", "cs_amy"])
def test_financial_reads_require_cost_permission(user):
    for path in ("profit", "order-profits", "settlements", "payment-requests", "ledger", "invoices", "fx-rates"):
        api(path, user, expected=403)


def test_store_scoped_tickets_reviews_and_overview():
    assert [r["review_no"] for r in api("reviews", "us_ops")["items"]] == ["REV-US-103"]
    assert {r["store_id"] for r in api("tickets", "us_ops")["items"]} == {US}
    overview = api("aftersales-overview", "us_ops")
    assert overview["reason_counts"]["size_mismatch"] == 3
    assert sum(overview["ticket_status_counts"].values()) == 2
    assert sum(overview["status_counts"].values()) == 2 + len(api("returns", "us_ops")["items"])
    summary("so-0004", "us_ops", 403)
    api("tickets/ticket-uk-1/resolve", "us_ops", {}, 403)
    path = "tickets/TKT-US-1002/"
    api(path + "bind-order", "cs_amy", {"order_id": "so-0004"}, 400)
    assert api(path + "bind-order", "cs_amy", {"order_id": "so-0006"})["sku_code"] == "SKU-A100"
    assert api(path + "resolve", "cs_amy", {})["status"] == "resolved"
    done, = todos("TKT-US-1002", "sales_cs")
    assert done.status == "done" and done.is_read and done.resolved_at


def test_unshipped_and_unpaid():
    with SessionLocal() as db:
        db.get(SalesOrder, "so-0007").status = "unpaid"
        db.commit()
    assert summary("so-0007")["paid_amount"] == 0
    for oid in ("so-0007", "so-0068"):
        resp = api("returns", "us_ops", {"order_id": oid, "requested_qty": 1}, 400)
        assert "未发货" in resp["detail"]
    api("refunds", "cs_amy", exception(order_id="so-0007"), 400)


def test_return_limits_warehouse_and_refund_guard():
    data = {"order_id": "so-0002", "requested_qty": 2, "sku_code": "SKU-A200"}
    assert summary()["items"][0]["returnable_qty"] == 2
    api("returns", "us_ops", {**data, "warehouse_id": "wh-fba-uk"}, 403)
    assert "最多可退 2" in api("returns", "cs_amy", {**data, "requested_qty": 3}, 400)["detail"]
    ret = api("returns", "cs_amy", data)
    assert ret["warehouse_id"] == SZ and ret["status"] == "requested"
    assert summary()["items"][0]["returnable_qty"] == 0
    api("returns", "cs_amy", data, 400)
    path = f"returns/{ret['id']}/"
    api(path + "authorize", "fin_wu", {}, 403)
    assert api(path + "authorize", "us_ops", {})["authorized_by"] == "u-us-ops"
    todo, = todos(ret["return_no"], "warehouse")
    assert todo.warehouse_id == SZ and todo.target_module == "inventory"
    payload = {"order_id": "so-0002", "return_id": ret["id"], "amount": 10, "request_key": "test-ref"}
    assert "未收货质检入库" in api("refunds", "cs_amy", payload, 400)["detail"]
    for user in ("fin_wu", "cs_amy"):
        api(path + "qc-receive", user, {"sellable_qty": 1}, 403)
    for qty in (0, 3, -1):
        api(path + "qc-receive", "wh_wang", {"sellable_qty": qty}, 400)
    assert api(path + "qc-receive", "wh_wang", {"damaged_qty": 1})["status"] == "received"
    api(path + "qc-receive", "wh_wang", {"sellable_qty": 2}, 400)
    assert api(path + "qc-receive", "wh_wang", {"sellable_qty": 1})["received_qty"] == 2
    assert todos(ret["return_no"], "warehouse")[0].status == "done"
    assert todos(ret["return_no"], "finance")[0].target_module == "rma"
    api("refunds", "cs_amy", {**payload, "order_id": "so-0007"}, 400)
    refund = api("refunds", "cs_amy", payload)
    assert refund["return_id"] == ret["id"]
    assert todos(ret["return_no"], "finance")[0].status == "done"
    api("refunds", "cs_amy", exception(27.99), 400)
    api(f"refunds/{refund['id']}/decide", "fin_wu", {"approved": True})
    assert api(f"refunds/{refund['id']}/confirm", post=True)["status"] == "refunded"
    assert summary()["remaining_refundable"] == 27.98


def test_qc_damaged_isolated_replayed_once():
    path = "returns/ret-sz-005/qc-receive"
    data = {"damaged_qty": 1, "request_key": "qc-ret-005"}
    with SessionLocal() as db:
        before = db.get(InventoryBalance, "inv-a100-cn")
    assert not api(path, "wh_wang", data)["idempotent_replay"]
    assert api(path, "wh_wang", data)["idempotent_replay"]
    api(path, "wh_wang", {**data, "damaged_qty": 0, "sellable_qty": 1}, 400)
    with SessionLocal() as db:
        after = db.get(InventoryBalance, "inv-a100-cn")
        assert after.available == before.available
        assert after.damaged == before.damaged + 1 and after.on_hand == before.on_hand + 1
    assert todos("RMA-20261211-005", "warehouse")[0].status == "done"


def test_refund_input_and_roles():
    for user in ("wh_wang", "buyer_li", "us_ads"):
        api("refunds", user, exception(), 403)
        api("returns", user, {"order_id": "so-0002", "requested_qty": 1}, 403)
    for changes in ({"reason": " "}, {"refund_type": "return_refund"}, {"currency": "GBP"},
                    {"sku_id": "sku-a100"}):
        api("refunds", "cs_amy", exception(**changes), 400)
    api("refunds", "us_ops", exception(order_id="so-0004"), 403)
    api("refunds", "us_ops", exception(amount=0), 422)
    api("refunds", "us_ops", exception(amount=1.001), 422)
    with SessionLocal() as db:
        assert not db.scalar(select(Refund).where(Refund.request_key == "rf-one"))


def test_order_ceiling_holds_rejection_and_replay():
    with SessionLocal() as db:
        db.add(SalesOrder(id="so-two", order_no="SO-TWO", platform_order_no="TWO", store_id=US,
                          order_date=date(2026, 12, 11), status="shipped", currency="USD",
                          items=[SalesOrderItem(id="line-two", sku_id="sku-a200", ordered_qty=2,
                                                shipped_qty=2, unit_price=Decimal("18.99"))]))
        db.commit()
    assert summary("so-two")["paid_amount"] == 37.98
    assert summary()["paid_amount"] == 56.97 and summary()["refunded_amount"] == 18.99
    for oid in ("so-two", "so-0002"):
        data = exception(order_id=oid, key=oid)
        rf = api("refunds", "cs_amy", data)
        assert api("refunds", "cs_amy", data)["idempotent_replay"]
        held = summary(oid)
        assert held["pending_hold_amount"] == 11.01 and held["remaining_refundable"] == 26.97
        error = api("refunds", "fin_wu", exception(26.98, "over", order_id=oid), 400)
        assert error["detail"] == "超出可退余额 USD 0.01，最多可退 USD 26.97"
        path = f"refunds/{rf['id']}/decide"
        for user in ("us_ops", "cs_amy"):
            api(path, user, {"approved": False}, 403)
        assert api(path, "boss", {"approved": False})["status"] == "rejected"
        assert summary(oid)["remaining_refundable"] == 37.98
        api(path, "fin_wu", {"approved": True}, 400)


def test_confirm_once_and_profit_attribution():
    def line():
        return next(row for row in api("order-profits")["items"] if row["order_id"] == "so-0002")

    before = line()
    rf = api("refunds", "us_ops", exception())
    path = f"refunds/{rf['id']}/"
    api(path + "confirm", "fin_wu", {}, 400)
    assert api(path + "decide", "boss", {"approved": True})["approved_by"] == "u-boss"
    assert summary()["pending_hold_amount"] == 11.01 and line() == before
    for user in ("boss", "cs_amy"):
        api(path + "confirm", user, {}, 403)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: api(path + "confirm", post=True), range(2)))
    assert sorted(row["idempotent_replay"] for row in results) == [False, True]
    assert api(path + "confirm", post=True)["confirmed_by"] == "u-finance"
    assert summary()["refunded_amount"] == 30 and summary()["pending_hold_amount"] == 0
    assert line()["order_profit"] == pytest.approx(before["order_profit"] - 11.01)
    assert todos(rf["id"], "finance")[0].status == "done"
    with SessionLocal() as db:
        txn, = db.scalars(select(FinancialTransaction).where(FinancialTransaction.ref_id == rf["id"]))
        assert txn.amount == Decimal("11.01") and txn.txn_date == date(2026, 12, 11)
        assert txn.txn_type == txn.ref_type == "refund"
        logs = db.scalars(select(AuditLog).where(AuditLog.resource_id == rf["id"])).all()
        assert len(logs) == 3
        profit = compute_profit_breakdown(db, user=get_current_user("fin_wu", db), days=1)
        assert profit["totals_by_currency"]["USD"]["contribution_profit"] == -11.01
        assert profit["totals_by_currency"]["USD"]["refund"] == 11.01


def test_concurrent_holds_cannot_overspend():
    def apply(key):
        return client.post(ROOT + "refunds", headers={"X-Demo-User": "cs_amy"}, json=exception(25, key))

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(res.status_code for res in pool.map(apply, ["one", "two"])) == [200, 400]
    assert summary()["remaining_refundable"] == 12.98


def test_payments_role_separation_and_ledger():
    req, = api("payment-requests")["items"]
    assert req["req_no"] == "REQ-AP-001" and req["supplier_name"]
    base = "payment-requests/AP-PO-008/"
    pay = {"payment_ref": "bank-demo"}
    api(base + "pay", "fin_wu", pay, 400)
    api(base + "approve", "fin_wu", {"approved": True}, 403)
    approved = api(base + "approve", "boss", {"approved": True})
    assert approved["status"] == "approved_pending_payment" and approved["approved_at"]
    assert api(base + "pay", "boss", pay, 403)["detail"] == "审批与付款职责分离，请由财务专员登记付款"
    paid = api(base + "pay", "fin_wu", pay)
    assert paid["status"] == "paid" and paid["paid_by"] == "u-finance" and paid["paid_at"]
    api(base + "pay", "fin_wu", pay, 400)
    assert todos(req["id"], "finance")[0].status == "done"
    ledger = api("ledger")
    assert ledger["transactions"] and ledger["paid_payment_requests"][0]["payment_ref"] == "bank-demo"
    assert ledger["totals_by_currency"]["USD"]["payments"] == 306
    assert ledger["totals_by_currency"]["GBP"]["payments"] == 0


def test_new_payment_rejection_and_todos():
    data = {"po_id": "po-2026-002", "amount": 50}
    api("payment-requests", "boss", data, 403)
    req = api("payment-requests", "fin_wu", data)
    assert req["status"] == "pending_approval" and todos(req["id"], "approver")[0].status == "open"
    base = f"payment-requests/{req['id']}/"
    assert api(base + "approve", "boss", {"approved": False})["status"] == "rejected"
    assert todos(req["id"], "approver")[0].status == "done"
    api(base + "pay", "fin_wu", {"payment_ref": "bad"}, 400)


def test_settlements_and_ai_evidence():
    def insight():
        with SessionLocal() as db:
            return tools.run_agent_08(db, get_current_user("fin_wu", db), {})

    before = insight()
    assert "SET-US-202612-W1" in before.summary and "18h" in before.summary and "暂估" in before.summary
    assert {row["batch_no"] for row in api("settlements")["items"]} == {"SET-US-202612-W1", "AD-SET-US-01"}
    api("settlements/set-us/confirm", "boss", {}, 403)
    assert api("settlements/set-us/confirm", "fin_wu", {})["status"] == "reconciled"
    assert todos("SET-US-202612-W1", "finance")[0].status == "done"
    assert "18h" not in insight().summary
    with SessionLocal() as db:
        agent = tools.run_agent_09(db, get_current_user("us_ops", db), {})
        refs = {row.source_id for row in agent.evidence}
        assert {"REV-US-103", "TKT-US-1001", "TKT-US-1002"} <= refs
        assert "REV-UK-204" not in refs and "TKT-UK-2001" not in refs


def test_store_scope_for_finance():
    with SessionLocal() as db:
        db.get(User, "u-finance").allowed_store_ids = US
        db.commit()
    assert {item["currency"] for item in api("order-profits")["items"]} == {"USD"}
    assert set(api("ledger")["totals_by_currency"]) == {"USD"}
    api("invoices", "fin_wu", {"order_id": "so-0004"}, 403)


def test_fx_version_invoice_lock_and_historical_profits():
    before = api("profit")
    fx = {"base_currency": "USD", "quote_currency": "CNY", "rate": 7.36, "effective_from": "2026-12-10"}
    assert "禁止追溯" in api("fx-rates", "fin_wu", fx, 400)["detail"]
    fx["effective_from"] = "2026-12-16"
    api("fx-rates", "boss", fx, 403)
    assert api("fx-rates", "fin_wu", fx)["status"] == "scheduled"
    body = {"order_id": "so-0002"}
    draft = api("invoices", "fin_wu", body)
    assert draft["fx_version_no"] == "FX-USD-CNY-20261201" and draft["amount"] == 56.97
    assert draft["disclaimer"] == "本地模拟凭证，不代表真实税务或海关申报"
    fx["effective_from"] = "2026-12-11"
    active = api("fx-rates", "fin_wu", fx)
    assert api("invoices", "fin_wu", body)["fx_version_no"] == active["version_no"]
    path = f"invoices/{draft['id']}/transition"
    confirmed = api(path, "fin_wu", {"status": "confirmed"})
    assert confirmed["fx_version_no"] == draft["fx_version_no"] and confirmed["status"] == "confirmed"
    api(path, "fin_wu", {"status": "voided"}, 400)
    gbp = api("invoices", "fin_wu", {"order_id": "so-0004"})
    assert gbp["fx_version_no"] == "FX-GBP-USD-20261201"
    assert api(f"invoices/{gbp['id']}/transition", "fin_wu", {"action": "void"})["status"] == "voided"
    assert api("profit") == before


def test_demo_inbox_scopes_and_reply_drafts():
    message = {"store_id": US, "subject": "订单咨询", "customer_message": "请核实配送进度。"}
    api("tickets", "us_ops", dict(message, store_id="store-amz-uk"), 403)
    api("tickets", "wh_wang", message, 403)
    api("tickets", "cs_amy", dict(message, subject="  "), 422)
    ticket = api("tickets", "cs_amy", dict(message, kind="feedback"))
    assert ticket["ticket_no"].startswith("TKT-FB-") and ticket["status"] == "evidence_pending"
    path = "tickets/" + ticket["id"]
    api("tickets/ticket-uk-1/reply-draft", "us_ops", {"text": "draft"}, 403)
    saved = api(path + "/reply-draft", "cs_amy", {"text": "Checking delivery"})
    assert saved["ai_reply_draft"] == "Checking delivery"
    api(path + "/resolve", "cs_amy", {})
    api(path + "/reply-draft", "cs_amy", {"text": "changed"}, 409)
