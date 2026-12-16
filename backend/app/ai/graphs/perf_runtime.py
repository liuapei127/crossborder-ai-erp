"""Shared performance runtime for Audit-C LangGraph workflows (Agents 02, 05, 07, 11).

Provides:
- TimeBudget: unified wall-clock budget enforcement across planning & tool execution.
- RequestSnapshotCache: strictly request-scoped, authorization-keyed snapshot reuse (never cross-user).
- run_tools_parallel: safe concurrent execution of independent read-only tools with dedicated
  SQLAlchemy sessions per worker, dirty-state verification, and deterministic result ordering.
- Expanded graph-layer planner decision schemas allowing single-round multi-tool batch selection
  while remaining fully compatible with legacy unit-test mocks.
- Lightweight Agent 05 baseline fingerprint computation reusing already-fetched baseline data.
"""
from __future__ import annotations

from contextvars import copy_context
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
import hashlib
import json
from time import monotonic
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.models.entities import AdCampaign, AdKeywordFact

_TOOL_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ai-perf-tool")


class TimeBudget:
    """Monotonic wall-clock time budget shared by planner calls and parallel tool batches."""

    def __init__(self, seconds: float) -> None:
        self.started_at = monotonic()
        self.total_seconds = max(1.0, float(seconds))
        self.deadline = self.started_at + self.total_seconds

    def remaining(self) -> float:
        return self.deadline - monotonic()

    def expired(self) -> bool:
        return monotonic() >= self.deadline

    def can_continue(self, min_seconds: float = 0.8) -> bool:
        return self.remaining() >= min_seconds

    def call_timeout(self, cap: float = 12.0) -> float:
        return max(0.1, min(float(cap), self.remaining()))


class RequestSnapshotCache:
    """Strictly per-request read-only cache keyed by user authorization scope + snapshot version.

    Guarantees:
    - Instantiated fresh inside each graph execution; never stored globally or shared across users.
    - Every key binds user_id, role, allowed_store_ids, allowed_warehouse_ids, can_view_cost,
      can_view_money, and the current snapshot fingerprint.
    """

    def __init__(self, user: UserContext, fingerprint: str) -> None:
        self._auth_key = (
            user.user_id,
            user.role,
            tuple(sorted(user.allowed_store_ids)),
            tuple(sorted(user.allowed_warehouse_ids)),
            bool(user.can_view_cost),
            bool(user.can_view_money),
            fingerprint,
        )
        self._store: dict[tuple[Any, ...], Any] = {}
        self.hits = 0

    def update_fingerprint(self, fingerprint: str) -> None:
        if self._auth_key[-1] != fingerprint:
            self._auth_key = (*self._auth_key[:-1], fingerprint)
            self._store.clear()

    def make_key(self, namespace: str, *parts: Any) -> tuple[Any, ...]:
        return (self._auth_key, namespace, *parts)

    def get(self, key: tuple[Any, ...]) -> tuple[bool, Any]:
        if key in self._store:
            self.hits += 1
            return True, self._store[key]
        return False, None

    def set(self, key: tuple[Any, ...], value: Any) -> Any:
        self._store[key] = value
        return value


@dataclass
class ToolOutcome:
    tool_name: str
    status: Literal["ok", "reused", "timeout", "failed", "blocked"]
    result: Any = None
    error: Exception | None = None
    duration_ms: int = 0


def _is_sqlite(bind: Any) -> bool:
    try:
        dialect = getattr(bind, "dialect", None)
        return dialect is not None and getattr(dialect, "name", "") == "sqlite"
    except Exception:
        return False


def run_tools_parallel(
    *,
    bind: Any,
    tool_names: list[str],
    executor_fn: Callable[[Session | None, str], Any],
    budget: TimeBudget | None = None,
    db_tools: set[str] | frozenset[str] | None = None,
    cache: RequestSnapshotCache | None = None,
    cache_key_fn: Callable[[str], tuple[Any, ...]] | None = None,
    enforce_readonly: bool = True,
    max_workers: int = 4,
    force_parallel: bool = False,
) -> list[ToolOutcome]:
    """Execute independent read-only tools safely, concurrently on pooled network DBs (MySQL/PG).

    - On pooled multi-connection databases (MySQL/PostgreSQL) or when `force_parallel=True`:
      runs independent tools concurrently in `_TOOL_POOL`, giving each DB-backed worker its own
      short-lived Session(bind, autoflush=False) and checking strict read-only invariants.
    - On embedded SQLite (NullPool / StaticPool file-lock contention): avoids multi-connection
      churn by sharing a single short-lived read-only Session across the batch while still
      enforcing TimeBudget and strict read-only invariants.
    - Pure in-memory tools (not in db_tools) execute directly without acquiring a DB connection.
    - Re-raises PermissionError immediately to preserve strict RBAC boundaries.
    - Returns outcomes strictly in the input tool_names order.
    """
    if not tool_names:
        return []

    outcomes: dict[str, ToolOutcome] = {}
    to_run: list[str] = []

    for name in tool_names:
        if cache is not None and cache_key_fn is not None:
            hit, val = cache.get(cache_key_fn(name))
            if hit:
                outcomes[name] = ToolOutcome(tool_name=name, status="reused", result=val, duration_ms=0)
                continue
        to_run.append(name)

    if not to_run:
        return [outcomes[n] for n in tool_names]

    def _run_one(name: str, shared_reader: Session | None = None) -> ToolOutcome:
        t0 = monotonic()
        needs_db = True if db_tools is None else (name in db_tools)
        try:
            if needs_db:
                if shared_reader is not None:
                    res = executor_fn(shared_reader, name)
                    if enforce_readonly and (shared_reader.new or shared_reader.dirty or shared_reader.deleted):
                        raise RuntimeError(f"只读核查工具 {name} 禁止修改数据库")
                else:
                    with Session(bind, autoflush=False) as reader:
                        res = executor_fn(reader, name)
                        if enforce_readonly and (reader.new or reader.dirty or reader.deleted):
                            raise RuntimeError(f"只读核查工具 {name} 禁止修改数据库")
            else:
                res = executor_fn(None, name)
            elapsed = int((monotonic() - t0) * 1000)
            return ToolOutcome(tool_name=name, status="ok", result=res, duration_ms=elapsed)
        except PermissionError:
            raise
        except Exception as exc:
            elapsed = int((monotonic() - t0) * 1000)
            return ToolOutcome(tool_name=name, status="failed", error=exc, duration_ms=elapsed)

    # Determine whether parallel worker dispatch is beneficial and safe for this engine
    is_sqlite = _is_sqlite(bind)
    db_count = sum(1 for n in to_run if (db_tools is None or n in db_tools))
    use_parallel = len(to_run) > 1 and max_workers > 1 and (force_parallel or (not is_sqlite and db_count > 1))

    if not use_parallel:
        if db_count > 0:
            with Session(bind, autoflush=False) as batch_reader:
                for name in to_run:
                    if budget is not None and budget.expired():
                        outcomes[name] = ToolOutcome(tool_name=name, status="timeout")
                        continue
                    out = _run_one(name, shared_reader=batch_reader)
                    if out.status == "ok" and cache is not None and cache_key_fn is not None:
                        cache.set(cache_key_fn(name), out.result)
                    outcomes[name] = out
        else:
            for name in to_run:
                if budget is not None and budget.expired():
                    outcomes[name] = ToolOutcome(tool_name=name, status="timeout")
                    continue
                out = _run_one(name, shared_reader=None)
                if out.status == "ok" and cache is not None and cache_key_fn is not None:
                    cache.set(cache_key_fn(name), out.result)
                outcomes[name] = out
        return [outcomes[n] for n in tool_names]

    if budget is not None and budget.expired():
        for name in to_run:
            outcomes[name] = ToolOutcome(tool_name=name, status="timeout")
        return [outcomes[n] for n in tool_names]

    future_to_name: dict[Future[ToolOutcome], str] = {
        _TOOL_POOL.submit(copy_context().run, _run_one, name): name for name in to_run
    }
    pending: set[Future[ToolOutcome]] = set(future_to_name.keys())
    try:
        while pending:
            timeout = None if budget is None else max(0.0, budget.remaining())
            if timeout is not None and timeout <= 0:
                break
            done, pending = wait(pending, timeout=timeout, return_when=FIRST_COMPLETED)
            if not done:
                break
            for fut in done:
                name = future_to_name[fut]
                out = fut.result()  # Re-raises PermissionError if raised by worker
                if out.status == "ok" and cache is not None and cache_key_fn is not None:
                    cache.set(cache_key_fn(name), out.result)
                outcomes[name] = out
    finally:
        for fut in pending:
            fut.cancel()
            name = future_to_name[fut]
            if name not in outcomes:
                outcomes[name] = ToolOutcome(tool_name=name, status="timeout")

    return [outcomes[n] for n in tool_names]


# ---------------------------------------------------------------------------
# Expanded graph-layer planner schemas (allowing single-round parallel checks)
# ---------------------------------------------------------------------------

class SupplierBatchPlannerDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["investigate", "finish"]
    checks: list[str] = Field(default_factory=list, max_length=5)
    focus_supplier_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    recommended_scheme_code: str | None = None
    recommendation_reason: str = Field(default="", max_length=240)
    counter_example_note: str = Field(default="", max_length=200)
    inquiry_focus: str = Field(default="", max_length=200)


AdAllowedTool = Literal[
    "inspect_ad_keywords",
    "inspect_ad_inventory_eta",
    "inspect_ad_profit_breakeven",
    "inspect_ad_rules_and_reviews",
]


class AdBatchPlannerDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Literal["investigate", "finish"]
    checks: list[AdAllowedTool] = Field(default_factory=list, max_length=4)
    focus_campaign_id: str | None = Field(default=None, max_length=40)
    focus_sku_code: str | None = Field(default=None, max_length=64)
    evidence_ids: list[str] = Field(default_factory=list, max_length=16)
    selected_action_codes: list[str] = Field(default_factory=list, max_length=12)
    focus_note: str = Field(default="", max_length=240)


class AdPlannerFinish(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Literal["finish"] = "finish"
    evidence_ids: list[str] = Field(min_length=1, max_length=16)
    selected_action_codes: list[str] = Field(default_factory=list, max_length=12)
    focus_note: str = Field(default="", max_length=240)


class LogisticsBatchPlannerDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["investigate", "finish"]
    checks: list[str] = Field(default_factory=list, max_length=5)
    focus_shipment_no: str | None = None
    evidence_ids: list[str] = Field(default_factory=list, max_length=12)
    recommended_option_code: str | None = None
    recommendation_reason: str = Field(default="", max_length=240)
    risk_highlight: str = Field(default="", max_length=200)
    inquiry_focus: str = Field(default="", max_length=180)


def compute_ad_fingerprint_from_baseline(db: Session, baseline: dict[str, Any]) -> str:
    """Compute exact Agent 05 snapshot fingerprint reusing an already-fetched baseline dict."""
    cids = [c["campaign_id"] for c in baseline.get("campaigns") or []]
    camp_state = []
    if cids:
        for c in db.scalars(select(AdCampaign).where(AdCampaign.id.in_(cids)).order_by(AdCampaign.id)):
            camp_state.append((c.id, str(c.daily_budget), c.status, c.dayparting_policy_id))
    kw_state = []
    if cids:
        for k in db.scalars(
            select(AdKeywordFact).where(AdKeywordFact.campaign_id.in_(cids)).order_by(AdKeywordFact.id)
        ):
            kw_state.append((k.id, k.status, k.clicks, str(k.spend), k.orders))
    raw = json.dumps(
        {
            "groups": [(g["group_key"], g["spend"], g["attributed_sales"]) for g in baseline.get("groups", [])],
            "camps": camp_state,
            "kws": kw_state,
        },
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
