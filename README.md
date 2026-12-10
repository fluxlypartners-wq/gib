# Basketball Injury Intelligence

Flashscore remains the production provider for basketball fixtures, match identity and match lineups. Five independent web sources are ingested as a separate basketball injury-article evidence layer: Proballers, RealGM, BasketNews, Basketball Sphere and DailyIL. SportsAPI is no longer required, configured, or queried by the dashboard.

## Data flow
- The service runs the Apify actor `panix~flashscore-scraper` for basketball, requesting lineups and missing-player details.
- The actor collects today and tomorrow in `DISPLAY_TIMEZONE`.
- The first refresh starts shortly after startup; later refreshes run every four hours.
- Successful snapshots are persisted in `/data/injuries.sqlite3` on the Railway volume.
- The dashboard reads cached Flashscore fixtures and retains the Flashscore match ID through the match page and report endpoint. It does not join Flashscore matches to SportsAPI fixture IDs.
- Failed or empty refreshes preserve the last successful snapshot.
- A separate website crawler discovers same-domain pages through robots.txt, sitemap files and editorial links. It classifies basketball/injury-related article evidence and stores the source URL, title, publication metadata and a bounded text extract in the same persistent SQLite database.
- Website sources refresh every 15 minutes, independently of Flashscore. A failure at one website does not stop the other four. Administrator diagnostics are available at `/api/admin/injury-sources`.

## Injury website evidence and current limitations
- Website article discovery is not equivalent to a verified player-availability record. This first ingestion phase stores and classifies source evidence; it does not guess player names, teams, statuses or return dates from unstructured prose.
- Website articles are not yet merged into match-level injury reports. That requires a separate entity-resolution and evidence-validation phase, including conflict handling and freshness rules.
- The crawler uses conservative same-domain discovery, a maximum of 80 candidate URLs and a 15-article cap per source per refresh, with a short delay between page requests. Limits can be tuned after observing actual source coverage and server load.
- All five sites are crawled as discovery sources. Pages are retained only when page content matches basketball and injury/availability signals. A low count is coverage evidence, not proof that a site has no relevant data.

## Coverage semantics
Flashscore does not expose injury reports or lineups for every competition or match. `source_has_no_details` means the match exists in the Flashscore snapshot but no detail sections were returned. `match_not_found` means the match ID is not in the stored snapshot. Neither status means that every player is healthy. Availability ranking is a status-severity heuristic, not a measured player-importance model.

## Railway setup
Required variables:
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_ADMIN_ID`
- 
- `WEBAPP_URL`
- `APIFY_API_TOKEN`

Optional variables:
- `DISPLAY_TIMEZONE` (defaults to `Europe/Warsaw`)
- `SESSION_DAYS` (defaults to 7)
- `AUTH_DATABASE_PATH` (defaults to `/data/auth.sqlite3`)
- `CONTACT_USERNAME`

Attach a Railway Volume mounted at `/data`. Check `/healthz`, `/readyz`, `/api/games`, and match reports after deployment. Never paste API tokens into source code, screenshots, or chat.

## Apify usage and cost
The actor is configured for up to 1,000 basketball events across today and tomorrow, with match lineups and missing-player details enabled. Apify pricing is event-based and depends on how many events and detail sections are returned. Review current actor pricing and set an Apify run cost limit before increasing the cap or refresh frequency. The app does not start paid scrapes in response to individual customer page loads.

## Dashboard
The member dashboard supports league-grouped fixtures, client-side search and sorting, match-specific absence reports, and a top-injuries index. The app exposes `/healthz` for liveness and `/readyz` for readiness. Account expiry cleanup runs automatically.


## Telegram admin access and Web App
- The Telegram bot is an admin entry point only. It does not generate or send betting picks.
- `/start` is restricted to the configured administrator IDs and opens the existing Telegram Web App.
- Set `TELEGRAM_ADMIN_IDS` to a comma-separated list of Telegram numeric user IDs (for example: `123456789,987654321`). The legacy `TELEGRAM_ADMIN_ID` remains supported for a single administrator.
- Set `WEBAPP_URL` to the HTTPS Railway public URL of this service. The Web App is served by the FastAPI app at `/`; the admin tools are served at `/admin`.

- No Telegram channel/chat ID is required: outbound report publishing has been removed from the bot.
