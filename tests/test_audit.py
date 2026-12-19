import csv
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from financial_audit.audit import audit
from financial_audit.sources import SAMPLE, Query


class AuditTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = shutil.copytree(SAMPLE, Path(work.name) / "synthetic")

    def run_case(self, case="A", **kw):
        return audit(case, folder=self.folder, **kw)

    def edit(self, file="income", add=False, **changes):
        path = self.folder / (file + ".csv")
        with path.open(encoding="utf8", newline="") as stream:
            reader = csv.DictReader(stream)
            rows = list(reader)
        if add:
            rows.append(rows[-1].copy())
        rows[-1].update(changes)
        with path.open("w", encoding="utf8", newline="") as stream:
            writer = csv.DictWriter(stream, reader.fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    def test_a_sources_and_arithmetic(self):
        a = self.run_case()
        for field, original in (
            ("cash", -3000000),
            ("profit", 10000000),
            ("receivables", 12000000),
        ):
            cell = a["current"]["cells"][field]
            self.assertEqual(
                (cell["line"], cell["column"], cell["yuan"]), (3, 6, original)
            )
            rows = (self.folder / cell["file"]).read_text().splitlines()
            self.assertEqual(int(rows[2].split(",")[5]), original)
        self.assertEqual(a["ratio"], "-0.30")
        self.assertIs(a["rules"]["D-01b"], True)
        self.assertIs(a["rules"]["D-03"], False)
        self.assertEqual(a["report"]["conclusion"], "原因待核实")

    def test_b_changes_evidence_only(self):
        a, b = self.run_case(), self.run_case("B")
        for key in ("ratio", "current", "prior", "rules"):
            self.assertEqual(a[key], b[key])
        self.assertEqual(b["report"]["citation"], "N1")
        self.assertIn("可能", b["report"]["conclusion"])
        self.assertIn("期后回款", b["report"]["check"])
        self.assertEqual(
            (b["note"]["file"], b["note"]["line"], b["note"]["column"]),
            ("notes.csv", 2, 8),
        )

    def test_c_never_discloses_future(self):
        c = self.run_case("C")
        self.assertEqual(c["report"], self.run_case()["report"])
        self.assertEqual(c["ratio"], "-0.30")
        self.assertIs(c["rules"]["D-01b"], True)
        for text in ("N1", "赊销", "2025-05-10", "late.csv"):
            self.assertNotIn(text, json.dumps(c, ensure_ascii=False))

    def test_cutoff_inclusive(self):
        self.assertIsNone(self.run_case("B", query=Query(cutoff="2025-04-09"))["note"])
        self.assertIsNotNone(
            self.run_case("B", query=Query(cutoff="2025-04-10"))["note"]
        )

    def test_d_other_rule_preserved(self):
        d = self.run_case("D")
        self.assertEqual(d["ratio"], "0.30")
        self.assertIs(d["rules"]["D-01b"], False)
        self.assertEqual(d["rules"]["D-01"], "关注")
        self.assertIsNone(d["note"])

    def test_rounding_is_not_threshold(self):
        self.edit("cashflow", cash="2999999")
        self.assertEqual(self.run_case()["rules"]["D-01"], "高")
        self.edit("cashflow", cash="-1")
        self.assertIs(self.run_case()["rules"]["D-01b"], True)

    def test_two_negative_periods(self):
        file = self.folder / "cashflow.csv"
        file.write_text(file.read_text().replace(",6400000", ",-6400000"))
        self.assertIs(self.run_case()["rules"]["D-03"], True)

    def unknown(self):
        r = self.run_case()
        self.assertIsNone(r["ratio"])
        self.assertIsNone(r["rules"]["D-01b"])
        self.assertEqual(r["report"]["conclusion"], "未判定")
        self.assertIsNone(r["note"])

    def test_wrong_company(self):
        self.edit(company="合成公司 B")
        self.unknown()

    def test_wrong_currency(self):
        self.edit(currency="USD")
        self.unknown()

    def test_wrong_scope(self):
        self.edit(scope="parent")
        self.unknown()

    def test_profit_zero(self):
        self.edit(profit="0")
        self.unknown()

    def test_missing_amount(self):
        self.edit("cashflow", cash="")
        self.unknown()

    def test_missing_column(self):
        path = self.folder / "income.csv"
        path.write_text(path.read_text().replace("profit", "other"))
        self.unknown()

    def test_interim_only(self):
        self.edit(period="2024-06-30")
        self.unknown()

    def test_duplicate_disclosure(self):
        self.edit(add=True)
        self.unknown()

    def test_revision(self):
        self.edit(add=True, profit="5000000", disclosed="2025-04-30")
        self.assertEqual(self.run_case()["ratio"], "-0.60")
        self.assertEqual(
            self.run_case(query=Query(cutoff="2025-04-29"))["ratio"], "-0.30"
        )

    def test_no_disclosure(self):
        self.edit(disclosed="")
        self.unknown()

    def test_all_current_reports_late(self):
        r = self.run_case(query=Query(cutoff="2025-03-14"))
        self.assertIsNone(r["ratio"])
        self.assertIsNone(r["rules"]["D-03"])
        self.assertEqual(r["current"]["cells"], {})

    def test_notes_need_identity_period_and_meaning(self):
        for field, value in [
            ("period", "2023-12-31"),
            ("company", "合成公司 B"),
            ("disclosed", ""),
            ("quote", "年末没有大额赊销。"),
        ]:
            with self.subTest(field):
                shutil.copy(SAMPLE / "notes.csv", self.folder)
                self.edit("notes", **{field: value})
                self.assertIsNone(self.run_case("B")["note"])

    def test_impossible_date(self):
        self.edit("notes", disclosed="2024-02-15")
        self.assertIsNone(self.run_case("B")["note"])
        self.edit(disclosed="2024-02-15")
        self.unknown()

    def test_unrelated_note_cannot_hide_match(self):
        self.edit(
            "notes", add=True, id="N2", section="固定资产", disclosed="2025-04-11"
        )
        self.assertEqual(self.run_case("B")["note"]["id"], "N1")

    def test_correction_withdraws_support(self):
        self.edit("notes", add=True, disclosed="2025-04-11", quote="前述赊销说明有误。")
        self.assertIsNone(self.run_case("B")["note"])

    def test_model_input_minimization(self):
        seen = []

        def probe(request):
            seen.append(request)
            return {}

        self.run_case("C", predictor=probe)
        self.assertEqual(seen, [dict(rule="D-01b", ratio="-0.30", evidence=None)])
        self.run_case("D", predictor=probe)
        self.assertEqual(len(seen), 1)

    def test_fault_injection(self):
        def inject(payload):
            payload["ratio"] = "9.99"
            return dict(
                claim="credit_sales",
                citation="N9",
                alternative="inventory",
                missing="receipts",
                check="subsequent_receipts",
            )

        r = self.run_case("B", predictor=inject)
        self.assertEqual(r["ratio"], "-0.30")
        self.assertEqual(r["report"]["mode"], "规则")
        self.assertIn("校验", r["report"]["fallback"])
        self.assertEqual(r["report"]["citation"], "N1")

    def test_real_timeout_boundary(self):
        with patch(
            "financial_audit.audit.subprocess.run",
            side_effect=subprocess.TimeoutExpired("model", 1),
        ):
            r = self.run_case(model_path=self.folder)
        self.assertEqual(r["report"]["fallback"], "模型超时")
        self.assertEqual(r["report"]["mode"], "规则")

    def test_unconfigured_model(self):
        r = self.run_case(model_path=self.folder / "absent")
        self.assertEqual(r["report"]["fallback"], "本地模型未配置")

    def test_export_matches_stdout(self):
        out = self.folder / "result.json"
        run = subprocess.run(
            [
                sys.executable,
                "-m",
                "financial_audit",
                "--case",
                "B",
                "--output",
                str(out),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(json.loads(run.stdout), json.loads(out.read_text()))
        self.assertEqual(json.loads(run.stdout)["report"]["citation"], "N1")
