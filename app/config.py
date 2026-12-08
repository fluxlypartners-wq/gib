import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _int_setting(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"{name} must be an integer.") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}.")
    return value


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    telegram_admin_id: int
    telegram_chat_id: str
    webapp_url: str
    sportsapi_api_key: str
    apify_api_token: str
    auth_database_path: str
    timezone: str
    session_days: int
    contact_username: str
    max_fixture_pages: int
    request_concurrency: int
    poll_minutes: int


def load_settings() -> Settings:
    required = [
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_ADMIN_ID",
        "TELEGRAM_CHAT_ID",
        "WEBAPP_URL",
        "SPORTSAPI_API_KEY",
    ]
    missing = [key for key in required if not os.getenv(key)]
    if missing:
        raise RuntimeError("Missing environment variables: " + ", ".join(missing))

    try:
        admin_id = int(os.environ["TELEGRAM_ADMIN_ID"])
    except ValueError as exc:
        raise RuntimeError("TELEGRAM_ADMIN_ID must be an integer.") from exc

    contact = os.getenv("CONTACT_USERNAME", "@YourContact").strip()
    if contact and not contact.startswith("@"):
        contact = "@" + contact
    webapp_url = os.environ["WEBAPP_URL"].strip().rstrip("/")
    if not webapp_url.startswith("https://"):
        raise RuntimeError("WEBAPP_URL must be an HTTPS URL for Telegram Mini Apps.")

    # Railway currently uses DISPLAY_TIMEZONE; TIMEZONE remains supported locally.
    timezone_name = os.getenv("DISPLAY_TIMEZONE") or os.getenv("TIMEZONE") or "Europe/Warsaw"
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise RuntimeError("DISPLAY_TIMEZONE/TIMEZONE must be a valid IANA timezone.") from exc
    return Settings(
        telegram_bot_token=os.environ["TELEGRAM_BOT_TOKEN"],
        telegram_admin_id=admin_id,
        telegram_chat_id=os.environ["TELEGRAM_CHAT_ID"],
        webapp_url=webapp_url,
        sportsapi_api_key=os.environ["SPORTSAPI_API_KEY"],
        apify_api_token=os.getenv("APIFY_API_TOKEN", "").strip(),
        auth_database_path=os.getenv("AUTH_DATABASE_PATH", "/data/auth.sqlite3"),
        timezone=timezone_name,
        session_days=_int_setting("SESSION_DAYS", 7, 1, 30),
        contact_username=contact,
        max_fixture_pages=_int_setting("MAX_FIXTURE_PAGES", 3, 1, 10),
        request_concurrency=_int_setting("REQUEST_CONCURRENCY", 1, 1, 4),
        poll_minutes=_int_setting("POLL_MINUTES", 5, 1, 60),
    )
