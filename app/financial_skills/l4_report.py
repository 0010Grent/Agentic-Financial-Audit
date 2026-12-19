from __future__ import annotations

from ..contracts import FinancialDiagnosticReport


def validate_report(report: FinancialDiagnosticReport) -> FinancialDiagnosticReport:
    evidence_ids = {item.artifact_id for item in report.evidence}
    calculation_ids = {item.artifact_id for item in report.calculations}
    if len(evidence_ids) != len(report.evidence):
        raise ValueError("financial_report_duplicate_evidence")
    for metric in report.financial_metrics.traces:
        unknown = set(metric.evidence_refs) - evidence_ids
        if unknown:
            raise ValueError(f"financial_report_missing_metric_evidence:{','.join(sorted(unknown))}")
    metric_ids = {ref for trace in report.financial_metrics.traces for ref in trace.input_refs}
    metric_ids.update(
        ref
        for refs in report.financial_metrics.raw_metric_refs.values()
        for periods in refs.values()
        for ref in periods
    )
    metric_ids.update(trace.name for trace in report.financial_metrics.traces)
    for calculation in report.calculations:
        unknown_evidence = set(calculation.evidence_refs) - evidence_ids
        if unknown_evidence:
            raise ValueError(
                f"financial_report_missing_calculation_evidence:{','.join(sorted(unknown_evidence))}"
            )
        unknown_inputs = set(calculation.input_refs) - metric_ids
        if unknown_inputs:
            raise ValueError(f"financial_report_missing_calculation_input:{','.join(sorted(unknown_inputs))}")
    calculation_ids = {item.artifact_id for item in report.calculations}
    for academic in report.academic_metrics.values():
        if set(academic.evidence_refs) - evidence_ids:
            raise ValueError("financial_report_missing_academic_evidence")
        if set(academic.calculation_refs) - calculation_ids:
            raise ValueError("financial_report_missing_academic_calculation")
    for evaluation in report.risk_matrix.evaluations:
        if set(evaluation.calculation_refs) - calculation_ids:
            raise ValueError("financial_report_missing_rule_calculation")
        unknown = set(evaluation.evidence_refs) - evidence_ids
        if unknown:
            raise ValueError(f"financial_report_missing_rule_evidence:{','.join(sorted(unknown))}")
    if report.court_report is not None:
        court = report.court_report
        known_argument_ids = {item.argument_id for item in [*court.prosecutor, *court.defender]}
        known_counterfactual_ids = {item.check_id for item in court.counterfactuals}
        for argument in [*court.prosecutor, *court.defender]:
            if set(argument.evidence_refs) - evidence_ids:
                raise ValueError("financial_report_missing_court_argument_evidence")
            if set(argument.calculation_refs) - calculation_ids:
                raise ValueError("financial_report_missing_court_argument_calculation")
        for check in court.counterfactuals:
            if set(check.evidence_refs) - evidence_ids or set(check.calculation_refs) - calculation_ids:
                raise ValueError("financial_report_missing_court_counterfactual_ref")
        for finding in court.lead_judge:
            if (
                set(finding.argument_refs) - known_argument_ids
                or set(finding.counterfactual_refs) - known_counterfactual_ids
                or set(finding.evidence_refs) - evidence_ids
            ):
                raise ValueError("financial_report_missing_court_finding_ref")
        if set(court.evidence_refs) - evidence_ids:
            raise ValueError("financial_report_missing_court_evidence")
    unknown_graph = set(report.attribution.evidence_refs) - evidence_ids
    if unknown_graph:
        raise ValueError(f"financial_report_missing_attribution_evidence:{','.join(sorted(unknown_graph))}")
    return FinancialDiagnosticReport.model_validate(report.model_dump())
