import os
import unittest
from unittest.mock import patch

from app.config import load_settings


class SettingsTests(unittest.TestCase):
    def test_railway_environment_names_are_applied(self):
        env = {
            "TELEGRAM_BOT_TOKEN": "test:token",
            "TELEGRAM_ADMIN_ID": "123",
            "TELEGRAM_CHAT_ID": "-100123",
            "WEBAPP_URL": "https://example.test/",
            "SPORTSAPI_API_KEY": "test-key",
            "DISPLAY_TIMEZONE": "Europe/Warsaw",
            "MAX_FIXTURE_PAGES": "2",
            "REQUEST_CONCURRENCY": "2",
            "POLL_MINUTES": "7",
            "SESSION_DAYS": "9",
        }
        with patch.dict(os.environ, env, clear=True):
            settings = load_settings()
        self.assertEqual(settings.timezone, "Europe/Warsaw")
        self.assertEqual(settings.max_fixture_pages, 2)
        self.assertEqual(settings.request_concurrency, 2)
        self.assertEqual(settings.poll_minutes, 7)
        self.assertEqual(settings.session_days, 9)

    def test_telegram_webapp_url_must_use_https(self):
        env = {
            "TELEGRAM_BOT_TOKEN": "test:token",
            "TELEGRAM_ADMIN_ID": "123",
            "TELEGRAM_CHAT_ID": "-100123",
            "WEBAPP_URL": "http://example.test",
            "SPORTSAPI_API_KEY": "test-key",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "HTTPS URL"):
                load_settings()

    def test_invalid_timezone_fails_fast(self):
        env = {
            "TELEGRAM_BOT_TOKEN": "test:token",
            "TELEGRAM_ADMIN_ID": "123",
            "TELEGRAM_CHAT_ID": "-100123",
            "WEBAPP_URL": "https://example.test",
            "SPORTSAPI_API_KEY": "test-key",
            "DISPLAY_TIMEZONE": "Not/A_Timezone",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError):
                load_settings()

    def test_invalid_runtime_limits_fail_fast(self):
        env = {
            "TELEGRAM_BOT_TOKEN": "test:token",
            "TELEGRAM_ADMIN_ID": "123",
            "TELEGRAM_CHAT_ID": "-100123",
            "WEBAPP_URL": "https://example.test",
            "SPORTSAPI_API_KEY": "test-key",
            "MAX_FIXTURE_PAGES": "0",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(RuntimeError):
                load_settings()


if __name__ == "__main__":
    unittest.main()
