"""对照 V2.14 终版首屏，使用独立 Edge 会话检查本地演示站。"""

import argparse
from decimal import Decimal
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


# 终版 HTML 的管理员默认视图。坐标单位为 CSS px，不含浏览器工具栏。
BASELINE = {
    ".ae-side": (0, 0, 224, 593),
    ".ae-top": (224, 0, 1046, 62),
    ".bi-head": (242, 84, 1010, 52),
    ".bi-desk > nav": (242, 150, 1010, 42),
    ".bi-water": (242, 208, 1010, 32),
    ".bi-kpi:first-child": (242, 255, 239, 109),
    ".bi-kpi:last-child": (1013, 255, 239, 109),
    ".bi-panel:first-child": (242, 382, 579),
    ".bi-panel:last-child": (839, 382, 413),
}


def check_review(page, output=None):
    review = page.locator(".bi-review")
    summary = review.locator("summary")
    summary.click()
    for currency in ["GBP", "USD"]:
        page.locator(".bi-switch button", has_text=currency).click()
        expect(page.locator(".bi-sub").first).to_contain_text(currency)
        expect(page.locator(".bi-donut svg")).to_have_attribute("aria-label", currency + " 销售收入构成")
        expect(summary).to_contain_text(currency)
        daily = review.get_by_role("table", name=f"每日经营数据（{currency}）")
        structure = review.get_by_role("table", name=f"收入结构（{currency}）")
        expect(structure).to_be_visible()
        for index, amount in enumerate(page.locator(".bi-kpi strong").all_inner_texts(), 2):
            code, number = amount.split()
            assert code == currency, amount
            days = daily.locator(f"tbody td:nth-child({index})").all_inner_texts()
            assert len(days) == 7
            assert sum(Decimal(v.replace(",", "")) for v in days) == Decimal(number.replace(",", ""))
            expect(daily.locator(f"tfoot td:nth-child({index})")).to_have_text(number)
        expect(structure.locator("tfoot td").first).to_have_text(daily.locator("tfoot td").first.inner_text())
        expect(structure.locator(".bi-share")).to_have_text(page.locator(".bi-key b").all_inner_texts())

    if output:
        page.mouse.move(0, 0)
        review.screenshot(path=output, animations="disabled")
    original = page.viewport_size
    for width in [1440, 390]:
        page.set_viewport_size({"width": width, "height": 810})
        left, right = [table.bounding_box() for table in review.get_by_role("table").all()]
        if width == 1440:
            assert left["y"] == right["y"] and left["x"] + left["width"] < right["x"]
        else:
            assert left["y"] + left["height"] < right["y"]
        assert review.locator("table").evaluate_all("tables => tables.every(t => t.offsetWidth <= t.parentElement.clientWidth)")
    page.set_viewport_size(original)
    summary.click()
    expect(review.locator("table").first).to_be_hidden()


def check_dashboard(page, url, output, review_only=False):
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
    if review_only:
        check_review(page, output)
        assert not errors, errors
        return
    for selector, expected in BASELINE.items():
        box = page.locator(selector).bounding_box()
        assert box, selector
        for key, value in zip(("x", "y", "width", "height"), expected):
            assert abs(box[key] - value) <= 2, (selector, key, value, box[key])
    if output:
        page.screenshot(path=output, animations="disabled")

    check_review(page)
    page.get_by_role("button", name="切换侧栏").click()
    expect(page.locator(".ae-side")).to_have_css("width", "68px")
    page.get_by_role("button", name="切换侧栏").click()
    expect(page.locator(".ae-side")).to_have_css("width", "224px")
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
    parser.add_argument("--review-only", action="store_true", help="仅核对经营明细、币种联动和窄屏布局")
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": 1270, "height": 593}, device_scale_factor=1.5)
        check_dashboard(page, args.url, args.screenshot, args.review_only)
        browser.close()
    print("Dashboard review passed" if args.review_only else "V2.14 dashboard layout, currencies, daily sums and responsive checks passed")
