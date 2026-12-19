from __future__ import annotations

import json
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from .context import LongContextManager
from .contracts import (
    FinancialAuditRequest,
    GraphQuery,
    MemoryContextRequest,
    MemoryItem,
    MemorySearchRequest,
    MemoryWriteRequest,
)
from .financial_audit import run_financial_audit_with_recovery
from .research_service import ResearchProviders
from .routing import recognize_intent, route_intent
from .state import merge_route, validate_state_scope


class FinancialAuditArgs(BaseModel):
    company: str = Field(description="Synthetic company, use 合成公司 A")
    period_from: str = Field(description="Inclusive report year")
    period_to: str = Field(description="Inclusive report year")
    research_id: str = Field(default="default", description="Scoped research state id")
    tenant_id: str = Field(default="local")
    user_id: str = Field(default="default")


class MemorySearchArgs(BaseModel):
    tenant_id: str
    user_id: str
    research_id: str
    query: str
    subject_refs: list[str] = Field(default_factory=list)
    as_of: str | None = None


class MemoryWriteArgs(BaseModel):
    item: dict[str, Any]


class MemoryContextArgs(BaseModel):
    tenant_id: str
    user_id: str
    research_id: str
    query: str
    subject_refs: list[str] = Field(default_factory=list)
    top_k: int = Field(default=12, ge=1, le=50)
    token_budget: int = Field(default=4000, ge=256, le=100_000)
    as_of: str | None = None


class ResearchStateArgs(BaseModel):
    research_id: str = "default"
    tenant_id: str = "local"
    user_id: str = "default"
    query: str = ""


class GraphQueryArgs(BaseModel):
    company: str = Field(description="Synthetic company, use 合成公司 A")
    as_of: str | None = Field(
        default=None, description="Optional snapshot date (YYYY-MM-DD); defaults to the configured cutoff"
    )
    max_depth: int = Field(default=10, ge=1, le=20, description="Maximum ownership chain depth")
    include_events: bool = Field(
        default=True, description="Whether to include the event timeline in the response"
    )
    research_id: str = Field(default="default")
    tenant_id: str = Field(default="local")
    user_id: str = Field(default="default")


class EventTimelineArgs(BaseModel):
    company: str = Field(description="Synthetic company, use 合成公司 A")
    as_of: str | None = Field(
        default=None, description="Optional snapshot date (YYYY-MM-DD); defaults to the configured cutoff"
    )
    research_id: str = Field(default="default")
    tenant_id: str = Field(default="local")
    user_id: str = Field(default="default")


class AgentRuntime:
    def __init__(self, graph: Any, stack: ExitStack, checkpoint_path: str) -> None:
        self.graph = graph
        self._stack = stack
        self.checkpoint_path = checkpoint_path

    def invoke(self, *args: Any, **kwargs: Any) -> Any:
        return self.graph.invoke(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.graph, name)

    def close(self) -> None:
        self._stack.close()

    def __enter__(self) -> "AgentRuntime":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def checkpoint_thread_id(tenant_id: str, user_id: str, research_id: str) -> str:
    for value in (tenant_id, user_id, research_id):
        if ":" in value:
            raise ValueError("checkpoint_scope_id_contains_colon")
    return f"{tenant_id}:{user_id}:{research_id}"


def build_agent(
    providers: ResearchProviders,
    as_of: str,
    model: str,
    summary_model: Any | None = None,
    checkpoint_path: str | Path | None = None,
) -> AgentRuntime:
    try:
        from deepagents import (
            GeneralPurposeSubagentProfile,
            HarnessProfile,
            create_deep_agent,
            register_harness_profile,
        )
        from langchain_core.tools import StructuredTool
        from langgraph.checkpoint.sqlite import SqliteSaver
    except ImportError as exc:
        raise RuntimeError("agent_runtime_dependencies_missing: pip install .[agent]") from exc

    memory = providers.memory
    state_store = providers.state
    provider = providers.financial
    graph_provider = providers.graph
    context_manager = LongContextManager(memory, summary_model=summary_model)

    def snapshot_date(requested: str | None) -> str:
        if requested and requested != as_of:
            raise ValueError("request_outside_snapshot")
        return as_of

    def allowed(research_id: str, tool_name: str, tenant_id: str = "local", user_id: str = "default") -> None:
        state = state_store.load(research_id, tenant_id, user_id)
        validate_state_scope(state, research_id, tenant_id, user_id)
        if state.last_route is None:
            raise ValueError("route_required")
        if state.last_route.requires_clarification or tool_name not in state.last_route.allowed_tools:
            raise ValueError(f"tool_not_allowed:{tool_name}")

    def financial_audit_impl(
        company: str,
        period_from: str,
        period_to: str,
        research_id: str = "default",
        tenant_id: str = "local",
        user_id: str = "default",
    ) -> str:
        """Run deterministic financial audit for an allowlisted company and report years. Never accepts paths, SQL, Cypher, or code."""
        allowed(research_id, "financial_audit", tenant_id, user_id)
        request = FinancialAuditRequest(
            company_id=company,
            company_name=company,
            period_from=period_from,
            period_to=period_to,
            as_of=as_of,
        )
        recovered = run_financial_audit_with_recovery(
            request,
            provider,
            request_id=f"audit-{research_id}",
            trace_id=f"trace-{research_id}",
            context_provider=providers.context,
            enable_court_report=providers.context is not None,
        )
        if recovered.actions:
            state_store.append_correction_actions(research_id, recovered.actions, tenant_id, user_id)
        if recovered.response is not None:
            return recovered.response.model_dump_json()
        state = state_store.load(research_id, tenant_id, user_id)
        return json.dumps(
            {
                "schema_version": "tool-result.v1",
                "status": "failed",
                "error": "financial_audit_failed",
                "attempts": recovered.attempts,
                "correction_history": [entry.model_dump(mode="json") for entry in state.correction_history],
                "warnings": [
                    {"code": "correction_exhausted", "message": recovered.error or "financial_audit_failed"}
                ],
            },
            ensure_ascii=False,
        )

    def memory_search_impl(
        tenant_id: str,
        user_id: str,
        research_id: str,
        query: str,
        subject_refs: list[str] | None = None,
        as_of: str | None = None,
    ) -> str:
        """Search scoped long-term research memory; retracted and superseded entries are excluded."""
        allowed(research_id, "memory_search", tenant_id, user_id)
        state_store.load(research_id, tenant_id, user_id)
        request = MemorySearchRequest(
            tenant_id=tenant_id,
            user_id=user_id,
            research_id=research_id,
            query=query,
            subject_refs=subject_refs or [],
            as_of=snapshot_date(as_of),
        )
        return memory.search_tool(request)

    def memory_write_impl(item: dict[str, Any]) -> str:
        """Write one candidate or Evidence-backed confirmed memory item as a structured object."""
        parsed = MemoryItem.model_validate(item)
        state_store.load(parsed.research_id, parsed.tenant_id, parsed.user_id)
        allowed(parsed.research_id, "memory_write", parsed.tenant_id, parsed.user_id)
        return memory.write_tool(MemoryWriteRequest(item=parsed))

    def memory_context_impl(
        tenant_id: str,
        user_id: str,
        research_id: str,
        query: str,
        subject_refs: list[str] | None = None,
        top_k: int = 12,
        token_budget: int = 4000,
        as_of: str | None = None,
    ) -> str:
        """Hydrate bounded research context and optionally summarize overflow."""
        allowed(research_id, "memory_context", tenant_id, user_id)
        state_store.load(research_id, tenant_id, user_id)
        snapshot = context_manager.hydrate(
            MemoryContextRequest(
                tenant_id=tenant_id,
                user_id=user_id,
                research_id=research_id,
                query=query,
                subject_refs=subject_refs or [],
                top_k=top_k,
                token_budget=token_budget,
                as_of=snapshot_date(as_of),
            )
        )
        if snapshot.summary:
            context_manager.persist_summary(snapshot, session_id=research_id)
        return snapshot.model_dump_json()

    def research_state_impl(
        research_id: str = "default", tenant_id: str = "local", user_id: str = "default", query: str = ""
    ) -> str:
        """Recover and update scoped research state; route policy is computed before domain tools."""
        state = state_store.load(research_id, tenant_id, user_id)
        if query:
            intent = recognize_intent(query, state.company_ids, state.period_from, state.period_to)
            state = merge_route(
                state,
                intent,
                route_intent(intent, as_of=as_of, graph_provider=graph_provider, allow_compound=True),
            )
            state = state_store.save(state)
        return state.model_dump_json()

    def graph_query_impl(
        company: str,
        as_of: str | None = None,
        max_depth: int = 10,
        include_events: bool = True,
        research_id: str = "default",
        tenant_id: str = "local",
        user_id: str = "default",
    ) -> str:
        """Run multi-hop shareholder ownership penetration for the synthetic company with per-hop evidence refs."""
        allowed(research_id, "graph_query", tenant_id, user_id)
        if graph_provider is None:
            raise ValueError("graph_provider_invalid")
        return graph_provider.execute(
            GraphQuery(
                target_entity=company,
                query_type="combined" if include_events else "ownership",
                as_of=snapshot_date(as_of),
                max_depth=max_depth,
                include_related_events=include_events,
            )
        ).model_dump_json()

    def event_timeline_impl(
        company: str,
        as_of: str | None = None,
        research_id: str = "default",
        tenant_id: str = "local",
        user_id: str = "default",
    ) -> str:
        """Return chronologically ordered disclosure events (regulatory, pledge, penalty) for an allowlisted company, strictly monotonic by date."""
        allowed(research_id, "event_timeline", tenant_id, user_id)
        if graph_provider is None:
            raise ValueError("graph_provider_invalid")
        return graph_provider.execute(
            GraphQuery(
                target_entity=company,
                query_type="events",
                as_of=snapshot_date(as_of),
                include_related_events=True,
            )
        ).model_dump_json()

    tools = [
        StructuredTool.from_function(
            financial_audit_impl,
            name="financial_audit",
            description=financial_audit_impl.__doc__,
            args_schema=FinancialAuditArgs,
        ),
        StructuredTool.from_function(
            memory_search_impl,
            name="memory_search",
            description=memory_search_impl.__doc__,
            args_schema=MemorySearchArgs,
        ),
        StructuredTool.from_function(
            memory_write_impl,
            name="memory_write",
            description=memory_write_impl.__doc__,
            args_schema=MemoryWriteArgs,
        ),
        StructuredTool.from_function(
            memory_context_impl,
            name="memory_context",
            description=memory_context_impl.__doc__,
            args_schema=MemoryContextArgs,
        ),
        StructuredTool.from_function(
            research_state_impl,
            name="research_state",
            description=research_state_impl.__doc__,
            args_schema=ResearchStateArgs,
        ),
        StructuredTool.from_function(
            graph_query_impl,
            name="graph_query",
            description=graph_query_impl.__doc__,
            args_schema=GraphQueryArgs,
        ),
        StructuredTool.from_function(
            event_timeline_impl,
            name="event_timeline",
            description=event_timeline_impl.__doc__,
            args_schema=EventTimelineArgs,
        ),
    ]
    register_harness_profile(
        "anthropic",
        HarnessProfile(
            excluded_tools=frozenset(
                {"ls", "read_file", "write_file", "edit_file", "glob", "grep", "execute", "task"}
            ),
            general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
        ),
    )
    checkpoint_file = str(checkpoint_path or ":memory:")
    stack = ExitStack()
    saver = stack.enter_context(SqliteSaver.from_conn_string(checkpoint_file))
    saver.setup()
    graph = create_deep_agent(
        model=model,
        tools=tools,
        system_prompt="Use research_state before domain tools. Follow the structured route policy and only call allowed typed tools. Never use arbitrary filesystem, shell, SQL, Cypher, or code execution.",
        checkpointer=saver,
        name="financial-research-control-plane",
    )
    return AgentRuntime(graph, stack, checkpoint_file)


def run_agent_turn(
    agent: Any, query: str, research_id: str = "default", tenant_id: str = "local", user_id: str = "default"
) -> Any:
    """Invoke one graph turn using the scoped checkpoint thread."""
    return agent.invoke(
        {"messages": [{"role": "user", "content": query}]},
        config={"configurable": {"thread_id": checkpoint_thread_id(tenant_id, user_id, research_id)}},
    )
