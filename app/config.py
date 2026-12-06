
import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    telegram_token: str
    telegram_chat_id: str | None
    telegram_user_chat_id: str | None
    sportsapi_key: str
    timezone_name: str
    poll_minutes: int
    max_fixture_pages: int
    request_concurrency: int
    database_path: str = "/data/injuries.db"

    @property
    def timezone(self):
        return ZoneInfo(self.timezone_name)


def load_settings() -> Settings:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    key = os.getenv("SPORTSAPI_API_KEY", "").strip()

    if not token:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN")

    if not key:
        raise RuntimeError("Missing SPORTSAPI_API_KEY")

    return Settings(
        telegram_token=token,
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip() or None,
        telegram_user_chat_id=os.getenv("TELEGRAM_USER_CHAT_ID", "").strip() or None,
        sportsapi_key=key,
        timezone_name=os.getenv("DISPLAY_TIMEZONE", "Europe/Warsaw"),
        poll_minutes=max(5, int(os.getenv("POLL_MINUTES", "30"))),
        max_fixture_pages=max(
            1, min(100, int(os.getenv("MAX_FIXTURE_PAGES", "100")))
        ),
        request_concurrency=max(
            1, min(10, int(os.getenv("REQUEST_CONCURRENCY", "5")))
        ),
    )
