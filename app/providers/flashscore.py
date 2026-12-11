import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite
import httpx

logger = logging.getLogger("injury-bot.flashscore")


class FlashscoreBasketballProvider:
    """Direct Flashscore basketball collector. No third-party scraping service."""

    SITE = "https://www.flashscore.com"
    FEED = "https://global.flashscore.ninja/2/x/feed/"
    GRAPHQL = "https://2.ds.lsapp.eu/pq_graphql"
    SPORT_ID = 3
    STAGES = {1:"Scheduled",2:"Live",3:"Finished",4:"Postponed",5:"Cancelled",
              6:"Extra Time",22:"1st Quarter",23:"2nd Quarter",24:"3rd Quarter",
              25:"4th Quarter",36:"Interrupted",37:"Abandoned",43:"Delayed"}

    def __init__(self, token: str = "", database_path: str = ""):
        self.database_path = database_path
        self._lock = asyncio.Lock()
        self._last_run = None
        self._last_error = None
        self._last_count = 0
        self._enrichment_task = None
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(35.0, connect=15.0),
            headers={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                     "Referer": self.SITE + "/", "Origin": self.SITE,
                     "Accept-Language":"en-US,en;q=0.9"}
        )

    @property
    def enabled(self) -> bool:
        return True

    async def init(self):
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA busy_timeout=30000")
            await db.execute("""CREATE TABLE IF NOT EXISTS flashscore_basketball_snapshot (
                snapshot_key TEXT PRIMARY KEY, payload TEXT NOT NULL,
                fetched_at TEXT NOT NULL, item_count INTEGER NOT NULL)""")
            await db.commit()

    async def close(self):
        await self._client.aclose()

    async def _feed_sign(self) -> str:
        response = await self._client.get(self.SITE + "/")
        response.raise_for_status()
        match = __import__("re").search(r"feed_sign\s*[:=]\s*[\x27\x22]([A-Za-z0-9_-]{4,32})[\x27\x22]", response.text)
        # Flashscore's current feed signature is also published as the
        # upstream scraper's documented seed; the homepage may omit the
        # assignment for some edge/cache variants.
        return match.group(1) if match else os.getenv("FLASHSCORE_FEED_SIGN", "SW9D1eZo")

    async def _get_feed(self, name: str, sign: str) -> str:
        response = await self._client.get(self.FEED + name, headers={"x-fsign":sign})
        if response.status_code == 404:
            return ""
        response.raise_for_status()
        body = (response.text or "").strip()
        return "" if body in {"", "0", "A1÷¬~"} else body

    async def _graphql(self, query_hash: str, event_id: str) -> dict:
        response = await self._client.get(self.GRAPHQL, params={"_hash":query_hash,"eventId":event_id,"projectId":"2"})
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload,dict) or payload.get("errors") and not payload.get("data"):
            raise RuntimeError(f"Flashscore query {query_hash} returned an invalid response")
        return payload.get("data") or {}

    @staticmethod
    def _records(text: str) -> list[dict]:
        output=[]
        for chunk in (text or "").split("~"):
            row={}
            for pair in chunk.split("¬"):
                key,sep,value=pair.partition("÷")
                if sep and key not in row: row[key]=value
            if row: output.append(row)
        return output

    @staticmethod
    def _timestamp(value):
        try:
            return datetime.fromtimestamp(int(value),tz=timezone.utc).isoformat()
        except (TypeError,ValueError,OSError,OverflowError):
            return None

    @classmethod
    def _fixture_record(cls, row: dict, header: dict, timezone_name: str) -> dict | None:
        match_id=str(row.get("AA") or "").strip()
        home=str(row.get("AE") or "").strip()
        away=str(row.get("AF") or "").strip()
        if not match_id or not home or not away: return None
        try:
            from zoneinfo import ZoneInfo
            start=datetime.fromtimestamp(int(row.get("AD") or 0),tz=timezone.utc)
            local=start.astimezone(ZoneInfo(timezone_name))
            local_date=local.date().isoformat()
            local_time=local.strftime("%H:%M")
        except Exception:
            start=None; local_date=None; local_time=None
        bucket=int(row.get("AB") or 1) if str(row.get("AB") or "1").isdigit() else 1
        stage=int(row.get("AC") or bucket) if str(row.get("AC") or str(bucket)).isdigit() else bucket
        competition=str(header.get("ZA") or "Basketball").split(":")[-1].strip()
        league_id=str(header.get("ZE") or header.get("ZC") or competition)
        return {
            "sport":"basketball","matchId":match_id,"id":match_id,
            "localDate":local_date,"localStartTime":local_time,
            "startTime":cls._timestamp(row.get("AD")),
            "status":cls.STAGES.get(stage,cls.STAGES.get(bucket,"Scheduled")),
            "statusBucket":bucket,"homeTeam":{"id":row.get("PX"),"name":home},
            "awayTeam":{"id":row.get("PY"),"name":away},
            "competition":{"id":league_id,"name":competition},
            "competitionId":league_id,
            "homeScore":row.get("AG"),"awayScore":row.get("AH"),
            "periods":[{"home":row.get(k),"away":row.get(v)} for k,v in
                       (("BA","BB"),("BC","BD"),("BE","BF"),("BG","BH")) if row.get(k) is not None or row.get(v) is not None],
            "url":f"{cls.SITE}/match/{match_id}/",
            "lineups":None,"predictedLineups":None,"missingPlayers":{"home":[],"away":[]},
            "detailsStatus":{"lineups":"pending","missingPlayers":"pending"}
        }

    @staticmethod
    def _player_name(player: dict) -> str:
        return str(player.get("listName") or player.get("name") or
                   (player.get("participant") or {}).get("name") or "").strip()

    @classmethod
    def _lineups_from_graphql(cls, data: dict) -> dict | None:
        event=(data or {}).get("findEventById") or {}
        participants=event.get("eventParticipants") or []
        result={"home":{"formation":None,"groups":[]},"away":{"formation":None,"groups":[]}}
        for participant in participants:
            side=((participant.get("type") or {}).get("side") or "").lower()
            if side not in result: continue
            lineup=participant.get("lineup") or {}
            result[side]["formation"]=(lineup.get("formation") or {}).get("name")
            players={str(p.get("id")):p for p in lineup.get("players") or [] if p.get("id") is not None}
            placed=set()
            for group in sorted(lineup.get("groups") or [],key=lambda g:g.get("sortKey") or 0):
                members=[]
                for pid in group.get("playerIds") or []:
                    p=players.get(str(pid))
                    if not p: continue
                    placed.add(str(pid))
                    members.append({"id":p.get("id"),"name":cls._player_name(p),
                                    "number":p.get("number"),"position":", ".join(
                                        x.get("title","") for x in p.get("playerRoles") or [] if x.get("title")) or None})
                if members: result[side]["groups"].append({"name":group.get("name"),"players":members})
            remaining=[{"id":p.get("id"),"name":cls._player_name(p),"number":p.get("number")}
                       for pid,p in players.items() if pid not in placed and cls._player_name(p)]
            if remaining: result[side]["groups"].append({"name":"Other","players":remaining})
        return result if any(v["groups"] for v in result.values()) else None

    @classmethod
    def _missing_from_graphql(cls, data: dict) -> dict:
        sides={"home":[],"away":[]}
        event=(data or {}).get("findEventById") or {}
        for participant in event.get("eventParticipants") or []:
            side=((participant.get("type") or {}).get("side") or "").lower()
            if side not in sides: continue
            lineup=participant.get("lineup") or {}
            for questionable,key in ((False,"missingPlayers"),(True,"unsureMissingPlayers")):
                for item in lineup.get(key) or []:
                    player=item.get("player") or {}
                    name=cls._player_name(player)
                    if not name: continue
                    sides[side].append({"player":{"id":player.get("participantId") or player.get("id"),"name":name},
                        "status":"Questionable" if questionable else "Out",
                        "availability":"Questionable" if questionable else "Out",
                        "reason":item.get("reason") or ""})
        return sides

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

    async def _save_snapshot(self, records: list[dict], fetched_at: str) -> None:
        encoded = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            await db.execute("PRAGMA busy_timeout=30000")
            await db.execute("""INSERT INTO flashscore_basketball_snapshot
                (snapshot_key,payload,fetched_at,item_count) VALUES ('latest',?,?,?)
                ON CONFLICT(snapshot_key) DO UPDATE SET payload=excluded.payload,
                fetched_at=excluded.fetched_at,item_count=excluded.item_count""",
                (encoded, fetched_at, len(records)))
            await db.commit()

    async def _enrich_snapshot_background(self, max_events: int = 50) -> None:
        """Enrich near-term fixtures after the fast schedule snapshot is already available."""
        try:
            records, meta = await self.get_snapshot()
            now = datetime.now(timezone.utc)
            selected = []
            for record in records:
                try:
                    start = datetime.fromisoformat(str(record.get("startTime") or "").replace("Z", "+00:00"))
                    if start.tzinfo is None:
                        start = start.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    continue
                if start < now - __import__("datetime").timedelta(hours=1):
                    continue
                if start > now + __import__("datetime").timedelta(hours=36):
                    continue
                selected.append((start, record))
            selected = [record for _start, record in sorted(selected, key=lambda x: x[0])[:max_events]]
            semaphore = asyncio.Semaphore(10)
            async def enrich(record):
                async with semaphore:
                    event_id = str(record.get("matchId") or "")
                    if not event_id:
                        return False
                    try:
                        lineup_data, missing_data = await asyncio.gather(
                            asyncio.wait_for(self._graphql("dlie2", event_id), timeout=9),
                            asyncio.wait_for(self._graphql("dmpe2", event_id), timeout=9),
                            return_exceptions=True,
                        )
                        changed = False
                        if not isinstance(lineup_data, Exception):
                            lineups = self._lineups_from_graphql(lineup_data)
                            if lineups:
                                record["lineups"] = lineups
                                changed = True
                            record["detailsStatus"]["lineups"] = "ok" if lineups else "unavailable"
                        else:
                            record["detailsStatus"]["lineups"] = "error"
                        if not isinstance(missing_data, Exception):
                            record["missingPlayers"] = self._missing_from_graphql(missing_data)
                            record["detailsStatus"]["missingPlayers"] = "ok"
                            changed = True
                        else:
                            record["detailsStatus"]["missingPlayers"] = "error"
                        record["detailsFetchedAt"] = datetime.now(timezone.utc).isoformat()
                        return changed
                    except Exception as exc:
                        logger.debug("Background Flashscore enrichment failed for %s: %s", event_id, str(exc)[:120])
                        return False
            results = await asyncio.gather(*(enrich(record) for record in selected))
            fetched_at = meta.get("fetched_at") or datetime.now(timezone.utc).isoformat()
            await self._save_snapshot(records, fetched_at)
            logger.info("Background Flashscore enrichment complete: %s matches checked, %s updated, %s with lineups.",
                        len(selected), sum(bool(x) for x in results),
                        sum(1 for x in selected if x.get("lineups")))
        except Exception:
            logger.exception("Background Flashscore enrichment failed")

    async def refresh(self) -> dict:
        async with self._lock:
            try:
                from zoneinfo import ZoneInfo
                now = datetime.now(ZoneInfo(os.getenv("DISPLAY_TIMEZONE", "Europe/Warsaw")))
                offset = int((now.utcoffset() or __import__("datetime").timedelta()).total_seconds() / 3600)
                sign = await self._feed_sign()
                records = []
                for day_offset in (0, 1):
                    feed = await self._get_feed(f"f_{self.SPORT_ID}_{day_offset}_{offset}_en_1", sign)
                    header = {}
                    for row in self._records(feed):
                        if "ZA" in row:
                            header = row
                        elif "AA" in row:
                            record = self._fixture_record(row, header, os.getenv("DISPLAY_TIMEZONE", "Europe/Warsaw"))
                            if record:
                                records.append(record)
                if not records:
                    raise RuntimeError("Flashscore returned no basketball fixtures; previous snapshot preserved")
                fetched_at = datetime.now(timezone.utc).isoformat()
                await self._save_snapshot(records, fetched_at)
                self._last_run = fetched_at
                self._last_error = None
                self._last_count = len(records)
                if not getattr(self, "_enrichment_task", None) or self._enrichment_task.done():
                    self._enrichment_task = asyncio.create_task(self._enrich_snapshot_background())
                logger.info("Direct Flashscore schedule saved immediately: %s events; lineup enrichment continues in background.", len(records))
                return {"enabled": True, "updated": True, "count": len(records), "lineups": 0,
                        "enrichment": "background", "fetched_at": fetched_at}
            except Exception as exc:
                self._last_error = str(exc)[:240]
                logger.warning("Direct Flashscore refresh failed; retaining last snapshot: %s", self._last_error)
                raise

    async def refresh_near_term_lineups(self, horizon_hours: int = 10, max_events: int = 40) -> dict:
        """Recheck unpublished lineups for matches approaching tip-off."""
        async with self._lock:
            records, meta = await self.get_snapshot()
            if not records:
                return {"checked": 0, "updated": 0, "lineups": 0, "absence_rows": 0}
            now = datetime.now(timezone.utc)
            selected = []
            for record in records:
                if not isinstance(record, dict):
                    continue
                try:
                    start = datetime.fromisoformat(str(record.get("startTime") or "").replace("Z", "+00:00"))
                    if start.tzinfo is None:
                        start = start.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    continue
                if start < now.replace(microsecond=0) - __import__("datetime").timedelta(hours=2):
                    continue
                if start > now + __import__("datetime").timedelta(hours=horizon_hours):
                    continue
                last_detail = None
                try:
                    last_detail = datetime.fromisoformat(
                        str(record.get("detailsFetchedAt") or "").replace("Z", "+00:00")
                    )
                    if last_detail.tzinfo is None:
                        last_detail = last_detail.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    pass
                # Recheck near-term matches every 15 minutes, even after an
                # initial lineup response, because official starters and
                # availability can change close to tip-off.
                if last_detail and last_detail >= now - __import__("datetime").timedelta(minutes=15):
                    continue
                selected.append((start, record))
            selected.sort(key=lambda item: item[0])
            selected = [record for _start, record in selected[:max_events]]
            if not selected:
                return {"checked": 0, "updated": 0, "lineups": 0, "absence_rows": 0}
            semaphore = asyncio.Semaphore(10)
            async def enrich(record):
                async with semaphore:
                    event_id = str(record.get("matchId") or record.get("id") or "")
                    if not event_id:
                        return False
                    try:
                        lineup_data, missing_data = await asyncio.gather(
                            asyncio.wait_for(self._graphql("dlie2", event_id), timeout=9),
                            asyncio.wait_for(self._graphql("dmpe2", event_id), timeout=9),
                            return_exceptions=True,
                        )
                        record.setdefault("detailsStatus", {})
                        changed = False
                        if not isinstance(lineup_data, Exception):
                            lineups = self._lineups_from_graphql(lineup_data)
                            if lineups:
                                record["lineups"] = lineups
                                record["detailsStatus"]["lineups"] = "ok"
                                changed = True
                            else:
                                record["detailsStatus"]["lineups"] = "unavailable"
                        else:
                            record["detailsStatus"]["lineups"] = "error"
                        if not isinstance(missing_data, Exception):
                            missing = self._missing_from_graphql(missing_data)
                            if any(missing.values()):
                                record["missingPlayers"] = missing
                                changed = True
                            record["detailsStatus"]["missingPlayers"] = "ok"
                        else:
                            record["detailsStatus"]["missingPlayers"] = "error"
                        record["detailsFetchedAt"] = datetime.now(timezone.utc).isoformat()
                        return changed
                    except Exception as exc:
                        logger.debug("Near-term Flashscore lineup refresh failed for %s: %s", event_id, str(exc)[:120])
                        return False
            results = await asyncio.gather(*(enrich(record) for record in selected))
            updated = sum(1 for value in results if value)
            if selected:
                fetched_at = meta.get("fetched_at") or datetime.now(timezone.utc).isoformat()
                encoded = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
                async with aiosqlite.connect(self.database_path, timeout=30) as db:
                    await db.execute("PRAGMA busy_timeout=30000")
                    await db.execute(
                        """INSERT INTO flashscore_basketball_snapshot
                        (snapshot_key,payload,fetched_at,item_count) VALUES ('latest',?,?,?)
                        ON CONFLICT(snapshot_key) DO UPDATE SET payload=excluded.payload,
                        item_count=excluded.item_count""",
                        (encoded, fetched_at, len(records)),
                    )
                    await db.commit()
            lineup_count = sum(1 for record in selected if self._has_lineup_data(record))
            absence_count = sum(
                len(record.get("missingPlayers", {}).get(side, []))
                for record in selected
                for side in ("home", "away")
                if isinstance(record.get("missingPlayers"), dict)
            )
            result = {
                "checked": len(selected), "updated": updated,
                "lineups": lineup_count, "absence_rows": absence_count,
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }
            logger.info(
                "Near-term Flashscore lineup refresh: checked %s matches; updated %s; lineups %s; absence rows %s.",
                result["checked"], result["updated"], result["lineups"], result["absence_rows"],
            )
            return result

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

    @staticmethod
    def lineup_players(lineups: dict | None, side: str) -> list[dict]:
        """Flatten Flashscore lineup groups into player rows for injury matching."""
        if not isinstance(lineups, dict) or side not in {"home", "away"}:
            return []
        side_data = lineups.get(side)
        if isinstance(side_data, list):
            containers = [side_data]
        elif isinstance(side_data, dict):
            containers = [
                side_data.get("players"), side_data.get("lineup"),
                side_data.get("starters"), side_data.get("substitutes"),
            ]
            for group in side_data.get("groups") or []:
                if isinstance(group, dict):
                    containers.append(group.get("players"))
        else:
            return []
        output = []
        seen = set()
        for container in containers:
            if not isinstance(container, list):
                continue
            for item in container:
                if not isinstance(item, dict):
                    continue
                player = item.get("player") if isinstance(item.get("player"), dict) else item
                name = str(
                    player.get("name") or player.get("listName")
                    or player.get("playerName") or player.get("title") or ""
                ).strip()
                if not name:
                    continue
                identity = str(player.get("id") or name.casefold())
                if identity in seen:
                    continue
                seen.add(identity)
                output.append(player)
        return output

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
