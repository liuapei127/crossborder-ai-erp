"""Exercise Copilot chat in the running demo. Model calls and session deletion are intercepted."""

import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

FIRST = "查询英国站 SKU-A400 的库存和利润"
NEXT = "那它的库存够卖几天？"


def answer(index, summary, success=True):
    return {
        "success": success, "demo": True, "scenario": "global_copilot", "agent_id": "Agent 10",
        "owner": "core", "summary": summary, "findings": [], "recommendations": [],
        "evidence": [{"source_type": "domain_tool", "source_id": "get_sku_inventory",
                      "metric": f"第 {index} 轮依据", "value": 12, "unit": "件"}] if success else [],
        "graph_trace": [{"node": "classify_intent", "status": "ok", "summary": f"测试轨迹 {index}"}],
        "limitations": [], "data_as_of": "2026-12-10", "confidence": 0.9,
        "requires_approval": False, "trace_id": f"test-{index}", "model_used": "test",
    }


def check(page, url, output, memory):
    errors, requests, cleared, waiting = [], [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def health(route):
        route.fulfill(json={"demo_reset_allowed": False, "qwen_enabled": False, "llm_model": "test",
                            "rag_chunks": 0, "copilot_session_memory": memory})

    def chat(route):
        body = route.request.post_data_json
        requests.append(body)
        n = len(requests)
        q = body["question"]
        if q == "等待中":
            waiting.append(route)
            return
        if q == "模拟失败" and requests[-2]["question"] != q:
            route.fulfill(status=503, json={"detail": "服务暂不可用"})
            return
        reply = f"【演示数据】第 {n} 轮回答"
        if q == FIRST:
            reply += "，SKU-A400 在英国仓可用 **12 件**。"
        elif q == NEXT:
            reply += "，按日均 4 件计算，约可售 **3 天**。"
        elif q == "长报告":
            reply += "\n\n|仓库|可用库存|\n|---|---|\n" + "|FBA-UK-BHX4|12 件|\n" * 18
        elif q == "权限测试":
            reply = "【演示数据】权限拒绝（403）"
        route.fulfill(json=answer(n, reply, q != "权限测试"))

    def clear(route):
        assert route.request.method == "DELETE"
        cleared.append(route.request.url.split("/")[-1])
        route.fulfill(json={"cleared": True})

    def snap(name):
        if output and memory:
            page.screenshot(path=output / f"{name}.png")

    page.route("**/api/health", health)
    page.route("**/api/ai/chat", chat)
    page.route("**/api/ai/chat/session/*", clear)
    page.goto(url)
    trigger = page.get_by_role("button", name="全局 Copilot")
    trigger.click()
    dialog = page.locator(".copilot-dialog")
    prompt = dialog.get_by_role("textbox", name="向 Copilot 提问")
    send = dialog.get_by_role("button", name="提问", exact=True)
    reset = dialog.get_by_role("button", name="新对话")
    log = dialog.get_by_role("log")
    turns = log.get_by_role("article")

    def submit(question):
        prompt.fill(question)
        prompt.press("Enter")
        expect(turns.last.locator(".cp-tools")).to_be_visible()
        expect(prompt).to_have_value("")

    expect(prompt).to_be_focused()
    expect(send).to_be_disabled()
    dialog.get_by_role("button", name=FIRST).click()
    expect(turns.first).to_contain_text("可用 12 件")
    expect(prompt).to_be_focused()
    prompt.fill(NEXT)
    prompt.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
    prompt.press("Shift+Enter")
    expect(prompt).to_have_value(NEXT + "\n")
    assert len(requests) == 1
    send.click()
    expect(turns).to_have_count(2)
    expect(turns.last).to_contain_text("可售 3 天")
    expect(turns.first).to_contain_text(FIRST)
    expect(turns.last).to_contain_text(NEXT)
    assert requests[1]["question"] == NEXT
    assert requests[1].get("sku_code") == (None if memory else "SKU-A400")
    session = requests[0]["session_id"]
    assert session and requests[1]["session_id"] == session
    snap("two-turns")
    turns.first.get_by_role("button", name="分析与依据").click()
    expect(turns.first).to_contain_text("第 1 轮依据")
    expect(turns.last).not_to_contain_text("第 1 轮依据")
    expect(turns.first.locator(".copilot-panel")).not_to_contain_text("第 1 轮回答")
    turns.first.get_by_role("button", name="收起分析").click()
    prompt.fill("未发出的草稿")
    page.keyboard.press("Escape")
    trigger.click()
    expect(turns).to_have_count(2)
    expect(prompt).to_have_value("未发出的草稿")
    assert len(requests) == 2

    submit("FNSKU 和 MSKU 的区别是什么？")
    assert "sku_code" not in requests[-1]
    submit("查询 SKU-A300 的库存呢？")
    assert "sku_code" not in requests[-1]
    submit("权限测试")
    expect(turns.last).to_contain_text("权限拒绝")
    prompt.fill("模拟失败")
    prompt.press("Enter")
    expect(turns.last.get_by_role("alert")).to_contain_text("服务暂不可用")
    turns.last.get_by_role("button", name="重试").click()
    expect(turns.last).to_contain_text("第 7 轮回答")
    expect(turns).to_have_count(6)
    submit("长报告")
    expect(turns.last.get_by_role("table")).to_be_visible()
    submit("继续")
    expect(turns).to_have_count(8)
    assert all(body["session_id"] == session for body in requests)
    expect(turns.first).to_contain_text(FIRST)
    old = turns.nth(6)
    old.get_by_role("button", name="展开全文").click()
    expect(old.locator(".cp-bubble")).to_have_attribute("data-folded", "false")
    old.get_by_role("button", name="收起正文").click()
    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 740})
        log.evaluate("e => e.scrollTop = 0")
        dialog.get_by_role("button", name="最新消息").click()
        expect(turns.last).to_be_in_viewport()
        assert log.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        assert dialog.locator("footer").evaluate("e => e.scrollWidth <= e.clientWidth")
        snap(f"long-{width}")
    page.set_viewport_size({"width": 1280, "height": 760})

    prompt.fill("等待中")
    prompt.press("Enter")
    expect(turns.last.get_by_role("status")).to_be_visible()
    prompt.fill("下一条草稿")
    prompt.press("Enter")
    expect(send).to_be_disabled()
    page.keyboard.press("Escape")
    trigger.click()
    expect(prompt).to_have_value("下一条草稿")
    expect(turns.last.get_by_role("status")).to_be_visible()
    assert len(waiting) == 1 and requests[-1]["question"] == "等待中"
    reset.click()
    expect(log).not_to_be_visible()
    expect(prompt).to_have_value("")
    waiting.pop().fulfill(json=answer(10, "旧会话的迟到结果"))
    submit(NEXT)
    expect(turns).to_have_count(1)
    expect(log).not_to_contain_text("迟到结果")
    assert "sku_code" not in requests[-1] and requests[-1]["session_id"] != session
    assert cleared == ([session] if memory else [])

    page.set_viewport_size({"width": 390, "height": 740})
    submit("请核对以下订单号\n" + "ORDER-TEST-0123456789" * 32)
    expect(turns.last.locator(".cp-bubble")).to_be_in_viewport(timeout=1500)
    assert log.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    page.set_viewport_size({"width": 1280, "height": 760})

    # A dashboard prompt should be sent once and must not be sent again by reset.
    page.keyboard.press("Escape")
    page.get_by_role("button", name="管理层视角", exact=True).click()
    page.get_by_role("button", name="向 AI 追问晨报").click()
    expect(turns).to_have_count(3)
    expect(turns.last.locator(".cp-tools")).to_be_visible()
    assert "晨报" in requests[-1]["question"]
    reset.click()
    expect(dialog.get_by_text("想了解哪项业务？")).to_be_visible()

    page.keyboard.press("Escape")
    page.get_by_label("切换演示岗位").select_option("u-warehouse")
    expect(page.get_by_label("切换演示岗位")).to_have_value("u-warehouse")
    trigger.click()
    expect(log).not_to_be_visible()
    expect(prompt).to_have_value("")
    submit(NEXT)
    assert requests[-1]["session_id"] not in {requests[0]["session_id"], requests[-2]["session_id"]}
    assert not errors, errors
    print("PASS", "session memory" if memory else "legacy SKU", len(requests), "requests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5174/")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", args=["--disable-lcd-text"])
        for supports_memory in (True, False):
            tab = browser.new_page(viewport={"width": 1280, "height": 760})
            tab.set_default_timeout(7000)
            check(tab, args.url, args.output, supports_memory)
            tab.close()
        browser.close()
