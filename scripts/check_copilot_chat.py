"""Test Copilot with fixtures by default, or run J01 → J02 against the demo with --live."""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import unquote

from playwright.sync_api import expect, sync_playwright
from agent_response import agent_result

FIRST = "查询英国站 SKU-A400 的库存和利润"
NEXT = "那它的库存够卖几天？"
AD_LINKS = "查看 SKU-A100 的广告活动和零成交搜索词"
JOINT = "SKU-A300 库存还能卖几天？按补货 SOP 下一步该核对什么？"
PARTIAL = "SKU-A100 还有多少库存，按手册能算出覆盖天数吗？"
DOC = "0123456789abcdef"
VERSION = f"kb_{DOC}_v1_0123456789ab"
FACT = "FBA-US · 可用 0 件，现货覆盖 未知。"
QUOTE = "核对到仓日期。[E99] [外部链接](https://example.invalid/)"
GAP = "缺少近期销量，无法核实覆盖天数。"
SUMMARY = f"【演示数据】SKU-A100 · 分仓库存\n- {FACT}[E1]\n\n**手册依据与核对步骤**\n- [K1] {QUOTE}（草稿，待核实）\n\n{GAP}"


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
    errors, requests, deleted, waiting = [], [], [], []
    document = {"id": DOC, "active": 1, "archived": False}
    reads = []
    stored = {}
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error"
            and "Failed to load resource" not in msg.text else None)

    def detail(route):
        reads.append(route.request.headers.get("x-demo-user"))
        route.fulfill(json={"chunks": [{"id": VERSION + "#C002", "content": "本章原文\n" + QUOTE},
                                      {"id": VERSION + "#C003", "content": "不相关章节"}]})

    def health(route):
        route.fulfill(json={"demo": True, "demo_reset_allowed": False, "qwen_enabled": False, "llm_model": "test",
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
        payload = answer(n, reply, q != "权限测试")
        if q == AD_LINKS:
            payload["record_list"] = {
                "heading": "广告报表", "notes": [],
                "items": [
                    dict(module="ads", tab="keywords", ref_id="SKU-A100", store_id="store-amz-us", title="零成交搜索词"),
                    *[dict(module="ads", tab="campaigns", ref_id=cid, store_id="store-amz-us", title=cid)
                      for cid in ("cmp-a100", "cmp-sb-100")],
                ],
            }
        if q == "你好":
            payload.update(route="conversation", summary="【演示数据】你好！我是 ERP 助手。", evidence=[])
        if q in (PARTIAL, "无效编号", "旧版联合回答", "内置手册"):
            payload.update(route="joint", answer_status="partial", missing_items=[GAP], limitations=[GAP],
                           summary=SUMMARY, claims=[
                               {"kind": "fact", "text": FACT, "evidence_ids": ["E1"]},
                               {"kind": "reference", "text": QUOTE, "evidence_ids": ["K1"]},
                           ])
            payload["evidence"][0].update(evidence_id="E1", value=0, scope="SKU-A100 · FBA-US",
                                          as_of="2026-12-10", calculation_note=FACT)
            payload["evidence"].append({
                "evidence_id": "K1", "source_type": "rag_document", "source_id": VERSION + "#C002",
                "metric": "库存与补货 SOP · V1 · 核对库存状态", "value": QUOTE,
                "heading": "核对库存状态", "document_status": "草稿，待核实",
                "document_version": VERSION, "calculation_note": "库存范围 · 检索降级",
            })
            if q == "无效编号":
                payload["claims"][0]["evidence_ids"] = ["E99"]
            elif q == "旧版联合回答":
                payload.pop("claims")
            elif q == "内置手册":
                payload["evidence"][1].update(source_id="stock.md#C001", document_version=None,
                                              document_status="内置手册", metric="stock.md · 库存范围")
        if q == JOINT:
            payload.update(route="joint", answer_status="answered",
                           summary="【演示数据】SKU-A300 库存可用 12 件。[E1]\n\n请核对到货日期。[K1]")
            payload["evidence"][0]["evidence_id"] = "E1"
            payload["evidence"].append({
                "evidence_id": "K1", "source_type": "rag_document", "source_id": "kb_fixture#C002",
                "metric": "库存与补货 SOP · 核对库存状态", "value": "区分所在仓和预计到货日期。",
                "document_status": "草稿，待核实",
            })
        owner = route.request.headers.get("x-demo-user") or "u-admin"
        session_id = body.get("session_id")
        if session_id:
            stored.setdefault((owner, session_id), []).append({
                "trace_id": payload["trace_id"], "question": q, "sent_at": "2026-12-15T12:00:00+00:00",
                "status": "success", "result": payload,
            })
        if memory:
            assert route.request.headers["accept"] == "application/x-ndjson"
            events = [{"type": "status", "data": "正在核对数据"}]
            text = payload["summary"]
            events.extend({"type": "delta", "data": text[i:i + 9]} for i in range(0, len(text), 9))
            events.append({"type": "result", "data": payload})
            route.fulfill(content_type="application/x-ndjson",
                          body="".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
        else:
            route.fulfill(json=payload)

    def history(route):
        owner = route.request.headers.get("x-demo-user") or "u-admin"
        items = [
            {"session_id": sid, "title": turns[0]["question"], "turn_count": len(turns),
             "updated_at": turns[-1]["sent_at"], "created_at": turns[0]["sent_at"]}
            for (user, sid), turns in reversed(stored.items()) if user == owner
        ]
        route.fulfill(json={"demo": True, "items": items})

    def history_detail(route):
        owner = route.request.headers.get("x-demo-user") or "u-admin"
        sid = unquote(route.request.url.split("?")[0].split("/")[-1])
        turns = stored.get((owner, sid))
        if not turns:
            route.fulfill(status=404, json={"detail": "历史对话不存在或当前岗位不可见"})
        else:
            route.fulfill(json={"demo": True, "session_id": sid, "turn_count": len(turns), "turns": turns})

    def forbid_delete(route):
        deleted.append(route.request.url)
        route.fulfill(json={"cleared": True})

    def snap(name):
        if output and memory:
            page.screenshot(path=output / f"{name}.png")

    page.route("**/api/health", health)
    page.route("**/api/ai/chat", chat)
    manual = {"id": "manual-stock", "builtin": True, "filename": "stock.md", "archived": False, "active": 1}
    page.route("**/api/ai/knowledge/documents", lambda route: route.fulfill(json={"items": [document, manual]}))
    page.route("**/api/ai/knowledge/documents/manual-stock", lambda route: route.fulfill(
        json={"chunks": [{"id": "stock.md#C001", "content": "内置原文\n" + QUOTE}]}))
    page.route("**/api/ai/knowledge/documents/" + DOC, detail)
    page.route(re.compile(r"/api/ai/chat/sessions(?:\?.*)?$"), history)
    page.route(re.compile(r"/api/ai/chat/sessions/[^/?]+$"), history_detail)
    page.route("**/api/ai/chat/session/*", forbid_delete)
    page.goto(url)
    trigger = page.get_by_role("button", name="全局 Copilot")
    trigger.click()
    dialog = page.locator(".copilot-dialog")
    prompt = dialog.get_by_role("textbox", name="向 Copilot 提问")
    expect(prompt).to_be_visible()
    expect(dialog.get_by_role("button", name="SQL 问数")).to_have_count(0)
    send = dialog.get_by_role("button", name="提问", exact=True)
    history_button = dialog.get_by_role("button", name="历史对话", exact=True)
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
    submit(FIRST)
    expect(turns.first).to_contain_text("可用 12 件")
    expect(prompt).to_be_focused()
    prompt.fill(NEXT)
    prompt.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
    prompt.press("Shift+Enter")
    expect(prompt).to_have_value(NEXT + "\n")
    assert len(requests) == 1
    send.click()
    expect(turns).to_have_count(2)
    expect(turns.last.locator(".cp-tools")).to_be_visible()
    expect(turns.last).to_contain_text("可售 3 天")
    expect(turns.first).to_contain_text(FIRST)
    expect(turns.last).to_contain_text(NEXT)
    assert requests[1]["question"] == NEXT
    assert requests[1].get("sku_code") == (None if memory else "SKU-A400")
    session = requests[0]["session_id"]
    assert session and requests[1]["session_id"] == session
    snap("two-turns")
    turns.first.get_by_role("button", name="分析与依据").click()
    turns.first.get_by_role("button", name="可追溯数据证据").click()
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
    submit(JOINT)
    assert "sku_code" not in requests[-1]
    turns.last.get_by_role("button", name="分析与依据").click()
    panel = turns.last.locator(".copilot-panel")
    panel.get_by_role("button", name="可追溯数据证据").click()
    for marker in ("[E1]", "[K1]", "草稿，待核实"):
        expect(panel).to_contain_text(marker)
    turns.last.get_by_role("button", name="收起分析").click()
    submit("权限测试")
    expect(turns.last).to_contain_text("权限拒绝")
    prompt.fill("模拟失败")
    prompt.press("Enter")
    expect(turns.last.get_by_role("alert")).to_contain_text("服务暂不可用")
    turns.last.get_by_role("button", name="重试").click()
    expect(turns.last.locator(".cp-tools")).to_be_visible()
    expect(turns.last).to_contain_text("第 7 轮回答")
    expect(turns).to_have_count(6)
    submit("长报告")
    expect(turns.last.get_by_role("table")).to_be_visible()
    submit("继续")
    expect(turns).to_have_count(8)
    assert all(body["session_id"] == session for body in requests)
    history_button.click()
    history_panel = dialog.get_by_role("region", name="历史对话")
    history_item = history_panel.get_by_role("button", name=f"打开历史对话：{FIRST}")
    expect(history_item).to_contain_text("8 轮")
    history_item.click()
    expect(log).to_be_visible()
    expect(turns).to_have_count(8)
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
    history_button.click()
    expect(history_panel.get_by_role("button", name=f"打开历史对话：{FIRST}")).to_be_visible()
    history_panel.get_by_role("button", name="返回对话").click()
    expect(log).to_be_visible()

    page.set_viewport_size({"width": 390, "height": 740})
    submit("请核对以下订单号\n" + "ORDER-TEST-0123456789" * 32)
    expect(turns.last.locator(".cp-bubble")).to_be_in_viewport(timeout=1500)
    assert log.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    page.set_viewport_size({"width": 1280, "height": 760})

    # A dashboard prompt should be sent once and must not be sent again by reset.
    page.keyboard.press("Escape")
    page.get_by_role("button", name="管理层视角", exact=True).click()
    page.get_by_role("button", name="完整晨报", exact=True).click()
    page.get_by_role("button", name="向 AI 追问晨报").click()
    expect(turns).to_have_count(3)
    expect(turns.last.locator(".cp-tools")).to_be_visible()
    assert "晨报" in requests[-1]["question"]
    reset.click()
    expect(dialog.get_by_text("想了解哪项业务？")).to_be_visible()

    # Both fresh replies and restored records must use the current workspace identity.
    submit(AD_LINKS)
    links = turns.last.locator(".cp-records li button")
    expect(links.locator(".cp-record-link")).to_have_text(["搜索词", "广告活动", "广告活动"])
    links.first.click()
    expect(dialog).not_to_be_visible()
    expect(page.get_by_label("按 SKU 过滤词表")).to_have_value("SKU-A100")
    trigger.click()
    history_button.click()
    history_panel.get_by_role("button", name=f"打开历史对话：{AD_LINKS}").click()
    for index, campaign in ((2, "cmp-sb-100"), (1, "cmp-a100")):
        links.nth(index).click()
        expect(dialog).not_to_be_visible()
        expect(page.get_by_label("当前广告活动")).to_have_value(campaign)
        trigger.click()

    page.keyboard.press("Escape")
    page.get_by_label("切换演示岗位").select_option("u-warehouse")
    expect(page.get_by_label("切换演示岗位")).to_have_value("u-warehouse")
    trigger.click()
    expect(log).not_to_be_visible()
    expect(prompt).to_have_value("")
    submit(NEXT)
    assert requests[-1]["session_id"] not in {requests[0]["session_id"], requests[-2]["session_id"]}
    # Simulate stale destinations without granting the warehouse role access to ads.
    submit(AD_LINKS)
    expect(links.locator(".cp-record-link")).to_have_text(["无页面权限"] * 3)
    for index in range(3):
        expect(links.nth(index)).to_be_disabled()
    for actor, example in (
        ("u-us-ads", "美国站 SKU-A100 近 7 天 ACOS 是多少？按规范能直接调预算吗？"),
        ("u-finance", "美国站 SKU-A100 近 7 天贡献利润变化多少？按口径扣过头程了吗？"),
    ):
        page.keyboard.press("Escape")
        page.get_by_label("切换演示岗位").select_option(actor)
        expect(page.get_by_label("切换演示岗位")).to_have_value(actor)
        trigger.click()
        expect(log).not_to_be_visible()
        dialog.get_by_role("button", name=example).click()
        expect(turns.last.locator(".cp-tools")).to_be_visible()
        assert requests[-1]["question"] == example and requests[-1]["session_id"] != requests[-2]["session_id"]
    reset.click()
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    for width in (1280, 390, 320):
        page.set_viewport_size({"width": width, "height": 800})
        submit(PARTIAL)
        turn = turns.last
        bubble = turn.locator(".cp-joint")
        for marker in ("已查到什么", "还缺什么", "2026-12-10", "草稿，待核实", "检索降级", "覆盖 未知"):
            expect(bubble).to_contain_text(marker)
        expect(bubble.get_by_text(GAP, exact=True)).to_have_count(1)
        expect(bubble.get_by_role("button")).to_have_count(2)
        expect(bubble.get_by_role("link")).to_have_count(0)
        snap(f"partial-{width}")
        for eid, expected in (("E1", "0 件"), ("K1", "本章原文")):
            ref = bubble.get_by_role("button", name=f"查看依据 [{eid}]")
            ref.press("Enter")
            card = turn.locator(".cp-sources [data-active=true]")
            expect(card).to_contain_text(expected)
            expect(card).not_to_contain_text("不相关章节")
            expect(card.get_by_role("link")).to_have_count(0)
            back = card.get_by_role("button", name="返回引用")
            expect(back).to_be_focused()
            assert log.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
            if eid == "K1":
                snap(f"source-{width}")
                back.press("Enter")
            else:
                page.keyboard.press("Escape")
            expect(ref).to_be_focused()
            expect(ref).to_be_in_viewport()
            expect(card).to_have_count(0)
        turn.get_by_role("button", name="复制正文").click()
        expect(turn.get_by_role("button", name="已复制")).to_be_visible()
        assert page.evaluate("navigator.clipboard.readText()").replace("\r\n", "\n") == SUMMARY
        turn.get_by_role("button", name="补充范围").click()
        expect(prompt).to_be_focused()
        expect(prompt).to_have_value(PARTIAL)
        prompt.fill("尚未提交的范围")
        turn.get_by_role("button", name="补充范围").click()
        expect(prompt).to_have_value("尚未提交的范围")
        count = turns.count()
        previous = requests[-1]
        turn.get_by_role("button", name="重新查询").click()
        expect(turns).to_have_count(count + 1)
        expect(turns.last.locator(".cp-joint")).to_be_visible()
        assert requests[-1] == previous == {"question": PARTIAL, "session_id": previous["session_id"]}
        expect(prompt).to_have_value("尚未提交的范围")
        expect(turns.nth(count - 1).get_by_role("button", name="重新查询")).to_have_count(0)

    assert reads == ["u-finance"] * 3
    for active, archived in ((2, False), (1, True)):
        document.update(active=active, archived=archived)
        turns.last.get_by_role("button", name="查看依据 [K1]").click()
        expect(turns.last.locator(".cp-sources")).to_contain_text("无法核实")
        expect(turns.last.locator("blockquote")).to_have_count(0)
        page.keyboard.press("Escape")
    assert len(reads) == 3
    submit("内置手册")
    turns.last.get_by_role("button", name="分析与依据").click()
    sources = turns.last.locator(".cp-sources")
    expect(sources.locator("section")).to_have_count(2)
    sources.get_by_role("button", name=re.compile("K1")).click()
    expect(sources.locator("blockquote")).to_contain_text("内置原文")
    page.keyboard.press("Escape")
    expect(turns.last.get_by_role("button", name="分析与依据")).to_be_focused()
    submit("无效编号")
    expect(turns.last.locator(".cp-refs")).to_have_count(0)
    submit("旧版联合回答")
    expect(turns.last.locator(".cp-refs button")).to_have_count(2)
    session = requests[-1]["session_id"]
    saved = stored[("u-finance", session)]
    saved[-1]["result"] = dict(answer(0, "知识库检索记录 · 请按当前权限重新查询", False),
                               model_used="history-redacted")
    saved[-1]["question"] = PARTIAL
    history_button.click()
    history_panel.get_by_role("button", name=f"打开历史对话：{PARTIAL}").click()
    expect(turns.last).to_contain_text("请按当前权限重新查询")
    expect(turns.last.locator(".cp-refs")).to_have_count(0)
    turns.last.get_by_role("button", name="重新查询").click()
    expect(turns.last.locator(".cp-joint")).to_be_visible()
    assert requests[-1] == {"question": PARTIAL, "session_id": session}
    hidden = "授权范围已变化或无法核实，请按当前权限重新查询"
    saved[-1].update(question=hidden, result=dict(answer(0, hidden, False), model_used="history-redacted"))
    history_button.click()
    history_panel.get_by_role("button", name=f"打开历史对话：{PARTIAL}").click()
    expect(turns.last).to_contain_text(hidden)
    expect(turns.last.get_by_role("button", name="重新查询")).to_have_count(0)
    turns.last.get_by_role("button", name="补充范围").click()
    expect(prompt).to_have_value("")
    reset.click()
    prompt.fill("你好")
    prompt.press("Enter")
    expect(turns.last.locator(".cp-bubble")).to_have_text("你好！我是 ERP 助手。")
    expect(turns.last.locator(".cp-tools")).to_have_count(0)
    expect(dialog).to_contain_text("演示数据")
    assert not deleted, deleted
    assert not errors, errors
    print("PASS", "session memory" if memory else "legacy SKU", len(requests), "requests")


def check_agent_loop(page, url, output):
    """Exercise the live user conversation, audit log, tool chaining and history replay."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    page.get_by_label("切换演示岗位").select_option("u-admin")
    page.get_by_role("button", name="全局 Copilot").click()
    dialog = page.locator(".copilot-dialog")
    prompt = dialog.get_by_role("textbox", name="向 Copilot 提问")
    turns = dialog.locator(".cp-turn")
    questions = [
        ("你好", "conversation"),
        ("你会唱歌吗", "conversation"),
        ("查一下有哪些待办", "erp_cross_domain"),
        ("你刚才过大模型了吗", "execution_history"),
        ("查一下我的待办，再看看美国站还有几单待发货", "multi_read"),
        ("美国站最近七天销量前三名，再看第一名的库存", "multi_read"),
    ]
    session = None
    replies = []
    for index, (question, route) in enumerate(questions, 1):
        with page.expect_response(re.compile(r"/api/ai/chat$"), timeout=45000) as pending:
            prompt.fill(question)
            prompt.press("Enter")
        response = pending.value
        assert response.ok, response.status
        body = response.request.post_data_json
        assert body["question"] == question and "query_mode" not in body
        session = session or body["session_id"]
        assert session and body["session_id"] == session
        result = agent_result(response)
        replies.append(result)
        audit = result["model_audit"]
        print(index, result["route"], result["trace_id"], audit["calls"], "calls", flush=True)
        assert result["route"] == route and not result["draft_ref"]
        assert audit["channel"] == "bailian_demo" and not audit["failures"]
        assert len(audit["steps"]) == audit["calls"]
        expect(turns).to_have_count(index)
        detail = turns.last.locator(".cp-execution")
        expect(detail).to_be_visible()
        if index == 2:
            assert re.search("唱|歌|音|曲", result["summary"])
        if index == 3:
            assert audit["calls"] >= 1 and any(s["node"] == "tool:system.todos" for s in result["graph_trace"])
        if index == 4:
            assert audit["calls"] == 0 and "system.todos" in result["summary"]
            assert f'{replies[2]["model_audit"]["calls"]} 次' in result["summary"]
            assert replies[2]["trace_id"] in result["graph_trace"][0]["summary"]
        if index == 5:
            assert len(result["copilot_parts"]) == 2
            assert {"tool:system.todos", "tool:copilot_orders"} <= {s["node"] for s in result["graph_trace"]}
        if index == 6:
            ranking, stock = result["copilot_parts"]
            table = ranking["sql_result"]
            sku = table["rows"][0][table["columns"].index("SKU")]
            assert sku in stock["summary"] and any(s["node"] == "resolve_sku" for s in result["graph_trace"])
        if index in (3, 5, 6):
            detail.locator("summary").click()
            expect(detail.locator(".cp-model-step")).to_have_count(audit["calls"])
        if output and index >= 3:
            page.screenshot(path=output / f"agent10-{index}.png")
        if index == 5:
            page.set_viewport_size({"width": 390, "height": 844})
            detail.scroll_into_view_if_needed()
            assert dialog.locator(".cp-log").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
            if output:
                page.screenshot(path=output / "agent10-mobile.png")
            page.set_viewport_size({"width": 1440, "height": 950})
    dialog.get_by_role("button", name="历史对话", exact=True).click()
    dialog.get_by_role("button", name="打开历史对话：你好", exact=True).first.click()
    expect(turns).to_have_count(len(questions))
    expect(turns.last.locator(".cp-execution-body")).to_contain_text(replies[-1]["trace_id"])
    assert not errors, errors
    print("PASS live conversation, scoped tool chain, audit and history replay")


def check_planning(page, url, output):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    page.get_by_label("切换演示岗位").select_option("u-admin")
    page.get_by_role("button", name="全局 Copilot").click()
    dialog = page.locator(".copilot-dialog")
    prompt = dialog.get_by_role("textbox", name="向 Copilot 提问")
    turns = dialog.locator(".cp-turn")
    cases = [
        ("帮我把A100的库存销量和供应商报价一起列出来", 3),
        ("查A100美国仓库存，如果覆盖不足7天就测算补货", 2),
        ("查A300美国仓库存，如果覆盖不足7天就测算补货", 2),
        ("查待办；查美国站待发货订单；查A100库存；查A100供应商报价", 4),
        ("查美国站最近七天销量前三名并对比第一名和第二名各自的库存", 3),
    ]
    for index, (question, count) in enumerate(cases, 1):
        with page.expect_response(re.compile(r"/api/ai/chat$"), timeout=60000) as pending:
            prompt.fill(question)
            prompt.press("Enter")
        response = pending.value
        assert response.ok, response.status
        result = agent_result(response)
        plan = result["copilot_plan"]
        print(index, result["trace_id"], result["model_audit"]["calls"], plan, flush=True)
        assert result["model_audit"]["channel"] == "bailian_demo" and not result["draft_ref"]
        assert len(plan) == count, result["graph_trace"]
        assert all(s["status"] == "answered" for s in plan if s["status"] != "skipped")
        assert sum(s["status"] == "skipped" for s in plan) == int(index == 3)
        expect(turns).to_have_count(index)
        card = turns.last.get_by_role("region", name="任务计划")
        expect(card.get_by_role("listitem")).to_have_count(count)
        if index in (2, 3):
            tools = [s["node"] for s in result["graph_trace"]]
            assert ("tool:get_replenishment_calculation" in tools) == (index == 2)
            expect(card).to_contain_text("不成立" if index == 3 else "成立")
        if index == 5:
            table = result["copilot_parts"][0]["sql_result"]
            for i, name in enumerate(("第一名", "第二名")):
                item = next(s for s in plan if name in s["title"])
                code = table["rows"][i][table["columns"].index("SKU")]
                assert code in result["copilot_parts"][item["result_index"]]["summary"]
        card.evaluate("el => el.scrollIntoView({ block: 'start' })")
        if output:
            page.screenshot(path=output / f"plan-{index}.png")
        if index == 3:
            page.set_viewport_size({"width": 390, "height": 844})
            card.scroll_into_view_if_needed()
            assert dialog.locator(".cp-log").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
            if output:
                page.screenshot(path=output / "plan-mobile.png")
            page.set_viewport_size({"width": 1440, "height": 950})
    dialog.get_by_role("button", name="历史对话", exact=True).click()
    dialog.locator('.cp-history-item[aria-current="true"]').click()
    expect(turns).to_have_count(len(cases))
    expect(turns.last.locator(".cp-plan")).to_contain_text("第二名")
    assert not errors, errors
    print("PASS live plan, conditional reads, ranked products and history")


def check_conditions(page, url, output):
    """Check live branch selection against seeded inventory and read back the decision."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    page.get_by_label("切换演示岗位").select_option("u-admin")
    page.get_by_role("button", name="全局 Copilot").click()
    dialog = page.locator(".copilot-dialog")
    prompt = dialog.get_by_role("textbox", name="向 Copilot 提问")
    turns = dialog.locator(".cp-turn")
    cases = [
        ("美国仓", "覆盖不足7天且可用库存低于20件", True),
        ("美国仓", "覆盖不足7天或可用量低于10件且在途量低于15件", True),
        ("美国仓", "（覆盖不足7天或可用量低于10件）且在途量低于15件", False),
        ("深圳仓", "覆盖不足7天且可用库存低于20件", None),
    ]
    for index, (warehouse, expression, expected) in enumerate(cases, 1):
        question = f"查A100{warehouse}库存，如果{expression}就测算补货，否则查销量"
        with page.expect_response(re.compile(r"/api/ai/chat$"), timeout=60000) as pending:
            prompt.fill(question)
            prompt.press("Enter")
        response = pending.value
        assert response.ok, response.status
        result = agent_result(response)
        tasks = result["copilot_plan"]
        print(index, result["trace_id"], result["model_audit"]["calls"], tasks, flush=True)
        assert not result["draft_ref"] and len(tasks) == 3, result["graph_trace"]
        report = next(t["condition"] for t in tasks if t.get("condition"))
        assert report["matched"] is expected and report["expression"] == expression
        nodes = [s["node"] for s in result["graph_trace"]]
        assert nodes.count("tool:get_sku_inventory") == nodes.count("condition") == 1
        assert ("tool:get_replenishment_calculation" in nodes) == (expected is True)
        assert ("tool:get_sku_sales_metrics" in nodes) == (expected is False)
        expect(turns).to_have_count(index)
        card = turns.last.get_by_role("region", name="任务计划")
        detail = card.get_by_role("region", name="条件核对")
        expect(detail.locator("[data-match]")).to_have_count(len(report["checks"]))
        expect(detail).to_contain_text({True: "成立", False: "不成立", None: "缺少数据"}[expected])
        card.evaluate("el => el.scrollIntoView({ block: 'start' })")
        if output:
            page.screenshot(path=output / f"conditions-{index}.png")
        if index == 3:
            page.set_viewport_size({"width": 390, "height": 844})
            card.scroll_into_view_if_needed()
            assert dialog.locator(".cp-log").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            if output:
                page.screenshot(path=output / "conditions-mobile.png")
            page.set_viewport_size({"width": 1440, "height": 950})
    dialog.get_by_role("button", name="历史对话", exact=True).click()
    dialog.locator('.cp-history-item[aria-current="true"]').click()
    expect(turns).to_have_count(len(cases))
    expect(turns.nth(2).locator(".cp-condition")).to_contain_text("不成立")
    expect(turns.last.locator(".cp-condition")).to_contain_text("缺少数据")
    assert not errors, errors
    print("PASS live conditions, precedence, otherwise, missing data and history")


def check_starters(page, url):
    """Read the real starter buttons for each demo role, without creating saved chat sessions."""
    page.set_default_timeout(60000)
    page.goto(url)
    selector = page.get_by_label("切换演示岗位")
    expect(selector).to_be_visible()
    users = page.request.get(url.rstrip("/") + "/api/system/users", headers={"X-Demo-User": "admin"}).json()
    errors = []
    count = 0
    for user in users["items"]:
        if user["status"] != "active":
            continue
        actor = user["username"]
        selector.select_option(user["user_id"])
        page.get_by_role("button", name="全局 Copilot").click()
        dialog = page.locator(".copilot-dialog")
        expect(dialog.locator(".cp-starters")).to_contain_text(user["job_title"])
        questions = dialog.locator(".cp-examples button").all_inner_texts()
        assert questions and len(set(questions)) == len(questions)
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()
        for question in questions:
            count += 1
            response = page.request.post(url.rstrip("/") + "/api/ai/chat", timeout=80000,
                                         headers={"X-Demo-User": actor}, data={"question": question})
            data = response.json()
            status = data.get("answer_status", response.status)
            summary = data.get("summary", "")
            valid = response.ok and status == "answered" and not data.get("draft_ref") and bool(summary)
            if "断货风险" in question or "优先补货" in question:
                valid &= "现货覆盖不足 7 天" in summary
            if "库存和库龄" in question:
                valid &= "平均库龄" in summary and "可用库存" in summary
            if "库存和利润" in question:
                valid &= "可用库存" in summary and "贡献利润" in summary
            if "英国站" in question and "利润" in question:
                valid &= "SKU-A400" in summary and "GBP" in summary
            if "货件延误" in question:
                valid &= "到仓前缺口" in summary
            if "FNSKU" in question:
                valid &= data.get("route") == "knowledge_rag" and "FNSKU" in summary and "MSKU" in summary
            if "ACOS 有什么变化" in question:
                valid &= "个百分点" in summary or "无法比较" in summary
            print("PASS" if valid else "FAIL", actor, question, status, flush=True)
            if not valid:
                errors.append((actor, question, status, summary[:120], data.get("limitations")))
    assert count and not errors, errors
    print("PASS", count, "live Copilot starters")


def check_live(page, url, output):
    cases = Path(__file__).resolve().parents[1] / "docs" / "Agent10-验收样例.jsonl"
    questions = {row["id"]: row["question"] for row in map(json.loads, cases.read_text("utf-8").splitlines())}
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    page.get_by_label("切换演示岗位").select_option("u-buyer")
    page.get_by_role("button", name="全局 Copilot").click()
    dialog = page.locator(".copilot-dialog")
    prompt = dialog.get_by_role("textbox", name="向 Copilot 提问")
    turns = dialog.locator(".cp-turn")
    session = None
    for index, case in enumerate(("J01", "J02"), 1):
        with page.expect_response(re.compile(r"/api/ai/chat$"), timeout=45000) as pending:
            if index == 1:
                dialog.get_by_role("button", name=questions[case]).click()
            else:
                page.set_viewport_size({"width": 390, "height": 800})
                prompt.fill(questions[case])
                prompt.press("Enter")
        response = pending.value
        assert response.ok, response.status
        body = response.request.post_data_json
        assert body["question"] == questions[case] and body["session_id"]
        assert session is None or session == body["session_id"]
        session = body["session_id"]
        result = agent_result(response)
        assert result["route"] == "joint" and not result["draft_ref"]
        assert "SKU-A100" in result["summary"]
        tools = {step["node"] for step in result["graph_trace"]}
        assert "tool:get_sku_inventory" in tools
        if index == 2:
            assert "tool:get_shipment_eta_risks" in tools
        expect(turns).to_have_count(index)
        turn = turns.last
        expect(turn.locator(".cp-joint")).to_contain_text(result["data_as_of"])
        expect(turn).to_contain_text("演示数据")
        if output:
            page.screenshot(path=output / f"{case}.png")
        for eid in ("E1", "K1"):
            item = next(e for e in result["evidence"] if e["evidence_id"] == eid)
            button = turn.get_by_role("button", name=f"查看依据 [{eid}]")
            button.press("Enter")
            active = turn.locator(".cp-sources [data-active=true]")
            expect(active).to_contain_text(item["metric"])
            if eid == "K1":
                expect(active.locator("blockquote")).to_be_visible()
                expect(active).to_contain_text(item["heading"])
                expect(active).to_contain_text(item["document_status"])
                if item["document_version"]:
                    active.get_by_text("完整来源编号").click()
                    expect(active).to_contain_text(item["document_version"])
                    active.get_by_text("完整来源编号").click()
                    active.get_by_role("button", name="返回引用").focus()
                if output:
                    page.screenshot(path=output / f"{case}-source.png")
            else:
                expect(active).to_contain_text(item["source_id"])
            page.keyboard.press("Escape")
            expect(button).to_be_focused()
            assert dialog.locator(".cp-log").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        print("PASS", case, result["answer_status"], result["data_as_of"],
              len(result.get("claims", [])), "claims", len(result["evidence"]), "sources")
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5174/")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--live", action="store_true", help="Send two read-only buyer questions to the demo")
    parser.add_argument("--starters", action="store_true", help="Check visible starter questions for every demo role")
    parser.add_argument("--agent-loop", action="store_true", help="Verify the online demo with six read-only turns")
    parser.add_argument("--planning", action="store_true", help="Verify task dependencies against the online demo")
    parser.add_argument("--conditions", action="store_true", help="Check compound inventory rules in the online demo")
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", args=["--disable-lcd-text"])
        if args.starters:
            check_starters(browser.new_page(viewport={"width": 1440, "height": 950}), args.url)
        elif args.conditions:
            check_conditions(browser.new_page(viewport={"width": 1440, "height": 950}), args.url, args.output)
        elif args.planning:
            check_planning(browser.new_page(viewport={"width": 1440, "height": 950}), args.url, args.output)
        elif args.agent_loop:
            check_agent_loop(browser.new_page(viewport={"width": 1440, "height": 950}), args.url, args.output)
        elif args.live:
            check_live(browser.new_page(viewport={"width": 1280, "height": 800}), args.url, args.output)
        else:
            for supports_memory in (True, False):
                tab = browser.new_page(viewport={"width": 1280, "height": 760})
                tab.set_default_timeout(7000)
                check(tab, args.url, args.output, supports_memory)
                tab.close()
        browser.close()
