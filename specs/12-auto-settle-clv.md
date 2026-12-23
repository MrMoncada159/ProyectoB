# Especificación 12 — Auto-liquidación de Paper Trading, Cuotas de Cierre (CLV) y Rutina Diaria (`12-auto-settle-clv`)

| Campo | Valor |
| --- | --- |
| **ID** | `12-auto-settle-clv` |
| **Versión** | `v1.1.0` |
| **Estado** | 🟢 APROBADA (2026-12-23) |
| **Fecha** | `2026-12-23` |
| **Constitución** | `§0` (Reglas Absolutas), `§1` (Separación Matemática vs. Cualitativa), `§2` (Anti-Leakage `as_of_utc`, Paper Trading Append-Only, CLV y Go-Live Gate), `§4` (Gobernanza SDD y Calidad) |
| **Dependencias** | `Spec 01 (core-math)`, `Spec 02 (league-schemas)`, `Spec 03 (stats-adapters)`, `Spec 04 (odds-client)`, `Spec 06 (paper-trading)`, `Spec 07 (frontend-ui)`, `Spec 08 (live-pipeline)`, `Spec 08b (espn-ingestor)`, `Spec 09 (intuitive-ui)` |
| **ADR** | `ADR-0015` (Aceptada) |
| **Ámbito previsto (tras aprobar Plan/Tasks)** | `backend/pipeline/` (`settlement_sync.py`, `closing_odds.py`, `daily_sync.py`, `db_queries.py`, `contracts.py`, `cli.py`, `__init__.py`), `backend/web/app.py` (`len(py_files) == 3`) y `frontend/js/` + `frontend/styles.css` (`len(fe_files) == 10`) según `Q5 = Opción A`. **Cero cambios** en Specs cerradas `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`), **cero cambios** en el esquema SQLite y **cero dependencias nuevas**. |

---

## §1. Objetivo y Motivación Operativa

Cerrar el ciclo operativo diario de **Paper Trading** en `MOCK_MODE=false` para avanzar de forma automática, auditable e idempotente hacia las **`200` señales aprobadas liquidadas** del **Go-Live Gate** (`CLV medio > 0`, `Log-Loss modelo < Log-Loss mercado de-vigged` y calibración revisada), eliminando la liquidación manual partido por partido y capturando cuotas de cierre pre-tipoff sin exceder el Hard Cap diario de `The Odds API` (`DAILY_ODDS_API_LIMIT=15`).

**Reutilización al 100 % de primitivas ya verificadas (cero código duplicado):**
- **Spec 06 (`backend/services/`):**
  - `PaperTradingRepository.list_signals(..., status=SignalStatus.OPEN)` y `settle_signal(..., odds_repo=odds_repo)` (con triggers SQLite que protegen la inmutabilidad del snapshot histórico).
  - `settle_signal_outcome`, `consensus_line_from_selection`, `selection_line_from_consensus`, `compute_clv_pct` y `compute_league_metrics_report`.
- **Spec 04 (`backend/odds/`):**
  - `TheOddsApiClient.fetch_league_odds`, `match_odds_events_to_games`, `snapshots_from_matched_game`, `OddsSnapshotRepository.save_snapshots` / `capture_closing_line` / `get_closing_line` / `list_snapshots` y `CLOSING_WINDOW = 30 min`.
- **Spec 08 / 08b (`backend/pipeline/`):**
  - `EspnStatsIngestor` (`auto -> espn` para NBA), `ResilientHttpClient`, `SQLiteCacheStore`, `SecretRedactor` y `db_queries.py`.

---

## §2. Alcance

1. **Auto-liquidación idempotente (`python -m backend.pipeline settle-signals`):**
   - Cruce determinista de señales abiertas (`SignalStatus.OPEN`) en `paper_trading_signals` contra partidos `FINAL` en `games` por `(league_id, game_id)`.
   - Paginación completa (sin truncar en `200` señales), modo `--dry-run`, filtro por veredicto (`APROBAR` por defecto, `--all-verdicts` opcional) y liquidación oficial de 5 estados (`WIN`, `HALF_WIN`, `PUSH`, `HALF_LOSS`, `LOSS`) reutilizando `PaperTradingRepository.settle_signal(..., odds_repo=odds_repo)`.
2. **Captura de cuotas de cierre y movimiento de línea (`python -m backend.pipeline capture-closing-odds`):**
   - **Fase 1 (pre-tipoff):** si hay señales abiertas dentro de `(now_utc, now_utc + window]` (defecto `window = 30 min`), realiza **como máximo `1` llamada HTTP por liga** a `The Odds API` (respetando Hard Cap diario, caché SQLite y `MOCK_MODE`).
   - **Fase 2 (post-tipoff, `0` HTTP):** congela `is_closing = 1` en `[tipoff_utc - 30 min, tipoff_utc)` mediante `odds_repo.capture_closing_line(...)`.
   - Cálculo exacto de movimiento de línea (`line_taken -> closing_line`, `line_move_favorable_pts`, dirección) y `CLV%` sin inventar cuotas sintéticas.
3. **Rutina diaria unificada (`python -m backend.pipeline daily-sync`):**
   - Ejecución secuencial segura: `(a)` `ingest-history` incremental (`--history-days 3`) → `(b)` `settle-signals` automático → `(c)` `ingest-schedule` (`--schedule-days 2`) → `(d)` resumen del progreso hacia el **Go-Live Gate** (`N / 200`, `CLV`, `Log-Loss`, `Yield`, `Drawdown`, `blocking_reasons`).
4. **Evaluación opcional de exposición en UI / API (`§7`, decidida en `Q5`):**
   - Endpoint aditivo read-only `GET /api/v1/leagues/{league_id}/line-movements` en `backend/web/app.py` (`len(py_files) == 3`) + visualización de movimiento de línea en Panel Avanzado y `<details>` de Modo Simple (`len(fe_files) == 10`).

---

## §3. No-Alcance

- **Cero modificaciones** a los paquetes cerrados de Specs `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`).
- **Cero migraciones o cambios de esquema** en SQLite (`games`, `team_box_scores`, `odds_snapshots`, `paper_trading_signals`).
- **Cero dependencias nuevas** en `pyproject.toml`.
- **Cero ejecución automática de apuestas reales** ni alteración retroactiva de snapshots históricos de señales.
- **Cero fabricación/interpolación de `closing_fair_odds`** cuando la línea principal se movió y no existe snapshot exacto de cierre para la línea tomada.
- **Cero cron/scheduler embebido dentro de `uvicorn`** (la ejecución es explícita por CLI o programable externamente por el usuario).

---

## §4. Auto-liquidación Idempotente (`settle-signals`)

Módulo nuevo: `backend/pipeline/settlement_sync.py`.  
Consulta read-only nueva en `backend/pipeline/db_queries.py`: `get_games_by_ids(db_path, league_id, game_ids)` estrictamente aislada por `league_id`.

### 4.1 Algoritmo determinista

1. Validar `as_of_utc` tz-aware UTC (por defecto `clock_fn()`).
2. Leer **todas** las señales abiertas de `league_id` paginando `paper_repo.list_signals(league_id=league_id, as_of_utc=as_of_utc, status=SignalStatus.OPEN, verdict=verdict_filter, limit=200, offset=offset)` hasta recibir menos de `200` filas.
   - `verdict_filter = SignalVerdict.APROBAR` por defecto, o `None` cuando se pasa `--all-verdicts` (`Q1`).
3. Cargar en bloque los `GameRecord` correspondientes mediante `get_games_by_ids(...)` (aislado por `league_id`).
4. Clasificar cada señal abierta de forma determinista:
   - Partido ausente en `games` → omitir (`skipped_missing_game`).
   - `game.status` igual a `SCHEDULED` (o cualquier estado en curso no finalizado) → omitir (`skipped_not_final`).
   - `game.status` en (`POSTPONED`, `CANCELLED`) → omitir (`skipped_cancelled_or_postponed`) con advertencia explícita para revisión humana; jamás liquidar partidos cancelados/pospuestos.
   - `game.status is GameStatus.FINAL` pero `home_score is None`, `away_score is None` o `home_score == away_score` → omitir (`skipped_invalid_or_causal`) con advertencia explícita.
   - `as_of_utc < game.tipoff_utc` → omitir (`skipped_invalid_or_causal`, respeta la guardia temporal de Spec 06).
   - `game.status is GameStatus.FINAL` válido y `as_of_utc >= game.tipoff_utc`:
     - **`dry_run=True`:** calcular vista previa usando `settle_signal_outcome(...)` y lectura read-only de `odds_repo.get_closing_line(...)` sin escribir nada en SQLite (`settled_count = 0`, `would_settle_count += 1`).
     - **`dry_run=False`:** invocar `paper_repo.settle_signal(league_id=league_id, signal_id=sig.signal_id, home_score=game.home_score, away_score=game.away_score, settled_at_utc=as_of_utc, odds_repo=odds_repo)`.
       - Si una corrida concurrente/repetida lanza `SignalAlreadySettledError`, incrementar `already_settled` y continuar limpiamente (**idempotencia garantizada**).
       - Si `sig.clv_pct is not None` tras liquidar, incrementar `clv_captured_count`.

### 4.2 Contratos `STRICT` (`backend/pipeline/contracts.py`)

- `SignalSettlementItem`: `signal_id`, `game_id`, `market`, `selection`, `line`, `action` (`"settled" | "would_settle" | "already_settled" | "skipped"`), `reason`, `outcome: SettlementOutcome | None`, `pnl_units: float | None`, `clv_pct: float | None`.
- `AutoSettleReport`: `league_id`, `as_of_utc`, `dry_run`, `include_all_verdicts`, `open_inspected`, `settled_count`, `would_settle_count`, `already_settled`, `skipped_not_final`, `skipped_cancelled_or_postponed`, `skipped_missing_game`, `skipped_invalid_or_causal`, `clv_captured_count`, `items: tuple[SignalSettlementItem, ...]`, `warnings: tuple[str, ...]`.

### 4.3 Subcomando CLI

```text
python -m backend.pipeline settle-signals \
  --league nba [--as-of-utc ...] [--all-verdicts] [--dry-run] [--db ...] [--json]
```

---

## §5. Captura de Cuotas de Cierre y Movimiento de Línea (`capture-closing-odds`)

Módulo nuevo: `backend/pipeline/closing_odds.py`.

### 5.1 Flujo en 2 fases

**Fase 1 — Captura pre-tipoff (`0 < tipoff_utc - now_utc <= window`, defecto `CLOSING_WINDOW = 30 min`, `--window-minutes` en `[5, 120]`):**
1. Filtrar los `game_id` distintos de señales abiertas (`SignalStatus.OPEN`, respetando `--all-verdicts`) cuyo `tipoff_utc` está en `(now_utc, now_utc + window]`.
2. Si `games_in_window == 0` → **`0` llamadas HTTP**, continuar directamente a Fase 2.
3. Si todos los partidos en ventana ya tienen snapshots recientes en `odds_snapshots` con `fetched_at_utc >= max(tipoff_utc - CLOSING_WINDOW, now_utc - league_config.cache_ttl_seconds)` (salvo `--force-refresh`) → **`0` llamadas HTTP** extra.
4. En caso contrario:
   - Si `env.mock_mode` y `not from_cache_only` → lanzar `LiveModeRequiredError` (prohibida la red en `MOCK_MODE=true`).
   - Ejecutar **exactamente `1` llamada** a `TheOddsApiClient.fetch_league_odds(league_config=league_config)` (hereda `ResilientHttpClient`, `SQLiteCacheStore`, `DAILY_ODDS_API_LIMIT`, timeout `<= 10 s`, máx. `2` reintentos y redacción estricta de `ODDS_API_KEY`).
   - Emparejar determinísticamente con `match_odds_events_to_games(...)` contra los `GameRecord` de los partidos en ventana (cero fuzzy matching; descarte seguro de ambiguos con advertencia).
   - Persistir todos los bookmakers normalizados vía `snapshots_from_matched_game(...)` + `odds_repo.save_snapshots(...)` (`INSERT OR IGNORE`).

**Fase 2 — Congelación post-tipoff (`tipoff_utc <= now_utc`, `0` llamadas HTTP):**
- Para cada señal abierta con `tipoff_utc <= now_utc`, invocar `odds_repo.capture_closing_line(...)` (idempotente: congela `is_closing = 1` en snapshots pre-tipoff de `[tipoff_utc - 30 min, tipoff_utc)` que coincidan exactamente con `(market, is_alternate, consensus_line)`).

### 5.2 Matemática exacta de Movimiento de Línea y `CLV%`

Utilizando el término interno de Spec 06 (`settlement.py`, donde `score = z + c` y mayor `c` siempre favorece al apostador):

| Mercado / Selección | Fórmula `line_move_favorable_pts` | Ejemplo a favor (`> 0`) |
| --- | --- | --- |
| `SPREAD` (`HOME`) | `line_taken - closing_selection_line` | `-4.5 → -6.0` ⇒ **`+1.5 pts`** |
| `SPREAD` (`AWAY`) | `line_taken - closing_selection_line` | `+4.5 → +3.0` ⇒ **`+1.5 pts`** |
| `TOTAL` (`OVER`) | `closing_selection_line - line_taken` | `220.5 → 222.5` ⇒ **`+2.0 pts`** |
| `TOTAL` (`UNDER`) | `line_taken - closing_selection_line` | `220.5 → 218.5` ⇒ **`+2.0 pts`** |

- **Dirección (`LineMovementDirection`):**
  - `FAVORABLE` si `line_move_favorable_pts > 1e-9`
  - `UNFAVORABLE` si `line_move_favorable_pts < -1e-9`
  - `FLAT` si `|line_move_favorable_pts| <= 1e-9`
  - `UNAVAILABLE` si no existe snapshot principal/alternativo de cierre dentro de `[tipoff_utc - 30 min, tipoff_utc)`.
- **Regla anti-engaño sobre `CLV%` (`Q3`):**
  - Si existe snapshot de cierre con la **exacta misma línea** (`closing_selection_line == line_taken`), se calcula `clv_pct = compute_clv_pct(decimal_odds=decimal_odds, closing_fair_odds=closing_fair_odds)`.
  - Si la línea principal se movió y no hay snapshot de cierre en la línea exacta `line_taken`, **`clv_pct` permanece `None`** (jamás se interpolan ni fabrican cuotas sintéticas), reportando fielmente `line_taken`, `closing_line`, `line_move_favorable_pts` y `direction`.
- **Cálculo de `closing_selection_line` cuando se movió la línea:** entre los snapshots pre-tipoff de `[tipoff_utc - 30 min, tipoff_utc)` del mismo `(league_id, game_id, market, is_alternate=False)`, se prioriza el bookmaker *sharp* (`pinnacle`, `circa`, `bookmaker`) más cercano al tipoff (si hay empate de timestamp, menor `line` absoluta); si no hay sharp, se usa el consenso más reciente pre-tipoff.

### 5.3 Contratos `STRICT` y Subcomando CLI

- `LineMovementDirection(StrEnum)`: `FAVORABLE = "favorable"`, `UNFAVORABLE = "unfavorable"`, `FLAT = "flat"`, `UNAVAILABLE = "unavailable"`.
- `SignalLineMovement`: `signal_id`, `game_id`, `market`, `selection`, `is_alternate`, `line_taken`, `closing_line: float | None`, `line_move_favorable_pts: float | None`, `direction: LineMovementDirection`, `decimal_odds_taken`, `closing_fair_odds: float | None`, `clv_pct: float | None`, `closing_reference_bookmaker: str | None`, `closing_fetched_at_utc: UtcDatetime | None`.
- `ClosingOddsCaptureReport`: `league_id`, `as_of_utc`, `window_minutes`, `from_cache_only`, `games_in_window`, `http_calls_made`, `snapshots_saved`, `lines_frozen_count`, `hard_cap_blocked`, `movements: tuple[SignalLineMovement, ...]`, `warnings: tuple[str, ...]`.

```text
python -m backend.pipeline capture-closing-odds \
  --league nba [--window-minutes 30] [--all-verdicts] \
  [--from-cache-only] [--force-refresh] [--db ...] [--json]
```

---

## §6. Rutina Diaria Unificada (`daily-sync`)

Módulo nuevo: `backend/pipeline/daily_sync.py`.

### 6.1 Secuencia ordenada en 1 comando

1. **`(a) ingest-history` incremental:** proveedor `--provider auto` (`espn` para NBA), rango `--history-days 3` (últimos 3 días hasta ayer UTC + fecha actual si aplica), `--max-calls 40`, respetando `MOCK_MODE` / `--from-cache-only` y Hard Caps.
   - Si el paso 1 queda parcial por Hard Cap o error upstream recuperable, se registra en `warnings`, `partial=True` y **NO se aborta** la rutina (`Q4`).
2. **`(b) settle-signals` automático:** 100 % offline sobre `data/engine.db` (ejecuta `auto_settle_league_signals`), liquidando todos los partidos que acaban de pasar a `FINAL`.
3. **`(c) ingest-schedule`:** proveedor `--provider auto`, ventana `--schedule-days 2` (hoy y mañana UTC), cargando la cartelera próxima.
4. **`(d) Resumen opcional `capture-closing-odds`:** **desactivado por defecto** para proteger el tope diario de `15` llamadas de `The Odds API`; se ejecuta solo si el usuario pasa `--capture-closing` explícitamente (`Q4`).
5. **`(e) Resumen de progreso hacia el Go-Live Gate`:** invoca `paper_repo.build_metrics_report(league_id=league_id, as_of_utc=as_of_utc)` de Spec 06 (que consulta internamente `get_latest_calibration_review` y llama a `compute_league_metrics_report`, cero duplicación) y produce `GoLiveProgressSummary`:
   - `readiness_status` (`EN_PRUEBAS` / `LISTA_PARA_OPERAR`)
   - `settled_approved_signals`, `min_signals_required` (`200`), `open_approved_signals`
   - `mean_clv_pct`, `clv_sample_size`
   - `model_log_loss`, `market_log_loss`
   - `yield_pct`, `current_drawdown_fraction`, `calibration_reviewed`
   - `blocking_reasons: tuple[str, ...]`

### 6.2 Códigos de salida deterministas

- `0`: rutina completa sin bloqueos ni parcialidades.
- `2`: algún paso de red quedó parcial o bloqueado por Hard Cap (liquidación offline y resumen Go-Live ejecutados correctamente).
- `3`: fallo upstream crítico sin caché en paso obligatorio (tras intentar el paso offline si procede).
- `1`: error de validación de argumentos o `MOCK_MODE=true` sin `--from-cache-only`.

### 6.3 Subcomando CLI

```text
python -m backend.pipeline daily-sync \
  --league nba --season 2026-2027 \
  [--history-days 3] [--schedule-days 2] [--max-calls 40] \
  [--all-verdicts] [--from-cache-only] [--capture-closing] \
  [--db ...] [--json]
```

---

## §7. Exposición Read-Only en UI / API (`Q5 = Opción A`, Aprobada)

Conforme a `Q5 = Opción A`, Spec 12 incluye la exposición de movimiento de línea con **cero archivos nuevos** en `backend/web/` (`len(py_files) == 3`) y **cero archivos nuevos** en `frontend/` (`len(fe_files) == 10`):

- **API (`backend/web/app.py`):** endpoint aditivo read-only `GET /api/v1/leagues/{league_id}/line-movements?as_of_utc=...` (`0` llamadas HTTP externas, HTTP `404` liga desconocida, HTTP `422` `as_of_utc` inválido/naive). Delega en `compute_league_line_movements(...)` de `backend/pipeline/closing_odds.py` y devuelve `LeagueLineMovementsResponse` usando únicamente snapshots `< min(tipoff_utc, as_of_utc)`.
- **Frontend (`frontend/js/` + `frontend/styles.css`):**
  - `api_client.mjs`: método #14 `getLeagueLineMovements(leagueId, asOfUtc)`.
  - `state.mjs`: slice `lineMovementsBySignalId` (purgado en `SELECT_LEAGUE`).
  - `renderers.mjs`: enriquecer la columna `CLV%` de `renderSignalsHistory` en Panel Avanzado mostrando `linea_tomada -> linea_cierre (±pts)` junto al `CLV%` (sin controles de edición ni borrado).
  - `explainers.mjs`: mostrar una línea informativa opcional dentro de `<details>` *"Más información / ¿Por qué?"* si la señal tiene movimiento de línea registrado, escapando todo texto con `escapeHtml`.

---

## §8. Invariantes (`INV-S12-01` a `INV-S12-07`)

| ID | Invariante | Garantía |
| --- | --- | --- |
| `INV-S12-01` | **Idempotencia de auto-liquidación:** ejecutar `settle-signals` dos veces seguidas produce `settled_count == 0` en la segunda corrida y no altera ninguna fila. | Triggers SQLite + `SignalAlreadySettledError` |
| `INV-S12-02` | **Inmutabilidad append-only:** ningún comando de Spec 12 modifica `features_json`, `raw_odds_json`, `fair_odds`, `ev_pct`, `stake_pct`, `gemini_json` ni `verdict`. | Reutilización exclusiva de `PaperTradingRepository.settle_signal` |
| `INV-S12-03` | **Techo estricto de `The Odds API`:** `capture-closing-odds` ejecuta **máximo `1` llamada HTTP por liga**, y **`0`** si no hay juegos en ventana o todos ya tienen snapshot reciente. | Verificado con `httpx.MockTransport` |
| `INV-S12-04` | **Anti-leakage de cuotas de cierre:** solo se consideran snapshots con `fetched_at_utc < tipoff_utc` y `bookmaker_last_update_utc < tipoff_utc` dentro de `[tipoff - 30 min, tipoff)`. | `OddsSnapshotRepository` + `DataLeakageError` |
| `INV-S12-05` | **Cero `CLV%` sintético:** si la línea principal cambió y no hay cierre exacto en `line_taken`, `clv_pct` es `None`. | Validación explícita |
| `INV-S12-06` | **Aislamiento por liga y redacción:** cero cruce de partidos/cuotas/señales entre `nba`, `euroleague` y `ncaab`; `ODDS_API_KEY` jamás aparece en reportes, logs o excepciones. | `LeagueIsolationError` + `SecretRedactor` |
| `INV-S12-07` | **Cero cambios en Specs `01–06`:** ningún archivo en `core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services` ni `api` se modifica. | `git diff` |

---

## §9. Casos Borde Obligatorios (`E01–E16`)

| ID | Escenario | Comportamiento esperado |
| --- | --- | --- |
| `E01` | Segunda ejecución consecutiva de `settle-signals` | `settled_count = 0`, `already_settled = 0` (ninguna abierta) o maneja concurrencia sin fallar. |
| `E02` | Partido en `SCHEDULED` con señal abierta | Omitido limpiamente (`skipped_not_final`), señal sigue `OPEN`. |
| `E03` | Partido en `POSTPONED` o `CANCELLED` | Omitido (`skipped_cancelled_or_postponed`) con advertencia visible; nunca liquidado. |
| `E04` | Partido `FINAL` con empate o marcador `None` | Omitido (`skipped_invalid_or_causal`) con advertencia visible. |
| `E05` | Señal abierta con `as_of_utc < game.tipoff_utc` | Omitida (`skipped_invalid_or_causal`). |
| `E06` | Más de `200` señales abiertas pendientes | Paginación completa procesa el 100 % sin truncar. |
| `E07` | `settle-signals --dry-run` | Calcula `would_settle_count`, `outcome` y `pnl_units` sin escribir ni un byte en SQLite. |
| `E08` | `capture-closing-odds` sin partidos dentro de la ventana pre-tipoff | `http_calls_made = 0`, `games_in_window = 0`, salida código `0`. |
| `E09` | `capture-closing-odds` con `MOCK_MODE=true` sin `--from-cache-only` y partidos en ventana | Lanza `LiveModeRequiredError` (exit code `1`), `0` sockets. |
| `E10` | `capture-closing-odds` cuando `DAILY_ODDS_API_LIMIT` fue alcanzado | `hard_cap_blocked = True`, no sale a red, responde desde caché si existe y emite advertencia visible (exit code `2`). |
| `E11` | Línea principal se movió (`HOME -4.5 → -6.0`) sin snapshot en `-4.5` | `line_move_favorable_pts = +1.5`, `direction = "favorable"`, `clv_pct = None`. |
| `E12` | Línea `TOTAL OVER 220.5 → 218.5` (en contra) | `line_move_favorable_pts = -2.0`, `direction = "unfavorable"`. |
| `E13` | `TOTAL UNDER 220.5 → 218.5` (a favor) | `line_move_favorable_pts = +2.0`, `direction = "favorable"`. |
| `E14` | Snapshot con `fetched_at_utc >= tipoff_utc` en `odds_snapshots` | Nunca usado ni congelado como cuota de cierre. |
| `E15` | `daily-sync` cuando `ingest-history` alcanza Hard Cap o falla 503 | Ejecuta igualmente `settle-signals` y resumen Go-Live Gate, retornando exit code `2`. |
| `E16` | Clave `ODDS_API_KEY` simulada en error upstream de `capture-closing-odds` | Redactada en `stderr`, reportes JSON y logs. |

---

## §10. Escenarios de Prueba Verificables (`T01–T07`)

| ID | Cobertura | Verificación exigida (`socket.socket` bloqueado) |
| --- | --- | --- |
| `T01` | Auto-liquidación 5 estados + idempotencia (`E01–E07`) | Liquida señales `WIN`, `HALF_WIN`, `PUSH`, `HALF_LOSS` y `LOSS` (incluyendo cuartos `.25`/`.75`), valida paginación `> 200`, `--dry-run`, `--all-verdicts`, omisión de `SCHEDULED`/`CANCELLED`/`POSTPONED`, y `settled_count = 0` en re-ejecución. |
| `T02` | Integración `closing_odds` → `CLV%` | Cuando existe snapshot exacto pre-tipoff en `[tipoff - 30 min, tipoff)`, `settle-signals` congela `is_closing = 1` y calcula `clv_pct` exacto igual a `compute_clv_pct` de Spec 06. |
| `T03` | Captura pre-tipoff (`1` llamada máx.) y Hard Cap (`E08–E10`, `E14`, `E16`) | `httpx.MockTransport` verifica `0` llamadas fuera de ventana, `0` llamadas si ya hay snapshot reciente, exactamente `1` llamada en ventana, bloqueo por Hard Cap, exclusión de snapshots post-tipoff y redacción de `ODDS_API_KEY`. |
| `T04` | Matemática de movimiento de línea (`E11–E13`) | Verifica signo exacto y `direction` para `SPREAD HOME`, `SPREAD AWAY`, `TOTAL OVER` y `TOTAL UNDER`, más `clv_pct = None` cuando la línea cambió. |
| `T05` | Rutina `daily-sync` y Go-Live Gate (`E15`) | Verifica orden exacto `(history → settle → schedule → go-live)`, persistencia de progreso `N / 200`, degradación parcial (`exit code 2`) y no-invocación de `The Odds API` sin `--capture-closing`. |
| `T06` | CLI (`settle-signals`, `capture-closing-odds`, `daily-sync`) | Salida texto legible y `--json` estrictamente parseable con `model_validate_json`. |
| `T07` | UI / API opcional (si `Q5 = A`) | `GET /api/v1/leagues/{league_id}/line-movements` (`200`/`404`/`422`, `0` red), render Node v26 con escape XSS, `len(py_files) == 3` y `len(fe_files) == 10`. |

---

## §11. Definition of Done (DoD) y Kill Criteria

**DoD obligatorio (tras aprobar Plan y Tasks):**
- `backend/pipeline`: cobertura de ramas `>= 90 %`.
- Si `Q5 = A`: `backend/web >= 85 %` ramas y Node v26 `>= 80 %` en líneas, ramas y funciones.
- Regresión intacta en los **10 paquetes backend** y `mypy --strict` sobre los 10 paquetes sin errores.
- `socket.socket` bloqueado en todos los tests offline y cero cambios en Specs `01–06`.

**Kill Criteria (bloqueo inmediato):**
- Cualquier modificación de snapshots inmutables o salto de triggers SQLite en `paper_trading_signals`.
- Más de `1` llamada HTTP a `The Odds API` por liga en una corrida de `capture-closing-odds`, o salida a red en `MOCK_MODE=true`.
- Uso de cuotas post-tipoff (`>= tipoff_utc`) como línea de cierre o fabricación de `CLV%` sintético.
- Ruptura de cualquier test existente de Specs `01–11`.

---

## §12. Decisiones Ratificadas (`Q1–Q6`, 2026-12-23)

- **Q1 (Veredictos en `settle-signals`) — Aprobada:** liquidar únicamente señales **`APROBAR`** por defecto (las únicas que cuentan para el Go-Live Gate, equity y drawdown), dejando `--all-verdicts` como flag explícito.
- **Q2 (Validación temporal y partidos no-`FINAL`) — Aprobada:** liquidar solo partidos `FINAL` con marcador válido sin empate y `as_of_utc >= game.tipoff_utc`, omitiendo `SCHEDULED`, `POSTPONED` y `CANCELLED` con conteos y advertencias claras.
- **Q3 (Movimiento de línea cuando cambia el número principal) — Aprobada:** mantener **`clv_pct = None`** si no existe snapshot exacto de cierre en `line_taken` (cero cuotas sintéticas), reportando siempre `line_taken -> closing_line`, `line_move_favorable_pts` y `direction`.
- **Q4 (Resiliencia de `daily-sync` y presupuesto de `The Odds API`) — Aprobada:** `daily-sync` ejecuta `settle-signals` y el resumen Go-Live Gate aunque `ingest-history` quede parcial (`exit code 2`), y `capture-closing-odds` queda desactivado por defecto en `daily-sync` (activable con `--capture-closing`) para cuidar la cuota diaria de `The Odds API`.
- **Q5 (UI / API de movimiento de línea) — Aprobada (Opción A):** incluir `GET /api/v1/leagues/{league_id}/line-movements` en `backend/web/app.py` y mostrar `linea_tomada -> linea_cierre (±pts)` + `CLV%` en `frontend/js/` manteniendo `len(py_files) == 3` y `len(fe_files) == 10`.
- **Q6 (Aislamiento arquitectónico) — Aprobada:** mantener todo en `backend/pipeline/` (+ `backend/web/app.py` y `frontend/js/` por `Q5`) con **cero cambios** en Specs `01–06`, cero migraciones SQLite y cero dependencias nuevas.
