
import asyncio
import hashlib
import hmac
import json
import logging
import os
import time

from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
)

import uvicorn

from app.auth_store import AuthStore
from app.config import load_settings
from app.providers.sportsapi import SportsAPI, SportsAPIError


# --------------------------------------------------
# LOGGING
# --------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

logger = logging.getLogger("injury-bot")


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

settings = load_settings()

auth = AuthStore(settings.auth_database_path)
sports = SportsAPI(settings.sportsapi_api_key)

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"


# --------------------------------------------------
# FASTAPI
# --------------------------------------------------

api = FastAPI(title="Sports Injury Report API")

telegram_app = None
web_server = None
web_task = None


# --------------------------------------------------
# CACHE
# --------------------------------------------------

fixture_cache = {
    "expires": 0,
    "data": None,
}

report_cache = {}

CACHE_SECONDS = 300


# --------------------------------------------------
# REQUEST MODELS
# --------------------------------------------------

class LoginRequest(BaseModel):
    username: str
    password: str
    activation_code: str = ""


class PublishRequest(BaseModel):
    fixture_id: str


class CreateUserRequest(BaseModel):
    username: str
    password: str
    duration_days: int = Field(ge=1, le=3650)


class ExtendUserRequest(BaseModel):
    days: int = Field(ge=1, le=3650)


# --------------------------------------------------
# TELEGRAM ADMIN AUTHENTICATION
# --------------------------------------------------

def verify_telegram_init_data(init_data: str) -> dict:

    if not init_data:
        raise HTTPException(
            status_code=401,
            detail="Telegram authorization required.",
        )

    try:
        pairs = parse_qsl(
            init_data,
            keep_blank_values=True,
            strict_parsing=True,
        )

        values = {}

        for key, value in pairs:
            if key in values:
                raise ValueError("Duplicate Telegram field.")

            values[key] = value

        received_hash = values.pop("hash")

    except (ValueError, KeyError):
        raise HTTPException(
            status_code=401,
            detail="Invalid Telegram authorization data.",
        )

    data_check_string = "\n".join(
        f"{key}={value}"
        for key, value in sorted(values.items())
    )

    secret_key = hmac.new(
        b"WebAppData",
        settings.telegram_bot_token.encode("utf-8"),
        hashlib.sha256,
    ).digest()

    calculated_hash = hmac.new(
        secret_key,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(
        calculated_hash,
        received_hash,
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid Telegram signature.",
        )

    try:
        auth_date = int(values.get("auth_date", "0"))

    except ValueError:
        raise HTTPException(
            status_code=401,
            detail="Invalid Telegram authorization date.",
        )

    current_time = int(time.time())

    if (
        auth_date <= 0
        or current_time - auth_date > 86400
        or auth_date > current_time + 60
    ):
        raise HTTPException(
            status_code=401,
            detail="Telegram authorization expired. Reopen the Mini App.",
        )

    try:
        user = json.loads(values["user"])
        user_id = int(user["id"])

    except (
        KeyError,
        ValueError,
        TypeError,
        json.JSONDecodeError,
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid Telegram user.",
        )

    if user_id != settings.telegram_admin_id:
        logger.warning(
            "Admin access denied. Telegram ID: %s",
            user_id,
        )

        raise HTTPException(
            status_code=403,
            detail="Administrator access required.",
        )

    logger.info(
        "Administrator authenticated: %s",
        user_id,
    )

    return user


def require_admin(init_data: str | None) -> dict:

    if not init_data:
        raise HTTPException(
            status_code=401,
            detail="Telegram authorization required.",
        )

    return verify_telegram_init_data(init_data)


# --------------------------------------------------
# MEMBER AUTHENTICATION
# --------------------------------------------------

def require_member(authorization: str | None) -> dict:

    if (
        not authorization
        or not authorization.startswith("Bearer ")
    ):
        raise HTTPException(
            status_code=401,
            detail="Please log in.",
        )

    token = authorization[7:].strip()

    user = auth.authenticate(token)

    if not user:
        raise HTTPException(
            status_code=401,
            detail="Session expired or license inactive.",
        )

    return user


# --------------------------------------------------
# FIXTURE NORMALIZATION
# --------------------------------------------------

def normalize_fixture(fixture: dict) -> dict:

    league = fixture.get("league") or {}
    home = fixture.get("home") or {}
    away = fixture.get("away") or {}
    status = fixture.get("status") or {}

    if isinstance(status, dict):
        status = (
            status.get("name")
            or status.get("shortName")
            or "Scheduled"
        )

    return {
        "id": str(fixture.get("id", "")),
        "league_id": str(league.get("id", "")),
        "league": league.get("name", "Unknown league"),
        "home": home.get("name", "Home"),
        "away": away.get("name", "Away"),
        "start_time": fixture.get("startTime"),
        "status": str(status),
    }


# --------------------------------------------------
# FIXTURES
# --------------------------------------------------

async def get_today_fixtures() -> list[dict]:

    now = time.time()

    if (
        fixture_cache["data"] is not None
        and fixture_cache["expires"] > now
    ):
        return fixture_cache["data"]

    local_date = datetime.now(
        ZoneInfo(settings.timezone)
    ).date().isoformat()

    fixtures = await sports.get_basketball_fixtures(
        local_date=local_date,
        timezone_name=settings.timezone,
        max_pages=3,
    )

    normalized = [
        normalize_fixture(item)
        for item in fixtures
        if (
            item.get("id")
            and (item.get("league") or {}).get("id")
        )
    ]

    fixture_cache["data"] = normalized
    fixture_cache["expires"] = now + CACHE_SECONDS

    return normalized


# --------------------------------------------------
# INJURY REPORT FORMATTING
# --------------------------------------------------

def format_injury_report(
    fixture: dict,
    injuries: list[dict],
) -> str:

    lines = [
        "🏀 BASKETBALL INJURY REPORT",
        "",
        f"🏆 {fixture['league']}",
        f"🏟 {fixture['away']} @ {fixture['home']}",
        "",
    ]

    if not injuries:
        lines.append(
            "No reported injuries found for this league."
        )

        return "\n".join(lines)

    grouped = {}

    for injury in injuries:

        team = injury.get("team") or {}

        team_name = team.get(
            "name",
            "Unknown team",
        )

        grouped.setdefault(
            team_name,
            [],
        ).append(injury)

    for team_name, rows in grouped.items():

        lines.append(team_name.upper())

        for injury in rows:

            player = injury.get("player") or {}

            name = player.get(
                "name",
                "Unknown player",
            )

            status = injury.get(
                "status",
                "Unknown",
            )

            reason = injury.get(
                "reason"
            ) or "Not specified"

            lines.append(
                f"• {name} — {status}"
            )

            lines.append(
                f"  {reason}"
            )

        lines.append("")

    lines.append("Source: SportsAPI")

    return "\n".join(lines)


# --------------------------------------------------
# BUILD REPORT FOR SELECTED MATCH
# --------------------------------------------------

async def build_report(fixture_id: str) -> dict:

    fixtures = await get_today_fixtures()

    fixture = next(
        (
            item
            for item in fixtures
            if item["id"] == fixture_id
        ),
        None,
    )

    if not fixture:
        raise HTTPException(
            status_code=404,
            detail="Match not found. Refresh the fixtures list.",
        )

    cache_key = fixture["id"]

    cached = report_cache.get(cache_key)

    if (
        cached
        and cached["expires"] > time.time()
    ):
        return cached["data"]

    try:
        result = await sports.get_injuries_for_fixtures([
            {
                "id": fixture["id"],
                "league": {
                    "id": fixture["league_id"]
                },
            }
        ])

    except SportsAPIError as exc:

        logger.warning(
            "Injury API error: %s",
            exc,
        )

        raise HTTPException(
            status_code=502,
            detail="Injury data is temporarily unavailable.",
        )

    errors = result.get("errors") or []

    if errors:
        raise HTTPException(
            status_code=502,
            detail="The injury provider returned an error. Please try again later.",
        )

    injuries = result.get("injuries") or []

    report = {
        "fixture": fixture,
        "injuries": injuries,
        "text": format_injury_report(
            fixture,
            injuries,
        ),
    }

    report_cache[cache_key] = {
        "expires": time.time() + CACHE_SECONDS,
        "data": report,
    }

    return report


# --------------------------------------------------
# PUBLIC PAGES
# --------------------------------------------------

@api.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


@api.get("/admin")
async def admin_page():
    return FileResponse(WEB_DIR / "admin.html")


@api.get("/healthz")
async def health():
    return {"status": "ok"}


# --------------------------------------------------
# PUBLIC CONFIG
# --------------------------------------------------

@api.get("/api/public-config")
async def public_config():
    return {
        "contact_username": settings.contact_username
    }


# --------------------------------------------------
# ADMIN SESSION CHECK
# --------------------------------------------------

@api.get("/api/admin/session")
async def admin_session(
    x_telegram_init_data: str | None = Header(default=None),
):
    telegram_user = require_admin(x_telegram_init_data)

    return {
        "authenticated": True,
        "is_admin": True,
        "telegram_user": {
            "id": telegram_user["id"],
            "username": telegram_user.get("username"),
            "first_name": telegram_user.get("first_name"),
        },
    }


# --------------------------------------------------
# MEMBER LOGIN
# --------------------------------------------------

@api.post("/api/login")
async def login(data: LoginRequest):

    try:
        token = await asyncio.to_thread(
            auth.login,
            data.username,
            data.password,
            data.activation_code,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=401,
            detail=str(exc),
        )

    return {"token": token}


@api.get("/api/me")
async def me(
    authorization: str | None = Header(default=None),
):
    user = await asyncio.to_thread(
        require_member,
        authorization,
    )

    return user


@api.post("/api/logout")
async def logout(
    authorization: str | None = Header(default=None),
):
    if (
        authorization
        and authorization.startswith("Bearer ")
    ):
        await asyncio.to_thread(
            auth.logout,
            authorization[7:].strip(),
        )

    return {"ok": True}


# --------------------------------------------------
# GAMES
# --------------------------------------------------

@api.get("/api/games")
async def games(
    authorization: str | None = Header(default=None),
):
    await asyncio.to_thread(
        require_member,
        authorization,
    )

    try:
        fixtures = await get_today_fixtures()

    except SportsAPIError as exc:
        logger.warning("Fixture API error: %s", exc)

        raise HTTPException(
            status_code=502,
            detail="Fixtures are temporarily unavailable.",
        )

    return {"games": fixtures}


# --------------------------------------------------
# SELECTED MATCH REPORT
# --------------------------------------------------

@api.get("/api/report/{fixture_id}")
async def report(
    fixture_id: str,
    authorization: str | None = Header(default=None),
):
    await asyncio.to_thread(
        require_member,
        authorization,
    )

    return await build_report(fixture_id)


# --------------------------------------------------
# PUBLISH REPORT TO TELEGRAM
# --------------------------------------------------

@api.post("/api/publish")
async def publish(
    data: PublishRequest,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    if telegram_app is None:
        raise HTTPException(
            status_code=503,
            detail="Telegram bot is not ready.",
        )

    report_data = await build_report(data.fixture_id)

    try:
        await telegram_app.bot.send_message(
            chat_id=settings.telegram_chat_id,
            text=report_data["text"],
        )

    except Exception:
        logger.exception("Telegram publish failed")

        raise HTTPException(
            status_code=502,
            detail="Could not publish the report.",
        )

    return {"ok": True}


# --------------------------------------------------
# ADMIN: RECREATE PROTECTED ACCOUNT
# --------------------------------------------------

@api.post("/api/admin/protected-account/recreate")
async def admin_recreate_protected_account(
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    try:
        result = await asyncio.to_thread(
            auth.recreate_protected_account
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    except Exception:
        logger.exception(
            "Protected account recreation failed."
        )

        raise HTTPException(
            status_code=500,
            detail="Account recreation failed.",
        )

    logger.warning(
        "Protected account recreated by administrator. Account ID: %s",
        result["id"],
    )

    return {
        "success": True,
        "message": "Protected account recreated successfully.",
        "credentials": result,
    }


# --------------------------------------------------
# ADMIN: RESET USER PASSWORD
# --------------------------------------------------

@api.post("/api/admin/users/{username}/reset-password")
async def admin_reset_user_password(
    username: str,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    try:
        result = await asyncio.to_thread(
            auth.reset_user_password,
            username,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    except Exception:
        logger.exception(
            "Password reset failed for username: %s",
            username,
        )

        raise HTTPException(
            status_code=500,
            detail="Password reset failed.",
        )

    logger.warning(
        "Administrator reset password for account: %s",
        result["username"],
    )

    return {
        "success": True,
        "message": "Password reset successfully. Existing sessions have been invalidated.",
        "credentials": result,
    }


# --------------------------------------------------
# ADMIN: SALES / USERS
# --------------------------------------------------

@api.get("/api/admin/users")
async def admin_users(
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    users = await asyncio.to_thread(auth.list_users)

    return {"users": users}


@api.post("/api/admin/users")
async def admin_create_user(
    data: CreateUserRequest,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    try:
        user = await asyncio.to_thread(
            auth.create_user,
            data.username,
            data.password,
            data.duration_days,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    return user


@api.post("/api/admin/users/{username}/extend")
async def admin_extend_user(
    username: str,
    data: ExtendUserRequest,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    try:
        result = await asyncio.to_thread(
            auth.extend_user,
            username,
            data.days,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    return result


@api.post("/api/admin/users/{username}/revoke")
async def admin_revoke_user(
    username: str,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    try:
        await asyncio.to_thread(
            auth.revoke_user,
            username,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        )

    return {"ok": True}


# --------------------------------------------------
# TELEGRAM BOT COMMANDS
# --------------------------------------------------

async def start_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "Open Injury Dashboard",
                web_app=WebAppInfo(url=settings.webapp_url),
            )
        ]
    ])

    await update.message.reply_text(
        "Welcome! Open the dashboard to access basketball fixtures and injury reports.",
        reply_markup=keyboard,
    )


async def myid_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not update.effective_user:
        return

    await update.message.reply_text(
        f"Your Telegram ID: {update.effective_user.id}"
    )


# --------------------------------------------------
# START WEB SERVER
# --------------------------------------------------

async def post_init(application: Application):

    global web_server, web_task

    await auth.init()

    config = uvicorn.Config(
        api,
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000")),
        log_level="info",
    )

    web_server = uvicorn.Server(config)

    web_task = asyncio.create_task(web_server.serve())

    await application.bot.set_my_commands([
        BotCommand("start", "Open the injury dashboard"),
        BotCommand("myid", "Show your Telegram ID"),
    ])

    logger.info("Bot and web server initialized.")
    logger.info(
        "Configured admin Telegram ID: %s",
        settings.telegram_admin_id,
    )


# --------------------------------------------------
# SHUTDOWN
# --------------------------------------------------

async def post_shutdown(application: Application):

    global web_server, web_task

    if web_server:
        web_server.should_exit = True

    if web_task:
        await web_task

    await sports.close()


# --------------------------------------------------
# MAIN
# --------------------------------------------------

def main():

    global telegram_app

    telegram_app = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    telegram_app.add_handler(
        CommandHandler("start", start_command)
    )

    telegram_app.add_handler(
        CommandHandler("myid", myid_command)
    )

    telegram_app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
