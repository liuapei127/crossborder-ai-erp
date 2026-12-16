"""P0 生产就绪能力回归测试：基础档案 CRUD、报关/FNSKU/箱规字段、请款防超付、PO 变更留痕、订单签收闭环。"""
from datetime import date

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


def test_master_data_crud_suppliers_warehouses_stores():
    # Supplier CRUD (buyer / admin)
    call("POST", "/api/procurement/suppliers", "us_ops",
         {"code": "SUP-NEW-01", "name": "新供应链", "currency": "USD"}, 403)
    sup = call("POST", "/api/procurement/suppliers", "buyer",
               {"code": "sup-new-01", "name": "深圳新智造", "lead_time_days": 10, "currency": "USD"})
    assert sup["code"] == "SUP-NEW-01" and sup["lead_time_days"] == 10
    call("POST", "/api/procurement/suppliers", "buyer",
         {"code": "SUP-NEW-01", "name": "重复编码", "currency": "USD"}, 400)
    sup_upd = call("PATCH", f"/api/procurement/suppliers/{sup['id']}", "buyer",
                   {"lead_time_days": 12, "status": "disabled"})
    assert sup_upd["lead_time_days"] == 12 and sup_upd["status"] == "disabled"

    # Warehouse CRUD (admin only)
    call("POST", "/api/inventory/warehouses", "wh_wang",
         {"code": "WH-3PL-01", "name": "美东海外仓", "warehouse_type": "3pl"}, 403)
    wh = call("POST", "/api/inventory/warehouses", "admin",
              {"code": "wh-3pl-01", "name": "美东海外仓", "warehouse_type": "3pl"})
    assert wh["code"] == "WH-3PL-01"
    wh_upd = call("PATCH", f"/api/inventory/warehouses/{wh['id']}", "admin",
                  {"name": "美东海外仓-新泽西", "status": "disabled"})
    assert wh_upd["name"] == "美东海外仓-新泽西" and wh_upd["status"] == "disabled"

    # Store CRUD (admin only)
    call("POST", "/api/catalog/stores", "us_ops",
         {"platform_id": "plat-amz", "store_code": "AMZ-JP-01", "store_name": "日本站",
          "marketplace": "JP", "currency": "USD"}, 403)
    st = call("POST", "/api/catalog/stores", "admin",
              {"platform_id": "plat-amz", "store_code": "AMZ-CA-01", "store_name": "Amazon CA",
               "marketplace": "CA", "currency": "USD"})
    assert st["store_code"] == "AMZ-CA-01"
    st_upd = call("PATCH", f"/api/catalog/stores/{st['id']}", "admin", {"status": "disabled"})
    assert st_upd["status"] == "disabled"


def test_sku_customs_carton_and_listing_fnsku():
    sku = call("POST", "/api/catalog/skus", "admin", {
        "sku_code": "SKU-P0-900", "title": "智能宠物喂食器", "sale_price": 69.99,
        "unit_cost": 18.50, "currency": "USD", "hs_code": "8509809000",
        "declared_name": "Automatic Pet Feeder", "declared_value": 22.00,
        "origin_country": "CN", "carton_qty": 12, "carton_length_cm": 55.0,
        "carton_width_cm": 42.0, "carton_height_cm": 38.0, "carton_weight_kg": 14.5,
    })
    assert sku["hs_code"] == "8509809000" and sku["carton_qty"] == 12
    assert sku["declared_value"] == 22.0 and sku["carton_weight_kg"] == 14.5

    lst = call("POST", "/api/catalog/listings", "admin", {
        "store_id": US, "sku_id": sku["id"], "asin": "B099999999",
        "msku": "US-P0-900", "fnsku": "X001P0900Z", "title": "Smart Pet Feeder",
    })
    assert lst["fnsku"] == "X001P0900Z"


def test_payment_overpay_guard_and_po_change_log():
    # Create, submit, approve a PO (20 * 9.0 = 180.00), then test payment overpay guard
    sup_id = call("GET", "/api/procurement/suppliers", "buyer")["items"][0]["id"]
    po = call("POST", "/api/procurement/purchase-orders", "buyer", {
        "supplier_id": sup_id, "warehouse_id": SZ, "sku_id": "sku-a100",
        "ordered_qty": 20, "unit_cost": 9.0, "currency": "USD", "auto_submit": True,
    })
    call("POST", f"/api/procurement/purchase-orders/{po['id']}/approve", "boss", {"note": "同意"})
    call("POST", "/api/finance-rma/payment-requests", "fin_wu",
         {"po_id": po["id"], "amount": 100.00})
    call("POST", "/api/finance-rma/payment-requests", "fin_wu",
         {"po_id": po["id"], "amount": 81.00}, 400)

    item_id = po["items"][0]["id"]
    changed = call("POST", f"/api/procurement/purchase-orders/{po['id']}/changes", "buyer", {
        "reason": "工厂原料涨价并延后交期",
        "expected_date": date(2026, 12, 28).isoformat(),
        "po_item_id": item_id,
        "new_ordered_qty": 100,
        "new_unit_cost": 9.5,
    })
    assert changed["pending"]
    call("POST", f"/api/procurement/order-change-requests/{changed['request_id']}", "boss", {"approved": True, "note": "复核调价"})
    updated = call("GET", f"/api/procurement/purchase-orders/{po['id']}", "buyer")
    assert updated["items"][0]["ordered_qty"] == 100 and updated["items"][0]["unit_cost"] == 9.5
    detail = call("GET", f"/api/procurement/purchase-orders/{po['id']}", "buyer")
    assert len(detail["changes"]) == 1 and detail["changes"][0]["reason"] == "工厂原料涨价并延后交期"


def test_order_fulfillment_channel_and_deliver_flow():
    order = call("POST", "/api/sales-ads/orders/import", "us_ops", {
        "store_id": US, "platform_order_no": "AMZ-P0-DELIVER-01",
        "msku": "US-A100-BLK", "qty": 1, "unit_price": 29.99,
        "paid": True, "fulfillment_channel": "fbm",
    })["order"]
    assert order["fulfillment_channel"] == "fbm"
    call("POST", f"/api/sales-ads/orders/{order['id']}/deliver", "us_ops", None, 400)
    call("POST", f"/api/sales-ads/orders/{order['id']}/ship", "us_ops", {
        "order_item_id": order["items"][0]["id"],
        "warehouse_id": FBA_US, "ship_qty": 1, "request_key": "p0-ship-01",
    })
    delivered = call("POST", f"/api/sales-ads/orders/{order['id']}/deliver", "us_ops")
    assert delivered["order"]["status"] == "delivered" and delivered["order"]["delivered_at"] is not None
    # Idempotent replay
    replay = call("POST", f"/api/sales-ads/orders/{order['id']}/deliver", "us_ops")
    assert replay["idempotent_replay"] is True and replay["order"]["status"] == "delivered"
    # Delivered order remains eligible for refundable summary
    summary = call("GET", f"/api/finance-rma/orders/{order['id']}/refundable-summary", "cs_amy")
    assert float(summary["remaining_refundable"]) == pytest.approx(29.99)
