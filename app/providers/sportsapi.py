import asyncio
from datetime import datetime
from typing import Any
import httpx

BASE_URL = "https://api.sportsapi.app/v2"

class SportsAPIError(RuntimeError):
    pass

class SportsAPI:
    def __init__(self, api_key: str, concurrency: int = 5):
        self.client = httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=httpx.Timeout(25.0, connect=10.0),
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        )
        self.semaphore = asyncio.Semaphore(concurrency)

    async def close(self):
        await self.client.aclose()

    async def _get(self, path: str, params: dict | None = None) -> dict[str, Any]:
        async with self.semaphore:
            try:
                response = await self.client.get(path, params=params)
            except httpx.HTTPError as exc:
                raise SportsAPIError(f"Network error: {exc}") from exc
        if response.status_code == 401:
            raise SportsAPIError("API key rejected (401). Check SPORTSAPI_API_KEY.")
        if response.status_code == 403:
            raise SportsAPIError("Endpoint/plan access denied (403). Check your SportsAPI plan.")
        if response.status_code == 429:
            raise SportsAPIError(f"Rate limit/quota reached (429), Retry-After={response.headers.get('Retry-After', '?')}.")
        if not response.is_success:
            try:
                detail = response.json().get("error", {}).get("message", response.text[:250])
            except Exception:
                detail = response.text[:250]
            raise SportsAPIError(f"HTTP {response.status_code}: {detail}")
        payload = response.json()
        if not isinstance(payload, dict) or "data" not in payload:
            raise SportsAPIError("Unexpected response: missing data field.")
        return payload

    async def get_basketball_fixtures(self, local_date: str, timezone_name: str, max_pages: int):
        fixtures, cursor, pages, complete = [], None, 0, True
        while pages < max_pages:
            params = {"date": local_date, "sport": "basketball", "tz": timezone_name}
            if cursor:
                params["cursor"] = cursor
            payload = await self._get("/fixtures", params)
            fixtures.extend(x for x in (payload.get("data") or []) if isinstance(x, dict))
            meta = payload.get("meta") or {}
            pages += 1
            if meta.get("complete") is False:
                complete = False
            cursor = meta.get("nextCursor")
            if not cursor:
                break
        if cursor:
            complete = False
        return fixtures, {"pages": pages, "complete": complete}

    async def get_league_injuries(self, league_id: int):
        payload = await self._get(f"/leagues/{league_id}/injuries")
        return payload.get("data") or []

    async def get_injuries_for_fixtures(self, fixtures: list[dict]):
        leagues = {}
        for fixture in fixtures:
            league = fixture.get("league") or {}
            if league.get("id") is not None:
                leagues[int(league["id"])] = league

        sem = asyncio.Semaphore(self.semaphore._value)
        rows, errors = [], []

        async def fetch(lid, league):
            async with sem:
                try:
                    items = await self.get_league_injuries(lid)
                    for item in items:
                        if isinstance(item, dict):
                            item["_league_id"] = lid
                            item["_league_name"] = league.get("name", f"League {lid}")
                            rows.append(item)
                except Exception as exc:
                    errors.append((lid, str(exc)))

        await asyncio.gather(*(fetch(lid, league) for lid, league in leagues.items()))
        return rows, len(leagues), errors
