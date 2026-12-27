# PLAN 13 — NCAAB en Vivo vía ESPN (`13-ncaab-espn-live`)

| Campo | Valor |
|---|---|
| ID | `13-ncaab-espn-live-plan` |
| Spec asociada | `specs/13-ncaab-espn-live.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0017` (Aceptada) |
| Estado | 🟢 APROBADO (implementado y verificado con los 13 checks del DoD) |
| Fecha | `2026-12-27` |
| Cobertura exigida | `≥ 90 %` líneas y ramas en `backend/pipeline/`; regresión intacta en los 10 paquetes backend y Node v26 (`≥ 80 %` L/R/F en los 7 módulos puros) y `mypy --strict` sobre los 10 paquetes |

> **Regla SDD:** Ningún archivo de código, fixture ni test en `backend/`, `frontend/` o `tests/` se crea o edita hasta recibir `APROBADO PLAN 13` y `APROBADAS TASKS 13`.

---

## 1. Cero dependencias nuevas e inmutabilidad estricta

- **Cero cambios** en `pyproject.toml`, `.env.example`, `configs/leagues/*.yaml`, esquema SQLite ni en los 8 paquetes cerrados de Specs `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`).
- **Cero cambios** en `backend/web/` (se mantiene exactamente en `3` archivos `.py`) ni en `frontend/` (se mantiene exactamente en `10` archivos).
- **Cero soporte ESPN para `euroleague`** (permanece en `api_basketball` / `unsupported_league`).
- Reutilización del `100 %` de `ExternalProvider.NBA_API`, `ResilientHttpClient`, `SQLiteCacheStore`, `SecretRedactor` y `TeamBoxScoreRecord` (`STRICT`).

---

## 2. Arquitectura exacta de cambios archivo por archivo

| Archivo | Cambios exactos |
|---|---|
| `backend/pipeline/espn_ingestor.py` | - Añadir constantes `ESPN_NCAAB_SCOREBOARD_ENDPOINT`, `ESPN_NCAAB_SUMMARY_ENDPOINT`, `ESPN_NCAAB_GROUPS = "50"`, `ESPN_NCAAB_LIMIT = 200` (manteniendo intactas las constantes NBA).<br>- Definir `@dataclass(frozen=True, slots=True)` `_EspnLeagueProfile` y `_ESPN_PROFILES` para `LeagueId.NBA` (`/nba/...`, `extra_scoreboard_params={}`, `regulation_periods=4`, `game_id_prefix="espn_"`, `accepted_season_types=(2,)`, `require_d1_conference_id=False`) y `LeagueId.NCAAB` (`/mens-college-basketball/...`, `extra_scoreboard_params={"groups": "50", "limit": 200}`, `regulation_periods=2`, `game_id_prefix="espn_ncaab_"`, `accepted_season_types=(2, 3)`, `require_d1_conference_id=True`).<br>- Añadir `_get_espn_profile(league_config)` lanzando `UnsupportedProviderForLeagueError` para `euroleague`.<br>- Añadir `_build_scoreboard_params(profile, day)` y reutilizarlo de forma idéntica en `get_json`, `_has_fresh_cache` y `from_cache_only`.<br>- En `_parse_scoreboard_event`: filtrar `s_type not in profile.accepted_season_types`; si `require_d1_conference_id`, filtrar limpiamente (`return None`) cuando falte `conferenceId` o esté vacío en cualquiera de los 2 equipos; para `NCAAB` validar `id` numérico (`^\d+$` → `team_id = f"espn_ncaab_{raw_id}"`) y `displayName` (fallback `shortDisplayName`); validar `period >= profile.regulation_periods` y `overtime_periods = max(0, period - profile.regulation_periods)`.<br>- En `_build_box_from_espn_team`: para `NCAAB`, validar `f"espn_ncaab_{raw_id}" == expected_team_id`; preservar `totalTurnovers` (fallback `turnovers`).<br>- Reemplazar toda referencia hardcodeada a `LeagueId.NBA`, `ESPN_SCOREBOARD_ENDPOINT` y `ESPN_SUMMARY_ENDPOINT` dentro de `EspnStatsIngestor` y los parsers por `profile.*`. |
| `backend/pipeline/schedule_refresh.py` | - Añadir `infer_league_season(*, league_id, db_path, models_dir=None, reference_date) -> str` (consulta `games` `mode=ro` para `league_id` → fallback `models/{league_id}.json` → fallback `_calendar_season`).<br>- Preservar `infer_nba_season(...)` como wrapper retrocompatible delegando en `infer_league_season(league_id=LeagueId.NBA, ...)`.<br>- En `refresh_league_schedule(...)`: habilitar `(LeagueId.NBA, LeagueId.NCAAB)` sobre ESPN (`espn_live`, `espn_cache`, `degraded`); mantener `MOCK_MODE=true -> mock_fixture` (`0` red) y `LeagueId.EUROLEAGUE -> unsupported_league` (`0` llamadas a `API-Basketball`). |
| `backend/pipeline/daily_sync.py` | - Actualizar `_resolve_provider(raw_provider, league_id)`: `"auto"` → `"espn"` para `(LeagueId.NBA, LeagueId.NCAAB)` y `"api_basketball"` para `LeagueId.EUROLEAGUE`; `"espn"` bloqueado únicamente si `league_id is LeagueId.EUROLEAGUE`; `"nba_api"` exclusivo de `LeagueId.NBA`. |
| `backend/pipeline/cli.py` | - En `_run_ingest_history` y `_run_ingest_schedule`, reutilizar la misma regla (`auto -> espn` para `nba` y `ncaab`, `espn` rechazado solo para `euroleague`, `nba_api` exclusivo de `nba`, `api_basketball` explícito disponible para las 3 ligas). |
| `backend/pipeline/__init__.py` | - Re-exportar `ESPN_NCAAB_GROUPS`, `ESPN_NCAAB_LIMIT`, `ESPN_NCAAB_SCOREBOARD_ENDPOINT`, `ESPN_NCAAB_SUMMARY_ENDPOINT` e `infer_league_season`. |
| `tests/fixtures/pipeline/espn_ncaab_scoreboard_sample.json` y `espn_ncaab_summary_sample.json` | **Nuevos fixtures deterministas offline:** `period=2` regular, `period=3` (`Final/OT`), `period=4` (`2OT`), `neutralSite: true`, rival no-D1 (`conferenceId: null`), exhibición (`season.type=1`), postemporada (`season.type=3`), partido `SCHEDULED`, `totalTurnovers` vs. fallback `turnovers` y un `/summary` con identidad contable rota. |
| `tests/test_pipeline_ncaab_espn.py` | **Nueva suite (`T01–T05`, `E01–E12`):** `socket.socket` bloqueado + `httpx.MockTransport`, cubriendo parseo, OT/2OT, sede neutral, filtro D1, aislamiento `ncaab` vs. `nba`, `infer_league_season`, `refresh_league_schedule`, CLI `daily-sync`, emparejamiento `NFKD` con `The Odds API`, entrenamiento walk-forward (`Student-t df=5.0`, `40 min`, `travel` neutro manteniendo `road_trip_length`) y auto-liquidación contra `espn_ncaab_*`. |
| `tests/test_pipeline_espn.py`, `tests/test_pipeline_cli_runtime.py`, `tests/test_pipeline_schedule_refresh.py`, `tests/test_web_e2e.py` | Actualización transparente de las **4 aserciones previas (§6 de Spec 13)** que asumían `ncaab` sin soporte ESPN, manteniendo `euroleague` (y `--provider api_basketball`) cubriendo el `100 %` de `unsupported_league`, `UnsupportedProviderForLeagueError`, Hard Cap y `503`. |

---

## 3. Trampas técnicas y mitigaciones exactas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| Clave de caché inconsistente con `groups=50&limit=200` | `_has_fresh_cache` o `from_cache_only` no encuentran la entrada guardada por `get_json` | Centralizar `params = _build_scoreboard_params(profile, day)` y usarlo en los 3 caminos (`get_json`, `_has_fresh_cache`, `from_cache_only`). |
| Orden de validación para rivales no-D1 | Si se valida `team.id`/`displayName` antes del filtro `conferenceId`, equipos no-D1 rotos ensuciarían `records_discarded` | Evaluar `require_d1_conference_id` inmediatamente tras verificar los 2 competidores (`home`/`away`) y retornar `None` antes de validar IDs/marcadores. |
| Referencias residuales a `LeagueId.NBA` en `espn_ingestor.py` | `ncaab` se guardaría erróneamente bajo `nba` o fallaría por `LeagueIsolationError` | Sustituir todo `LeagueId.NBA` y endpoints NBA dentro de `espn_ingestor.py` por `profile.league_id` / `profile.*_endpoint`, verificado con test de coexistencia `nba` + `ncaab` en la misma BD SQLite. |
| `POST /api/v1/leagues/ncaab/games/refresh` en `test_web_e2e.py` con `MOCK_MODE=false` y sockets bloqueados | El test esperaba `unsupported_league` | En modo real con sockets bloqueados, `ncaab` intenta ESPN y degrada limpiamente (`200`, `source="degraded"`, `partial=True`); `euroleague` mantiene `source="unsupported_league"`, `http_calls_made=0`. |
| `season.type is None` en fechas futuras de `/scoreboard` | Filtrar partidos `SCHEDULED` reales en `ingest-schedule` | Mantener la misma regla de NBA: `s_type is None` retorna `None` solo cuando `require_regular_season=True` (`ingest_history`), permitiéndose en `ingest_schedule`. |
| `team.displayName` largo o ausente | Fallo `ValidationError` en `GameRecord` (`max_length=128`) | Usar `displayName` con fallback a `shortDisplayName`; si queda vacío → `AdapterValidationError` (descartado con `MALFORMED_UPSTREAM_RECORD`). |
| Volumen histórico NCAAB (80–150 partidos/sábado) | Agotar presupuesto diario en 1 corrida | Recomendar lotes reanudables (`--days` / `--max-calls`) en §5; TTL de `30` días + omisión automática de `completed_ids`. |

---

## 4. Estrategia de pruebas (`T01–T06`, `E01–E12`)

- **`tests/test_pipeline_ncaab_espn.py` (`T01–T05`):**
  - `T01`: parseo `/scoreboard` y `/summary` NCAAB (`E01–E09`).
  - `T02`: `EspnStatsIngestor` NCAAB histórico + calendario + `groups=50&limit=200` + TTL `30 d` + idempotencia + coexistencia aislada con `nba` en la misma BD.
  - `T03`: `infer_league_season` + `refresh_league_schedule` (`mock_fixture`, `espn_live`, `espn_cache`, `degraded` en Hard Cap/`503`, `euroleague -> unsupported_league`).
  - `T04`: CLI `ingest-history`, `ingest-schedule`, `daily-sync` (`auto -> espn` para `ncaab`, `--provider api_basketball` explícito, `euroleague --provider espn` → exit `1`, `ncaab --provider nba_api` → exit `1`, `MOCK_MODE=true` bloqueado).
  - `T05`: integración offline end-to-end NCAAB (`matcher.py` `NFKD` con `displayName` de ESPN, `train_and_persist_league_model` con `Student-t df=5.0` / `40 min` / `travel` neutro manteniendo `road_trip_length`, y `auto_settle_league_signals` sobre `espn_ncaab_*`).
- **Tests actualizados (`T06`):** `test_pipeline_espn.py:519`, `test_pipeline_cli_runtime.py:251,268`, `test_pipeline_schedule_refresh.py:234` y `test_web_e2e.py:469` (manteniendo `euroleague` + `len(py_files) == 3` + `len(fe_files) == 10`).

---

## 5. Puerta DoD obligatoria (13 verificaciones en PowerShell)

1. `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend/*.test.mjs`
2. `.\.venv\Scripts\pytest.exe --cov=backend --cov-branch --cov-fail-under=0 -v`
3. `.\.venv\Scripts\coverage.exe report --include="backend/core_math/*" --fail-under=95`
4. `.\.venv\Scripts\coverage.exe report --include="backend/leagues/*" --fail-under=90`
5. `.\.venv\Scripts\coverage.exe report --include="backend/adapters/*" --fail-under=85`
6. `.\.venv\Scripts\coverage.exe report --include="backend/modeling/*" --fail-under=90`
7. `.\.venv\Scripts\coverage.exe report --include="backend/odds/*" --fail-under=85`
8. `.\.venv\Scripts\coverage.exe report --include="backend/gemini/*" --fail-under=85`
9. `.\.venv\Scripts\coverage.exe report --include="backend/services/*" --fail-under=90`
10. `.\.venv\Scripts\coverage.exe report --include="backend/api/*" --fail-under=90`
11. `.\.venv\Scripts\coverage.exe report --include="backend/web/*" --fail-under=85`
12. `.\.venv\Scripts\coverage.exe report --include="backend/pipeline/*" --fail-under=90`
13. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api backend/web backend/pipeline`
