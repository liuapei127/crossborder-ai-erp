"""Verify V2.14 workspaces in a running, seeded local demo. No business writes."""

import argparse
from pathlib import Path
import re

from playwright.sync_api import expect, sync_playwright

ROLES = {"u-admin": 11, "u-boss": 5, "u-us-ops": 5, "u-us-ads": 4,
         "u-cs-amy": 2, "u-buyer": 3, "u-warehouse": 2, "u-finance": 5}
PAGES = [
    ("商品中心", 7, ".sku-table tbody tr"),
    ("采购供应链", 3, ".vzCompare svg"),
    ("销售中心", 0, ".vzPair svg"),
    ("广告中心", 8, ".vzDonut svg"),
    ("库存仓储", 7, ".vzPair svg"),
    ("物流履约", 6, ".vzCompare svg"),
    ("财务中心", 7, ".vzPair svg"),
    ("售后中心", 6, ".vzDonut svg"),
    ("AI 工作台", 5, "#scenario-morning_brief"),
    ("系统管理", 5, "table tbody tr"),
]


# V2.14-final HTML, admin, 1270 × 800 CSS pixels.
# Values are top edges of navigation, KPI row and first main card.
BASELINE = {
    "商品中心": (324, 192, 382), "采购供应链": (150, None, 208),
    "销售中心": (None, 150, 277), "广告中心": (154, 271, 463),
    "库存仓储": (150, 261, 388), "物流履约": (300, 150, 358),
    "财务中心": (150, 258, 385), "售后中心": (194, None, 258),
    "AI 工作台": (185, None, 303), "系统管理": (151, None, 208),
}


def check_layout(main, name):
    header = main.locator(".bi-head").bounding_box()
    assert header, name
    for key, value in (("x", 214), ("y", 84), ("width", 1038)):
        assert abs(header[key] - value) <= 2, (name, key, header)
    for selector, top in zip(("nav", ".vzKpi", ".vzCard, .v-card"), BASELINE[name]):
        if top is None:
            continue
        box = main.locator(selector).first.bounding_box()
        assert box and abs(box["y"] - top) <= 2, (name, selector, top, box)


def check(page, url, output, all_roles):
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
        for name in nav.locator("button").all_inner_texts():
            nav.get_by_role("button", name=name, exact=True).click()
            expect(main.locator("h1")).to_be_visible()
            inspect(name)
            if uid == "u-admin" and name != "经营驾驶舱":
                count, ready = next((count, ready) for title, count, ready in PAGES if title == name)
                expect(tabs).to_have_count(count)
                expect(main.locator(ready).first).to_be_visible()
                if page.viewport_size["width"] == 1270:
                    check_layout(main, name)
                if output:
                    output.mkdir(exist_ok=True, parents=True)
                    page.screenshot(path=output / (name + ".png"), animations="disabled")
            if all_roles:
                first = tabs.evaluate_all("items=>items.findIndex(b=>b.hasAttribute('aria-current'))")
                for i in range(tabs.count()):
                    if i == first:
                        continue
                    button = tabs.nth(i)
                    label = button.inner_text()
                    button.click()
                    inspect(name + " / " + label)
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
    chips = main.locator(".v-strip button")
    expect(chips).to_have_count(4)
    for chip in chips.all():
        chip.click()
        expect(main.locator("table tbody tr")).to_have_count(int(chip.locator("b").inner_text()))
    point = main.locator(".vzPlot [data-vtip]").first
    point.focus()
    expect(page.locator(".vzHint")).to_be_visible()
    expect(point).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator(".vzHint")).not_to_be_visible()

    open_page("售后中心")
    main.get_by_role("button", name="申请仅退款（例外路径）").click()
    expect(dialog).to_contain_text("实时核算剩余可退额度")
    close()

    open_page("AI 工作台")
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
    parser.add_argument("--actions", action="store_true")
    parser.add_argument("--width", type=int, default=1270)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": args.width, "height": 800})
        page.set_default_timeout(12000)
        check(page, args.url, args.output, args.all_roles)
        if args.actions:
            if args.all_roles:
                page.get_by_label("切换演示岗位").select_option("u-admin")
                expect(page.locator(".bi-kpi")).to_have_count(4)
            check_actions(page)
        browser.close()
