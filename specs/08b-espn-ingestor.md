# Spec 08b — Ingestor Público ESPN para NBA y Detección de Errores de Plan en API-Basketball

| Campo | Valor |
|---|---|
| **ID** | `08b-espn-ingestor` |
| **Versión** | `v1.1.0` |
| **Estado** | 🟢 APROBADA (2026-12-22) |
| **Fecha** | `2026-12-22` |
| **Artículos constitucionales** | `§0` (SDD), `§1` (Causalidad `as_of_utc`, separación de ligas, fail-closed), `§2` (Validación walk-forward), `§4` (Hard Caps, caché SQLite, `MOCK_MODE=false` sin fallback silencioso, redacción de secretos) |
| **Dependencias** | `01-core-math` .. `08-live-pipeline` |
| **ADR** | `ADR-0011` (Aceptada — `EspnStatsIngestor` bajo `ExternalProvider.NBA_API`, `espn_tricode` en catálogo canónico NBA, prefijo `espn_{event_id}`, TTL largo para históricos inmutables y advertencia ante `errors` de `API-Basketball`) |
| **Paquete objetivo** | `backend/pipeline/` (cero cambios en Specs cerradas `01–07`, `frontend/` ni `pyproject.toml`) |

---

## 1. Objetivo y contexto real verificado (`2026-12-22`)

Desbloquear la ingesta real de la temporada activa NBA **`2026-2027`** (partidos `scheduled` y box scores históricos `FINAL`) sin pagar un plan de pago de `API-Basketball`, manteniendo intactas todas las garantías de `constitution.md` y de las Specs `01–08`.

**Evidencia real medida desde esta red:**
- **`stats.nba.com/stats/leaguegamelog`:** timeout de lectura (`3 × 10 s` sin respuesta HTTP).
- **`API-Basketball` (plan gratuito):** bloquea `2026-2027` (`RESULTS: 0`, `ERRORS: {'plan': 'Free plans do not have access to this season, try from 2022 to 2024.'}`). Además, `ApiBasketballIngestor` no inspeccionaba el campo `errors`, devolviendo `warnings: []`.
- **API pública ESPN NBA (sin clave):**
  - `GET /apis/site/v2/sports/basketball/nba/scoreboard` (jornada `2026-12-21`): `HTTP 200` en `310 ms` (`10` partidos: `8` `STATUS_FINAL`, `2` `STATUS_IN_PROGRESS`; `season: {'type': 2, 'year': 2027}`).
  - `GET /apis/site/v2/sports/basketball/nba/scoreboard?dates=20261222`: `HTTP 200` en `143 ms` (`3` partidos `STATUS_SCHEDULED` que coinciden en ventana ±10 min con The Odds API).
  - `GET /apis/site/v2/sports/basketball/nba/summary?event=401910159`: `HTTP 200` en `174 ms`, contiene todos los campos exigidos por `TeamBoxScoreRecord` (`points == 2*fgm + fg3m + ftm`, `reb == orb + drb`, `totalTurnovers`, `fouls`, `status.period`).
  - `GET /apis/site/v2/sports/basketball/nba/teams?limit=50`: `HTTP 200`, devuelve las **30** franquicias oficiales (con 6 abreviaturas propias distintas del tricode estándar: `GS`, `NO`, `NY`, `SA`, `UTAH`, `WSH`).
  - `GET /apis/site/v2/sports/basketball/nba/scoreboard?dates=20261219-20261221`: **`HTTP 400`** — ESPN no admite rangos de fechas en `dates`, por lo que `ingest-history` consulta **día a día** (`dates=YYYYMMDD`).

---

## 2. Alcance

- **Extensión de `backend/pipeline/canonical_teams.py` y `contracts.py`:** añadir `espn_tricode` (`^[A-Z]{2,4}$`) a `CanonicalTeamEntry` y `resolve_nba_by_espn_tricode(...)` para las 30 franquicias verificadas.
- **Nuevo módulo `backend/pipeline/espn_ingestor.py`:** `EspnStatsIngestor` + parsers puros para `/scoreboard` y `/summary`, reutilizando `ResilientHttpClient`, `SQLiteCacheStore` y `StatsHistoryRepository` bajo `ExternalProvider.NBA_API`.
- **Actualización de `backend/pipeline/cli.py` y `__init__.py`:** habilitar `--provider espn` y selección de rango (`--start-date`, `--end-date`, `--days`) en `ingest-history` e `ingest-schedule`, y re-exportar símbolos públicos.
- **Mejora puntual en `backend/pipeline/api_basketball_ingestor.py`:** inspeccionar el campo `errors` de `API-Basketball` en `/games` y `/games/statistics/teams` para emitir un `AdapterWarning` visible (sanitizado y truncado a 500 caracteres).
- **Suite de pruebas offline:** fixtures en `tests/fixtures/pipeline/espn_*.json` + `tests/test_pipeline_espn.py` + actualización puntual de tests de `canonical_teams`, `cli` y `api_basketball_ingestor` (`socket.socket` bloqueado + `httpx.MockTransport`).

---

## 3. No-Alcance

- **Cero cambios** a las Specs cerradas `01–07` (`backend/adapters/`, `backend/core_math/`, `backend/leagues/`, `backend/modeling/`, `backend/odds/`, `backend/gemini/`, `backend/services/`, `backend/api/`, `backend/web/`, `frontend/`).
- Se mantiene intacto `ExternalProvider` (4 proveedores) y `WarningCode` (sin reabrir Spec 03).
- **Cero dependencias nuevas** en `pyproject.toml`.
- Esta spec cubre **únicamente NBA** en ESPN (Euroliga y NCAAB siguen en `ApiBasketballIngestor`; si se desea NCAAB por ESPN más adelante, será una spec aparte).
- **Prohibido** cualquier fallback silencioso a `MOCK_MODE=true` o a `tests/fixtures/` cuando `MOCK_MODE=false`.

---

## 4. Bloque A — Catálogo canónico NBA con `espn_tricode`

1. En `CanonicalTeamEntry` (`backend/pipeline/contracts.py`), añadir:
   - `espn_tricode: str = Field(pattern=r"^[A-Z]{2,4}$")`
2. En `NBA_CANONICAL_TEAMS` (`backend/pipeline/canonical_teams.py`), añadir el `espn_tricode` verificado contra `/apis/site/v2/sports/basketball/nba/teams`:
   - **6 abreviaturas específicas de ESPN:** `GSW → GS`, `NOP → NO`, `NYK → NY`, `SAS → SA`, `UTA → UTAH`, `WAS → WSH`.
   - **24 abreviaturas idénticas al tricode estándar:** `ATL`, `BOS`, `BKN`, `CHA`, `CHI`, `CLE`, `DAL`, `DEN`, `DET`, `HOU`, `IND`, `LAC`, `LAL`, `MEM`, `MIA`, `MIL`, `MIN`, `OKC`, `ORL`, `PHI`, `PHX`, `POR`, `SAC`, `TOR`.
3. Añadir índice inmutable `_BY_ESPN_TRICODE` y función pura `resolve_nba_by_espn_tricode(tricode: str) -> CanonicalTeamEntry` (normaliza `.strip().upper()` y lanza `CanonicalTeamNotFoundError` si no pertenece a las 30 franquicias). Cero fuzzy matching.

---

## 5. Bloque B — `EspnStatsIngestor` (`backend/pipeline/espn_ingestor.py`)

### 5.1 Transporte, caché y Hard Cap

- **Base URL:** `ESPN_NBA_BASE_URL = "https://site.api.espn.com"`.
- **Endpoints:**
  - `GET /apis/site/v2/sports/basketball/nba/scoreboard?dates=YYYYMMDD`
  - `GET /apis/site/v2/sports/basketball/nba/summary?event=<event_id>`
- **Proveedor de presupuesto/caché:** `ExternalProvider.NBA_API` (sin tocar `ExternalProvider` de Spec 03). Las claves de caché no colisionan con `stats.nba.com` porque los endpoints incluyen `/apis/site/v2/...`.
- **Límite diario:** usa `env.daily_nba_api_limit` (ya soporta hasta `100_000` en `.env`, sin tocar código de Spec 03; default `80` si no se cambia en `.env`). Ver pregunta `Q3` sobre el presupuesto necesario para la primera carga histórica.
- **TTL diferenciados para no repetir llamadas:**
  - `HISTORICAL_IMMUTABLE_TTL_SECONDS = 2_592_000` (30 días) para scoreboards de fechas pasadas (`date < today_utc - 1 día`) y para todos los `/summary` de partidos `FINAL`.
  - `league_config.cache_ttl_seconds` para scoreboards de hoy/ayer/futuro.
- **ID canónico de partido:** `game_id = f"espn_{event_id}"` (garantiza unicidad entre proveedores y transición idempotente `SCHEDULED → FINAL`).
- **Mapeo de `team_id`:** ambos equipos se resuelven mediante `resolve_nba_by_espn_tricode(...)` persistiendo `api_basketball_team_id` (`"132"`–`"161"`), manteniendo compatibilidad 1:1 con Spec 08 (`Q2`).

### 5.2 `ingest_schedule(...)`

Firma: `ingest_schedule(*, league_config, season, dates, from_cache_only=False) -> IngestionBatchReport`.

- Valida `league_config.league_id is LeagueId.NBA` (si no, `UnsupportedProviderForLeagueError`).
- Recorre cada fecha en `dates` (ordenada ascendente, sin duplicados).
- Filtra `season.type == 2` (o `season` ausente en fechas futuras inmediatas con 2 franquicias oficiales NBA).
- Mapea estados ESPN:
  - `STATUS_SCHEDULED` (`state == "pre"`) → `GameStatus.SCHEDULED`
  - `STATUS_IN_PROGRESS` / `STATUS_HALFTIME` / `STATUS_END_PERIOD` (`state == "in"`) → `GameStatus.IN_PROGRESS`
  - `STATUS_POSTPONED` → `GameStatus.POSTPONED`
  - `STATUS_CANCELED` → `GameStatus.CANCELLED`
  - `STATUS_FINAL` (`state == "post"` y `completed == True`) → `GameStatus.FINAL` (ignorado en `ingest-schedule`).
- **Invariante de cero `FINAL` huérfanos:** persiste **únicamente partidos no-`FINAL`** en `games`.
- Si `from_cache_only=True`, lee solo de `SQLiteCacheStore` (`0` llamadas de red; lanza `CacheEntryNotFoundError` si no hay ninguna entrada cacheada para las fechas solicitadas).

### 5.3 `ingest_history(...)`

Firma: `ingest_history(*, league_config, season, start_date, end_date, max_calls, from_cache_only=False) -> IngestionBatchReport`.

- Valida `league_config.league_id is LeagueId.NBA`, `start_date <= end_date` y `max_calls >= 1`.
- Calcula `expected_end_year` desde `season` (ej. `"2026-2027"` → `2027`).
- Calcula `completed_ids = list_completed_game_ids_with_box_scores(...)` al inicio.
- Calcula `budget = min(max_calls, remaining_daily_cap)` en modo red (`remaining_daily_cap == 0` → `hard_cap_blocked=True, partial=True`, `0` llamadas de red).
- **Orden cronológico ascendente (`start_date → end_date`)**:
  1. Para cada fecha, obtiene `/scoreboard?dates=YYYYMMDD` (si no está en caché y `network_calls >= budget`, corta limpiamente con `partial=True`).
  2. Filtra eventos:
     - `season.type == 2` (solo Regular Season; descarta Preseason `type=1` y exhibiciones/All-Star sin contaminar `records_discarded` de errores reales — o contabilizados aparte).
     - `season.year == expected_end_year` (cuando `season.year` esté presente).
     - Ambos equipos resueltos con `resolve_nba_by_espn_tricode` (IDs externos se descartan con `WarningCode.MALFORMED_UPSTREAM_RECORD`).
     - Estado `STATUS_FINAL` (`state == "post"` y `completed == True`) y marcador no empatado.
  3. Para cada partido `FINAL` cuya clave `espn_{event_id}` **NO** esté en `completed_ids`:
     - Si no está cacheado y `network_calls >= budget`, corta limpiamente con `partial=True`.
     - Obtiene `/summary?event={event_id}` (TTL 30 días).
     - Parsea y valida estrictamente ambos `TeamBoxScoreRecord` (§5.4).
     - Persiste atómicamente `GameRecord` + `(home_box, away_box)` vía `stats_repo.upsert_game_box_scores` (cero `FINAL` huérfanos).
- En `from_cache_only=True`: procesa únicamente scoreboards y summaries ya presentes en `http_response_cache` (`0` llamadas de red).
- Si ocurre `DailyHardCapExceededError` → detiene el lote cleanly (`hard_cap_blocked=True, partial=True`, exit code `2`).
- Si ocurre `ExternalAPIError` (429/5xx/timeout) → conserva todo lo ya persistido y propaga (exit code `3`).

### 5.4 Parseo estricto de `/summary`

Para cada equipo en `boxscore.teams` (exige exactamente `2` equipos, uno `home` y otro `away`, distintos):
- `fgm, fga` ← split `"M-A"` de `fieldGoalsMade-fieldGoalsAttempted`
- `fg3m, fg3a` ← split `"M-A"` de `threePointFieldGoalsMade-threePointFieldGoalsAttempted`
- `ftm, fta` ← split `"M-A"` de `freeThrowsMade-freeThrowsAttempted`
- `orb` ← `offensiveRebounds`, `drb` ← `defensiveRebounds`, `reb` ← `totalRebounds`
- `assists` ← `assists`, `steals` ← `steals`, `blocks` ← `blocks`
- `turnovers` ← `totalTurnovers` (incluye `teamTurnovers` para Four Factors/posesiones; si falta `totalTurnovers`, fallback explícito a `turnovers`)
- `personal_fouls` ← `fouls`
- `points` ← `competitors[].score` del `scoreboard` (validado entero no negativo)
- `overtime_periods` ← `max(0, status.period - 4)` (`status.period >= 4`)
- `is_neutral_site` ← `bool(competition.get("neutralSite", False))`
- Validación automática vía Pydantic v2 `STRICT` (`TeamBoxScoreRecord`: `points == 2*fgm + fg3m + ftm`, `reb >= orb + drb`, `fgm <= fga`, `fg3a <= fga`, `ftm <= fta`). Cualquier incumplimiento descarta solo ese partido con `WarningCode.MALFORMED_UPSTREAM_RECORD`.

---

## 6. Bloque C — Integración CLI (`backend/pipeline/cli.py`)

- **`ingest-history`:**
  - `--provider {auto,espn,nba_api,api_basketball}` (propuesta `Q2`: para `--league nba`, `--provider auto` elige `espn`).
  - Nuevas opciones opcionales para ESPN: `--start-date YYYY-MM-DD`, `--end-date YYYY-MM-DD`, `--days INT` (default `60` días hacia atrás hasta ayer UTC si no se especifican fechas).
  - `--max-calls INT` (default `20` para mantener compatibilidad; para carga inicial ESPN el usuario pasa explícitamente p. ej. `--max-calls 500`).
- **`ingest-schedule`:**
  - `--provider {auto,espn,api_basketball}` (propuesta `Q2`: para `--league nba`, `--provider auto` elige `espn`).
  - Opciones `--start-date`, `--end-date`, `--days INT` (default `2`: hoy y mañana UTC).
- Validación de flags:
  - Si `--start-date` > `--end-date`, o formato distinto a `YYYY-MM-DD`, o `--days <= 0` → error de validación (exit code `1`).
  - Si `--provider espn` con `--league` distinto de `nba` → `UnsupportedProviderForLeagueError` (exit code `1`).
  - Si `MOCK_MODE=true` sin `--from-cache-only` → `LiveModeRequiredError` (exit code `1`).

---

## 7. Bloque D — Detección de `errors` en `ApiBasketballIngestor`

Sin modificar `backend/adapters/`:
- En `parse_api_basketball_games_payload(...)` y en `parse_enriched_box_scores_payload(...)` (o un helper `_extract_api_basketball_errors(root)` en `api_basketball_ingestor.py`):
  - Si `root.get("errors")` es un `dict` no vacío o una `list` no vacía:
    - Construir mensaje legible `"API-Basketball upstream error: <serializado>"` truncado a `500` caracteres (sanitizado por `SecretRedactor` si aplica).
    - Emitir `AdapterWarning(code=WarningCode.MALFORMED_UPSTREAM_RECORD, provider=ExternalProvider.API_BASKETBALL, message=...)` dentro de `IngestionBatchReport.warnings` (ya nunca `warnings: []` cuando la API bloquea una temporada por plan).

---

## 8. Casos Borde Obligatorios

| ID | Caso borde | Comportamiento exigido |
|---|---|---|
| `E01` | Abreviatura ESPN propia (`GS`, `NO`, `NY`, `SA`, `UTAH`, `WSH`) | Mapeo exacto a `api_basketball_team_id` (`141`, `150`, `151`, `158`, `160`, `161`). |
| `E02` | Evento de Preseason (`season.type == 1`) o All-Star (equipo fuera de las 30 franquicias) | Se omite / descarta con advertencia sin persistir en `games`. |
| `E03` | Partido `FINAL` con prórroga (`period == 5` o `6`) | `overtime_periods = 1` o `2`. |
| `E04` | Identidad contable rota en `/summary` (`points != 2*fgm + fg3m + ftm` o `reb < orb + drb`) | Descarta solo ese partido con `WarningCode.MALFORMED_UPSTREAM_RECORD`. |
| `E05` | `totalTurnovers` presente vs. ausente | Usa `totalTurnovers` si existe y es entero válido; fallback a `turnovers` solo si falta. |
| `E06` | Partido `espn_{event_id}` ya completo en `team_box_scores` | `ingest_history` omite `/summary` (`0` llamadas de red extra). |
| `E07` | Partido `SCHEDULED` que luego pasa a `FINAL` | `espn_{event_id}` actualiza la misma fila al persistir el box score completo (idempotente). |
| `E08` | `ingest-schedule` encuentra partidos `FINAL` mezclados con `SCHEDULED` | Solo persiste no-`FINAL`; cero `FINAL` huérfanos en `games`. |
| `E09` | `--max-calls` menor que los pendientes o Hard Cap `daily_nba_api_limit` agotado | Guarda lo procesado, detiene cleanly y devuelve `partial=True` (exit code `2`). |
| `E10` | `MOCK_MODE=true` sin `--from-cache-only` | CLI bloquea salida a red (`LiveModeRequiredError`, exit code `1`). |
| `E11` | `--from-cache-only` sin entradas cacheadas | `CacheEntryNotFoundError` (exit code `1`). |
| `E12` | `ESPN` devuelve `429`/`5xx`/timeout | Reintentos heredados de `ResilientHttpClient`, conserva lo ya guardado y sale con exit code `3`. |
| `E13` | `API-Basketball` devuelve `errors: {'plan': '...'}` y `response: []` | `IngestionBatchReport.warnings` incluye el mensaje explícito de error de upstream. |
| `E14` | `--provider espn` con `--league euroleague` o `ncaab` | Rechazo con `UnsupportedProviderForLeagueError` (exit code `1`). |

---

## 9. Escenarios de Prueba Offline (`tests/test_pipeline_espn.py`)

Todos los tests corren con `socket.socket` bloqueado y `httpx.MockTransport`:
- **`T01` (`canonical_teams` ESPN):** 30 `espn_tricode` únicos sin colisiones (`GS`, `NO`, `NY`, `SA`, `UTAH`, `WSH` incluidos) + rechazo de código inválido (`ALL`).
- **`T02` (`EspnStatsIngestor.ingest_history`):** fixture `/scoreboard` (1 `FINAL` regular, 1 `FINAL` con `period=5`, 1 `Preseason type=1`, 1 `SCHEDULED`, 1 All-Star) + fixtures `/summary` (uno usando `totalTurnovers`, otro con fallback `turnovers` y otro con identidad contable rota) → verifica `overtime_periods=1`, `turnovers=totalTurnovers`, descarte selectivo, TTL de 30 días, omisión de `completed_ids` en segunda corrida (`0` llamadas) y `upsert_game_box_scores` atómico.
- **`T03` (`EspnStatsIngestor.ingest_schedule`):** solo persiste `SCHEDULED`/`IN_PROGRESS` (cero `FINAL` huérfanos), valida `--from-cache-only` (`0` llamadas y error si falta caché).
- **`T04` (Lotes y Hard Cap):** `--max-calls 2` y Hard Cap agotado detienen el lote cleanly con `partial=True` / `hard_cap_blocked=True`, preservando lo persistido; `503` → `ExternalAPIError`.
- **`T05` (CLI `--provider espn` / `auto`):** `ingest-schedule`, `ingest-history` con `--start-date`/`--end-date`/`--days`, bloqueo `MOCK_MODE=true` (exit `1`), fechas invertidas (exit `1`), liga no NBA (exit `1`), salida `--json`, parcial (exit `2`) y `503` (exit `3`).
- **`T06` (`ApiBasketballIngestor` campo `errors`):** payload real de plan bloqueado (`errors: {'plan': '...'}` + `response: []`) emite `AdapterWarning` visible en `IngestionBatchReport.warnings` (tanto en `/games` como en `/games/statistics/teams`).

---

## 10. Definition of Done (DoD)

1. `backend/pipeline/` mantiene cobertura **≥ 90 % líneas y ramas**.
2. Cero regresiones en los 10 paquetes backend ni en Node v26 (`≥ 80 %`).
3. `mypy --strict` limpio sobre los 10 paquetes backend.
4. Escáner estático de `backend/pipeline/` (cero `KFold`, `train_test_split`, `pass`, `TODO`, `dotenv`, `os.environ`).
5. Verificación real posterior (solo tras aprobar e implementar `08b`): ingesta real de `2026-2027` (`ingest-history --league nba --season 2026-2027` + `ingest-schedule --league nba --season 2026-2027`), `train-model --league nba --season 2026-2027` y `python -m backend.pipeline status`.

---

## 11. Decisiones Ratificadas (`Q1–Q6`)

Todas las decisiones fueron aprobadas explícitamente el `2026-12-22` junto con `APROBADA SPEC 08B` y quedan registradas en `ADR-0011`:

- **`Q1` — Reutilizar `ExternalProvider.NBA_API` sin reabrir Spec 03:** ✅ **APROBADO (2026-12-22).** Reutilizar `ExternalProvider.NBA_API` con claves de caché disjuntas bajo `/apis/site/v2/...` sin tocar Spec 03 (`backend/adapters/` ni `WarningCode`).
- **`Q2` — Proveedor predeterminado `auto` para NBA en CLI:** ✅ **APROBADO (2026-12-22).** `--league nba --provider auto` usa `espn` por defecto tanto en `ingest-history` como en `ingest-schedule` (manteniendo `nba_api` y `api_basketball` explícitos).
- **`Q3` — Presupuesto diario `DAILY_NBA_API_LIMIT` para la carga inicial:** ✅ **APROBADO (2026-12-22).** Subir `DAILY_NBA_API_LIMIT=600` únicamente en el `.env` local para la primera carga histórica (sin tocar `.env.example` ni código; después de la carga inicial volverá a usar solo ~`10–15/día`).
- **`Q4` — `game_id` con prefijo `espn_{event_id}` y `totalTurnovers`:** ✅ **APROBADO (2026-12-22).** Usar prefijo `espn_{event_id}` para transiciones idempotentes `SCHEDULED → FINAL` y `totalTurnovers` para `turnovers` (con fallback a `turnovers` solo si falta).
- **`Q5` — `start_date` / `end_date` / `--days` en CLI:** ✅ **APROBADO (2026-12-22).** `--days 60` (hasta ayer UTC) para `ingest-history --provider espn` y `--days 2` (hoy y mañana UTC) para `ingest-schedule --provider espn`.
- **`Q6` — Advertencia explícita para `errors` en `ApiBasketballIngestor`:** ✅ **APROBADO (2026-12-22).** Emitir `WarningCode.MALFORMED_UPSTREAM_RECORD` con prefijo `"API-Basketball upstream error: ..."` cuando el campo `errors` venga no vacío.
