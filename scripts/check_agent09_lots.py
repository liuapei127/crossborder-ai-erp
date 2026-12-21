"""Write acceptance for a dedicated Agent09 SQLite fixture. Never reset or write a shared demo."""
import argparse
import sqlite3
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from agent_response import agent_result

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "backend/data/agent09-outbound.db"
OUTPUT = DB.parent / "agent09-outbound-check"
WEB = "http://127.0.0.1:5209"
API = "http://127.0.0.1:8109"
HEADERS = {"X-Demo-User": "u-admin"}
SCENE = "/api/ai/scenarios/return_insights"


def sql(query, *params):
    with sqlite3.connect(DB.as_uri()+"?mode=ro", uri=True) as db:
        return db.execute(query, params).fetchall()


def post(page, path, **payload):
    response = page.request.post(WEB+path, headers=HEADERS, data=payload)
    assert response.ok, (path, response.status, response.text())
    return response.json()


def verify_isolated(page):
    if not DB.is_file() or DB.is_symlink():
        raise RuntimeError("缺少独立验收库")
    for host in (WEB, API):
        health = page.request.get(host+"/api/health").json()
        if health.get("app_env") != "demo" or health.get("database_backend") != "sqlite":
            raise RuntimeError("仅允许本地 SQLite 演示实例")
    probe = post(page, SCENE, sku_code="SKU-A100", extra={"days":1, "mode":"rules"})
    trace = probe["trace_id"]
    traces = page.request.get(API+"/api/ai/traces?limit=10", headers=HEADERS).json()["items"]
    if not (any(t["trace_id"] == trace for t in traces) and
            sql("SELECT id FROM ai_analyses WHERE trace_id=?", trace)):
        raise RuntimeError("代理、后端和独立库不匹配，拒绝写入")


def inspect_units(page, width, ret, receipts, serial, tracking):
    main = page.locator("main")
    main.locator(".v-strip").get_by_role("button", name="待质检").click()
    row = main.locator("tr").filter(has=page.locator('[id="rma-ref-'+ret["return_no"]+'"]'))
    row.get_by_role("button", name="授权退货").click()
    row.get_by_role("button", name="登记退件标签").click()
    dialog = page.get_by_role("dialog")
    page.set_viewport_size({"width":width, "height":940})
    dialog.get_by_label("退件承运商").fill("DemoCarrier")
    dialog.get_by_label("退件面单号").fill(tracking)
    dialog.get_by_role("button", name="保存退件标签").click()
    expect(dialog).not_to_be_visible()
    page.set_viewport_size({"width":1366, "height":940})
    row.get_by_role("button", name="质检入库").click()
    page.set_viewport_size({"width":width, "height":940})
    dialog.get_by_label("次品隔离").fill("1")
    dialog.get_by_label("良品可售").fill("1")
    dialog.get_by_label("核对退件标签和序列号").check()
    save = dialog.get_by_role("button", name="确认质检入库")
    expect(save).to_be_disabled()
    dialog.get_by_label("实收面单号").fill(tracking)
    dialog.get_by_label("次品 1 序列号").fill(serial+"A")
    dialog.get_by_label("次品 1 实物批号").fill(receipts[0]["batch_no"])
    dialog.get_by_label("良品 1 实物批号").fill(receipts[1]["batch_no"])
    expect(save).to_be_enabled()
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    from check_agent09 import snapshot
    before = snapshot(DB)
    page.screenshot(path=OUTPUT/f"unit-{width}.png")
    dialog.get_by_label("实收面单号").fill("NOT-MY-LABEL")
    with page.expect_response(WEB+"/api/inventory/rma/"+ret["id"]+"/qc-receive") as wrong:
        save.click()
    assert wrong.value.status == 409
    expect(dialog.get_by_role("alert")).to_contain_text("面单与当前退货单不符")
    assert snapshot(DB)==before
    dialog.get_by_label("实收面单号").fill(tracking)
    with page.expect_response(WEB+"/api/inventory/rma/"+ret["id"]+"/qc-receive") as response:
        save.click()
    qc = response.value.json()
    assert len(qc["txn_nos"])==2, qc
    expect(dialog).not_to_be_visible()
    page.set_viewport_size({"width":1366, "height":940})
    print("QC", ret["return_no"], qc["txn_nos"], flush=True)
    return qc["txn_nos"]


def check(browser, width, units=False):
    page = browser.new_page(viewport={"width":1366, "height":940})
    page.set_default_timeout(12000)
    verify_isolated(page)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type=="error" and
            not (units and "409 (Conflict)" in m.text) else None)
    page.on("response", lambda r: errors.append((r.url,r.status)) if r.status>=400 and
            not (units and r.status==409 and r.url.endswith("/qc-receive")) else None)
    key = "LOT-"+uuid4().hex[:10]
    receipts = [post(page, "/api/procurement/purchase-orders/po-2026-001/receive",
                     request_key=key+str(i), po_item_id="poi-001", passed_qty=3,
                     damaged_qty=1, hold_qty=1) for i in (1,2)]
    sale = post(page, "/api/sales-ads/orders/import", store_id="store-amz-us", platform_order_no=key,
                msku="US-A100-BLK", qty=3, unit_price=12, fulfillment_channel="fbm")["order"]
    page.goto(WEB)
    nav = page.locator('nav[aria-label="主模块导航"]')
    nav.get_by_role("button", name="销售中心", exact=True).click()
    main = page.locator("main")
    search = main.get_by_label("搜索订单号、平台单号或 SKU")
    search.fill(key)
    search.press("Enter")
    row = main.locator("tr").filter(has_text=sale["order_no"])
    row.get_by_role("button", name="发货", exact=True).click()
    page.set_viewport_size({"width":width, "height":940})
    dialog = page.get_by_role("dialog")
    warehouse = dialog.get_by_label("发货仓库")
    warehouse.select_option("wh-sz-cn")
    dialog.get_by_label("本次发货数量").fill("3")
    send = dialog.get_by_role("button", name="确认出库并生成运单")
    first, second = [dialog.get_by_label(r["batch_no"]+" 出库件数",exact=True) for r in receipts]
    first.fill("1")
    expect(send).to_be_disabled()
    warehouse.select_option("wh-fba-us")
    expect(dialog).to_contain_text("无可选采购批次")
    warehouse.select_option("wh-sz-cn")
    expect(first).to_have_value("")
    first.fill("1")
    finder = dialog.get_by_label("查找采购批号")
    if finder.count():
        finder.fill("MISSING-LOT")
        expect(dialog).to_contain_text("本仓没有匹配的批号")
        finder.fill(receipts[1]["batch_no"])
        expect(first).to_have_count(0)
    second.fill("3")
    expect(send).to_be_disabled()
    second.fill("2")
    expect(send).to_be_enabled()
    expect(dialog).to_contain_text(receipts[0]["batch_no"]+" × 1")
    serial = "UNIT-"+uuid4().hex[:12]
    tracking = "PARCEL-"+uuid4().hex[:12]
    if units:
        dialog.get_by_text("登记出库序列号（可选）").click()
        dialog.get_by_label(receipts[0]["batch_no"]+" 序列号").fill(serial+"A")
        second_sn = dialog.get_by_label(receipts[1]["batch_no"]+" 序列号")
        second_sn.fill(serial+"A")
        expect(send).to_be_disabled()
        second_sn.fill(serial+"B\n"+serial+"C")
        expect(send).to_be_enabled()
    send.scroll_into_view_if_needed()
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    page.screenshot(path=OUTPUT/f"pick-{width}.png")
    ship = "/api/sales-ads/orders/"+sale["id"]+"/ship"
    with page.expect_response(WEB+ship) as response:
        send.click()
    sent = response.value.json()
    assert sent["order_status"]=="shipped", sent
    again = post(page, ship, **response.value.request.post_data_json)
    assert again["idempotent_replay"] and again["inventory_txn_no"]==sent["inventory_txn_no"]
    for n, receipt in enumerate(receipts,1):
        assert sql("SELECT qty_remaining FROM inventory_batches WHERE batch_no=?",receipt["batch_no"]) == [(3-n,)]
    ret = post(page, "/api/finance-rma/returns", order_id=sale["id"], sku_id="sku-a100", requested_qty=2 if units else 1,
         reason_category="packaging_damaged", customer_comment="The box arrived crushed. Please inspect the packaging.")
    expect(dialog).not_to_be_visible()
    page.set_viewport_size({"width":1366, "height":940})
    nav.get_by_role("button", name="售后中心", exact=True).click()
    if units:
        qc_txns = inspect_units(page,width,ret,receipts,serial,tracking)
        from check_agent09 import snapshot
        before = snapshot(DB)
    main.get_by_role("button", name="Agent 09 售后洞察").click()
    page.set_viewport_size({"width":width, "height":940})
    panel = page.get_by_role("dialog").locator(".ri09")
    panel.get_by_label("内部 SKU").fill("SKU-A100")
    panel.get_by_label("反馈来源").select_option("return")
    panel.get_by_label("每期天数").fill("1")
    if width<600:
        panel.get_by_label("分析方式").select_option("rules")
    with page.expect_response(WEB+SCENE,timeout=90000) as response:
        panel.get_by_role("button", name="分析客诉").click()
    data = agent_result(response.value)
    print(width, data["trace_id"], data["model_used"], sent["shipment_no"],sent["inventory_txn_no"],flush=True)
    if width>=600:
        assert "qwen:" in data["model_used"], data["limitations"]
    if units:
        assert serial not in str(data) and tracking not in str(data)
        assert all(txn in str(data) for txn in qc_txns)
        assert before==snapshot(DB)
    panel.get_by_text("证据追溯", exact=True).click()
    for n, receipt in enumerate(receipts,1):
        card = panel.locator("article").filter(has_text=receipt["batch_no"])
        expect(card).to_contain_text(f"发货批次 {receipt['batch_no']} · {n} 件")
        card.get_by_text("核对运单与质检流水").click()
        if units:
            expect(card).to_contain_text(ret["return_no"])
            expect(card).to_contain_text("初检次品隔离" if n==1 else "初检良品可售")
        check_status = ("退件批次已确认" if n==1 else "退件批次候选") if units else "退件批次仍待核"
        for value in ("已确认",check_status,"PO-20261201-001",sent["shipment_no"],
                      sent["inventory_txn_no"],receipt["receipt_no"],receipt["inventory_txn_no"]):
            expect(card).to_contain_text(value)
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    first_card = panel.locator("article").filter(has_text=receipts[0]["batch_no"])
    first_card.evaluate("e=>e.scrollIntoView({block:'center'})")
    page.screenshot(path=OUTPUT/f"trace-{width}.png")
    assert not errors, errors
    print("PASS", width, sale["order_no"], [r["batch_no"] for r in receipts], flush=True)
    page.close()


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--units", action="store_true")
    args = parser.parse_args()
    if args.units:
        DB = DB.with_name("agent09-returns.db")
        OUTPUT = DB.parent / "agent09-returns-check"
    OUTPUT.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        for width in (1366,390):
            check(browser,width,args.units)
        browser.close()
