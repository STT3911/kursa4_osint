"""Regression checks for the offline presentation and explicit report downloads."""
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

import database
from pdf_report import pair_pdf
from presentation import (PAIR_FILTERS, case_indices, comparison_html, pair_data,
                          read_experiment, validate_cases)


def launch_demo():
    import sys
    from unittest.mock import patch
    from streamlit_app import main
    with patch.object(sys, "argv", ["streamlit_app.py", "--demo"]), patch(
            "database.init_db", side_effect=AssertionError("Unexpected database access")):
        main()


class DemoTests(TestCase):
    def setUp(self):
        self.dataset = "Расширенная выборка"
        self.report, self.rows = read_experiment(self.dataset)

    def test_decision_filters_exclude_abstentions_and_unknowns_from_errors(self):
        all_rows, errors, disagreements, unknown = [case_indices(self.report, f) for f in PAIR_FILTERS]
        self.assertEqual(list(map(len, (all_rows, errors, disagreements, unknown))), [20, 10, 8, 4])
        self.assertIn(7, errors)
        self.assertNotIn(7, disagreements)
        self.assertTrue(set(unknown).isdisjoint(errors))

    def test_inconsistent_reports_are_rejected(self):
        for target, key, wrong in [(self.report["cases"][0], "label", 0),
                                   (self.report["methods"]["trained"], "tp", 42),
                                   (self.report["methods"]["qwen"], "first_pair_seconds", -1),
                                   (self.report["cases"][0], "qwen_verdict", "insufficient_evidence")]:
            with self.subTest(field=key), patch.dict(target, {key: wrong}), self.assertRaises(ValueError):
                validate_cases(self.report, self.rows)

    def test_pair_download_includes_both_sides_and_escaped_fields(self):
        row = dict(self.rows[7], account_bio="<b>right & only</b>", telegram_bio="left")
        data = pair_data(self.report, row, 7, self.dataset)
        html = comparison_html(data)
        self.assertIn("&lt;b&gt;right &amp; only&lt;/b&gt;", html)
        self.assertNotIn("<b>", html)
        self.assertEqual(data["fields"][2][1:], ["left", row["account_bio"]])
        self.assertTrue(pair_pdf(data).startswith(b"%PDF-"))
        with patch("pdf_report._report") as make:
            pair_pdf(data)
            items = []
            make.call_args.args[1](lambda *args: items.append(args), lambda rows, widths: items.extend(rows))
            self.assertIn(data["fields"][2], items)
            self.assertIn(data["outcomes"][-1], items)
            self.assertIn(("Эталон — Разные люди", "heading"), items)

    def test_blind_answer_is_scoped_to_one_pair_and_dataset(self):
        app = AppTest.from_function(launch_demo, default_timeout=45).run()
        app.radio(key="demo_filter").set_value("Без эталона").run()
        app.toggle(key="demo_blind").set_value(True).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.selectbox[1].options), 20)
        self.assertNotIn("Прямая ссылка", str(app.selectbox[1].options))
        self.assertFalse(app.get("download_button"))
        self.assertFalse(any(r.key == "demo_filter" for r in app.radio))
        answer = next(r for r in app.radio if r.label == "Ваш ответ")
        answer.set_value("Совпадение").run()
        self.assertTrue(app.get("download_button"))
        app.button(key="demo_next").click().run()
        self.assertEqual(app.selectbox[1].value, 1)
        self.assertIsNone(next(r for r in app.radio if r.label == "Ваш ответ").value)
        self.assertFalse(app.get("download_button"))
        app.selectbox[0].set_value("Исходный контрольный тест").run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.selectbox[1].options), 5)
        self.assertFalse(app.get("download_button"))

    def test_navigation_wraps_inside_filter_and_graph_is_separate(self):
        app = AppTest.from_function(launch_demo, default_timeout=45).run()
        app.radio(key="demo_filter").set_value("Ошибки методов").run()
        app.button(key="demo_prev").click().run()
        self.assertEqual(app.selectbox[1].value, 17)
        app.button(key="demo_next").click().run()
        self.assertEqual(app.selectbox[1].value, 1)
        app.radio(key="demo_nav").set_value("Граф связей").run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.get("plotly_chart")), 1)

    def test_lab_threshold_tradeoff_is_reproducible(self):
        from lab_view import FEATURE_NAMES, lab_results
        from pdf_report import experiment_pdf
        _, result, _ = lab_results(True, tuple(FEATURE_NAMES), (50, 50), True)
        logistic = result["methods"]["LogisticRegression"]
        self.assertEqual((logistic["fp"], logistic["known_labels"]), (4, 12))
        change = next(row for row in result["changes"] if row["Алгоритм"] == "LogisticRegression")
        self.assertEqual(change["Δ F1, п. п."], 41.67)
        self.assertEqual(change["Δ покрытия, п. п."], 75.0)
        self.assertEqual(change["Δ ложных совпадений"], 3)
        self.assertTrue(experiment_pdf(result).startswith(b"%PDF-"))

    def test_lab_baseline_and_reset_preserve_test(self):
        app = AppTest.from_function(launch_demo, default_timeout=45).run()
        app.radio(key="demo_nav").set_value("Лаборатория моделей").run()
        app.selectbox(key="lab_test").set_value(False)
        app.slider(key="lab_bounds").set_value((50, 50))
        app.checkbox(key="lab_guard").uncheck().run()
        self.assertFalse(app.exception)
        delta = app.dataframe[1].value
        self.assertEqual(len(delta), 4)
        self.assertTrue((delta["Δ покрытия, п. п."] >= 0).all())
        app.multiselect(key="lab_features").set_value([]).run()
        self.assertFalse(app.get("download_button"))
        app.button(key="lab_reset").click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.selectbox(key="lab_test").value)
        self.assertEqual(app.slider(key="lab_bounds").value, (35, 65))
        self.assertTrue(app.checkbox(key="lab_guard").value)
        self.assertEqual(len(app.multiselect(key="lab_features").value), 12)
        self.assertEqual(len(app.dataframe), 2)


class ExportTests(TestCase):
    def test_no_read_or_write_before_request_and_safe_default(self):
        def launch():
            import streamlit as st
            from streamlit_app import render_exports_page
            st.session_state.selected_profile_id = 1
            render_exports_page()

        with patch("database.get_profile_card", return_value={"profile": {}, "groups": [],
                                                             "social_accounts": []}) as get_card, patch(
                "streamlit_app.export_bytes") as writer:
            app = AppTest.from_function(launch, default_timeout=30).run()
            self.assertEqual(app.selectbox[0].value, "Обезличенная сводка")
            get_card.assert_not_called()
            self.assertFalse(app.get("download_button"))
            app.button[0].click().run()
            self.assertFalse(app.exception)
            get_card.assert_called_once_with(1)
            writer.assert_not_called()
            self.assertTrue(app.get("download_button"))
            app.selectbox[0].set_value("Полная карточка").run()
            self.assertFalse(app.get("download_button"))
            get_card.side_effect = ValueError("private data")
            app.button[0].click().run()
            self.assertFalse(app.exception)
            self.assertNotIn("private data", app.error[0].value)

    def test_explicit_download_does_not_replace_local_reports(self):
        from streamlit_app import export_bytes
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "test.db"
            saved = root / "old.csv"
            saved.write_bytes(b"keep")
            with patch.multiple(database, DB_PATH=db, ACTIVE_DB_PATH=db, ACTIVE_DB_URI=False,
                                AVATARS_DIR=root / "avatars", DB_READY=False, BASELINE_DATASET_PATH=saved,
                                PROFILE_REPORTS_DIR=root / "reports"):
                database.save_profile(1, "Example", "demo", "bio", "")
                for kind in ("Базовый CSV", "Расширенный CSV", "Анализ OSINT",
                             "Сводка по курсовой", "Карточка профиля"):
                    self.assertTrue(export_bytes(kind, 1))
                self.assertFalse((root / "reports").exists())
                self.assertEqual(saved.read_bytes(), b"keep")
