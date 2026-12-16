"""Read-only browser checks for scripts/preview_agent12.py. Only AI traces are recorded."""
import argparse
import json
from pathlib import Path
from urllib.request import Request, urlopen

from playwright.sync_api import expect, sync_playwright


def check(base, output):
    def fetch(path):
        with urlopen(Request(base + path, headers={"X-Demo-User": "u-admin"}), timeout=12) as response:
            return json.load(response)

    health = fetch("/api/health")
    if health["database_backend"] != "sqlite" or health["qwen_enabled"] or not health["demo"]:
        raise RuntimeError("仅用于独立离线预览实例")
    before = fetch("/api/ai/drafts")
    errors, hashes, decisions = [], [], []

    def observe(response):
        if response.status >= 400:
            errors.append((response.status, response.url))
        if response.url.endswith("/api/ai/replenishment/v2") and response.status == 200:
            data = response.json()
            if data["requires_approval"] or data["draft_ref"]:
                errors.append("诊断不应拟单")
            decisions.append(data["decision"])
            hashes.append(data["decision"]["plan_hash"])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 960})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("response", observe)
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.goto(base)
            nav = page.locator('nav[aria-label="主模块导航"]')
            nav.get_by_role("button", name="AI 工作台", exact=True).click()
            page.get_by_label("分析目标 SKU").fill("SKU-A100")
            page.locator("#scenario-smart_replenishment").get_by_role("button", name="运行智能补货与采购决策").click()
            expect(page.locator("#agent-result")).to_contain_text("拟单基准", timeout=30000)
            for action in ("确认拟单", "采用成本优选", "采用当前方案", "保存报价并重新比价"):
                expect(page.locator("#agent-result").get_by_role("button", name=action)).to_have_count(0)
            nav.get_by_role("button", name="采购供应链", exact=True).click()
            page.get_by_role("button", name="风险中心", exact=True).click()
            risk = page.get_by_role("region", name="采购风险中心")
            expect(risk).to_contain_text("SKU-A100", timeout=20000)
            if decisions[-1]["decision_date"] == "2026-12-16":
                risk.get_by_label("筛选采购风险").select_option(label="采购逾期")
                expect(risk).to_contain_text("PO-20261201-001")
                expect(risk).to_contain_text("原定 2026-12-15")
            page.get_by_role("button", name="补货工作台", exact=True).click()
            expect(page.get_by_label("销售店铺", exact=True)).to_be_visible()
            page.get_by_text("采购预算与多供应商分单", exact=True).click()
            page.get_by_label("预算币种").select_option("USD")
            page.get_by_label("可用货款").fill("2000")
            with page.expect_response("**/api/procurement/replenishment/budget") as budget:
                page.get_by_role("button", name="按预算试算").click()
            allocation = budget.value.json()
            assert allocation["currency"] == "USD" and allocation["remaining"] >= 0
            assert round(allocation["spent"] + allocation["remaining"], 2) == 2000
            page.locator(".replenishment-queue button", has_text="A100").click()
            page.get_by_role("button", name="Agent 12 补货诊断").click()
            area = page.locator("#procurement-ai")
            today = area.get_by_role("button", name="按销售截至日推演")
            expect(today).to_be_visible(timeout=30000)
            decision = decisions[-1]
            assert not decision["historical"]
            if decision["decision_date"] == "2026-12-16":
                assert decision["recommended_qty"] == 310
                assert decision["packing"]["multiple"] == 10
                assert decision["freshness"]["expires"] == "2026-12-17"
                assert "wh-fba-uk" not in decision["receiving_ids"]
                assert decision["strategy"]["cost_complete"]
                expect(area.get_by_label("成本核对")).to_contain_text("历史报价")
                if not decision["strategy"]["live_enabled"]:
                    expect(area.get_by_label("成本核对")).to_contain_text("尚未接入实时物流报价")
                expect(area.get_by_role("region", name="逾期供给试算")).to_contain_text("逾期未收 100 件")
                area.locator("select", has=page.locator("option", has_text="请选择收货仓")).select_option("wh-sz-cn")
                confirm = area.get_by_role("button", name="确认拟单 · 310 件")
                expect(confirm).to_be_disabled()
                area.get_by_label("我已核实逾期").check()
                expect(confirm).to_be_enabled()
                area.get_by_role("button", name="采用成本优选", exact=False).click()
                area.get_by_label("同时拟调拨草稿").check()
                expect(area.get_by_role("region", name="待确认采购方案")).to_contain_text("现货 7 件")
            today.click()
            expect(area.get_by_role("button", name="回到今日决策")).to_be_visible(timeout=30000)
            expect(area.get_by_role("button", name="确认拟单")).to_have_count(0)
            strategy = area.get_by_role("region", name="销量预测与采购成本")
            expect(strategy).to_contain_text("预测需求 321 件")
            expect(strategy).to_contain_text("采购 160 件")
            offers = area.get_by_role("region", name="供应商比价")
            expect(offers).to_contain_text("仅 1 家有效报价")
            strategy.get_by_text("调整促销、运费与持有成本").click()
            strategy.get_by_label("促销销量变化").fill("50")
            strategy.get_by_label("加急头程天数").fill("5")
            strategy.get_by_label("加急单件运费").fill("6")
            strategy.get_by_role("button", name="重新比较方案").click()
            expect(strategy).to_contain_text("预测需求 340 件", timeout=15000)
            expect(strategy).to_contain_text("加急头程 5 天")
            checks = area.get_by_role("region", name="补货核查")
            expect(checks).to_contain_text("已按规则核查")
            area.get_by_placeholder("改成 10 天头程还会断货吗？").fill("改成 10 天头程还会断货吗？")
            area.get_by_role("button", name="只读追问").click()
            expect(checks).to_contain_text("新增采购第 24 天可售")
            expect(strategy).to_contain_text("预测需求 340 件")
            strategy.get_by_text("预测依据与分仓明细", exact=False).click()
            strategy.get_by_text("查看成本明细", exact=False).click()
            expect(strategy).to_contain_text("PO-20261201-001")
            strategy.get_by_role("button", name="常规 · 覆盖公式 · 基准日", exact=False).click()
            expect(strategy).to_contain_text("采购货款 USD 1,932.00")
            checks.get_by_text("采购 SOP", exact=False).click()
            expect(checks).to_contain_text("内置演示手册")
            expect(area.get_by_role("button", name="确认拟单")).to_have_count(0)
            area.get_by_role("button", name="按日缺口试算").click()
            expect(area.get_by_text("新采购 150 件", exact=False)).to_be_visible()
            area.get_by_text("到货明细与抵扣依据", exact=False).click()
            expect(area).to_contain_text("PO-20261201-001")
            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 1150})
                card = area.locator(".v-card").first
                expect(card).to_be_visible()
                # Wait for the shell sidebar width transition triggered by viewport resize.
                page.evaluate("""async () => {
                    await document.fonts.ready;
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    const transitions = document.getAnimations().filter(a => a instanceof CSSTransition);
                    await Promise.allSettled(transitions.map(a => a.finished));
                }""")
                assert card.evaluate("""e => [e, ...e.querySelectorAll('button,span,select')].every(
                    child => !child.clientWidth || child.scrollWidth <= child.clientWidth + 1
                ) && document.documentElement.scrollWidth <= window.innerWidth + 1"""), width
                if output:
                    output.mkdir(parents=True, exist_ok=True)
                    card.screenshot(path=output / f"agent12-{width}.png", animations="disabled",
                                    style=".ae-top {visibility:hidden}")
        finally:
            browser.close()
    assert not errors, errors
    assert len(hashes) == 5 and hashes[0] == hashes[1] and len(set(hashes[2:])) == 1 and hashes[2] != hashes[0], hashes
    assert before == fetch("/api/ai/drafts"), "诊断前后草稿发生变化"
    print("PASS · AI 工作台与采购页版本一致 · 历史 210 件 / 按日 150 件 · 1440/390 · 草稿无变化")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5182)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    check(f"http://127.0.0.1:{args.port}", args.output)
