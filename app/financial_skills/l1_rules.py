from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from ..contracts import FinancialMetrics, RiskMatrix, RuleEvaluation, RuleSeverity

RULE_VERSION = "financial-rules@3"
WEIGHTS = {"A": 0.25, "B": 0.20, "C": 0.20, "D": 0.20, "E": 0.10, "G": 0.05}
VETO_RULES = {"C-01", "C-03", "D-01b", "D-02", "T-01", "T-02"}


@dataclass(frozen=True)
class _TraceValue:
    value: float | None
    evidence_refs: list[str]
    metric_refs: list[str]
    calculation_refs: list[str]
    status: str


def _index(metrics: FinancialMetrics) -> dict[tuple[str, str], _TraceValue]:
    return {
        (trace.name, trace.period): _TraceValue(
            value=trace.value,
            evidence_refs=trace.evidence_refs,
            metric_refs=[trace.name],
            calculation_refs=[f"calculation-{trace.name}-{trace.period}"] if trace.value is not None else [],
            status=trace.status,
        )
        for trace in metrics.traces
    }


def _raw(metrics: FinancialMetrics, subject: str, period: str) -> _TraceValue:
    value = metrics.values.get(subject, {}).get(period)
    return _TraceValue(
        value=value,
        evidence_refs=list(metrics.raw_evidence_refs.get(subject, {}).get(period, [])),
        metric_refs=list(metrics.raw_metric_refs.get(subject, {}).get(period, [])),
        calculation_refs=[f"calculation-raw-{subject}-{period}"]
        if value is not None and metrics.raw_metric_refs.get(subject, {}).get(period)
        else [],
        status="ok" if value is not None else "missing",
    )


def _trace(index: dict[tuple[str, str], _TraceValue], name: str, period: str) -> _TraceValue:
    return index.get((name, period), _TraceValue(None, [], [name], [], "missing"))


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _evaluation(
    rule_id: str,
    label: str,
    category: str,
    severity: RuleSeverity,
    reason: str,
    *,
    result: float | None = None,
    threshold: str | None = None,
    metric_refs: list[str] | None = None,
    calculation_refs: list[str] | None = None,
    evidence_refs: list[str] | None = None,
    veto: bool = False,
    missing: list[str] | None = None,
    legacy_rule_ids: list[str] | None = None,
) -> RuleEvaluation:
    score = {
        RuleSeverity.NORMAL: 0,
        RuleSeverity.ATTENTION: 4,
        RuleSeverity.HIGH: 7,
        RuleSeverity.CRITICAL: 10,
    }.get(severity, 0)
    return RuleEvaluation(
        rule_id=rule_id,
        label=label,
        category=category,
        severity=severity,
        score=score,
        triggered=score > 0,
        veto=veto,
        threshold=threshold,
        result=result,
        metric_refs=_unique(metric_refs or []),
        calculation_refs=_unique(calculation_refs or []),
        evidence_refs=_unique(evidence_refs or []),
        missing_inputs=_unique(missing or []),
        legacy_rule_ids=_unique(legacy_rule_ids or []),
        rule_version=RULE_VERSION,
        reason=reason,
    )


def _refs(values: Iterable[_TraceValue]) -> tuple[list[str], list[str], list[str]]:
    items = list(values)
    return (
        _unique(ref for item in items for ref in item.metric_refs),
        _unique(ref for item in items for ref in item.calculation_refs),
        _unique(ref for item in items for ref in item.evidence_refs),
    )


def _missing_rule(
    rule_id: str,
    label: str,
    category: str,
    period: str,
    threshold: str,
    inputs: Iterable[_TraceValue],
    missing: list[str],
    legacy_rule_ids: list[str] | None = None,
) -> RuleEvaluation:
    metric_refs, calculation_refs, evidence_refs = _refs(inputs)
    return _evaluation(
        rule_id,
        label,
        category,
        RuleSeverity.INSUFFICIENT_DATA,
        f"{','.join(missing)} 状态为 missing，未执行阈值判断",
        threshold=threshold,
        metric_refs=metric_refs,
        calculation_refs=calculation_refs,
        evidence_refs=evidence_refs,
        missing=missing,
        legacy_rule_ids=legacy_rule_ids,
    )


def _ratio_rule(
    index: dict[tuple[str, str], _TraceValue],
    rule_id: str,
    label: str,
    category: str,
    period: str,
    metric: str,
    thresholds: tuple[float | None, float | None, float | None],
    threshold_text: str,
    *,
    direction: str = "lt",
    legacy_rule_ids: list[str] | None = None,
    veto: bool = False,
) -> RuleEvaluation:
    trace = _trace(index, metric, period)
    if trace.value is None or trace.status != "ok":
        return _missing_rule(
            rule_id, label, category, period, threshold_text, [trace], [metric], legacy_rule_ids
        )
    critical, high, attention = thresholds

    def compare(value, threshold):
        return value < threshold if direction == "lt" else value > threshold

    if critical is not None and compare(trace.value, critical):
        severity = RuleSeverity.CRITICAL
    elif high is not None and compare(trace.value, high):
        severity = RuleSeverity.HIGH
    elif attention is not None and compare(trace.value, attention):
        severity = RuleSeverity.ATTENTION
    else:
        severity = RuleSeverity.NORMAL
    metric_refs, calculation_refs, evidence_refs = _refs([trace])
    return _evaluation(
        rule_id,
        label,
        category,
        severity,
        f"{label}，{metric}={trace.value:.6g}，分档为{severity.value}",
        result=trace.value,
        threshold=threshold_text,
        metric_refs=metric_refs,
        calculation_refs=calculation_refs,
        evidence_refs=evidence_refs,
        veto=veto and severity == RuleSeverity.CRITICAL,
        legacy_rule_ids=legacy_rule_ids,
    )


def _condition_rule(
    rule_id: str,
    label: str,
    category: str,
    inputs: list[tuple[str, _TraceValue]],
    condition: bool | None,
    severity: RuleSeverity,
    reason: str,
    threshold: str,
    *,
    result: float | None = None,
    veto: bool = False,
    legacy_rule_ids: list[str] | None = None,
) -> RuleEvaluation:
    missing = [name for name, value in inputs if value.value is None or value.status != "ok"]
    metric_refs, calculation_refs, evidence_refs = _refs(value for _, value in inputs)
    if missing:
        return _missing_rule(
            rule_id, label, category, "", threshold, [value for _, value in inputs], missing, legacy_rule_ids
        )
    actual_severity = severity if condition else RuleSeverity.NORMAL
    return _evaluation(
        rule_id,
        label,
        category,
        actual_severity,
        reason if condition else "未同时满足规则条件",
        result=result,
        threshold=threshold,
        metric_refs=metric_refs,
        calculation_refs=calculation_refs,
        evidence_refs=evidence_refs,
        veto=bool(veto and condition),
        legacy_rule_ids=legacy_rule_ids,
    )


def _evaluate_period(metrics: FinancialMetrics, period: str, previous: str | None) -> list[RuleEvaluation]:
    values = _index(metrics)
    results: list[RuleEvaluation] = []

    results.append(
        _ratio_rule(
            values,
            "A-01",
            "收现比异常",
            "A",
            period,
            "cash_receipt_ratio",
            (0.5, None, 0.8),
            "<0.5 极高；<0.8 关注",
        )
    )

    net_cash_profit = _trace(values, "net_cash_profit_ratio", period)
    net_income = _raw(metrics, "net_profit_excl_min_int_inc", period)
    if net_cash_profit.value is None or net_cash_profit.status != "ok" or net_income.value is None:
        results.append(
            _missing_rule(
                "D-01",
                "净现比倒挂",
                "D",
                period,
                "净现比低于 0.5 触发分档，净利润为正且经营现金流为负触发 D-01b",
                [net_cash_profit, net_income],
                ["net_cash_profit_ratio", "net_profit_excl_min_int_inc"],
                ["D-01b"],
            )
        )
    elif net_cash_profit.value < 0 and net_income.value > 0:
        metric_refs, calculation_refs, evidence_refs = _refs([net_cash_profit, net_income])
        results.append(
            _evaluation(
                "D-01b",
                "净利润为正但经营现金流为负",
                "D",
                RuleSeverity.CRITICAL,
                "净利润为正且经营现金流为负，触发一票否决",
                result=net_cash_profit.value,
                threshold="net_profit>0 且 net_cash_profit_ratio<0",
                metric_refs=metric_refs,
                calculation_refs=calculation_refs,
                evidence_refs=evidence_refs,
                veto=True,
                legacy_rule_ids=["D-01b"],
            )
        )
    else:
        results.append(
            _ratio_rule(
                values,
                "D-01",
                "净现比倒挂",
                "D",
                period,
                "net_cash_profit_ratio",
                (0.0, 0.3, 0.5),
                "<0 极高；<0.3 高；<0.5 关注",
                legacy_rule_ids=["D-01"],
            )
        )

    if previous is None:
        results.append(
            _missing_rule(
                "A-03",
                "应收类资产与营收剪刀差",
                "A",
                period,
                "剪刀差>30%且应收/资产>15%",
                [
                    _trace(values, "receivables_revenue_growth_gap", period),
                    _trace(values, "receivables_to_assets", period),
                ],
                ["receivables_revenue_growth_gap", "receivables_to_assets"],
                ["A-03"],
            )
        )
        results.append(
            _missing_rule(
                "C-02",
                "存货增速与营收脱节",
                "C",
                period,
                "剪刀差>30%且存货/资产>15%",
                [
                    _trace(values, "inventory_yoy", period),
                    _trace(values, "revenue_yoy", period),
                    _trace(values, "inventory_to_assets", period),
                ],
                ["inventory_yoy", "revenue_yoy", "inventory_to_assets"],
                ["C-02"],
            )
        )
    else:
        rec_gap = _trace(values, "receivables_revenue_growth_gap", period)
        rec_ratio = _trace(values, "receivables_to_assets", period)
        if rec_gap.value is not None and rec_gap.status == "ok" and rec_gap.value <= 0.30:
            results.append(
                _condition_rule(
                    "A-03",
                    "应收类资产与营收剪刀差",
                    "A",
                    [("receivables_revenue_growth_gap", rec_gap)],
                    False,
                    RuleSeverity.HIGH,
                    "应收类资产增速未超过营收增速风险阈值",
                    "剪刀差>30%且应收/资产>15%",
                    result=rec_gap.value,
                    legacy_rule_ids=["A-03"],
                )
            )
        else:
            results.append(
                _condition_rule(
                    "A-03",
                    "应收类资产与营收剪刀差",
                    "A",
                    [("receivables_revenue_growth_gap", rec_gap), ("receivables_to_assets", rec_ratio)],
                    rec_gap.value is not None
                    and rec_ratio.value is not None
                    and rec_gap.value > 0.30
                    and rec_ratio.value > 0.15,
                    RuleSeverity.HIGH,
                    "应收类资产增速明显高于营收且占资产比重较高",
                    "剪刀差>30%且应收/资产>15%",
                    result=rec_gap.value,
                    legacy_rule_ids=["A-03"],
                )
            )
        inv_growth = _trace(values, "inventory_yoy", period)
        rev_growth = _trace(values, "revenue_yoy", period)
        inv_ratio = _trace(values, "inventory_to_assets", period)
        inv_gap = (
            inv_growth.value - rev_growth.value
            if inv_growth.value is not None and rev_growth.value is not None
            else None
        )
        if inv_gap is not None and inv_gap <= 0.30:
            results.append(
                _condition_rule(
                    "C-02",
                    "存货增速与营收脱节",
                    "C",
                    [("inventory_yoy", inv_growth), ("revenue_yoy", rev_growth)],
                    False,
                    RuleSeverity.HIGH,
                    "存货增速未超过营收增速风险阈值",
                    "剪刀差>30%且存货/资产>15%",
                    result=inv_gap,
                    legacy_rule_ids=["C-02"],
                )
            )
        else:
            results.append(
                _condition_rule(
                    "C-02",
                    "存货增速与营收脱节",
                    "C",
                    [
                        ("inventory_yoy", inv_growth),
                        ("revenue_yoy", rev_growth),
                        ("inventory_to_assets", inv_ratio),
                    ],
                    inv_gap is not None
                    and inv_ratio.value is not None
                    and inv_gap > 0.30
                    and inv_ratio.value > 0.15,
                    RuleSeverity.HIGH,
                    "存货增速明显高于营收且占资产比重较高",
                    "剪刀差>30%且存货/资产>15%",
                    result=inv_gap,
                    legacy_rule_ids=["C-02"],
                )
            )

    other_receivables = _trace(values, "other_receivables_to_assets", period)
    results.append(
        _ratio_rule(
            values,
            "C-03",
            "其他应收款占比异常",
            "C",
            period,
            "other_receivables_to_assets",
            (0.2, 0.1, None),
            ">20% 极高；>10% 高",
            direction="gt",
            veto=True,
        )
    )

    cash = _trace(values, "cash_to_assets", period)
    liabilities = _trace(values, "debt_to_assets", period)
    interest = _trace(values, "interest_income_to_cash", period)
    cash_raw = _raw(metrics, "monetary_cap", period)
    interest_raw = _raw(metrics, "fin_exp_int_inc", period)
    c01_condition = False
    c01_veto = False
    if cash.value is not None and liabilities.value is not None and cash_raw.value is not None:
        cash_ratio = cash.value
        debt_ratio = liabilities.value
        cash_amount = cash_raw.value
        c01_condition = cash_amount > 1e8 and cash_ratio > 0.20 and debt_ratio > 0.25
        if c01_condition and interest_raw.value is not None:
            interest_amount = interest_raw.value
            c01_veto = cash_amount > 0 and interest_amount / cash_amount < 0.015
    results.append(
        _condition_rule(
            "C-01",
            "存贷双高与低收益悖离",
            "C",
            [
                ("cash_to_assets", cash),
                ("debt_to_assets", liabilities),
                ("monetary_cap", cash_raw),
                ("interest_income", interest_raw),
            ],
            c01_condition,
            RuleSeverity.CRITICAL if c01_veto else RuleSeverity.HIGH,
            "货币资金、带息负债和低利息收益同时形成存贷双高筛查信号",
            "现金/资产>20%、有息负债/资产>25%、现金>1亿元；利息收益率<1.5%时一票否决",
            result=cash.value,
            veto=c01_veto,
            legacy_rule_ids=["C-01"],
        )
    )

    results.append(
        _condition_rule(
            "D-02",
            "存贷双高与利息收入不匹配",
            "D",
            [
                ("cash_to_assets", cash),
                ("debt_to_assets", liabilities),
                ("interest_income_to_cash", interest),
            ],
            cash.value is not None
            and liabilities.value is not None
            and interest.value is not None
            and cash.value > 0.30
            and liabilities.value > 0.30
            and interest.value < 0.01,
            RuleSeverity.CRITICAL,
            "现金资产、债务资产和利息收入率同时触发一票否决",
            "cash_to_assets>30%、debt_to_assets>30%、interest_income_to_cash<1%",
            result=interest.value,
            veto=True,
            legacy_rule_ids=["C-01"],
        )
    )

    if previous is None:
        current_cfo = _raw(metrics, "net_cash_flows_oper_act", period)
        results.append(
            _missing_rule(
                "D-03",
                "经营现金流持续多年为负",
                "D",
                period,
                "连续两个及以上期间 net_cash_flows_oper_act<0",
                [current_cfo],
                ["net_cash_flows_oper_act_previous_period"],
                ["D-03"],
            )
        )
    else:
        prior_cfo = _raw(metrics, "net_cash_flows_oper_act", previous)
        current_cfo = _raw(metrics, "net_cash_flows_oper_act", period)
        current_cfo_value = current_cfo.value
        prior_cfo_value = prior_cfo.value
        results.append(
            _condition_rule(
                "D-03",
                "经营现金流持续多年为负",
                "D",
                [("current_cfo", current_cfo), ("prior_cfo", prior_cfo)],
                current_cfo_value is not None
                and prior_cfo_value is not None
                and current_cfo_value < 0
                and prior_cfo_value < 0,
                RuleSeverity.HIGH,
                "连续两个期间经营活动现金流为负，长期造血能力需要核验",
                "连续两个及以上期间 net_cash_flows_oper_act<0",
                result=current_cfo_value,
                legacy_rule_ids=["D-03"],
            )
        )

    goodwill_ratio = _trace(values, "goodwill_to_equity", period)
    goodwill = _raw(metrics, "goodwill", period)
    goodwill_ratio_value = goodwill_ratio.value
    goodwill_value = goodwill.value
    results.append(
        _condition_rule(
            "C-05a",
            "商誉占净资产比例过高",
            "C",
            [("goodwill_to_equity", goodwill_ratio), ("goodwill", goodwill)],
            goodwill_ratio_value is not None
            and goodwill_ratio_value > 0.35
            and goodwill_value is not None
            and goodwill_value > 1e8,
            RuleSeverity.ATTENTION,
            "商誉相对净资产较高，存在减值敏感性",
            ">35% 且商誉>1亿元",
            result=goodwill_ratio_value,
            legacy_rule_ids=["C-05a"],
        )
    )

    impairment_ratio = _trace(values, "impairment_to_revenue", period)
    revenue = _raw(metrics, "tot_oper_rev", period)
    impairment_amount = _impairment_amount(metrics, period)
    impairment_ratio_value = impairment_ratio.value
    results.append(
        _condition_rule(
            "B-02",
            "资产与信用减值损失偏高",
            "B",
            [("impairment_to_revenue", impairment_ratio), ("revenue", revenue)],
            impairment_ratio_value is not None
            and impairment_ratio_value > 0.15
            and impairment_amount is not None
            and impairment_amount > 3e7,
            RuleSeverity.HIGH,
            "单期减值损失相对收入显著偏高，需要核验计提依据",
            ">15% 且减值金额>0.3亿元",
            result=impairment_ratio_value,
            legacy_rule_ids=["B-02"],
        )
    )

    other_raw = _raw(metrics, "oth_rcv", period)
    total_assets_raw = _raw(metrics, "tot_assets", period)
    results.append(
        _condition_rule(
            "E-03",
            "其他应收款疑似非经营性占用",
            "E",
            [
                ("other_receivables_to_assets", other_receivables),
                ("other_receivables", other_raw),
                ("total_assets", total_assets_raw),
            ],
            other_receivables.value is not None
            and other_receivables.value > 0.15
            and other_raw.value is not None
            and other_raw.value > 1.5e8,
            RuleSeverity.HIGH,
            "其他应收款占资产和绝对规模均较高，需结合关联方附注核验",
            ">15% 且金额>1.5亿元",
            result=other_receivables.value,
            legacy_rule_ids=["E-03"],
        )
    )

    if previous is None:
        results.append(
            _missing_rule(
                "G-02",
                "现金流量表与资产负债表现金变动脱节",
                "G",
                period,
                "现金变动差异>0.5亿元且相对当前现金>20%",
                [_raw(metrics, "net_incr_cash_cash_equ", period)],
                ["previous_cash_balance"],
                ["G-02"],
            )
        )
    else:
        current_cash = _raw(metrics, "monetary_cap", period)
        prior_cash = _raw(metrics, "monetary_cap", previous)
        cash_change = _raw(metrics, "net_incr_cash_cash_equ", period)
        expected_change = (
            current_cash.value - prior_cash.value
            if current_cash.value is not None and prior_cash.value is not None
            else None
        )
        gap = (
            abs(expected_change - cash_change.value)
            if expected_change is not None and cash_change.value is not None
            else None
        )
        results.append(
            _condition_rule(
                "G-02",
                "现金流量表与资产负债表现金变动脱节",
                "G",
                [("current_cash", current_cash), ("prior_cash", prior_cash), ("cash_change", cash_change)],
                gap is not None
                and gap > 5e7
                and current_cash.value is not None
                and abs(current_cash.value) > 1e-12
                and gap / abs(current_cash.value) > 0.20,
                RuleSeverity.ATTENTION,
                "现金流量表净增加额与资产负债表货币资金变动不一致",
                "差异>0.5亿元且占当前现金>20%",
                result=gap,
                legacy_rule_ids=["G-02"],
            )
        )

    fcf = _trace(values, "free_cash_flow", period)
    cfo = _raw(metrics, "net_cash_flows_oper_act", period)
    results.append(
        _condition_rule(
            "D-04",
            "自由现金流恶化",
            "D",
            [("free_cash_flow", fcf), ("operating_cash_flow", cfo)],
            fcf.value is not None and cfo.value is not None and fcf.value < 0 and cfo.value < 0,
            RuleSeverity.HIGH,
            "FCF 与经营现金流同时为负",
            "FCF<0 且 net_cash_flows_oper_act<0",
            result=fcf.value,
        )
    )
    return results


def _impairment_amount(metrics: FinancialMetrics, period: str) -> float | None:
    assets = _raw(metrics, "less_impair_loss_assets", period).value
    credit = _raw(metrics, "credit_impairment_loss", period).value
    if assets is None or credit is None:
        return None
    return abs(assets) + abs(credit)


def _needs_context() -> list[RuleEvaluation]:
    return [
        _evaluation(
            rule_id,
            label,
            category,
            RuleSeverity.NEEDS_CONTEXT,
            "该规则依赖附注、审计报告、问询函或行业基准，等待 L2 上下文",
            threshold="需要结构化外部证据",
        )
        for rule_id, label, category in (
            ("A-02", "毛利率行业偏离", "A"),
            ("A-05", "海外收入异常", "A"),
            ("E-01", "关联交易占比过高", "E"),
            ("E-02", "隐瞒关联方关系", "E"),
            ("T-01", "审计意见", "T"),
            ("T-02", "监管问询函", "T"),
            ("T-03", "附注异常", "T"),
        )
    ]


def evaluate_rules(metrics: FinancialMetrics, *, max_workers: int = 4) -> RiskMatrix:
    del max_workers
    if not metrics.periods:
        return RiskMatrix()
    current = metrics.periods[-1]
    previous = metrics.periods[-2] if len(metrics.periods) > 1 else None
    evaluations = _evaluate_period(metrics, current, previous) + _needs_context()
    category_scores: dict[str, float] = {}
    for category, weight in WEIGHTS.items():
        category_scores[category] = (
            max((item.score for item in evaluations if item.category == category), default=0) * weight
        )
    veto_hits = [item.rule_id for item in evaluations if item.veto and item.triggered]
    weighted_score = sum(category_scores.values())
    high_categories = {
        item.category
        for item in evaluations
        if item.triggered and item.severity in {RuleSeverity.HIGH, RuleSeverity.CRITICAL}
    }
    actions: list[str] = []
    if not veto_hits and len(high_categories) >= 2:
        weighted_score = max(weighted_score, 7.0)
        actions.append("two_or_more_high_risk_categories_upgrade")
    if sum(item.triggered and item.severity == RuleSeverity.ATTENTION for item in evaluations) == 1:
        actions.append("single_attention_signal_not_upgraded")
    if veto_hits:
        level = RuleSeverity.CRITICAL
    elif weighted_score >= 7:
        level = RuleSeverity.CRITICAL
    elif weighted_score >= 5:
        level = RuleSeverity.HIGH
    elif weighted_score >= 3:
        level = RuleSeverity.ATTENTION
    else:
        level = RuleSeverity.NORMAL
    return RiskMatrix(
        evaluations=evaluations,
        category_scores=category_scores,
        weighted_score=round(weighted_score, 4),
        risk_level=level,
        veto_hits=veto_hits,
        precision_actions=actions,
    )
