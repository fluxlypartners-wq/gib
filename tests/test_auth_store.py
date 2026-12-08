import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.auth_store import AuthStore


class GeneratedAccountTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "auth.sqlite3")
        self.store = AuthStore(self.db_path)
        asyncio.run(self.store.init())

    def tearDown(self):
        self.temp.cleanup()

    def test_generated_credentials_login_by_account_id_and_key(self):
        account = self.store.create_generated_account("test_user", 3)
        token = self.store.login(str(account["account_id"]), account["password"], access_key=account["user_id_key"])
        user = self.store.authenticate(token)
        self.assertEqual(user["id"], account["account_id"])
        self.assertEqual(user["username"], "test_user")

    def test_wrong_user_key_is_rejected(self):
        account = self.store.create_generated_account("test_user", 3)
        with self.assertRaises(ValueError):
            self.store.login("test_user", account["password"], access_key="wrong-key")

    def test_numeric_username_is_rejected_to_reserve_account_id_login(self):
        with self.assertRaisesRegex(ValueError, "Username cannot be numeric"):
            self.store.create_generated_account("123456", 3)

    def test_expired_account_is_purged_and_username_can_be_reused(self):
        account = self.store.create_generated_account("reusable", 3)
        with sqlite3.connect(self.db_path) as db:
            db.execute("UPDATE users SET expires_at = 1 WHERE id = ?", (account["account_id"],))
        replacement = self.store.create_generated_account("reusable", 3)
        self.assertNotEqual(account["account_id"], replacement["account_id"])

    def test_expired_account_purge_cascades_sessions(self):
        account = self.store.create_generated_account("expire_me", 3)
        token = self.store.login(account["username"], account["password"], access_key=account["user_id_key"])
        with sqlite3.connect(self.db_path) as db:
            db.execute("UPDATE users SET expires_at = 1 WHERE id = ?", (account["account_id"],))
        self.store.list_users()
        with sqlite3.connect(self.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM users WHERE id = ?", (account["account_id"],)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (account["account_id"],)).fetchone()[0], 0)
        self.assertIsNone(self.store.authenticate(token))

    def test_periodic_purge_deletes_expired_accounts_and_sessions(self):
        expired = self.store.create_generated_account("expired_user", 3)
        active = self.store.create_generated_account("active_user", 3)
        self.store.login(expired["username"], expired["password"], access_key=expired["user_id_key"])
        self.store.login(active["username"], active["password"], access_key=active["user_id_key"])
        with sqlite3.connect(self.db_path) as db:
            db.execute("UPDATE users SET expires_at = 1 WHERE id = ?", (expired["account_id"],))
            db.execute("UPDATE sessions SET expires_at = 1 WHERE user_id = ?", (active["account_id"],))
        result = self.store.purge_expired()
        self.assertEqual(result["users_deleted"], 1)
        self.assertEqual(result["sessions_deleted"], 1)
        with sqlite3.connect(self.db_path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM users WHERE id = ?", (expired["account_id"],)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM users WHERE id = ?", (active["account_id"],)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)

    def test_password_change_revokes_sessions_and_keeps_user_key(self):
        account = self.store.create_generated_account("password_change", 3)
        token = self.store.login(account["username"], account["password"], access_key=account["user_id_key"])
        self.store.change_password(account["account_id"], account["password"], "newpass123")
        self.assertIsNone(self.store.authenticate(token))
        next_token = self.store.login(str(account["account_id"]), "newpass123", access_key=account["user_id_key"])
        self.assertIsNotNone(self.store.authenticate(next_token))

    def test_admin_reset_rotates_generated_user_key(self):
        account = self.store.create_generated_account("reset_me", 3)
        credentials = self.store.reset_user_password(account["username"])
        self.assertEqual(credentials["account_id"], account["account_id"])
        self.assertTrue(credentials["user_id_key"])
        self.assertNotEqual(credentials["user_id_key"], account["user_id_key"])
        with self.assertRaises(ValueError):
            self.store.login(account["username"], credentials["password"], access_key=account["user_id_key"])
        token = self.store.login(str(account["account_id"]), credentials["password"], access_key=credentials["user_id_key"])
        self.assertIsNotNone(self.store.authenticate(token))

    def test_legacy_activation_account_still_logs_in(self):
        legacy = self.store.create_user("legacy_user", "legacy-password", 7)
        token = self.store.login(legacy["username"], "legacy-password", legacy["activation_code"])
        self.assertIsNotNone(self.store.authenticate(token))
        token2 = self.store.login(legacy["username"], "legacy-password")
        self.assertIsNotNone(self.store.authenticate(token2))

    def test_reserved_baseball_owner_survives_expiry_cleanup(self):
        salt = b"0123456789abcdef"
        with sqlite3.connect(self.db_path) as db:
            db.execute("INSERT INTO users (username,password_salt,password_hash,activation_hash,duration_days,created_at,expires_at,protected) VALUES (?,?,?,?,?,?,?,0)", ("baseball", salt.hex(), self.store._hash_password("owner-password", salt), None, 3650, 1, 1))
        asyncio.run(self.store.init())
        with sqlite3.connect(self.db_path) as db:
            row = db.execute("SELECT protected, expires_at, view_matches_permanent FROM users WHERE username = 'baseball'").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row, (1, None, 1))


if __name__ == "__main__":
    unittest.main()
