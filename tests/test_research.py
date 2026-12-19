"""Offline checks of the integrated synthetic example."""

import json
import subprocess
import sys
import unittest

from app.main import providers, run


class ResearchFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.full = run()

    def test_combined_route_and_memory(self):
        result = self.full
        self.assertEqual(result.status, "succeeded")
        self.assertTrue(result.mock)
        self.assertEqual(result.task1["research_state"]["route"]["reason"], "compound")
        self.assertEqual(result.task1["memory_search"][0]["memory_id"], "M1")
        self.assertEqual(result.task1["memory_context"]["items"][0]["memory_id"], "M1")
        self.assertTrue(result.task1["memory_write"]["skipped"])

    def test_path_and_evidence(self):
        (path,) = self.full.graph_reports["ownership_query"].paths
        self.assertEqual(path.entity_ids, ["B", "C", "A"])
        self.assertEqual(path.edge_holding_ratios, [80, 70])
        self.assertEqual(path.indirect_holding_ratio, 56)
        self.assertEqual(path.evidence_refs, ["H1", "H2"])
        self.assertEqual([e.event_id for e in self.full.graph_reports["event_query"].events], ["E1", "E2"])

    def test_financial_rules_and_references(self):
        report = self.full.task3.progressive_report
        self.assertEqual(report.attribution.generated_by, "deterministic")
        signals = {rule.rule_id: rule for rule in report.risk_matrix.evaluations if rule.triggered}
        self.assertEqual(set(signals), {"D-01b", "D-04", "A-01", "A-03", "C-02"})
        self.assertAlmostEqual(signals["A-01"].result, 34 / 44)
        self.assertEqual(signals["D-01b"].result, -0.30)
        self.assertEqual(signals["D-04"].result, -5_000_000)
        origins = {e.artifact_id: e.locator for e in report.evidence}
        refs = [origins[k] for k in signals["D-01b"].evidence_refs]
        self.assertEqual(
            {(r["row"], r["column"]) for r in refs},
            {(3, "net_cash_flows_oper_act"), (3, "net_profit_excl_min_int_inc")},
        )
        self.assertEqual(origins["N1"]["field"], "note.text")
        self.assertIn("N1", report.attribution.evidence_refs)
        self.assertEqual(len(report.academic_metrics), 4)
        self.assertTrue(report.court_report.lead_judge)

    def test_cutoff_applies_to_events_and_notes(self):
        before = run(as_of="2025-04-09")
        self.assertEqual([e.event_id for e in before.graph_reports["event_query"].events], ["E1"])
        self.assertNotIn("N1", before.model_dump_json())
        self.assertNotIn("年末大额赊销，部分货款尚未收回。", before.model_dump_json())
        self.assertIn("D-01b", before.task3.progressive_report.risk_matrix.veto_hits)
        self.assertIn("N1", run(as_of="2025-04-10").task3.progressive_report.attribution.evidence_refs)

    def test_unavailable_annual_report_stops_financial_task(self):
        earlier = run(as_of="2025-03-14")
        self.assertIsNone(earlier.task3)
        self.assertEqual(
            earlier.execution.results["financial_audit"].error_message,
            "financial_annual_report_not_available",
        )

    def test_single_task_and_shared_session(self):
        data = providers()
        first = run(query="核查股权", resources=data)
        self.assertIsNone(first.task3)
        self.assertEqual(list(first.task2), ["ownership_query"])
        self.assertEqual(first.status, "succeeded")
        second = run(query="查看公告", resources=data)
        self.assertEqual(list(second.task2), ["event_query"])
        self.assertEqual(data.state.load("default").plan_version, 2)

    def test_default_cli(self):
        process = subprocess.run(
            [sys.executable, "-m", "app.main"], text=True, capture_output=True, check=True
        )
        data = json.loads(process.stdout)
        self.assertEqual(data["status"], "succeeded")
        self.assertEqual(data["data"], "synthetic-v1")
        self.assertEqual(len(data["signals"]), 5)
