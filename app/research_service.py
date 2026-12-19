from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Protocol, cast

from pydantic import BaseModel, Field, model_validator

from .contracts import (
    CompositeResponse,
    Entity,
    Evidence,
    ExecutionReport,
    FinancialResponse,
    GraphEvidence,
    GraphNarrativeReport,
    GraphResponse,
    OwnershipEdge,
    VersionSet,
)
from .financial_skills.l2_context import ContextProvider
from .graph import GraphProvider
from .graph_reporting import build_graph_narrative
from .memory import MemoryProvider
from .persistence import InMemoryResearchStateStore
from .task_execution_api import execute_task_plan


class ResearchStateStoreProtocol(Protocol):
    def load(self, research_id: str, tenant_id: str = "local", user_id: str = "default") -> Any: ...


class ResearchRequest(BaseModel):
    """Canonical product request; adapters supply profile-specific defaults."""

    schema_version: str = "research-request.v1"
    request_id: str = "request-unknown"
    trace_id: str = "trace-unknown"
    tenant_id: str = "local"
    user_id: str = "default"
    research_id: str = "research-unknown"
    query: str
    company: str | None = None
    company_id: str | None = None
    period_from: str | None = None
    period_to: str | None = None
    as_of: str | None = None
    token_budget: int = Field(default=4000, ge=256, le=100_000)
    output_format: str = "json"
    profile: str = "default"

    @model_validator(mode="after")
    def _normalize_company(self) -> "ResearchRequest":
        if self.company and self.company_id and self.company != self.company_id:
            raise ValueError("research_request_company_conflict")
        resolved = self.company or self.company_id
        self.company = resolved
        self.company_id = resolved
        return self


@dataclass(frozen=True)
class ResearchProviderMetadata:
    profile: str = "default"
    bundle_version: str = "unknown"
    mock: bool = False
    capabilities: frozenset[str] = frozenset()
    financial_cutoff: str | None = None
    graph_as_of: str | None = None
    component_versions: Mapping[str, VersionSet] = field(default_factory=dict)
    graph_entities: tuple[Entity, ...] = ()
    graph_edges: tuple[OwnershipEdge, ...] = ()

    @property
    def versions(self) -> VersionSet:
        return VersionSet(
            code=self.bundle_version,
            data=self.bundle_version,
            model="unconfigured",
            prompt="unconfigured",
            tools="research-service@1",
            rules="research-service@1",
        )


@dataclass(frozen=True)
class ResearchProviders:
    financial: Any
    memory: MemoryProvider
    state: ResearchStateStoreProtocol
    graph: GraphProvider | None = None
    context: ContextProvider | None = None
    metadata: ResearchProviderMetadata = field(default_factory=ResearchProviderMetadata)


def _blocked_response(
    request: ResearchRequest, providers: ResearchProviders, reason: str
) -> CompositeResponse:
    execution = ExecutionReport(
        tenant_id=request.tenant_id,
        user_id=request.user_id,
        research_id=request.research_id,
        plan_fingerprint="research-blocked",
        status="blocked",
        blocked_reasons=[reason],
    )
    return CompositeResponse(
        request_id=request.request_id,
        trace_id=request.trace_id,
        tenant_id=request.tenant_id,
        user_id=request.user_id,
        research_id=request.research_id,
        status="blocked",
        execution=execution,
        versions=providers.metadata.versions,
        warnings=[reason],
        mock=providers.metadata.mock,
    )


def _status(
    report: ExecutionReport, task3: FinancialResponse | None, task2: dict[str, GraphResponse]
) -> Literal["succeeded", "partial", "blocked", "failed", "uncertain"]:
    results = list(report.results.values())
    if report.status == "failed" or any(item.status == "failed" for item in results):
        return "failed"
    if not results or all(item.status == "blocked" for item in results):
        return "blocked"
    if any(item.status == "blocked" for item in results):
        return "partial"
    if any(response.status == "uncertain" for response in task2.values()):
        return "uncertain"
    if any(item.domain_status == "partial" for item in results):
        return "partial"
    if task3 is None and not task2:
        return "blocked"
    if task3 is None and "financial_audit" in report.results:
        return "partial"
    return "succeeded"


def _merge_evidence(
    task3: FinancialResponse | None, task2: dict[str, GraphResponse]
) -> list[Evidence | GraphEvidence]:
    merged: list[Evidence | GraphEvidence] = []
    seen: set[str] = set()
    if task3 is not None:
        for item in task3.evidence:
            key = f"financial:{item.artifact_id}"
            if key not in seen:
                seen.add(key)
                merged.append(item)
    for response in task2.values():
        for graph_evidence in cast(list[GraphEvidence], response.evidence):
            key = f"graph:{graph_evidence.evidence_id}"
            if key not in seen:
                seen.add(key)
                merged.append(graph_evidence)
    return merged


class UnifiedResearchService:
    """唯一产品级复合研究编排；不负责 HTTP、Agent runtime 或 turn history。"""

    def __init__(self, providers: ResearchProviders) -> None:
        self.providers = providers

    def execute(self, request: ResearchRequest, *, observability: Any | None = None) -> CompositeResponse:
        if not request.company or not request.period_from or not request.period_to or not request.as_of:
            return _blocked_response(request, self.providers, "research_request_missing_scope")

        report = execute_task_plan(
            request.query,
            provider=self.providers.financial,
            memory=self.providers.memory,
            state_store=cast(InMemoryResearchStateStore, self.providers.state),
            research_id=request.research_id,
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            company=request.company,
            period_from=request.period_from,
            period_to=request.period_to,
            token_budget=request.token_budget,
            session_id=request.research_id,
            graph_provider=self.providers.graph,
            as_of=request.as_of,
            observability=observability,
            context_provider=self.providers.context,
            allow_compound=True,
            enable_court_report=self.providers.context is not None,
        )

        task1: dict[str, Any] = {}
        task2: dict[str, GraphResponse] = {}
        graph_reports: dict[str, GraphNarrativeReport] = {}
        task3: FinancialResponse | None = None
        warnings: list[str] = []
        uncertainty: list[str] = []

        for task_id, result in report.results.items():
            if task_id in {"research_state", "memory_search", "memory_context", "memory_write"}:
                task1[task_id] = result.output
            elif (
                task_id in {"ownership_query", "event_query"}
                and result.output is not None
                and result.status == "succeeded"
            ):
                response = GraphResponse.model_validate(result.output)
                task2[task_id] = response
                if "graph_narrative" in self.providers.metadata.capabilities:
                    graph_reports[task_id] = build_graph_narrative(
                        response,
                        entities=self.providers.metadata.graph_entities,
                        ownership_edges=self.providers.metadata.graph_edges,
                    )
                warnings.extend(response.warnings)
                uncertainty.extend(response.uncertainty)
            elif task_id == "financial_audit" and result.output is not None and result.status == "succeeded":
                task3 = FinancialResponse.model_validate(result.output)
                warnings.extend(item["message"] for item in task3.warnings)

        component_versions = dict(self.providers.metadata.component_versions)
        if task3 is not None:
            component_versions.setdefault("task3", task3.versions)
        if task2:
            component_versions.setdefault("task2", next(iter(task2.values())).versions)
        component_versions.setdefault("task1", self.providers.metadata.versions)

        versions = self.providers.metadata.versions
        if self.providers.metadata.financial_cutoff:
            warnings.append(f"financial_cutoff:{self.providers.metadata.financial_cutoff}")
        if self.providers.metadata.graph_as_of:
            warnings.append(f"graph_as_of:{self.providers.metadata.graph_as_of}")
        warnings.extend(report.blocked_reasons)
        warnings.extend(r.error_message for r in report.results.values() if r.error_message)
        warnings.extend(warning for result in report.results.values() for warning in result.warnings)

        return CompositeResponse(
            request_id=request.request_id,
            trace_id=request.trace_id,
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            research_id=request.research_id,
            status=_status(report, task3, task2),
            task1=task1,
            task2={key: value.model_dump(mode="json") for key, value in task2.items()},
            task3=task3,
            graph_reports=graph_reports,
            execution=report,
            evidence=_merge_evidence(task3, task2),
            versions=versions,
            component_versions=component_versions,
            warnings=sorted(set(warnings)),
            uncertainty=sorted(set(uncertainty)),
            mock=self.providers.metadata.mock,
        )
