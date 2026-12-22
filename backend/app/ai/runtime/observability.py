"""Sanitized, non-blocking Langfuse observability (disabled by default).

Emits strictly redacted metadata only (trace_id, route, status, node summaries,
model name, token usage, latency). Never transmits raw user prompts/questions,
account IDs, permissions, SQL result rows, business amounts, or secrets.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
from typing import Any, Callable
import urllib.request

from app.core.config import settings

_INTERNAL_REF_RE = re.compile(
    r"\bSKU-[A-Z0-9]+(?:-[A-Z0-9]+)*@[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*(?![\w.-])"
)
_URL_RE = re.compile(r"https?://\S+", re.I)
_API_KEY_RE = re.compile(r"(?i)(?:sk|pk|lf)-[a-z0-9_-]{12,}")
_BEARER_RE = re.compile(r"(?i)bearer\s+[a-z0-9._-]{8,}")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_LONG_DIGITS_RE = re.compile(r"(?<!\.)(?<!\d)\d{11,}")
_WHITESPACE_RE = re.compile(r"\s+")


def sanitize_text(text: str | None, *, max_len: int = 240) -> str:
    """Redact secrets, emails, URLs, and 11+ digit numbers while keeping SKU@WH refs and long decimals."""
    if text is None:
        return ""
    raw = str(text)
    if not raw:
        return ""

    placeholders: dict[str, str] = {}

    def _protect(match: re.Match[str]) -> str:
        key = f"\x00REF{len(placeholders)}\x00"
        placeholders[key] = match.group(0)
        return key

    cleaned = _INTERNAL_REF_RE.sub(_protect, raw)
    cleaned = _URL_RE.sub("[redacted]", cleaned)
    cleaned = _API_KEY_RE.sub("[redacted]", cleaned)
    cleaned = _BEARER_RE.sub("[redacted]", cleaned)
    cleaned = _EMAIL_RE.sub("[redacted]", cleaned)
    cleaned = _LONG_DIGITS_RE.sub("[redacted]", cleaned)
    for key, original in placeholders.items():
        cleaned = cleaned.replace(key, original)

    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if max_len > 0 and len(cleaned) > max_len:
        return cleaned[:max_len]
    return cleaned


def _has_draft(response: Any) -> bool:
    if getattr(response, "draft_ref", None) is not None:
        return True
    decision = getattr(response, "decision", None)
    if isinstance(decision, dict) and decision.get("draft_id"):
        return True
    return False


def build_trace_payload(
    trace_id: str,
    *,
    scenario: str,
    user_role: str,
    response: Any,
    latency_ms: int,
    app_env: str | None = None,
) -> dict[str, Any]:
    """Build a Langfuse Ingestion API batch containing strictly redacted metadata."""
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    env = app_env if app_env is not None else settings.app_env
    route = getattr(response, "route", None)
    answer_status = getattr(response, "answer_status", None)
    answer_mode = getattr(response, "answer_mode", None)
    model_used = sanitize_text(getattr(response, "model_used", None), max_len=80) or None
    evidence = getattr(response, "evidence", None) or ()
    missing_items = getattr(response, "missing_items", None) or ()
    tags = [str(item) for item in (env, scenario, route, answer_status, answer_mode) if item]

    batch: list[dict[str, Any]] = [
        {
            "id": f"ev-tr-{trace_id}",
            "type": "trace-create",
            "timestamp": now_iso,
            "body": {
                "id": trace_id,
                "name": f"erp:{scenario}",
                "timestamp": now_iso,
                "tags": tags,
                "metadata": {
                    "user_role": user_role,
                    "latency_ms": latency_ms,
                    "model_used": model_used,
                    "route": route,
                    "answer_status": answer_status,
                    "answer_mode": answer_mode,
                    "evidence_count": len(evidence),
                    "missing_count": len(missing_items),
                    "has_draft": _has_draft(response),
                    "v4_ir_enabled": bool(settings.copilot_v4_ir_enabled),
                },
            },
        }
    ]

    for idx, step in enumerate(getattr(response, "graph_trace", None) or (), 1):
        if isinstance(step, dict):
            node = step.get("node")
            status = step.get("status")
            summary = step.get("summary")
        else:
            node = getattr(step, "node", None)
            status = getattr(step, "status", None)
            summary = getattr(step, "summary", None)
        batch.append(
            {
                "id": f"ev-sp-{trace_id}-{idx}",
                "type": "span-create",
                "timestamp": now_iso,
                "body": {
                    "id": f"sp-{trace_id}-{idx}",
                    "traceId": trace_id,
                    "name": sanitize_text(str(node or "step"), max_len=80),
                    "startTime": now_iso,
                    "statusMessage": sanitize_text(str(status or ""), max_len=40) or None,
                    "metadata": {
                        "summary": sanitize_text(summary, max_len=180),
                    },
                },
            }
        )

    model_audit = getattr(response, "model_audit", None) or {}
    steps = model_audit.get("steps", []) if isinstance(model_audit, dict) else []
    for idx, step in enumerate(steps or (), 1):
        if not isinstance(step, dict):
            continue
        batch.append(
            {
                "id": f"ev-gen-{trace_id}-{idx}",
                "type": "generation-create",
                "timestamp": now_iso,
                "body": {
                    "id": f"gen-{trace_id}-{idx}",
                    "traceId": trace_id,
                    "name": sanitize_text(str(step.get("stage") or "llm"), max_len=60),
                    "startTime": now_iso,
                    "model": sanitize_text(step.get("model"), max_len=80) or None,
                    "usage": {
                        "input": step.get("input_tokens"),
                        "output": step.get("output_tokens"),
                    },
                    "metadata": {
                        "ms": step.get("ms"),
                        "state": step.get("state"),
                    },
                },
            }
        )

    return {"batch": batch}


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], *, timeout: float = 2.0) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url=url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - controlled host config
        resp.read()


def emit_trace(
    trace_id: str | None,
    *,
    scenario: str,
    user_role: str,
    response: Any,
    latency_ms: int,
    transport: Callable[[str, dict[str, Any], dict[str, str]], Any] | None = None,
    sync: bool = False,
) -> bool:
    """Emit a redacted trace to Langfuse without blocking or breaking the main request."""
    if not trace_id or not settings.langfuse_enabled:
        return False

    public_key = settings.langfuse_public_key.strip()
    secret_key = settings.langfuse_secret_key.strip()
    host = settings.langfuse_host.strip()
    if transport is None and (not public_key or not secret_key or not host):
        return False

    payload = build_trace_payload(
        trace_id,
        scenario=scenario,
        user_role=user_role,
        response=response,
        latency_ms=latency_ms,
    )
    url = f"{host.rstrip('/')}/api/public/ingestion"
    token = base64.b64encode(f"{public_key}:{secret_key}".encode("utf-8")).decode("ascii")
    headers = {
        "Authorization": f"Basic {token}",
        "Content-Type": "application/json",
    }

    if transport is not None:
        try:
            transport(url, payload, headers)
            return True
        except Exception:
            return False

    if sync:
        try:
            _post_json(url, payload, headers, timeout=2.0)
            return True
        except Exception:
            return False

    def _send() -> None:
        try:
            _post_json(url, payload, headers, timeout=2.0)
        except Exception:
            pass

    threading.Thread(target=_send, name="langfuse-emit", daemon=True).start()
    return True


def append_local_trace(path: str | Path, payload: dict[str, Any]) -> None:
    """Append one redacted trace payload as a JSONL line for offline analysis."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
