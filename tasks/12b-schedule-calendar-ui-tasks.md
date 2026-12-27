# TASKS 12b — Calendario de Partidos Futuros y Actualización desde la UI (`12b-schedule-calendar-ui`)

| Campo | Valor |
|---|---|
| ID | `12b-schedule-calendar-ui-tasks` |
| Spec asociada | `specs/12b-schedule-calendar-ui.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/12b-schedule-calendar-ui-plan.md` |
| Estado | 🟢 COMPLETADA (TASK-12b.1 a TASK-12b.7 verificadas; pendiente commit) |
| Fecha | `2026-12-26` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 12B` y `APROBADAS TASKS 12B`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-12b.1 — Contratos `STRICT` (`backend/pipeline/contracts.py`)**
  - **Archivos:** `backend/pipeline/contracts.py`.
  - **Acción:** Añadir `RefreshScheduleRequest` (`days: 1..7`, default `5`, `start_date` opcional) y `ScheduleRefreshReport` (`source`: `espn_live | espn_cache | mock_fixture | unsupported_league | degraded`, `http_calls_made`, `games_upserted`, `hard_cap_blocked`, `partial`, `warnings`) y exportarlos en `__all__`.
  - **Trazabilidad:** Spec 12b §5.1, §11 (`Q1`, `Q5`); `ADR-0016`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-12b.2 — Módulo de sincronización bajo demanda (`backend/pipeline/schedule_refresh.py`) y exports**
  - **Archivos:** `backend/pipeline/schedule_refresh.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Implementar `parse_schedule_date_param`, `infer_nba_season` (último `season` en `games` `mode=ro`, fallback a modelo persistido o regla calendario `mes >= 8`) y `refresh_league_schedule` (bloqueo red en `MOCK_MODE=true` → `mock_fixture`, `unsupported_league` para `euroleague`/`ncaab` con `0` llamadas a `API-Basketball`, reutilización de `EspnStatsIngestor.ingest_schedule` con verificación previa de presupuesto y degradación segura a `degraded` ante `DailyHardCapExceededError`/`ExternalAPIError`/`CacheEntryNotFoundError`, sanitizando warnings con `SecretRedactor`). Re-exportar en `__init__.py`.
  - **Trazabilidad:** Spec 12b §5.2–§5.5, §7 (`INV-S12B-02`–`INV-S12B-04`), §8 (`E05–E10`), §11 (`Q1–Q3`, `Q5`); `ADR-0016`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-12b.3 — Filtrado `date`/`days` en `GET /games` y endpoint `POST /games/refresh` (`backend/web/`)**
  - **Archivos:** `backend/web/app.py`, `backend/web/__init__.py`.
  - **Acción:** Añadir `date_filter`/`days_filter` opcionales a `ScheduledGamesResponse`, añadir `RefreshScheduleResponse` reutilizando `ScheduledGameSummary`, permitir `date=YYYY-MM-DD` o `days=1..7` (mutuamente excluyentes, `422` ante conflicto o fecha inválida, `0` red) en `GET /api/v1/leagues/{league_id}/games`, y registrar `POST /api/v1/leagues/{league_id}/games/refresh` delegando en `refresh_league_schedule(...)` y re-consultando `games_provider` en el rango `[start_date, start_date + days)` intersectado con `tipoff_utc >= cutoff`. Mantener exactamente `3` archivos `.py` en `backend/web/`.
  - **Trazabilidad:** Spec 12b §4, §5, §7 (`INV-S12B-01`, `INV-S12B-05`), §8 (`E01–E05`, `E09–E10`), §11 (`Q4`, `Q5`); `ADR-0016`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/web` termina con código `0`.

- [x] **TASK-12b.4 — UI de calendario y mensajes amigables (`frontend/`, `10` archivos exactos)**
  - **Archivos:** `frontend/index.html`, `frontend/styles.css`, `frontend/js/api_client.mjs`, `frontend/js/state.mjs`, `frontend/js/explainers.mjs`, `frontend/js/renderers.mjs`, `frontend/js/app.mjs`.
  - **Acción:** Añadir barra `.schedule-bar` en Paso 2 (`<input type="date" id="simple-schedule-date">` con etiqueta `Fecha (UTC)`, botón *"Todos los proximos"*, botón *"Actualizar calendario"* con estado de carga y `#simple-schedule-feedback`); ampliar #12 `listScheduledGames` y añadir #15 `refreshScheduledGames` en `api_client.mjs`; añadir `scheduleDateFilter`, `scheduleRefreshing`, `scheduleFeedback` y acciones `SET_SCHEDULE_*` (purgadas en `SELECT_LEAGUE`) en `state.mjs`; añadir `formatFriendlyApiError` y `renderScheduleFeedback` en `explainers.mjs`; soportar `error.hint` opcional en `renderErrorBanner` (`renderers.mjs`); cablear eventos en `app.mjs` diferenciando selector vacío con fecha filtrada y estilizar en `styles.css`. Mantener `len(fe_files) == 10`, CSP `'self'`, cero `style=` y cero `<input>`/`<select>`/`<textarea>` en `renderers.mjs`/`explainers.mjs`.
  - **Trazabilidad:** Spec 12b §6, §7 (`INV-S12B-04`, `INV-S12B-05`), §8 (`E11`, `E12`), §11 (`Q1`, `Q4`); `ADR-0016`.
  - **Verificación:** `node --check frontend/js/api_client.mjs; node --check frontend/js/state.mjs; node --check frontend/js/explainers.mjs; node --check frontend/js/renderers.mjs; node --check frontend/js/app.mjs` termina con código `0`.

- [x] **TASK-12b.5 — Suite de tests `backend/pipeline` (`tests/test_pipeline_schedule_refresh.py`)**
  - **Archivos:** `tests/test_pipeline_schedule_refresh.py`.
  - **Acción:** Cubrir `T02–T04` y `E05–E10` con `socket.socket` bloqueado y `httpx.MockTransport`: `MOCK_MODE=true` (`mock_fixture`, `0` red), `nba` en vivo (`espn_live`) y caché caliente (`espn_cache`, `0` red), Hard Cap lleno (`degraded`, `hard_cap_blocked=True`), ESPN `503`/timeout (`degraded`, `partial=True`), `euroleague`/`ncaab` (`unsupported_league`, `0` red), `infer_nba_season` (desde `games`, desde modelo, fallback meses `< 8` y `>= 8`), y validación de `start_date`/`days`.
  - **Trazabilidad:** Spec 12b §5, §8 (`E05–E10`), §9 (`T02–T04`), §10.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_schedule_refresh.py tests/test_pipeline_espn.py tests/test_pipeline_settlement_clv.py --cov=backend/pipeline --cov-branch --cov-fail-under=90 -v` termina con código `0` (o en conjunto con el resto de `test_pipeline_*`).

- [x] **TASK-12b.6 — Tests Node v26 (`>= 80 %`) y ampliación `tests/test_web_e2e.py` (`T01`, `T05`, `T06`)**
  - **Archivos:** `tests/frontend/api_client.test.mjs`, `tests/frontend/state_renderers.test.mjs`, `tests/frontend/explainers.test.mjs`, `tests/test_web_e2e.py`.
  - **Acción:** Actualizar pruebas a `15` endpoints (filtros `{ date, days }` en #12 y #15 `refreshScheduledGames`), cubrir `SET_SCHEDULE_*` + purga en `SELECT_LEAGUE`, `formatFriendlyApiError` (`No unambiguous odds event matched game`, Hard Cap, validación), `renderScheduleFeedback`, `renderErrorBanner` con `hint`, escape XSS, `GET /games?date=...`/`days=...` (`422` excluyentes e inválidos, `0` red), `POST /games/refresh` (`MOCK_MODE=true` y `euroleague`/`ncaab` en modo real), `len(py_files) == 3` y `len(fe_files) == 10`.
  - **Trazabilidad:** Spec 12b §4, §6, §8 (`E01–E05`, `E11–E12`), §9 (`T01`, `T05`, `T06`), §10.
  - **Verificación:** Node v26 coverage (`>= 80 %` líneas/ramas/funciones en los 7 módulos puros) y `.\.venv\Scripts\pytest.exe tests/test_web_e2e.py -v` terminan con código `0`.

- [x] **TASK-12b.7 — Puerta DoD final (13 verificaciones), cierre en `ROADMAP.md` y reporte final**
  - **Archivos:** `specs/ROADMAP.md`, `plans/12b-schedule-calendar-ui-plan.md`, `tasks/12b-schedule-calendar-ui-tasks.md` (solo si las 13 verificaciones pasan con código `0`).
  - **Acción:** Ejecutar los 13 comandos exactos de `plans/12b-schedule-calendar-ui-plan.md` §5, confirmar cero cambios en Specs `01–06` vía `git status --short`, actualizar `ROADMAP.md` (`12b-schedule-calendar-ui.md` → `[x] Completada` con métricas reales) y mostrar el reporte final antes de hacer commit.
  - **Trazabilidad:** Constitución §1 DoD; Spec 12b §10.
  - **Verificación:** Las 13 verificaciones terminan con código `0` y sin warnings críticos.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa, `GET /games` o `MOCK_MODE=true` intenta abrir un socket, `POST /games/refresh` invoca `The Odds API`, `Gemini` o `API-Basketball`, o arreglar un fallo exige tocar Specs `01–06`, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
