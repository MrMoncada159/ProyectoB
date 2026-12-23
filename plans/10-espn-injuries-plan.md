# PLAN 10 — Reporte Automático de Lesiones desde ESPN (`10-espn-injuries`)

| Campo | Valor |
|---|---|
| ID | `10-espn-injuries-plan` |
| Spec asociada | `specs/10-espn-injuries.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0013` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-22) |
| Fecha | `2026-12-22` |
| Cobertura exigida | `≥ 90 %` líneas y ramas en `backend/pipeline/`; `≥ 85 %` en `backend/web/`; `≥ 80 %` líneas, ramas y funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`; regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes |

> **Regla SDD:** Ningún archivo de código, fixture, HTML, CSS ni tests en `backend/`, `frontend/` o `tests/` se crea o edita hasta recibir `APROBADO PLAN 10` y `APROBADAS TASKS 10`.

---

## 1. Cero dependencias nuevas e inmutabilidad estricta

- **Cero cambios** en `pyproject.toml`, `.env.example`, `configs/leagues/*.yaml` ni en ninguno de los 8 paquetes cerrados de Specs `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`).
- `backend/web/` mantiene exactamente **`3` archivos `.py`** (`__init__.py`, `app.py`, `runtime.py`).
- `frontend/` mantiene exactamente **`10` archivos** (`index.html`, `styles.css` y `8` `.mjs` en `frontend/js/`).
- Se reutilizan `ResilientHttpClient`, `SQLiteCacheStore`, `SecretRedactor`, `ExternalProvider.NBA_API`, `SignalOrchestrator` y la librería estándar (`datetime`, `json`, `re`).

---

## 2. Arquitectura exacta de cambios archivo por archivo

| Archivo | Cambios exactos |
|---|---|
| `backend/pipeline/contracts.py` | Añadir `espn_team_id: str = Field(pattern=r"^\d{1,2}$")` a `CanonicalTeamEntry`. Añadir `InjuryStatus(StrEnum)`, `PlayerInjuryRecord`, `TeamInjuryReport` y `LeagueInjuriesSnapshot` (`STRICT`, timestamps UTC validados). |
| `backend/pipeline/canonical_teams.py` | Poblar `espn_team_id` (`"1"`–`"30"`) verificado en las 30 franquicias (`"14"` MIA, `"12"` LAC, `"27"` WSH, etc.), crear `_BY_ESPN_TEAM_ID` (`MappingProxyType`) y exponer `resolve_nba_by_espn_team_id(espn_team_id: str) -> CanonicalTeamEntry`. |
| `backend/pipeline/espn_injuries.py` | **Nuevo módulo:** `ESPN_INJURIES_ENDPOINT = "/apis/site/v2/sports/basketball/nba/injuries"`, `INJURIES_CACHE_TTL_SECONDS = 1200`, `MAX_LIVE_INJURY_DRIFT = timedelta(hours=2)`, `MAX_INJURY_CONTEXT_CHARS = 2500`, `normalize_injury_status(...)`, `parse_espn_injuries_payload(...)`, `parse_espn_summary_injuries_payload(...)`, `format_matchup_injury_context(...)`, `InjuriesProvider` (`Protocol`), `EspnInjuriesClient` (reutiliza `ResilientHttpClient` + `SQLiteCacheStore` bajo `ExternalProvider.NBA_API`, doble guardia `as_of_utc`, fail-safe ante 5xx/timeout/Hard Cap/JSON corrupto, `unsupported_league` para no-NBA), `MockInjuriesClient` (lee `tests/fixtures/web/nba/injuries.json`, filtra `updated_at_utc <= as_of_utc`, 0 red) e `InjuryAwareSignalOrchestrator(SignalOrchestrator)` (una sola consulta de snapshot por `analyze_slate`, fusión con `news_text` manual, nota explícita `"Sin bajas reportadas por ESPN..."` en partidos sanos frescos, bloqueo de auto-inyección cuando `is_stale`/`degraded` y re-verificación `DataLeakageError`). |
| `backend/pipeline/__init__.py` | Re-exportar `ESPN_INJURIES_ENDPOINT`, `INJURIES_CACHE_TTL_SECONDS`, `EspnInjuriesClient`, `InjuryAwareSignalOrchestrator`, `InjuryStatus`, `LeagueInjuriesSnapshot`, `MockInjuriesClient`, `PlayerInjuryRecord`, `TeamInjuryReport`, `format_matchup_injury_context`, `normalize_injury_status`, `parse_espn_injuries_payload`, `parse_espn_summary_injuries_payload` y `resolve_nba_by_espn_team_id`. |
| `backend/web/runtime.py` | Instanciar `InjuryAwareSignalOrchestrator` tanto en `_build_mock_container` (inyectando `MockInjuriesClient`) como en `_build_live_container` (inyectando `EspnInjuriesClient` sobre `ResilientHttpClient` con `ESPN_NBA_BASE_URL` y `cache_store`). |
| `backend/web/app.py` | Registrar `GET /api/v1/leagues/{league_id}/injuries` (`response_model=LeagueInjuriesSnapshot`, query opcional `as_of_utc`, HTTP `404` liga desconocida, HTTP `422` `as_of_utc` naive/inválido, HTTP `200` fail-safe delegando en `active_container.orchestrator.get_league_injuries(...)` si es `InjuryAwareSignalOrchestrator`, o devolviendo snapshot `unavailable`/`degraded=True` en otro caso). |
| `backend/web/__init__.py` | Re-exportar `LeagueInjuriesSnapshot` en `__all__` si aplica para comodidad de importación (sin archivos `.py` adicionales). |
| `frontend/js/api_client.mjs` | Añadir método #13 `getLeagueInjuries(leagueId, asOfUtc = undefined)` (`GET /api/v1/leagues/{league_id}/injuries`). |
| `frontend/js/state.mjs` | Añadir `injuriesReport: null`, `injuriesByTeamId: Object.freeze({})`, acción `SET_INJURIES`, y purgar ambos en `SELECT_LEAGUE`. |
| `frontend/js/explainers.mjs` | Añadir `summarizeMatchupInjuries({ homeTeamId, awayTeamId, injuriesByTeamId, injuriesMeta })` y soporte opcional `options.injuriesByTeamId` / `options.injuriesMeta` en `renderSimpleSignalCards`: badge compacto de bajas en la tarjeta + sección **"Reporte oficial de lesiones (ESPN)"** (listas local/visitante escapadas con `escapeHtml`) dentro de `<details>` *"Mas informacion / ¿Por que?"*. Cero `<input>`/`<textarea>`/`<select>`. |
| `frontend/js/app.mjs` | Cargar `client.getLeagueInjuries(lid, asOf)` de forma no bloqueante en `refreshLeagueSlices()` (un fallo de lesiones no rompe el tablero), despachar `SET_INJURIES` y pasar `injuriesByTeamId` / `injuriesMeta` a `renderSimpleSignalCards`. |
| `frontend/styles.css` | Añadir estilos responsivos para badges de lesiones (`injury-badge`, `injury-badge-out`, `injury-badge-warn`, `injury-badge-ok`, `injury-badge-muted`) y listas de bajas dentro de `<details>`. Cero `style=`, cero `@import`, cero `http(s)://`. |
| `tests/fixtures/web/nba/injuries.json` | Fixture offline alineado con `reports.json` y `scheduled_games.json` (`NBA-T01`..`NBA-T06`, `updated_at_utc <= MOCK_CLOCK_UTC`): `nba-web-1` sano (`0` bajas → `APROBAR`), `nba-web-2` con `questionable` (`REVISION_MANUAL`), `nba-web-3` con `out`/`OFS` (`DESCARTAR`). |
| `tests/fixtures/pipeline/espn_injuries_sample.json` | Payload sintético fiel al real: equipos con `id` numérico sin `abbreviation` (`"12"` LAC, `"27"` WSH, `"28"` TOR), ausencia intencional de `"14"` (MIA), estados `Out`/`OUT`, `Out`/`OFS`, `Day-To-Day`/`DD`/`GTD`, `shortComment`, equipo desconocido `"99"`, y entrada futura para `E06`. |
| `tests/test_pipeline_espn_injuries.py` | **Nuevo:** pruebas `T01–T04` y casos borde `E01–E12` con `httpx.MockTransport` y `socket.socket` bloqueado. |
| `tests/test_pipeline_ingestion.py` | Extender verificación de unicidad en `T02` a las **6** columnas (incluyendo `espn_team_id`). |
| `tests/frontend/api_client.test.mjs`, `state_renderers.test.mjs`, `explainers.test.mjs` | Actualizar conteo a `13` endpoints, probar `SET_INJURIES` + purga en `SELECT_LEAGUE`, probar `summarizeMatchupInjuries`, badge compacto, `<details>`, XSS y retrocompatibilidad (`T05`, `E14–E15`). |
| `tests/test_web_e2e.py` | Añadir `GET /api/v1/leagues/nba/injuries` (`MOCK_MODE=true`), `euroleague` (`unsupported_league`), `404`/`422`, `MOCK_MODE=false` sin red (`degraded`/vacío), y pasar `injuriesByTeamId`/`injuriesMeta` en `_render_via_node` manteniendo `len(py_files) == 3` y `len(fe_files) == 10` (`T06–T07`, `E13`, `E16`). |

---

## 3. Trampas técnicas y mitigaciones exactas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| `/injuries` omite `abbreviation` y usa `"LA Clippers"` | Un lookup por tricode o nombre exacto fallaría | Enlazar exclusivamente por `espn_team_id` (`"1"`–`"30"`) vía `resolve_nba_by_espn_team_id` (`Q2`). |
| Equipos sanos ausentes (ej. Miami Heat `"14"`) | Podrían tratarse erróneamente como error | Tratar equipo ausente en snapshot fresco (`degraded=False, is_stale=False`) como `0` bajas (`E05`, `Q4`). |
| `as_of_utc` histórico (`> 2 h` respecto a `now_utc`) | Fuga temporal grave si consultara `/injuries` en vivo | Bloquear red si `abs(now_utc - as_of_utc) > 2 h`; solo caché `fetched_at_utc <= as_of_utc` o `degraded=True` (`E07`). |
| Caché *stale* o ESPN caída | Riesgo de `APROBAR` con bajas vencidas | No auto-inyectar contexto stale/degradado a Gemini (`Q5`, `E08`). |
| `AppContainer` congelado en `backend/api/dependencies.py` | Añadir campo rompería Spec 06 | Usar subclase `InjuryAwareSignalOrchestrator(SignalOrchestrator)` e `isinstance(...)` en `backend/web/app.py` (`Q1`). |
| Regla `len(py_files) == 3` en `backend/web/` y `len(fe_files) == 10` en `frontend/` | Fallaría `test_t08` | Todo el nuevo endpoint va en `backend/web/app.py` y los helpers UI en `frontend/js/explainers.mjs`. |
| Invariante `0` `<input>`/`<textarea>`/`<select>` en renderers | Rompería E2E | Solo `<span>`, `<div>`, `<details>`, `<summary>`, `<ul>`, `<li>`, todo escapado con `escapeHtml`. |
| `GeminiAuditRequest.news_text` (máx. `8 000` chars) y texto largo de `longComment` | Desbordamiento o costo de tokens | Usar `short_comment` truncado a `280` chars y acotar `format_matchup_injury_context` a `<= 2 500` chars. |

---

## 4. Estrategia de pruebas (`T01–T07`, `E01–E16`)

- **`T01`–`T04` (Python, `tests/test_pipeline_espn_injuries.py` + `test_pipeline_ingestion.py`):** catálogo de 30 `espn_team_id` únicos, parser `/injuries` y `/summary`, TTL `1200 s`, doble guardia `as_of_utc`, timeout/5xx/Hard Cap/JSON corrupto, `unsupported_league`, `InjuryAwareSignalOrchestrator` (fresco, sano, fusión manual, stale bloqueado, `math_passed=False` con 0 llamadas a Gemini).
- **`T05` (Node v26):** `api_client.mjs` (`13` endpoints), `state.mjs` (`SET_INJURIES` + purga en `SELECT_LEAGUE`), `explainers.mjs` (`summarizeMatchupInjuries`, badge, `<details>`, XSS, cero `<input>`).
- **`T06`–`T07` (`pytest` E2E offline + higiene):** `GET /api/v1/leagues/{id}/injuries` en mock/live/`unsupported_league`/`404`/`422`, render Node con datos reales del backend, `len(py_files) == 3`, `len(fe_files) == 10` y 13 checks del DoD.

---

## 5. Comandos obligatorios de verificación (DoD Spec 10 — 13 verificaciones)

1. `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-include-all --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend`
2. `.\.venv\Scripts\pytest.exe -v --cov=backend/pipeline --cov=backend/web --cov=backend/services --cov=backend/api --cov=backend/gemini --cov=backend/odds --cov=backend/modeling --cov=backend/adapters --cov=backend/leagues --cov=backend/core_math --cov-branch --cov-report=term-missing`
3–12. Validación individual de los 10 umbrales con `.\.venv\Scripts\coverage.exe report --include="backend/<pkg>/*" --fail-under=<min>` (`pipeline ≥ 90`, `web ≥ 85`, `services ≥ 90`, `api ≥ 90`, `gemini ≥ 85`, `odds ≥ 85`, `modeling ≥ 90`, `adapters ≥ 85`, `leagues ≥ 90`, `core_math ≥ 95`).
13. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api backend/web backend/pipeline`
