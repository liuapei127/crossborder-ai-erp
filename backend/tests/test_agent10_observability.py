"""Stage 3 deterministic tests for sanitized Langfuse observability.

Zero network calls, zero model calls, zero database connections.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace

from app.ai.runtime import (
    append_local_trace,
    build_trace_payload,
    emit_trace,
    sanitize_text,
)
from app.core.config import settings


def _sample_response() -> SimpleNamespace:
    return SimpleNamespace(
        route="diagnostic",
        answer_status="answered",
        answer_mode="decision",
        model_used="qwen:qwen4-max",
        summary="原始敏感总结 13800138000 ops@example.com",
        evidence=[{"metric": "SKU-A100@FBA-US-ONT8 可用库存", "value": 12}],
        missing_items=["广告数据"],
        decision={"draft_id": "dr-123"},
        sql_result={"rows": [["SECRET_ROW", "999999.00"]]},
        graph_trace=[
            SimpleNamespace(
                node="v4_intent_ir",
                status="ok",
                summary="核验 SKU-A100@FBA-US-ONT8 覆盖 5.285714285714286 天，联系 ops@example.com",
            ),
        ],
        model_audit={
            "steps": [
                {
                    "stage": "结构化意图解析",
                    "model": "qwen3.8-flash",
                    "input_tokens": 120,
                    "output_tokens": 45,
                    "ms": 380,
                    "state": "ok",
                    "prompt": "TOP_SECRET_PROMPT",
                }
            ]
        },
    )


def test_langfuse_defaults_and_secret_repr_hidden(monkeypatch) -> None:
    assert settings.langfuse_enabled is False
    monkeypatch.setattr(settings, "langfuse_secret_key", "sk-lf-very-secret-token-123456")
    assert "sk-lf-very-secret-token-123456" not in repr(settings)


def test_sanitize_text_redacts_secrets_and_preserves_internal_refs_and_decimals() -> None:
    raw = (
        "SKU-A100@FBA-US-ONT8 覆盖 5.285714285714286 天；\n"
        "key=sk-1234567890abcdef pk-1234567890abcdef lf-1234567890abcdef；"
        "Bearer abcdef12345678；"
        "邮箱 ops@example.com 与 SKU-A100@evil.com；"
        "手机 13800138000；"
        "链接 https://evil.test/steal?x=1"
    )
    cleaned = sanitize_text(raw, max_len=300)
    assert "SKU-A100@FBA-US-ONT8" in cleaned
    assert "5.285714285714286" in cleaned
    assert "\n" not in cleaned
    for forbidden in (
        "sk-1234567890abcdef",
        "pk-1234567890abcdef",
        "lf-1234567890abcdef",
        "abcdef12345678",
        "ops@example.com",
        "SKU-A100@evil.com",
        "13800138000",
        "https://evil.test/steal?x=1",
    ):
        assert forbidden not in cleaned
    assert "[redacted]" in cleaned

    assert len(sanitize_text("a" * 300, max_len=50)) == 50


def test_build_trace_payload_contains_redacted_metadata_only() -> None:
    resp = _sample_response()
    payload = build_trace_payload(
        "tr-abc123",
        scenario="global_copilot",
        user_role="admin",
        response=resp,
        latency_ms=420,
        app_env="demo",
    )
    batch = payload["batch"]
    assert [ev["type"] for ev in batch] == ["trace-create", "span-create", "generation-create"]

    trace_ev, span_ev, gen_ev = batch
    assert trace_ev["body"]["id"] == "tr-abc123"
    assert trace_ev["body"]["name"] == "erp:global_copilot"
    assert trace_ev["body"]["tags"] == ["demo", "global_copilot", "diagnostic", "answered", "decision"]
    meta = trace_ev["body"]["metadata"]
    assert meta["user_role"] == "admin"
    assert meta["latency_ms"] == 420
    assert meta["evidence_count"] == 1
    assert meta["missing_count"] == 1
    assert meta["has_draft"] is True

    assert "SKU-A100@FBA-US-ONT8" in span_ev["body"]["metadata"]["summary"]
    assert "5.285714285714286" in span_ev["body"]["metadata"]["summary"]
    assert "ops@example.com" not in span_ev["body"]["metadata"]["summary"]

    assert gen_ev["body"]["model"] == "qwen3.8-flash"
    assert gen_ev["body"]["usage"] == {"input": 120, "output": 45}
    assert gen_ev["body"]["metadata"] == {"ms": 380, "state": "ok"}

    serialized = json.dumps(payload, ensure_ascii=False)
    for forbidden in ("13800138000", "ops@example.com", "SECRET_ROW", "TOP_SECRET_PROMPT", "input_text", "allowed_modules"):
        assert forbidden not in serialized


def test_emit_trace_respects_flag_sends_basic_auth_and_swallows_errors(monkeypatch) -> None:
    calls: list[tuple[str, dict, dict]] = []

    def ok_transport(url: str, payload: dict, headers: dict) -> None:
        calls.append((url, payload, headers))

    monkeypatch.setattr(settings, "langfuse_enabled", False)
    assert (
        emit_trace(
            "tr-off",
            scenario="global_copilot",
            user_role="admin",
            response=_sample_response(),
            latency_ms=10,
            transport=ok_transport,
        )
        is False
    )
    assert calls == []

    monkeypatch.setattr(settings, "langfuse_enabled", True)
    monkeypatch.setattr(settings, "langfuse_public_key", "pk-lf-test-pub")
    monkeypatch.setattr(settings, "langfuse_secret_key", "sk-lf-test-sec")
    monkeypatch.setattr(settings, "langfuse_host", "https://langfuse.internal/")

    assert (
        emit_trace(
            "tr-on",
            scenario="global_copilot",
            user_role="admin",
            response=_sample_response(),
            latency_ms=55,
            transport=ok_transport,
        )
        is True
    )
    assert len(calls) == 1
    url, payload, headers = calls[0]
    assert url == "https://langfuse.internal/api/public/ingestion"
    expected_auth = base64.b64encode(b"pk-lf-test-pub:sk-lf-test-sec").decode("ascii")
    assert headers["Authorization"] == f"Basic {expected_auth}"
    assert payload["batch"][0]["type"] == "trace-create"

    # Transport errors must never propagate to the caller.
    for exc in (TimeoutError("network timeout"), RuntimeError("boom")):
        def bad_transport(_url: str, _payload: dict, _headers: dict, _exc=exc) -> None:
            raise _exc

        assert (
            emit_trace(
                "tr-err",
                scenario="global_copilot",
                user_role="admin",
                response=_sample_response(),
                latency_ms=20,
                transport=bad_transport,
            )
            is False
        )


def test_append_local_trace_writes_valid_jsonl(tmp_path: Path) -> None:
    out_file = tmp_path / "nested" / "traces.jsonl"
    payload = build_trace_payload(
        "tr-jsonl",
        scenario="global_copilot",
        user_role="ops",
        response=_sample_response(),
        latency_ms=12,
        app_env="test",
    )
    append_local_trace(out_file, payload)
    append_local_trace(out_file, payload)
    lines = out_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["batch"][0]["body"]["id"] == "tr-jsonl"
