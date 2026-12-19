"""合成故障注入，仅检查解释契约。无需权重或网络。"""

import unittest

from financial_audit.model import infer, validate


class ExplanationTests(unittest.TestCase):
    def setUp(self):
        self.note = {"id": "N1", "quote": "年末大额赊销，部分货款尚未收回。"}
        self.payload = {"rule": "D-01b", "ratio": "-0.30", "evidence": self.note}
        self.answer = {
            "claim": "credit_sales",
            "citation": "N1",
            "alternative": "inventory",
            "missing": "receipts",
            "check": "subsequent_receipts",
        }
        self.unknown = dict(self.answer, claim="unknown", citation=None)

    def test_exact_note_supports_hypothesis(self):
        self.assertEqual(validate(self.payload, self.answer), self.answer)

    def test_missing_note_requires_abstention(self):
        missing = dict(self.payload, evidence=None)
        self.assertEqual(validate(missing, self.unknown), self.unknown)
        with self.assertRaises(ValueError):
            validate(missing, self.answer)

    def test_valid_id_but_contradictory_quote(self):
        note = dict(self.note, quote="未发生年末大额赊销，部分货款尚未收回。")
        with self.assertRaisesRegex(ValueError, "原文"):
            validate(dict(self.payload, evidence=note), self.answer)

    def test_omission_or_invalid_claim(self):
        for update in (
            self.unknown,
            {"claim": "fraud"},
            {"citation": "N2"},
            {"ratio": "0.30"},
            {"alternative": "confirmed"},
            {"check": "none"},
            {"missing": None},
        ):
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate(self.payload, self.answer | update)

    def test_wrong_rule_or_incomplete_shape(self):
        with self.assertRaises(ValueError):
            validate(dict(self.payload, rule="D-01"), self.answer)
        for answer in (None, [], {"claim": "unknown"}):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                validate(self.payload, answer)

    def test_no_model_config(self):
        with self.assertRaisesRegex(ValueError, "目录"):
            infer(self.payload, "")
