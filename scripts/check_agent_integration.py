"""Read-only smoke test on the seeded V2.14 demo, through the Vite proxy and Edge."""

import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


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
        data = response.value.json()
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
        sales = main.locator('section[aria-label="销量调查"]')
        sales.get_by_placeholder("全部 SKU").fill("SKU-A100")
        report = run(sales.get_by_role("button", name="开始调查"), "sales_anomaly")
        assert any(e["source_id"] == "get_sku_sales_metrics" and e["value"]["total"]["current"] == 37
                   for e in report["evidence"])
        result = sales.get_by_test_id("sales-result")
        expect(result).to_contain_text("37 件")
        result.locator("summary").filter(has_text="SKU-A100").first.click()
        capture("sales", sales)
        sales.get_by_placeholder("全部 SKU").fill("SKU-A200")
        expect(result).to_have_count(0)

        visit("广告中心")
        report = run(main.get_by_role("button", name="Agent 05 诊断"), "ad_diagnosis")
        group, = report["ad_analysis"]["currency_groups"]
        assert (group["spend"], group["attributed_sales"], group["acos_pct"]) == (520, 1132, 45.94)
        main.get_by_role("button", name="可追溯数据证据").click()
        expect(main.get_by_text("证据编号 / 来源")).to_be_visible()
        capture("ads", main.get_by_text("Agent 05 · AI 广告投手决策台"))
        main.get_by_label("选择广告类型").select_option("SB")
        expect(main.get_by_text(report["trace_id"])).to_have_count(0)
        main.get_by_label("广告诊断模式").select_option("quick")
        sb = run(main.get_by_role("button", name="开始诊断"), "ad_diagnosis", rules=True)
        assert not sb["ad_analysis"]["negative_candidates"]
        assert {c["ad_type"] for c in sb["ad_analysis"]["campaigns"]} == {"SB"}

        visit("售后中心")
        main.get_by_role("button", name="Agent 09 售后洞察").click()
        panel = main.locator(".ri09")
        run(panel.get_by_role("button", name="分析客诉"), "return_insights")
        expect(panel.locator(".ri-result")).to_contain_text("5 笔独立订单")
        panel.get_by_text("取证过程", exact=True).click()
        capture("returns", panel)
        panel.get_by_label("店铺").select_option("store-amz-uk")
        expect(panel.locator(".ri-result")).to_have_count(0)

        visit("AI 工作台")
        main.get_by_label("分析目标 SKU").fill("SKU-A100")
        for key in ("sales_anomaly", "ad_diagnosis", "return_insights"):
            card = main.locator(f"#scenario-{key}")
            data = run(card.locator('button[aria-label^="运行"]'), key)
            output = main.locator("#agent-result")
            expect(output).to_contain_text(data["trace_id"])
            capture("workbench-" + key, output)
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
