from __future__ import annotations

from typing import Iterable, Protocol

from ..contracts import ContextEvidence, ContextProbeRequest, RuleEvaluation

CONTEXT_ROUTES = {
    "D-01b": ("财报附注-应收账款", ["赊销", "货款", "回款"]),
    "A-02": ("财报附注-收入与成本", ["毛利率", "行业", "客户"]),
    "A-05": ("财报附注-分部信息", ["海外", "境外", "分部毛利率"]),
    "C-03": ("财报附注-其他应收款", ["前五大", "关联方", "账龄"]),
    "E-01": ("财报附注-关联方交易", ["关联交易", "交易金额"]),
    "E-02": ("财报附注-客户与供应商", ["前五大客户", "关联方"]),
    "E-03": ("财报附注-其他应收款", ["资金占用", "关联方"]),
    "T-01": ("审计报告", ["审计意见", "保留", "无法表示"]),
    "T-02": ("监管问询函", ["问询", "收入确认", "财务造假"]),
    "T-03": ("财报附注", ["会计差错", "会计政策", "诉讼"]),
}


class ContextProvider(Protocol):
    def retrieve(self, request: ContextProbeRequest) -> ContextEvidence: ...


class NullContextProvider:
    def retrieve(self, request: ContextProbeRequest) -> ContextEvidence:
        return ContextEvidence(
            probe=request, status="not_available", warning="未提供附注、审计报告或问询函文本"
        )


def route_context_probes(
    evaluations: Iterable[RuleEvaluation],
    company_id: str,
    period: str,
    provider: ContextProvider | None = None,
    *,
    as_of: str | None = None,
) -> list[ContextEvidence]:
    provider = provider or NullContextProvider()
    results: list[ContextEvidence] = []
    for evaluation in evaluations:
        if evaluation.rule_id not in CONTEXT_ROUTES:
            continue
        section, terms = CONTEXT_ROUTES[evaluation.rule_id]
        request = ContextProbeRequest(
            rule_id=evaluation.rule_id,
            company_id=company_id,
            period=period,
            section=section,
            query_terms=terms,
            as_of=as_of,
        )
        results.append(provider.retrieve(request))
    return results
