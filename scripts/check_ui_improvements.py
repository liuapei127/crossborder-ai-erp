"""Read-only regression suite for the ERP operations UI using a seeded local demo.

Playwright holds a few reads to check loading and failure states. All requests
that could change data are blocked. Only PO, freeze, unfreeze, review and shipping submissions
with explicit fixtures below receive simulated success responses.
"""

import argparse
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

SIZES = {
    "short": (1280, 594), "phone": (390, 844), "tablet": (1024, 710), "narrow": (320, 668),
}


def check(page, url, output=None):
    errors, writes, simulated, results = [], [], [], {}
    review_state = "pending_verify"
    fixtures = {
        "/api/procurement/purchase-orders": "po",
        "/api/sales-ads/orders/so-0066/freeze": "freeze",
        "/api/sales-ads/orders/so-0066/unfreeze": "unfreeze",
        "/api/sales-ads/orders/so-0066/review": "review",
        "/api/sales-ads/orders/so-0066/ship": "ship",
    }

    def protect(route):
        nonlocal review_state
        req = route.request
        path = urlsplit(req.url).path
        if req.method in ("GET", "HEAD", "OPTIONS"):
            if review_state != "pending_verify" and path == "/api/sales-ads/orders":
                # Refresh the simulated order without changing the demo database.
                data = route.fetch().json()
                for row in data["items"]:
                    if row["id"] == "so-0066":
                        if review_state == "frozen":
                            row.update(status="frozen", review_status="frozen", previous_status="paid")
                        else:
                            row.update(review_status="reviewed", frozen_reason=None)
                route.fulfill(json=data)
            else:
                route.continue_()
            return
        action = fixtures.get(path)
        if req.method != "POST" or not action:
            writes.append((req.method, path))
            route.abort()
            return
        body = req.post_data_json if req.post_data else {}
        simulated.append((action, body))
        if action == "po":
            route.fulfill(json={"id": "preview-po", "po_no": "PREVIEW",
                                "status": "submitted" if body["auto_submit"] else "draft"})
        elif action in ("freeze", "unfreeze", "review"):
            review_state = {"freeze": "frozen", "unfreeze": "pending_verify", "review": "reviewed"}[action]
            route.fulfill(json={"order": {"order_no": "SO-US-88431", "review_status": review_state}})
        else:
            route.fulfill(json={"shipment_no": "PREVIEW", "inventory_txn_no": "PREVIEW", "remaining_available": 3})

    page.route("**/api/**", protect)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url, wait_until="domcontentloaded")
    main = page.locator("main")
    sidebar = page.get_by_role("navigation", name="主模块导航")
    dialog = page.get_by_role("dialog")
    expect(sidebar.locator("button")).to_have_count(11)
    expect(main.locator(".bi-kpi").first).to_be_visible()
    if output:
        output.mkdir(exist_ok=True, parents=True)

    def shot(name):
        if output:
            page.mouse.move(0, 0)
            page.screenshot(path=output / (name + ".png"), animations="disabled")

    def size(key):
        w, h = SIZES[key]
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(120)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), key

    def module(label):
        sidebar.get_by_role("button", name=label, exact=True).click()

    def close():
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()

    def search(text):
        page.keyboard.press("Control+k")
        dialog.get_by_label("搜索内容").fill(text)
        dialog.get_by_role("button", name=re.compile(re.escape(text))).first.click()
        expect(dialog).not_to_be_visible()

    def hold_read(path, start, check_pending):
        waiting = []

        def hold(route):
            assert route.request.method == "GET"
            waiting.append(route)

        page.route("**" + path, hold)
        start()
        for _ in range(120):
            if waiting:
                break
            page.wait_for_timeout(50)
        assert waiting, path
        check_pending()
        page.unroute("**" + path, hold)
        for route in waiting:
            route.continue_()

    def while_loading(key):
        expect(main.locator(".data-pending")).to_contain_text("正在加载")
        page.wait_for_timeout(2000)
        expect(main.locator(".data-pending")).to_be_visible()
        expect(main.locator(".vzKpi, table, .list-empty")).to_have_count(0)
        shot(key + "-loading")

    # Sidebar and mobile navigation share the same authorization scope.
    results["sidebar"] = sidebar.evaluate("e=>[e.clientHeight,e.scrollHeight]")
    assert results["sidebar"][0] == results["sidebar"][1]
    expect(page.locator(".ae-side button")).to_have_count(11)
    expect(page.get_by_role("button", name="重置演示数据")).to_have_count(0)
    page.locator(".ae-toggle").click()
    expect(page.locator(".ae-toggle")).to_have_attribute("aria-expanded", "false")
    page.locator(".ae-toggle").click()
    page.locator(".ae-demo").click()
    expect(dialog.get_by_role("progressbar")).to_be_visible()
    expect(dialog.locator("section")).to_have_count(2)
    shot("demo-tools")
    close()
    size("phone")
    page.get_by_role("button", name="全部模块", exact=True).click()
    expect(dialog.locator(".ae-module-menu button")).to_have_count(11)
    shot("modules-phone")
    dialog.get_by_role("button", name="系统管理").click()
    expect(main.locator(".system")).to_be_visible()
    size("short")
    print("Navigation checked", flush=True)

    hold_read("/api/catalog/skus", lambda: module("商品中心"), lambda: while_loading("catalog"))
    rows = main.locator(".sku-table tbody tr")
    expect(rows).to_have_count(5)
    field = main.get_by_label("搜索商品")
    field.fill("SKU-A100")
    expect(rows).to_have_count(1)
    search("SKU-A400")
    expect(field).to_have_value("SKU-A400")
    expect(rows).to_have_count(1)
    expect(rows).to_have_attribute("aria-selected", "true")
    expect(rows).to_contain_text("SKU-A400")
    expect(rows).to_be_in_viewport()
    expect(main.locator(".current-sku")).to_contain_text("SKU-A400")
    main.locator(".bi-more summary").click()
    for action in ("生成资料", "优化 Listing"):
        expect(main.get_by_role("button", name=action + "（SKU-A400）")).to_be_visible()
    shot("catalog-search")
    page.keyboard.press("Escape")
    main.locator("nav button").nth(1).click()
    expect(main.locator(".d-head h3").first).to_contain_text("SKU-A400")
    main.locator("nav button").nth(4).click()
    expect(main.locator(".sku-chips button[aria-pressed=true]")).to_contain_text("SKU-A400")
    main.locator("nav button").first.click()
    field.fill("SKU-TEST-NO-MATCH")
    expect(rows).to_have_count(0)
    empty = main.locator(".list-empty")
    expect(empty).to_contain_text("没有匹配的商品")
    expect(main.locator(".bi-more button", has_text="生成资料")).to_be_disabled()
    shot("catalog-empty")
    main.get_by_role("button", name="清除筛选").click()
    expect(rows).to_have_count(5)
    add = main.get_by_role("button", name=re.compile("添加产品"))
    expect(add).to_have_count(1)
    add.click()
    expect(dialog.locator(".sku-extract")).not_to_have_attribute("open", "")
    expect(dialog.get_by_placeholder("如 SKU-A600")).to_be_focused()
    expect(dialog.get_by_text("填入示例资料")).not_to_be_visible()
    shot("catalog-add")
    dialog.get_by_text("粘贴供应商资料自动填写").click()
    dialog.get_by_text("演示样例与查重测试").click()
    dialog.get_by_role("button", name="填入示例资料").click()
    dialog.get_by_role("button", name="提取并填写").click()
    expect(dialog.get_by_placeholder("如 SKU-A600")).to_have_value("SKU-A600")
    dialog.get_by_role("button", name=re.compile("填入 A100")).click()
    expect(dialog.get_by_role("alert")).to_contain_text("已有该 SKU")
    close()
    print("Product selection and creation checked", flush=True)

    # Verify both currencies retain their own rows and only the current one is sent.
    module("采购供应链")
    expect(main.locator(".replenishment-queue")).to_be_in_viewport()
    expect(main.locator(".vzCompare svg").first).not_to_be_visible()
    shot("procurement")
    main.locator("nav button", has_text="采购订单").click()
    create = main.get_by_role("button", name="新建采购单").first
    create.click()
    currency = dialog.get_by_label("采购单币种")
    dialog.get_by_label("采购单供应商").select_option(index=1)
    dialog.get_by_label("第 1 行 SKU").select_option("sku-a100")
    dialog.get_by_label("第 1 行采购数量").fill("75")
    dialog.get_by_role("button", name="添加明细").click()
    dialog.get_by_label("第 2 行 SKU").select_option("sku-a200")
    dialog.get_by_label("第 2 行采购数量").fill("48")
    total = dialog.locator(".po-total strong")
    expect(total).to_contain_text("920.40")
    usd = dialog.locator("input[type=number]").evaluate_all("fields => fields.map(e=>e.value)")
    currency.select_option("GBP")
    expect(dialog.locator(".po-parked")).to_contain_text("2 行")
    shot("po-gbp")
    dialog.get_by_label("第 1 行 SKU").select_option("sku-a400")
    dialog.get_by_label("第 1 行采购数量").fill("18")
    dialog.get_by_label("第 1 行单价").fill("12.35")
    expect(total).to_contain_text("222.30")
    dialog.get_by_role("button", name=re.compile("切回 USD")).click()
    expect(total).to_contain_text("920.40")
    assert usd == dialog.locator("input[type=number]").evaluate_all("fields=>fields.map(e=>e.value)")
    expect(dialog.get_by_label("第 1 行 SKU")).to_have_value("sku-a100")
    expect(dialog.get_by_label("第 2 行 SKU")).to_have_value("sku-a200")
    currency.select_option("GBP")
    expect(total).to_contain_text("222.30")
    currency.select_option("USD")
    results["usd_restored"] = total.inner_text()
    submit = dialog.get_by_role("button", name="保存并提交审批")
    draft = dialog.get_by_role("button", name="保存为草稿")
    body = dialog.locator(".v-dialog-body")
    for device in ("short", "phone", "narrow"):
        size(device)
        for bottom in (False, True):
            body.evaluate("(e,bottom)=>e.scrollTop=bottom ? e.scrollHeight : 0", bottom)
            for control in (submit, draft, total):
                expect(control).to_be_in_viewport(ratio=1)
            assert dialog.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        shot("po-" + device)
    size("short")
    submit.click()
    expect(dialog).not_to_be_visible()
    action, payload = simulated[-1]
    assert action == "po" and payload["auto_submit"] and payload["currency"] == "USD"
    assert [i["ordered_qty"] for i in payload["items"]] == [75, 48]
    expect(main.get_by_text(re.compile("PREVIEW.*已保存"))).to_be_visible()
    create.click()
    expect(dialog.locator(".po-parked")).to_have_count(0)
    currency.select_option("GBP")
    dialog.get_by_label("采购单供应商").select_option(index=1)
    dialog.get_by_label("第 1 行 SKU").select_option("sku-a400")
    dialog.get_by_label("第 1 行单价").fill("0")
    expect(draft).to_be_disabled()
    dialog.get_by_label("第 1 行单价").fill("10")
    draft.click()
    expect(dialog).not_to_be_visible()
    action, payload = simulated[-1]
    assert action == "po" and not payload["auto_submit"] and payload["currency"] == "GBP"
    assert len(payload["items"]) == 1
    create.click()
    for i, sku in enumerate(("sku-a100", "sku-a200", "sku-a300", "sku-a500"), 1):
        if i > 1:
            dialog.get_by_role("button", name="添加明细").click()
        dialog.get_by_label(f"第 {i} 行 SKU").select_option(sku)
    expect(dialog.locator(".po-line")).to_have_count(4)
    expect(dialog.locator(".po-hint")).to_contain_text("4 行")
    for device in ("short", "phone", "narrow"):
        size(device)
        body.evaluate("e=>e.scrollTop=e.scrollHeight")
        last = dialog.get_by_label("第 4 行单价")
        expect(last).to_be_in_viewport(ratio=1)
        expect(submit).to_be_in_viewport(ratio=1)
        expect(draft).to_be_in_viewport(ratio=1)
        assert last.bounding_box()["y"] + last.bounding_box()["height"] < dialog.locator("footer").bounding_box()["y"]
        assert body.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        shot("po-four-" + device)
    close()
    size("short")
    print("Purchase editor checked", flush=True)

    module("销售中心")
    table = main.locator(".order-table")
    queue = main.locator(".order-queues")
    scroll = main.locator(".orders-scroll")
    expect(queue).to_be_visible()
    expect(table.locator("tbody tr")).to_have_count(20)
    expect(main.get_by_role("button", name="刷新订单")).to_have_attribute("title", "刷新订单")
    first = table.locator("tbody tr").first
    expect(first).to_be_in_viewport()
    results["order_first_y"] = round(first.bounding_box()["y"])
    assert results["order_first_y"] < 450
    expect(table).not_to_contain_text(re.compile("shipped|paid|reviewed|pending_verify"))
    shot("orders")
    main.get_by_role("button", name="下一页").click()
    expect(main.locator(".order-pages")).to_contain_text("第 21")
    scroll.evaluate("e=>e.scrollTop=e.scrollHeight*0.65")
    expect(queue).to_be_in_viewport()
    assert abs(table.locator("thead th").first.bounding_box()["y"] - scroll.bounding_box()["y"]) <= 2
    shot("orders-page-2")
    size("phone")
    table.locator("tbody tr").nth(14).scroll_into_view_if_needed()
    expect(queue).to_be_in_viewport()
    assert queue.bounding_box()["y"] >= page.locator(".ae-top").bounding_box()["height"] - 1
    shot("orders-scrolled-phone")
    size("short")
    queue.get_by_text(re.compile("未收款")).first.click()
    expect(empty).to_contain_text("当前筛选条件下没有符合的订单")
    shot("orders-empty")
    main.get_by_role("button", name="清除筛选").click()
    expect(table.locator("tbody tr")).to_have_count(20)
    queue.get_by_text(re.compile("待核实")).first.click()
    expect(table.locator("tbody tr")).to_have_count(1)
    expect(first).to_contain_text("SO-US-88431")
    expect(first).to_contain_text("地址")
    expect(first.get_by_role("button", name="发货", exact=True)).to_have_count(0)
    first.get_by_role("button", name="核实订单").click()
    expect(dialog).to_contain_text("地址")
    expect(dialog).to_contain_text("审核通过后才能发货")
    expect(dialog).to_contain_text("已付款")
    shot("review")
    close()
    assert len(simulated) == 2
    main.locator(".ops-overview>summary").click()
    expect(main.locator(".vzPair svg").first).to_be_visible()
    expect(main.locator(".trend-scope")).to_contain_text("USD")
    verify_metric = main.locator(".vzKpi", has_text="待核实")
    expect(verify_metric).to_contain_text("1 单")
    shot("orders-metrics")
    verify_metric.press("Enter")
    expect(main.locator(".order-scope")).to_contain_text("USD")
    expect(table.locator("tbody tr")).to_have_count(1)
    expect(first).to_contain_text("SO-US-88431")
    main.locator(".ops-overview>summary").click()
    search("SO-US-88431")
    expect(main.get_by_label("搜索订单号、平台单号或 SKU")).to_have_value("SO-US-88431")
    expect(table.locator("tbody tr[data-hit=true]")).to_be_in_viewport()
    expect(main.locator(".order-scope")).to_contain_text("SO-US-88431")
    results["order_match_y"] = round(first.bounding_box()["y"])
    shot("order-match")
    size("tablet")
    results["tablet_order_width"] = scroll.evaluate("e=>[e.clientWidth,e.scrollWidth]")
    assert results["tablet_order_width"][0] == results["tablet_order_width"][1]
    assert first.locator("td").first.evaluate("e=>getComputedStyle(e).position") == "sticky"
    shot("order-tablet")
    first.locator(".order-more summary").click()
    expect(first.get_by_role("button", name="冻结订单")).to_be_in_viewport(ratio=1)
    expect(first.locator(".order-id")).to_be_in_viewport(ratio=1)
    assert scroll.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    shot("order-tablet-more")
    first.locator(".order-more summary").click()
    for device in ("phone", "narrow"):
        size(device)
        expect(first.locator(".order-id")).to_contain_text("SO-US-88431")
        expect(first.locator(".order-risk")).to_contain_text("地址")
        expect(first.get_by_role("button", name="核实订单")).to_be_visible()
        first.get_by_role("button", name="金额与明细").click()
        expect(first.locator(".order-money")).to_contain_text("149.95")
        expect(first.locator(".order-lines")).to_contain_text("SKU-A100")
        assert first.evaluate("e => e.scrollWidth <= e.clientWidth+1")
        first.scroll_into_view_if_needed()
        shot("order-" + device)
        first.get_by_role("button", name="收起明细").click()
    size("short")
    first.locator(".order-more summary").click()
    first.get_by_role("button", name="冻结订单").click()
    dialog.get_by_role("button", name="确认冻结").click()
    expect(first.get_by_role("button", name="解冻")).to_be_visible()
    expect(first.get_by_role("button", name="发货", exact=True)).to_have_count(0)
    first.get_by_role("button", name="解冻").click()
    expect(main).to_contain_text("仍需核实订单后才能发货")
    expect(first.locator(".order-risk")).to_contain_text("待核实")
    expect(first.get_by_role("button", name="发货", exact=True)).to_have_count(0)
    first.get_by_role("button", name="核实订单").click()
    dialog.get_by_role("button", name="确认核实并通过").click()
    expect(dialog).not_to_be_visible()
    expect(first.get_by_role("button", name="发货")).to_be_visible()
    assert simulated[-1][0] == "review"
    first.get_by_role("button", name="发货").click()
    expect(dialog).to_contain_text("已审核通过")
    expect(dialog.get_by_text("防重复提交编号")).to_be_visible()
    dialog.get_by_role("button", name="确认出库并生成运单").click()
    expect(dialog).not_to_be_visible()
    assert simulated[-1][0] == "ship" and simulated[-1][1]["request_key"].startswith("ship-SO-US-88431-")
    print("Order states, drill-down, scrolling, mobile and simulated approval checked", flush=True)

    balances = "/api/inventory/balances"
    hold_read(balances, lambda: module("库存仓储"), lambda: while_loading("stock"))
    expect(main.locator(".stock-summary .vzKpi")).to_have_count(4)
    expect(main.locator(".stock-summary")).to_contain_text("622 件")
    expect(main.locator(".stock-summary")).to_contain_text("7 件")
    expect(main.locator(".stock-summary")).to_contain_text("2 款")
    inventory_row = main.locator(".inventory tbody tr").first
    expect(inventory_row).to_be_in_viewport()
    results["inventory_first_y"] = round(inventory_row.bounding_box()["y"])
    shot("stock")

    def while_refreshing():
        expect(main.get_by_role("status").first).to_contain_text("更新")
        expect(main.locator(".stock-summary")).to_contain_text("622 件")
        shot("stock-refresh")

    refresh = main.get_by_role("button", name="刷新", exact=True)
    hold_read(balances, refresh.click, while_refreshing)
    expect(refresh).to_be_enabled()
    main.get_by_label("全部授权仓库").select_option("SZ-CN")
    expect(main.locator(".stock-summary")).not_to_contain_text("FBA 可售")
    main.get_by_role("button", name="清空筛选").click()
    module("销售中心")
    expect(queue).to_be_visible()

    def unavailable(route):
        route.fulfill(status=503, json={"detail": "模拟的库存读取失败"})

    page.route("**" + balances, unavailable)
    module("库存仓储")
    expect(main.locator(".data-error")).to_be_visible()
    expect(main.locator(".vzKpi")).to_have_count(0)
    shot("stock-error")
    page.unroute("**" + balances, unavailable)
    main.get_by_role("button", name="重新加载").click()
    expect(main.locator(".stock-summary")).to_contain_text("622 件")
    def zero_stock(route):
        data = route.fetch().json()
        for row in data["items"]:
            if row["stock_pool"] == "B_FBA":
                row.update(available=0, on_hand=0, reserved=0, damaged=0, inspection_hold=0, cover_days=0)
        route.fulfill(json=data)

    page.route("**" + balances, zero_stock)
    refresh.click()
    expect(main.locator(".stock-summary .vzKpi", has_text="FBA 可售").locator("strong")).to_have_text("0 件")
    shot("stock-zero-simulated")
    page.unroute("**" + balances, zero_stock)
    refresh.click()
    expect(main.locator(".stock-summary")).to_contain_text("622 件")
    print("Initial, refreshing, zero, unavailable and retry states checked", flush=True)

    module("售后中心")
    main.locator("nav button", has_text="Feedback管理").click()
    size("phone")
    expect(main.get_by_text("当前分类暂无店铺反馈。")).to_be_visible()
    shot("feedback-empty")
    size("short")
    module("AI 工作台")
    expect(main.get_by_role("button", name="人工审批与执行记录")).to_be_visible()
    expect(main.get_by_text("全站功能核对表")).to_have_count(0)
    expect(main.get_by_text("28 个 AI 需求包")).to_have_count(0)
    expect(main).not_to_contain_text(re.compile("HITL|运行验收|火星"))
    shot("ai")
    main.get_by_role("button", name="人工测试中心").click()
    expect(main.get_by_text("全站功能核对表")).to_be_visible()
    expect(main.get_by_text("28 个 AI 需求包")).to_be_visible()
    expect(main.get_by_role("button", name=re.compile("运行全部"))).to_be_visible()
    shot("ai-tests")

    switch = page.get_by_label("切换演示岗位")
    switch.select_option("u-warehouse")
    expect(sidebar.locator("button")).to_have_count(2)
    expect(main.locator(".inventory")).to_be_visible()
    expect(main.locator(".stock-filters")).to_contain_text("深圳仓 · SZ-CN")
    expect(main).to_contain_text("本岗位未覆盖 FBA 仓")
    expect(main).not_to_contain_text(re.compile("FBA 可售|低于安全线|GBP|USD|利润"))
    expect(main.locator(".stock-summary .vzKpi")).to_have_count(2)
    shot("warehouse")
    main.locator(".ops-overview>summary").click()
    expect(main.locator(".vzPlot svg").first).to_be_visible()
    expect(main.locator(".ops-overview")).not_to_contain_text("FBA")
    main.locator(".ops-overview>summary").click()
    size("phone")
    page.get_by_role("button", name="全部模块", exact=True).click()
    expect(dialog.locator(".ae-module-menu button")).to_have_count(2)
    close()
    size("short")
    starters = {}
    for uid in ["u-warehouse", "u-buyer", "u-cs-amy", "u-us-ops", "u-us-ads", "u-finance", "u-boss", "u-pm", "u-admin"]:
        if uid != "u-warehouse":
            with page.expect_response(lambda r: "/api/system/me" in r.url) as response:
                switch.select_option(uid)
            assert response.value.ok
        trigger = page.get_by_role("button", name="全局 Copilot", exact=True)
        trigger.click()
        examples = dialog.locator(".cp-examples")
        expect(examples).to_be_visible()
        prompts = examples.inner_text()
        starters[uid] = prompts.splitlines()
        assert "火星" not in prompts
        if uid == "u-warehouse":
            assert "深圳仓" in prompts and not re.search("利润|金额|英国|广告", prompts)
            shot("copilot-warehouse")
        if uid in ("u-us-ops", "u-us-ads"):
            assert "英国" not in prompts
        if uid == "u-buyer":
            assert "补货" in prompts
        if uid == "u-admin":
            assert "查询英国站 SKU-A400 的库存和利润" in prompts
        close()

    results["starters"] = starters
    results["simulated_actions"] = [name for name, _ in simulated]
    assert results["simulated_actions"] == ["po", "po", "freeze", "unfreeze", "review", "ship"]
    assert not writes and not errors, (writes, errors)
    if output:
        (output / "flow-results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("All 13 UI regressions passed. No business writes.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5174/")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        tab = browser.new_page(viewport={"width": 1280, "height": 594}, locale="zh-CN")
        tab.set_default_timeout(10000)
        try:
            check(tab, args.url, args.output)
        finally:
            browser.close()
