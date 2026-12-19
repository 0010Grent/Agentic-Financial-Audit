from __future__ import annotations

from typing import Literal

from ..contracts import (
    AuditCourtArgument,
    AuditCourtCounterfactual,
    AuditCourtFinding,
    AuditCourtReport,
    ContextEvidence,
    FinancialMetrics,
    RiskMatrix,
    RuleSeverity,
    VersionSet,
)


def build_audit_court_report(
    metrics: FinancialMetrics, matrix: RiskMatrix, context: list[ContextEvidence], versions: VersionSet
) -> AuditCourtReport:
    available = [item for item in context if item.status in {"available", "extracted"}]
    context_refs = [ref for item in available for ref in item.evidence_refs]
    prosecutor: list[AuditCourtArgument] = []
    defender: list[AuditCourtArgument] = []
    counterfactuals: list[AuditCourtCounterfactual] = []
    findings: list[AuditCourtFinding] = []
    for evaluation in matrix.evaluations:
        if evaluation.triggered:
            argument_id = f"charge-{evaluation.rule_id}"
            prosecutor.append(
                AuditCourtArgument(
                    argument_id=argument_id,
                    title=evaluation.label,
                    statement=f"{evaluation.reason}；该项仅构成待核验风险信号。",
                    rule_refs=[evaluation.rule_id],
                    calculation_refs=evaluation.calculation_refs,
                    evidence_refs=evaluation.evidence_refs,
                    status="supported" if evaluation.evidence_refs else "needs_review",
                )
            )
            relevant_context = [item for item in available if item.probe.rule_id == evaluation.rule_id]
            relevant_context_refs = [ref for item in relevant_context for ref in item.evidence_refs]
            check_id = f"counterfactual-{evaluation.rule_id}"
            counterfactuals.append(
                AuditCourtCounterfactual(
                    check_id=check_id,
                    intervention="加入与该规则匹配的经营性解释和上下文证据",
                    result="risk_reduced" if relevant_context else "not_evaluable",
                    explanation="已有与该规则匹配的上下文可用于部分解释，但不能删除原始风险信号。"
                    if relevant_context
                    else "缺少与该规则匹配的上下文，无法完成反事实核验。",
                    evidence_refs=relevant_context_refs,
                    calculation_refs=evaluation.calculation_refs,
                )
            )
            disposition: Literal[
                "needs_review", "partially_explained", "insufficient_evidence", "not_triggered"
            ] = "partially_explained" if relevant_context else "needs_review"
            findings.append(
                AuditCourtFinding(
                    finding_id=f"finding-{evaluation.rule_id}",
                    title=evaluation.label,
                    disposition=disposition,
                    residual_severity=evaluation.severity,
                    rationale="保留结构化风险信号；经营性解释不足以形成确定结论。",
                    argument_refs=[argument_id],
                    counterfactual_refs=[check_id],
                    evidence_refs=list(dict.fromkeys([*evaluation.evidence_refs, *relevant_context_refs])),
                    next_checks=["核查附注、审计报告和问询函原文", "复核客户、供应商和关联方明细"],
                )
            )
        elif evaluation.severity == RuleSeverity.NEEDS_CONTEXT:
            argument_id = f"charge-{evaluation.rule_id}"
            prosecutor.append(
                AuditCourtArgument(
                    argument_id=argument_id,
                    title=evaluation.label,
                    statement="该规则依赖外部文本，当前仅标记为需要上下文核验。",
                    rule_refs=[evaluation.rule_id],
                    calculation_refs=evaluation.calculation_refs,
                    status="not_available",
                )
            )
            findings.append(
                AuditCourtFinding(
                    finding_id=f"finding-{evaluation.rule_id}",
                    title=evaluation.label,
                    disposition="insufficient_evidence",
                    residual_severity=evaluation.severity,
                    rationale="没有足够文本证据支持确定判断。",
                    argument_refs=[argument_id],
                    next_checks=["补充授权附注、审计报告或问询函"],
                )
            )
    defender.extend(
        AuditCourtArgument(
            argument_id=f"motion-{index}",
            title="经营性解释候选",
            statement=text,
            status="needs_review" if available else "not_available",
        )
        for index, text in enumerate(
            [
                "扩产、研发投入或信用政策变化可能解释部分现金流波动。",
                "行业周期和客户回款节奏需要结合外部资料复核。",
            ],
            start=1,
        )
    )
    uncertainty = ["庭审式报告仅表达待核验风险，不构成已证实欺诈、违法或审计结论。"]
    if not available:
        uncertainty.append("L2 上下文不可用，辩方解释和反事实核验不完整。")
    return AuditCourtReport(
        company_id=metrics.company_id,
        analysis_period=metrics.periods[-1] if metrics.periods else "unknown",
        prosecutor=prosecutor,
        defender=defender,
        counterfactuals=counterfactuals,
        lead_judge=findings,
        uncertainty=uncertainty,
        evidence_refs=list(
            dict.fromkeys([*context_refs, *(ref for item in prosecutor for ref in item.evidence_refs)])
        ),
        versions=versions,
    )
