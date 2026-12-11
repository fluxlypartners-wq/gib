import unittest

from app.providers.injury_sources import SOURCES, BasketballInjurySources


class OfficialLeagueInjurySourceTests(unittest.IsolatedAsyncioTestCase):
    def test_official_league_sources_are_registered(self):
        expected = {
            "nba_official", "g_league_official", "eurocup_official",
            "ncaa_women_official", "acb_official",
            "nbl_official",
            "lba_official",
            "euroleague_official",
            "plk_poland_official",
            "estlatbl_official",
            "fpb_portugal_official",
        }
        self.assertTrue(expected.issubset(SOURCES))
        for name in expected:
            self.assertTrue(SOURCES[name].startswith("https://"))

    def test_worldwide_official_registry_covers_multiple_regions(self):
        required = {
            "feb_spain_official", "kls_serbia_official", "basketball_sweden_official",
            "cba_china_official", "iblj_indonesia_official", "wnbl_australia_official",
            "vba_vietnam_official", "wkbl_korea_official", "lnb_argentina_official",
            "spb_venezuela_official", "lub_uruguay_official", "cebl_canada_official",
            "bal_africa_official", "fiba_asia_official", "fiba_africa_official",
        }
        self.assertTrue(required.issubset(SOURCES))
        official = [name for name in SOURCES if name.endswith("_official")]
        self.assertGreaterEqual(len(official), 60)

    def test_official_sources_are_classified_separately_from_media(self):
        sources = BasketballInjurySources("/tmp/unused-injury-sources.sqlite3")
        self.assertEqual(sources._status["acb_official"]["source_type"], "official_league")
        self.assertEqual(sources._status["basketnews"]["source_type"], "independent_media")
        self.assertEqual(sources._status["nba_official"]["source_type"], "official_league")
        self.assertIn("eurohoops", sources._status)
        self.assertIn("sportando", sources._status)

    def test_injury_article_parser_keeps_report_text_and_metadata(self):
        article = BasketballInjurySources._parse(
            "https://www.nba.com/players/injury-report",
            '<html><head><title>NBA Injury Report</title>'
            '<meta name="description" content="Official player availability"></head>'
            '<body><h1>Player Injury Report</h1><p>Player status: Out</p></body></html>',
        )
        self.assertEqual(article["title"], "NBA Injury Report")
        self.assertIn("Official player availability", article["description"])
        self.assertIn("Player status: Out", article["content_text"])

    def test_localized_status_detection_covers_major_european_languages(self):
        spanish = BasketballInjurySources._status_near_player(
            "El entrenador confirmó que Luka Doncic está lesionado y no jugará esta noche.",
            "Luka Doncic",
        )
        italian = BasketballInjurySources._status_near_player(
            "Il club comunica che Marco Rossi è indisponibile per infortunio.",
            "Marco Rossi",
        )
        german = BasketballInjurySources._status_near_player(
            "Franz Wagner fehlt verletzt im nächsten Spiel.",
            "Franz Wagner",
        )
        italian_absent = BasketballInjurySources._status_near_player(
            "Il club ha comunicato che Mario Rossi è tra gli assenti per infortunio.",
            "Mario Rossi",
        )
        self.assertEqual(spanish[0], "Out")
        self.assertEqual(italian[0], "Out")
        self.assertEqual(italian_absent[0], "Out")
        self.assertEqual(german[0], "Out")

    def test_nba_pdf_parser_preserves_team_player_status_and_reason(self):
        sample = """
        Injury Report: 12/10/2026 07:00 ET
        CHI@ORL
        Chicago Bulls
        Giddey, Josh
        Probable
        Injury/Illness - Right Hamstring Tightness
        Orlando Magic
        Banchero, Paolo
        Out
        Injury/Illness - Right High Ankle Sprain
        """
        rows = BasketballInjurySources._parse_nba_pdf_text(sample, "2026-12-10")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["player"], "Josh Giddey")
        self.assertEqual(rows[0]["team"], "Chicago Bulls")
        self.assertEqual(rows[0]["status"], "Probable")
        self.assertIn("Hamstring", rows[0]["reason"])
        self.assertEqual(rows[1]["player"], "Paolo Banchero")
        self.assertEqual(rows[1]["status"], "Out")

    async def test_official_article_extracts_only_exact_player_team_and_status(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            database_path = str(Path(directory) / "injuries.sqlite3")
            provider = BasketballInjurySources(database_path)
            await provider.init()
            now = "2026-12-11T12:00:00+00:00"
            async with __import__("aiosqlite").connect(database_path) as db:
                await db.execute("""
                    INSERT INTO injury_source_articles
                    (url_hash, source, url, title, description, published_at, fetched_at, content_text)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    "official-1", "nba_official",
                    "https://www.nba.com/players/injury-report",
                    "NBA Injury Report", "Player availability",
                    now, now,
                    "Boston Celtics injury report. Jayson Tatum is out with a left ankle injury.",
                ))
                await db.commit()
            rows = await provider.records_for_match_candidates([
                {"player": "Jayson Tatum", "team": "Boston Celtics", "league": "NBA"},
                {"player": "Jaylen Brown", "team": "Boston Celtics", "league": "NBA"},
                {"player": "Jayson Tatum", "team": "Miami Heat", "league": "NBA"},
            ])
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "Out")
            self.assertEqual(rows[0]["team"]["name"], "Boston Celtics")


if __name__ == "__main__":
    unittest.main()
