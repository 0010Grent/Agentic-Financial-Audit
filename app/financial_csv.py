from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .contracts import Evidence, FinancialAuditRequest, Metric

SCHEMAS = {
    "income": (
        "income.csv",
        {
            "revenue": ("营业收入", "tot_oper_rev"),
            "operating_revenue": ("营业收入", "oper_rev"),
            "net_income": ("净利润", "net_profit_excl_min_int_inc"),
            "non_gaap_net_income": ("扣非净利润", "net_profit_after_ded_nr_lp"),
            "cost_of_revenue": ("营业成本", "less_oper_cost"),
            "operating_expense": ("期间费用", "oper_exp"),
            "selling_expense": ("销售费用", "less_selling_dist_exp"),
            "admin_expense": ("管理费用", "less_gerl_admin_exp"),
            "financial_expense": ("财务费用", "less_fin_exp"),
            "interest_income": ("利息收入", "fin_exp_int_inc"),
            "interest_expense": ("利息费用", "stmnote_finexp"),
            "rd_expense": ("研发费用", "rd_expense"),
            "impairment_loss": ("资产减值损失", "less_impair_loss_assets"),
            "non_operating_revenue": ("营业外收入", "plus_non_oper_rev"),
            "non_operating_expense": ("营业外支出", "less_non_oper_exp"),
            "total_profit": ("利润总额", "tot_profit"),
            "income_tax": ("所得税", "inc_tax"),
            "operating_profit": ("营业利润", "oper_profit"),
            "credit_impairment_loss": ("信用减值损失", "credit_impairment_loss"),
        },
    ),
    "cashflow": (
        "cashflow.csv",
        {
            "operating_cash_inflow": ("经营现金流入", "stot_cash_inflows_oper_act"),
            "operating_cash_flow": ("经营活动现金流", "net_cash_flows_oper_act"),
            "capex": ("资本性支出", "cash_pay_acq_const_fiolta"),
            "depreciation": ("固定资产折旧", "depr_fa_coga_dpba"),
            "borrowings_received": ("取得借款现金", "cash_recp_borrow"),
            "dividend_interest_paid": ("分红付息现金", "cash_pay_dist_dpcp_int_exp"),
            "net_cash_increase": ("现金净增加额", "net_incr_cash_cash_equ"),
            "indirect_operating_cash_flow": ("间接法经营现金流", "im_net_cash_flows_oper_act"),
        },
    ),
    "balance_sheet": (
        "balancesheet.csv",
        {
            "inventory": ("存货", "inventories"),
            "accounts_receivable": ("应收账款", "acct_rcv"),
            "contractual_assets": ("合同资产", "contractual_assets"),
            "other_receivables": ("其他应收款", "oth_rcv"),
            "prepayments": ("预付款项", "prepay"),
            "cash": ("货币资金", "monetary_cap"),
            "fixed_assets": ("固定资产", "fix_assets"),
            "construction_in_progress": ("在建工程", "const_in_prog"),
            "intangible_assets": ("无形资产", "intang_assets"),
            "r_and_d_costs": ("开发支出", "r_and_d_costs"),
            "goodwill": ("商誉", "goodwill"),
            "short_term_debt": ("短期借款", "st_borrow"),
            "long_term_debt": ("长期借款", "lt_borrow"),
            "bonds_payable": ("应付债券", "bonds_payable"),
            "current_assets": ("流动资产", "tot_cur_assets"),
            "current_liabilities": ("流动负债", "tot_cur_liab"),
            "total_liabilities": ("负债合计", "tot_liab"),
            "non_current_liabilities_due_within_1y": ("一年内到期的非流动负债", "non_cur_liab_due_within_1y"),
            "total_assets": ("总资产", "tot_assets"),
            "undistributed_profit": ("未分配利润", "undistributed_profit"),
            "shareholders_equity": ("股东权益", "tot_shrhldr_eqy_excl_min_int"),
        },
    ),
}
COMMON = {
    "object_id",
    "s_info_windcode",
    "wind_code",
    "ann_dt",
    "report_period",
    "statement_type",
    "crncy_code",
}


@dataclass(frozen=True)
class FinancialFact:
    subject_code: str
    subject_name: str
    period: str
    value: float | None
    evidence: Evidence
    metric: Metric
    evidence_refs: tuple[str, ...] = ()
    metric_refs: tuple[str, ...] = ()


def _year(value: str) -> str:
    if len(value) != 8 or not value.isdigit():
        raise ValueError("financial_csv_invalid_period")
    return value[:4]


def _date(value: str) -> str | None:
    if not value:
        return None
    if len(value) != 8 or not value.isdigit():
        raise ValueError("financial_csv_invalid_date")
    return date.fromisoformat(value).isoformat()


def _number(value: str) -> float | None:
    if not value.strip():
        return None
    try:
        result = float(value.replace(",", ""))
    except ValueError as exc:
        raise ValueError("financial_csv_invalid_number") from exc
    if not result == result or result in (float("inf"), float("-inf")):
        raise ValueError("financial_csv_invalid_number")
    return result


class ControlledCsvProvider:
    name = "controlled-financial-csv"
    version = "financial-csv@1"

    def __init__(
        self,
        root_dir: str | Path,
        authorization_ref: str,
        data_version: str = "synthetic-v1",
        wind_codes: dict[str, str] | None = None,
        statement_type: str | None = None,
        max_bytes: int = 64 * 1024 * 1024,
        max_rows: int = 100_000,
        source_revision: str | None = None,
        future_cutoff: str | None = None,
    ):
        self.root = Path(root_dir).resolve()
        self.authorization_ref = authorization_ref
        self.data_version = data_version
        self.source_revision = source_revision or f"csv-files:{data_version}"
        self.future_cutoff = future_cutoff
        self.wind_codes = wind_codes or {}
        self.statement_type = statement_type
        self.max_bytes = max_bytes
        self.max_rows = max_rows

    def load(self, request: FinancialAuditRequest) -> list[FinancialFact]:
        if self.future_cutoff and request.as_of and request.as_of > self.future_cutoff:
            raise ValueError("financial_request_as_of_after_future_cutoff")
        wind_code = self.wind_codes.get(request.company_id, request.company_id)
        if not _valid_wind_code(wind_code):
            raise ValueError("financial_csv_out_of_scope")
        result: list[FinancialFact] = []
        for statement, (file_name, mapping) in SCHEMAS.items():
            path = self._allowlisted_path(file_name)
            raw = path.read_bytes()
            if len(raw) > self.max_bytes:
                raise ValueError("financial_csv_file_too_large")
            text = raw.decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text, newline=""))
            if (
                reader.fieldnames is None
                or len(reader.fieldnames) < len(COMMON)
                or not COMMON.issubset(reader.fieldnames)
            ):
                raise ValueError("financial_csv_invalid_header")
            rows: list[tuple[int, dict[str, str]]] = []
            for line, row in enumerate(reader, start=2):
                if line - 1 > self.max_rows:
                    raise ValueError("financial_csv_too_many_rows")
                if None in row or any(value is None for value in row.values()):
                    raise ValueError(f"financial_csv_invalid_row:{line}")
                code = row.get("wind_code") or row.get("s_info_windcode")
                year = _year(row["report_period"])
                disclosed = _date(row.get("ann_dt", "") or row.get("actual_ann_dt", ""))
                cutoff = request.as_of or self.future_cutoff
                if (
                    not disclosed
                    or disclosed.replace("-", "") < row["report_period"]
                    or (cutoff and disclosed > cutoff)
                ):
                    continue
                if (
                    code == wind_code
                    and request.period_from <= year <= request.period_to
                    and row.get("crncy_code") == "CNY"
                    and (not self.statement_type or row.get("statement_type") == self.statement_type)
                ):
                    rows.append((line, row))
            selected = _select_rows(rows, statement)
            digest = hashlib.sha256(raw).hexdigest()[:16]
            for line, row in selected:
                period = _year(row["report_period"])
                disclosed = _date(row.get("ann_dt", "") or row.get("actual_ann_dt", ""))
                for subject, (name, column) in mapping.items():
                    value = _number(row.get(column, ""))
                    source_id = f"financial-csv:{statement}:{wind_code}:{row['report_period']}"
                    evidence = Evidence(
                        artifact_id=f"evidence-{statement}-{subject}-{period}",
                        source_id=source_id,
                        source_type="financial_table",
                        locator={"row": line, "column": column, "span": f"{file_name}:{line}:{column}"},
                        valid_time=row["report_period"],
                        disclosed_at=disclosed,
                        data_version=self.data_version or f"sha256:{digest}",
                        authorization_ref=self.authorization_ref,
                        source_revision=f"{self.source_revision}:{digest}",
                    )
                    metric = Metric(
                        artifact_id=f"metric-{subject}-{period}",
                        name=subject,
                        value=value,
                        unit="CNY",
                        period=period,
                        evidence_refs=[evidence.artifact_id],
                    )
                    result.append(FinancialFact(subject, name, period, value, evidence, metric))
        if not any(f.period == request.period_to for f in result):
            raise ValueError("financial_annual_report_not_available")
        return result

    def _allowlisted_path(self, file_name: str) -> Path:
        candidate = (self.root / file_name).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise ValueError("financial_csv_path_escape") from exc
        if candidate.suffix.lower() != ".csv" or not candidate.is_file():
            raise ValueError("financial_csv_file_invalid")
        return candidate


def _select_rows(rows: list[tuple[int, dict[str, str]]], statement: str) -> list[tuple[int, dict[str, str]]]:
    by_year: dict[str, list[tuple[int, dict[str, str]]]] = {}
    for line, row in rows:
        by_year.setdefault(_year(row["report_period"]), []).append((line, row))
    selected: list[tuple[int, dict[str, str]]] = []
    for year, candidates in by_year.items():
        annual = [item for item in candidates if item[1]["report_period"].endswith("1231")]
        if not annual:
            continue
        candidates = annual
        candidates.sort(
            key=lambda item: item[1].get("ann_dt", "") or item[1].get("actual_ann_dt", ""), reverse=True
        )
        if len(candidates) > 1 and (
            candidates[0][1].get("ann_dt", "") or candidates[0][1].get("actual_ann_dt", "")
        ) == (candidates[1][1].get("ann_dt", "") or candidates[1][1].get("actual_ann_dt", "")):
            raise ValueError(f"financial_csv_duplicate:{statement}:{year}")
        selected.append(candidates[0])
    return sorted(selected, key=lambda item: item[1]["report_period"])


def _valid_wind_code(value: str) -> bool:
    return len(value) == 9 and value[:6].isdigit() and value[6:] in {".SH", ".SZ", ".BJ"}
