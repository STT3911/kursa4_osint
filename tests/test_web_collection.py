import os
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from unittest import TestCase
from unittest.mock import AsyncMock, patch

import streamlit as st
from streamlit.testing.v1 import AppTest

import database
from local_identity_review import add_github_candidate
from scripts import parser
from telegram_service import TelegramCollector


class WebCollectionTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "temporary.db"
        settings = patch.multiple(database, DB_PATH=db, ACTIVE_DB_PATH=db,
                                  DB_READY=False, ACTIVE_DB_URI=False)
        settings.start()
        self.addCleanup(settings.stop)
        st.cache_data.clear()
        self.addCleanup(st.cache_data.clear)

    def test_manual_links_do_not_replace_other_candidates(self):
        database.save_profile(1, "Example", "example", "", "")
        for url in ["https://github.com/Someone", "https://github.com/another",
                    "https://www.github.com/someone/"]:
            add_github_candidate(1, "example", url)
        rows = database.get_profile_card(1)["social_accounts"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["review_status"] == "pending" for row in rows))
        for url in ["https://github.com/example/repo", "https://github.com@other.org/example",
                    "https://github.com/example?query=1", "http://github.com/example"]:
            with self.assertRaises(ValueError):
                add_github_candidate(1, "example", url)

    @patch.dict(os.environ, TELEGRAM_API_ID="12345", TELEGRAM_API_HASH="private-test")
    @patch.object(TelegramCollector, "collect_group", new_callable=AsyncMock)
    @patch.object(TelegramCollector, "collect_profile", new_callable=AsyncMock)
    def test_single_profile_and_card(self, profile, group):
        def launch():
            from streamlit_app import main
            main()
        async def collect(target):
            database.save_profile(10, "Sample", "example", "Sample bio", "")
            return {"user_id": 10}
        profile.side_effect = collect
        app = AppTest.from_function(launch, default_timeout=45).run()
        app.radio(key="nav_page").set_value("Сбор данных").run()
        self.assertFalse(app.exception)
        self.assertEqual([x.label for x in app.text_input], ["Ссылка t.me, @ник или ID профиля"])
        app.button[0].click().run()
        profile.assert_not_awaited()
        app.text_input(key="telegram_profile").set_value("@example")
        app.button[0].click().run()
        self.assertFalse(app.exception)
        profile.assert_awaited_once_with("@example")
        group.assert_not_awaited()
        next(b for b in app.button if b.label == "Открыть собранный профиль").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["selected_profile_id"], 10)
        self.assertEqual(app.radio(key="nav_page").value, "Карточка профиля")

    def test_web_starts_only_after_session_close(self):
        events = []
        @asynccontextmanager
        async def session(*args):
            events.append("login")
            yield None
            events.append("closed")
        with patch.object(TelegramCollector, "session", session), \
             patch.object(sys, "argv", ["parser.py", "--web"]), \
             patch.dict(os.environ, TELEGRAM_API_ID="12345", TELEGRAM_API_HASH="private-test"), \
             patch.object(parser.subprocess, "call", return_value=0) as start:
            start.side_effect = lambda *a, **kw: events.append("web") or 0
            self.assertEqual(parser.main(), 0)
            self.assertEqual(events, ["login", "closed", "web"])
            self.assertNotIn("private-test", str(start.call_args.args))
            self.assertIn("--server.address=127.0.0.1", start.call_args.args[0])
