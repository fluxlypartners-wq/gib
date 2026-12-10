# Basketball Injury Intelligence

A Telegram Mini App and web dashboard for basketball fixtures, lineups, player availability and injury evidence.

## Data pipeline

- Flashscore is collected directly; no Apify actor or third-party scraping token is used.
- Flashscore provides match identity, competition, status, confirmed/predicted lineups and any missing-player details exposed by its match feed.
- Today's and tomorrow's basketball fixtures are refreshed every four hours and persisted in `/data/injuries.sqlite3`.
- The official-league article crawler runs independently every 15 minutes. A failed source does not stop other sources.
- Official league pages and independent reporting are stored as evidence. Exact player/team matches from official articles can enrich a match report when the player is already present in Flashscore lineup data and an availability signal appears close to the player's name.
- The extraction is deliberately conservative: it does not invent a player, team, status or return date from a generic injury mention. Independent media remains corroboration and is not promoted to an official report.
- Source identities, URLs and scraper diagnostics are administrator-only. Member responses strip provider/source metadata.

## Official source registry

The official-source registry covers NBA, WNBA, EuroLeague, FIBA, NCAA Division I, Spain ACB, Australia NBL, Italy LBA, Germany BBL, France LNB, Turkey BSL, Greece GBL, Lithuania LKL, Japan B.League, Korea KBL, BNXT, ABA League, Puerto Rico BSN, Brazil NBB, Philippines PBA, Israel Winner League, Poland PLK, the Latvian-Estonian league and Portugal FPB.

This registry is a growing directory, not a claim that every competition has a central injury report. Many domestic leagues publish availability only in club announcements, match previews or local-language news. Flashscore competition coverage can therefore be broader than verified official injury-report coverage. A league with no extracted report is not confirmed injury-free.

## Admin diagnostics

- `/api/admin/injury-sources`: per-source crawl health and article counts.
- `/api/admin/scraper-status`: Flashscore snapshot and injury-source health.
- `/api/admin/matches`: current match snapshot with match details.
- `/api/admin/articles`: stored article evidence.
- `/api/admin/injuries`: availability index.

All admin endpoints require valid Telegram Web App authorization for a configured administrator.

## Railway setup

Required variables:
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_ADMIN_IDS` (comma-separated numeric Telegram IDs) or legacy `TELEGRAM_ADMIN_ID`
- `WEBAPP_URL` (HTTPS)

Optional variables:
- `DISPLAY_TIMEZONE` (defaults to `Europe/Warsaw`)
- `SESSION_DAYS` (defaults to 7)
- `AUTH_DATABASE_PATH` (defaults to `/data/auth.sqlite3`)
- `CONTACT_USERNAME`

Attach a Railway Volume mounted at `/data`. Check `/healthz`, `/readyz`, `/api/games` and match reports after deployment. Never paste API tokens into source code, screenshots or chat.

## Dashboard

The member dashboard supports league-grouped fixtures, client-side search and sorting, match-specific availability reports, lineups and an injury index. The Telegram bot is an admin entry point only; it does not publish betting picks or channel reports.
