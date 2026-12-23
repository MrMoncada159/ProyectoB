# TASKS 10 — Reporte Automático de Lesiones desde ESPN (`10-espn-injuries`)

| Campo | Valor |
|---|---|
| ID | `10-espn-injuries-tasks` |
| Spec asociada | `specs/10-espn-injuries.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/10-espn-injuries-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-22) |
| Fecha | `2026-12-22` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 10` y `APROBADAS TASKS 10`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-10.1 — Contratos de lesiones y extensión `espn_team_id` (`"1"`–`"30"`)**
  - **Archivos:** `backend/pipeline/contracts.py`, `backend/pipeline/canonical_teams.py`.
  - **Acción:** Añadir `espn_team_id: str = Field(pattern=r"^\d{1,2}$")` a `CanonicalTeamEntry`, añadir `InjuryStatus`, `PlayerInjuryRecord`, `TeamInjuryReport` y `LeagueInjuriesSnapshot` (`STRICT`), poblar los 30 `espn_team_id` verificados (`"14"` MIA, `"12"` LAC, `"27"` WSH, etc.) y exponer `resolve_nba_by_espn_team_id`.
  - **Trazabilidad:** Spec 10 §1.3, §4, §11 (`Q2`); `ADR-0013`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-10.2 — Implementar `backend/pipeline/espn_injuries.py` y exports**
  - **Archivos:** `backend/pipeline/espn_injuries.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Implementar `normalize_injury_status`, `parse_espn_injuries_payload`, `parse_espn_summary_injuries_payload`, `format_matchup_injury_context` (`<= 2 500` chars, estrictamente cualitativo), `EspnInjuriesClient` (TTL `1200 s` bajo `ExternalProvider.NBA_API`, doble guardia `as_of_utc`, fail-safe, `unsupported_league` para no-NBA), `MockInjuriesClient` (`tests/fixtures/web/nba/injuries.json`, 0 red) e `InjuryAwareSignalOrchestrator(SignalOrchestrator)` (nota explícita para partidos sanos frescos, bloqueo de auto-inyección en caché *stale*/degradada, fusión con `news_text` manual, `0` llamadas Gemini cuando `math_passed=False`). Re-exportar en `__init__.py`.
  - **Trazabilidad:** Spec 10 §5, §6, §8 (`E01–E12`), §11 (`Q1–Q6`); `ADR-0013`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-10.3 — Cablear `backend/web/` y crear fixture mock `injuries.json`**
  - **Archivos:** `backend/web/runtime.py`, `backend/web/app.py`, `backend/web/__init__.py`, `tests/fixtures/web/nba/injuries.json`.
  - **Acción:** Instanciar `InjuryAwareSignalOrchestrator` en `_build_mock_container` y `_build_live_container`, exponer `GET /api/v1/leagues/{league_id}/injuries` en `backend/web/app.py` (HTTP `404`/`422`/`200` fail-safe, `len(py_files) == 3`) y crear `tests/fixtures/web/nba/injuries.json` alineado con `reports.json` (`NBA-T01`..`NBA-T06`, `updated_at_utc <= MOCK_CLOCK_UTC`).
  - **Trazabilidad:** Spec 10 §6, §7.1, §8 (`E13`, `E16`), §11 (`Q1`, `Q6`); `ADR-0013`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/web` termina con código `0`.

- [x] **TASK-10.4 — Integrar badge y lista de bajas en Modo Simple (`frontend/`)**
  - **Archivos:** `frontend/js/api_client.mjs`, `frontend/js/state.mjs`, `frontend/js/explainers.mjs`, `frontend/js/app.mjs`, `frontend/styles.css`.
  - **Acción:** Añadir método #13 `getLeagueInjuries` en `api_client.mjs`; añadir `injuriesReport`/`injuriesByTeamId` y `SET_INJURIES` (con purga en `SELECT_LEAGUE`) en `state.mjs`; añadir `summarizeMatchupInjuries` + badge compacto y sección **"Reporte oficial de lesiones (ESPN)"** dentro de `<details>` *"Mas informacion / ¿Por que?"* en `explainers.mjs` (escape XSS estricto, cero `<input>`/`<textarea>`/`<select>`); cargar de forma no bloqueante en `app.mjs` y estilizar en `styles.css` manteniendo `10` archivos en `frontend/`.
  - **Trazabilidad:** Spec 10 §7.2, §8 (`E14–E15`), §11 (`Q6`); `ADR-0013`.
  - **Verificación:** `node --check frontend/js/api_client.mjs frontend/js/state.mjs frontend/js/explainers.mjs frontend/js/app.mjs` termina con código `0`.

- [x] **TASK-10.5 — Tests backend (`T01–T04`, `E01–E12`) y cobertura `backend/pipeline >= 90 %`**
  - **Archivos:** `tests/fixtures/pipeline/espn_injuries_sample.json`, `tests/test_pipeline_espn_injuries.py`, `tests/test_pipeline_ingestion.py`.
  - **Acción:** Crear fixture sintético fiel a la respuesta real de ESPN, implementar `T01–T04` y `E01–E12` con `httpx.MockTransport` y `socket.socket` bloqueado, y verificar unicidad de las 6 columnas (incluyendo `espn_team_id`) en `test_pipeline_ingestion.py`.
  - **Trazabilidad:** Spec 10 §8 (`E01–E12`), §9 (`T01–T04`), §10.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_espn_injuries.py tests/test_pipeline_ingestion.py tests/test_pipeline_espn.py tests/test_pipeline_training_store.py tests/test_pipeline_cli_runtime.py --cov=backend/pipeline --cov-branch --cov-report=term-missing --cov-fail-under=90 -v` termina con código `0`.

- [x] **TASK-10.6 — Tests Node v26 (`T05`, `>= 80 %`) y ampliación `tests/test_web_e2e.py` (`T06–T07`)**
  - **Archivos:** `tests/frontend/api_client.test.mjs`, `tests/frontend/state_renderers.test.mjs`, `tests/frontend/explainers.test.mjs`, `tests/test_web_e2e.py`.
  - **Acción:** Cubrir método #13, `SET_INJURIES` + purga por liga, `summarizeMatchupInjuries`, badge compacto, `<details>`, XSS, `GET /api/v1/leagues/{id}/injuries` en mock/live/`unsupported_league`/`404`/`422`, render Node con datos reales del backend, `len(py_files) == 3` y `len(fe_files) == 10`.
  - **Trazabilidad:** Spec 10 §8 (`E13–E16`), §9 (`T05–T07`), §10.
  - **Verificación:** Node v26 coverage (`>= 80 %` líneas/ramas/funciones en 7 módulos puros) y `.\.venv\Scripts\pytest.exe tests/test_web_e2e.py -v` terminan con código `0`.

- [x] **TASK-10.7 — Puerta DoD final (13 verificaciones), cierre en `ROADMAP.md` y reporte final**
  - **Archivos:** `specs/ROADMAP.md`, `tasks/10-espn-injuries-tasks.md` (solo si las 13 verificaciones pasan con código `0`).
  - **Acción:** Ejecutar los 13 comandos de `plans/10-espn-injuries-plan.md` §5, actualizar `specs/ROADMAP.md` marcando `10-espn-injuries.md` como `[x] Completada` con métricas reales y mostrar el reporte final antes de commit.
  - **Trazabilidad:** Constitución §1 DoD; Spec 10 §10.
  - **Verificación:** Las 13 verificaciones terminan con código `0` y sin warnings críticos.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Specs `01–06`, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
