# PLAN 04 — Odds Client, De-vigging, Matching & Closing Line Snapshots (`backend/odds/`)

| Campo | Valor |
|---|---|
| ID | `04-odds-client-plan` |
| Spec asociada | `specs/04-odds-client.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0006` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-21) |
| Fecha | 2026-12-21 |
| Cobertura exigida | ≥ 85 % líneas **y** ramas en `backend/odds/` (≥ 95 % `core_math`, ≥ 90 % `leagues`, ≥ 85 % `adapters`, ≥ 90 % `modeling`) |

> **Regla SDD:** Ningún archivo en `backend/odds/` ni `tests/` se crea o modifica hasta recibir `APROBADO PLAN 04` y `APROBADAS TASKS 04`.

---

## 1. Entorno, dependencias y reutilización

1. **Cero dependencias nuevas y cero cambios en archivos de Specs 01–03b:**
   - No se modifica `pyproject.toml`, `.env.example`, `configs/leagues/*.yaml`, `backend/core_math/`, `backend/leagues/`, `backend/adapters/` ni `backend/modeling/`.
   - `ODDS_API_KEY`, `DAILY_ODDS_API_LIMIT=50` y `ExternalProvider.ODDS_API` ya están soportados en `backend/adapters/env_settings.py`.
2. **Reutilización estricta:**
   - Red, caché, presupuesto y redacción: `ResilientHttpClient`, `HttpClientConfig`, `RawHttpResult`, `SQLiteCacheStore`, `connect_sqlite`, `SecretRedactor`, `SecretRedactingFilter`, `EnvSettings`, `ExternalProvider.ODDS_API`, `validate_as_of_utc`, `format_utc_iso`, `parse_utc_iso`, `parse_upstream_utc`, `utc_now`.
   - De-vigging y contratos base: `devig`, `DevigInput`, `DevigMethod`, `DevigResult`, `DecimalOdds`, `Probability`, `MarketType`, `Selection`, `STRICT`, `OVERROUND_TOL`, `LINE_TOL`.
   - Configuración multi-liga: `LeagueConfig` (`odds_api_sport_key`, `cache_ttl_seconds`), `LeagueId`.

---

## 2. Arquitectura modular (`backend/odds/` y `tests/`)

| Archivo | Responsabilidad exacta |
|---|---|
| `backend/odds/exceptions.py` | `OddsError` (base) y `OddsValidationError(OddsError)` con docstrings únicamente (**cero `pass`**), más re-exportación explícita de `DataLeakageError`, `InvalidAsOfUtcError`, `LeagueIsolationError`, `DailyHardCapExceededError`, `ExternalAPIError`, `SecretConfigurationError`, `FixtureLoadError` y `AdapterValidationError` desde `backend.adapters.exceptions`. |
| `backend/odds/contracts.py` | Constantes (`THE_ODDS_API_BASE_URL`, `DEFAULT_ODDS_REGIONS`, `DEFAULT_SHARP_BOOKMAKERS`, `DEFAULT_MAX_TIPOFF_DIFF`, `CLOSING_WINDOW`), enums (`OddsApiMarketKey`, `OddsWarningCode`, `ReferenceSource`), contratos `STRICT` (`OddsWarning`, `OddsResult[T]`, `BookmakerMarketQuote`, `BestSideOffer`, `MarketConsensus`, `NormalizedOddsEvent`, `MatchedGameOdds`, `MatchBatchResult`, `OddsSnapshotRecord`, `ClosingLineSnapshot`) con validadores de dominio, y protocolo `OddsClient`. |
| `backend/odds/normalizer.py` | `normalize_league_odds_payload(...)` (JSON lista de `/odds`) y `normalize_event_odds_payload(...)` (JSON objeto de `/events/{id}/odds`): verificación de `sport_key`, parseo UTC de `commence_time` y `bookmaker_last_update_utc`, agrupación exacta de pares `(HOME, AWAY)` con `point_home == -point_away` y `(OVER, UNDER)` con igual `point`, normalización de `-0.0` → `0.0` y múltiplos exactos de `0.25`, descarte individual ante cuotas `<= 1.0`/`NaN`/lados incompletos/`overround < 1.0 - 1e-12`, delegación exclusiva en `backend.core_math.devig`, construcción de `MarketConsensus` (*sharp* prioritario vs consenso con `SHARP_BOOKMAKER_UNAVAILABLE` + `best_side_a/b`), y sanitización de `raw_market_json` vía `SecretRedactor`. |
| `backend/odds/client.py` | `TheOddsApiClient` sobre `ResilientHttpClient`: instala `SecretRedactingFilter` en `"backend.odds"`, ejecuta `GET /v4/sports/{sport_key}/odds` (`spreads,totals`) y `GET /v4/sports/{sport_key}/events/{odds_event_id}/odds` (`alternate_spreads,alternate_totals`) pasando `apiKey` únicamente en `params`, convierte `RawHttpResult.warning_items` a `OddsWarning`, y delega el parseo en `normalizer.py`. |
| `backend/odds/mock_client.py` | `MockOddsClient` determinista leyendo `tests/fixtures/odds/<league_id>/{odds.json,alternate_odds.json}` y pasando el JSON por el mismo `normalizer.py` (emite `OddsWarningCode.MOCK_MODE_ACTIVE`; valida que `odds_event_id` exista en `alternate_odds.json` o lanza `FixtureLoadError`) + fábrica estricta `build_odds_client(...)` que lanza `SecretConfigurationError` si `mock_mode=False` y falta `ODDS_API_KEY` (**cero fallback silencioso a mock**). |
| `backend/odds/matcher.py` | `DEFAULT_TEAM_ALIASES` (`MappingProxyType` inmutable aislado por `LeagueId`), `normalize_team_name(name, league_id, aliases=None)` (Unicode `NFKD` sin diacríticos, minúsculas, limpieza de puntuación y alias explícito) y `match_odds_events_to_games(...)`: cerrojo `LeagueIsolationError`, ventana `|commence_time - tipoff_utc| <= max_tipoff_diff`, orden estricto Home/Away, descarte `1→N` y `N→1` (`AMBIGUOUS_GAME_MATCH`) y registro de no emparejados (`UNMATCHED_ODDS_EVENT`). |
| `backend/odds/repository.py` | `OddsSnapshotRepository` sobre `connect_sqlite`: esquema SQLite `odds_snapshots` + 2 índices, `snapshots_from_matched_game(matched)` (genera `tuple[OddsSnapshotRecord, ...]`), `save_snapshots(league_id, snapshots)` (`LeagueIsolationError`, `BEGIN IMMEDIATE`, `INSERT OR IGNORE` append-only), `list_snapshots`, `get_latest_market_snapshots`, `get_snapshot_by_id` (doble cerrojo SQL `<` + Python `DataLeakageError`), `capture_closing_line` (`as_of_utc >= tipoff_utc`, ventana `[tipoff_utc - 30 min, tipoff_utc)`, prioridad *sharp* vs consenso, congelación idempotente `is_closing = 1`), y `get_closing_line`. |
| `backend/odds/__init__.py` | Re-exportación explícita vía `__all__`. |
| `tests/fixtures/odds/{nba,euroleague,ncaab}/` | `odds.json` y `alternate_odds.json` en formato exacto The Odds API v4 (Pinnacle + casas blandas, líneas medias, enteras, cuartos y alternativas; nombres alineados con `tests/fixtures/stats/` y casos con diacríticos/alias). |
| `tests/test_odds_client.py` | Suite completa con `socket.socket` bloqueado: `T01–T08`, `E01–E24` y ramas defensivas. |

---

## 3. Reglas exactas de detalle y trampas técnicas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| `apiKey` en The Odds API v4 | Quedar expuesto en `cache_key`, `http_response_cache`, logs o trazas `httpx` | Pasar `apiKey` exclusivamente dentro del dict `params` (jamás interpolado en la URL `endpoint`), confiar en `ResilientHttpClient._sanitize_params` (que filtra `(?i)^api[_-]?key$`), pasar `SecretRedactor` al normalizador para sanitizar `raw_market_json` e instalar `SecretRedactingFilter` en `"backend.odds"`. |
| Normalización de línea `-0.0` y flotantes | En `spreads` (`0.0` vs `-0.0`) o ruido de punto flotante (`-4.500000000000001`), el agrupamiento por clave de línea y el `UNIQUE` en SQLite fallarían | Normalizar toda línea válida con `q = round(4.0 * raw) / 4.0; line = 0.0 if q == 0.0 else q` antes de agrupar o persistir. |
| Enteros JSON (`2`, `-4`) bajo Pydantic `STRICT` | `bool` es subclase de `int` en Python; un `True`/`False` en JSON podría pasar `isinstance(v, (int, float))` | Validar explícitamente `isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)` y convertir a `float(v)`. |
| Cierre `CONSENSUS` cuando falta casa *sharp* en `CLOSING_WINDOW` | Ambigüedad sobre qué valores poblar en `ClosingLineSnapshot` cuando no existe Pinnacle en los últimos 30 min | Tomar el último snapshot por `bookmaker_key` dentro de `[tipoff_utc - 30 min, tipoff_utc)`: `closing_fair_prob_a/b` = media aritmética normalizada de `fair_prob_a/b`, `closing_fair_odds_a/b = 1.0 / closing_fair_prob_a/b`, `closing_odds_a/b` = media aritmética de `side_a_odds/side_b_odds` de esas casas, `captured_at_utc = max(fetched_at_utc)`, `bookmaker_last_update_utc = max(bookmaker_last_update_utc)`, adjuntando `OddsWarningCode.SHARP_BOOKMAKER_UNAVAILABLE`. |
| Congelación idempotente de `is_closing = 1` | Una segunda llamada a `capture_closing_line` tras llegar nuevos snapshots podría mutar un cierre ya registrado | Si ya existen filas con `is_closing = 1` para `(league_id, game_id, market, is_alternate, line)`, reconstruir y devolver directamente el `ClosingLineSnapshot` desde esas filas congeladas sin ejecutar `UPDATE`. |
| Re-lectura en `OddsSnapshotRepository` con ambos timestamps | Un snapshot con `fetched_at_utc < as_of_utc` pero `bookmaker_last_update_utc >= as_of_utc` (o viceversa) violaría causalidad | Aplicar en SQL `fetched_at_utc < ? AND bookmaker_last_update_utc < ?` y re-verificar ambas condiciones en Python lanzando `DataLeakageError` (también en `get_snapshot_by_id`). |
| Escáner estático `T08` | Duplicar `httpx.Client`, importar `scipy` o usar `difflib`/`pass` en `backend/odds/` | Importar `httpx` únicamente para anotación de `httpx.BaseTransport | None` en `mock_client.py` (cero `httpx.Client`/`httpx.get`), delegar de-vigging en `backend.core_math.devig` y usar solo docstrings en excepciones. |

---

## 4. Estrategia de pruebas (`tests/test_odds_client.py`)

- Fixture `autouse` bloqueando `socket.socket` (costo \$0).
- **Escenarios `T01–T08`:**
  - `T01`: e2e `MOCK_MODE=true` para `nba`, `euroleague`, `ncaab` (estándar + alternativas), emparejamiento contra `tests/fixtures/stats/`, persistencia en `odds_snapshots` y lectura con `as_of_utc`.
  - `T02`: `TheOddsApiClient` sobre `httpx.MockTransport` (`/odds` y `/events/{id}/odds`), caché SQLite (`fetched_at_utc`, `ttl_seconds = cfg.cache_ttl_seconds`) y `api_usage_log`.
  - `T03`: exactitud de `devig` (`POWER` y `PROPORTIONAL`) contra `backend.core_math.devig`, suma `1.0 ± 1e-12`, referencia *sharp* (Pinnacle) vs consenso y `best_side_a`/`best_side_b`.
  - `T04`: captura e inmutabilidad de `closing_odds` en `[tipoff_utc - 30 min, tipoff_utc)`, exclusión de cuotas *in-play* (`>= tipoff_utc`) y rechazo `DataLeakageError` con `as_of_utc < tipoff_utc`.
  - `T05`: auditoría exacta de Hard Cap de `50` llamadas/día UTC (llamada nº 51 bloqueada con `0` llamadas HTTP adicionales).
  - `T06`: resiliencia ante `429`/`503`, backoff exponencial, conteo en `api_usage_log` y degradación limpia a caché *stale*.
  - `T07`: emparejamiento determinista multi-liga con diacríticos Euroliga (`Fenerbahçe`, `Žalgiris`), alias NBA/NCAAB y rechazo de nombres similares sin alias en NCAAB.
  - `T08`: escáner estático AST + texto en `backend/odds/**/*.py`.
- **Casos borde `E01–E24` y ramas defensivas:** cobertura explícita de cada fila de Spec 04 §8 más ramas defensivas de validadores Pydantic, `get_latest_market_snapshots`, `get_closing_line`, sobres JSON raíz inválidos (`AdapterValidationError`), mercados ignorados (`h2h`) y desempates deterministas de `BestSideOffer` para superar ≥ 85 % en líneas y ramas.

---

## 5. Comandos obligatorios de verificación (DoD Spec 04)

```powershell
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\pytest.exe --cov=backend/odds --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95
.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds
```

La Spec 04 solo pasará a `[x] Completada` en `specs/ROADMAP.md` cuando los 7 comandos terminen con código `0` y sus salidas reales queden reportadas.

---

## 6. Kill Switch
Si cualquier test falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Specs 01, 02, 03, 03b o 04, se **DETIENE** la ejecución de inmediato y se solicita aprobación al usuario antes de continuar.
