from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Protocol

from .contracts import (
    ContextSnapshot,
    MemoryContextRequest,
    MemoryItem,
    MemoryWriteRequest,
)
from .memory import MemoryProvider, estimate_tokens


class SummaryModel(Protocol):
    def invoke(self, input: Any, config: dict[str, Any] | None = None) -> Any: ...


def _render_items(items: list[MemoryItem]) -> str:
    return "\n".join(
        f"- [{item.layer}/{item.memory_type}] {item.content} "
        f"(confidence={item.confidence:.2f}; evidence={','.join(item.evidence_refs) or 'none'})"
        for item in items
    )


def render_context(snapshot: ContextSnapshot) -> str:
    if snapshot.summary:
        return f"研究摘要：\n{snapshot.summary}"
    if snapshot.items:
        return f"可引用记忆：\n{_render_items(snapshot.items)}"
    return "暂无可用历史研究记忆。"


class LongContextManager:
    """Hydrates bounded context and uses a real model only for semantic compression."""

    def __init__(self, provider: MemoryProvider, summary_model: SummaryModel | None = None) -> None:
        self.provider = provider
        self.summary_model = summary_model

    def hydrate(self, request: MemoryContextRequest) -> ContextSnapshot:
        snapshot = self.provider.build_context(request)
        if not snapshot.warnings or self.summary_model is None:
            return snapshot
        source_items = [*snapshot.items, *snapshot.omitted_items]
        snapshot.source_evidence_refs = list(
            dict.fromkeys(ref for item in source_items for ref in item.evidence_refs)
        )
        source = _render_items(source_items)
        snapshot.source_hash = hashlib.sha256(
            (
                request.tenant_id + request.user_id + request.research_id + (request.as_of or "") + source
            ).encode("utf-8")
        ).hexdigest()
        prompt = (
            "请将以下金融研究记忆压缩成一段可供后续研究继续使用的中文摘要。"
            "只保留已给出的事实、时间、主体和证据编号，不补充推测；控制在 800 字以内。\n\n"
            f"研究问题：{request.query}\n记忆：\n{source}"
        )
        try:
            response = self.summary_model.invoke(prompt)
        except Exception as exc:
            snapshot.warnings.append(f"summary_model_failed:{type(exc).__name__}")
            return snapshot
        summary = getattr(response, "content", response)
        if isinstance(summary, list):
            summary = "".join(getattr(block, "text", str(block)) for block in summary)
        summary = str(summary).strip()
        if not summary:
            snapshot.warnings.append("summary_model_empty")
            return snapshot
        snapshot.summary = summary
        snapshot.items = []
        snapshot.estimated_tokens = estimate_tokens(render_context(snapshot))
        if snapshot.estimated_tokens > request.token_budget:
            snapshot.summary = summary[: max(32, request.token_budget * 4)]
            snapshot.estimated_tokens = estimate_tokens(render_context(snapshot))
            if snapshot.estimated_tokens > request.token_budget:
                snapshot.summary = snapshot.summary[: max(1, request.token_budget * 4 - 32)]
                snapshot.estimated_tokens = estimate_tokens(render_context(snapshot))
            snapshot.warnings.append("summary_output_trimmed")
        snapshot.warnings.append("context_compressed_by_model")
        return snapshot

    def persist_summary(
        self, snapshot: ContextSnapshot, session_id: str, data_version: str = "memory-context@1"
    ) -> str | None:
        if not snapshot.summary:
            return None
        source_hash = snapshot.source_hash or hashlib.sha256(snapshot.summary.encode("utf-8")).hexdigest()
        memory_id = f"summary-{snapshot.research_id}-{source_hash[:24]}"
        item = MemoryItem(
            memory_id=memory_id,
            tenant_id=snapshot.tenant_id,
            user_id=snapshot.user_id,
            research_id=snapshot.research_id,
            session_id=session_id,
            memory_type="research_summary",
            layer="summary",
            content=snapshot.summary,
            subject_refs=[],
            evidence_refs=snapshot.source_evidence_refs
            or [ref for item in [*snapshot.items, *snapshot.omitted_items] for ref in item.evidence_refs],
            observed_at=datetime.now(timezone.utc),
            confidence=min(
                (item.confidence for item in [*snapshot.items, *snapshot.omitted_items]), default=0.0
            ),
            status="candidate",
            data_version=data_version,
        )
        try:
            self.provider.add(MemoryWriteRequest(item=item, require_evidence_for_confirmation=False))
        except ValueError as exc:
            if str(exc) != "memory_scope_conflict":
                raise
        snapshot.summary_memory_id = memory_id
        return memory_id
