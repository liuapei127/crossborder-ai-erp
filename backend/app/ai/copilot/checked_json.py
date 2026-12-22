"""Bounded, audited JSON generation for Agent 10. Never persist rejected content."""
from __future__ import annotations

import json
from dataclasses import replace

from pydantic import ValidationError

from app.ai import chat_history, meter
from app.ai.runtime.budget import get_active_budget
from app.core.security import scheduled_user


class Rejected(ValueError):
    def __init__(self, code, hint):
        super().__init__(hint)
        self.code = code


def _feedback(exc):
    if isinstance(exc, Rejected):
        return exc.code, str(exc)
    if isinstance(exc, json.JSONDecodeError):
        return "invalid_json", "返回合法 JSON，正文内只用中文引号，禁止未转义的英文双引号和换行。"
    if isinstance(exc, ValidationError):
        problems = []
        for error in exc.errors(include_url=False)[:4]:
            if error["type"] == "json_invalid":
                return "invalid_json", "仅返回合法 JSON，正文用中文引号，正确转义特殊字符。"
            if not error["loc"]:
                return "invalid_object", "不能只返回序号或数组，必须输出同时含 refs、reason、next_step 的完整 JSON 对象。"
            field = next(iter(error["loc"]), None)
            key = field if field in ("reason", "next_step", "refs") else "字段"
            limit = error.get("ctx", {}).get("max_length")
            if limit and error["type"] == "string_too_long":
                problems.append(f"{key} 长度 {len(error['input'])}，最多 {limit} 个字符")
            else:
                problems.append(f"{key} 格式不符")
        return "invalid_fields", "，".join(problems) + "。按要求重新生成完整对象。"
    if isinstance(exc, (ArithmeticError, SyntaxError)):
        return "invalid_math", "仅用允许的算式和已定义变量，核对分母与单位。"
    return "invalid_case", "根节点必须是 JSON 对象，步骤说明全写进 answer 字符串，不要输出步骤对象列表。纯方法题 steps 为空数组。"


def _record(request, previous, code, hint):
    if request is None:
        return
    with request.lock:
        for step in reversed(request.steps):
            if step["step"] > previous and step["stage"] == meter.phase.get():
                step["validation"] = {"code": code, "message": hint}
                break


def generate(db, user, *, invoke, system, payload, stage, parse, timeouts, fast_retry=False):
    """Revalidate grants before reusing evidence and before returning either attempt."""
    question = json.dumps(payload, ensure_ascii=False)
    hint = ""
    for attempt, timeout in enumerate(timeouts):
        budget = get_active_budget()
        if budget is not None:
            can_ask, _, _ = budget.can_ask(mark_blocked=True)
            if not can_ask:
                return None, None, "budget_exhausted"
            timeout = budget.call_timeout(cap=timeout)
        correction = ""
        if attempt and hint:
            correction = "\n上次输出未通过校验。" + hint + "请基于原始输入重答，不要解释修正过程。"
        request = meter.active.get()
        previous = request.calls if request else 0
        db.rollback()
        token = meter.phase.set(stage + ("（纠正重试）" if correction else "（重试）" if attempt else ""))
        try:
            raw, model = invoke(system + correction, question, fast=bool(attempt and fast_retry),
                                timeout=timeout, json_object=True, fallback_text="")
            current = replace(scheduled_user(user.user_id, db), explicit_identity=user.explicit_identity)
            if chat_history.scope_key(current) != chat_history.scope_key(user):
                raise PermissionError("授权已变化，请刷新后重新提问。")
            if not model.startswith(("qwen:", "mock:")) or not isinstance(raw, str) or not raw.strip():
                if request and any(s["step"] > previous and s["state"] == "account_overdue"
                                   for s in request.steps):
                    return None, None, "account_overdue"
                if not fast_retry:
                    break
                continue
            try:
                value = parse(raw)
            except (ValueError, ArithmeticError, SyntaxError, TypeError) as exc:
                code, hint = _feedback(exc)
                _record(request, previous, code, hint)
                continue
            _record(request, previous, "ok", "已通过校验")
            return value, model, ""
        finally:
            meter.phase.reset(token)
    return None, None, hint
