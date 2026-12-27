# PLAN 12b — Calendario de Partidos Futuros y Actualización desde la UI (`12b-schedule-calendar-ui`)

| Campo | Valor |
|---|---|
| ID | `12b-schedule-calendar-ui-plan` |
| Spec asociada | `specs/12b-schedule-calendar-ui.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0016` (Aceptada) |
| Estado | 🟢 APROBADO (implementado y verificado con los 13 checks del DoD) |
| Fecha | `2026-12-26` |
| Cobertura exigida | `≥ 90 %` líneas y ramas en `backend/pipeline/`; `≥ 85 %` en `backend/web/`; `≥ 80 %` líneas, ramas y funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`; regresión intacta en los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes |

> **Regla SDD:** Ningún archivo de código, fixture, HTML, CSS ni test en `backend/`, `frontend/` o `tests/` se crea o edita hasta recibir `APROBADO PLAN 12B` y `APROBADAS TASKS 12B`.

---

## 1. Cero dependencias nuevas e inmutabilidad estricta

- **Cero cambios** en `pyproject.toml`, `.env.example`, `configs/leagues/*.yaml`, esquema SQLite ni en los 8 paquetes cerrados de Specs `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`).
- `backend/web/` mantiene exactamente **`3` archivos `.py`** (`__init__.py`, `app.py`, `runtime.py`).
- `frontend/` mantiene exactamente **`10` archivos** (`index.html`, `styles.css` y `8` `.mjs` en `frontend/js/`).
- Se reutilizan al 100 % `EspnStatsIngestor.ingest_schedule(...)`, `ResilientHttpClient`, `SQLiteCacheStore`, `SecretRedactor`, `model_artifact_path` / `load_persisted_model` y `ESPN_NBA_BASE_URL` dentro de `backend/pipeline/`.
- Cero llamadas a `The Odds API`, `Gemini` o `API-Basketball` al refrescar el calendario (`$0`).

---

## 2. Arquitectura exacta de cambios archivo por archivo

| Archivo | Cambios exactos |
|---|---|
| `backend/pipeline/contracts.py` | Añadir contratos `STRICT`: `RefreshScheduleRequest` (`days: int = Field(default=5, ge=1, le=7)`, `start_date: str | None = Field(default=None, min_length=10, max_length=10)`) y `ScheduleRefreshReport` (`league_id`, `as_of_utc`, `season`, `source: Literal["espn_live", "espn_cache", "mock_fixture", "unsupported_league", "degraded"]`, `start_date`, `days_requested`, `http_calls_made`, `games_upserted`, `hard_cap_blocked`, `partial`, `warnings: tuple[str, ...]`). Re-exportar en `__all__`. |
| `backend/pipeline/schedule_refresh.py` | **Nuevo módulo:** `parse_schedule_date_param(raw: str, flag_name: str) -> date`, `infer_nba_season(*, db_path: Path, models_dir: Path | None, reference_date: date) -> str` (consulta último `season` de `games` para `nba` en `mode=ro`, fallback a modelo persistido o regla determinista `mes >= 8`), y `refresh_league_schedule(*, env_settings, league_config, as_of_utc, days=5, start_date=None, models_dir=None, transport=None, clock_fn=utc_now, redactor=None) -> ScheduleRefreshReport`. Protege el presupuesto antes de llamar a `EspnStatsIngestor.ingest_schedule(...)`, captura `DailyHardCapExceededError`/`ExternalAPIError` devolviendo `source="degraded"` + advertencias sanitizadas, retorna `source="mock_fixture"` en `MOCK_MODE=true` (`0` red) y `source="unsupported_league"` para `euroleague`/`ncaab` en modo real (`0` red). |
| `backend/pipeline/__init__.py` | Re-exportar `RefreshScheduleRequest`, `ScheduleRefreshReport`, `infer_nba_season`, `parse_schedule_date_param` y `refresh_league_schedule`. |
| `backend/web/app.py` | - Ampliar `ScheduledGamesResponse` con `date_filter: str | None = None` y `days_filter: int | None = None` (retrocompatible).<br>- Añadir `RefreshScheduleResponse` (`STRICT`, reutilizando `ScheduledGameSummary`).<br>- Ampliar `GET /api/v1/leagues/{league_id}/games` con `date: Annotated[str | None, Query()] = None` y `days: Annotated[int | None, Query(ge=1, le=7)] = None` (excluyentes → `422 adapter_validation_error`, fecha inválida → `422 adapter_validation_error`, `0` llamadas HTTP).<br>- Registrar `POST /api/v1/leagues/{league_id}/games/refresh` delegando en `refresh_league_schedule(...)`, re-consultando `active_container.games_provider(cfg.league_id, cutoff)` y filtrando el rango `[start_date 00:00Z, start_date + days 00:00Z)` intersectado con `tipoff_utc >= cutoff` (manteniendo `len(py_files) == 3`). |
| `backend/web/__init__.py` | Re-exportar `RefreshScheduleRequest` y `RefreshScheduleResponse`. |
| `frontend/index.html` | En Paso 2 (`#panel-simple`), añadir barra compacta `.schedule-bar` (`role="group"`): `<label for="simple-schedule-date">Fecha (UTC)</label>`, `<input type="date" id="simple-schedule-date">`, botón `#btn-clear-schedule-date` (*"Todos los proximos"*), botón `#btn-refresh-schedule` (*"Actualizar calendario"*) y `<div id="simple-schedule-feedback" aria-live="polite"></div>`. |
| `frontend/js/api_client.mjs` | Ampliar método #12 `listScheduledGames(leagueId, asOfUtc = undefined, filter = undefined)` para aceptar `{ date, days }` opcionales (retrocompatible). Añadir método #15 `refreshScheduledGames(leagueId, payload = {})` (`POST /api/v1/leagues/{league_id}/games/refresh`). |
| `frontend/js/state.mjs` | Añadir `scheduleDateFilter: ""`, `scheduleRefreshing: false`, `scheduleFeedback: null` en `createInitialState()`; añadir acciones `SET_SCHEDULE_DATE`, `SET_SCHEDULE_REFRESHING`, `SET_SCHEDULE_FEEDBACK`; purgar las 3 en `SELECT_LEAGUE` (`INV-UI-07`). |
| `frontend/js/explainers.mjs` | Añadir helpers puros `formatFriendlyApiError(error)` (traduce `not_found` con `No unambiguous odds event matched game`, `daily_hard_cap_reached` y `adapter_validation_error` a mensajes claros en español) y `renderScheduleFeedback(feedback)` (XSS-safe, cero `<input>`/`<select>`/`<textarea>`). |
| `frontend/js/renderers.mjs` | Ampliar `renderErrorBanner(error)` para mostrar opcionalmente `error.hint` escapado cuando exista (retrocompatible al 100 % si se omite). |
| `frontend/js/app.mjs` | Cablear `#simple-schedule-date` (`change`), `#btn-clear-schedule-date` (`click`), `#btn-refresh-schedule` (`click` con `disabled` + *"Actualizando..."*, `days: 5`, `start_date: state.scheduleDateFilter || null` y `refreshSystem()` tras sincronizar); diferenciar mensaje de `<select>` vacío según si hay fecha filtrada; enriquecer errores capturados en `runSafe(...)` con `formatFriendlyApiError(...)`. |
| `frontend/styles.css` | Añadir estilos responsive `.schedule-bar`, `.schedule-feedback`, `.schedule-feedback-ok`, `.schedule-feedback-warn` (cero `style=`, cero `@import`, cero CDN). |
| `tests/test_pipeline_schedule_refresh.py` | **Nuevo:** pruebas `T02–T04` y `E05–E10` (`socket.socket` bloqueado, `httpx.MockTransport`). |
| `tests/frontend/api_client.test.mjs`, `state_renderers.test.mjs`, `explainers.test.mjs` | Cubrir `15` endpoints (filtros `{ date, days }` en #12 y método #15 `refreshScheduledGames`), `SET_SCHEDULE_*` + purga en `SELECT_LEAGUE`, `formatFriendlyApiError`, `renderScheduleFeedback`, `renderErrorBanner` con `hint`, escape XSS y cero `<input>` en renderers. |
| `tests/test_web_e2e.py` | Probar `GET /games?date=...`, `GET /games?days=...`, `E01–E05`, `POST /games/refresh` en `MOCK_MODE=true` y modo real degradado, manteniendo `len(py_files) == 3` y `len(fe_files) == 10` (`T01`, `T06`). |

---

## 3. Trampas técnicas y mitigaciones exactas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| `EspnStatsIngestor.ingest_schedule(...)` no atrapa `DailyHardCapExceededError` ni `ExternalAPIError` si no hay caché para una fecha | `POST /games/refresh` podría devolver HTTP `429`/`502`/`500` en lugar de degradar | En `refresh_league_schedule(...)`, revisar cuota restante antes de invocar red y envolver la llamada en `try/except (DailyHardCapExceededError, ExternalAPIError, CacheEntryNotFoundError)` devolviendo `source="degraded"`, `hard_cap_blocked`/`partial=True` y advertencia redactada (`E07`, `E08`). |
| `infer_nba_season(...)` sobre BD vacía o sin tabla `games` | `OperationalError` al arrancar en un entorno nuevo | Consultar con `mode=ro` verificando `_table_exists_ro(db_path, "games")` y envolviendo lectura del modelo; fallback determinista por calendario (`mes >= 8` → `YYYY-(YYYY+1)`, sino `(YYYY-1)-YYYY`). |
| `GET /games` recibe `date` y `days` juntos o `date=2026-02-30` | Filtro ambiguo o `ValueError` no sanitizado | Validar explícitamente lanzando `AdapterValidationError` → HTTP `422 adapter_validation_error` (`E03`, `E04`). |
| `renderers.mjs` / `explainers.mjs` no pueden emitir `<input>`/`<select>`/`<textarea>` | Romper invariante E2E | `<input type="date">` vive estáticamente en `frontend/index.html`; los helpers JS solo emiten texto/HTML de solo lectura escapado. |
| Conteo estricto `len(py_files) == 3` (`backend/web/`) y `len(fe_files) == 10` (`frontend/`) | Romper `test_t08_static_hygiene_backend_web_and_frontend` | Cero archivos nuevos en `backend/web/` o `frontend/`. |
| Desfase de `date` entre `refresh_league_schedule` y `listScheduledGames` tras pulsar *"Actualizar calendario"* | Mostrar partidos fuera de la fecha filtrada si el usuario eligió una fecha concreta | Si `state.scheduleDateFilter` está activo tras refrescar, re-consultar `listScheduledGames(lid, asOf, { date: state.scheduleDateFilter })` o filtrar con la misma fecha UTC exacta en la respuesta. |

---

## 4. Estrategia de pruebas (`T01–T06`, `E01–E12`)

- **`tests/test_pipeline_schedule_refresh.py` (`T02–T04`):** `MOCK_MODE=true` (`0` red, `mock_fixture`), `nba` con `espn_live` (`1..5` llamadas) y `espn_cache` (`0` llamadas), Hard Cap lleno (`degraded`, `hard_cap_blocked=True`), ESPN `503`/timeout (`degraded`, `partial=True`, secreto redactado si aplica), `euroleague`/`ncaab` (`unsupported_league`, `0` llamadas), inferencia `season` (desde `games`, desde modelo y fallback calendario para meses `< 8` y `>= 8`), y validación de `start_date` (`hoy - 2d`, `hoy + 31d`, formato inválido) y `days` (`0`, `8`).
- **Node v26 (`T05`, `E11–E12`):** `listScheduledGames` con `{ date, days }`, método #15 `refreshScheduledGames`, `SET_SCHEDULE_DATE` / `SET_SCHEDULE_REFRESHING` / `SET_SCHEDULE_FEEDBACK` + purga en `SELECT_LEAGUE`, `formatFriendlyApiError` (incluyendo `No unambiguous odds event matched game`), `renderScheduleFeedback`, `renderErrorBanner` con `hint`, escape XSS y cero `<input>` en renderers.
- **`tests/test_web_e2e.py` (`T01`, `T06`, `E01–E05`):** `GET /games?date=...`, `GET /games?days=...`, exclusión mutua `422`, fecha inválida `422`, `POST /games/refresh` en `MOCK_MODE=true` y modo real `euroleague`/`ncaab` (`unsupported_league`, `0` red), `len(py_files) == 3`, `len(fe_files) == 10` y CSP `'self'`.

---

## 5. Puerta DoD obligatoria (13 verificaciones en PowerShell)

1. `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend/*.test.mjs`
2. `.\.venv\Scripts\pytest.exe --cov=backend --cov-branch --cov-fail-under=0 -v`
3. `.\.venv\Scripts\coverage.exe report --include="backend/core_math/*" --fail-under=95`
4. `.\.venv\Scripts\coverage.exe report --include="backend/leagues/*" --fail-under=90`
5. `.\.venv\Scripts\coverage.exe report --include="backend/adapters/*" --fail-under=85`
6. `.\.venv\Scripts\coverage.exe report --include="backend/modeling/*" --fail-under=90`
7. `.\.venv\Scripts\coverage.exe report --include="backend/odds/*" --fail-under=85`
8. `.\.venv\Scripts\coverage.exe report --include="backend/gemini/*" --fail-under=85`
9. `.\.venv\Scripts\coverage.exe report --include="backend/services/*" --fail-under=90`
10. `.\.venv\Scripts\coverage.exe report --include="backend/api/*" --fail-under=90`
11. `.\.venv\Scripts\coverage.exe report --include="backend/web/*" --fail-under=85`
12. `.\.venv\Scripts\coverage.exe report --include="backend/pipeline/*" --fail-under=90`
13. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api backend/web backend/pipeline`
