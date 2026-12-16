from __future__ import annotations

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


class AIScenarioResponse(BaseModel):
    product_analysis: dict[str, Any] | None = None
    stock_health: dict[str, Any] | None = None
    listing_analysis: dict[str, Any] | None = None
    executive_brief: dict[str, Any] | None = None
    profit_analysis: dict[str, Any] | None = None
    ad_analysis: dict[str, Any] | None = None
    supplier_analysis: dict[str, Any] | None = None
    logistics_analysis: dict[str, Any] | None = None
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
