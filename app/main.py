import logging
from datetime import datetime
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes
from app.config import load_settings
from app.providers.sportsapi import SportsAPI, SportsAPIError
from app.db import Database
from app.formatting import format_fixtures, format_injuries

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("injury-bot")
cfg = load_settings()
api = SportsAPI(cfg.sportsapi_key, cfg.request_concurrency)
db = Database(cfg.database_path)

async def send_chunks(message, values):
    for value in values:
        await message.reply_text(value, disable_web_page_preview=True)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🏀 Basketball Injury Intelligence\n\n"
        "/games — mecze koszykarskie na dziś\n"
        "/injuries — raport kontuzji lig z dzisiejszymi meczami\n"
        "/health — status bota i bazy"
    )

async def load_today():
    now = datetime.now(cfg.timezone)
    return await api.get_basketball_fixtures(
        now.strftime("%Y-%m-%d"), cfg.timezone_name, cfg.max_fixture_pages
    )

async def games(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text("🔎 Pobieram terminarz z SportsAPI…")
    try:
        fixtures, meta = await load_today()
        warning = "" if meta["complete"] else "\n⚠️ Lista może być niepełna — osiągnięto limit stron lub źródło nie zwróciło części lig."
        await msg.edit_text(f"✅ SportsAPI: {len(fixtures)} meczów · {meta['pages']} stron{warning}")
        await send_chunks(update.message, format_fixtures(fixtures, cfg.timezone_name))
    except SportsAPIError as exc:
        await msg.edit_text(f"❌ SportsAPI: {exc}")

async def collect():
    fixtures, meta = await load_today()
    rows, league_count, errors = await api.get_injuries_for_fixtures(fixtures)
    changes = await db.record_injuries(rows)
    return rows, league_count, errors, changes, meta

async def injuries(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text("🏥 Pobieram raporty kontuzji…")
    try:
        rows, league_count, errors, changes, meta = await collect()
        await msg.edit_text(
            f"📡 Sprawdzono {league_count} lig na podstawie dzisiejszych meczów.\n"
            f"📋 Wpisy kontuzji: {len(rows)}\n"
            f"🆕 Nowe/zmienione: {len(changes)}\n"
            f"⚠️ Błędy lig: {len(errors)}"
            + ("" if meta["complete"] else "\n⚠️ Lista meczów może być niepełna.")
        )
        await send_chunks(update.message, format_injuries(rows))
        if errors: log.warning("League injury errors: %s", errors[:15])
    except SportsAPIError as exc:
        log.exception("Injury request failed")
        await msg.edit_text(f"❌ SportsAPI: {exc}")

async def health(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        total, statuses = await db.counts()
        status_text = "\n".join(f"• {s}: {n}" for s, n in statuses) or "• brak danych"
        await update.message.reply_text(
            f"🟢 Bot działa\n📡 Provider: SportsAPI v2\n🗃️ Zapamiętane wpisy: {total}\n{status_text}"
        )
    except Exception as exc:
        await update.message.reply_text(f"⚠️ Baza niedostępna: {exc}")

async def scheduled_poll(context: ContextTypes.DEFAULT_TYPE):
    if not cfg.telegram_chat_id: return
    try:
        baseline_exists = await db.baseline_done()
        rows, leagues, errors, changes, meta = await collect()
        if not baseline_exists:
            await db.mark_baseline_done()
            log.info("Initial injury baseline saved; alerts suppressed on first run.")
            return
        for change_type, item in changes:
            player, team = item.get("player") or {}, item.get("team") or {}
            await context.bot.send_message(
                chat_id=int(cfg.telegram_chat_id),
                text=(
                    f"🏥 {'NOWY RAPORT' if change_type == 'new' else 'ZMIANA RAPORTU'}\n\n"
                    f"🏆 {item.get('_league_name', 'Unknown league')}\n"
                    f"👤 {player.get('name', 'Unknown')} — {team.get('name', 'Unknown team')}\n"
                    f"🚦 {str(item.get('status') or 'unknown').upper()}\n"
                    f"🩹 {item.get('reason') or 'Brak opisu'}\n"
                    f"📅 Powrót: {item.get('until') or 'nie podano'}"
                )
            )
    except Exception:
        log.exception("Scheduled poll failed")

async def post_init(app: Application):
    await db.init()
    log.info("Database initialized; SportsAPI bot ready.")

async def post_shutdown(app: Application):
    await api.close()

def main():
    app = (Application.builder().token(cfg.telegram_token)
           .post_init(post_init).post_shutdown(post_shutdown).build())
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("games", games))
    app.add_handler(CommandHandler("injuries", injuries))
    app.add_handler(CommandHandler("health", health))
    app.job_queue.run_repeating(scheduled_poll, interval=cfg.poll_minutes * 60, first=30)
    app.run_polling()

if __name__ == "__main__":
    main()
