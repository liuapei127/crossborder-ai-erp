"""Read-only dialog and drawer checks against the seeded V2.14 demo."""
import argparse
from pathlib import Path
from playwright.sync_api import expect, sync_playwright
from check_workspaces import PAGES

# Prototype capture index, module, tab, trigger, expected CSS width
CASES = [
    (0, 8, 0, "申请仅退款（例外路径）", 620),
    (1, 8, 0, "模拟接收买家来信", 540),
    (2, 8, 2, "发起退货申请", 670),
    (3, 1, 0, "添加产品（建档查重）", 670),
    (4, 1, 2, "新增多站点独立 Listing", 670),
    (5, 1, 3, "新增报价版本", 670),
    (6, 1, 5, "人工登记授权竞品快照", 670),
    (7, 2, 2, "新建采购单", 670),
    (8, 3, 0, "手工建单", 670),
    (9, 4, 1, "新建广告活动", 670),
    (10, 4, 1, "调预算草稿", 670),
    (11, 4, 4, "新建规则", 670),
    (12, 4, 5, "登记新素材", 670),
    (13, 4, 6, "登记站外记录", 670),
    (14, 5, 0, "新建盘点", 670),
    (15, 5, 0, "新建调拨计划", 670),
    (16, 6, 1, "起草发货计划", 670),
    (17, 6, 2, "录入轨迹节点", 670),
    (26, 6, 2, "标记异常", 670),
    (27, 6, 2, "登记运费账单", 670),
    (18, 7, 3, "发起供应商请款", 670),
    (19, 9, 4, "全站功能核对表", 670),
    (20, 9, 4, "28 个 AI 需求包", 670),
    (21, 10, 0, "新增演示员工", 670),
    (22, 10, 0, "重置密码", 670),
    (23, 0, 2, "调整目标", 670),
    (24, 0, 0, "待办", 548),
    (25, 0, 0, "全局 Copilot", 1180),
]


def check(page, url, output):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: errors.append((r.status, r.url)) if r.status >= 400 else None)
    # Keep the drawer read-only even if the demo user has unread handoffs.
    def preview_todos(route):
        route.fulfill(response=page.request.get(
            route.request.url.rsplit("/", 1)[0], headers={"X-Demo-User": "u-admin"}
        ))

    page.route("**/api/system/todos/mark-all-read", preview_todos)
    page.goto(url)
    nav = page.get_by_role("navigation", name="主模块导航").locator("button")
    main = page.locator("main")
    dialog = page.get_by_role("dialog")
    expect(nav).to_have_count(11)
    prev = None
    if output:
        output.mkdir(exist_ok=True, parents=True)
    for index, module, tab, label, width in CASES:
        print(index, label, end=" ", flush=True)
        if prev != module:
            nav.nth(module).click()
            expect(main.locator(PAGES[module-1][2] if module else ".bi-kpi").first).to_be_visible()
            prev = module
        if module != 3:
            main.locator("nav button").nth(tab).click()
        scope = page.locator(".ae-top") if index in (24, 25) else main
        trigger = scope.get_by_role("button", name=label).first
        trigger.click()
        expect(dialog).to_be_visible()
        if index == 0:
            expect(dialog.locator(".d-balance")).to_be_visible()
        if index == 25:
            prompt = dialog.get_by_role("textbox", name="向 Copilot 提问")
            prompt.fill("查询英国站 SKU-A400 的库存和利润")
            assert prompt.bounding_box()["width"] >= 1000
            assert prompt.evaluate("e => e.scrollWidth <= e.clientWidth")
        page.wait_for_timeout(220)
        box = dialog.bounding_box()
        print(round(box["width"]), round(box["height"]), flush=True)
        assert abs(box["width"] - width) < 2, label
        assert dialog.evaluate("d=>d.contains(document.activeElement)"), label
        assert box["y"] >= 0 and box["height"] <= 800
        if output:
            page.screenshot(path=output / f"m{index}.png")
        if index == 0:
            dialog.get_by_role("spinbutton").fill("99999")
            expect(dialog.get_by_role("alert")).to_contain_text("超出可退余额")
            expect(dialog.get_by_role("button", name="提交仅退款例外审批")).to_be_disabled()
            proof = dialog.get_by_label("凭证编号")
            proof.fill("TEST-PROOF")
            order = dialog.locator("select").first
            order.select_option(index=1)
            order.select_option(index=0)
            expect(dialog.locator(".d-balance")).to_be_visible()
            expect(proof).to_have_value("")
            expect(dialog.get_by_role("alert")).not_to_be_visible()
        page.set_viewport_size({"width": 390, "height": 740})
        page.wait_for_timeout(120)
        assert dialog.evaluate("d=>d.getBoundingClientRect().right<=innerWidth && d.scrollWidth<=d.clientWidth+1"), label
        if index == 25:
            short_height = prompt.bounding_box()["height"]
            prompt.fill("查询英国站 SKU-A400 的库存和利润，并按仓库列出最近七天的库存变化。")
            assert prompt.bounding_box()["height"] > short_height
            assert prompt.evaluate("e => e.scrollWidth <= e.clientWidth && e.scrollHeight <= e.clientHeight + 1")
            assert dialog.locator("footer").evaluate("e => e.scrollWidth <= e.clientWidth")
        page.set_viewport_size({"width": 1270, "height": 800})
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()
        expect(trigger).to_be_focused()
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5174/")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", args=["--disable-lcd-text"])
        page = browser.new_page(viewport={"width": 1270, "height": 800})
        page.set_default_timeout(7000)
        check(page, args.url, args.output)
        browser.close()
