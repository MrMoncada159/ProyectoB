# TASKS 03 — Stats Adapters & Shared Resilience (`backend/adapters/`)

| Campo | Valor |
|---|---|
| ID | `03-stats-adapters-tasks` |
| Spec asociada | `specs/03-stats-adapters.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/03-stats-adapters-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-21) |
| Fecha | 2026-12-21 |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 03` y `APROBADAS TASKS 03`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-03.1 — Dependencia `httpx`, `DAILY_API_BASKETBALL_LIMIT=80` y verificación WAL en `.gitignore`**
  - **Archivos:** `pyproject.toml`, `.env.example`, `.gitignore` (verificar/asegurar `data/*.db-wal` y `data/*.db-shm`), `.venv/`.
  - **Acción:** Añadir `"httpx>=0.27,<1.0"` a `pyproject.toml` e instalar en `.venv`; añadir `DAILY_API_BASKETBALL_LIMIT=80` a `.env.example`; verificar `data/*.db`, `data/*.db-wal`, `data/*.db-shm` con `git check-ignore`.
  - **Trazabilidad:** Spec 03 §10, §12 (R2, WAL).
  - **Verificación:** `.\.venv\Scripts\python.exe -c "import httpx; print(httpx.__version__)"` y `git check-ignore data/engine.db data/engine.db-wal data/engine.db-shm` terminan con código `0`.

- [x] **TASK-03.2 — Excepciones, reloj canónico UTC, `EnvSettings` y `SecretRedactor`**
  - **Archivos:** `backend/adapters/exceptions.py`, `backend/adapters/clock.py`, `backend/adapters/env_settings.py`, `backend/adapters/redaction.py`.
  - **Acción:** Implementar las 11 excepciones (sin `pass`), `validate_as_of_utc` / `format_utc_iso` (27 chars) / `parse_utc_iso`, `ExternalProvider` + `EnvSettings` (`SecretStr`, `mock_mode=True`, límites `80/80/50/30`, `data/engine.db`, sin `dotenv.load_dotenv()`), y `SecretRedactor` + `SecretRedactingFilter`.
  - **Trazabilidad:** Spec 03 §2, §4.1, §4.3, §6.1.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/adapters/exceptions.py backend/adapters/clock.py backend/adapters/env_settings.py backend/adapters/redaction.py` termina con código `0`.

- [x] **TASK-03.3 — `SQLiteCacheStore` (`WAL` + `BEGIN IMMEDIATE`) y `ResilientHttpClient`**
  - **Archivos:** `backend/adapters/sqlite_store.py`, `backend/adapters/http_client.py`.
  - **Acción:** Implementar `connect_sqlite` con cierre garantizado en `finally:`, tablas `http_response_cache` y `api_usage_log`, reserva atómica pre-vuelo en `api_usage_log`, `HttpClientConfig` (`timeout <= 10.0`, `max_retries <= 2`) y `ResilientHttpClient` con backoff exponencial solo en `429`/`5xx`/transitorios, degradación a caché expirada con `DAILY_HARD_CAP_REACHED` / `STALE_CACHE_FALLBACK` y `raise ExternalAPIError(...) from None`.
  - **Trazabilidad:** Constitución §4; Spec 03 §4.2, §4.3.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/adapters/sqlite_store.py backend/adapters/http_client.py` termina con código `0`.

- [x] **TASK-03.4 — Contratos estrictos de estadísticas y `StatsAdapter` Protocol**
  - **Archivos:** `backend/adapters/stats_contracts.py`.
  - **Acción:** Implementar `UtcDatetime`, `GameStatus`, `WarningCode`, `AdapterWarning`, `AdapterResult[T]`, `GameRecord`, `TeamBoxScoreRecord` (incluyendo `points == 2 * fgm + fg3m + ftm`, `reb >= orb + drb`, límites de tiros) y `StatsAdapter` (`Protocol`).
  - **Trazabilidad:** Spec 03 §5.1, §7.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/adapters/stats_contracts.py` termina con código `0`.

- [x] **TASK-03.5 — Adaptadores `ApiBasketballStatsAdapter`, `NbaStatsHttpAdapter`, `MockStatsAdapter` y fábrica**
  - **Archivos:** `backend/adapters/stats_api_basketball.py`, `backend/adapters/stats_nba_api.py`, `backend/adapters/stats_mock.py`.
  - **Acción:** Implementar adaptador HTTP de API-Basketball (descarte individual de partidos corruptos con `MALFORMED_UPSTREAM_RECORD` en listado; validación cerrada en `fetch_game_box_scores`), `NbaStatsHttpAdapter` concreto (exclusivo `LeagueId.NBA`), `MockStatsAdapter` determinista (`WarningCode.MOCK_MODE_ACTIVE`) y `build_stats_adapter(...)` (sin fallback silencioso a mock).
  - **Trazabilidad:** Spec 03 §5.2, §12 (Q2, Q3).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/adapters/stats_api_basketball.py backend/adapters/stats_nba_api.py backend/adapters/stats_mock.py` termina con código `0`.

- [x] **TASK-03.6 — `StatsHistoryRepository` (doble cerrojo `as_of_utc`) y API pública**
  - **Archivos:** `backend/adapters/stats_repository.py`, `backend/adapters/__init__.py`.
  - **Acción:** Implementar tablas `games` y `team_box_scores` (PK compuesta con `league_id`), `upsert_games` / `upsert_game_box_scores` (`LeagueIsolationError`), y las 4 consultas con `validate_as_of_utc` + filtro SQL `tipoff_utc < ?` + re-verificación Python (`DataLeakageError`). Re-exportar la API pública en `backend/adapters/__init__.py` con `__all__`.
  - **Trazabilidad:** Constitución §2; Spec 03 §6, §7.1.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/adapters` termina con código `0`.

- [x] **TASK-03.7 — Fixtures deterministas multi-liga y payloads crudos**
  - **Archivos:** `tests/fixtures/stats/{nba,euroleague,ncaab}/{games.json,box_scores.json}`, `tests/fixtures/api_basketball/*.json`, `tests/fixtures/nba_api/*.json` (eliminar `tests/fixtures/.gitkeep`).
  - **Acción:** Crear fixtures válidos contablemente con partidos pasados, prórroga (`overtime_periods >= 1`), *back-to-back* (`< 30h`), sede neutral (NCAAB), frontera exacta (`== T_REF`) y partidos futuros (`> T_REF`) para auditar anti-leakage.
  - **Trazabilidad:** Constitución §4; Spec 03 §2, §8 (`E03–E08`), §9 (`T01–T04`).
  - **Verificación:** Script inline en `.venv` valida que todos los JSON cargan con `MockStatsAdapter` en las 3 ligas con código `0`.

- [x] **TASK-03.8 — Suite completa de tests (`tests/test_stats_adapters.py`)**
  - **Archivos:** `tests/test_stats_adapters.py`.
  - **Acción:** Implementar fixture autouse de bloqueo de `socket.socket`, escenarios `T01–T06` (incluyendo higiene estática AST/texto y cálculo Four Factors/Pace), todos los casos borde `E01–E22`, y pruebas de ramas defensivas (`EnvSettings`, `clock`, `upsert_game_box_scores`, payloads corruptos).
  - **Trazabilidad:** Spec 03 §8, §9, §11.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_stats_adapters.py -v` 100 % verde sin warnings.

- [x] **TASK-03.9 — Puerta DoD, cierre en `ROADMAP.md` y commit de Spec 03**
  - **Archivos:** `specs/ROADMAP.md` (solo si los 5 comandos pasan con código `0`).
  - **Acción:**
    1. `.\.venv\Scripts\pytest.exe -v`
    2. `.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85`
    3. `.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90`
    4. `.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95`
    5. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters`
    6. Actualizar `specs/ROADMAP.md` marcando `03-stats-adapters.md` como `[x] Completada`, hacer commit de Spec 03 y reportar salidas reales + `git log -4 --oneline`.
  - **Trazabilidad:** Constitución §1 DoD; Spec 03 §11; `specs/ROADMAP.md` §03.
  - **Verificación:** Los 5 comandos terminan con código `0`, sin warnings y cumpliendo todos los umbrales de cobertura y tipado.

---

## Kill Switch de ejecución
Si cualquier test falla dos iteraciones seguidas por la misma causa, o requiere modificar un contrato de Spec 01, Spec 02 o Spec 03, **DETENER** la ejecución e informar al usuario antes de continuar.
