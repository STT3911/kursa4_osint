"""Local-only queue for SQLite snapshots, recovery copies and integrity checks."""
from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import database


def backups():
    return Path(database.ACTIVE_DB_PATH).parent / "local_backups"


def inspect_db(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("SQLite integrity check failed")
        db.execute("SELECT user_id FROM profiles LIMIT 0")
        db.execute("SELECT profile_url FROM social_accounts LIMIT 0")


def snapshot(source, folder, prefix, progress):
    if folder.is_symlink() or folder.resolve() != folder.parent.resolve() / folder.name:
        raise ValueError("Invalid snapshot directory")
    folder.mkdir(mode=0o700, exist_ok=True)
    name = prefix + "-" + uuid4().hex
    target = folder / (name + ".db")
    temp = folder / (name + ".tmp")
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True,
                                     timeout=5)) as src, closing(sqlite3.connect(temp)) as dst:
            def on_pages(status, remaining, total):
                progress(int(90 * (total - remaining) / max(total, 1)))
            src.backup(dst, pages=128, progress=on_pages)
        inspect_db(temp)
        progress(98)
        temp.replace(target)
        return target
    finally:
        temp.unlink(missing_ok=True)


class MaintenanceQueue:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sqlite-maintenance")
        self.tasks = {}
        self.lock = threading.Lock()

    def submit(self, action, filename=""):
        if action not in ("Проверка", "Копия", "Восстановление"):
            raise ValueError("Unknown job")
        database.init_db()
        source = Path(database.ACTIVE_DB_PATH)
        folder = backups()
        if action == "Восстановление":
            candidate = folder / filename
            if (not filename.startswith("backup-") or candidate.name != filename
                    or candidate.suffix != ".db" or candidate.is_symlink()
                    or candidate.resolve().parent != folder.resolve() or not candidate.is_file()):
                raise ValueError("Invalid recovery source")
            source = candidate
        key = uuid4().hex
        with self.lock:
            self.tasks = {k: v for k, v in self.tasks.items()
                          if not v["future"].done() or k in list(self.tasks)[-9:]}
            if len(self.tasks) >= 15:
                raise ValueError("Queue full")
            job = dict(action=action, filename=filename, stop=threading.Event(), percent=0)
            self.tasks[key] = job
            job["future"] = self.pool.submit(self._run, job, source, folder)
        return key

    def _run(self, job, source, folder):
        def progress(value):
            if job["stop"].is_set():
                raise CancelledError()
            job["percent"] = value
        progress(1)
        if job["action"] == "Проверка":
            inspect_db(source)
            progress(95)
            result = "Проверка SQLite пройдена"
        else:
            prefix = "backup" if job["action"] == "Копия" else "recovered"
            result = snapshot(source, folder, prefix, progress).name
        job["percent"] = 100
        try:
            with database.get_connection() as conn:
                database.record_event(conn, job["action"], result)
        except sqlite3.Error:
            result += " · журнал недоступен"
        return result

    def status(self, key):
        job = self.tasks[key]
        future = job["future"]
        if not future.done():
            return ("В работе" if future.running() else "В очереди"), job["percent"], ""
        try:
            return "Готово", 100, future.result()
        except CancelledError:
            return "Отменено", job["percent"], ""
        except Exception as exc:
            return "Ошибка", job["percent"], type(exc).__name__

    def cancel(self, key):
        self.tasks[key]["stop"].set()
        self.tasks[key]["future"].cancel()

def recover_copy(filename):
    """Also works when the primary database cannot be initialized."""
    folder = Path(database.DB_PATH).parent / "local_backups"
    source = folder / filename
    if (source.name != filename or source.is_symlink() or not source.is_file()
            or not filename.startswith("backup-") or source.suffix != ".db"
            or source.resolve().parent != folder.resolve()):
        raise ValueError("Expected the filename of a local backup")
    return snapshot(source, folder, "recovered", lambda value: None)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Create a verified SQLite recovery copy")
    parser.add_argument("--recover", required=True, metavar="backup-....db")
    print(recover_copy(parser.parse_args().recover))
