from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timezone

from .contracts import CorrectionAction, ResearchState
from .state import append_correction_actions


class InMemoryResearchStateStore:
    def __init__(self) -> None:
        self._states: dict[str, ResearchState] = {}

    @staticmethod
    def _key(research_id: str, tenant_id: str, user_id: str) -> str:
        return json.dumps([tenant_id, user_id, research_id], ensure_ascii=False, separators=(",", ":"))

    def load(self, research_id: str, tenant_id: str = "local", user_id: str = "default") -> ResearchState:
        state = self._states.get(self._key(research_id, tenant_id, user_id))
        if state is None:
            return ResearchState(
                research_id=research_id,
                tenant_id=tenant_id,
                user_id=user_id,
                updated_at=datetime.now(timezone.utc),
            )
        return state.model_copy(deep=True)

    def save(self, state: ResearchState, *, expected_version: int | None = None) -> ResearchState:
        key = self._key(state.research_id, state.tenant_id, state.user_id)
        current = self._states.get(key)
        actual = current.plan_version if current is not None else 0
        expected = state.plan_version if expected_version is None else expected_version
        if expected != actual:
            raise StateConflictError(key, expected, actual)
        updated = state.model_copy(
            update={"updated_at": datetime.now(timezone.utc), "plan_version": actual + 1}, deep=True
        )
        self._states[key] = updated
        return updated.model_copy(deep=True)

    def append_correction_actions(
        self,
        research_id: str,
        actions: Sequence[CorrectionAction],
        tenant_id: str = "local",
        user_id: str = "default",
        *,
        expected_version: int | None = None,
    ) -> ResearchState:
        key = self._key(research_id, tenant_id, user_id)
        current = self._states.get(key) or ResearchState(
            research_id=research_id,
            tenant_id=tenant_id,
            user_id=user_id,
            updated_at=datetime.now(timezone.utc),
        )
        if expected_version is not None and expected_version != current.plan_version:
            raise StateConflictError(key, expected_version, current.plan_version)
        merged = append_correction_actions(current, list(actions))
        if len(merged.correction_history) == len(current.correction_history):
            return current.model_copy(deep=True)
        updated = merged.model_copy(
            update={"updated_at": datetime.now(timezone.utc), "plan_version": current.plan_version + 1},
            deep=True,
        )
        self._states[key] = updated
        return updated.model_copy(deep=True)


class StateConflictError(ValueError):
    def __init__(self, scope_key: str, expected: int, actual: int | None) -> None:
        self.scope_key = scope_key
        self.expected = expected
        self.actual = actual
        super().__init__(f"state_version_conflict:expected={expected}:actual={actual}")
