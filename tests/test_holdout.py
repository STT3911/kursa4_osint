"""An external assessment must never train on the rows it evaluates."""
import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts import holdout as h


class HoldoutTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "study"
        h.prepare(self.folder)
        self.observed = self.folder / "observations.csv"
        self.truth = self.folder / "truth.csv"
        self.predictions = self.folder / "predictions.json"
        self.rows = [dict(pair_id=f"p{i:03}", user_id=f"id-{i}", origin="controlled",
                          telegram_username="example", telegram_bio="private observation",
                          site_name="Example", observed_profile_url=f"https://example.invalid/account-{i}",
                          observed_username=f"ref-{i}", account_bio="test", source="manual")
                     for i in range(3)]
        self.keys = [dict(pair_id=f"p{i:03}", label=label, left_person_id=f"x{i}",
                          right_person_id=f"x{i}" if i == 0 else f"y{i}",
                          basis="unresolved" if i == 2 else "control")
                     for i, label in enumerate(["1", "0", "unknown"])]
        self.write_rows()

    def write_rows(self):
        self.observed.write_bytes(h.csv_bytes(self.rows, h.OBS))
        self.truth.write_bytes(h.csv_bytes(self.keys, h.TRUTH))

    def test_blind_run_without_truth_and_reordered_reference(self):
        self.truth.unlink()
        with patch("database.init_db", side_effect=AssertionError("database")):
            checksum = h.predict(self.folder)
        self.keys.reverse()
        self.write_rows()
        result = h.assess(self.folder, checksum)
        self.assertEqual((result["known"], result["pairs"]), (2, 3))
        self.assertEqual(result["methods"]["nickname"]["fn"], 1)
        for text in (self.predictions.read_text(), json.dumps(result)):
            for sensitive in ("example.invalid", "private observation", "ref-1", "id-1"):
                self.assertNotIn(sensitive, text)
        self.assertNotIn("p000", json.dumps(result))
        with self.assertRaises(FileExistsError):
            h.predict(self.folder)
        with self.assertRaises(FileExistsError):
            h.prepare(self.folder)

    def test_unlabeled_or_repeated_participant_rejected(self):
        frozen = h.predict(self.folder)
        for index, field, invalid in ((0, "label", ""), (0, "basis", "unresolved"),
                                      (1, "right_person_id", "x0"), (1, "right_person_id", "x1"),
                                      (1, "left_person_id", "left-fixture-001"),
                                      (2, "pair_id", "p999"), (2, "pair_id", "p001")):
            with self.subTest(field=field, value=invalid), patch.dict(self.keys[index], {field: invalid}):
                self.write_rows()
                with self.assertRaises(ValueError):
                    h.assess(self.folder, frozen)

    def test_observation_leakage_and_source_checks(self):
        for field, invalid in (("origin", "synthetic"), ("origin", "consented"), ("user_id", "id-1"),
                               ("user_id", "1"), ("observed_profile_url", "https://github.com/STUDY-DEMO-001/"),
                               ("observed_profile_url", "https://example.invalid/account-1/")):
            with self.subTest(field=field), patch.dict(self.rows[0], {field: invalid}):
                self.write_rows()
                with self.assertRaises(ValueError):
                    h.predict(self.folder)
        self.observed.write_bytes(h.csv_bytes(self.rows, (*h.OBS, "label")))
        with self.assertRaises(ValueError):
            h.predict(self.folder)

    def test_changed_observation_or_prediction_rejected(self):
        checksum = h.predict(self.folder)
        with patch.dict(self.rows[0], account_bio="changed"):
            self.write_rows()
            with self.assertRaises(ValueError):
                h.assess(self.folder, checksum)
        self.write_rows()
        saved = json.loads(self.predictions.read_bytes())
        saved["predictions"]["p001"].pop("rules")
        self.predictions.write_text(json.dumps(saved), encoding="utf-8")
        for value in (checksum, h.digest(self.predictions)):
            with self.assertRaises(ValueError):
                h.assess(self.folder, value)

    def test_qwen_errors_are_counted_without_raw_text(self):
        with patch("qwen_identity.get_reviewer") as reviewer:
            reviewer.return_value.model_id = "test"
            reviewer.return_value.review.side_effect = RuntimeError("sensitive text")
            checksum = h.predict(self.folder, True)
        result = h.assess(self.folder, checksum)["methods"]["qwen"]
        self.assertEqual((result["errors_known"], result["errors_unknown"]), (2, 1))
        self.assertIsNone(result["estimates"]["accuracy_on_decided"])
        self.assertNotIn("sensitive text", self.predictions.read_text())

    def test_undefined_precision_and_small_sample_interval(self):
        self.assertIsNone(h.proportion(0, 0))
        self.assertEqual(h.proportion(0, 6)["wilson95"], [0., .3903])
        result = h.summarize([0, 1, None], [{"rules": "abstained"}] * 3)["rules"]
        self.assertEqual(result["estimates"]["coverage"]["rate"], 0.)
        self.assertIsNone(result["estimates"]["precision"])
        self.assertEqual(result["refusals_unknown"], 1)

    def test_example_reproduces_non_llm_decisions(self):
        p = self.folder.parent / "example"
        h.prepare(p, True)
        checksum = h.predict(p)
        actual = h.assess(p, checksum)
        self.assertEqual((actual["known"], actual["insufficient_inputs"]), (12, 4))
        self.assertEqual(actual["methods"]["logistic"]["f1"], .25)
        self.assertEqual(actual["methods"]["nickname"]["fp"], 3)
        self.assertIsNone(actual["methods"]["rules"]["precision"])
        saved = h.bundled_report()
        for key in actual["methods"]:
            self.assertEqual(actual["methods"][key], saved["methods"][key])
        self.assertIn("qwen", saved["methods"])

    def test_same_observations_and_baselines_across_versions(self):
        old, current = h.bundled_report(4), h.bundled_report(5)
        self.assertEqual((old["prompt_version"], current["prompt_version"]), (4, 5))
        self.assertEqual(old["truth_sha256"], current["truth_sha256"])
        for method in ("nickname", "rules", "logistic"):
            self.assertEqual(old["methods"][method], current["methods"][method])
        self.assertEqual(old["methods"]["qwen"]["errors"], 3)
        result = current["methods"]["qwen"]
        self.assertEqual((result["errors"], result["refusals_known"], result["refusals_unknown"]), (0, 12, 4))
        self.assertIsNone(result["precision"])
        with self.assertRaises(ValueError):
            h.bundled_report(6)
        with patch.dict(h.RUNS, {5: h.RUNS[4]}), self.assertRaises(ValueError):
            h.bundled_report(5)

    def test_demo_shows_only_bundled_results_and_pdf(self):
        from streamlit.testing.v1 import AppTest
        def launch_demo():
            import sys
            from unittest.mock import patch
            from streamlit_app import main
            with patch.object(sys, "argv", ["streamlit_app.py", "--demo"]):
                main()

        with patch("scripts.holdout.read_table", side_effect=AssertionError("Private files opened")):
            app = AppTest.from_function(launch_demo, default_timeout=45).run()
            app.radio(key="demo_nav").set_value("Проверка на 16 сценариях").run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.dataframe[0].value), 4)
            self.assertEqual(len(app.get("download_button")), 1)
            self.assertEqual(app.radio(key="holdout_version").value, 5)
            self.assertEqual(app.dataframe[1].value.iloc[-1]["Сбои"], 0)
            app.radio(key="holdout_version").set_value(4).run()
            self.assertEqual(app.dataframe[1].value.iloc[-1]["Сбои"], 1)
            app.radio(key="holdout_metric").set_value("Точность совпадений").run()
            self.assertFalse(app.exception)
            self.assertEqual(app.dataframe[0].value.iloc[1]["Точность совпадений"], "—")
            with patch("presentation.bundled_report", side_effect=ValueError("private")):
                app.run()
                self.assertFalse(app.exception)
                self.assertTrue(app.error)
                self.assertFalse(app.get("download_button"))

    def test_consented_inputs_require_participant_confirmation(self):
        for row in self.rows:
            row["origin"] = "consented"
        self.write_rows()
        checksum = h.predict(self.folder)
        with self.assertRaises(ValueError):
            h.assess(self.folder, checksum)
        for rec in self.keys[:2]:
            rec["basis"] = "confirmation"
        self.write_rows()
        self.assertEqual(h.assess(self.folder, checksum)["origin"], "consented")
