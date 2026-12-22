"""Local, human-reviewed feedback. This module never starts training or imports the router."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from app.core.security import UserContext

ISSUE_STAGES = ("understanding", "retrieval", "metric", "explanation")
TASK_KINDS = ("fact_query", "method_policy", "hypothetical_calc", "diagnostic", "followup", "chat")
VALID_DOMAINS = (
    "stock", "sales", "ads", "profit", "restock", "logistics",
    "returns", "todos", "policy", "brief", "supplier", "listing",
)
_STATUSES = ("pending_review", "approved", "rejected")
_TOPIC = re.compile(r"[A-Za-z0-9_-]{2,48}")
_QUEUE = "feedback_queue.jsonl"
_LOCK = Lock()


def _clean(text: str | None, size: int) -> str:
    from app.ai.runtime.observability import sanitize_text

    # Also cover short Bearer values and standard token characters such as /, + and =.
    return sanitize_text(re.sub(r"(?i)bearer\s+\S+", "[redacted]", text or ""), max_len=size)


def _read(base_dir: Path) -> list[dict[str, Any]]:
    try:
        with (base_dir / _QUEUE).open(encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]
    except FileNotFoundError:
        return []


def _save(base_dir: Path, items: list[dict[str, Any]]) -> None:
    """Caller holds _LOCK over the entire read-modify-replace operation."""
    base_dir.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile("w", encoding="utf-8", dir=base_dir, delete=False)
    path = Path(temp.name)
    try:
        with temp as stream:
            for item in items:
                stream.write(json.dumps(item, ensure_ascii=False) + "\n")
        path.replace(base_dir / _QUEUE)
    finally:
        path.unlink(missing_ok=True)


def submit_feedback(
    base_dir: Path, user: UserContext, *, question: str, issue_stage: str,
    trace_id: str | None = None, predicted_route: str | None = None, comment: str = "",
) -> dict[str, Any]:
    if not question.strip() or len(question) > 500:
        raise ValueError("问题不能为空且最多 500 字")
    if issue_stage not in ISSUE_STAGES:
        raise ValueError("纠错环节无效")
    if len(comment) > 400:
        raise ValueError("说明最多 400 字")
    item = {
        "feedback_id": f"fb-{uuid4().hex[:12]}",
        "status": "pending_review",
        "submitted_by_role": user.role,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "question": _clean(question, 500),
        "issue_stage": issue_stage,
        "comment": _clean(comment, 400),
        "trace_id": _clean(trace_id, 64) or None,
        "predicted_route": _clean(predicted_route, 64) or None,
        "reviewed_by": None,
        "mother_topic_id": None,
        "task_kind": None,
        "domains": [],
    }
    with _LOCK:
        items = _read(base_dir)
        items.append(item)
        _save(base_dir, items)
    return item


def list_feedback(
    base_dir: Path, *, status: str | None = None, limit: int = 50,
) -> list[dict[str, Any]]:
    if status and status not in _STATUSES:
        raise ValueError("反馈状态无效")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("返回数量须为 1 至 200")
    with _LOCK:
        items = _read(base_dir)
    if status:
        items = [item for item in items if item["status"] == status]
    return sorted(items, key=lambda item: item["created_at"], reverse=True)[:limit]


def _valid_labels(topic: str | None, kind: str | None) -> bool:
    return isinstance(topic, str) and _TOPIC.fullmatch(topic) is not None and kind in TASK_KINDS


def review_feedback(
    base_dir: Path, reviewer: UserContext, feedback_id: str, *, decision: str,
    mother_topic_id: str | None = None, task_kind: str | None = None,
    domains: list[str] | None = None, note: str = "",
) -> dict[str, Any]:
    reviewer.require_roles(["admin", "approver"])
    if decision not in ("approved", "rejected"):
        raise ValueError("复核决定无效")
    if len(note) > 400:
        raise ValueError("复核说明最多 400 字")
    if decision == "approved":
        if not _valid_labels(mother_topic_id, task_kind):
            raise ValueError("通过时须填写合法的母题编号和任务类型")
        if any(domain not in VALID_DOMAINS for domain in domains or []):
            raise ValueError("业务域无效")
        domains = list(dict.fromkeys(domains or []))
        if len(domains) > 5:
            raise ValueError("最多标注 5 个业务域")
    else:
        mother_topic_id, task_kind, domains = None, None, []

    review_note = _clean(note, 400)
    with _LOCK:
        items = _read(base_dir)
        item = next((row for row in items if row["feedback_id"] == feedback_id), None)
        if item is None:
            raise KeyError(feedback_id)
        item.update(
            status=decision, reviewed_by=reviewer.user_id, reviewed_at=datetime.now(timezone.utc).isoformat(),
            review_note=review_note, mother_topic_id=mother_topic_id, task_kind=task_kind, domains=domains,
        )
        _save(base_dir, items)
    return item


def load_approved_samples(base_dir: Path) -> list[dict[str, Any]]:
    with _LOCK:
        items = _read(base_dir)
    samples = []
    for item in items:
        if item.get("status") != "approved" or not item.get("reviewed_by") or not item.get("reviewed_at"):
            continue
        if not _valid_labels(item.get("mother_topic_id"), item.get("task_kind")):
            continue
        domains = item.get("domains")
        if not isinstance(domains, list) or len(domains) > 5 or any(d not in VALID_DOMAINS for d in domains):
            continue
        samples.append({
            "id": item["feedback_id"], "mother_topic_id": item["mother_topic_id"],
            "question": item["question"], "task_kind": item["task_kind"], "domains": domains,
            "is_write_request": False, "source": "human_reviewed",
        })
    return samples


def feedback_counts(base_dir: Path) -> dict[str, int]:
    with _LOCK:
        items = _read(base_dir)
    counts = dict.fromkeys(_STATUSES, 0)
    for item in items:
        counts[item["status"]] += 1
    return {"total": len(items), **counts}
