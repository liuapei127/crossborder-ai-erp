"""Feedback queue and gateway contracts. No model provider, prediction or training required."""
from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
import inspect
import json
from pathlib import Path
import re

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.ai.copilot import v4_router
from app.ai.gateway import router
from app.ai.learning.feedback_store import (
    feedback_counts, list_feedback, load_approved_samples, review_feedback, submit_feedback,
)
from app.core.config import settings
from app.core.security import UserContext, get_current_user

OPS = UserContext("us_ops", "us_ops", "美站运营", "ops", ("private-store",), ("private-warehouse",))
ADMIN = UserContext("u-admin", "admin", "管理员", "admin", (), ())
APPROVER = UserContext("u-approver", "approver", "复核员", "approver", (), ())
FEEDBACK = "/api/ai/learning/feedback"
STATUS = "/api/ai/learning/status"
REQUEST = {"question": "SKU-A100 还有几天库存？", "issue_stage": "metric"}
APPROVE = {"decision": "approved", "mother_topic_id": "stock_01", "task_kind": "fact_query"}


@pytest.fixture(autouse=True)
def learning_dir(tmp_path: Path):
    original = (settings.copilot_learning_dir, settings.copilot_local_classifier_mode,
                settings.copilot_local_classifier_path)
    try:
        settings.copilot_learning_dir = tmp_path
        settings.copilot_local_classifier_mode = "off"
        settings.copilot_local_classifier_path = str(tmp_path / "absent.json")
        yield tmp_path
    finally:
        (settings.copilot_learning_dir, settings.copilot_local_classifier_mode,
         settings.copilot_local_classifier_path) = original


def test_submission_redacts_before_persisting_and_never_trains(tmp_path):
    secrets = ["https://example.org/orders", "Bearer abcdefgh+/=", "alice@example.org", "13800138000"]
    text = "查库存 " + " ".join(secrets)
    item = submit_feedback(tmp_path, OPS, question=text, issue_stage="retrieval", comment=text,
                           trace_id=secrets[2], predicted_route=secrets[0])
    assert re.fullmatch(r"fb-[a-f0-9]{12}", item["feedback_id"])
    assert datetime.fromisoformat(item["created_at"]).utcoffset() == timedelta(0)
    assert item["submitted_by_role"] == OPS.role and item["status"] == "pending_review"
    assert item["reviewed_by"] is item["task_kind"] is item["mother_topic_id"] is None
    assert item["domains"] == []
    assert item["question"].count("[redacted]") == item["comment"].count("[redacted]") == 4
    saved = (tmp_path / "feedback_queue.jsonl").read_text(encoding="utf-8")
    assert json.loads(saved) == item
    assert all(value not in saved for value in [*secrets, "abcdefgh", OPS.user_id, "private-store", "private-warehouse"])
    assert load_approved_samples(tmp_path) == []


@pytest.mark.parametrize("invalid", [
    {"question": " \n "}, {"question": "问" * 501}, {"comment": "字" * 401}, {"issue_stage": "approved"},
])
def test_submission_rejects_invalid_fields(tmp_path, invalid):
    with pytest.raises(ValueError):
        submit_feedback(tmp_path, OPS, **(REQUEST | invalid))
    assert feedback_counts(tmp_path) == {"total": 0, "pending_review": 0, "approved": 0, "rejected": 0}


def test_review_requires_role_and_valid_labels_before_mutation(tmp_path):
    item = submit_feedback(tmp_path, OPS, **REQUEST)
    key = item["feedback_id"]
    with pytest.raises(PermissionError):
        review_feedback(tmp_path, OPS, key, **APPROVE)
    for invalid in [
        {"decision": "pending_review"}, {"mother_topic_id": None}, {"mother_topic_id": "bad id"},
        {"mother_topic_id": "x" * 49}, {"task_kind": None}, {"task_kind": "write"},
        {"domains": ["unknown"]}, {"domains": ["stock", "sales", "profit", "ads", "todos", "listing"]},
    ]:
        with pytest.raises(ValueError):
            review_feedback(tmp_path, ADMIN, key, **(APPROVE | invalid))
    assert list_feedback(tmp_path) == [item]
    assert load_approved_samples(tmp_path) == []


def test_approval_exports_only_reviewed_training_fields_and_can_be_revoked(tmp_path):
    key = submit_feedback(tmp_path, OPS, **REQUEST, comment="请复核")["feedback_id"]
    submit_feedback(tmp_path, OPS, **REQUEST)
    item = review_feedback(tmp_path, APPROVER, key, **APPROVE, domains=["stock", "stock", "sales"],
                           note="已核对 alice@example.org")
    assert item["reviewed_by"] == APPROVER.user_id and item["reviewed_at"]
    assert item["review_note"] == "已核对 [redacted]"
    assert list_feedback(tmp_path, status="approved") == [item]
    assert load_approved_samples(tmp_path) == [{
        "id": key, "mother_topic_id": "stock_01", "question": REQUEST["question"], "task_kind": "fact_query",
        "domains": ["stock", "sales"], "is_write_request": False, "source": "human_reviewed",
    }]
    rejected = review_feedback(tmp_path, ADMIN, key, decision="rejected")
    assert rejected["mother_topic_id"] is rejected["task_kind"] is None
    assert feedback_counts(tmp_path) == {"total": 2, "pending_review": 1, "approved": 0, "rejected": 1}
    assert load_approved_samples(tmp_path) == []
    with pytest.raises(KeyError):
        review_feedback(tmp_path, ADMIN, "missing", decision="rejected")


def test_export_revalidates_metadata_on_disk(tmp_path):
    key = submit_feedback(tmp_path, OPS, **REQUEST)["feedback_id"]
    item = review_feedback(tmp_path, ADMIN, key, **APPROVE)
    path = tmp_path / "feedback_queue.jsonl"
    for changes in [{"status": "pending_review"}, {"status": "rejected"}, {"reviewed_by": None},
                    {"task_kind": "write"}, {"mother_topic_id": "!"}, {"domains": ["unknown"]}]:
        path.write_text(json.dumps(item | changes) + "\n", encoding="utf-8")
        assert load_approved_samples(tmp_path) == []


def test_concurrent_submissions_preserve_every_item_and_list_bounds(tmp_path):
    def send(index):
        return submit_feedback(tmp_path, OPS, **REQUEST, comment=str(index))

    with ThreadPoolExecutor(max_workers=4) as workers:
        submitted = list(workers.map(send, range(12)))
    rows = list_feedback(tmp_path)
    assert len(rows) == 12
    assert {item["feedback_id"] for item in rows} == {item["feedback_id"] for item in submitted}
    assert rows == sorted(rows, key=lambda row: row["created_at"], reverse=True)
    assert list_feedback(tmp_path, limit=1) == rows[:1]
    for invalid in [{"limit": 0}, {"limit": 201}, {"status": "any"}]:
        with pytest.raises(ValueError):
            list_feedback(tmp_path, **invalid)


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: OPS
    with TestClient(app) as web:
        yield web


def test_gateway_forbids_implicit_demo_admin_and_client_labels(client, tmp_path):
    for field in ["status", "reviewed_by", "mother_topic_id", "task_kind", "allowed_store_ids"]:
        assert client.post(FEEDBACK, json=REQUEST | {field: "approved"}).status_code == 422
    assert client.post(FEEDBACK, json=REQUEST | {"question": " "}).status_code == 400
    client.app.dependency_overrides[get_current_user] = lambda: replace(ADMIN, explicit_identity=False)
    assert client.post(FEEDBACK, json=REQUEST).status_code == 401
    assert client.get(STATUS).status_code == 401
    assert feedback_counts(tmp_path)["total"] == 0


@pytest.mark.parametrize("reviewer", [ADMIN, APPROVER])
def test_gateway_roles_review_and_status(client, reviewer, tmp_path):
    response = client.post(FEEDBACK, json=REQUEST)
    assert response.status_code == 200
    item = response.json()["feedback"]
    assert item["status"] == "pending_review"
    review = f"{FEEDBACK}/{item['feedback_id']}/review"
    assert client.get(FEEDBACK).status_code == 403
    assert client.get(STATUS).status_code == 403
    assert client.post(review, json=APPROVE).status_code == 403
    assert load_approved_samples(tmp_path) == []
    client.app.dependency_overrides[get_current_user] = lambda: reviewer
    assert client.get(FEEDBACK, params={"status": "bad"}).status_code == 400
    assert client.get(FEEDBACK, params={"limit": 201}).status_code == 422
    listing = client.get(FEEDBACK, params={"status": "pending_review"})
    assert listing.status_code == 200 and listing.json()["items"] == [item]
    assert listing.json()["counts"]["pending_review"] == 1
    assert client.post(f"{FEEDBACK}/missing/review", json=APPROVE).status_code == 404
    assert client.post(review, json={"decision": "approved"}).status_code == 400
    assert client.post(review, json=APPROVE | {"reviewed_by": "other"}).status_code == 422
    accepted = client.post(review, json=APPROVE)
    assert accepted.status_code == 200 and accepted.json()["feedback"]["reviewed_by"] == reviewer.user_id
    status = client.get(STATUS)
    assert status.status_code == 200
    assert status.json()["feedback_counts"]["approved"] == 1
    assert status.json()["auto_training_disabled"] is True and isinstance(status.json()["shadow"], dict)
    assert load_approved_samples(tmp_path)[0]["id"] == item["feedback_id"]


def test_missing_shadow_artifact_keeps_real_status_and_queue_available(client, tmp_path):
    from app.ai.learning.shadow_router import observe_shadow

    client.app.dependency_overrides[get_current_user] = lambda: ADMIN
    settings.copilot_local_classifier_mode = "shadow"
    assert observe_shadow(question=REQUEST["question"], actual_task_kind="fact_query") is None
    assert not (tmp_path / "shadow_observations.jsonl").exists()
    response = client.get(STATUS)
    assert response.status_code == 200
    assert response.json()["shadow"]["mode"] == "shadow"
    assert response.json()["shadow"]["model_loaded"] is False
    assert response.json()["feedback_counts"]["total"] == 0


@pytest.fixture
def shadow_branch():
    # A nonempty parse_intent_ir result requires a live provider. Inspect the actual
    # control flow instead of replacing the parser or replaying model output.
    entry = ast.parse(inspect.getsource(v4_router.try_handle)).body[0]
    parse = next(i for i, node in enumerate(entry.body) if isinstance(node, ast.Assign)
                 and isinstance(node.value, ast.Call) and ast.unparse(node.value.func) == "parse_intent_ir")
    guard, branch, dispatch = entry.body[parse + 1:parse + 4]
    assert isinstance(guard, ast.If) and ast.unparse(guard.test) == "ir is None"
    assert isinstance(guard.body[0], ast.Return)
    assert isinstance(branch, ast.If) and len(branch.body) == 1
    assert isinstance(branch.body[0], ast.Try)
    assert isinstance(dispatch, ast.Assign) and ast.unparse(dispatch.value.func) == "apply_v4_ir"
    return entry, branch


def test_shadow_off_skips_both_import_and_call(shadow_branch):
    entry, branch = shadow_branch
    assert ast.unparse(branch.test) == "getattr(settings, 'copilot_local_classifier_mode', 'off') != 'off'"
    assert not branch.orelse
    imports = [node for node in ast.walk(entry) if isinstance(node, ast.ImportFrom)
               and node.module == "app.ai.learning.shadow_router"]
    calls = [node for node in ast.walk(entry) if isinstance(node, ast.Call)
             and ast.unparse(node.func) == "observe_shadow"]
    assert imports == [branch.body[0].body[0]]
    assert calls == [branch.body[0].body[1].value]


def test_shadow_observes_only_ir_and_trace_metadata(shadow_branch):
    _, branch = shadow_branch
    lazy_import, observe = branch.body[0].body
    assert ast.unparse(lazy_import) == "from app.ai.learning.shadow_router import observe_shadow"
    assert isinstance(observe, ast.Expr) and not observe.value.args
    assert {kw.arg: ast.unparse(kw.value) for kw in observe.value.keywords} == {
        "question": "q", "actual_task_kind": "ir.task_kind", "actual_domains": "list(ir.domains)",
        "trace_id": "str(params.get('_trace_id') or '')", "model_used": "ir_model or ''",
    }


def test_shadow_failure_falls_through_to_normal_response(shadow_branch):
    entry, branch = shadow_branch
    protected = branch.body[0]
    handler, = protected.handlers
    assert ast.unparse(handler.type) == "Exception"
    assert len(handler.body) == 1 and isinstance(handler.body[0], ast.Pass)
    assert not protected.finalbody and not protected.orelse
    dispatch = entry.body[entry.body.index(branch) + 1]
    assert ast.unparse(dispatch.targets[0]) == "result"
    assert ast.unparse(entry.body[-1]) == "return result"
