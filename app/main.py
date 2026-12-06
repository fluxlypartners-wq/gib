
import logging
from datetime import datetime

from telegram import Update
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes

from app.config import load_settings
from app.providers.sportsapi import SportsAPI, SportsAPIError
from app.db import Database
from app.formatting import format_fixtures, format_injuries


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)

log = logging.getLogger("injury-bot")

cfg = load_settings()
api = SportsAPI(cfg.sportsapi_key, cfg.request_concurrency)
db = Database(cfg.database_path)


def get_notification_targets():
    """Return unique configured Telegram destinations."""
    targets = []

    for chat_id in (cfg.telegram_chat_id, cfg.telegram_user_chat_id):
        if chat_id and chat_id not in targets:
            targets.append(chat_id)

    return targets


async def send_chunks(message, values):
    for value in values:
        await message.reply_text(
            value,
            disable_web_page_preview=True
        )


async def send_alert_to_all(context, text):
    """Send an alert independently to the channel and private user."""
    targets = get_notification_targets()

    if not targets:
        log.warning("No Telegram notification destinations configured.")
        return

    for chat_id in targets:
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=text,
                disable_web_page_preview=True
            )
            log.info("Alert delivered to Telegram chat %s", chat_id)

        except TelegramError:
            log.exception(
                "Could not deliver alert to Telegram chat %s",
                chat_id
            )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🏀 Basketball Injury Intelligence\n\n"
        "/games — Today's basketball games\n"
        "/injuries — Current injury reports\n"
        "/health — Bot and database status\n"
        "/myid — Show your Telegram user ID\n\n"
        "Private injury alerts are enabled when configured by the administrator."
    )


async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"Your Telegram chat ID is:\n`{update.effective_chat.id}`",
        parse_mode="Markdown"
    )


async def load_today():
    now = datetime.now(cfg.timezone)

    return await api.get_basketball_fixtures(
        now.strftime("%Y-%m-%d"),
        cfg.timezone_name,
        cfg.max_fixture_pages
    )


async def games(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text(
        "🔎 Fetching today's fixtures from SportsAPI..."
    )

    try:
        fixtures, meta = await load_today()

        warning = (
            ""
            if meta["complete"]
            else "\n⚠️ The fixture list may be incomplete."
        )

        await msg.edit_text(
            f"✅ SportsAPI: {len(fixtures)} games · "
            f"{meta['pages']} pages{warning}"
        )

        await send_chunks(
            update.message,
            format_fixtures(fixtures, cfg.timezone_name)
        )

    except SportsAPIError as exc:
        await msg.edit_text(f"❌ SportsAPI error: {exc}")


async def collect():
    fixtures, meta = await load_today()

    rows, league_count, errors = await api.get_injuries_for_fixtures(
        fixtures
    )

    changes = await db.record_injuries(rows)

    return rows, league_count, errors, changes, meta


async def injuries(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text(
        "🏥 Fetching injury reports..."
    )

    try:
        rows, league_count, errors, changes, meta = await collect()

        await msg.edit_text(
            f"📡 Leagues checked: {league_count}\n"
            f"📋 Injury records: {len(rows)}\n"
            f"🆕 New or changed records: {len(changes)}\n"
            f"⚠️ League errors: {len(errors)}"
            + (
                ""
                if meta["complete"]
                else "\n⚠️ The fixture list may be incomplete."
            )
        )

        await send_chunks(
            update.message,
            format_injuries(rows)
        )

        if errors:
            log.warning("League injury errors: %s", errors[:15])

    except SportsAPIError as exc:
        log.exception("Injury request failed")
        await msg.edit_text(f"❌ SportsAPI error: {exc}")


async def health(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        total, statuses = await db.counts()

        status_text = (
            "\n".join(f"• {status}: {count}" for status, count in statuses)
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


async def scheduled_poll(context: ContextTypes.DEFAULT_TYPE):
    if not get_notification_targets():
        log.warning("No notification destinations configured.")
        return

    try:
        baseline_exists = await db.baseline_done()

        rows, leagues, errors, changes, meta = await collect()

        if not baseline_exists:
            await db.mark_baseline_done()
            log.info(
                "Initial injury baseline saved. "
                "Alerts suppressed on first run."
            )
            return

        for change_type, item in changes:
            player = item.get("player") or {}
            team = item.get("team") or {}

            alert_text = (
                f"🏥 {'NEW INJURY REPORT' if change_type == 'new' else 'INJURY REPORT UPDATED'}\n\n"
                f"🏆 {item.get('_league_name', 'Unknown league')}\n"
                f"👤 {player.get('name', 'Unknown player')}\n"
                f"🏀 {team.get('name', 'Unknown team')}\n"
                f"🚦 Status: {str(item.get('status') or 'Unknown').upper()}\n"
                f"🩹 Injury: {item.get('reason') or 'No description provided'}\n"
                f"📅 Expected return: {item.get('until') or 'Not specified'}"
            )

            await send_alert_to_all(context, alert_text)

        if errors:
            log.warning(
                "Some league injury requests failed: %s",
                errors[:15]
            )

    except Exception:
        log.exception("Scheduled injury poll failed")


async def post_init(app: Application):
    await db.init()
    log.info("Database initialized. SportsAPI bot is ready.")


async def post_shutdown(app: Application):
    await api.close()


def main():
    app = (
        Application.builder()
        .token(cfg.telegram_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(CommandHandler("games", games))
    app.add_handler(CommandHandler("injuries", injuries))
    app.add_handler(CommandHandler("health", health))

    app.job_queue.run_repeating(
        scheduled_poll,
        interval=cfg.poll_minutes * 60,
        first=30
    )

    app.run_polling()


if __name__ == "__main__":
    main()
