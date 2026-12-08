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

    def test_disabled_without_apify_token(self):
        provider = FlashscoreBasketballProvider("", "/tmp/unused-flashscore.sqlite3")
        self.assertFalse(provider.enabled)


if __name__ == "__main__":
    unittest.main()
