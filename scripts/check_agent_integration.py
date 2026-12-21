"""Read-only smoke test on the seeded V2.14 demo, through the Vite proxy and Edge."""

import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from agent_response import agent_result


def check(browser, args, width):
    page = browser.new_page(viewport={"width": 1440, "height": 940})
    page.set_default_timeout(18000)
    errors, trace_ids = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("response", lambda r: errors.append((r.status, r.url)) if r.status >= 400 else None)
    page.goto(args.url)
    main = page.locator("main")

    def visit(label):
        page.set_viewport_size({"width": 1440, "height": 940})
        page.locator('nav[aria-label="主模块导航"]').get_by_role("button", name=label, exact=True).click()
        page.set_viewport_size({"width": width, "height": 940})

    def run(button, key, *, rules=False):
        with page.expect_response(f"**/api/ai/scenarios/{key}", timeout=65000) as response:
            button.click()
        assert response.value.ok, (key, response.value.status, response.value.text()[:200])
        data = agent_result(response.value)
        assert data["scenario"] == key and data["demo"] and data["draft_ref"] is None
        assert data["trace_id"] not in trace_ids
        trace_ids.append(data["trace_id"])
        print(width, key, data["trace_id"], data["model_used"], data["answer_status"],
              [(s["node"], s["status"]) for s in data["graph_trace"]], flush=True)
        if args.live and not rules:
            assert data["model_used"].startswith("qwen:"), data["limitations"]
            assert all(s["status"] not in ("failed", "fallback", "timeout") for s in data["graph_trace"])
        return data

    def capture(label, locator):
        locator.evaluate("el=>el.scrollIntoView({block:'start'})")
        page.screenshot(path=args.output / f"{label}-{width}.png")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), label
        assert not errors, errors

    try:
        visit("销售中心")
        main.get_by_role("button", name="销售异常诊断").click()
        dialog = page.get_by_role("dialog")
        sales = dialog.locator('section[aria-label="销量调查"]')
        sku = sales.get_by_role("combobox", name="SKU（选填）")
        toggle = sales.get_by_role("button", name="切换 SKU 列表")
        options = sales.get_by_role("listbox", name="SKU 选项")
        sku.fill("a200")
        options.get_by_role("option", name="SKU-A200", exact=True).click()
        expect(sku).to_have_value("SKU-A200")
        toggle.click()
        options.get_by_role("option", name="SKU-A100", exact=True).click()
        expect(sku).to_have_value("SKU-A100")
        expect(options).to_have_count(0)
        report = run(sales.get_by_role("button", name="开始调查"), "sales_anomaly")
        assert any(e["source_id"] == "get_sku_sales_metrics" and e["value"]["total"]["current"] == 37
                   for e in report["evidence"])
        result = sales.get_by_test_id("sales-result")
        tabs = dialog.locator(".diagnosis-tabs")
        tabs.get_by_text("销量与趋势", exact=True).click()
        expect(result).to_contain_text("37 件")
        result.get_by_role("button", name="逐日趋势").filter(has_text="SKU-A100").first.click()
        capture("sales", sales)
        sales.get_by_text("修改条件", exact=True).click()
        sku.click()
        options.get_by_role("option", name="全部 SKU", exact=True).click()
        expect(sku).to_have_value("")
        expect(result).to_have_count(0)

        page.keyboard.press("Escape")
        visit("广告中心")
        main.get_by_role("button", name="Agent 05 诊断").click()
        report = run(dialog.get_by_role("button", name="开始诊断"), "ad_diagnosis")
        group, = report["ad_analysis"]["currency_groups"]
        assert (group["spend"], group["attributed_sales"], group["acos_pct"]) == (520, 1132, 45.94)
        brief = dialog.get_by_role("region", name="广告诊断结论")
        expect(brief).to_contain_text("SKU-A100")
        expect(brief).not_to_contain_text("45.94%")
        assert len(brief.locator("header p").inner_text()) <= 80
        decision = dialog.get_by_role("region", name="活动投放建议")
        expect(dialog.locator('[aria-label="活动投放建议"] details[open]')).to_have_count(0)
        brief.get_by_role("button", name="查看诊断依据").first.click()
        expect(decision.get_by_text("公式与未计成本说明")).to_be_visible()
        tabs.get_by_text("诊断概览", exact=True).click()
        brief.get_by_role("button", name="查看预算建议").first.click()
        expect(decision).to_contain_text("SKU-A100")
        tabs.get_by_text("诊断概览", exact=True).click()
        brief.get_by_role("button", name="复核 2 个零转化搜索词").click()
        expect(dialog.get_by_role("region", name="搜索词优化建议")).to_be_focused()
        tabs.get_by_text("证据追溯", exact=True).click()
        expect(dialog.get_by_text("证据编号 / 来源")).to_be_visible()
        capture("ads", dialog.get_by_text("Agent 05 · 广告投放诊断"))
        page.keyboard.press("Escape")
        main.get_by_label("选择广告类型").select_option("SB")
        expect(page.get_by_text(report["trace_id"])).to_have_count(0)
        main.get_by_role("button", name="Agent 05 诊断").click()
        dialog.get_by_label("广告诊断模式").select_option("quick")
        sb = run(dialog.get_by_role("button", name="开始诊断"), "ad_diagnosis", rules=True)
        assert not sb["ad_analysis"]["negative_candidates"]
        assert {c["ad_type"] for c in sb["ad_analysis"]["campaigns"]} == {"SB"}

        page.keyboard.press("Escape")
        visit("售后中心")
        main.get_by_role("button", name="Agent 09 售后洞察").click()
        panel = dialog.locator(".ri09")
        run(panel.get_by_role("button", name="分析客诉"), "return_insights")
        expect(panel.locator(".ri-result")).to_contain_text("5 笔独立订单")
        panel.get_by_text("执行过程", exact=True).click()
        capture("returns", panel)
        panel.get_by_text("修改条件", exact=True).click()
        panel.get_by_label("店铺").select_option("store-amz-uk")
        expect(panel.locator(".ri-result")).to_have_count(0)

        page.keyboard.press("Escape")
        visit("AI 工作台")
        main.get_by_label("分析目标 SKU").fill("SKU-A100")
        for key, detail in (("sales_anomaly", "销量与趋势"), ("ad_diagnosis", "活动与优化"), ("return_insights", "问题商品")):
            card = main.locator(f"#scenario-{key}")
            data = run(card.locator('button[aria-label^="运行"]'), key)
            output = dialog.locator("#agent-result")
            tabs = output.get_by_role("group", name="报告视图", exact=True)
            expect(tabs.get_by_role("button")).to_have_text(["诊断概览", detail, "改善建议", "证据追溯", "执行过程"])
            expect(tabs.get_by_role("button", name="诊断概览")).to_have_attribute("aria-pressed", "true")
            expect(output.get_by_text("分析置信度", exact=True)).to_have_count(0)
            capture("workbench-" + key, output)
            for label in (detail, "改善建议", "证据追溯", "执行过程"):
                tab = tabs.get_by_role("button", name=label, exact=True)
                tab.click()
                expect(tab).to_have_attribute("aria-pressed", "true")
            expect(output).to_contain_text(data["trace_id"])
            page.keyboard.press("Escape")
        traces = page.request.get(args.api + "/api/ai/traces?limit=100", headers={"X-Demo-User": "u-admin"})
        assert set(trace_ids) <= {item["trace_id"] for item in traces.json()["items"]}
        print("PASS", width, len(trace_ids), "traces", flush=True)
    except Exception:
        print("Browser errors", errors, flush=True)
        page.screenshot(path=args.output / f"error-{width}.png")
        raise
    finally:
        page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5174/")
    parser.add_argument("--api", default="http://127.0.0.1:8001")
    parser.add_argument("--output", type=Path, default=Path("logs/agent-integration"))
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--widths", nargs="+", type=int, default=[1440, 390])
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as pw:
        edge = pw.chromium.launch(channel="msedge")
        for width in args.widths:
            check(edge, args, width)
        edge.close()
