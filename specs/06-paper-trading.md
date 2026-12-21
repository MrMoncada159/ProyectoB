# SPEC 06 — Paper Trading Orchestrator, Immutable Ledger, Go-Live Gate & FastAPI (`backend/services/`, `backend/api/`)

| Campo | Valor |
|---|---|
| ID | `06-paper-trading` |
| Estado | 🟢 APROBADA (2026-12-21) |
| Versión | 1.1.0 |
| Fecha | 2026-12-21 |
| Dependencias | `01-core-math` (`STRICT`, `MarketType`, `Selection`, `LineType`, `CircuitBreaker`, `RiskGuards`, `StakeInput`, `StakeDecision`, `OutcomeProbabilities`, `line_probabilities`, `expected_value`, `stake_decision`), `02-league-schemas` (`LeagueConfig`, `LeagueId`, `load_league_config`, `load_all_league_configs`), `03-stats-adapters` (`EnvSettings`, `ExternalProvider`, `SQLiteCacheStore`, `StatsHistoryRepository`, `StatsAdapter`, `connect_sqlite`, `SecretRedactor`, `clock`, `GameRecord`, `UtcDatetime`), `03b-projection-model` (`FeatureBuilder`, `FittedProjectionModel`, `MatchupFeatures`, `ProjectionResult`, `TargetGame`, `project`, `fit_projection_model`), `04-odds-client` (`OddsClient`, `OddsSnapshotRepository`, `NormalizedOddsEvent`, `MarketConsensus`, `ClosingLineSnapshot`, `match_odds_events_to_games`, `snapshots_from_matched_game`), `05-gemini-context` (`GeminiContextClient`, `GeminiAuditRequest`, `GeminiAuditResult`, `ImageAttachment`, `AllowedImageMimeType`, `SignalVerdict`, `resolve_signal_verdict`) |
| Constitución | §0 (Regla Suprema), §1 (SDD, DoD), §2 (guardia `as_of_utc`, aislamiento por liga, límites Kelly 0.25x / 2 % / 6 % y cortacircuitos, optimización Log-Loss), §3 (Gemini solo sobre aprobados por filtro matemático salvo `manual_override=True`, Fail-Safe a `REVISION_MANUAL`), §4 (snapshot inmutable en `paper_trading`, `closing_odds` para CLV, Go-Live Gate de 4 condiciones, resiliencia HTTP sin tumbar FastAPI ni exponer secretos) |
| ADR | ADR-0008 (Aceptada) |
| Cobertura mínima | ≥ 90 % líneas **y** ramas en `backend/services/` y `backend/api/` (manteniendo ≥ 95 % en `backend/core_math/`, ≥ 90 % en `backend/leagues/`, ≥ 85 % en `backend/adapters/`, ≥ 90 % en `backend/modeling/`, ≥ 85 % en `backend/odds/` y ≥ 85 % en `backend/gemini/`) |
| Tests obligatorios | `tests/test_paper_trading.py`, `tests/test_api.py` |

## 1. Objetivo
Construir la capa de orquestación, contabilidad auditable y API REST de **Paper Trading** en `backend/services/` y `backend/api/`, integrando de extremo a extremo las Specs 01, 02, 03, 03b, 04 y 05:
1. **Orquestación causal end-to-end por liga (`as_of_utc` obligatorio):** `LeagueConfig` (02) → proyección `(mu, sigma)` (03b) → cuotas principales y filtro opcional de líneas alternativas (04) → probabilidades, EV y stake Kelly con cortacircuitos usando drawdown real y exposición diaria acumulada del día UTC (01) → auditoría cualitativa Gemini **únicamente si pasa el filtro matemático** salvo `manual_override=True` (05) → veredicto final.
2. **Libro *append-only* inmutable en SQLite (`paper_trading_signals`):** snapshot completo al insertar la señal con todos los campos constitucionales, blindado en Python y con **triggers SQLite `BEFORE UPDATE` / `BEFORE DELETE`** que permiten únicamente una escritura única de cierre/liquidación.
3. **Liquidación exacta, métricas aisladas por liga y Go-Live Gate:** liquidación de 5 estados (`WIN`, `HALF_WIN`, `PUSH`, `HALF_LOSS`, `LOSS`) coherente algebraicamente con Spec 01, CLV real sobre `closing_odds`, Log-Loss modelo vs. mercado de-vigged, curva de calibración de 10 bins + ECE, y estado `EN_PRUEBAS` vs. `LISTA_PARA_OPERAR` gobernado estrictamente por las 4 condiciones constitucionales.
4. **API REST FastAPI (`backend/api/`) lista para `07-frontend-ui.md`:** 11 endpoints `/api/v1/...` con inyección de dependencias limpia, DTOs estrictos (`extra="forbid"`), soporte multipart para imagen opcional de Gemini, y manejo seguro de errores HTTP sin exponer secretos ni tumbar el servidor.
5. **Verificación 100 % offline:** suite de servicios y `TestClient` FastAPI ejecutados con `MOCK_MODE=true` y `socket.socket` bloqueado.

## 2. Alcance
- Paquete `backend/services/`:
  - `exceptions.py`: `PaperTradingError` (base), `SignalNotFoundError(PaperTradingError)`, `SignalAlreadySettledError(PaperTradingError)`, `SignalImmutabilityError(PaperTradingError)`, `ModelUnavailableError(PaperTradingError)` e `InvalidSettlementError(PaperTradingError)` con docstrings únicamente (**cero `pass`**), más re-exportación de excepciones de dominio compartidas (`DataLeakageError`, `InvalidAsOfUtcError`, `LeagueIsolationError`, `AdapterValidationError`, `DailyHardCapExceededError`, `ExternalAPIError`, `SecretConfigurationError`, `FixtureLoadError`, `GeminiInvocationBlockedError`).
  - `contracts.py`: constantes (`GO_LIVE_MIN_SETTLED_SIGNALS = 200`, `PAPER_BANKROLL_BASE_UNITS = 100.0`, `CALIBRATION_DEFAULT_BINS = 10`, `LOG_LOSS_EPS = 1e-15`), enums (`SettlementOutcome`, `LeagueReadinessStatus`, `SignalStatus`) y contratos Pydantic v2 `STRICT` (`SettlementCalculation`, `SignalRecord`, `ManualGeminiAuditRecord`, `CalibrationReviewRecord`, `CalibrationBin`, `GoLiveGateStatus`, `LeagueMetricsReport`, `GameAnalysisResult`, `SlateAnalysisResult`, `ProviderQuotaStatus`, `SystemStatusReport`).
  - `settlement.py`: conversión exacta de signos entre Spec 04 (`MarketConsensus.line` = línea local en Spread) y Spec 01 (`selection_line`), liquidación exacta de 5 estados (`HALF`, `INTEGER`, `QUARTER`) y cálculo de `clv_pct`.
  - `repository.py`: `PaperTradingRepository` sobre `connect_sqlite(db_path)` (`data/engine.db` WAL) con 3 tablas (`paper_trading_signals`, `manual_gemini_audits`, `league_calibration_reviews`), índices y triggers SQLite de inmutabilidad.
  - `metrics.py`: funciones puras aisladas por `league_id` (equity/drawdown sobre `100.0` unidades base, exposición diaria UTC, CLV medio, Yield/ROI, Log-Loss binario ponderado modelo vs. mercado de-vigged, curva de calibración por 10 bins + ECE y evaluación del Go-Live Gate).
  - `orchestrator.py`: `SignalOrchestrator` para análisis por partido (`analyze_game`), análisis de jornada (`analyze_slate`) y auditoría manual Gemini (`run_manual_gemini_audit`), con actualización secuencial de exposición diaria para garantizar `SUM(stake_pct) <= 6.0` por jornada UTC.
  - `__init__.py`: API pública explícita (`__all__`).
- Paquete `backend/api/`:
  - `schemas.py`: DTOs Pydantic v2 `STRICT` de entrada/salida REST (`extra="forbid"`, `allow_inf_nan=False`, timestamps UTC estrictos).
  - `dependencies.py`: contenedor inyectable `AppContainer` (cero estado global mutable entre tests).
  - `error_handlers.py`: mapeo limpio de excepciones de dominio a códigos HTTP (`400`/`404`/`409`/`422`/`429`/`502`/`503`/`500`) redactando cualquier secreto con `SecretRedactor`.
  - `routes.py`: los 11 endpoints `/api/v1/...`.
  - `app.py`: fábrica `create_app(container: AppContainer) -> FastAPI`.
  - `__init__.py`: API pública explícita (`__all__`).

## 3. No-Alcance (prohibido en esta spec)
- **Cero edición de paquetes cerrados:** no se modifica `backend/core_math/`, `backend/leagues/`, `backend/adapters/`, `backend/modeling/`, `backend/odds/` ni `backend/gemini/`.
- **Cero apuestas reales:** exclusivamente Paper Trading; prohibida cualquier integración de ejecución con casas de apuestas o manejo de dinero real.
- **Cero frontend UI:** React/HTML/CSS/dashboard pertenecen a `07-frontend-ui.md`.
- **Cero rutas mutables sobre señales:** prohibido exponer `PUT`, `PATCH` o `DELETE` sobre `paper_trading_signals`.
- **Cero red real en tests:** toda la suite de servicios y `TestClient` corre con `socket.socket` bloqueado.

---

## 4. Bloque A — Orquestación de señales (`backend/services/orchestrator.py`)

### 4.1 Pipeline causal por partido (`analyze_game`)
Para cada `GameRecord`, `league_config: LeagueConfig`, `fitted_model: FittedProjectionModel`, `odds_event: NormalizedOddsEvent` y `as_of_utc: datetime`:
1. **Guardias previas de causalidad y aislamiento:**
   - `validate_as_of_utc(as_of_utc)` (`InvalidAsOfUtcError`).
   - Verifica `game.league_id is league_config.league_id`, `odds_event.league_id is league_config.league_id` y `fitted_model.league_id is league_config.league_id` (`LeagueIsolationError`).
   - Verifica `fitted_model.fit_as_of_utc <= as_of_utc` (`DataLeakageError` — prohibido usar un modelo entrenado con información posterior a `as_of_utc`).
   - Verifica `as_of_utc <= game.tipoff_utc` (`DataLeakageError` — las señales pre-partido no se generan tras el tip-off).
2. **Proyección causal (Spec 03b):**
   - Construye `MatchupFeatures` mediante `FeatureBuilder` usando únicamente partidos con `tipoff_utc < as_of_utc - GAME_COMPLETION_BUFFER` de la misma `league_id`.
   - Ejecuta `project(fitted_model, features, league_config)` → `ProjectionResult` (incluyendo `model_version`, `features_json`, `critical_data_complete`, `mu`, `sigma`, `sigma_above_max`).
3. **Evaluación de mercados y filtro opcional de líneas alternativas (Spec 04):**
   - Para cada `MarketConsensus` en `odds_event.markets`:
     - Determina el lado y la mejor cuota ejecutable (`best_side_a` para `HOME`/`OVER`, `best_side_b` para `AWAY`/`UNDER`).
     - Convierte el signo de línea a convención de Spec 01 (`selection_line = -consensus.line` normalizando `-0.0 -> 0.0` cuando `market == SPREAD` y `selection == AWAY`; `consensus.line` en `HOME`, `OVER` y `UNDER`).
     - Si `features.critical_data_complete` es `True`, invoca `line_probabilities(projection.to_line_probability_input(...))` (Spec 01). Si es `False`, no inventa probabilidades (construye el snapshot con `MISSING_CRITICAL_DATA`, `stake_pct = 0.0`, `ev_pct = 0.0`, `math_passed = False`).
     - **Filtro opcional de líneas alternativas:** si `consensus.is_alternate is True`:
       - Exige que `league_config.alt_line_min_prob` y `league_config.alt_line_min_ev_pct` estén configurados; si son `None`, se omite el candidato alternativo (no entra al libro).
       - Calcula `p_effective = probs.p_win + 0.5 * probs.p_half_win` y `ev_res = expected_value(...)`. Solo se evalúa para señal si `p_effective >= league_config.alt_line_min_prob` y `ev_res.ev_pct >= league_config.alt_line_min_ev_pct`.
4. **Riesgo real en tiempo de corte y decisión Kelly (Spec 01):**
   - Lee de `PaperTradingRepository` estrictamente para `league_config.league_id`:
     - `current_drawdown_fraction` calculado solo con señales liquidadas cuyo `settled_at_utc < as_of_utc` (**anti-leakage**).
     - `daily_exposure_used_fraction` = `SUM(stake_pct) / 100.0` de señales de la misma `league_id` y misma fecha UTC (`as_of_utc.date()`) con `verdict == APROBAR` y `stake_pct > 0`.
   - Construye `RiskGuards` usando `league_config.min_ev_pct`, `league_config.max_sigma_for_market(market)`, `critical_data_complete`, `current_drawdown_fraction`, `league_config.max_drawdown_fraction`, `daily_exposure_used_fraction`.
   - Invoca `stake_decision(StakeInput(probabilities=probs, decimal_odds=best_offer.decimal_odds, guards=guards, limits=league_config.stake_limits))`.
   - `math_passed = (len(decision.breakers) == 0 and decision.stake_fraction > 0.0)`.
5. **Regla estricta de invocación de Gemini (Spec 05):**
   - Si `math_passed is True`: invoca `gemini_client.audit_context(...)` (si se proveyó `news_text` y/o `image`); en ausencia de `news_text`, no llama a red y deja `audit_result = None` (por lo que `resolve_signal_verdict` degrada de forma segura a **`REVISION_MANUAL`**, nunca `APROBAR`).
   - Si `math_passed is False` y `manual_override is False`: **no invoca** `gemini_client` (`0` llamadas HTTP, `0` consumo de cuota Gemini); `verdict = SignalVerdict.DESCARTAR`.
   - Si `math_passed is False` y `manual_override is True`: invoca `gemini_client` solo para inspección humana; `resolve_signal_verdict` mantiene **`SignalVerdict.DESCARTAR`**.
6. **Asignación de stake efectivo y persistencia append-only:**
   - `recommended_stake_pct = decision.stake_pct` (salida cruda de Spec 01).
   - `stake_pct = decision.stake_pct` **únicamente** si `verdict is SignalVerdict.APROBAR`; en `REVISION_MANUAL` o `DESCARTAR`, `stake_pct = 0.0` (protección constitucional §0 y §3).
   - Persiste cada señal inmutable en `paper_trading_signals`. En `analyze_slate`, los partidos se procesan en orden determinista `(tipoff_utc, game_id, market, is_alternate, line, selection)` actualizando `daily_exposure_used_fraction` tras cada inserción `APROBAR`, garantizando matemáticamente `SUM(stake_pct) <= 6.0` en todo el día UTC.

### 4.2 Auditoría manual de Gemini (`run_manual_gemini_audit`)
- Permite al usuario disparar manualmente Gemini desde el endpoint `/api/v1/leagues/{league_id}/gemini/manual-audit` (texto e imagen opcional PNG/JPEG/WEBP `<= 4 MiB`), incluyendo partidos descartados (`manual_override=True`).
- Registra el resultado en la tabla append-only `manual_gemini_audits` **sin modificar jamás** ningún registro existente en `paper_trading_signals` (respetando inmutabilidad absoluta de snapshots).

---

## 5. Bloque B — Libro *append-only* de Paper Trading en SQLite (`backend/services/repository.py`)

Usa `connect_sqlite(db_path)` de Spec 03 (`PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, cierre garantizado en `finally:`).

```sql
CREATE TABLE IF NOT EXISTS paper_trading_signals (
    signal_id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    game_id TEXT NOT NULL,
    odds_event_id TEXT NOT NULL,
    as_of_utc TEXT NOT NULL,
    usage_date_utc TEXT NOT NULL,
    tipoff_utc TEXT NOT NULL,
    market TEXT NOT NULL CHECK (market IN ('spread', 'total')),
    is_alternate INTEGER NOT NULL CHECK (is_alternate IN (0, 1)),
    selection TEXT NOT NULL CHECK (selection IN ('home', 'away', 'over', 'under')),
    line REAL NOT NULL,
    bookmaker_key TEXT NOT NULL,
    decimal_odds REAL NOT NULL CHECK (decimal_odds > 1.0),
    model_version TEXT NOT NULL,
    features_json TEXT NOT NULL,
    raw_odds_json TEXT NOT NULL,
    fair_odds REAL,
    model_prob REAL,
    market_fair_prob REAL NOT NULL CHECK (market_fair_prob > 0.0 AND market_fair_prob < 1.0),
    ev_pct REAL NOT NULL,
    recommended_stake_pct REAL NOT NULL CHECK (recommended_stake_pct >= 0.0 AND recommended_stake_pct <= 2.0),
    stake_pct REAL NOT NULL CHECK (stake_pct >= 0.0 AND stake_pct <= 2.0),
    breakers_json TEXT NOT NULL,
    gemini_json TEXT,
    verdict TEXT NOT NULL CHECK (verdict IN ('APROBAR', 'REVISION_MANUAL', 'DESCARTAR')),
    closing_odds REAL CHECK (closing_odds IS NULL OR closing_odds > 1.0),
    closing_fair_odds REAL CHECK (closing_fair_odds IS NULL OR closing_fair_odds > 1.0),
    clv_pct REAL,
    home_score INTEGER,
    away_score INTEGER,
    settlement_outcome TEXT CHECK (
        settlement_outcome IS NULL
        OR settlement_outcome IN ('win', 'half_win', 'push', 'half_loss', 'loss')
    ),
    pnl_units REAL,
    settled_at_utc TEXT
);

CREATE INDEX IF NOT EXISTS idx_pt_signals_league_date
    ON paper_trading_signals (league_id, usage_date_utc, verdict);

CREATE INDEX IF NOT EXISTS idx_pt_signals_league_settled
    ON paper_trading_signals (league_id, settled_at_utc, signal_id);

CREATE TRIGGER IF NOT EXISTS trg_pt_signals_no_delete
BEFORE DELETE ON paper_trading_signals
BEGIN
    SELECT RAISE(ABORT, 'paper_trading_signals is append-only; deletes are forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_pt_signals_immutable_snapshot
BEFORE UPDATE ON paper_trading_signals
WHEN OLD.settled_at_utc IS NOT NULL
  OR NEW.signal_id IS NOT OLD.signal_id
  OR NEW.league_id IS NOT OLD.league_id
  OR NEW.game_id IS NOT OLD.game_id
  OR NEW.odds_event_id IS NOT OLD.odds_event_id
  OR NEW.as_of_utc IS NOT OLD.as_of_utc
  OR NEW.usage_date_utc IS NOT OLD.usage_date_utc
  OR NEW.tipoff_utc IS NOT OLD.tipoff_utc
  OR NEW.market IS NOT OLD.market
  OR NEW.is_alternate IS NOT OLD.is_alternate
  OR NEW.selection IS NOT OLD.selection
  OR NEW.line IS NOT OLD.line
  OR NEW.bookmaker_key IS NOT OLD.bookmaker_key
  OR NEW.decimal_odds IS NOT OLD.decimal_odds
  OR NEW.model_version IS NOT OLD.model_version
  OR NEW.features_json IS NOT OLD.features_json
  OR NEW.raw_odds_json IS NOT OLD.raw_odds_json
  OR NEW.fair_odds IS NOT OLD.fair_odds
  OR NEW.model_prob IS NOT OLD.model_prob
  OR NEW.market_fair_prob IS NOT OLD.market_fair_prob
  OR NEW.ev_pct IS NOT OLD.ev_pct
  OR NEW.recommended_stake_pct IS NOT OLD.recommended_stake_pct
  OR NEW.stake_pct IS NOT OLD.stake_pct
  OR NEW.breakers_json IS NOT OLD.breakers_json
  OR NEW.gemini_json IS NOT OLD.gemini_json
  OR NEW.verdict IS NOT OLD.verdict
BEGIN
    SELECT RAISE(ABORT, 'paper_trading_signals snapshot fields are immutable and settle once');
END;

CREATE TABLE IF NOT EXISTS manual_gemini_audits (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    game_id TEXT NOT NULL,
    signal_id INTEGER,
    as_of_utc TEXT NOT NULL,
    math_passed INTEGER NOT NULL CHECK (math_passed IN (0, 1)),
    manual_override INTEGER NOT NULL CHECK (manual_override IN (0, 1)),
    gemini_json TEXT,
    verdict TEXT NOT NULL CHECK (verdict IN ('APROBAR', 'REVISION_MANUAL', 'DESCARTAR')),
    warnings_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    FOREIGN KEY (signal_id) REFERENCES paper_trading_signals(signal_id)
);

CREATE TABLE IF NOT EXISTS league_calibration_reviews (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    reviewer_note TEXT NOT NULL,
    calibration_reviewed INTEGER NOT NULL CHECK (calibration_reviewed IN (0, 1)),
    reviewed_at_utc TEXT NOT NULL
);
```

Reglas de integridad y aislamiento:
1. Todos los timestamps se serializan con `format_utc_iso` (27 chars UTC).
2. `insert_signal(league_id, record)`: valida `record.league_id is league_id` (`LeagueIsolationError`), fuerza `settled_at_utc is None` en inserción y sanitiza `raw_odds_json` y `gemini_json` vía `SecretRedactor`.
3. `settle_signal(...)`: exige `settled_at_utc >= tipoff_utc` (`InvalidSettlementError`), valida que la señal exista en `league_id` (`SignalNotFoundError`), comprueba `OLD.settled_at_utc is None` (`SignalAlreadySettledError`), y ejecuta el **único `UPDATE`** permitido sobre los 8 campos de cierre/liquidación (`closing_odds`, `closing_fair_odds`, `clv_pct`, `home_score`, `away_score`, `settlement_outcome`, `pnl_units`, `settled_at_utc`).
4. Cualquier intento de modificar un campo de snapshot o liquidar por segunda vez (incluso saltándose Python con SQL directo) es abortado por el trigger SQLite (`sqlite3.IntegrityError` → mapeado a `SignalImmutabilityError` / `SignalAlreadySettledError` en el repositorio).

---

## 6. Bloque C — Liquidación exacta, métricas por liga y Go-Live Gate

### 6.1 Liquidación exacta coherente con Spec 01 (`settlement.py`)
Con `margin = home_score - away_score` (prohibido empate final: `margin == 0` → `InvalidSettlementError`) y `total_points = home_score + away_score`:
- Variable realizada interna `Z` alineada con `backend.core_math.distributions`:
  - `SPREAD + HOME`: `Z = margin`, `c = selection_line`
  - `SPREAD + AWAY`: `Z = -margin`, `c = selection_line` (`= -consensus.line`)
  - `TOTAL + OVER`: `Z = total_points`, `c = -selection_line`
  - `TOTAL + UNDER`: `Z = -total_points`, `c = selection_line`
- Una sola pata (`HALF` o `INTEGER`):
  - `score = Z + c`: `> 0` → `+b` (donde `b = decimal_odds - 1.0`), `== 0` → `0.0`, `< 0` → `-1.0`.
- Cuartos (`QUARTER`, dos patas `0.5` en `selection_line - 0.25` y `selection_line + 0.25`):
  - `pnl_per_unit = 0.5 * pnl_leg_lo + 0.5 * pnl_leg_hi`:
    - `+b` → `WIN`
    - `+0.5 * b` → `HALF_WIN`
    - `0.0` → `PUSH`
    - `-0.5` → `HALF_LOSS`
    - `-1.0` → `LOSS`
- `pnl_units = stake_pct * pnl_per_unit` (con banca base `100.0` unidades, `1.0 %` = `1.0` unidad).
- **Test cruzado obligatorio (`T02`):** para todo `market`, `selection`, `line` (`HALF`/`INTEGER`/`QUARTER`) y `decimal_odds`, `sum(P(outcome) * pnl_per_unit(outcome))` coincide con `expected_value(EVInput(...)).ev` dentro de `1e-12`.
- **CLV (`clv_pct`):** si existe `ClosingLineSnapshot` pre-tipoff de Spec 04 para `(league_id, game_id, market, is_alternate, line)`:
  - `closing_odds` = `closing_odds_a` (si `HOME`/`OVER`) o `closing_odds_b` (si `AWAY`/`UNDER`).
  - `closing_fair_odds` = `closing_fair_odds_a` (si `HOME`/`OVER`) o `closing_fair_odds_b` (si `AWAY`/`UNDER`).
  - `clv_pct = 100.0 * (decimal_odds / closing_fair_odds - 1.0)`.
  - Si no existe cierre válido en ventana `[tipoff - 30 min, tipoff)`, los 3 campos quedan `None` (no se inventa cierre ni se usan cuotas *in-play*).

### 6.2 Métricas aisladas por liga (`metrics.py`)
Todas las funciones filtran estrictamente por un único `league_id` y `settled_at_utc < as_of_utc` (`DataLeakageError` si se mezcla otra liga):
1. **Equity y Drawdown (`PAPER_BANKROLL_BASE_UNITS = 100.0`):**
   - Señales cerradas ordenadas por `(settled_at_utc ASC, signal_id ASC)`: `equity_t = equity_{t-1} + pnl_units_t`, `peak_t = max(peak_{t-1}, equity_t)`, `dd_t = (peak_t - equity_t) / peak_t` (0.0 si no hay pérdidas).
   - `current_drawdown_fraction` = `dd_last`; `max_drawdown_fraction` = `max(dd_t)`.
2. **Exposición diaria usada:** `SUM(stake_pct) / 100.0` en `usage_date_utc = as_of_utc.strftime("%Y-%m-%d")` para `verdict == APROBAR`.
3. **CLV medio (`mean_clv_pct`) y Yield/ROI (`yield_pct`):**
   - `mean_clv_pct` = media aritmética de `clv_pct` sobre señales liquidadas con `clv_pct is not None` (`None` si `0` registros).
   - `yield_pct` = `100.0 * SUM(pnl_units) / SUM(stake_pct)` cuando `SUM(stake_pct) > 0` (`None` si `0`).
4. **Log-Loss binario ponderado (modelo vs. mercado de-vigged):**
   - Peso y etiqueta por resultado: `WIN → (1.0, 1.0)`, `HALF_WIN → (0.5, 1.0)`, `PUSH → (0.0, 0.0)`, `HALF_LOSS → (0.5, 0.0)`, `LOSS → (1.0, 0.0)`.
   - Probabilidad recortada `p = min(1 - 1e-15, max(1e-15, raw_p))`: `ll(p, y) = -(y * log(p) + (1 - y) * log(1 - p))`.
   - `model_log_loss` usa `p_model = 1.0 / fair_odds` (o `model_prob` almacenado, idéntico `W/(W+L)`); `market_log_loss` usa `market_fair_prob` (de Spec 04); ponderado por `weight` excluyendo `PUSH` y señales sin `fair_odds`.
5. **Curva de calibración (10 bins + ECE):**
   - Bins `[0.0, 0.1), ..., [0.9, 1.0]` sobre `model_prob` con `weight > 0`: `count`, `weight_sum`, `mean_predicted_prob`, `empirical_win_rate`, `abs_gap`.
   - `ece = sum((weight_sum_b / total_weight) * abs_gap_b)`.

### 6.3 Go-Live Gate constitucional (4 condiciones simultáneas)
`evaluate_go_live_gate(...)` devuelve `LeagueReadinessStatus.LISTA_PARA_OPERAR` **únicamente** si se cumplen las 4 condiciones a la vez (en cualquier otro caso devuelve `LeagueReadinessStatus.EN_PRUEBAS`):
1. `settled_count >= 200` (`GO_LIVE_MIN_SETTLED_SIGNALS = 200`).
2. `mean_clv_pct is not None and mean_clv_pct > 0.0`.
3. `model_log_loss is not None and market_log_loss is not None and model_log_loss < market_log_loss`.
4. `calibration_reviewed is True` (última entrada de `league_calibration_reviews` para esa liga con `reviewed_at_utc < as_of_utc`).

---

## 7. Bloque D — Contratos Pydantic v2 (`STRICT`) y Endpoints FastAPI (`backend/api/`)

### 7.1 Endpoints REST `/api/v1/...` (listos para Spec 07)

| Método | Ruta | Función | Códigos HTTP |
|---|---|---|---|
| `GET` | `/api/v1/system/status` | Estado global: `mock_mode`, consumo diario UTC vs. Hard Cap por proveedor (`api_usage_log`), versión API (**cero secretos**). | `200` |
| `GET` | `/api/v1/leagues` | Lista las 3 ligas configuradas (`LeagueConfig` + `LeagueReadinessStatus`). | `200` |
| `GET` | `/api/v1/leagues/{league_id}/status` | Estado detallado y `GoLiveGateStatus` de una liga (`as_of_utc` query param obligatorio). | `200`, `404`, `422` |
| `POST` | `/api/v1/leagues/{league_id}/analyze/game` | Ejecuta `SignalOrchestrator.analyze_game` sobre un partido y persiste snapshots. | `200`, `404`, `409`, `422`, `429`, `502`, `503` |
| `POST` | `/api/v1/leagues/{league_id}/analyze/slate` | Ejecuta `SignalOrchestrator.analyze_slate` sobre la cartelera de la liga con tope diario 6 %. | `200`, `404`, `422`, `429`, `502`, `503` |
| `POST` | `/api/v1/leagues/{league_id}/gemini/manual-audit` | Botón manual de Gemini (`multipart/form-data`: texto, metadatos, `math_passed`, `manual_override`, imagen opcional `<= 4 MiB`); persiste en `manual_gemini_audits`. | `200`, `400`, `404`, `422`, `429`, `502`, `503` |
| `GET` | `/api/v1/leagues/{league_id}/signals` | Historial append-only de Paper Trading (`as_of_utc`, filtros opcionales `status`, `verdict`, `limit`, `offset`). | `200`, `404`, `422` |
| `GET` | `/api/v1/leagues/{league_id}/signals/{signal_id}` | Detalle de una señal inmutable de esa liga. | `200`, `404`, `422` |
| `POST` | `/api/v1/leagues/{league_id}/signals/{signal_id}/settle` | Única escritura de cierre/liquidación (`home_score`, `away_score`, `settled_at_utc`, cierre automático desde `OddsSnapshotRepository`). | `200`, `404`, `409`, `422` |
| `GET` | `/api/v1/leagues/{league_id}/metrics` | `LeagueMetricsReport`: CLV, Yield/ROI, Drawdown, exposición diaria, Log-Loss vs. mercado, 10 bins + ECE y `GoLiveGateStatus`. | `200`, `404`, `422` |
| `POST` | `/api/v1/leagues/{league_id}/calibration-review` | Registra auditoría humana append-only de calibración (`calibration_reviewed`, `reviewer_note`, `reviewed_at_utc`). | `200`, `404`, `422` |

### 7.2 Mapeo limpio de excepciones a HTTP (`error_handlers.py`)
Todos los cuerpos de error siguen `{"error_code": str, "message": str}` con `message` sanitizado por `SecretRedactor` (jamás stack traces ni valores de `.env`):
- `SignalNotFoundError` / liga inexistente → `404`
- `SignalAlreadySettledError` / `SignalImmutabilityError` / `GeminiInvocationBlockedError` → `409`
- `DataLeakageError` / `InvalidAsOfUtcError` / `LeagueIsolationError` / `InvalidSettlementError` / `AdapterValidationError` / `ValidationError` → `422` (o `400` para payload multipart/JSON malformado)
- `DailyHardCapExceededError` → `429`
- `ExternalAPIError` → `502`
- `ModelUnavailableError` / `SecretConfigurationError` / `FixtureLoadError` → `503`
- Excepción inesperada → `500` con mensaje genérico sanitizado (sin tumbar el servidor FastAPI).

### 7.3 Contratos clave (`backend/services/contracts.py`)
```python
GO_LIVE_MIN_SETTLED_SIGNALS = 200
PAPER_BANKROLL_BASE_UNITS = 100.0
CALIBRATION_DEFAULT_BINS = 10
LOG_LOSS_EPS = 1e-15


class SettlementOutcome(StrEnum):
    WIN = "win"
    HALF_WIN = "half_win"
    PUSH = "push"
    HALF_LOSS = "half_loss"
    LOSS = "loss"


class LeagueReadinessStatus(StrEnum):
    EN_PRUEBAS = "EN_PRUEBAS"
    LISTA_PARA_OPERAR = "LISTA_PARA_OPERAR"


class SignalStatus(StrEnum):
    OPEN = "open"
    SETTLED = "settled"
```
Todos los modelos (`SettlementCalculation`, `SignalRecord`, `ManualGeminiAuditRecord`, `CalibrationReviewRecord`, `CalibrationBin`, `GoLiveGateStatus`, `LeagueMetricsReport`, `GameAnalysisResult`, `SlateAnalysisResult`, `ProviderQuotaStatus`, `SystemStatusReport`) usan `model_config = STRICT`.

---

## 8. Casos borde obligatorios (`tests/test_paper_trading.py`, `tests/test_api.py`)

| # | Caso | Escenario / Entrada | Resultado exigido |
|---|---|---|---|
| E01 | Inmutabilidad de snapshot en Python y SQLite | `UPDATE paper_trading_signals SET ev_pct = 9.9` o `DELETE FROM paper_trading_signals` | Abortado por triggers SQLite (`IntegrityError` / `SignalImmutabilityError`); fila intacta |
| E02 | Doble liquidación | Segunda llamada a `settle_signal` sobre señal ya liquidada | `SignalAlreadySettledError` / HTTP `409`; campos originales intactos |
| E03 | Liquidación inválida | `settled_at_utc < tipoff_utc`, empate `100-100`, o `settled_at_utc` naive | `InvalidSettlementError` / `InvalidAsOfUtcError` / HTTP `422` |
| E04 | Tope duro por apuesta (`2.0 %`) | Señal con `EV` enorme donde Kelly completo `>> 8 %` | `stake_pct <= 2.0`, `capped_by_max_stake=True` |
| E05 | Tope duro diario (`6.0 %`) | 4 señales consecutivas de `2.0 %` el mismo día UTC | Señales 1–3 reciben `2.0 %`; señal 4 recibe `0.0 %` con `DAILY_EXPOSURE_EXHAUSTED` (`SUM == 6.0 %`) |
| E06 | Cortacircuito de drawdown | Drawdown acumulado `>= league_config.max_drawdown_fraction` | `stake_pct == 0.0`, `recommended_stake_pct == 0.0`, `DRAWDOWN_LIMIT` |
| E07 | Datos incompletos | Equipo con `< min_games_played` partidos previos a `as_of_utc` | `MISSING_CRITICAL_DATA`, `stake_pct == 0.0`, `verdict == DESCARTAR`, `0` llamadas Gemini |
| E08 | Varianza sobre máximo | `sigma > max_sigma_for_market(market)` | `SIGMA_ABOVE_MAX`, `stake_pct == 0.0`, `verdict == DESCARTAR`, `0` llamadas Gemini |
| E09 | EV bajo mínimo | `ev_pct < league_config.min_ev_pct` | `EV_BELOW_MIN`, `stake_pct == 0.0`, `verdict == DESCARTAR`, `0` llamadas Gemini |
| E10 | Filtro de líneas alternativas | `is_alternate=True` con `alt_line_min_prob` configurado o en `None` | Descartada si `p < alt_line_min_prob` o `ev_pct < alt_line_min_ev_pct` o si la liga no habilita filtro |
| E11 | Gemini prohibido sobre descartado sin override | Partido con `math_passed=False` y `manual_override=False` | `0` llamadas a `gemini_client`; `verdict == DESCARTAR` |
| E12 | `manual_override=True` jamás rescata un descarte | `POST /gemini/manual-audit` con `math_passed=False, manual_override=True` y Gemini `CLEAR` | Persiste en `manual_gemini_audits`, `verdict == DESCARTAR`, no altera `paper_trading_signals` |
| E13 | Fail-Safe `REVISION_MANUAL` y `BLOCK` | Gemini falla/timeout/`CAUTION` o falta `news_text` vs. `BLOCK` | `REVISION_MANUAL` o `DESCARTAR` con `stake_pct == 0.0` (preservando `recommended_stake_pct`) |
| E14 | Test cruzado liquidación ↔ Spec 01 | `HALF`, `INTEGER`, `QUARTER` (`-4.25`, `-4.75`, `220.25`, `220.75`) | `E[pnl_per_unit] == expected_value().ev` (`< 1e-12`) |
| E15 | Conversión de signo Spread `AWAY` | `MarketConsensus.line = -4.5` (`HOME -4.5`, `AWAY +4.5`) | `selection_line` para `AWAY` es `+4.5` (y `0.0` sin `-0.0` en pick'em) |
| E16 | Anti-leakage de modelo y drawdown | `fitted_model.fit_as_of_utc > as_of_utc` o señales liquidadas con `settled_at_utc >= as_of_utc` | `DataLeakageError` para modelo futuro; drawdown excluye liquidaciones `>= as_of_utc` |
| E17 | Aislamiento estricto entre ligas | Mezclar `GameRecord`/`OddsEvent`/`FittedProjectionModel`/`signal_id` entre NBA y Euroliga | `LeagueIsolationError` / HTTP `404` / `422`; métricas jamás se cruzan |
| E18 | Go-Live Gate (4 negativas + 1 positiva) | Fallar individualmente cada condición (`199` señales, `CLV <= 0`, `model_ll >= market_ll`, `calibration_reviewed=False`) vs. cumplir las 4 | `EN_PRUEBAS` en las 4 negativas; `LISTA_PARA_OPERAR` únicamente cuando las 4 se cumplen |
| E19 | Resiliencia HTTP 429/5xx sin fuga | Fallo simulado de odds/Gemini durante `POST /analyze/game` o `/manual-audit` | Respuesta HTTP limpia (`429`/`502`/`503` o `REVISION_MANUAL`), sin caída ni secretos |
| E20 | `/api/v1/system/status` sin secretos | `EnvSettings` con claves sintéticas `SECRET_*` | Expone `mock_mode` y uso de Hard Caps; ninguna clave aparece en el JSON |
| E21 | Multipart imagen válida e inválida | PNG válido vs. `image/gif`, `> 4 MiB` o *magic bytes* falsos | `200` con PNG válido; `400`/`422` con imagen inválida sin salir a red |
| E22 | Ausencia de `PUT`/`PATCH`/`DELETE` | Solicitudes mutables a `/api/v1/leagues/nba/signals/1` | HTTP `405 Method Not Allowed` |
| E23 | `closing_odds` ausente en liquidación | Liquidar señal sin snapshot en `[tipoff - 30 min, tipoff)` | Liquida `pnl_units` correctamente dejando `closing_odds/closing_fair_odds/clv_pct = None` |
| E24 | Claves extra o `NaN`/`Inf` en API | Body REST con campo desconocido o `as_of_utc` naive | HTTP `422` |

## 9. Escenarios verificables obligatorios (`tests/test_paper_trading.py`, `tests/test_api.py`)
1. **T01 — Orquestación end-to-end offline en las 3 ligas:** pipeline completo (`LeagueConfig` + `FittedProjectionModel` sobre fixtures de Spec 03b + `MockOddsClient` + `MockGeminiClient` + `PaperTradingRepository`) con `socket.socket` bloqueado.
2. **T02 — Test cruzado exhaustivo liquidación ↔ Spec 01:** verifica exactitud algebraica `E[pnl_per_unit] == ev` en Spread y Total para líneas `HALF`, `INTEGER` y `QUARTER` bajo `NORMAL` y `STUDENT_T`.
3. **T03 — Auditoría de inmutabilidad en SQLite:** comprueba triggers `BEFORE UPDATE` / `BEFORE DELETE` ante mutación de cada columna de snapshot, re-liquidación y borrado directo por SQL.
4. **T04 — Topes `2 %` / `6 %` y cortacircuito de drawdown real:** secuencia multi-apuesta y jornada completa demostrando `SUM(stake_pct) <= 6.0` y `stake_pct == 0.0` al alcanzar `max_drawdown_fraction`.
5. **T05 — Go-Live Gate con 200 señales, Log-Loss, 10 bins + ECE y aislamiento:** verifica las 4 combinaciones negativas, la combinación positiva, la independencia total entre NBA/Euroliga/NCAAB y exclusión de `PUSH` en Log-Loss/calibración.
6. **T06 — Contrato REST FastAPI con `TestClient`:** recorre los 11 endpoints `/api/v1/...`, subida multipart con imagen PNG real, errores `404`/`405`/`409`/`422`/`429`/`502`/`503` y cero fugas de secretos.
7. **T07 — Auditoría temporal `as_of_utc`:** verifica `DataLeakageError` ante modelo futuro, señal post-tipoff y exclusión de liquidaciones futuras en el drawdown y métricas.
8. **T08 — Higiene estática (`backend/services/**/*.py`, `backend/api/**/*.py`):** escaneo AST + texto prohibiendo `TODO`, `FIXME`, `NotImplementedError`, `except:`, `ast.Pass`, `dotenv`, `os.environ`, llamadas HTTP directas (`httpx.Client`/`httpx.get`/`httpx.post`), `KFold`, `train_test_split` y `frontend`.

## 10. Dependencias y variables de entorno
- **Nuevas dependencias en `pyproject.toml`** (ratificadas en §12 Q7):
  - `fastapi>=0.115,<1.0`
  - `uvicorn>=0.30,<1.0`
  - `python-multipart>=0.0.9,<1.0`
- **Cero variables nuevas** en `.env.example`.

## 11. Criterios de aceptación (DoD de la Spec 06)
1. `.\.venv\Scripts\pytest.exe -v` (toda la suite: Specs 01, 02, 03, 03b, 04, 05 y 06) 100 % verde, sin warnings (`filterwarnings = ["error"]`) y con `socket.socket` bloqueado.
2. Cobertura con ramas:
   - `backend/services/` ≥ **90 %**
   - `backend/api/` ≥ **90 %**
   - `backend/gemini/` ≥ **85 %**
   - `backend/odds/` ≥ **85 %**
   - `backend/modeling/` ≥ **90 %**
   - `backend/adapters/` ≥ **85 %**
   - `backend/leagues/` ≥ **90 %**
   - `backend/core_math/` ≥ **95 %**
3. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api` sin errores.
4. Implementados `E01–E24` y `T01–T08`.
5. Criterios de bloqueo: ver `specs/ROADMAP.md` § 06.

## 12. Decisiones ratificadas en aprobación (2026-12-21)
1. **Q1 (Separación `backend/services/` + `backend/api/`) — Aprobado:** lógica de dominio, orquestación, liquidación, métricas y Go-Live Gate en `backend/services/` y capa HTTP FastAPI, DTOs, `AppContainer` y handlers en `backend/api/`.
2. **Q2 (Fórmulas exactas de CLV y Log-Loss binario ponderado) — Aprobado:** `clv_pct = 100 * (decimal_odds / closing_fair_odds - 1)`; Log-Loss binario ponderado de 5 resultados (`WIN`: `1.0/1`, `HALF_WIN`: `0.5/1`, `PUSH`: `0.0`, `HALF_LOSS`: `0.5/0`, `LOSS`: `1.0/0`) comparando `p_model = 1 / fair_odds` vs. `market_fair_prob`.
3. **Q3 (`recommended_stake_pct` vs. `stake_pct` efectivo) — Aprobado:** persistir ambos; `stake_pct = decision.stake_pct` únicamente cuando `verdict == APROBAR` (en `REVISION_MANUAL` o `DESCARTAR`, `stake_pct = 0.0`).
4. **Q4 (Banca base `100.0` unidades y drawdown cronológico) — Aprobado:** calcular equity y drawdown por liga sobre `PAPER_BANKROLL_BASE_UNITS = 100.0` usando únicamente señales liquidadas con `settled_at_utc < as_of_utc`.
5. **Q5 (Triggers SQLite de inmutabilidad + `manual_gemini_audits` separada) — Aprobado:** reforzar en motor SQLite la prohibición de `DELETE` y de `UPDATE` sobre columnas de snapshot (`BEFORE UPDATE` / `BEFORE DELETE`); guardar auditorías manuales posteriores en tabla append-only `manual_gemini_audits`.
6. **Q6 (10 bins de calibración + `league_calibration_reviews`) — Aprobado:** curva de calibración de `10` bins con ECE y tabla append-only `league_calibration_reviews` para auditar `calibration_reviewed=True` del Go-Live Gate.
7. **Q7 (Dependencias de API) — Aprobado:** añadir `fastapi>=0.115,<1.0`, `uvicorn>=0.30,<1.0` y `python-multipart>=0.0.9,<1.0` a `pyproject.toml`.
