from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone
from time import monotonic
from typing import Iterable, Literal, Protocol, cast

from .contracts import (
    ControlResult,
    Entity,
    EntityAlias,
    Event,
    EventTimeline,
    GraphEvidence,
    GraphQuery,
    GraphResponse,
    OwnershipEdge,
    OwnershipPath,
    VersionSet,
)


class GraphProvider(Protocol):
    provider_id: str
    allowlisted_source: bool
    authorization_ref: str
    data_version: str
    source_revision: str
    supports_as_of: bool

    def execute(self, query: GraphQuery) -> GraphResponse: ...


def graph_capability_reason(provider: GraphProvider | None, as_of: str | None) -> str | None:
    if provider is None:
        return "graph_provider_invalid"
    for attribute in ("provider_id", "authorization_ref", "data_version", "source_revision"):
        if not str(getattr(provider, attribute, "")).strip():
            return f"graph_provider_metadata_missing:{attribute}"
    if not bool(getattr(provider, "allowlisted_source", False)):
        return "graph_provider_not_allowlisted"
    if str(getattr(provider, "authorization_ref", "")).strip() in {"", "local-unverified"}:
        return "graph_provider_unauthorized"
    if not bool(getattr(provider, "supports_as_of", False)):
        return "graph_provider_as_of_unsupported"
    if not as_of:
        return "as_of_required"
    try:
        InMemoryGraphProvider._time(as_of)
    except (TypeError, ValueError):
        return "as_of_invalid"
    return None


class InMemoryGraphProvider:
    """Deterministic, dependency-free graph provider for contract fixtures.

    The provider accepts already-authorized typed objects. It deliberately does
    not accept database handles, query strings, or filesystem paths.
    """

    def __init__(
        self,
        entities: Iterable[Entity] = (),
        aliases: Iterable[EntityAlias] = (),
        ownership_edges: Iterable[OwnershipEdge] = (),
        events: Iterable[Event] = (),
        evidence: Iterable[GraphEvidence] = (),
        *,
        provider_id: str = "synthetic-graph-fixture",
        authorization_ref: str = "synthetic-project-generated",
        allowlisted_source: bool = True,
        source_revision: str = "fixture-rev@1",
        code_version: str = "graph-provider@1",
        model_version: str = "none",
        prompt_version: str = "none",
        tools_version: str = "graph-contract.v1",
        rules_version: str = "graph-rules@1",
    ) -> None:
        self.provider_id = provider_id
        self.authorization_ref = authorization_ref
        self.allowlisted_source = allowlisted_source
        self.data_version = "mixed"
        self.source_revision = source_revision
        self.supports_as_of = True
        self.entities = list(entities)
        self.aliases = list(aliases)
        self.ownership_edges = list(ownership_edges)
        self.events = list(events)
        self.evidence = list(evidence)
        self.data_version = self._common_version(
            self.entities,
            self.aliases,
            self.ownership_edges,
            self.events,
            self.evidence,
            field="data_version",
        )
        self.versions = VersionSet(
            code=code_version,
            data=self.data_version,
            model=model_version,
            prompt=prompt_version,
            tools=tools_version,
            rules=rules_version,
        )
        self._entity_by_id = {item.entity_id: item for item in self.entities}
        self._alias_to_ids: dict[str, list[str]] = defaultdict(list)
        for item in self.entities:
            self._add_alias(item.canonical_name, item.entity_id)
            for alias in item.aliases:
                self._add_alias(alias, item.entity_id)
        for alias_item in self.aliases:
            self._add_alias(alias_item.alias, alias_item.entity_id)
        self._evidence_by_id = {item.evidence_id: item for item in self.evidence}
        self._invalid_edge_ids = sorted(
            {
                edge.edge_id
                for edge in self.ownership_edges
                if edge.from_entity_id not in self._entity_by_id
                or edge.to_entity_id not in self._entity_by_id
            }
        )

    @staticmethod
    def _common_version(*collections: Iterable[object], field: str) -> str:
        values: list[str] = []
        for collection in collections:
            values.extend(str(getattr(item, field)) for item in collection if getattr(item, field, None))
        return sorted(set(values))[0] if values and len(set(values)) == 1 else "mixed"

    @staticmethod
    def _normalize(value: str) -> str:
        return re.sub(r"\s+", "", value.replace("（", "(").replace("）", ")").strip()).casefold()

    @staticmethod
    def _time(value: str) -> datetime:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @classmethod
    def _visible_interval(cls, valid_from: str, valid_to: str | None, as_of: str) -> bool:
        cutoff = cls._time(as_of)
        start = cls._time(valid_from)
        end = cls._time(valid_to) if valid_to else None
        return start <= cutoff and (end is None or cutoff < end)

    @classmethod
    def _disclosed_by(cls, disclosed_at: str, as_of: str) -> bool:
        return cls._time(disclosed_at) <= cls._time(as_of)

    def _add_alias(self, alias: str, entity_id: str) -> None:
        normalized = self._normalize(alias)
        if normalized and entity_id in self._entity_by_id and entity_id not in self._alias_to_ids[normalized]:
            self._alias_to_ids[normalized].append(entity_id)

    def resolve_entity(self, identifier: str) -> tuple[str | None, list[str]]:
        if identifier in self._entity_by_id:
            return identifier, []
        candidates = sorted(self._alias_to_ids.get(self._normalize(identifier), []))
        if len(candidates) == 1:
            return candidates[0], []
        if len(candidates) > 1:
            return None, [f"ambiguous_entity:{identifier}:{','.join(candidates)}"]
        return None, [f"unknown_entity:{identifier}"]

    def _active_edges(self, query: GraphQuery) -> tuple[list[OwnershipEdge], list[str], list[str]]:
        active: list[OwnershipEdge] = []
        warnings: list[str] = []
        conflicts: list[str] = []
        for edge in self.ownership_edges:
            if edge.edge_id in self._invalid_edge_ids:
                warnings.append(f"unknown_edge_endpoint:{edge.edge_id}")
                continue
            if not self._visible_interval(edge.valid_from, edge.valid_to, query.as_of):
                continue
            if not self._disclosed_by(edge.disclosed_at, query.as_of):
                warnings.append(f"future_disclosure_filtered:{edge.edge_id}")
                continue
            active.append(edge)
            if edge.conflict_status == "conflict":
                conflicts.append(edge.conflict_group or edge.edge_id)
        return sorted(active, key=lambda item: item.edge_id), sorted(set(warnings)), sorted(set(conflicts))

    def _find_paths(
        self,
        target_id: str,
        edges: list[OwnershipEdge],
        max_depth: int,
        max_paths: int,
    ) -> tuple[list[OwnershipPath], list[str]]:
        incoming: dict[str, list[OwnershipEdge]] = defaultdict(list)
        for edge in edges:
            incoming[edge.to_entity_id].append(edge)
        for values in incoming.values():
            values.sort(key=lambda item: item.edge_id)
        paths: list[OwnershipPath] = []
        warnings: list[str] = []

        def visit(current: str, reversed_edges: list[OwnershipEdge], visited: set[str]) -> None:
            if len(reversed_edges) >= max_depth:
                if incoming.get(current):
                    warnings.append(f"max_depth_reached:{current}")
                self._append_path(paths, reversed_edges)
                return
            candidates = incoming.get(current, [])
            if not candidates:
                if reversed_edges:
                    self._append_path(paths, reversed_edges)
                return
            advanced = False
            for edge in candidates:
                if edge.from_entity_id in visited:
                    warnings.append(f"cycle_detected:{edge.edge_id}")
                    continue
                advanced = True
                visit(edge.from_entity_id, [*reversed_edges, edge], visited | {edge.from_entity_id})
            if not advanced and reversed_edges:
                self._append_path(paths, reversed_edges)

        visit(target_id, [], {target_id})
        unique: dict[tuple[str, ...], OwnershipPath] = {}
        for path in paths:
            unique.setdefault(tuple(path.edge_ids), path)
        ordered = [unique[key] for key in sorted(unique)]
        if len(ordered) > max_paths:
            warnings.append(f"max_paths_reached:{max_paths}")
            ordered = ordered[:max_paths]
        return ordered, sorted(set(warnings))

    @staticmethod
    def _append_path(paths: list[OwnershipPath], reversed_edges: list[OwnershipEdge]) -> None:
        ordered = list(reversed(reversed_edges))
        entity_ids = [ordered[0].from_entity_id]
        for edge in ordered:
            if entity_ids[-1] != edge.from_entity_id:
                return
            entity_ids.append(edge.to_entity_id)
        holding_ratio = 100.0
        voting_ratio = 100.0
        evidence_refs: list[str] = []
        for edge in ordered:
            holding_ratio *= edge.holding_ratio / 100.0
            voting_ratio *= edge.voting_ratio / 100.0
            evidence_refs.extend(edge.evidence_refs)
        versions = {edge.data_version for edge in ordered}
        revisions = {edge.source_revision for edge in ordered}
        paths.append(
            OwnershipPath(
                path_id="path-" + "-".join(edge.edge_id for edge in ordered),
                entity_ids=entity_ids,
                edge_ids=[edge.edge_id for edge in ordered],
                indirect_holding_ratio=round(holding_ratio, 8),
                indirect_voting_ratio=round(voting_ratio, 8),
                depth=len(ordered),
                data_version=next(iter(versions)) if len(versions) == 1 else "mixed",
                source_revision=next(iter(revisions)) if len(revisions) == 1 else "mixed",
                evidence_refs=list(dict.fromkeys(evidence_refs)),
            )
        )

    def _control(
        self,
        target_id: str,
        query: GraphQuery,
        evidence_ids: set[str],
    ) -> tuple[ControlResult, list[str], list[str]]:
        edges, warnings, conflicts = self._active_edges(query)
        paths, path_warnings = self._find_paths(target_id, edges, query.max_depth, query.max_paths)
        warnings = sorted(set([*warnings, *path_warnings]))
        for path in paths:
            evidence_ids.update(path.evidence_refs)
        missing = sorted(
            {ref for path in paths for ref in path.evidence_refs if ref not in self._evidence_by_id}
        )
        if missing:
            warnings.extend(f"missing_evidence:{ref}" for ref in missing)
        path_edge_ids = {edge_id for path in paths for edge_id in path.edge_ids}
        path_edges = [edge for edge in edges if edge.edge_id in path_edge_ids]
        uncertain_reasons = [
            warning
            for warning in warnings
            if warning.startswith(
                (
                    "missing_evidence:",
                    "cycle_detected:",
                    "max_depth_reached:",
                    "max_paths_reached:",
                    "unknown_edge_endpoint:",
                )
            )
        ]
        conflict_groups = {
            edge.conflict_group or edge.edge_id for edge in path_edges if edge.conflict_status == "conflict"
        }
        if conflict_groups:
            uncertain_reasons.extend(f"conflict:{group}" for group in sorted(conflict_groups))
            warnings.extend(f"conflict_preserved:{group}" for group in sorted(conflict_groups))
            conflicts = sorted(set([*conflicts, *conflict_groups]))
        if any(edge.control_type in {"minority", "non_controlling"} for edge in path_edges):
            uncertain_reasons.append("non_controlling_path")
        roots = sorted({path.entity_ids[0] for path in paths if path.entity_ids})
        status: Literal["controlled", "uncertain", "no_path"] = (
            "no_path" if not paths else "uncertain" if uncertain_reasons else "controlled"
        )
        path_versions = {path.data_version for path in paths}
        path_revisions = {path.source_revision for path in paths}
        return (
            ControlResult(
                target_entity_id=target_id,
                status=status,
                ultimate_controller_ids=[] if status == "uncertain" else roots,
                paths=paths,
                data_version=next(iter(path_versions)) if len(path_versions) == 1 else "mixed",
                source_revision=next(iter(path_revisions)) if len(path_revisions) == 1 else "mixed",
                evidence_refs=sorted({ref for path in paths for ref in path.evidence_refs}),
                warnings=warnings,
            ),
            warnings,
            conflicts,
        )

    def _related_entity_ids(self, target_id: str) -> set[str]:
        return {
            edge.from_entity_id
            for edge in self.ownership_edges
            if edge.to_entity_id == target_id and edge.from_entity_id in self._entity_by_id
        }

    def _timeline(
        self,
        target_id: str,
        query: GraphQuery,
        evidence_ids: set[str],
        related_entity_ids: set[str] | None = None,
    ) -> tuple[EventTimeline, list[str]]:
        warnings: list[str] = []
        visible: list[Event] = []
        event_entity_ids = (
            {target_id, *(related_entity_ids or set())} if query.include_related_events else {target_id}
        )
        for event in self.events:
            if not event_entity_ids.intersection(event.entity_ids):
                continue
            occurred_visible = self._time(event.occurred_at) <= self._time(query.as_of)
            disclosed_visible = self._time(event.disclosed_at) <= self._time(query.as_of)
            if not occurred_visible:
                warnings.append(f"future_event_filtered:{event.event_id}")
                continue
            if not disclosed_visible:
                warnings.append(f"future_disclosure_filtered:{event.event_id}")
                continue
            visible.append(event)
        visible.sort(
            key=lambda item: (self._time(item.occurred_at), self._time(item.disclosed_at), item.event_id)
        )
        unique: dict[tuple[tuple[str, ...], str, str, str, str], Event] = {}
        for event in visible:
            key = (
                tuple(sorted(event.entity_ids)),
                event.event_type,
                event.title,
                event.occurred_at,
                event.disclosed_at,
            )
            if key in unique:
                merged_refs = list(dict.fromkeys([*unique[key].evidence_refs, *event.evidence_refs]))
                unique[key] = unique[key].model_copy(update={"evidence_refs": merged_refs})
            else:
                unique[key] = event
        if len(unique) != len(visible):
            warnings.append("duplicate_events_deduplicated")
        events = list(unique.values())
        for event in events:
            evidence_ids.update(event.evidence_refs)
        missing = sorted(
            {ref for event in events for ref in event.evidence_refs if ref not in self._evidence_by_id}
        )
        warnings.extend(f"missing_evidence:{ref}" for ref in missing)
        timeline_versions = {event.data_version for event in events}
        timeline_revisions = {event.source_revision for event in events}
        return (
            EventTimeline(
                target_entity_id=target_id,
                events=events,
                data_version=next(iter(timeline_versions)) if len(timeline_versions) == 1 else "mixed",
                source_revision=next(iter(timeline_revisions)) if len(timeline_revisions) == 1 else "mixed",
                evidence_refs=sorted({ref for event in events for ref in event.evidence_refs}),
                warnings=sorted(set(warnings)),
            ),
            sorted(set(warnings)),
        )

    def execute(self, query: GraphQuery) -> GraphResponse:
        started = monotonic()
        target_id, resolution_warnings = self.resolve_entity(query.target_entity)
        evidence_ids: set[str] = set()
        warnings = list(resolution_warnings)
        uncertainty: list[str] = []
        conflicts: list[str] = []
        control: ControlResult | None = None
        timeline: EventTimeline | None = None
        if target_id is not None and query.query_type in {"ownership", "combined"}:
            control, control_warnings, control_conflicts = self._control(target_id, query, evidence_ids)
            warnings.extend(control_warnings)
            conflicts.extend(control_conflicts)
            uncertainty.extend(control_warnings if control.status == "uncertain" else [])
        if target_id is not None and (
            query.query_type in {"events", "combined"} or query.include_related_events
        ):
            related_ids = self._related_entity_ids(target_id)
            timeline, timeline_warnings = self._timeline(target_id, query, evidence_ids, related_ids)
            warnings.extend(timeline_warnings)
            uncertainty.extend(
                timeline_warnings if any("missing_evidence" in item for item in timeline_warnings) else []
            )
        if target_id is None:
            uncertainty.extend(resolution_warnings)
        if target_id is not None:
            entity = self._entity_by_id[target_id]
            evidence_ids.update(entity.evidence_refs)
            if query.include_related_events:
                evidence_ids.update(
                    ref
                    for entity_id in self._related_entity_ids(target_id)
                    for ref in self._entity_by_id[entity_id].evidence_refs
                )
        cutoff = self._time(query.as_of)
        future_evidence = sorted(
            ref
            for ref in evidence_ids
            if ref in self._evidence_by_id
            and self._evidence_by_id[ref].disclosed_at is not None
            and self._time(cast(str, self._evidence_by_id[ref].disclosed_at)) > cutoff
        )
        for ref in future_evidence:
            warnings.append(f"future_evidence_filtered:{ref}")
        response_evidence = [
            self._evidence_by_id[key]
            for key in sorted(evidence_ids)
            if key in self._evidence_by_id and key not in future_evidence
        ]
        evidence_missing = sorted(ref for ref in evidence_ids if ref not in self._evidence_by_id)
        warnings.extend(f"missing_evidence:{ref}" for ref in evidence_missing)
        uncertainty.extend(f"missing_evidence:{ref}" for ref in evidence_missing)
        uncertainty.extend(f"future_evidence_filtered:{ref}" for ref in future_evidence)
        status: Literal["ok", "partial", "uncertain", "no_data"] = (
            "no_data"
            if target_id is None
            else "uncertain"
            if uncertainty
            else "partial"
            if warnings
            else "ok"
        )
        return GraphResponse(
            query=query,
            status=status,
            control=control,
            timeline=timeline,
            evidence=response_evidence,
            warnings=sorted(set(warnings)),
            uncertainty=sorted(set(uncertainty)),
            conflicts=sorted(set(conflicts)),
            latency_ms=round((monotonic() - started) * 1000.0, 3),
            versions=self.versions,
        )
