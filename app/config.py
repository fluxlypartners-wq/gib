
import os
from dataclasses import dataclass


@dataclass
class Settings:
    telegram_bot_token: str
    telegram_admin_id: int
    telegram_chat_id: str
    webapp_url: str
    sportsapi_api_key: str
    auth_database_path: str
    timezone: str
    session_days: int
    contact_username: str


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
        raise RuntimeError(
            "Missing environment variables: " + ", ".join(missing)
        )

    contact = os.getenv("CONTACT_USERNAME", "@YourContact").strip()

    if contact and not contact.startswith("@"):
        contact = "@" + contact

    return Settings(
        telegram_bot_token=os.environ["TELEGRAM_BOT_TOKEN"],
        telegram_admin_id=int(os.environ["TELEGRAM_ADMIN_ID"]),
        telegram_chat_id=os.environ["TELEGRAM_CHAT_ID"],
        webapp_url=os.environ["WEBAPP_URL"].rstrip("/"),
        sportsapi_api_key=os.environ["SPORTSAPI_API_KEY"],
        auth_database_path=os.getenv(
            "AUTH_DATABASE_PATH",
            "/data/auth.sqlite3"
        ),
        timezone=os.getenv("TIMEZONE", "Europe/Warsaw"),
        session_days=int(os.getenv("SESSION_DAYS", "7")),
        contact_username=contact,
    )
