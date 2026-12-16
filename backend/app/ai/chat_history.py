"""Persistent Copilot conversation history built from the AI trace table.

A conversation turn is already stored as an AIAnalysis row by the AI Gateway.
History reads those rows without duplicating user content in a new table, while
preserving the existing managed-document redaction and per-user isolation.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, defer

from app.core.security import UserContext
from app.models.entities import AIAnalysis
from app.ai.schemas import AIScenarioResponse

CHAT_SCENARIO = "global_copilot"
_ROLE_KEY = "_role"
_SCAN_LIMIT = 2000
_MAX_SESSIONS = 50
_MAX_TURNS = 200
HIDDEN = "授权范围已变化或无法核实，请按当前权限重新查询"


def scope_key(user: UserContext) -> str:
    grants = [sorted(set(items)) for items in (
        user.allowed_store_ids, user.allowed_warehouse_ids, user.allowed_modules, user.allowed_actions,
    )]
    values = [user.user_id, user.role, user.explicit_identity, user.can_view_cost, user.can_view_money, grants]
    from app.core.config import settings
    if not settings.local_demo:
        values.extend([settings.app_env, sorted(settings.cross_domain)])
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def placeholder(trace_id: str, summary: str) -> AIScenarioResponse:
    # Start empty so future fields cannot accidentally persist excerpts or ERP facts.
    return AIScenarioResponse(scenario=CHAT_SCENARIO, agent_id="Agent 10", owner="core",
                              summary=summary, trace_id=trace_id, data_as_of="", confidence=0,
                              model_used="history-redacted")


def trace_summary(row: AIAnalysis, user: UserContext) -> str:
    from app.core.config import settings
    if row.scenario == CHAT_SCENARIO or not settings.local_demo:
        payload = _payload(row) or {}
        if (row.user_id != user.user_id or payload.get(_ROLE_KEY) != user.role
                or payload.get("_scope") != scope_key(user)):
            return HIDDEN
    return row.summary[:160]


def require_review_scope(trace: AIAnalysis, user: UserContext) -> None:
    """Do not let a previous role, permission set or demo trace authorize a new review."""
    from app.core.config import settings
    recorded = (_payload(trace) or {}).get("_scope")
    if not settings.local_demo or recorded is not None:
        if trace.user_id != user.user_id or recorded != scope_key(user):
            raise PermissionError(HIDDEN)


def clean_session_id(value: Any) -> str:
    return str(value or "").strip()[:64]


def _iso(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _payload(row: AIAnalysis) -> dict[str, Any] | None:
    try:
        value = json.loads(row.input_json or "{}")
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _context(row: AIAnalysis, user: UserContext, scope: str) -> tuple[str, str, bool] | None:
    payload = _payload(row)
    if payload is None:
        return None
    role = payload.get(_ROLE_KEY)
    if role is not None and role != user.role:
        return None
    session_id = clean_session_id(payload.get("session_id"))
    if not session_id:
        return None
    allowed = role == user.role and payload.get("_scope") == scope
    question = str(payload.get("question") or "").strip() if allowed else HIDDEN
    return session_id, question, allowed


def recent_rows(db: Session, limit: int, *filters, with_response: bool = False) -> list[AIAnalysis]:
    # Sorting entire reports can exhaust MySQL's sort buffer. Filter before limiting,
    # then fetch the authorized rows by primary key without a second filesort.
    ids = db.scalars(select(AIAnalysis.id).where(*filters)
                     .order_by(desc(AIAnalysis.created_at), desc(AIAnalysis.id)).limit(limit)).all()
    if not ids:
        return []
    stmt = select(AIAnalysis).where(AIAnalysis.id.in_(ids), *filters)
    if not with_response:
        stmt = stmt.options(defer(AIAnalysis.response_json))
    rows = {r.id: r for r in db.scalars(stmt)}
    return [rows[key] for key in ids if key in rows]


def _rows(db: Session, user: UserContext, *, with_response: bool = False) -> list[AIAnalysis]:
    return recent_rows(db, _SCAN_LIMIT, AIAnalysis.user_id == user.user_id,
                       AIAnalysis.scenario == CHAT_SCENARIO, with_response=with_response)


def list_sessions(db: Session, user: UserContext, limit: int = 30) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), _MAX_SESSIONS))
    sessions: dict[str, dict[str, Any]] = {}
    scope = scope_key(user)
    for row in _rows(db, user):
        context = _context(row, user, scope)
        if context is None:
            continue
        session_id, question, _ = context
        if session_id not in sessions:
            sessions[session_id] = {
                "session_id": session_id,
                "title": (question or "未命名对话")[:80],
                "turn_count": 0,
                "updated_at": _iso(row.created_at),
                "created_at": _iso(row.created_at),
            }
        item = sessions[session_id]
        item["turn_count"] += 1
        if question:
            # Rows are newest first; the last assignment is the first question.
            item["title"] = question[:80]
        item["created_at"] = _iso(row.created_at)
    return list(sessions.values())[:limit]


def get_session(db: Session, user: UserContext, session_id: str, limit: int = _MAX_TURNS) -> dict[str, Any] | None:
    session_id = clean_session_id(session_id)
    if not session_id:
        return None
    limit = max(1, min(int(limit), _MAX_TURNS))
    turns: list[dict[str, Any]] = []
    scope = scope_key(user)
    for row in _rows(db, user, with_response=True):
        context = _context(row, user, scope)
        if context is None or context[0] != session_id:
            continue
        try:
            result = json.loads(row.response_json or "") if context[2] else placeholder(row.trace_id, HIDDEN).model_dump()
        except (TypeError, ValueError):
            result = None
        if not isinstance(result, dict) or not isinstance(result.get("summary"), str):
            continue
        turns.append({
            "trace_id": row.trace_id,
            "question": context[1],
            "sent_at": _iso(row.created_at),
            "status": row.status,
            "result": result,
        })
        if len(turns) >= limit:
            break
    if not turns:
        return None
    turns.reverse()
    return {"session_id": session_id, "turn_count": len(turns), "turns": turns}
