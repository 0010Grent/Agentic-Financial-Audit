from __future__ import annotations

from typing import Protocol

from ..contracts import (
    AttributionResult,
    ContextEvidence,
    FinancialMetrics,
    RiskMatrix,
    RuleEvaluation,
    SignalEdge,
)


class AttributionEngine(Protocol):
    def attribute(
        self, metrics: FinancialMetrics, risk_matrix: RiskMatrix, context: list[ContextEvidence] | None = None
    ) -> AttributionResult: ...


class DeterministicAttributionEngine:
    def attribute(
        self, metrics: FinancialMetrics, risk_matrix: RiskMatrix, context: list[ContextEvidence] | None = None
    ) -> AttributionResult:
        context = context or []
        triggered = [item for item in risk_matrix.evaluations if item.triggered]
        available_context = [item for item in context if item.status in {"available", "extracted"}]
        edges: list[SignalEdge] = []
        ids = {item.rule_id for item in triggered}
        if "D-01b" in ids and "A-01" in ids:
            edges.append(
                SignalEdge(
                    source_rule="D-01b",
                    target_rule="A-01",
                    relation="supports",
                    explanation="净利润与经营现金流背离同时伴随收现比偏低",
                    evidence_refs=_refs(triggered, "D-01b", "A-01"),
                )
            )
        if "A-01" in ids and "A-03" in ids:
            edges.append(
                SignalEdge(
                    source_rule="A-01",
                    target_rule="A-03",
                    relation="supports",
                    explanation="现金回收弱与应收增速异常共同指向收入质量待核验",
                    evidence_refs=_refs(triggered, "A-01", "A-03"),
                )
            )
        if "C-03" in ids and "D-01b" in ids:
            edges.append(
                SignalEdge(
                    source_rule="C-03",
                    target_rule="D-01b",
                    relation="supports",
                    explanation="其他应收款占比异常可能与经营现金流背离相关，但需附注确认",
                    evidence_refs=_refs(triggered, "C-03", "D-01b"),
                )
            )
        if "C-02" in ids and "D-04" in ids:
            edges.append(
                SignalEdge(
                    source_rule="C-02",
                    target_rule="D-04",
                    relation="supports",
                    explanation="存货增速脱节与经营现金流、自由现金流同时恶化形成需要核验的经营质量链路",
                    evidence_refs=_refs(triggered, "C-02", "D-04"),
                )
            )
        if {"C-01", "D-02"} & ids and "D-01b" in ids:
            source_rule = "D-02" if "D-02" in ids else "C-01"
            edges.append(
                SignalEdge(
                    source_rule=source_rule,
                    target_rule="D-01b",
                    relation="supports",
                    explanation="现金、带息负债与低收益信号和利润现金流背离共同提示资金用途与受限情况需要核验",
                    evidence_refs=_refs(triggered, source_rule, "D-01b"),
                )
            )
        if "E-03" in ids and "D-01b" in ids:
            edges.append(
                SignalEdge(
                    source_rule="E-03",
                    target_rule="D-01b",
                    relation="supports",
                    explanation="其他应收款规模与现金流背离同时出现时，需要核查非经营性占用和关联方证据",
                    evidence_refs=_refs(triggered, "E-03", "D-01b"),
                )
            )
        if "B-02" in ids and "C-05a" in ids:
            edges.append(
                SignalEdge(
                    source_rule="B-02",
                    target_rule="C-05a",
                    relation="explains",
                    explanation="减值损失与商誉集中度同时偏高，可能形成资产质量相互解释链路，但仍需核查计提依据",
                    evidence_refs=_refs(triggered, "B-02", "C-05a"),
                )
            )
        if "D-03" in ids and "D-04" in ids:
            edges.append(
                SignalEdge(
                    source_rule="D-03",
                    target_rule="D-04",
                    relation="supports",
                    explanation="经营现金流连续为负且自由现金流同步为负，提示持续造血能力需要核验",
                    evidence_refs=_refs(triggered, "D-03", "D-04"),
                )
            )
        if not triggered:
            reasoning = "当前结构化规则未触发可升级风险信号；依赖附注、行业或审计文本的规则仍需上下文。"
        else:
            reasoning = "；".join(item.reason for item in triggered)
        hypothesis = "仅表示待核验风险信号，不构成已证实财务造假。"
        if any(item.rule_id in {"D-01b", "D-02", "C-03"} for item in triggered):
            hypothesis = (
                "存在待核验的结构化信号，需优先核查收入真实性、资金受限情况和关联方占款；不构成法律定性。"
            )
        checks = [
            "核查附注中的关联方、受限资金、客户与供应商明细",
            "结合行业周期和资本开支证据判断经营性解释",
            "复核审计意见、问询函和现金流补充资料",
        ]
        context_refs = [ref for item in available_context for ref in item.evidence_refs]
        if any(item.probe.rule_id == "D-01b" for item in available_context):
            checks.insert(0, "核对期后回款、应收账龄及银行流水")
        if available_context:
            reasoning += "；已取得受控附注上下文，需结合其定位和来源继续核验。"
        return AttributionResult(
            signal_graph=edges,
            reasoning=reasoning,
            fraud_hypothesis=hypothesis,
            operating_risk_exclusion="尚无足够外部证据排除重资产扩张、信用政策变化或行业周期等经营解释。"
            if triggered
            else "无结构化异常需要排除；仍需核对上下文规则。",
            uncertainty=checks,
            evidence_refs=list(
                dict.fromkeys([*context_refs, *[ref for edge in edges for ref in edge.evidence_refs]])
            ),
        )


def _refs(items: list[RuleEvaluation], *rule_ids: str) -> list[str]:
    return list(
        dict.fromkeys(ref for item in items if item.rule_id in rule_ids for ref in item.evidence_refs)
    )
