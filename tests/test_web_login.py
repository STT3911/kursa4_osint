from unittest import TestCase
from unittest.mock import patch, AsyncMock
from contextlib import asynccontextmanager

from streamlit.testing.v1 import AppTest
import web_login


def launch():
    import streamlit as st
    from web_login import allow_access
    if allow_access():
        st.success("Ready")


class LocalSignInTests(TestCase):
    def setUp(self):
        cache = patch.object(web_login, "_credentials", None)
        cache.start()
        self.addCleanup(cache.stop)

    def test_require_loopback_even_after_login(self):
        web_login._credentials = ("123", "test", "example")
        with patch.object(web_login.st, "get_option", return_value="0.0.0.0"):
            self.assertFalse(web_login.allow_access())

    def test_progressive_login(self):
        received = []

        @asynccontextmanager
        async def auth(collector):
            for field in ("phone", "code", "password"):
                received.append(await collector.prompt(field))
            yield AsyncMock(is_user_authorized=AsyncMock(return_value=True))

        original = web_login.st.get_option
        def options(key):
            return "127.0.0.1" if key == "server.address" else original(key)

        with patch.object(web_login.TelegramCollector, "session", auth), \
             patch.object(web_login.st, "get_option", side_effect=options):
            app = AppTest.from_function(launch, default_timeout=20).run()
            app.text_input[0].set_value("12345")
            app.text_input[1].set_value("0" * 32)
            app.button[0].click().run()
            for sample in ["111", "222", "word"]:
                self.assertFalse(app.exception)
                self.assertEqual(len(app.text_input), 1)
                app.text_input[0].set_value(sample)
                app.button[0].click().run()
            self.assertFalse(app.exception)
            self.assertEqual(received, ["111", "222", "word"])
            self.assertFalse(app.text_input)
            self.assertEqual(app.success[0].value, "Ready")
            self.assertEqual(web_login.credentials()[:2], ("12345", "0" * 32))
