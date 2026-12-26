import argparse
import asyncio
import getpass
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from console_utils import configure_console_output
from config import env_first, load_env_file
from telegram_service import TelegramCollector

def build_parser() -> argparse.ArgumentParser:
    load_env_file()
    parser = argparse.ArgumentParser(
        description="Collect Telegram profiles and queue Sherlock enrichment."
    )
    parser.add_argument(
        "--group",
        default="rabota_chaty1",
        help="Telegram group username without @.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=400,
        help="Maximum number of new profiles to collect.",
    )
    parser.add_argument(
        "--api-id",
        default=env_first("TELEGRAM_API_ID", "TG_API_ID"),
        help="Telegram API ID. Falls back to TELEGRAM_API_ID or TG_API_ID.",
    )
    parser.add_argument(
        "--api-hash",
        default=env_first("TELEGRAM_API_HASH", "TG_API_HASH"),
        help="Telegram API hash. Falls back to TELEGRAM_API_HASH or TG_API_HASH.",
    )
    parser.add_argument(
        "--session",
        default=env_first("TELEGRAM_SESSION") or "osint_session",
        help="Telethon session name.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--web", action="store_true", help="Authorize Telegram and open the local Streamlit app.")
    mode.add_argument("--authorize", action="store_true", help="Authorize a session without collecting profiles.")
    return parser

def main() -> int:
    configure_console_output()
    args = build_parser().parse_args()
    if args.web and sys.stdin.isatty():
        args.api_id = args.api_id or getpass.getpass("Telegram API ID (ввод скрыт): ").strip()
        args.api_hash = args.api_hash or getpass.getpass("Telegram API Hash (ввод скрыт): ").strip()

    async def prompt(field: str) -> str | None:
        if not sys.stdin.isatty():
            return None
        if field == "phone":
            return getpass.getpass("Номер телефона с кодом страны: ")
        label = "Код входа из Telegram: " if field == "code" else "Пароль двухэтапной проверки: "
        return getpass.getpass(label)

    collector = TelegramCollector(
        api_id=args.api_id,
        api_hash=args.api_hash,
        session_name=args.session,
        prompt=prompt if sys.stdin.isatty() else None,
    )

    def emit(event: dict) -> None:
        event_type = event.get("type")
        if event_type == "log":
            print(event.get("message", ""))
        elif event_type == "progress":
            print(
                "profiles={profiles} queued={queued_checks} checks_done={completed_checks} "
                "social_accounts={social_accounts}".format(**event["stats"])
            )
        elif event_type == "completed":
            stats = event["stats"]
            print(
                "Collection finished: new={new_profiles} existing={existing_profiles} "
                "queued={queued_usernames} skipped={skipped_usernames}".format(**stats)
            )
        elif event_type == "error":
            print(event.get("message", "Unknown error"), file=sys.stderr)

    async def authorize() -> None:
        async with collector.session(emit):
            pass

    try:
        if args.authorize or args.web:
            asyncio.run(authorize())
            if args.web:
                # Close the interactive client before Streamlit acquires the session.
                env = dict(os.environ, TELEGRAM_API_ID=args.api_id, TELEGRAM_API_HASH=args.api_hash,
                           TELEGRAM_SESSION=args.session, STREAMLIT_BROWSER_GATHER_USAGE_STATS="false")
                print("Вход выполнен. Откройте http://127.0.0.1:8519", flush=True)
                return subprocess.call(
                    [sys.executable, "-m", "streamlit", "run",
                     str(Path(__file__).resolve().parents[1] / "streamlit_app.py"),
                     "--server.address=127.0.0.1", "--server.port=8519",
                     "--server.headless=true", "--server.fileWatcherType=none"],
                    env=env,
                )
            return 0
        asyncio.run(
            collector.collect_group(
                group_name=args.group,
                limit_new_users=args.limit,
                event_callback=emit,
            )
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 130
    except Exception as exc:
        detail = str(exc) if type(exc) in {RuntimeError, ValueError} else type(exc).__name__
        print(f"Parser failed: {detail}", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
