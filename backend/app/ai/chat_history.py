"""Persistent Copilot conversation history built from the AI trace table.

A conversation turn is already stored as an AIAnalysis row by the AI Gateway.
History reads those rows without duplicating user content in a new table, while
preserving the existing managed-document redaction and per-user isolation.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.models.entities import AIAnalysis

CHAT_SCENARIO = "global_copilot"
_ROLE_KEY = "_role"
_SCAN_LIMIT = 2000
_MAX_SESSIONS = 50
_MAX_TURNS = 200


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


def _context(row: AIAnalysis, user: UserContext) -> tuple[str, str, dict[str, Any]] | None:
    payload = _payload(row)
    if payload is None:
        return None
    role = payload.get(_ROLE_KEY)
    # Legacy rows did not store a role. They remain visible only to the same
    # demo user; all new rows are strictly separated by the stored role.
    if role is not None and role != user.role:
        return None
    session_id = clean_session_id(payload.get("session_id"))
    if not session_id:
        return None
    question = str(payload.get("question") or "").strip()
    return session_id, question, payload


def _rows(db: Session, user: UserContext) -> list[AIAnalysis]:
    stmt = (
        select(AIAnalysis)
        .where(AIAnalysis.user_id == user.user_id, AIAnalysis.scenario == CHAT_SCENARIO)
        .order_by(desc(AIAnalysis.created_at), desc(AIAnalysis.id))
        .limit(_SCAN_LIMIT)
    )
    return list(db.scalars(stmt).all())


def list_sessions(db: Session, user: UserContext, limit: int = 30) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), _MAX_SESSIONS))
    sessions: dict[str, dict[str, Any]] = {}
    for row in _rows(db, user):
        context = _context(row, user)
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
    for row in _rows(db, user):
        context = _context(row, user)
        if context is None or context[0] != session_id:
            continue
        try:
            result = json.loads(row.response_json or "")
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
