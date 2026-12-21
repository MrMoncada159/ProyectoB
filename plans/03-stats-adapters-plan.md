# PLAN 03 — Stats Adapters & Shared Resilience (`backend/adapters/`)

| Campo | Valor |
|---|---|
| ID | `03-stats-adapters-plan` |
| Spec asociada | `specs/03-stats-adapters.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0004` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-21) |
| Fecha | 2026-12-21 |
| Cobertura exigida | ≥ 85 % líneas **y** ramas en `backend/adapters/` (≥ 95 % `core_math`, ≥ 90 % `leagues`) |

> **Regla SDD:** Ningún archivo en `backend/adapters/`, `tests/`, `pyproject.toml`, `.env.example` ni `.venv` se modifica hasta recibir `APROBADO PLAN 03` y `APROBADAS TASKS 03`.

---

## 1. Entorno, dependencias y archivos de soporte (tras aprobación)

1. **Dependencia HTTP en `pyproject.toml` + `.venv`:**
   - Añadir `"httpx>=0.27,<1.0"` a `[project.dependencies]` (`httpx` incluye `py.typed` nativo para `mypy --strict`).
   - Instalar en `.venv`: `.\.venv\Scripts\python.exe -m pip install "httpx>=0.27,<1.0"`.
2. **Cierre de R2 en `.env.example`:**
   - Añadir `DAILY_API_BASKETBALL_LIMIT=80` (y comentario opcional de `DAILY_NBA_API_LIMIT=80` si aplica).
3. **Verificación de SQLite WAL en `.gitignore`:**
   - Confirmar que `.gitignore` incluye `data/*.db`, `data/*.db-journal`, `data/*.db-wal` y `data/*.db-shm` (ya presentes en líneas 7–10; si faltara alguno se añadiría) y verificar con:
     ```powershell
     git check-ignore data/engine.db data/engine.db-wal data/engine.db-shm
     ```

---

## 2. Arquitectura modular (`backend/adapters/` y `tests/`)

| Archivo | Responsabilidad exacta |
|---|---|
| `backend/adapters/exceptions.py` | 11 excepciones de dominio (`AdapterError`, `TemporalGuardError`, `InvalidAsOfUtcError`, `DataLeakageError`, `LeagueIsolationError`, `SecretConfigurationError`, `DailyHardCapExceededError`, `ExternalAPIError`, `AdapterValidationError`, `UnsupportedProviderForLeagueError`, `FixtureLoadError`) con docstrings únicamente (**cero `pass`**). |
| `backend/adapters/clock.py` | `validate_as_of_utc(dt)` (exige `datetime`, no `bool`, `tzinfo is not None` y `utcoffset() == timedelta(0)` → si no, `InvalidAsOfUtcError`), `format_utc_iso(dt)` (`YYYY-MM-DDTHH:MM:SS.ffffffZ`, 27 chars fijos), `parse_utc_iso(raw)`. |
| `backend/adapters/env_settings.py` | `ExternalProvider` (`api_basketball`, `nba_api`, `odds_api`, `gemini_api`), `DEFAULT_DB_PATH = <repo_root>/data/engine.db`, `EnvSettings` (`STRICT`, `SecretStr \| None`, `mock_mode: bool = True`, límites `80/80/50/30`), y `load_env_settings(env_file=None, environ=None)` que parsea `.env` sin mutar `os.environ` (prohibido `dotenv.load_dotenv()`). |
| `backend/adapters/redaction.py` | `SecretRedactor` (literales registrados + regex query params `api_key`/`key`/`token`/`secret`/`password` + cabeceras `x-apisports-key`/`x-goog-api-key`/`authorization`) y `SecretRedactingFilter` (`logging.Filter` que reescribe `record.msg = sanitize(record.getMessage()); record.args = ()`). |
| `backend/adapters/sqlite_store.py` | `@contextmanager def connect_sqlite(db_path: Path)` habilitando `PRAGMA foreign_keys = ON` y `PRAGMA journal_mode = WAL`, **cerrando siempre `conn.close()` en `finally:`**; `SQLiteCacheStore` para `http_response_cache` (`fetched_at_utc`, `ttl_seconds`) y `api_usage_log` con reserva atómica `BEGIN IMMEDIATE` antes de salir a red. |
| `backend/adapters/http_client.py` | `HttpClientConfig` (`STRICT`, `timeout_seconds <= 10.0`, `max_retries <= 2`, `base_backoff_seconds = 0.5`), `RawHttpResult`, `ResilientHttpClient` con `httpx.BaseTransport \| None`, `clock_fn` y `sleep_fn` inyectables; cierre garantizado de `httpx.Client`; *Read-Through Cache* + *Pre-Flight Hard Cap*; reintentos solo ante `429`/`5xx`/`TimeoutException`/`TransportError`; fallback `STALE_CACHE_FALLBACK` o `raise ExternalAPIError(redacted) from None`. |
| `backend/adapters/stats_contracts.py` | `UtcDatetime`, `GameStatus`, `WarningCode`, `AdapterWarning`, `AdapterResult[T]`, `GameRecord`, `TeamBoxScoreRecord` (`points == 2*fgm + fg3m + ftm`, etc.), `StatsAdapter` (`Protocol`). |
| `backend/adapters/stats_api_basketball.py` | `ApiBasketballStatsAdapter` (`GET /games` con descarte individual de partido corrupto + `WarningCode.MALFORMED_UPSTREAM_RECORD`; `GET /games/statistics/teams` validando par completo `(home_box, away_box)` cerrado con `AdapterValidationError`, `x-apisports-key`). |
| `backend/adapters/stats_nba_api.py` | `NbaStatsHttpAdapter` concreto sobre `ResilientHttpClient` (`ExternalProvider.NBA_API`, exclusivo `LeagueId.NBA` → `UnsupportedProviderForLeagueError` en Euroliga/NCAAB; mismo descarte individual en listado y validación cerrada en box score). |
| `backend/adapters/stats_mock.py` | `MockStatsAdapter` determinista desde `tests/fixtures/stats/<league_id>/{games.json,box_scores.json}` (`WarningCode.MOCK_MODE_ACTIVE`, guardia `NBA_API` solo `NBA`) + fábrica `build_stats_adapter(...)` que lanza `SecretConfigurationError` si `mock_mode=False` y falta clave (**cero fallback silencioso a mock**). |
| `backend/adapters/stats_repository.py` | `StatsHistoryRepository` con tablas `games` y `team_box_scores` (PK compuesta con `league_id`), `upsert_games` / `upsert_game_box_scores` (`LeagueIsolationError`, consistencia marcador↔box score), y 4 lecturas (`list_completed_games`, `list_team_box_scores`, `get_completed_game`, `get_game_box_scores`) con doble cerrojo `as_of_utc` (SQL `<` + Python `DataLeakageError`). |
| `backend/adapters/__init__.py` | Re-exportación explícita vía `__all__`. |
| `tests/fixtures/stats/{nba,euroleague,ncaab}/` | `games.json` y `box_scores.json` deterministas con partidos pasados, prórroga, *back-to-back*, sede neutral (NCAAB), frontera exacta `== T_REF` y futuros `> T_REF`. |
| `tests/fixtures/api_basketball/` & `tests/fixtures/nba_api/` | Payloads JSON crudos de respuesta para tests de normalización sobre `httpx.MockTransport` (eliminando `tests/fixtures/.gitkeep`). |
| `tests/test_stats_adapters.py` | Suite completa: `T01–T06`, `E01–E22` y ramas defensivas con `socket.socket` bloqueado. |

---

## 3. Trampas técnicas identificadas y mitigaciones

| Trampa | Riesgo | Mitigación |
|---|---|---|
| `with sqlite3.connect(...)` en Python | **No** cierra la conexión; bajo `filterwarnings = ["error"]` y Windows provoca `ResourceWarning` y `WinError 32` sobre `-wal`/`-shm` | Usar `@contextmanager def connect_sqlite` con `try ... finally: conn.close()` en toda operación SQLite. |
| Logs y excepciones de `httpx` | `record.args` y `__cause__` (`HTTPStatusError`) pueden filtrar `?apiKey=...` | `SecretRedactingFilter` que reemplaza `record.msg = sanitize(record.getMessage()); record.args = ()`, silenciar `httpcore` crudo y relanzar siempre con `raise ExternalAPIError(...) from None`. |
| Orden lexicográfico ISO-8601 en SQLite | Offsets distintos o microsegundos omitidos rompen `tipoff_utc < :as_of` | Normalizar y persistir siempre en formato fijo UTC de 27 chars: `YYYY-MM-DDTHH:MM:SS.ffffffZ`. |
| `api_usage_log` y reintentos | Un reintento `503` podría exceder el Hard Cap si solo se valida antes de la primera llamada | Reservar fila `IN_FLIGHT` en `api_usage_log` dentro de `BEGIN IMMEDIATE` **antes de cada intento físico de red**, incluidos reintentos. |
| Fallback silencioso a mock | Ocultar errores de configuración con `MOCK_MODE=false` | `build_stats_adapter` exige `SecretStr` no vacío cuando `mock_mode=False`, lanzando `SecretConfigurationError` antes de construir el adaptador. |
| `bool` como `datetime`/número o `pass` | Invariantes estrictos y escáner estático `T06` | Validar `isinstance(dt, datetime) and not isinstance(dt, bool)` y usar solo docstrings en excepciones. |

---

## 4. Estrategia de pruebas (`tests/test_stats_adapters.py`)

- Fixture autouse que bloquea `socket.socket` (costo \$0).
- **Bloque A (`T01–T06`):** e2e en `MOCK_MODE=true` para las 3 ligas (`nba`, `euroleague`, `ncaab`), normalización `API-Basketball` y `NBA_API` sobre `httpx.MockTransport`, cálculo de Four Factors + Pace + minutos con prórroga, auditoría de Hard Cap bajo ráfaga con `503`, y escáner estático AST/texto (`T06`).
- **Bloque B (`E01–E22`):** cobertura exhaustiva de todos los casos borde (`as_of_utc` naive/no-UTC, partidos/box scores futuros, frontera exacta, bypass SQL detectado por Python, aislamiento entre ligas, `MOCK_MODE`, caché fresca, Hard Cap con/sin caché, reinicio de día UTC, reintentos `429`/`503`, no-reintento `401`/`404`, `timeout > 10s`/`max_retries > 2`, anti-fuga de `SUPER_SECRET_KEY_999`, box score corrupto, partido `FINAL` empatado, `NBA_API` en Euroliga/NCAAB, fixture corrupto/ausente).
- **Bloque C (ramas defensivas):** `EnvSettings` (parseo `.env`, booleanos inválidos, límites `<= 0`, claves vacías), `parse_utc_iso` inválido, `upsert_game_box_scores` con equipo inconsistente/puntaje dispar/juego no encontrado, `fetch_games` con sobre corrupto vs registro individual corrupto (`MALFORMED_UPSTREAM_RECORD`), `fetch_game_box_scores` incompleto (`AdapterValidationError`) para alcanzar cómodamente ≥ 85 % en líneas y ramas.

---

## 5. Comandos obligatorios de verificación (DoD Spec 03)

```powershell
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95
.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters
```

La Spec 03 solo pasará a `[x] Completada` en `specs/ROADMAP.md` cuando los 5 comandos terminen con código de salida `0` y sus salidas reales queden reportadas.

---

## 6. Kill Switch
Si un test falla dos iteraciones seguidas por la misma causa o exige modificar un contrato de Spec 01, Spec 02 o Spec 03, se **DETIENE** la ejecución y se informa al usuario antes de continuar.
