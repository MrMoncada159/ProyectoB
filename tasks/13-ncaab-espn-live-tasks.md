# TASKS 13 — NCAAB en Vivo vía ESPN (`13-ncaab-espn-live`)

| Campo | Valor |
|---|---|
| ID | `13-ncaab-espn-live-tasks` |
| Spec asociada | `specs/13-ncaab-espn-live.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/13-ncaab-espn-live-plan.md` |
| Estado | 🟢 COMPLETADA (TASK-13.1 a TASK-13.6 verificadas; pendiente commit) |
| Fecha | `2026-12-27` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 13` y `APROBADAS TASKS 13`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-13.1 — Perfiles multi-liga (`NBA`/`NCAAB`) en `backend/pipeline/espn_ingestor.py`**
  - **Archivos:** `backend/pipeline/espn_ingestor.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Añadir `ESPN_NCAAB_SCOREBOARD_ENDPOINT`, `ESPN_NCAAB_SUMMARY_ENDPOINT`, `ESPN_NCAAB_GROUPS = "50"`, `ESPN_NCAAB_LIMIT = 200`, `_EspnLeagueProfile` (`NBA` y `NCAAB`), `_get_espn_profile` (lanzando `UnsupportedProviderForLeagueError` para `euroleague`) y `_build_scoreboard_params`; soportar `season.type in (2, 3)`, filtro D1 limpio (`conferenceId` no vacío en ambos equipos), `game_id="espn_ncaab_{id}"`, `team_id="espn_ncaab_{team_id}"`, `displayName` (fallback `shortDisplayName`), `period >= 2` (`overtime_periods = max(0, period - 2)`), validación `/summary` por `team.id` y sustitución total de `LeagueId.NBA` hardcodeado por `profile.league_id`. Re-exportar las constantes nuevas en `__init__.py`.
  - **Trazabilidad:** Spec 13 §4, §7 (`INV-S13-01`–`INV-S13-03`), §8 (`E01–E09`), §11 (`Q1–Q4`); `ADR-0017`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-13.2 — `infer_league_season`, `refresh_league_schedule`, `daily_sync.py` y `cli.py`**
  - **Archivos:** `backend/pipeline/schedule_refresh.py`, `backend/pipeline/daily_sync.py`, `backend/pipeline/cli.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Implementar `infer_league_season` (manteniendo `infer_nba_season` como wrapper retrocompatible), habilitar `LeagueId.NBA` y `LeagueId.NCAAB` en `refresh_league_schedule` (manteniendo `mock_fixture` en `MOCK_MODE=true` y `unsupported_league` para `euroleague`), resolver `--provider auto` a `espn` para `nba` y `ncaab` en `daily_sync.py` y `cli.py` (rechazando `espn` solo para `euroleague` y `nba_api` fuera de `nba`). Re-exportar `infer_league_season` en `__init__.py`.
  - **Trazabilidad:** Spec 13 §5, §7 (`INV-S13-05`, `INV-S13-06`), §8 (`E10–E12`), §11 (`Q1`, `Q5`, `Q6`); `ADR-0017`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-13.3 — Fixtures NCAAB y nueva suite `tests/test_pipeline_ncaab_espn.py` (`T01–T05`)**
  - **Archivos:** `tests/fixtures/pipeline/espn_ncaab_scoreboard_sample.json`, `tests/fixtures/pipeline/espn_ncaab_summary_sample.json`, `tests/test_pipeline_ncaab_espn.py`.
  - **Acción:** Crear fixtures offline con casos regular (`period=2`), OT (`period=3`), 2OT (`period=4`), `neutralSite: true`, no-D1 (`conferenceId: null`), `season.type=1`, `season.type=3`, `SCHEDULED`, `totalTurnovers` vs. fallback `turnovers` y `summary` corrupto. Implementar `T01–T05` (`E01–E12`) con `socket.socket` bloqueado: parseo, `EspnStatsIngestor` (`groups=50&limit=200`, TTL `30 d`, idempotencia, aislamiento `nba`/`ncaab`), `infer_league_season`, `refresh_league_schedule`, CLI `daily-sync`, emparejamiento `NFKD` con `The Odds API`, entrenamiento walk-forward (`Student-t df=5.0`, `40 min`, `travel` neutro) y auto-liquidación contra `espn_ncaab_*`.
  - **Trazabilidad:** Spec 13 §7–§9 (`T01–T05`, `E01–E12`).
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_ncaab_espn.py -v` termina con código `0`.

- [x] **TASK-13.4 — Actualización transparente de las 4 aserciones previas (§6) (`T06`)**
  - **Archivos:** `tests/test_pipeline_espn.py`, `tests/test_pipeline_cli_runtime.py`, `tests/test_pipeline_schedule_refresh.py`, `tests/test_web_e2e.py`.
  - **Acción:** Ajustar exactamente los 4 puntos documentados en Spec 13 §6 (`test_pipeline_espn.py:519`, `test_pipeline_cli_runtime.py:251,268`, `test_pipeline_schedule_refresh.py:234`, `test_web_e2e.py:469`) manteniendo `euroleague` (y `--provider api_basketball`) cubriendo `unsupported_league`, `UnsupportedProviderForLeagueError`, Hard Cap y `503`. Confirmar `len(py_files) == 3` en `backend/web/` y `len(fe_files) == 10` en `frontend/`.
  - **Trazabilidad:** Spec 13 §6, §7 (`INV-S13-06`, `INV-S13-07`), §9 (`T06`).
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_espn.py tests/test_pipeline_cli_runtime.py tests/test_pipeline_schedule_refresh.py tests/test_web_e2e.py -v` termina con código `0`.

- [x] **TASK-13.5 — Cobertura focalizada `backend/pipeline` y `mypy --strict` sobre los 10 paquetes**
  - **Archivos:** ninguno (solo verificación; ajustar tests nuevos en `tests/test_pipeline_ncaab_espn.py` únicamente si alguna rama nueva quedara sin cubrir).
  - **Acción:** Validar que `backend/pipeline` mantiene `>= 90 %` líneas y ramas (incluyendo las ramas nuevas de `espn_ingestor.py`, `schedule_refresh.py`, `daily_sync.py` y `cli.py`) y que `mypy --strict` sobre los 10 paquetes reporta `0` errores.
  - **Trazabilidad:** Spec 13 §10.
  - **Verificación:** `pytest` focalizado de `pipeline` con `--cov=backend/pipeline --cov-branch --cov-fail-under=90` y `mypy --strict` (10 paquetes) terminan con código `0`.

- [x] **TASK-13.6 — Puerta DoD final (13 verificaciones), cierre en `ROADMAP.md` y reporte final**
  - **Archivos:** `specs/ROADMAP.md`, `plans/13-ncaab-espn-live-plan.md`, `tasks/13-ncaab-espn-live-tasks.md` (solo si las 13 verificaciones pasan con código `0`).
  - **Acción:** Ejecutar los 13 comandos exactos de `plans/13-ncaab-espn-live-plan.md` §5, confirmar cero cambios en Specs `01–06`, `backend/web/` ni `frontend/` vía `git status --short`, actualizar `ROADMAP.md` (`13-ncaab-espn-live.md` → `[x] Completada` con métricas reales) y presentar el reporte final antes de hacer commit.
  - **Trazabilidad:** Constitución §1 DoD; Spec 13 §10.
  - **Verificación:** Las 13 verificaciones terminan con código `0` y sin warnings críticos.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa, se admite un partido `FINAL` con `period < 2` o un rival no-D1, `MOCK_MODE=true` intenta abrir un socket, o arreglar un fallo exige tocar Specs `01–06`, `backend/web/`, `frontend/` o el esquema SQLite, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
