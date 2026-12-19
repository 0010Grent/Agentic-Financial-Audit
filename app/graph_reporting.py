from __future__ import annotations

from collections.abc import Iterable

from .contracts import (
    Entity,
    GraphEventNarrative,
    GraphNarrativeReport,
    GraphPathNarrative,
    GraphResponse,
    OwnershipEdge,
)


def build_graph_narrative(
    response: GraphResponse, *, entities: Iterable[Entity] = (), ownership_edges: Iterable[OwnershipEdge] = ()
) -> GraphNarrativeReport:
    names = {entity.entity_id: entity.canonical_name for entity in entities}
    edges = {edge.edge_id: edge for edge in ownership_edges}
    paths: list[GraphPathNarrative] = []
    if response.control is not None:
        for path in sorted(response.control.paths, key=lambda item: item.path_id):
            summaries: list[str] = []
            for edge_id in path.edge_ids:
                edge = edges.get(edge_id)
                if edge is None:
                    summaries.append(edge_id)
                else:
                    summaries.append(
                        f"{edge.control_type}，持股 {edge.holding_ratio:.2f}%，投票 {edge.voting_ratio:.2f}%"
                    )
            ratios = (
                [edges[k].holding_ratio for k in path.edge_ids]
                if all(k in edges for k in path.edge_ids)
                else []
            )
            paths.append(
                GraphPathNarrative(
                    edge_holding_ratios=ratios,
                    path_id=path.path_id,
                    entity_ids=path.entity_ids,
                    entity_names=[names.get(entity_id, entity_id) for entity_id in path.entity_ids],
                    edge_ids=path.edge_ids,
                    edge_summaries=summaries,
                    indirect_holding_ratio=path.indirect_holding_ratio,
                    indirect_voting_ratio=path.indirect_voting_ratio,
                    depth=path.depth,
                    evidence_refs=path.evidence_refs,
                )
            )
    events = [
        GraphEventNarrative(
            event_id=item.event_id,
            event_type=item.event_type,
            title=item.title,
            occurred_at=item.occurred_at,
            disclosed_at=item.disclosed_at,
            entity_ids=item.entity_ids,
            evidence_refs=item.evidence_refs,
        )
        for item in sorted(
            response.timeline.events if response.timeline else [],
            key=lambda item: (item.occurred_at, item.disclosed_at, item.event_id),
        )
    ]
    if response.status == "no_data":
        summary = "未找到可用图谱事实，不能推断控制关系或事件。"
    elif response.status in {"partial", "uncertain"}:
        summary = "图谱结果包含待核验或证据缺口，以下路径和事件不构成确定控制结论。"
    elif response.query.query_type == "events":
        summary = f"截至 {response.query.as_of} 共发现 {len(events)} 条已披露事件。"
    elif response.control and response.control.status == "controlled":
        summary = f"在 {response.query.as_of} 截面发现 {len(paths)} 条可回链控制路径。"
    else:
        summary = "图谱已返回结果，但控制状态仍需结合证据核验。"
    control_summary = None
    if response.control is not None:
        control_summary = f"控制状态：{response.control.status}；路径数：{len(paths)}；最终控制主体：{', '.join(response.control.ultimate_controller_ids) or '未确定'}"
    return GraphNarrativeReport(
        target_entity=response.query.target_entity,
        as_of=response.query.as_of,
        status=response.status,
        summary=summary,
        control_summary=control_summary,
        paths=paths,
        events=events,
        evidence=response.evidence,
        warnings=response.warnings,
        uncertainty=response.uncertainty,
        conflicts=response.conflicts,
        versions=response.versions,
    )
