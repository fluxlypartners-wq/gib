
import os
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import aiosqlite


class Database:
    def __init__(self, path: str):
        self.path = path
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def connection(self):
        db = await aiosqlite.connect(
            self.path,
            timeout=30
        )

        try:
            await db.execute("PRAGMA busy_timeout=30000")
            await db.execute("PRAGMA synchronous=NORMAL")
            yield db
        finally:
            await db.close()

    async def init(self):
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)

        async with self.connection() as db:
            await db.execute("PRAGMA journal_mode=WAL")

            await db.execute("""
                CREATE TABLE IF NOT EXISTS poll_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)

            await db.execute("""
                CREATE TABLE IF NOT EXISTS injury_snapshots (
                    fingerprint TEXT PRIMARY KEY,
                    league_id INTEGER,
                    league_name TEXT,
                    player_id TEXT,
                    player_name TEXT,
                    team_name TEXT,
                    status TEXT,
                    reason TEXT,
                    since TEXT,
                    until_date TEXT,
                    updated_at TEXT,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL
                )
            """)

            await db.commit()

        print(f"Database initialized successfully: {self.path}")

    async def baseline_done(self):
        async with self.connection() as db:
            row = await (
                await db.execute(
                    "SELECT value FROM poll_state WHERE key='baseline_done'"
                )
            ).fetchone()

        return bool(row and row[0] == "1")

    async def mark_baseline_done(self):
        async with self._lock:
            async with self.connection() as db:
                await db.execute("""
                    INSERT OR REPLACE INTO poll_state(key, value)
                    VALUES('baseline_done', '1')
                """)
                await db.commit()

    @staticmethod
    def fingerprint(item):
        player = item.get("player") or {}
        team = item.get("team") or {}

        return "|".join((
            str(item.get("_league_id", "")),
            str(player.get("id") or player.get("name") or ""),
            str(team.get("id") or team.get("name") or "")
        ))

    async def record_injuries(self, injuries):
        now = datetime.now(timezone.utc).isoformat()
        changes = []

        async with self._lock:
            async with self.connection() as db:
                try:
                    await db.execute("BEGIN IMMEDIATE")

                    for item in injuries:
                        player = item.get("player") or {}
                        team = item.get("team") or {}

                        fp = self.fingerprint(item)

                        status = str(
                            item.get("status") or "unknown"
                        ).lower()

                        reason = str(item.get("reason") or "")

                        updated = (
                            item.get("updatedAt")
                            or item.get("reportedAt")
                        )

                        cur = await db.execute(
                            """
                            SELECT status, reason, updated_at
                            FROM injury_snapshots
                            WHERE fingerprint=?
                            """,
                            (fp,)
                        )

                        old = await cur.fetchone()

                        vals = (
                            int(item.get("_league_id") or 0),
                            str(item.get("_league_name") or ""),
                            str(player.get("id") or ""),
                            str(player.get("name") or "Unknown"),
                            str(team.get("name") or "Unknown"),
                            status,
                            reason,
                            item.get("since"),
                            item.get("until"),
                            updated,
                            now
                        )

                        if old is None:
                            changes.append(("new", item))

                            await db.execute("""
                                INSERT INTO injury_snapshots (
                                    fingerprint,
                                    league_id,
                                    league_name,
                                    player_id,
                                    player_name,
                                    team_name,
                                    status,
                                    reason,
                                    since,
                                    until_date,
                                    updated_at,
                                    first_seen,
                                    last_seen
                                )
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """, (fp, *vals[:10], now, now))

                        else:
                            if old != (status, reason, updated):
                                changes.append(("updated", item))

                            await db.execute("""
                                UPDATE injury_snapshots
                                SET
                                    league_id=?,
                                    league_name=?,
                                    player_id=?,
                                    player_name=?,
                                    team_name=?,
                                    status=?,
                                    reason=?,
                                    since=?,
                                    until_date=?,
                                    updated_at=?,
                                    last_seen=?
                                WHERE fingerprint=?
                            """, (*vals, fp))

                    await db.commit()

                except Exception:
                    await db.rollback()
                    raise

        return changes

    async def counts(self):
        async with self.connection() as db:
            total = (
                await (
                    await db.execute(
                        "SELECT COUNT(*) FROM injury_snapshots"
                    )
                ).fetchone()
            )[0]

            rows = await (
                await db.execute("""
                    SELECT status, COUNT(*)
                    FROM injury_snapshots
                    GROUP BY status
                    ORDER BY COUNT(*) DESC
                """)
            ).fetchall()

        return total, rows
