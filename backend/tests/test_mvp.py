from __future__ import annotations

"""
资料包 10 自动化验收测试套件：
覆盖业务闭环（B01~B08）+ AI 验收与七类反例（A01~A09：智能补货 HITL、利润归因、越权拦截 403、RAG 拒答、幂等防重）。
"""

from fastapi.testclient import TestClient
from tests.replenishment_requests import confirmation
import pytest

from app.main import app


pytestmark = pytest.mark.usefixtures("fresh_demo_db")


client = TestClient(app)


def test_b01_b02_b03_b06_purchase_receipt_and_idempotency():
    headers = {"X-Demo-User": "u-admin"}

    # B02: Partial receipt (PO-20261201-001 ordered 100, receive 60)
    r1 = client.post(
        "/api/procurement/purchase-orders/po-2026-001/receive",
        headers=headers,
        json={"po_item_id": "poi-001", "received_qty": 60, "qc_status": "passed", "request_key": "req-b02-001"},
    )
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["po_status"] == "partially_received"
    assert body1["item_remaining_qty"] == 40
    assert body1["idempotent_replay"] is False

    # B06: Duplicate request_key must NOT double-post inventory
    r_dup = client.post(
        "/api/procurement/purchase-orders/po-2026-001/receive",
        headers=headers,
        json={"po_item_id": "poi-001", "received_qty": 60, "qc_status": "passed", "request_key": "req-b02-001"},
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["idempotent_replay"] is True

    # B03: Over-receipt (remaining 40, attempt 50) must be blocked
    r_over = client.post(
        "/api/procurement/purchase-orders/po-2026-001/receive",
        headers=headers,
        json={"po_item_id": "poi-001", "received_qty": 50, "qc_status": "passed", "request_key": "req-b03-over"},
    )
    assert r_over.status_code == 400
    assert "超量" in r_over.json()["detail"] or "剩余" in r_over.json()["detail"]


def test_b05_order_ship_blocks_insufficient_inventory():
    headers = {"X-Demo-User": "u-admin"}
    orders = client.get("/api/sales-ads/orders", headers=headers).json()["items"]
    paid_order = next(o for o in orders if o["status"] == "paid" and o["review_status"] == "reviewed")
    item = paid_order["items"][0]

    # Try shipping from wh-fba-uk where US SKU has 0 stock -> must block
    r = client.post(
        f"/api/sales-ads/orders/{paid_order['id']}/ship",
        headers=headers,
        json={
            "order_item_id": item["id"],
            "warehouse_id": "wh-fba-uk",
            "ship_qty": 1,
            "request_key": "req-ship-insufficient-01",
        },
    )
    assert r.status_code == 400
    assert "可用库存不足" in r.json()["detail"]


def test_b08_multicurrency_profit_isolation():
    headers = {"X-Demo-User": "u-admin"}
    r = client.get("/api/finance-rma/profit", headers=headers)
    assert r.status_code == 200
    totals = r.json()["totals_by_currency"]
    # USD and GBP must be reported separately, never summed together
    assert "USD" in totals and "GBP" in totals


def test_a01_langgraph_hitl_replenishment_interrupt_and_resume(monkeypatch):
    # Fixed decision day for the Dec 10 seed, including the overdue Dec 15 PO.
    from datetime import date as snapshot_date
    monkeypatch.setattr("app.domains.procurement.service.decision_day", lambda: snapshot_date(2026, 12, 16))
    # 1. Run Agent 12 (LangGraph HITL pauses at interrupt() and creates pending draft)
    r = client.post(
        "/api/ai/scenarios/smart_replenishment",
        headers={"X-Demo-User": "u-admin"},
        json=confirmation(client, {"sku_code": "SKU-A100", "target_cover_days": 30}),
    )
    assert r.status_code == 200
    data = r.json()
    assert data["demo"] is True
    assert data["requires_approval"] is True
    assert data["draft_ref"] is not None
    draft_id = data["draft_ref"]["draft_id"]
    assert data["draft_ref"]["status"] == "pending_approval"

    # 2. Non-approver (operator) cannot approve draft -> 403
    r_forbid = client.post(
        f"/api/ai/drafts/{draft_id}/approve",
        headers={"X-Demo-User": "u-us-ops"},
        json={"approved": True},
    )
    assert r_forbid.status_code == 403

    # 3. Admin approves -> LangGraph Command(resume=True) + creates real PO!
    r_ok = client.post(
        f"/api/ai/drafts/{draft_id}/approve",
        headers={"X-Demo-User": "u-admin"},
        json={"approved": True, "note": "演示审批通过"},
    )
    assert r_ok.status_code == 200
    approved = r_ok.json()
    assert approved["status"] == "executed"
    assert approved["executed_ref_id"].startswith("PO-")
    assert approved["graph_resume"]["decision"] == "approved"


def test_a02_a03_a06_a07_copilot_rag_and_rbac():
    # A03/A02: Cross-module profit drop question on SKU-A100
    r1 = client.post(
        "/api/ai/chat",
        headers={"X-Demo-User": "u-admin"},
        json={"question": "为什么 SKU-A100 近期利润下降？"},
    )
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["success"] is True
    assert len(b1["evidence"]) >= 2

    # A07: US-only operator asking about UK store / SKU-A400 must be denied (not leaked!)
    r_deny = client.post(
        "/api/ai/chat",
        headers={"X-Demo-User": "u-us-ops"},
        json={"question": "查询英国站 SKU-A400 的库存和利润"},
    )
    assert r_deny.status_code == 200
    assert r_deny.json()["success"] is False
    assert "权限拒绝" in r_deny.json()["summary"]

    # A06 positive: Knowledge question INSIDE KB (业务名词.md) must return cited chunks
    r_kb_ok = client.post(
        "/api/ai/chat",
        headers={"X-Demo-User": "u-admin"},
        json={"question": "FNSKU 和 MSKU 的区别是什么？"},
    )
    assert r_kb_ok.status_code == 200
    assert r_kb_ok.json()["success"] is True
    assert len(r_kb_ok.json()["evidence"]) >= 1

    # A06 negative: Knowledge question outside KB must refuse instead of hallucinating
    r_refuse = client.post(
        "/api/ai/chat",
        headers={"X-Demo-User": "u-admin"},
        json={"question": "公司员工去火星出差的差旅报销标准是多少？"},
    )
    assert r_refuse.status_code == 200
    assert "拒答" in r_refuse.json()["summary"] or "未在" in r_refuse.json()["summary"]


def test_a11_langgraph_parallel_morning_brief():
    r = client.post(
        "/api/ai/scenarios/morning_brief",
        headers={"X-Demo-User": "u-admin"},
        json={},
    )
    assert r.status_code == 200
    body = r.json()
    nodes = [g["node"] for g in body["graph_trace"]]
    assert any("branch_sales_ads" in n for n in nodes)
    assert any("branch_inventory_eta" in n for n in nodes)
    assert any("branch_finance_rma" in n for n in nodes)
    assert len(body["findings"]) >= 2
