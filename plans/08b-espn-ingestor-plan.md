# PLAN 08b — Ingestor Público ESPN para NBA y Detección de `errors` en API-Basketball

| Campo | Valor |
|---|---|
| ID | `08b-espn-ingestor-plan` |
| Spec asociada | `specs/08b-espn-ingestor.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0011` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-22) |
| Fecha | `2026-12-22` |
| Cobertura exigida | ≥ 90 % líneas **y** ramas en `backend/pipeline/`; regresión intacta de los 10 paquetes backend (`pipeline ≥ 90`, `web ≥ 85`, `services ≥ 90`, `api ≥ 90`, `gemini ≥ 85`, `odds ≥ 85`, `modeling ≥ 90`, `adapters ≥ 85`, `leagues ≥ 90`, `core_math ≥ 95`) y Node v26 (`≥ 80 %` líneas, ramas y funciones) |

> **Regla SDD:** Ningún archivo de código ni fixtures en `backend/pipeline/` o `tests/` se crea o edita hasta recibir `APROBADO PLAN 08B` y `APROBADAS TASKS 08B`.

---

## 1. Cero dependencias nuevas e inmutabilidad de Specs 01–07

- **Cero cambios** en `pyproject.toml`, `.env.example`, `configs/leagues/*.yaml`, `frontend/`, `backend/web/` ni en ninguno de los 8 paquetes cerrados de Specs 01–06 (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`).
- Se reutilizan exclusivamente `ResilientHttpClient`, `SQLiteCacheStore`, `StatsHistoryRepository`, `SecretRedactor`, `ExternalProvider.NBA_API`, `WarningCode.MALFORMED_UPSTREAM_RECORD` y la librería estándar (`datetime`, `json`, `re`).
- Nota local (`Q3`): el ajuste `DAILY_NBA_API_LIMIT=600` aplica **solo** al `.env` local del usuario (fuera de git) cuando se autorice ejecutar la carga histórica real.

---

## 2. Arquitectura de cambios (`backend/pipeline/` y `tests/`)

| Archivo | Cambios exactos |
|---|---|
| `backend/pipeline/contracts.py` | Añadir `espn_tricode: str = Field(pattern=r"^[A-Z]{2,4}$")` a `CanonicalTeamEntry`. |
| `backend/pipeline/canonical_teams.py` | Añadir `espn_tricode` verificado en las 30 entradas de `NBA_CANONICAL_TEAMS` (`GS`, `NO`, `NY`, `SA`, `UTAH`, `WSH` + 24 idénticas), crear `_BY_ESPN_TRICODE` (`MappingProxyType`) y exponer `resolve_nba_by_espn_tricode(tricode: str) -> CanonicalTeamEntry`. |
| `backend/pipeline/espn_ingestor.py` | Nuevo módulo: `ESPN_NBA_BASE_URL = "https://site.api.espn.com"`, `ESPN_SCOREBOARD_ENDPOINT = "/apis/site/v2/sports/basketball/nba/scoreboard"`, `ESPN_SUMMARY_ENDPOINT = "/apis/site/v2/sports/basketball/nba/summary"`, `HISTORICAL_IMMUTABLE_TTL_SECONDS = 2_592_000`, `parse_espn_scoreboard_payload(...)`, `parse_espn_summary_payload(...)`, `EspnStatsIngestor` (`ingest_schedule` solo no-`FINAL` e `ingest_history` día a día ascendente con TTL diferenciado, omisión de `completed_ids`, presupuesto `min(max_calls, remaining_daily_cap)`, `from_cache_only`, `espn_{event_id}`, `totalTurnovers` con fallback `turnovers`, `overtime_periods = max(0, period - 4)`, `is_neutral_site`, validación `TeamBoxScoreRecord` y `upsert_game_box_scores` atómico). |
| `backend/pipeline/api_basketball_ingestor.py` | Helper `_extract_api_basketball_errors(root: Mapping[str, object]) -> AdapterWarning | None` invocado en `parse_api_basketball_games_payload` y `parse_enriched_box_scores_payload` (emite `WarningCode.MALFORMED_UPSTREAM_RECORD` con prefijo `"API-Basketball upstream error: ..."` sanitizado y truncado a `500` chars si `errors` es `dict`/`list` no vacío). |
| `backend/pipeline/cli.py` | Habilitar `--provider {auto,espn,nba_api,api_basketball}` en `ingest-history` y `--provider {auto,espn,api_basketball}` en `ingest-schedule`; `auto -> espn` para `nba`; añadir `--start-date YYYY-MM-DD`, `--end-date YYYY-MM-DD` y `--days INT` (default `60` hasta ayer UTC en `ingest-history`, `2` hoy+mañana UTC en `ingest-schedule`); validar formato/orden de fechas y restricción solo-NBA para `espn`. |
| `backend/pipeline/__init__.py` | Re-exportar `ESPN_NBA_BASE_URL`, `HISTORICAL_IMMUTABLE_TTL_SECONDS`, `EspnStatsIngestor`, `parse_espn_scoreboard_payload`, `parse_espn_summary_payload` y `resolve_nba_by_espn_tricode`. |
| `tests/fixtures/pipeline/espn_scoreboard_sample.json` | Scoreboard sintético con: 1 `STATUS_FINAL` regular (`WSH vs GS`), 1 `STATUS_FINAL` con `period=5` (`NY vs NO`), 1 `Preseason (type=1)`, 1 `STATUS_SCHEDULED` (`OKC vs UTAH`) y 1 All-Star con equipo no NBA (`ALL`). |
| `tests/fixtures/pipeline/espn_summary_sample.json` | Summaries sintéticos: 1 usando `totalTurnovers`, 1 con fallback a `turnovers`, y 1 con identidad contable rota (`points != 2*fgm + fg3m + ftm`). |
| `tests/test_pipeline_espn.py` | Escenarios `T01–T06` y casos borde `E01–E14` con `httpx.MockTransport` y `socket.socket` bloqueado. |
| `tests/test_pipeline_ingestion.py` | Verificar unicidad de las 5 columnas en `T02` (incluyendo `espn_tricode`) y cobertura de `errors` no vacío en `ApiBasketballIngestor` (`T06`). |
| `tests/test_pipeline_cli_runtime.py` | Pasar `--provider api_basketball` / `--provider nba_api` explícito en los casos legados de `test_t07` y añadir caso verificando el nuevo default `auto -> espn`. |

---

## 3. Trampas técnicas y mitigaciones exactas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| `len(sys_json["providers"]) == 4` (`tests/test_web_e2e.py:157`) | Añadir `ExternalProvider.ESPN` rompería Spec 07 | Reutilizar `ExternalProvider.NBA_API` con claves de caché disjuntas bajo `/apis/site/v2/...` (`Q1`). |
| `tests/test_pipeline_cli_runtime.py` (`test_t07`) asumía `auto -> api_basketball` en `ingest-schedule` y `auto -> nba_api` en `ingest-history` | Fallarían al cambiar `auto -> espn` para NBA (`Q2`) | Actualizar `test_t07` en `TASK-08b.5` con `--provider` explícito para los subcasos legados y probar explícitamente `auto -> espn`. |
| `espn_tricode` de 2 a 4 letras (`GS`, `NO`, `NY`, `SA`, `UTAH`) | Un regex `^[A-Z]{3}$` rechazaría 5 franquicias reales | Usar `pattern=r"^[A-Z]{2,4}$"` en `CanonicalTeamEntry.espn_tricode`. |
| `season: null` a nivel raíz en fechas futuras (`dates=20261222`) | Descartaría partidos `scheduled` legítimos | Inspeccionar `event.get("season") or root.get("season")`; en `ingest_schedule`, permitir `season` ausente si ambos equipos son franquicias oficiales NBA; en `ingest_history`, exigir `type == 2` (Regular Season) y validar `year == expected_end_year` cuando esté presente. |
| Orden arbitrario en `boxscore.teams` (`away` primero en `event=401910159`) | Invertiría local/visitante si se indexara por posición `0`/`1` | Emparejar siempre por `team.abbreviation` (`resolve_nba_by_espn_tricode`) + `homeAway`, nunca por índice. |
| `points` no aparece dentro de `boxscore.teams[].statistics[]` | Fallaría la construcción de `TeamBoxScoreRecord` | Tomar `points` de `competitors[].score` (entero validado) y verificar identidad `2*fgm + fg3m + ftm` automáticamente vía `TeamBoxScoreRecord`. |
| ESPN devuelve `HTTP 400` en `dates=YYYYMMDD-YYYYMMDD` | Fallaría toda la ingesta histórica | Iterar `dates=YYYYMMDD` día a día en orden ascendente, con TTL de 30 días para pasados y omisión de `completed_ids`. |

---

## 4. Estrategia de pruebas (`T01–T06`, `E01–E14`)

- **`T01` (`canonical_teams` ESPN):** 30 `espn_tricode` únicos (`GS`, `NO`, `NY`, `SA`, `UTAH`, `WSH` incluidos) + `CanonicalTeamNotFoundError` ante `"ALL"`.
- **`T02` (`EspnStatsIngestor.ingest_history`):** `/scoreboard` mixto + `/summary` con `totalTurnovers`, fallback `turnovers` e identidad rota; `overtime_periods=1`, TTL de 30 días, omisión de `completed_ids` en segunda corrida (`0` llamadas HTTP), upsert atómico cero `FINAL` huérfanos.
- **`T03` (`EspnStatsIngestor.ingest_schedule`):** solo no-`FINAL`, `season: null` futuro aceptado con 2 equipos NBA válidos, `--from-cache-only` (`0` llamadas y `CacheEntryNotFoundError` si falta caché).
- **`T04` (Lotes, Hard Cap y 503):** `--max-calls 2`, Hard Cap `0` restante, `DailyHardCapExceededError` en medio del lote (`partial=True`, `hard_cap_blocked=True`) y `503` → `ExternalAPIError` preservando lo ya guardado.
- **`T05` (CLI `--provider espn` / `auto`):** `ingest-schedule`, `ingest-history` con `--start-date`/`--end-date`/`--days`, bloqueo `MOCK_MODE=true` (`exit 1`), fechas invertidas / formato inválido / `--days <= 0` (`exit 1`), liga no NBA (`exit 1`), `--json` (`exit 0`), parcial (`exit 2`), `503` (`exit 3`).
- **`T06` (`ApiBasketballIngestor` campo `errors`):** `errors: {'plan': '...'}` con `response: []` en `/games` y en `/games/statistics/teams` emite `AdapterWarning` explícito.

---

## 5. Comandos obligatorios de verificación (DoD Spec 08b — 13 verificaciones)

1. `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-include-all --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend`
2. `.\.venv\Scripts\pytest.exe -v --cov=backend/pipeline --cov=backend/web --cov=backend/services --cov=backend/api --cov=backend/gemini --cov=backend/odds --cov=backend/modeling --cov=backend/adapters --cov=backend/leagues --cov=backend/core_math --cov-branch --cov-report=term-missing`
3–12. Validación individual de los 10 umbrales con `.\.venv\Scripts\coverage.exe report --include="backend/<pkg>/*" --fail-under=<min>` (`pipeline ≥ 90`, `web ≥ 85`, `services ≥ 90`, `api ≥ 90`, `gemini ≥ 85`, `odds ≥ 85`, `modeling ≥ 90`, `adapters ≥ 85`, `leagues ≥ 90`, `core_math ≥ 95`).
13. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api backend/web backend/pipeline`
