import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite
import httpx


logger = logging.getLogger("injury-bot.flashscore")


class FlashscoreBasketballProvider:
    """Apify-backed Flashscore basketball snapshot with durable SQLite storage."""

    def __init__(self, token: str, database_path: str, actor_id: str = "panix~flashscore-scraper"):
        self.token = (token or "").strip()
        self.actor_id = actor_id.strip() or "panix~flashscore-scraper"
        self.database_path = database_path
        self._lock = asyncio.Lock()
        self._last_run = None
        self._last_error = None
        self._last_count = 0

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    async def init(self):
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA busy_timeout=30000")
            await db.execute("""
                CREATE TABLE IF NOT EXISTS flashscore_basketball_snapshot (
                    snapshot_key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    item_count INTEGER NOT NULL
                )
            """)
            await db.commit()

    async def close(self):
        return None

    def _build_actor_input(self, match_ids: list[str] | None = None) -> dict:
        # A dedicated match-ID pass retrieves detail packs after the fixture feed.
        if match_ids is not None:
            return {
                "matchIds": [str(match_id) for match_id in match_ids if str(match_id).strip()],
                "includeLineups": True,
                "includeMissingPlayers": True,
                "includeStatistics": True,
                "maxItems": 1000,
                "maxConcurrency": 3,
                "maxRetries": 2,
            }
        return {
            "sports": ["basketball"],
            # Apify actor schema declares days as string[], not integer[].
            "days": ["0", "1"],
            "timezone": os.getenv("DISPLAY_TIMEZONE", "Europe/Warsaw"),
            "includeLineups": True,
            "includeMissingPlayers": True,
            "includeIncidents": False,
            "includeStatistics": False,
            "includeOdds": False,
            "includeH2H": False,
            "includeStandings": False,
            "includeMarkdown": False,
            "onlyChanged": False,
            "maxItems": 1000,
            "maxConcurrency": 3,
            "maxRetries": 2,
        }

    @staticmethod
    def _response_error(response: httpx.Response, token: str) -> RuntimeError:
        detail = (response.text or "").replace(token, "[REDACTED]")[:500]
        suffix = f": {detail}" if detail else ""
        return RuntimeError(f"Apify API returned HTTP {response.status_code}{suffix}")

    async def _run_actor_and_fetch_items(self, client: httpx.AsyncClient, actor_input: dict) -> list:
        # Use the asynchronous Runs API: the synchronous endpoint can time out
        # while collecting lineups and missing-player details for a full slate.
        headers = {"Authorization": f"Bearer {self.token}"}
        actor_url = f"https://api.apify.com/v2/acts/{self.actor_id}/runs"
        response = await client.post(actor_url, headers=headers, json=actor_input)
        if response.status_code >= 400:
            raise self._response_error(response, self.token)
        body = response.json()
        run = body.get("data") if isinstance(body, dict) else None
        run_id = run.get("id") if isinstance(run, dict) else None
        dataset_id = run.get("defaultDatasetId") if isinstance(run, dict) else None
        if not run_id:
            raise RuntimeError("Apify did not return a run ID")

        deadline = time.monotonic() + 900
        terminal_failures = {"FAILED", "ABORTED", "TIMED-OUT"}
        while time.monotonic() < deadline:
            status_response = await client.get(
                f"https://api.apify.com/v2/actor-runs/{run_id}",
                headers=headers,
            )
            if status_response.status_code >= 400:
                raise self._response_error(status_response, self.token)
            status_body = status_response.json()
            run_data = status_body.get("data") if isinstance(status_body, dict) else None
            if not isinstance(run_data, dict):
                raise RuntimeError("Apify returned an invalid actor-run status")
            status = str(run_data.get("status") or "").upper()
            dataset_id = run_data.get("defaultDatasetId") or dataset_id
            if status == "SUCCEEDED":
                break
            if status in terminal_failures:
                message = str(run_data.get("statusMessage") or status)[:300]
                raise RuntimeError(f"Apify actor run {status}: {message}")
            await asyncio.sleep(5)
        else:
            raise RuntimeError("Apify basketball scrape exceeded the 15-minute run limit")

        if not dataset_id:
            raise RuntimeError("Apify completed the run without a dataset ID")
        items_response = await client.get(
            f"https://api.apify.com/v2/datasets/{dataset_id}/items",
            headers=headers,
            params={"clean": "true", "format": "json", "limit": 1000},
        )
        if items_response.status_code >= 400:
            raise self._response_error(items_response, self.token)
        payload = items_response.json()
        if not isinstance(payload, list):
            raise RuntimeError("Apify returned an unexpected dataset response")
        return payload

    @staticmethod
    def _has_lineup_data(record: dict) -> bool:
        details = record.get("details") if isinstance(record.get("details"), dict) else {}
        for value in (record.get("lineups"), record.get("lineup"), record.get("confirmedLineups"), details.get("lineups")):
            if isinstance(value, dict):
                if any(value.get(side) for side in ("home", "away")):
                    return True
            elif isinstance(value, list) and value:
                return True
        return False

    @staticmethod
    def _has_missing_player_data(record: dict) -> bool:
        missing = record.get("missingPlayers")
        if missing is None:
            missing = record.get("injuries")
        if isinstance(missing, dict):
            return any(isinstance(rows, list) and len(rows) > 0 for rows in missing.values())
        return isinstance(missing, list) and len(missing) > 0

    @classmethod
    def _needs_detail_backfill(cls, record: dict) -> bool:
        status = record.get("detailsStatus") or record.get("details_status") or {}
        if isinstance(status, dict):
            lineup_status = str(status.get("lineups") or "").casefold()
            missing_status = str(status.get("missingPlayers") or status.get("missing_players") or "").casefold()
            if lineup_status == "ok" and missing_status == "ok":
                return False
        return not (cls._has_lineup_data(record) and cls._has_missing_player_data(record))

    @staticmethod
    def _merge_match_details(base: dict, detail: dict) -> dict:
        merged = dict(base)
        for key, value in detail.items():
            if value is None or value == "" or value == [] or value == {}:
                continue
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                nested = dict(merged[key])
                nested.update({
                    nested_key: nested_value for nested_key, nested_value in value.items()
                    if nested_value is not None and nested_value != "" and nested_value != [] and nested_value != {}
                })
                merged[key] = nested
            else:
                merged[key] = value
        return merged

    async def refresh(self) -> dict:
        if not self.enabled:
            return {"enabled": False, "updated": False, "reason": "APIFY_API_TOKEN is not configured"}
        async with self._lock:
            actor_input = self._build_actor_input()
            try:
                timeout = httpx.Timeout(30.0, connect=15.0)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    payload = await self._run_actor_and_fetch_items(client, actor_input)
                records = [row for row in payload if isinstance(row, dict)]
                if not records:
                    raise RuntimeError("Flashscore returned zero basketball records; previous snapshot preserved")
                # Reject a mixed-sport response rather than storing unrelated data.
                records = [
                    row for row in records
                    if str(row.get("sport") or "basketball").casefold() in {"basketball", "basket"}
                ]
                if not records:
                    raise RuntimeError("Flashscore response contained no basketball events")

                # Re-query every match missing lineup or absence data by its
                # Flashscore ID. Source-unavailable sections remain explicitly
                # unavailable; no synthetic lineup or healthy status is created.
                match_ids = [
                    str(row.get("matchId") or row.get("id") or row.get("eventId") or "").strip()
                    for row in records
                    if self._needs_detail_backfill(row)
                    and str(row.get("matchId") or row.get("id") or row.get("eventId") or "").strip()
                ]
                backfill_count = 0
                if match_ids:
                    try:
                        detail_input = self._build_actor_input(match_ids)
                        async with httpx.AsyncClient(timeout=timeout) as client:
                            detail_records = await self._run_actor_and_fetch_items(client, detail_input)
                        by_id = {
                            str(row.get("matchId") or row.get("id") or row.get("eventId") or "").strip(): row
                            for row in detail_records if isinstance(row, dict)
                        }
                        for index, row in enumerate(records):
                            match_id = str(row.get("matchId") or row.get("id") or row.get("eventId") or "").strip()
                            detail_row = by_id.get(match_id)
                            if detail_row:
                                records[index] = self._merge_match_details(row, detail_row)
                                backfill_count += 1
                    except Exception as detail_exc:
                        logger.warning(
                            "Flashscore detail backfill failed for %s matches; initial snapshot retained: %s",
                            len(match_ids), str(detail_exc)[:180],
                        )

                lineup_count = sum(1 for row in records if self._has_lineup_data(row))
                absence_count = sum(1 for row in records if self._has_missing_player_data(row))
                fetched_at = datetime.now(timezone.utc).isoformat()
                encoded = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
                async with aiosqlite.connect(self.database_path, timeout=30) as db:
                    await db.execute("PRAGMA busy_timeout=30000")
                    await db.execute("""
                        INSERT INTO flashscore_basketball_snapshot
                            (snapshot_key, payload, fetched_at, item_count)
                        VALUES ('latest', ?, ?, ?)
                        ON CONFLICT(snapshot_key) DO UPDATE SET
                            payload=excluded.payload,
                            fetched_at=excluded.fetched_at,
                            item_count=excluded.item_count
                    """, (encoded, fetched_at, len(records)))
                    await db.commit()
                self._last_run = fetched_at
                self._last_error = None
                self._last_count = len(records)
                logger.info(
                    "Flashscore basketball snapshot saved: %s events; detail backfill matched %s; lineups %s; missing-player reports %s.",
                    len(records), backfill_count, lineup_count, absence_count,
                )
                return {
                    "enabled": True, "updated": True, "count": len(records),
                    "detail_backfill_matched": backfill_count,
                    "lineups": lineup_count, "missing_player_reports": absence_count,
                    "fetched_at": fetched_at,
                }
            except Exception as exc:
                self._last_error = str(exc)[:240]
                logger.warning("Flashscore basketball refresh failed; retaining last snapshot: %s", self._last_error)
                raise

    async def get_snapshot(self) -> tuple[list[dict], dict]:
        if not self.database_path or not os.path.exists(self.database_path):
            return [], {"fetched_at": None, "count": 0, "stale": True}
        try:
            async with aiosqlite.connect(self.database_path, timeout=30) as db:
                row = await (await db.execute(
                    "SELECT payload, fetched_at, item_count FROM flashscore_basketball_snapshot WHERE snapshot_key='latest'"
                )).fetchone()
        except aiosqlite.OperationalError as exc:
            if "no such table" in str(exc).casefold():
                return [], {"fetched_at": None, "count": 0, "stale": True}
            raise
        if not row:
            return [], {"fetched_at": None, "count": 0, "stale": True}
        try:
            records = json.loads(row[0])
        except (TypeError, ValueError):
            return [], {"fetched_at": row[1], "count": row[2], "stale": True}
        return records if isinstance(records, list) else [], {
            "fetched_at": row[1], "count": row[2], "stale": False,
        }

    @staticmethod
    def _team(record: dict, side: str) -> dict:
        teams = record.get("teams") if isinstance(record.get("teams"), dict) else {}
        candidates = (
            record.get(f"{side}Team"),
            record.get(f"{side}team"),
            record.get(side),
            teams.get(side),
            teams.get("home" if side == "home" else "away"),
        )
        for candidate in candidates:
            if isinstance(candidate, dict):
                return candidate
            if isinstance(candidate, str) and candidate.strip():
                return {"name": candidate.strip(), "id": record.get(f"{side}Id") or record.get(f"{side}TeamId")}
        name = record.get(f"{side}TeamName") or record.get(f"{side}_name") or record.get(f"{side}Name")
        team_id = record.get(f"{side}TeamId") or record.get(f"{side}_id") or record.get(f"{side}Id")
        return {"name": str(name or "").strip(), "id": team_id}

    @staticmethod
    def _team_name(team: dict) -> str:
        return str(
            team.get("name") or team.get("title") or team.get("teamName")
            or team.get("participantName") or team.get("shortName") or ""
        ).strip()

    @staticmethod
    def _normalize_team_name(value: str) -> str:
        # Ignore punctuation/spacing differences (e.g. "Olimpia Milano" vs "Olimpia-Milano").
        import re
        return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())

    @classmethod
    def _same_match(cls, fixture: dict, record: dict) -> bool:
        home = cls._normalize_team_name(fixture.get("home") or "")
        away = cls._normalize_team_name(fixture.get("away") or "")
        record_home, record_away = cls._match_key(record)
        record_home = cls._normalize_team_name(record_home)
        record_away = cls._normalize_team_name(record_away)
        if not all((home, away, record_home, record_away)):
            return False
        same_pair = (home == record_home and away == record_away) or (home == record_away and away == record_home)
        if not same_pair:
            return False
        # Team pairing is authoritative: provider competition labels often differ
        # from SportsAPI's labels (sponsor names, abbreviations, translations).
        return True

    @classmethod
    def _missing_rows(cls, record: dict) -> list[dict]:
        missing = record.get("missingPlayers")
        if missing is None:
            missing = record.get("injuries")
        if not missing:
            return []
        rows = []
        if isinstance(missing, dict):
            expanded = []
            for side, values in missing.items():
                team = cls._team(record, side) if side in {"home", "away"} else {}
                if isinstance(values, list):
                    expanded.extend((item, team) for item in values)
            missing_items = expanded
        elif isinstance(missing, list):
            missing_items = []
            for item in missing:
                side = str(item.get("side") or item.get("teamSide") or "").casefold() if isinstance(item, dict) else ""
                inferred = cls._team(record, side) if side in {"home", "away"} else {}
                missing_items.append((item, inferred))
        else:
            return []
        for item, inferred_team in missing_items:
            if not isinstance(item, dict):
                continue
            player = item.get("player") if isinstance(item.get("player"), dict) else item
            team = item.get("team") if isinstance(item.get("team"), dict) else inferred_team
            player_name = (
                player.get("name") or player.get("title") or player.get("playerName")
                or item.get("playerName") or item.get("name")
            )
            if not player_name:
                continue
            item_team = item.get("teamName") or item.get("team_name")
            rows.append({
                "player": {"id": player.get("id") or item.get("playerId"), "name": str(player_name)},
                "team": {"id": team.get("id") or item.get("teamId"), "name": cls._team_name(team) or str(item_team or "Unknown team")},
                "status": str(item.get("status") or item.get("availability") or item.get("type") or player.get("status") or "Reported"),
                "reason": str(item.get("reason") or item.get("description") or item.get("detail") or player.get("reason") or ""),
                "since": item.get("since") or item.get("date"),
                "_league_name": cls._value_name(record.get("competition") or record.get("league"), "name", "title", "fullName") or "Unknown league",
                "_league_id": record.get("competitionId") or record.get("leagueId") or ((record.get("competition") or {}).get("id") if isinstance(record.get("competition"), dict) else None),
                "_source": "Flashscore",
            })
        return rows

    @classmethod
    def _match_key(cls, record: dict) -> tuple[str, str]:
        home = cls._team_name(cls._team(record, "home")).casefold()
        away = cls._team_name(cls._team(record, "away")).casefold()
        return home, away

    @staticmethod
    def _value_name(value, *keys) -> str:
        if isinstance(value, dict):
            for key in keys:
                candidate = value.get(key)
                if candidate is not None and str(candidate).strip():
                    return str(candidate).strip()
            return ""
        return str(value or "").strip()

    @classmethod
    def normalize_fixture(cls, record: dict) -> dict | None:
        if not isinstance(record, dict):
            return None
        home = cls._team(record, "home")
        away = cls._team(record, "away")
        home_name = cls._team_name(home)
        away_name = cls._team_name(away)
        if not home_name or not away_name:
            return None
        competition = record.get("competition") or record.get("league") or record.get("tournament") or {}
        league_name = cls._value_name(competition, "name", "title", "fullName") or "Unknown league"
        league_id = (
            record.get("competitionId") or record.get("leagueId")
            or (competition.get("id") if isinstance(competition, dict) else None)
            or cls._normalize_team_name(league_name)
        )
        match_id = record.get("matchId") or record.get("id") or record.get("eventId")
        if not match_id:
            return None
        start_time = record.get("localStartTime") or record.get("startTime") or record.get("startTimeUTC") or record.get("startTimestamp") or record.get("startDate")
        status = record.get("status") or record.get("matchStatus") or "Scheduled"
        if isinstance(status, dict):
            status = status.get("name") or status.get("description") or "Scheduled"
        return {
            "id": str(match_id), "league_id": str(league_id), "league": league_name,
            "home": home_name, "home_id": str(home.get("id") or ""),
            "away": away_name, "away_id": str(away.get("id") or ""),
            "start_time": str(start_time) if start_time is not None else None,
            "status": str(status), "source": "Flashscore",
            "flashscore_match_id": str(match_id),
            "local_date": str(record.get("localDate") or record.get("date") or record.get("startDate") or "")[:10] or None,
        }

    async def get_fixtures(self, local_date: str | None = None) -> list[dict]:
        records, _meta = await self.get_snapshot()
        fixtures = []
        for record in records:
            fixture = self.normalize_fixture(record)
            if fixture is None:
                continue
            if local_date and fixture.get("local_date") and str(fixture["local_date"]) != local_date:
                continue
            fixtures.append(fixture)
        fixtures.sort(key=lambda item: (item["league"].casefold(), item.get("start_time") or ""))
        return fixtures

    async def match_record_for_fixture(self, fixture: dict) -> dict | None:
        records, _meta = await self.get_snapshot()
        target_id = str(fixture.get("flashscore_match_id") or fixture.get("id") or "")
        if target_id:
            for record in records:
                record_id = str(record.get("matchId") or record.get("id") or record.get("eventId") or "")
                if record_id and record_id == target_id:
                    return record
        for record in records:
            if self._same_match(fixture, record):
                return record
        return None

    async def injuries_for_fixtures(self, fixtures: list[dict]) -> list[dict]:
        rows = []
        for fixture in fixtures:
            record = await self.match_record_for_fixture(fixture)
            if record:
                rows.extend(self._missing_rows(record))
        return rows

    @classmethod
    def _normalize_lineups(cls, value) -> dict | None:
        if isinstance(value, dict):
            if any(key in value for key in ("home", "away", "homeTeam", "awayTeam", "teams")):
                teams = value.get("teams") if isinstance(value.get("teams"), dict) else {}
                return {
                    "home": value.get("home") or value.get("homeTeam") or teams.get("home"),
                    "away": value.get("away") or value.get("awayTeam") or teams.get("away"),
                }
            return value
        if isinstance(value, list):
            grouped = {"home": {"players": []}, "away": {"players": []}}
            for item in value:
                if not isinstance(item, dict):
                    continue
                side = str(item.get("side") or item.get("teamSide") or "").casefold()
                if side not in grouped:
                    team = item.get("team") if isinstance(item.get("team"), dict) else {}
                    side = str(team.get("side") or "").casefold()
                if side not in grouped:
                    continue
                player = item.get("player") if isinstance(item.get("player"), dict) else item
                grouped[side]["players"].append(player)
            return grouped if grouped["home"]["players"] or grouped["away"]["players"] else None
        return None

    async def details_for_fixture(self, fixture: dict) -> dict:
        record = await self.match_record_for_fixture(fixture)
        if not record:
            return {"lineups": None, "predicted_lineups": None, "details_status": "match_not_found"}
        details = record.get("details") if isinstance(record.get("details"), dict) else {}
        lineups = self._normalize_lineups(record.get("lineups") or record.get("lineup") or record.get("confirmedLineups") or details.get("lineups"))
        predicted = self._normalize_lineups(record.get("predictedLineups") or record.get("predicted_lineups") or details.get("predictedLineups"))
        explicit_status = record.get("detailsStatus") or record.get("details_status")
        if explicit_status:
            details_status = str(explicit_status)
        elif lineups or predicted:
            details_status = "ok"
        elif record.get("missingPlayers") or record.get("injuries"):
            details_status = "partial"
        else:
            details_status = "source_has_no_details"
        return {
            "lineups": lineups, "predicted_lineups": predicted,
            "details_status": details_status,
            "flashscore_match_id": record.get("matchId") or record.get("id") or record.get("eventId"),
        }

    async def status(self) -> dict:
        _records, meta = await self.get_snapshot()
        return {
            "enabled": self.enabled,
            "last_success_at": meta.get("fetched_at"),
            "stored_events": meta.get("count", 0),
            "last_error": self._last_error,
            "schedule_hours": 4,
        }
