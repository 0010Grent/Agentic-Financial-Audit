from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class RiskStatus(StrEnum):
    NEEDS_REVIEW = "needs_review"
    NOT_TRIGGERED = "not_triggered"


class Evidence(BaseModel):
    artifact_id: str
    source_id: str
    source_type: Literal["report", "financial_table", "ownership_record", "announcement", "synthetic"]
    locator: dict[str, str | int] = Field(default_factory=dict)
    valid_time: str | None = None
    disclosed_at: str | None = None
    data_version: str
    authorization_ref: str
    source_revision: str | None = None


class GraphEvidence(BaseModel):
    schema_version: str = "graph-evidence.v1"
    evidence_id: str
    artifact_id: str
    source_id: str
    source_type: Literal["report", "financial_table", "ownership_record", "announcement", "synthetic"]
    locator: dict[str, str | int] = Field(default_factory=dict)
    valid_from: str | None = None
    valid_to: str | None = None
    disclosed_at: str | None = None
    data_updated_at: str | None = None
    data_version: str
    source_revision: str
    authorization_ref: str

    @model_validator(mode="after")
    def _validate_temporal_order(self) -> "GraphEvidence":
        if self.valid_from and self.valid_to and _parse_iso(self.valid_to) <= _parse_iso(self.valid_from):
            raise ValueError("graph_evidence_valid_to_must_follow_valid_from")
        return self


class Entity(BaseModel):
    schema_version: str = "graph-entity.v1"
    entity_id: str
    canonical_name: str
    entity_type: str
    aliases: list[str] = Field(default_factory=list)
    data_version: str
    source_revision: str
    evidence_refs: list[str] = Field(default_factory=list)


class EntityAlias(BaseModel):
    schema_version: str = "graph-entity-alias.v1"
    alias: str
    entity_id: str
    data_version: str
    source_revision: str
    evidence_refs: list[str] = Field(default_factory=list)


class OwnershipEdge(BaseModel):
    schema_version: str = "ownership-edge.v1"
    edge_id: str
    from_entity_id: str
    to_entity_id: str
    holding_ratio: float = Field(ge=0.0, le=100.0)
    voting_ratio: float = Field(ge=0.0, le=100.0)
    control_type: str
    valid_from: str
    valid_to: str | None = None
    disclosed_at: str
    data_version: str
    source_revision: str
    evidence_refs: list[str] = Field(default_factory=list)
    conflict_status: Literal["none", "conflict"] = "none"
    conflict_group: str | None = None

    @model_validator(mode="after")
    def _validate_temporal_order(self) -> "OwnershipEdge":
        if self.valid_to and _parse_iso(self.valid_to) <= _parse_iso(self.valid_from):
            raise ValueError("ownership_valid_to_must_follow_valid_from")
        return self

    model_config = {"extra": "forbid"}


class OwnershipPath(BaseModel):
    schema_version: str = "ownership-path.v1"
    path_id: str
    entity_ids: list[str]
    edge_ids: list[str]
    indirect_holding_ratio: float = Field(ge=0.0, le=100.0)
    indirect_voting_ratio: float = Field(ge=0.0, le=100.0)
    depth: int = Field(ge=1)
    data_version: str
    source_revision: str
    evidence_refs: list[str] = Field(default_factory=list)


class ControlResult(BaseModel):
    schema_version: str = "control-result.v1"
    target_entity_id: str
    status: Literal["controlled", "uncertain", "no_path"]
    ultimate_controller_ids: list[str] = Field(default_factory=list)
    paths: list[OwnershipPath] = Field(default_factory=list)
    data_version: str
    source_revision: str
    evidence_refs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class Event(BaseModel):
    schema_version: str = "graph-event.v1"
    event_id: str
    entity_ids: list[str]
    event_type: str
    title: str
    occurred_at: str
    disclosed_at: str
    data_version: str
    source_revision: str
    evidence_refs: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_times(self) -> "Event":
        if _parse_iso(self.occurred_at) > _parse_iso(self.disclosed_at):
            raise ValueError("event_occurred_at_after_disclosed_at")
        return self


class EventTimeline(BaseModel):
    schema_version: str = "event-timeline.v1"
    target_entity_id: str
    events: list[Event] = Field(default_factory=list)
    data_version: str
    source_revision: str
    evidence_refs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class GraphQuery(BaseModel):
    schema_version: str = "graph-query.v1"
    target_entity: str
    query_type: Literal["ownership", "events", "combined"]
    as_of: str
    tenant_id: str = "local"
    user_id: str = "default"
    research_id: str = "default"
    request_id: str = "graph-request"
    trace_id: str = "graph-trace"
    max_depth: int = Field(default=6, ge=1, le=20)
    max_paths: int = Field(default=100, ge=1, le=1000)
    include_related_events: bool = False

    @model_validator(mode="after")
    def _validate_as_of(self) -> "GraphQuery":
        _parse_iso(self.as_of)
        return self

    model_config = {"extra": "forbid"}


class GraphResponse(BaseModel):
    schema_version: str = "graph-response.v1"
    query: GraphQuery
    status: Literal["ok", "partial", "uncertain", "no_data"]
    control: ControlResult | None = None
    timeline: EventTimeline | None = None
    evidence: list["GraphEvidence"] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    latency_ms: float = Field(default=0.0, ge=0.0)
    versions: "VersionSet"


class Metric(BaseModel):
    artifact_id: str
    name: str
    value: float | None
    unit: str
    period: str
    evidence_refs: list[str] = Field(default_factory=list)


class Calculation(BaseModel):
    artifact_id: str
    formula: str
    input_refs: list[str]
    result: float
    unit: str
    calculation_version: str
    evidence_refs: list[str]


class RiskSignal(BaseModel):
    artifact_id: str
    rule_id: str
    label: str
    status: RiskStatus
    explanation: str
    evidence_refs: list[str]
    calculation_refs: list[str]


class VersionSet(BaseModel):
    code: str
    data: str
    model: str
    prompt: str
    tools: str
    rules: str


class MetricTrace(BaseModel):
    name: str
    period: str
    value: float | None
    unit: str = "ratio"
    formula: str
    raw_inputs: dict[str, float | None] = Field(default_factory=dict)
    input_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    status: Literal["ok", "missing", "zero_denominator", "invalid_base"] = "ok"


class FinancialMetrics(BaseModel):
    company_id: str
    periods: list[str]
    values: dict[str, dict[str, float | None]] = Field(default_factory=dict)
    traces: list[MetricTrace] = Field(default_factory=list)
    raw_evidence_refs: dict[str, dict[str, list[str]]] = Field(default_factory=dict)
    raw_metric_refs: dict[str, dict[str, list[str]]] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    calculation_version: str = "financial-metrics@1"


class AcademicMetricResult(BaseModel):
    model_id: str
    variant: str
    period: str
    value: float | None = None
    status: Literal["ok", "missing", "not_evaluable"] = "ok"
    threshold: str | None = None
    formula: str
    factors: dict[str, float | None] = Field(default_factory=dict)
    factor_status: dict[str, str] = Field(default_factory=dict)
    interpretation: str
    input_refs: list[str] = Field(default_factory=list)
    calculation_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    calculation_version: str = "financial-academic-proxies@1"
    warnings: list[str] = Field(default_factory=list)


class RuleSeverity(StrEnum):
    NORMAL = "正常"
    ATTENTION = "关注"
    HIGH = "高风险"
    CRITICAL = "极高风险"
    NEEDS_CONTEXT = "需上下文"
    INSUFFICIENT_DATA = "数据不足"


class RuleEvaluation(BaseModel):
    rule_id: str
    label: str
    category: str
    severity: RuleSeverity
    score: int = Field(default=0, ge=0, le=10)
    triggered: bool = False
    veto: bool = False
    threshold: str | None = None
    result: float | None = None
    metric_refs: list[str] = Field(default_factory=list)
    calculation_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    missing_inputs: list[str] = Field(default_factory=list)
    legacy_rule_ids: list[str] = Field(default_factory=list)
    rule_version: str = "financial-rules@3"
    reason: str


class RiskMatrix(BaseModel):
    evaluations: list[RuleEvaluation] = Field(default_factory=list)
    category_scores: dict[str, float] = Field(default_factory=dict)
    weighted_score: float = 0.0
    risk_level: RuleSeverity = RuleSeverity.NORMAL
    veto_hits: list[str] = Field(default_factory=list)
    precision_actions: list[str] = Field(default_factory=list)


class ContextProbeRequest(BaseModel):
    rule_id: str
    company_id: str
    period: str
    section: str
    query_terms: list[str] = Field(default_factory=list)
    as_of: str | None = None


class ContextEvidence(BaseModel):
    probe: ContextProbeRequest
    status: Literal["available", "not_available", "extracted", "conflict"]
    text: str | None = None
    locator: dict[str, str | int] = Field(default_factory=dict)
    evidence_refs: list[str] = Field(default_factory=list)
    extracted: dict[str, Any] = Field(default_factory=dict)
    warning: str | None = None
    document_type: str | None = None
    document_id: str | None = None
    disclosed_at: str | None = None
    data_version: str | None = None
    source_revision: str | None = None
    authorization_ref: str | None = None
    ranked_candidates: list[dict[str, Any]] = Field(default_factory=list)


class SignalEdge(BaseModel):
    source_rule: str
    target_rule: str
    relation: Literal["supports", "explains", "conflicts_with"]
    explanation: str
    evidence_refs: list[str] = Field(default_factory=list)


class AttributionResult(BaseModel):
    signal_graph: list[SignalEdge] = Field(default_factory=list)
    reasoning: str
    fraud_hypothesis: str
    operating_risk_exclusion: str
    uncertainty: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    generated_by: Literal["deterministic", "model"] = "deterministic"


class AuditCourtArgument(BaseModel):
    argument_id: str
    title: str
    statement: str
    rule_refs: list[str] = Field(default_factory=list)
    calculation_refs: list[str] = Field(default_factory=list)
    context_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    status: Literal["supported", "needs_review", "not_available"]


class AuditCourtCounterfactual(BaseModel):
    check_id: str
    intervention: str
    result: Literal["risk_remains", "risk_reduced", "not_evaluable"]
    explanation: str
    evidence_refs: list[str] = Field(default_factory=list)
    calculation_refs: list[str] = Field(default_factory=list)


class AuditCourtFinding(BaseModel):
    finding_id: str
    title: str
    disposition: Literal["needs_review", "partially_explained", "insufficient_evidence", "not_triggered"]
    residual_severity: RuleSeverity
    rationale: str
    argument_refs: list[str] = Field(default_factory=list)
    counterfactual_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    next_checks: list[str] = Field(default_factory=list)


class AuditCourtReport(BaseModel):
    schema_version: str = "audit-court-report.v1"
    company_id: str
    analysis_period: str
    prosecutor: list[AuditCourtArgument] = Field(default_factory=list)
    defender: list[AuditCourtArgument] = Field(default_factory=list)
    counterfactuals: list[AuditCourtCounterfactual] = Field(default_factory=list)
    lead_judge: list[AuditCourtFinding] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    versions: VersionSet
    generated_by: Literal["deterministic"] = "deterministic"
    scope_notice: str = "synthetic mock engineering validation; not an audit or legal conclusion"


class FinancialDiagnosticReport(BaseModel):
    schema_version: str = "financial-report.v2"
    company_id: str
    company_name: str
    analysis_period: str
    financial_metrics: FinancialMetrics
    academic_metrics: dict[str, AcademicMetricResult] = Field(default_factory=dict)
    risk_matrix: RiskMatrix
    context_evidence: list[ContextEvidence] = Field(default_factory=list)
    attribution: AttributionResult
    calculations: list[Calculation] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    versions: VersionSet
    next_checks: list[str] = Field(default_factory=list)
    court_report: AuditCourtReport | None = None


class FinancialResponse(BaseModel):
    schema_version: str = "system.v1"
    request_id: str
    trace_id: str
    facts: list[Metric] = Field(default_factory=list)
    calculations: list[Calculation] = Field(default_factory=list)
    risk_signals: list[RiskSignal] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    warnings: list[dict[str, str]] = Field(default_factory=list)
    versions: VersionSet
    progressive_report: FinancialDiagnosticReport | None = None


class FinancialAuditRequest(BaseModel):
    company_id: str
    company_name: str
    period_from: str
    period_to: str
    as_of: str | None = None

    @model_validator(mode="after")
    def _validate_scope(self) -> "FinancialAuditRequest":
        if not self.company_id or not self.company_name:
            raise ValueError("financial_request_company_missing")
        if (
            len(self.period_from) != 4
            or not self.period_from.isdigit()
            or len(self.period_to) != 4
            or not self.period_to.isdigit()
        ):
            raise ValueError("financial_request_period_invalid")
        if self.period_from > self.period_to:
            raise ValueError("financial_request_period_order_invalid")
        if self.as_of:
            _parse_iso(self.as_of)
        return self


class MemoryItem(BaseModel):
    memory_id: str
    tenant_id: str
    user_id: str
    research_id: str
    session_id: str
    memory_type: str
    layer: Literal["working", "episodic", "semantic", "evidence", "summary"] = "episodic"
    content: str
    subject_refs: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    valid_from: str | None = None
    valid_to: str | None = None
    observed_at: datetime
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    status: Literal["candidate", "confirmed", "superseded", "retracted"] = "candidate"
    data_version: str


class MemoryContextRequest(BaseModel):
    tenant_id: str
    user_id: str
    research_id: str
    query: str
    subject_refs: list[str] = Field(default_factory=list)
    top_k: int = Field(default=12, ge=1, le=50)
    token_budget: int = Field(default=4000, ge=256, le=100_000)
    as_of: str | None = None


class ContextSnapshot(BaseModel):
    schema_version: str = "memory-context.v1"
    tenant_id: str
    user_id: str
    research_id: str
    query: str
    as_of: str | None = None
    token_budget: int
    estimated_tokens: int
    items: list[MemoryItem] = Field(default_factory=list)
    omitted_items: list[MemoryItem] = Field(default_factory=list)
    source_hash: str | None = None
    source_evidence_refs: list[str] = Field(default_factory=list)
    summary: str | None = None
    summary_memory_id: str | None = None
    warnings: list[str] = Field(default_factory=list)


class MemorySearchRequest(BaseModel):
    tenant_id: str
    user_id: str
    research_id: str
    query: str
    subject_refs: list[str] = Field(default_factory=list)
    memory_types: list[str] = Field(default_factory=list)
    top_k: int = Field(default=5, ge=1, le=50)
    as_of: str | None = None


class MemoryWriteRequest(BaseModel):
    item: MemoryItem
    require_evidence_for_confirmation: bool = True


class IntentPart(BaseModel):
    part_id: str
    name: str
    facets: list[str] = Field(default_factory=list)
    normalized_entities: list[str] = Field(default_factory=list)
    period_from: str | None = None
    period_to: str | None = None
    missing: list[str] = Field(default_factory=list)


class TaskSpec(BaseModel):
    task_id: str
    kind: str
    tool_name: str | None = None
    facets: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    requires: list[str] = Field(default_factory=list)
    produces: list[str] = Field(default_factory=list)
    parallel_group: str = "serial"
    parallel_safe: bool = False
    status: Literal["pending", "blocked"] = "pending"
    blocked_reason: str | None = None
    result_ref: str | None = None


class TaskPlan(BaseModel):
    schema_version: str = "task-plan.v1"
    tasks: list[TaskSpec] = Field(default_factory=list)
    waves: list[list[str]] = Field(default_factory=list)
    blocked_reasons: list[str] = Field(default_factory=list)
    fingerprint: str


class CorrectionAction(BaseModel):
    kind: Literal["retry", "clarify", "补证据", "partial", "manual_review"]
    reason: str
    attempt: int = Field(default=0, ge=0)
    task_id: str | None = None
    origin: Literal["executor", "domain", "routing", "operator"] = "executor"
    action_id: str | None = Field(default=None, min_length=1)
    details: dict[str, Any] = Field(default_factory=dict)


class CommitOutcome(BaseModel):
    status: Literal["applied", "already_applied", "rejected", "uncertain"]
    context: Any | None = None
    error: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class TaskResult(BaseModel):
    schema_version: str = "task-result.v1"
    task_id: str
    status: Literal["succeeded", "failed", "blocked"]
    output: Any | None = None
    domain_status: Literal["ok", "partial"] | None = None
    commit_state: Literal["not_attempted", "applied", "already_applied", "rejected", "uncertain"] = (
        "not_attempted"
    )
    attempts: int = Field(default=0, ge=0)
    error_code: str | None = None
    error_message: str | None = None
    blocked_reason: str | None = None
    warnings: list[str] = Field(default_factory=list)
    correction_actions: list[CorrectionAction] = Field(default_factory=list)
    plan_fingerprint: str | None = None


class ExecutionReport(BaseModel):
    schema_version: str = "execution-report.v1"
    tenant_id: str
    user_id: str
    research_id: str
    plan_fingerprint: str
    status: Literal["succeeded", "failed", "blocked"]
    domain_status: Literal["ok", "partial"] = "ok"
    results: dict[str, TaskResult] = Field(default_factory=dict)
    completed_task_ids: list[str] = Field(default_factory=list)
    failed_task_ids: list[str] = Field(default_factory=list)
    blocked_task_ids: list[str] = Field(default_factory=list)
    uncertain_task_ids: list[str] = Field(default_factory=list)
    blocked_reasons: list[str] = Field(default_factory=list)
    correction_actions: list[CorrectionAction] = Field(default_factory=list)


class GraphPathNarrative(BaseModel):
    path_id: str
    entity_ids: list[str]
    entity_names: list[str]
    edge_ids: list[str]
    edge_summaries: list[str]
    edge_holding_ratios: list[float] = Field(default_factory=list)
    indirect_holding_ratio: float
    indirect_voting_ratio: float
    depth: int
    evidence_refs: list[str] = Field(default_factory=list)


class GraphEventNarrative(BaseModel):
    event_id: str
    event_type: str
    title: str
    occurred_at: str
    disclosed_at: str
    entity_ids: list[str]
    evidence_refs: list[str] = Field(default_factory=list)


class GraphNarrativeReport(BaseModel):
    schema_version: str = "graph-narrative-report.v1"
    target_entity: str
    as_of: str
    status: Literal["ok", "partial", "uncertain", "no_data"]
    summary: str
    control_summary: str | None = None
    paths: list[GraphPathNarrative] = Field(default_factory=list)
    events: list[GraphEventNarrative] = Field(default_factory=list)
    evidence: list[GraphEvidence] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    versions: VersionSet
    generated_by: Literal["deterministic"] = "deterministic"


class CompositeResponse(BaseModel):
    schema_version: str = "composite-response.v1"
    request_id: str
    trace_id: str
    tenant_id: str
    user_id: str
    research_id: str
    status: Literal["succeeded", "partial", "blocked", "failed", "uncertain"]
    task1: dict[str, Any] = Field(default_factory=dict)
    task2: dict[str, Any] = Field(default_factory=dict)
    task3: FinancialResponse | None = None
    graph_reports: dict[str, GraphNarrativeReport] = Field(default_factory=dict)
    execution: ExecutionReport
    evidence: list[GraphEvidence | Evidence] = Field(default_factory=list)
    versions: VersionSet
    component_versions: dict[str, VersionSet] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    mock: bool = True


class Intent(BaseModel):
    name: Literal[
        "financial_query",
        "risk_analysis",
        "ownership_query",
        "event_query",
        "comprehensive_query",
        "clarification",
    ]
    normalized_entities: list[str] = Field(default_factory=list)
    period_from: str | None = None
    period_to: str | None = None
    missing: list[str] = Field(default_factory=list)
    detected_intents: list[str] = Field(default_factory=list)
    compound: bool = False
    parts: list[IntentPart] = Field(default_factory=list)


class RouteDecision(BaseModel):
    intent: str
    allowed_tools: list[str]
    requires_clarification: bool = False
    reason: str
    unavailable_tools: list[str] = Field(default_factory=list)
    task_plan: TaskPlan | None = None


class ResearchState(BaseModel):
    research_id: str
    tenant_id: str = "local"
    user_id: str = "default"
    company_ids: list[str] = Field(default_factory=list)
    period_from: str | None = None
    period_to: str | None = None
    as_of: str | None = None
    intent: Intent | None = None
    confirmed_evidence_refs: list[str] = Field(default_factory=list)
    memory_refs: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    last_route: RouteDecision | None = None
    plan: TaskPlan | None = None
    correction_history: list[CorrectionAction] = Field(default_factory=list)
    plan_version: int = 0
    updated_at: datetime
