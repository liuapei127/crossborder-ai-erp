"""Edge acceptance on an isolated SQLite fixture only. Keeps all generated orders."""
import argparse
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from agent_response import agent_result

import check_agent09_lots as fixture
from check_agent09 import snapshot
from check_agent09_lots import WEB, SCENE, sql, post, verify_isolated


def check(browser, width, output):
    page = browser.new_page(viewport={"width":1366, "height":940})
    page.set_default_timeout(17000)
    verify_isolated(page)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type=="error" and
            "400 (Bad Request)" not in m.text else None)
    page.on("response", lambda r: errors.append((r.url,r.status)) if r.status>=400 and
            not (r.status==400 and r.url.endswith("/ship")) else None)

    key = "RS-"+uuid4().hex[:12]
    serial = "SN-"+uuid4().hex[:12]
    intake = post(page,"/api/procurement/purchase-orders/po-2026-001/receive",
                  request_key=key,po_item_id="poi-001",passed_qty=1,damaged_qty=0,hold_qty=0)
    batch = intake["batch_no"]

    def sale(index):
        return post(page,"/api/sales-ads/orders/import",store_id="store-amz-us",
                    platform_order_no=key+index,msku="US-A100-BLK",qty=1,unit_price=15,
                    fulfillment_channel="fbm")["order"]

    def rma(order, index):
        ret = post(page,"/api/finance-rma/returns",order_id=order["id"],sku_id="sku-a100",requested_qty=1,
                   reason_category="packaging_damaged",customer_comment="Packaging was crushed.")
        url = "/api/finance-rma/returns/"+ret["id"]+"/"
        post(page,url+"authorize")
        post(page,url+"tracking",carrier="Demo",tracking_no=key+index)
        return ret

    first = sale("A")
    original = post(page,"/api/sales-ads/orders/"+first["id"]+"/ship",ship_qty=1,
                    warehouse_id="wh-sz-cn",order_item_id=first["items"][0]["id"],request_key=key+"-ship",
                    batch_allocations=[dict(batch_no=batch,qty=1,serial_numbers=[serial])])
    ret = rma(first,"1")
    receipt = post(page,"/api/inventory/rma/"+ret["id"]+"/qc-receive",sellable_qty=1,request_key=key+"-qc",
                   return_scan=dict(tracking_no=key+"1",items=[dict(bucket="sellable",serial_no=serial)]))
    receipt_no = receipt["txn_nos"][0]
    second = sale("B")
    page.goto(WEB)
    nav = page.locator('nav[aria-label="主模块导航"]')
    main = page.locator("main")
    nav.get_by_role("button",name="销售中心",exact=True).click()
    search = main.get_by_label("搜索订单号、平台单号或 SKU")
    search.fill(key+"B")
    search.press("Enter")
    main.locator("tr").filter(has_text=second["order_no"]).get_by_role("button",name="发货",exact=True).click()
    page.set_viewport_size({"width":width,"height":940})
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("发货仓库").select_option("wh-sz-cn")
    expect(dialog.get_by_label(batch+" 出库件数")).to_be_disabled()
    dialog.get_by_label(batch+" 复售件数").fill("1")
    send = dialog.get_by_role("button", name="确认出库并生成运单")
    expect(send).to_be_disabled()
    sn = dialog.get_by_label(batch+" 序列号")
    sn.fill(serial+"X")
    ship = WEB+"/api/sales-ads/orders/"+second["id"]+"/ship"
    before = snapshot(fixture.DB)
    with page.expect_response(ship) as bad:
        send.click()
    assert bad.value.status==400
    expect(dialog.get_by_role("alert")).to_contain_text("复售数量")
    assert before==snapshot(fixture.DB)
    sn.fill(serial)
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    page.screenshot(path=output/f"pick-{width}.png")
    with page.expect_response(ship) as response:
        send.click()
    sent = response.value.json()
    assert sent["batch_allocations"]==[dict(batch_no=batch,qty=1,resale_qty=1)]
    again = post(page,ship[len(WEB):],**response.value.request.post_data_json)
    assert again["idempotent_replay"] and again["shipment_no"]==sent["shipment_no"]
    assert sql("SELECT qty_remaining FROM inventory_batches WHERE batch_no=?",batch)==[(0,)]
    expect(dialog).not_to_be_visible()
    next_ret = rma(second,"2")
    page.set_viewport_size({"width":1366, "height":940})
    nav.get_by_role("button",name="售后中心",exact=True).click()
    main.locator(".v-strip").get_by_role("button",name="待质检").click()
    row = main.locator("tr").filter(has=page.locator('[id="rma-ref-'+next_ret["return_no"]+'"]'))
    row.get_by_role("button",name="质检入库").click()
    page.set_viewport_size({"width":width,"height":940})
    dialog.get_by_label("次品隔离").fill("1")
    dialog.get_by_label("核对退件标签和序列号").check()
    dialog.get_by_label("实收面单号").fill(key+"2")
    dialog.get_by_label("次品 1 序列号").fill(serial)
    with page.expect_response(WEB+"/api/inventory/rma/"+next_ret["id"]+"/qc-receive") as qc:
        dialog.get_by_role("button",name="确认质检入库").click()
    damage = qc.value.json()["txn_nos"][0]
    expect(dialog).not_to_be_visible()
    page.set_viewport_size({"width":1366, "height":940})
    main.get_by_role("button",name="Agent 09 售后洞察").click()
    page.set_viewport_size({"width":width,"height":940})
    panel = page.get_by_role("dialog").locator(".ri09")
    panel.get_by_label("内部 SKU").fill("SKU-A100")
    panel.get_by_label("反馈来源").select_option("return")
    panel.get_by_label("每期天数").fill("1")
    if width<600:
        panel.get_by_label("分析方式").select_option("rules")
    before = snapshot(fixture.DB)
    with page.expect_response(WEB+SCENE, timeout=90000) as response:
        panel.get_by_role("button",name="分析客诉").click()
    report = agent_result(response.value)
    assert serial not in str(report) and key+"1" not in str(report)
    assert width<600 or "qwen:" in report["model_used"]
    panel.get_by_text("证据追溯", exact=True).click()
    cards = panel.locator("article").filter(has_text=batch)
    expect(cards).to_have_count(2)
    recent = cards.filter(has_text=next_ret["return_no"])
    expect(recent).to_contain_text("原序列号复售 1 件")
    expect(recent).to_contain_text(receipt_no)
    expect(recent).to_contain_text(damage)
    expect(recent).to_contain_text("初检次品隔离")
    old = cards.filter(has_text=ret["return_no"])
    expect(old).to_contain_text("初检良品可售")
    expect(old).not_to_contain_text("原序列号复售")
    for card, dispatch in [(old,original),(recent,sent)]:
        card.get_by_text("核对运单与质检流水").click()
        for ident in (dispatch["shipment_no"],dispatch["inventory_txn_no"],intake["receipt_no"],"退件批次已确认"):
            expect(card).to_contain_text(ident)
    recent.evaluate("e=>e.scrollIntoView({block:'center'})")
    page.screenshot(path=output/f"history-{width}.png")
    assert not errors,errors
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    assert snapshot(fixture.DB)==before
    print("PASS",width,report["model_used"],report["trace_id"],batch,original["shipment_no"],ret["return_no"],
          receipt_no,sent["shipment_no"],next_ret["return_no"],damage,flush=True)
    page.close()


def prepare_demo(browser):
    """Leave one synthetic piece and its second sale ready for a manual scan."""
    page = browser.new_page()
    verify_isolated(page)
    key, serial = "RS-READY-09","DEMO09-UNIT-001"
    if sql("SELECT id FROM sales_orders WHERE platform_order_no IN (?,?)",key,key+"-FIRST"):
        print("Existing example retained",key)
        page.close()
        return
    batch = post(page,"/api/procurement/purchase-orders/po-2026-001/receive",
                 request_key=key,po_item_id="poi-001",passed_qty=1,damaged_qty=0,hold_qty=0)["batch_no"]
    raw = dict(store_id="store-amz-us",msku="US-A100-BLK",qty=1,unit_price=15,fulfillment_channel="fbm")
    original = post(page,"/api/sales-ads/orders/import",platform_order_no=key+"-FIRST",**raw)["order"]
    post(page,"/api/sales-ads/orders/"+original["id"]+"/ship",ship_qty=1,warehouse_id="wh-sz-cn",
         order_item_id=original["items"][0]["id"],request_key=key+"-out",
         batch_allocations=[dict(batch_no=batch,qty=1,serial_numbers=[serial])])
    ret = post(page,"/api/finance-rma/returns",order_id=original["id"],sku_id="sku-a100",
               requested_qty=1,reason_category="buyer_remorse",customer_comment="Changed my mind.")
    prefix = "/api/finance-rma/returns/"+ret["id"]+"/"
    post(page,prefix+"authorize")
    post(page,prefix+"tracking",carrier="Demo",tracking_no=key+"-parcel")
    post(page,prefix+"qc-receive",sellable_qty=1,request_key=key+"-qc",
         return_scan=dict(tracking_no=key+"-parcel",items=[dict(bucket="sellable",serial_no=serial)]))
    pending = post(page,"/api/sales-ads/orders/import",platform_order_no=key,**raw)["order"]
    response = page.request.get(WEB+"/api/sales-ads/orders/"+pending["id"]+"/outbound-lots",
        params={"order_item_id":pending["items"][0]["id"],"warehouse_id":"wh-sz-cn"},headers=fixture.HEADERS)
    match = next(x for x in response.json()["items"] if x["batch_no"]==batch)
    assert match["remaining"]==0 and match["resale_available"]==1 and serial not in response.text()
    print("READY",key,pending["order_no"],batch,ret["return_no"])
    page.close()


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare-demo",action="store_true")
    args = parser.parse_args()
    fixture.DB = fixture.DB.with_name("agent09-resale.db")
    output = fixture.DB.parent/"agent09-resale-check"
    output.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge")
        if args.prepare_demo:
            prepare_demo(browser)
        else:
            for width in (1366,390):
                check(browser,width,output)
        browser.close()
