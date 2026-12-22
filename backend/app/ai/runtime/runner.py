"""Request-scoped Agent Harness runtime for Agent 10 read-only orchestration.

Responsibilities:
- Share one trusted backend ExecutionBudget (absolute wall-clock deadline,
  read-step cap, and active meter.Request model call budget) via runtime.budget.
- Enforce cooperative deadline checks at every execution boundary (before model
  calls, after model returns, after argument binding and permission checks,
  before launching any tool or fallback read). Note: cooperative boundary checks
  cannot preemptively kill an already-running synchronous in-process tool call.
- Deduplicate identical read-only queries within the same request while keeping
  distinct authorization scopes, warehouses, stores, windows, and filters separate.
- Enforce read-only allowlist, mid-request authorization scope checks, structured
  final goal completeness checks (including on model `finish`), unified stop/result
  reconciliation, and sanitized execution audit reporting separating read attempts
  from real business tool invocations recorded at ToolRegistry.invoke.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Collection, Literal

from sqlalchemy.orm import Session

from app.ai import chat_history
from app.ai.schemas import AIScenarioResponse, GraphStepTrace
from app.core.security import UserContext, scheduled_user

from .audit import (
    HarnessAudit,
    StepRecord,
    StopCode,
    StopRecord,
    ToolCallTracker,
    get_active_tool_tracker,
)
from .budget import ExecutionBudget

_IDENTITY_FORBIDDEN_KEYS = frozenset({"user", "user_id", "role", "allowed_store_ids", "allowed_warehouse_ids"})


@dataclass
class ReadOutcome:
    status: Literal["ok", "denied", "duplicate", "budget", "time_budget", "blocked", "timeout", "error"]
    result: AIScenarioResponse | None = None
    note: str = ""
    signature: tuple[Any, ...] | None = None
    duration_ms: int = 0


@dataclass
class PlannedOutcome:
    response: AIScenarioResponse
    stop: StopRecord
    steps: list[StepRecord] = field(default_factory=list)
    skipped_model_calls: int = 0
    audit: HarnessAudit | None = None


@dataclass(frozen=True)
class _SyntheticAction:
    tool: str
    next: int | None = None
    highlights: tuple[str, ...] = ()
    tasks: tuple[Any, ...] = ()


def verify_user_scope(
    db: Any,
    user: UserContext,
    *,
    load_user: Callable[[str, Any], UserContext] = scheduled_user,
) -> None:
    """Re-verify the authenticated user's live authorization fingerprint."""
    if db is None and load_user is scheduled_user:
        return
    current = replace(load_user(user.user_id, db), explicit_identity=user.explicit_identity)
    if chat_history.scope_key(current) != chat_history.scope_key(user):
        raise PermissionError("授权已变化，请刷新后重新提问。")


def _freeze(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return tuple((str(k), _freeze(v)) for k, v in sorted(value.items(), key=lambda kv: str(kv[0])))
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        frozen = [_freeze(item) for item in value]
        return tuple(sorted(frozen, key=repr))
    return repr(value)


def build_read_signature(user: UserContext, tool: str, args: dict[str, Any]) -> tuple[Any, ...]:
    """Build a canonical per-request signature preserving every scope and filter dimension.

    Distinct users/scopes, tools, warehouses, stores, sales windows, query modes,
    SKUs, target cover days, metrics, or extra filters always produce distinct signatures.
    """
    question = " ".join(str(args.get("question") or "").strip().split())
    raw_sku = args.get("sku_code")
    sku_code = raw_sku.strip().upper() if isinstance(raw_sku, str) and raw_sku.strip() else raw_sku
    extras = tuple(
        (str(key), _freeze(val))
        for key, val in sorted(args.items(), key=lambda kv: str(kv[0]))
        if key not in {"question", "sku_code", "store_id", "warehouse_id", "sales_window_days", "query_mode", "session_id"}
        and val is not None
        and val != {}
    )
    return (
        chat_history.scope_key(user),
        str(tool),
        question,
        sku_code,
        args.get("store_id"),
        args.get("warehouse_id"),
        args.get("sales_window_days"),
        args.get("query_mode"),
        extras,
    )


class ReadDeduplicator:
    """Strictly request-scoped read-only query deduplicator (never shared across requests/users)."""

    def __init__(self) -> None:
        self._seen: set[tuple[Any, ...]] = set()
        self.duplicates: int = 0

    def signature(self, user: UserContext, tool: str, args: dict[str, Any]) -> tuple[Any, ...]:
        return build_read_signature(user, tool, args)

    def seen(self, signature: tuple[Any, ...]) -> bool:
        return signature in self._seen

    def add(self, signature: tuple[Any, ...]) -> None:
        self._seen.add(signature)

    def record(self, user: UserContext, tool: str, args: dict[str, Any]) -> tuple[Any, ...]:
        sig = self.signature(user, tool, args)
        self._seen.add(sig)
        return sig

    @property
    def count(self) -> int:
        return len(self._seen)


def is_fixed_condition_plan(plan: Any) -> tuple[bool, int | None, str]:
    """Verify whether `plan` is a provably complete, atomic pure fixed-condition graph.

    Delegates strict branch/scope/tool/window completeness checks to
    `plan.condition_integrity()` when available, never relying solely on
    `plan.uncovered() == []`.
    """
    integrity = getattr(plan, "condition_integrity", None)
    if callable(integrity):
        return integrity()
    return False, None, "计划对象缺少完整性校验能力，保留原规划调用"


class HarnessRunner:
    """Shared request-level execution harness for Agent 10 read-only steps and plans."""

    def __init__(
        self,
        *,
        budget: ExecutionBudget,
        allowed_readers: Collection[str],
        dedupe: ReadDeduplicator | None = None,
        tool_tracker: ToolCallTracker | None = None,
    ) -> None:
        self.budget = budget
        self.allowed_readers = frozenset(allowed_readers)
        self.dedupe = dedupe if dedupe is not None else ReadDeduplicator()
        self.tool_tracker = tool_tracker
        self.steps: list[StepRecord] = []
        self.stop: StopRecord | None = None
        self.auto_advances = 0
        self.auto_finishes = 0
        self.read_attempts = 0
        self.failed_attempts = 0
        self.timeout_attempts = 0

    @property
    def skipped_model_calls(self) -> int:
        """Actual deterministic planner turns bypassed in this run (advance + finish)."""
        return self.auto_advances + self.auto_finishes

    def _tracker(self) -> ToolCallTracker | None:
        return self.tool_tracker if self.tool_tracker is not None else get_active_tool_tracker()

    def record_stop(
        self,
        code: StopCode,
        reason: str,
        *,
        step_id: int | None = None,
        partial_preserved: bool = False,
    ) -> StopRecord:
        self.stop = StopRecord(
            code=code,
            reason=reason,
            step_id=step_id,
            partial_preserved=partial_preserved,
        )
        return self.stop

    def _safe_rollback(self, db: Any) -> None:
        if isinstance(db, Session):
            db.rollback()

    def _verify_scope(self, verify_scope_fn: Callable[[], None], *, step_id: int | None = None) -> None:
        try:
            verify_scope_fn()
        except PermissionError:
            self.record_stop("permission_changed", "执行期间授权范围发生变化", step_id=step_id)
            raise

    def audit_snapshot(self, *, stop: StopRecord | None = None) -> HarnessAudit:
        active_stop = stop or self.stop or StopRecord("completed", "正常完成")
        tracker = self._tracker()
        tracker_stats = tracker.snapshot() if tracker is not None else None
        real_tool_calls = tracker_stats["total_calls"] if tracker_stats is not None else 0
        failed_count = max(
            self.failed_attempts,
            tracker_stats["failed_calls"] if tracker_stats is not None else 0,
        )
        timeout_count = max(
            self.timeout_attempts,
            tracker_stats["timeout_calls"] if tracker_stats is not None else 0,
        )
        audit = HarnessAudit(
            stop_code=active_stop.code,
            stop_reason=active_stop.reason,
            scheduled_steps=len(self.steps),
            read_attempts=self.read_attempts,
            tool_calls=real_tool_calls,
            deduped_reads=self.dedupe.duplicates,
            auto_advances=self.auto_advances,
            auto_finishes=self.auto_finishes,
            model_calls_observed=self.budget.model_calls_used(),
            failed_attempts=failed_count,
            timeout_attempts=timeout_count,
            elapsed_ms=self.budget.elapsed_ms(),
            partial_preserved=active_stop.partial_preserved,
        )
        self.budget.last_audit = audit
        return audit

    def execute_read(
        self,
        *,
        db: Any,
        user: UserContext,
        step_id: int,
        tool: str,
        args: dict[str, Any],
        execute_fn: Callable[[dict[str, Any]], AIScenarioResponse],
        verify_scope_fn: Callable[[], None],
        auto_advanced: bool = False,
        on_start: Callable[[], None] | None = None,
    ) -> ReadOutcome:
        """Execute a single read-only step under allowlist, time/read budget, dedupe, and RBAC guards."""
        if tool not in self.allowed_readers:
            note = "不允许执行未注册或非只读操作。"
            self.failed_attempts += 1
            self.steps.append(StepRecord(step_id=step_id, tool=tool, status="blocked", note=note))
            return ReadOutcome(status="blocked", note=note)
        if _IDENTITY_FORBIDDEN_KEYS.intersection(args):
            note = "查询参数包含受限身份字段，已拒绝执行。"
            self.failed_attempts += 1
            self.steps.append(StepRecord(step_id=step_id, tool=tool, status="blocked", note=note))
            return ReadOutcome(status="blocked", note=note)
        signature = self.dedupe.signature(user, tool, args)
        if self.dedupe.seen(signature):
            self.dedupe.duplicates += 1
            note = "已核对相同条件，跳过重复查询。"
            self.steps.append(
                StepRecord(
                    step_id=step_id,
                    tool=tool,
                    status="skipped",
                    signature=signature,
                    reused=True,
                    auto_advanced=auto_advanced,
                    note=note,
                )
            )
            return ReadOutcome(status="duplicate", note=note, signature=signature)
        if self.budget.time_exhausted():
            note = "已达到本轮时间预算，未启动新查询。"
            self.steps.append(StepRecord(step_id=step_id, tool=tool, status="blocked", signature=signature, note=note))
            return ReadOutcome(status="time_budget", note=note, signature=signature)
        if self.budget.reads_exhausted():
            note = f"已达到本轮最多 {self.budget.max_reads} 项只读查询上限，停止补查。"
            self.steps.append(StepRecord(step_id=step_id, tool=tool, status="blocked", signature=signature, note=note))
            return ReadOutcome(status="budget", note=note, signature=signature)

        self.dedupe.add(signature)
        self.budget.consume_read()
        self.read_attempts += 1
        if on_start is not None:
            on_start()
        started = self.budget._now()
        try:
            result = execute_fn(args)
        except PermissionError:
            self.record_stop("permission_denied", "工具权限校验拒绝", step_id=step_id)
            raise
        except ValueError as exc:
            elapsed = max(0, int((self.budget._now() - started) * 1000))
            self.failed_attempts += 1
            note = str(exc)
            self.steps.append(
                StepRecord(
                    step_id=step_id,
                    tool=tool,
                    status="blocked",
                    signature=signature,
                    duration_ms=elapsed,
                    auto_advanced=auto_advanced,
                    note=note,
                )
            )
            return ReadOutcome(status="blocked", note=note, signature=signature, duration_ms=elapsed)
        except (TimeoutError, ConnectionError):
            elapsed = max(0, int((self.budget._now() - started) * 1000))
            self.timeout_attempts += 1
            self._safe_rollback(db)
            self._verify_scope(verify_scope_fn, step_id=step_id)
            note = "该项查询超时或服务暂不可用，请稍后重试。"
            self.steps.append(
                StepRecord(
                    step_id=step_id,
                    tool=tool,
                    status="timeout",
                    signature=signature,
                    duration_ms=elapsed,
                    auto_advanced=auto_advanced,
                    note=note,
                )
            )
            return ReadOutcome(status="timeout", note=note, signature=signature, duration_ms=elapsed)
        except Exception:
            elapsed = max(0, int((self.budget._now() - started) * 1000))
            self.failed_attempts += 1
            self._safe_rollback(db)
            self._verify_scope(verify_scope_fn, step_id=step_id)
            note = "该项查询执行异常，已保留此前核实的结果。"
            self.steps.append(
                StepRecord(
                    step_id=step_id,
                    tool=tool,
                    status="error",
                    signature=signature,
                    duration_ms=elapsed,
                    auto_advanced=auto_advanced,
                    note=note,
                )
            )
            return ReadOutcome(status="error", note=note, signature=signature, duration_ms=elapsed)

        elapsed = max(0, int((self.budget._now() - started) * 1000))
        if not result.success or result.answer_status == "denied":
            self.record_stop("permission_denied", "业务工具返回权限拒绝或失败", step_id=step_id)
            self.steps.append(
                StepRecord(
                    step_id=step_id,
                    tool=tool,
                    status="denied",
                    signature=signature,
                    duration_ms=elapsed,
                    auto_advanced=auto_advanced,
                )
            )
            return ReadOutcome(status="denied", result=result, signature=signature, duration_ms=elapsed)

        status = result.answer_status or "answered"
        self.steps.append(
            StepRecord(
                step_id=step_id,
                tool=tool,
                status=status,
                signature=signature,
                duration_ms=elapsed,
                auto_advanced=auto_advanced,
            )
        )
        return ReadOutcome(status="ok", result=result, signature=signature, duration_ms=elapsed)

    def can_auto_advance(self, plan: Any, ready: list[int]) -> tuple[bool, str]:
        """Prove whether the next ready step in a pure fixed-condition plan is uniquely determined."""
        eligible, stock_id, reason = is_fixed_condition_plan(plan)
        if not eligible or stock_id is None:
            return False, reason
        if len(ready) != 1:
            return False, "就绪任务数不为 1，保留模型调度"
        target_id = ready[0]
        target_task = plan.tasks.get(target_id)
        if target_task is None or target_task.gate != stock_id or target_task.parents != [stock_id]:
            return False, "待执行任务并非条件库存的唯一门控分支"
        stock_step = plan.progress.get(stock_id)
        stock_output = plan.outputs.get(stock_id)
        if stock_step is None or stock_output is None or stock_step.status != "answered":
            return False, "条件库存步骤未完整返回，保留模型核对"
        if stock_output.missing_items:
            return False, "条件库存结果存在缺项，保留模型核对"
        if stock_step.condition is None or stock_step.condition.matched not in (True, False):
            return False, "库存条件未得出确定真假，禁止自动推进"
        if any(tid != target_id and step.status == "pending" for tid, step in plan.progress.items()):
            return False, "仍有其他待决步骤，保留模型调度"
        return True, ""

    def can_auto_finish(self, plan: Any, ready: list[int]) -> tuple[bool, str]:
        """Prove whether a pure fixed-condition plan completed normally with no failures or gaps."""
        eligible, stock_id, reason = is_fixed_condition_plan(plan)
        if not eligible or stock_id is None:
            return False, reason
        if ready:
            return False, "仍有就绪任务待执行"
        if any(step.status == "pending" for step in plan.progress.values()):
            return False, "仍有未决任务，保留模型核对"
        stock_step = plan.progress.get(stock_id)
        stock_output = plan.outputs.get(stock_id)
        if stock_step is None or stock_output is None or stock_step.status != "answered" or stock_output.missing_items:
            return False, "条件库存步骤未正常完成或存在缺项，不得按正常完成收尾"
        if stock_step.condition is None or stock_step.condition.matched not in (True, False):
            return False, "库存条件未得出确定结论，不得按正常完成收尾"
        for tid, step in plan.progress.items():
            if tid == stock_id:
                continue
            if step.status == "skipped":
                continue
            if step.status != "answered":
                return False, "存在失败或受阻的条件分支，不得按正常完成收尾"
            out = plan.outputs.get(tid)
            if out is None or out.missing_items:
                return False, "已执行分支缺少输出或存在缺项，不得按正常完成收尾"
        # Final structured goal check confirms every triggered goal actually completed with bound args.
        if hasattr(plan, "evaluate_goals"):
            evals = plan.evaluate_goals(require_completed=True)
            if any(ev.status not in {"completed", "not_triggered"} for ev in evals):
                return False, "存在未完整完成的业务目标，不得按正常完成收尾"
        return True, ""

    def _is_condition_unknown(self, plan: Any, ready: list[int]) -> bool:
        eligible, stock_id, _ = is_fixed_condition_plan(plan)
        if not eligible or stock_id is None or ready:
            return False
        if any(step.status == "pending" for step in plan.progress.values()):
            return False
        stock_step = plan.progress.get(stock_id)
        if stock_step is None or stock_step.status != "answered":
            return False
        if stock_step.condition is not None and stock_step.condition.matched is None:
            return True
        return stock_step.condition is None and all(
            step.status == "blocked" for tid, step in plan.progress.items() if tid != stock_id
        )

    def _resolve_final_stop(
        self,
        *,
        plan: Any,
        answer_status: str | None,
        has_results: bool,
        uncovered: list[str],
        failure_stop: StopRecord | None,
    ) -> StopRecord:
        """Reconcile final StopCode with actual step outcomes and user-facing answer_status."""
        if failure_stop is not None:
            return StopRecord(
                code=failure_stop.code,
                reason=failure_stop.reason,
                step_id=failure_stop.step_id,
                partial_preserved=has_results,
            )
        if self.stop is not None and self.stop.code not in {"completed", "partial_completed"}:
            return StopRecord(
                code=self.stop.code,
                reason=self.stop.reason,
                step_id=self.stop.step_id,
                partial_preserved=has_results,
            )
        if any(step.status == "timeout" for step in self.steps):
            return StopRecord("tool_timeout", "存在查询超时的步骤", partial_preserved=has_results)
        if any(step.status == "error" for step in self.steps):
            return StopRecord("tool_error", "存在执行异常的步骤", partial_preserved=has_results)
        if any(step.condition is not None and step.condition.matched is None for step in plan.progress.values()):
            return StopRecord("condition_unknown", "库存条件缺少必要数据，未执行分支", partial_preserved=has_results)
        blocked_steps = [step for step in plan.progress.values() if step.status in {"blocked", "clarify", "refused"}]
        if blocked_steps:
            if plan.condition and any(
                tid != sid and step.status == "blocked" and "没有唯一的库存记录" in step.note
                for tid, step in plan.progress.items()
                for sid in ({t.gate for t in plan.tasks.values() if t.gate} or {None})
            ):
                return StopRecord("condition_unknown", "库存记录不唯一，无法判定条件", partial_preserved=has_results)
            if not has_results:
                return StopRecord("tool_error", blocked_steps[0].note or "查询未通过校验或执行受阻", partial_preserved=False)
            return StopRecord("partial_completed", "部分步骤未能完成，已保留已完成结果", partial_preserved=True)
        if uncovered or answer_status != "answered":
            return StopRecord("partial_completed", "仍有未覆盖或未完整核对的目标", partial_preserved=has_results)
        return StopRecord("completed", "计划步骤全部完成", partial_preserved=False)

    def run_planned(
        self,
        *,
        db: Any,
        user: UserContext,
        params: dict[str, Any],
        plan: Any,
        payload: dict[str, Any],
        first_action: Any,
        model: str,
        ask_fn: Callable[[dict[str, Any], float], tuple[Any, str | None, str]],
        execute_fn: Callable[[dict[str, Any], tuple[str, str | None]], AIScenarioResponse],
        observe_fn: Callable[[AIScenarioResponse, int], dict[str, str]],
        sku_reference_fn: Callable[[Any, str], str | None],
        recoverable_reader_fn: Callable[[str], str | None],
        combine_fn: Callable[[list[AIScenarioResponse]], AIScenarioResponse],
        combined_summary_fn: Callable[[list[AIScenarioResponse]], str],
        local_fn: Callable[..., AIScenarioResponse],
        sku_codes_fn: Callable[[str], set[str]],
        verify_scope_fn: Callable[[], None],
        on_preview: Callable[[str], None],
        seed: tuple[Any, AIScenarioResponse] | None = None,
        seed_args: dict[str, Any] | None = None,
        seed_recorded: bool = False,
    ) -> PlannedOutcome:
        """Execute a validated Plan under unified deadline, read/model budget, dedupe, and stop controls."""
        facts: dict[str, str] = {}
        results: list[AIScenarioResponse] = []
        highlights: list[str] = []
        action = first_action
        abnormal_stop = False
        scope_verified_on_stop = False
        failure_stop: StopRecord | None = None

        if seed:
            task, previous = seed
            try:
                plan.update([task])
            except ValueError:
                stop = self.record_stop("invalid_plan", "无法升级已有查询为计划，返回原结果", partial_preserved=True)
                audit = self.audit_snapshot(stop=stop)
                return PlannedOutcome(previous, stop, list(self.steps), self.skipped_model_calls, audit)
            results.append(previous)
            plan.outputs[1] = previous
            plan.progress[1].status = previous.answer_status or "answered"
            plan.progress[1].result_index = 0
            plan.trace.extend(previous.graph_trace)
            codes = sku_codes_fn(task.quote)
            plan.codes[1] = next(iter(codes)) if len(codes) == 1 else params.get("sku_code")
            facts.update(observe_fn(previous, 1))
            effective_seed_args = seed_args if seed_args is not None else {**params, "question": task.quote}
            if hasattr(plan, "bound_args"):
                plan.bound_args[1] = dict(effective_seed_args)
            sig = self.dedupe.record(user, task.tool, effective_seed_args)
            if not seed_recorded:
                if not self.budget.reads_exhausted():
                    self.budget.consume_read()
                self.steps.append(
                    StepRecord(
                        step_id=1,
                        tool=task.tool,
                        status=plan.progress[1].status,
                        signature=sig,
                        reused=True,
                        note="已有查询升级为计划首步，未重复执行",
                    )
                )

        for round_no in range(self.budget.max_rounds):
            auto_advanced = False
            if round_no == 0:
                if self.budget.time_exhausted() and action.tool != "finish":
                    plan.event("task_status", "已达到本轮时间预算，未启动新查询。", "fallback")
                    failure_stop = self.record_stop("time_budget", "已达到本轮时间预算", partial_preserved=bool(results))
                    abnormal_stop = True
                    break
            else:
                if self.budget.time_exhausted():
                    plan.event("task_status", "已达到本轮时间预算。", "fallback")
                    failure_stop = self.record_stop("time_budget", "已达到本轮时间预算", partial_preserved=bool(results))
                    abnormal_stop = True
                    break

                ready_now = plan.ready()
                if not ready_now and failure_stop is not None and is_fixed_condition_plan(plan)[0]:
                    self._verify_scope(verify_scope_fn)
                    scope_verified_on_stop = True
                    break

                advance_ok, _ = self.can_auto_advance(plan, ready_now)
                finish_ok = False if advance_ok else self.can_auto_finish(plan, ready_now)[0]
                cond_unknown_stop = False if (advance_ok or finish_ok) else self._is_condition_unknown(plan, ready_now)

                if advance_ok:
                    self._verify_scope(verify_scope_fn)
                    if self.budget.time_exhausted():
                        plan.event("task_status", "权限复核后已达到本轮时间预算，未启动新查询。", "fallback")
                        failure_stop = self.record_stop("time_budget", "已达到本轮时间预算", partial_preserved=bool(results))
                        abnormal_stop = True
                        break
                    next_id = ready_now[0]
                    action = _SyntheticAction(tool="next", next=next_id)
                    auto_advanced = True
                    self.auto_advances += 1
                    plan.event("harness", f"固定条件计划完整性已校验且分支唯一，直接推进第 {next_id} 项。")
                elif finish_ok:
                    self._verify_scope(verify_scope_fn)
                    self.auto_finishes += 1
                    plan.event("harness", "固定条件计划所有已触发步骤已完成，无需额外模型确认。")
                    self.record_stop("completed", "固定条件计划执行完成", partial_preserved=False)
                    break
                elif cond_unknown_stop:
                    self._verify_scope(verify_scope_fn)
                    scope_verified_on_stop = True
                    self.auto_finishes += 1
                    plan.event("harness", "库存条件无法确定真假，已阻止分支执行并停止计划。", "fallback")
                    failure_stop = self.record_stop(
                        "condition_unknown", "库存条件无法判定，未执行条件分支", partial_preserved=bool(results)
                    )
                    abnormal_stop = True
                    break
                else:
                    can_ask, stop_code, budget_reason = self.budget.can_ask(mark_blocked=True)
                    if not can_ask:
                        plan.event("task_status", f"{budget_reason}，保留已核实的结果。", "fallback")
                        failure_stop = self.record_stop(
                            stop_code or "model_budget", budget_reason, partial_preserved=bool(results)
                        )
                        abnormal_stop = True
                        break
                    payload["ready"] = ready_now
                    payload["plan"] = plan.state()
                    payload["uncovered"] = plan.uncovered()
                    action, _, reason = ask_fn(payload, self.budget.call_timeout())
                    if not action:
                        code: StopCode = (
                            "time_budget"
                            if self.budget.time_exhausted()
                            else "model_budget"
                            if "上限" in reason
                            else "model_unavailable"
                        )
                        plan.event("task_status", f"{reason}，保留已核实的结果。", "fallback")
                        failure_stop = self.record_stop(code, reason, partial_preserved=bool(results))
                        abnormal_stop = True
                        break
                    if action.tool != "finish" and self.budget.time_exhausted():
                        plan.event("task_status", "模型返回后已达到本轮时间预算，停止后续执行。", "fallback")
                        failure_stop = self.record_stop("time_budget", "已达到本轮时间预算", partial_preserved=bool(results))
                        abnormal_stop = True
                        break

            if action.tool not in {"plan", "replan", "next", "finish"}:
                plan.event("task_status", "未能验证下一步操作，停止补查。", "fallback")
                failure_stop = self.record_stop("invalid_action", "未能验证下一步操作", partial_preserved=bool(results))
                abnormal_stop = True
                break

            if action.tool in {"plan", "replan"}:
                try:
                    plan.update(action.tasks)
                    payload.pop("validation_error", None)
                except ValueError as exc:
                    plan.event("replan", str(exc), "fallback")
                    if not plan.tasks:
                        if not plan.condition and (reader := recoverable_reader_fn(plan.question)):
                            if self.budget.time_exhausted():
                                plan.event("task_status", "已达到本轮时间预算，未启动兜底查询。", "fallback")
                                failure_stop = self.record_stop("time_budget", "已达到本轮时间预算", partial_preserved=False)
                                abnormal_stop = True
                                break
                            self._verify_scope(verify_scope_fn)
                            if self.budget.time_exhausted() or self.budget.reads_exhausted():
                                code = "time_budget" if self.budget.time_exhausted() else "read_budget"
                                plan.event("task_status", "已达到本轮执行预算，未启动兜底查询。", "fallback")
                                failure_stop = self.record_stop(code, "已达到本轮执行预算", partial_preserved=False)
                                abnormal_stop = True
                                break
                            self.budget.consume_read()
                            self.read_attempts += 1
                            result = execute_fn(params, (reader, None))
                            plan.event("plan", "没有采用模型拆分，已按原问题重新核对查询范围。", "fallback")
                            stop = self.record_stop("invalid_plan", "改用原问题单步核对", partial_preserved=True)
                            audit = self.audit_snapshot(stop=stop)
                            result.graph_trace = [*plan.trace, *result.graph_trace, audit.to_trace(answer_status=result.answer_status)]
                            return PlannedOutcome(result, stop, list(self.steps), self.skipped_model_calls, audit)
                        if round_no:
                            failure_stop = self.record_stop("invalid_plan", str(exc), partial_preserved=False)
                            abnormal_stop = True
                            break
                        payload["validation_error"] = str(exc) + " 请修正计划，逐字引用用户问题。"
                        continue

            ready = plan.ready()
            if not ready:
                if action.tool == "finish":
                    highlights = list(dict.fromkeys(facts[k] for k in action.highlights if k in facts))
                break

            i = action.next if action.next in ready else ready[0]
            if action.next not in (None, i) or action.tool == "finish":
                plan.event("replan", f"仍有待核对事项，按依赖关系改为执行第 {i} 项。")
            task = plan.tasks[i]
            step = plan.progress[i]

            try:
                args = plan.arguments(task, sku_reference_fn, db, user)
            except PermissionError:
                self.record_stop("permission_denied", "步骤参数权限校验拒绝", step_id=i)
                raise
            except ValueError as exc:
                plan.stop(i, str(exc))
                self.failed_attempts += 1
                self.steps.append(StepRecord(step_id=i, tool=task.tool, status="blocked", note=str(exc)))
                if failure_stop is None:
                    failure_stop = self.record_stop("tool_error", str(exc), step_id=i, partial_preserved=bool(results))
                abnormal_stop = True
                continue

            if args is None:
                continue

            if self.budget.time_exhausted():
                plan.stop(i, "已达到本轮时间预算，未启动该项查询。")
                failure_stop = self.record_stop("time_budget", "已达到本轮时间预算", step_id=i, partial_preserved=bool(results))
                abnormal_stop = True
                break

            outcome = self.execute_read(
                db=db,
                user=user,
                step_id=i,
                tool=task.tool,
                args=args,
                execute_fn=lambda call_args, tool_name=task.tool: execute_fn(call_args, (tool_name, model)),
                verify_scope_fn=verify_scope_fn,
                auto_advanced=auto_advanced,
                on_start=lambda step_num=i, title=step.title, quote=task.quote: plan.event(
                    "plan", f"第 {step_num} 项 · {title} · {quote}"
                ),
            )
            if outcome.status == "denied":
                stop = self.stop or self.record_stop("permission_denied", "权限拒绝", step_id=i)
                audit = self.audit_snapshot(stop=stop)
                outcome.result.graph_trace.append(audit.to_trace(answer_status=outcome.result.answer_status))
                return PlannedOutcome(outcome.result, stop, list(self.steps), self.skipped_model_calls, audit)
            if outcome.status == "duplicate":
                plan.stop(i, outcome.note, "skipped")
                continue
            if outcome.status == "time_budget":
                plan.stop(i, outcome.note)
                failure_stop = self.record_stop("time_budget", outcome.note, step_id=i, partial_preserved=bool(results))
                abnormal_stop = True
                break
            if outcome.status == "budget":
                plan.stop(i, outcome.note)
                failure_stop = self.record_stop("read_budget", outcome.note, step_id=i, partial_preserved=bool(results))
                abnormal_stop = True
                break
            if outcome.status == "timeout":
                plan.stop(i, outcome.note)
                failure_stop = self.record_stop("tool_timeout", outcome.note, step_id=i, partial_preserved=bool(results))
                abnormal_stop = True
                continue
            if outcome.status in {"blocked", "error"}:
                plan.stop(i, outcome.note)
                if failure_stop is None:
                    failure_stop = self.record_stop("tool_error", outcome.note, step_id=i, partial_preserved=bool(results))
                abnormal_stop = True
                continue

            result = outcome.result
            plan.trace.extend(result.graph_trace)
            step.status = result.answer_status or "answered"
            step.result_index = len(results)
            results.append(result)
            on_preview(combined_summary_fn(results))
            plan.outputs[i] = result
            observed = observe_fn(result, i)
            facts.update(observed)
            payload["observations"].append(
                {"id": i, "route": result.route, "status": step.status, "facts": observed}
            )
        else:
            if failure_stop is None and self.stop is None:
                plan.event("task_status", "已达到本轮最大调度轮次，停止补查。", "fallback")
                failure_stop = self.record_stop("round_limit", "已达到最大调度轮次", partial_preserved=bool(results))
                abnormal_stop = True

        if results and abnormal_stop and not scope_verified_on_stop:
            self._verify_scope(verify_scope_fn)

        for i, step in plan.progress.items():
            if step.status == "pending":
                plan.stop(i, "未完成本项，请单独核对。")

        # Final structured goal completeness check runs even when the model explicitly returns `finish`.
        uncovered = plan.uncovered()
        incomplete_goals: list[str] = []
        if hasattr(plan, "evaluate_goals"):
            for ev in plan.evaluate_goals(require_completed=True):
                if ev.status == "missing":
                    incomplete_goals.append(ev.goal.label)
                elif ev.status in {"failed_or_blocked", "partial_evidence"} and ev.task_id is None:
                    incomplete_goals.append(ev.goal.label)
        uncovered = list(dict.fromkeys([*uncovered, *incomplete_goals]))

        if results:
            response = combine_fn(results)
            response.model_used = model
            response.copilot_highlights = highlights if len(results) > 1 or len(response.summary) > 220 else []
            pending = [s.title for s in plan.progress.values() if s.status in {"blocked", "clarify", "refused"}]
            pending.extend(uncovered)
            pending = list(dict.fromkeys(pending))
            if pending:
                response.answer_status = "partial"
                for item in pending:
                    if item not in response.missing_items:
                        response.missing_items.append(item)
        else:
            reason = next((s.note for s in plan.progress.values() if s.note), None)
            if not reason:
                if failure_stop is not None and failure_stop.code == "time_budget":
                    reason = "已达到本轮时间预算，尚未启动业务查询，请稍后重试。"
                elif plan.condition:
                    reason = "这次没能确认库存条件和后续操作的对应关系，没有执行查询。请先单独查该商品在指定仓库的库存。"
                else:
                    reason = "这次没能把问题拆成可靠的查询，尚未读取业务数据。可以重新查询，或把不同事项分开问。"
            response = local_fn(reason)

        final_stop = self._resolve_final_stop(
            plan=plan,
            answer_status=response.answer_status,
            has_results=bool(results),
            uncovered=uncovered,
            failure_stop=failure_stop,
        )
        self.stop = final_stop
        audit = self.audit_snapshot(stop=final_stop)

        response.copilot_plan = list(plan.progress.values())
        notes = [s.title + "：" + s.note for s in response.copilot_plan if s.status in {"skipped", "blocked"}]
        if results and notes:
            response.summary += "\n" + "\n".join(notes)
            response.limitations.extend(notes)
        response.graph_trace = plan.trace + [
            GraphStepTrace(
                node="synthesize",
                summary=(
                    f"已执行 {len(results)} 项查询，保留各项原始依据。"
                    if results
                    else "未执行查询，没有可展示的业务数据。"
                ),
            ),
            audit.to_trace(answer_status=response.answer_status),
        ]
        return PlannedOutcome(response, final_stop, list(self.steps), self.skipped_model_calls, audit)
