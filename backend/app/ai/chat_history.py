"""Persistent Copilot conversation history built from the AI trace table.

A conversation turn is already stored as an AIAnalysis row by the AI Gateway.
History reads those rows without duplicating user content in a new table, while
preserving the existing managed-document redaction and per-user isolation.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import BigInteger, case, desc, func, select
from sqlalchemy.orm import Session, defer

from app.core.security import UserContext
from app.models.entities import AIAnalysis
from app.ai.schemas import AIScenarioResponse

CHAT_SCENARIO = "global_copilot"
NAME_UPDATE = "local-name-update"
NAME_RECALL = "local-name-recall"
MEMORY_NOTE = "local-memory-note"
MEMORY_RECALL = "local-memory-recall"
MEMORY_FORGET = "local-memory-forget"
MEMORY_RESET = "local-memory-reset"
MEMORY_CONTROLS = {NAME_UPDATE, NAME_RECALL, MEMORY_RECALL, MEMORY_FORGET, MEMORY_RESET}
_ROLE_KEY = "_role"
_SCAN_LIMIT = 2000
_MAX_SESSIONS = 50
_MAX_TURNS = 200
HIDDEN = "授权范围已变化或无法核实，请按当前权限重新查询"


def plain_reply(text: str) -> str:
    """Remove presentation markers only at the start of a chat message."""
    return re.sub(r"^\s*(?:【演示数据】\s*)+", "", text)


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


def _input_field(db: Session, field: str):
    return _json_field(db, AIAnalysis.input_json, field)


def _json_field(db, column, field):
    valid = case((func.json_valid(column), column), else_='{}')
    extract = func.json_extract(valid, '$.' + field)
    if db.get_bind().dialect.name == 'mysql':
        extract = func.json_unquote(extract)
    return extract


def _stamp(data):
    value = str(data.get('_memory_at') or '')
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 19 else 0


def _memory_filters(db: Session, user: UserContext):
    return (
        AIAnalysis.user_id == user.user_id, AIAnalysis.scenario == CHAT_SCENARIO,
        AIAnalysis.status == 'success', _input_field(db, '_scope') == scope_key(user),
        _input_field(db, '_role') == user.role,
    )


def memory_entries(db: Session, user: UserContext, *, topics=False):
    """Newest first. Do not load reports, tool outputs or evidence into conversational memory."""
    from app.core.config import settings
    if not settings.local_demo or not user.explicit_identity:
        return
    scope = scope_key(user)
    kinds = ['chat', 'forget', 'reset', 'note']
    if topics:
        kinds.append('topic')
    stamp = _input_field(db, '_memory_at').cast(BigInteger)
    kind = _input_field(db, '_memory_kind')
    filters = _memory_filters(db, user)
    # Read only IDs in the sort, then fetch lightweight fields. Keep old chat
    # turns eligible on upgrade without trusting a legacy summary as a user fact.
    ids = db.scalars(select(AIAnalysis.id).where(*filters, kind.in_(kinds) | kind.is_(None))
                     .order_by(stamp.desc(), AIAnalysis.created_at.desc(), AIAnalysis.id.desc())
                     .limit(500)).all()
    if not ids:
        return
    rows = db.scalars(select(AIAnalysis).where(AIAnalysis.id.in_(ids), *filters)
                      .options(defer(AIAnalysis.response_json)))
    by_id = {r.id: r for r in rows}
    legacy = [r.id for r in by_id.values() if '_memory_kind' not in (_payload(r) or {})]
    legacy_chat = set()
    if legacy:
        legacy_chat = set(db.scalars(select(AIAnalysis.id).where(
            AIAnalysis.id.in_(legacy), *filters,
            _json_field(db, AIAnalysis.response_json, 'route') == 'conversation',
            _json_field(db, AIAnalysis.response_json, 'answer_status') == 'answered',
            _json_field(db, AIAnalysis.response_json, 'model_used') != 'history-redacted',
        )))
    for key in ids:
        row = by_id.get(key)
        if not row or row.user_id != user.user_id:
            continue
        data = _payload(row) or {}
        if data.get('_scope') != scope or data.get('_role') != user.role:
            continue
        category = data.get('_memory_kind')
        if not category:
            if key not in legacy_chat or row.model_name in MEMORY_CONTROLS:
                continue
            category = 'chat'
        local_date = datetime.fromisoformat(_iso(row.created_at)).astimezone(timezone(timedelta(hours=8))).date()
        yield dict(kind=category, question=str(data.get('question') or '').strip(),
                   session=clean_session_id(data.get('session_id')), stamp=_stamp(data),
                   date=local_date.isoformat(), trace=row.trace_id,
                   reply=plain_reply(row.summary) if category == 'chat' and not data.get('_recalled') else '')
        if category == 'reset':
            return


def name_sources(db: Session, user: UserContext):
    """Yield only the last accepted change, including a reset, or pre-upgrade introductions."""
    from app.core.config import settings
    if not settings.local_demo or not user.explicit_identity:
        return
    scope = scope_key(user)
    filters = _memory_filters(db, user)
    # Only the gateway can stamp these events. A cleared name is a terminal
    # event, even when the user later opens a session containing an old name.
    stamp = _input_field(db, '_memory_at').cast(BigInteger)
    latest = db.scalar(select(AIAnalysis.id).where(AIAnalysis.model_name.in_([NAME_UPDATE, MEMORY_RESET]), *filters)
                       .order_by(stamp.desc(), AIAnalysis.id.desc()).limit(1))
    if latest:
        row = db.get(AIAnalysis, latest)
        payload = _payload(row) if row else None
        if (payload and row.model_name == NAME_UPDATE and row.user_id == user.user_id and payload.get('_role') == user.role
                and payload.get('_scope') == scope and payload.get('_memory_at')):
            yield str(payload.get('question') or '')
        return

    # Compatibility for introductions made before local name handling existed.
    question = _input_field(db, 'question')
    rows = recent_rows(db, 24, *filters, AIAnalysis.model_name.not_in(['history-redacted', NAME_RECALL]),
                       question.regexp_match('^(我是|我叫|我的名字是|我的昵称是|以后叫我|叫我|忘记|忘掉|清空记忆)'),
                       with_response=True)
    for row in rows:
        context = _context(row, user, scope)
        if not context or not context[2]:
            continue
        try:
            result = AIScenarioResponse.model_validate_json(row.response_json)
        except (TypeError, ValueError):
            continue
        if (result.route == 'conversation' and result.answer_status == 'answered'
                and result.model_used != 'history-redacted'):
            yield context[1]


def recent_context(db: Session, user: UserContext, session_id: str | None) -> list[dict]:
    """Newest first. Stop at permission changes, redactions and malformed rows."""
    sid = clean_session_id(session_id)
    if not sid:
        return []
    scope = scope_key(user)
    extract = _input_field(db, 'session_id')
    rows = recent_rows(db, 6, AIAnalysis.user_id == user.user_id,
                       AIAnalysis.scenario == CHAT_SCENARIO, extract == sid, with_response=True)
    turns = []
    for row in rows:
        context = _context(row, user, scope)
        if not context or context[0] != sid or not context[2]:
            break
        try:
            result = AIScenarioResponse.model_validate_json(row.response_json)
        except (TypeError, ValueError):
            break
        if result.model_used == 'history-redacted':
            if result.model_audit:
                turns.append(dict(question='', result=result, ms=row.latency_ms))
            break
        payload = _payload(row) or {}
        turns.append(dict(question=context[1], result=result, ms=row.latency_ms,
                          stamp=_stamp(payload),
                          store_id=payload.get("store_id"), warehouse_id=payload.get("warehouse_id")))
    return turns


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
        if result.get("route") == "conversation" and result["summary"].startswith("【演示数据】"):
            result["summary"] = "【演示数据】" + plain_reply(result["summary"])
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
