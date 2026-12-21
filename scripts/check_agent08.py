"""Exercise a local seeded instance using real UI controls and read-only analysis requests."""
import argparse
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def check(browser, args, width):
    page = browser.new_page(viewport={"width":1280,"height":900})
    page.set_default_timeout(18000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: errors.append((r.url,r.status)) if r.status>=400 else None)
    if args.api:
        def redirect(route):
            url = args.api.rstrip("/") + "/api/" + route.request.url.split("/api/",1)[1]
            route.fulfill(response=route.fetch(url=url))
        page.route("**/api/**", redirect)
    page.goto(args.url)
    nav = page.locator('nav[aria-label="主模块导航"]')
    nav.get_by_role("button", name="财务中心",exact=True).click()
    main = page.locator("main")
    button=main.get_by_role("button",name="分析此 SKU")
    expect(button).to_be_visible()
    page.set_viewport_size({"width":width,"height":900})
    expect(button).to_be_enabled()
    main.get_by_text("分析条件与提问",exact=False).first.click()
    controls=main.locator(".profit-controls")
    controls.get_by_label("分析方式").select_option("quick")
    controls.get_by_label("每期天数").select_option("3")
    expect(main.get_by_text("2026-12-08 ~ 2026-12-10",exact=False).first).to_be_visible()
    button.click()
    dialog=page.get_by_role("dialog")
    result=dialog.locator("#profit-result")
    dialog.get_by_role("button",name="开始诊断").click()
    expect(result).to_contain_text("32.69")
    expect(result).to_contain_text("29.99")
    dialog.get_by_role("button",name="最小化").click()
    controls.get_by_label("每期天数").select_option("7")
    expect(page.locator(".agent-restore")).to_have_count(0)
    expect(result).to_have_count(0)
    controls.get_by_label("分析方式").select_option("auto")
    expect(main.get_by_text("2026-12-04 ~ 2026-12-10",exact=False).first).to_be_visible()
    button.click()
    dialog.get_by_role("button",name="开始诊断").click()
    expect(result).to_contain_text("355.37",timeout=45000)
    expect(result).to_contain_text("119.96")
    result.locator(".diagnosis-tabs").get_by_text("利润拆解",exact=True).click()
    if args.live:
        expect(result.locator(".profit-report")).to_contain_text("模型取证")
    result.locator(".profit-report summary").filter(has_text="退款原因核对").click()
    expect(result.locator(".profit-report")).to_contain_text("RF-20261206")
    result.locator(".profit-report").scroll_into_view_if_needed()
    if args.output:
        args.output.mkdir(exist_ok=True,parents=True)
        page.screenshot(path=args.output/f"finance-{width}.png")
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth"), "finance overflow"
    dialog.get_by_role("button",name="最小化").click()
    controls.get_by_label("店铺").select_option("store-amz-uk")
    expect(result).to_have_count(0)
    button.click()
    dialog.get_by_role("button",name="开始诊断").click()
    expect(result).to_contain_text("243.39")
    assert "SKU-A100" not in result.inner_text()
    page.keyboard.press("Escape")
    page.set_viewport_size({"width":1280,"height":900})
    nav.get_by_role("button", name="AI 工作台",exact=True).click()
    card=main.locator("#scenario-profit_attribution")
    expect(card).to_be_visible()
    page.set_viewport_size({"width":width,"height":900})
    main.get_by_label("分析目标 SKU").fill("SKU-A100")
    expect(card.get_by_role("button", name="利润分析商品 SKU列表")).to_be_visible()
    card.get_by_role("combobox", name="利润分析商品 SKU", exact=True).fill("厨房硅胶垫")
    card.get_by_role("option", name=re.compile("SKU-A200")).click()
    expect(main.get_by_label("分析目标 SKU")).to_have_value("SKU-A100")
    card.locator("summary").click()
    card.get_by_label("店铺").select_option("store-amz-us")
    card.get_by_label("币种").select_option("USD")
    card.get_by_label("分析方式").select_option("quick")
    card.get_by_role("button",name="运行利润分析与归因").click()
    output = dialog.locator("#agent-result")
    tabs = output.get_by_role("group", name="报告视图", exact=True)
    expect(tabs.get_by_role("button")).to_have_text(["诊断概览", "利润拆解", "改善建议", "证据追溯", "执行过程"])
    expect(tabs.get_by_role("button", name="诊断概览")).to_have_attribute("aria-pressed", "true")
    tabs.get_by_role("button", name="利润拆解").click()
    expect(output.locator(".profit-report")).to_contain_text("18.99")
    assert "SKU-A100" not in dialog.locator("#agent-result").inner_text()
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth"), "workbench overflow"
    page.wait_for_load_state("networkidle")
    page.unroute_all(behavior="wait")
    assert not errors,errors
    print("PASS",width,"finance 3d/7d, references, UK switch, workbench, overflow, JS and HTTP")
    page.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--url",default="http://127.0.0.1:5174/")
    parser.add_argument("--api",help="Optional isolated API base URL")
    parser.add_argument("--output",type=Path)
    parser.add_argument("--live",action="store_true")
    args=parser.parse_args()
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge")
        for width in (1280,390):
            check(browser,args,width)
        browser.close()
