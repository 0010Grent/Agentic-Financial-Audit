from __future__ import annotations

import json
from typing import Any, Literal, Mapping, cast

from .context import LongContextManager
from .contracts import (
    ContextSnapshot,
    FinancialAuditRequest,
    GraphQuery,
    MemoryContextRequest,
    MemoryItem,
    MemorySearchRequest,
    MemoryWriteRequest,
    ResearchState,
    TaskResult,
    TaskSpec,
)
from .financial_audit import run_financial_audit_with_recovery
from .financial_csv import ControlledCsvProvider
from .graph import GraphProvider
from .memory import MemoryProvider
from .persistence import InMemoryResearchStateStore
from .routing import recognize_intent, route_intent
from .state import merge_route, validate_state_scope
from .task_executor import (
    CommitIntent,
    ExecutionContext,
    HandlerOutcome,
    HandlerRegistry,
    HandlerSpec,
    RecoveryPolicy,
    TaskExecutor,
)

TaskStatus = Literal["succeeded", "failed", "blocked"]
DomainStatus = Literal["ok", "partial"]


def _result(
    task_id: str,
    status: TaskStatus,
    *,
    output: Any = None,
    domain_status: DomainStatus | None = None,
    **kwargs: Any,
) -> TaskResult:
    return TaskResult(task_id=task_id, status=status, output=output, domain_status=domain_status, **kwargs)


def build_task_handler_registry(
    provider: ControlledCsvProvider,
    memory: MemoryProvider,
    state_store: InMemoryResearchStateStore,
    context_manager: LongContextManager,
    graph_provider: GraphProvider | None = None,
    context_provider: Any | None = None,
    allow_compound: bool = False,
    enable_court_report: bool = False,
) -> HandlerRegistry:
    def research_state_handler(
        task: TaskSpec, ctx: ExecutionContext, results: Mapping[str, TaskResult]
    ) -> HandlerOutcome:
        state = state_store.load(ctx.research_id, ctx.tenant_id, ctx.user_id)
        explicit_company = ctx.inputs.get("company")
        explicit_period_from = ctx.inputs.get("period_from")
        explicit_period_to = ctx.inputs.get("period_to")
        scoped_entities = list(
            dict.fromkeys([*state.company_ids, *([str(explicit_company)] if explicit_company else [])])
        )
        intent = recognize_intent(
            ctx.query,
            scoped_entities,
            str(explicit_period_from) if explicit_period_from else state.period_from,
            str(explicit_period_to) if explicit_period_to else state.period_to,
        )
        route = route_intent(
            intent, as_of=ctx.as_of, graph_provider=graph_provider, allow_compound=allow_compound
        )
        candidate = merge_route(state, intent, route)
        next_context = ExecutionContext(
            ctx.tenant_id,
            ctx.user_id,
            ctx.research_id,
            ctx.query,
            candidate,
            intent,
            route,
            ctx.plan_fingerprint,
            ctx.inputs,
            ctx.as_of or candidate.as_of,
        )
        return HandlerOutcome(
            _result(
                task.task_id,
                "succeeded",
                output={
                    "intent": intent.model_dump(mode="json"),
                    "route": route.model_dump(mode="json"),
                    "plan_version": candidate.plan_version,
                },
            ),
            commits=(CommitIntent("save_research_state", {"state": candidate}),),
            next_context=next_context,
        )

    def memory_search_handler(
        task: TaskSpec, ctx: ExecutionContext, results: Mapping[str, TaskResult]
    ) -> HandlerOutcome:
        if ctx.route is None or task.tool_name not in ctx.route.allowed_tools:
            return HandlerOutcome(
                _result(
                    task.task_id, "blocked", error_code="tool_not_allowed", blocked_reason="tool_not_allowed"
                )
            )
        request = MemorySearchRequest(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            research_id=ctx.research_id,
            query=ctx.query,
            as_of=ctx.as_of or ctx.state_snapshot.as_of,
        )
        items = memory.search(request)
        return HandlerOutcome(
            _result(task.task_id, "succeeded", output=[item.model_dump(mode="json") for item in items])
        )

    def memory_context_handler(
        task: TaskSpec, ctx: ExecutionContext, results: Mapping[str, TaskResult]
    ) -> HandlerOutcome:
        if ctx.route is None or task.tool_name not in ctx.route.allowed_tools:
            return HandlerOutcome(
                _result(
                    task.task_id, "blocked", error_code="tool_not_allowed", blocked_reason="tool_not_allowed"
                )
            )
        snapshot = context_manager.hydrate(
            MemoryContextRequest(
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                research_id=ctx.research_id,
                query=ctx.query,
                token_budget=int(cast(int, ctx.inputs.get("token_budget", 4000))),
                as_of=ctx.as_of or ctx.state_snapshot.as_of,
            )
        )
        commits = (
            (
                CommitIntent(
                    "persist_context_summary",
                    {"snapshot": snapshot, "session_id": str(ctx.inputs.get("session_id", ctx.research_id))},
                ),
            )
            if snapshot.summary
            else ()
        )
        return HandlerOutcome(
            _result(
                task.task_id,
                "succeeded",
                output=snapshot.model_dump(mode="json"),
                domain_status="partial" if snapshot.warnings else "ok",
            ),
            commits=commits,
        )

    def financial_handler(
        task: TaskSpec, ctx: ExecutionContext, results: Mapping[str, TaskResult]
    ) -> HandlerOutcome:
        company = str(ctx.inputs.get("company", ""))
        period_from = str(ctx.inputs.get("period_from", ""))
        period_to = str(ctx.inputs.get("period_to", ""))
        if not company or not period_from or not period_to:
            return HandlerOutcome(
                _result(
                    task.task_id,
                    "blocked",
                    error_code="missing_input",
                    blocked_reason="missing_input:company_period",
                )
            )
        recovered = run_financial_audit_with_recovery(
            FinancialAuditRequest(
                company_id=company,
                company_name=company,
                period_from=period_from,
                period_to=period_to,
                as_of=ctx.as_of,
            ),
            provider,
            request_id=f"audit-{ctx.research_id}-executor",
            trace_id=f"trace-{ctx.research_id}-executor",
            context_provider=context_provider,
            enable_court_report=enable_court_report,
        )
        if recovered.response is None:
            return HandlerOutcome(
                _result(
                    task.task_id,
                    "failed",
                    output={
                        "schema_version": "tool-result.v1",
                        "status": "partial",
                        "error": "financial_audit_failed",
                        "attempts": recovered.attempts,
                        "warnings": [recovered.error] if recovered.error else [],
                    },
                    attempts=recovered.attempts,
                    error_code="financial_audit_failed",
                    error_message=recovered.error,
                    correction_actions=recovered.actions,
                )
            )
        return HandlerOutcome(
            _result(
                task.task_id,
                "succeeded",
                output=json.loads(recovered.response.model_dump_json()),
                domain_status="ok",
                attempts=recovered.attempts,
                correction_actions=recovered.actions,
            )
        )

    def graph_handler(
        task: TaskSpec, ctx: ExecutionContext, results: Mapping[str, TaskResult]
    ) -> HandlerOutcome:
        company = str(ctx.inputs.get("company", ""))
        if not company:
            return HandlerOutcome(
                _result(
                    task.task_id,
                    "blocked",
                    error_code="missing_input",
                    blocked_reason="missing_input:company",
                )
            )
        if graph_provider is None or not ctx.as_of:
            return HandlerOutcome(
                _result(
                    task.task_id,
                    "blocked",
                    error_code="graph_provider_invalid",
                    blocked_reason="graph_provider_invalid",
                )
            )
        response = graph_provider.execute(
            GraphQuery(
                target_entity=company,
                query_type="events" if task.task_id == "event_query" else "ownership",
                as_of=ctx.as_of,
                include_related_events=task.task_id == "event_query",
                tenant_id=ctx.tenant_id,
                user_id=ctx.user_id,
                research_id=ctx.research_id,
            )
        )
        return HandlerOutcome(
            _result(task.task_id, "succeeded", output=response.model_dump(mode="json"), domain_status="ok")
        )

    def memory_write_handler(
        task: TaskSpec, ctx: ExecutionContext, results: Mapping[str, TaskResult]
    ) -> HandlerOutcome:
        raw = ctx.inputs.get("memory_item")
        if raw is None:
            # 写内存是可选步骤：无待写入条目时视为 no-op 成功，不应拖累整体状态。
            return HandlerOutcome(
                _result(task.task_id, "succeeded", output={"memory_id": None, "skipped": True})
            )
        item = raw if isinstance(raw, MemoryItem) else MemoryItem.model_validate(raw)
        validate_state_scope(ctx.state_snapshot, item.research_id, item.tenant_id, item.user_id)
        return HandlerOutcome(
            _result(task.task_id, "succeeded", output={"memory_id": item.memory_id}),
            commits=(CommitIntent("write_memory", {"item": item}),),
        )

    return HandlerRegistry(
        [
            HandlerSpec(
                "research_state", research_state_handler, False, "control", frozenset({"save_research_state"})
            ),
            HandlerSpec("memory_search", memory_search_handler, True, "read_only"),
            HandlerSpec(
                "memory_context",
                memory_context_handler,
                False,
                "context_write",
                frozenset({"persist_context_summary"}),
            ),
            HandlerSpec(
                "financial_audit",
                financial_handler,
                False,
                "financial_write",
                recovery_policy=RecoveryPolicy(owner="domain", max_attempts=2),
            ),
            HandlerSpec(
                "memory_write", memory_write_handler, False, "memory_write", frozenset({"write_memory"})
            ),
            HandlerSpec(
                "graph_query",
                graph_handler,
                True,
                "read_only",
                recovery_policy=RecoveryPolicy(owner="domain", max_attempts=2),
            ),
            HandlerSpec(
                "event_timeline",
                graph_handler,
                True,
                "read_only",
                recovery_policy=RecoveryPolicy(owner="domain", max_attempts=2),
            ),
        ]
    )


def execute_task_plan(
    query: str,
    provider: ControlledCsvProvider,
    memory: MemoryProvider,
    state_store: InMemoryResearchStateStore,
    *,
    research_id: str = "default",
    tenant_id: str = "local",
    user_id: str = "default",
    company: str | None = None,
    period_from: str | None = None,
    period_to: str | None = None,
    token_budget: int = 4000,
    session_id: str | None = None,
    graph_provider: GraphProvider | None = None,
    context_provider: Any | None = None,
    as_of: str | None = None,
    observability: Any | None = None,
    allow_compound: bool = False,
    enable_court_report: bool = False,
    case_id: str | None = None,
    iteration_id: str | None = None,
):
    state = state_store.load(research_id, tenant_id, user_id)
    scoped_entities = list(dict.fromkeys([*state.company_ids, *([company] if company else [])]))
    intent = recognize_intent(
        query, scoped_entities, period_from or state.period_from, period_to or state.period_to
    )
    route = route_intent(intent, as_of=as_of, graph_provider=graph_provider, allow_compound=allow_compound)
    state = merge_route(state, intent, route)
    if route.task_plan is None:
        raise ValueError("task_plan_missing")
    context = ExecutionContext(
        tenant_id,
        user_id,
        research_id,
        query,
        state,
        intent,
        route,
        route.task_plan.fingerprint,
        {
            "company": company or (intent.normalized_entities[0] if intent.normalized_entities else ""),
            "period_from": period_from or intent.period_from or "",
            "period_to": period_to or intent.period_to or "",
            "token_budget": token_budget,
            "session_id": session_id or research_id,
        },
        as_of or state.as_of,
    )
    manager = LongContextManager(memory)
    registry = build_task_handler_registry(
        provider,
        memory,
        state_store,
        manager,
        graph_provider=graph_provider,
        context_provider=context_provider,
        allow_compound=allow_compound,
        enable_court_report=enable_court_report,
    )

    def save_state(commit: CommitIntent, ctx: ExecutionContext) -> ExecutionContext:
        saved = state_store.save(cast(ResearchState, commit.payload["state"]))
        return ExecutionContext(
            ctx.tenant_id,
            ctx.user_id,
            ctx.research_id,
            ctx.query,
            saved,
            saved.intent,
            saved.last_route,
            ctx.plan_fingerprint,
            ctx.inputs,
            ctx.as_of or saved.as_of,
        )

    def write_memory(commit: CommitIntent, ctx: ExecutionContext) -> None:
        memory.add(MemoryWriteRequest(item=cast(MemoryItem, commit.payload["item"])))
        return None

    def persist_summary(commit: CommitIntent, ctx: ExecutionContext) -> None:
        manager.persist_summary(
            cast(ContextSnapshot, commit.payload["snapshot"]), cast(str, commit.payload["session_id"])
        )
        return None

    executor = TaskExecutor(
        registry,
        {
            "save_research_state": save_state,
            "write_memory": write_memory,
            "persist_context_summary": persist_summary,
        },
    )
    metadata: dict[str, Any] = {
        "case_id": case_id,
        "iteration_id": iteration_id,
        "research_id": research_id,
        "intent": intent.name,
        "route": route.intent,
    }
    if observability is not None:
        with observability.case(metadata) as trace:
            trace.event(
                "route.decided",
                {
                    "intent": intent.name,
                    "route": route.intent,
                    "compound": bool(intent.compound),
                    "allowed_tools": list(route.allowed_tools),
                },
            )
            trace.event(
                "run.started",
                {
                    "research_id": research_id,
                    "fingerprint": route.task_plan.fingerprint if route.task_plan else "",
                },
            )
            executor.observability = trace
            report = executor.execute(route.task_plan, context)
    else:
        report = executor.execute(route.task_plan, context)
    if report.correction_actions:
        state_store.append_correction_actions(research_id, report.correction_actions, tenant_id, user_id)
    return report
