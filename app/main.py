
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
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
)

import aiosqlite
import uvicorn

from app.auth_store import AuthStore
from app.config import load_settings
from app.providers.flashscore import FlashscoreBasketballProvider
from app.providers.injury_sources import BasketballInjurySources


# --------------------------------------------------
# LOGGING
# --------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

logger = logging.getLogger("injury-bot")
# HTTP clients can include Telegram bot tokens in request URLs at INFO level.
# Keep transport logs quiet and never log Telegram request exception URLs.
for _noisy_logger in ("httpx", "httpcore", "telegram", "telegram.ext"):
    logging.getLogger(_noisy_logger).setLevel(logging.WARNING)


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

settings = load_settings()


class SecretRedactionFilter(logging.Filter):
    def __init__(self, secrets_to_redact: list[str]):
        super().__init__()
        self.secrets_to_redact = [value for value in secrets_to_redact if value]

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            for secret in self.secrets_to_redact:
                message = message.replace(secret, "[REDACTED]")
            record.msg = message
            record.args = ()
        except Exception:
            record.msg = "[log message redacted due to formatting error]"
            record.args = ()
        return True


_secret_filter = SecretRedactionFilter([
    settings.telegram_bot_token,
])
for _handler in logging.getLogger().handlers:
    _handler.addFilter(_secret_filter)

TELEGRAM_INIT_DATA_MAX_AGE_SECONDS = 3600

auth = AuthStore(settings.auth_database_path, settings.session_days)
flashscore = FlashscoreBasketballProvider("", str(Path(settings.auth_database_path).with_name("injuries.sqlite3")))
injury_sources = BasketballInjurySources(str(Path(settings.auth_database_path).with_name("injuries.sqlite3")))

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"

SUPPORTED_LANGUAGES = {
    "en",
    "pl",
    "es",
    "it",
    "ru",
    "fr",
}


# --------------------------------------------------
# BACKEND TRANSLATIONS
# --------------------------------------------------

TRANSLATIONS = {
    "en": {
        "report_title": "🏀 BASKETBALL INJURY REPORT",
        "no_injuries": "No reported injuries found for this league.",
        "source": "Source",
        "unknown_league": "Unknown league",
        "unknown_team": "Unknown team",
        "unknown_player": "Unknown player",
        "not_specified": "Not specified",
        "fixtures_unavailable": "Fixtures are temporarily unavailable.",
        "injuries_unavailable": "Injury data is temporarily unavailable.",
        "provider_error": "The injury provider returned an error. Please try again later.",
        "match_not_found": "Match not found. Refresh the fixtures list.",
        "login_required": "Please log in.",
        "session_expired": "Session expired or license inactive.",
        "invalid_login": "Invalid username or password.",
        "activation_required": "Activation code is required.",
        "invalid_activation": "Invalid activation code.",
        "license_expired": "Your license has expired.",
        "account_revoked": "This account has been revoked.",
        "telegram_required": "Telegram authorization required.",
        "admin_required": "Administrator access required.",
        "giveaway_success": "Giveaway accounts generated successfully.",
        "giveaway_error": "Could not generate giveaway accounts.",
    },
    "pl": {
        "report_title": "🏀 RAPORT KONTUZJI KOSZYKARSKICH",
        "no_injuries": "Nie znaleziono zgłoszonych kontuzji w tej lidze.",
        "source": "Źródło",
        "unknown_league": "Nieznana liga",
        "unknown_team": "Nieznana drużyna",
        "unknown_player": "Nieznany zawodnik",
        "not_specified": "Nie podano",
        "fixtures_unavailable": "Mecze są tymczasowo niedostępne.",
        "injuries_unavailable": "Dane o kontuzjach są tymczasowo niedostępne.",
        "provider_error": "Dostawca danych o kontuzjach zwrócił błąd. Spróbuj ponownie później.",
        "match_not_found": "Nie znaleziono meczu. Odśwież listę spotkań.",
        "login_required": "Zaloguj się.",
        "session_expired": "Sesja wygasła lub licencja jest nieaktywna.",
        "invalid_login": "Nieprawidłowy login lub hasło.",
        "activation_required": "Kod aktywacyjny jest wymagany.",
        "invalid_activation": "Nieprawidłowy kod aktywacyjny.",
        "license_expired": "Twoja licencja wygasła.",
        "account_revoked": "To konto zostało zablokowane.",
        "telegram_required": "Wymagana autoryzacja Telegram.",
        "admin_required": "Wymagany dostęp administratora.",
        "giveaway_success": "Konta konkursowe zostały wygenerowane.",
        "giveaway_error": "Nie udało się wygenerować kont konkursowych.",
    },
    "es": {
        "report_title": "🏀 INFORME DE LESIONES DE BALONCESTO",
        "no_injuries": "No se encontraron lesiones reportadas para esta liga.",
        "source": "Fuente",
        "unknown_league": "Liga desconocida",
        "unknown_team": "Equipo desconocido",
        "unknown_player": "Jugador desconocido",
        "not_specified": "No especificado",
        "fixtures_unavailable": "Los partidos no están disponibles temporalmente.",
        "injuries_unavailable": "Los datos de lesiones no están disponibles temporalmente.",
        "provider_error": "El proveedor de lesiones devolvió un error. Inténtalo más tarde.",
        "match_not_found": "Partido no encontrado. Actualiza la lista.",
        "login_required": "Inicia sesión.",
        "session_expired": "La sesión ha caducado o la licencia no está activa.",
        "invalid_login": "Usuario o contraseña incorrectos.",
        "activation_required": "Se requiere un código de activación.",
        "invalid_activation": "Código de activación incorrecto.",
        "license_expired": "Tu licencia ha caducado.",
        "account_revoked": "Esta cuenta ha sido revocada.",
        "telegram_required": "Se requiere autorización de Telegram.",
        "admin_required": "Se requiere acceso de administrador.",
        "giveaway_success": "Las cuentas del sorteo se han generado correctamente.",
        "giveaway_error": "No se pudieron generar las cuentas del sorteo.",
    },
    "it": {
        "report_title": "🏀 RAPPORTO INFORTUNI BASKET",
        "no_injuries": "Nessun infortunio segnalato per questo campionato.",
        "source": "Fonte",
        "unknown_league": "Campionato sconosciuto",
        "unknown_team": "Squadra sconosciuta",
        "unknown_player": "Giocatore sconosciuto",
        "not_specified": "Non specificato",
        "fixtures_unavailable": "Le partite non sono temporaneamente disponibili.",
        "injuries_unavailable": "I dati sugli infortuni non sono temporaneamente disponibili.",
        "provider_error": "Il fornitore dei dati sugli infortuni ha restituito un errore. Riprova più tardi.",
        "match_not_found": "Partita non trovata. Aggiorna l'elenco.",
        "login_required": "Effettua l'accesso.",
        "session_expired": "Sessione scaduta o licenza non attiva.",
        "invalid_login": "Nome utente o password non validi.",
        "activation_required": "È richiesto un codice di attivazione.",
        "invalid_activation": "Codice di attivazione non valido.",
        "license_expired": "La tua licenza è scaduta.",
        "account_revoked": "Questo account è stato revocato.",
        "telegram_required": "È richiesta l'autorizzazione Telegram.",
        "admin_required": "È richiesto l'accesso amministratore.",
        "giveaway_success": "Gli account del giveaway sono stati generati.",
        "giveaway_error": "Impossibile generare gli account del giveaway.",
    },
    "ru": {
        "report_title": "🏀 ОТЧЁТ О ТРАВМАХ В БАСКЕТБОЛЕ",
        "no_injuries": "Для этой лиги не найдено сообщений о травмах.",
        "source": "Источник",
        "unknown_league": "Неизвестная лига",
        "unknown_team": "Неизвестная команда",
        "unknown_player": "Неизвестный игрок",
        "not_specified": "Не указано",
        "fixtures_unavailable": "Матчи временно недоступны.",
        "injuries_unavailable": "Данные о травмах временно недоступны.",
        "provider_error": "Поставщик данных о травмах вернул ошибку. Попробуйте позже.",
        "match_not_found": "Матч не найден. Обновите список матчей.",
        "login_required": "Войдите в систему.",
        "session_expired": "Сессия истекла или лицензия неактивна.",
        "invalid_login": "Неверное имя пользователя или пароль.",
        "activation_required": "Требуется код активации.",
        "invalid_activation": "Неверный код активации.",
        "license_expired": "Срок действия вашей лицензии истёк.",
        "account_revoked": "Эта учётная запись заблокирована.",
        "telegram_required": "Требуется авторизация Telegram.",
        "admin_required": "Требуется доступ администратора.",
        "giveaway_success": "Аккаунты для розыгрыша успешно созданы.",
        "giveaway_error": "Не удалось создать аккаунты для розыгрыша.",
    },
    "fr": {
        "report_title": "🏀 RAPPORT DES BLESSURES DE BASKETBALL",
        "no_injuries": "Aucune blessure signalée pour cette ligue.",
        "source": "Source",
        "unknown_league": "Ligue inconnue",
        "unknown_team": "Équipe inconnue",
        "unknown_player": "Joueur inconnu",
        "not_specified": "Non précisé",
        "fixtures_unavailable": "Les matchs sont temporairement indisponibles.",
        "injuries_unavailable": "Les données sur les blessures sont temporairement indisponibles.",
        "provider_error": "Le fournisseur de données sur les blessures a renvoyé une erreur. Réessayez plus tard.",
        "match_not_found": "Match introuvable. Actualisez la liste.",
        "login_required": "Veuillez vous connecter.",
        "session_expired": "Session expirée ou licence inactive.",
        "invalid_login": "Nom d'utilisateur ou mot de passe invalide.",
        "activation_required": "Un code d'activation est requis.",
        "invalid_activation": "Code d'activation invalide.",
        "license_expired": "Votre licence a expiré.",
        "account_revoked": "Ce compte a été révoqué.",
        "telegram_required": "Autorisation Telegram requise.",
        "admin_required": "Accès administrateur requis.",
        "giveaway_success": "Les comptes du concours ont été générés.",
        "giveaway_error": "Impossible de générer les comptes du concours.",
    },
}


def normalize_language(language: str | None) -> str:
    if not language:
        return "en"

    language = language.strip().lower().replace("_", "-")
    language = language.split("-")[0]

    return (
        language
        if language in SUPPORTED_LANGUAGES
        else "en"
    )


def tr(language: str | None, key: str) -> str:
    language = normalize_language(language)

    return TRANSLATIONS[language].get(
        key,
        TRANSLATIONS["en"].get(key, key),
    )


def localized_auth_error(error: str, language: str | None) -> str:
    """
    Translate common authentication errors from AuthStore.
    Unknown validation messages remain unchanged.
    """

    mapping = {
        "Invalid username or password.": "invalid_login",
        "Activation code is required.": "activation_required",
        "Invalid activation code.": "invalid_activation",
        "Your license has expired.": "license_expired",
        "This account has been revoked.": "account_revoked",
    }

    key = mapping.get(error)

    if key:
        return tr(language, key)

    return error


# --------------------------------------------------
# FASTAPI
# --------------------------------------------------

api = FastAPI(title="Sports Injury Report API")

telegram_app = None
web_server = None
web_task = None
startup_ready = False
expiry_cleanup_task: asyncio.Task | None = None
admin_refresh_task: asyncio.Task | None = None
admin_refresh_status = {
    "state": "idle", "started_at": None, "finished_at": None,
    "matches": None, "articles": None, "error": None,
}


# --------------------------------------------------
# CACHE
# --------------------------------------------------

fixture_cache = {
    "expires": 0,
    "data": None,
    "pagination": {"pages": 0, "complete": False},
}
fixture_lock = asyncio.Lock()
report_cache = {}
injury_index_cache = {"expires": 0, "data": None}
injury_index_lock = asyncio.Lock()
injury_index_task_lock = asyncio.Lock()
injury_index_task: asyncio.Task | None = None
match_injury_refresh_tasks: dict[int, asyncio.Task] = {}
match_injury_refresh_failures: dict[int, float] = {}

CACHE_SECONDS = 300
INJURY_INDEX_CACHE_SECONDS = 900
INJURY_INDEX_DB_PATH = str(Path(settings.auth_database_path).with_name('injuries.sqlite3'))


# --------------------------------------------------
# REQUEST MODELS
# --------------------------------------------------

class LoginRequest(BaseModel):
    username: str
    password: str
    activation_code: str = ""
    access_key: str = ""


class CreateGeneratedAccountRequest(BaseModel):
    username: str
    duration_days: int = Field(ge=1, le=3650)


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=6, max_length=128)


class CreateUserRequest(BaseModel):
    username: str
    password: str
    duration_days: int = Field(ge=1, le=3650)


class ExtendUserRequest(BaseModel):
    days: int = Field(ge=1, le=3650)


class GiveawayRequest(BaseModel):
    quantity: int = Field(ge=1, le=100)
    code_length: int = Field(ge=8, le=32)
    duration_days: int = Field(default=30, ge=1, le=3650)


# --------------------------------------------------
# TELEGRAM ADMIN AUTHENTICATION
# --------------------------------------------------

def verify_telegram_init_data(init_data: str) -> dict:

    if not init_data:
        raise HTTPException(
            status_code=401,
            detail="Telegram authorization required.",
        )
    if len(init_data) > 8192:
        raise HTTPException(status_code=401, detail="Invalid Telegram authorization data.")

    try:
        pairs = parse_qsl(
            init_data,
            keep_blank_values=True,
            strict_parsing=True,
        )

        values = {}

        for key, value in pairs:
            if key in values:
                raise ValueError("Duplicate Telegram field.")

            values[key] = value

        received_hash = values.pop("hash")

    except (ValueError, KeyError):
        raise HTTPException(
            status_code=401,
            detail="Invalid Telegram authorization data.",
        )

    data_check_string = "\n".join(
        f"{key}={value}"
        for key, value in sorted(values.items())
    )

    secret_key = hmac.new(
        b"WebAppData",
        settings.telegram_bot_token.encode("utf-8"),
        hashlib.sha256,
    ).digest()

    calculated_hash = hmac.new(
        secret_key,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(
        calculated_hash,
        received_hash,
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid Telegram signature.",
        )

    try:
        auth_date = int(values.get("auth_date", "0"))

    except ValueError:
        raise HTTPException(
            status_code=401,
            detail="Invalid Telegram authorization date.",
        )

    current_time = int(time.time())

    if (
        auth_date <= 0
        or current_time - auth_date > TELEGRAM_INIT_DATA_MAX_AGE_SECONDS
        or auth_date > current_time + 60
    ):
        raise HTTPException(
            status_code=401,
            detail="Telegram authorization expired. Reopen the Mini App.",
        )

    try:
        user = json.loads(values["user"])
        user_id = int(user["id"])

    except (
        KeyError,
        ValueError,
        TypeError,
        json.JSONDecodeError,
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid Telegram user.",
        )

    configured_admin_ids = getattr(settings, "telegram_admin_ids", None)
    if configured_admin_ids is None:
        configured_admin_ids = {getattr(settings, "telegram_admin_id", 0)}
    if user_id not in configured_admin_ids:
        logger.warning(
            "Admin access denied. Telegram ID: %s",
            user_id,
        )

        raise HTTPException(
            status_code=403,
            detail="Administrator access required.",
        )

    logger.info(
        "Administrator authenticated: %s",
        user_id,
    )

    return user


def require_admin(init_data: str | None) -> dict:

    if not init_data:
        raise HTTPException(
            status_code=401,
            detail="Telegram authorization required.",
        )

    return verify_telegram_init_data(init_data)


# --------------------------------------------------
# MEMBER AUTHENTICATION
# --------------------------------------------------

def require_member(authorization: str | None) -> dict:

    if (
        not authorization
        or not authorization.startswith("Bearer ")
    ):
        raise HTTPException(
            status_code=401,
            detail="Please log in.",
        )

    token = authorization[7:].strip()

    user = auth.authenticate(token)

    if not user:
        raise HTTPException(
            status_code=401,
            detail="Session expired or license inactive.",
        )

    return user


async def persist_injury_index_cache(data: dict) -> None:
    Path(INJURY_INDEX_DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(INJURY_INDEX_DB_PATH, timeout=30) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("""CREATE TABLE IF NOT EXISTS injury_index_cache (
            cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at INTEGER NOT NULL
        )""")
        await db.execute("""INSERT INTO injury_index_cache(cache_key,payload,updated_at)
            VALUES('latest',?,?) ON CONFLICT(cache_key) DO UPDATE SET
            payload=excluded.payload,updated_at=excluded.updated_at""",
            (json.dumps(data, ensure_ascii=False, separators=(",", ":")), int(data.get("last_updated") or time.time())))
        await db.commit()


async def restore_injury_index_cache() -> bool:
    try:
        async with aiosqlite.connect(INJURY_INDEX_DB_PATH, timeout=10) as db:
            row = await (await db.execute(
                "SELECT payload,updated_at FROM injury_index_cache WHERE cache_key='latest'"
            )).fetchone()
        if not row:
            return False
        data = json.loads(row[0])
        if not isinstance(data, dict) or not isinstance(data.get("injuries"), list):
            return False
        updated = int(row[1] or data.get("last_updated") or 0)
        age = max(0, int(time.time()) - updated)
        injury_index_cache.update({
            "data": {**data, "loading": False, "cache_age_seconds": age},
            "expires": time.time() + max(0, INJURY_INDEX_CACHE_SECONDS - age),
        })
        logger.info("Restored cloud injury index: %s records, cache age %ss.", len(data["injuries"]), age)
        return True
    except Exception:
        logger.exception("Could not restore persisted injury index cache.")
        return False


async def schedule_injury_index_refresh() -> bool:
    global injury_index_task
    async with injury_index_task_lock:
        if injury_index_task is not None and not injury_index_task.done():
            return False
        cached = injury_index_cache.get("data")
        if cached is not None:
            injury_index_cache["data"] = {**cached, "loading": True}
        injury_index_task = asyncio.create_task(_refresh_injury_index_data())
        return True


def hide_source_metadata(value):
    """Strip crawler/provider identities from every member-facing payload."""
    if isinstance(value, dict):
        return {
            key: hide_source_metadata(item)
            for key, item in value.items()
            if key not in {"source", "_source", "root_url"}
        }
    if isinstance(value, list):
        return [hide_source_metadata(item) for item in value]
    return value


# --------------------------------------------------
# FIXTURE NORMALIZATION
# --------------------------------------------------

def normalize_fixture(fixture: dict) -> dict:
    if not isinstance(fixture, dict):
        raise ValueError("Fixture must be an object.")
    league = fixture.get("league") if isinstance(fixture.get("league"), dict) else {}
    home = fixture.get("home") if isinstance(fixture.get("home"), dict) else {}
    away = fixture.get("away") if isinstance(fixture.get("away"), dict) else {}
    status = fixture.get("status") or {}

    if isinstance(status, dict):
        status = (
            status.get("name")
            or status.get("shortName")
            or "Scheduled"
        )

    return {
        "id": str(fixture.get("id") or ""),
        "league_id": str(league.get("id") or ""),
        "league": str(league.get("name") or "Unknown league"),
        "home": str(home.get("name") or "Home"),
        "home_id": str(home.get("id") or ""),
        "away": str(away.get("name") or "Away"),
        "away_id": str(away.get("id") or ""),
        "start_time": str(fixture.get("startTime")) if fixture.get("startTime") is not None else None,
        "status": str(status),
    }


# --------------------------------------------------
# FIXTURES
# --------------------------------------------------

async def get_today_fixtures(force_refresh: bool = False) -> list[dict]:
    async with fixture_lock:
        now = time.time()
        cached_data = fixture_cache["data"]
        if not force_refresh and cached_data is not None and fixture_cache["expires"] > now:
            return cached_data
        if not flashscore.enabled:
            # A previously collected Flashscore snapshot remains usable even if
            local_date = datetime.now(ZoneInfo(settings.timezone)).date().isoformat()
            try:
                persisted = await flashscore.get_fixtures(local_date=local_date)
            except Exception:
                persisted = []
            if persisted:
                _records, snapshot_meta = await flashscore.get_snapshot()
                fixture_cache.update({
                    "data": persisted,
                    "expires": now + 30,
                    "pagination": {
                        "pages": 1, "total": len(persisted), "complete": False,
                        "stale": True, "source": "Flashscore cached snapshot",
                        "fetched_at": snapshot_meta.get("fetched_at"),
                    },
                })
                return persisted
            if cached_data is not None:
                fixture_cache["pagination"] = {**fixture_cache.get("pagination", {}), "stale": True}
                fixture_cache["expires"] = now + 30
                return cached_data
            raise RuntimeError("Basketball match scraper has no saved snapshot yet; direct Flashscore refresh is pending.")
        local_date = datetime.now(ZoneInfo(settings.timezone)).date().isoformat()
        try:
            fixtures = await flashscore.get_fixtures(local_date=local_date)
            _records, snapshot_meta = await flashscore.get_snapshot()
            pagination = {
                "pages": 1 if fixtures else 0,
                "total": len(fixtures),
                "complete": bool(fixtures) and not snapshot_meta.get("stale", True),
                "stale": bool(snapshot_meta.get("stale", True)),
                "source": "Flashscore",
                "fetched_at": snapshot_meta.get("fetched_at"),
            }
        except Exception as exc:
            if cached_data is not None:
                logger.warning("Flashscore fixture refresh failed; serving last cached snapshot: %s", exc)
                fixture_cache["pagination"] = {**fixture_cache.get("pagination", {}), "stale": True}
                fixture_cache["expires"] = now + 30
                return cached_data
            logger.exception("Flashscore fixture feed failed.")
            raise RuntimeError("Flashscore fixture feed is unavailable.") from exc

        fixtures = [item for item in fixtures if isinstance(item, dict) and item.get("id")]
        fixtures.sort(key=lambda item: (str(item.get("league") or "").casefold(), item.get("start_time") or ""))
        fixture_cache.update({
            "data": fixtures,
            "expires": now + CACHE_SECONDS,
            "pagination": pagination,
        })
        return fixtures


# --------------------------------------------------
# INJURY REPORT FORMATTING
# --------------------------------------------------

def format_injury_report(
    fixture: dict,
    injuries: list[dict],
    language: str = "en",
) -> str:

    language = normalize_language(language)

    lines = [
        tr(language, "report_title"),
        "",
        f"🏆 {fixture['league']}",
        f"🏟 {fixture['away']} @ {fixture['home']}",
        "",
    ]

    if not injuries:
        lines.append(
            tr(language, "no_injuries")
        )

        return "\n".join(lines)

    grouped = {}

    for injury in injuries:

        team = injury.get("team") if isinstance(injury.get("team"), dict) else {}
        team_name = team.get("name") or tr(language, "unknown_team")

        grouped.setdefault(
            team_name,
            [],
        ).append(injury)

    for team_name, rows in grouped.items():

        lines.append(team_name.upper())

        for injury in rows:

            player = injury.get("player") if isinstance(injury.get("player"), dict) else {}
            name = player.get("name") or tr(language, "unknown_player")

            status = injury.get(
                "status",
                "Unknown",
            )

            reason = injury.get(
                "reason"
            ) or tr(language, "not_specified")

            # Player names, statuses and provider descriptions are kept
            # exactly as returned by the data provider.
            lines.append(
                f"• {name} — {status}"
            )

            lines.append(
                f"  {reason}"
            )

        lines.append("")

    sources = sorted({str(item.get("_source") or "Flashscore") for item in injuries})
    lines.append(
        f"{tr(language, 'source')}: {', '.join(sources) if sources else 'Flashscore'}"
    )

    return "\n".join(lines)


# --------------------------------------------------
# BUILD REPORT FOR SELECTED MATCH
# --------------------------------------------------

async def build_report(
    fixture_id: str,
    language: str = "en",
    wait_for_fresh: bool = False,
) -> dict:
    language = normalize_language(language)
    try:
        fixtures = await get_today_fixtures()
    except Exception as exc:
        logger.warning("Report fixtures unavailable: %s", exc)
        raise HTTPException(status_code=502, detail=tr(language, "fixtures_unavailable"))

    fixture = next((item for item in fixtures if item["id"] == fixture_id), None)
    if not fixture:
        raise HTTPException(status_code=404, detail=tr(language, "match_not_found"))

    league_id = str(fixture.get("league_id") or "")
    league_name = str(fixture.get("league") or f"League {league_id}")
    # Flashscore is authoritative for the match and its availability report.
    cached_injuries = []
    cache_fresh = True
    loading = False
    refresh_failed = False

    flashscore_details = {"lineups": None, "predicted_lineups": None, "details_status": "not_available"}
    try:
        flashscore_rows = await flashscore.injuries_for_fixtures([fixture])
        flashscore_details = await flashscore.details_for_fixture(fixture)
        if flashscore_rows:
            cached_injuries = list(cached_injuries) + flashscore_rows
    except Exception:
        logger.exception("Could not read the persisted Flashscore match snapshot.")

    participating_team_names = {
        str(fixture.get("home") or "").strip().casefold(),
        str(fixture.get("away") or "").strip().casefold(),
    }
    participating_team_ids = {
        str(fixture.get(key) or "").strip()
        for key in ("home_id", "away_id")
        if fixture.get(key)
    }
    match_injuries = []
    for row in cached_injuries:
        if not isinstance(row, dict):
            continue
        team = row.get("team") if isinstance(row.get("team"), dict) else {}
        team_id = str(team.get("id") or "").strip()
        team_name = str(team.get("name") or "").strip().casefold()
        normalized_participants = {
            flashscore._normalize_team_name(name) for name in participating_team_names if name
        }
        normalized_team = flashscore._normalize_team_name(team_name)
        flashscore_name_match = (
            row.get("_source") == "Flashscore"
            and normalized_team
            and normalized_team in normalized_participants
        )
        if (team_id and team_id in participating_team_ids) or (
            team_name in participating_team_names and (not team_id or row.get("_source") == "Flashscore")
        ) or flashscore_name_match:
            match_injuries.append(row)

    # Reuse the precomputed cloud injury index. Never rescan thousands of
    # articles synchronously when a member opens an individual match.
    indexed = injury_index_cache.get("data") or {}
    existing = {
        (flashscore._normalize_team_name((row.get("player") or {}).get("name") or ""),
         flashscore._normalize_team_name((row.get("team") or {}).get("name") or ""))
        for row in match_injuries
    }
    for item in indexed.get("injuries", []):
        team_name = str(item.get("team") or "")
        if team_name.casefold() not in participating_team_names:
            continue
        player_name = str(item.get("player") or "")
        identity = (flashscore._normalize_team_name(player_name),
                    flashscore._normalize_team_name(team_name))
        if not player_name or identity in existing:
            continue
        match_injuries.append({
            "player": {"name": player_name},
            "team": {"name": team_name},
            "status": item.get("status") or "Injury reported",
            "reason": item.get("reason") or "",
            "_source": "Cloud injury index",
        })
        existing.add(identity)

    report_text = format_injury_report(fixture, match_injuries, language)
    if loading:
        report_text = (
            f"🏀 {fixture['away']} @ {fixture['home']}\n"
            f"🏆 {league_name}\n\n"
            "Injury data is being collected in the background. This page will update automatically."
        )
    elif refresh_failed:
        report_text = (
            f"🏀 {fixture['away']} @ {fixture['home']}\n"
            f"🏆 {league_name}\n\n"
            "The injury provider did not return data. No injuries can be confirmed for this match yet."
        )
    elif not cache_fresh:
        report_text += "\n\n⚠️ Showing the last cached injury report while the provider refreshes it."

    report_status = (
        "loading" if loading else
        "error" if refresh_failed else
        "stale" if not cache_fresh else
        "reported" if cached_injuries else
        "no_report"
    )
    return {
        "fixture": fixture,
        "injuries": match_injuries,
        "lineups": flashscore_details.get("lineups"),
        "predicted_lineups": flashscore_details.get("predicted_lineups"),
        "details_status": flashscore_details.get("details_status"),
        "flashscore_match_id": flashscore_details.get("flashscore_match_id"),
        "stale": not cache_fresh and not loading,
        "loading": loading,
        "error": refresh_failed,
        "status": report_status,
        "checked_league_id": league_id,
        "text": report_text,
        "language": language,
    }


# --------------------------------------------------
# PUBLIC PAGES
# --------------------------------------------------

@api.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


@api.get("/admin")
async def admin_page():
    return FileResponse(WEB_DIR / "admin.html")


@api.get("/intel")
async def intel_mini_app():
    return FileResponse(WEB_DIR / "intel.html")


@api.get("/healthz")
async def health():
    return {"status": "ok"}


@api.get("/readyz")
async def readiness():
    if not startup_ready or web_server is None or not web_server.started:
        raise HTTPException(status_code=503, detail="Service is starting.")
    return {"status": "ready"}


# --------------------------------------------------
# PUBLIC CONFIG
# --------------------------------------------------

@api.get("/api/public-config")
async def public_config():
    return {
        "contact_username": settings.contact_username
    }


# --------------------------------------------------
# ADMIN SESSION CHECK
# --------------------------------------------------

@api.get("/api/admin/session")
async def admin_session(
    x_telegram_init_data: str | None = Header(default=None),
):
    telegram_user = require_admin(x_telegram_init_data)

    return {
        "authenticated": True,
        "is_admin": True,
        "telegram_user": {
            "id": telegram_user["id"],
            "username": telegram_user.get("username"),
            "first_name": telegram_user.get("first_name"),
        },
    }


@api.get("/api/admin/injury-sources")
async def admin_injury_sources(
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)
    return await injury_sources.status()

@api.get("/api/admin/scraper-status")
async def admin_scraper_status(
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)
    return {
        "matches": await flashscore.status(),
        "articles": await injury_sources.status(),
        "refresh": dict(admin_refresh_status),
    }


@api.get("/api/admin/matches")
async def admin_matches(
    x_telegram_init_data: str | None = Header(default=None),
    refresh: bool = Query(default=False),
):
    require_admin(x_telegram_init_data)
    try:
        fixtures = await get_today_fixtures(force_refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)[:240])
    records, _snapshot_meta = await flashscore.get_snapshot()
    records_by_id = {
        str(record.get("matchId") or record.get("id") or record.get("eventId") or ""): record
        for record in records if isinstance(record, dict)
    }
    games = []
    for fixture in fixtures:
        record = records_by_id.get(str(fixture.get("flashscore_match_id") or fixture.get("id") or ""))
        if record:
            details = {
                "lineups": flashscore._normalize_lineups(
                    record.get("lineups") or record.get("lineup") or record.get("confirmedLineups")
                ),
                "predicted_lineups": flashscore._normalize_lineups(
                    record.get("predictedLineups") or record.get("predicted_lineups")
                ),
                "details_status": str(record.get("detailsStatus") or (
                    "ok" if record.get("lineups") or record.get("predictedLineups") else "pending"
                )),
                "flashscore_match_id": record.get("matchId") or record.get("id") or record.get("eventId"),
            }
        else:
            details = {"lineups": None, "predicted_lineups": None, "details_status": "pending"}
        games.append({**fixture, **details})
    return {
        "games": games,
        "pagination": fixture_cache.get("pagination", {}),
        "scraper": await flashscore.status(),
    }


@api.get("/api/admin/report/{fixture_id}")
async def admin_match_report(
    fixture_id: str,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)
    return await build_report(fixture_id, "en")


async def _run_admin_refresh() -> None:
    global admin_refresh_task
    started = datetime.now(timezone.utc).isoformat()
    admin_refresh_status.update({
        "state": "running", "started_at": started, "finished_at": None,
        "matches": None, "articles": None, "error": None,
    })

    async def refresh_matches():
        if not flashscore.enabled:
            return {"enabled": True, "updated": False, "reason": "Direct Flashscore scraper is initializing"}
        try:
            return await flashscore.refresh()
        except Exception as exc:
            return {"enabled": True, "updated": False, "error": str(exc)[:240]}

    try:
        matches, articles = await asyncio.gather(
            refresh_matches(),
            injury_sources.refresh(),
            return_exceptions=True,
        )
        if isinstance(matches, Exception):
            matches = {"updated": False, "error": str(matches)[:240]}
        if isinstance(articles, Exception):
            articles = {"updated": False, "error": str(articles)[:240]}
        fixture_cache.update({"expires": 0, "data": None, "pagination": {"pages": 0, "complete": False}})
        admin_refresh_status.update({
            "state": "completed", "finished_at": datetime.now(timezone.utc).isoformat(),
            "matches": matches, "articles": {
                "articles_stored": articles.get("articles_stored", 0) if isinstance(articles, dict) else 0,
                "sources_checked": len(articles.get("sources", [])) if isinstance(articles, dict) else 0,
                "failed_sources": sum(1 for source in articles.get("sources", []) if source.get("error")) if isinstance(articles, dict) else 0,
                "error": articles.get("error") if isinstance(articles, dict) else str(articles)[:240],
            },
        })
    except Exception as exc:
        logger.exception("Manual admin scraper refresh failed.")
        admin_refresh_status.update({
            "state": "failed", "finished_at": datetime.now(timezone.utc).isoformat(),
            "error": str(exc)[:240],
        })
    finally:
        admin_refresh_task = None


@api.post("/api/admin/refresh")
async def admin_refresh(
    x_telegram_init_data: str | None = Header(default=None),
):
    global admin_refresh_task
    require_admin(x_telegram_init_data)
    if admin_refresh_task is not None and not admin_refresh_task.done():
        return {"started": False, "running": True, "refresh": dict(admin_refresh_status)}
    admin_refresh_status.update({
        "state": "running", "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None, "matches": None, "articles": None, "error": None,
    })
    admin_refresh_task = asyncio.create_task(_run_admin_refresh())
    return {"started": True, "running": True, "refresh": dict(admin_refresh_status)}


@api.get("/api/admin/injuries")
async def admin_injuries(
    x_telegram_init_data: str | None = Header(default=None),
    refresh: bool = Query(default=False),
):
    require_admin(x_telegram_init_data)
    cached = injury_index_cache.get("data")
    if refresh or cached is None or injury_index_cache.get("expires", 0) <= time.time():
        await schedule_injury_index_refresh()
    cached = injury_index_cache.get("data") or {
        "injuries": [], "partial": True, "loading": True, "errors": [], "last_updated": None,
    }
    task_running = injury_index_task is not None and not injury_index_task.done()
    return {**cached, "loading": task_running}


@api.get("/api/admin/articles")
async def admin_articles(
    x_telegram_init_data: str | None = Header(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    q: str = Query(default="", max_length=160),
    source: str = Query(default="", max_length=160),
):
    require_admin(x_telegram_init_data)
    return await injury_sources.articles(limit, offset, q, source)


# --------------------------------------------------
# MEMBER LOGIN
# --------------------------------------------------

@api.post("/api/login")
async def login(
    data: LoginRequest,
    x_ui_language: str = Header(default="en"),
):

    language = normalize_language(x_ui_language)

    try:
        token = await asyncio.to_thread(
            auth.login,
            data.username,
            data.password,
            data.activation_code,
            data.access_key,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=401,
            detail=localized_auth_error(str(exc), language),
        )

    return {"token": token}


@api.get("/api/me")
async def me(
    authorization: str | None = Header(default=None),
):
    user = await asyncio.to_thread(
        require_member,
        authorization,
    )

    return user


@api.post("/api/account/password")
async def change_member_password(
    data: ChangePasswordRequest,
    authorization: str | None = Header(default=None),
):
    user = await asyncio.to_thread(require_member, authorization)
    try:
        await asyncio.to_thread(auth.change_password, user["id"], data.current_password, data.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "reauth_required": True}


@api.post("/api/logout")
async def logout(
    authorization: str | None = Header(default=None),
):
    if (
        authorization
        and authorization.startswith("Bearer ")
    ):
        await asyncio.to_thread(
            auth.logout,
            authorization[7:].strip(),
        )

    return {"ok": True}


# --------------------------------------------------
# GAMES
# --------------------------------------------------

@api.get("/api/games")
async def games(
    authorization: str | None = Header(default=None),
    x_ui_language: str = Header(default="en"),
    refresh: bool = Query(default=False),
):
    language = normalize_language(x_ui_language)

    await asyncio.to_thread(
        require_member,
        authorization,
    )

    try:
        fixtures = await get_today_fixtures(force_refresh=refresh)

    except Exception:
        logger.exception("Unexpected error while preparing fixtures.")
        raise HTTPException(status_code=502, detail=tr(language, "fixtures_unavailable"))

    # Warm the persistent injury cache without delaying the fixtures response.
    global injury_index_task
    async with injury_index_task_lock:
        if injury_index_task is None or injury_index_task.done():
            injury_index_cache.update({
                "expires": time.time() + 30,
                "data": {**(injury_index_cache.get("data") or {"injuries": [], "partial": True, "errors": []}), "loading": True},
            })
            injury_index_task = asyncio.create_task(_refresh_injury_index_data())

    return hide_source_metadata({"games": fixtures, "pagination": fixture_cache.get("pagination", {"pages": 0, "complete": False})})


# --------------------------------------------------
# SELECTED MATCH REPORT
# --------------------------------------------------

async def collect_official_injury_rows(fixtures: list[dict]) -> list[dict]:
    """Join official league availability evidence to Flashscore player/team identities."""
    if not fixtures:
        return []
    try:
        snapshot, _meta = await flashscore.get_snapshot()
        records_by_id = {
            str(record.get("matchId") or record.get("id") or record.get("eventId")): record
            for record in snapshot
            if isinstance(record, dict)
            and (record.get("matchId") or record.get("id") or record.get("eventId"))
        }
        candidates = []
        team_names = set()
        for fixture in fixtures:
            league = str(fixture.get("league") or "Unknown league")
            for side in ("home", "away"):
                team_name = str(fixture.get(side) or "").strip()
                if team_name:
                    team_names.add(team_name)
                    # Register fixture teams independently of Flashscore lineup
                    # or match-detail availability.
                    candidates.append({
                        "player": "",
                        "team": team_name,
                        "league": league,
                    })
            match_id = str(fixture.get("flashscore_match_id") or fixture.get("id") or "")
            record = records_by_id.get(match_id)
            if not record:
                record = await flashscore.match_record_for_fixture(fixture)
            if not record:
                continue
            details = record.get("details") if isinstance(record.get("details"), dict) else {}
            lineup_payloads = (
                record.get("lineups") or record.get("lineup")
                or record.get("confirmedLineups") or details.get("lineups"),
                record.get("predictedLineups") or record.get("predicted_lineups")
                or details.get("predictedLineups") or details.get("predicted_lineups"),
            )
            lineups_to_check = [
                flashscore._normalize_lineups(payload)
                for payload in lineup_payloads if payload
            ]
            for side in ("home", "away"):
                team_name = str(fixture.get(side) or "").strip()
                seen_players = set()
                for lineups in lineups_to_check:
                    for player in flashscore.lineup_players(lineups, side):
                        player_name = (
                            player.get("name") or player.get("listName")
                            or player.get("playerName") or player.get("title")
                        )
                        identity = str(player.get("id") or player_name or "").casefold()
                        if player_name and team_name and identity not in seen_players:
                            candidates.append({
                                "player": str(player_name),
                                "team": team_name,
                                "league": league,
                            })
                            seen_players.add(identity)
        official = await injury_sources.records_for_match_candidates(candidates)
        official.extend(await injury_sources.structured_records_for_teams(sorted(team_names)))
        merged = {}
        for row in official:
            player = row.get("player") if isinstance(row.get("player"), dict) else {}
            team = row.get("team") if isinstance(row.get("team"), dict) else {}
            player_key = flashscore._normalize_team_name(player.get("name") or "")
            team_key = flashscore._normalize_team_name(team.get("name") or "")
            if not player_key or not team_key:
                continue
            merged[(team_key, player_key)] = row
        return list(merged.values())
    except Exception:
        logger.exception("Official league injury evidence could not be collected for the fixture index.")
        return []


async def _refresh_injury_index_data() -> None:
    global injury_index_task
    try:
        async with injury_index_lock:
            fixtures = await get_today_fixtures()
            feed_complete = fixture_cache.get("pagination", {}).get("complete", False)
            if not fixtures:
                result = {
                    "injuries": [],
                    "partial": not feed_complete,
                    "fixture_feed_complete": feed_complete,
                    "leagues_checked": 0,
                    "errors": [],
                    "loading": False,
                    "last_updated": int(time.time()),
                }
                empty_ttl = min(CACHE_SECONDS, 60) if result["partial"] else CACHE_SECONDS
                injury_index_cache.update({"expires": time.time() + empty_ttl, "data": result})
                await persist_injury_index_cache(result)
                return

            rows = await flashscore.injuries_for_fixtures(fixtures)
            # Include official league reports in the global injuries tab, not only
            # in an individually opened match. Candidate names come from every
            # available Flashscore lineup group; unknown players are never guessed.
            official_rows = await collect_official_injury_rows(fixtures)
            existing_rows = {
                (flashscore._normalize_team_name((row.get("team") or {}).get("name") or ""),
                 flashscore._normalize_team_name((row.get("player") or {}).get("name") or ""))
                for row in rows if isinstance(row, dict)
            }
            for row in official_rows:
                team = row.get("team") if isinstance(row.get("team"), dict) else {}
                player = row.get("player") if isinstance(row.get("player"), dict) else {}
                identity = (flashscore._normalize_team_name(team.get("name") or ""),
                            flashscore._normalize_team_name(player.get("name") or ""))
                if identity not in existing_rows:
                    rows.append(row)
                    existing_rows.add(identity)
            league_count = len({str(game.get("league_id") or "") for game in fixtures})
            errors = []

            games_by_team = {}
            for game in fixtures:
                for team_name in (game.get("home"), game.get("away")):
                    if team_name:
                        games_by_team.setdefault(str(team_name).casefold(), []).append(game)

            ranked = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                player = row.get("player") if isinstance(row.get("player"), dict) else {}
                team = row.get("team") if isinstance(row.get("team"), dict) else {}
                status = str(row.get("status") or "Unknown")
                reason = str(row.get("reason") or "")
                status_key = "".join(char for char in status.casefold() if char.isalnum())
                # The provider's injury row does not include player usage or minutes.
                # Rank availability severity only; do not fabricate player value.
                if status_key in {"out", "inactive", "injuredreserve", "suspended"}:
                    score, tier = 90, "high"
                elif status_key in {"doubtful", "unavailable"}:
                    score, tier = 75, "high"
                elif status_key in {"questionable", "daytoday", "gametime"}:
                    score, tier = 55, "medium"
                elif status_key in {"probable", "available"}:
                    score, tier = 20, "low"
                else:
                    score, tier = 35, "unverified"
                team_name = str(team.get("name") or "")
                ranked.append({
                    "player": str(player.get("name") or "Unknown player"),
                    "team": team_name or "Unknown team",
                    "status": status,
                    "reason": reason,
                    "league": str(row.get("_league_name") or "Unknown league"),
                    "league_id": row.get("_league_id"),
                    "impact_score": score,
                    "impact_tier": tier,
                    "since": row.get("since"),
                    "updated_at": row.get("updatedAt"),
                    "reported_at": row.get("reportedAt"),
                    "expected_return": row.get("until"),
                    "games": games_by_team.get(team_name.casefold(), []),
                    "source": str(row.get("_source") or "Flashscore"),
                    "evidence_confidence": row.get("_evidence_confidence"),
                    "source_published_at": row.get("_source_published_at"),
                })
            ranked.sort(key=lambda item: (-item["impact_score"], item["league"], item["team"], item["player"]))
            records_by_league = {}
            for row in rows:
                if isinstance(row, dict) and row.get("_league_id") is not None:
                    key = str(row["_league_id"])
                    records_by_league[key] = records_by_league.get(key, 0) + 1

            league_names = {}
            for game in fixtures:
                key = str(game.get("league_id") or "")
                if key:
                    league_names[key] = str(game.get("league") or f"League {key}")

            checked_at = int(time.time())
            league_coverage = []
            for league_id, league_name in sorted(league_names.items(), key=lambda item: item[1].casefold()):
                error_message = None
                record_count = records_by_league.get(league_id, 0)
                status = "reported" if record_count else "no_report"
                league_coverage.append({
                    "league_id": league_id,
                    "league": league_name,
                    "status": status,
                    "records_count": record_count,
                    "message": error_message,
                    "checked_at": checked_at,
                })

            coverage_counts = {
                status: sum(1 for item in league_coverage if item["status"] == status)
                for status in ("reported", "no_report", "error", "rate_limited", "quota_exhausted", "not_checked")
            }
            partial = not feed_complete
            result = {
                "injuries": ranked,
                "partial": partial,
                "fixture_feed_complete": feed_complete,
                "leagues_checked": league_count - coverage_counts["not_checked"],
                "league_coverage": league_coverage,
                "coverage": {
                    "total": len(league_coverage),
                    "reported": coverage_counts["reported"],
                    "no_report": coverage_counts["no_report"],
                    "errors": coverage_counts["error"],
                    "rate_limited": coverage_counts["rate_limited"],
                    "quota_exhausted": coverage_counts["quota_exhausted"],
                    "not_checked": coverage_counts["not_checked"],
                },
                "errors": [],
                "disclaimer": "Score ranks availability severity only; it does not measure player importance. A league with no provider report is not confirmed injury-free.",
                "loading": False,
                "last_updated": checked_at,
                "flashscore": await flashscore.status(),
            }
            cache_ttl = min(CACHE_SECONDS, 60) if partial else INJURY_INDEX_CACHE_SECONDS
            injury_index_cache.update({"expires": time.time() + cache_ttl, "data": result})
            await persist_injury_index_cache(result)
    except Exception:
        logger.exception("Injury-index refresh failed.")
        previous = injury_index_cache.get("data") or {"injuries": [], "partial": True, "errors": []}
        failure_result = {**previous, "loading": False, "refresh_error": True}
        injury_index_cache.update({"expires": time.time() + 30, "data": failure_result})
    finally:
        injury_index_task = None


@api.get("/api/injuries")
async def injuries(
    authorization: str | None = Header(default=None),
    x_ui_language: str = Header(default="en"),
    refresh: bool = Query(default=False),
):
    await asyncio.to_thread(require_member, authorization)
    cached = injury_index_cache.get("data")
    if refresh or cached is None or injury_index_cache.get("expires", 0) <= time.time():
        await schedule_injury_index_refresh()
    cached = injury_index_cache.get("data") or {
        "injuries": [], "partial": True, "errors": [], "last_updated": None,
    }
    task_running = injury_index_task is not None and not injury_index_task.done()
    # Serve last known cloud snapshot immediately; refresh never blocks the request.
    return hide_source_metadata({**cached, "loading": task_running})


@api.get("/api/report/{fixture_id}")
async def report(
    fixture_id: str,
    authorization: str | None = Header(default=None),
    x_ui_language: str = Header(default="en"),
):
    language = normalize_language(x_ui_language)

    await asyncio.to_thread(
        require_member,
        authorization,
    )

    result = await build_report(
        fixture_id,
        language,
    )
    result["text"] = "\\n".join(
        line for line in str(result.get("text") or "").splitlines()
        if not line.casefold().startswith(("source:", "źródło:", "fuente:", "fonte:", "источник:"))
    )
    return hide_source_metadata(result)


# --------------------------------------------------
# ADMIN: RESET CUSTOMER PASSWORD
# --------------------------------------------------

@api.post("/api/admin/users/{username}/reset-password")
async def admin_reset_user_password(
    username: str,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    if username.strip().casefold() == "baseball":
        raise HTTPException(
            status_code=403,
            detail="The protected account cannot have its password reset.",
        )

    try:
        result = await asyncio.to_thread(
            auth.reset_user_password,
            username,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    except Exception:
        logger.exception(
            "Password reset failed for username: %s",
            username,
        )

        raise HTTPException(
            status_code=500,
            detail="Password reset failed.",
        )

    logger.warning(
        "Administrator reset password for account: %s",
        result["username"],
    )

    return {
        "success": True,
        "message": "Password reset successfully. Existing sessions have been invalidated.",
        "credentials": result,
    }


# --------------------------------------------------
# ADMIN: SALES / USERS
# --------------------------------------------------

@api.get("/api/admin/users")
async def admin_users(
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    users = await asyncio.to_thread(auth.list_users)

    return {"users": users}


@api.post("/api/admin/users")
async def admin_create_user(
    data: CreateUserRequest,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    try:
        user = await asyncio.to_thread(
            auth.create_user,
            data.username,
            data.password,
            data.duration_days,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    return user


@api.post("/api/admin/accounts")
async def admin_create_generated_account(
    data: CreateGeneratedAccountRequest,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)
    try:
        account = await asyncio.to_thread(auth.create_generated_account, data.username, data.duration_days)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("Generated account creation failed.")
        raise HTTPException(status_code=500, detail="Could not create account.")
    logger.info("Administrator created generated account ID %s.", account["account_id"])
    return {"success": True, "account": account}


# --------------------------------------------------
# ADMIN: GIVEAWAY ACCOUNT GENERATION
# --------------------------------------------------

@api.post("/api/admin/giveaway")
async def admin_generate_giveaway(
    data: GiveawayRequest,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    try:
        accounts = await asyncio.to_thread(
            auth.create_giveaway_accounts,
            data.quantity,
            data.code_length,
            data.duration_days,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    except Exception:
        logger.exception(
            "Giveaway account generation failed."
        )

        raise HTTPException(
            status_code=500,
            detail="Could not generate giveaway accounts.",
        )

    # Do not log generated passwords or activation codes.
    logger.info(
        "Administrator generated %s giveaway accounts.",
        len(accounts),
    )

    return {
        "success": True,
        "message": "Giveaway accounts generated successfully.",
        "quantity": len(accounts),
        "duration_days": data.duration_days,
        "accounts": accounts,
    }


@api.post("/api/admin/users/{username}/extend")
async def admin_extend_user(
    username: str,
    data: ExtendUserRequest,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    try:
        result = await asyncio.to_thread(
            auth.extend_user,
            username,
            data.days,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    return result


@api.post("/api/admin/users/{username}/revoke")
async def admin_revoke_user(
    username: str,
    x_telegram_init_data: str | None = Header(default=None),
):
    require_admin(x_telegram_init_data)

    try:
        await asyncio.to_thread(
            auth.revoke_user,
            username,
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        )

    return {"ok": True}


# --------------------------------------------------
# TELEGRAM BOT COMMANDS
# --------------------------------------------------

async def start_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "Open Sports Intelligence",
                web_app=WebAppInfo(url=settings.webapp_url),
            )
        ]
    ])

    if not update.effective_user or update.effective_user.id not in settings.telegram_admin_ids:
        await update.message.reply_text("This bot is restricted to authorized administrators.")
        return

    await update.message.reply_text(
        "Sports Intelligence admin panel. Open the Web App to view basketball data and diagnostics.",
        reply_markup=keyboard,
    )


async def myid_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not update.effective_user:
        return

    await update.message.reply_text(
        f"Your Telegram ID: {update.effective_user.id}"
    )


# --------------------------------------------------
# START WEB SERVER
# --------------------------------------------------

async def expiry_cleanup_loop():
    while True:
        try:
            result = await asyncio.to_thread(auth.purge_expired)
            if result["users_deleted"] or result["sessions_deleted"]:
                logger.info(
                    "Expired credentials purged: %s accounts, %s sessions.",
                    result["users_deleted"],
                    result["sessions_deleted"],
                )
        except Exception:
            logger.exception("Periodic account-expiry cleanup failed.")
        await asyncio.sleep(60)


async def flashscore_refresh_job(context: ContextTypes.DEFAULT_TYPE):
    if not flashscore.enabled:
        return
    try:
        result = await flashscore.refresh()
        logger.info("Scheduled Flashscore basketball refresh complete: %s events.", result.get("count", 0))
        injury_index_cache["expires"] = 0
    except Exception:
        logger.exception("Scheduled Flashscore basketball refresh failed; cached cloud snapshot remains available.")


async def flashscore_lineup_refresh_job(context: ContextTypes.DEFAULT_TYPE):
    if not flashscore.enabled:
        return
    try:
        result = await flashscore.refresh_near_term_lineups()
        logger.info(
            "Scheduled near-term Flashscore lineup refresh complete: checked %s, updated %s, lineups %s.",
            result.get("checked", 0), result.get("updated", 0), result.get("lineups", 0),
        )
        injury_index_cache["expires"] = 0
        await schedule_injury_index_refresh()
    except Exception:
        logger.exception("Scheduled near-term Flashscore lineup refresh failed.")


async def injury_sources_refresh_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        result = await injury_sources.refresh()
        logger.info(
            "Basketball injury-source refresh complete: %s stored article records across %s sources.",
            result.get("articles_stored", 0), len(result.get("sources", [])),
        )
        await schedule_injury_index_refresh()
    except Exception:
        logger.exception("Basketball injury-source refresh failed.")


async def post_init(application: Application):

    global web_server, web_task, startup_ready, expiry_cleanup_task

    await auth.init()
    await flashscore.init()
    await injury_sources.init()
    cache_restored = await restore_injury_index_cache()
    if not cache_restored:
        asyncio.create_task(schedule_injury_index_refresh())
    job_queue = getattr(application, "job_queue", None)
    if job_queue is not None:
        job_queue.run_repeating(
            injury_sources_refresh_job,
            interval=15 * 60,
            first=45,
            name="basketball-injury-web-sources-every-15-minutes",
        )
        job_queue.run_repeating(
            flashscore_lineup_refresh_job,
            interval=15 * 60,
            first=90,
            name="flashscore-basketball-lineups-every-15-minutes",
        )
        logger.info(
            "Basketball injury web sources scheduled every 15 minutes (%s official league sources, %s independent sources).",
            sum(1 for name in injury_sources._status if name.endswith("_official")),
            sum(1 for name in injury_sources._status if not name.endswith("_official")),
        )
    else:
        logger.error("Injury web-source scheduler unavailable: install python-telegram-bot[job-queue].")
    if flashscore.enabled:
        if job_queue is None:
            logger.error("Flashscore scheduler unavailable: install python-telegram-bot[job-queue].")
        else:
            job_queue.run_repeating(
                flashscore_refresh_job,
                interval=4 * 60 * 60,
                first=5,
                name="flashscore-basketball-refresh-every-4-hours",
            )
            logger.info("Flashscore basketball cloud refresh scheduled every 4 hours (6 runs/day).")
    else:
        logger.warning("Direct Flashscore integration is enabled; no third-party scraping token is required.")
    expiry_cleanup_task = asyncio.create_task(expiry_cleanup_loop())

    config = uvicorn.Config(
        api,
        host="0.0.0.0",
        port=int(os.getenv("PORT", "8000")),
        log_level="info",
    )

    web_server = uvicorn.Server(config)
    web_task = asyncio.create_task(web_server.serve())

    # Do not let Telegram polling start while the HTTP application is still booting.
    for _ in range(100):
        if web_server.started:
            break
        if web_task.done():
            await web_task
            raise RuntimeError("HTTP server exited during startup.")
        await asyncio.sleep(0.1)
    if not web_server.started:
        raise RuntimeError("HTTP server did not become ready within 10 seconds.")

    await application.bot.set_my_commands([
        BotCommand("start", "Open Sports Intelligence"),
        BotCommand("myid", "Show your Telegram ID"),
    ])

    # Add a persistent Telegram chat-menu button that opens the Mini App.
    set_menu_button = getattr(application.bot, "set_chat_menu_button", None)
    if set_menu_button is not None:
        await set_menu_button(
            menu_button=MenuButtonWebApp(
                text="Sports Intel",
                web_app=WebAppInfo(url=settings.webapp_url),
            )
        )

    startup_ready = True
    logger.info("Bot and web server initialized.")
    logger.info(
        "Configured administrator Telegram IDs: %s",
        sorted(settings.telegram_admin_ids),
    )


# --------------------------------------------------
# SHUTDOWN
# --------------------------------------------------

async def post_shutdown(application: Application):

    global web_server, web_task, startup_ready, injury_index_task, expiry_cleanup_task
    startup_ready = False

    if expiry_cleanup_task is not None and not expiry_cleanup_task.done():
        expiry_cleanup_task.cancel()
        try:
            await expiry_cleanup_task
        except asyncio.CancelledError:
            pass
        expiry_cleanup_task = None

    if injury_index_task is not None and not injury_index_task.done():
        injury_index_task.cancel()
        try:
            await injury_index_task
        except asyncio.CancelledError:
            pass
        injury_index_task = None

    if web_server:
        web_server.should_exit = True

    if web_task:
        try:
            await web_task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("HTTP server task exited with an error during shutdown.")

    await flashscore.close()


# --------------------------------------------------
# MAIN
# --------------------------------------------------

def main():

    global telegram_app

    telegram_app = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    telegram_app.add_handler(
        CommandHandler("start", start_command)
    )

    telegram_app.add_handler(
        CommandHandler("myid", myid_command)
    )

    telegram_app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
