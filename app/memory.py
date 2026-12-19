from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime, timezone

from .contracts import (
    ContextSnapshot,
    MemoryContextRequest,
    MemoryItem,
    MemorySearchRequest,
    MemoryWriteRequest,
)


class MemoryProvider:
    def add(self, request: MemoryWriteRequest) -> MemoryItem:
        raise NotImplementedError

    def search(self, request: MemorySearchRequest) -> list[MemoryItem]:
        raise NotImplementedError

    def supersede(
        self, tenant_id: str, memory_id: str, user_id: str | None = None, research_id: str | None = None
    ) -> MemoryItem:
        raise NotImplementedError

    def build_context(self, request: MemoryContextRequest) -> ContextSnapshot:
        search = MemorySearchRequest(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            research_id=request.research_id,
            query=request.query,
            subject_refs=request.subject_refs,
            top_k=request.top_k,
            as_of=request.as_of,
        )
        items = self.search(search)
        selected: list[MemoryItem] = []
        omitted: list[MemoryItem] = []
        used = 0
        for item in items:
            cost = estimate_tokens(item.content)
            if used + cost > request.token_budget:
                omitted.append(item)
                continue
            selected.append(item)
            used += cost
        warnings = ["context_items_trimmed"] if omitted else []
        return ContextSnapshot(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            research_id=request.research_id,
            query=request.query,
            as_of=request.as_of,
            token_budget=request.token_budget,
            estimated_tokens=used,
            items=selected,
            omitted_items=omitted,
            warnings=warnings,
        )


def estimate_tokens(text: str) -> int:
    # A deterministic upper-bound estimate that works without a tokenizer dependency.
    return max(1, (len(text) + 3) // 4)


# 中文无空格，纯 query.split() 会把整句当成一个 term，导致关键词检索在中文场景完全失效。
# 这里做中英混合切分：ASCII 段按 [a-z0-9]+ 取词/数字；CJK 连续段取字符 bigram（单字段保留字本身）。
_CJK_CLASS = "\u4e00-\u9fff"
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(f"[{_CJK_CLASS}]+")


def _tokenize(text: str) -> list[str]:
    """中英混合分词，供 BM25 检索使用。"""
    low = text.casefold()
    toks: list[str] = []
    for match in _ASCII_TOKEN_RE.finditer(low):
        toks.append(match.group())
    for run in _CJK_RUN_RE.findall(low):
        if len(run) == 1:
            toks.append(run)
            continue
        toks.extend(run[i : i + 2] for i in range(len(run) - 1))
    return toks


class _BM25Index:
    """轻量 BM25 倒排打分器（标准 IR 相关度，替代朴素"命中计数"打分）。

    为什么必须有它：金融研究记忆里同一主体下往往有上千条高度相似的事实，
    朴素命中计数会让大量文档得分完全相同，排序退化为 memory_id 字典序，
    事实召回率接近随机。BM25 通过 IDF 抑制"浦发银行/2021"这类共性词、
    放大"营业收入/问询函"这类判别词，从而把长上下文下的召回拉到可用水平。
    """

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self._tf: dict[str, Counter] = {}
        self._dl: dict[str, int] = {}
        self._df: Counter = Counter()
        self._len_sum = 0

    def index(self, key: str, tokens: list[str]) -> None:
        if key in self._tf:
            self.remove(key)
        tf = Counter(tokens)
        if not tf:
            return
        self._tf[key] = tf
        self._dl[key] = len(tokens)
        self._len_sum += len(tokens)
        for term in tf:
            self._df[term] += 1

    def remove(self, key: str) -> None:
        tf = self._tf.pop(key, None)
        if tf is None:
            return
        self._len_sum -= self._dl.pop(key, 0)
        for term in tf:
            self._df[term] -= 1
            if self._df[term] <= 0:
                del self._df[term]

    def avgdl(self) -> float:
        return (self._len_sum / len(self._tf)) if self._tf else 1.0

    def score(self, key: str, query_terms: list[str]) -> float:
        tf = self._tf.get(key)
        if not tf or not query_terms:
            return 0.0
        n_docs = len(self._tf)
        dl = self._dl.get(key, 0)
        avgdl = self.avgdl() or 1.0
        k1, b = self.k1, self.b
        norm = k1 * (1.0 - b + b * dl / avgdl)
        total = 0.0
        for term in query_terms:
            freq = tf.get(term, 0)
            if not freq:
                continue
            df = self._df.get(term, 0)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            total += idf * (freq * (k1 + 1.0)) / (freq + norm)
        return total


def _parse_time(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _effective_at(item: MemoryItem, as_of: str | None) -> bool:
    cutoff = _parse_time(as_of or datetime.now(timezone.utc))
    try:
        if _parse_time(item.observed_at) > cutoff:
            return False
        if item.valid_from and _parse_time(item.valid_from) > cutoff:
            return False
        if item.valid_to and _parse_time(item.valid_to) <= cutoff:
            return False
    except (TypeError, ValueError):
        return False
    return True


def _memory_score(
    item: MemoryItem, terms: list[str], bm25: _BM25Index | None = None
) -> tuple[float, int, float, int, str]:
    """排序键：相关度 → 记忆层级 → 置信度 → 是否有证据 → memory_id（保证确定性）。

    bm25 传入时使用 BM25 相关度；否则回退到朴素命中计数（兼容旧调用方，如 persistence.py）。
    """
    if bm25 is not None:
        relevance = bm25.score(item.memory_id, terms)
    else:
        haystack = " ".join([item.content, *item.subject_refs]).casefold()
        relevance = float(sum(term in haystack for term in terms))
    layer_weight = {"evidence": 5, "summary": 4, "semantic": 3, "episodic": 2, "working": 1}.get(
        item.layer, 0
    )
    return relevance, layer_weight, item.confidence, int(bool(item.evidence_refs)), item.memory_id


class InMemoryMemoryProvider(MemoryProvider):
    def __init__(self, use_bm25: bool = True) -> None:
        self.items: dict[str, MemoryItem] = {}
        self.use_bm25 = use_bm25
        self._bm25 = _BM25Index()
        self._indexed: dict[str, str] = {}  # memory_id -> 内容快照，内容变化即重建索引

    def _index_snapshot(self, item: MemoryItem) -> str:
        return f"{item.memory_id}|{item.content}|{' '.join(item.subject_refs)}"

    def _sync_index(self, item: MemoryItem) -> None:
        """按需（且幂等地）维护 BM25 索引；已撤销/已作废的记忆不参与检索。"""
        if not self.use_bm25:
            return
        if item.status in {"superseded", "retracted"}:
            self._bm25.remove(item.memory_id)
            self._indexed.pop(item.memory_id, None)
            return
        snapshot = self._index_snapshot(item)
        if self._indexed.get(item.memory_id) == snapshot:
            return
        tokens = _tokenize(" ".join([item.content, *item.subject_refs]))
        self._bm25.index(item.memory_id, tokens)
        self._indexed[item.memory_id] = snapshot

    def add(self, request: MemoryWriteRequest) -> MemoryItem:
        item = request.item
        if (
            item.status == "confirmed"
            and request.require_evidence_for_confirmation
            and not item.evidence_refs
        ):
            raise ValueError("memory_confirmation_requires_evidence")
        self.items[item.memory_id] = item
        self._sync_index(item)
        return item

    def search(self, request: MemorySearchRequest) -> list[MemoryItem]:
        candidates = [
            item
            for item in self.items.values()
            if item.tenant_id == request.tenant_id
            and item.user_id == request.user_id
            and item.research_id == request.research_id
            and item.status not in {"superseded", "retracted"}
            and _effective_at(item, request.as_of)
        ]
        if request.subject_refs:
            candidates = [
                item for item in candidates if set(request.subject_refs).intersection(item.subject_refs)
            ]
        if request.memory_types:
            candidates = [item for item in candidates if item.memory_type in request.memory_types]

        if not self.use_bm25:
            terms = [term for term in request.query.casefold().split() if term]
            return sorted(candidates, key=lambda item: _memory_score(item, terms), reverse=True)[
                : request.top_k
            ]

        for item in candidates:
            self._sync_index(item)
        # query 词 + 主体标识词（主体词入 query 侧，等价于原实现把 subject_refs 拼进 haystack）
        raw = " ".join([request.query, *(request.subject_refs or [])])
        terms = list(dict.fromkeys(_tokenize(raw)))
        return sorted(candidates, key=lambda item: _memory_score(item, terms, self._bm25), reverse=True)[
            : request.top_k
        ]

    def supersede(
        self, tenant_id: str, memory_id: str, user_id: str | None = None, research_id: str | None = None
    ) -> MemoryItem:
        item = self.items.get(memory_id)
        if (
            item is None
            or item.tenant_id != tenant_id
            or (user_id is not None and item.user_id != user_id)
            or (research_id is not None and item.research_id != research_id)
        ):
            raise ValueError("memory_not_found_or_scope_denied")
        updated = item.model_copy(update={"status": "superseded", "observed_at": datetime.now(timezone.utc)})
        self.items[memory_id] = updated
        self._sync_index(updated)  # 已作废记忆立即退出检索索引
        return updated

    def write_tool(self, request: MemoryWriteRequest) -> str:
        return self.add(request).model_dump_json()

    def search_tool(self, request: MemorySearchRequest) -> str:
        import json

        return json.dumps([item.model_dump(mode="json") for item in self.search(request)], ensure_ascii=False)
