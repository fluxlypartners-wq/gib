# Basketball Injury Intelligence — SportsAPI

This version removes SofaScore scraping and BALLDONTLIE. It uses SportsAPI v2.

## Commands
- `/games` — basketball fixtures for the current local day.
- `/injuries` — injury reports for leagues represented in today's basketball fixtures.
- `/health` — bot and database snapshot status.

## Automatic alerts
Set `TELEGRAM_CHAT_ID` to a numeric Telegram chat/channel ID. Add the bot as an administrator if posting to a channel. The bot checks every `POLL_MINUTES` and sends new or changed injury records.

## Important coverage limitation
SportsAPI documents `GET /v2/leagues/{id}/injuries` as returning a league injury report only where its source maintains one. An empty list means no report is available; it does not mean all players are healthy.

This implementation discovers leagues from the current day's basketball fixtures, then queries the injury endpoint for each distinct league. It does not claim injury coverage for every one of the 1,100+ basketball competitions. A league with no game today is not checked by this initial version.

The `/v2/fixtures` endpoint is paginated by leagues. Each page costs an API request; each distinct league then requires one injury endpoint request. Review your API quota before lowering the polling interval or raising page limits.

## Railway deployment
1. Add `TELEGRAM_BOT_TOKEN` and `SPORTSAPI_API_KEY` in Railway → Service → Variables.
2. Add `TELEGRAM_CHAT_ID` if you want automatic channel alerts.
3. Set `DISPLAY_TIMEZONE=Europe/Warsaw`, `POLL_MINUTES=30`, `MAX_FIXTURE_PAGES=100`, `REQUEST_CONCURRENCY=5`.
4. Attach a Railway Volume mounted at `/data` to preserve `/data/injuries.db`.
5. Deploy with the included Dockerfile.
6. Test `/start`, `/health`, `/games`, `/injuries`.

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

Each successful run replaces the latest JSON snapshot in the existing persistent Railway volume at `/data/injuries.sqlite3`. The dashboard and match pages read this stored snapshot; customer requests do not start an Apify run. Empty or failed actor responses never replace the last good snapshot. When the token is absent, the integration remains disabled and SportsAPI continues to work.

The actor request currently allows up to 1,000 basketball events across today and tomorrow. Actor pricing is event-based; with the actor's published Free pricing, the maximum theoretical cost at 1,000 events with details is about $3.90 per run plus the $0.001 run-start fee (actual billing depends on returned events and whether detail sections are delivered). At six runs daily, that theoretical ceiling could approach $23.41/day. Review the actor's current pricing and reduce `maxItems` in `app/providers/flashscore.py` before enabling if that spend is not acceptable. The first live run is not executed during code deployment.
