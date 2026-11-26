from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import logging
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

import database
from config import env_first, load_env_file
from ai_classifier import normalize_username

try:
    from telethon import TelegramClient
    from telethon.errors import FloodWaitError, SessionPasswordNeededError
    from telethon.tl.functions.users import GetFullUserRequest
except ImportError as exc:
    TelegramClient = None
    FloodWaitError = Exception
    GetFullUserRequest = None
    IMPORT_ERROR = exc
else:
    IMPORT_ERROR = None

log = logging.getLogger(__name__)

EventCallback = Callable[[dict], None] | None

@dataclass
class CollectionStats:
    new_profiles: int = 0
    existing_profiles: int = 0
    queued_usernames: int = 0
    skipped_usernames: int = 0

class TelegramCollector:
    def __init__(
        self,
        api_id: str,
        api_hash: str,
        session_name: str = "osint_session",
        delay_seconds: float = 1.5,
        prompt: Callable[[str], Awaitable[str | None]] | None = None,
    ) -> None:
        load_env_file()
        self.api_id = str(api_id or "").strip() or env_first("TELEGRAM_API_ID", "TG_API_ID")
        self.api_hash = str(api_hash or "").strip() or env_first("TELEGRAM_API_HASH", "TG_API_HASH")
        self.session_name = session_name or "osint_session"
        self.delay_seconds = delay_seconds
        self.prompt = prompt

    def _emit(self, callback: EventCallback, event_type: str, **payload: object) -> None:
        if callback is not None:
            callback({"type": event_type, **payload})

    def _stage(self, callback: EventCallback, stage: str, message: str) -> None:
        log.info("Telegram: %s", stage)
        self._emit(callback, "log", stage=stage, message=message)

    async def _ask(self, callback: EventCallback, field: str) -> str:
        self._stage(callback, "waiting_" + field, "Ожидается ввод данных для входа в Telegram.")
        value = await self.prompt(field)
        if not value or not value.strip():
            raise asyncio.CancelledError()
        return value.strip()

    @asynccontextmanager
    async def session(self, callback: EventCallback = None):
        if IMPORT_ERROR is not None:
            self._stage(callback, "failed", "Telethon не установлен.")
            raise RuntimeError("Установите Telethon из requirements.txt.")
        if not self.api_id.isdigit() or not self.api_hash:
            self._stage(callback, "failed", "Укажите числовой Telegram API ID и API Hash.")
            raise RuntimeError("Укажите числовой Telegram API ID и API Hash.")
        session_file = self.session_name
        if not session_file.endswith(".session"):
            session_file += ".session"
        key = os.path.normcase(str(Path(session_file).resolve()))
        session_hash = hashlib.sha256(key.encode()).hexdigest()
        lock_dir = Path(tempfile.gettempdir()) / "osint-telegram-locks"
        lock_dir.mkdir(exist_ok=True)
        lease = sqlite3.connect(lock_dir / (session_hash + ".sqlite"), timeout=0)
        client = None
        try:
            try:
                lease.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorname", "") == "SQLITE_BUSY" or "locked" in str(exc).lower():
                    raise RuntimeError("Эта Telegram-сессия уже используется.") from exc
                raise
            self._stage(callback, "connecting", "Подключение к Telegram…")
            client = TelegramClient(self.session_name, int(self.api_id), self.api_hash,
                                    flood_sleep_threshold=0)
            await asyncio.wait_for(client.connect(), timeout=20)
            if not await asyncio.wait_for(client.is_user_authorized(), timeout=20):
                self._stage(callback, "authorization_required", "Telegram требует авторизацию.")
                if self.prompt is None:
                    raise RuntimeError("Откройте Tkinter и войдите в Telegram с тем же именем сессии.")
                phone = await self._ask(callback, "phone")
                sent = await asyncio.wait_for(client.send_code_request(phone), timeout=30)
                code = await self._ask(callback, "code")
                try:
                    await asyncio.wait_for(
                        client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash),
                        timeout=30,
                    )
                except SessionPasswordNeededError:
                    password = await self._ask(callback, "password")
                    await asyncio.wait_for(client.sign_in(password=password), timeout=30)
            self._stage(callback, "authorized", "Сессия Telegram готова.")
            yield client
        except asyncio.CancelledError:
            self._stage(callback, "cancelled", "Операция Telegram отменена.")
            raise
        except Exception as exc:
            self._stage(callback, "failed", f"Ошибка Telegram ({type(exc).__name__}).")
            raise
        finally:
            try:
                if client is not None:
                    await asyncio.wait_for(client.disconnect(), timeout=10)
            finally:
                lease.close()

    async def _download_avatar(self, client: TelegramClient, user: object,
                               event_callback: EventCallback) -> str | None:
        if getattr(user, "min", False):
            return None
        photo = getattr(user, "photo", None)
        if not getattr(photo, "photo_id", None):
            return ""
        user_id = int(user.id)
        photo_dir = database.AVATARS_DIR
        photo_dir.mkdir(parents=True, exist_ok=True)
        photo_file = photo_dir / f"{user_id}_{photo.photo_id}.jpg"
        if photo_file.is_file() and photo_file.stat().st_size > 0:
            return f"avatars/{photo_file.name}"
        partial = photo_file.with_suffix(".part")
        try:
            with partial.open("wb") as handle:
                downloaded = await asyncio.wait_for(client.download_profile_photo(user, file=handle), timeout=20)
            if downloaded and partial.stat().st_size:
                partial.replace(photo_file)
                return f"avatars/{photo_file.name}"
        except Exception as exc:
            self._emit(event_callback, "log", message=f"Ошибка получения аватара ({type(exc).__name__}).")
        finally:
            partial.unlink(missing_ok=True)
        return None

    async def _read_bio(self, client, user, callback: EventCallback) -> str | None:
        try:
            full = await asyncio.wait_for(client(GetFullUserRequest(id=user)), timeout=20)
            return full.full_user.about or ""
        except FloodWaitError as exc:
            self._stage(callback, "rate_limited", f"Telegram ограничил запросы. Повторите через {exc.seconds} с.")
        except Exception as exc:
            self._emit(callback, "log", message=f"Bio временно недоступно ({type(exc).__name__}).")
        return None

    async def collect_profile(
        self,
        target: str,
        group_name: str = "direct_lookup",
        event_callback: EventCallback = None,
    ) -> dict:
        database.init_db()
        normalized_target = normalize_username(target)
        if not normalized_target:
            raise ValueError("Telegram profile target is empty.")
        entity_target: str | int = int(normalized_target) if normalized_target.isdigit() else normalized_target

        async with self.session(event_callback) as client:
            self._stage(event_callback, "fetching", "Получение профиля Telegram…")
            user = await asyncio.wait_for(client.get_entity(entity_target), timeout=25)
            if not hasattr(user, "first_name"):
                raise ValueError("Укажите профиль пользователя Telegram.")
            bio = await self._read_bio(client, user, event_callback)

            photo_path = await self._download_avatar(client, user, event_callback)

            database.save_profile(
                user_id=user.id,
                first_name=getattr(user, "first_name", "") or "",
                username=getattr(user, "username", "") or "",
                bio=bio,
                photo_path=photo_path,
            )
            database.link_user_group(user.id, group_name)

            username = getattr(user, "username", "") or ""
            queued_username = False
            queued_snoop = False
            if username:
                queued_username = database.queue_username_check_if_needed(user.id, username)
                if queued_username:
                    self._emit(
                        event_callback,
                        "username_pending",
                        user_id=user.id,
                        username=username,
                    )
                queued_snoop = database.queue_enrichment_check_if_needed(user.id, username, "snoop")
                if queued_snoop:
                    self._emit(event_callback, "enrichment_pending",
                               user_id=user.id, username=username, tool_name="snoop")
                if database.queue_enrichment_check_if_needed(user.id, username, "maigret"):
                    self._emit(event_callback, "enrichment_pending",
                               user_id=user.id, username=username, tool_name="maigret")
            else:
                database.mark_username_skipped(user.id, "")
                database.mark_enrichment_skipped(user.id, "", "snoop")
                database.mark_enrichment_skipped(user.id, "", "maigret")

            result = {
                "user_id": user.id,
                "username": username,
                "first_name": getattr(user, "first_name", "") or "",
                "queued_username": queued_username,
                "queued_snoop": queued_snoop,
                "stats": database.get_dashboard_stats(),
            }
            self._emit(event_callback, "profile_collected", **result)
            self._emit(event_callback, "progress", stats=result["stats"])
            self._stage(event_callback, "done", "Получение профиля завершено.")
            return result

    async def collect_group(
        self,
        group_name: str,
        limit_new_users: int,
        event_callback: EventCallback = None,
    ) -> CollectionStats:
        database.init_db()
        if limit_new_users < 1 or not group_name:
            raise ValueError("Укажите группу и положительный лимит.")

        stats = CollectionStats()
        existing_users = database.get_existing_user_ids()

        async with self.session(event_callback) as client:
            self._stage(event_callback, "fetching", "Получение участников Telegram…")
            participants = client.iter_participants(group_name)
            while True:
                try:
                    user = await asyncio.wait_for(anext(participants), timeout=25)
                except StopAsyncIteration:
                    break
                is_existing = user.id in existing_users

                if is_existing:
                    stats.existing_profiles += 1
                    photo_path = await self._download_avatar(client, user, event_callback)
                    database.save_profile(
                        user_id=user.id,
                        first_name=user.first_name,
                        username=(user.username or "") if not getattr(user, "min", False) else None,
                        bio=None,
                        photo_path=photo_path,
                    )
                    database.link_user_group(user.id, group_name)
                    if user.username and database.queue_username_check_if_needed(user.id, user.username):
                        stats.queued_usernames += 1
                        self._emit(
                            event_callback,
                            "username_pending",
                            user_id=user.id,
                            username=user.username,
                        )
                    if user.username and database.queue_enrichment_check_if_needed(user.id, user.username, "snoop"):
                        self._emit(event_callback, "enrichment_pending",
                                   user_id=user.id, username=user.username, tool_name="snoop")
                    if user.username and database.queue_enrichment_check_if_needed(user.id, user.username, "maigret"):
                        self._emit(event_callback, "enrichment_pending",
                                   user_id=user.id, username=user.username, tool_name="maigret")
                    self._emit(
                        event_callback,
                        "progress",
                        stats=database.get_dashboard_stats(),
                    )
                    continue

                bio = await self._read_bio(client, user, event_callback)

                photo_path = await self._download_avatar(client, user, event_callback)

                database.save_profile(
                    user_id=user.id,
                    first_name=user.first_name,
                    username=(user.username or "") if not getattr(user, "min", False) else None,
                    bio=bio,
                    photo_path=photo_path,
                )
                database.link_user_group(user.id, group_name)
                existing_users.add(user.id)
                stats.new_profiles += 1

                if user.username:
                    if database.queue_username_check_if_needed(user.id, user.username):
                        stats.queued_usernames += 1
                        self._emit(
                            event_callback,
                            "username_pending",
                            user_id=user.id,
                            username=user.username,
                        )
                    if database.queue_enrichment_check_if_needed(user.id, user.username, "snoop"):
                        self._emit(event_callback, "enrichment_pending",
                                   user_id=user.id, username=user.username, tool_name="snoop")
                    if database.queue_enrichment_check_if_needed(user.id, user.username, "maigret"):
                        self._emit(event_callback, "enrichment_pending",
                                   user_id=user.id, username=user.username, tool_name="maigret")
                else:
                    database.mark_username_skipped(user.id, "")
                    database.mark_enrichment_skipped(user.id, "", "snoop")
                    database.mark_enrichment_skipped(user.id, "", "maigret")
                    stats.skipped_usernames += 1

                self._emit(
                    event_callback,
                    "log",
                    message=f"Saved profile {user.id} ({user.first_name or 'NoName'})",
                )
                self._emit(
                    event_callback,
                    "progress",
                    stats=database.get_dashboard_stats(),
                )

                if stats.new_profiles >= limit_new_users:
                    self._emit(
                        event_callback,
                        "log",
                        message=f"Reached limit of {limit_new_users} new profiles for @{group_name}",
                    )
                    break

                await asyncio.sleep(self.delay_seconds)
        self._stage(event_callback, "done", "Сбор участников завершён.")
        self._emit(event_callback, "completed", stats=stats.__dict__)
        self._emit(event_callback, "progress", stats=database.get_dashboard_stats())
        return stats
