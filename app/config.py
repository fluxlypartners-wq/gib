
import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()


def get_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name, str(default)).strip()

    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a valid integer.")

    return max(minimum, min(maximum, value))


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

    timezone_name = os.getenv(
        "DISPLAY_TIMEZONE",
        "Europe/Warsaw"
    ).strip()

    try:
        ZoneInfo(timezone_name)
    except Exception as exc:
        raise RuntimeError(
            f"Invalid DISPLAY_TIMEZONE: {timezone_name}"
        ) from exc

    return Settings(
        telegram_token=token,
        telegram_chat_id=(
            os.getenv("TELEGRAM_CHAT_ID", "").strip() or None
        ),
        telegram_user_chat_id=(
            os.getenv("TELEGRAM_USER_CHAT_ID", "").strip() or None
        ),
        sportsapi_key=key,
        timezone_name=timezone_name,

        # Default polling interval: 30 minutes.
        poll_minutes=get_int(
            "POLL_MINUTES", 30, 15, 1440
        ),

        # Limit pagination to prevent excessive API usage.
        max_fixture_pages=get_int(
            "MAX_FIXTURE_PAGES", 20, 1, 100
        ),

        # One request at a time for the Starter plan.
        request_concurrency=1,

        database_path=os.getenv(
            "DATABASE_PATH",
            "/data/injuries.db"
        ).strip(),
    )
