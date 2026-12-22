from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal
from pydantic import BaseModel, Field


class EvidenceCheck(BaseModel):
    need: str
    status: Literal["supported", "missing", "stale", "conflict", "provisional"]
    evidence_ids: list[str] = Field(default_factory=list)


class AnswerClaim(BaseModel):
    kind: Literal["fact", "reference", "recommendation"]
    text: str
    evidence_ids: list[str] = Field(min_length=1)


class EvidenceItem(BaseModel):
    evidence_id: str | None = None
    scope: str | None = None
    as_of: str | None = None
    document_version: str | None = None
    document_status: str | None = None
    heading: str | None = None
    source_type: str  # erp_table | domain_tool | rag_document | formula
    source_id: str
    metric: str
    value: Any
    unit: str | None = None
    currency: str | None = None
    time_range: str | None = None
    calculation_note: str | None = None


class FindingItem(BaseModel):
    evidence_ids: list[str] = Field(default_factory=list)
    title: str
    severity: Literal["high", "medium", "low", "info"] = "info"
    detail: str
    sku_code: str | None = None


class RecommendationItem(BaseModel):
    evidence_ids: list[str] = Field(default_factory=list)
    action: str
    priority: Literal["P0", "P1", "P2"] = "P1"
    rationale: str
    requires_approval: bool = False


class GraphStepTrace(BaseModel):
    node: str
    status: str = "ok"
    summary: str


class DraftRef(BaseModel):
    draft_id: str
    action_type: str
    status: str
    title: str
    request_key: str
    graph_thread_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class SqlResult(BaseModel):
    sql: str
    columns: list[str]
    rows: list[list[str]]
    details: list[CopilotRecordList] = Field(default_factory=list)


class StockMetric(StrEnum):
    AVAILABLE = "available"
    COVERAGE_DAYS = "coverage_days"
    INBOUND = "inbound"
    AVERAGE_AGE = "average_age"


class CopilotStock(BaseModel):
    """Only the authorized display fields for this specific record."""
    product: str
    warehouse: str
    local: bool
    available: int | None
    inbound: int | None
    eta: str | None
    cover: float | None
    age: float | None = None
    risk: str
    outlook: str
    sales_through: str | None
    business_day: str
    window: int
    # Unlike stock_levels, the display focus survives a scoped history round trip.
    active_metric: StockMetric | None = None
    window_source: Literal["question", "page", "previous_turn", "default", "unknown"] | None = None


class CopilotRecord(BaseModel):
    """An internal ERP destination supplied by a scoped reader, never by the model."""
    title: str
    detail: str = ""
    module: str
    tab: str | None = None
    ref_id: str
    todo_id: str | None = None
    is_read: bool | None = None
    store_id: str | None = None
    warehouse_code: str | None = None
    currency: str | None = None
    stock: CopilotStock | None = None


class CopilotRecordList(BaseModel):
    heading: str
    items: list[CopilotRecord]
    notes: list[str] = Field(default_factory=list)
    supplement: bool = False


class ConditionCheck(BaseModel):
    metric: str
    unit: str
    operator: str
    threshold: str
    actual: str | None
    matched: bool | None


class ConditionReport(BaseModel):
    subject: str
    expression: str
    checks: list[ConditionCheck]
    matched: bool | None


class CopilotTaskStatus(BaseModel):
    condition: ConditionReport | None = None
    id: int
    title: str
    after: list[int]
    status: Literal["pending", "answered", "partial", "clarify", "refused", "skipped", "blocked"]
    note: str = ""
    result_index: int | None = None


class AIScenarioResponse(BaseModel):
    answer_mode: Literal["direct", "query", "decision", "knowledge"] | None = None
    copilot_plan: list[CopilotTaskStatus] = Field(default_factory=list)
    # Request-local facts for conditions. Never put warehouse rows into history or the API.
    stock_levels: list[dict] = Field(default_factory=list, exclude=True)
    copilot_highlights: list[str] = Field(default_factory=list)
    follow_up_questions: list[str] = Field(default_factory=list)
    copilot_parts: list[AIScenarioResponse] = Field(default_factory=list)
    record_list: CopilotRecordList | None = None
    sql_result: SqlResult | None = None
    product_analysis: dict[str, Any] | None = None
    stock_health: dict[str, Any] | None = None
    listing_analysis: dict[str, Any] | None = None
    executive_brief: dict[str, Any] | None = None
    profit_analysis: dict[str, Any] | None = None
    ad_analysis: dict[str, Any] | None = None
    supplier_analysis: dict[str, Any] | None = None
    logistics_analysis: dict[str, Any] | None = None
    diagnostic_view: dict[str, Any] | None = None
    decision: dict[str, Any] | None = None
    route: str | None = None
    answer_status: Literal["answered", "partial", "clarify", "refused", "denied"] | None = None
    evidence_checks: list[EvidenceCheck] = Field(default_factory=list)
    claims: list[AnswerClaim] = Field(default_factory=list)
    missing_items: list[str] = Field(default_factory=list)
    success: bool = True
    demo: bool = True
    scenario: str
    agent_id: str
    owner: str
    summary: str
    findings: list[FindingItem] = Field(default_factory=list)
    recommendations: list[RecommendationItem] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    data_as_of: str
    confidence: float = Field(ge=0.0, le=1.0, default=0.85)
    requires_approval: bool = False
    draft_ref: DraftRef | None = None
    limitations: list[str] = Field(default_factory=list)
    graph_trace: list[GraphStepTrace] = Field(default_factory=list)
    model_used: str = "deterministic-fallback"
    trace_id: str = ""
    model_audit: dict | None = None
