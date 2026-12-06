
from datetime import datetime
from zoneinfo import ZoneInfo


LABELS = {
    "out": "🔴 OUT",
    "doubtful": "🟠 DOUBTFUL",
    "questionable": "🟡 QUESTIONABLE",
    "day to day": "🟡 DAY-TO-DAY",
    "day_to_day": "🟡 DAY-TO-DAY",
    "probable": "🟢 PROBABLE",
    "available": "🟢 AVAILABLE",
    "ir": "🔴 IR",
    "injured reserve": "🔴 INJURED RESERVE",
}


def status_label(value):
    key = str(value or "unknown").strip().lower().replace("-", " ")
    return LABELS.get(key, f"⚪ {str(value or 'UNKNOWN').upper()}")


def teams(f):
    home = (
        f.get("homeTeam")
        or f.get("home")
        or f.get("home_team")
        or {}
    )

    away = (
        f.get("awayTeam")
        or f.get("away")
        or f.get("away_team")
        or {}
    )

    if isinstance(home, dict):
        home = home.get("name") or home.get("shortName") or "TBD"

    if isinstance(away, dict):
        away = away.get("name") or away.get("shortName") or "TBD"

    return str(home), str(away)


def chunks(text, limit=3800):
    output = []
    current = ""

    for line in text.splitlines():
        if len(current) + len(line) + 1 > limit:
            if current.strip():
                output.append(current.strip())
            current = ""

        current += line + "\n"

    if current.strip():
        output.append(current.strip())

    return output


def format_fixtures(fixtures, timezone_name):
    if not fixtures:
        return ["🏀 No basketball games found for this date."]

    tz = ZoneInfo(timezone_name)
    lines = ["🏀 BASKETBALL FIXTURES", ""]

    for fixture in fixtures:
        home, away = teams(fixture)

        league = fixture.get("league") or {}
        if not isinstance(league, dict):
            league = {}

        start = fixture.get("startTime") or ""

        try:
            start = (
                datetime.fromisoformat(
                    start.replace("Z", "+00:00")
                )
                .astimezone(tz)
                .strftime("%H:%M")
            )
        except (ValueError, TypeError, AttributeError):
            start = str(start or "TBD")

        status = fixture.get("status") or {}

        if isinstance(status, dict):
            game_status = (
                status.get("description")
                or status.get("type")
                or "Unknown"
            )
        else:
            game_status = str(status)

        lines.append(
            f"🏆 {league.get('name', 'Unknown league')}\n"
            f"🏠 {home} — {away}\n"
            f"🕒 {start} · {game_status}\n"
        )

    return chunks("\n".join(lines))


def format_injuries(rows):
    if not rows:
        return [
            "🟢 No reported injuries found in the leagues "
            "where injury reports were available.\n\n"
            "Note: An empty report does not necessarily mean "
            "all players are healthy."
        ]

    lines = ["🏥 BASKETBALL INJURY REPORT", ""]

    sorted_rows = sorted(
        rows,
        key=lambda item: (
            item.get("_league_name", ""),
            (item.get("team") or {}).get("name", "")
            if isinstance(item.get("team"), dict)
            else "",
        ),
    )

    for item in sorted_rows:
        player = item.get("player") or {}
        team = item.get("team") or {}

        if not isinstance(player, dict):
            player = {}

        if not isinstance(team, dict):
            team = {}

        lines.append(
            f"{status_label(item.get('status'))}\n"
            f"👤 {player.get('name', 'Unknown player')}\n"
            f"🏀 {team.get('name', 'Unknown team')}\n"
            f"🏆 {item.get('_league_name', 'Unknown league')}\n"
            f"🩹 {item.get('reason') or 'No injury description'}\n"
            f"📅 Since: {item.get('since') or '—'} "
            f"· Until: {item.get('until') or 'Not specified'}\n"
        )

    return chunks("\n".join(lines))
