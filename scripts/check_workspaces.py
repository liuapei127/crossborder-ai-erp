"""Verify V2.14 workspaces in a running, seeded local demo. No business writes."""

import argparse
from pathlib import Path
import re

from playwright.sync_api import expect, sync_playwright

ROLES = {"u-admin": 11, "u-boss": 10, "u-us-ops": 6, "u-us-ads": 4,
         "u-cs-amy": 2, "u-buyer": 4, "u-warehouse": 2, "u-finance": 7, "u-pm": 7}
PAGES = [
    ("商品中心", 7, ".sku-table tbody tr"),
    ("采购供应链", 4, ".replenishment-queue button"),
    ("销售中心", 0, ".order-table tbody tr"),
    ("广告中心", 8, ".vzDonut svg"),
    ("库存仓储", 7, ".stock-summary"),
    ("物流履约", 6, ".v-filters"),
    ("财务中心", 7, ".vzPair svg"),
    ("售后中心", 6, ".ops-overview summary"),
    ("AI 工作台", 5, "#scenario-morning_brief"),
    ("系统管理", 5, "table tbody tr"),
]


# Admin, 1270 x 800 CSS pixels. In operational modules the disclosure and
# first task control are the anchors. Verify the charts separately on expand.
BASELINE = {
    "商品中心": (282, 150, 340), "采购供应链": (150, None, 208),
    "销售中心": (None, None, 150), "广告中心": (154, 271, 463),
    "库存仓储": (150, 255, 334), "物流履约": (300, 150, 358),
    "财务中心": (150, 258, 385), "售后中心": (194, None, 258),
    "AI 工作台": (183, None, 300), "系统管理": (151, None, 208),
}

DISCLOSURES = {
    "采购供应链": ".vzCompare svg", "销售中心": ".vzPair svg", "库存仓储": ".vzPair svg",
    "物流履约": ".vzCompare svg", "售后中心": ".vzDonut svg",
}


def check_overview(main, name):
    details = main.locator(".ops-overview").first
    chart = details.locator(DISCLOSURES[name]).first
    expect(details).not_to_have_attribute("open", "")
    expect(chart).not_to_be_visible()
    summary = details.locator(":scope > summary")
    summary.click()
    expect(chart).to_be_visible()
    assert chart.bounding_box()["width"] > 150, name
    summary.click()
    expect(chart).not_to_be_visible()


def check_layout(main, name):
    header = main.locator(".bi-head").bounding_box()
    assert header, name
    for key, value in (("x", 242), ("y", 84), ("width", 1010)):
        assert abs(header[key] - value) <= 2, (name, key, header)
    anchor = ".ops-overview" if name in DISCLOSURES and name != "销售中心" else ".vzCard, .v-card"
    for selector, top in zip(("nav", ".vzKpi", anchor), BASELINE[name]):
        if top is None:
            continue
        box = main.locator(selector).first.bounding_box()
        assert box and abs(box["y"] - top) <= 2, (name, selector, top, box)


# The first major panel varies by tab. Keep the original anchors for unchanged screens.
DETAILS = {
    0: [(".d-pad", 295), (".d-note", 305), (".v-card", 295), (".v-card", 295),
        (".bi-panel", 295), (".v-card", 295)],
    1: [(".v-card", y) for y in (402, 420, 468, 447, 402, 402)],
    2: [('section[aria-label="采购风险中心"]', 208), (".v-card", 208), (".d-pad", 266)],
    4: [(".v-card", y) for y in (262, 319, 262, 262, 262, 262, 262)],
    5: [(".v-card", 332)] * 6,
    6: [(".v-card", y) for y in (358, 464, 358, 358, 514)],
    7: [(".v-card", y) for y in (545, 420, 527, 420, 527, 499)],
    8: [(".v-card", 323), (".return-orders", 84), (".ops-overview", 258),
        (".v-card", 383), (".d-note", 258)],
    9: [(".v-card", 239), (".v-row", 239), (".v-card", 239), (".v-card", 239)],
    10: [(".v-card", 208)] * 4,
}


def check(page, url, output, all_roles, details=None):
    pending, errors = set(), []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type in ["warning", "error"] else None)
    page.on("request", lambda r: pending.add(r) if "/api/" in r.url else None)
    page.on("requestfinished", lambda r: pending.discard(r))
    page.on("requestfailed", lambda r: pending.discard(r))
    page.on("response", lambda r: errors.append((r.status, r.url)) if r.status >= 400 else None)
    page.goto(url)
    nav = page.locator('nav[aria-label="主模块导航"]')
    main = page.locator("main")
    tabs = main.locator("nav button")
    states = 0

    def settle():
        for _ in range(150):
            page.wait_for_timeout(100)
            if not pending and not main.locator("p[role=status]").count():
                page.wait_for_timeout(110)
                if not pending:
                    return
        raise AssertionError([r.url for r in pending])

    def inspect(label):
        nonlocal states
        settle()
        states += 1
        text = main.inner_text()
        if not text.strip() or re.search(r"undefined|NaN|Infinity|\[object Object\]", text):
            errors.append((uid, label, "invalid content"))
        if uid == "u-warehouse" and re.search(r"USD|GBP|CNY|[$¥]", text):
            errors.append((uid, label, "money"))
        if main.locator("[role=alert]").count():
            errors.append((uid, label, main.locator("[role=alert]").all_inner_texts()))
        if page.evaluate("document.documentElement.scrollWidth>innerWidth"):
            errors.append((uid, label, "overflow"))

    expect(nav.locator("button")).to_have_count(11)
    for uid, expected in ROLES.items():
        if uid != "u-admin":
            if not all_roles:
                break
            page.get_by_label("切换演示岗位").select_option(uid)
        expect(nav.locator("button")).to_have_count(expected)
        settle()
        for module, name in enumerate(nav.locator("button").all_inner_texts()):
            nav.get_by_role("button", name=name, exact=True).click()
            expect(main.locator("h1")).to_be_visible()
            inspect(name)
            if uid == "u-admin" and name != "经营驾驶舱":
                count, ready = next((count, ready) for title, count, ready in PAGES if title == name)
                expect(tabs).to_have_count(count)
                expect(main.locator(ready).first).to_be_visible()
                if page.viewport_size["width"] == 1270:
                    check_layout(main, name)
                if name in DISCLOSURES:
                    check_overview(main, name)
                if output:
                    output.mkdir(exist_ok=True, parents=True)
                    page.screenshot(path=output / (name + ".png"), animations="disabled")
            if all_roles or details:
                first = tabs.evaluate_all("items=>items.findIndex(b=>b.hasAttribute('aria-current'))")
                for i in range(tabs.count()):
                    if i == first:
                        continue
                    button = tabs.nth(i)
                    label = button.inner_text()
                    button.click()
                    inspect(name + " / " + label)
                    if details and uid == "u-admin" and i > 0:
                        details.mkdir(exist_ok=True, parents=True)
                        page.evaluate("window.scrollTo(0,0)")
                        page.screenshot(path=details / f"d{module}-{i}.png", animations="disabled")
                        if page.viewport_size["width"] == 1270:
                            selector, top = DETAILS[module][i-1]
                            box = main.locator(selector).first.bounding_box() if main.locator(selector).count() else None
                            if not box or abs(box["y"] - top) > 2:
                                errors.append((module, i, selector, top, box and box["y"]))
        print(uid, states, "states checked,", len(errors), "issues", flush=True)
    assert not errors, errors


def check_actions(page):
    """Open forms on the seeded admin account without submitting transactions."""
    main = page.locator("main")
    nav = page.get_by_role("navigation", name="主模块导航")
    dialog = page.get_by_role("dialog")

    def open_page(name):
        nav.get_by_role("button", name=name, exact=True).click()
        selector = next(s for title, _, s in PAGES if title == name)
        expect(main.locator(selector).first).to_be_visible()

    def close():
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()

    open_page("商品中心")
    main.locator("nav button", has_text="竞品监控快照").click()
    expect(main.locator(".snapshot-pair").first).to_contain_text("授权来源")
    open_page("物流履约")
    main.locator("nav button", has_text="轨迹跟踪与异常").click()
    main.get_by_role("button", name="FBA-INB-20261201").click()
    expect(main.locator(".track-node").first).to_be_visible()
    expect(main.locator(".track-stats")).to_contain_text("预计断货空窗")
    nav.get_by_role("button", name="经营驾驶舱", exact=True).click()
    main.locator("nav button", has_text="目标管理与达成预测").click()
    expect(main.locator(".goal-card")).to_have_count(3)
    expect(main.locator(".goal-card").first).to_contain_text("217,000.00")
    expect(main.locator(".goal-card").last).to_contain_text("无历史节奏")

    open_page("采购供应链")
    main.locator("button[aria-pressed]", has_text="A400").click()
    main.get_by_role("button", name="提交 FBA 计划").click()
    expect(dialog.locator("select").nth(0)).to_have_value("wh-fba-uk")
    expect(dialog.locator("select").nth(1)).to_have_value("sku-a400")
    close()
    main.get_by_role("button", name="新建盘点", exact=True).click()
    create = dialog.get_by_role("button", name="生成盘点快照")
    expect(create).to_be_disabled()
    dialog.locator("select").select_option("wh-fba-uk")
    expect(create).to_be_enabled()
    close()

    open_page("销售中心")
    chips = main.locator(".order-queues button")
    expect(chips).to_have_count(6)
    for chip in chips.all():
        chip.click()
        count = int(chip.locator("b").inner_text())
        expect(main.locator(".order-table tbody tr")).to_have_count(min(count, 20))
        if count:
            expect(main.locator(".order-pages")).to_contain_text(f"共 {count} 条")
        else:
            expect(main.locator(".list-empty")).to_be_visible()
    chips.first.click()
    main.locator(".ops-overview > summary").click()
    point = main.locator(".vzPlot [data-vtip]").first
    point.focus()
    expect(page.locator(".vzHint")).to_be_visible()
    expect(point).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator(".vzHint")).not_to_be_visible()

    open_page("广告中心")
    main.locator("nav button", has_text="自动化规则").click()
    drafts = main.get_by_role("button", name="一键生成待批草稿")
    expect(main.get_by_role("row", name=re.compile("高投产放量"))).to_contain_text("加预算 20%")
    expect(drafts).not_to_be_visible()
    main.get_by_role("button", name="一键试跑规则").click()
    expect(main.get_by_text("试跑命中建议", exact=False)).to_be_visible()
    expect(drafts).to_be_visible()

    open_page("售后中心")
    main.get_by_role("button", name="申请仅退款（例外路径）").click()
    expect(dialog).to_contain_text("实时核算剩余可退额度")
    close()

    open_page("AI 工作台")
    main.get_by_role("button", name="人工测试中心").click()
    for label, count in [("全站功能核对表", 123), ("28 个 AI 需求包", 28)]:
        main.get_by_role("button", name=label).click()
        expect(dialog.locator("tbody tr")).to_have_count(count)
        close()
    print("Admin actions passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5174/")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--all-roles", action="store_true")
    parser.add_argument("--details", type=Path)
    parser.add_argument("--actions", action="store_true")
    parser.add_argument("--width", type=int, default=1270)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": args.width, "height": 800})
        page.set_default_timeout(12000)
        check(page, args.url, args.output, args.all_roles, args.details)
        if args.actions:
            if args.all_roles:
                page.get_by_label("切换演示岗位").select_option("u-admin")
                expect(page.locator(".bi-kpi")).to_have_count(4)
            check_actions(page)
        browser.close()
