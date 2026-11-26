from __future__ import annotations

import csv
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from config import env_first

import database

SNOOP_SOURCE_DIR = Path(__file__).resolve().parent / "tools" / "snoop"

_USERNAME_RE = re.compile(r"^[\w\-\.]{1,64}$")
_MAX_CSV_BYTES = 8 * 1024 * 1024
_MAX_CSV_ROWS = 5_000

def _sanitize_username(username: str) -> str:
    username = (username or "").strip().lstrip("@")
    if not _USERNAME_RE.fullmatch(username) or username.startswith(("-", ".")):
        raise ValueError(f"Invalid username format: {username!r}")
    return username

RESOURCE_COLUMN = "\u0440\u0435\u0441\u0443\u0440\u0441"
PROFILE_URL_COLUMN = "\u0441\u0441\u044b\u043b\u043a\u0430_\u043d\u0430_\u043f\u0440\u043e\u0444\u0438\u043b\u044c"
STATUS_COLUMN = "\u0441\u0442\u0430\u0442\u0443\u0441"
FOUND_STATUS = "\u043d\u0430\u0439\u0434\u0435\u043d"

def find_snoop_command() -> tuple[list[str], Path] | None:
    env_dir = env_first("SNOOP_DIR")
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir) / "snoop.py")
    candidates.append(SNOOP_SOURCE_DIR / "snoop.py")

    for candidate in candidates:
        if candidate.exists():
            return [sys.executable, str(candidate.resolve())], candidate.resolve().parent

    return None

def is_snoop_available() -> bool:
    return find_snoop_command() is not None

def _normal_key(value: object) -> str:
    return str(value or "").strip().lower().replace(" ", "_")

def _get_first(row: dict, keys: tuple[str, ...]) -> str:
    normalized = {_normal_key(key): value for key, value in row.items()}
    for key in keys:
        value = normalized.get(key)
        if value:
            return str(value).strip()
    return ""

def _is_found_status(value: str) -> bool:
    status = (value or "").strip().lower()
    if not status:
        return True
    negative_markers = ("not found", "false", "no", "missing", "\u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d")
    if any(marker in status for marker in negative_markers):
        return False
    return any(marker in status for marker in (FOUND_STATUS, "found", "true", "yes", "claimed"))

def parse_snoop_csv(csv_path: Path, username: str) -> list[dict[str, str]]:
    if csv_path.stat().st_size > _MAX_CSV_BYTES:
        raise ValueError("Snoop CSV exceeds size limit")
    accounts: list[dict[str, str]] = []
    with csv_path.open("r", newline="", encoding="utf-8-sig") as file_obj:
        sample = file_obj.read(4096)
        file_obj.seek(0)
        delimiter = ";" if sample.count(";") >= sample.count(",") else ","
        reader = csv.DictReader(file_obj, delimiter=delimiter, strict=True)
        fields = {_normal_key(key) for key in reader.fieldnames or []}
        if not fields.intersection({PROFILE_URL_COLUMN, "url_username", "url_user", "profile_url", "url"}):
            raise ValueError("Unexpected Snoop CSV header")
        for _row_idx, row in enumerate(reader):
            if _row_idx >= _MAX_CSV_ROWS:
                raise ValueError("Snoop CSV exceeds row limit")
            site_name = _get_first(row, (RESOURCE_COLUMN, "resource", "site", "name"))
            profile_url = _get_first(
                row,
                (
                    PROFILE_URL_COLUMN,
                    "url_username",
                    "url_user",
                    "profile_url",
                    "url",
                ),
            )
            status = _get_first(row, (STATUS_COLUMN, "status", "exists"))
            if not site_name or not profile_url or not profile_url.startswith(("http://", "https://")):
                continue
            if not _is_found_status(status):
                continue
            accounts.append(
                {
                    "site_name": site_name,
                    "profile_url": profile_url,
                    "username": username,
                }
            )
    return accounts

def run_snoop(username: str, timeout: int = 90) -> list[dict[str, str]]:
    username = _sanitize_username(username)
    resolved = find_snoop_command()
    if resolved is None:
        raise RuntimeError("Укажите SNOOP_DIR с исходной версией Snoop и файлом snoop.py")

    command, source_dir = resolved
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    # The source edition writes to cwd/results. Only stage upstream resources,
    # never an existing results directory.
    with tempfile.TemporaryDirectory(prefix="osint-snoop-") as run_dir:
        workspace = Path(run_dir)
        for item in source_dir.iterdir():
            if item.is_file() and (
                item.name in {"BDdemo", "BDflag", "BDfull"}
                or item.suffix in {".db", ".json", ".txt", ".csv", ".srz"}
            ):
                shutil.copy2(item, workspace / item.name)
        if (source_dir / "web").is_dir():
            shutil.copytree(source_dir / "web", workspace / "web")
        process = subprocess.run(
            command + ["--no-func", "--found-print", "--time-out", "6", "--", username],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=run_dir, env=env, timeout=timeout, check=False,
        )
        if process.returncode != 0:
            raise RuntimeError(f"Snoop exited with code {process.returncode}")
        report = workspace / "results" / "nicknames" / "csv" / f"{username}.csv"
        if not report.is_file():
            raise RuntimeError("Snoop не создал CSV для текущего запроса")
        return parse_snoop_csv(report, username)


def process_snoop_check(user_id: int, username: str, timeout: int = 90) -> dict:
    username = (username or "").strip().lstrip("@")
    if not username:
        database.mark_enrichment_skipped(user_id, username, "snoop")
        return {"status": "skipped", "found_count": 0, "message": "Username is empty"}

    if not is_snoop_available():
        database.mark_enrichment_skipped(user_id, username, "snoop")
        return {
            "status": "skipped",
            "found_count": 0,
            "message": "Snoop is not installed; skipped.",
        }

    run_id = None
    try:
        run_id = database.start_source_run(user_id, username, "snoop")
        accounts = run_snoop(username=username, timeout=timeout)
        found_count = database.save_social_accounts(user_id, username, accounts, source="snoop", run_id=run_id)
        return {
            "status": "done",
            "found_count": found_count,
            "message": f"Snoop found {found_count} accounts for @{username}",
        }
    except database.StaleUsernameCheck as exc:
        return {"status": "stale", "found_count": 0, "message": str(exc)}
    except subprocess.TimeoutExpired:
        err = "Snoop timed out"
        if run_id is not None:
            database.fail_source_run(user_id, username, "snoop", run_id, err)
        return {"status": "timeout", "found_count": 0, "message": err}
    except (ValueError, RuntimeError, csv.Error) as exc:
        err = str(exc)
        if run_id is not None:
            database.fail_source_run(user_id, username, "snoop", run_id, err)
        return {"status": "error", "found_count": 0, "message": err}
    except Exception as exc:
        err = f"Snoop check failed ({type(exc).__name__})"
        if run_id is not None:
            database.fail_source_run(user_id, username, "snoop", run_id, err)
        return {"status": "error", "found_count": 0, "message": err}
