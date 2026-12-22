# TASKS 08 — Pipeline Operativo en Vivo (`backend/pipeline/`, `backend/web/runtime.py`)

| Campo | Valor |
|---|---|
| ID | `08-live-pipeline-tasks` |
| Spec asociada | `specs/08-live-pipeline.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/08-live-pipeline-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-22) |
| Fecha | `2026-12-21` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 08` y `APROBADAS TASKS 08`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-08.1 — `.gitignore` + contratos, excepciones, catálogo canónico NBA y consultas de solo lectura**
  - **Archivos:** `.gitignore`, `backend/pipeline/exceptions.py`, `backend/pipeline/contracts.py`, `backend/pipeline/canonical_teams.py`, `backend/pipeline/db_queries.py`.
  - **Acción:** Añadir `data/models/` a `.gitignore`. Crear excepciones de pipeline (re-exportando `DataLeakageError`, `InvalidAsOfUtcError`, `ModelUnavailableError`, `WalkForwardInsufficientDataError`), contratos Pydantic v2 `STRICT` (`CanonicalTeamEntry`, `PersistedModelArtifact` con validadores cruzados y `artifact_sha256`, `IngestionBatchReport`, `TrainingCliReport`, `ProviderQuotaStatus`, `LeaguePipelineStatus`, `PipelineStatusReport`), catálogo estático de las 30 franquicias NBA (`132–161` canónico ↔ `1610612737–1610612766` ↔ tricodes `ATL`–`WAS`) y consultas SQLite de solo lectura (`list_scheduled_games`, `list_final_games_missing_box_scores`, `list_completed_game_ids_with_box_scores`, `count_league_rows`).
  - **Trazabilidad:** Spec 08 §2, §4.4, §4.6, §5.1, §10, §12 (`Q1`, `Q2`, `Q6`); `ADR-0010`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-08.2 — Ingestores (`nba_bulk.py` y `api_basketball_ingestor.py`)**
  - **Archivos:** `backend/pipeline/nba_bulk.py`, `backend/pipeline/api_basketball_ingestor.py`.
  - **Acción:** Implementar `NbaLeagueGameLogIngestor` (`GET /leaguegamelog`, cabeceras estándar `stats.nba.com`, emparejamiento `"vs."`/`"@"` por `GAME_ID`, `overtime_periods`, reconciliación 1:1 en memoria con partidos/caché de `API-Basketball` para `game_id` y `tipoff_utc` o fallback `YYYY-MM-DDT23:00:00Z` contabilizado en `tipoff_fallback_count`, descarte selectivo de huérfanos/All-Star/anómalos, upsert conjunto de `GameRecord` + `(home_box, away_box)`). Implementar `ApiBasketballIngestor` con `ingest_schedule` (solo no-`FINAL`, soporta `--from-cache-only`) e `ingest_history` (lotes reanudables capped en `min(max_calls, remaining_hard_cap)`, enriquecimiento de `opponent_id`, `is_home`, `game.date` y `points` desde `GameRecord` padre, upsert conjunto y parada limpia ante Hard Cap o `429`/`5xx`).
  - **Trazabilidad:** Spec 08 §4.2, §4.3, §4.5, §8 (`E08–E14`, `E16`), §12 (`Q2`, `Q3`, `Q5`); `ADR-0010`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-08.3 — Almacén atómico y entrenador walk-forward offline**
  - **Archivos:** `backend/pipeline/model_store.py`, `backend/pipeline/trainer.py`.
  - **Acción:** Implementar `compute_artifact_sha256`, `persist_model_artifact` (temporal `.{league_id}.json.tmp.{pid}` + `flush` + `os.fsync` + `os.replace`, limpieza segura en `except`), `load_persisted_model` (validación `STRICT`, `artifact_sha256`, `league_id`, `distribution`/`df` → `ModelUnavailableError`, y `fit_as_of_utc > as_of_utc` → `DataLeakageError`) y `train_and_persist_league_model` 100 % offline (`run_walk_forward` + puerta `beats_baseline` / `ModelQualityGateError` salvo `allow_below_baseline=True` + `FeatureBuilder` + `fit_projection_model` + `persist_model_artifact`).
  - **Trazabilidad:** Spec 08 §5.1–§5.3, §8 (`E01–E07`, `E17–E18`), §12 (`Q4`); `ADR-0010`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-08.4 — CLI `python -m backend.pipeline` (`cli.py`, `__main__.py`, `__init__.py`)**
  - **Archivos:** `backend/pipeline/cli.py`, `backend/pipeline/__main__.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Implementar CLI `argparse` con subcomandos `ingest-history`, `ingest-schedule`, `train-model` y `status`, bandera `--json`, redacción obligatoria con `SecretRedactor`, bloqueo fail-closed si `MOCK_MODE=true` sin `--from-cache-only` y códigos de salida deterministas `0`/`1`/`2`/`3`. Exportar API pública limpia en `__init__.py`.
  - **Trazabilidad:** Spec 08 §6.1–§6.3, §8 (`E12–E13`, `E15–E16`, `E19`).
  - **Verificación:** `.\.venv\Scripts\python.exe -m backend.pipeline --help` y `.\.venv\Scripts\mypy.exe --strict backend/pipeline` terminan con código `0`.

- [x] **TASK-08.5 — Cableado fail-closed en `backend/web/runtime.py`**
  - **Archivos:** `backend/web/runtime.py` (manteniendo exactamente 3 archivos `.py` en `backend/web/`).
  - **Acción:** Añadir parámetro opcional `models_dir: Path | None = None` en `build_runtime_container(...)` / `_build_live_container(...)` (default `env.sqlite_db_path.parent / "models"`). Conectar `_live_model_provider` con caché `(st_mtime_ns, st_size)`, `load_persisted_model`, limpieza de caché si falta el archivo, `ModelUnavailableError` sin fallback a mock y re-verificación `fit_as_of_utc <= cutoff` (`DataLeakageError`) incluso en cache hit. Conectar `_live_games_provider` a `list_scheduled_games`.
  - **Trazabilidad:** Spec 08 §7, §8 (`E01–E05`, `E20`), §12 (`Q1`, `Q6`); `ADR-0010`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/web backend/pipeline` y `.\.venv\Scripts\pytest.exe tests/test_web_e2e.py -v` terminan con código `0`.

- [x] **TASK-08.6 — Fixtures sintéticos y tests de ingesta (`tests/test_pipeline_ingestion.py`)**
  - **Archivos:** `tests/fixtures/pipeline/`, `tests/test_pipeline_ingestion.py`.
  - **Acción:** Crear fixtures deterministas offline (`/leaguegamelog`, `/games`, `/games/statistics/teams` completo e incompleto) e implementar `T01`, `T02`, `T03`, `T04` y casos borde `E08–E16`, `E19` con `httpx.MockTransport` y `socket.socket` bloqueado.
  - **Trazabilidad:** Spec 08 §8, §9 (`T01–T04`), §11.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_ingestion.py -v` termina con código `0` y sin warnings.

- [x] **TASK-08.7 — Tests de entrenamiento/store, CLI/runtime y escáner estático**
  - **Archivos:** `tests/test_pipeline_training_store.py`, `tests/test_pipeline_cli_runtime.py`.
  - **Acción:** Implementar `T05` y `T06` (`E01–E07`, `E17–E19`) sobre fixtures de Spec 03b, y `T07` y `T08` (`E01–E05`, `E15–E20`) con `TestClient` (patrón `socketpair` de Windows) más escáner estático AST/texto en `backend/pipeline/` (cero `KFold`, `StratifiedKFold`, `ShuffleSplit`, `train_test_split`, `TODO`, `FIXME`, `NotImplementedError`, `except:`, `pass`, `dotenv`, `os.environ` ni literales mock).
  - **Trazabilidad:** Spec 08 §8, §9 (`T05–T08`), §11.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_ingestion.py tests/test_pipeline_training_store.py tests/test_pipeline_cli_runtime.py --cov=backend/pipeline --cov-branch --cov-report=term-missing --cov-fail-under=90` termina con código `0`.

- [x] **TASK-08.8 — Puerta DoD final (13 comandos), cierre en `ROADMAP.md` y commit de Spec 08**
  - **Archivos:** `specs/ROADMAP.md`, `tasks/08-live-pipeline-tasks.md` (solo si los 13 comandos pasan con código `0`).
  - **Acción:** Ejecutar los 13 comandos obligatorios de verificación del Plan 08 §5 (Node coverage + `pytest -v` + 10 coberturas con ramas incluyendo `backend/pipeline >= 90` + `mypy --strict` sobre los 10 paquetes), actualizar `specs/ROADMAP.md` marcando `08-live-pipeline.md` como `[x] Completada`, hacer commit limpio de Spec 08 y entregar reporte final con salidas reales y `git log -10 --oneline`.
  - **Trazabilidad:** Constitución §1 DoD; Spec 08 §11; `specs/ROADMAP.md` §08.
  - **Verificación:** Los 13 comandos terminan con código `0`, sin warnings críticos y cumpliendo todos los umbrales de cobertura y tipado.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Specs 01, 02, 03, 03b, 04, 05, 06, 07 o 08, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
