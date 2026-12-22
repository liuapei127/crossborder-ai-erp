"""Sanitized execution audit records and request-isolated business tool invocation tracking.

Clearly separates:
- scheduled_steps: step entries recorded by the harness scheduler
- read_attempts: orchestration-level dispatches to execute_fn / direct readers
- tool_calls: real business tool invocations observed at ToolRegistry.invoke
- model_calls_observed: model calls observed on meter.Request
- deduped_reads / auto_advances / auto_finishes / failed_attempts / timeout_attempts

Never stores or emits raw user inputs, user grants, internal signatures, or credentials.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Lock
from typing import Any, Callable, Iterator, Literal, TypeVar

from app.ai.schemas import GraphStepTrace

T = TypeVar("T")

StopCode = Literal[
    "completed",
    "partial_completed",
    "time_budget",
    "model_budget",
    "read_budget",
    "tool_timeout",
    "tool_error",
    "model_unavailable",
    "invalid_action",
    "invalid_plan",
    "duplicate_read",
    "permission_changed",
    "permission_denied",
    "condition_unknown",
    "round_limit",
]

STOP_LABELS: dict[str, str] = {
    "completed": "正常完成",
    "partial_completed": "部分完成",
    "time_budget": "时间预算耗尽",
    "model_budget": "模型调用预算耗尽",
    "read_budget": "只读步骤预算耗尽",
    "tool_timeout": "工具调用超时",
    "tool_error": "工具执行失败或受阻",
    "model_unavailable": "模型不可用或输出无效",
    "invalid_action": "非法调度动作",
    "invalid_plan": "计划未通过校验",
    "duplicate_read": "重复查询已跳过",
    "permission_changed": "执行期间授权已变化",
    "permission_denied": "权限拒绝",
    "condition_unknown": "库存条件无法判定",
    "round_limit": "达到最大调度轮次",
}


@dataclass(frozen=True)
class StopRecord:
    code: StopCode
    reason: str
    step_id: int | None = None
    partial_preserved: bool = False


@dataclass(frozen=True)
class StepRecord:
    step_id: int
    tool: str
    status: str
    signature: tuple[Any, ...] | None = None
    duration_ms: int = 0
    reused: bool = False
    auto_advanced: bool = False
    note: str = ""


class ToolCallTracker:
    """Thread-safe, request-isolated counter attached to ToolRegistry.invoke.

    Records only aggregate invocation counts (never arguments, user scopes, or outputs).
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self.total_calls: int = 0
        self.succeeded_calls: int = 0
        self.failed_calls: int = 0
        self.timeout_calls: int = 0
        self.denied_calls: int = 0

    def track(self, tool_name: str, fn: Callable[[], T]) -> T:
        with self._lock:
            self.total_calls += 1
        try:
            result = fn()
        except PermissionError:
            with self._lock:
                self.denied_calls += 1
            raise
        except (TimeoutError, ConnectionError):
            with self._lock:
                self.timeout_calls += 1
            raise
        except Exception:
            with self._lock:
                self.failed_calls += 1
            raise
        with self._lock:
            self.succeeded_calls += 1
        return result

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {
                "total_calls": self.total_calls,
                "succeeded_calls": self.succeeded_calls,
                "failed_calls": self.failed_calls,
                "timeout_calls": self.timeout_calls,
                "denied_calls": self.denied_calls,
            }


active_tool_tracker: ContextVar[ToolCallTracker | None] = ContextVar("agent10_tool_tracker", default=None)


def get_active_tool_tracker() -> ToolCallTracker | None:
    """Return the request-scoped ToolCallTracker if active."""
    return active_tool_tracker.get()


@contextmanager
def tool_tracker_scope(tracker: ToolCallTracker | None = None) -> Iterator[ToolCallTracker]:
    """Bind a request-local ToolCallTracker to the current execution context."""
    active = tracker if tracker is not None else ToolCallTracker()
    token = active_tool_tracker.set(active)
    try:
        yield active
    finally:
        active_tool_tracker.reset(token)


@dataclass(frozen=True)
class HarnessAudit:
    """Sanitized execution telemetry safe for graph traces and internal audit.

    Never contains internal query signatures, raw user prompts, user grants, or
    sensitive arguments. Clearly separates scheduled steps, orchestration read
    attempts, and real registered business tool invocations.
    """

    stop_code: StopCode
    stop_reason: str
    scheduled_steps: int
    read_attempts: int
    tool_calls: int
    deduped_reads: int
    auto_advances: int
    auto_finishes: int
    model_calls_observed: int
    failed_attempts: int
    timeout_attempts: int
    elapsed_ms: int
    partial_preserved: bool

    @property
    def executed_steps(self) -> int:
        return self.scheduled_steps

    def as_dict(self) -> dict[str, Any]:
        return {
            "stop_code": self.stop_code,
            "stop_reason": self.stop_reason,
            "scheduled_steps": self.scheduled_steps,
            "executed_steps": self.scheduled_steps,
            "read_attempts": self.read_attempts,
            "tool_calls": self.tool_calls,
            "deduped_reads": self.deduped_reads,
            "auto_advances": self.auto_advances,
            "auto_finishes": self.auto_finishes,
            "model_calls_observed": self.model_calls_observed,
            "failed_attempts": self.failed_attempts,
            "timeout_attempts": self.timeout_attempts,
            "elapsed_ms": self.elapsed_ms,
            "partial_preserved": self.partial_preserved,
        }

    def to_trace(self, *, answer_status: str | None = None) -> GraphStepTrace:
        if self.stop_code in {"permission_denied", "permission_changed"}:
            status = "denied"
        elif self.stop_code == "completed" and answer_status == "answered":
            status = "ok"
        elif answer_status == "partial" or self.partial_preserved:
            status = "partial"
        else:
            status = "fallback"
        label = STOP_LABELS.get(self.stop_code, self.stop_code)
        bypass_parts = []
        if self.auto_advances:
            bypass_parts.append(f"自动推进 {self.auto_advances} 次")
        if self.auto_finishes:
            bypass_parts.append(f"确定性收尾 {self.auto_finishes} 次")
        bypass_text = "、".join(bypass_parts) if bypass_parts else "未触发自动跳过"
        summary = (
            f"停止原因={self.stop_code}（{label}）；"
            f"调度步骤 {self.scheduled_steps} 项，读取尝试 {self.read_attempts} 次，"
            f"实际业务工具调用 {self.tool_calls} 次，模型调用 {self.model_calls_observed} 次，"
            f"去重跳过 {self.deduped_reads} 次，失败/超时 {self.failed_attempts}/{self.timeout_attempts} 次，"
            f"{bypass_text}，本框架耗时 {self.elapsed_ms} ms"
        )
        return GraphStepTrace(node="harness_summary", status=status, summary=summary)
