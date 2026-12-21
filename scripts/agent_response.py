"""Read JSON or the terminal result from a Playwright agent response."""
import json


def agent_result(response):
    if "application/x-ndjson" not in response.headers.get("content-type", ""):
        return response.json()
    text = ""
    for line in response.text().split("\n"):
        if not line.strip():
            continue
        event = json.loads(line)
        kind, data = event["type"], event["data"]
        if kind == "error":
            raise AssertionError(data)
        if kind == "reset":
            text = ""
        if kind == "delta":
            text += data
        if kind == "result":
            assert text == data["summary"], "流式正文与最终摘要不一致"
            return data
    raise AssertionError("未收到最终分析结果")
