from __future__ import annotations

import hashlib
import json

from .contracts import CorrectionAction, Intent, ResearchState, RouteDecision


def validate_state_scope(state: ResearchState, research_id: str, tenant_id: str, user_id: str) -> None:
    if (state.research_id, state.tenant_id, state.user_id) != (research_id, tenant_id, user_id):
        raise ValueError("state_scope_mismatch")


def _correction_action_id(action: CorrectionAction) -> str:
    payload = action.model_dump(mode="json", exclude={"action_id"})
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "correction-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def append_correction_actions(state: ResearchState, actions: list[CorrectionAction]) -> ResearchState:
    existing: list[CorrectionAction] = []
    seen: set[str] = set()
    for action in [*state.correction_history, *actions]:
        action_id = action.action_id or _correction_action_id(action)
        if action_id in seen:
            continue
        normalized = action.model_copy(update={"action_id": action_id})
        existing.append(normalized)
        seen.add(action_id)
    return state.model_copy(update={"correction_history": existing})


def merge_route(state: ResearchState, intent: Intent, route: RouteDecision) -> ResearchState:
    return state.model_copy(
        update={
            "company_ids": list(dict.fromkeys([*state.company_ids, *intent.normalized_entities])),
            "period_from": intent.period_from or state.period_from,
            "period_to": intent.period_to or state.period_to,
            "intent": intent,
            "last_route": route,
            "plan": route.task_plan,
            "open_questions": intent.missing,
        }
    )
