"""Exercise file parsers through persistence, review and recovery without a live service."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import patch

import database
from identity_matcher import IdentityMatcher
from maintenance import inspect_db, recover_copy, snapshot
from snoop_integration import parse_snoop_csv
from spiderfoot_integration import parse_spiderfoot_json


class OfflinePipelineTests(TestCase):
    def test_import_twice_stale_result_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp, patch(
                "socket.socket.connect", side_effect=AssertionError("Unexpected network access")):
            root = Path(tmp)
            db = root / "isolated.db"
            with patch.multiple(database, DB_PATH=db, ACTIVE_DB_PATH=db, ACTIVE_DB_URI=False,
                                AVATARS_DIR=root / "avatars", DB_READY=False,
                                _IDENTITY_MATCHER=IdentityMatcher(model_path=root / "absent.joblib")):
                for uid in range(1, 25):
                    handle = f"example{uid}"
                    url = f"https://profiles.example/{handle}"
                    database.save_profile(uid, f"Example {uid}", handle, "Sample record", "")
                    csv_file = root / "example.csv"
                    csv_file.write_text("site;profile_url;status\n"
                                        f"Example;{url};found\n"
                                        f"Example;{url}/missing;not found\n", encoding="utf-8")
                    found = parse_snoop_csv(csv_file, handle)
                    event = {"module": "sfp_accounts", "type": "Account on External Site",
                             "source": handle, "data": "Example\n" + url}
                    events = parse_spiderfoot_json(json.dumps([event, event]), handle)
                    self.assertEqual((len(found), len(events)), (1, 1))
                    database.save_social_accounts(uid, handle, found, "snoop")
                    first = database.get_profile_card(uid)["social_accounts"][0]
                    database.update_social_account_review(first["id"], "rejected", "control")
                    database.save_social_accounts(uid, handle, found, "snoop")
                    old = database.start_source_run(uid, handle, "spiderfoot")
                    latest = database.start_source_run(uid, handle, "spiderfoot")
                    database.save_social_accounts(uid, handle, events, "spiderfoot", run_id=latest)
                    with self.assertRaises(database.StaleUsernameCheck):
                        database.save_social_accounts(uid, handle, [], "spiderfoot", run_id=old)
                database.DB_READY = False
                database.init_db()
                for uid in range(1, 25):
                    accounts = database.get_profile_card(uid)["social_accounts"]
                    self.assertEqual(len(accounts), 1)
                    self.assertEqual(accounts[0]["review_status"], "rejected")
                    self.assertEqual(len(accounts[0]["discoveries"]), 2)
                saved = snapshot(db, root / "local_backups", "backup", lambda _: None)
                restored = recover_copy(saved.name)
                inspect_db(restored)
                with closing(sqlite3.connect(restored)) as conn:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0], 24)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM social_accounts WHERE active").fetchone()[0], 48)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM social_account_reviews "
                                                  "WHERE review_status = 'rejected'").fetchone()[0], 24)
