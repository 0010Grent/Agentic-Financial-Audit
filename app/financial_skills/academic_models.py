from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Literal, cast

from ..contracts import AcademicMetricResult, Calculation, FinancialMetrics

MODEL_VERSION = "financial-academic-proxies@1"
AcademicStatus = Literal["ok", "missing", "not_evaluable"]


@dataclass(frozen=True)
class _Input:
    name: str
    value: float | None
    metric_refs: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()


def _raw(metrics: FinancialMetrics, name: str, period: str) -> _Input:
    return _Input(
        name=name,
        value=metrics.values.get(name, {}).get(period),
        metric_refs=tuple(metrics.raw_metric_refs.get(name, {}).get(period, [])),
        evidence_refs=tuple(metrics.raw_evidence_refs.get(name, {}).get(period, [])),
    )


def _combine(items: Iterable[_Input], name: str, operation) -> _Input:
    values = list(items)
    metric_refs = tuple(dict.fromkeys(ref for item in values for ref in item.metric_refs))
    evidence_refs = tuple(dict.fromkeys(ref for item in values for ref in item.evidence_refs))
    if any(item.value is None for item in values):
        return _Input(name, None, metric_refs, evidence_refs)
    return _Input(name, operation([cast(float, item.value) for item in values]), metric_refs, evidence_refs)


def _sum(metrics: FinancialMetrics, names: Iterable[str], period: str, name: str) -> _Input:
    return _combine((_raw(metrics, item, period) for item in names), name, sum)


def _difference(left: _Input, right: _Input, name: str) -> _Input:
    return _combine((left, right), name, lambda values: values[0] - values[1])


def _ratio(left: _Input, right: _Input) -> tuple[float | None, str]:
    if left.value is None or right.value is None:
        return None, "missing"
    if abs(right.value) < 1e-12:
        return None, "zero_denominator"
    return left.value / right.value, "ok"


def _indexed(
    current: float | None, previous: float | None, current_status: str, previous_status: str
) -> tuple[float | None, str]:
    if current is None or previous is None:
        if "zero_denominator" in {current_status, previous_status}:
            return None, "zero_denominator"
        return None, "missing"
    if abs(previous) < 1e-12:
        return None, "zero_denominator"
    return current / previous, "ok"


def _refs(items: Iterable[_Input]) -> tuple[list[str], list[str]]:
    values = list(items)
    return (
        list(dict.fromkeys(ref for item in values for ref in item.metric_refs)),
        list(dict.fromkeys(ref for item in values for ref in item.evidence_refs)),
    )


def _calculation(
    model: str, component: str, period: str, formula: str, result: float, inputs: Iterable[_Input]
) -> Calculation:
    metric_refs, evidence_refs = _refs(inputs)
    return Calculation(
        artifact_id=f"calculation-{model}-{component}-{period}",
        formula=formula,
        input_refs=metric_refs,
        result=result,
        unit="ratio",
        calculation_version=MODEL_VERSION,
        evidence_refs=evidence_refs,
    )


def _result(
    *,
    model_id: str,
    variant: str,
    period: str,
    value: float | None,
    status: AcademicStatus,
    threshold: str,
    formula: str,
    factors: dict[str, float | None],
    factor_status: dict[str, str],
    interpretation: str,
    calculations: list[Calculation],
    inputs: Iterable[_Input],
    warnings: list[str] | None = None,
) -> AcademicMetricResult:
    metric_refs, evidence_refs = _refs(inputs)
    return AcademicMetricResult(
        model_id=model_id,
        variant=variant,
        period=period,
        value=value,
        status=status,
        threshold=threshold,
        formula=formula,
        factors=factors,
        factor_status=factor_status,
        interpretation=interpretation,
        input_refs=metric_refs,
        calculation_refs=[item.artifact_id for item in calculations],
        evidence_refs=evidence_refs,
        calculation_version=MODEL_VERSION,
        warnings=warnings or [],
    )


def build_academic_metrics(
    metrics: FinancialMetrics,
) -> tuple[dict[str, AcademicMetricResult], list[Calculation]]:
    period = metrics.periods[-1] if metrics.periods else "unknown"
    previous = metrics.periods[-2] if len(metrics.periods) > 1 else None
    if not metrics.periods:
        return {
            model_id: _result(
                model_id=model_id,
                variant=variant,
                period=period,
                value=None,
                status="not_evaluable",
                threshold=threshold,
                formula=formula,
                factors={},
                factor_status={},
                interpretation="缺少报告期，无法计算。",
                calculations=[],
                inputs=[],
                warnings=["academic_metrics_no_period"],
            )
            for model_id, variant, threshold, formula in _MODEL_SPECS
        }, []

    builders = (
        ("beneish_m_score", _beneish(metrics, period, previous)),
        ("altman_z_score", _altman(metrics, period)),
        ("dechow_accruals", _dechow(metrics, period)),
        ("book_tax_rate", _book_tax(metrics, period)),
    )
    results: dict[str, AcademicMetricResult] = {}
    calculations: list[Calculation] = []
    for key, (result, model_calculations) in builders:
        results[key] = result
        calculations.extend(model_calculations)
    return results, calculations


_MODEL_SPECS = (
    (
        "beneish_m_score",
        "beneish-style-8-factor",
        "M > -1.78 is a screening signal",
        "M-score weighted factor formula",
    ),
    (
        "altman_z_score",
        "altman-variant",
        "Z < 1.81 is a distress screening signal",
        "1.2X1+1.4X2+3.3X3+.6X4+.999X5",
    ),
    (
        "dechow_accruals",
        "dechow-accrual-proxy",
        "accruals/TA > .08 and working-capital/TA > .25",
        "(net_income-operating_cash_flow)/assets",
    ),
    (
        "book_tax_rate",
        "book-tax-rate-proxy",
        "profit > 50m and effective tax rate < 5%",
        "income_tax/total_profit",
    ),
)


def _beneish(
    metrics: FinancialMetrics, period: str, previous: str | None
) -> tuple[AcademicMetricResult, list[Calculation]]:
    if previous is None:
        return _result(
            model_id="beneish_m_score",
            variant="beneish-style-8-factor",
            period=period,
            value=None,
            status="not_evaluable",
            threshold="M > -1.78 is a screening signal",
            formula="M-score weighted factor formula",
            factors={},
            factor_status={},
            interpretation="缺少上一期数据，无法计算跨期指标。",
            calculations=[],
            inputs=[],
            warnings=["beneish_previous_period_missing"],
        ), []

    current = {
        name: _raw(metrics, name, period)
        for name in (
            "tot_oper_rev",
            "tot_assets",
            "tot_cur_assets",
            "fix_assets",
            "depr_fa_coga_dpba",
            "tot_liab",
            "net_profit_excl_min_int_inc",
            "net_cash_flows_oper_act",
        )
    }
    prior = {
        name: _raw(metrics, name, previous)
        for name in (
            "tot_oper_rev",
            "tot_assets",
            "tot_cur_assets",
            "fix_assets",
            "depr_fa_coga_dpba",
            "tot_liab",
        )
    }
    current["receivables"] = _sum(metrics, ("acct_rcv", "contractual_assets"), period, "receivables")
    prior["receivables"] = _sum(metrics, ("acct_rcv", "contractual_assets"), previous, "receivables")
    current["selling_admin"] = _sum(
        metrics, ("less_selling_dist_exp", "less_gerl_admin_exp"), period, "selling_admin"
    )
    prior["selling_admin"] = _sum(
        metrics, ("less_selling_dist_exp", "less_gerl_admin_exp"), previous, "selling_admin"
    )
    current["cogs"] = _raw(metrics, "less_oper_cost", period)
    prior["cogs"] = _raw(metrics, "less_oper_cost", previous)
    inputs = [*current.values(), *prior.values()]
    factors: dict[str, float | None] = {}
    statuses: dict[str, str] = {}
    calculations: list[Calculation] = []

    def indexed_factor(
        name: str,
        current_num: _Input,
        current_den: _Input,
        prior_num: _Input,
        prior_den: _Input,
        formula: str,
    ) -> None:
        current_ratio, current_status = _ratio(current_num, current_den)
        prior_ratio, prior_status = _ratio(prior_num, prior_den)
        value, status = _indexed(current_ratio, prior_ratio, current_status, prior_status)
        factors[name], statuses[name] = value, status
        if value is not None:
            calculations.append(
                _calculation(
                    "beneish",
                    name.lower(),
                    period,
                    formula,
                    value,
                    [current_num, current_den, prior_num, prior_den],
                )
            )

    indexed_factor(
        "DSRI",
        current["receivables"],
        current["tot_oper_rev"],
        prior["receivables"],
        prior["tot_oper_rev"],
        "(receivables/revenue)t / (receivables/revenue)t-1",
    )
    current_gross = _ratio(
        _difference(current["tot_oper_rev"], current["cogs"], "gross_profit"), current["tot_oper_rev"]
    )
    prior_gross = _ratio(
        _difference(prior["tot_oper_rev"], prior["cogs"], "gross_profit"), prior["tot_oper_rev"]
    )
    factors["GMI"], statuses["GMI"] = _indexed(
        prior_gross[0], current_gross[0], prior_gross[1], current_gross[1]
    )
    if factors["GMI"] is not None:
        calculations.append(
            _calculation(
                "beneish",
                "gmi",
                period,
                "gross_margin(t-1) / gross_margin(t)",
                factors["GMI"],
                [current["tot_oper_rev"], current["cogs"], prior["tot_oper_rev"], prior["cogs"]],
            )
        )

    current_aq = _ratio(
        _difference(
            _difference(current["tot_assets"], current["tot_cur_assets"], "non_current_assets"),
            current["fix_assets"],
            "asset_quality_numerator",
        ),
        current["tot_assets"],
    )
    prior_aq = _ratio(
        _difference(
            _difference(prior["tot_assets"], prior["tot_cur_assets"], "non_current_assets"),
            prior["fix_assets"],
            "asset_quality_numerator",
        ),
        prior["tot_assets"],
    )
    factors["AQI"], statuses["AQI"] = _indexed(current_aq[0], prior_aq[0], current_aq[1], prior_aq[1])
    if factors["AQI"] is not None:
        calculations.append(
            _calculation(
                "beneish",
                "aqi",
                period,
                "(1-(current_assets+fixed_assets)/assets)t / ...t-1",
                factors["AQI"],
                [
                    current["tot_assets"],
                    current["tot_cur_assets"],
                    current["fix_assets"],
                    prior["tot_assets"],
                    prior["tot_cur_assets"],
                    prior["fix_assets"],
                ],
            )
        )

    indexed_factor(
        "SGI",
        current["tot_oper_rev"],
        _Input("unit", 1.0),
        prior["tot_oper_rev"],
        _Input("unit", 1.0),
        "revenue(t) / revenue(t-1)",
    )
    indexed_factor(
        "DEPI",
        prior["depr_fa_coga_dpba"],
        _combine((prior["fix_assets"], prior["depr_fa_coga_dpba"]), "depreciable_base", sum),
        current["depr_fa_coga_dpba"],
        _combine((current["fix_assets"], current["depr_fa_coga_dpba"]), "depreciable_base", sum),
        "depreciation_rate(t-1) / depreciation_rate(t)",
    )
    indexed_factor(
        "SGAI",
        current["selling_admin"],
        current["tot_oper_rev"],
        prior["selling_admin"],
        prior["tot_oper_rev"],
        "(selling_admin/revenue)t / (selling_admin/revenue)t-1",
    )
    indexed_factor(
        "LVGI",
        current["tot_liab"],
        current["tot_assets"],
        prior["tot_liab"],
        prior["tot_assets"],
        "(liabilities/assets)t / (liabilities/assets)t-1",
    )
    tata_input = _difference(
        current["net_profit_excl_min_int_inc"], current["net_cash_flows_oper_act"], "accruals"
    )
    tata, tata_status = _ratio(tata_input, current["tot_assets"])
    factors["TATA"], statuses["TATA"] = tata, tata_status
    if tata is not None:
        calculations.append(
            _calculation(
                "beneish",
                "tata",
                period,
                "(net_income-operating_cash_flow)/assets",
                tata,
                [
                    current["net_profit_excl_min_int_inc"],
                    current["net_cash_flows_oper_act"],
                    current["tot_assets"],
                ],
            )
        )

    factor_names = ("DSRI", "GMI", "AQI", "SGI", "DEPI", "SGAI", "LVGI", "TATA")
    if not all(statuses.get(name) == "ok" and factors.get(name) is not None for name in factor_names):
        return _result(
            model_id="beneish_m_score",
            variant="beneish-style-8-factor",
            period=period,
            value=None,
            status="not_evaluable",
            threshold="M > -1.78 is a screening signal",
            formula="M-score weighted factor formula",
            factors=factors,
            factor_status=statuses,
            interpretation="缺少一个或多个八因子输入，不能给出 M-Score。",
            calculations=calculations,
            inputs=inputs,
            warnings=["beneish_factor_inputs_incomplete"],
        ), calculations

    numeric_factors = {name: cast(float, factors[name]) for name in factor_names if factors[name] is not None}
    clipped = {name: max(0.2, min(5.0, numeric_factors[name])) for name in factor_names if name != "TATA"}
    tata_value = max(-1.0, min(1.0, numeric_factors["TATA"]))
    score = (
        -4.84
        + 0.920 * clipped["DSRI"]
        + 0.528 * clipped["GMI"]
        + 0.404 * clipped["AQI"]
        + 0.892 * clipped["SGI"]
        + 0.115 * clipped["DEPI"]
        - 0.172 * clipped["SGAI"]
        + 4.037 * tata_value
        + 0.0327 * clipped["LVGI"]
    )
    calculations.append(
        _calculation(
            "beneish",
            "m-score",
            period,
            "-4.84+.920DSRI+.528GMI+.404AQI+.892SGI+.115DEPI-.172SGAI+4.037TATA+.0327LVGI",
            score,
            inputs,
        )
    )
    return _result(
        model_id="beneish_m_score",
        variant="beneish-style-8-factor",
        period=period,
        value=score,
        status="ok",
        threshold="M > -1.78 is a screening signal",
        formula="-4.84+.920DSRI+.528GMI+.404AQI+.892SGI+.115DEPI-.172SGAI+4.037TATA+.0327LVGI",
        factors=factors,
        factor_status=statuses,
        interpretation="M-Score screening result；不构成已证实操纵结论。",
        calculations=calculations,
        inputs=inputs,
    ), calculations


def _altman(metrics: FinancialMetrics, period: str) -> tuple[AcademicMetricResult, list[Calculation]]:
    assets = _raw(metrics, "tot_assets", period)
    current_assets = _raw(metrics, "tot_cur_assets", period)
    current_liabilities = _raw(metrics, "tot_cur_liab", period)
    retained = _raw(metrics, "undistributed_profit", period)
    profit = _raw(metrics, "tot_profit", period)
    finance_expense = _raw(metrics, "less_fin_exp", period)
    liabilities = _raw(metrics, "tot_liab", period)
    equity = _raw(metrics, "tot_shrhldr_eqy_excl_min_int", period)
    revenue = _raw(metrics, "tot_oper_rev", period)
    inputs = [
        assets,
        current_assets,
        current_liabilities,
        retained,
        profit,
        finance_expense,
        liabilities,
        equity,
        revenue,
    ]
    if any(item.value is None for item in inputs):
        return _result(
            model_id="altman_z_score",
            variant="altman-variant",
            period=period,
            value=None,
            status="not_evaluable",
            threshold="Z < 1.81 distress; 1.81-2.99 grey; >2.99 safe",
            formula="1.2X1+1.4X2+3.3X3+.6X4+.999X5",
            factors={},
            factor_status={},
            interpretation="缺少 Altman 组成项，不能给出 Z-Score。",
            calculations=[],
            inputs=inputs,
            warnings=["altman_inputs_incomplete"],
        ), []
    if abs(cast(float, assets.value)) < 1e-12 or abs(cast(float, liabilities.value)) < 1e-12:
        return _result(
            model_id="altman_z_score",
            variant="altman-variant",
            period=period,
            value=None,
            status="not_evaluable",
            threshold="Z < 1.81 distress; 1.81-2.99 grey; >2.99 safe",
            formula="1.2X1+1.4X2+3.3X3+.6X4+.999X5",
            factors={},
            factor_status={},
            interpretation="Altman 分母为零，不能给出 Z-Score。",
            calculations=[],
            inputs=inputs,
            warnings=["altman_zero_denominator"],
        ), []
    ta, tl = cast(float, assets.value), cast(float, liabilities.value)
    components: dict[str, float | None] = {
        "X1": (cast(float, current_assets.value) - cast(float, current_liabilities.value)) / ta,
        "X2": cast(float, retained.value) / ta,
        "X3": (cast(float, profit.value) + cast(float, finance_expense.value)) / ta,
        "X4": cast(float, equity.value) / tl,
        "X5": cast(float, revenue.value) / ta,
    }
    numeric_components = {key: cast(float, value) for key, value in components.items()}
    calculations = [
        _calculation("altman", key.lower(), period, formula, numeric_components[key], inputs)
        for key, formula in (
            ("X1", "(current_assets-current_liabilities)/assets"),
            ("X2", "retained_earnings/assets"),
            ("X3", "(profit+finance_expense)/assets"),
            ("X4", "equity/liabilities"),
            ("X5", "revenue/assets"),
        )
    ]
    score = (
        1.2 * numeric_components["X1"]
        + 1.4 * numeric_components["X2"]
        + 3.3 * numeric_components["X3"]
        + 0.6 * numeric_components["X4"]
        + 0.999 * numeric_components["X5"]
    )
    calculations.append(
        _calculation("altman", "z-score", period, "1.2X1+1.4X2+3.3X3+.6X4+.999X5", score, inputs)
    )
    zone = "Distress" if score < 1.81 else "Grey" if score <= 2.99 else "Safe"
    return _result(
        model_id="altman_z_score",
        variant="altman-variant",
        period=period,
        value=score,
        status="ok",
        threshold="Z < 1.81 distress; 1.81-2.99 grey; >2.99 safe",
        formula="1.2X1+1.4X2+3.3X3+.6X4+.999X5",
        factors=components,
        factor_status={key: "ok" for key in components},
        interpretation=f"Altman variant zone: {zone}；screening only。",
        calculations=calculations,
        inputs=inputs,
    ), calculations


def _dechow(metrics: FinancialMetrics, period: str) -> tuple[AcademicMetricResult, list[Calculation]]:
    net_income, cfo, assets = (
        _raw(metrics, "net_profit_excl_min_int_inc", period),
        _raw(metrics, "net_cash_flows_oper_act", period),
        _raw(metrics, "tot_assets", period),
    )
    receivables, inventory = _raw(metrics, "acct_rcv", period), _raw(metrics, "inventories", period)
    inputs = [net_income, cfo, assets, receivables, inventory]
    if any(item.value is None for item in inputs) or abs(cast(float, assets.value or 0.0)) < 1e-12:
        return _result(
            model_id="dechow_accruals",
            variant="dechow-accrual-proxy",
            period=period,
            value=None,
            status="not_evaluable",
            threshold="accruals/TA > .08 and working-capital/TA > .25",
            formula="(net_income-operating_cash_flow)/assets",
            factors={},
            factor_status={},
            interpretation="缺少应计或营运资本输入，不能给出 proxy。",
            calculations=[],
            inputs=inputs,
            warnings=["dechow_inputs_incomplete"],
        ), []
    ta = cast(float, assets.value)
    accruals = (cast(float, net_income.value) - cast(float, cfo.value)) / ta
    working_capital = (cast(float, receivables.value) + cast(float, inventory.value)) / ta
    calculations = [
        _calculation(
            "dechow",
            "accruals-to-assets",
            period,
            "(net_income-operating_cash_flow)/assets",
            accruals,
            [net_income, cfo, assets],
        ),
        _calculation(
            "dechow",
            "working-capital-to-assets",
            period,
            "(receivables+inventory)/assets",
            working_capital,
            [receivables, inventory, assets],
        ),
    ]
    return _result(
        model_id="dechow_accruals",
        variant="dechow-accrual-proxy",
        period=period,
        value=accruals,
        status="ok",
        threshold="accruals/TA > .08 and working-capital/TA > .25",
        formula="(net_income-operating_cash_flow)/assets",
        factors={"accruals_to_assets": accruals, "working_capital_to_assets": working_capital},
        factor_status={"accruals_to_assets": "ok", "working_capital_to_assets": "ok"},
        interpretation="营运资本应计 proxy；不等同完整 Dechow F-Score。",
        calculations=calculations,
        inputs=inputs,
    ), calculations


def _book_tax(metrics: FinancialMetrics, period: str) -> tuple[AcademicMetricResult, list[Calculation]]:
    profit, tax = _raw(metrics, "tot_profit", period), _raw(metrics, "inc_tax", period)
    inputs = [profit, tax]
    if profit.value is None or tax.value is None or profit.value <= 0:
        return _result(
            model_id="book_tax_rate",
            variant="book-tax-rate-proxy",
            period=period,
            value=None,
            status="not_evaluable",
            threshold="profit > 50m and effective tax rate < 5%",
            formula="income_tax/total_profit",
            factors={},
            factor_status={},
            interpretation="缺少正利润或所得税输入，不能计算税会率 proxy。",
            calculations=[],
            inputs=inputs,
            warnings=["book_tax_inputs_incomplete"],
        ), []
    rate = tax.value / profit.value
    calculation = _calculation(
        "book-tax", "effective-tax-rate", period, "income_tax/total_profit", rate, inputs
    )
    return _result(
        model_id="book_tax_rate",
        variant="book-tax-rate-proxy",
        period=period,
        value=rate,
        status="ok",
        threshold="profit > 50m and effective tax rate < 5%",
        formula="income_tax/total_profit",
        factors={"effective_tax_rate": rate},
        factor_status={"effective_tax_rate": "ok"},
        interpretation="有效税率 proxy；不等同完整 Frank BTD 模型。",
        calculations=[calculation],
        inputs=inputs,
    ), [calculation]
