# TASKS 08b — Ingestor Público ESPN para NBA y Detección de `errors` en API-Basketball

| Campo | Valor |
|---|---|
| ID | `08b-espn-ingestor-tasks` |
| Spec asociada | `specs/08b-espn-ingestor.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/08b-espn-ingestor-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-22) |
| Fecha | `2026-12-22` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 08B` y `APROBADAS TASKS 08B`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-08b.1 — Extender catálogo canónico NBA con `espn_tricode`**
  - **Archivos:** `backend/pipeline/contracts.py`, `backend/pipeline/canonical_teams.py`.
  - **Acción:** Añadir `espn_tricode: str = Field(pattern=r"^[A-Z]{2,4}$")` a `CanonicalTeamEntry`, poblar las 30 franquicias verificadas (`GS`, `NO`, `NY`, `SA`, `UTAH`, `WSH` más las 24 idénticas), construir `_BY_ESPN_TRICODE` y exponer `resolve_nba_by_espn_tricode(tricode: str) -> CanonicalTeamEntry`.
  - **Trazabilidad:** Spec 08b §4, §8 (`E01`); `ADR-0011`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-08b.2 — Implementar `backend/pipeline/espn_ingestor.py`**
  - **Archivos:** `backend/pipeline/espn_ingestor.py`.
  - **Acción:** Implementar `ESPN_NBA_BASE_URL`, `HISTORICAL_IMMUTABLE_TTL_SECONDS = 2_592_000`, `parse_espn_scoreboard_payload(...)`, `parse_espn_summary_payload(...)` y `EspnStatsIngestor` (`ingest_schedule` solo no-`FINAL` e `ingest_history` día a día ascendente, filtro `season.type == 2` y `season.year`, prefijo `espn_{event_id}`, `totalTurnovers` con fallback `turnovers`, `overtime_periods = max(0, period - 4)`, `is_neutral_site`, omisión de `completed_ids`, presupuesto `min(max_calls, remaining_daily_cap)`, `from_cache_only`, validación `TeamBoxScoreRecord` y `upsert_game_box_scores` atómico).
  - **Trazabilidad:** Spec 08b §5, §8 (`E01–E09`, `E11–E12`, `E14`), §11 (`Q1`, `Q4`); `ADR-0011`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-08b.3 — Detección de `errors` en `ApiBasketballIngestor`, CLI y exports**
  - **Archivos:** `backend/pipeline/api_basketball_ingestor.py`, `backend/pipeline/cli.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Añadir `_extract_api_basketball_errors(root)` en `api_basketball_ingestor.py` emitiendo `WarningCode.MALFORMED_UPSTREAM_RECORD` con prefijo `"API-Basketball upstream error: ..."` en `/games` y `/games/statistics/teams` cuando `errors` sea `dict`/`list` no vacío. Actualizar `cli.py` con `--provider espn`, default `auto -> espn` para `nba`, `--start-date`, `--end-date`, `--days` (`60` history / `2` schedule), validación de fechas y exports en `__init__.py`.
  - **Trazabilidad:** Spec 08b §6, §7, §8 (`E10`, `E13–E14`), §11 (`Q2`, `Q5`, `Q6`); `ADR-0011`.
  - **Verificación:** `.\.venv\Scripts\python.exe -m backend.pipeline ingest-history --help`, `ingest-schedule --help` y `.\.venv\Scripts\mypy.exe --strict backend/pipeline` terminan con código `0`.

- [x] **TASK-08b.4 — Fixtures ESPN y `tests/test_pipeline_espn.py`**
  - **Archivos:** `tests/fixtures/pipeline/espn_scoreboard_sample.json`, `tests/fixtures/pipeline/espn_summary_sample.json`, `tests/test_pipeline_espn.py`.
  - **Acción:** Crear fixtures deterministas offline e implementar `T01–T06` y casos borde `E01–E14` con `httpx.MockTransport` y `socket.socket` bloqueado.
  - **Trazabilidad:** Spec 08b §8, §9 (`T01–T06`), §10.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_espn.py -v` termina con código `0` y sin warnings.

- [x] **TASK-08b.5 — Ajustar tests existentes y validar cobertura `backend/pipeline >= 90 %`**
  - **Archivos:** `tests/test_pipeline_ingestion.py`, `tests/test_pipeline_cli_runtime.py`.
  - **Acción:** Verificar unicidad de las 5 columnas en `T02` (incluyendo `espn_tricode`), cubrir `errors` no vacío en `ApiBasketballIngestor`, pasar `--provider` explícito en los subcasos legados de `test_t07` y añadir caso del nuevo default `auto -> espn`.
  - **Trazabilidad:** Spec 08b §9 (`T01`, `T05`, `T06`), §10.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_ingestion.py tests/test_pipeline_training_store.py tests/test_pipeline_cli_runtime.py tests/test_pipeline_espn.py --cov=backend/pipeline --cov-branch --cov-report=term-missing --cov-fail-under=90` termina con código `0`.

- [x] **TASK-08b.6 — Puerta DoD final (13 verificaciones), cierre en `ROADMAP.md` y commit de Spec 08b**
  - **Archivos:** `specs/ROADMAP.md`, `tasks/08b-espn-ingestor-tasks.md` (solo si las 13 verificaciones pasan con código `0`).
  - **Acción:** Ejecutar los comandos de `plans/08b-espn-ingestor-plan.md` §5 (Node v26 `≥ 80 %`, `pytest -v` + 10 umbrales `--fail-under` con ramas incluyendo `backend/pipeline ≥ 90 %`, `mypy --strict` sobre los 10 paquetes), actualizar `specs/ROADMAP.md` marcando `08b-espn-ingestor.md` como `[x] Completada` y mostrar el reporte final antes de commit (para luego ejecutar la carga real de NBA `2026-2027` tras confirmar el ajuste local de `DAILY_NBA_API_LIMIT=600`).
  - **Trazabilidad:** Constitución §1 DoD; Spec 08b §10.
  - **Verificación:** Todas las verificaciones terminan con código `0` y sin warnings críticos.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Specs `01–08` o `08b`, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
