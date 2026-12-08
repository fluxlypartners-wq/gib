import asyncio
import json
import os
import tempfile
import unittest

from app.providers.flashscore import FlashscoreBasketballProvider


class FlashscoreBasketballProviderTests(unittest.TestCase):
    def test_normalizes_missing_players_from_home_away_groups(self):
        record = {
            "sport": "basketball",
            "competition": "EuroLeague",
            "competitionId": "77",
            "homeTeam": {"id": "1", "name": "Home Club"},
            "awayTeam": {"id": "2", "name": "Away Club"},
            "missingPlayers": {
                "home": [{"player": {"id": "10", "name": "Player One"}, "status": "Out", "reason": "knee"}],
                "away": [{"name": "Player Two", "status": "Questionable"}],
            },
        }
        rows = FlashscoreBasketballProvider._missing_rows(record)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["team"]["name"], "Home Club")
        self.assertEqual(rows[0]["player"]["name"], "Player One")
        self.assertEqual(rows[0]["_source"], "Flashscore")
        self.assertEqual(rows[1]["team"]["name"], "Away Club")


    def test_native_flashscore_fixture_normalization_uses_match_id(self):
        record = {
            "sport": "basketball",
            "matchId": "flash-123",
            "localDate": "2026-12-08",
            "localStartTime": "19:30",
            "status": "scheduled",
            "competition": {"id": "euro-1", "name": "EuroLeague"},
            "homeTeam": {"id": "h1", "name": "Home Club"},
            "awayTeam": {"id": "a1", "name": "Away Club"},
            "lineups": {"home": {"players": [{"name": "H1"}]}},
        }
        fixture = FlashscoreBasketballProvider.normalize_fixture(record)
        self.assertEqual(fixture["id"], "flash-123")
        self.assertEqual(fixture["league_id"], "euro-1")
        self.assertEqual(fixture["home"], "Home Club")
        self.assertEqual(fixture["away"], "Away Club")
        self.assertEqual(fixture["start_time"], "19:30")
        self.assertEqual(fixture["source"], "Flashscore")


    def test_normalizes_flat_lineup_rows_by_side(self):
        result = FlashscoreBasketballProvider._normalize_lineups([
            {"side": "home", "player": {"name": "Home Starter"}},
            {"side": "away", "player": {"name": "Away Starter"}},
        ])
        self.assertEqual(result["home"]["players"][0]["name"], "Home Starter")
        self.assertEqual(result["away"]["players"][0]["name"], "Away Starter")

    def test_snapshot_persists_across_provider_instances(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "injuries.sqlite3")
            async def scenario():
                provider = FlashscoreBasketballProvider("", path)
                await provider.init()
                async with __import__("aiosqlite").connect(path) as db:
                    await db.execute(
                        "INSERT INTO flashscore_basketball_snapshot(snapshot_key,payload,fetched_at,item_count) VALUES('latest',?,?,?)",
                        (json.dumps([{"matchId": "m1", "sport": "basketball"}]), "2026-12-08T00:00:00+00:00", 1),
                    )
                    await db.commit()
                second = FlashscoreBasketballProvider("", path)
                records, meta = await second.get_snapshot()
                self.assertEqual(records[0]["matchId"], "m1")
                self.assertEqual(meta["count"], 1)
            asyncio.run(scenario())

    def test_actor_input_matches_apify_schema(self):
        provider = FlashscoreBasketballProvider("", "/tmp/unused-flashscore.sqlite3")
        actor_input = provider._build_actor_input()
        self.assertEqual(actor_input["sports"], ["basketball"])
        self.assertEqual(actor_input["days"], ["0", "1"])
        self.assertTrue(all(isinstance(day, str) for day in actor_input["days"]))
        self.assertTrue(actor_input["includeLineups"])
        self.assertTrue(actor_input["includeMissingPlayers"])


    def test_async_apify_run_fetches_dataset_without_token_in_url(self):
        class FakeResponse:
            def __init__(self, payload, status_code=200, text=""):
                self._payload = payload
                self.status_code = status_code
                self.text = text

            def json(self):
                return self._payload

        class FakeClient:
            def __init__(self):
                self.calls = []

            async def post(self, url, headers, json):
                self.calls.append(("POST", url, headers, json))
                return FakeResponse({"data": {"id": "run-1", "defaultDatasetId": "dataset-1"}})

            async def get(self, url, headers, params=None):
                self.calls.append(("GET", url, headers, params))
                if "/actor-runs/" in url:
                    return FakeResponse({"data": {"status": "SUCCEEDED", "defaultDatasetId": "dataset-1"}})
                return FakeResponse([{"sport": "basketball", "matchId": "m1"}])

        async def scenario():
            provider = FlashscoreBasketballProvider("private-token", "/tmp/unused-flashscore.sqlite3")
            client = FakeClient()
            rows = await provider._run_actor_and_fetch_items(client, provider._build_actor_input())
            self.assertEqual(rows[0]["matchId"], "m1")
            self.assertEqual(client.calls[0][0], "POST")
            self.assertNotIn("private-token", client.calls[0][1])
            self.assertEqual(client.calls[0][2]["Authorization"], "Bearer private-token")
            self.assertTrue(any("/datasets/dataset-1/items" in call[1] for call in client.calls))

        asyncio.run(scenario())


    def test_matches_team_names_across_punctuation_and_provider_fields(self):
        fixture = {"home": "Olimpia Milano", "away": "Real Madrid", "league": "EuroLeague"}
        record = {
            "sport": "basketball",
            "competition": "EuroLeague Men",
            "homeTeamName": "Olimpia-Milano",
            "awayTeam": {"name": "Real Madrid"},
            "missingPlayers": {"home": [{"playerName": "Test Player", "status": "Out", "teamId": "home-1"}]},
        }
        self.assertTrue(FlashscoreBasketballProvider._same_match(fixture, record))
        rows = FlashscoreBasketballProvider._missing_rows(record)
        self.assertEqual(rows[0]["player"]["name"], "Test Player")
        self.assertEqual(rows[0]["team"]["name"], "Olimpia-Milano")

    def test_disabled_without_apify_token(self):
        provider = FlashscoreBasketballProvider("", "/tmp/unused-flashscore.sqlite3")
        self.assertFalse(provider.enabled)


if __name__ == "__main__":
    unittest.main()
