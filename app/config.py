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
    telegram_admin_ids: frozenset[int]
    telegram_chat_id: str
    webapp_url: str
    apify_api_token: str
    auth_database_path: str
    timezone: str
    session_days: int
    contact_username: str

    @property
    def telegram_admin_id(self) -> int:
        # Backwards-compatible primary ID for legacy log statements.
        return min(self.telegram_admin_ids)


def load_settings() -> Settings:
    required = ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "WEBAPP_URL"]
    missing = [key for key in required if not os.getenv(key)]
    if missing:
        raise RuntimeError("Missing environment variables: " + ", ".join(missing))
    if not os.getenv("TELEGRAM_ADMIN_IDS", "").strip() and not os.getenv("TELEGRAM_ADMIN_ID", "").strip():
        raise RuntimeError("Set TELEGRAM_ADMIN_IDS (comma-separated) or TELEGRAM_ADMIN_ID.")

    raw_admin_ids = os.getenv("TELEGRAM_ADMIN_IDS", "").strip()
    if not raw_admin_ids:
        raw_admin_ids = os.getenv("TELEGRAM_ADMIN_ID", "").strip()
    try:
        admin_ids = frozenset(
            int(value.strip())
            for value in raw_admin_ids.split(",")
            if value.strip()
        )
    except ValueError as exc:
        raise RuntimeError("TELEGRAM_ADMIN_IDS must be a comma-separated list of integer Telegram IDs.") from exc
    if not admin_ids:
        raise RuntimeError("Set TELEGRAM_ADMIN_IDS (comma-separated) or TELEGRAM_ADMIN_ID.")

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
        telegram_admin_ids=admin_ids,
        telegram_chat_id=os.environ["TELEGRAM_CHAT_ID"],
        webapp_url=webapp_url,
        apify_api_token=os.getenv("APIFY_API_TOKEN", "").strip(),
        auth_database_path=os.getenv("AUTH_DATABASE_PATH", "/data/auth.sqlite3"),
        timezone=timezone_name,
        session_days=_int_setting("SESSION_DAYS", 7, 1, 30),
        contact_username=contact,
    )
