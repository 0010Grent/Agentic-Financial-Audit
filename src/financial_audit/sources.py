"""Select only comparable, already disclosed annual statement cells."""

import csv
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

COMPANY = "合成公司 A"
PERIOD = "2024-12-31"
CUTOFF = "2025-04-30"
SAMPLE = Path("examples/synthetic")
NOTE = "年末大额赊销，部分货款尚未收回。"


@dataclass(frozen=True)
class Query:
    company: str = COMPANY
    period: str = PERIOD
    cutoff: str = CUTOFF

    def __post_init__(self):
        when = date.fromisoformat(self.period)
        if (when.month, when.day) != (12, 31) or self.period != when.isoformat():
            raise ValueError("仅接受 12 月 31 日年报，日期格式 YYYY-MM-DD")
        if date.fromisoformat(self.cutoff).isoformat() != self.cutoff:
            raise ValueError("截止日格式 YYYY-MM-DD")
        if not self.company.strip():
            raise ValueError("缺少主体")


def locate(path: Path, query: Query, field: str):
    """Unknown dates are ineligible. Even an identical same-day duplicate is ambiguous."""
    if not path.is_file():
        return None, "缺少文件"
    candidates = []
    reason = "未找到同主体同期间年报"
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        columns = reader.fieldnames or []
        if field not in columns or len(set(columns)) != len(columns):
            return None, "字段缺失或重复"
        for row in reader:
            if row.get("company") != query.company or row.get("period") != query.period:
                continue
            if row.get("scope") != "consolidated" or row.get("currency") != "CNY":
                reason = "币种或报表口径不符"
                continue
            if field == "quote" and (
                row.get("section") not in ("应收账款", "现金流量")
                or row.get("id") != "N1"
            ):
                reason = "未找到相关附注"
                continue
            disclosed = row.get("disclosed") or ""
            try:
                valid = date.fromisoformat(disclosed).isoformat() == disclosed
            except ValueError:
                valid = False
            if not valid or not query.period <= disclosed <= query.cutoff:
                reason = "截止日内无可核实披露"
                continue
            if None in row or None in row.values():
                return None, "行列不完整"
            candidates.append((disclosed, reader.line_num, row))
    if not candidates:
        return None, reason
    disclosed, line, row = max(candidates)
    if sum(d == disclosed for d, _, _ in candidates) > 1:
        return None, "同日重复披露"
    locator = dict(
        file=path.name,
        line=line,
        column=columns.index(field) + 1,
        field=field,
        disclosed=disclosed,
        period=query.period,
        scope=row["scope"],
        currency=row["currency"],
    )
    if field == "quote":
        # Check the latest version only. A correction can withdraw earlier support.
        if row[field] != NOTE:
            return None, "未找到能支持判断的片段"
        return dict(
            locator, id=row["id"], quote=row[field], section=row["section"]
        ), None
    if not re.fullmatch(r"-?[0-9]{1,18}", row[field]):
        return None, "缺失或无效的整元金额"
    return dict(locator, yuan=int(row[field])), None


def statements(folder: Path, query: Query, positive=False):
    cells, missing = {}, {}
    for filename, field in (
        ("income", "profit"),
        ("positive" if positive else "cashflow", "cash"),
        ("balance", "receivables"),
    ):
        cell, error = locate(folder / f"{filename}.csv", query, field)
        if error:
            missing[field] = error
        else:
            cells[field] = cell
    return {"cells": cells, "missing": missing}
