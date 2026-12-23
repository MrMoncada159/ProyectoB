# PLAN 12 — Auto-liquidación, Cuotas de Cierre (CLV) y Rutina Diaria (`12-auto-settle-clv`)

| Campo | Valor |
|---|---|
| ID | `12-auto-settle-clv-plan` |
| Spec asociada | `specs/12-auto-settle-clv.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0015` (Aceptada) |
| Estado | 🟢 APROBADO |
| Fecha | `2026-12-23` |
| Cobertura exigida | `≥ 90 %` líneas y ramas en `backend/pipeline/`; `≥ 85 %` en `backend/web/`; `≥ 80 %` líneas, ramas y funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`; regresión intacta en los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes |

> **Regla SDD:** Ningún archivo de código, fixture, HTML, CSS ni test en `backend/`, `frontend/` o `tests/` se crea o edita hasta recibir `APROBADO PLAN 12` y `APROBADAS TASKS 12`.

---

## 1. Cero dependencias nuevas e inmutabilidad estricta

- **Cero cambios** en `pyproject.toml`, `.env.example`, `configs/leagues/*.yaml`, esquema SQLite ni en los 8 paquetes cerrados de Specs `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`).
- `backend/web/` mantiene exactamente **`3` archivos `.py`** (`__init__.py`, `app.py`, `runtime.py`).
- `frontend/` mantiene exactamente **`10` archivos** (`index.html`, `styles.css` y `8` `.mjs` en `frontend/js/`).
- Se reutilizan al 100 % `PaperTradingRepository` (`list_signals`, `settle_signal`, `build_metrics_report`), `settle_signal_outcome`, `consensus_line_from_selection`, `selection_line_from_consensus`, `compute_clv_pct`, `TheOddsApiClient`, `match_odds_events_to_games`, `snapshots_from_matched_game`, `OddsSnapshotRepository` (`save_snapshots`, `capture_closing_line`, `get_closing_line`, `list_snapshots`) y `CLOSING_WINDOW = 30 min`.

---

## 2. Arquitectura exacta de cambios archivo por archivo

| Archivo | Cambios exactos |
|---|---|
| `backend/pipeline/db_queries.py` | Añadir `get_games_by_ids(*, db_path: Path, league_id: LeagueId, game_ids: Sequence[str]) -> dict[str, GameRecord]` estrictamente aislada por `league_id`, manejando `not db_path.is_file()`, tabla `games` ausente y `game_ids` vacío. |
| `backend/pipeline/contracts.py` | Añadir contratos `STRICT`: `SignalSettlementItem`, `AutoSettleReport`, `LineMovementDirection(StrEnum)`, `SignalLineMovement`, `LeagueLineMovementsResponse`, `ClosingOddsCaptureReport`, `GoLiveProgressSummary` y `DailySyncReport`. |
| `backend/pipeline/settlement_sync.py` | **Nuevo módulo:** `auto_settle_league_signals(*, db_path, league_id, as_of_utc, include_all_verdicts=False, dry_run=False, redactor=None) -> AutoSettleReport`. Paginación completa `limit=200` sobre `SignalStatus.OPEN` (`verdict=APROBAR` salvo `include_all_verdicts=True`), cruce con `get_games_by_ids`, clasificación determinista (`skipped_missing_game`, `skipped_not_final`, `skipped_cancelled_or_postponed` con warning, `skipped_invalid_or_causal` ante empate/score nulo/pre-tipoff), vista previa read-only en `dry_run=True` y liquidación oficial vía `PaperTradingRepository.settle_signal(..., odds_repo=odds_repo)` manejando `SignalAlreadySettledError` como `already_settled`. |
| `backend/pipeline/closing_odds.py` | **Nuevo módulo:** `compute_line_move_favorable_pts(market, selection, line_taken, closing_selection_line)`, `classify_line_movement(delta)`, `compute_league_line_movements(*, db_path, league_id, as_of_utc, include_all_verdicts=True, sharp_bookmakers=DEFAULT_SHARP_BOOKMAKERS) -> LeagueLineMovementsResponse` (100 % read-only causal `< min(tipoff_utc, as_of_utc)`, priorizando sharp dentro de `[tipoff - 30 min, tipoff)`, `clv_pct = None` si cambió la línea principal), y `capture_closing_odds_for_league(*, env_settings, league_config, as_of_utc, window_minutes=30, include_all_verdicts=False, from_cache_only=False, force_refresh=False, transport=None, clock_fn=utc_now, redactor=None) -> ClosingOddsCaptureReport` (Fase 1 pre-tipoff máx. `1` llamada HTTP a `TheOddsApiClient.fetch_league_odds` con bloqueo en `MOCK_MODE=true` sin `--from-cache-only`, emparejamiento determinista `match_odds_events_to_games` + `snapshots_from_matched_game` + `odds_repo.save_snapshots`; Fase 2 post-tipoff `0` HTTP congelando `is_closing = 1` vía `odds_repo.capture_closing_line`). |
| `backend/pipeline/daily_sync.py` | **Nuevo módulo:** `run_daily_sync(*, env_settings, league_config, season, history_days=3, schedule_days=2, max_calls=40, include_all_verdicts=False, from_cache_only=False, capture_closing=False, transport=None, clock_fn=utc_now, redactor=None) -> DailySyncReport`. Ejecuta en orden `(a) ingest-history`, `(b) auto_settle_league_signals` (siempre aunque `(a)` quede parcial o falle upstream), `(c) ingest-schedule`, `(d)` opcional `capture_closing_odds_for_league` solo si `capture_closing=True`, y `(e) paper_repo.build_metrics_report(...)` → `GoLiveProgressSummary`. |
| `backend/pipeline/cli.py` | Añadir subcomandos `settle-signals`, `capture-closing-odds` y `daily-sync`, formateadores de texto legible + `--json`, códigos de salida deterministas (`0` OK, `2` parcial/Hard Cap, `3` upstream crítico sin caché, `1` validación/`MOCK_MODE`) y redacción estricta de `ODDS_API_KEY`. |
| `backend/pipeline/__init__.py` | Re-exportar `AutoSettleReport`, `ClosingOddsCaptureReport`, `DailySyncReport`, `GoLiveProgressSummary`, `LeagueLineMovementsResponse`, `LineMovementDirection`, `SignalLineMovement`, `SignalSettlementItem`, `auto_settle_league_signals`, `capture_closing_odds_for_league`, `classify_line_movement`, `compute_league_line_movements`, `compute_line_move_favorable_pts`, `get_games_by_ids` y `run_daily_sync`. |
| `backend/web/app.py` | Registrar `GET /api/v1/leagues/{league_id}/line-movements` (`response_model=LeagueLineMovementsResponse`, query opcional `as_of_utc`, HTTP `404`/`422`/`200`, `0` llamadas externas, delegando en `compute_league_line_movements` usando `active_container.paper_repo.db_path`, manteniendo `len(py_files) == 3`). |
| `backend/web/__init__.py` | Re-exportar `LeagueLineMovementsResponse` si resulta útil sin añadir archivos `.py`. |
| `frontend/js/api_client.mjs` | Añadir método #14 `getLeagueLineMovements(leagueId, asOfUtc = undefined)` (`GET /api/v1/leagues/{league_id}/line-movements`). |
| `frontend/js/state.mjs` | Añadir `lineMovementsBySignalId: Object.freeze({})`, acción `SET_LINE_MOVEMENTS` y purga en `SELECT_LEAGUE`. |
| `frontend/js/renderers.mjs` | Aceptar `options.lineMovementsBySignalId` en `renderSignalsHistory` para enriquecer la columna `CLV%` con `linea_tomada -> linea_cierre (±pts)` (escape XSS estricto, retrocompatible si se omite `options`). |
| `frontend/js/explainers.mjs` | Añadir helper puro `formatLineMovementSummary(movement, market)` y soporte opcional `options.lineMovementsBySignalId` en `renderSimpleSignalCards` dentro de `<details>` *"Mas informacion / ¿Por que?"* (cero `<input>`/`<textarea>`/`<select>`). |
| `frontend/js/app.mjs` | Cargar `client.getLeagueLineMovements(lid, asOf)` de forma no bloqueante en `refreshLeagueSlices()`, despachar `SET_LINE_MOVEMENTS` y pasar `lineMovementsBySignalId` a `renderSignalsHistory` y `renderSimpleSignalCards`. |
| `frontend/styles.css` | Añadir estilos compactos `lm-badge`, `lm-badge-fav`, `lm-badge-unfav`, `lm-badge-flat` (cero `style=`, cero `@import`, cero CDN). |
| `tests/test_pipeline_settlement_clv.py` | **Nuevo:** pruebas `T01–T06` y casos borde `E01–E16` con `httpx.MockTransport` y `socket.socket` bloqueado. |
| `tests/frontend/api_client.test.mjs`, `state_renderers.test.mjs`, `explainers.test.mjs` | Actualizar conteo a `14` endpoints (`17` llamadas en test), probar `SET_LINE_MOVEMENTS` + purga en `SELECT_LEAGUE`, probar `formatLineMovementSummary` (4 selecciones + `unavailable`), escape XSS y retrocompatibilidad. |
| `tests/test_web_e2e.py` | Probar `GET /api/v1/leagues/{id}/line-movements` (`200`/`404`/`422`, `0` red) y mantener `len(py_files) == 3` y `len(fe_files) == 10` (`T07`). |

---

## 3. Trampas técnicas y mitigaciones exactas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| `PaperTradingRepository.list_signals` tiene `limit=200` por defecto | Si hay `> 200` señales abiertas se truncarían silenciosamente | Bucle de paginación `offset += len(batch)` hasta `len(batch) < 200` (`E06`). |
| Signo opuesto de movimiento de línea entre `SPREAD` (`HOME`/`AWAY`), `TOTAL OVER` y `TOTAL UNDER` | Invertir favorable vs desfavorable | Reutilizar la convención exacta `_internal_c` de Spec 06: `c(taken) - c(closing)` (`SPREAD`: `line_taken - closing`; `OVER`: `closing - line_taken`; `UNDER`: `line_taken - closing`) (`T04`, `E11–E13`). |
| Cambio de línea principal (`-4.5 -> -6.0`) sin cuota de cierre en `-4.5` | Fabricar un `CLV%` engañoso | Mantener `clv_pct = None` y reportar fielmente `line_taken`, `closing_line`, `line_move_favorable_pts` y `direction` (`Q3`, `E11`). |
| Diferencia entre `CLOSING_WINDOW = 30 min` y `cache_ttl_seconds = 900 s` | Evitar llamadas duplicadas o no refrescar dentro de la ventana | Saltar HTTP si todos los juegos en ventana ya tienen snapshot con `fetched_at_utc >= max(tipoff_utc - CLOSING_WINDOW, now_utc - timedelta(seconds=cache_ttl_seconds))`, salvo `force_refresh=True`. |
| `paper_trading_signals` aún no existe en una BD SQLite nueva | `GET /line-movements` o `settle-signals` podrían fallar con `OperationalError` | En `db_queries.py` / `closing_odds.py` / `settlement_sync.py` instanciar `PaperTradingRepository` / `OddsSnapshotRepository` o chequear `_table_exists` para devolver reportes vacíos seguros (`0` filas). |
| `backend/web/` (`len(py_files) == 3`) y `frontend/` (`len(fe_files) == 10`) | Romper `test_t08` de Spec 07/09 | Todo endpoint nuevo vive en `backend/web/app.py` y los helpers UI en `renderers.mjs` / `explainers.mjs`. |
| Invariante `0` `<input>`/`<textarea>`/`<select>` en renderers | Romper E2E | Solo `<span>`, `<small>`, texto escapado con `escapeHtml`. |

---

## 4. Estrategia de pruebas (`T01–T07`, `E01–E16`)

- **`tests/test_pipeline_settlement_clv.py`:** `T01` (5 estados `WIN`/`HALF_WIN`/`PUSH`/`HALF_LOSS`/`LOSS` incluyendo cuartos `.25`/`.75`, paginación `> 200`, `--dry-run`, `--all-verdicts`, omisión de `SCHEDULED`/`POSTPONED`/`CANCELLED`/empates/pre-tipoff e idempotencia), `T02` (integración `closing_odds` → `clv_pct` exacto), `T03` (máx. `1` llamada HTTP en ventana, `0` fuera de ventana o con snapshot reciente, `MOCK_MODE=true`, Hard Cap, exclusión de snapshots post-tipoff y redacción de `ODDS_API_KEY`), `T04` (signo exacto y `clv_pct=None` para `SPREAD HOME/AWAY` y `TOTAL OVER/UNDER`), `T05` (`daily-sync` orden `(history → settle → schedule → go-live)`, progreso `N / 200`, degradación parcial `exit code 2` sin abortar liquidación, y `0` llamadas a `The Odds API` sin `--capture-closing`), `T06` (CLI texto y `--json` estricto).
- **Node v26 + `tests/test_web_e2e.py` (`T07`):** método #14 `getLeagueLineMovements`, `SET_LINE_MOVEMENTS` + purga por liga, `formatLineMovementSummary`, XSS, endpoint `GET /api/v1/leagues/{id}/line-movements` (`200`/`404`/`422`, `0` red), `len(py_files) == 3` y `len(fe_files) == 10`.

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
