import unittest

from app.providers.injury_sources import SOURCES, BasketballInjurySources


class OfficialLeagueInjurySourceTests(unittest.TestCase):
    def test_official_league_sources_are_registered(self):
        expected = {
            "nba_official",
            "acb_official",
            "nbl_official",
            "lba_official",
            "euroleague_official",
        }
        self.assertTrue(expected.issubset(SOURCES))
        for name in expected:
            self.assertTrue(SOURCES[name].startswith("https://"))

    def test_official_sources_are_classified_separately_from_media(self):
        sources = BasketballInjurySources("/tmp/unused-injury-sources.sqlite3")
        self.assertEqual(sources._status["nba_official"]["source_type"], "official_league")
        self.assertEqual(sources._status["acb_official"]["source_type"], "official_league")
        self.assertEqual(sources._status["basketnews"]["source_type"], "independent_media")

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


if __name__ == "__main__":
    unittest.main()
