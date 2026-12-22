"""Request-scoped execution budget and cooperative deadline propagation.

One trusted backend root budget per request, propagated via ContextVar so nested
execution paths (confirmations, multi-SKU comparisons, planned loops, LangGraph
execution, decision review, and fallbacks) all honor the same absolute wall-clock
deadline, read-step cap, and active meter.Request model call cap.

Note: cooperative deadline checks prevent starting new model calls, tool reads,
or retries after expiration; they do not claim to preemptively kill an already
running synchronous in-process tool call.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import time
from typing import Any, Callable, Iterator

from app.ai import meter
from app.ai.graphs.perf_runtime import TimeBudget
from app.core.config import settings

from .audit import StopCode

DEFAULT_TIME_BUDGET_SECONDS = 32.0
DEFAULT_MIN_REMAINING_SECONDS = 0.5
DEFAULT_ASK_TIMEOUT_CAP = 8.0


class ExecutionBudget:
    """Unified request budget combining perf_runtime.TimeBudget, read cap, and meter.Request."""

    def __init__(
        self,
        seconds: float = DEFAULT_TIME_BUDGET_SECONDS,
        *,
        max_reads: int = 6,
        max_rounds: int | None = None,
        min_remaining_seconds: float = DEFAULT_MIN_REMAINING_SECONDS,
        ask_timeout_cap: float = DEFAULT_ASK_TIMEOUT_CAP,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._clock = clock
        self.time_budget = TimeBudget(seconds)
        now = self._now()
        self.started_at = now
        self.time_budget.started_at = now
        self.time_budget.deadline = now + max(0.0, float(seconds))
        self.max_reads = max(1, int(max_reads))
        self.max_rounds = max(1, int(max_rounds if max_rounds is not None else self.max_reads + 2))
        self.min_remaining_seconds = float(min_remaining_seconds)
        self.ask_timeout_cap = float(ask_timeout_cap)
        self.reads_used = 0
        self.last_audit: Any = None

    @classmethod
    def from_deadline(
        cls,
        deadline: float,
        *,
        max_reads: int = 6,
        max_rounds: int | None = None,
        min_remaining_seconds: float = DEFAULT_MIN_REMAINING_SECONDS,
        ask_timeout_cap: float = DEFAULT_ASK_TIMEOUT_CAP,
        clock: Callable[[], float] | None = None,
    ) -> ExecutionBudget:
        now = clock() if clock is not None else time.monotonic()
        budget = cls(
            max(0.0, deadline - now),
            max_reads=max_reads,
            max_rounds=max_rounds,
            min_remaining_seconds=min_remaining_seconds,
            ask_timeout_cap=ask_timeout_cap,
            clock=clock,
        )
        budget.time_budget.deadline = deadline
        return budget

    @property
    def deadline(self) -> float:
        return self.time_budget.deadline

    def _now(self) -> float:
        return self._clock() if self._clock is not None else time.monotonic()

    def elapsed_ms(self) -> int:
        return max(0, int((self._now() - self.started_at) * 1000))

    def remaining_seconds(self) -> float:
        return self.time_budget.deadline - self._now()

    def time_exhausted(self, min_seconds: float | None = None) -> bool:
        threshold = self.min_remaining_seconds if min_seconds is None else float(min_seconds)
        return self.remaining_seconds() < threshold

    def call_timeout(self, cap: float | None = None) -> float:
        limit = self.ask_timeout_cap if cap is None else float(cap)
        return max(0.1, min(limit, self.remaining_seconds()))

    def reads_exhausted(self) -> bool:
        return self.reads_used >= self.max_reads

    def consume_read(self) -> int:
        if self.reads_used >= self.max_reads:
            raise RuntimeError(f"已达到本轮最多 {self.max_reads} 项只读查询上限")
        self.reads_used += 1
        return self.reads_used

    def active_meter(self) -> meter.Request | None:
        return meter.active.get()

    def model_calls_used(self) -> int:
        req = self.active_meter()
        return req.calls if req is not None else 0

    def model_budget_exhausted(self, *, mark_blocked: bool = False) -> bool:
        req = self.active_meter()
        if req is None:
            return False
        with req.lock:
            exhausted = bool(req.blocked or req.calls >= settings.model_budget_calls)
            if exhausted and mark_blocked:
                req.blocked = True
            return exhausted

    def can_ask(
        self,
        *,
        min_seconds: float | None = None,
        mark_blocked: bool = True,
    ) -> tuple[bool, StopCode | None, str]:
        if self.time_exhausted(min_seconds):
            return False, "time_budget", "已达到本轮时间预算"
        if self.model_budget_exhausted(mark_blocked=mark_blocked):
            return False, "model_budget", "已达到本轮模型调用上限"
        return True, None, ""


active_budget: ContextVar[ExecutionBudget | None] = ContextVar("agent10_execution_budget", default=None)


def get_active_budget() -> ExecutionBudget | None:
    """Return the trusted backend ExecutionBudget bound to the current request context."""
    return active_budget.get()


@contextmanager
def budget_scope(budget: ExecutionBudget) -> Iterator[ExecutionBudget]:
    """Bind a trusted ExecutionBudget to the current execution context with guaranteed cleanup."""
    token = active_budget.set(budget)
    try:
        yield budget
    finally:
        active_budget.reset(token)


def clamp_remaining_seconds(local_seconds: float, budget: ExecutionBudget | None = None) -> float:
    """Clamp a downstream local timeout/window so it never exceeds the active root budget."""
    active = budget if budget is not None else active_budget.get()
    if active is None:
        return max(0.0, float(local_seconds))
    return max(0.0, min(float(local_seconds), active.remaining_seconds()))
