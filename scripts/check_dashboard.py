"""对照 V2.14 终版首屏，使用独立 Edge 会话检查本地演示站。"""

import argparse
from decimal import Decimal
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


# 终版 HTML 的管理员默认视图。坐标单位为 CSS px，不含浏览器工具栏。
BASELINE = {
    ".ae-side": (0, 0, 196, 593),
    ".ae-top": (196, 0, 1074, 62),
    ".bi-head": (214, 84, 1038, 52),
    ".bi-desk > nav": (214, 150, 1038, 42),
    ".bi-water": (214, 208, 1038, 32),
    ".bi-kpi:first-child": (214, 255, 246, 109),
    ".bi-kpi:last-child": (1006, 255, 246, 109),
    ".bi-panel:first-child": (214, 382, 595),
    ".bi-panel:last-child": (827, 382, 425),
}


def check_dashboard(page, url, output):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: errors.append((r.url, r.status)) if r.status >= 400 else None)
    page.goto(url)
    expect(page.locator(".bi-kpi > span")).to_have_text(
        ["销售收入?", "广告花费?", "退款损耗?", "贡献利润?"]
    )
    expect(page.locator(".bi-desk > nav button")).to_have_count(7)
    expect(page.locator(".bi-title h3")).to_have_text(["经营趋势", "成本与贡献利润结构"])
    page.evaluate("document.fonts.ready")
    for selector, expected in BASELINE.items():
        box = page.locator(selector).bounding_box()
        assert box, selector
        for key, value in zip(("x", "y", "width", "height"), expected):
            assert abs(box[key] - value) <= 2, (selector, key, value, box[key])
    if output:
        page.screenshot(path=output, animations="disabled")

    page.locator(".bi-board summary").click()
    for currency in ["GBP", "USD"]:
        page.locator(".bi-switch button", has_text=currency).click()
        expect(page.locator(".bi-sub").first).to_contain_text(currency)
        expect(page.locator(".bi-donut svg")).to_have_attribute("aria-label", currency + " 销售收入构成")
        for index, amount in enumerate(page.locator(".bi-kpi strong").all_inner_texts(), 2):
            code, number = amount.split()
            assert code == currency, amount
            days = page.locator(f".bi-board summary + div tbody td:nth-child({index})").all_inner_texts()
            assert len(days) == 7
            assert sum(Decimal(v.replace(",", "")) for v in days) == Decimal(number.replace(",", ""))

    page.locator(".bi-board summary").click()
    page.get_by_role("button", name="切换侧栏").click()
    expect(page.locator(".ae-side")).to_have_css("width", "68px")
    page.get_by_role("button", name="切换侧栏").click()
    expect(page.locator(".ae-side")).to_have_css("width", "196px")
    for width in [1440, 1024, 390]:
        page.set_viewport_size({"width": width, "height": 810})
        page.wait_for_function("document.documentElement.scrollWidth <= innerWidth")
        cards = page.locator(".bi-kpi")
        for i in range(4):
            rect = cards.nth(i).bounding_box()
            assert rect and rect["x"] >= 0 and rect["x"] + rect["width"] <= width, (width, rect)
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5174/")
    parser.add_argument("--screenshot", type=Path)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": 1270, "height": 593}, device_scale_factor=1.5)
        check_dashboard(page, args.url, args.screenshot)
        browser.close()
    print("V2.14 dashboard layout, currencies, daily sums and responsive checks passed")
