"""Agent 10 acceptance tests with isolated MySQL, local documents and no network model."""
from pathlib import Path
import json
import os

import pytest
from fastapi.testclient import TestClient

from app.ai import memory
from app.core.config import settings
from app.main import app

DOCS = Path(__file__).resolve().parents[2] / "docs"
CASES = {item["id"]: item for item in map(json.loads, (DOCS / "Agent10-验收样例.jsonl").read_text("utf8").splitlines())}
BUYER = {"X-Demo-User": "u-buyer"}
ADMIN = {"X-Demo-User": "u-admin"}
DOCUMENTS = "/api/ai/knowledge/documents"
_observations = []


@pytest.fixture
def client(fresh_demo_db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "knowledge_dir", tmp_path)
    monkeypatch.setattr(settings, "redis_url", "")
    monkeypatch.setattr(settings, "dashscope_api_key", "")
    monkeypatch.setattr(settings, "copilot_joint_budget_seconds", 60)
    memory.reset_memory_cache()
    with TestClient(app) as c:
        for path in sorted((DOCS / "knowledge_drafts").glob("0[123]-*.md")):
            roles = {"01": ["buyer", "finance", "ads_specialist"], "02": ["buyer"],
                     "03": ["ads_specialist", "finance"]}[path.stem[:2]]
            result = c.post(DOCUMENTS, headers=ADMIN, data={"title": path.stem[3:], "roles": roles},
                            files={"file": (path.name, path.read_bytes())})
            assert result.status_code == 200, result.text
        yield c
    memory.reset_memory_cache()


def ask(client, case_id, headers=BUYER, session="stock", endpoint="/api/ai/chat", **params):
    expected = CASES[case_id]
    res = client.post(endpoint, headers=headers,
                      json={"question": expected["question"], "session_id": session, **params})
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["route"], body["answer_status"]) == (expected["route"], expected["status"]), body["summary"]
    assert [n["node"][5:] for n in body["graph_trace"] if n["node"].startswith("tool:")] == expected["tools"]
    assert not body["draft_ref"]
    if body["route"] == "joint":
        assert len(body["claims"]) == len(body["evidence"])
        for claim, item in zip(body["claims"], body["evidence"], strict=True):
            assert claim["evidence_ids"] == [item["evidence_id"]]
            assert claim["text"] in body["summary"]
            if item["source_type"] == "domain_tool":
                assert claim["kind"] == "fact" and item["scope"]
                assert item["as_of"] or body["data_as_of"] == "未知"
            else:
                assert claim["kind"] == "reference" and claim["text"] == item["value"]
    for label in expected["sources"]:
        doc, heading = label.split("/")
        if doc != "公共手册":
            assert any(doc in e["metric"] and heading in e["metric"] for e in body["evidence"]), body["summary"]
    if directory := os.getenv("COPILOT_DEV_DIR"):
        _observations.append(dict(id=case_id, route=body["route"], status=body["answer_status"],
                                  tools=expected["tools"], endpoint=endpoint, actor=headers["X-Demo-User"],
                                  evidence=len(body["evidence"]), missing=len(body["missing_items"])))
        report = Path(directory) / "development.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(_observations, ensure_ascii=False, indent=2) + "\n", "utf8")
    return body
