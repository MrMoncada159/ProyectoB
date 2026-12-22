# Spec 08 — Pipeline Operativo en Vivo: Ingesta, Entrenamiento Walk-Forward y Persistencia de Modelos

| Campo | Valor |
|---|---|
| **ID** | `08-live-pipeline` |
| **Versión** | `v1.1.0` |
| **Estado** | 🟢 APROBADA (2026-12-21) |
| **Fecha** | `2026-12-21` |
| **Artículos constitucionales** | `§0` (SDD), `§1` (Causalidad `as_of_utc`, separación de ligas, fail-closed), `§2` (Validación walk-forward y prohibición de fuga temporal), `§4` (Hard Caps, caché SQLite, `MOCK_MODE=false` sin fallback silencioso, redacción de secretos) |
| **Dependencias** | `01-core-math`, `02-league-schemas`, `03-stats-adapters`, `03b-projection-model`, `04-odds-client`, `05-gemini-context`, `06-paper-trading`, `07-frontend-ui` |
| **ADR** | `ADR-0010` (Aceptada — ingesta masiva NBA vía `/leaguegamelog`, puente estático de 30 franquicias con `api_basketball_team_id` canónico, artefacto JSON atómico con puerta `beats_baseline`, cero `FINAL` huérfanos y recarga en caliente en `backend/web/runtime.py`) |
| **Paquete objetivo** | `backend/pipeline/` (nuevo) + actualización acotada de `_build_live_container` en `backend/web/runtime.py` + `data/models/` en `.gitignore` |

---

## 1. Objetivo

Habilitar el flujo completo de punta a punta en `MOCK_MODE=false` sin romper ni reabrir las Specs 01–06 y manteniendo intacta la separación estricta entre el entorno offline (`MOCK_MODE=true`) y el entorno real (`MOCK_MODE=false`):

1. **Ingesta histórica y de jornada real por CLI** poblando las tablas `games` y `team_box_scores` de `data/engine.db` bajo Hard Caps diarios UTC y caché SQLite compartida (`SQLiteCacheStore` + `ResilientHttpClient`).
2. **Evaluación técnica de `NbaStatsHttpAdapter` (Spec 03)** y provisión de ingesta masiva NBA en **1 sola llamada HTTP** (`/leaguegamelog`), complementada con ingesta incremental reanudable por lotes para `ApiBasketballStatsAdapter` (Euroliga, NCAAB y respaldo de NBA).
3. **Entrenamiento walk-forward y persistencia atómica de modelos** en `data/models/{league_id}.json`, encapsulando `FittedProjectionModel` y `WalkForwardReport` con verificación de integridad (`artifact_sha256`) y puerta de calidad (`beats_baseline`).
4. **Cableado fail-closed en vivo en `backend/web/runtime.py`** para que `_live_model_provider` cargue modelos persistidos válidos (sin fallback a mock ni fuga temporal) y `_live_games_provider` exponga partidos `scheduled` reales desde `data/engine.db`.

---

## 2. Alcance

- **Nuevo paquete `backend/pipeline/`:**
  - `contracts.py`: contratos Pydantic v2 `STRICT` (`PersistedModelArtifact`, `IngestionBatchReport`, `TrainingCliReport`, `PipelineStatusReport`, `LeaguePipelineStatus`, `CanonicalTeamEntry`) y excepciones del paquete (`exceptions.py`).
  - `canonical_teams.py`: tabla estática explícita para las 30 franquicias NBA (`tricode` ↔ `stats_nba_team_id` ↔ `api_basketball_team_id` ↔ `normalized_name`) y utilidades de resolución determinista (cero fuzzy matching).
  - `nba_bulk.py`: `NbaLeagueGameLogIngestor` sobre `ResilientHttpClient` (`ExternalProvider.NBA_API`, Hard Cap `daily_nba_api_limit=80`), consultando `/leaguegamelog` en 1 llamada HTTP por temporada y reconciliando `tipoff_utc` contra partidos cacheados/persistidos de API-Basketball o fallback determinista documentado.
  - `api_basketball_ingestor.py`: `ApiBasketballIngestor` reanudable por lotes para poblar calendario (`scheduled` + `final`) y box scores faltantes (`team_box_scores`), enriqueciendo `opponent_id`, `is_home`, `game.date` y `points` desde el `GameRecord` padre cuando el payload vivo los omita, y respetando estrictamente `min(--max-calls, remaining_hard_cap)`.
  - `db_queries.py`: consultas SQLite de solo lectura sobre `data/engine.db` (`list_scheduled_games`, `list_final_games_missing_box_scores`, `count_league_rows`) sin modificar `backend/adapters/stats_repository.py`.
  - `model_store.py`: `persist_model_artifact` (escritura atómica con archivo temporal en el mismo directorio + `os.replace`) y `load_persisted_model` (validación de JSON, esquema `STRICT`, `artifact_sha256`, `league_id`, `distribution`, `df`, `fit_as_of_utc <= as_of_utc` y `trained_through_utc + GAME_COMPLETION_BUFFER <= fit_as_of_utc`).
  - `trainer.py`: `train_and_persist_league_model(...)` 100% offline sobre `StatsHistoryRepository` + `FeatureBuilder` + `run_walk_forward` + `fit_projection_model`.
  - `__main__.py`: CLI `python -m backend.pipeline` basado en `argparse` de la librería estándar (`ingest-history`, `ingest-schedule`, `train-model`, `status`).
- **Actualización acotada de `backend/web/runtime.py`:** únicamente `_build_live_container` (`_live_model_provider` con caché en memoria invalidada por `(st_mtime_ns, st_size)` y `_live_games_provider` consultando `list_scheduled_games`).
- **Actualización de `.gitignore`:** añadir `data/models/` para evitar versionar artefactos binarios/JSON generados con datos locales.
- **Suite de pruebas offline (`tests/test_pipeline_*.py` + fixtures en `tests/fixtures/pipeline/`):** verificación con `httpx.MockTransport` y `socket.socket` bloqueado.

---

## 3. No-Alcance

- **Cero modificaciones** a los contratos o lógica de las Specs cerradas `01-core-math`, `02-league-schemas`, `03-stats-adapters`, `03b-projection-model`, `04-odds-client`, `05-gemini-context`, `06-paper-trading`, ni a `frontend/`.
- **Cero dependencias nuevas** en `pyproject.toml` (se reutilizan `pydantic`, `httpx`, `sqlite3`, `argparse`, `hashlib`, `os`, `json` y los paquetes internos).
- **Prohibido** entrenar modelos dentro del ciclo HTTP de FastAPI (`uvicorn` solo lee artefactos ya persistidos).
- **Prohibido** usar `KFold`, `train_test_split` aleatorio, promedios de temporada completa o mezclar datos entre ligas.
- **Prohibido** realizar fallback silencioso a `MOCK_MODE=true` o a `tests/fixtures/` cuando `MOCK_MODE=false`.
- **Prohibido** ejecutar automáticamente un `cron`, daemon o scheduler en segundo plano; toda ingesta y entrenamiento es explícito vía CLI.
- **Prohibido** guardar claves API, headers `x-apisports-key` / `x-goog-api-key` o contenido de `.env` en `data/models/*.json`, logs, reportes CLI o `data/engine.db`.

---

## 4. Bloque A — Diagnóstico Real y Estrategia de Ingesta (`backend/pipeline/`)

### 4.1 Estado real verificado de `data/engine.db`

La inspección de solo lectura realizada sobre `data/engine.db` (`1 359 872` bytes) confirmó:

- `http_response_cache`: 3 entradas cacheadas (`api_basketball /games` de NBA `2024-2025` con `1 233 780` bytes y `1 387` partidos: `1 316 FT`, `70 AOT`, `1 CANC`; `odds_api /v4/sports/basketball_nba/odds` con `22 128` bytes; `gemini_api /v1beta/models/gemini-3.5-flash-lite:generateContent` con `1 012` bytes).
- `api_usage_log`: 4 filas registradas.
- `games`: **0 filas**.
- `team_box_scores`: **0 filas**.
- `odds_snapshots`, `paper_trading_signals`, `manual_gemini_audits`, `league_calibration_reviews`: **0 filas**.

Conclusión: **no basta** con los `1 387` registros en caché de `/games` para entrenar el modelo de `FeatureBuilder`, ya que `games` y `team_box_scores` están vacías y el endpoint `/games` no contiene los totales de tiro, rebotes, pérdidas ni tiros libres necesarios para `eFG%`, `TOV%`, `ORB%`, `DRB%`, `FTR`, `3PAr` y `Pace`.

### 4.2 Auditoría de `NbaStatsHttpAdapter` (Spec 03)

La revisión de [`backend/adapters/stats_nba_api.py`](file:///c:/Users/julia/OneDrive/Desktop/ProyectoB/backend/adapters/stats_nba_api.py) muestra tres limitaciones concretas frente a `stats.nba.com` real:

1. **Esquema pre-normalizado:** `fetch_games` consulta `/leaguegamefinder` esperando columnas sintetizadas (`TIPOFF_UTC`, `STATUS`, `HOME_TEAM_ID`, `HOME_PTS`, `OT_PERIODS`) y `fetch_game_box_scores` consulta `/boxscoretraditionalv2` esperando `IS_HOME`, `TIPOFF_UTC` y `OPPONENT_TEAM_ID`, que la API oficial no devuelve con esos nombres ni estructura.
2. **Costo por llamada:** `/boxscoretraditionalv2` exige **1 llamada HTTP por partido** (~1 230 llamadas para una temporada NBA completa, ~16 días con tope de `80/día`).
3. **Cabeceras HTTP omitidas:** no envía las cabeceras estándar esperadas por `stats.nba.com` (`User-Agent`, `Referer`, `Origin`, `Accept`, `Accept-Language`, `x-nba-stats-origin`, `x-nba-stats-token`).

Por respeto a Spec 03 cerrada, `stats_nba_api.py` **no se modifica**. La ingesta real masiva de NBA vive en `backend/pipeline/nba_bulk.py`.

### 4.3 `NbaLeagueGameLogIngestor` (`backend/pipeline/nba_bulk.py`)

- **Proveedor:** `ExternalProvider.NBA_API` sobre `ResilientHttpClient` (`NBA_API_BASE_URL = "https://stats.nba.com/stats"`, timeout `<= 10 s`, máx. `2` reintentos con backoff exponencial, Hard Cap `daily_nba_api_limit = 80/día UTC`, caché en `SQLiteCacheStore`).
- **Endpoint único masivo:** `GET /leaguegamelog` con parámetros:
  - `LeagueID="00"`
  - `Season` normalizado al formato NBA (ej. `"2024-2025"` → `"2024-25"`)
  - `SeasonType="Regular Season"`
  - `PlayerOrTeam="T"`
  - `Direction="ASC"`
  - `Sorter="DATE"`
- **Cabeceras estándar:** `Accept: application/json`, `Accept-Language: en-US,en;q=0.9`, `Origin: https://www.nba.com`, `Referer: https://www.nba.com/`, `User-Agent` estándar de navegador, `x-nba-stats-origin: stats`, `x-nba-stats-token: true` (sin credenciales ni secretos).
- **Costo:** **1 sola llamada HTTP** por temporada para ~2 460 filas equipo-partido (~1 230 partidos regulares completos con ambos box scores).
- **Emparejamiento y normalización fail-closed:**
  1. Agrupa las filas estrictamente por `GAME_ID`. Cualquier `GAME_ID` que no tenga exactamente **2 filas** (una con `MATCHUP` conteniendo `"vs."` = local y otra con `"@"` = visitante) se descarta con `WarningCode.MALFORMED_UPSTREAM_RECORD` (jamás adivina ni inserta medio partido).
  2. Calcula `overtime_periods = max(0, round((total_minutes - 240) / 25))` cuando `MIN` está disponible y es finito; si no coincide con un entero no negativo razonable (`[0, 10]`), descarta el partido con advertencia.
  3. Reconcilia `game_id` y `tipoff_utc`:
     - Prioridad 1: coincidencia 1:1 en memoria por `(home_team_id, away_team_id, fecha UTC ±1 día, marcador)` contra partidos `API-Basketball` cacheados/persistidos de la misma temporada (adoptando `game_id` y `tipoff_utc` canónicos de API-Basketball).
     - Prioridad 2 (cuando no hay cruce con API-Basketball): fallback determinista `YYYY-MM-DDT23:00:00Z` basado en `GAME_DATE` (documentado explícitamente mediante contador `tipoff_fallback_count` en `IngestionBatchReport` y nunca usado para partidos `scheduled`).
  4. Normaliza los IDs de equipo a través de `canonical_teams.py` (usando `api_basketball_team_id` como `team_id` canónico, `Q2`) para que `FeatureBuilder` conecte sin pérdida los box scores históricos de `stats.nba.com` con los partidos `scheduled` provenientes de `API-Basketball`.
  5. Mapea las columnas oficiales `PTS`, `FGM`, `FGA`, `FG3M`, `FG3A`, `FTM`, `FTA`, `OREB`, `DREB`, `REB`, `AST`, `STL`, `BLK`, `TOV`, `PF` a `TeamBoxScoreRecord` (`STRICT`), garantizando `orb + drb <= reb` o descartando el registro si viola invariantes Pydantic.
  6. **Invariante de cero `FINAL` huérfanos (`backend/modeling/features.py:234-240`):** `FeatureBuilder._pair_and_compute_metrics` exige exactamente 2 filas `team_box_scores` por cada partido `status = 'final'` en `games`. Por tanto, cada par válido se persiste **junto** (`GameRecord` + `(home_box, away_box)`) mediante `StatsHistoryRepository.upsert_games` y `upsert_game_box_scores` (idempotentes).

### 4.4 Puente canónico de equipos NBA (`backend/pipeline/canonical_teams.py`)

- Diccionario inmutable explícito para las **30 franquicias NBA** con:
  - `tricode: str` (ej. `"DEN"`, `"LAL"`, `"BOS"`)
  - `stats_nba_team_id: str` (ej. `"1610612743"`)
  - `api_basketball_team_id: str` (ej. `"139"`)
  - `canonical_name: str` (ej. `"Denver Nuggets"`)
- Funciones puras: `resolve_nba_by_stats_id`, `resolve_nba_by_api_basketball_id`, `resolve_nba_by_tricode`.
- Cualquier ID desconocido fuera de las 30 franquicias (ej. All-Star, pretemporada internacional) se rechaza o descarta con advertencia; **prohibido** el fuzzy matching o la creación dinámica de alias.
- **Definición de ID persistido para NBA (`Q2` aprobada):** se usa `api_basketball_team_id` (`"132"`–`"161"`, verificados contra el caché real de `API-Basketball /games`) como `team_id` canónico en `games` y `team_box_scores` para coincidir 1:1 con `/games` de `API-Basketball` y los partidos `scheduled` en vivo. Los equipos fuera de las 30 franquicias oficiales (p. ej. los 4 equipos All-Star `7322–7325` observados en la temporada `2024-2025`) se descartan selectivamente con advertencia.

### 4.5 `ApiBasketballIngestor` (`backend/pipeline/api_basketball_ingestor.py`)

Diseñado para **Euroliga**, **NCAAB** y **calendario/respaldo de NBA**:

1. **Ingesta de calendario (`ingest-schedule`):**
   - Invoca `ApiBasketballStatsAdapter.fetch_games(league_config, season)` (1 llamada HTTP con caché TTL).
   - **Opción offline `--from-cache-only`:** permite leer la respuesta ya existente en `http_response_cache` (por ejemplo los `1 387` partidos NBA `2024-2025` ya cacheados) **sin consumir ni 1 llamada de red**.
   - **Invariante de cero `FINAL` huérfanos:** `ingest-schedule` persiste **únicamente partidos no-`FINAL`** (`scheduled`, `in_progress`, `postponed`, `cancelled`) para alimentar `_live_games_provider` sin insertar partidos `final` huérfanos (pretemporada, playoffs o All-Star sin box scores) que romperían `FeatureBuilder._pair_and_compute_metrics`.
2. **Ingesta incremental de box scores (`ingest-history`):**
   - Obtiene el listado de partidos `FINAL` de la temporada (desde API o caché `--from-cache-only`), omite los que ya tienen 2 filas en `team_box_scores`, y procesa los pendientes en orden cronológico ascendente (para habilitar `min_games_played` y `LEAGUE_REFERENCE_MIN_TEAM_GAMES` lo antes posible).
   - Calcula el presupuesto efectivo: `budget = min(max_calls, remaining_hard_cap)` antes de salir a red.
   - Si `remaining_hard_cap <= 0`, no realiza ninguna petición HTTP y devuelve `IngestionBatchReport` con `hard_cap_blocked=True`.
   - Para cada partido en el lote, solicita `/games/statistics/teams?id={game_id}` vía `ResilientHttpClient` (`ExternalProvider.API_BASKETBALL`), enriquece `opponent_id`, `is_home`, `game.date` y `points` desde el `GameRecord` padre cuando el payload vivo omita dichos campos (compatibilidad con el esquema real de API-Basketball sin alterar Spec 03), valida estrictamente el par `(home_box, away_box)` y persiste **`GameRecord` + `(home_box, away_box)` juntos** (upsert idempotente, cero `FINAL` huérfanos).
   - **Reanudable:** si se alcanza `budget` o falla un partido individual (registro malformado), persiste todo lo válido ya procesado, registra el error/advertencia y reporta `remaining_missing_box_scores` para continuar en la siguiente ejecución diaria.
   - **Política de aborto ante bloqueo:** si un HTTP 429/5xx o `DailyHardCapExceededError` corta la red, detiene el lote limpiamente sin seguir quemando reintentos y retorna código de salida parcial (ver §6).

### 4.6 Consultas auxiliares de solo lectura (`backend/pipeline/db_queries.py`)

Sin alterar `backend/adapters/stats_repository.py`:

- `list_scheduled_games(*, db_path: Path, league_id: LeagueId, not_before_utc: datetime) -> tuple[GameRecord, ...]`:
  - Valida `not_before_utc` con `validate_as_of_utc`.
  - Ejecuta `SELECT ... FROM games WHERE league_id = ? AND status = 'scheduled' AND tipoff_utc >= ? ORDER BY tipoff_utc ASC, game_id ASC`.
  - Re-verifica `league_id` y `status` en Python (fail-closed) antes de construir `GameRecord`.
- `list_final_games_missing_box_scores(*, db_path: Path, league_id: LeagueId, season: str, limit: int | None = None) -> tuple[GameRecord, ...]`:
  - Devuelve partidos `status = 'final'` de esa `(league_id, season)` con `< 2` filas en `team_box_scores`, ordenados por `tipoff_utc ASC, game_id ASC`.
- `count_league_rows(*, db_path: Path, league_id: LeagueId, season: str | None = None) -> dict[str, int]`:
  - Totales de `games_total`, `games_final`, `games_scheduled`, `games_with_both_box_scores`, `games_missing_box_scores` (para el subcomando `status`).

---

## 5. Bloque B — Entrenamiento Walk-Forward y Persistencia Atómica

### 5.1 Contrato `PersistedModelArtifact` (`backend/pipeline/contracts.py`)

Modelo Pydantic v2 `STRICT` (`frozen=True, extra="forbid", strict=True`):

| Campo | Tipo | Validación |
|---|---|---|
| `schema_version` | `Literal["1.0.0"]` | Versión fija del sobre de persistencia |
| `league_id` | `LeagueId` | Debe coincidir con `model.league_id` y `walk_forward_report.league_id` |
| `season` | `str` (`min_length=4, max_length=32`) | Debe coincidir con `model.season` y `walk_forward_report.season` |
| `model` | `FittedProjectionModel` | Contrato exacto de Spec 03b (`spread`, `total`, `fit_as_of_utc`, `trained_through_utc`, `n_train_games >= 30`, `distribution`, `df`, `hyperparams`, `model_version`) |
| `walk_forward_report` | `WalkForwardReport` | Contrato exacto de Spec 03b (`folds`, `spread`, `total`, `beats_baseline`, `n_games_universe`, `n_eligible`, `n_skipped_incomplete`) |
| `quality_gate_passed` | `bool` | Igual a `walk_forward_report.beats_baseline` |
| `allow_below_baseline_override` | `bool` | `True` solo si el operador pasó explícitamente `--allow-below-baseline` |
| `persisted_at_utc` | `UtcDatetime` | Timestamp UTC tz-aware de escritura del artefacto |
| `artifact_sha256` | `str` (`^[0-9a-f]{64}$`) | SHA-256 canónico del payload sin `artifact_sha256` (`sort_keys=True, separators=(",", ":")`) |

**Validadores cruzados (`@model_validator(mode="after")`):**
- `model.league_id == walk_forward_report.league_id == league_id`.
- `model.season == walk_forward_report.season == season`.
- `quality_gate_passed == walk_forward_report.beats_baseline`.
- Si `not quality_gate_passed and not allow_below_baseline_override` → error de validación (jamás se puede persistir ni cargar un artefacto bajo el baseline sin marca explícita).
- `model.fit_as_of_utc == walk_forward_report.evaluation_as_of_utc` (misma línea de corte temporal para auditoría limpia).
- `model.trained_through_utc + GAME_COMPLETION_BUFFER <= model.fit_as_of_utc` (heredado de `FittedProjectionModel`).
- Verificación exacta de `artifact_sha256` al validar en lectura (cualquier alteración manual del JSON invalida el artefacto).

**Nota de fidelidad del contrato `FittedMarketModel` (verificado en `backend/modeling/contracts.py:282-311`):** los campos exactos serializados en `model.spread` y `model.total` son `market`, `feature_names`, `coefficients`, `feature_center`, `feature_scale`, `sigma_theta`, `z3_center`, `z3_scale`, `zp_center`, `zp_scale` (round-trip verificado con `FittedProjectionModel.model_validate_json(m.model_dump_json()) == m`).

### 5.2 Entrenamiento offline (`backend/pipeline/trainer.py`)

`train_and_persist_league_model(*, db_path, models_dir, league_config, season, fit_as_of_utc, walk_forward_config=WalkForwardConfig(), hyperparams=ModelHyperparams(), allow_below_baseline=False, clock_fn=utc_now) -> TrainingCliReport`:

1. Valida `fit_as_of_utc` con `validate_as_of_utc` (rechaza datetimes naive).
2. Opera **100% offline** (cero clientes HTTP, cero acceso a red).
3. Ejecuta `run_walk_forward(repository=stats_repo, league_config=league_config, season=season, evaluation_as_of_utc=fit_as_of_utc, config=walk_forward_config, hyperparams=hyperparams)`.
4. **Puerta de calidad `beats_baseline`:** si `not report.beats_baseline and not allow_below_baseline`, lanza `ModelQualityGateError` y **NO** escribe ni sobrescribe `data/models/{league_id}.json`.
5. Construye los `TrainingSample` elegibles con `FeatureBuilder` respetando `tipoff_utc + GAME_COMPLETION_BUFFER <= fit_as_of_utc` y `as_of_utc=game.tipoff_utc`.
6. Invoca `fit_projection_model(league_config=league_config, season=season, samples=train_samples, fit_as_of_utc=fit_as_of_utc, hyperparams=hyperparams)`.
7. Construye `PersistedModelArtifact` con `artifact_sha256` determinista y lo guarda de forma atómica en `models_dir / f"{league_config.league_id.value}.json"`.
8. Devuelve `TrainingCliReport` con versión del modelo, `n_train_games`, métricas out-of-sample (`NLL`, `CRPS`, `improvement`, `beats_baseline`), ruta del artefacto y `artifact_sha256`.

### 5.3 Almacén atómico (`backend/pipeline/model_store.py`)

- **Escritura (`persist_model_artifact`):**
  - Crea `models_dir` si no existe (`parents=True, exist_ok=True`).
  - Serializa JSON UTF-8 determinista (`indent=2`, `sort_keys=True` en el dict canónico).
  - Escribe en un archivo temporal en el **mismo directorio** (`.{league_id}.json.tmp.{pid}`), ejecuta `flush()` + `os.fsync(fd)` y reemplaza atómicamente con `os.replace(tmp_path, target_path)`. Ante cualquier excepción, elimina el temporal sin corromper el archivo previo.
- **Lectura (`load_persisted_model`):**
  - Firma: `load_persisted_model(*, models_dir: Path, league_config: LeagueConfig, as_of_utc: datetime) -> PersistedModelArtifact`.
  - Valida `as_of_utc` (`InvalidAsOfUtcError` si es naive).
  - Si `{league_id}.json` no existe → `ModelUnavailableError`.
  - Si el JSON es inválido, falla el esquema `STRICT` o no coincide `artifact_sha256` → `ModelUnavailableError`.
  - Si `artifact.league_id != league_config.league_id`, `artifact.model.distribution != league_config.distribution` o `artifact.model.df != league_config.df` → `ModelUnavailableError` (envolviendo la causa de `ModelConfigMismatchError` / `LeagueIsolationError`).
  - **Guardia temporal anti-leakage:** si `artifact.model.fit_as_of_utc > as_of_utc` → lanza `DataLeakageError` (no `ModelUnavailableError`, para preservar el contrato explícito de Spec 03/03b/06).
  - **Nota de lectura:** un artefacto marcado con `allow_below_baseline_override=True` se permite cargar para pruebas controladas en Paper Trading (`EN_PRUEBAS`), pero siempre deja trazabilidad visible en `status` y nunca sustituye el Go-Live Gate de Spec 06.

---

## 6. Bloque C — Interfaz CLI (`python -m backend.pipeline`)

Implementada únicamente con `argparse` de la librería estándar. Salida estructurada (JSON opcional con `--json` o resumen legible en español) y **cero impresión de secretos** (todas las excepciones pasan por `SecretRedactor`).

### 6.1 Subcomandos

| Subcomando | Argumentos principales | Red | Comportamiento |
|---|---|---|---|
| `ingest-history` | `--league {nba,euroleague,ncaab}` `--season STR` `[--provider {auto,nba_api,api_basketball}]` `[--max-calls INT]` `[--from-cache-only]` `[--db PATH]` | Condicional | Pobla `games` y `team_box_scores`. Para `nba` con `auto`, usa `NbaLeagueGameLogIngestor` (1 llamada `/leaguegamelog`) + reconciliación contra caché de API-Basketball. Para `euroleague`/`ncaab` (o `--provider api_basketball`), usa `ApiBasketballIngestor` en lotes reanudables capped por `min(--max-calls, remaining_hard_cap)`. Con `--from-cache-only` solo lee `http_response_cache` (0 red). |
| `ingest-schedule` | `--league {nba,euroleague,ncaab}` `--season STR` `[--from-cache-only]` `[--db PATH]` | Condicional | Llama `ApiBasketballStatsAdapter.fetch_games` (o lee caché si `--from-cache-only`) y hace upsert de partidos (`scheduled` y actualizaciones `final`) en `games` sin gastar llamadas en box scores. |
| `train-model` | `--league {nba,euroleague,ncaab}` `--season STR` `[--as-of-utc ISO]` `[--min-train-games INT]` `[--test-block-games INT]` `[--ridge-alpha FLOAT]` `[--allow-below-baseline]` `[--db PATH]` `[--models-dir PATH]` | **Nunca** | Ejecuta `train_and_persist_league_model(...)` 100% offline. `--as-of-utc` opcional (default: `utc_now()`). |
| `status` | `[--league {nba,euroleague,ncaab}]` `[--season STR]` `[--db PATH]` `[--models-dir PATH]` | **Nunca** | Muestra conteos de `games` / `team_box_scores` faltantes por liga, estado del artefacto en `data/models/{league_id}.json` (`model_version`, `fit_as_of_utc`, `n_train_games`, `beats_baseline`, `allow_below_baseline_override`) y cuota restante del día UTC en `api_usage_log` por proveedor. |

### 6.2 Códigos de salida deterministas

- `0`: éxito completo (sin registros faltantes bloqueantes o entrenamiento persistido).
- `1`: error de validación, configuración, integridad de artefacto o calidad (`ModelQualityGateError` sin `--allow-below-baseline`).
- `2`: ejecución parcial segura por Hard Cap (`hard_cap_blocked=True`) o fin de lote `--max-calls` con box scores pendientes (todo lo válido quedó guardado y es reanudable).
- `3`: bloqueo o fallo upstream (`ExternalAPIError` 429/5xx/timeout) sin corromper `data/engine.db` ni `data/models/`.

### 6.3 Guardias operativas CLI

- Si `MOCK_MODE=true` y el usuario invoca `ingest-history` o `ingest-schedule` sin `--from-cache-only`, el CLI **rechaza** salir a red (fail-closed) y pide explícitamente `MOCK_MODE=false` o `--from-cache-only`.
- Antes de salir a red con `api_basketball`, valida `API_BASKETBALL_KEY` no vacía vía `EnvSettings` sin imprimir su valor.

---

## 7. Bloque D — Cableado en Vivo (`backend/web/runtime.py`)

Cambios mínimos y estrictamente acotados a `_build_live_container(...)` (manteniendo `_build_mock_container(...)` intacto):

1. **Parámetro opcional** `models_dir: Path | None = None` en `build_runtime_container(...)` y `_build_live_container(...)`. Cuando `models_dir is None`, se deriva `env.sqlite_db_path.parent / "models"` (producción con `data/engine.db` → `data/models/`; tests aislados con `tmp_path` → `<tmp_path>/models/`, evitando cualquier contaminación cruzada en `tests/test_web_e2e.py:334-345`).
2. **`_live_model_provider(league_id: LeagueId, cutoff: datetime) -> FittedProjectionModel`:**
   - Valida `cutoff` con `validate_as_of_utc`.
   - Mantiene caché en memoria `dict[LeagueId, tuple[int, int, PersistedModelArtifact]]` indexada por `(stat.st_mtime_ns, stat.st_size)` del archivo `{models_dir}/{league_id.value}.json`.
   - Si el archivo no existe → limpia entrada de caché y lanza `ModelUnavailableError` (sin fallback a mock ni fixtures).
   - Si el archivo cambió en disco (re-entrenamiento vía CLI sin necesidad de reiniciar `uvicorn`) o no está cacheado → invoca `load_persisted_model(...)`.
   - Incluso en *cache hit*, re-verifica en cada llamada `artifact.model.fit_as_of_utc <= cutoff`; si viola la causalidad, lanza `DataLeakageError`.
   - Si el artefacto se corrompe o cambia la config YAML de la liga (`distribution` / `df`), falla cerrado con `ModelUnavailableError`.
3. **`_live_games_provider(league_id: LeagueId, cutoff: datetime) -> tuple[GameRecord, ...]`:**
   - Valida `cutoff` con `validate_as_of_utc`.
   - Consulta `list_scheduled_games(db_path=env.sqlite_db_path, league_id=league_id, not_before_utc=cutoff)` desde `data/engine.db`.
   - Devuelve tupla vacía `()` únicamente si no existen partidos `scheduled` cargados en `data/engine.db` para esa liga (comportamiento limpio y transparente, sin inventar partidos ni usar mock fixtures).
   - Cero llamadas a APIs externas desde `_live_games_provider` (las llamadas HTTP ocurren explícitamente en el CLI o en el botón de análisis/cuotas existente).

---

## 8. Casos Borde Obligatorios

| ID | Caso borde | Comportamiento exigido |
|---|---|---|
| `E01` | `data/models/{league_id}.json` inexistente en `MOCK_MODE=false` | `_live_model_provider` lanza `ModelUnavailableError`; cero fallback a fixtures. |
| `E02` | `fit_as_of_utc > as_of_utc` en artefacto persistido (cache hit o carga fresca) | `load_persisted_model` y `_live_model_provider` lanzan `DataLeakageError`. |
| `E03` | `artifact_sha256` alterado o JSON truncado/corrupto | `load_persisted_model` lanza `ModelUnavailableError` (fail-closed). |
| `E04` | Cambio de `distribution` o `df` en YAML respecto al artefacto guardado | `load_persisted_model` rechaza con `ModelUnavailableError` (config mismatch). |
| `E05` | Cruce de ligas (`euroleague.json` copiado como `nba.json`) | Rechazado por `league_id != league_config.league_id` (`ModelUnavailableError`). |
| `E06` | `walk_forward_report.beats_baseline == False` sin `--allow-below-baseline` | Lanza `ModelQualityGateError` y no crea ni sobrescribe `data/models/{league_id}.json`. |
| `E07` | Fallo de escritura a mitad de `persist_model_artifact` | Limpia archivo temporal; el modelo anterior permanece intacto. |
| `E08` | Fila `/leaguegamelog` huérfana (solo 1 equipo para un `GAME_ID`) o ambos `"vs."` | Se descarta ese `GAME_ID` con `WarningCode.MALFORMED_UPSTREAM_RECORD` sin abortar el resto. |
| `E09` | Equipo desconocido en `/leaguegamelog` (ej. juego All-Star) | Se descarta con advertencia; nunca se crea mapeo dinámico. |
| `E10` | `MIN` anómalo en `/leaguegamelog` (negativo o `OT > 10`) | Descarta el partido con `WarningCode.MALFORMED_UPSTREAM_RECORD`. |
| `E11` | `stats.nba.com` devuelve `429` o `5xx` o timeout `> 10 s` | Reintentos heredados de `ResilientHttpClient` (máx. `2`); aborta limpiamente con exit code `3`. |
| `E12` | `DAILY_API_BASKETBALL_LIMIT` o `DAILY_NBA_API_LIMIT` agotado | Bloquea red antes de salir; `ApiBasketballIngestor` guarda lo procesado y devuelve exit code `2` (`hard_cap_blocked=True`). |
| `E13` | `--max-calls` menor que los box scores pendientes | Procesa exactamente `min(--max-calls, remaining_hard_cap)` partidos y deja el resto para la siguiente corrida (exit code `2`). |
| `E14` | Payload vivo de API-Basketball `/games/statistics/teams` omite `opponent_id`, `is_home` o `game.date` | `ApiBasketballIngestor` los enriquece determinísticamente desde el `GameRecord` padre validado. |
| `E15` | `ingest-history` o `ingest-schedule` ejecutado con `MOCK_MODE=true` sin `--from-cache-only` | CLI rechaza salir a red (exit code `1`). |
| `E16` | `--from-cache-only` cuando `http_response_cache` no contiene la entrada esperada | Lanza error explícito sin intentar red (exit code `1`). |
| `E17` | `as_of_utc` o `not_before_utc` naive (sin tzinfo UTC) | Rechaza con `InvalidAsOfUtcError`. |
| `E18` | Datos insuficientes para `run_walk_forward` (`n_eligible < min_train + test_block`) | Lanza `WalkForwardInsufficientDataError`; no escribe artefacto. |
| `E19` | Fuga de `API_BASKETBALL_KEY`, `ODDS_API_KEY` o `GEMINI_API_KEY` en excepción, reporte CLI o artefacto JSON | Imposible: redacción obligatoria vía `SecretRedactor` y contratos `STRICT` sin campos de secretos. |
| `E20` | Re-entrenamiento vía CLI mientras `uvicorn` sigue en ejecución | Al cambiar `(st_mtime_ns, st_size)`, `_live_model_provider` recarga el nuevo artefacto automáticamente sin reiniciar. |

---

## 9. Escenarios de Prueba Verificables (`tests/test_pipeline_*.py`)

Todas las pruebas se ejecutarán **100% offline** con `httpx.MockTransport` y `socket.socket` bloqueado:

- **`T01` (NBA `/leaguegamelog` bulk):** fixture sintético de `/leaguegamelog` con partidos completos (normal y OT), 1 fila huérfana y 1 equipo no NBA → verifica **exactamente 1 llamada HTTP**, cabeceras estándar enviadas, descarte selectivo con advertencias, `overtime_periods` exacto, reconciliación de `tipoff_utc` y persistencia idempotente en `games` + `team_box_scores` con IDs canónicos.
- **`T02` (Canonical teams):** verifica los 30 equipos NBA únicos sin colisiones en `tricode`, `stats_nba_team_id`, `api_basketball_team_id` y `canonical_name`, más rechazo explícito de IDs desconocidos.
- **`T03` (ApiBasketballIngestor incremental y reanudable):** lote de 5 partidos `final` faltantes con `--max-calls 2` en corrida 1 y `--max-calls 10` en corrida 2 (con Hard Cap de 4) → corrida 1 guarda 2 (exit code `2`), corrida 2 guarda 2 más y bloquea el 5º (`hard_cap_blocked=True`, exit code `2`), y enriquecimiento desde `GameRecord` padre cuando faltan `opponent_id` / `is_home` / `game.date`.
- **`T04` (`--from-cache-only`):** precarga `http_response_cache` y verifica que `ingest-schedule --from-cache-only` materializa los `games` con `0` llamadas de transporte HTTP y falla limpio si la caché está vacía.
- **`T05` (Entrenamiento walk-forward y puerta `beats_baseline`):** usa los fixtures deterministas de Spec 03b → con datos que mejoran el baseline persiste `nba.json` válido (`artifact_sha256` exacto, `quality_gate_passed=True`); con datos bajo el baseline rechaza con `ModelQualityGateError` sin escribir archivo, y con `--allow-below-baseline` persiste con `allow_below_baseline_override=True`.
- **`T06` (Escritura atómica y validaciones fail-closed de `model_store`):** prueba JSON corrupto, SHA-256 alterado, `league_id` cruzado, `distribution`/`df` distinto al YAML, `fit_as_of_utc > as_of_utc` (`DataLeakageError`) y conservación del archivo previo ante fallo de escritura.
- **`T07` (CLI `python -m backend.pipeline`):** invoca `main([...])` para `status`, `ingest-schedule`, `ingest-history` (bloqueado en `MOCK_MODE=true` sin `--from-cache-only`) y `train-model`, verificando códigos de salida (`0`, `1`, `2`, `3`), salida `--json` y ausencia total de secretos redactados.
- **`T08` (Live wiring en `backend/web/runtime.py`):** en `MOCK_MODE=false` verifica que `_live_model_provider` falla cerrado si falta el JSON, carga el artefacto persistido real cuando existe, recarga automáticamente al cambiar `(st_mtime_ns, st_size)`, lanza `DataLeakageError` si `cutoff < fit_as_of_utc` incluso en cache hit, y `_live_games_provider` devuelve solo partidos `scheduled` de la liga con `tipoff_utc >= cutoff` (incluyendo prueba con `TestClient` en `/api/v1/leagues/nba/games` y `/api/v1/health`).

---

## 10. Dependencias y Configuración del Repositorio

- **Dependencias nuevas en `pyproject.toml`:** **ninguna** (se reutilizan `pydantic`, `httpx`, `numpy`, `scipy` y la librería estándar).
- **`.gitignore`:** añadir `data/models/` (los artefactos locales contienen snapshots de entrenamiento generados desde `data/engine.db` y no deben commitearse).
- **`.env.example`:** sin cambios obligatorios (ya contiene `DAILY_API_BASKETBALL_LIMIT=80`, `DAILY_NBA_API_LIMIT=80`, `DAILY_ODDS_API_LIMIT=50`, `DAILY_GEMINI_API_LIMIT=30`).

---

## 11. Definition of Done (DoD)

1. `backend/pipeline/` creado con cobertura **≥ 90% en líneas y ramas** (`pytest --cov=backend/pipeline --cov-branch`).
2. **Cero regresiones** en los 9 paquetes backend existentes (`core_math ≥ 95%`, `leagues ≥ 90%`, `adapters ≥ 85%`, `modeling ≥ 90%`, `odds ≥ 85%`, `gemini ≥ 85%`, `services ≥ 90%`, `api ≥ 90%`, `web ≥ 85%`).
3. **Suite Node v26 intacta** (`≥ 80%` líneas/ramas/funciones en `frontend/`).
4. **`mypy --strict`** limpio sobre los **10 paquetes** (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`, `web`, `pipeline`).
5. Escáner estático anti-`KFold` / anti-`train_test_split` / anti-fallback-a-mock en verde sobre `backend/pipeline/`.
6. `socket.socket` bloqueado en todas las pruebas automatizadas de `tests/test_pipeline_*.py`.
7. Verificación opcional manual (solo tras autorización explícita del usuario y fuera de los tests) ejecutando `ingest-schedule --from-cache-only`, 1 llamada real a `/leaguegamelog`, `train-model --league nba --season 2024-2025` y reiniciando `uvicorn` para confirmar la app real en `http://127.0.0.1:8000/`.

---

## 12. Decisiones Ratificadas (`Q1–Q6`)

Todas las decisiones fueron aprobadas explícitamente el `2026-12-21` junto con `APROBADA SPEC 08` y quedan registradas en `ADR-0010`:

- **`Q1` — Paquete `backend/pipeline/` sin tocar Specs 01–06:** ✅ **APROBADO (2026-12-21).** Aislar toda la lógica de ingesta real, mapeo canónico, entrenamiento walk-forward, persistencia JSON y CLI en `backend/pipeline/`; modificar únicamente `_build_live_container` (y el parámetro opcional `models_dir`) en `backend/web/runtime.py` y agregar `data/models/` a `.gitignore`.
- **`Q2` — `team_id` canónico para NBA y mapeo estático de 30 franquicias:** ✅ **APROBADO (2026-12-21).** Usar `api_basketball_team_id` (`"132"`–`"161"`) como `team_id` canónico de NBA (conservando `tricode` y `stats_nba_team_id` en el catálogo estático de las 30 franquicias) para que coincida 1:1 con los partidos `scheduled` de `API-Basketball`.
- **`Q3` — Reconciliación de `tipoff_utc` en `/leaguegamelog`:** ✅ **APROBADO (2026-12-21).** Reconciliar `tipoff_utc` (y `game_id`) contra partidos de `API-Basketball` cacheados/persistidos y usar `YYYY-MM-DDT23:00:00Z` solo como fallback determinista registrado en `tipoff_fallback_count`.
- **`Q4` — Puerta de calidad `beats_baseline` en persistencia de modelos:** ✅ **APROBADO (2026-12-21).** Fail-closed con `ModelQualityGateError` cuando `beats_baseline` sea `False`, permitiendo guardar únicamente con `--allow-below-baseline` auditado en el JSON y visible en `status`.
- **`Q5` — Estrategia diferenciada por liga (NBA masivo vs. Euroliga/NCAAB por lotes):** ✅ **APROBADO (2026-12-21).** NBA masivo vía `/leaguegamelog` y Euroliga/NCAAB + respaldo NBA vía `ApiBasketballIngestor` por lotes reanudables (respetando Hard Cap + `--from-cache-only`).
- **`Q6` — Recarga en caliente por `(st_mtime_ns, st_size)` y `data/models/` en `.gitignore`:** ✅ **APROBADO (2026-12-21).** Recarga en caliente por `(st_mtime_ns, st_size)` re-validando `artifact_sha256` y `fit_as_of_utc <= cutoff`, y añadir `data/models/` a `.gitignore`.
