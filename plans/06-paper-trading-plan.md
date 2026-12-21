# PLAN 06 — Paper Trading Orchestrator, Immutable Ledger, Go-Live Gate & FastAPI (`backend/services/`, `backend/api/`)

| Campo | Valor |
|---|---|
| ID | `06-paper-trading-plan` |
| Spec asociada | `specs/06-paper-trading.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0008` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-21) |
| Fecha | 2026-12-21 |
| Cobertura exigida | ≥ 90 % líneas **y** ramas en `backend/services/` y `backend/api/` (≥ 95 % `core_math`, ≥ 90 % `leagues`, ≥ 85 % `adapters`, ≥ 90 % `modeling`, ≥ 85 % `odds`, ≥ 85 % `gemini`) |

> **Regla SDD:** Ningún archivo en `backend/`, `pyproject.toml` ni `tests/` se modifica o crea hasta recibir `APROBADO PLAN 06` y `APROBADAS TASKS 06`.

---

## 1. Entorno, dependencias y reutilización

1. **Nuevas dependencias en `pyproject.toml` (ratificadas §12 Q7 / ADR-0008):**
   - `fastapi>=0.115,<1.0`
   - `uvicorn>=0.30,<1.0`
   - `python-multipart>=0.0.9,<1.0`
   - Instalación en `.venv` vía `.\.venv\Scripts\pip.exe install -e ".[dev]"` (o instalación directa y verificación de versiones).
2. **Cero cambios en `.env.example`, `configs/leagues/*.yaml` ni en los 6 paquetes cerrados:**
   - No se modifica `backend/core_math/`, `backend/leagues/`, `backend/adapters/`, `backend/modeling/`, `backend/odds/` ni `backend/gemini/`.
   - Reutilización íntegra de contratos, `connect_sqlite`, `SecretRedactor`, `FeatureBuilder`/`project`, `match_odds_events_to_games`, `OddsSnapshotRepository`, `GeminiContextClient` y `resolve_signal_verdict`.

---

## 2. Arquitectura modular (`backend/services/`, `backend/api/` y `tests/`)

| Archivo | Responsabilidad exacta |
|---|---|
| `backend/services/exceptions.py` | `PaperTradingError`, `SignalNotFoundError`, `SignalAlreadySettledError`, `SignalImmutabilityError`, `ModelUnavailableError`, `InvalidSettlementError` (solo docstrings, **cero `pass`**) + re-exportación de excepciones compartidas de Specs 03 y 05. |
| `backend/services/contracts.py` | Constantes (`GO_LIVE_MIN_SETTLED_SIGNALS = 200`, `PAPER_BANKROLL_BASE_UNITS = 100.0`, `CALIBRATION_DEFAULT_BINS = 10`, `LOG_LOSS_EPS = 1e-15`), enums (`SettlementOutcome`, `LeagueReadinessStatus`, `SignalStatus`) y 11 contratos Pydantic v2 `STRICT` (`SettlementCalculation`, `SignalRecord`, `ManualGeminiAuditRecord`, `CalibrationReviewRecord`, `CalibrationBin`, `GoLiveGateStatus`, `LeagueMetricsReport`, `GameAnalysisResult`, `SlateAnalysisResult`, `ProviderQuotaStatus`, `SystemStatusReport`). |
| `backend/services/settlement.py` | Conversión bidireccional de signo (`selection_line_from_consensus` y `consensus_line_from_selection`, normalizando `-0.0 → 0.0`), `settle_signal_outcome(...)` (5 estados en `HALF`/`INTEGER`/`QUARTER`, prohibiendo empate `home_score == away_score`) y `compute_clv_pct(...)`. |
| `backend/services/metrics.py` | Funciones puras aisladas por `league_id`: `compute_equity_and_drawdown`, `compute_daily_exposure_fraction`, `compute_mean_clv_pct`, `compute_yield_pct`, `compute_binary_log_loss_pair`, `compute_calibration_curve` (10 bins + ECE) y `evaluate_go_live_gate` (4 condiciones simultáneas). |
| `backend/services/repository.py` | `PaperTradingRepository` sobre `connect_sqlite` (WAL): 3 tablas (`paper_trading_signals` con triggers `trg_pt_signals_no_delete` y `trg_pt_signals_immutable_snapshot`, `manual_gemini_audits`, `league_calibration_reviews`), `insert_signal`, `get_signal_by_id`, `list_signals`, `settle_signal` (única escritura de cierre/liquidación), `record_manual_gemini_audit`, `list_manual_gemini_audits`, `record_calibration_review`, `get_latest_calibration_review` y `build_metrics_report`. |
| `backend/services/orchestrator.py` | `SignalOrchestrator`: `analyze_game` (guardias `as_of_utc` / `fit_as_of_utc` / `LeagueIsolationError`, proyección causal, filtro opcional de líneas alternativas, drawdown y exposición reales, Kelly con cortacircuitos, regla estricta de Gemini solo si `math_passed=True` salvo `manual_override=True`, persistencia inmediata), `analyze_slate` (orden determinista garantizando `SUM(stake_pct) <= 6.0` por día UTC) y `run_manual_gemini_audit` (registro en `manual_gemini_audits` sin mutar señales). |
| `backend/services/__init__.py` | Re-exportación explícita vía `__all__`. |
| `backend/api/schemas.py` | DTOs FastAPI (`ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)`, `@field_validator` UTC estricto y rechazo de `bool` en enteros) para todos los requests/responses de `/api/v1/...`. |
| `backend/api/dependencies.py` | Contenedor inyectable `AppContainer` (`env_settings`, `redactor`, `cache_store`, `stats_repo`, `odds_repo`, `paper_repo`, `orchestrator`, `league_configs`, `odds_client`, `gemini_client`, `model_provider`, `game_provider`, `clock_fn`) — cero estado global mutable entre tests. |
| `backend/api/error_handlers.py` | Registro de handlers globales mapeando excepciones de dominio a HTTP `400`/`404`/`409`/`422`/`429`/`502`/`503`/`500` con `{"error_code": ..., "message": ...}` sanitizado vía `SecretRedactor`. |
| `backend/api/routes.py` | Los 11 endpoints REST `/api/v1/...` (incluyendo subida multipart de imagen opcional en `/gemini/manual-audit`, cero rutas `PUT`/`PATCH`/`DELETE` sobre señales). |
| `backend/api/app.py` | Fábrica `create_app(container: AppContainer) -> FastAPI`. |
| `backend/api/__init__.py` | Re-exportación explícita vía `__all__`. |
| `tests/test_paper_trading.py` | Suite offline (`socket.socket` bloqueado) cubriendo `T01–T05`, `T07`, `T08` (parte `services`) y casos borde de dominio/SQLite (`E01–E18`, `E23`). |
| `tests/test_api.py` | Suite offline (`TestClient` con tráfico saliente/DNS bloqueado) cubriendo `T06`, `T08` (parte `api`) y casos borde HTTP/multipart (`E12`, `E17`, `E19–E22`, `E24`). |

---

## 3. Reglas exactas de detalle y trampas técnicas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| Signo de línea Spread `AWAY` entre Spec 04 y Spec 01 | Liquidar o calcular probabilidad con signo invertido en apuestas visitante | Centralizar en `settlement.py` `selection_line_from_consensus` (`-consensus.line` para `SPREAD + AWAY`, normalizando `-0.0 → 0.0`) y `consensus_line_from_selection` (para consultar `OddsSnapshotRepository.capture_closing_line`). |
| Snapshot incompleto (`critical_data_complete=False`) | Invocar `line_probabilities` sin proyección o llamar a Gemini | No invocar `line_probabilities` ni Gemini; persistir `fair_odds=None`, `model_prob=None`, `ev_pct=0.0`, `recommended_stake_pct=0.0`, `stake_pct=0.0`, `breakers=(MISSING_CRITICAL_DATA,)`, `gemini_json=None`, `verdict=DESCARTAR`. |
| Inmutabilidad SQLite + triggers | Una actualización parcial o borrado SQL directo corrompe el histórico | Triggers `trg_pt_signals_no_delete` y `trg_pt_signals_immutable_snapshot` con `RAISE(ABORT, ...)`; `settle_signal` valida existencia (`SignalNotFoundError`) y `settled_at_utc is None` (`SignalAlreadySettledError`) antes del `UPDATE`, y captura `sqlite3.IntegrityError` traduciéndolo a `SignalImmutabilityError` / `SignalAlreadySettledError`. |
| Anti-leakage de modelo, drawdown y calibración | Usar un modelo entrenado con futuro o liquidaciones `>= as_of_utc` | Exigir `fitted_model.fit_as_of_utc <= as_of_utc` y `as_of_utc <= game.tipoff_utc` (`DataLeakageError`); drawdown y métricas filtran `settled_at_utc < as_of_utc`; `get_latest_calibration_review` filtra `reviewed_at_utc < as_of_utc`. |
| Exposición diaria `<= 6.0 %` en `analyze_slate` | Dos partidos de la misma jornada leen `daily_exposure=0` simultáneamente | Ordenar deterministamente por `(tipoff_utc, game_id, market, is_alternate, line, selection)` y persistir cada señal inmediatamente antes de evaluar la siguiente. |
| `socket.socket` y `TestClient` en Windows Python 3.12 | Bloquear `socket.socket` rompe el *self-pipe* interno (`socket.socketpair()`) de `anyio`/`asyncio` | En `tests/test_paper_trading.py` mantener bloqueo total de `socket.socket`. En `tests/test_api.py` bloquear `socket.socket.connect`, `socket.socket.connect_ex`, `socket.create_connection` y `socket.getaddrinfo` (cero tráfico externo o DNS, *self-pipe* local operativo). |
| DTOs FastAPI estrictos y validación multipart | Aceptar campos extra, `NaN`, `bool` como `int`, o imágenes corruptas | `ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)`, `@field_validator` usando `validate_as_of_utc`, y construcción explícita de `ImageAttachment` desde `UploadFile` (`<= 4_194_304` bytes + *magic bytes*), devolviendo HTTP `422` ante error. |
| Redacción de secretos en FastAPI | Fuga de claves en mensajes `429`/`502`/`503`/`500` | `AppContainer.redactor` sanitiza todas las respuestas de `error_handlers.py`; `500` devuelve mensaje genérico sin traceback; `/api/v1/system/status` jamás expone valores de `.env`. |

---

## 4. Estrategia de pruebas (`tests/test_paper_trading.py`, `tests/test_api.py`)

- **Escenarios `T01–T08`:**
  - `T01`: e2e offline para `nba`, `euroleague`, `ncaab` con modelos entrenados sobre fixtures de Spec 03b, `MockOddsClient` y `MockGeminiClient`.
  - `T02`: test cruzado exhaustivo `E[pnl_per_unit] == expected_value().ev` (`< 1e-12`) en `HALF`/`INTEGER`/`QUARTER`, `SPREAD`/`TOTAL`, `NORMAL`/`STUDENT_T`.
  - `T03`: triggers SQLite ante `UPDATE` de cada columna de snapshot, doble liquidación y `DELETE`.
  - `T04`: topes `2.0 %` / `6.0 %` en `analyze_slate` y cortacircuito `DRAWDOWN_LIMIT`.
  - `T05`: Go-Live Gate con 200 señales (4 negativas + 1 positiva), Log-Loss modelo vs. mercado excluyendo `PUSH`, 10 bins + ECE y aislamiento entre ligas.
  - `T06`: `TestClient` sobre los 11 endpoints `/api/v1/...`, subida multipart PNG real, códigos `404`/`405`/`409`/`422`/`429`/`502`/`503`/`500` y cero secretos.
  - `T07`: auditoría temporal `as_of_utc` (`DataLeakageError` en modelo futuro, señal post-tipoff y exclusión de liquidaciones futuras).
  - `T08`: escáner estático AST + texto sobre `backend/services/**/*.py` y `backend/api/**/*.py`.
- **Casos borde `E01–E24` y ramas defensivas:** cobertura explícita para superar ≥ 90 % en líneas y ramas tanto en `backend/services/` como en `backend/api/`.

---

## 5. Comandos obligatorios de verificación (DoD Spec 06)

```powershell
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\pytest.exe --cov=backend/services --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/api --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/gemini --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/odds --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95
.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api
```

La Spec 06 solo pasará a `[x] Completada` en `specs/ROADMAP.md` cuando los 10 comandos terminen con código `0` y sus salidas reales queden reportadas.

---

## 6. Kill Switch
Si cualquier test falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Specs 01, 02, 03, 03b, 04, 05 o 06, se **DETIENE** la ejecución de inmediato y se solicita aprobación al usuario antes de continuar.
