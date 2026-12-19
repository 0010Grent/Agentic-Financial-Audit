from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Literal

from .contracts import Intent, IntentPart, RouteDecision, TaskPlan, TaskSpec

TOOL_REGISTRY: dict[str, dict[str, object]] = {
    "research_state": {"parallel_safe": False, "group": "control"},
    "memory_search": {"parallel_safe": True, "group": "read_only"},
    "memory_context": {"parallel_safe": False, "group": "context_write"},
    "financial_audit": {"parallel_safe": False, "group": "financial_write"},
    "memory_write": {"parallel_safe": False, "group": "memory_write"},
    "graph_query": {"parallel_safe": True, "group": "read_only"},
    "event_timeline": {"parallel_safe": True, "group": "read_only"},
}


def plan_fingerprint(data: dict[str, object]) -> str:
    canonical = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _task(
    task_id: str,
    tool: str | None,
    depends_on: list[str],
    *,
    facets: list[str] | None = None,
    requires: list[str] | None = None,
    produces: list[str] | None = None,
    status: Literal["pending", "blocked"] = "pending",
    blocked_reason: str | None = None,
) -> TaskSpec:
    metadata = TOOL_REGISTRY.get(tool or "", {})
    return TaskSpec(
        task_id=task_id,
        kind=task_id,
        tool_name=tool,
        facets=facets or [],
        depends_on=depends_on,
        requires=requires or [],
        produces=produces or [],
        parallel_group=str(metadata.get("group", "blocked")),
        parallel_safe=bool(metadata.get("parallel_safe", False)),
        status=status,
        blocked_reason=blocked_reason,
    )


def _parts(intent: Intent) -> list[IntentPart]:
    if intent.parts:
        return intent.parts
    names = intent.detected_intents or ([intent.name] if intent.name != "clarification" else [])
    return [
        IntentPart(
            part_id=f"i{index}",
            name=name,
            normalized_entities=intent.normalized_entities,
            period_from=intent.period_from,
            period_to=intent.period_to,
            missing=intent.missing,
        )
        for index, name in enumerate(names)
    ]


def build_task_plan(intent: Intent, route: RouteDecision | None = None) -> TaskPlan:
    parts = _parts(intent)
    tasks: list[TaskSpec] = [_task("research_state", "research_state", [])]
    blocked: list[str] = []
    names = {part.name for part in parts}
    missing_company = "company" in (intent.missing or [])
    missing_period = "period" in (intent.missing or [])
    if intent.name == "clarification" and not names and not intent.missing:
        blocked.append("clarification_required")
    else:
        if "comprehensive_query" in names:
            # 投资决策类含糊问法：一次性拉通穿透 + 排雷 + 事件，与前端"综合分析"保持一致
            reason = "missing:company" if missing_company else None
            tasks.append(
                _task(
                    "ownership_query",
                    "graph_query",
                    ["research_state"],
                    status="blocked" if reason else "pending",
                    blocked_reason=reason,
                )
            )
            tasks.append(
                _task(
                    "event_query",
                    "event_timeline",
                    ["research_state"],
                    status="blocked" if reason else "pending",
                    blocked_reason=reason,
                )
            )
            tasks.append(
                _task(
                    "financial_audit",
                    "financial_audit",
                    ["research_state"],
                    status="blocked" if reason else "pending",
                    blocked_reason=reason,
                )
            )
            if reason:
                blocked.append("comprehensive_query:missing:company")
        if "ownership_query" in names and "comprehensive_query" not in names:
            reason = "missing:company" if missing_company else None
            tasks.append(
                _task(
                    "ownership_query",
                    "graph_query",
                    ["research_state"],
                    status="blocked" if reason else "pending",
                    blocked_reason=reason,
                )
            )
            if reason:
                blocked.append("ownership_query:missing:company")
        if "event_query" in names:
            reason = "missing:company" if missing_company else None
            tasks.append(
                _task(
                    "event_query",
                    "event_timeline",
                    ["research_state"],
                    status="blocked" if reason else "pending",
                    blocked_reason=reason,
                )
            )
            if reason:
                blocked.append("event_query:missing:company")
        financial_names = names.intersection({"financial_query", "risk_analysis"})
        if financial_names:
            fin_blocked = missing_company or missing_period
            facets = sorted(financial_names)
            if fin_blocked:
                tasks.append(
                    _task(
                        "financial_audit",
                        "financial_audit",
                        ["research_state"],
                        facets=facets,
                        status="blocked",
                        blocked_reason="missing:company_period",
                    )
                )
                blocked.append("financial_audit:missing:company_period")
            else:
                tasks.append(
                    _task(
                        "memory_search",
                        "memory_search",
                        ["research_state"],
                        facets=facets,
                        requires=["query"],
                        produces=["memory_refs"],
                    )
                )
                tasks.append(
                    _task(
                        "memory_context",
                        "memory_context",
                        ["memory_search"],
                        facets=facets,
                        requires=["query", "token_budget"],
                        produces=["context_snapshot"],
                    )
                )
                tasks.append(
                    _task(
                        "financial_audit",
                        "financial_audit",
                        ["memory_context"],
                        facets=facets,
                        requires=["company", "period"],
                        produces=["financial_response", "evidence", "calculations", "risk_signals"],
                    )
                )
                if "risk_analysis" in names:
                    tasks.append(
                        _task(
                            "memory_write",
                            "memory_write",
                            ["financial_audit"],
                            facets=["risk_analysis"],
                            requires=["memory_item"],
                            produces=["memory_id"],
                        )
                    )
    raw = {"tasks": [task.model_dump(mode="json") for task in tasks], "blocked_reasons": sorted(set(blocked))}
    plan = TaskPlan(
        tasks=tasks, waves=[], blocked_reasons=sorted(set(blocked)), fingerprint=plan_fingerprint(raw)
    )
    plan.waves = plan_waves(plan)
    return plan


def plan_waves(plan: TaskPlan) -> list[list[str]]:
    task_map = {task.task_id: task for task in plan.tasks}
    indegree = {task.task_id: len([dep for dep in task.depends_on if dep in task_map]) for task in plan.tasks}
    dependents: dict[str, list[str]] = defaultdict(list)
    for task in plan.tasks:
        for dependency in task.depends_on:
            if dependency in task_map:
                dependents[dependency].append(task.task_id)
    waves: list[list[str]] = []
    ready = sorted(task_id for task_id, degree in indegree.items() if degree == 0)
    visited: set[str] = set()
    while ready:
        wave = sorted(ready)
        waves.append(wave)
        ready = []
        for task_id in wave:
            visited.add(task_id)
            for dependent in sorted(dependents[task_id]):
                indegree[dependent] -= 1
                if indegree[dependent] == 0:
                    ready.append(dependent)
    if len(visited) != len(task_map):
        raise ValueError("task_plan_cycle")
    return waves


def ready_tasks(plan: TaskPlan, completed_task_ids: set[str]) -> list[TaskSpec]:
    return [
        task
        for task in plan.tasks
        if task.status == "pending"
        and task.task_id not in completed_task_ids
        and set(task.depends_on).issubset(completed_task_ids)
    ]
