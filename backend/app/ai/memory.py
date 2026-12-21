"""Short-term Copilot session memory and AI rate limiting backed by Redis (with in-memory fallback)."""
from __future__ import annotations

from collections import defaultdict
import json
import threading
import time
from typing import Any

import redis

from app.core.config import settings

_lock = threading.Lock()
_memory_sessions: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_offers: dict[str, tuple[float, str]] = {}
_memory_rate_windows: dict[str, tuple[float, int]] = defaultdict(lambda: (0.0, 0))
_redis_client: redis.Redis | None = None
_redis_url_cached: str = ""


def _get_redis() -> redis.Redis | None:
    global _redis_client, _redis_url_cached
    url = (settings.redis_url or "").strip()
    if not url:
        return None
    if _redis_client is not None and _redis_url_cached == url:
        return _redis_client
    with _lock:
        if _redis_client is None or _redis_url_cached != url:
            _redis_client = redis.Redis.from_url(
                url,
                decode_responses=True,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
            )
            _redis_url_cached = url
        return _redis_client


def reset_memory_cache() -> None:
    """Clear in-memory fallback state and cached Redis client (used in tests)."""
    global _redis_client, _redis_url_cached
    with _lock:
        _memory_sessions.clear()
        _offers.clear()
        _memory_rate_windows.clear()
        _redis_client = None
        _redis_url_cached = ""


def redis_status() -> str:
    """Return active short-term memory backend: 'redis', 'memory', or 'memory-fallback'."""
    if not (settings.redis_url or "").strip():
        return "memory"
    client = _get_redis()
    if client is None:
        return "memory-fallback"
    try:
        if client.ping():
            return "redis"
    except Exception:
        pass
    return "memory-fallback"


def _session_key(user_id: str, role: str, session_id: str, *, kind: str = "mem") -> str:
    clean_session = session_id.strip()[:64] or "default"
    return f"erp:{settings.app_env}:copilot:{kind}:{user_id}:{role}:{clean_session}"


def get_session_history(user_id: str, role: str, session_id: str) -> list[dict[str, Any]]:
    """Fetch short-term conversation turns for the given user, role, and session."""
    if not session_id or not session_id.strip():
        return []
    key = _session_key(user_id, role, session_id)
    client = _get_redis()
    if client is not None:
        try:
            raw = client.get(key)
            return json.loads(raw) if raw else []
        except Exception:
            pass
    with _lock:
        entry = _memory_sessions.get(key)
        if not entry:
            return []
        expires_at, history = entry
        if time.time() > expires_at:
            _memory_sessions.pop(key, None)
            return []
        return list(history)


def append_session_turn(
    user_id: str,
    role: str,
    session_id: str,
    *,
    question: str,
    answer: str,
    sku_code: str | None = None,
    max_turns: int = 6,
    topic: str = '',
    document_versions: tuple[str, ...] = (),
    scope: str = "",
    warehouse_id: str | None = None,
    fba_only: bool = False,
    profit_scope: dict | None = None,
    metric_scope: dict | None = None,
    demo_scope: dict | None = None,
) -> list[dict[str, Any]]:
    """Append a user+assistant turn pair and keep the most recent max_turns pairs."""
    if not session_id or not session_id.strip():
        return []
    key = _session_key(user_id, role, session_id)
    ttl = max(60, settings.redis_memory_ttl_seconds)
    history = get_session_history(user_id, role, session_id)
    context = {"sku_code": sku_code}
    if scope:
        if any(item.get("scope") != scope for item in history):
            history = []
        context["scope"] = scope
    if warehouse_id:
        context["warehouse_id"] = warehouse_id
    if profit_scope:
        context["profit_scope"] = profit_scope
    if metric_scope:
        context["metric_scope"] = metric_scope
    if demo_scope:
        context["demo_scope"] = demo_scope
    if fba_only:
        context["fba_only"] = True
    if topic:
        context.update(topic=topic[:300], document_versions=list(document_versions))
    history.append({"role": "user", "content": question[:500], **context})
    # Never reuse generated answers as facts or retain knowledge excerpts.
    history.append({"role": "assistant", "content": '' if topic else answer[:800], **context})
    history = history[-(max_turns * 2):]

    client = _get_redis()
    if client is not None:
        try:
            client.setex(key, ttl, json.dumps(history, ensure_ascii=False))
            return history
        except Exception:
            pass
    with _lock:
        _memory_sessions[key] = (time.time() + ttl, list(history))
    return history


def save_offer(user_id: str, role: str, session_id: str, trace: str) -> None:
    """Only a short-lived reference. The authorized audit row owns the choices."""
    key = _session_key(user_id, role, session_id, kind="offer")
    ttl = min(300, max(1, settings.redis_memory_ttl_seconds))
    client = _get_redis()
    if client is not None:
        try:
            client.ping()
        except redis.RedisError:
            # No write attempted, so exactly one worker-local copy is safe.
            pass
        else:
            try:
                client.setex(key, ttl, trace)
            except redis.RedisError:
                # An ambiguous write must never create a second consumable copy.
                return
            with _lock:
                _offers.pop(key, None)
            return
    with _lock:
        now = time.monotonic()
        for expired in [k for k, (until, _) in _offers.items() if until <= now]:
            del _offers[expired]
        _offers[key] = (now + ttl, trace)


def take_offer(user_id: str, role: str, session_id: str) -> str | None:
    """Any next turn consumes the reference, including topic switches and cancellations."""
    key = _session_key(user_id, role, session_id, kind="offer")
    with _lock:
        expiry, trace = _offers.pop(key, (0, None))
        if expiry > time.monotonic():
            return trace
    client = _get_redis()
    if client is not None:
        try:
            # MULTI/EXEC also works with Redis versions predating GETDEL.
            with client.pipeline(transaction=True) as pipe:
                trace, _ = pipe.get(key).delete(key).execute()
                return trace
        except redis.RedisError:
            return None
    return None


def clear_session_history(user_id: str, role: str, session_id: str) -> None:
    """Delete short-term conversation history for a session."""
    if not session_id or not session_id.strip():
        return
    key = _session_key(user_id, role, session_id)
    offer_key = _session_key(user_id, role, session_id, kind="offer")
    client = _get_redis()
    if client is not None:
        try:
            client.delete(key, offer_key)
        except Exception:
            pass
    with _lock:
        _memory_sessions.pop(key, None)
        _offers.pop(offer_key, None)


def extract_recent_sku(history: list[dict[str, Any]]) -> str | None:
    """A global query or topic switch ends the preceding SKU context."""
    sku = history[-1].get('sku_code') if history else None
    return str(sku).upper() if sku else None


def format_history_for_prompt(history: list[dict[str, Any]], max_items: int = 6) -> str:
    """Format recent turns into a compact context block for LLM synthesis."""
    if not history:
        return ""
    lines = []
    for item in history[-max_items:]:
        speaker = "用户" if item.get("role") == "user" else "Copilot"
        lines.append(f"{speaker}: {item.get('content', '')}")
    return "\n".join(lines)


def check_rate_limit(
    user_id: str,
    *,
    limit: int | None = None,
    window_seconds: int = 60,
) -> tuple[bool, int]:
    """Fixed-window per-user AI rate limiter; returns (allowed, remaining)."""
    max_requests = settings.ai_rate_limit_per_minute if limit is None else limit
    if max_requests <= 0:
        return True, 0
    key = f"erp:{settings.app_env}:ai:ratelimit:{user_id}"
    client = _get_redis()
    if client is not None:
        try:
            pipe = client.pipeline()
            pipe.incr(key)
            pipe.ttl(key)
            count, ttl = pipe.execute()
            if ttl is None or ttl < 0:
                client.expire(key, window_seconds)
            remaining = max(0, max_requests - int(count))
            return int(count) <= max_requests, remaining
        except Exception:
            pass
    now = time.time()
    with _lock:
        window_end, count = _memory_rate_windows[key]
        if now >= window_end:
            window_end = now + window_seconds
            count = 0
        count += 1
        _memory_rate_windows[key] = (window_end, count)
        remaining = max(0, max_requests - count)
        return count <= max_requests, remaining
