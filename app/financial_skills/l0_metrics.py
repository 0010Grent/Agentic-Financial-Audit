from __future__ import annotations

from collections import defaultdict
from typing import Iterable, Literal, cast

from ..contracts import Calculation, FinancialMetrics, MetricTrace
from ..financial_csv import FinancialFact

METRICS_VERSION = "financial-metrics@1"


_SUBJECT_ALIASES = {
    "revenue": "tot_oper_rev",
    "operating_revenue": "oper_rev",
    "net_income": "net_profit_excl_min_int_inc",
    "non_gaap_net_income": "net_profit_after_ded_nr_lp",
    "cost_of_revenue": "less_oper_cost",
    "operating_expense": "oper_exp",
    "selling_expense": "less_selling_dist_exp",
    "admin_expense": "less_gerl_admin_exp",
    "financial_expense": "less_fin_exp",
    "interest_income": "fin_exp_int_inc",
    "interest_expense": "stmnote_finexp",
    "rd_expense": "rd_expense",
    "impairment_loss": "less_impair_loss_assets",
    "non_operating_revenue": "plus_non_oper_rev",
    "non_operating_expense": "less_non_oper_exp",
    "total_profit": "tot_profit",
    "income_tax": "inc_tax",
    "current_assets": "tot_cur_assets",
    "current_liabilities": "tot_cur_liab",
    "total_liabilities": "tot_liab",
    "depreciation": "depr_fa_coga_dpba",
    "credit_impairment_loss": "credit_impairment_loss",
    "operating_profit": "oper_profit",
    "operating_cash_inflow": "stot_cash_inflows_oper_act",
    "operating_cash_flow": "net_cash_flows_oper_act",
    "capex": "cash_pay_acq_const_fiolta",
    "borrowings_received": "cash_recp_borrow",
    "dividend_interest_paid": "cash_pay_dist_dpcp_int_exp",
    "net_cash_increase": "net_incr_cash_cash_equ",
    "indirect_operating_cash_flow": "im_net_cash_flows_oper_act",
    "inventory": "inventories",
    "accounts_receivable": "acct_rcv",
    "contractual_assets": "contractual_assets",
    "other_receivables": "oth_rcv",
    "prepayments": "prepay",
    "cash": "monetary_cap",
    "fixed_assets": "fix_assets",
    "construction_in_progress": "const_in_prog",
    "intangible_assets": "intang_assets",
    "r_and_d_costs": "r_and_d_costs",
    "goodwill": "goodwill",
    "short_term_debt": "st_borrow",
    "long_term_debt": "lt_borrow",
    "bonds_payable": "bonds_payable",
    "total_assets": "tot_assets",
    "undistributed_profit": "undistributed_profit",
    "shareholders_equity": "tot_shrhldr_eqy_excl_min_int",
    "cash_change": "net_incr_cash_cash_equ",
    "total_current_assets": "tot_cur_assets",
    "total_current_liabilities": "tot_cur_liab",
    "total_equity": "tot_shrhldr_eqy_excl_min_int",
    "non_current_liabilities_due_within_1y": "non_cur_liab_due_within_1y",
}


def _fact_map(facts: Iterable[FinancialFact]) -> dict[tuple[str, str], FinancialFact]:
    result: dict[tuple[str, str], FinancialFact] = {}
    for item in facts:
        key = (_SUBJECT_ALIASES.get(item.subject_code, item.subject_code), item.period)
        if key in result:
            raise ValueError(f"financial_fact_duplicate:{key[0]}:{key[1]}")
        result[key] = item
    return result


def _trace(
    name: str,
    period: str,
    value: float | None,
    formula: str,
    inputs: dict[str, FinancialFact | None],
    *,
    unit: str = "ratio",
    status: Literal["ok", "missing", "zero_denominator", "invalid_base"] = "ok",
) -> MetricTrace:
    raw = {key: item.value if item else None for key, item in inputs.items()}
    input_refs = [
        ref for item in inputs.values() if item for ref in (item.metric_refs or (item.metric.artifact_id,))
    ]
    refs = [
        ref
        for item in inputs.values()
        if item
        for ref in (item.evidence_refs or (item.evidence.artifact_id,))
    ]
    return MetricTrace(
        name=name,
        period=period,
        value=value,
        unit=unit,
        formula=formula,
        raw_inputs=raw,
        input_refs=list(dict.fromkeys(input_refs)),
        evidence_refs=list(dict.fromkeys(refs)),
        status=status,
    )


def _ratio(
    name: str, period: str, numerator: FinancialFact | None, denominator: FinancialFact | None, formula: str
) -> MetricTrace:
    if numerator is None or denominator is None or numerator.value is None or denominator.value is None:
        return _trace(
            name,
            period,
            None,
            formula,
            {"numerator": numerator, "denominator": denominator},
            status="missing",
        )
    if abs(denominator.value) < 1e-12:
        return _trace(
            name,
            period,
            None,
            formula,
            {"numerator": numerator, "denominator": denominator},
            status="zero_denominator",
        )
    return _trace(
        name,
        period,
        numerator.value / denominator.value,
        formula,
        {"numerator": numerator, "denominator": denominator},
    )


def _growth(
    name: str, period: str, current: FinancialFact | None, prior: FinancialFact | None, formula: str
) -> MetricTrace:
    if current is None or prior is None or current.value is None or prior.value is None:
        return _trace(name, period, None, formula, {"current": current, "prior": prior}, status="missing")
    if abs(prior.value) < 1e-12:
        return _trace(
            name, period, None, formula, {"current": current, "prior": prior}, status="zero_denominator"
        )
    if prior.value < 0:
        return _trace(
            name,
            period,
            (current.value - prior.value) / abs(prior.value),
            formula,
            {"current": current, "prior": prior},
            status="invalid_base",
        )
    return _trace(
        name,
        period,
        (current.value - prior.value) / prior.value,
        formula,
        {"current": current, "prior": prior},
    )


def _trace_difference(
    name: str, period: str, left: MetricTrace, right: MetricTrace, formula: str
) -> MetricTrace:
    status: Literal["ok", "missing", "zero_denominator", "invalid_base"] = (
        "ok"
        if left.status == right.status == "ok" and left.value is not None and right.value is not None
        else ("invalid_base" if "invalid_base" in {left.status, right.status} else "missing")
    )
    value = (
        left.value - right.value
        if status == "ok" and left.value is not None and right.value is not None
        else None
    )
    return MetricTrace(
        name=name,
        period=period,
        value=value,
        formula=formula,
        raw_inputs={"left": left.value, "right": right.value},
        input_refs=list(dict.fromkeys([*left.input_refs, *right.input_refs])),
        evidence_refs=list(dict.fromkeys([*left.evidence_refs, *right.evidence_refs])),
        status=status,
    )


def build_financial_metrics(company_id: str, facts: Iterable[FinancialFact]) -> FinancialMetrics:
    fact_list = list(facts)
    index = _fact_map(fact_list)
    periods = sorted({item.period for item in fact_list})
    values: dict[str, dict[str, float | None]] = defaultdict(dict)
    traces: list[MetricTrace] = []
    raw_evidence_refs: dict[str, dict[str, list[str]]] = defaultdict(dict)
    raw_metric_refs: dict[str, dict[str, list[str]]] = defaultdict(dict)
    for item in fact_list:
        subject = _SUBJECT_ALIASES.get(item.subject_code, item.subject_code)
        values[subject][item.period] = item.value
        raw_evidence_refs[subject][item.period] = list(
            dict.fromkeys((*item.evidence_refs, item.evidence.artifact_id))
        )
        raw_metric_refs[subject][item.period] = list(
            dict.fromkeys((*item.metric_refs, item.metric.artifact_id))
        )
    for period_index, period in enumerate(periods):

        def f(subject: str) -> FinancialFact | None:
            return index.get((subject, period))

        revenue, cost = f("tot_oper_rev"), f("less_oper_cost")
        total_assets = f("tot_assets")
        traces.extend(
            [
                _ratio(
                    "cash_receipt_ratio",
                    period,
                    f("stot_cash_inflows_oper_act"),
                    revenue,
                    "stot_cash_inflows_oper_act / tot_oper_rev",
                ),
                _ratio(
                    "net_cash_profit_ratio",
                    period,
                    f("net_cash_flows_oper_act"),
                    f("net_profit_excl_min_int_inc"),
                    "net_cash_flows_oper_act / net_profit_excl_min_int_inc",
                ),
                _ratio(
                    "gross_margin",
                    period,
                    _derived_fact(revenue, cost, "gross_profit", lambda a, b: a - b),
                    revenue,
                    "(tot_oper_rev - less_oper_cost) / tot_oper_rev",
                ),
                _ratio(
                    "other_receivables_to_assets", period, f("oth_rcv"), total_assets, "oth_rcv / tot_assets"
                ),
                _ratio(
                    "receivables_to_assets",
                    period,
                    _sum_fact(f("acct_rcv"), f("contractual_assets"), "receivables"),
                    total_assets,
                    "(acct_rcv + contractual_assets) / tot_assets",
                ),
                _ratio(
                    "cash_to_assets", period, f("monetary_cap"), total_assets, "monetary_cap / tot_assets"
                ),
                _ratio(
                    "debt_to_assets",
                    period,
                    _sum_facts([f("st_borrow"), f("lt_borrow"), f("bonds_payable")], "interest_bearing_debt"),
                    total_assets,
                    "(st_borrow + lt_borrow + bonds_payable) / tot_assets",
                ),
                _ratio(
                    "interest_income_to_cash",
                    period,
                    f("fin_exp_int_inc"),
                    f("monetary_cap"),
                    "fin_exp_int_inc / monetary_cap",
                ),
                _ratio(
                    "inventory_to_assets", period, f("inventories"), total_assets, "inventories / tot_assets"
                ),
                _ratio(
                    "construction_to_assets",
                    period,
                    f("const_in_prog"),
                    total_assets,
                    "const_in_prog / tot_assets",
                ),
                _ratio("goodwill_to_assets", period, f("goodwill"), total_assets, "goodwill / tot_assets"),
                _ratio(
                    "goodwill_to_equity",
                    period,
                    f("goodwill"),
                    f("tot_shrhldr_eqy_excl_min_int"),
                    "goodwill / tot_shrhldr_eqy_excl_min_int",
                ),
                _ratio(
                    "impairment_to_revenue",
                    period,
                    _sum_fact(f("less_impair_loss_assets"), f("credit_impairment_loss"), "total_impairment"),
                    revenue,
                    "(less_impair_loss_assets + credit_impairment_loss) / tot_oper_rev",
                ),
                _ratio("effective_tax_rate", period, f("inc_tax"), f("tot_profit"), "inc_tax / tot_profit"),
                _ratio(
                    "non_operating_profit_ratio",
                    period,
                    _difference(f("plus_non_oper_rev"), f("less_non_oper_exp"), "non_operating_net"),
                    f("tot_profit"),
                    "(plus_non_oper_rev - less_non_oper_exp) / tot_profit",
                ),
                _ratio(
                    "expense_ratio",
                    period,
                    _sum_fact(f("less_selling_dist_exp"), f("less_gerl_admin_exp"), "selling_admin_expense"),
                    revenue,
                    "(less_selling_dist_exp + less_gerl_admin_exp) / tot_oper_rev",
                ),
            ]
        )
        cfo, capex = f("net_cash_flows_oper_act"), f("cash_pay_acq_const_fiolta")
        if cfo and capex and cfo.value is not None and capex.value is not None:
            values["free_cash_flow"][period] = cfo.value - capex.value
            traces.append(
                _trace(
                    "free_cash_flow",
                    period,
                    cfo.value - capex.value,
                    "net_cash_flows_oper_act - cash_pay_acq_const_fiolta",
                    {"operating_cash_flow": cfo, "capex": capex},
                    unit="CNY",
                )
            )
        else:
            traces.append(
                _trace(
                    "free_cash_flow",
                    period,
                    None,
                    "net_cash_flows_oper_act - cash_pay_acq_const_fiolta",
                    {"operating_cash_flow": cfo, "capex": capex},
                    unit="CNY",
                    status="missing",
                )
            )
        if period_index:
            prior = periods[period_index - 1]
            for subject, metric_name in (
                ("tot_oper_rev", "revenue_yoy"),
                ("acct_rcv", "receivables_yoy"),
                ("inventories", "inventory_yoy"),
                ("oth_rcv", "other_receivables_yoy"),
                ("intang_assets", "intangibles_yoy"),
                ("r_and_d_costs", "development_costs_yoy"),
            ):
                traces.append(
                    _growth(
                        metric_name,
                        period,
                        index.get((subject, period)),
                        index.get((subject, prior)),
                        f"({subject}_current - {subject}_prior) / {subject}_prior",
                    )
                )
            revenue_growth = next(
                trace for trace in traces if trace.name == "revenue_yoy" and trace.period == period
            )
            receivables_growth = next(
                trace for trace in traces if trace.name == "receivables_yoy" and trace.period == period
            )
            traces.append(
                _trace_difference(
                    "receivables_revenue_growth_gap",
                    period,
                    receivables_growth,
                    revenue_growth,
                    "receivables_yoy - revenue_yoy",
                )
            )
    warnings = [f"{trace.name}:{trace.status}" for trace in traces if trace.status != "ok"]
    return FinancialMetrics(
        company_id=company_id,
        periods=periods,
        values=dict(values),
        traces=traces,
        raw_evidence_refs={key: dict(value) for key, value in raw_evidence_refs.items()},
        raw_metric_refs={key: dict(value) for key, value in raw_metric_refs.items()},
        warnings=warnings,
        calculation_version=METRICS_VERSION,
    )


def _derived_fact(
    left: FinancialFact | None, right: FinancialFact | None, subject: str, operation
) -> FinancialFact | None:
    if not left or not right or left.value is None or right.value is None:
        return None
    evidence_refs = tuple(
        dict.fromkeys(
            (*left.evidence_refs, left.evidence.artifact_id, *right.evidence_refs, right.evidence.artifact_id)
        )
    )
    metric_refs = tuple(
        dict.fromkeys(
            (*left.metric_refs, left.metric.artifact_id, *right.metric_refs, right.metric.artifact_id)
        )
    )
    return FinancialFact(
        subject,
        subject,
        left.period,
        operation(left.value, right.value),
        left.evidence,
        left.metric,
        evidence_refs=evidence_refs,
        metric_refs=metric_refs,
    )


def _difference(
    left: FinancialFact | None, right: FinancialFact | None, subject: str
) -> FinancialFact | None:
    return _derived_fact(left, right, subject, lambda a, b: a - b)


def _sum_fact(left: FinancialFact | None, right: FinancialFact | None, subject: str) -> FinancialFact | None:
    return _derived_fact(left, right, subject, lambda a, b: a + b)


def _sum_facts(items: list[FinancialFact | None], subject: str) -> FinancialFact | None:
    valid_items = [item for item in items if item is not None and item.value is not None]
    if len(valid_items) != len(items) or not valid_items:
        return None
    first = valid_items[0]
    values = [item.value for item in valid_items]
    if any(value is None for value in values):
        return None
    evidence_refs = tuple(
        dict.fromkeys(ref for item in valid_items for ref in (*item.evidence_refs, item.evidence.artifact_id))
    )
    metric_refs = tuple(
        dict.fromkeys(ref for item in valid_items for ref in (*item.metric_refs, item.metric.artifact_id))
    )
    return FinancialFact(
        subject,
        subject,
        first.period,
        sum(cast(list[float], values)),
        first.evidence,
        first.metric,
        evidence_refs=evidence_refs,
        metric_refs=metric_refs,
    )


def traces_to_calculations(metrics: FinancialMetrics) -> list[Calculation]:
    return [
        Calculation(
            artifact_id=f"calculation-{trace.name}-{trace.period}",
            formula=trace.formula,
            input_refs=trace.input_refs,
            result=trace.value,
            unit=trace.unit,
            calculation_version=metrics.calculation_version,
            evidence_refs=trace.evidence_refs,
        )
        for trace in metrics.traces
        if trace.value is not None
    ]
