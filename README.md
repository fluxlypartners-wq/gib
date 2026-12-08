# Basketball Injury Intelligence — Flashscore

Flashscore is the sole production data provider for basketball fixtures, match identity, missing-player reports and lineups. SportsAPI is no longer required, configured, or queried by the dashboard.

## Data flow
- The service runs the Apify actor `panix~flashscore-scraper` for basketball, requesting lineups and missing-player details.
- The actor collects today and tomorrow in `DISPLAY_TIMEZONE`.
- The first refresh starts shortly after startup; later refreshes run every four hours.
- Successful snapshots are persisted in `/data/injuries.sqlite3` on the Railway volume.
- The dashboard reads cached Flashscore fixtures and retains the Flashscore match ID through the match page and report endpoint. It does not join Flashscore matches to SportsAPI fixture IDs.
- Failed or empty refreshes preserve the last successful snapshot.

## Coverage semantics
Flashscore does not expose injury reports or lineups for every competition or match. `source_has_no_details` means the match exists in the Flashscore snapshot but no detail sections were returned. `match_not_found` means the match ID is not in the stored snapshot. Neither status means that every player is healthy. Availability ranking is a status-severity heuristic, not a measured player-importance model.

## Railway setup
Required variables:
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_ADMIN_ID`
- `TELEGRAM_CHAT_ID`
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
