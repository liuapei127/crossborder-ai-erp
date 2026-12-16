"""Read-only cross-check from inventory to logistics and purchasing on the V2.14 demo."""
import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def check(browser, width, args):
    p = browser.new_page(viewport={"width": 1440, "height": 960})
    p.set_default_timeout(16000)
    errors, traces = [], []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    p.on("response", lambda r: errors.append((r.status, r.url)) if r.status >= 400 else None)
    p.goto(args.url)
    nav = p.locator('nav[aria-label="主模块导航"]')
    main = p.locator("main")

    def visit(label):
        p.set_viewport_size({"width": 1440, "height": 960})
        nav.get_by_role("button", name=label, exact=True).click()
        p.set_viewport_size({"width": width, "height": 960})

    def run(button, scenario):
        path = "replenishment/v2" if scenario == "smart_replenishment" else "scenarios/" + scenario
        with p.expect_response("**/api/ai/" + path, timeout=95000) as reply:
            button.click()
        assert reply.value.ok, (scenario, reply.value.status, reply.value.text()[:200])
        data = reply.value.json()
        assert data["demo"] and data["scenario"] == scenario and not data["draft_ref"]
        traces.append(data["trace_id"])
        print(width, scenario, data["trace_id"], data["model_used"], data["data_as_of"], flush=True)
        return data

    def capture(tag, el):
        el.evaluate("el=>el.scrollIntoView({block:'center'})")
        p.screenshot(path=args.output / f"{tag}-{width}.png")
        assert p.evaluate("document.documentElement.scrollWidth<=innerWidth"), tag
        assert not errors, errors

    try:
        visit("库存仓储")
        main.get_by_label("全部 SKU", exact=True).select_option("SKU-A100")
        main.get_by_label("全部站点", exact=True).select_option("US")
        main.get_by_label("动销窗口").select_option("30")
        health = run(main.get_by_role("button", name="库存健康"), "inventory_health")
        row, = health["stock_health"]["rows"]
        assert row["warehouse_id"] == "wh-fba-us" and row["available"] == 18
        panel = main.get_by_role("region", name="分仓风险排行")
        panel.locator("summary").first.click()
        capture("stock", panel.get_by_text("批次余量与退件"))
        report = run(panel.get_by_role("button", name="07 物流复核"), "logistics_eta_risk")
        eta = report["logistics_analysis"]
        assert eta["as_of"] == health["data_as_of"] and eta["sales_window_days"] == 30
        assert eta["filters"]["warehouse_id"] == row["warehouse_id"]
        assert eta["filters"]["sku_code"] == row["sku_code"]
        expect(panel).to_contain_text(report["trace_id"])
        purchase = run(panel.get_by_role("button", name="12 补货诊断"), "smart_replenishment")
        assert purchase["decision"]
        expect(panel).to_contain_text(purchase["trace_id"])
        main.get_by_label("动销窗口").select_option("7")
        expect(panel).to_have_count(0)

        visit("物流履约")
        main.get_by_label("选择目的仓").select_option("wh-fba-uk")
        result = run(main.get_by_role("button", name="Agent 07 ETA 诊断"), "logistics_eta_risk")
        timeline, = result["logistics_analysis"]["timelines"]
        assert timeline["sku_code"] == "SKU-A400" and timeline["initial_available"] == 12
        assert timeline["simulation"]["delay_added_shortage_qty"] == 28
        capture("logistics", main.get_by_text("同仓多票联合供给与断货推演时间线", exact=False).first)
        main.get_by_label("选择目的仓").select_option("wh-fba-us")
        expect(main.get_by_text(result["trace_id"])).to_have_count(0)

        visit("AI 工作台")
        main.get_by_label("资料目标 SKU").select_option("SKU-A100")
        expect(main.get_by_label("分析目标 SKU")).to_have_value("SKU-A100")
        for scenario in ("product_enrichment", "inventory_health", "logistics_eta_risk"):
            data = run(main.locator(f'#scenario-{scenario} button[aria-label^="运行"]'), scenario)
            output = main.locator("#agent-result")
            expect(output).to_contain_text(data["trace_id"])
            capture(scenario, output)
        logs = p.request.get(args.api + "/api/ai/traces?limit=100", headers={"X-Demo-User":"u-admin"})
        assert set(traces) <= {r["trace_id"] for r in logs.json()["items"]}
        print("PASS", width, len(traces), flush=True)
    except Exception:
        print(errors, flush=True)
        p.screenshot(path=args.output / f"failure-{width}.png")
        raise
    finally:
        p.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5174/")
    parser.add_argument("--api", default="http://127.0.0.1:8001")
    parser.add_argument("--widths", nargs="+", type=int, default=[1440, 390])
    parser.add_argument("--output", type=Path, default=Path("logs/stock-logistics"))
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        for width in args.widths:
            check(browser, width, args)
        browser.close()
