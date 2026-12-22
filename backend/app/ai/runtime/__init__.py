"""Shared Agent Harness runtime components for Agent 10 orchestration.

Note: `goals.py` depends on `app.ai.copilot.*` and is intentionally not imported
eagerly here so leaf modules such as `app.ai.registry` can safely import
`app.ai.runtime.audit` without circular dependencies.
"""

from .audit import (
    HarnessAudit,
    StepRecord,
    StopCode,
    StopRecord,
    ToolCallTracker,
    active_tool_tracker,
    get_active_tool_tracker,
    tool_tracker_scope,
)
from .budget import (
    ExecutionBudget,
    active_budget,
    budget_scope,
    clamp_remaining_seconds,
    get_active_budget,
)
from .observability import (
    append_local_trace,
    build_trace_payload,
    emit_trace,
    sanitize_text,
)
from .runner import (
    HarnessRunner,
    PlannedOutcome,
    ReadDeduplicator,
    ReadOutcome,
    build_read_signature,
    is_fixed_condition_plan,
    verify_user_scope,
)

__all__ = [
    "ExecutionBudget",
    "HarnessAudit",
    "HarnessRunner",
    "PlannedOutcome",
    "ReadDeduplicator",
    "ReadOutcome",
    "StepRecord",
    "StopCode",
    "StopRecord",
    "ToolCallTracker",
    "active_budget",
    "active_tool_tracker",
    "append_local_trace",
    "budget_scope",
    "build_read_signature",
    "build_trace_payload",
    "clamp_remaining_seconds",
    "emit_trace",
    "get_active_budget",
    "get_active_tool_tracker",
    "is_fixed_condition_plan",
    "sanitize_text",
    "tool_tracker_scope",
    "verify_user_scope",
]
