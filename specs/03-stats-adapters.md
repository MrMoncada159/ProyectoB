# SPEC 03 — Stats Adapters & Shared Resilience (`backend/adapters/` + `tests/fixtures/stats/`)

| Campo | Valor |
|---|---|
| ID | `03-stats-adapters` |
| Estado | 🟢 APROBADA (2026-12-21) |
| Versión | 1.1.0 |
| Fecha | 2026-12-21 |
| Dependencias | `01-core-math` (`STRICT`), `02-league-schemas` (`LeagueConfig`, `LeagueId`, `StatsProvider`) |
| Constitución | §0 (Regla Suprema), §1 (SDD, DoD), §2 (Guardia `as_of_utc`, `DataLeakageError`, aislamiento por liga), §4 (`MOCK_MODE`, SQLite caché, `api_usage_log`, Hard Cap, red `<= 10s` / `2` reintentos, secretos) |
| ADR | ADR-0004 (Aceptada) |
| Cobertura mínima | ≥ 85 % líneas **y** ramas en `backend/adapters/` (manteniendo ≥ 95 % en `backend/core_math/` y ≥ 90 % en `backend/leagues/`) |
| Tests obligatorios | `tests/test_stats_adapters.py` |

## 1. Objetivo
Construir tres piezas acopladas por contratos estrictos y libres de fuga temporal:
1. **Infraestructura compartida de resiliencia** (reutilizable sin cambios por `03-stats-adapters`, `04-odds-client` y `05-gemini-context`): configuración segura de entorno con `SecretStr`, caché SQLite con `fetched_at_utc` y `ttl_seconds`, control atómico de presupuesto diario UTC en `api_usage_log` (*Hard Cap*), y cliente HTTP (`httpx`) con `timeout <= 10s`, máximo `2` reintentos con *exponential backoff* ante `429/5xx`/errores transitorios y redacción total de API keys.
2. **Adaptadores de estadísticas (`StatsAdapter` Protocol):** adaptador real para `API-Basketball` (y contrato explícito para `NBA_API`) más adaptador determinista `MockStatsAdapter` alimentado por fixtures reales en `tests/fixtures/stats/`, gobernados por `MOCK_MODE` (`true` por defecto; cero fallback silencioso a mock cuando `MOCK_MODE=false`), produciendo contratos Pydantic v2 `STRICT` con todos los insumos requeridos para Four Factors, Pace, prórrogas y fatiga/*back-to-back* en `03b-projection-model.md`.
3. **Repositorio histórico SQLite con guardia temporal (`StatsHistoryRepository`):** persistencia aislada por `league_id` donde **toda** lectura exige `as_of_utc: datetime` tz-aware UTC, filtra `tipoff_utc < as_of_utc` en SQL y re-verifica cada fila en Python lanzando `DataLeakageError` ante cualquier registro con `timestamp >= as_of_utc`.

## 2. Alcance
- Paquete `backend/adapters/` organizado en módulos reutilizables:
  - `exceptions.py`: jerarquía de errores (`AdapterError`, `TemporalGuardError`, `InvalidAsOfUtcError`, `DataLeakageError`, `LeagueIsolationError`, `SecretConfigurationError`, `DailyHardCapExceededError`, `ExternalAPIError`, `AdapterValidationError`, `UnsupportedProviderForLeagueError`, `FixtureLoadError`).
  - `clock.py`: validación y normalización canónica UTC (`validate_as_of_utc`, formato fijo ISO-8601 de 27 caracteres `YYYY-MM-DDTHH:MM:SS.ffffffZ` para orden lexicográfico exacto en SQLite).
  - `env_settings.py`: lector inmutable `EnvSettings` (sin mutar `os.environ`) con `SecretStr`, `MOCK_MODE=true` por defecto y límites diarios por proveedor, incluyendo `DAILY_API_BASKETBALL_LIMIT=80` en `.env.example` (resolución de **R2**).
  - `redaction.py`: `SecretRedactor` + `SecretRedactingFilter` (`logging.Filter`) para eliminar claves de URLs, cabeceras, logs, tablas SQLite y trazas de excepción.
  - `sqlite_store.py`: gestor SQLite para `http_response_cache` (`fetched_at_utc`, `ttl_seconds`) y `api_usage_log` (conteo y reserva atómica por proveedor y `usage_date_utc` **antes** de salir a red).
  - `http_client.py`: `ResilientHttpClient` sobre `httpx.Client` (`timeout <= 10.0s`, `max_retries <= 2`, backoff exponencial ante `429`/`5xx`/transitorios, transporte inyectable para tests offline).
  - `stats_contracts.py`: `GameStatus`, `GameRecord`, `TeamBoxScoreRecord`, `WarningCode`, `AdapterWarning`, `AdapterResult`, `StatsAdapter` (`Protocol`).
  - `stats_api_basketball.py`: `ApiBasketballStatsAdapter` (`StatsProvider.API_BASKETBALL` para `nba`, `euroleague`, `ncaab`).
  - `stats_nba_api.py`: `NbaStatsHttpAdapter` (`StatsProvider.NBA_API`, exclusivo para `LeagueId.NBA`; rechaza `euroleague` y `ncaab` con `UnsupportedProviderForLeagueError`).
  - `stats_mock.py`: `MockStatsAdapter` determinista desde `tests/fixtures/stats/<league_id>/` + fábrica `build_stats_adapter(...)`.
  - `stats_repository.py`: `StatsHistoryRepository` con aislamiento por `league_id` y doble cerrojo `as_of_utc` (SQL + Python).
  - `__init__.py`: API pública explícita (`__all__`).
- Fixtures deterministas en `tests/fixtures/stats/{nba,euroleague,ncaab}/{games.json,box_scores.json}` y payloads crudos de respuesta API-Basketball en `tests/fixtures/api_basketball/` (incluyendo partidos pasados, *back-to-back*, prórroga, sede neutral y partidos **futuros** para auditar anti-leakage).
- Actualización de `.env.example` añadiendo `DAILY_API_BASKETBALL_LIMIT=80` y de `pyproject.toml` añadiendo `"httpx>=0.27,<1.0"`.

## 3. No-Alcance (prohibido en esta spec)
- **Cero ingeniería de features o modelos `(mu, sigma)`:** el cálculo de Four Factors móviles, Pace proyectado, regresión/entrenamiento *walk-forward* y NLL/CRPS pertenecen exclusivamente a `03b-projection-model.md`.
- **Cero clientes de cuotas o Gemini:** The Odds API vive en `04-odds-client.md` y Gemini en `05-gemini-context.md` (ambos consumirán `sqlite_store.py`, `http_client.py`, `redaction.py` y `env_settings.py`).
- **Cero Paper Trading o endpoints FastAPI:** pertenecen a `06-paper-trading.md`.
- **Cero red real en tests:** toda la suite `pytest` corre con `socket.socket` bloqueado (usando `MockStatsAdapter` y `httpx.MockTransport`).
- **Cero mutación global:** prohibido `dotenv.load_dotenv()` que altere `os.environ` globalmente o singletons de conexión SQLite compartidos a nivel de módulo.

---

## 4. Bloque A — Infraestructura compartida de resiliencia

### 4.1 Proveedores externos y propuesta R2 (`EnvSettings`)
Se define `ExternalProvider(StrEnum)` común para las Specs 03, 04 y 05:
- `API_BASKETBALL = "api_basketball"` → tope `DAILY_API_BASKETBALL_LIMIT` (propuesta R2: **`80` llamadas/día UTC**; el plan gratuito de API-Basketball otorga 100/día, dejando 20 % de margen de seguridad).
- `NBA_API = "nba_api"` → tope `DAILY_NBA_API_LIMIT` (opcional en `.env`, default **`80` llamadas/día UTC**).
- `ODDS_API = "odds_api"` → tope `DAILY_ODDS_API_LIMIT` (`50` en `.env.example`).
- `GEMINI_API = "gemini_api"` → tope `DAILY_GEMINI_API_LIMIT` (`30` en `.env.example`).

Reglas de `EnvSettings`:
- `mock_mode: bool = True` por defecto si `MOCK_MODE` no está definido. Parseo booleano estricto: solo `"true"`/`"1"` → `True` y `"false"`/`"0"` → `False` (case-insensitive); cualquier otro valor lanza `AdapterValidationError`.
- Claves almacenadas como `pydantic.SecretStr | None` (`api_basketball_key`, `odds_api_key`, `gemini_api_key`).
- Si `mock_mode is False` y se construye un adaptador cuyo proveedor requiere API key pero la clave falta o está vacía, lanza `SecretConfigurationError` de inmediato (**prohibido caer silenciosamente a `MockStatsAdapter`**).

### 4.2 Esquema SQLite de caché y presupuesto (`sqlite_store.py`)
Base de datos SQLite por defecto en `data/engine.db` (parametrizable con `db_path: Path`, p. ej. `tmp_path / "test.db"` en tests), con `PRAGMA foreign_keys = ON` y `PRAGMA journal_mode = WAL`.

```sql
CREATE TABLE IF NOT EXISTS http_response_cache (
    cache_key TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    params_canonical_json TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    fetched_at_utc TEXT NOT NULL,
    ttl_seconds INTEGER NOT NULL CHECK (ttl_seconds > 0)
);

CREATE TABLE IF NOT EXISTS api_usage_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    usage_date_utc TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    requested_at_utc TEXT NOT NULL,
    http_status INTEGER,
    outcome TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_api_usage_provider_date
    ON api_usage_log (provider, usage_date_utc);
```

Flujo obligatorio *Read-Through Cache + Pre-Flight Hard Cap*:
1. `cache_key = sha256(f"{provider.value}|{sanitized_endpoint}|{canonical_params_json}")` — **jamás** incluye API keys ni cabeceras de autenticación.
2. Si existe fila en `http_response_cache` y `now_utc < fetched_at_utc + timedelta(seconds=ttl_seconds)` (**caché fresca**): devuelve `payload_json` con `from_cache=True, is_stale=False, hard_cap_blocked=False` y **0 llamadas de red** (no consume `api_usage_log`).
3. Si no hay caché fresca (miss o expirada), **antes de cada intento físico de red** (incluido cualquier reintento):
   - Abre transacción `BEGIN IMMEDIATE`.
   - Cuenta `SELECT COUNT(*) FROM api_usage_log WHERE provider = ? AND usage_date_utc = ?` (donde `usage_date_utc = now_utc.strftime("%Y-%m-%d")`).
   - **Si `count >= daily_limit` (Hard Cap alcanzado):**
     - **Bloquea la salida a red** (no se ejecuta `httpx`).
     - Si existe entrada previa en `http_response_cache` (aunque esté expirada), la devuelve con `from_cache=True, is_stale=True, hard_cap_blocked=True` y adjunta `AdapterWarning(code=WarningCode.DAILY_HARD_CAP_REACHED, ...)`.
     - Si **no** existe entrada en caché para esa consulta, lanza `DailyHardCapExceededError` (jamás inventa datos).
   - **Si `count < daily_limit`:** inserta el registro en `api_usage_log` con `outcome='IN_FLIGHT'` dentro de la misma transacción `BEGIN IMMEDIATE`, confirma reserva, ejecuta el intento HTTP y actualiza `http_status` y `outcome` (`'SUCCESS'`, `'HTTP_429'`, `'HTTP_5XX'`, `'HTTP_4XX'`, `'TIMEOUT'`, `'TRANSPORT_ERROR'`).
4. Si la red responde `200 OK` con JSON válido: guarda/actualiza `http_response_cache` con `fetched_at_utc` (formato canónico UTC de 27 chars) y `ttl_seconds = league_config.cache_ttl_seconds`.
5. Si tras agotar los reintentos permitidos la red falla (`429`, `5xx`, timeout o error de transporte):
   - Si existe entrada expirada en `http_response_cache`: degradación limpia devolviendo la caché previa con `from_cache=True, is_stale=True` y `AdapterWarning(code=WarningCode.STALE_CACHE_FALLBACK, ...)`.
   - Si no existe caché previa: lanza `ExternalAPIError` con mensaje 100 % sanitizado.

### 4.3 Cliente HTTP resiliente y sanitización de secretos (`http_client.py` + `redaction.py`)
- **Límites duros (Constitución §4):**
  - `timeout_seconds: float = Field(default=10.0, gt=0.0, le=10.0)` — valores `> 10.0` lanzan `ValidationError`.
  - `max_retries: int = Field(default=2, ge=0, le=2)` — máximo `2` reintentos (hasta `3` intentos totales si el Hard Cap lo permite).
  - *Exponential backoff:* `backoff = base_backoff_seconds * (2 ** attempt)` (default `base_backoff_seconds = 0.5` → esperas `0.5s` y `1.0s`; `sleep_fn` inyectable en tests) **únicamente** ante `429`, `500 <= status <= 599`, `httpx.TimeoutException` o `httpx.TransportError`. Los errores `4xx != 429` (`400`, `401`, `403`, `404`) **no** se reintentan.
- **Sanitización anti-fuga de claves (`SecretRedactor`):**
  - Reemplaza toda coincidencia literal de cualquier secreto registrado por `"[REDACTED]"`.
  - Reemplaza por regex cualquier query param sensible `(?i)(api[_-]?key|key|token|secret|password)=([^&\s'"]+)` → `\1=[REDACTED]` y cabeceras `x-apisports-key`, `x-goog-api-key`, `authorization`.
  - Se aplica un `SecretRedactingFilter` al logger del paquete y se silencian/filtran URLs crudas de `httpx`/`httpcore`.
  - Toda excepción de `httpx` se captura y se relanza como `raise ExternalAPIError(redactor.sanitize(msg)) from None` (`from None` obligatorio para impedir que el traceback estándar de Python imprima `httpx.HTTPStatusError` con una URL sin redactar).

---

## 5. Bloque B — Adaptadores de estadísticas y contratos para Spec 03b

### 5.1 Insumos garantizados para Spec 03b (Four Factors, Pace y Fatiga)
Los contratos `GameRecord` y `TeamBoxScoreRecord` garantizan todos los campos necesarios en `03b-projection-model.md`:
- **Four Factors (ofensivos y defensivos cruzando con `opponent_team_id` del mismo `game_id`):**
  - $\text{eFG\%} = (\text{fgm} + 0.5 \cdot \text{fg3m}) / \text{fga}$
  - $\text{TOV\%} = \text{turnovers} / (\text{fga} + 0.44 \cdot \text{fta} + \text{turnovers})$
  - $\text{ORB\%} = \text{orb} / (\text{orb} + \text{drb}_{\text{opp}})$ y $\text{DRB\%} = \text{drb} / (\text{drb} + \text{orb}_{\text{opp}})$
  - $\text{FTR} = \text{ftm} / \text{fga}$ y $\text{fta} / \text{fga}$
- **Pace y normalización de prórrogas:** `overtime_periods` permite calcular minutos reales jugados `regulation_minutes + 5 * overtime_periods` (48 + 5·OT en NBA; 40 + 5·OT en Euroliga y NCAAB).
- **Fatiga, descanso y localía:** `tipoff_utc` exacto en UTC permite medir horas de descanso entre partidos consecutivos de un equipo (*back-to-back* `< 30h`, *3-in-4*), e `is_neutral_site` anula ventaja de cancha en torneos NCAAB / Final Four Euroliga.

### 5.2 Contratos de proveedores (`API-Basketball`, `NBA_API` y `MockStatsAdapter`)
1. **`ApiBasketballStatsAdapter` (`StatsProvider.API_BASKETBALL`):**
   - Soporta `LeagueId.NBA` (`stats_league_id=12`), `LeagueId.EUROLEAGUE` (`120`) y `LeagueId.NCAAB` (`116`).
   - Autenticación exclusivamente por cabecera `x-apisports-key` desde `EnvSettings.api_basketball_key`.
   - Endpoints: `GET /games` (parámetros `league`, `season`) y `GET /games/statistics/teams` (parámetro `id`).
   - Normaliza estados (`FT`, `AOT` → `GameStatus.FINAL`; `NS` → `SCHEDULED`; `Q1..Q4`, `OT`, `HT` → `IN_PROGRESS`; `PST` → `POSTPONED`; `CANC` → `CANCELLED`), detecta `overtime_periods` a partir del desglose de periodos `scores.*.over_time`, y valida invariantes contables del box score (`2 * fgm + fg3m + ftm == points`). En listados de partidos (`fetch_games`), si un registro individual llega corrupto o incompleto, **se descarta únicamente ese partido** adjuntando `AdapterWarning(code=WarningCode.MALFORMED_UPSTREAM_RECORD, ...)` (nunca aprueba registros rotos ni tumba todo el lote; solo un sobre JSON raíz inválido lanza `AdapterValidationError`). En `fetch_game_box_scores(game_id)`, si falta alguno de los dos equipos o se violan invariantes contables, falla cerrado con `AdapterValidationError`.
2. **`NbaStatsHttpAdapter` (`StatsProvider.NBA_API`):**
   - Contrato explícito y concreto (cero `NotImplementedError`): válido **únicamente** cuando `league_config.league_id is LeagueId.NBA`; si se invoca con `EUROLEAGUE` o `NCAAB`, lanza `UnsupportedProviderForLeagueError`.
   - Opera sobre el mismo `ResilientHttpClient` + `SQLiteCacheStore` (`ExternalProvider.NBA_API`, límite diario `DAILY_NBA_API_LIMIT`, default `80`) consumiendo endpoints JSON de NBA Stats y emitiendo exactamente los mismos `GameRecord` y `TeamBoxScoreRecord`.
3. **`MockStatsAdapter` (`MOCK_MODE=true`):**
   - Lee exclusivamente `tests/fixtures/stats/<league_id>/games.json` y `tests/fixtures/stats/<league_id>/box_scores.json`.
   - Soporta tanto `StatsProvider.API_BASKETBALL` como `StatsProvider.NBA_API` (este último verificando igualmente `league_id is LeagueId.NBA`) y adjunta `AdapterWarning(code=WarningCode.MOCK_MODE_ACTIVE, ...)`.

---

## 6. Bloque C — Repositorio histórico con guardia temporal (`as_of_utc`)

### 6.1 Reglas innegociables de `as_of_utc` y aislamiento
1. **Validación de `as_of_utc` (`validate_as_of_utc`):**
   - Exige instancia `datetime` (no `bool`, no `str`) con `tzinfo is not None` y `utcoffset() == timedelta(0)` (UTC estricto).
   - Si es *naive* (`tzinfo is None`) o tiene offset distinto de UTC (p. ej. `-05:00`), lanza `InvalidAsOfUtcError` antes de tocar SQLite.
2. **Representación canónica en SQLite (`clock.py`):**
   - Todo `datetime` persistido en `games.tipoff_utc` y `team_box_scores.tipoff_utc` se formatea como `YYYY-MM-DDTHH:MM:SS.ffffffZ` (ancho fijo de 27 caracteres en UTC). Esto garantiza que la comparación SQL `tipoff_utc < :as_of_iso` coincida exactamente con el orden cronológico real hasta el microsegundo.
3. **Doble cerrojo anti-leakage (SQL + Python):**
   - **Cerrojo 1 (SQL):** toda consulta de listado histórico filtra `WHERE league_id = ? AND status = 'final' AND tipoff_utc < ?` (estricto `<`, excluyendo `== as_of_utc` y `> as_of_utc`).
   - **Cerrojo 2 (Python):** una función interna `_assert_strictly_before_as_of(record_tipoff_utc, as_of_utc)` re-verifica **cada** objeto reconstruido; si `record_tipoff_utc >= as_of_utc`, lanza inmediatamente `DataLeakageError`.
   - **Consultas puntuales por ID (`get_completed_game`, `get_game_box_scores`):** buscan por `(league_id, game_id)`; si el registro existe en esa liga pero su `tipoff_utc >= as_of_utc` (o aún no es `FINAL`), **lanzan `DataLeakageError`** (cumpliendo literalmente Constitución §2: *"lanzar `DataLeakageError` si intenta leer cualquier partido, box score o cuota con `timestamp >= as_of_utc`"*).
4. **Aislamiento por liga:**
   - Clave primaria compuesta `(league_id, game_id)` en `games` y `(league_id, game_id, team_id)` en `team_box_scores`.
   - `upsert_games(league_id, ...)` y `upsert_game_box_scores(league_id, ...)` rechazan con `LeagueIsolationError` cualquier registro cuyo `record.league_id != league_id`.
   - Toda consulta exige `league_id: LeagueId` explícito; jamás existe un método que consulte sin filtrar por `league_id`.

---

## 7. Contratos Pydantic v2, Protocolos e Interfaz Pública (`backend/adapters/`)

```python
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Generic, Protocol, Self, TypeVar

from pydantic import BaseModel, Field, SecretStr, model_validator

from backend.core_math import STRICT
from backend.leagues import LeagueConfig, LeagueId, StatsProvider

T = TypeVar("T")


def _check_utc_datetime(value: datetime) -> datetime: ...  # tzinfo != None y utcoffset() == 0
UtcDatetime = Annotated[datetime, ...]  # AfterValidator(_check_utc_datetime)


class ExternalProvider(StrEnum):
    API_BASKETBALL = "api_basketball"
    NBA_API = "nba_api"
    ODDS_API = "odds_api"
    GEMINI_API = "gemini_api"


class GameStatus(StrEnum):
    SCHEDULED = "scheduled"
    IN_PROGRESS = "in_progress"
    FINAL = "final"
    POSTPONED = "postponed"
    CANCELLED = "cancelled"


class WarningCode(StrEnum):
    MOCK_MODE_ACTIVE = "mock_mode_active"
    DAILY_HARD_CAP_REACHED = "daily_hard_cap_reached"
    STALE_CACHE_FALLBACK = "stale_cache_fallback"
    MALFORMED_UPSTREAM_RECORD = "malformed_upstream_record"


class AdapterWarning(BaseModel):
    model_config = STRICT
    code: WarningCode
    provider: ExternalProvider
    message: str = Field(min_length=1, max_length=500)


class AdapterResult(BaseModel, Generic[T]):
    model_config = STRICT
    data: T
    provider: ExternalProvider
    from_cache: bool
    is_stale: bool
    hard_cap_blocked: bool
    fetched_at_utc: UtcDatetime
    warnings: tuple[AdapterWarning, ...] = ()


class GameRecord(BaseModel):
    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    season: str = Field(min_length=4, max_length=32)
    tipoff_utc: UtcDatetime
    status: GameStatus
    home_team_id: str = Field(min_length=1, max_length=64)
    home_team_name: str = Field(min_length=1, max_length=128)
    away_team_id: str = Field(min_length=1, max_length=64)
    away_team_name: str = Field(min_length=1, max_length=128)
    is_neutral_site: bool = False
    home_score: int | None = Field(default=None, ge=0, le=250)
    away_score: int | None = Field(default=None, ge=0, le=250)
    overtime_periods: int = Field(default=0, ge=0, le=10)
    updated_at_utc: UtcDatetime

    @model_validator(mode="after")
    def _validate_game_invariants(self) -> Self:
        # 1. home_team_id != away_team_id
        # 2. status == FINAL => home_score is not None, away_score is not None, home_score != away_score
        # 3. status == SCHEDULED => home_score is None, away_score is None, overtime_periods == 0
        ...


class TeamBoxScoreRecord(BaseModel):
    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    tipoff_utc: UtcDatetime
    team_id: str = Field(min_length=1, max_length=64)
    opponent_team_id: str = Field(min_length=1, max_length=64)
    is_home: bool
    points: int = Field(ge=0, le=250)
    fgm: int = Field(ge=0, le=120)
    fga: int = Field(gt=0, le=200)
    fg3m: int = Field(ge=0, le=80)
    fg3a: int = Field(ge=0, le=150)
    ftm: int = Field(ge=0, le=100)
    fta: int = Field(ge=0, le=130)
    orb: int = Field(ge=0, le=60)
    drb: int = Field(ge=0, le=80)
    reb: int = Field(ge=0, le=120)
    assists: int = Field(ge=0, le=80)
    steals: int = Field(ge=0, le=50)
    blocks: int = Field(ge=0, le=50)
    turnovers: int = Field(ge=0, le=60)
    personal_fouls: int = Field(ge=0, le=60)

    @model_validator(mode="after")
    def _validate_box_score_invariants(self) -> Self:
        # 1. team_id != opponent_team_id
        # 2. fgm <= fga; fg3m <= fg3a; fg3a <= fga; (fgm - fg3m) <= (fga - fg3a); ftm <= fta
        # 3. reb >= orb + drb
        # 4. points == 2 * fgm + fg3m + ftm  (identidad contable exacta de baloncesto)
        ...


class StatsAdapter(Protocol):
    @property
    def provider(self) -> StatsProvider: ...

    def fetch_games(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
    ) -> AdapterResult[tuple[GameRecord, ...]]: ...

    def fetch_game_box_scores(
        self,
        *,
        league_config: LeagueConfig,
        game_id: str,
    ) -> AdapterResult[tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]]: ...
```

### 7.1 Interfaz pública de `StatsHistoryRepository`
```python
class StatsHistoryRepository:
    def __init__(self, db_path: Path) -> None: ...

    def upsert_games(
        self,
        *,
        league_id: LeagueId,
        games: tuple[GameRecord, ...] | list[GameRecord],
    ) -> int: ...

    def upsert_game_box_scores(
        self,
        *,
        league_id: LeagueId,
        game: GameRecord,
        box_scores: tuple[TeamBoxScoreRecord, TeamBoxScoreRecord],
    ) -> None: ...

    def list_completed_games(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
        season: str | None = None,
        team_id: str | None = None,
        limit: int | None = None,
    ) -> tuple[GameRecord, ...]: ...

    def list_team_box_scores(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
        team_id: str | None = None,
        season: str | None = None,
        limit: int | None = None,
    ) -> tuple[TeamBoxScoreRecord, ...]: ...

    def get_completed_game(
        self,
        *,
        league_id: LeagueId,
        game_id: str,
        as_of_utc: datetime,
    ) -> GameRecord | None: ...

    def get_game_box_scores(
        self,
        *,
        league_id: LeagueId,
        game_id: str,
        as_of_utc: datetime,
    ) -> tuple[TeamBoxScoreRecord, TeamBoxScoreRecord] | None: ...
```

---

## 8. Casos borde obligatorios (`tests/test_stats_adapters.py`)

| # | Caso | Escenario / Entrada | Resultado exigido |
|---|---|---|---|
| E01 | `as_of_utc` naive | `datetime(2026, 11, 15, 0, 0)` sin `tzinfo` en cualquiera de las 4 lecturas | `InvalidAsOfUtcError` |
| E02 | `as_of_utc` con offset no-UTC | `datetime(2026, 11, 14, 19, 0, tzinfo=timezone(timedelta(hours=-5)))` | `InvalidAsOfUtcError` |
| E03 | Partido futuro en `get_completed_game` | Fixture con `tipoff_utc = 2026-11-20T01:00Z` consultado con `as_of_utc = 2026-11-15T00:00Z` | `DataLeakageError` |
| E04 | Box score futuro en `get_game_box_scores` | Box score con `tipoff_utc = 2026-11-20T01:00Z` consultado con `as_of_utc = 2026-11-15T00:00Z` | `DataLeakageError` |
| E05 | Frontera exacta `tipoff_utc == as_of_utc` | Partido con `tipoff_utc == as_of_utc`: excluido en `list_*` y rechazado en `get_*` | `0` filas futuras en `list_*`; `DataLeakageError` en `get_*` |
| E06 | Segundo cerrojo Python ante fila corrupta | Inyección directa en SQLite / bypass de filtro SQL con `tipoff_utc >= as_of_utc` | `DataLeakageError` en Python |
| E07 | Aislamiento entre ligas en lectura y escritura | Cargar NBA, Euroliga y NCAAB en el mismo `.db`; consultar `NBA` o intentar `upsert_games(NBA, [euro_game])` | Lectura devuelve solo NBA; upsert cruzado lanza `LeagueIsolationError` |
| E08 | `MOCK_MODE=true` con sockets bloqueados | Carga de las 3 ligas desde `tests/fixtures/stats/` con `socket.socket` bloqueado | Éxito total, `WarningCode.MOCK_MODE_ACTIVE`, `0` sockets creados |
| E09 | `MOCK_MODE=false` sin API key | `API_BASKETBALL_KEY` ausente o vacía al construir adaptador real | `SecretConfigurationError` (jamás cae a mock) |
| E10 | Caché fresca dentro de `ttl_seconds` | Segunda llamada antes de expirar `ttl_seconds` | `from_cache=True, is_stale=False`, `0` llamadas HTTP adicionales, `api_usage_log` no incrementa |
| E11 | Hard Cap diario alcanzado con caché previa | `DAILY_API_BASKETBALL_LIMIT=2`; llamada nº 3 del mismo día UTC tras expirar TTL | **No sale a red**; devuelve caché con `hard_cap_blocked=True, is_stale=True` y `WarningCode.DAILY_HARD_CAP_REACHED` |
| E12 | Hard Cap diario alcanzado sin caché previa | `DAILY_API_BASKETBALL_LIMIT=2`; llamada nº 3 a un endpoint nunca cacheado | **No sale a red**; lanza `DailyHardCapExceededError` |
| E13 | Reinicio de Hard Cap al cambiar día UTC | `2/2` llamadas en `2026-11-15T23:59Z`; llamada en `2026-11-16T00:01Z` | Permitida (nuevo `usage_date_utc`), sale a red y registra en `2026-11-16` |
| E14 | Reintentos ante `429` / `503` y recuperación | `MockTransport` responde `429`, luego `503`, luego `200 OK` | Máx. `2` reintentos con backoff exponencial (`0.5s`, `1.0s`), éxito en el 3.er intento |
| E15 | Agotamiento de reintentos (`3 × 503` o timeout) con y sin caché expirada | `MockTransport` falla los 3 intentos | Con caché expirada → fallback `STALE_CACHE_FALLBACK`; sin caché → `ExternalAPIError` |
| E16 | No reintento en `4xx != 429` | `MockTransport` responde `401` o `404` | `1` solo intento HTTP, lanza `ExternalAPIError` sin reintentar |
| E17 | Timeout `> 10s` o `max_retries > 2` | Configurar `ResilientHttpClient(timeout_seconds=12.0)` o `max_retries=3` | `ValidationError` |
| E18 | Anti-fuga de API keys en logs, DB y excepciones | Clave `SUPER_SECRET_KEY_999` en cabecera y en URL `?apiKey=SUPER_SECRET_KEY_999` provocando `500` y `TimeoutException` | `"SUPER_SECRET_KEY_999"` no aparece en `caplog`, ni en `str(exc)`/`repr(exc)`/traceback, ni en SQLite (`http_response_cache`, `api_usage_log`) |
| E19 | Box score contablemente inválido | `2 * fgm + fg3m + ftm != points`, `fg3m > fgm`, `reb < orb + drb` o `fga == 0` | `ValidationError` / descartado cerrado |
| E20 | Partido `FINAL` empatado o `home == away` | `status=FINAL` con `home_score == away_score` o `home_team_id == away_team_id` | `ValidationError` |
| E21 | `StatsProvider.NBA_API` en Euroliga o NCAAB | `NbaStatsHttpAdapter` o `MockStatsAdapter(NBA_API)` invocado con `euroleague` | `UnsupportedProviderForLeagueError` |
| E22 | Fixture inexistente o JSON corrupto en `MOCK_MODE=true` | Directorio `fixtures_dir` sin archivo o con JSON inválido | `FixtureLoadError` |

## 9. Escenarios verificables e invariantes obligatorios (`tests/test_stats_adapters.py`)

1. **T01 — Flujo end-to-end en `MOCK_MODE=true` para las 3 ligas (`nba`, `euroleague`, `ncaab`):** carga fixtures reales, persiste partidos completados en `StatsHistoryRepository` y verifica que `list_completed_games` y `list_team_box_scores` a un corte `as_of_utc` intermedio devuelven exactamente los partidos previos al corte (incluyendo un partido con prórroga, un *back-to-back* y sede neutral en NCAAB) y **excluyen** los partidos con `tipoff_utc >= as_of_utc`.
2. **T02 — Normalización API-Basketball sobre `httpx.MockTransport`:** parsea payloads JSON reales de `/games` y `/games/statistics/teams`, persiste en `http_response_cache` con `fetched_at_utc` y `ttl_seconds = cfg.cache_ttl_seconds`, y registra el consumo en `api_usage_log`.
3. **T03 — Contrato `NBA_API` sobre `httpx.MockTransport`:** verifica `NbaStatsHttpAdapter` para `LeagueId.NBA` y rechazo `UnsupportedProviderForLeagueError` en otras ligas.
4. **T04 — Verificación de insumos Four Factors / Pace:** a partir de los `TeamBoxScoreRecord` recuperados del repositorio para un partido `FINAL`, calcula sin campos faltantes `eFG%`, `TOV%`, `ORB%`, `DRB%`, `FTR`, posesiones estimadas y minutos reales `regulation_minutes + 5 * overtime_periods`.
5. **T05 — Auditoría de presupuesto duro (*Hard Cap*) y caché:** comprueba que una ráfaga de peticiones bajo tope `N` jamás produce más de `N` entradas en `api_usage_log` ni más de `N` invocaciones al transporte HTTP en un mismo día UTC (incluso cuando ocurren reintentos `503`).
6. **T06 — Higiene estática (`backend/adapters/**/*.py`):** escaneo AST + texto que prohíbe `TODO`, `FIXME`, `NotImplementedError`, `except:`, líneas `pass` aisladas, `dotenv.load_dotenv`, e imports de `scipy`/entrenamiento o mezcla con `frontend/`.

## 10. Dependencias y variables de entorno requeridas (a aplicar en Plan/Tasks 03)
- En `pyproject.toml` → `[project.dependencies]`: `"httpx>=0.27,<1.0"` (`httpx` incluye `py.typed` nativo para `mypy --strict`).
- En `.env.example`: añadir `DAILY_API_BASKETBALL_LIMIT=80` (cerrando el riesgo **R2** de `specs/ROADMAP.md`).
- En `.gitignore`: asegurar y verificar (vía `git check-ignore`) las reglas `data/*.db`, `data/*.db-journal`, `data/*.db-wal` y `data/*.db-shm` por el uso de `PRAGMA journal_mode = WAL` *(ya presentes en líneas 7–10 de `.gitignore`; se verifican en `TASK-03.1`)*.

## 11. Criterios de aceptación (DoD de la Spec 03)
1. `pytest -v` (toda la suite: `test_core_math.py`, `test_league_schemas.py`, `test_stats_adapters.py`) 100 % verde, sin warnings críticos y con `socket.socket` bloqueado.
2. `pytest --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85` pasa con ≥ 85 % en líneas y ramas (manteniendo ≥ 95 % en `backend/core_math` y ≥ 90 % en `backend/leagues`).
3. `mypy --strict backend/core_math backend/leagues backend/adapters` sin errores.
4. Implementados los 22 casos borde `E01–E22`, los 6 escenarios `T01–T06` y los fixtures multi-liga con partidos pasados y futuros en `tests/fixtures/`.
5. Criterios de bloqueo: ver `specs/ROADMAP.md` § 03.

## 12. Decisiones ratificadas en aprobación (2026-12-21)
1. **R2 (`DAILY_API_BASKETBALL_LIMIT`) — Aprobado:** `DAILY_API_BASKETBALL_LIMIT=80` en `.env.example` (20 % de margen sobre las 100 llamadas/día del plan gratuito).
2. **Contrato de `NBA_API` — Aprobado:** implementar `NbaStatsHttpAdapter` concreto sobre `ResilientHttpClient` (exclusivo para `LeagueId.NBA`, tope default `80`/día UTC) + soporte en `MockStatsAdapter`.
3. **Política ante upstream corrupto en listado — Aprobada:** en `fetch_games`, descartar únicamente el partido corrupto emitiendo `WarningCode.MALFORMED_UPSTREAM_RECORD` (cero registros rotos aprobados y sin tumbar todo el lote).
4. **Ruta por defecto de SQLite — Aprobada:** `data/engine.db` en `EnvSettings`.
5. **Ajuste SQLite WAL en `.gitignore`:** `data/*.db-wal` y `data/*.db-shm` contemplados y verificados con `git check-ignore` en `TASK-03.1`.
