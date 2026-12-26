"""Interactive Telegram sign-in for a local, single-user Streamlit server."""
import asyncio
import os
from concurrent.futures import Future
from queue import Queue, Empty
from threading import Thread

import streamlit as st

from telegram_service import TelegramCollector


class SignIn:
    def __init__(self):
        self.events = Queue()
        self.pending = None
        self.step = "start"

    async def prompt(self, field):
        reply = Future()
        self.events.put((field, reply))
        return await asyncio.wait_for(asyncio.wrap_future(reply), timeout=300)

    def connect(self, api_id, api_hash, session):
        async def authenticate():
            collector = TelegramCollector(api_id, api_hash, session, prompt=self.prompt)
            async with collector.session() as client:
                if not await asyncio.wait_for(client.is_user_authorized(), timeout=15):
                    raise RuntimeError("Not authorized")
        try:
            asyncio.run(authenticate())
        except (Exception, asyncio.CancelledError) as exc:
            self.events.put(("error", type(exc).__name__))
            return
        self.events.put(("ready", (api_id, api_hash, session)))

    def start(self, api_id, api_hash, session):
        Thread(target=self.connect, args=(api_id, api_hash, session), daemon=True).start()


# Only used on loopback in explicit single-user mode. Keep keys out of
# environment variables inherited by external tools.
_credentials = None


def credentials():
    return _credentials


def allow_access():
    global _credentials
    # The flag explicitly enables one shared local account. Never expose this on a LAN.
    if st.get_option("server.address") != "127.0.0.1":
        st.error("Для входа нужен локальный сервер на 127.0.0.1.")
        return False
    if _credentials is not None:
        return True
    st.title("Вход в Telegram")
    st.caption("Локальная сессия · Доступ только с этого компьютера")
    login = st.session_state.get("telegram_login")
    labels = {"phone": "Номер телефона с кодом страны", "code": "Код входа из Telegram",
              "password": "Пароль двухэтапной проверки"}
    if login is None:
        st.write("Вставьте параметры своего приложения с my.telegram.org. Они останутся в памяти локального сервера до его остановки.")
        with st.form("telegram_credentials", clear_on_submit=True):
            api_id = st.text_input("API ID", type="password", autocomplete="off").strip()
            api_hash = st.text_input("API Hash", type="password", autocomplete="off").strip()
            if not st.form_submit_button("Продолжить", type="primary"):
                return False
        if not (api_id.isascii() and api_id.isdigit() and len(api_id) <= 10
                and 0 < int(api_id) < 2**31 and len(api_hash) == 32
                and all(c in "0123456789abcdefABCDEF" for c in api_hash)):
            st.warning("Проверьте API ID и API Hash. В первом поле укажите число, во втором — 32 символа.")
            return False
        login = SignIn()
        st.session_state["telegram_login"] = login
        login.start(api_id, api_hash, os.getenv("TELEGRAM_SESSION") or "osint_session")
    elif login.step in labels:
        with st.form("auth_" + login.step, clear_on_submit=True):
            value = st.text_input(labels[login.step], type="password", autocomplete="off")
            if not st.form_submit_button("Подтвердить", type="primary"):
                return False
        if login.pending.done():
            st.session_state.pop("telegram_login", None)
            st.warning("Время ожидания истекло. Начните вход заново.")
            st.button("Начать заново")
            return False
        if not value.strip():
            st.warning("Заполните поле.")
            return False
        login.pending.set_result(value if login.step == "password" else value.strip())
        login.pending = None
        login.step = "waiting"
    with st.spinner("Подключаемся к Telegram…"):
        try:
            step, result = login.events.get(timeout=85)
        except Empty:
            st.warning("Запрос ещё выполняется.")
            st.button("Проверить подключение")
            return False
    if step in labels:
        login.step, login.pending = step, result
        st.rerun()
    st.session_state.pop("telegram_login", None)
    if step == "ready":
        _credentials = result
        st.session_state["pending_nav_page"] = "Сбор данных"
        st.rerun()
    st.error(f"Вход не выполнен ({result}). Проверьте подключение и введённые данные.")
    st.button("Начать заново")
    return False
