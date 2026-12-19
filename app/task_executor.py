from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Mapping

from .contracts import (
    CommitOutcome,
    CorrectionAction,
    ExecutionReport,
    Intent,
    ResearchState,
    RouteDecision,
    TaskPlan,
    TaskResult,
    TaskSpec,
)
from .routing_plan import TOOL_REGISTRY, plan_fingerprint, plan_waves


@dataclass(frozen=True)
class ExecutionContext:
    tenant_id: str
    user_id: str
    research_id: str
    query: str
    state_snapshot: ResearchState
    intent: Intent | None
    route: RouteDecision | None
    plan_fingerprint: str
    inputs: Mapping[str, object] = field(default_factory=dict)
    as_of: str | None = None
    allow_compound: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "state_snapshot", copy.deepcopy(self.state_snapshot))
        object.__setattr__(self, "inputs", copy.deepcopy(dict(self.inputs)))


@dataclass(frozen=True)
class CommitIntent:
    kind: str
    payload: Mapping[str, object] = field(default_factory=dict)
    commit_id: str | None = None


@dataclass(frozen=True)
class HandlerOutcome:
    result: TaskResult
    commits: tuple[CommitIntent, ...] = ()
    next_context: ExecutionContext | None = None


Handler = Callable[[TaskSpec, ExecutionContext, Mapping[str, TaskResult]], HandlerOutcome]


@dataclass(frozen=True)
class RecoveryPolicy:
    owner: Literal["none", "executor", "domain"] = "none"
    max_attempts: int = 1
    retryable_error_codes: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("recovery_max_attempts_invalid")
        if self.owner == "none" and self.max_attempts != 1:
            raise ValueError("recovery_none_requires_one_attempt")


@dataclass(frozen=True)
class HandlerSpec:
    tool_name: str
    handler: Handler
    parallel_safe: bool
    parallel_group: str
    allowed_commit_kinds: frozenset[str] = frozenset()
    recovery_policy: RecoveryPolicy = field(default_factory=RecoveryPolicy)


class HandlerRegistry:
    def __init__(self, specs: list[HandlerSpec] | None = None) -> None:
        self._specs: dict[str, HandlerSpec] = {}
        for spec in specs or []:
            self.register(spec)

    def register(self, spec: HandlerSpec) -> None:
        if spec.tool_name in self._specs:
            raise ValueError(f"duplicate_handler:{spec.tool_name}")
        self._specs[spec.tool_name] = spec

    def get(self, tool_name: str | None) -> HandlerSpec | None:
        return self._specs.get(tool_name or "")

    def validate_task(self, task: TaskSpec) -> None:
        if task.status == "blocked":
            return
        spec = self.get(task.tool_name)
        if spec is None:
            raise ValueError(f"unknown_handler:{task.tool_name}")
        registry = TOOL_REGISTRY.get(task.tool_name or "")
        if registry is None:
            raise ValueError(f"unknown_tool_registry:{task.tool_name}")
        if (
            bool(registry.get("parallel_safe", False)) != spec.parallel_safe
            or str(registry.get("group", "")) != spec.parallel_group
        ):
            raise ValueError(f"handler_metadata_mismatch:{task.tool_name}")
        if task.parallel_safe != spec.parallel_safe or task.parallel_group != spec.parallel_group:
            raise ValueError(f"task_metadata_mismatch:{task.task_id}")


class TaskExecutor:
    def __init__(
        self,
        registry: HandlerRegistry,
        committers: Mapping[str, Callable[[CommitIntent, ExecutionContext], ExecutionContext | None]]
        | None = None,
        observability: Any | None = None,
    ) -> None:
        self.registry = registry
        self.committers = dict(committers or {})
        self.observability = observability

    def _emit(self, event: str, **metadata: Any) -> None:
        if self.observability is not None:
            self.observability.event(event, metadata)

    def validate(self, plan: TaskPlan) -> None:
        task_ids = [task.task_id for task in plan.tasks]
        if len(task_ids) != len(set(task_ids)):
            raise ValueError("duplicate_task_id")
        task_map = set(task_ids)
        for task in plan.tasks:
            unknown = set(task.depends_on) - task_map
            if unknown:
                raise ValueError(f"unknown_dependency:{task.task_id}:{sorted(unknown)[0]}")
            self.registry.validate_task(task)
        expected_waves = plan_waves(plan)
        if expected_waves != plan.waves:
            raise ValueError("task_plan_waves_mismatch")
        raw = {
            "tasks": [task.model_dump(mode="json") for task in plan.tasks],
            "blocked_reasons": sorted(set(plan.blocked_reasons)),
        }
        if plan_fingerprint(raw) != plan.fingerprint:
            raise ValueError("task_plan_fingerprint_mismatch")
        for wave in plan.waves:
            if len(wave) != len(set(wave)):
                raise ValueError("duplicate_wave_task_id")

    @staticmethod
    def _action_id(plan_fingerprint_value: str, action: CorrectionAction) -> str:
        canonical = json.dumps(
            {
                "plan_fingerprint": plan_fingerprint_value,
                "task_id": action.task_id,
                "kind": action.kind,
                "attempt": action.attempt,
                "origin": action.origin,
                "reason": action.reason,
                "details": action.details,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return "correction-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]

    def _normalize_actions(
        self, actions: list[CorrectionAction], task: TaskSpec, context: ExecutionContext
    ) -> list[CorrectionAction]:
        normalized: list[CorrectionAction] = []
        seen: set[str] = set()
        for action in actions:
            enriched = action.model_copy(update={"task_id": task.task_id})
            action_id = enriched.action_id or self._action_id(context.plan_fingerprint, enriched)
            enriched = enriched.model_copy(update={"action_id": action_id})
            if action_id in seen:
                continue
            seen.add(action_id)
            normalized.append(enriched)
        return normalized

    async def _run_handler(
        self, task: TaskSpec, context: ExecutionContext, results: Mapping[str, TaskResult]
    ) -> HandlerOutcome:
        spec = self.registry.get(task.tool_name)
        self._emit(
            "task.started",
            task_id=task.task_id,
            tool_name=task.tool_name or "",
            parallel_group=task.parallel_group,
        )
        if spec is None:
            result = TaskResult(
                task_id=task.task_id,
                status="failed",
                attempts=0,
                error_code="unknown_handler",
                error_message=str(task.tool_name),
                plan_fingerprint=context.plan_fingerprint,
            )
            self._emit(
                "task.finished",
                task_id=task.task_id,
                tool_name=task.tool_name or "",
                status="failed",
                error_code="unknown_handler",
            )
            return HandlerOutcome(result)
        if spec is None:
            action = CorrectionAction(kind="manual_review", reason="unknown_handler", task_id=task.task_id)
            action = action.model_copy(
                update={"action_id": self._action_id(context.plan_fingerprint, action)}
            )
            return HandlerOutcome(
                TaskResult(
                    task_id=task.task_id,
                    status="failed",
                    attempts=0,
                    error_code="unknown_handler",
                    error_message=str(task.tool_name),
                    correction_actions=[action],
                    plan_fingerprint=context.plan_fingerprint,
                )
            )

        policy = spec.recovery_policy
        actions: list[CorrectionAction] = []
        for attempt in range(1, policy.max_attempts + 1):
            started = time.perf_counter()
            self._emit(
                "attempt.started",
                task_id=task.task_id,
                tool_name=task.tool_name or "",
                attempt=attempt,
                retry_owner=policy.owner,
            )
            try:
                outcome = spec.handler(task, context, results)
                if asyncio.iscoroutine(outcome):
                    outcome = await outcome
                result = outcome.result.model_copy(
                    update={
                        "task_id": task.task_id,
                        "attempts": max(outcome.result.attempts, attempt),
                        "plan_fingerprint": outcome.result.plan_fingerprint or context.plan_fingerprint,
                    }
                )
                actions.extend(result.correction_actions)
                commit_error: str | None = None
                if spec.parallel_safe and outcome.commits:
                    commit_error = "parallel_commit_forbidden"
                elif len(outcome.commits) > 1:
                    commit_error = "multiple_commits_forbidden"
                elif outcome.commits and outcome.commits[0].kind not in spec.allowed_commit_kinds:
                    commit_error = f"commit_not_allowed:{outcome.commits[0].kind}"
                if commit_error:
                    action = CorrectionAction(
                        kind="manual_review",
                        reason=commit_error,
                        attempt=attempt,
                        task_id=task.task_id,
                        origin="executor",
                        details={"error_code": commit_error},
                    )
                    result = result.model_copy(
                        update={
                            "status": "failed",
                            "error_code": commit_error,
                            "error_message": commit_error,
                            "correction_actions": [*actions, action],
                        }
                    )
                    outcome = HandlerOutcome(result)
                if result.status == "succeeded":
                    normalized = self._normalize_actions(actions, task, context)
                    self._emit(
                        "attempt.finished",
                        task_id=task.task_id,
                        tool_name=task.tool_name or "",
                        attempt=attempt,
                        status=result.status,
                        latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                        warning_count=len(result.warnings),
                        correction_count=len(normalized),
                    )
                    self._emit(
                        "task.finished",
                        task_id=task.task_id,
                        tool_name=task.tool_name or "",
                        status=result.status,
                        attempts=result.attempts,
                    )
                    self._emit(
                        "tool.called",
                        task_id=task.task_id,
                        tool_name=task.tool_name or "",
                        status=result.status,
                    )
                    return HandlerOutcome(
                        result.model_copy(update={"correction_actions": normalized}),
                        commits=outcome.commits,
                        next_context=outcome.next_context,
                    )
                if result.status == "blocked":
                    if not actions and (result.blocked_reason or "").startswith(
                        ("missing_input", "unsupported_tool", "clarification")
                    ):
                        actions.append(
                            CorrectionAction(
                                kind="clarify",
                                reason=result.blocked_reason
                                or result.error_message
                                or "clarification_required",
                                task_id=task.task_id,
                                origin="routing",
                                details={"blocked_reason": result.blocked_reason or result.error_code},
                            )
                        )
                    normalized = self._normalize_actions(actions, task, context)
                    self._emit(
                        "attempt.finished",
                        task_id=task.task_id,
                        tool_name=task.tool_name or "",
                        attempt=attempt,
                        status=result.status,
                        latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                        error_code=result.error_code or "",
                    )
                    self._emit(
                        "task.finished",
                        task_id=task.task_id,
                        tool_name=task.tool_name or "",
                        status=result.status,
                        attempts=result.attempts,
                        error_code=result.error_code or "",
                    )
                    self._emit(
                        "tool.called",
                        task_id=task.task_id,
                        tool_name=task.tool_name or "",
                        status=result.status,
                    )
                    return HandlerOutcome(
                        result.model_copy(update={"correction_actions": normalized}),
                        commits=(),
                        next_context=None,
                    )
                retryable = (
                    policy.owner == "executor"
                    and result.error_code in policy.retryable_error_codes
                    and attempt < policy.max_attempts
                )
                if retryable:
                    self._emit(
                        "attempt.finished",
                        task_id=task.task_id,
                        tool_name=task.tool_name or "",
                        attempt=attempt,
                        status=result.status,
                        latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                        error_code=result.error_code or "",
                        failure_taxonomy="upstream",
                    )
                    actions.append(
                        CorrectionAction(
                            kind="retry",
                            reason=result.error_message or result.error_code or "retryable_failure",
                            attempt=attempt,
                            task_id=task.task_id,
                            origin="executor",
                            details={"error_code": result.error_code, "retry_owner": "executor"},
                        )
                    )
                    continue
                if not any(action.kind == "manual_review" for action in actions):
                    actions.append(
                        CorrectionAction(
                            kind="manual_review",
                            reason=result.error_message or result.error_code or "task_failed",
                            attempt=attempt,
                            task_id=task.task_id,
                            origin="executor",
                            details={"error_code": result.error_code, "terminal_attempts": attempt},
                        )
                    )
                normalized = self._normalize_actions(actions, task, context)
                self._emit(
                    "attempt.finished",
                    task_id=task.task_id,
                    tool_name=task.tool_name or "",
                    attempt=attempt,
                    status=result.status,
                    latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                    error_code=result.error_code or "",
                )
                self._emit(
                    "task.finished",
                    task_id=task.task_id,
                    tool_name=task.tool_name or "",
                    status=result.status,
                    attempts=result.attempts,
                    error_code=result.error_code or "",
                )
                self._emit(
                    "tool.called", task_id=task.task_id, tool_name=task.tool_name or "", status=result.status
                )
                return HandlerOutcome(
                    result.model_copy(update={"correction_actions": normalized}),
                    commits=(),
                    next_context=None,
                )
            except Exception as exc:
                result = TaskResult(
                    task_id=task.task_id,
                    status="failed",
                    attempts=attempt,
                    error_code=type(exc).__name__,
                    error_message=str(exc),
                    plan_fingerprint=context.plan_fingerprint,
                )
                retryable = (
                    policy.owner == "executor"
                    and result.error_code in policy.retryable_error_codes
                    and attempt < policy.max_attempts
                )
                if retryable:
                    self._emit(
                        "attempt.finished",
                        task_id=task.task_id,
                        tool_name=task.tool_name or "",
                        attempt=attempt,
                        status=result.status,
                        latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                        error_code=result.error_code or "",
                        failure_taxonomy="upstream",
                    )
                    actions.append(
                        CorrectionAction(
                            kind="retry",
                            reason=str(exc),
                            attempt=attempt,
                            task_id=task.task_id,
                            origin="executor",
                            details={"error_code": result.error_code, "retry_owner": "executor"},
                        )
                    )
                    continue
                actions.append(
                    CorrectionAction(
                        kind="manual_review",
                        reason=str(exc),
                        attempt=attempt,
                        task_id=task.task_id,
                        origin="executor",
                        details={"error_code": result.error_code, "terminal_attempts": attempt},
                    )
                )
                normalized = self._normalize_actions(actions, task, context)
                self._emit(
                    "attempt.finished",
                    task_id=task.task_id,
                    tool_name=task.tool_name or "",
                    attempt=attempt,
                    status=result.status,
                    latency_ms=round((time.perf_counter() - started) * 1000.0, 3),
                    error_code=result.error_code or "",
                )
                self._emit(
                    "task.finished",
                    task_id=task.task_id,
                    tool_name=task.tool_name or "",
                    status=result.status,
                    attempts=result.attempts,
                    error_code=result.error_code or "",
                )
                self._emit(
                    "tool.called", task_id=task.task_id, tool_name=task.tool_name or "", status=result.status
                )
                return HandlerOutcome(
                    result.model_copy(update={"correction_actions": normalized}),
                    commits=(),
                    next_context=None,
                )
        raise RuntimeError("handler_recovery_unreachable")

    def _blocked(self, task: TaskSpec, context: ExecutionContext, reason: str) -> HandlerOutcome:
        actions: list[CorrectionAction] = []
        if reason.startswith(("missing_input", "unsupported_tool", "clarification")):
            action = CorrectionAction(
                kind="clarify",
                reason=reason,
                task_id=task.task_id,
                origin="routing",
                details={"blocked_reason": reason},
            )
            actions = self._normalize_actions([action], task, context)
        return HandlerOutcome(
            TaskResult(
                task_id=task.task_id,
                status="blocked",
                attempts=0,
                blocked_reason=reason,
                error_code="blocked",
                error_message=reason,
                correction_actions=actions,
                plan_fingerprint=context.plan_fingerprint,
            )
        )

    def _commit(
        self, task: TaskSpec, outcome: HandlerOutcome, context: ExecutionContext
    ) -> tuple[ExecutionContext, CommitOutcome]:
        current = outcome.next_context or context
        self._emit(
            "commit.started",
            task_id=task.task_id,
            commit_kind=outcome.commits[0].kind if outcome.commits else "",
        )
        original = outcome.commits[0]
        commit_id = (
            original.commit_id
            or "commit-"
            + hashlib.sha256(
                json.dumps(
                    {
                        "plan": context.plan_fingerprint,
                        "task": task.task_id,
                        "kind": original.kind,
                        "payload": repr(dict(original.payload)),
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()[:24]
        )
        intent = original if original.commit_id else CommitIntent(original.kind, original.payload, commit_id)
        committer = self.committers.get(intent.kind)
        if committer is None:
            self._emit(
                "commit.finished", task_id=task.task_id, commit_state="rejected", error_code="unknown_commit"
            )
            return current, CommitOutcome(
                status="rejected",
                error=f"unknown_commit:{intent.kind}",
                details={"commit_id": intent.commit_id},
            )
        try:
            returned = committer(intent, current)
            if isinstance(returned, CommitOutcome):
                if isinstance(returned.context, ExecutionContext):
                    current = returned.context
                self._emit("commit.finished", task_id=task.task_id, commit_state=returned.status)
                return current, returned
            if isinstance(returned, ExecutionContext):
                current = returned
            self._emit("commit.finished", task_id=task.task_id, commit_state="applied")
            return current, CommitOutcome(status="applied", details={"commit_id": intent.commit_id})
        except Exception as exc:
            self._emit(
                "commit.finished",
                task_id=task.task_id,
                commit_state="uncertain",
                error_code=type(exc).__name__,
            )
            return current, CommitOutcome(
                status="uncertain",
                error=str(exc),
                details={"commit_id": intent.commit_id, "reconcile_required": True},
            )

    async def execute_async(self, plan: TaskPlan, context: ExecutionContext) -> ExecutionReport:
        self.validate(plan)
        self._emit(
            "plan.created",
            plan_fingerprint=plan.fingerprint,
            task_count=len(plan.tasks),
            wave_count=len(plan.waves),
        )
        if context.plan_fingerprint != plan.fingerprint:
            raise ValueError("execution_context_plan_mismatch")
        results: dict[str, TaskResult] = {}
        current_context = context
        task_map = {task.task_id: task for task in plan.tasks}
        for wave_index, wave in enumerate(plan.waves):
            self._emit("wave.started", wave_index=wave_index, task_count=len(wave))
            candidates: list[TaskSpec] = []
            for task_id in sorted(wave):
                task = task_map[task_id]
                if task.status == "blocked":
                    results[task_id] = self._blocked(
                        task, current_context, task.blocked_reason or "plan_blocked"
                    ).result
                    continue
                dependency_results = [results.get(dep) for dep in task.depends_on]
                if any(result is None for result in dependency_results):
                    results[task_id] = self._blocked(task, current_context, "dependency_unresolved").result
                    continue
                resolved_results = [result for result in dependency_results if result is not None]
                if any(result.status == "failed" for result in resolved_results):
                    reason = (
                        "dependency_commit_uncertain"
                        if any(result.commit_state == "uncertain" for result in resolved_results)
                        else "dependency_failed"
                    )
                    results[task_id] = self._blocked(task, current_context, reason).result
                    continue
                if any(result.status == "blocked" for result in resolved_results):
                    results[task_id] = self._blocked(task, current_context, "dependency_blocked").result
                    continue
                candidates.append(task)
            groups: dict[tuple[str, bool], list[TaskSpec]] = {}
            for task in candidates:
                groups.setdefault((task.parallel_group, task.parallel_safe), []).append(task)
            for (group, parallel_safe), group_tasks in sorted(groups.items(), key=lambda entry: entry[0]):
                group_tasks = sorted(group_tasks, key=lambda task: task.task_id)
                if parallel_safe and len(group_tasks) > 1:
                    outcomes = await asyncio.gather(
                        *(self._run_handler(task, current_context, dict(results)) for task in group_tasks)
                    )
                else:
                    outcomes = []
                    for task in group_tasks:
                        outcomes.append(await self._run_handler(task, current_context, dict(results)))
                for task, outcome in sorted(zip(group_tasks, outcomes), key=lambda pair: pair[0].task_id):
                    result = outcome.result
                    if result.status == "succeeded" and outcome.commits:
                        current_context, commit_result = self._commit(task, outcome, current_context)
                        commit_id = commit_result.details.get("commit_id") or outcome.commits[0].commit_id
                        if commit_result.status in {"rejected", "uncertain"}:
                            commit_state = commit_result.status
                            action = CorrectionAction(
                                kind="manual_review",
                                reason=commit_result.error or "commit_not_applied",
                                attempt=result.attempts,
                                task_id=task.task_id,
                                origin="executor",
                                details={
                                    "commit_id": commit_id,
                                    "commit_kind": outcome.commits[0].kind,
                                    "commit_state": commit_state,
                                    "reconcile_required": commit_state == "uncertain",
                                },
                            )
                            action = action.model_copy(
                                update={"action_id": self._action_id(plan.fingerprint, action)}
                            )
                            result = result.model_copy(
                                update={
                                    "status": "failed",
                                    "commit_state": commit_state,
                                    "error_code": "commit_uncertain"
                                    if commit_state == "uncertain"
                                    else "commit_rejected",
                                    "error_message": commit_result.error,
                                    "correction_actions": [*result.correction_actions, action],
                                    "plan_fingerprint": plan.fingerprint,
                                }
                            )
                        else:
                            result = result.model_copy(update={"commit_state": commit_result.status})
                    results[task.task_id] = result
            self._emit("wave.finished", wave_index=wave_index, result_count=len(results))
        completed = sorted(task_id for task_id, result in results.items() if result.status == "succeeded")
        failed = sorted(task_id for task_id, result in results.items() if result.status == "failed")
        blocked = sorted(task_id for task_id, result in results.items() if result.status == "blocked")
        uncertain = sorted(
            task_id for task_id, result in results.items() if result.commit_state == "uncertain"
        )
        reasons = sorted(
            {
                reason
                for result in results.values()
                if result.status == "blocked"
                for reason in [result.blocked_reason or result.error_message]
                if reason is not None
            }
        )
        status: Literal["succeeded", "failed", "blocked"] = (
            "failed" if failed else "blocked" if blocked else "succeeded"
        )
        domain_status: Literal["ok", "partial"] = (
            "partial" if any(result.domain_status == "partial" for result in results.values()) else "ok"
        )
        actions = sorted(
            [
                action
                for result in results.values()
                for action in result.correction_actions
                if action.action_id
            ],
            key=lambda action: (action.task_id or "", action.attempt, action.action_id or ""),
        )
        self._emit(
            "run.finished",
            status=status,
            domain_status=domain_status,
            completed_count=len(completed),
            failed_count=len(failed),
            blocked_count=len(blocked),
            uncertain_count=len(uncertain),
            correction_count=len(actions),
        )
        return ExecutionReport(
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            research_id=context.research_id,
            plan_fingerprint=plan.fingerprint,
            status=status,
            domain_status=domain_status,
            results={key: results[key] for key in sorted(results)},
            completed_task_ids=completed,
            failed_task_ids=failed,
            blocked_task_ids=blocked,
            uncertain_task_ids=uncertain,
            blocked_reasons=reasons,
            correction_actions=actions,
        )

    def execute(self, plan: TaskPlan, context: ExecutionContext) -> ExecutionReport:
        return asyncio.run(self.execute_async(plan, context))
