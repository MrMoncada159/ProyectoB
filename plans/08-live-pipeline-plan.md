# PLAN 08 — Pipeline Operativo en Vivo (`backend/pipeline/`, `backend/web/runtime.py`)

| Campo | Valor |
|---|---|
| ID | `08-live-pipeline-plan` |
| Spec asociada | `specs/08-live-pipeline.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0010` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-21) |
| Fecha | `2026-12-21` |
| Cobertura exigida | ≥ 90 % líneas **y** ramas en `backend/pipeline/`; regresión intacta de los 9 paquetes backend (`web ≥ 85`, `services ≥ 90`, `api ≥ 90`, `gemini ≥ 85`, `odds ≥ 85`, `modeling ≥ 90`, `adapters ≥ 85`, `leagues ≥ 90`, `core_math ≥ 95`) y suite Node v26 (`≥ 80 %` líneas, ramas y funciones) |

> **Regla SDD:** Ningún archivo en `backend/pipeline/`, `backend/web/runtime.py`, `tests/fixtures/pipeline/`, `tests/test_pipeline_*.py` ni `.gitignore` se crea o edita hasta recibir `APROBADO PLAN 08` y `APROBADAS TASKS 08`.

---

## 1. Entorno, cero dependencias nuevas y reutilización

1. **Cero cambios en `pyproject.toml`, `.env.example`, `configs/leagues/*.yaml` y `frontend/`:**
   - Se reutilizan exclusivamente `pydantic`, `httpx`, `numpy`, `scipy`, la librería estándar (`argparse`, `hashlib`, `json`, `os`, `sqlite3`) y los paquetes internos cerrados (`core_math`, `leagues`, `adapters`, `modeling`, `services`).
2. **Inmutabilidad de Specs 01–06 y acotación estricta:**
   - No se modifica ningún archivo dentro de `backend/core_math/`, `backend/leagues/`, `backend/adapters/`, `backend/modeling/`, `backend/odds/`, `backend/gemini/`, `backend/services/` ni `backend/api/`.
   - Las únicas modificaciones fuera de `backend/pipeline/` y `tests/` son:
     - `backend/web/runtime.py`: añadir parámetro opcional `models_dir: Path | None = None` en `build_runtime_container(...)` / `_build_live_container(...)` (default `env.sqlite_db_path.parent / "models"`) y cablear `_live_model_provider` + `_live_games_provider`.
     - `.gitignore`: añadir `data/models/`.

---

## 2. Arquitectura modular (`backend/pipeline/`, `backend/web/runtime.py`, `.gitignore`, `tests/`)

| Archivo | Responsabilidad exacta |
|---|---|
| `backend/pipeline/exceptions.py` | `PipelineError`, `ModelQualityGateError`, `CacheEntryNotFoundError`, `LiveModeRequiredError`, `CanonicalTeamNotFoundError`; re-exporta `DataLeakageError`, `InvalidAsOfUtcError`, `LeagueIsolationError`, `ModelConfigMismatchError`, `ModelUnavailableError`, `WalkForwardInsufficientDataError`. |
| `backend/pipeline/contracts.py` | Contratos Pydantic v2 `STRICT`: `CanonicalTeamEntry`, `PersistedModelArtifact` (con cálculo/verificación de `artifact_sha256` canónico y validadores cruzados), `IngestionBatchReport`, `TrainingCliReport`, `ProviderQuotaStatus`, `LeaguePipelineStatus`, `PipelineStatusReport`. |
| `backend/pipeline/canonical_teams.py` | Catálogo inmutable de las **30 franquicias NBA** (`api_basketball_team_id` canónico `132–161` ↔ `stats_nba_team_id` `1610612737–1610612766` ↔ `tricode` oficial `ATL`–`WAS`, ver tabla completa §2.1) y funciones puras `resolve_nba_by_stats_id`, `resolve_nba_by_api_basketball_id`, `resolve_nba_by_tricode`. Cero fuzzy matching. |
| `backend/pipeline/db_queries.py` | Consultas SQLite de solo lectura sobre `connect_sqlite` (sin tocar `stats_repository.py`): `list_scheduled_games`, `list_final_games_missing_box_scores`, `list_completed_game_ids_with_box_scores`, `count_league_rows`. |
| `backend/pipeline/nba_bulk.py` | `NbaLeagueGameLogIngestor` sobre `ResilientHttpClient` (`ExternalProvider.NBA_API`, `daily_nba_api_limit=80`): normalización de temporada (`"2024-2025"` → `"2024-25"`), cabeceras estándar `stats.nba.com`, `GET /leaguegamelog`, emparejamiento estricto `"vs."`/`"@"` por `GAME_ID`, `overtime_periods`, reconciliación 1:1 en memoria contra `games`/caché de API-Basketball (adoptando `game_id` y `tipoff_utc` canónicos) o fallback `YYYY-MM-DDT23:00:00Z` contabilizado en `tipoff_fallback_count`, descarte selectivo de huérfanos/All-Star/anómalos, y upsert conjunto de `GameRecord` + `(home_box, away_box)`. |
| `backend/pipeline/api_basketball_ingestor.py` | `ApiBasketballIngestor`: `ingest_schedule(...)` (solo partidos no-`FINAL` para evitar huérfanos, soporta `--from-cache-only` vía `SQLiteCacheStore.build_cache_key` + `get_cached`) e `ingest_history(...)` (filtra `FINAL` del listado omitiendo los ya completos, presupuesto `min(max_calls, remaining_hard_cap)` con `cache_store.count_usage`, enriquecimiento de `opponent_id`, `is_home`, `game.date` y `points` desde el `GameRecord` padre cuando el payload vivo los omita, upsert conjunto de `GameRecord` + `(home_box, away_box)`, parada limpia ante Hard Cap o `429`/`5xx`). |
| `backend/pipeline/model_store.py` | `compute_artifact_sha256`, `persist_model_artifact` (archivo temporal `.{league_id}.json.tmp.{pid}` + `flush` + `os.fsync` + `os.replace`, limpieza segura en `except`), `load_persisted_model` (validación `STRICT`, `artifact_sha256`, `league_id`, `distribution`/`df`, y `fit_as_of_utc <= as_of_utc` → `DataLeakageError`). |
| `backend/pipeline/trainer.py` | `train_and_persist_league_model(...)` 100 % offline: `validate_as_of_utc`, `run_walk_forward`, puerta `beats_baseline` (`ModelQualityGateError` salvo `allow_below_baseline=True`), `FeatureBuilder` respetando `tipoff_utc + GAME_COMPLETION_BUFFER <= fit_as_of_utc`, `fit_projection_model` y `persist_model_artifact`. |
| `backend/pipeline/cli.py`, `__main__.py`, `__init__.py` | CLI `python -m backend.pipeline` con `argparse` (`ingest-history`, `ingest-schedule`, `train-model`, `status`), `--json`, redacción vía `SecretRedactor`, bloqueo fail-closed si `MOCK_MODE=true` sin `--from-cache-only`, códigos de salida deterministas `0`/`1`/`2`/`3`. |
| `backend/web/runtime.py` | Actualización acotada en `build_runtime_container` (añade `models_dir: Path | None = None`, default `env.sqlite_db_path.parent / "models"`) y `_build_live_container` (`_live_model_provider` con caché `(st_mtime_ns, st_size)` + `load_persisted_model` + re-chequeo `fit_as_of_utc <= cutoff` en cache hit; `_live_games_provider` llamando `list_scheduled_games`). Se mantienen exactamente **3** archivos `.py` en `backend/web/`. |
| `.gitignore` | Añadir `data/models/`. |
| `tests/fixtures/pipeline/` | Fixtures sintéticos deterministas offline: payload `/leaguegamelog` (normales, OT, fila huérfana, equipo All-Star/no NBA, `MIN` anómalo), payload `/games` API-Basketball y payloads `/games/statistics/teams` (completo y con campos omitidos para enriquecimiento). |
| `tests/test_pipeline_ingestion.py` | Escenarios `T01`, `T02`, `T03`, `T04` y casos borde `E08–E16`, `E19` (con `httpx.MockTransport` y `socket.socket` bloqueado). |
| `tests/test_pipeline_training_store.py` | Escenarios `T05`, `T06` y casos borde `E01–E07`, `E17–E19` (reutilizando fixtures deterministas de `tests/fixtures/modeling/`). |
| `tests/test_pipeline_cli_runtime.py` | Escenarios `T07`, `T08` y casos borde `E01–E05`, `E15–E20`, prueba `TestClient` (patrón `socketpair` de Windows) y escáner estático anti-`KFold`, anti-`train_test_split`, anti-`pass` y anti-secretos. |

### 2.1 Catálogo estático verificado de las 30 franquicias NBA (`canonical_teams.py`)

Los IDs `api_basketball_team_id` (`132–161`) fueron verificados directamente contra el payload real cacheado de `API-Basketball /games` en `data/engine.db` (excluyendo los 4 equipos All-Star `7322–7325`):

| `api_basketball_team_id` (canónico) | `stats_nba_team_id` | `tricode` | `canonical_name` |
|---|---|---|---|
| `"132"` | `"1610612737"` | `"ATL"` | `Atlanta Hawks` |
| `"133"` | `"1610612738"` | `"BOS"` | `Boston Celtics` |
| `"134"` | `"1610612751"` | `"BKN"` | `Brooklyn Nets` |
| `"135"` | `"1610612766"` | `"CHA"` | `Charlotte Hornets` |
| `"136"` | `"1610612741"` | `"CHI"` | `Chicago Bulls` |
| `"137"` | `"1610612739"` | `"CLE"` | `Cleveland Cavaliers` |
| `"138"` | `"1610612742"` | `"DAL"` | `Dallas Mavericks` |
| `"139"` | `"1610612743"` | `"DEN"` | `Denver Nuggets` |
| `"140"` | `"1610612765"` | `"DET"` | `Detroit Pistons` |
| `"141"` | `"1610612744"` | `"GSW"` | `Golden State Warriors` |
| `"142"` | `"1610612745"` | `"HOU"` | `Houston Rockets` |
| `"143"` | `"1610612754"` | `"IND"` | `Indiana Pacers` |
| `"144"` | `"1610612746"` | `"LAC"` | `Los Angeles Clippers` |
| `"145"` | `"1610612747"` | `"LAL"` | `Los Angeles Lakers` |
| `"146"` | `"1610612763"` | `"MEM"` | `Memphis Grizzlies` |
| `"147"` | `"1610612748"` | `"MIA"` | `Miami Heat` |
| `"148"` | `"1610612749"` | `"MIL"` | `Milwaukee Bucks` |
| `"149"` | `"1610612750"` | `"MIN"` | `Minnesota Timberwolves` |
| `"150"` | `"1610612740"` | `"NOP"` | `New Orleans Pelicans` |
| `"151"` | `"1610612752"` | `"NYK"` | `New York Knicks` |
| `"152"` | `"1610612760"` | `"OKC"` | `Oklahoma City Thunder` |
| `"153"` | `"1610612753"` | `"ORL"` | `Orlando Magic` |
| `"154"` | `"1610612755"` | `"PHI"` | `Philadelphia 76ers` |
| `"155"` | `"1610612756"` | `"PHX"` | `Phoenix Suns` |
| `"156"` | `"1610612757"` | `"POR"` | `Portland Trail Blazers` |
| `"157"` | `"1610612758"` | `"SAC"` | `Sacramento Kings` |
| `"158"` | `"1610612759"` | `"SAS"` | `San Antonio Spurs` |
| `"159"` | `"1610612761"` | `"TOR"` | `Toronto Raptors` |
| `"160"` | `"1610612762"` | `"UTA"` | `Utah Jazz` |
| `"161"` | `"1610612764"` | `"WAS"` | `Washington Wizards` |

---

## 3. Trampas técnicas y mitigaciones exactas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| `FeatureBuilder` exige exactamente 2 box scores por cada `FINAL` (`backend/modeling/features.py:234-240`) | Insertar partidos `FINAL` sin box scores rompe `train-model` e inferencia | `ingest-schedule` solo persiste estados no-`FINAL`; `NbaLeagueGameLogIngestor` y `ApiBasketballIngestor.ingest_history` hacen upsert de `GameRecord` + `(home_box, away_box)` juntos por partido. |
| Diferencia de `game_id` entre `stats.nba.com` (`"0022400001"`) y `API-Basketball` (`"415234"`) | Duplicación de partidos o `tipoff_utc` desalineado si ya existe caché de API-Basketball | Reconciliación 1:1 en memoria por `(home_team_id, away_team_id, date ± 1 día, home_score, away_score)` adoptando el `game_id` y `tipoff_utc` de API-Basketball; sin coincidencia única se usa `YYYY-MM-DDT23:00:00Z` contabilizado en `tipoff_fallback_count`. |
| Equipos All-Star reales en API-Basketball `2024-2025` (`7322–7325`) | Romperían la tabla canónica o ensuciarían estadísticas NBA | `canonical_teams.py` solo contiene las 30 franquicias oficiales; los IDs externos se descartan selectivamente con `WarningCode.MALFORMED_UPSTREAM_RECORD` sin abortar el lote. |
| Contaminación de `tests/test_web_e2e.py:334-345` al existir modelos reales locales | Un test en `tmp_path` encontraría `data/models/nba.json` real y dejaría de lanzar `ModelUnavailableError` | Cuando `models_dir is None`, `build_runtime_container` deriva `env.sqlite_db_path.parent / "models"` (producción: `data/models/`; tests: `<tmp_path>/models/`). |
| Aserción `len(py_files) == 3` en `tests/test_web_e2e.py:372` | Añadir un archivo en `backend/web/` rompería `test_t08_static_hygiene` | Mantener `backend/web/` con exactamente `app.py`, `runtime.py` y `__init__.py`, sin `pass`, `TODO`, `dotenv` ni `os.environ`. |
| `socket.socketpair()` de `TestClient` en Windows | Bloquear todo `socket.socket.connect` rompe el *self-pipe* de `ProactorEventLoop` | Reutilizar exactamente el fixture `threading.local()` de `tests/test_web_e2e.py` en `tests/test_pipeline_cli_runtime.py`. |
| Resolución de `st_mtime_ns` en NTFS en tests rápidos (`T08`) | Reescribir un archivo en el mismo tick podría conservar `st_mtime_ns` | En `T08`, verificar invalidación tanto por cambio de tamaño/contenido como con `os.utime(..., ns=...)` determinista. |
| Campos omitidos en payloads reales de `API-Basketball /games/statistics/teams` | `opponent_id`, `is_home`, `game.date` o `points` pueden faltar en vivo | `ApiBasketballIngestor` los enriquece determinísticamente desde el `GameRecord` padre validado antes de construir `TeamBoxScoreRecord` (`STRICT`). |

---

## 4. Estrategia de pruebas (`T01–T08`, `E01–E20`)

1. **`tests/test_pipeline_ingestion.py` (`T01–T04`, `E08–E16`, `E19`):**
   - `T01`: `/leaguegamelog` bulk con **1 sola llamada HTTP**, cabeceras estándar verificadas, partidos normales + OT, fila huérfana, equipo All-Star/no NBA, `MIN` anómalo, reconciliación de `tipoff_utc`/`game_id` y fallback `23:00:00Z` contabilizado, persistencia idempotente con IDs canónicos.
   - `T02`: 30 franquicias únicas sin colisiones en las 4 claves y rechazo explícito de IDs desconocidos.
   - `T03`: `ApiBasketballIngestor` incremental y reanudable (`--max-calls 2` luego `--max-calls 10` con Hard Cap `4`, código parcial `2`, enriquecimiento desde `GameRecord` padre, parada ante `429`/`5xx` → exit code `3`).
   - `T04`: `--from-cache-only` materializando únicamente partidos no-`FINAL` en `ingest-schedule` con `0` llamadas HTTP, y error explícito `CacheEntryNotFoundError` si falta entrada en caché.
2. **`tests/test_pipeline_training_store.py` (`T05–T06`, `E01–E07`, `E17–E19`):**
   - `T05`: entrenamiento walk-forward sobre fixtures deterministas de Spec 03b (`quality_gate_passed=True`, `artifact_sha256` exacto); dataset bajo baseline rechazado con `ModelQualityGateError` sin escribir archivo; `--allow-below-baseline` auditado con `allow_below_baseline_override=True`; `WalkForwardInsufficientDataError` sin escribir archivo.
   - `T06`: escritura atómica (fallo simulado conserva modelo anterior y borra temporal), JSON corrupto, `artifact_sha256` alterado, `league_id` cruzado, `distribution`/`df` distinto al YAML, `as_of_utc` naive (`InvalidAsOfUtcError`), `fit_as_of_utc > as_of_utc` (`DataLeakageError`).
3. **`tests/test_pipeline_cli_runtime.py` (`T07–T08`, `E01–E05`, `E15–E20`):**
   - `T07`: invocaciones `main([...])` para `status`, `ingest-schedule`, `ingest-history` (bloqueado en `MOCK_MODE=true` sin `--from-cache-only`), `train-model`, bandera `--json`, códigos de salida `0`/`1`/`2`/`3` y cero secretos redactados.
   - `T08`: cableado en `backend/web/runtime.py` en `MOCK_MODE=false` (`ModelUnavailableError` si falta artefacto, carga de modelo real, recarga automática por `(st_mtime_ns, st_size)`, `DataLeakageError` incluso en cache hit, `_live_games_provider` filtrando solo `scheduled` con `tipoff_utc >= cutoff`, verificación con `TestClient` en `/api/v1/system/status` y `/api/v1/leagues/nba/analyze/slate`).
   - Escáner estático AST/texto en `backend/pipeline/`: cero `KFold`, `StratifiedKFold`, `ShuffleSplit`, `train_test_split`, `TODO`, `FIXME`, `NotImplementedError`, `except:`, `pass`, `dotenv`, `os.environ` ni literales de fixtures mock.

---

## 5. Comandos obligatorios de verificación (DoD Spec 08 — 13 comandos)

```powershell
# 1. Tests y cobertura JS (>= 80% líneas, ramas y funciones)
node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-include-all --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend

# 2. Suite completa pytest
.\.venv\Scripts\pytest.exe -v

# 3–12. Cobertura con ramas sobre los 10 paquetes backend
.\.venv\Scripts\pytest.exe --cov=backend/pipeline --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/web --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/services --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/api --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/gemini --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/odds --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95

# 13. Tipado estricto sobre los 10 paquetes backend
.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api backend/web backend/pipeline
```

La Spec 08 solo pasará a `[x] Completada` en `specs/ROADMAP.md` cuando los 13 comandos terminen con código `0`, sin warnings críticos y con sus salidas reales reportadas.
