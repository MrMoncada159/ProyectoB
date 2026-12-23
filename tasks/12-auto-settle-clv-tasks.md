# TASKS 12 — Auto-liquidación, Cuotas de Cierre (CLV) y Rutina Diaria (`12-auto-settle-clv`)

| Campo | Valor |
|---|---|
| ID | `12-auto-settle-clv-tasks` |
| Spec asociada | `specs/12-auto-settle-clv.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/12-auto-settle-clv-plan.md` |
| Estado | 🟢 COMPLETADA |
| Fecha | `2026-12-23` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 12` y `APROBADAS TASKS 12`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-12.1 — Contratos `STRICT` (`contracts.py`) y consulta `get_games_by_ids` (`db_queries.py`)**
  - **Archivos:** `backend/pipeline/contracts.py`, `backend/pipeline/db_queries.py`.
  - **Acción:** Añadir `SignalSettlementItem`, `AutoSettleReport`, `LineMovementDirection`, `SignalLineMovement`, `LeagueLineMovementsResponse`, `ClosingOddsCaptureReport`, `GoLiveProgressSummary` y `DailySyncReport` (`STRICT`) en `contracts.py`, y añadir `get_games_by_ids(*, db_path, league_id, game_ids)` aislada por `league_id` en `db_queries.py`.
  - **Trazabilidad:** Spec 12 §4.2, §5.3, §6.1, §7, §12 (`Q1–Q6`); `ADR-0015`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-12.2 — Motor de auto-liquidación idempotente (`settlement_sync.py`)**
  - **Archivos:** `backend/pipeline/settlement_sync.py`.
  - **Acción:** Implementar `auto_settle_league_signals(...)` con paginación completa (`limit=200` en bucle), filtro `APROBAR` por defecto (`include_all_verdicts=False`), omisión segura de `SCHEDULED`, `POSTPONED`, `CANCELLED`, empates, marcadores nulos y pre-tipoff, modo `--dry-run` sin escrituras SQLite, liquidación oficial vía `PaperTradingRepository.settle_signal(..., odds_repo=odds_repo)` e idempotencia ante `SignalAlreadySettledError`.
  - **Trazabilidad:** Spec 12 §4, §8 (`INV-S12-01`, `INV-S12-02`), §9 (`E01–E07`), §12 (`Q1`, `Q2`); `ADR-0015`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-12.3 — Captura de cuotas de cierre (`<= 1` HTTP/liga) y movimiento de línea (`closing_odds.py`)**
  - **Archivos:** `backend/pipeline/closing_odds.py`.
  - **Acción:** Implementar `compute_line_move_favorable_pts`, `classify_line_movement`, `compute_league_line_movements(...)` (read-only causal `< min(tipoff_utc, as_of_utc)`, priorizando sharp en `[tipoff - 30 min, tipoff)`, `clv_pct = None` si cambió la línea principal) y `capture_closing_odds_for_league(...)` (Fase 1 pre-tipoff máx. `1` llamada HTTP con `TheOddsApiClient.fetch_league_odds`, bloqueo en `MOCK_MODE=true` sin `--from-cache-only`, emparejamiento determinista y persistencia `INSERT OR IGNORE`; Fase 2 post-tipoff `0` HTTP congelando `is_closing = 1`).
  - **Trazabilidad:** Spec 12 §5, §8 (`INV-S12-03`–`INV-S12-06`), §9 (`E08–E14`, `E16`), §12 (`Q3`, `Q6`); `ADR-0015`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-12.4 — Rutina `daily-sync` (`daily_sync.py`), subcomandos CLI y exports**
  - **Archivos:** `backend/pipeline/daily_sync.py`, `backend/pipeline/cli.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Implementar `run_daily_sync(...)` (`ingest-history --days 3` → `settle-signals` siempre → `ingest-schedule --days 2` → opcional `capture-closing-odds` solo con `--capture-closing` → `paper_repo.build_metrics_report` → `GoLiveProgressSummary`); añadir `settle-signals`, `capture-closing-odds` y `daily-sync` en `cli.py` (texto + `--json`, exit codes `0`/`1`/`2`/`3` y redacción); re-exportar en `__init__.py`.
  - **Trazabilidad:** Spec 12 §4.3, §5.3, §6, §9 (`E15`), §12 (`Q4`); `ADR-0015`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-12.5 — Endpoint `GET /line-movements` (`backend/web/app.py`) y UI (`frontend/`)**
  - **Archivos:** `backend/web/app.py`, `backend/web/__init__.py`, `frontend/js/api_client.mjs`, `frontend/js/state.mjs`, `frontend/js/renderers.mjs`, `frontend/js/explainers.mjs`, `frontend/js/app.mjs`, `frontend/styles.css`.
  - **Acción:** Exponer `GET /api/v1/leagues/{league_id}/line-movements` (`len(py_files) == 3`, `404`/`422`/`200`, `0` red); añadir método #14 `getLeagueLineMovements` en `api_client.mjs`; añadir `lineMovementsBySignalId` y `SET_LINE_MOVEMENTS` (purgado en `SELECT_LEAGUE`) en `state.mjs`; mostrar `linea_tomada -> linea_cierre (±pts)` + `CLV%` en `renderSignalsHistory` (`renderers.mjs`) y dentro de `<details>` *"Mas informacion / ¿Por que?"* (`explainers.mjs`, escape XSS, cero `<input>`); cargar de forma no bloqueante en `app.mjs` y estilizar en `styles.css` manteniendo `len(fe_files) == 10`.
  - **Trazabilidad:** Spec 12 §7, §12 (`Q5` Opción A); `ADR-0015`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/web` y `node --check frontend/js/api_client.mjs frontend/js/state.mjs frontend/js/renderers.mjs frontend/js/explainers.mjs frontend/js/app.mjs` terminan con código `0`.

- [x] **TASK-12.6 — Suite de tests `backend/pipeline` (`T01–T06`, `E01–E16`)**
  - **Archivos:** `tests/test_pipeline_settlement_clv.py`.
  - **Acción:** Implementar pruebas offline (`socket.socket` bloqueado, `httpx.MockTransport`) cubriendo liquidación de 5 estados incluyendo cuartos, paginación `> 200`, `--dry-run`, `--all-verdicts`, omisión de no-`FINAL`/`POSTPONED`/`CANCELLED`, idempotencia, integración `closing_odds -> clv_pct`, máx. `1` llamada HTTP en ventana pre-tipoff, Hard Cap, exclusión post-tipoff, redacción de `ODDS_API_KEY`, matemática de signo de las 4 selecciones + `clv_pct=None`, rutina `daily-sync` degradada (`exit code 2`) y salidas CLI texto/`--json`.
  - **Trazabilidad:** Spec 12 §8, §9 (`E01–E16`), §10 (`T01–T06`), §11.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_settlement_clv.py tests/test_pipeline_ablation.py tests/test_pipeline_training_store.py tests/test_pipeline_cli_runtime.py tests/test_pipeline_ingestion.py tests/test_pipeline_espn.py tests/test_pipeline_espn_injuries.py --cov=backend/pipeline --cov-branch --cov-report=term-missing --cov-fail-under=90 -v` termina con código `0`.

- [x] **TASK-12.7 — Tests Node v26 (`>= 80 %`) y ampliación `tests/test_web_e2e.py` (`T07`)**
  - **Archivos:** `tests/frontend/api_client.test.mjs`, `tests/frontend/state_renderers.test.mjs`, `tests/frontend/explainers.test.mjs`, `tests/test_web_e2e.py`.
  - **Acción:** Actualizar conteo a `14` endpoints, cubrir `SET_LINE_MOVEMENTS` + purga por liga, `formatLineMovementSummary` (4 selecciones + `unavailable`), escape XSS, endpoint `GET /api/v1/leagues/{id}/line-movements` (`200`/`404`/`422`, `0` red), `len(py_files) == 3` y `len(fe_files) == 10`.
  - **Trazabilidad:** Spec 12 §7, §10 (`T07`), §11.
  - **Verificación:** Node v26 coverage (`>= 80 %` líneas/ramas/funciones en 7 módulos puros) y `.\.venv\Scripts\pytest.exe tests/test_web_e2e.py -v` terminan con código `0`.

- [x] **TASK-12.8 — Puerta DoD final (13 verificaciones), cierre en `ROADMAP.md` y reporte final**
  - **Archivos:** `specs/ROADMAP.md`, `plans/12-auto-settle-clv-plan.md`, `tasks/12-auto-settle-clv-tasks.md` (solo si las 13 verificaciones pasan con código `0`).
  - **Acción:** Ejecutar los 13 comandos exactos de `plans/12-auto-settle-clv-plan.md` §5, marcar `12-auto-settle-clv.md` como `[x] Completada` en `specs/ROADMAP.md` con métricas reales y mostrar el reporte final antes de commit.
  - **Trazabilidad:** Constitución §1 DoD; Spec 12 §11.
  - **Verificación:** Las 13 verificaciones terminan con código `0` y sin warnings críticos.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa, se intenta modificar un snapshot inmutable, se realiza más de `1` llamada HTTP por liga a `The Odds API` en `capture-closing-odds`, o arreglar un fallo exige tocar Specs `01–06`, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
