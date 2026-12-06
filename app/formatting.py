from datetime import datetime
from zoneinfo import ZoneInfo

LABELS = {
    "out": "🔴 OUT", "doubtful": "🟠 DOUBTFUL",
    "questionable": "🟡 QUESTIONABLE", "day to day": "🟡 DAY-TO-DAY",
    "day_to_day": "🟡 DAY-TO-DAY", "probable": "🟢 PROBABLE",
    "available": "🟢 AVAILABLE", "ir": "🔴 IR",
    "injured reserve": "🔴 INJURED RESERVE",
}

def status_label(value):
    key = str(value or "unknown").strip().lower().replace("-", " ")
    return LABELS.get(key, f"⚪ {value or 'UNKNOWN'}")

def teams(f):
    home = f.get("homeTeam") or f.get("home") or f.get("home_team") or {}
    away = f.get("awayTeam") or f.get("away") or f.get("away_team") or {}
    if isinstance(home, dict): home = home.get("name") or home.get("shortName") or "TBD"
    if isinstance(away, dict): away = away.get("name") or away.get("shortName") or "TBD"
    return str(home), str(away)

def chunks(text, limit=3800):
    out, current = [], ""
    for line in text.splitlines():
        if len(current) + len(line) + 1 > limit:
            out.append(current)
            current = ""
        current += line + "\n"
    if current.strip(): out.append(current)
    return out

def format_fixtures(fixtures, timezone_name):
    if not fixtures: return ["🏀 Brak meczów koszykarskich na ten dzień."]
    tz = ZoneInfo(timezone_name)
    lines = ["🏀 MECZE KOSZYKÓWKI", ""]
    for f in fixtures:
        home, away = teams(f)
        league = f.get("league") or {}
        start = f.get("startTime") or ""
        try:
            start = datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone(tz).strftime("%H:%M")
        except Exception:
            start = start or "TBD"
        status = f.get("status") or {}
        lines.append(f"🏆 {league.get('name', 'Unknown league')}\n🏠 {home} — {away}\n🕒 {start} · {status.get('description') or status.get('type') or '?'}\n")
    return chunks("\n".join(lines))

def format_injuries(rows):
    if not rows:
        return ["🟢 Brak zgłoszonych kontuzji w ligach, dla których dostępny był raport. Brak raportu nie oznacza, że wszyscy zawodnicy są zdrowi."]
    lines = ["🏥 RAPORT KONTUZJI", ""]
    for item in sorted(rows, key=lambda x: (x.get("_league_name", ""), (x.get("team") or {}).get("name", ""))):
        p, t = item.get("player") or {}, item.get("team") or {}
        lines.append(
            f"{status_label(item.get('status'))}\n"
            f"👤 {p.get('name', 'Unknown player')}\n"
            f"🏀 {t.get('name', 'Unknown team')}\n"
            f"🏆 {item.get('_league_name', 'Unknown league')}\n"
            f"🩹 {item.get('reason') or 'Brak opisu'}\n"
            f"📅 Od: {item.get('since') or '—'} · Do: {item.get('until') or '—'}\n"
        )
    return chunks("\n".join(lines))
