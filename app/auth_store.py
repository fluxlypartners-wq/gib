import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Optional


PBKDF2_ITERATIONS = 310_000
SESSION_DAYS = 7


class AuthStore:
    def __init__(self, path: str):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _hash_password(password: str, salt: bytes) -> str:
        return hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            PBKDF2_ITERATIONS,
        ).hex()

    @staticmethod
    def _hash_value(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _now() -> int:
        return int(time.time())

    async def init(self):
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    password_salt TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    activation_hash TEXT,
                    duration_days INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    activated_at INTEGER,
                    expires_at INTEGER,
                    revoked INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    FOREIGN KEY(user_id) REFERENCES users(id)
                    ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_sessions_user
                ON sessions(user_id);

                CREATE INDEX IF NOT EXISTS idx_users_username
                ON users(username);
            """)

    def create_user(
        self,
        username: str,
        password: str,
        duration_days: int,
    ) -> dict:
        username = username.strip()

        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
            raise ValueError(
                "Username must be 3–32 characters and contain only "
                "letters, numbers, dots, underscores or hyphens."
            )

        if len(password) < 8:
            raise ValueError("Password must contain at least 8 characters.")

        if not 1 <= int(duration_days) <= 3650:
            raise ValueError("License duration must be between 1 and 3650 days.")

        salt = secrets.token_bytes(16)
        password_hash = self._hash_password(password, salt)

        activation_code = (
            "BC-" + secrets.token_urlsafe(12).replace("-", "").replace("_", "").upper()
        )
        activation_hash = self._hash_value(activation_code)

        now = self._now()

        try:
            with self._connect() as db:
                db.execute(
                    """
                    INSERT INTO users (
                        username,
                        password_salt,
                        password_hash,
                        activation_hash,
                        duration_days,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        username,
                        salt.hex(),
                        password_hash,
                        activation_hash,
                        int(duration_days),
                        now,
                    ),
                )
        except sqlite3.IntegrityError:
            raise ValueError("That username already exists.")

        # The activation code is returned only once.
        # Only its hash is stored in the database.
        return {
            "username": username,
            "activation_code": activation_code,
            "duration_days": int(duration_days),
        }

    def login(
        self,
        username: str,
        password: str,
        activation_code: str = "",
    ) -> str:
        username = username.strip()
        activation_code = activation_code.strip()

        with self._connect() as db:
            user = db.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                (username,),
            ).fetchone()

            if not user:
                raise ValueError("Invalid username or password.")

            salt = bytes.fromhex(user["password_salt"])
            supplied_hash = self._hash_password(password, salt)

            if not hmac.compare_digest(supplied_hash, user["password_hash"]):
                raise ValueError("Invalid username or password.")

            if user["revoked"]:
                raise ValueError("This account has been revoked.")

            now = self._now()

            # First login: activation code is mandatory.
            if user["activated_at"] is None:
                if not activation_code:
                    raise ValueError("Activation code is required.")

                supplied_activation_hash = self._hash_value(activation_code)

                if not user["activation_hash"] or not hmac.compare_digest(
                    supplied_activation_hash,
                    user["activation_hash"],
                ):
                    raise ValueError("Invalid activation code.")

                expires_at = now + (user["duration_days"] * 86400)

                db.execute(
                    """
                    UPDATE users
                    SET activated_at = ?,
                        expires_at = ?,
                        activation_hash = NULL
                    WHERE id = ?
                    """,
                    (now, expires_at, user["id"]),
                )

            else:
                # Subsequent logins do not need an activation code.
                if user["expires_at"] is None or user["expires_at"] <= now:
                    raise ValueError("Your license has expired.")

            token = secrets.token_urlsafe(32)
            token_hash = self._hash_value(token)
            session_expiry = now + (SESSION_DAYS * 86400)

            db.execute(
                """
                INSERT INTO sessions (
                    token_hash,
                    user_id,
                    created_at,
                    expires_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (token_hash, user["id"], now, session_expiry),
            )

            return token

    def authenticate(self, token: str) -> Optional[dict]:
        if not token:
            return None

        token_hash = self._hash_value(token)
        now = self._now()

        with self._connect() as db:
            row = db.execute(
                """
                SELECT
                    users.id,
                    users.username,
                    users.activated_at,
                    users.expires_at,
                    users.revoked,
                    sessions.expires_at AS session_expires_at
                FROM sessions
                JOIN users ON users.id = sessions.user_id
                WHERE sessions.token_hash = ?
                """,
                (token_hash,),
            ).fetchone()

            if not row:
                return None

            if row["revoked"]:
                return None

            if row["session_expires_at"] <= now:
                db.execute(
                    "DELETE FROM sessions WHERE token_hash = ?",
                    (token_hash,),
                )
                return None

            if row["activated_at"] is None:
                return None

            if row["expires_at"] is None or row["expires_at"] <= now:
                return None

            return {
                "id": row["id"],
                "username": row["username"],
                "expires_at": row["expires_at"],
            }

    def logout(self, token: str):
        if not token:
            return

        with self._connect() as db:
            db.execute(
                "DELETE FROM sessions WHERE token_hash = ?",
                (self._hash_value(token),),
            )

    def list_users(self) -> list[dict]:
        now = self._now()

        with self._connect() as db:
            rows = db.execute(
                """
                SELECT
                    id,
                    username,
                    duration_days,
                    created_at,
                    activated_at,
                    expires_at,
                    revoked
                FROM users
                ORDER BY created_at DESC
                """
            ).fetchall()

        result = []

        for row in rows:
            if row["revoked"]:
                status = "revoked"
            elif row["activated_at"] is None:
                status = "pending"
            elif row["expires_at"] is not None and row["expires_at"] <= now:
                status = "expired"
            else:
                status = "active"

            result.append({
                "id": row["id"],
                "username": row["username"],
                "duration_days": row["duration_days"],
                "created_at": row["created_at"],
                "activated_at": row["activated_at"],
                "expires_at": row["expires_at"],
                "revoked": bool(row["revoked"]),
                "status": status,
            })

        return result

    def extend_user(self, username: str, days: int) -> dict:
        days = int(days)

        if not 1 <= days <= 3650:
            raise ValueError("Extension must be between 1 and 3650 days.")

        now = self._now()

        with self._connect() as db:
            user = db.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                (username.strip(),),
            ).fetchone()

            if not user:
                raise ValueError("User not found.")

            if user["revoked"]:
                raise ValueError("Cannot extend a revoked account.")

            if user["activated_at"] is None:
                new_duration = user["duration_days"] + days

                db.execute(
                    "UPDATE users SET duration_days = ? WHERE id = ?",
                    (new_duration, user["id"]),
                )

                return {
                    "username": user["username"],
                    "duration_days": new_duration,
                    "expires_at": None,
                }

            current_expiry = user["expires_at"] or now
            new_expiry = max(current_expiry, now) + (days * 86400)

            db.execute(
                "UPDATE users SET expires_at = ? WHERE id = ?",
                (new_expiry, user["id"]),
            )

            return {
                "username": user["username"],
                "expires_at": new_expiry,
            }

    def revoke_user(self, username: str):
        with self._connect() as db:
            user = db.execute(
                "SELECT id FROM users WHERE username = ? COLLATE NOCASE",
                (username.strip(),),
            ).fetchone()

            if not user:
                raise ValueError("User not found.")

            db.execute(
                "UPDATE users SET revoked = 1 WHERE id = ?",
                (user["id"],),
            )

            db.execute(
                "DELETE FROM sessions WHERE user_id = ?",
                (user["id"],),
            )