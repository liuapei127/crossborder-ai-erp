"""P1 提效与风控能力回归测试：FBA 驳回重提/装箱、采购批次含运费成本、退货驳回/运单、订单自动风控。"""
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import FBA_US, SZ, US

client = TestClient(app)


pytestmark = pytest.mark.usefixtures("fresh_demo_db")


def call(method: str, path: str, user: str = "admin", body: dict | None = None, expected: int = 200):
    res = client.request(method, path, headers={"X-Demo-User": user}, json=body)
    assert res.status_code == expected, res.text
    return res.json()


def test_fba_plan_reject_resubmit_and_packing_boxes():
    plan = call("POST", "/api/inventory/fba-plans", "buyer", {
        "from_warehouse_id": SZ, "to_warehouse_id": FBA_US, "store_id": US,
        "items": [{"sku_id": "sku-a100", "planned_qty": 2}],
    })
    sub = call("POST", f"/api/inventory/fba-plans/{plan['id']}/submit", "buyer")
    assert sub["plan_status"] == "submitted"
    rej = call("POST", f"/api/inventory/fba-plans/{plan['id']}/reject", "boss", {"reason": "目的仓近期库容紧张"})
    assert rej["plan_status"] == "rejected" and rej["reject_reason"] == "目的仓近期库容紧张"
    resub = call("POST", f"/api/inventory/fba-plans/{plan['id']}/submit", "buyer")
    assert resub["plan_status"] == "submitted" and resub["reject_reason"] is None
    appv = call("POST", f"/api/inventory/fba-plans/{plan['id']}/approve-lock", "boss")
    assert appv["plan_status"] == "approved"
    packed = call("POST", f"/api/inventory/fba-plans/{plan['id']}/packing", "wh_wang", {
        "box_no": "BOX-001", "carton_count": 2, "weight_kg": 15.5,
        "length_cm": 50, "width_cm": 40, "height_cm": 35, "fnsku_labeled": True,
    })
    assert len(packed["packing_boxes"]) == 1 and packed["packing_boxes"][0]["box_no"] == "BOX-001"


def test_purchase_receive_freight_allocation_and_batch_cost():
    sup_id = call("GET", "/api/procurement/suppliers", "buyer")["items"][0]["id"]
    po = call("POST", "/api/procurement/purchase-orders", "buyer", {
        "supplier_id": sup_id, "warehouse_id": SZ, "sku_id": "sku-a100",
        "ordered_qty": 10, "unit_cost": 10.00, "currency": "USD", "auto_submit": True,
    })
    call("POST", f"/api/procurement/purchase-orders/{po['id']}/approve", "boss", {"note": "批准"})
    rcpt = call("POST", f"/api/procurement/purchase-orders/{po['id']}/receive", "wh_wang", {
        "po_item_id": po["items"][0]["id"],
        "passed_qty": 10, "freight_fee": 25.00, "request_key": "p1-batch-rcv-01",
    })
    assert rcpt["batch_no"].startswith("LOT-")
    assert rcpt["effective_unit_cost"] == pytest.approx(12.5)
    batches = call("GET", "/api/inventory/batches?sku_code=SKU-A100", "buyer")["items"]
    assert any(b["batch_no"] == rcpt["batch_no"] and b["effective_unit_cost"] == pytest.approx(12.5) for b in batches)
    # Warehouse cannot see batch costs
    wh_batches = call("GET", "/api/inventory/batches?sku_code=SKU-A100", "wh_wang")["items"]
    assert all("effective_unit_cost" not in b for b in wh_batches)


def test_rma_reject_and_return_tracking():
    order = call("POST", "/api/sales-ads/orders/import", "us_ops", {
        "store_id": US, "platform_order_no": "AMZ-P1-RMA-01",
        "msku": "US-A100-BLK", "qty": 2, "unit_price": 29.99, "paid": True,
    })["order"]
    call("POST", f"/api/sales-ads/orders/{order['id']}/ship", "us_ops", {
        "order_item_id": order["items"][0]["id"],
        "warehouse_id": FBA_US, "ship_qty": 2, "request_key": "p1-rma-ship-01",
    })
    # Reject a return request
    r1 = call("POST", "/api/finance-rma/returns", "cs_amy", {
        "order_id": order["id"], "sku_id": "sku-a100", "requested_qty": 1,
        "reason_category": "buyer_remorse", "customer_comment": "不想要了",
    })
    rejected = call("POST", f"/api/finance-rma/returns/{r1['id']}/reject", "cs_amy", {"reason": "超出30天无理由退货期"})
    assert rejected["status"] == "rejected" and rejected["reject_reason"] == "超出30天无理由退货期"

    # Authorize another return and attach customer return tracking
    r2 = call("POST", "/api/finance-rma/returns", "cs_amy", {
        "order_id": order["id"], "sku_id": "sku-a100", "requested_qty": 1,
        "reason_category": "quality_defect", "customer_comment": "有异响",
    })
    call("POST", f"/api/finance-rma/returns/{r2['id']}/authorize", "cs_amy")
    tracked = call("POST", f"/api/finance-rma/returns/{r2['id']}/tracking", "cs_amy", {
        "carrier": "UPS", "tracking_no": "1Z999AA10123456784",
    })
    assert tracked["return_carrier"] == "UPS" and tracked["return_tracking_no"] == "1Z999AA10123456784"


def test_order_auto_risk_rule_freezes_high_amount():
    rule = call("POST", "/api/sales-ads/order-rules", "us_ops", {
        "rule_code": "HIGH-AMT-500", "name": "高金额订单拦截", "max_amount": 500.00,
    })
    assert rule["rule_code"] == "HIGH-AMT-500"
    imported = call("POST", "/api/sales-ads/orders/import", "us_ops", {
        "store_id": US, "platform_order_no": "AMZ-RISK-999",
        "msku": "US-A100-BLK", "qty": 20, "unit_price": 30.00, "paid": True,
    })["order"]
    assert imported["status"] == "frozen"
    assert imported["review_status"] == "frozen"
    assert "HIGH-AMT-500" in imported["frozen_reason"]
    # Unfreeze restores paid status
    unfrozen = call("POST", f"/api/sales-ads/orders/{imported['id']}/unfreeze", "us_ops")["order"]
    assert unfrozen["status"] == "paid" and unfrozen["review_status"] == "reviewed"
