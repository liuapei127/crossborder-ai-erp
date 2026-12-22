"""Best-effort local observation only. No routing, authorization or execution."""
from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Sequence
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any

from app.core.config import settings

_LOG = "shadow_observations.jsonl"
_LOCK = Lock()
_SENSITIVE = re.compile(
    r"权限|角色|用户|客户|顾客|买家|收件|收货人|姓名|地址|电话|手机|邮箱|身份证|账号|密码|口令|"
    r"密钥|秘钥|令牌|验证码|订单号|单号|allowed[_-]|permission|rbac|role|customer|buyer|address|"
    r"recipient|phone|e-?mail|password|secret|token|authorization|bearer|api[_ -]?key|(?:sk|pk|lf)-|"
    r"\d{3}[- ]\d{3,}[- ]\d{3,}|@",
    re.I,
)
_IDENTIFIER = re.compile(r"^[a-zA-Z0-9_.:/+-]{1,128}$")


def _safe(value: str, max_len: int, *, identifier: bool = False) -> str:
    from app.ai.runtime.observability import sanitize_text

    clean = sanitize_text(value, max_len=max_len)
    if _SENSITIVE.search(value) or (identifier and clean and not _IDENTIFIER.fullmatch(clean)):
        return "[redacted]"
    return clean


@lru_cache(maxsize=2)
def _cached_model(path: Path, mtime_ns: int, ctime_ns: int, size: int, inode: int):
    from .classifier import LocalIntentClassifier

    return LocalIntentClassifier.load_json(path)


def _model(mode: str, model_path: str | None):
    if mode not in ("shadow", "canary"):
        return None
    value = settings.copilot_local_classifier_path if model_path is None else model_path
    if not value or not str(value).strip():
        return None
    path = Path(value).resolve()
    stat = path.stat()
    return _cached_model(path, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)


def observe_shadow(
    *, question: str, actual_task_kind: str, actual_domains: Sequence[str] = (), trace_id: str = "",
    model_used: str = "", mode: str | None = None, model_path: str | None = None, log_dir: Path | None = None,
) -> dict[str, Any] | None:
    try:
        mode = settings.copilot_local_classifier_mode if mode is None else mode
        if mode == "off":
            return None
        model = _model(mode, model_path)
        if model is None:
            return None
        from .dataset import DOMAINS, TASK_KINDS

        if actual_task_kind not in TASK_KINDS:
            return None
        pred = model.predict_one(question)
        record = {
            "created_at": datetime.now(timezone.utc).isoformat(), "mode": mode,
            "trace_id": _safe(trace_id, 64, identifier=True),
            "model_used": _safe(model_used, 80, identifier=True),
            "model_version": _safe(pred.model_version, 128, identifier=True), "encoder": pred.encoder,
            "question": _safe(question, 160), "actual_task_kind": actual_task_kind,
            "actual_domains": [d for d in actual_domains if d in DOMAINS][:5],
            "predicted_task_kind": pred.task_kind, "confidence": pred.confidence,
            "confidence_threshold": model.confidence_threshold,
            "agreed": pred.task_kind == actual_task_kind,
            "high_confidence": pred.confidence >= model.confidence_threshold,
        }
        directory = log_dir or settings.copilot_learning_dir
        line = json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n"
        with _LOCK:
            directory.mkdir(parents=True, exist_ok=True)
            with (directory / _LOG).open("a", encoding="utf-8") as stream:
                stream.write(line)
        return record
    except Exception:
        # Shadow failures (including storage/encoder failures) must not affect the primary response.
        return None


def _log_stats(path: Path) -> dict[str, Any]:
    from .dataset import TASK_KINDS

    total = agreed = high = high_agreed = 0
    recent: deque[dict] = deque(maxlen=10)
    with path.open("rb") as stream:
        for line in stream:
            try:
                row = json.loads(line)
                actual, predicted = row["actual_task_kind"], row["predicted_task_kind"]
                confidence = row["confidence"]
                if (actual not in TASK_KINDS or predicted not in TASK_KINDS
                        or type(row["agreed"]) is not bool or type(row["high_confidence"]) is not bool
                        or row["agreed"] != (predicted == actual) or not 0 <= confidence <= 1):
                    continue
                if not row["agreed"]:
                    # Project a strict subset even for old or manually edited JSONL.
                    recent.append({
                        "question": _safe(row["question"], 160), "actual_task_kind": actual,
                        "predicted_task_kind": predicted, "confidence": confidence,
                        "high_confidence": row["high_confidence"],
                        "model_version": _safe(row.get("model_version", ""), 128, identifier=True),
                        "created_at": _safe(row.get("created_at", ""), 40, identifier=True),
                    })
                total += 1
                agreed += row["agreed"]
                high += row["high_confidence"]
                high_agreed += row["agreed"] and row["high_confidence"]
            except (KeyError, ValueError, TypeError, RecursionError):
                continue
    return {
        "shadow_total": total, "shadow_agreed": agreed, "shadow_agreement_rate": agreed / total if total else None,
        "high_conf_total": high, "high_conf_agreed": high_agreed, "recent_mismatches": list(reversed(recent)),
    }


def summarize_shadow_status(
    *, mode: str | None = None, model_path: str | None = None, log_dir: Path | None = None,
) -> dict[str, Any]:
    mode = settings.copilot_local_classifier_mode if mode is None else mode
    result: dict[str, Any] = {
        "mode": mode, "model_loaded": False, "model_version": None, "encoder": None,
        "gate_passed": False, "promotion_decision": None, "confidence_threshold": None,
        "dataset_sha256": None, "shadow_total": 0, "shadow_agreed": 0, "shadow_agreement_rate": None,
        "high_conf_total": 0, "high_conf_agreed": 0, "recent_mismatches": [],
    }
    try:
        model = _model(mode, model_path)
        if model is not None:
            result.update(
                model_loaded=True, model_version=_safe(model.model_version, 128, identifier=True),
                encoder=model.encoder, gate_passed=model.gate_passed, promotion_decision=model.promotion_decision,
                confidence_threshold=model.confidence_threshold, dataset_sha256=model.dataset_sha256,
            )
    except Exception:
        pass  # Historical observations remain available after a bad model rollout.
    try:
        path = (log_dir or settings.copilot_learning_dir) / _LOG
        if path.is_file():
            result.update(_log_stats(path))
    except OSError:
        pass
    return result
