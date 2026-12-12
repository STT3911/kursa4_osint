import json
from unittest import TestCase
from unittest.mock import patch

from qwen_identity import (PROMPT_VERSION, QwenIdentityReviewer, build_response_parser,
                           direct_reference, evidence_schema, record, validate_response)
from scripts.check_profile_links import BIO, PROFILE, checks, pair, response


def accepts(obj, schema):
    text = json.dumps(obj, ensure_ascii=False)
    parser = build_response_parser(text, schema=schema)
    for char in text:
        if char not in parser.get_allowed_characters():
            return False
        parser = parser.add_character(char)
    return parser.can_end()


class ReferenceTests(TestCase):
    def setUp(self):
        left, right = pair()
        self.left = record(left, telegram=True)
        self.right = record(right)

    def test_controlled_matrix(self):
        self.assertGreaterEqual(PROMPT_VERSION, 5)
        with patch("socket.socket.connect", side_effect=AssertionError("Network")):
            self.assertEqual(checks(), 12)

    def test_non_profile_routes_and_unsafe_addresses(self):
        for url in ("http://profiles.example/cedar-team", "https://profiles.example:443/cedar-team",
                    "https://test@profiles.example/cedar-team", PROFILE + "?view=1",
                    PROFILE + "#x", PROFILE + "/../", "https://profiles.example/search/cedar-team",
                    "https://profiles.example/%63edar-team", "https://127.0.0.1/cedar-team",
                    "https://profiles.example//cedar-team", "https://[bad", PROFILE + "/posts"):
            with self.subTest(url=url):
                self.assertIsNone(direct_reference({"links": url}, self.right, url))

    def test_no_inference_from_free_text_or_search_seed(self):
        self.assertIsNone(direct_reference({"bio": PROFILE}, self.right, PROFILE))
        self.assertIsNone(direct_reference(self.left, record({"username": "cedar-team"}), PROFILE))
        self.assertIsNone(direct_reference({"bio": "https://site.example/?to=https://github.com/a"},
                                           self.right, "https://github.com/a"))

    def test_reference_never_promotes_or_overrides_contradictions(self):
        for verdict in ("possible_same_person", "insufficient_evidence"):
            raw = dict(response(), verdict=verdict)
            self.assertEqual(validate_response(json.dumps(raw), self.left, self.right,
                                               observed_url=PROFILE)["verdict"], verdict)
        obj = response()
        obj["contradictions"] = [{"left_field": "username", "right_field": "username",
                                  "left_quote": "alex_example", "right_quote": "cedar-team",
                                  "reason": "Different handles."}]
        self.assertEqual(validate_response(json.dumps(obj), self.left, self.right,
                                           observed_url=PROFILE)["verdict"], "possible_same_person")

    def test_exact_quote_constraints_on_short_records(self):
        schema = evidence_schema(self.left, self.right)
        obj = response()
        self.assertTrue(accepts(obj, schema))
        obj["matches"][0]["right_quote"] = "invented project"
        self.assertFalse(accepts(obj, schema))
        obj["matches"][0]["right_quote"] = self.right["username"]
        with self.assertRaisesRegex(ValueError, "not present"):
            validate_response(json.dumps(obj), self.left, self.right, observed_url=PROFILE)

    def test_missing_and_short_values_cannot_be_cited(self):
        left = dict(self.left, username="vm", bio="🌙")
        right = dict(self.right, bio="")
        schema = evidence_schema(left, right)
        for group in ("matches", "contradictions"):
            fields = schema["properties"][group]["items"]["properties"]
            self.assertNotIn("username", fields["left_field"]["enum"])
            self.assertNotIn("bio", fields["right_field"]["enum"])
            self.assertNotIn("🌙", fields["left_quote"]["enum"])
        reviewer = QwenIdentityReviewer()
        with patch.object(reviewer, "_load", side_effect=AssertionError("unexpected load")):
            self.assertEqual(reviewer.review({"bio": "🌙"}, {"bio": BIO})["verdict"], "insufficient_evidence")

    def test_long_fields_preserve_literal_substrings_and_independent_schemas(self):
        initial = evidence_schema(self.left, self.right)
        longer = dict(self.left, bio=BIO + "a" * 280)
        schema = evidence_schema(longer, self.right)
        self.assertTrue(accepts(response(), schema))
        self.assertNotIn("enum", schema["properties"]["matches"]["items"]["properties"]["left_quote"])
        self.assertIn("enum", initial["properties"]["matches"]["items"]["properties"]["left_quote"])
        self.assertEqual(validate_response(json.dumps(response()), longer, self.right,
                                           observed_url=PROFILE)["verdict"], "likely_same_person")

    def test_isolated_demo_revalidates_the_selected_scenario(self):
        from streamlit.testing.v1 import AppTest

        def launch():
            import sys
            from unittest.mock import patch
            from streamlit_app import main
            with patch.object(sys, "argv", ["streamlit_app.py", "--demo"]), patch(
                    "database.init_db", side_effect=AssertionError("Working database accessed")), patch(
                    "qwen_identity.get_reviewer", side_effect=AssertionError("Model requested")):
                main()

        app = AppTest.from_function(launch, default_timeout=45).run()
        app.radio(key="demo_nav").set_value("Проверка прямой ссылки").run()
        self.assertFalse(app.exception)
        self.assertTrue(app.success)
        for option in ("Ссылка отсутствует", "Чужой адрес", "Ник не подтверждён"):
            app.radio(key="link_scenario").set_value(option).run()
            self.assertTrue(app.warning)
            self.assertFalse(app.success)
        app.radio(key="link_scenario").set_value("Ошибка цитирования").run()
        self.assertFalse(app.exception)
        self.assertTrue(app.error)
        self.assertFalse(app.warning)
