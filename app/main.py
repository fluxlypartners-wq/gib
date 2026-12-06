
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

import uvicorn

from fastapi import FastAPI, Header, HTTPException, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel

from telegram import (
    Update,
    WebAppInfo,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes

from app.config import load_settings
from app.providers.sportsapi import SportsAPI, SportsAPIError
from app.db import Database
from app.formatting import format_fixtures, format_injuries


# ==================================================
# CONFIGURATION
# ==================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)

log = logging.getLogger("injury-bot")

cfg = load_settings()

api = SportsAPI(
    cfg.sportsapi_key,
    cfg.request_concurrency
)

db = Database(cfg.database_path)

WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
ADMIN_ID = os.getenv("TELEGRAM_ADMIN_ID", "").strip()
PORT = int(os.getenv("PORT", "8080"))

web = FastAPI(
    title="Basketball Injury Intelligence"
)

bot_app = None
web_server = None
web_server_task = None

games_cache = {
    "time": 0,
    "data": None
}

report_cache = {}

games_lock = asyncio.Lock()


# ==================================================
# TELEGRAM HELPERS
# ==================================================

def get_notification_targets():

    return list(dict.fromkeys(
        chat_id
        for chat_id in (
            cfg.telegram_chat_id,
            cfg.telegram_user_chat_id
        )
        if chat_id
    ))


async def send_chunks(message, values):

    for value in values:

        await message.reply_text(
            value,
            disable_web_page_preview=True
        )


async def send_alert_to_all(context, message_text):

    for chat_id in get_notification_targets():

        try:

            await context.bot.send_message(
                chat_id=chat_id,
                text=message_text,
                disable_web_page_preview=True
            )

        except TelegramError:

            log.exception(
                "Telegram alert delivery failed"
            )


# ==================================================
# SPORTSAPI FIXTURES
# ==================================================

async def load_today():

    now = datetime.now(cfg.timezone)

    return await api.get_basketball_fixtures(
        now.strftime("%Y-%m-%d"),
        cfg.timezone_name,
        cfg.max_fixture_pages
    )


async def get_cached_games():

    async with games_lock:

        if (
            games_cache["data"] is not None
            and time.monotonic() - games_cache["time"] < 300
        ):

            return games_cache["data"]

        fixtures, meta = await load_today()

        games_cache["data"] = (
            fixtures,
            meta
        )

        games_cache["time"] = time.monotonic()

        return fixtures, meta


# ==================================================
# FIXTURE NORMALIZATION
# ==================================================

def fixture_id(fixture):

    value = (
        fixture.get("id")
        or fixture.get("fixtureId")
        or fixture.get("gameId")
    )

    return str(value) if value is not None else ""


def team_info(fixture, side):

    team = (
        fixture.get(f"{side}Team")
        or fixture.get(side)
        or fixture.get(f"{side}_team")
        or {}
    )

    if not isinstance(team, dict):

        return {
            "id": None,
            "name": str(team)
        }

    return {
        "id": team.get("id"),
        "name": (
            team.get("name")
            or team.get("shortName")
            or "Unknown"
        )
    }


def normalize_fixture(fixture):

    home = team_info(fixture, "home")
    away = team_info(fixture, "away")

    league = fixture.get("league") or {}

    if not isinstance(league, dict):

        league = {
            "name": str(league)
        }

    raw_status = fixture.get("status") or {}

    if isinstance(raw_status, dict):

        status = (
            raw_status.get("description")
            or raw_status.get("type")
            or "Scheduled"
        )

    else:

        status = str(raw_status)

    return {
        "id": fixture_id(fixture),
        "home": home,
        "away": away,
        "league": {
            "name": league.get("name", "Basketball")
        },
        "status": status,
        "startTime": (
            fixture.get("startTime")
            or fixture.get("start_time")
            or fixture.get("date")
            or ""
        )
    }


# ==================================================
# INJURY REPORT GENERATOR
# ==================================================

def injury_matches_team(injury, team):

    injury_team = injury.get("team") or {}

    if not isinstance(injury_team, dict):

        return False

    injury_id = injury_team.get("id")

    if (
        injury_id is not None
        and team["id"] is not None
    ):

        return str(injury_id) == str(team["id"])

    injury_name = str(
        injury_team.get("name") or ""
    ).strip().casefold()

    team_name = str(
        team["name"]
    ).strip().casefold()

    return bool(
        injury_name
        and team_name
        and injury_name == team_name
    )


def make_report(fixture, rows):

    home = team_info(fixture, "home")
    away = team_info(fixture, "away")

    league = fixture.get("league") or {}

    if isinstance(league, dict):

        league_name = league.get(
            "name",
            "Basketball"
        )

    else:

        league_name = str(league)

    start = (
        fixture.get("startTime")
        or fixture.get("start_time")
        or fixture.get("date")
        or "Time unavailable"
    )

    try:

        start = datetime.fromisoformat(
            start.replace("Z", "+00:00")
        ).astimezone(
            cfg.timezone
        ).strftime("%d %b %Y · %H:%M")

    except (
        ValueError,
        TypeError,
        AttributeError
    ):

        pass

    lines = [
        "🏀 BASKETBALL MATCH REPORT",
        "",
        f"🏆 {league_name}",
        f"🏠 {home['name']} vs {away['name']}",
        f"🕒 {start}",
        ""
    ]

    for team in (home, away):

        lines.append(
            f"🏥 {team['name'].upper()} — INJURY REPORT"
        )

        team_rows = [
            row
            for row in rows
            if injury_matches_team(row, team)
        ]

        if not team_rows:

            lines.append(
                "🟢 No reported injuries found."
            )

        else:

            for item in team_rows:

                player = item.get("player") or {}

                if not isinstance(player, dict):

                    player = {
                        "name": str(player)
                    }

                status = str(
                    item.get("status") or "UNKNOWN"
                ).upper()

                lines.extend([
                    f"• {player.get('name', 'Unknown player')} — {status}",
                    f"  Injury: {item.get('reason') or 'Not specified'}",
                    f"  Expected return: {item.get('until') or 'Not specified'}"
                ])

        lines.append("")

    lines.append(
        "Source: SportsAPI · Latest available injury report"
    )

    return "\n".join(lines)


# ==================================================
# TELEGRAM MINI APP AUTHENTICATION
# ==================================================

def verify_init_data(init_data):

    if not init_data or not ADMIN_ID:

        raise HTTPException(
            401,
            "Mini App authentication is not configured."
        )

    try:

        parsed = dict(
            parse_qsl(
                init_data,
                keep_blank_values=True
            )
        )

        received_hash = parsed.pop("hash")
        auth_date = int(parsed["auth_date"])

        current_time = time.time()

        if (
            current_time - auth_date > 86400
            or auth_date > current_time + 60
        ):

            raise ValueError(
                "Expired authentication"
            )

        data_check_string = "\n".join(
            f"{key}={value}"
            for key, value in sorted(parsed.items())
        )

        secret_key = hmac.new(
            b"WebAppData",
            cfg.telegram_token.encode(),
            hashlib.sha256
        ).digest()

        calculated_hash = hmac.new(
            secret_key,
            data_check_string.encode(),
            hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(
            calculated_hash,
            received_hash
        ):

            raise ValueError(
                "Invalid signature"
            )

        user = json.loads(
            parsed["user"]
        )

        if str(user.get("id")) != ADMIN_ID:

            raise ValueError(
                "Unauthorized user"
            )

        return user

    except Exception as exc:

        if isinstance(exc, HTTPException):
            raise

        raise HTTPException(
            403,
            "Telegram authentication failed."
        ) from exc


async def require_admin(
    x_telegram_init_data: str = Header(default="")
):

    return verify_init_data(
        x_telegram_init_data
    )


# ==================================================
# API MODELS
# ==================================================

class MatchRequest(BaseModel):

    fixture_id: str


# ==================================================
# MINI APP FRONTEND
# ==================================================

@web.get("/")
async def mini_app():

    path = (
        Path(__file__).parent
        / "web"
        / "index.html"
    )

    if not path.exists():

        raise HTTPException(
            503,
            "Mini App frontend has not been installed."
        )

    return FileResponse(path)


# ==================================================
# API: GAMES
# ==================================================

@web.get("/api/games")
async def api_games(
    user=Depends(require_admin)
):

    try:

        fixtures, meta = await get_cached_games()

        games = []

        for fixture in fixtures:

            normalized = normalize_fixture(
                fixture
            )

            if normalized["id"]:

                games.append(normalized)

        return {
            "games": games,
            "complete": meta["complete"],
            "pages": meta["pages"]
        }

    except SportsAPIError as exc:

        log.exception(
            "Fixture request failed"
        )

        raise HTTPException(
            502,
            str(exc)
        ) from exc


# ==================================================
# API: INJURY REPORT
# ==================================================

@web.post("/api/report")
async def api_report(
    request: MatchRequest,
    user=Depends(require_admin)
):

    try:

        fixtures, _ = await get_cached_games()

        fixture = next(
            (
                item
                for item in fixtures
                if fixture_id(item) == request.fixture_id
            ),
            None
        )

        if fixture is None:

            raise HTTPException(
                404,
                "Match not found in today's fixtures."
            )

        rows, league_count, errors = (
            await api.get_injuries_for_fixtures(
                [fixture]
            )
        )

        if errors:

            log.error(
                "Injury report errors: %s",
                errors
            )

            raise HTTPException(
                502,
                "Could not retrieve the complete injury report. Try again later."
            )

        report = make_report(
            fixture,
            rows
        )

        report_cache[request.fixture_id] = {
            "report": report,
            "time": time.monotonic()
        }

        return {
            "report": report,
            "league_count": league_count,
            "errors": 0
        }

    except SportsAPIError as exc:

        log.exception(
            "Injury request failed"
        )

        raise HTTPException(
            502,
            str(exc)
        ) from exc


# ==================================================
# API: PUBLISH TO CHANNEL
# ==================================================

@web.post("/api/publish")
async def api_publish(
    request: MatchRequest,
    user=Depends(require_admin)
):

    cached = report_cache.get(
        request.fixture_id
    )

    if (
        not cached
        or time.monotonic() - cached["time"] > 600
    ):

        raise HTTPException(
            409,
            "Generate the injury report again before publishing."
        )

    if not cfg.telegram_chat_id:

        raise HTTPException(
            500,
            "TELEGRAM_CHAT_ID is not configured."
        )

    if bot_app is None:

        raise HTTPException(
            503,
            "Telegram bot is not ready."
        )

    try:

        await bot_app.bot.send_message(
            chat_id=cfg.telegram_chat_id,
            text=cached["report"],
            disable_web_page_preview=True
        )

        return {
            "success": True,
            "message": "Report sent to channel."
        }

    except TelegramError as exc:

        log.exception(
            "Channel publication failed"
        )

        raise HTTPException(
            502,
            "Telegram could not publish the report."
        ) from exc


# ==================================================
# TELEGRAM COMMANDS
# ==================================================

async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    keyboard = []

    if WEBAPP_URL:

        keyboard.append([
            InlineKeyboardButton(
                "🏀 Open Basketball Hub",
                web_app=WebAppInfo(
                    url=WEBAPP_URL
                )
            )
        ])

    await update.message.reply_text(
        "🏀 Basketball Injury Intelligence\n\n"
        "/games — Today's basketball games\n"
        "/injuries — Current injury reports\n"
        "/health — Bot and database status\n"
        "/myid — Show your Telegram user ID",
        reply_markup=(
            InlineKeyboardMarkup(keyboard)
            if keyboard else None
        )
    )


async def myid(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    await update.message.reply_text(
        f"Your Telegram user ID is:\n"
        f"{update.effective_user.id}"
    )


async def games(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    msg = await update.message.reply_text(
        "🔎 Fetching today's fixtures..."
    )

    try:

        fixtures, meta = await get_cached_games()

        warning = (
            ""
            if meta["complete"]
            else "\n⚠️ Fixture list may be incomplete."
        )

        await msg.edit_text(
            f"✅ SportsAPI: {len(fixtures)} games · "
            f"{meta['pages']} pages{warning}"
        )

        await send_chunks(
            update.message,
            format_fixtures(
                fixtures,
                cfg.timezone_name
            )
        )

    except SportsAPIError as exc:

        await msg.edit_text(
            f"❌ SportsAPI error: {exc}"
        )


async def collect():

    fixtures, meta = await load_today()

    rows, league_count, errors = (
        await api.get_injuries_for_fixtures(
            fixtures
        )
    )

    changes = await db.record_injuries(
        rows
    )

    return (
        rows,
        league_count,
        errors,
        changes,
        meta
    )


async def injuries(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    msg = await update.message.reply_text(
        "🏥 Fetching injury reports..."
    )

    try:

        rows, league_count, errors, changes, meta = (
            await collect()
        )

        await msg.edit_text(
            f"📡 Leagues checked: {league_count}\n"
            f"📋 Injury records: {len(rows)}\n"
            f"🆕 New or changed records: {len(changes)}\n"
            f"⚠️ League errors: {len(errors)}"
        )

        await send_chunks(
            update.message,
            format_injuries(rows)
        )

    except SportsAPIError as exc:

        await msg.edit_text(
            f"❌ SportsAPI error: {exc}"
        )


async def health(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    try:

        total, statuses = await db.counts()

        status_text = (
            "\n".join(
                f"• {status}: {count}"
                for status, count in statuses
            )
            or "• No records yet"
        )

        await update.message.reply_text(
            f"🟢 Bot is running\n"
            f"📡 Provider: SportsAPI v2\n"
            f"🗃️ Stored injury records: {total}\n"
            f"{status_text}"
        )

    except Exception as exc:

        await update.message.reply_text(
            f"⚠️ Database unavailable: {exc}"
        )


# ==================================================
# AUTOMATIC INJURY POLLING
# ==================================================

async def scheduled_poll(
    context: ContextTypes.DEFAULT_TYPE
):

    if not get_notification_targets():
        return

    try:

        baseline_exists = await db.baseline_done()

        (
            rows,
            leagues,
            errors,
            changes,
            meta
        ) = await collect()

        if not baseline_exists:

            await db.mark_baseline_done()

            log.info(
                "Initial injury baseline saved. "
                "Alerts suppressed."
            )

            return

        for change_type, item in changes:

            player = item.get("player") or {}
            team = item.get("team") or {}

            text = (
                f"🏥 {'NEW INJURY REPORT' if change_type == 'new' else 'INJURY REPORT UPDATED'}\n\n"
                f"🏆 {item.get('_league_name', 'Unknown league')}\n"
                f"👤 {player.get('name', 'Unknown player')}\n"
                f"🏀 {team.get('name', 'Unknown team')}\n"
                f"🚦 Status: {str(item.get('status') or 'Unknown').upper()}\n"
                f"🩹 Injury: {item.get('reason') or 'Not specified'}\n"
                f"📅 Expected return: {item.get('until') or 'Not specified'}"
            )

            await send_alert_to_all(
                context,
                text
            )

        if errors:

            log.warning(
                "Some league injury requests failed: %s",
                errors[:15]
            )

    except Exception:

        log.exception(
            "Scheduled injury poll failed"
        )


# ==================================================
# FASTAPI SERVER
# ==================================================

async def run_web_server():

    global web_server

    config = uvicorn.Config(
        web,
        host="0.0.0.0",
        port=PORT,
        log_level="info"
    )

    web_server = uvicorn.Server(config)

    await web_server.serve()


# ==================================================
# STARTUP / SHUTDOWN
# ==================================================

async def post_init(application: Application):

    global bot_app, web_server_task

    bot_app = application

    await db.init()

    if not ADMIN_ID:

        log.warning(
            "TELEGRAM_ADMIN_ID is not configured. "
            "Mini App access will be blocked."
        )

    web_server_task = asyncio.create_task(
        run_web_server()
    )

    log.info(
        "Database initialized. "
        "Bot and Mini App backend starting."
    )


async def post_shutdown(application: Application):

    if web_server:

        web_server.should_exit = True

    if web_server_task:

        await web_server_task

    await api.close()


# ==================================================
# MAIN
# ==================================================

def main():

    application = (
        Application.builder()
        .token(cfg.telegram_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    application.add_handler(
        CommandHandler("start", start)
    )

    application.add_handler(
        CommandHandler("myid", myid)
    )

    application.add_handler(
        CommandHandler("games", games)
    )

    application.add_handler(
        CommandHandler("injuries", injuries)
    )

    application.add_handler(
        CommandHandler("health", health)
    )

    application.job_queue.run_repeating(
        scheduled_poll,
        interval=cfg.poll_minutes * 60,
        first=30
    )

    application.run_polling()


if __name__ == "__main__":
    main()
