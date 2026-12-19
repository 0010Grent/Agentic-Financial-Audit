"""Numeric rules, evidence retrieval, constrained explanation and fail-closed review."""

import json
import subprocess
import sys
from dataclasses import asdict, replace
from decimal import Decimal
from pathlib import Path

from . import model
from .sources import SAMPLE, Query, locate, statements

HIGH, WATCH = Decimal("0.30"), Decimal("0.50")
ALTERNATIVES = {
    "inventory": "也可能是备货占用资金，需查采购和存货明细。",
    "supplier_payment": "也可能是集中支付供应商货款，需查付款明细。",
}


def amount(snapshot, field):
    return snapshot["cells"].get(field, {}).get("yuan")


def evaluate(current, prior):
    profit, cash, last = (
        amount(current, "profit"),
        amount(current, "cash"),
        amount(prior, "cash"),
    )
    ratio, level, event = None, "未判定", None
    if profit not in (None, 0) and cash is not None:
        # Use the unrounded ratio. A small negative value must still trigger.
        value = Decimal(cash) / profit
        ratio = f"{value:.2f}"
        event = profit > 0 and cash < 0
        level = (
            "极高"
            if value < 0
            else "高"
            if value < HIGH
            else "关注"
            if value < WATCH
            else "未触发"
        )
    return {
        "ratio": ratio,
        "formula": "cash / profit",
        "reason": "归母净利润为零"
        if profit == 0
        else "缺少可比原值"
        if ratio is None
        else None,
        "rules": {
            "D-01b": event,
            "D-01": "由 D-01b 接管" if event else level,
            "D-03": None if cash is None or last is None else cash < 0 and last < 0,
        },
    }


def run_local(payload, path, timeout):
    # Isolate loading and inference so that timeouts actually stop model execution.
    child = subprocess.run(
        [sys.executable, "-m", "financial_audit._inference", str(path)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    return json.loads(child.stdout)


def explain(metric, note, model_path=None, timeout=60, predictor=None):
    event = metric["rules"]["D-01b"]
    info = {"mode": "规则", "fallback": None, "citation": None}
    if event is not True:
        if model_path or predictor:
            info["fallback"] = "D-01b 未命中或无法判定，跳过模型"
        return dict(
            info,
            conclusion="未判定"
            if event is None
            else "未触发利润为正、经营现金流为负的条件",
            alternative=None,
            missing=metric["reason"],
            check="复核原表及分母" if event is None else "单独核对 D-01 与 D-03",
        )
    payload = {
        "ratio": metric["ratio"],
        "rule": "D-01b",
        "evidence": {"id": note["id"], "quote": note["quote"]} if note else None,
    }
    decision = {
        "claim": "credit_sales" if note else "unknown",
        "citation": "N1" if note else None,
        "alternative": "inventory",
        "missing": "receipts",
        "check": "subsequent_receipts",
    }
    if predictor or model_path is not None:
        try:
            if not predictor and not Path(model_path).is_dir():
                raise FileNotFoundError
            raw = (
                predictor(json.loads(json.dumps(payload)))
                if predictor
                else run_local(payload, model_path, timeout)
            )
            decision = model.validate(payload, raw)
            info["mode"] = "测试替身" if predictor else "本地模型"
        except subprocess.TimeoutExpired:
            info["fallback"] = "模型超时"
        except FileNotFoundError:
            info["fallback"] = "本地模型未配置"
        except subprocess.CalledProcessError:
            info["fallback"] = "模型加载或推理失败"
        except (ValueError, TypeError, KeyError):
            info["fallback"] = "输出未通过证据或字段校验"
        except (OSError, TimeoutError, RuntimeError) as error:
            info["fallback"] = (
                "模型超时" if isinstance(error, TimeoutError) else "模型调用失败"
            )
    # Both paths pass the same evidence gate. No unconstrained model text reaches the report.
    checked = model.validate(payload, decision)
    supported = checked["claim"] == "credit_sales"
    return dict(
        info,
        citation=checked["citation"],
        conclusion="赊销可能推迟了回款，尚不能解释全部差额。"
        if supported
        else "原因待核实",
        alternative=ALTERNATIVES[checked["alternative"]],
        missing="缺少期后回款记录" if supported else "缺少可用的应收账款或现金流量附注",
        check="逐笔核对期后回款、应收账龄和银行流水。",
    )


def audit(case="A", query=Query(), folder=SAMPLE, **options):
    if case not in ("A", "B", "C", "D"):
        raise ValueError("未知案例")
    if query.period.startswith("0001-"):
        raise ValueError("报告期须有可比较的上一年")
    previous = replace(query, period=f"{int(query.period[:4]) - 1:04d}-12-31")
    current = statements(folder, query, case == "D")
    prior = statements(folder, previous, case == "D")
    metric = evaluate(current, prior)
    note, state = None, "未触发检索"
    if metric["rules"]["D-01b"] is True:
        state = "仅三表，未提供附注"
        if case in ("B", "C"):
            note, state = locate(
                folder / ("notes.csv" if case == "B" else "late.csv"), query, "quote"
            )
    report = explain(metric, note, **options)
    return {
        "case": case,
        "query": asdict(query),
        "current": current,
        "prior": prior,
        **metric,
        "search": {
            "sections": ["应收账款", "现金流量"] if metric["rules"]["D-01b"] else [],
            "status": state or "已核对原文",
        },
        "note": note,
        "report": report,
    }
