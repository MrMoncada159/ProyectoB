# SPEC 04 — Odds Client, De-vigging, Matching & Closing Line Snapshots (`backend/odds/`)

| Campo | Valor |
|---|---|
| ID | `04-odds-client` |
| Estado | 🟢 APROBADA (2026-12-21) |
| Versión | 1.1.0 |
| Fecha | 2026-12-21 |
| Dependencias | `01-core-math` (`STRICT`, `DecimalOdds`, `DevigInput`, `DevigMethod`, `DevigResult`, `MarketType`, `Selection`, `OVERROUND_TOL`, `LINE_TOL`, `devig`), `02-league-schemas` (`LeagueConfig`, `LeagueId`), `03-stats-adapters` (`ResilientHttpClient`, `HttpClientConfig`, `RawHttpResult`, `SQLiteCacheStore`, `connect_sqlite`, `SecretRedactor`, `SecretRedactingFilter`, `EnvSettings`, `ExternalProvider.ODDS_API`, `clock`, `GameRecord`, excepciones de dominio) |
| Constitución | §0 (Regla Suprema), §1 (SDD, DoD), §2 (guardia `as_of_utc`, `DataLeakageError`, aislamiento por liga, invariantes de de-vigging), §4 (secretos `.env`, `MOCK_MODE=true`, caché SQLite con `fetched_at_utc` y `ttl_seconds`, Hard Cap `DAILY_ODDS_API_LIMIT=50`, timeout `<= 10s` / máx. `2` reintentos, `raw_odds_json` y `closing_odds` para CLV) |
| ADR | ADR-0006 (Aceptada) |
| Cobertura mínima | ≥ 85 % líneas **y** ramas en `backend/odds/` (manteniendo ≥ 95 % en `backend/core_math/`, ≥ 90 % en `backend/leagues/`, ≥ 85 % en `backend/adapters/` y ≥ 90 % en `backend/modeling/`) |
| Tests obligatorios | `tests/test_odds_client.py` |

## 1. Objetivo
Construir el cliente de cuotas deportivas sobre **The Odds API v4** y su capa de normalización, de-vigging, emparejamiento y persistencia histórica en `backend/odds/`, garantizando:
1. **Reutilización total de la infraestructura de Spec 03 (cero código duplicado):** toda llamada HTTP pasa por `ResilientHttpClient` (`ExternalProvider.ODDS_API`, `DAILY_ODDS_API_LIMIT=50`, `timeout <= 10.0s`, `max_retries <= 2`, backoff exponencial ante `429`/`5xx`/transitorios, caché SQLite con `fetched_at_utc` y `ttl_seconds`, y sanitización total de `ODDS_API_KEY`).
2. **Mercados soportados en NBA, Euroliga y NCAAB:** `spreads`, `totals`, y líneas alternativas (`alternate_spreads`, `alternate_totals`), normalizados a cuotas decimales en contratos Pydantic v2 `STRICT`.
3. **Validación estricta y de-vigging con Spec 01:** rechazo cerrado de cuotas `<= 1.0`, lados incompletos o `overround < 1.0 - 1e-12` (D5 / ADR-0002), cálculo de probabilidades limpias y cuota justa delegando en `backend.core_math.devig`, y separación explícita entre referencia de mercado (*sharp* como Pinnacle vs. consenso) y mejores cuotas ejecutables.
4. **Emparejamiento determinista partido ↔ cuota sin adivinanzas:** emparejamiento aislado por `league_id`, ventana de `tipoff_utc` y nombres normalizados; cualquier ambigüedad (`1→N`, `N→1` o local/visitante invertido) se descarta con advertencia visible.
5. **Persistencia de snapshots y línea de cierre (`closing_odds`) para CLV:** tabla SQLite `odds_snapshots` con `fetched_at_utc` y `bookmaker_last_update_utc`, consultas con doble cerrojo `as_of_utc` (`DataLeakageError` ante `timestamp >= as_of_utc`), y captura auditable de la línea de cierre pre-partido para Spec 06.
6. **Desarrollo a costo \$0 (`MOCK_MODE=true`):** `MockOddsClient` determinista respaldado por fixtures en `tests/fixtures/odds/`, prohibiendo cualquier fallback silencioso a mock cuando `MOCK_MODE=false`.

## 2. Alcance
- Paquete dedicado `backend/odds/` (sin reabrir ni modificar `backend/core_math/`, `backend/leagues/`, `backend/adapters/` ni `backend/modeling/`):
  - `exceptions.py`: re-exportación de `DataLeakageError`, `InvalidAsOfUtcError`, `LeagueIsolationError`, `DailyHardCapExceededError`, `ExternalAPIError`, `SecretConfigurationError`, `FixtureLoadError`, `AdapterValidationError` desde `backend.adapters.exceptions`, más `OddsError` (base) y `OddsValidationError(OddsError)`.
  - `contracts.py`: contratos Pydantic v2 `STRICT` y `OddsClient` (`Protocol`) del §7.
  - `normalizer.py`: parseo defensivo de payloads The Odds API v4 (`/odds` y `/events/{id}/odds`), validación de lados/cuotas/líneas/`overround`, delegación a `backend.core_math.devig`, selección de referencia *sharp* vs. consenso y extracción de mejores cuotas por lado.
  - `client.py`: `TheOddsApiClient` (`THE_ODDS_API_BASE_URL = "https://api.the-odds-api.com"`) sobre `ResilientHttpClient` (`ExternalProvider.ODDS_API`), instalando `SecretRedactingFilter` también sobre el logger `"backend.odds"`.
  - `mock_client.py`: `MockOddsClient` determinista leyendo `tests/fixtures/odds/<league_id>/{odds.json,alternate_odds.json}` + fábrica estricta `build_odds_client(...)`.
  - `matcher.py`: normalización determinista de nombres de equipo (NFKD sin diacríticos + alias explícitos por liga) y `match_odds_events_to_games(...)` con descarte estricto de ambigüedades.
  - `repository.py`: `OddsSnapshotRepository` sobre `connect_sqlite` (misma BD SQLite WAL `data/engine.db`), tabla `odds_snapshots`, doble cerrojo `as_of_utc` y captura/lectura de `closing_odds`.
  - `__init__.py`: API pública explícita (`__all__`).
- Fixtures deterministas realistas en `tests/fixtures/odds/{nba,euroleague,ncaab}/{odds.json,alternate_odds.json}` (formato exacto de The Odds API v4: Pinnacle + casas blandas, líneas medias/enteras/cuartos, líneas alternativas, y eventos para pruebas de emparejamiento y CLV).

## 3. No-Alcance (prohibido en esta spec)
- **Cero duplicación de infraestructura HTTP/caché/presupuesto/redacción:** prohibido instanciar `httpx.Client` directamente en `backend/odds/`, crear tablas paralelas de caché o presupuesto, o reimplementar lógica de de-vigging (`brentq` o normalización manual fuera de `backend.core_math.devig`).
- **Cero proyecciones, EV, Kelly o Gemini:** el cruce de `MarketConsensus` con `(mu, sigma)` (Spec 03b), `stake_decision` (Spec 01) y auditoría Gemini (Spec 05) pertenecen a `06-paper-trading.md`.
- **Cero endpoints FastAPI o UI:** pertenecen a `06-paper-trading.md` y `07-frontend-ui.md` (esta spec garantiza únicamente que los fallos HTTP/cap se degraden limpiamente mediante caché *stale* o excepciones tipadas capturables sin derribar el servidor).
- **Cero fuzzy matching heurístico:** prohibido `difflib`, Levenshtein o similitud aproximada de cadenas en `matcher.py` (alto riesgo de falsos positivos en NCAAB).
- **Cero red real en tests:** toda la suite corre con `socket.socket` bloqueado usando `MockOddsClient` y `httpx.MockTransport`.
- **Cero dependencias nuevas:** no se añaden paquetes a `pyproject.toml` ni nuevas variables a `.env.example` (`ODDS_API_KEY` y `DAILY_ODDS_API_LIMIT=50` ya existen).

---

## 4. Bloque A — Cliente HTTP, presupuesto duro, caché y seguridad

### 4.1 Reutilización obligatoria de `backend/adapters/`
`build_odds_client(env_settings=..., ...)` aplica exactamente estas reglas:
1. Si `env_settings.mock_mode is True`: devuelve `MockOddsClient` (emite `OddsWarningCode.MOCK_MODE_ACTIVE`, `0` llamadas de red).
2. Si `env_settings.mock_mode is False`:
   - Lee `api_key = env_settings.secret_for(ExternalProvider.ODDS_API)` (`env_settings.odds_api_key`).
   - Si falta o está vacía, lanza inmediatamente `SecretConfigurationError` (**prohibido caer silenciosamente a `MockOddsClient`**).
   - Construye `SQLiteCacheStore(env_settings.sqlite_db_path)` (si no se inyectó `cache_store`), `SecretRedactor(env_settings.all_secret_values())` y `ResilientHttpClient`:
     - `provider = ExternalProvider.ODDS_API`
     - `base_url = "https://api.the-odds-api.com"`
     - `daily_limit = env_settings.daily_limit_for(ExternalProvider.ODDS_API)` (default **`50`** llamadas/día UTC)
     - `config = HttpClientConfig()` (`timeout_seconds <= 10.0`, `max_retries <= 2`, `base_backoff_seconds = 0.5`)
   - Instala `SecretRedactingFilter(redactor)` en el logger `"backend.odds"` (además de `"backend.adapters"`, `"httpx"` y `"httpcore"` ya filtrados por `ResilientHttpClient`).

### 4.2 Endpoints de The Odds API v4 y protección del presupuesto (50/día UTC)
1. **Mercados principales por liga (`fetch_league_odds`):**
   - `GET /v4/sports/{league_config.odds_api_sport_key}/odds`
   - Parámetros: `apiKey=<secret>`, `regions="eu,us"` (configurable), `markets="spreads,totals"`, `oddsFormat="decimal"`, `dateFormat="iso"`.
   - Coste presupuestario: **1** llamada por liga (con `ttl_seconds = league_config.cache_ttl_seconds`).
2. **Líneas alternativas bajo demanda (`fetch_event_alternate_odds`):**
   - `GET /v4/sports/{league_config.odds_api_sport_key}/events/{odds_event_id}/odds`
   - Parámetros: `apiKey=<secret>`, `regions="eu,us"`, `markets="alternate_spreads,alternate_totals"`, `oddsFormat="decimal"`, `dateFormat="iso"`.
   - Se invoca explícitamente por `odds_event_id` (jamás de forma automática para toda la cartelera) para proteger el Hard Cap de 50 llamadas/día UTC; comparte el mismo `ResilientHttpClient` y el mismo contador diario en `api_usage_log`.
3. **Protección de `ODDS_API_KEY`:**
   - The Odds API v4 exige `apiKey` como parámetro de consulta; `ResilientHttpClient._sanitize_params` lo elimina **antes** de calcular `cache_key` y escribir en `http_response_cache`, y `SecretRedactor` redacta tanto el valor literal como el patrón `apiKey=...` en logs, `api_usage_log`, `raw_market_json` y excepciones (`raise ExternalAPIError(...) from None`).
4. **Hard Cap y fallos `429`/`5xx`:**
   - La llamada nº 51 del mismo día UTC **no sale a red**: si existe entrada previa en `http_response_cache`, devuelve caché expirada con `from_cache=True, is_stale=True, hard_cap_blocked=True` y `OddsWarningCode.DAILY_HARD_CAP_REACHED`; si no existe caché, lanza `DailyHardCapExceededError`.
   - Ante `429`, `5xx`, timeout o error de transporte: máximo `2` reintentos con backoff exponencial (`0.5s`, `1.0s`), cada intento reservado atómicamente en `api_usage_log` vía `BEGIN IMMEDIATE`; al agotarse, degradación limpia a caché previa (`STALE_CACHE_FALLBACK`) o `ExternalAPIError` sanitizado (nunca una excepción sin controlar que tumbe FastAPI).

---

## 5. Bloque B — Normalización de mercados, validación y De-vigging

### 5.1 Reglas de normalización (`normalizer.py`)
Para cada evento del JSON upstream:
1. **Aislamiento de deporte/liga:** `event["sport_key"]` debe existir y coincidir exactamente con `league_config.odds_api_sport_key`. Un evento con `sport_key` distinto se descarta con `OddsWarningCode.MALFORMED_UPSTREAM_RECORD` (nunca se mezcla una liga dentro de otra).
2. **Timestamps obligatorios:** `commence_time` se parsea con `parse_upstream_utc` a UTC estricto. Cada mercado de cada casa requiere `bookmaker_last_update_utc` (tomado de `market.last_update` o, si ausente, `bookmaker.last_update`). Si falta o no es UTC/ISO válido, se descarta ese mercado con `MALFORMED_UPSTREAM_RECORD`.
3. **Emparejamiento de pares de resultados por mercado y línea:**
   - **`spreads` / `alternate_spreads` (`MarketType.SPREAD`):**
     - Cada outcome debe traer `name` coincidente con `event.home_team` (`Selection.HOME`) o `event.away_team` (`Selection.AWAY`), `price` numérico finito y `point` numérico finito múltiplo de `0.25` (`|4 * point - round(4 * point)| < LINE_TOL`) con `|point| <= 60.0`.
     - Se emparejan resultados opuestos donde `point_home == -point_away` (dentro de `LINE_TOL`). Si una línea solo tiene un lado, lados duplicados en la misma casa/línea o puntos incompatibles (p. ej. `-4.5` y `+5.0`), ese par se descarta con `OddsWarningCode.INVALID_MARKET_DISCARDED`.
     - Convención canónica de `line`: la línea del equipo `HOME` (p. ej. `-4.5` → `side_a = HOME (-4.5)`, `side_b = AWAY (+4.5)`).
   - **`totals` / `alternate_totals` (`MarketType.TOTAL`):**
     - Cada outcome debe traer `name` `"Over"` (`Selection.OVER`) o `"Under"` (`Selection.UNDER`, case-insensitive), `price` numérico finito y `point` múltiplo de `0.25` con `50.0 <= point <= 350.0`.
     - Se emparejan `OVER` y `UNDER` con igual `point` (`|point_over - point_under| < LINE_TOL`). Si falta un lado o hay duplicados en el mismo `point`, se descarta con `OddsWarningCode.INVALID_MARKET_DISCARDED`.
     - Convención canónica de `line`: el total positivo (`side_a = OVER`, `side_b = UNDER`).
   - Cualquier otro mercado del JSON (p. ej. `h2h`) se ignora silenciosamente si apareciera en el payload.
4. **Rechazo estricto de cuotas y overround (alineado con Spec 01 D5):**
   - Si cualquiera de las dos cuotas no es `float`/`int` (excluyendo `bool`), no es finita, o incumple `1.0 < odds <= 1000.0` (incluidas cuotas `<= 1.0` o cuotas americanas negativas), se descarta con `OddsWarningCode.INVALID_MARKET_DISCARDED`.
   - Se invoca `devig(DevigInput(decimal_odds=(side_a_odds, side_b_odds), method=devig_method))` de `backend.core_math`:
     - Si `overround < 1.0 - OVERROUND_TOL` (`1.0 - 1e-12`), `DevigInput` falla con `ValidationError` → el mercado de esa casa se descarta cerrado con `OddsWarningCode.INVALID_MARKET_DISCARDED` (jamás llega aguas abajo).
     - Si `|overround - 1.0| <= 1e-12`, D5 devuelve `fair_probabilities = implied_probabilities`, `fair_odds = decimal_odds`, `margin_pct = 0.0`.
   - Método por defecto: `DevigMethod.POWER` (configurable a `DevigMethod.PROPORTIONAL`).
5. **Un registro corrupto nunca tumba toda la jornada:** al igual que en Spec 03 (ADR-0004), un evento o mercado individual malformado o con cuotas inválidas se descarta individualmente adjuntando su `OddsWarning` auditable; solo un sobre JSON raíz inválido (p. ej. no es lista en `/odds` o no es objeto en `/events/{id}/odds`) lanza `AdapterValidationError`.

### 5.2 Referencia *sharp* vs. consenso y mejores cuotas (`MarketConsensus`)
Para cada línea `(market, is_alternate, line)` con `>= 1` `BookmakerMarketQuote` válido en un evento:
- **Casas *sharp* ordenadas por prioridad:** `DEFAULT_SHARP_BOOKMAKERS = ("pinnacle", "circa", "bookmaker")`.
- **Probabilidad y cuota justa de referencia:**
  1. Si alguna casa en `sharp_bookmakers` (en orden de prioridad) ofrece un `BookmakerMarketQuote` válido para esa línea:
     - `reference_source = ReferenceSource.SHARP_BOOKMAKER`
     - `reference_bookmaker_key = sharp_quote.bookmaker_key`
     - `reference_fair_prob_a / b = sharp_quote.devig.fair_probabilities`
     - `reference_fair_odds_a / b = sharp_quote.devig.fair_odds`
  2. Si **ninguna** casa *sharp* ofrece esa línea:
     - Se adjunta `OddsWarningCode.SHARP_BOOKMAKER_UNAVAILABLE`.
     - `reference_source = ReferenceSource.CONSENSUS`, `reference_bookmaker_key = None`.
     - Media aritmética de las `fair_probabilities` de todas las casas válidas en esa línea (`p_a = mean(q.devig.fair_probabilities[0])`, `p_b = mean(q.devig.fair_probabilities[1])`, normalizadas por `p_a + p_b` para garantizar `abs(p_a + p_b - 1.0) < 1e-12`), y `reference_fair_odds_a = 1.0 / p_a`, `reference_fair_odds_b = 1.0 / p_b`.
- **Mejores cuotas ejecutables:**
  - `best_side_a` = cuota máxima de `side_a_odds` entre las casas válidas de la línea (desempate determinista: primero casa *sharp*, luego orden alfabético de `bookmaker_key`).
  - `best_side_b` = análogo para `side_b_odds`.
  - Se conservan además todas las cotizaciones individuales (`quotes: tuple[BookmakerMarketQuote, ...]`) ordenadas por `(not is_sharp, bookmaker_key)` para trazabilidad y persistencia en `odds_snapshots`.

---

## 6. Bloque C — Emparejamiento partido ↔ cuota, persistencia `odds_snapshots` y CLV

### 6.1 Emparejamiento determinista y anti-ambigüedad (`matcher.py`)
`match_odds_events_to_games(league_config, odds_events, candidate_games, team_aliases=None, max_tipoff_diff=timedelta(hours=2))`:
1. **Aislamiento de liga:** verifica que todo `event.league_id is league_config.league_id` y `event.sport_key == league_config.odds_api_sport_key`, y que todo `game.league_id is league_config.league_id`; cualquier violación lanza `LeagueIsolationError`.
2. **Normalización canónica `normalize_team_name(name, league_id, aliases)`:**
   - Descomposición Unicode `NFKD` descartando marcas combinantes (tildes/diacríticos: `Fenerbahçe Beko` → `fenerbahce beko`, `Žalgiris Kaunas` → `zalgiris kaunas`), minúsculas, sustitución de puntuación por espacio y colapso de espacios.
   - Búsqueda en diccionario explícito de alias aislado por `LeagueId` (p. ej. NBA `"la clippers" -> "los angeles clippers"`, Euroliga `"real madrid baloncesto" -> "real madrid"`, NCAAB `"uconn huskies" -> "connecticut huskies"`).
   - **Prohibido fuzzy matching:** si dos nombres no son iguales tras normalización + tabla explícita de alias de esa liga, **no coinciden** (`"Miami (FL) Hurricanes"` nunca empareja con `"Miami (OH) RedHawks"`).
3. **Condición de coincidencia (orden estricto Home/Away):**
   - `|event.commence_time_utc - game.tipoff_utc| <= max_tipoff_diff` (default `2 h`)
   - `norm(event.home_team) == norm(game.home_team_name)` AND `norm(event.away_team) == norm(game.away_team_name)`.
   - Si Home y Away aparecen invertidos entre el proveedor de stats y el de cuotas, **no** se empareja ni se invierte silenciosamente el spread.
4. **Descarte estricto de ambigüedades:**
   - `0` candidatos → evento pasa a `unmatched_events` con `OddsWarningCode.UNMATCHED_ODDS_EVENT`.
   - `> 1` candidatos para un mismo evento (`1→N`) → evento descartado en `ambiguous_events` con `OddsWarningCode.AMBIGUOUS_GAME_MATCH`.
   - `> 1` eventos coincidiendo con el mismo `game_id` (`N→1`) → **todos** esos eventos se descartan en `ambiguous_events` con `OddsWarningCode.AMBIGUOUS_GAME_MATCH`.
   - Solo las correspondencias biyectivas `1↔1` se devuelven en `matched: tuple[MatchedGameOdds, ...]`.

### 6.2 Esquema SQLite `odds_snapshots` y doble cerrojo `as_of_utc` (`repository.py`)
Usa `connect_sqlite(db_path)` de Spec 03 (`PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, cierre garantizado en `finally:`).

```sql
CREATE TABLE IF NOT EXISTS odds_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    game_id TEXT NOT NULL,
    odds_event_id TEXT NOT NULL,
    market TEXT NOT NULL CHECK (market IN ('spread', 'total')),
    is_alternate INTEGER NOT NULL CHECK (is_alternate IN (0, 1)),
    line REAL NOT NULL,
    bookmaker_key TEXT NOT NULL,
    bookmaker_title TEXT NOT NULL,
    is_sharp INTEGER NOT NULL CHECK (is_sharp IN (0, 1)),
    side_a_selection TEXT NOT NULL,
    side_a_odds REAL NOT NULL CHECK (side_a_odds > 1.0),
    side_b_selection TEXT NOT NULL,
    side_b_odds REAL NOT NULL CHECK (side_b_odds > 1.0),
    overround REAL NOT NULL,
    devig_method TEXT NOT NULL,
    fair_prob_a REAL NOT NULL,
    fair_prob_b REAL NOT NULL,
    fair_odds_a REAL NOT NULL,
    fair_odds_b REAL NOT NULL,
    commence_time_utc TEXT NOT NULL,
    bookmaker_last_update_utc TEXT NOT NULL,
    fetched_at_utc TEXT NOT NULL,
    is_closing INTEGER NOT NULL DEFAULT 0 CHECK (is_closing IN (0, 1)),
    raw_market_json TEXT NOT NULL,
    UNIQUE (
        league_id, game_id, market, is_alternate, line,
        bookmaker_key, fetched_at_utc
    )
);

CREATE INDEX IF NOT EXISTS idx_odds_snapshots_league_game_fetched
    ON odds_snapshots (league_id, game_id, fetched_at_utc);

CREATE INDEX IF NOT EXISTS idx_odds_snapshots_league_game_closing
    ON odds_snapshots (league_id, game_id, is_closing, market, line);
```

Reglas de persistencia y lectura temporal:
1. Todos los timestamps se persisten con `format_utc_iso` (27 chars UTC fijos).
2. `save_snapshots(league_id, snapshots)` rechaza con `LeagueIsolationError` cualquier registro cuyo `league_id` no coincida, valida cada snapshot contra `OddsSnapshotRecord` (`STRICT`) e inserta en transacción `BEGIN IMMEDIATE` con `INSERT OR IGNORE` (append-only; jamás sobreescribe snapshots históricos ya registrados).
3. **Doble cerrojo `as_of_utc`:**
   - Toda lectura exige `league_id: LeagueId` y `as_of_utc: datetime` tz-aware UTC (`validate_as_of_utc` → `InvalidAsOfUtcError`).
   - **Cerrojo 1 (SQL):** `WHERE league_id = ? AND fetched_at_utc < ? AND bookmaker_last_update_utc < ?` (estricto `<`).
   - **Cerrojo 2 (Python):** re-verifica cada fila reconstruida; si `row.league_id is not league_id` → `LeagueIsolationError`; si `row.fetched_at_utc >= as_of_utc` o `row.bookmaker_last_update_utc >= as_of_utc` → `DataLeakageError`.
   - **Lectura puntual `get_snapshot_by_id(league_id, snapshot_id, as_of_utc)`:** si el registro existe en esa liga con `fetched_at_utc >= as_of_utc` o `bookmaker_last_update_utc >= as_of_utc`, lanza **`DataLeakageError`** (mismo patrón que `StatsHistoryRepository.get_completed_game`).

### 6.3 Captura de línea de cierre (`closing_odds`) para CLV
- Constante `CLOSING_WINDOW = timedelta(minutes=30)`.
- `capture_closing_line(league_id, game_id, tipoff_utc, as_of_utc, market, line, is_alternate=False, sharp_bookmakers=DEFAULT_SHARP_BOOKMAKERS) -> ClosingLineSnapshot | None`:
  1. Valida `as_of_utc` y `tipoff_utc` (`InvalidAsOfUtcError` si no son UTC).
  2. **Guardia anti-leakage:** exige `as_of_utc >= tipoff_utc`. Si `as_of_utc < tipoff_utc`, lanza **`DataLeakageError`** (prohibido conocer o congelar una línea de cierre antes del inicio del partido).
  3. Busca únicamente snapshots de `(league_id, game_id, market, is_alternate, line)` con `tipoff_utc - CLOSING_WINDOW <= fetched_at_utc < tipoff_utc` y `bookmaker_last_update_utc < tipoff_utc` (jamás cuotas *in-play* con timestamp `>= tipoff_utc`, ni cuotas obsoletas anteriores a `tipoff_utc - 30 min`).
  4. Si no existe ninguno en esa ventana, devuelve `None`.
  5. Si ya existen snapshots marcados `is_closing = 1` para esa `(league_id, game_id, market, is_alternate, line)` (cierre congelado previamente), devuelve el cierre congelado sin mutarlo (inmutabilidad compatible con ROADMAP §06).
  6. En caso contrario, selecciona el último snapshot por `bookmaker_key` dentro de la ventana: prioriza la casa *sharp* de mayor prioridad (`SHARP_BOOKMAKER`), o construye consenso de las casas disponibles (`CONSENSUS` + `SHARP_BOOKMAKER_UNAVAILABLE`), marca `is_closing = 1` en las filas elegidas dentro de `BEGIN IMMEDIATE` y devuelve `ClosingLineSnapshot` (incluyendo `closing_odds_a`, `closing_odds_b`, `closing_fair_prob_a/b`, `closing_fair_odds_a/b`, `captured_at_utc`, `bookmaker_last_update_utc` y `reference_source`).
- `get_closing_line(...)`: misma guardia `as_of_utc >= tipoff_utc`, solo lectura de un cierre ya congelado (o `None`).

---

## 7. Contratos Pydantic v2 (`STRICT`), Protocolos e Interfaz Pública (`backend/odds/`)

```python
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Generic, Mapping, Protocol, Sequence, TypeVar

from pydantic import BaseModel, Field

from backend.adapters.env_settings import EnvSettings, ExternalProvider
from backend.adapters.http_client import HttpClientConfig
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_contracts import GameRecord, UtcDatetime
from backend.core_math import (
    STRICT, DecimalOdds, DevigMethod, DevigResult, MarketType, Probability, Selection,
)
from backend.leagues import LeagueConfig, LeagueId

T = TypeVar("T")

THE_ODDS_API_BASE_URL = "https://api.the-odds-api.com"
DEFAULT_ODDS_REGIONS = "eu,us"
DEFAULT_SHARP_BOOKMAKERS: tuple[str, ...] = ("pinnacle", "circa", "bookmaker")
DEFAULT_MAX_TIPOFF_DIFF = timedelta(hours=2)
CLOSING_WINDOW = timedelta(minutes=30)


class OddsApiMarketKey(StrEnum):
    SPREADS = "spreads"
    TOTALS = "totals"
    ALTERNATE_SPREADS = "alternate_spreads"
    ALTERNATE_TOTALS = "alternate_totals"


class OddsWarningCode(StrEnum):
    MOCK_MODE_ACTIVE = "mock_mode_active"
    DAILY_HARD_CAP_REACHED = "daily_hard_cap_reached"
    STALE_CACHE_FALLBACK = "stale_cache_fallback"
    MALFORMED_UPSTREAM_RECORD = "malformed_upstream_record"
    INVALID_MARKET_DISCARDED = "invalid_market_discarded"
    SHARP_BOOKMAKER_UNAVAILABLE = "sharp_bookmaker_unavailable"
    AMBIGUOUS_GAME_MATCH = "ambiguous_game_match"
    UNMATCHED_ODDS_EVENT = "unmatched_odds_event"


class ReferenceSource(StrEnum):
    SHARP_BOOKMAKER = "sharp_bookmaker"
    CONSENSUS = "consensus"


class OddsWarning(BaseModel):
    model_config = STRICT
    code: OddsWarningCode
    provider: ExternalProvider = ExternalProvider.ODDS_API
    message: str = Field(min_length=1, max_length=500)


class OddsResult(BaseModel, Generic[T]):
    model_config = STRICT
    data: T
    provider: ExternalProvider = ExternalProvider.ODDS_API
    from_cache: bool
    is_stale: bool
    hard_cap_blocked: bool
    fetched_at_utc: UtcDatetime
    warnings: tuple[OddsWarning, ...] = ()


class BookmakerMarketQuote(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    odds_event_id: str = Field(min_length=1, max_length=128)
    bookmaker_key: str = Field(min_length=1, max_length=64)
    bookmaker_title: str = Field(min_length=1, max_length=128)
    is_sharp: bool
    market: MarketType
    is_alternate: bool
    line: float                           # validator: múltiplo de 0.25; |line|<=60 SPREAD; [50,350] TOTAL
    side_a_selection: Selection           # HOME o OVER
    side_a_odds: DecimalOdds
    side_b_selection: Selection           # AWAY o UNDER
    side_b_odds: DecimalOdds
    devig: DevigResult                    # validator: devig.decimal_odds == (side_a_odds, side_b_odds)
    bookmaker_last_update_utc: UtcDatetime
    fetched_at_utc: UtcDatetime
    raw_market_json: str = Field(min_length=2)


class BestSideOffer(BaseModel):
    model_config = STRICT
    selection: Selection
    decimal_odds: DecimalOdds
    bookmaker_key: str = Field(min_length=1, max_length=64)
    bookmaker_title: str = Field(min_length=1, max_length=128)
    is_sharp: bool
    bookmaker_last_update_utc: UtcDatetime


class MarketConsensus(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    odds_event_id: str
    market: MarketType
    is_alternate: bool
    line: float
    devig_method: DevigMethod
    reference_source: ReferenceSource
    reference_bookmaker_key: str | None   # validator: non-None <=> SHARP_BOOKMAKER
    reference_fair_prob_a: Probability    # validator: abs(prob_a + prob_b - 1.0) < 1e-12
    reference_fair_prob_b: Probability
    reference_fair_odds_a: float = Field(gt=1.0)
    reference_fair_odds_b: float = Field(gt=1.0)
    best_side_a: BestSideOffer
    best_side_b: BestSideOffer
    quotes: tuple[BookmakerMarketQuote, ...] = Field(min_length=1)


class NormalizedOddsEvent(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    odds_event_id: str = Field(min_length=1, max_length=128)
    sport_key: str = Field(min_length=3, max_length=64)
    commence_time_utc: UtcDatetime
    home_team: str = Field(min_length=1, max_length=128)
    away_team: str = Field(min_length=1, max_length=128)
    fetched_at_utc: UtcDatetime
    markets: tuple[MarketConsensus, ...]
    # validator: home_team != away_team; todos los markets coherentes con league_id y odds_event_id


class MatchedGameOdds(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    game: GameRecord
    odds_event: NormalizedOddsEvent
    # validator: game.league_id == odds_event.league_id == league_id


class MatchBatchResult(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    matched: tuple[MatchedGameOdds, ...]
    unmatched_events: tuple[NormalizedOddsEvent, ...]
    ambiguous_events: tuple[NormalizedOddsEvent, ...]
    warnings: tuple[OddsWarning, ...]


class OddsSnapshotRecord(BaseModel):
    model_config = STRICT
    snapshot_id: int | None = None
    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    odds_event_id: str = Field(min_length=1, max_length=128)
    market: MarketType
    is_alternate: bool
    line: float
    bookmaker_key: str = Field(min_length=1, max_length=64)
    bookmaker_title: str = Field(min_length=1, max_length=128)
    is_sharp: bool
    side_a_selection: Selection
    side_a_odds: DecimalOdds
    side_b_selection: Selection
    side_b_odds: DecimalOdds
    overround: float
    devig_method: DevigMethod
    fair_prob_a: Probability
    fair_prob_b: Probability
    fair_odds_a: float = Field(gt=1.0)
    fair_odds_b: float = Field(gt=1.0)
    commence_time_utc: UtcDatetime
    bookmaker_last_update_utc: UtcDatetime
    fetched_at_utc: UtcDatetime
    is_closing: bool = False
    raw_market_json: str = Field(min_length=2)


class ClosingLineSnapshot(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    game_id: str
    market: MarketType
    is_alternate: bool
    line: float
    tipoff_utc: UtcDatetime
    reference_source: ReferenceSource
    reference_bookmaker_key: str | None
    closing_odds_a: DecimalOdds
    closing_odds_b: DecimalOdds
    closing_fair_prob_a: Probability
    closing_fair_prob_b: Probability
    closing_fair_odds_a: float = Field(gt=1.0)
    closing_fair_odds_b: float = Field(gt=1.0)
    bookmaker_last_update_utc: UtcDatetime
    captured_at_utc: UtcDatetime          # validator: tipoff_utc - CLOSING_WINDOW <= captured_at_utc < tipoff_utc
    warnings: tuple[OddsWarning, ...] = ()


class OddsClient(Protocol):
    def fetch_league_odds(
        self,
        *,
        league_config: LeagueConfig,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = DEFAULT_ODDS_REGIONS,
    ) -> OddsResult[tuple[NormalizedOddsEvent, ...]]: ...

    def fetch_event_alternate_odds(
        self,
        *,
        league_config: LeagueConfig,
        odds_event_id: str,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = DEFAULT_ODDS_REGIONS,
    ) -> OddsResult[NormalizedOddsEvent]: ...


def build_odds_client(
    *,
    env_settings: EnvSettings,
    cache_store: SQLiteCacheStore | None = None,
    fixtures_dir: Path | None = None,
    transport: object | None = None,  # httpx.BaseTransport | None
    client_config: HttpClientConfig | None = None,
    sharp_bookmakers: tuple[str, ...] = DEFAULT_SHARP_BOOKMAKERS,
    clock_fn: object = ...,           # Callable[[], datetime]
    sleep_fn: object = ...,           # Callable[[float], None]
) -> OddsClient: ...
```

---

## 8. Casos borde obligatorios (`tests/test_odds_client.py`)

| # | Caso | Escenario / Entrada | Resultado exigido |
|---|---|---|---|
| E01 | Llamada nº 51 con caché previa | `DAILY_ODDS_API_LIMIT=50` (y límite configurable `N=2` en unit test); llamada nº `N+1` tras expirar TTL | **0 llamadas HTTP**; devuelve caché expirada con `hard_cap_blocked=True, is_stale=True` y `OddsWarningCode.DAILY_HARD_CAP_REACHED` |
| E02 | Llamada nº 51 sin caché previa | Límite diario alcanzado para un endpoint nunca cacheado | **0 llamadas HTTP**; lanza `DailyHardCapExceededError` |
| E03 | Reinicio del Hard Cap en nuevo día UTC | 50/50 llamadas en `2026-11-15T23:55Z`; llamada en `2026-11-16T00:05Z` | Permitida y contabilizada en `2026-11-16` |
| E04 | Timeout `> 10s` o `max_retries > 2` | `HttpClientConfig(timeout_seconds=11.0)` o `max_retries=3` | `ValidationError` |
| E05 | Reintentos `429` / `503` y degradación limpia | `MockTransport` responde `429 → 503 → 200` y `503 × 3` (con y sin caché previa) | Backoff `0.5s`, `1.0s`; tras agotar reintentos sirve `STALE_CACHE_FALLBACK` o lanza `ExternalAPIError` sin caída no controlada |
| E06 | Sin reintentos ante `401` / `404` | `MockTransport` responde `401` o `404` | `1` solo intento HTTP, `ExternalAPIError` inmediato |
| E07 | Anti-fuga de `ODDS_API_KEY` | Clave `SUPER_SECRET_ODDS_KEY_999` enviada en `?apiKey=...` con `500` y `TimeoutException` | `"SUPER_SECRET_ODDS_KEY_999"` ausente en `caplog`, `str(exc)`/`repr(exc)`/traceback, `http_response_cache`, `api_usage_log` y `odds_snapshots.raw_market_json` |
| E08 | Cuota `<= 1.0` o americana negativa | Outcome con `price = 1.0`, `0.95`, `-110` o `NaN` | Mercado descartado con `INVALID_MARKET_DISCARDED`; contrato directo lanza `ValidationError` |
| E09 | Mercado con lado incompleto | Spread con solo `HOME` sin `AWAY`, o Total con solo `Over` sin `Under` | Descartado con `INVALID_MARKET_DISCARDED` |
| E10 | Puntos inconsistentes o no múltiplos de `0.25` | Spread `-4.5` vs `+5.0`, Total `220.5` vs `221.0`, o línea `-4.3` | Descartado con `INVALID_MARKET_DISCARDED` |
| E11 | `overround < 1.0 - 1e-12` | Misma casa cotizando `2.10` y `2.10` (`overround = 0.9524`) | Descartado cerrado con `INVALID_MARKET_DISCARDED` (jamás llega aguas abajo) |
| E12 | `overround == 1.0` exacto (D5) | Casa cotizando `2.00` y `2.00` | Aceptado: `margin_pct == 0.0`, `fair_probabilities == (0.5, 0.5)`, `fair_odds == (2.0, 2.0)` |
| E13 | Snapshot sin `bookmaker_last_update_utc` o sin `fetched_at_utc` | Payload sin `last_update` ni en mercado ni en bookmaker | Descartado cerrado con `MALFORMED_UPSTREAM_RECORD` |
| E14 | `sport_key` de otra liga en respuesta | Evento con `sport_key="basketball_euroleague"` al consultar `LeagueConfig(NBA)` | Descartado con `MALFORMED_UPSTREAM_RECORD` (cero contaminación cruzada) |
| E15 | Emparejamiento ambiguo `1→N` y `N→1` | 2 partidos candidatos en la ventana `±2 h` para 1 evento, o 2 eventos apuntando al mismo `game_id` | Descartados en `ambiguous_events` con `AMBIGUOUS_GAME_MATCH` (`0` emparejados) |
| E16 | Home/Away invertidos o fuera de ventana `±2 h` | Mismo duelo con localía invertida o `commence_time` a `3 h` de `tipoff_utc` | No emparejado (`unmatched_events` + `UNMATCHED_ODDS_EVENT`) |
| E17 | Falsos positivos en NCAAB sin alias | `"Miami (FL) Hurricanes"` vs `"Miami (OH) RedHawks"` | No emparejados (cero fuzzy matching) |
| E18 | Mezcla entre ligas en matcher o repositorio | `match_odds_events_to_games` o `save_snapshots(NBA, [euro_snapshot])` | `LeagueIsolationError` |
| E19 | `as_of_utc` naive o con offset no-UTC | Lecturas de `OddsSnapshotRepository` con `datetime` naive o `-05:00` | `InvalidAsOfUtcError` |
| E20 | Fuga temporal en `odds_snapshots` | Snapshot con `fetched_at_utc >= as_of_utc` (frontera `==` y futuro `>`) y bypass SQL directo | Excluido en `list_*`; **`DataLeakageError`** en `get_snapshot_by_id` y en cerrojo Python |
| E21 | Captura/lectura de `closing_odds` antes del tip-off | `capture_closing_line` o `get_closing_line` con `as_of_utc < tipoff_utc` | `DataLeakageError` |
| E22 | Exclusión de cuotas *in-play* y cuotas obsoletas en cierre | Snapshots en `tipoff - 2h`, `tipoff - 10m` y `tipoff + 5m` | Solo `tipoff - 10m` es elegible; si solo existen `-2h` y `+5m`, devuelve `None` |
| E23 | Ausencia de casa *sharp* (Pinnacle) | Evento con solo casas blandas (`draftkings`, `fanduel`) | `reference_source = ReferenceSource.CONSENSUS`, `SHARP_BOOKMAKER_UNAVAILABLE`, `sum(fair_prob) == 1.0` |
| E24 | `MOCK_MODE=false` sin `ODDS_API_KEY` y fixture corrupto en `MOCK_MODE=true` | Falta `ODDS_API_KEY` con `mock_mode=False`; JSON inválido en `fixtures_dir` con `mock_mode=True` | `SecretConfigurationError` (sin fallback a mock) y `FixtureLoadError` |

## 9. Escenarios verificables obligatorios (`tests/test_odds_client.py`)
1. **T01 — Flujo end-to-end en `MOCK_MODE=true` para NBA, Euroliga y NCAAB:** carga `odds.json` y `alternate_odds.json` con `socket.socket` bloqueado (`MOCK_MODE_ACTIVE`), empareja con partidos de `tests/fixtures/stats/`, persiste en `odds_snapshots` y consulta respetando `as_of_utc`.
2. **T02 — Normalización The Odds API v4 sobre `httpx.MockTransport`:** verifica `/v4/sports/{sport_key}/odds` y `/v4/sports/{sport_key}/events/{id}/odds` (incluyendo líneas medias, enteras, cuartos y alternativas), persistencia en `http_response_cache` (`fetched_at_utc`, `ttl_seconds = cfg.cache_ttl_seconds`) y registro en `api_usage_log`.
3. **T03 — De-vigging y separación *sharp* vs. consenso vs. mejores cuotas:** verifica que `BookmakerMarketQuote.devig` coincide exactamente con `backend.core_math.devig` (tanto `POWER` como `PROPORTIONAL`), `abs(p_a + p_b - 1.0) < 1e-12`, selección prioritaria de Pinnacle como *sharp*, fallback a consenso cuando falta Pinnacle, y extracción correcta de `best_side_a` / `best_side_b`.
4. **T04 — Captura e inmutabilidad de `closing_odds` para CLV:** persiste una secuencia temporal de snapshots (apertura `-6h`, intermedio `-1h`, cierre `-8m`, *in-play* `+5m`), captura el cierre en `as_of_utc = tipoff + 1m`, confirma que elige `-8m` (nunca `+5m`), y verifica que insertar un snapshot nuevo después no altera el cierre ya congelado (`is_closing = 1`).
5. **T05 — Auditoría de Hard Cap de 50 llamadas/día UTC:** ejecuta 50 consultas distintas exitosas (`api_usage_log == 50`) y verifica que la llamada nº 51 queda bloqueada con `0` llamadas HTTP adicionales.
6. **T06 — Resiliencia HTTP (`429`/`503`) y degradación limpia:** verifica backoff exponencial, conteo atómico de reintentos en `api_usage_log` y retorno desde caché *stale* sin caídas.
7. **T07 — Emparejamiento multi-liga con diacríticos y alias:** valida `"Fenerbahçe Beko"` ↔ `"Fenerbahce Beko"`, `"Žalgiris Kaunas"` ↔ `"Zalgiris Kaunas"`, `"LA Clippers"` ↔ `"Los Angeles Clippers"`, y descarte de ambigüedades en NCAAB.
8. **T08 — Higiene estática (`backend/odds/**/*.py`):** escaneo AST + texto prohibiendo `TODO`, `FIXME`, `NotImplementedError`, `except:`, líneas `pass` aisladas, `dotenv`, `os.environ`, creación directa de `httpx.Client`, imports de `scipy` (debe delegar en `backend.core_math.devig`), `difflib`/`rapidfuzz`, `backend.modeling` o `frontend`.

## 10. Dependencias y variables de entorno
- **Cero dependencias nuevas** en `pyproject.toml` (`httpx`, `pydantic`, `scipy` ya declarados).
- **Cero variables nuevas** en `.env.example` (`ODDS_API_KEY` y `DAILY_ODDS_API_LIMIT=50` ya declarados y cargados por `EnvSettings`).

## 11. Criterios de aceptación (DoD de la Spec 04)
1. `pytest -v` (toda la suite: Specs 01, 02, 03, 03b y 04) 100 % verde, sin warnings (`filterwarnings = ["error"]`) y con `socket.socket` bloqueado.
2. `pytest --cov=backend/odds --cov-branch --cov-report=term-missing --cov-fail-under=85` ≥ 85 % líneas y ramas (manteniendo ≥ 90 % en `backend/modeling`, ≥ 85 % en `backend/adapters`, ≥ 90 % en `backend/leagues` y ≥ 95 % en `backend/core_math`).
3. `mypy --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds` sin errores.
4. Implementados los 24 casos borde `E01–E24`, los 8 escenarios `T01–T08` y los fixtures multi-liga en `tests/fixtures/odds/`.
5. Criterios de bloqueo: ver `specs/ROADMAP.md` § 04.

## 12. Decisiones ratificadas en aprobación (2026-12-21)
1. **Q1 (Paquete dedicado `backend/odds/`) — Aprobado:** el cliente, normalizador, matcher y repositorio de snapshots viven en `backend/odds/`, reutilizando `backend/adapters/`, `backend/core_math/` y `backend/leagues/` sin reabrir Spec 03 ni diluir su cobertura.
2. **Q2 (De-vigging por defecto `DevigMethod.POWER`) — Aprobado:** `DevigMethod.POWER` por defecto, con `DevigMethod.PROPORTIONAL` seleccionable por parámetro explícito.
3. **Q3 (Prioridad *sharp* y fallback a consenso) — Aprobado:** lista ordenada `("pinnacle", "circa", "bookmaker")` como referencia *sharp* prioritaria; en su ausencia, media de probabilidades limpias de consenso con `OddsWarningCode.SHARP_BOOKMAKER_UNAVAILABLE`.
4. **Q4 (Emparejamiento determinista sin fuzzy matching y ventana `±2 h`) — Aprobado:** normalización Unicode `NFKD` sin diacríticos + tabla de alias explícita por liga + `|commence_time - tipoff_utc| <= 2 h`, orden estricto Home/Away y descarte inmediato de casos `1→N` o `N→1`.
5. **Q5 (Ventana de cierre pre-partido `CLOSING_WINDOW = 30 min`) — Aprobado:** `closing_odds` selecciona el último snapshot válido en `[tipoff_utc - 30 min, tipoff_utc)` (jamás cuotas *in-play* `>= tipoff_utc`), exigible solo cuando `as_of_utc >= tipoff_utc` (`DataLeakageError` antes del tip-off).
6. **Q6 (Líneas alternativas bajo demanda) — Aprobado:** `fetch_event_alternate_odds` por `odds_event_id` (`/v4/sports/{sport_key}/events/{event_id}/odds`) separado de `fetch_league_odds` (1 llamada/liga) para proteger el Hard Cap de 50 llamadas/día UTC.
7. **Q7 (Regiones por defecto `"eu,us"`) — Aprobado:** `regions="eu,us"` por defecto (configurable por llamada) para cubrir Pinnacle/casas europeas y casas estadounidenses en las 3 ligas.
