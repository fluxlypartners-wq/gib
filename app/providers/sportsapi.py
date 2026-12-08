
import asyncio
import email.utils
import json
import sqlite3
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

import httpx

BASE_URL = "https://api.sportsapi.app/v2"

# Keep below the Starter limit of 20 requests/minute.
MIN_REQUEST_INTERVAL = 3.1
MAX_RETRIES = 3


class SportsAPIError(RuntimeError):
    pass


class SportsAPI:
    def __init__(self, api_key: str, concurrency: int = 1, cache_seconds: int = 300, database_path: str | None = None):
        self.client = httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=httpx.Timeout(30.0, connect=10.0),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
            },
        )

        self.semaphore = asyncio.Semaphore(max(1, concurrency))
        self.request_lock = asyncio.Lock()
        self.next_request_at = 0.0
        self.cache_seconds = max(30, int(cache_seconds))
        self.injury_cache: dict[int, tuple[float, list[dict]]] = {}
        self.injury_cache_lock = asyncio.Lock()
        self.injury_database_path = database_path
        if self.injury_database_path:
            self._init_injury_database()

    def _init_injury_database(self):
        path = Path(self.injury_database_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS league_injuries (
                    league_id INTEGER PRIMARY KEY,
                    league_name TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                )
            """)
            connection.commit()

        # Restore the last known payloads after a Railway restart. Freshness
        # is evaluated separately so stale data can still be shown immediately.
        with sqlite3.connect(path) as connection:
            records = connection.execute(
                "SELECT league_id, league_name, payload, fetched_at FROM league_injuries"
            ).fetchall()
        now = time.time()
        for league_id, league_name, payload, fetched_at in records:
            try:
                items = json.loads(payload)
                if not isinstance(items, list):
                    continue
                self.injury_cache[int(league_id)] = (
                    time.monotonic() + max(0, self.cache_seconds - (now - float(fetched_at))),
                    [{**item, "_league_id": int(league_id), "_league_name": league_name} for item in items if isinstance(item, dict)]
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                continue

    def _persist_league_injuries(self, league_id: int, league_name: str, items: list[dict]):
        if not self.injury_database_path:
            return
        with sqlite3.connect(self.injury_database_path) as connection:
            connection.execute(
                """INSERT INTO league_injuries(league_id, league_name, payload, fetched_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(league_id) DO UPDATE SET
                     league_name=excluded.league_name,
                     payload=excluded.payload,
                     fetched_at=excluded.fetched_at""",
                (int(league_id), str(league_name), json.dumps(items, ensure_ascii=False), time.time())
            )
            connection.commit()

    def get_cached_league_injuries(self, league_id: int):
        cached = self.injury_cache.get(int(league_id))
        if cached:
            return [dict(item) for item in cached[1]], cached[0] > time.monotonic()
        return None, False

    async def refresh_league_injuries(self, league_id: int, league_name: str = ""):
        async with self.injury_cache_lock:
            cached = self.injury_cache.get(int(league_id))
            if cached and cached[0] > time.monotonic():
                return [dict(item) for item in cached[1]]
            items = await self.get_league_injuries(int(league_id))
            safe_items = [
                {**item, "_league_id": int(league_id), "_league_name": league_name or f"League {league_id}"}
                for item in items if isinstance(item, dict)
            ]
            self.injury_cache[int(league_id)] = (time.monotonic() + self.cache_seconds, safe_items)
            await asyncio.to_thread(self._persist_league_injuries, int(league_id), league_name or f"League {league_id}", safe_items)
            return [dict(item) for item in safe_items]

    async def close(self):
        await self.client.aclose()

    def _retry_delay(self, response: httpx.Response) -> float:
        value = response.headers.get("Retry-After")

        if value:
            try:
                return max(1.0, float(value))
            except ValueError:
                try:
                    retry_date = email.utils.parsedate_to_datetime(value)
                    if retry_date.tzinfo is None:
                        retry_date = retry_date.replace(tzinfo=timezone.utc)
                    return max(
                        1.0,
                        (retry_date - datetime.now(timezone.utc)).total_seconds()
                    )
                except Exception:
                    pass

        return 30.0

    async def _get(
        self,
        path: str,
        params: dict | None = None
    ) -> dict[str, Any]:

        async with self.semaphore:
            async with self.request_lock:

                for attempt in range(MAX_RETRIES + 1):

                    # Enforce a minimum interval between all requests.
                    wait = self.next_request_at - time.monotonic()

                    if wait > 0:
                        await asyncio.sleep(wait)

                    self.next_request_at = (
                        time.monotonic() + MIN_REQUEST_INTERVAL
                    )

                    try:
                        response = await self.client.get(
                            path,
                            params=params
                        )

                    except httpx.HTTPError as exc:
                        if attempt >= MAX_RETRIES:
                            raise SportsAPIError(
                                f"Network error after retries: {exc}"
                            ) from exc

                        await asyncio.sleep(2 ** attempt)
                        continue

                    if response.status_code == 401:
                        raise SportsAPIError(
                            "API key rejected (401). "
                            "Check SPORTSAPI_API_KEY."
                        )

                    if response.status_code == 403:
                        raise SportsAPIError(
                            "Endpoint/plan access denied (403). "
                            "Check your SportsAPI subscription."
                        )

                    if response.status_code == 429:
                        body = response.text[:1000].lower()

                        quota_terms = (
                            "quota exceeded",
                            "monthly quota",
                            "monthly limit",
                            "credits exhausted",
                            "insufficient credits",
                        )

                        if any(term in body for term in quota_terms):
                            raise SportsAPIError(
                                "Monthly API quota exhausted (429). "
                                "Check your SportsAPI usage."
                            )

                        if attempt >= MAX_RETRIES:
                            raise SportsAPIError(
                                "Rate limit (429) persists after retries. "
                                f"Retry-After="
                                f"{response.headers.get('Retry-After', '?')}"
                            )

                        delay = self._retry_delay(response)

                        print(
                            f"SportsAPI rate limit. "
                            f"Waiting {delay:.1f} seconds."
                        )

                        await asyncio.sleep(delay)
                        continue

                    if response.status_code in (500, 502, 503, 504):
                        if attempt >= MAX_RETRIES:
                            raise SportsAPIError(
                                f"SportsAPI server error "
                                f"({response.status_code}) after retries."
                            )

                        await asyncio.sleep(2 ** (attempt + 1))
                        continue

                    if not response.is_success:
                        try:
                            detail = response.json().get(
                                "error", {}
                            ).get("message", response.text[:250])
                        except Exception:
                            detail = response.text[:250]

                        raise SportsAPIError(
                            f"HTTP {response.status_code}: {detail}"
                        )

                    try:
                        payload = response.json()
                    except ValueError as exc:
                        raise SportsAPIError(
                            "SportsAPI returned invalid JSON."
                        ) from exc

                    if not isinstance(payload, dict) or "data" not in payload:
                        raise SportsAPIError(
                            "Unexpected response: missing data field."
                        )

                    return payload

                raise SportsAPIError("Request failed unexpectedly.")

    async def get_basketball_fixtures(
        self,
        local_date: str,
        timezone_name: str,
        max_pages: int
    ):
        fixtures = []
        cursor = None
        pages = 0
        complete = True

        while pages < max_pages:
            params = {
                "date": local_date,
                "sport": "basketball",
                "tz": timezone_name,
            }

            if cursor:
                params["cursor"] = cursor

            payload = await self._get("/fixtures/summary", params)

            data = payload.get("data") or []
            if not isinstance(data, list):
                raise SportsAPIError("Unexpected fixtures response: data must be a list.")
            fixtures.extend(item for item in data if isinstance(item, dict))

            meta = payload.get("meta") or {}
            if not isinstance(meta, dict):
                meta = {}

            pages += 1

            if meta.get("complete") is False:
                complete = False

            cursor = meta.get("nextCursor")

            if not cursor:
                break

        if cursor:
            complete = False

        return fixtures, {
            "pages": pages,
            "complete": complete,
        }

    async def get_league_injuries(self, league_id: int):
        payload = await self._get(
            f"/leagues/{league_id}/injuries"
        )

        data = payload.get("data") or []

        if not isinstance(data, list):
            raise SportsAPIError(
                f"Unexpected injury response for league {league_id}."
            )

        return data

    async def get_injuries_for_fixtures(
        self,
        fixtures: list[dict]
    ):
        leagues = {}
        for fixture in fixtures:
            if not isinstance(fixture, dict):
                continue
            league = fixture.get("league")
            if not isinstance(league, dict) or league.get("id") is None:
                continue
            try:
                league_id = int(league["id"])
            except (TypeError, ValueError):
                continue
            leagues[league_id] = league

        rows = []
        errors = []
        # Refresh one league at a time, releasing the lock between leagues.
        # This lets a selected-match request use the same queue and reuse
        # its league cache without waiting for the entire index batch.
        league_items = list(leagues.items())
        for index, (league_id, league) in enumerate(league_items):
            try:
                items = await self.refresh_league_injuries(
                    league_id,
                    league.get("name") or f"League {league_id}",
                )
                rows.extend(dict(item) for item in items if isinstance(item, dict))
            except Exception as exc:
                message = str(exc)
                errors.append((league_id, message))
                # Keep the last known report visible if a refresh fails.
                # The coverage status remains an error, so stale data is
                # never presented as a fresh provider confirmation.
                cached_items, _cache_fresh = self.get_cached_league_injuries(league_id)
                if cached_items:
                    rows.extend(dict(item) for item in cached_items if isinstance(item, dict))
                # A monthly quota exhaustion is account-wide: do not spend
                # more requests. Mark every remaining league as unqueried,
                # never as an empty injury report.
                if "Monthly API quota exhausted" in message:
                    for pending_id, _pending_league in league_items[index + 1:]:
                        errors.append((pending_id, "Skipped: monthly API quota exhausted before this league was checked."))
                    break
                if "API key rejected" in message or "Endpoint/plan access denied" in message:
                    for pending_id, _pending_league in league_items[index + 1:]:
                        errors.append((pending_id, "Skipped: account-level API authentication or plan access failure."))
                    break
                # A persistent transient rate limit should pause this batch,
                # but it must not make later leagues look like successful
                # empty reports.
                if "Rate limit (429)" in message:
                    for pending_id, _pending_league in league_items[index + 1:]:
                        errors.append((pending_id, "Skipped: provider rate limit prevented this league from being checked."))
                    break

        return rows, len(leagues), errors
