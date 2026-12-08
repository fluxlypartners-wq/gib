# Basketball Injury Intelligence — Flashscore

The basketball data layer uses the Flashscore Scraper Actor on Apify. SportsAPI is no longer required or queried by the production dashboard.

## Commands
- `/games` — basketball fixtures for the current local day.
- `/injuries` — injury reports for leagues represented in today's basketball fixtures.
- `/health` — bot and database snapshot status.

## Automatic alerts
Set `TELEGRAM_CHAT_ID` to a numeric Telegram chat/channel ID. Add the bot as an administrator if posting to a channel.

## Data source and coverage
The app reads basketball fixtures directly from Flashscore and preserves the Flashscore match ID throughout the dashboard and match report flow. The same snapshot supplies Flashscore missing-player reports and lineups where Flashscore has them. A missing report is not evidence that a team is injury-free; details availability varies by competition and match.

Apify runs the `panix~flashscore-scraper` actor for basketball only, requesting lineups and missing-player details. The first run starts shortly after application startup; subsequent refreshes run every four hours. Snapshots are persisted in the Railway volume at `/data/injuries.sqlite3`. Customer requests use the latest cached snapshot and do not start a paid scrape.

## Railway deployment
1. Configure `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_ID`, `TELEGRAM_CHAT_ID`, `WEBAPP_URL`, and `APIFY_API_TOKEN`.
2. Set `DISPLAY_TIMEZONE=Europe/Warsaw`.
3. Attach a Railway Volume mounted at `/data`.
4. Deploy and verify `/healthz`, `/readyz`, `/api/games`, and a match report.

## Security
Keep tokens only in Railway Variables. Never paste them into GitHub source code, screenshots, or chat. Rotate any exposed Telegram token or API key.

## Scope
This initial migration records injury snapshots and detects changes. It does not yet calculate games missed: that requires a reliable historic fixture timeline and a verified injury period. It also never infers an OUT status from a missing player.


## Sports Intelligence dashboard
The member dashboard supports league-grouped fixtures, client-side match search and sorting, and a separate injury-impact view. Injury impact scores are explicitly heuristic and do not imply measured player value. Generated member accounts use an Account ID, password, and User ID key; expired licensed accounts and sessions are purged during normal authentication/admin activity. Injury results are cached for five minutes to avoid repeated provider calls.


## Runtime configuration

The Railway service reads the following non-secret settings:

- `DISPLAY_TIMEZONE` (IANA timezone, e.g. `Europe/Warsaw`; `TIMEZONE` remains a local fallback)
- `MAX_FIXTURE_PAGES` (1–10)
- `REQUEST_CONCURRENCY` (1–4; outbound provider requests remain serialized by the rate limiter)
- `POLL_MINUTES` (1–60; shared cache lifetime for fixture and injury data)
- `SESSION_DAYS` (1–30; member session lifetime)
- `AUTH_DATABASE_PATH` (defaults to the persistent Railway volume at `/data/auth.sqlite3`)

Invalid limits or an invalid IANA timezone fail at startup rather than causing later request failures.

## Injury data semantics

The SportsAPI league injury endpoint supplies player/team references, injury reason, availability status and report dates. It does not provide player usage, minutes or performance value in that response. The dashboard therefore ranks **availability severity**, not a fabricated player-impact model. It marks incomplete fixture or league coverage, and an empty injury report is not evidence that a team is fully healthy.

League injury reports are cached across both the match report and the injury index, preventing duplicate requests within the configured refresh window. Fixture refreshes are single-flight so simultaneous page loads share one provider fetch. The injury index refresh runs in the background; the dashboard polls its loading state instead of holding an HTTP request open while every league is queried. Partial snapshots are retried sooner than complete snapshots, and the previous snapshot remains available if a refresh fails.

Expired user accounts, their User ID key hashes and related sessions are purged automatically at startup and by a background cleanup loop every 60 seconds; expired standalone sessions are also removed. The process exposes `/healthz` for liveness and `/readyz` for readiness. Startup does not report ready until the HTTP server and Telegram bot setup have completed; Railway's health check targets `/readyz`.

## Validation

GitHub Actions runs Python compilation, auth/API/config regression tests, frontend JavaScript syntax and duplicate-ID checks, and a Docker image build. Production Railway remains on the existing branch until the complete test suite passes and the release is explicitly approved.


## Production release gate

Before the next production deploy, rotate the Telegram bot token in BotFather and replace `TELEGRAM_BOT_TOKEN` in Railway. An earlier production log stream exposed the token in Telegram Bot API request URLs. The new application suppresses transport URL logging and redacts configured secrets, but rotation is still required to invalidate the previously exposed credential.


## Flashscore basketball enrichment (Apify)

Set `APIFY_API_TOKEN` in Railway Variables to enable the optional Flashscore basketball provider. The service runs the `panix~flashscore-scraper` actor for basketball only, requesting lineups and missing-player reports. A scheduled job starts shortly after boot and then repeats every four hours (six scheduled refreshes per 24 hours).

Each successful run replaces the latest JSON snapshot in the existing persistent Railway volume at `/data/injuries.sqlite3`. The dashboard and match pages read this stored snapshot; customer requests do not start an Apify run. Empty or failed actor responses never replace the last good snapshot. The Flashscore provider is the only production fixture and injury source. When the token is absent, the app serves the last cached snapshot if one exists and otherwise reports that the Flashscore feed is unavailable.

The actor request currently allows up to 1,000 basketball events across today and tomorrow. Actor pricing is event-based; check the current Apify pricing and set a run cost limit in Apify before increasing this cap or refresh frequency.
