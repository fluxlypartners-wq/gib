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

    def test_expired_account_is_purged_and_username_can_be_reused(self):
        account = self.store.create_generated_account("reusable", 3)
        with sqlite3.connect(self.db_path) as db:
            db.execute("UPDATE users SET expires_at = 1 WHERE id = ?", (account["account_id"],))
        self.assertIsNone(self.store.authenticate("nonexistent-session"))
        replacement = self.store.create_generated_account("reusable", 3)
        self.assertNotEqual(account["account_id"], replacement["account_id"])


if __name__ == "__main__":
    unittest.main()
