"""Run the original research service with small, synthetic provider inputs."""

import argparse
import json
from datetime import date
from pathlib import Path

from .contracts import (
    Entity,
    Event,
    GraphEvidence,
    MemoryItem,
    MemoryWriteRequest,
    OwnershipEdge,
)
from .financial_csv import ControlledCsvProvider
from .financial_skills.document_context import (
    ControlledFinancialDocumentProvider,
    FinancialDocumentChunk,
)
from .graph import InMemoryGraphProvider
from .memory import InMemoryMemoryProvider
from .persistence import InMemoryResearchStateStore
from .research_service import (
    ResearchProviderMetadata,
    ResearchProviders,
    ResearchRequest,
    UnifiedResearchService,
)

SAMPLE = Path(__file__).with_name("sample")
QUERY = "核查合成公司 A 的股权、公告和财务风险"
CUTOFF = "2025-04-30"
COMPANY = "合成公司 A"


def providers():
    data = json.loads((SAMPLE / "context.json").read_text(encoding="utf-8"))
    version = dict(data_version="synthetic-v1", source_revision="1")
    source = dict(**version, authorization_ref="synthetic")
    graph = InMemoryGraphProvider(
        entities=[
            Entity(entity_id=k, canonical_name=v, entity_type="Company", **version)
            for k, v in data["entities"].items()
        ],
        ownership_edges=[
            OwnershipEdge(
                edge_id=h["id"],
                from_entity_id=h["from"],
                to_entity_id=h["to"],
                holding_ratio=h["percent"],
                voting_ratio=h["percent"],
                control_type="多数表决权",
                valid_from=h["date"],
                disclosed_at=h["date"],
                evidence_refs=[h["id"]],
                **version,
            )
            for h in data["holdings"]
        ],
        events=[
            Event(
                event_id=e["id"],
                entity_ids=["A"],
                event_type="公告",
                title=e["title"],
                occurred_at=e["date"],
                disclosed_at=e["date"],
                evidence_refs=[e["id"]],
                **version,
            )
            for e in data["events"]
        ],
        evidence=[
            GraphEvidence(
                evidence_id=e["id"],
                artifact_id=e["id"],
                source_id="context.json",
                source_type="synthetic",
                locator={"id": e["id"]},
                disclosed_at=e["date"],
                **source,
            )
            for e in data["holdings"] + data["events"]
        ],
    )
    memory = InMemoryMemoryProvider()
    m = data["memory"]
    memory.add(
        MemoryWriteRequest(
            item=MemoryItem(
                memory_id=m["id"],
                tenant_id="local",
                user_id="default",
                research_id="default",
                session_id="default",
                memory_type="research_question",
                content=m["text"],
                observed_at=m["date"] + "T00:00:00Z",
                subject_refs=[COMPANY],
                data_version=version["data_version"],
            )
        )
    )
    n = data["note"]
    chunk = FinancialDocumentChunk(
        company_id=COMPANY,
        period="2024",
        as_of=n["date"],
        disclosed_at=n["date"],
        source_id=n["id"],
        section="财报附注-应收账款",
        text=n["text"],
        locator={"file": "context.json", "field": "note.text"},
        **source,
    )
    return ResearchProviders(
        financial=ControlledCsvProvider(
            SAMPLE, wind_codes={COMPANY: "000000.SH"}, statement_type="consolidated", **source
        ),
        memory=memory,
        state=InMemoryResearchStateStore(),
        graph=graph,
        context=ControlledFinancialDocumentProvider([chunk], authorization_ref="synthetic"),
        metadata=ResearchProviderMetadata(
            bundle_version=version["data_version"],
            mock=True,
            capabilities=frozenset({"graph_narrative"}),
            graph_entities=tuple(graph.entities),
            graph_edges=tuple(graph.ownership_edges),
        ),
    )


def run(query=QUERY, as_of=CUTOFF, *, resources=None):
    request = ResearchRequest(
        query=query,
        as_of=date.fromisoformat(as_of).isoformat(),
        research_id="default",
        company=COMPANY,
        period_from="2023",
        period_to="2024",
    )
    return UnifiedResearchService(resources or providers()).execute(request)


def summary(result):
    """Keep full evidence and calculations available through --full."""
    audit = result.task3.progressive_report if result.task3 else None
    return {
        "status": result.status,
        "data": result.versions.data,
        "tasks": {k: v.status for k, v in result.execution.results.items()},
        "memory": [m["content"] for m in result.task1.get("memory_search", [])],
        "paths": [p.model_dump() for g in result.graph_reports.values() for p in g.paths],
        "events": [e.model_dump() for g in result.graph_reports.values() for e in g.events],
        "signals": [
            {"id": r.rule_id, "label": r.label, "value": r.result, "level": r.severity.value}
            for r in audit.risk_matrix.evaluations
            if r.triggered
        ]
        if audit
        else [],
        "notes": [n.text for n in audit.context_evidence if n.status == "available"] if audit else [],
        "checks": audit.next_checks if audit else [],
        "warnings": result.warnings,
    }


def main():
    parser = argparse.ArgumentParser(description="合成公司 A · 综合研究")
    parser.add_argument("--query", default=QUERY)
    parser.add_argument("--as-of", type=date.fromisoformat, default=CUTOFF)
    parser.add_argument("--full", action="store_true", help="返回完整 CompositeResponse")
    parser.add_argument("--mode", choices=["offline", "agent"], default="offline")
    args = parser.parse_args()
    resources = providers()
    cutoff = args.as_of.isoformat()
    result = run(args.query, cutoff, resources=resources)
    if args.mode == "agent":
        import os

        from .agent import build_agent, run_agent_turn

        if not os.getenv("ANTHROPIC_API_KEY"):
            parser.error("agent 模式需要设置 ANTHROPIC_API_KEY")
        if result.status != "succeeded":
            parser.error("工具执行未完成，跳过模型调用")
        prompt = (
            args.query
            + "\n以下为合成研究结果。请保留原值及证据边界。\n"
            + json.dumps(summary(result), ensure_ascii=False)
        )
        with build_agent(resources, cutoff, os.getenv("AGENT_MODEL", "anthropic:claude-sonnet-4-6")) as agent:
            answer = run_agent_turn(agent, prompt)
        print(
            json.dumps(
                {
                    "analysis": answer["messages"][-1].content,
                    "research": result.model_dump(mode="json") if args.full else summary(result),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.full:
        print(result.model_dump_json(indent=2))
    else:
        print(json.dumps(summary(result), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
