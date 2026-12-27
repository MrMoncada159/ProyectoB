# Especificación 13 — NCAAB en Vivo vía ESPN (`13-ncaab-espn-live`)

| Campo | Valor |
| --- | --- |
| **ID** | `13-ncaab-espn-live` |
| **Versión** | `v1.1.0` |
| **Estado** | 🟢 APROBADA (2026-12-27) |
| **Fecha** | `2026-12-27` |
| **Constitución** | `§0` (Reglas Absolutas), `§2` (Anti-Leakage `as_of_utc`, aislamiento por liga, `MOCK_MODE` y Hard Cap), `§4` (Gobernanza SDD, Higiene y Calidad) |
| **Dependencias** | Specs `01–12b` (en especial `02-league-schemas`, `03-stats-adapters`, `03b-projection-model`, `04-odds-client`, `08-live-pipeline`, `08b-espn-ingestor`, `11-model-v2-features`, `12-auto-settle-clv`, `12b-schedule-calendar-ui`) |
| **ADR** | `ADR-0017` (Aceptada) |
| **Ámbito previsto (tras aprobar Plan/Tasks)** | Únicamente `backend/pipeline/` (`espn_ingestor.py`, `schedule_refresh.py`, `daily_sync.py`, `cli.py`, `__init__.py`) y tests/fixtures offline en `tests/`. **Cero cambios** en Specs cerradas `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`), **cero cambios** en `backend/web/` (`len(py_files) == 3`), **cero cambios** en `frontend/` (`len(fe_files) == 10`), **cero migraciones SQLite** y **cero dependencias nuevas**. |

---

## §1. Objetivo y Hallazgos Empíricos (Verificación Real ESPN NCAAB, `2026-12-27`)

Habilitar el ciclo completo en vivo (`$0`) para **`ncaab`** usando los endpoints públicos de ESPN: ingesta histórica (`ingest-history`), cartelera programada (`ingest-schedule`), rutina diaria con auto-liquidación (`daily-sync`), botón **«Actualizar calendario»** en Modo Simple (`refresh_league_schedule`) y entrenamiento/ablación walk-forward (`data/models/ncaab.json`), sin modificar ninguna Spec cerrada `01–06`, `backend/web/` ni `frontend/`.

### 1.1 Hallazgos verificados en solo lectura (3 llamadas reales a ESPN, `0` llamadas a `The Odds API`)

| # | Recurso inspeccionado | HTTP | Hallazgos exactos |
| --- | --- | --- | --- |
| 1 | `GET /apis/site/v2/sports/basketball/mens-college-basketball/scoreboard?groups=50&limit=200` (hoy `2026-12-27`, UTC `05:04Z`) | `200` | `season: null`, `day: null` en raíz; `4` eventos `STATUS_SCHEDULED` con `season.type=2`, `season.year=2027` (`2026-2027`), `period: 0`, `neutralSite: false`. Los 4 emparejan equipos D1 contra rivales no-D1 (NAIA/D3: *Cleary University Cougars*, *Missouri Baptist Spartans*, *Our Lady of the Lake Saints*, *McDaniel Green Terror*). |
| 2 | `GET .../scoreboard?dates=20261219&groups=50&limit=200` (sábado reciente) | `200` | **`89` partidos** `STATUS_FINAL` (`season.type=2`); **`21` en sede neutral** (`neutralSite: true`, `23.6 %`); **`periods: {2: 86, 3: 3}`** (confirma 2 mitades de 20 min → `overtime_periods = max(0, period - 2)`, p. ej. `401917973` *Abilene Christian Wildcats at Stetson Hatters* `84–87`, `Final/OT`). `172` participaciones incluyen `conferenceId` (D1) y `6` traen `conferenceId: null` (rivales no-D1, p. ej. `401927344` *Franklin Pierce Ravens* `[conferenceId: null]` en *Delaware State Hornets* `[conferenceId: "16"]`). |
| 3 | `GET .../summary?event=401921675` (*Gonzaga Bulldogs at Michigan State Spartans*, sede neutral, `74–76`) | `200` | `boxscore.teams` contiene exactamente `2` entradas con esquema idéntico a ESPN NBA (`fieldGoalsMade-fieldGoalsAttempted`, `threePointFieldGoalsMade-threePointFieldGoalsAttempted`, `freeThrowsMade-freeThrowsAttempted`, `offensiveRebounds`, `defensiveRebounds`, `totalRebounds`, `assists`, `steals`, `blocks`, `totalTurnovers` con fallback `turnovers`, `fouls`) y `team.id` + `homeAway` 1:1 con `/scoreboard`. Ambas entradas validaron `TeamBoxScoreRecord` (`STRICT`): Gonzaga `24-64 / 5-19 / 21-27`, `16+19=35`, `TOV=10`, `2*fgm+fg3m+ftm = 74 == 74`; Michigan State `28-53 / 5-15 / 15-20`, `10+21=31`, `TOV=14`, `2*fgm+fg3m+ftm = 76 == 76`. |

Campos verificados en `competitors[].team` de `/scoreboard` NCAAB:
`['abbreviation', 'alternateColor', 'color', 'conferenceId', 'displayName', 'id', 'isActive', 'links', 'location', 'logo', 'logoDark', 'name', 'shortDisplayName', 'uid', 'venue']`.

### 1.2 Auditoría de emparejamiento con `The Odds API` (estática, `0` llamadas de red)

- `configs/leagues/ncaab.yaml` ya define `odds_api_sport_key: "basketball_ncaab"`, `regulation_minutes: 40`, `distribution: "student_t"`, `df: 5.0`, `rolling_games_short: 5`, `rolling_games_long: 12`, `min_games_played: 6`.
- Tanto ESPN (`team.displayName`, p. ej. `"Gonzaga Bulldogs"`) como `The Odds API` (`tests/fixtures/odds/ncaab/odds.json`: `"Duke Blue Devils"`, `"Kansas Jayhawks"`, `"Connecticut Huskies"`, `"Gonzaga Bulldogs"`) utilizan el formato `"School Mascot"`.
- `backend/odds/matcher.py` ya aplica normalización `NFKD` + limpieza de puntuación + `DEFAULT_TEAM_ALIASES[LeagueId.NCAAB]` (`uconn huskies`, `uconn`, `unc tar heels`, `smu mustangs`) y descarta emparejamientos ambiguos sin adivinar. No se requiere modificar Spec 04.

---

## §2. Alcance

1. **Perfiles multi-liga (`NBA` y `NCAAB`) en `backend/pipeline/espn_ingestor.py`:**
   - Ingesta histórica (`ingest-history`) y cartelera programada (`ingest-schedule`) para `LeagueId.NCAAB` vía ESPN (`groups=50`, `limit=200`).
   - Identificadores dinámicos sin catálogo estático cerrado (`game_id="espn_ncaab_{event_id}"`, `team_id="espn_ncaab_{team_id}"`), preservación exacta de `is_neutral_site` y cálculo de prórrogas `overtime_periods = max(0, period - 2)`.
   - Filtrado limpio de rivales no-D1 (`conferenceId` no vacío en ambos equipos) y filtro de fase de temporada (`season.type in (2, 3)`).
2. **Integración en `schedule_refresh.py`, `daily_sync.py` y `cli.py`:**
   - Generalizar `infer_nba_season(...)` a `infer_league_season(league_id, ...)` manteniendo `infer_nba_season` como wrapper retrocompatible.
   - Activar `refresh_league_schedule(...)` (y por tanto `POST /api/v1/leagues/ncaab/games/refresh` y el botón **«Actualizar calendario»** en Modo Simple) para `ncaab` vía ESPN sin tocar `backend/web/` ni `frontend/`.
   - Resolver `--league ncaab --provider auto` a `espn` en `ingest-history`, `ingest-schedule` y `daily-sync`.
3. **Compatibilidad end-to-end verificada offline:**
   - Confirmar sobre fixtures deterministas que `train-model`, `ablate-model` (`data/models/ncaab.json`, `Student-t df=5.0`, `40 min`, `arenas.py` degradando distancia/huso/altitud a `0.0` y manteniendo `road_trip_length` activo, `sos.py` respetando `is_neutral_site`), `settle-signals`, `capture-closing-odds`, `status` y `POST /api/v1/leagues/ncaab/games/refresh` operan aislados de `nba`.

---

## §3. No-Alcance

- **Cero modificaciones** en los 8 paquetes cerrados de Specs `01–06` (`backend/core_math/`, `leagues/`, `adapters/`, `modeling/`, `odds/`, `gemini/`, `services/`, `api/`).
- **Cero modificaciones** en `backend/web/` (`len(py_files) == 3`) ni en `frontend/` (`len(fe_files) == 10`).
- **Cero cambios** en `pyproject.toml`, `.env.example`, `configs/leagues/ncaab.yaml` ni el esquema SQLite (`data/engine.db`).
- **Cero soporte ESPN para `euroleague`:** permanece en `api_basketball` / `unsupported_league` en `refresh_league_schedule`.
- **Cero lesiones ESPN automáticas para NCAAB:** Spec 10 (`backend/pipeline/espn_injuries.py`) sigue siendo exclusivo de `LeagueId.NBA`.
- **Cero catálogo estático cerrado de ~360 equipos D1** y **cero listas de alias masivas especulativas** en Spec 04.

---

## §4. Diseño Técnico de `EspnStatsIngestor` Multi-Liga (`NBA` + `NCAAB`)

### 4.1 Constantes y perfil congelado (`_EspnLeagueProfile`)

Se mantienen intactas las constantes existentes (`ESPN_NBA_BASE_URL`, `ESPN_SCOREBOARD_ENDPOINT`, `ESPN_SUMMARY_ENDPOINT`, `HISTORICAL_IMMUTABLE_TTL_SECONDS`) y se añaden:

```python
ESPN_NCAAB_SCOREBOARD_ENDPOINT = "/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard"
ESPN_NCAAB_SUMMARY_ENDPOINT = "/apis/site/v2/sports/basketball/mens-college-basketball/summary"
ESPN_NCAAB_GROUPS = "50"
ESPN_NCAAB_LIMIT = 200
```

Perfil inmutable (`@dataclass(frozen=True, slots=True)`) por liga soportada:

| Atributo | `LeagueId.NBA` | `LeagueId.NCAAB` |
| --- | --- | --- |
| `scoreboard_endpoint` | `/apis/site/v2/sports/basketball/nba/scoreboard` | `/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard` |
| `summary_endpoint` | `/apis/site/v2/sports/basketball/nba/summary` | `/apis/site/v2/sports/basketball/mens-college-basketball/summary` |
| `extra_scoreboard_params` | `{}` | `{"groups": "50", "limit": 200}` |
| `regulation_periods` | `4` (`period < 4` rechazado en `FINAL`) | `2` (`period < 2` rechazado en `FINAL`) |
| `game_id_prefix` | `"espn_"` | `"espn_ncaab_"` |
| `accepted_season_types` | `(2,)` | `(2, 3)` (`Q2`: regular + postemporada/March Madness/NIT) |
| `require_d1_conference_id` | `False` | `True` (`Q3`: ambos equipos con `conferenceId` no vacío) |
| Resolución de equipo | Catálogo estático `resolve_nba_by_espn_tricode` (`30` franquicias) | Dinámica: `team_id = f"espn_ncaab_{espn_id}"` (`^\d+$`), `team_name = displayName` (`Q4`) |

- Cualquier liga distinta de `NBA` o `NCAAB` (es decir, `LeagueId.EUROLEAGUE`) continúa lanzando `UnsupportedProviderForLeagueError`.
- Se reutiliza `ExternalProvider.NBA_API` (`Q1`) sin tocar Spec 03 (`len(ExternalProvider) == 4`), con claves de caché SQLite naturalmente disjuntas al incluir `sanitized_endpoint` y `sanitized_params`.

### 4.2 Parseo de `/scoreboard` para NCAAB

1. Verificar `season.type`:
   - Si `s_type is None`: filtrar fuera (`return None`) cuando `require_regular_season=True` (en `ingest_schedule` permitir `None`, igual que NBA).
   - Si `s_type not in profile.accepted_season_types`: filtrar fuera limpiamente (`return None`, p. ej. `type == 1` pretemporada/exhibiciones).
   - Si `s_year is not None and s_year != expected_end_year`: filtrar fuera (`return None`).
2. Validar `id`, `date` (UTC estricto vía `parse_upstream_utc`), `competitions[0]`, `status` y exactamente `2` `competitors` (`home` y `away`).
3. **Filtro D1 (`Q3`):** si `require_d1_conference_id=True`, ambos `competitor["team"]` deben tener `conferenceId` presente y no vacío tras `.strip()`. Si cualquiera falta o es `null`/`""`, el partido se filtra limpiamente (`return None`, sin ensuciar `records_discarded` ni emitir `MALFORMED_UPSTREAM_RECORD`).
4. **Identidad de equipo (`Q4`):** `raw_team_id = str(team.get("id", "")).strip()` debe cumplir `^\d+$`; `team_name = str(team.get("displayName", "")).strip()` (fallback a `shortDisplayName` solo si falta `displayName` y sigue siendo no vacío, longitud `<= 128`). Si `raw_team_id` no es numérico o el nombre queda vacío → `AdapterValidationError` (registro descartado con `WarningCode.MALFORMED_UPSTREAM_RECORD`).
5. **Sede neutral y prórrogas:**
   - `is_neutral_site = comp.get("neutralSite", False) if isinstance(comp.get("neutralSite"), bool) else False`.
   - Para `GameStatus.FINAL`: `period` debe ser entero `>= profile.regulation_periods` (`>= 2` en NCAAB); `overtime_periods = max(0, period - profile.regulation_periods)`.
   - Para no-`FINAL` (`SCHEDULED`, etc.): `home_score=None`, `away_score=None`, `overtime_periods=0`.
6. **Compatibilidad retroactiva:** `parse_espn_scoreboard_payload(...)` y `parse_espn_summary_payload(...)` conservan sus firmas actuales y pasan a aceptar `league_config.league_id in (LeagueId.NBA, LeagueId.NCAAB)`.

### 4.3 Parseo y persistencia de `/summary` para NCAAB

- Verificar `boxscore.teams` de longitud `2`, con un `home` y un `away`.
- Para `LeagueId.NCAAB`, resolver `team_id = f"espn_ncaab_{raw_team_id}"` y exigir `team_id == expected_team_id` del `GameRecord`.
- Reutilizar `totalTurnovers` (con fallback a `turnovers` si `totalTurnovers` falta), validar todas las identidades contables de `TeamBoxScoreRecord` (`fgm <= fga`, `fg3m <= fg3a <= fga`, `2PM <= 2PA`, `ftm <= fta`, `reb >= orb + drb`, `points == 2*fgm + fg3m + ftm`).
- Persistir atómicamente `(game, (home_box, away_box))` vía `stats_repo.upsert_game_box_scores(league_id=league_config.league_id, ...)`.
- Omitir llamadas `/summary` para `game_id` ya presentes en `list_completed_game_ids_with_box_scores(..., league_id=league_config.league_id, season=season)`.
- Ante `summary` corrupto o inconsistente, descartar únicamente ese partido emitiendo `WarningCode.MALFORMED_UPSTREAM_RECORD`.

---

## §5. Integración en `schedule_refresh.py`, `daily_sync.py`, `cli.py` y Runtime

1. **`backend/pipeline/schedule_refresh.py`:**
   - Añadir `infer_league_season(*, league_id: LeagueId, db_path: Path, models_dir: Path | None = None, reference_date: date) -> str` (consulta `games` `mode=ro` para `league_id` → fallback a `models/{league_id}.json` → fallback calendario `mes >= 8`).
   - Preservar `infer_nba_season(...)` como wrapper retrocompatible que delega en `infer_league_season(league_id=LeagueId.NBA, ...)`.
   - En `refresh_league_schedule(...)`: habilitar `league_config.league_id in (LeagueId.NBA, LeagueId.NCAAB)` sobre ESPN (`espn_live`, `espn_cache`, `degraded`). `MOCK_MODE=true` sigue devolviendo `mock_fixture` (`0` red). `LeagueId.EUROLEAGUE` sigue devolviendo `unsupported_league` (`0` llamadas a `API-Basketball`).
   - **Nota:** `backend/web/app.py` (`POST /api/v1/leagues/{league_id}/games/refresh`) y `frontend/` funcionan automáticamente para `ncaab` **sin editar ninguna línea** en ambos paquetes.
2. **`backend/pipeline/daily_sync.py` y `backend/pipeline/cli.py`:**
   - `_resolve_provider("auto", league_id)` devuelve `"espn"` para `LeagueId.NBA` y `LeagueId.NCAAB`, y `"api_basketball"` para `LeagueId.EUROLEAGUE`.
   - `provider="espn"` permite `LeagueId.NBA` y `LeagueId.NCAAB`, y lanza `UnsupportedProviderForLeagueError` para `LeagueId.EUROLEAGUE`.
   - `provider="nba_api"` permanece exclusivo para `LeagueId.NBA`.
   - `--provider api_basketball` continúa funcionando explícitamente para las 3 ligas.
   - `train-model`, `ablate-model`, `settle-signals`, `capture-closing-odds` y `status` ya son agnósticos de liga y operan sobre `ncaab` manteniendo aislamiento estricto con `data/models/ncaab.json`.
3. **Nota operativa sobre volumen NCAAB (`Q6`):**
   - Un sábado pico puede tener `80–150` partidos D1 (`1` `/scoreboard` + hasta `150` `/summary`). La ingesta histórica inicial se recomienda en lotes reanudables (p. ej. `--days 14 --max-calls 200` o `--start-date/--end-date`), aprovechando el TTL inmutable de `30` días y la omisión automática de `completed_ids`. El mantenimiento diario incremental (`daily-sync --league ncaab --history-days 3 --schedule-days 2`) consume típicamente `5–40` llamadas/día según la jornada.

---

## §6. Evolución Explícita de Tests Existentes (Transparencia SDD)

Al aprobar Spec 13, 4 aserciones escritas bajo Specs `08`/`08b`/`12b` (cuando ESPN era exclusivo de NBA) cambiarán intencionalmente de expectativa, manteniendo **`euroleague`** cubriendo al 100 % las ramas de `unsupported_league`, `UnsupportedProviderForLeagueError` y `api_basketball`:

| Archivo y línea actual | Expectativa previa | Ajuste previsto en Spec 13 |
| --- | --- | --- |
| `tests/test_pipeline_espn.py:519` | `ingest-schedule --league ncaab --provider espn` → exit `1` | Validar que `ncaab --provider espn` funciona; mantener `euroleague --provider espn` → exit `1`. |
| `tests/test_pipeline_cli_runtime.py:251, 268` | `ingest-schedule --league ncaab` ejercitaba Hard Cap / `503` de `API-Basketball` | Pasar `--provider api_basketball` explícito (o `--league euroleague`) para seguir ejercitando esas ramas de `API-Basketball`. |
| `tests/test_pipeline_schedule_refresh.py:234` | `euroleague` y `ncaab` → `unsupported_league` | `euroleague` mantiene `unsupported_league`; añadir tests `espn_live`/`espn_cache`/`degraded` para `ncaab`. |
| `tests/test_web_e2e.py:469` | `for unsup in ("euroleague", "ncaab")` → `unsupported_league` | `euroleague` mantiene `unsupported_league`; probar `ncaab` en modo real degradado sin abrir sockets (y `mock_fixture` en `MOCK_MODE=true`). |

---

## §7. Invariantes (`INV-S13-01` a `INV-S13-07`)

| ID | Invariante | Garantía |
| --- | --- | --- |
| `INV-S13-01` | **Aislamiento de liga y caché:** `ncaab` jamás se mezcla con `nba` ni `euroleague` en SQLite (`games`, `team_box_scores`, `data/models/{league_id}.json`) ni en `api_cache` (endpoints y `game_id` disjuntos: `espn_ncaab_*` vs. `espn_*`). | Tests cruzados `nba`/`ncaab` |
| `INV-S13-02` | **Física reglamentaria de 2 mitades:** en `ncaab`, todo `FINAL` con `period < 2` se descarta; `overtime_periods == max(0, period - 2)`; `neutralSite` se preserva fielmente. | `T01`, `T02` |
| `INV-S13-03` | **Integridad contable y D1:** todo `TeamBoxScoreRecord` cumple las identidades contables exactas; partidos con algún equipo sin `conferenceId` se filtran sin entrar en `games` ni `team_box_scores`. | `T01`, `T02` |
| `INV-S13-04` | **Causalidad temporal `as_of_utc`:** cero fuga en `FeatureBuilder`, `sos.py`, `walk_forward`, `trainer`, `ablation` y `settle-signals` (`GAME_COMPLETION_BUFFER = 4 h`). | `T05` |
| `INV-S13-05` | **Seguridad de red y presupuesto:** `MOCK_MODE=true` bloquea red (`0` sockets); `DAILY_NBA_API_LIMIT` se respeta antes de salir a red; cero secretos en logs o warnings. | `T03`, `T04` |
| `INV-S13-06` | **Cero regresiones en `euroleague` y `nba`:** `euroleague` sigue rechazando `espn` (`UnsupportedProviderForLeagueError` / `unsupported_league`); `nba` conserva su comportamiento y catálogo de 30 franquicias intactos. | `T03`, `T04` |
| `INV-S13-07` | **Inmutabilidad estructural:** cero cambios en Specs `01–06`, `backend/web/` (`len(py_files) == 3`), `frontend/` (`len(fe_files) == 10`), `pyproject.toml` ni esquema SQLite. | `git diff` + `test_t08_static_hygiene_backend_web_and_frontend` |

---

## §8. Casos Borde Obligatorios (`E01–E12`)

| ID | Escenario | Comportamiento esperado |
| --- | --- | --- |
| `E01` | Partido `ncaab` `FINAL` con `period=2` | `overtime_periods == 0`. |
| `E02` | Partido `ncaab` `FINAL` con `period=3` (`Final/OT`) o `period=4` (`2OT`) | `overtime_periods == 1` o `2`. |
| `E03` | Partido `ncaab` `FINAL` con `period=1` (incompleto/corrupto) | Descartado con `WarningCode.MALFORMED_UPSTREAM_RECORD`. |
| `E04` | Partido `ncaab` con `neutralSite: true` | Persistido con `is_neutral_site=True`; `sos.py` no aplica HCA y `arenas.py` mantiene `travel_km=0`, `abs_tz_shift=0`, `altitude_game=False`. |
| `E05` | Rival no-D1 (`conferenceId` ausente, `null` o `""`) | Filtrado limpiamente (`return None`), no persistido, sin incrementar `records_discarded`. |
| `E06` | `season.type == 1` (pretemporada/exhibición) vs. `season.type in (2, 3)` | `type == 1` filtrado; `type == 2` y `type == 3` aceptados cuando coinciden con `expected_end_year`. |
| `E07` | `totalTurnovers` presente vs. ausente en `/summary` | Usa `totalTurnovers`; si falta, cae a `turnovers`. |
| `E08` | Identidad contable rota o `team.id` distinto al `/scoreboard` en `/summary` | Descarta solo ese partido con `MALFORMED_UPSTREAM_RECORD` sin abortar el lote. |
| `E09` | `team.id` no numérico o `displayName` vacío en `/scoreboard` | Descartado con `MALFORMED_UPSTREAM_RECORD`. |
| `E10` | `MOCK_MODE=true` en `ingest-history`/`ingest-schedule`/`daily-sync`/`refresh_league_schedule` | Bloqueado (`LiveModeRequiredError` o `source="mock_fixture"` en refresh), `0` sockets. |
| `E11` | Hard Cap `DAILY_NBA_API_LIMIT` alcanzado o ESPN `503` durante `ncaab` | `ingest-history` retorna parcial (`exit 2`); `refresh_league_schedule` degrada a `source="degraded"` preservando datos locales. |
| `E12` | `euroleague --provider espn` o `ncaab --provider nba_api` | `UnsupportedProviderForLeagueError` (`exit 1`). |

---

## §9. Escenarios de Prueba Verificables (`T01–T06`)

| ID | Cobertura | Verificación exigida (`socket.socket` bloqueado) |
| --- | --- | --- |
| `T01` | Parseo `/scoreboard` y `/summary` NCAAB (`E01–E09`) | Fixtures realistas anonimizados en `tests/fixtures/pipeline/espn_ncaab_*.json` (normal `period=2`, OT `period=3`, 2OT `period=4`, `neutralSite: true`, rival no-D1, exhibición `type=1`, `type=3`, `totalTurnovers` y `summary` corrupto). |
| `T02` | `EspnStatsIngestor` NCAAB histórico y calendario (`INV-S13-01`–`INV-S13-03`) | Verifica `groups=50&limit=200`, TTL `30 d` en histórico, re-ejecución idempotente (`0` `/summary` repetidos), `ingest-schedule` solo no-`FINAL` y coexistencia aislada con filas `nba` en la misma BD SQLite. |
| `T03` | `refresh_league_schedule` y `infer_league_season` (`E10–E11`) | `MOCK_MODE=true -> mock_fixture`, `ncaab` en vivo (`espn_live`, `espn_cache`, `degraded`), inferencia de `season` desde `games`/`models/ncaab.json`/calendario, y `euroleague -> unsupported_league`. |
| `T04` | CLI `ingest-history`, `ingest-schedule`, `daily-sync` (`E12`, `INV-S13-06`) | `--league ncaab --provider auto` → `espn`, `--provider api_basketball` explícito, `euroleague --provider espn` → exit `1`, `ncaab --provider nba_api` → exit `1`, y `daily-sync` ejecutando `settle-signals` aunque la historia sea parcial. |
| `T05` | Flujo offline end-to-end NCAAB (`INV-S13-04`) | Emparejamiento NFKD con `The Odds API` (`displayName` de ESPN), entrenamiento walk-forward con `LeagueConfig(ncaab)` (`Student-t df=5.0`, `40 min`, `travel` neutro manteniendo `road_trip_length`) y auto-liquidación de señal `APROBAR` contra partido `FINAL` `espn_ncaab_*`. |
| `T06` | Regresión `backend/web` + higiene estática (`INV-S13-07`) | `tests/test_web_e2e.py` actualizado (`euroleague` `unsupported_league`, `ncaab` degradado sin sockets), `len(py_files) == 3`, `len(fe_files) == 10` y cero cambios en Specs `01–06`. |

---

## §10. Definition of Done (DoD) y Kill Criteria

**DoD obligatorio (13 checks en PowerShell tras aprobar Spec, Plan y Tasks):**
- Node v26 (7 módulos puros de `frontend/js/`): `>= 80 %` líneas, ramas y funciones.
- `pytest --cov=backend --cov-branch`: 100 % verde con los 10 umbrales individuales (`core_math >= 95 %`, `leagues >= 90 %`, `adapters >= 85 %`, `modeling >= 90 %`, `odds >= 85 %`, `gemini >= 85 %`, `services >= 90 %`, `api >= 90 %`, `web >= 85 %`, `pipeline >= 90 %`).
- `mypy --strict` sobre los 10 paquetes: `0` errores.
- `socket.socket` bloqueado en toda la suite offline y cero cambios en Specs `01–06`, `backend/web/` ni `frontend/`.

**Kill Criteria (bloqueo inmediato):**
- Cualquier cambio requerido en Specs cerradas `01–06`, `backend/web/`, `frontend/` o el esquema SQLite.
- Admisión de partidos `FINAL` con `period < 2`, partidos no-D1 (`conferenceId` ausente) o identidades contables rotas en `ncaab`.
- Mezcla de partidos, caché o modelos entre `nba` y `ncaab`, o cualquier red abierta en `MOCK_MODE=true`.
- Regresión en `euroleague` o `nba`, cobertura debajo del umbral o fallo en `mypy --strict`.

---

## §11. Decisiones Ratificadas (`Q1–Q6`, 2026-12-27)

- **`Q1` — Proveedor de cuota y alcance estricto — Aprobada:** reutilizar `ExternalProvider.NBA_API` (sin tocar Spec 03, con claves de caché SQLite disjuntas bajo `/mens-college-basketball/...`) y mantener todo el cambio dentro de `backend/pipeline/` (cero cambios en Specs `01–06`, `backend/web/` ni `frontend/`).
- **`Q2` — Fases de temporada NCAAB (`season.type`) — Aprobada:** aceptar `season.type in (2, 3)` en NCAAB (temporada regular + torneos de conferencia / March Madness / NIT), rechazando exhibiciones `type == 1` y manteniendo `type == 2` para NBA.
- **`Q3` — Filtro estricto División I (`conferenceId`) — Aprobada:** exigir `conferenceId` no vacío en **ambos** equipos para excluir rivales D2/D3/NAIA limpiamente sin warnings espurios.
- **`Q4` — Identificadores dinámicos sin catálogo cerrado — Aprobada:** `game_id="espn_ncaab_{event_id}"`, `team_id="espn_ncaab_{team_id}"` y `team_name = team.displayName` (compatible 1:1 con `The Odds API` + matcher `NFKD` de Spec 04, sin catálogo estático de ~360 equipos D1).
- **`Q5` — `espn` como proveedor por defecto y UI — Aprobada:** `--league ncaab --provider auto` usa `espn` en `ingest-history`, `ingest-schedule` y `daily-sync`, activa **«Actualizar calendario»** (`POST /games/refresh`) para `ncaab`, mantiene `euroleague` en `api_basketball` / `unsupported_league`, y actualiza las 4 aserciones previas listadas en §6.
- **`Q6` — Volumen inicial NCAAB — Aprobada:** mantener intacto `.env.example` y cargar el histórico inicial de NCAAB en lotes reanudables con `--days` / `--max-calls` (TTL inmutable de `30` días + omisión automática de `completed_ids`).
