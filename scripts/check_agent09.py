"""Read-only Edge checks against the separate, seeded localhost Agent 09 instance."""
import argparse
import hashlib
import sqlite3
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from agent_response import agent_result


def snapshot(path):
    with sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True) as db:
        names = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        return {name: hashlib.sha256(repr(db.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall())
                                     .encode()).hexdigest() for (name,) in names if name != "ai_analyses"}


def check(browser, width, args):
    page = browser.new_page(viewport={"width":1366, "height":940}, permissions=["clipboard-read","clipboard-write"])
    page.set_default_timeout(25000)
    errors, responses = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type=="error" and "400 (Bad Request)" not in m.text else None)

    def inspect(r):
        if r.url.endswith("/api/ai/scenarios/return_insights"):
            responses.append(r)
        elif r.status >= 400:
            errors.append((r.url,r.status))

    page.on("response", inspect)
    page.goto(args.url)
    nav = page.locator('nav[aria-label="主模块导航"]')
    nav.get_by_role("button", name="售后中心", exact=True).click()
    main = page.locator("main")
    launch = main.get_by_role("button", name="Agent 09 售后洞察")
    expect(launch).to_be_visible()
    page.set_viewport_size({"width":width, "height":940})
    launch.click()
    panel = page.get_by_role("dialog").locator(".ri09")
    action = panel.get_by_role("button", name="分析客诉")
    sku = panel.get_by_label("内部 SKU")
    result = panel.locator(".ri-result")
    action.click()
    expect(result).to_contain_text("5 笔独立订单",timeout=65000)
    expect(result.locator("dl").first.locator("dd")).to_have_text(["12","5","7","5","2"])
    expect(result.locator("details dl dd")).to_have_text(["5","3","7","8","5","2","2","1","3"])
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    panel.evaluate("e=>e.scrollIntoView({block:'start'})")
    page.screenshot(path=args.output/f"rma-{width}.png")
    result.get_by_text("执行过程", exact=True).click()
    expect(result).to_contain_text("qwen:")
    expect(result).to_contain_text("模型选择")
    result.get_by_text("改善建议", exact=True).click()
    result.get_by_text("复制质检复核建议",exact=True).first.click()
    assert "复测" in page.evaluate("navigator.clipboard.readText()")
    result.get_by_text("复制供应商沟通草案",exact=True).first.click()
    assert "尚待核实" in page.evaluate("navigator.clipboard.readText()")
    result.get_by_text("证据追溯", exact=True).click()
    expect(result).to_contain_text("缺少关联")
    result.get_by_role("button", name="查看原单 REV-US-103").first.click()
    expect(main.locator("#rma-ref-REV-US-103")).to_be_in_viewport()
    launch.click()
    # Change scope while the live query is still in flight. A late result must not replace the new scope.
    with page.expect_response("**/api/ai/scenarios/return_insights", timeout=65000) as pending:
        action.click()
        panel.get_by_label("分析方式").select_option("rules")
    pending.value.finished()
    page.wait_for_load_state("networkidle")
    expect(result).to_have_count(0)
    panel.get_by_label("店铺").select_option("store-amz-uk")
    panel.get_by_label("反馈来源").select_option("review")
    action.click()
    result.get_by_text("证据追溯", exact=True).click()
    expect(result).to_contain_text("REV-UK-204")
    assert "REV-US" not in result.inner_text()
    panel.get_by_text("修改条件", exact=True).click()
    panel.get_by_label("每期天数").fill("3")
    panel.get_by_label("截止日").fill("2020-01-01")
    expect(result).to_have_count(0)
    action.click()
    expect(result).to_contain_text("本期无可用反馈")
    panel.get_by_text("修改条件", exact=True).click()
    sku.fill("SKU INVALID")
    action.click()
    expect(panel.get_by_role("alert")).to_contain_text("请核对")
    sku.fill("SKU-A400")
    panel.get_by_label("截止日").fill("2026-12-11")
    action.click()
    result.get_by_text("证据追溯", exact=True).click()
    expect(result).to_contain_text("REV-UK-204")
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    page.set_viewport_size({"width":1366, "height":940})
    page.keyboard.press("Escape")
    nav.get_by_role("button", name="AI 工作台",exact=True).click()
    card = main.locator("#scenario-return_insights")
    expect(card).to_be_visible()
    page.set_viewport_size({"width":width, "height":940})
    main.get_by_label("分析目标 SKU").fill("SKU-A100")
    card.get_by_role("button",name="运行售后与退货洞察").click()
    output = page.get_by_role("dialog").locator("#agent-result")
    expect(output).to_contain_text("独立订单", timeout=65000)
    tabs = output.get_by_role("group", name="报告视图", exact=True)
    tabs.get_by_role("button", name="执行过程").click()
    expect(output).to_contain_text("qwen:")
    tabs.get_by_role("button", name="诊断概览").click()
    assert "SKU-A400" not in output.inner_text()
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    output.evaluate("e=>e.scrollIntoView({block:'start'})")
    page.screenshot(path=args.output/f"workbench-{width}.png")
    assert [r.status for r in responses] == [200,200,200,200,400,200,200]
    traces = page.request.get(args.api+"/api/ai/traces?limit=40",headers={"X-Demo-User":"u-admin"}).json()["items"]
    ids = [agent_result(r)["trace_id"] for r in responses if r.status==200]
    assert all(any(t["trace_id"]==i for t in traces) for i in ids)
    assert not errors,errors
    print("PASS", width, "traces at",args.api, ids,flush=True)
    page.close()


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url",default="http://127.0.0.1:5209/")
    parser.add_argument("--api",default="http://127.0.0.1:8109")
    parser.add_argument("--output",type=Path,default=Path("backend/data/agent09-check"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    dbfile = Path("backend/data/erp_demo.db")
    before = snapshot(dbfile)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        for width in (1366,390):
            check(browser,width,args)
        browser.close()
    assert snapshot(dbfile) == before
    print("Business table hashes unchanged:",len(before))
