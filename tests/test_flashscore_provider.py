import asyncio
import json
import os
import tempfile
import unittest

from app.providers.flashscore import FlashscoreBasketballProvider


class FlashscoreBasketballProviderTests(unittest.TestCase):
    def test_extracts_players_from_all_flashscore_lineup_groups(self):
        lineups = {
            "home": {
                "formation": None,
                "groups": [
                    {"name": "Starting Five", "players": [
                        {"id": "p1", "name": "Home Starter"},
                    ]},
                    {"name": "Bench", "players": [
                        {"id": "p2", "listName": "Home Reserve"},
                    ]},
                ],
            },
            "away": {
                "players": [{"id": "p3", "name": "Away Starter"}],
            },
        }
        home = FlashscoreBasketballProvider.lineup_players(lineups, "home")
        away = FlashscoreBasketballProvider.lineup_players(lineups, "away")
        self.assertEqual([p.get("name") or p.get("listName") for p in home],
                         ["Home Starter", "Home Reserve"])
        self.assertEqual([p["name"] for p in away], ["Away Starter"])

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

    def test_native_feed_parser_reads_match_rows(self):
        rows = FlashscoreBasketballProvider._records(
            "ZA÷USA: NBA¬ZE÷nba~AA÷game-1¬AB÷1¬AC÷1¬AD÷1796844600¬"
            "AE÷Boston Celtics¬AF÷Miami Heat¬PX÷home-1¬PY÷away-1¬AG÷0¬AH÷0~"
        )
        self.assertEqual(len(rows), 2)
        record = FlashscoreBasketballProvider._fixture_record(
            rows[1], rows[0], "Europe/Warsaw"
        )
        self.assertEqual(record["matchId"], "game-1")
        self.assertEqual(record["homeTeam"]["name"], "Boston Celtics")
        self.assertEqual(record["awayTeam"]["name"], "Miami Heat")
        self.assertEqual(record["competition"]["name"], "NBA")

    def test_direct_provider_is_enabled_without_external_token(self):
        provider = FlashscoreBasketballProvider("", "/tmp/unused-flashscore.sqlite3")
        self.assertTrue(provider.enabled)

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

    def test_direct_provider_is_enabled_without_apify_token(self):
        provider = FlashscoreBasketballProvider("", "/tmp/unused-flashscore.sqlite3")
        self.assertTrue(provider.enabled)


if __name__ == "__main__":
    unittest.main()
