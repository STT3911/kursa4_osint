from __future__ import annotations

import sys
import tempfile
from collections import Counter
from pathlib import Path
from unittest import TestCase

from pdf_report import experiment_pdf, profile_pdf
from presentation import demo_graph, read_experiment
from scripts.generate_synthetic_pairs import write_fixture
from scripts.train_identity_matcher import load_labeled_pairs
from streamlit.testing.v1 import AppTest


class PresentationTests(TestCase):
    def test_expanded_fixture_is_reproducible_and_disjoint(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pairs.csv"
            write_fixture(path)
            fixture = Path(__file__).parent / "fixtures" / "identity_extended_synthetic.csv"
            self.assertEqual(path.read_bytes(), fixture.read_bytes())
            rows = load_labeled_pairs(path)
        self.assertEqual(Counter(row["split"] for row in rows),
                         {"train": 80, "validation": 30, "test": 20})
        self.assertEqual(Counter(row["label"] for row in rows),
                         {1: 52, 0: 52, None: 26})

    def test_both_experiments_have_matching_fixture_and_pdf(self):
        for name in ("Расширенная выборка", "Исходный контрольный тест"):
            report, rows = read_experiment(name)
            self.assertEqual(len(rows), len(report["cases"]))
            data = experiment_pdf(report)
            self.assertTrue(data.startswith(b"%PDF-"))
            self.assertGreater(len(data), 20000)
        data = profile_pdf({"profile": {"first_name": "Тест <&>", "username": "example",
                                       "bio": "Описание"},
                            "social_accounts": [{"site_name": "Test", "profile_url": "https://example.invalid",
                                                 "confidence_score": 25, "review_status": "pending",
                                                 "discoveries": [{"source": "fixture", "checked_at": "2026-12-12"}]}]})
        self.assertTrue(data.startswith(b"%PDF-"))

    def test_demo_graph_contains_two_distinct_observations(self):
        graph = demo_graph()
        self.assertEqual(graph.number_of_nodes(), 3)
        self.assertEqual(graph.number_of_edges(), 2)
        self.assertEqual({attr["edge_type"] for _, _, attr in graph.edges(data=True)},
                         {"group", "interact"})

    def test_demo_does_not_initialize_working_database(self):
        def run_demo():
            import sys
            from unittest.mock import patch
            from streamlit_app import main
            with patch.object(sys, "argv", ["streamlit_app.py", "--demo"]), \
                 patch("database.init_db", side_effect=AssertionError("Working DB was opened")):
                main()
        app = AppTest.from_function(run_demo, default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Демонстрация сопоставления" in item.value for item in app.header))
        app.selectbox[1].set_value(1).run()
        self.assertFalse(app.exception)
        app.radio(key="demo_nav").set_value("Эксперименты").run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Экспериментальная оценка" in item.value for item in app.header))
