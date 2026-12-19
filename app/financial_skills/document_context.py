from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from ..contracts import ContextEvidence, ContextProbeRequest
from .l2_context import ContextProvider


@dataclass(frozen=True)
class FinancialDocumentChunk:
    company_id: str
    period: str
    as_of: str
    section: str
    text: str
    source_id: str
    locator: dict[str, str | int]
    data_version: str
    source_revision: str
    authorization_ref: str
    document_type: str = "annual_report_note"
    document_id: str | None = None
    disclosed_at: str | None = None


class ControlledFinancialDocumentProvider(ContextProvider):
    """Lexical retrieval over pre-normalized, authorized financial note chunks."""

    def __init__(self, chunks: list[FinancialDocumentChunk], *, authorization_ref: str) -> None:
        if not authorization_ref or authorization_ref == "local-unverified":
            raise ValueError("financial_document_source_unauthorized")
        if any(chunk.authorization_ref != authorization_ref for chunk in chunks):
            raise ValueError("financial_document_authorization_mismatch")
        self.chunks = chunks
        self.authorization_ref = authorization_ref

    def retrieve(self, request: ContextProbeRequest) -> ContextEvidence:
        def parse(value: str) -> datetime:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).astimezone(timezone.utc)

        cutoff = parse(request.as_of) if request.as_of else None
        candidates = [
            chunk
            for chunk in self.chunks
            if chunk.company_id == request.company_id
            and chunk.period == request.period
            and chunk.section == request.section
            and (cutoff is None or parse(chunk.as_of) <= cutoff)
            and (cutoff is None or (chunk.disclosed_at is not None and parse(chunk.disclosed_at) <= cutoff))
        ]
        scored = sorted(
            (
                (sum(term.casefold() in chunk.text.casefold() for term in request.query_terms), chunk)
                for chunk in candidates
            ),
            key=lambda item: (-item[0], item[1].source_id, str(item[1].locator)),
        )
        if not scored or not request.query_terms or scored[0][0] == 0:
            return ContextEvidence(
                probe=request, status="not_available", warning="financial_document_no_match"
            )
        top_score, top = scored[0]
        tied = [chunk for score, chunk in scored if score == top_score]
        refs = [chunk.source_id for chunk in tied]
        ranked = [
            {"source_id": chunk.source_id, "score": score, "locator": chunk.locator}
            for score, chunk in scored
        ]
        if len({chunk.text for chunk in tied}) > 1:
            return ContextEvidence(
                probe=request,
                status="conflict",
                text=top.text,
                locator=top.locator,
                evidence_refs=refs,
                warning="financial_document_conflicting_sources",
                document_type=top.document_type,
                document_id=top.document_id,
                disclosed_at=top.disclosed_at,
                data_version=top.data_version,
                source_revision=top.source_revision,
                authorization_ref=top.authorization_ref,
                ranked_candidates=ranked,
            )
        return ContextEvidence(
            probe=request,
            status="available",
            text=top.text,
            locator=top.locator,
            evidence_refs=refs,
            extracted={"match_score": top_score},
            document_type=top.document_type,
            document_id=top.document_id,
            disclosed_at=top.disclosed_at,
            data_version=top.data_version,
            source_revision=top.source_revision,
            authorization_ref=top.authorization_ref,
            ranked_candidates=ranked,
        )
