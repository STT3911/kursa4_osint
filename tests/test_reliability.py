from __future__ import annotations

import csv
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import database
import link_graph
import osint_bot
import snoop_integration as snoop
import telegram_service as telegram
from local_identity_review import process_qwen_review
from qwen_identity import validate_response
from scripts import train_identity_matcher as training
from security_analyzer import detect_coordinated_behavior


class DatabaseAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        patcher = patch.multiple(database, DB_PATH=base / "test.db",
                                 AVATARS_DIR=base / "avatars", DB_READY=False,
                                 ACTIVE_DB_PATH=base / "test.db", ACTIVE_DB_URI=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = "https://github.com/example"
        self.capture = [{"site_name": "GitHub", "profile_url": self.url}]
        database.save_profile(1, "Alex", "example", "Synthetic Cedar research project", "")

    def test_account_card_counts_reviews_and_migration(self):
        database.save_social_accounts(1, "example", self.capture, "sherlock")
        first = database.get_profile_card(1)
        account_id = first["social_accounts"][0]["id"]
        database.update_social_account_review(account_id, "confirmed", "test operator")
        database.save_social_accounts(1, "example", self.capture, "sherlock")
        database.save_social_accounts(1, "example",
                                      [{"site_name": "GitHub.com", "profile_url": "https://GitHub.com/EXAMPLE/"}],
                                      "maigret")
        for _ in range(2):
            database._initialize_schema(database.DB_PATH, seed_from_csv=False)
        card = database.get_profile_card(1)
        self.assertEqual(card["profile"]["account_count"], 1)
        self.assertEqual(card["profile"]["site_count"], 1)
        self.assertEqual(card["profile"]["osint_score"], first["profile"]["osint_score"])
        self.assertEqual(card["social_accounts"][0]["source"], "maigret, sherlock")
        self.assertEqual(card["social_accounts"][0]["review_note"], "test operator")
        with database.get_connection() as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)
        database.save_social_accounts(1, "example", [*self.capture, {
            "site_name": "GitHub", "profile_url": "https://github.com/another",
        }], "sherlock")
        profile = database.get_profile_card(1)["profile"]
        self.assertEqual((profile["account_count"], profile["site_count"]), (2, 1))

    def test_pre_v1_account_id_survives_schema_upgrade(self):
        with database.get_connection() as conn:
            conn.execute("DROP TABLE social_accounts")
            conn.execute("""CREATE TABLE social_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, site_name TEXT NOT NULL,
                profile_url TEXT NOT NULL, username TEXT, source TEXT, checked_at TEXT NOT NULL,
                UNIQUE(user_id, site_name, profile_url)
            )""")
            conn.execute("INSERT INTO social_accounts VALUES (91, 1, 'GitHub', ?, 'example', 'snoop', '2026-11-01')",
                         (self.url,))
            database._ensure_social_account_reviews_table(conn)
            conn.execute("INSERT INTO social_account_reviews VALUES (91, 'confirmed', 'test', '2026-11-02')")
            conn.execute("PRAGMA user_version = 0")
        for _ in range(2):
            database._initialize_schema(database.DB_PATH, seed_from_csv=False)
        account = database.get_profile_card(1)["social_accounts"][0]
        self.assertEqual((account["id"], account["source"], account["review_status"]), (91, "snoop", "confirmed"))

    def test_100_point_scale_matches_breakdown(self):
        database.save_profile(1, "Alex", "example", "a" * 130, None)
        for group in ("direct_lookup", "group-a", "group-b", "group-c"):
            database.link_user_group(1, group)
        database.save_social_accounts(1, "example", self.capture + [
            {"site_name": "One", "profile_url": "https://one.example/account"},
            {"site_name": "Two", "profile_url": "https://two.example/account"},
        ])
        with database.get_connection() as conn:
            conn.execute("UPDATE profiles SET photo_path = 'avatars/1.jpg'")
        profile = database.get_profile_card(1)["profile"]
        self.assertEqual(profile["group_count"], 3)
        self.assertEqual(profile["osint_score"], 100)
        self.assertEqual(sum(val for key, val in profile.items() if key.endswith("_points")), 100)

    def test_failure_retains_last_observation_and_removal_invalidates_matches(self):
        database.save_social_accounts(1, "example", self.capture)
        saved = database.get_profile_card(1)["profile"]
        database.save_profile(1, None, None, None, None)
        retained = database.get_profile_card(1)["profile"]
        self.assertEqual(retained["bio"], saved["bio"])
        self.assertEqual(retained["bio_observed_at"], saved["bio_observed_at"])
        database.save_profile(1, None, "", "", "")
        card = database.get_profile_card(1)
        self.assertEqual(card["profile"]["bio"], "")
        self.assertEqual(card["profile"]["username"], "")
        self.assertFalse(card["social_accounts"])
        with self.assertRaises(database.StaleUsernameCheck):
            database.save_social_accounts(1, "example", self.capture)
        database.mark_username_error(1, "example", "late error")
        self.assertEqual(database.get_profile_card(1)["profile"]["sherlock_status"], "")

    def test_late_source_result_cannot_overwrite_newer_success(self):
        old_run = database.start_source_run(1, "example", "sherlock")
        new_run = database.start_source_run(1, "example", "sherlock")
        database.save_social_accounts(1, "example", self.capture, run_id=new_run)
        with self.assertRaises(database.StaleUsernameCheck):
            database.save_social_accounts(1, "example", [], run_id=old_run)
        self.assertFalse(database.fail_source_run(1, "example", "sherlock", old_run, "late"))
        card = database.get_profile_card(1)
        self.assertEqual(card["social_accounts"][0]["run_id"], new_run)
        self.assertEqual(card["profile"]["sherlock_status"], "done")

    def test_failed_check_can_retry_twice_then_requires_manual_action(self):
        self.assertTrue(database.queue_username_check_if_needed(1, "example"))
        self.assertTrue(database.list_pending_username_checks())
        database.save_social_accounts(1, "example", self.capture, "sherlock")
        for _ in range(2):
            database.mark_username_error(1, "example", "temporary")
            self.assertTrue(database.queue_username_check_if_needed(1, "example"))
        database.mark_username_error(1, "example", "third failure")
        self.assertFalse(database.queue_username_check_if_needed(1, "example"))
        self.assertEqual(database.get_profile_card(1)["profile"]["account_count"], 1)
        for _ in range(3):
            self.assertTrue(database.queue_enrichment_check_if_needed(1, "example", "snoop"))
            database.mark_enrichment_error(1, "example", "snoop", "temporary")
        self.assertFalse(database.queue_enrichment_check_if_needed(1, "example", "snoop"))
        database.mark_enrichment_done(1, "example", "snoop", 0)

    def test_fixture_pipeline_profile_to_snapshot_to_report(self):
        database.save_social_accounts(1, "example", self.capture)
        evidence = {"fetch_status": "ok", "observed_username": "example",
                    "display_name": "Alex", "bio": "Synthetic Cedar research project"}
        review = {"verdict": "possible_same_person", "matches": [], "contradictions": [], "runtime": {}}
        with patch("local_identity_review.fetch_public_account", return_value=evidence) as fetch, \
             patch("qwen_identity.QwenIdentityReviewer.review", return_value=review.copy()):
            self.assertEqual(process_qwen_review(1)["analyzed_count"], 1)
            self.assertEqual(process_qwen_review(1)["analyzed_count"], 1)
            fetch.assert_called_once()
        card = database.get_profile_card(1)
        self.assertEqual(card["social_accounts"][0]["observed_username"], "example")
        self.assertEqual(card["social_accounts"][0]["qwen_review"]["verdict"], "possible_same_person")
        output = Path(self.temp.name) / "profile.md"
        with patch.object(database, "PROFILE_REPORTS_DIR", output.parent):
            result = database.export_profile_report_markdown(1)
        self.assertIn(self.url, result.read_text(encoding="utf-8"))
        database.save_profile(1, None, None, "", None)
        self.assertNotIn("qwen_review", database.get_profile_card(1)["social_accounts"][0])


class SnoopAcceptanceTests(unittest.TestCase):
    def test_old_csv_and_missing_report_are_distinct_from_empty_results(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)
            old_dir = source / "results" / "nicknames" / "csv"
            old_dir.mkdir(parents=True)
            (old_dir / "old.csv").write_text("site;profile_url;status\nTest;https://example.org/old;found\n")

            runs = []

            def run(args, *, cwd, **kwargs):
                runs.append(cwd)
                report = Path(cwd) / "results" / "nicknames" / "csv" / f"{args[-1]}.csv"
                if args[-1] != "missing":
                    report.parent.mkdir(parents=True)
                    report.write_text("site;profile_url;status\n")
                return subprocess.CompletedProcess(args, 0)

            with patch.object(snoop, "find_snoop_command", return_value=(["snoop"], source)), \
                 patch.object(snoop.subprocess, "run", side_effect=run):
                self.assertEqual(snoop.run_snoop("empty"), [])
                with self.assertRaisesRegex(RuntimeError, "CSV"):
                    snoop.run_snoop("missing")
                self.assertEqual(snoop.run_snoop("empty"), [])
            self.assertEqual(len(set(runs)), 3)
            self.assertTrue((old_dir / "old.csv").exists())

    def test_malformed_report_has_explicit_error(self):
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "bad.csv"
            report.write_text("unexpected")
            with self.assertRaisesRegex(ValueError, "header"):
                snoop.parse_snoop_csv(report, "broken")


class BotAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_and_unauthorized_access_is_closed(self):
        allowed = AsyncMock()
        handler = osint_bot.restricted(allowed)
        update = SimpleNamespace(effective_user=SimpleNamespace(id=5),
                                 effective_chat=SimpleNamespace(type="private"),
                                 message=SimpleNamespace(reply_text=AsyncMock()))
        with patch.object(osint_bot, "_ALLOWED_USERS", set()):
            await handler(update, None)
        with patch.object(osint_bot, "_ALLOWED_USERS", {5}):
            update.effective_chat.type = "group"
            await handler(update, None)
            allowed.assert_not_awaited()
            update.effective_chat.type = "private"
            await handler(update, None)
        allowed.assert_awaited_once()
        self.assertEqual(osint_bot._allowed_ids("5, invalid"), set())

    async def test_chat_collects_only_when_allowed(self):
        chat = SimpleNamespace(id=-10021, username=None, title="Test")
        msg = SimpleNamespace(chat=chat, from_user=SimpleNamespace(id=5, first_name="Alex", username="example"),
                              forward_origin=None, reply_to_message=None)
        with patch.object(osint_bot, "_ALLOWED_CHATS", {-10022}), \
             patch.object(database, "save_profile") as save, patch.object(database, "link_user_group"):
            await osint_bot.handle_group_message(SimpleNamespace(message=msg), None)
            save.assert_not_called()
            chat.id = -10022
            await osint_bot.handle_group_message(SimpleNamespace(message=msg), None)
            save.assert_called_once()


class TelegramAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_interactive_login_submits_code_and_releases_session(self):
        from types import SimpleNamespace
        client = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(),
                                 is_user_authorized=AsyncMock(return_value=False),
                                 send_code_request=AsyncMock(return_value=SimpleNamespace(phone_code_hash="hash")),
                                 sign_in=AsyncMock())
        collector = telegram.TelegramCollector("123", "testhash", prompt=AsyncMock(side_effect=["+111111", "12345"]))
        with patch.object(telegram, "IMPORT_ERROR", None), patch.object(telegram, "TelegramClient", return_value=client):
            async with collector.session():
                pass
        client.sign_in.assert_awaited_once_with(phone="+111111", code="12345", phone_code_hash="hash")
        client.disconnect.assert_awaited_once()

    async def test_session_lease_prevents_a_second_client(self):
        client = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(),
                                 is_user_authorized=AsyncMock(return_value=True))
        collector = telegram.TelegramCollector("123", "testhash", session_name="fixture-exclusive")
        with patch.object(telegram, "IMPORT_ERROR", None), patch.object(telegram, "TelegramClient", return_value=client) as ctor:
            async with collector.session():
                with self.assertRaisesRegex(RuntimeError, "уже используется"):
                    async with collector.session():
                        self.fail("Concurrent client was started")
            self.assertEqual(ctor.call_count, 1)

    async def test_login_ready_unauthorized_and_cancelled(self):
        client = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(), is_user_authorized=AsyncMock())
        collector = telegram.TelegramCollector("123", "testhash")
        events = []
        with patch.object(telegram, "IMPORT_ERROR", None), patch.object(telegram, "TelegramClient", return_value=client):
            client.is_user_authorized.return_value = True
            async with collector.session(events.append):
                pass
            client.is_user_authorized.return_value = False
            with self.assertRaisesRegex(RuntimeError, "Tkinter"):
                async with collector.session(events.append):
                    self.fail("An unauthorized session was yielded")
            collector.prompt = AsyncMock(return_value=None)
            import asyncio
            with self.assertRaises(asyncio.CancelledError):
                async with collector.session(events.append):
                    self.fail("A cancelled session was yielded")
        self.assertEqual(client.disconnect.await_count, 3)
        self.assertEqual([event["stage"] for event in events], [
            "connecting", "authorized", "connecting", "authorization_required", "failed",
            "connecting", "authorization_required", "waiting_phone", "cancelled",
        ])


class DataAndEvidenceTests(unittest.TestCase):
    def test_name_only_has_no_positive_verdict(self):
        pair = {"name": "Alex"}
        evidence = {"left_field": "name", "left_quote": "Alex", "right_field": "name",
                    "right_quote": "Alex", "reason": "same name"}
        result = validate_response(json.dumps({"verdict": "likely_same_person",
                                  "matches": [evidence], "contradictions": []}), pair, pair)
        self.assertEqual(result["verdict"], "insufficient_evidence")

    def test_identical_names_marked_as_contradictions_are_discarded(self):
        pair = {"name": "Alex", "username": "alex"}
        evidence = {"left_field": "name", "left_quote": "Alex", "right_field": "name",
                    "right_quote": "Alex", "reason": "incorrect explanation"}
        result = validate_response(json.dumps({"verdict": "unlikely_same_person", "matches": [],
                                  "contradictions": [evidence]}), pair, pair)
        self.assertEqual(result["verdict"], "insufficient_evidence")

    def test_same_website_is_not_a_social_edge(self):
        profiles = [{"user_id": i, "username": f"test{i + 10000}"} for i in range(3)]
        accounts = [{"user_id": i, "site_name": "GitHub"} for i in range(3)]
        graph = link_graph.build_link_graph(profiles, [], accounts)
        self.assertEqual(graph.number_of_edges(), 0)
        self.assertIn("3 из 3", detect_coordinated_behavior(profiles)["verdict"])

    def test_fixed_split_rejects_leakage_from_right_person(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "example.csv"
            records = [
                dict(label="0", split="train", left_person_id="a", right_person_id="b", user_id="1",
                     profile_url="https://github.com/b", origin="synthetic"),
                dict(label="0", split="test", left_person_id="c", right_person_id="b", user_id="2",
                     profile_url="https://github.com/b2", origin="synthetic"),
            ]
            with path.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(output, fieldnames=list(records[0]), delimiter=";")
                writer.writeheader()
                writer.writerows(records)
            with self.assertRaisesRegex(ValueError, "person crosses splits"):
                training.load_labeled_pairs(path)


class SearchAcceptanceTests(unittest.TestCase):
    def test_lexical_search_uses_updated_bio_after_invalidation(self):
        from nlp_search_engine import NLPSearchEngine
        from scripts.evaluate_search import evaluate

        profiles = [{"user_id": 1, "bio": "cedarmap Python coding"},
                    {"user_id": 2, "bio": "figma UI design"}]
        with patch("nlp_search_engine._ensure_sentence_transformers", return_value=False), \
             patch.object(database, "get_search_dataset", side_effect=lambda: list(profiles)):
            engine = NLPSearchEngine()
            result = evaluate([{"query": "cedarmap", "relevant_ids": [1]},
                               {"query": "figma", "relevant_ids": [2]}], engine, 1)
            self.assertEqual(result["rankings"]["baseline"]["precision"], 1)
            self.assertEqual(result["rankings"]["hybrid"]["ndcg"], 1)
            profiles[0] = {"user_id": 1, "bio": ""}
            engine.invalidate()
            self.assertEqual(engine.search("cedarmap"), [])
