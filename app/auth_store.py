
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Optional


PBKDF2_ITERATIONS = 310_000
SESSION_DAYS = 7
PROTECTED_USERNAME = "baseball"

GIVEAWAY_MAX_BATCH = 100
GIVEAWAY_MIN_CODE_LENGTH = 8
GIVEAWAY_MAX_CODE_LENGTH = 32
GIVEAWAY_DEFAULT_DURATION_DAYS = 30

GIVEAWAY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
GIVEAWAY_USERNAME_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


class AuthStore:
    def __init__(self, path: str, session_days: int = SESSION_DAYS):
        self.path = path
        self.session_days = max(1, min(30, int(session_days)))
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
    def _normalize_activation_code(code: str) -> str:
        return re.sub(r"\s+", "", str(code or "")).upper()

    @staticmethod
    def _now() -> int:
        return int(time.time())

    @staticmethod
    def _is_protected(username: str) -> bool:
        return username.strip().casefold() == PROTECTED_USERNAME

    @staticmethod
    def _is_protected_user(user) -> bool:
        return (
            bool(user["protected"])
            or user["username"].strip().casefold() == PROTECTED_USERNAME
        )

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
                    revoked INTEGER NOT NULL DEFAULT 0,
                    view_matches_permanent INTEGER NOT NULL DEFAULT 0,
                    protected INTEGER NOT NULL DEFAULT 0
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

                CREATE INDEX IF NOT EXISTS idx_sessions_expires
                ON sessions(expires_at);

                CREATE INDEX IF NOT EXISTS idx_users_username
                ON users(username);

                CREATE INDEX IF NOT EXISTS idx_users_expires
                ON users(expires_at);
            """)

            columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(users)"
                ).fetchall()
            }

            if "view_matches_permanent" not in columns:
                db.execute("""
                    ALTER TABLE users
                    ADD COLUMN view_matches_permanent
                    INTEGER NOT NULL DEFAULT 0
                """)

            if "protected" not in columns:
                db.execute("""
                    ALTER TABLE users
                    ADD COLUMN protected INTEGER NOT NULL DEFAULT 0
                """)
            if "access_key_hash" not in columns:
                db.execute("ALTER TABLE users ADD COLUMN access_key_hash TEXT")

            # Purge expired licenses and their sessions atomically; protected account is never purged.
            db.execute("DELETE FROM users WHERE protected = 0 AND lower(username) <> 'baseball' AND expires_at IS NOT NULL AND expires_at <= ?", (self._now(),))
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (self._now(),))

            # Enforce permanent protection on the reserved account.
            # This does not recreate the account or change its password.
            db.execute("""
                UPDATE users
                SET protected = 1,
                    view_matches_permanent = 1,
                    expires_at = NULL,
                    revoked = 0
                WHERE username = ? COLLATE NOCASE
            """, (PROTECTED_USERNAME,))

    def purge_expired(self) -> dict:
        now = self._now()
        with self._connect() as db:
            expired_users = db.execute(
                "DELETE FROM users WHERE protected = 0 AND lower(username) <> 'baseball' AND expires_at IS NOT NULL AND expires_at <= ?",
                (now,),
            ).rowcount
            expired_sessions = db.execute(
                "DELETE FROM sessions WHERE expires_at <= ?",
                (now,),
            ).rowcount
        return {
            "users_deleted": max(0, int(expired_users or 0)),
            "sessions_deleted": max(0, int(expired_sessions or 0)),
        }

    def _generate_credentials(self):
        password = secrets.token_urlsafe(18)
        activation_code = (
            "BC-" + secrets.token_urlsafe(15)
            .replace("-", "")
            .replace("_", "")
            .upper()
        )
        return password, activation_code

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
            raise ValueError(
                "Password must contain at least 8 characters."
            )

        if self._is_protected(username):
            raise ValueError(
                "The protected account already has reserved ownership. "
                "It cannot be created through customer management."
            )

        if not 1 <= int(duration_days) <= 3650:
            raise ValueError(
                "License duration must be between 1 and 3650 days."
            )

        salt = secrets.token_bytes(16)
        password_hash = self._hash_password(password, salt)

        activation_code = (
            "BC-" + secrets.token_urlsafe(12)
            .replace("-", "")
            .replace("_", "")
            .upper()
        )

        activation_hash = self._hash_value(
            self._normalize_activation_code(activation_code)
        )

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
            raise ValueError(
                "Matching ID — username already exists. Change it."
            )

        return {
            "username": username,
            "activation_code": activation_code,
            "duration_days": int(duration_days),
        }

    def create_giveaway_accounts(
        self,
        quantity: int,
        code_length: int,
        duration_days: int = GIVEAWAY_DEFAULT_DURATION_DAYS,
    ) -> list[dict]:
        """
        Create a batch of giveaway accounts atomically.

        Each account receives:
        - A randomly generated username.
        - A randomly generated password.
        - A unique activation code.

        Plain-text credentials are returned once to the admin.
        Only password hashes and activation-code hashes are stored.
        """

        try:
            quantity = int(quantity)
            code_length = int(code_length)
            duration_days = int(duration_days)
        except (TypeError, ValueError):
            raise ValueError("Giveaway settings must be valid integers.")

        if not 1 <= quantity <= GIVEAWAY_MAX_BATCH:
            raise ValueError(
                f"Giveaway quantity must be between 1 and "
                f"{GIVEAWAY_MAX_BATCH}."
            )

        if not (
            GIVEAWAY_MIN_CODE_LENGTH
            <= code_length
            <= GIVEAWAY_MAX_CODE_LENGTH
        ):
            raise ValueError(
                f"Activation key length must be between "
                f"{GIVEAWAY_MIN_CODE_LENGTH} and "
                f"{GIVEAWAY_MAX_CODE_LENGTH} characters."
            )

        if not 1 <= duration_days <= 3650:
            raise ValueError(
                "License duration must be between 1 and 3650 days."
            )

        now = self._now()
        generated_accounts = []

        with self._connect() as db:
            try:
                # Lock the database for the duration of this batch.
                db.execute("BEGIN IMMEDIATE")

                batch_usernames = set()
                batch_activation_hashes = set()

                for _ in range(quantity):
                    username = None

                    # Generate a username that is unique both in this
                    # batch and in the existing database.
                    for _attempt in range(50):
                        candidate = (
                            "gw_"
                            + "".join(
                                secrets.choice(
                                    GIVEAWAY_USERNAME_ALPHABET
                                )
                                for _ in range(12)
                            )
                        )

                        if self._is_protected(candidate):
                            continue

                        if candidate.casefold() in batch_usernames:
                            continue

                        existing = db.execute(
                            """
                            SELECT 1
                            FROM users
                            WHERE username = ? COLLATE NOCASE
                            """,
                            (candidate,),
                        ).fetchone()

                        if existing is None:
                            username = candidate
                            break

                    if username is None:
                        raise RuntimeError(
                            "Could not generate a unique giveaway username."
                        )

                    # Generate an activation code with the exact requested
                    # number of characters after the BC- prefix.
                    activation_code = None
                    activation_hash = None

                    for _attempt in range(50):
                        random_part = "".join(
                            secrets.choice(GIVEAWAY_ALPHABET)
                            for _ in range(code_length)
                        )

                        candidate_code = "BC-" + random_part
                        candidate_hash = self._hash_value(
                            self._normalize_activation_code(
                                candidate_code
                            )
                        )

                        if candidate_hash in batch_activation_hashes:
                            continue

                        existing_code = db.execute(
                            """
                            SELECT 1
                            FROM users
                            WHERE activation_hash = ?
                            """,
                            (candidate_hash,),
                        ).fetchone()

                        if existing_code is None:
                            activation_code = candidate_code
                            activation_hash = candidate_hash
                            break

                    if activation_code is None:
                        raise RuntimeError(
                            "Could not generate a unique activation key."
                        )

                    password = secrets.token_urlsafe(18)
                    salt = secrets.token_bytes(16)
                    password_hash = self._hash_password(password, salt)

                    db.execute(
                        """
                        INSERT INTO users (
                            username,
                            password_salt,
                            password_hash,
                            activation_hash,
                            duration_days,
                            created_at,
                            protected,
                            view_matches_permanent
                        )
                        VALUES (?, ?, ?, ?, ?, ?, 0, 0)
                        """,
                        (
                            username,
                            salt.hex(),
                            password_hash,
                            activation_hash,
                            duration_days,
                            now,
                        ),
                    )

                    batch_usernames.add(username.casefold())
                    batch_activation_hashes.add(activation_hash)

                    generated_accounts.append({
                        "username": username,
                        "password": password,
                        "activation_code": activation_code,
                        "duration_days": duration_days,
                    })

                db.commit()

            except Exception:
                db.rollback()
                raise

        return generated_accounts

    def create_generated_account(self, username: str, duration_days: int) -> dict:
        username = str(username or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
            raise ValueError("Username must be 3–32 characters and contain only letters, numbers, dots, underscores or hyphens.")
        if username.isdigit():
            raise ValueError("Username cannot be numeric; use the generated Account ID to log in.")
        if self._is_protected(username):
            raise ValueError("The protected account name is reserved.")
        duration_days = int(duration_days)
        if not 1 <= duration_days <= 3650:
            raise ValueError("License duration must be between 1 and 3650 days.")
        password = secrets.token_urlsafe(9)
        access_key = "SI-" + secrets.token_urlsafe(18).replace("-", "").replace("_", "").upper()
        salt = secrets.token_bytes(16)
        now = self._now()
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM users WHERE protected = 0 AND lower(username) <> 'baseball' AND expires_at IS NOT NULL AND expires_at <= ?", (now,))
                db.execute("""INSERT INTO users (username,password_salt,password_hash,activation_hash,duration_days,created_at,activated_at,expires_at,access_key_hash) VALUES (?,?,?,?,?,?,?,?,?)""", (username,salt.hex(),self._hash_password(password,salt),None,duration_days,now,now,now+duration_days*86400,self._hash_value(access_key)))
                account_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                db.commit()
        except sqlite3.IntegrityError:
            raise ValueError("Username already exists.")
        return {"account_id": account_id, "username": username, "password": password, "user_id_key": access_key, "expires_at": now+duration_days*86400, "duration_days": duration_days}

    def change_password(self, user_id: int, current_password: str, new_password: str) -> None:
        if len(str(new_password or "")) < 6:
            raise ValueError("Password must contain at least 6 characters.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
            if not user:
                raise ValueError("User not found.")
            if self._is_protected_user(user):
                raise ValueError("The protected account password cannot be changed here.")
            supplied = self._hash_password(current_password, bytes.fromhex(user["password_salt"]))
            if not hmac.compare_digest(supplied, user["password_hash"]):
                raise ValueError("Current password is incorrect.")
            salt = secrets.token_bytes(16)
            db.execute("UPDATE users SET password_salt = ?, password_hash = ? WHERE id = ?", (salt.hex(), self._hash_password(new_password, salt), int(user_id)))
            db.execute("DELETE FROM sessions WHERE user_id = ?", (int(user_id),))
            db.commit()

    def reset_user_password(self, username: str) -> dict:
        username = username.strip()

        if not username:
            raise ValueError("Username is required.")

        if self._is_protected(username):
            raise ValueError(
                "The protected baseball account cannot have its "
                "password or credentials reset."
            )

        new_password = secrets.token_urlsafe(18)
        salt = secrets.token_bytes(16)
        password_hash = self._hash_password(new_password, salt)

        with self._connect() as db:
            try:
                db.execute("BEGIN IMMEDIATE")

                user = db.execute(
                    """
                    SELECT id, username, activated_at, protected, access_key_hash
                    FROM users
                    WHERE username = ? COLLATE NOCASE
                    """,
                    (username,),
                ).fetchone()

                if not user:
                    raise ValueError("User not found.")

                if self._is_protected_user(user):
                    raise ValueError(
                        "The protected baseball account cannot have its "
                        "password or credentials reset."
                    )

                new_activation_code = None
                new_activation_hash = None
                new_user_id_key = None
                if user["access_key_hash"]:
                    new_user_id_key = "SI-" + secrets.token_urlsafe(18).replace("-", "").replace("_", "").upper()

                if user["activated_at"] is None:
                    new_activation_code = (
                        "BC-" + secrets.token_urlsafe(15)
                        .replace("-", "")
                        .replace("_", "")
                        .upper()
                    )

                    new_activation_hash = self._hash_value(
                        self._normalize_activation_code(
                            new_activation_code
                        )
                    )

                db.execute(
                    """
                    UPDATE users
                    SET password_salt = ?,
                        password_hash = ?,
                        activation_hash = CASE WHEN activated_at IS NULL THEN ? ELSE activation_hash END,
                        access_key_hash = CASE WHEN ? IS NOT NULL THEN ? ELSE access_key_hash END
                    WHERE id = ?
                    """,
                    (
                        salt.hex(),
                        password_hash,
                        new_activation_hash,
                        new_user_id_key,
                        self._hash_value(new_user_id_key) if new_user_id_key else None,
                        user["id"],
                    ),
                )

                db.execute(
                    "DELETE FROM sessions WHERE user_id = ?",
                    (user["id"],),
                )

                db.commit()

            except Exception:
                db.rollback()
                raise

        return {
            "account_id": user["id"],
            "username": user["username"],
            "password": new_password,
            "activation_code": new_activation_code,
            "user_id_key": new_user_id_key,
        }

    def login(
        self,
        username: str,
        password: str,
        activation_code: str = "",
        access_key: str = "",
    ) -> str:
        username = username.strip()
        activation_code = self._normalize_activation_code(activation_code)
        with self._connect() as db:
            db.execute("DELETE FROM users WHERE protected = 0 AND lower(username) <> 'baseball' AND expires_at IS NOT NULL AND expires_at <= ?", (self._now(),))
            if username.isdigit():
                user = db.execute("SELECT * FROM users WHERE id = ?", (int(username),)).fetchone()
            else:
                user = db.execute("SELECT * FROM users WHERE username = ? COLLATE NOCASE", (username,)).fetchone()

            if not user:
                raise ValueError("Invalid username or password.")

            supplied_hash = self._hash_password(
                password,
                bytes.fromhex(user["password_salt"]),
            )

            if not hmac.compare_digest(
                supplied_hash,
                user["password_hash"],
            ):
                raise ValueError("Invalid username or password.")

            stored_key_hash = user["access_key_hash"] if "access_key_hash" in user.keys() else None
            if stored_key_hash:
                supplied_key_hash = self._hash_value(str(access_key or "").strip())
                if not access_key or not hmac.compare_digest(supplied_key_hash, stored_key_hash):
                    raise ValueError("Invalid username or password.")

            protected = self._is_protected_user(user)

            if user["revoked"] and not protected:
                raise ValueError("This account has been revoked.")

            now = self._now()

            if user["activated_at"] is None:
                if not activation_code:
                    raise ValueError("Activation code is required.")

                supplied_activation_hash = self._hash_value(
                    activation_code
                )

                if not user["activation_hash"] or not hmac.compare_digest(
                    supplied_activation_hash,
                    user["activation_hash"],
                ):
                    raise ValueError("Invalid activation code.")

                expires_at = (
                    None if protected
                    else now + user["duration_days"] * 86400
                )

                db.execute(
                    """
                    UPDATE users
                    SET activated_at = ?,
                        expires_at = ?,
                        activation_hash = NULL,
                        protected = CASE WHEN ? THEN 1 ELSE protected END,
                        view_matches_permanent =
                            CASE WHEN ? THEN 1 ELSE view_matches_permanent END,
                        revoked = CASE WHEN ? THEN 0 ELSE revoked END
                    WHERE id = ?
                    """,
                    (
                        now,
                        expires_at,
                        int(protected),
                        int(protected),
                        int(protected),
                        user["id"],
                    ),
                )

            elif not protected:
                if (
                    user["expires_at"] is None
                    or user["expires_at"] <= now
                ):
                    raise ValueError("Your license has expired.")

            token = secrets.token_urlsafe(32)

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
                (
                    self._hash_value(token),
                    user["id"],
                    now,
                    now + self.session_days * 86400,
                ),
            )

            return token

    def authenticate(self, token: str) -> Optional[dict]:
        if not token:
            return None

        now = self._now()

        with self._connect() as db:
            db.execute("DELETE FROM users WHERE protected = 0 AND lower(username) <> 'baseball' AND expires_at IS NOT NULL AND expires_at <= ?", (now,))
            row = db.execute(
                """
                SELECT
                    users.id,
                    users.username,
                    users.activated_at,
                    users.expires_at,
                    users.revoked,
                    users.protected,
                    users.view_matches_permanent,
                    sessions.expires_at AS session_expires_at
                FROM sessions
                JOIN users ON users.id = sessions.user_id
                WHERE sessions.token_hash = ?
                """,
                (self._hash_value(token),),
            ).fetchone()

            if not row:
                return None

            protected = self._is_protected_user(row)

            if row["revoked"] and not protected:
                return None

            if row["session_expires_at"] <= now:
                db.execute(
                    "DELETE FROM sessions WHERE token_hash = ?",
                    (self._hash_value(token),),
                )
                return None

            if row["activated_at"] is None:
                return None

            if not protected and (
                row["expires_at"] is None
                or row["expires_at"] <= now
            ):
                return None

            return {
                "id": row["id"],
                "username": row["username"],
                "expires_at": None if protected else row["expires_at"],
                "protected": protected,
                "view_matches_permanent": (
                    True if protected
                    else bool(row["view_matches_permanent"])
                ),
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
            db.execute("DELETE FROM users WHERE protected = 0 AND lower(username) <> 'baseball' AND expires_at IS NOT NULL AND expires_at <= ?", (now,))
            rows = db.execute(
                """
                SELECT
                    id,
                    username,
                    duration_days,
                    created_at,
                    activated_at,
                    expires_at,
                    revoked,
                    protected,
                    view_matches_permanent
                FROM users
                ORDER BY created_at DESC
                """
            ).fetchall()

        result = []

        for row in rows:
            protected = self._is_protected_user(row)

            if protected:
                status = "protected"
            elif row["revoked"]:
                status = "revoked"
            elif row["activated_at"] is None:
                status = "pending"
            elif row["expires_at"] and row["expires_at"] <= now:
                status = "expired"
            else:
                status = "active"

            result.append({
                "id": row["id"],
                "username": row["username"],
                "duration_days": row["duration_days"],
                "created_at": row["created_at"],
                "activated_at": row["activated_at"],
                "expires_at": None if protected else row["expires_at"],
                "revoked": False if protected else bool(row["revoked"]),
                "protected": protected,
                "view_matches_permanent": (
                    True if protected
                    else bool(row["view_matches_permanent"])
                ),
                "status": status,
            })

        return result

    def extend_user(self, username: str, days: int) -> dict:
        days = int(days)

        if not 1 <= days <= 3650:
            raise ValueError(
                "Extension must be between 1 and 3650 days."
            )

        now = self._now()

        with self._connect() as db:
            user = db.execute(
                """
                SELECT *
                FROM users
                WHERE username = ? COLLATE NOCASE
                """,
                (username.strip(),),
            ).fetchone()

            if not user:
                raise ValueError("User not found.")

            if self._is_protected_user(user):
                raise ValueError(
                    "This protected account already has permanent access."
                )

            if user["revoked"]:
                raise ValueError(
                    "Cannot extend a revoked account."
                )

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
            new_expiry = max(current_expiry, now) + days * 86400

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
                """
                SELECT id, username, protected
                FROM users
                WHERE username = ? COLLATE NOCASE
                """,
                (username.strip(),),
            ).fetchone()

            if not user:
                raise ValueError("User not found.")

            if self._is_protected_user(user):
                raise ValueError(
                    "This protected account cannot be revoked."
                )

            db.execute(
                "UPDATE users SET revoked = 1 WHERE id = ?",
                (user["id"],),
            )

            db.execute(
                "DELETE FROM sessions WHERE user_id = ?",
                (user["id"],),
            )
