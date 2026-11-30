from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from scripts.train_identity_matcher import build_parser, decision_metrics, train


class DecisionMetricsTests(TestCase):
    def test_abstention_and_error_are_separate_from_negative_decisions(self):
        report = decision_metrics(
            [1, 1, 1, 0, 0, 0, 0, None, None, None],
            ["match", "different", "error", "match", "different", "abstained",
             "error", "abstained", "error", "match"],
        )
        self.assertEqual((report["tp"], report["fp"], report["tn"], report["fn"]), (1, 1, 1, 1))
        self.assertEqual(report["refusals_known"], 1)
        self.assertEqual(report["errors_known"], 2)
        self.assertEqual(report["refusals_unknown"], 1)
        self.assertEqual(report["errors_unknown"], 1)
        self.assertEqual(report["unknown_decisions"], {"match": 1, "different": 0})
        self.assertEqual(report["false_match_rate"], .25)
        self.assertEqual(report["coverage_known"], .5714)
        self.assertEqual(report["recall"], .3333)
        self.assertEqual(report["f1"], .4)

    def test_undefined_rates_and_mismatched_lengths(self):
        report = decision_metrics([None], ["error"])
        for name in ("precision", "recall", "f1", "false_match_rate", "coverage_known"):
            self.assertIsNone(report[name])
        with self.assertRaises(ValueError):
            decision_metrics([1, 0], ["match"])

    def test_training_report_separates_qwen_error_and_abstention_without_exposing_input(self):
        reviewer = Mock(model_id="qwen-test")
        reviewer.review.side_effect = [
            {"verdict": "likely_same_person"},
            {"verdict": "possible_same_person"},
            {"verdict": "likely_same_person"},
            TimeoutError("private traceback text"),
            {"verdict": "invalid_verdict"},
        ]
        fixture = Path(__file__).parent / "fixtures" / "identity_synthetic.csv"
        with TemporaryDirectory() as temp:
            output = Path(temp) / "report.json"
            args = build_parser().parse_args([
                "--labels", str(fixture), "--report", str(output), "--synthetic-only",
                "--classifier", "logistic_regression", "--compare-qwen",
            ])
            with patch("qwen_identity.get_reviewer", return_value=reviewer):
                report = train(args)
            data = output.read_text(encoding="utf-8")

        self.assertEqual(json.loads(data), report | {"class_distribution": {"1": 11, "0": 11}})
        self.assertNotIn("private traceback text", data)
        self.assertNotIn("https://", data)
        self.assertEqual(report["report_version"], 2)
        self.assertEqual([case["qwen"] for case in report["cases"]],
                         ["match", "abstained", "match", "error", "error"])
        self.assertEqual(report["cases"][3]["qwen_error_type"], "TimeoutError")
        self.assertEqual(report["cases"][4]["qwen_error_type"], "KeyError")
        qwen = report["methods"]["qwen"]
        self.assertEqual((qwen["tn"], qwen["refusals_known"], qwen["errors_known"]), (0, 1, 1))
        self.assertEqual(qwen["errors_unknown"], 1)
        self.assertEqual(qwen["coverage_known"], .5)
