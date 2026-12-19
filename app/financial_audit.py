from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Callable

from .contracts import (
    Calculation,
    CorrectionAction,
    Evidence,
    FinancialAuditRequest,
    FinancialDiagnosticReport,
    FinancialResponse,
    RiskSignal,
    RiskStatus,
    VersionSet,
)
from .financial_csv import ControlledCsvProvider
from .financial_skills.academic_models import build_academic_metrics
from .financial_skills.l0_metrics import build_financial_metrics, traces_to_calculations
from .financial_skills.l1_rules import evaluate_rules
from .financial_skills.l2_context import ContextProvider, route_context_probes
from .financial_skills.l3_attribution import (
    AttributionEngine,
    DeterministicAttributionEngine,
)
from .financial_skills.l4_report import validate_report
from .financial_skills.l5_court import build_audit_court_report

RULE_VERSION = "financial-rules@3"


def _legacy_signal(evaluation, calculation_ids: list[str], period: str) -> RiskSignal:
    status = RiskStatus.NEEDS_REVIEW if evaluation.triggered else RiskStatus.NOT_TRIGGERED
    calculation_refs = list(
        dict.fromkeys(
            [
                *evaluation.calculation_refs,
                *[
                    f"calculation-{metric}-{period}"
                    for metric in evaluation.metric_refs
                    if f"calculation-{metric}-{period}" in calculation_ids
                ],
            ]
        )
    )
    calculation_refs = [ref for ref in calculation_refs if ref in calculation_ids]
    return RiskSignal(
        artifact_id=f"risk-{evaluation.rule_id}",
        rule_id=evaluation.rule_id,
        label=evaluation.label,
        status=status,
        explanation=evaluation.reason + "；该风险信号不构成已证实欺诈。",
        evidence_refs=evaluation.evidence_refs,
        calculation_refs=calculation_refs,
    )


@dataclass(frozen=True)
class FinancialAuditAttempt:
    response: FinancialResponse | None
    attempts: int
    actions: list[CorrectionAction]
    error: str | None = None


def _validate_financial_response(response: FinancialResponse) -> None:
    evidence_ids = {item.artifact_id for item in response.evidence}
    calculation_ids = {item.artifact_id for item in response.calculations}
    if any(ref not in evidence_ids for item in response.facts for ref in item.evidence_refs):
        raise ValueError("financial_response_missing_evidence")
    if any(ref not in evidence_ids for item in response.calculations for ref in item.evidence_refs):
        raise ValueError("calculation_missing_evidence")
    if any(ref not in calculation_ids for item in response.risk_signals for ref in item.calculation_refs):
        raise ValueError("risk_signal_missing_calculation")


def run_financial_audit_with_recovery(
    request: FinancialAuditRequest,
    provider: ControlledCsvProvider,
    request_id: str,
    trace_id: str,
    *,
    max_attempts: int = 2,
    audit: Callable[..., FinancialResponse] | None = None,
    context_provider: ContextProvider | None = None,
    attribution_engine: AttributionEngine | None = None,
    enable_court_report: bool = False,
) -> FinancialAuditAttempt:
    if max_attempts < 1:
        raise ValueError("financial_recovery_max_attempts_invalid")
    audit_fn = audit or run_financial_audit
    actions: list[CorrectionAction] = []
    last_error: str | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            kwargs: dict[str, object] = {
                "request_id": f"{request_id}-{attempt}",
                "trace_id": f"{trace_id}-{attempt}",
            }
            parameters = inspect.signature(audit_fn).parameters
            if "context_provider" in parameters:
                kwargs["context_provider"] = context_provider
                kwargs["attribution_engine"] = attribution_engine
            if "enable_court_report" in parameters:
                kwargs["enable_court_report"] = enable_court_report
            response = audit_fn(request, provider, **kwargs)  # type: ignore[arg-type]
            _validate_financial_response(response)
            return FinancialAuditAttempt(response=response, attempts=attempt, actions=actions)
        except (OSError, ValueError) as exc:
            last_error = str(exc)
            error_code = str(exc)
            retryable = isinstance(exc, OSError)
            if not retryable:
                actions.append(
                    CorrectionAction(
                        kind="manual_review",
                        reason=last_error,
                        attempt=attempt,
                        origin="domain",
                        details={"error_code": error_code, "terminal_attempts": attempt},
                    )
                )
                return FinancialAuditAttempt(
                    response=None, attempts=attempt, actions=actions, error=last_error
                )
            if attempt < max_attempts:
                actions.append(
                    CorrectionAction(
                        kind="retry",
                        reason=last_error,
                        attempt=attempt,
                        origin="domain",
                        details={"error_code": error_code, "retry_owner": "domain"},
                    )
                )
            else:
                actions.append(
                    CorrectionAction(
                        kind="manual_review",
                        reason=last_error,
                        attempt=attempt,
                        origin="domain",
                        details={"error_code": error_code, "terminal_attempts": attempt},
                    )
                )
    return FinancialAuditAttempt(response=None, attempts=max_attempts, actions=actions, error=last_error)


def run_financial_audit(
    request: FinancialAuditRequest,
    provider: ControlledCsvProvider,
    request_id: str = "audit-1",
    trace_id: str = "trace-1",
    context_provider: ContextProvider | None = None,
    attribution_engine: AttributionEngine | None = None,
    enable_court_report: bool = False,
) -> FinancialResponse:
    facts = provider.load(request)
    metrics = build_financial_metrics(request.company_id, facts)
    matrix = evaluate_rules(metrics)
    context = route_context_probes(
        matrix.evaluations,
        request.company_id,
        metrics.periods[-1] if metrics.periods else request.period_to,
        context_provider,
        as_of=request.as_of,
    )
    attribution = (attribution_engine or DeterministicAttributionEngine()).attribute(metrics, matrix, context)
    academic_metrics, academic_calculations = build_academic_metrics(metrics)
    raw_calculations = [
        Calculation(
            artifact_id=f"calculation-raw-{subject}-{period}",
            formula="raw financial fact",
            input_refs=metrics.raw_metric_refs.get(subject, {}).get(period, []),
            result=value,
            unit="CNY",
            calculation_version=metrics.calculation_version,
            evidence_refs=metrics.raw_evidence_refs.get(subject, {}).get(period, []),
        )
        for subject, periods in metrics.values.items()
        for period, value in periods.items()
        if value is not None and metrics.raw_metric_refs.get(subject, {}).get(period)
    ]
    calculations = [*raw_calculations, *traces_to_calculations(metrics), *academic_calculations]
    evidence = [fact.evidence for fact in facts]
    evidence_ids = {item.artifact_id for item in evidence}
    for item in context:
        for ref in item.evidence_refs:
            if ref in evidence_ids:
                continue
            evidence.append(
                Evidence(
                    artifact_id=ref,
                    source_id=ref,
                    source_type="report",
                    locator=item.locator,
                    data_version=item.data_version or provider.data_version,
                    authorization_ref=item.authorization_ref
                    or str(
                        getattr(context_provider, "authorization_ref", "context-provider")
                        or "context-provider"
                    ),
                    source_revision=item.source_revision or provider.source_revision,
                )
            )
            evidence_ids.add(ref)
    calculation_ids = [item.artifact_id for item in calculations]
    analysis_period = metrics.periods[-1] if metrics.periods else request.period_to
    signals = [
        _legacy_signal(item, calculation_ids, analysis_period)
        for item in matrix.evaluations
        if item.triggered or item.severity.value in {"数据不足", "需上下文"}
    ]
    warnings = [{"code": "financial_metric", "message": warning} for warning in metrics.warnings]
    warnings.extend({"code": "context_probe", "message": item.warning} for item in context if item.warning)
    versions = VersionSet(
        code="deepagents-finance@2",
        data=provider.data_version,
        model="unconfigured",
        prompt="progressive-financial-skill@1",
        tools="financial-tools@2",
        rules=RULE_VERSION,
    )
    court_report = (
        build_audit_court_report(metrics, matrix, context, versions) if enable_court_report else None
    )
    report = FinancialDiagnosticReport(
        company_id=request.company_id,
        company_name=request.company_name,
        analysis_period=analysis_period,
        financial_metrics=metrics,
        academic_metrics=academic_metrics,
        risk_matrix=matrix,
        context_evidence=context,
        attribution=attribution,
        calculations=calculations,
        evidence=evidence,
        warnings=[item["message"] for item in warnings],
        versions=versions,
        next_checks=attribution.uncertainty,
        court_report=court_report,
    )
    report = validate_report(report)
    return FinancialResponse(
        request_id=request_id,
        trace_id=trace_id,
        facts=[fact.metric for fact in facts],
        calculations=calculations,
        risk_signals=signals,
        evidence=evidence,
        warnings=warnings,
        versions=versions,
        progressive_report=report,
    )
