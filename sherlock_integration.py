from __future__ import annotations

import csv
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import database

_USERNAME_RE = re.compile(r"^[\w\-\.]{1,64}$")

def _sanitize_username(username: str) -> str:
    username = (username or "").strip().lstrip("@")
    if not _USERNAME_RE.fullmatch(username) or username.startswith(("-", ".")):
        raise ValueError(f"Invalid username format: {username!r}")
    return username

def find_sherlock_command() -> list[str] | None:
    binary = shutil.which("sherlock")
    if binary:
        return [binary]

    try:
        import sherlock_project
    except ImportError:
        return None
    return [sys.executable, "-m", "sherlock_project"]

def _sherlock_supports_local() -> bool:
    command = find_sherlock_command()
    if command is None:
        return False
    try:
        result = subprocess.run(
            command + ["--help"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return "--local" in (result.stdout + result.stderr)
    except Exception:
        return False

def is_sherlock_available() -> bool:
    return find_sherlock_command() is not None

_MAX_CSV_BYTES = 8 * 1024 * 1024
_MAX_CSV_ROWS = 5_000

def _parse_csv_output(csv_path: Path, username: str) -> list[dict[str, str]]:
    if csv_path.stat().st_size > _MAX_CSV_BYTES:
        raise ValueError("Sherlock CSV exceeds size limit")
    accounts: list[dict[str, str]] = []
    with csv_path.open("r", newline="", encoding="utf-8-sig") as file_obj:
        reader = csv.DictReader(file_obj, strict=True)
        fields = {str(name).lower() for name in reader.fieldnames or []}
        if not fields.intersection({"url_user", "url", "profile_url", "user_url"}):
            raise ValueError("Unexpected Sherlock CSV header")
        for _row_idx, row in enumerate(reader):
            if _row_idx >= _MAX_CSV_ROWS:
                raise ValueError("Sherlock CSV exceeds row limit")
            lowered = {str(key).lower(): value for key, value in row.items()}
            site_name = (
                lowered.get("site")
                or lowered.get("name")
                or lowered.get("website")
                or lowered.get("social media")
                or lowered.get("social_network")
                or ""
            )
            profile_url = (
                lowered.get("url_user")
                or lowered.get("url")
                or lowered.get("profile_url")
                or lowered.get("user_url")
                or ""
            )
            nick = lowered.get("username") or username
            if nick.casefold() != username.casefold():
                raise ValueError("Sherlock returned another username")
            status = (lowered.get("exists") or lowered.get("status") or "").lower()
            if status and status not in {"true", "found", "claimed", "yes"}:
                continue
            if site_name and profile_url:
                accounts.append(
                    {
                        "site_name": str(site_name).strip(),
                        "profile_url": str(profile_url).strip(),
                        "username": username,
                    }
                )
    return accounts

def run_sherlock(username: str, timeout: int = 150) -> list[dict[str, str]]:
    command = find_sherlock_command()
    if command is None:
        raise RuntimeError("Sherlock CLI is not installed.")
    username = _sanitize_username(username)

    with tempfile.TemporaryDirectory(prefix="osint-sherlock-") as outdir:
        report = Path(outdir) / f"{username}.csv"
        flags = ["--csv", "--folderoutput", outdir, "--print-found",
                 "--no-color", "--timeout", "5"]
        use_local = _sherlock_supports_local()
        process = subprocess.run(
            command + (["--local"] if use_local else []) + flags + [username],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=False,
        )
        if use_local and process.returncode == 2:
            report.unlink(missing_ok=True)
            process = subprocess.run(
                command + flags + [username],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False,
            )
        if process.returncode != 0:
            raise RuntimeError(f"Sherlock завершился с кодом {process.returncode}")
        if not report.is_file():
            raise RuntimeError("Sherlock не создал CSV для текущего запроса")
        return _parse_csv_output(report, username)


def process_username_check(user_id: int, username: str, timeout: int = 150) -> dict:
    username = (username or "").strip().lstrip("@")
    if not username:
        database.mark_username_skipped(user_id, username)
        return {"status": "skipped", "found_count": 0, "message": "Username is empty"}

    run_id = None
    try:
        run_id = database.start_source_run(user_id, username, "sherlock")
        accounts = run_sherlock(username=username, timeout=timeout)
        found_count = database.save_social_accounts(user_id, username, accounts)
        return {
            "status": "done",
            "found_count": found_count,
            "message": f"Sherlock found {found_count} accounts for @{username}",
        }
    except database.StaleUsernameCheck as exc:
        return {"status": "stale", "found_count": 0, "message": str(exc)}
    except subprocess.TimeoutExpired:
        err = "Sherlock timed out"
        if run_id is not None:
            database.fail_source_run(user_id, username, "sherlock", run_id, err)
        return {"status": "timeout", "found_count": 0, "message": err}
    except Exception as exc:
        err = f"Sherlock check failed ({type(exc).__name__}): {exc}"
        if run_id is not None:
            database.fail_source_run(user_id, username, "sherlock", run_id, err)
        return {"status": "error", "found_count": 0, "message": err}
