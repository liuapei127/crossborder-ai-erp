"""Read-only Edge check of the demo's governed, offline model channel."""
import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from agent_response import agent_result


def verify(browser, url, out, width):
    p = browser.new_page(viewport={"width": 1440, "height": 940})
    p.set_default_timeout(30000)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    health = p.request.get(url + "/api/health").json()
    assert health["demo"] and not health["qwen_enabled"], "offline demo only"
    p.goto(url)
    nav = p.locator('nav[aria-label="主模块导航"]')
    nav.get_by_role("button", name="AI 工作台", exact=True).click()
    p.set_viewport_size({"width":width, "height":940})
    with p.expect_response("**/scenarios/morning_brief", timeout=60000) as response:
        p.locator("#scenario-morning_brief button[aria-label^=运行]").click()
    result = agent_result(response.value)
    assert response.value.ok and result["model_audit"]["calls"] == 0 and not result["draft_ref"]
    with p.expect_response("**/api/ai/usage*") as report:
        p.get_by_role("button", name="模型用量与参考费用 ↓").click()
    assert report.value.ok
    usage = p.locator("#model-usage")
    expect(usage).to_contain_text(health["model_status"])
    usage.get_by_label("场景", exact=True).fill("morning_brief")
    with p.expect_response("**/api/ai/usage*") as filtered:
        usage.get_by_role("button", name="查询").click()
    rows = filtered.value.json()["items"]
    assert rows and all(r["agent"]=="morning_brief" for r in rows)
    expect(usage.locator("tbody")).to_contain_text("morning_brief")
    trace = p.request.get(url+"/api/ai/usage?trace="+result["trace_id"], headers={"X-Demo-User":"u-admin"})
    item, = trace.json()["items"]
    assert item["step"]==0 and item["agent"]=="morning_brief" and item["state"]=="rules"
    assert p.evaluate("document.documentElement.scrollWidth<=innerWidth")
    usage.evaluate("el=>el.scrollIntoView({block:'center'})")
    p.screenshot(path=out/f"usage-{width}.png")
    p.get_by_label("切换演示岗位").select_option("u-warehouse")
    expect(usage).to_have_count(0)
    assert p.request.get(url+"/api/ai/usage",headers={"X-Demo-User":"u-warehouse"}).status == 403
    assert not errors, errors
    print(width, result["trace_id"], "PASS", flush=True)
    p.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url",default="http://127.0.0.1:5174")
    parser.add_argument("--out",type=Path,default=Path("logs/audit-abc"))
    args=parser.parse_args()
    args.out.mkdir(exist_ok=True,parents=True)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge")
        for width in (1440,390):
            verify(browser,args.url,args.out,width)
        browser.close()
