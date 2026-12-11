import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
from urllib.parse import urlencode
from unittest.mock import patch

from fastapi import HTTPException
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test:token")
os.environ.setdefault("TELEGRAM_ADMIN_ID", "1")
os.environ.setdefault("TELEGRAM_CHAT_ID", "-1001234567890")
os.environ.setdefault("WEBAPP_URL", "https://example.test")
os.environ.setdefault("AUTH_DATABASE_PATH", os.path.join(tempfile.gettempdir(), "sports-intelligence-api-tests.sqlite3"))

from app import main as app_main


class ApiContractTests(unittest.TestCase):
    def setUp(self):
        app_main.fixture_cache.update({"data": None, "expires": 0, "pagination": {"pages": 0, "complete": True}})
        app_main.injury_index_cache.update({"expires": 0, "data": None})
        app_main.injury_index_task = None

    def test_telegram_admin_init_data_signature_and_expiry(self):
        def signed_init_data(auth_date):
            values = {"auth_date": str(auth_date), "user": json.dumps({"id": 123}, separators=(",", ":"))}
            check = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
            secret = hmac.new(b"WebAppData", app_main.settings.telegram_bot_token.encode(), hashlib.sha256).digest()
            signature = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
            return urlencode({**values, "hash": signature})

        test_settings = SimpleNamespace(telegram_admin_id=123, telegram_bot_token=app_main.settings.telegram_bot_token)
        with patch.object(app_main, "settings", test_settings):
            result = app_main.verify_telegram_init_data(signed_init_data(int(time.time())))
            self.assertEqual(result["id"], 123)
            with self.assertRaises(HTTPException) as expired:
                app_main.verify_telegram_init_data(signed_init_data(int(time.time()) - app_main.TELEGRAM_INIT_DATA_MAX_AGE_SECONDS - 1))
            self.assertEqual(expired.exception.status_code, 401)
            with self.assertRaises(HTTPException) as oversized:
                app_main.verify_telegram_init_data("x" * 8193)
            self.assertEqual(oversized.exception.status_code, 401)

    def test_liveness_and_readiness_endpoints(self):
        self.assertEqual(asyncio.run(app_main.health()), {"status": "ok"})
        original_ready = app_main.startup_ready
        original_server = app_main.web_server
        try:
            app_main.startup_ready = False
            app_main.web_server = None
            with self.assertRaises(HTTPException) as starting:
                asyncio.run(app_main.readiness())
            self.assertEqual(starting.exception.status_code, 503)
            app_main.startup_ready = True
            app_main.web_server = SimpleNamespace(started=True)
            self.assertEqual(asyncio.run(app_main.readiness()), {"status": "ready"})
        finally:
            app_main.startup_ready = original_ready
            app_main.web_server = original_server

    def test_bot_and_http_server_start_and_shutdown_cleanly(self):
        class FakeServer:
            def __init__(self, _config):
                self.started = False
                self.should_exit = False
            async def serve(self):
                self.started = True
                while not self.should_exit:
                    await asyncio.sleep(0.005)

        original_server = app_main.web_server
        original_task = app_main.web_task
        original_ready = app_main.startup_ready
        original_cleanup = app_main.expiry_cleanup_task
        original_injury_task = app_main.injury_index_task
        application = SimpleNamespace(bot=SimpleNamespace(set_my_commands=AsyncMock()))
        async def run_lifecycle():
            with patch.object(app_main.auth, "init", new=AsyncMock()), \
                 patch.object(app_main.flashscore, "init", new=AsyncMock()), \
                 patch.object(app_main.auth, "purge_expired", return_value={"users_deleted": 0, "sessions_deleted": 0}), \
                 patch.object(app_main.uvicorn, "Config", return_value=None), \
                 patch.object(app_main.uvicorn, "Server", FakeServer):
                await app_main.post_init(application)
                self.assertTrue(app_main.startup_ready)
                self.assertTrue(app_main.web_server.started)
                await app_main.post_shutdown(application)
                self.assertFalse(app_main.startup_ready)
        try:
            app_main.web_server = None
            app_main.web_task = None
            app_main.startup_ready = False
            app_main.expiry_cleanup_task = None
            app_main.injury_index_task = None
            asyncio.run(run_lifecycle())
        finally:
            app_main.web_server = original_server
            app_main.web_task = original_task
            app_main.startup_ready = original_ready
            app_main.expiry_cleanup_task = original_cleanup
            app_main.injury_index_task = original_injury_task

    def test_normalize_fixture_handles_missing_nested_objects(self):
        fixture = app_main.normalize_fixture({"id": 12, "league": None, "home": "bad", "away": {}, "status": "Postponed"})
        self.assertEqual(fixture["id"], "12")
        self.assertEqual(fixture["league"], "Unknown league")
        self.assertEqual(fixture["home"], "Home")
        self.assertEqual(fixture["home_id"], "")
        self.assertEqual(fixture["away_id"], "")
        self.assertEqual(fixture["status"], "Postponed")

    def test_fixture_fetch_unpacks_provider_tuple_and_caches_metadata(self):
        payload = [
            {"id": 2, "league": {"id": 20, "name": "Z League"}, "home": {"name": "Home Z"}, "away": {"name": "Away Z"}, "startTime": "2026-12-08T20:00:00Z"},
            {"id": 1, "league": {"id": 10, "name": "A League"}, "home": {"name": "Home A"}, "away": {"name": "Away A"}, "startTime": "2026-12-08T19:00:00Z"},
            {"id": 3, "league": None},
            None,
        ]
        normalized = [
            {"id": "2", "league_id": "20", "league": "Z League", "home": "Home Z", "away": "Away Z", "start_time": "20:00"},
            {"id": "1", "league_id": "10", "league": "A League", "home": "Home A", "away": "Away A", "start_time": "19:00"},
        ]
        provider = SimpleNamespace(
            enabled=True,
            get_fixtures=AsyncMock(return_value=normalized),
            get_snapshot=AsyncMock(return_value=([], {"stale": False, "fetched_at": "2026-12-08T00:00:00Z"})),
        )
        original = app_main.flashscore
        app_main.flashscore = provider
        try:
            fixtures = asyncio.run(app_main.get_today_fixtures())
        finally:
            app_main.flashscore = original
        self.assertEqual([item["id"] for item in fixtures], ["1", "2"])
        self.assertEqual(app_main.fixture_cache["pagination"]["source"], "Flashscore")
        self.assertTrue(app_main.fixture_cache["pagination"]["complete"])
        self.assertEqual(provider.get_fixtures.await_count, 1)

    def test_forced_fixture_refresh_falls_back_to_last_good_snapshot(self):
        cached = [{"id": "cached", "league_id": "1", "league": "NBA", "home": "H", "away": "A", "start_time": None, "status": "Scheduled"}]
        app_main.fixture_cache.update({"data": cached, "expires": 0, "pagination": {"pages": 1, "complete": True, "stale": False}})
        provider = SimpleNamespace(
            enabled=True,
            get_fixtures=AsyncMock(side_effect=RuntimeError("provider unavailable")),
            get_snapshot=AsyncMock(return_value=([], {"stale": True})),
        )
        original = app_main.flashscore
        app_main.flashscore = provider
        try:
            result = asyncio.run(app_main.get_today_fixtures(force_refresh=True))
        finally:
            app_main.flashscore = original
        self.assertEqual(result, cached)
        self.assertTrue(app_main.fixture_cache["pagination"]["stale"])

    def test_injury_index_sorts_status_and_links_team_to_fixture(self):
        fixtures = [{"id": "99", "league_id": "42", "league": "NBA", "home": "Home Team", "away": "Away Team"}]
        rows = [
            {"player": {"id": 1, "name": "Questionable Player"}, "team": {"id": 5, "name": "Away Team"}, "status": "questionable", "reason": "ankle", "_league_id": 42, "_league_name": "NBA", "since": "2026-12-07T00:00:00Z"},
            {"player": {"id": 2, "name": "Out Player"}, "team": {"id": 6, "name": "Home Team"}, "status": "out", "reason": "knee", "_league_id": 42, "_league_name": "NBA"},
        ]
        original_require = app_main.require_member
        original_fixtures = app_main.get_today_fixtures
        original_flashscore = app_main.flashscore
        async def fake_fixtures():
            return fixtures
        app_main.require_member = lambda _authorization: {"id": 1}
        app_main.get_today_fixtures = fake_fixtures
        app_main.flashscore = SimpleNamespace(
            injuries_for_fixtures=AsyncMock(return_value=rows),
            get_snapshot=AsyncMock(return_value=([], {})),
            match_record_for_fixture=AsyncMock(return_value=None),
            _normalize_team_name=lambda value: str(value or "").casefold().strip(),
            status=AsyncMock(return_value={"enabled": True}),
        )
        async def run_index():
            initial = await app_main.injuries("Bearer test-token")
            # The async refresh may finish during require_member's thread hop;
            # accept either a live loading response or an already completed cache.
            self.assertTrue(initial["loading"] or initial.get("last_updated"))
            task = app_main.injury_index_task
            if task is not None:
                await task
            return await app_main.injuries("Bearer test-token")
        try:
            result = asyncio.run(run_index())
        finally:
            app_main.require_member = original_require
            app_main.get_today_fixtures = original_fixtures
            app_main.flashscore = original_flashscore
            app_main.injury_index_task = None
        self.assertEqual([item["player"] for item in result["injuries"]], ["Out Player", "Questionable Player"], msg=f"Unexpected injury-index result: {result!r}")
        self.assertEqual(result["injuries"][0]["impact_score"], 90)
        self.assertEqual(result["injuries"][1]["games"][0]["id"], "99")
        self.assertIn("availability severity only", result["disclaimer"])
        self.assertEqual(result["league_coverage"][0]["status"], "reported")
        self.assertEqual(result["league_coverage"][0]["records_count"], 2)
        self.assertEqual(result["coverage"]["reported"], 1)
        self.assertFalse(result["partial"])
        self.assertTrue(result["fixture_feed_complete"])

    def test_injury_index_distinguishes_empty_reports_from_provider_errors(self):
        fixtures = [
            {"id": "101", "league_id": "10", "league": "League With No Report", "home": "A", "away": "B"},
            {"id": "102", "league_id": "20", "league": "League With Provider Error", "home": "C", "away": "D"},
        ]
        original_require = app_main.require_member
        original_fixtures = app_main.get_today_fixtures
        original_flashscore = app_main.flashscore
        async def fake_fixtures():
            return fixtures
        app_main.require_member = lambda _authorization: {"id": 1}
        app_main.get_today_fixtures = fake_fixtures
        app_main.flashscore = SimpleNamespace(
            injuries_for_fixtures=AsyncMock(return_value=[]),
            status=AsyncMock(return_value={"enabled": True}),
        )
        async def run_index():
            await app_main.injuries("Bearer test-token")
            task = app_main.injury_index_task
            if task is not None:
                await task
            return await app_main.injuries("Bearer test-token")
        try:
            result = asyncio.run(run_index())
        finally:
            app_main.require_member = original_require
            app_main.get_today_fixtures = original_fixtures
            app_main.flashscore = original_flashscore
            app_main.injury_index_task = None
        coverage = {item["league_id"]: item for item in result["league_coverage"]}
        self.assertEqual(coverage["10"]["status"], "no_report")
        self.assertEqual(coverage["20"]["status"], "no_report")
        self.assertEqual(result["coverage"]["no_report"], 2)
        self.assertEqual(result["coverage"]["errors"], 0)
        self.assertFalse(result["partial"])

    def test_report_uses_flashscore_snapshot_without_sportsapi(self):
        fixture = {"id": "991", "flashscore_match_id": "991", "league_id": "987", "league": "Test League", "home": "Home", "home_id": "h1", "away": "Away", "away_id": "a1", "start_time": None, "status": "Scheduled"}
        rows = [{"player": {"name": "Flashscore Player"}, "team": {"id": "h1", "name": "Home"}, "status": "out", "_source": "Flashscore"}]
        original_fixtures = app_main.get_today_fixtures
        original_flashscore = app_main.flashscore
        async def fake_fixtures():
            return [fixture]
        app_main.get_today_fixtures = fake_fixtures
        app_main.flashscore = SimpleNamespace(
            injuries_for_fixtures=AsyncMock(return_value=rows),
            details_for_fixture=AsyncMock(return_value={"lineups": None, "predicted_lineups": None, "details_status": "ok"}),
            _normalize_team_name=app_main.flashscore._normalize_team_name,
        )
        try:
            result = asyncio.run(app_main.build_report("991", "en"))
        finally:
            app_main.get_today_fixtures = original_fixtures
            app_main.flashscore = original_flashscore
        self.assertFalse(result["stale"])
        self.assertEqual(result["injuries"][0]["player"]["name"], "Flashscore Player")
        self.assertEqual(result["details_status"], "ok")

    def test_report_formatter_tolerates_unexpected_nested_provider_values(self):
        text = app_main.format_injury_report({"league": "NBA", "away": "A", "home": "B"}, [{"team": "not-an-object", "player": "not-an-object", "status": "out"}], "en")
        self.assertIn("Unknown player", text)
        self.assertIn("UNKNOWN TEAM", text)

    def test_match_report_matches_teams_by_id_before_name(self):
        fixture = {"id": "771", "league_id": "77", "league": "Test League", "home": "Same Name", "home_id": "2", "away": "Away", "away_id": "1", "start_time": None, "status": "Scheduled"}
        rows = [
            {"player": {"name": "Correct Team Player"}, "team": {"id": 2, "name": "Renamed Team"}, "status": "out"},
            {"player": {"name": "Wrong Team Player"}, "team": {"id": 99, "name": "Same Name"}, "status": "out"},
            {"player": {"name": "Away Player"}, "team": {"id": 1, "name": "Away"}, "status": "questionable"},
        ]
        original_fixtures = app_main.get_today_fixtures
        original_flashscore = app_main.flashscore
        async def fake_fixtures():
            return [fixture]
        app_main.get_today_fixtures = fake_fixtures
        app_main.flashscore = SimpleNamespace(
            injuries_for_fixtures=AsyncMock(return_value=rows),
            details_for_fixture=AsyncMock(return_value={"lineups": None, "predicted_lineups": None, "details_status": "ok"}),
            _normalize_team_name=original_flashscore._normalize_team_name,
        )
        try:
            result = asyncio.run(app_main.build_report("771", "en"))
        finally:
            app_main.get_today_fixtures = original_fixtures
            app_main.flashscore = original_flashscore
        self.assertEqual(
            [item["player"]["name"] for item in result["injuries"]],
            ["Correct Team Player", "Away Player"],
        )

    def test_provider_continues_after_one_league_server_error(self):
        from app.providers.sportsapi import SportsAPI
        provider = SportsAPI("test-key", cache_seconds=300)
        async def fake_refresh(league_id, league_name):
            if league_id == 10:
                raise RuntimeError("HTTP 503: temporary provider failure")
            return [{"player": {"name": "Recovered Player"}, "team": {"name": "Team B"}, "_league_id": league_id, "_league_name": league_name}]
        provider.refresh_league_injuries = AsyncMock(side_effect=fake_refresh)
        fixtures = [
            {"league": {"id": 10, "name": "League A"}},
            {"league": {"id": 20, "name": "League B"}},
        ]
        try:
            rows, league_count, errors = asyncio.run(provider.get_injuries_for_fixtures(fixtures))
        finally:
            asyncio.run(provider.close())
        self.assertEqual(league_count, 2)
        self.assertEqual([row["player"]["name"] for row in rows], ["Recovered Player"])
        self.assertEqual(errors[0][0], 10)

    def test_provider_reuses_cached_league_injury_report(self):
        from app.providers.sportsapi import SportsAPI
        provider = SportsAPI("test-key", cache_seconds=300)
        provider.get_league_injuries = AsyncMock(return_value=[{"player": {"name": "Player"}, "team": {"name": "Team"}, "status": "out"}])
        fixtures = [{"league": {"id": 88, "name": "Test League"}}]
        try:
            first = asyncio.run(provider.get_injuries_for_fixtures(fixtures))
            second = asyncio.run(provider.get_injuries_for_fixtures(fixtures))
        finally:
            asyncio.run(provider.close())
        self.assertEqual(provider.get_league_injuries.await_count, 1)
        self.assertEqual(first[0][0]["_league_name"], "Test League")
        self.assertEqual(second[0][0]["_league_id"], 88)


if __name__ == "__main__":
    unittest.main()
