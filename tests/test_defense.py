from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import database
from identity_matcher import FEATURE_NAMES, IdentityMatcher
from maintenance import MaintenanceQueue, backups, inspect_db, recover_copy
from model_lab import evaluate, fit
from pdf_report import anonymous_pdf, experiment_pdf
from scripts.train_identity_matcher import build_parser, train
from streamlit.testing.v1 import AppTest


class LabTests(TestCase):
    def test_challenge_metrics_and_pdf(self):
        fitted = fit(True, FEATURE_NAMES)
        result, curves = evaluate(fitted=fitted)
        self.assertEqual(len(result["methods"]), 4)
        self.assertEqual(len(result["cases"]), 16)
        for key, metrics in result["methods"].items():
            self.assertEqual(metrics["refusals_unknown"], 4)
            self.assertEqual(metrics["known_labels"], 12)
            self.assertEqual(sum(metrics[k] for k in ("tp", "tn", "fp", "fn", "refusals_known")), 12)
            self.assertEqual(curves[key][0][-1], 1)
        self.assertTrue(experiment_pdf(result).startswith(b"%PDF-"))
        baseline, _ = evaluate(low=.5, high=.5, guard=False, fitted=fitted)
        self.assertTrue(all(m["coverage_known"] == 1 for m in baseline["methods"].values()))
        with self.assertRaises(ValueError):
            evaluate(low=.8, high=.1)

    def test_no_evidence_overrides_high_score(self):
        engine = IdentityMatcher()
        with patch.object(engine, "_predict_score", return_value=(.99, "trained")):
            result = engine.match({"username": "abc"}, {"observed_username": "abc"})
            self.assertEqual(result["identity_verdict"], "insufficient_evidence")

    def test_anonymous_export_passes_only_counts(self):
        data = {"profile": {"bio": "sensitive"}, "groups": [{"group_name": "sensitive"}],
                "social_accounts": [{"profile_url": "sensitive", "review_note": "sensitive"}]}
        with patch("pdf_report._report") as make:
            anonymous_pdf(data)
            add, table = Mock(), Mock()
            make.call_args.args[1](add, table)
            self.assertNotIn("sensitive", str((add.call_args_list, table.call_args_list)))
            self.assertIn(["Кандидаты", 1], table.call_args.args[0])
        self.assertTrue(anonymous_pdf(data).startswith(b"%PDF-"))

    def test_resume_after_interrupt_and_reject_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "run.checkpoint"
            args = build_parser().parse_args(["--synthetic-only", "--compare-qwen", "--checkpoint",
                    str(path), "--labels", str(Path(__file__).parent / "fixtures/identity_synthetic.csv")])
            reviewer = Mock(model_id="test")
            item = {"verdict": "insufficient_evidence"}
            reviewer.review.side_effect = [item, KeyboardInterrupt()]
            with patch("qwen_identity.get_reviewer", return_value=reviewer):
                with self.assertRaises(KeyboardInterrupt):
                    train(args)
                self.assertEqual(list(json.loads(path.read_text())["completed"]), ["1"])
                reviewer.review.side_effect = [item] * 4
                self.assertEqual(train(args)["methods"]["qwen"]["errors"], 0)
                self.assertEqual(reviewer.review.call_count, 6)
                reviewer.model_id = "another"
                with self.assertRaisesRegex(ValueError, "Checkpoint"):
                    train(args)

    def test_demo_lab_controls_and_diagnostics_without_db(self):
        def launch():
            import sys
            from unittest.mock import patch
            from streamlit_app import main
            with patch.object(sys, "argv", ["streamlit_app.py", "--demo"]), patch(
                    "database.init_db", side_effect=AssertionError("Working DB was opened")):
                main()
        app = AppTest.from_function(launch, default_timeout=45).run()
        app.radio(key="demo_nav").set_value("Лаборатория моделей").run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.get("plotly_chart")), 2)
        app.slider(key="lab_bounds").set_value((50, 50))
        app.checkbox(key="lab_guard").uncheck()
        app.selectbox(key="lab_test").set_value(False)
        app.multiselect(key="lab_features").set_value(["username_exact", "name_similarity"]).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe[-1].value), 2)
        app.radio(key="demo_nav").set_value("Диагностика").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Диагностика" in h.value for h in app.header))


class OperationsTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.db = base / "test.db"
        patches = patch.multiple(database, DB_PATH=self.db, ACTIVE_DB_PATH=self.db,
                                 ACTIVE_DB_URI=False, AVATARS_DIR=base / "avatars", DB_READY=False)
        patches.start()
        self.addCleanup(patches.stop)
        database.save_profile(1, "Private name", "example", "Private bio", "")
        self.queue = MaintenanceQueue()
        self.addCleanup(self.queue.pool.shutdown)

    def complete(self, action, filename=""):
        key = self.queue.submit(action, filename)
        self.queue.tasks[key]["future"].result(timeout=10)
        state, percent, result = self.queue.status(key)
        self.assertEqual((state, percent), ("Готово", 100))
        return result

    def test_change_history_only_records_changes_and_omits_free_text(self):
        database.save_profile(1, "Private name", "example", None, "")
        self.assertEqual(len(database.recent_changes(1)), 1)
        database.save_profile(1, None, None, "", None)
        self.assertIn("удалено", database.recent_changes(1)[0]["detail"])
        self.assertNotIn("Private", str(database.recent_changes(1)))
        database.save_social_accounts(1, "example", [
            {"site_name": "GitHub", "profile_url": "https://github.com/example"}], "sherlock")
        account = database.get_profile_card(1)["social_accounts"][0]
        self.assertEqual(account["confidence_level"], "insufficient_evidence")
        database.update_social_account_review(account["id"], "rejected", "private comment")
        self.assertIn("rejected", database.recent_changes(1)[0]["detail"])
        self.assertNotIn("private comment", str(database.recent_changes()))

    def test_backup_restore_never_replaces_primary(self):
        self.complete("Проверка")
        name = self.complete("Копия")
        database.save_profile(2, "Second", None, None, None)
        copy = backups() / self.complete("Восстановление", name)
        inspect_db(copy)
        from contextlib import closing
        with closing(sqlite3.connect(copy)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM profiles").fetchone()[0], 1)
        self.assertEqual(database.get_existing_user_ids(), {1, 2})
        with self.assertRaises(ValueError):
            self.queue.submit("Восстановление", "../test.db")
        corrupt = backups() / "backup-broken.db"
        corrupt.write_bytes(b"corrupted")
        with self.assertRaises(sqlite3.DatabaseError):
            self.complete("Восстановление", corrupt.name)
        self.assertFalse(list(backups().glob("*.tmp")))

    def test_queued_cancel(self):
        import threading
        gate = threading.Event()
        self.queue.pool.submit(gate.wait, 10)
        try:
            key = self.queue.submit("Копия")
            self.queue.cancel(key)
            self.assertEqual(self.queue.status(key)[0], "Отменено")
        finally:
            gate.set()

    def test_recover_when_primary_is_unavailable(self):
        name = self.complete("Копия")
        with patch.object(database, "init_db", side_effect=RuntimeError):
            copy = recover_copy(name)
            inspect_db(copy)
        self.assertNotEqual(copy, self.db)

    def test_working_diagnostics_and_history(self):
        def launch():
            from streamlit_app import main
            main()
        app = AppTest.from_function(launch, default_timeout=45).run()
        self.assertFalse(app.exception)
        app.radio(key="nav_page").set_value("Диагностика").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Обслуживание SQLite" in h.value for h in app.subheader))
        app.radio(key="nav_page").set_value("Карточка профиля").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("История изменений" in h.label for h in app.expander))
