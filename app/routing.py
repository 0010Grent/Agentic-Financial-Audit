from __future__ import annotations

import re
from typing import Any, Literal, cast

from .contracts import Intent, IntentPart, RouteDecision
from .routing_plan import build_task_plan

IntentName = Literal[
    "financial_query",
    "risk_analysis",
    "ownership_query",
    "event_query",
    "comprehensive_query",
    "clarification",
]
_YEAR = r"(?:19|20)\d{2}"
# ToC 高频"投资决策类"含糊问法：前端演示与后端路由共用同一套定义，
# 命中后一次性拉通穿透 + 排雷 + 事件，而不是把用户挡回去澄清。
_COMPREHENSIVE_WORDS = (
    "投资",
    "值不值",
    "值得",
    "能不能买",
    "可以买",
    "能买吗",
    "买入",
    "持有",
    "建议",
    "怎么样",
    "好不好",
    "前景",
    "安全吗",
    "诊断",
    "体检",
)


def recognize_intent(
    query: str,
    entities: list[str] | None = None,
    period_from: str | None = None,
    period_to: str | None = None,
    *,
    allow_compound: bool = False,
) -> Intent:
    text = query.strip()
    normalized_entities = list(entities or [])
    codes = re.findall(r"\b\d{6}\.(?:SH|SZ|BJ)\b", text.upper())
    for code in codes:
        if code not in normalized_entities:
            normalized_entities.append(code)
    years = re.findall(rf"\b{_YEAR}\b", text)
    start = years[0] if years else period_from
    end = years[-1] if years else period_to or start
    lowered = text.casefold()
    matched: list[IntentName] = []
    if any(word in lowered for word in ("股权", "持股", "股东", "控制人", "实际控制", "穿透")):
        matched.append("ownership_query")
    if any(
        word in lowered for word in ("事件", "公告", "时间线", "监管", "舆情", "问询", "处罚", "立案", "警示")
    ):
        matched.append("event_query")
    if any(word in lowered for word in ("风险", "造假", "欺诈", "勾稽", "异常")):
        matched.append("risk_analysis")
    if any(word in lowered for word in ("收入", "利润", "现金流", "财报", "财务", "存货", "应收")):
        matched.append("financial_query")
    # 去重：同一意图被多个同义关键词重复命中，不应被误判为"复合意图"
    matched = cast(list[IntentName], list(dict.fromkeys(matched)))
    if not matched and any(word in lowered for word in _COMPREHENSIVE_WORDS):
        matched.append("comprehensive_query")
    name: IntentName = cast(IntentName, matched[0] if matched else "clarification")
    missing = []
    if not normalized_entities:
        missing.append("company")
    if name != "clarification" and (not start or not end):
        missing.append("period")
    # 仅"缺公司实体"才降级为澄清；缺年份(period)不阻止工具选择，
    # 执行阶段按默认期间处理，requires_clarification 仍提示补充期间。
    if "company" in missing:
        name = "clarification"
    # 注：不含"关系"——金融中文里"勾稽关系/关联关系/股权关系"都是领域词后缀而非并列连接词，
    # 把它当连接词会把单一意图误判为复合意图（实测"收入利润现金流勾稽关系"即因此路由跑偏）。
    compound = len(matched) > 1 and any(
        word in lowered for word in ("并且", "以及", "同时", "前后", "和", "与", "及")
    )
    # 复合意图恒以 clarification 命名，使 route_intent 落到末尾的复合分支；
    # 是否真正拉通多工具由 route_intent(allow_compound=...) 决定（fail-closed 设计）。
    if compound:
        name = "clarification"
    parts = [
        IntentPart(
            part_id=f"i{index}",
            name=part,
            normalized_entities=normalized_entities,
            period_from=start,
            period_to=end,
            missing=missing,
        )
        for index, part in enumerate(matched)
    ]
    return Intent(
        name=name,
        normalized_entities=normalized_entities,
        period_from=start,
        period_to=end,
        missing=missing,
        detected_intents=list(matched),
        compound=compound,
        parts=parts,
    )


def route_intent(
    intent: Intent,
    as_of: str | None = None,
    graph_provider: Any | None = None,
    allow_compound: bool = False,
) -> RouteDecision:
    plan = build_task_plan(intent)
    graph_intents = {"ownership_query", "event_query", "comprehensive_query"}
    bool(graph_intents & set(intent.detected_intents))
    graph_ready = graph_provider is not None and as_of is not None

    if "ownership_query" in intent.detected_intents and intent.name == "ownership_query":
        if as_of is not None and not graph_ready:
            return RouteDecision(
                intent=intent.name,
                allowed_tools=["research_state"],
                requires_clarification=True,
                reason="graph_provider_invalid",
                unavailable_tools=["graph_query"],
                task_plan=plan,
            )
        return RouteDecision(
            intent=intent.name,
            allowed_tools=["research_state", "graph_query"],
            requires_clarification=bool(intent.missing),
            reason="matched",
            task_plan=plan,
        )
    if "event_query" in intent.detected_intents and intent.name == "event_query":
        if as_of is not None and not graph_ready:
            return RouteDecision(
                intent=intent.name,
                allowed_tools=["research_state"],
                requires_clarification=True,
                reason="graph_provider_invalid",
                unavailable_tools=["event_timeline"],
                task_plan=plan,
            )
        return RouteDecision(
            intent=intent.name,
            allowed_tools=["research_state", "event_timeline"],
            requires_clarification=bool(intent.missing),
            reason="matched",
            task_plan=plan,
        )
    if "comprehensive_query" in intent.detected_intents and intent.name == "comprehensive_query":
        if as_of is not None and not graph_ready:
            return RouteDecision(
                intent=intent.name,
                allowed_tools=["research_state"],
                requires_clarification=True,
                reason="graph_provider_invalid",
                unavailable_tools=["graph_query", "event_timeline"],
                task_plan=plan,
            )
        return RouteDecision(
            intent=intent.name,
            allowed_tools=["research_state", "graph_query", "financial_audit", "event_timeline"],
            requires_clarification=bool(intent.missing),
            reason="comprehensive",
            task_plan=plan,
        )
    # 复合意图：默认 fail-closed（要求澄清）；显式 allow_compound 才拉通多域工具。
    if intent.compound:
        if not allow_compound:
            return RouteDecision(
                intent=intent.name,
                allowed_tools=["research_state"],
                requires_clarification=True,
                reason="compound_clarification",
                unavailable_tools=["graph_query", "event_timeline", "financial_audit"],
                task_plan=plan,
            )
        # allow_compound=True：开放完整路由，启用各子意图所需工具的并集
        # （与单意图 tools_map 保持一致，含内存检索/上下文/写入）。
        allowed: list[str] = ["research_state"]
        if "ownership_query" in intent.detected_intents:
            allowed.append("graph_query")
        if "event_query" in intent.detected_intents:
            allowed.append("event_timeline")
        if "financial_query" in intent.detected_intents or "risk_analysis" in intent.detected_intents:
            allowed.extend(["financial_audit", "memory_search", "memory_context"])
        if "risk_analysis" in intent.detected_intents:
            allowed.append("memory_write")
        return RouteDecision(
            intent=intent.name,
            allowed_tools=list(dict.fromkeys(allowed)),
            requires_clarification=bool(intent.missing),
            reason="compound",
            task_plan=plan,
        )
    tools_map = {
        "financial_query": ["financial_audit", "memory_search", "memory_context"],
        "risk_analysis": ["financial_audit", "memory_search", "memory_context", "memory_write"],
        "clarification": ["research_state"],
    }
    tools = tools_map.get(intent.name, ["research_state"])
    return RouteDecision(
        intent=intent.name,
        allowed_tools=tools,
        requires_clarification=bool(intent.missing),
        reason="missing:" + ",".join(intent.missing) if intent.missing else "matched",
        task_plan=plan,
    )
