"""Edge smoke and explicit net-weight edit. Restricted to disposable local Agent01 SQLite fixtures."""
import argparse
import json
import sqlite3
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from agent_response import agent_result

OUT = Path("../agent01-qa")
URL = "http://127.0.0.1:5201"
API = "http://127.0.0.1:8101/api"


def check(browser, width):
    p = browser.new_page(viewport={"width": 1440, "height": 940})
    p.set_default_timeout(15000)
    errors, traces = [], []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    p.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    p.on("requestfailed", lambda r: errors.append(r.url) if r.failure != "net::ERR_ABORTED" else None)
    p.goto(URL)
    dialog = p.get_by_role("dialog")
    code = "SKU-A200" if width == 1440 else "SKU-A500"

    def visit(name):
        p.set_viewport_size({"width": 1440, "height": 940})
        p.locator('nav[aria-label="主模块导航"]').get_by_role("button", name=name, exact=True).click()
        p.set_viewport_size({"width": width, "height": 940})

    def shot(name):
        p.screenshot(path=OUT / f"{name}-{width}.png")
        assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if dialog.count():
            assert dialog.locator(".v-dialog-body").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        assert not errors, errors

    def run(button, tag):
        with p.expect_response("**/api/ai/scenarios/product_enrichment", timeout=48000) as reply:
            button.click()
        data = agent_result(reply.value)
        assert reply.value.ok, data
        expect(p.locator("body")).to_contain_text(data["trace_id"])
        traces.append(data["trace_id"])
        print(width, tag, data["model_used"], data["trace_id"], flush=True)
        return data["product_analysis"]

    def direct(path):
        return p.request.get(API + path, headers={"X-Demo-User": "u-admin"}).json()

    def verify_proxy():
        records = direct("/ai/traces?limit=100")["items"]
        assert set(traces) <= {r["trace_id"] for r in records}
        with sqlite3.connect(OUT / "qa.db") as db:
            assert set(traces) <= {r[0] for r in db.execute("SELECT trace_id FROM ai_analyses")}

    try:
        visit("商品中心")
        p.locator(".bi-more summary").click()
        p.get_by_role("button", name="资料复核 · Agent 01").click()
        expect(p.get_by_label("核对商品")).to_have_value("")
        p.get_by_label("核对商品").select_option("SKU-A100")
        p.get_by_label("导入规格表").set_input_files({"name": "not-readable.png", "mimeType": "image/png", "buffer": b"x"})
        expect(dialog.get_by_role("alert")).to_contain_text("扫描件")
        p.get_by_label("商品资料 1").fill("实物 10×5×2 英寸，单件包装 28×15×7 cm，外箱 24 件")
        report = run(dialog.get_by_text("调查与比对", exact=True), "source")
        assert report["fields"]["product_cm"]["candidate"] == [25.4, 12.7, 5.08]
        shot("sources")
        dialog.locator('[data-field="box_cm"]').scroll_into_view_if_needed()
        shot("evidence")
        # Change SKU while a real request is outstanding. The late result must stay unmounted.
        with p.expect_request("**/api/ai/scenarios/product_enrichment") as late:
            dialog.get_by_text("调查与比对", exact=True).click()
        p.get_by_label("核对商品").select_option(code)
        response = late.value.response()
        if response:
            response.finished()
        if late.value.failure:
            assert late.value.failure == "net::ERR_ABORTED", late.value.failure
        else:
            data = agent_result(response)
            traces.append(data["trace_id"])
            print(width, "late", data["model_used"], data["trace_id"], flush=True)
            expect(dialog).not_to_contain_text(data["trace_id"])
        expect(dialog.get_by_text("正在输出回答", exact=False)).to_have_count(0)
        expect(dialog.locator('[data-field="box_cm"]')).to_have_count(0)
        before = direct("/catalog/skus/" + code)
        weight = 310 if before["specs"].get("net_weight_g") != 310 else 320
        table = f"SKU,Net weight (g)\nSKU-A100,180\n{code},{weight}"
        p.get_by_label("导入规格表").set_input_files({"name": "supplier.csv", "mimeType": "text/csv", "buffer": table.encode()})
        expect(dialog).to_contain_text("supplier.csv")
        report = run(dialog.get_by_text("预览匹配", exact=True), "csv")
        assert report["fields"]["net_weight_g"]["evidence"][1]["value"] == weight
        if not report["fields"]["net_weight_g"]["adoptable"]:
            dialog.locator('[data-field="net_weight_g"]').get_by_text("人工修订").click()
            p.get_by_label("修订净重").fill(f"{weight} g")
            p.get_by_label("凭证净重").fill("QA 复测单 01")
        p.get_by_label("采纳净重").check()
        button = dialog.get_by_text("确认更新 1 项")
        p.once("dialog", lambda d: d.dismiss())
        button.click()
        assert direct("/catalog/skus/" + code) == before
        verify_proxy()
        p.once("dialog", lambda d: d.accept())
        button.click()
        expect(dialog).to_contain_text("已更新 净重")
        after = direct("/catalog/skus/" + code)
        before["specs"]["net_weight_g"] = weight
        assert before["specs"] == after["specs"]
        expect(dialog).to_contain_text("u-admin")
        shot("history")
        dialog.get_by_text("03 重新诊断 Listing").click()
        expect(dialog).to_contain_text("Listing 修订")
        shot("listing")
        p.keyboard.press("Escape")
        p.get_by_label("搜索商品").fill(code)
        p.get_by_text("看 Listing", exact=True).first.click()
        dialog.get_by_text("用本站证据复核商品资料").click()
        expect(p.get_by_label("核对商品")).to_have_value(code)
        assert p.get_by_label("核对站点").input_value()
        p.keyboard.press("Escape")
        visit("AI 工作台")
        card = p.locator("#scenario-product_enrichment")
        card.get_by_label("资料目标 SKU").select_option("SKU-A300")
        card.get_by_label("资料目标站点").select_option("store-amz-uk")
        r = run(card.locator("button[aria-label^=运行]"), "workbench")
        assert r["sku_code"] == "SKU-A300" and set(k for k in r["fields"] if k.startswith("site_")) == {"site_UK"}
        p.locator("#agent-result").scroll_into_view_if_needed()
        shot("workbench")
        p.keyboard.press("Escape")
        card.get_by_label("资料目标站点").select_option("store-amz-us")
        expect(p.locator("#agent-result")).to_have_count(0)
        card.locator("button.v-link").click()
        expect(p.get_by_label("核对商品")).to_have_value("SKU-A300")
        expect(p.get_by_label("核对站点")).to_have_value("store-amz-us")
        p.keyboard.press("Escape")
        p.set_viewport_size({"width": 1440, "height": 940})
        p.get_by_label("切换演示岗位").select_option("u-us-ads")
        expect(p.get_by_label("切换演示岗位")).to_have_value("u-us-ads")
        visit("商品中心")
        p.get_by_text("授权商品主档", exact=False).first.click()
        p.get_by_label("复核资料 SKU-A300", exact=True).first.click()
        restricted = run(dialog.get_by_text("预览匹配", exact=True), "restricted")
        assert "site_UK" not in restricted["fields"]
        expect(dialog).to_contain_text("当前岗位只读")
        expect(dialog.get_by_text("人工修订")).to_have_count(0)
        shot("restricted")
        verify_proxy()
        print(width, "PASS", len(traces), "traces, 0 errors", flush=True)
    except Exception:
        print(width, errors, (dialog if dialog.count() else p.locator("body")).inner_text()[:600], flush=True)
        p.screenshot(path=OUT / f"failure-{width}.png")
        raise
    finally:
        p.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--disposable-sqlite", action="store_true", required=True)
    args = parser.parse_args()
    assert (OUT / "qa.db").is_file()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        for w in [1440, 390]:
            check(browser, w)
        browser.close()
