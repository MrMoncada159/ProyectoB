# TASKS 06 — Paper Trading Orchestrator, Immutable Ledger, Go-Live Gate & FastAPI (`backend/services/`, `backend/api/`)

| Campo | Valor |
|---|---|
| ID | `06-paper-trading-tasks` |
| Spec asociada | `specs/06-paper-trading.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/06-paper-trading-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-21) |
| Fecha | 2026-12-21 |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 06` y `APROBADAS TASKS 06`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-06.1 — Dependencias FastAPI en `pyproject.toml` e instalación en `.venv`**
  - **Archivos:** `pyproject.toml`.
  - **Acción:** Añadir `fastapi>=0.115,<1.0`, `uvicorn>=0.30,<1.0` y `python-multipart>=0.0.9,<1.0` a `project.dependencies` (Q7 / ADR-0008) e instalar en `.venv`.
  - **Trazabilidad:** Spec 06 §10, §12 (Q7); ADR-0008.
  - **Verificación:** `.\.venv\Scripts\python.exe -c "import fastapi, uvicorn, multipart; from fastapi.testclient import TestClient; print(fastapi.__version__)"` termina con código `0`.

- [x] **TASK-06.2 — Excepciones de dominio y contratos Pydantic v2 `STRICT` (`backend/services/exceptions.py`, `contracts.py`)**
  - **Archivos:** `backend/services/exceptions.py`, `backend/services/contracts.py`.
  - **Acción:** Crear `exceptions.py` (solo docstrings, cero `pass`, re-exportando excepciones compartidas) y `contracts.py` con constantes (`GO_LIVE_MIN_SETTLED_SIGNALS = 200`, `PAPER_BANKROLL_BASE_UNITS = 100.0`, `CALIBRATION_DEFAULT_BINS = 10`, `LOG_LOSS_EPS = 1e-15`), enums (`SettlementOutcome`, `LeagueReadinessStatus`, `SignalStatus`) y los 11 contratos `STRICT`.
  - **Trazabilidad:** Constitución §2, §4; Spec 06 §2, §7.3, §12 (Q1, Q3, Q4, Q6).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/services/exceptions.py backend/services/contracts.py` termina con código `0`.

- [x] **TASK-06.3 — Liquidación exacta, CLV y métricas aisladas por liga (`settlement.py`, `metrics.py`)**
  - **Archivos:** `backend/services/settlement.py`, `backend/services/metrics.py`.
  - **Acción:** Implementar conversión bidireccional de signo en Spread `AWAY` (normalizando `-0.0 → 0.0`), `settle_signal_outcome` coherente al 100 % con Spec 01 (`HALF`/`INTEGER`/`QUARTER`, prohibiendo empate final), `compute_clv_pct`, equity/drawdown sobre `100.0` unidades base (`settled_at_utc < as_of_utc`), exposición diaria UTC, Yield/ROI, Log-Loss binario ponderado de 5 resultados, curva de calibración de 10 bins + ECE y `evaluate_go_live_gate` (4 condiciones simultáneas).
  - **Trazabilidad:** Constitución §2, §4; Spec 06 §6.1–§6.3, §12 (Q2, Q4, Q6).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/services/settlement.py backend/services/metrics.py` termina con código `0`.

- [x] **TASK-06.4 — Libro SQLite *append-only* con triggers (`backend/services/repository.py`)**
  - **Archivos:** `backend/services/repository.py`.
  - **Acción:** Crear `PaperTradingRepository` sobre `connect_sqlite` (WAL) con las 3 tablas (`paper_trading_signals`, `manual_gemini_audits`, `league_calibration_reviews`), índices y triggers `trg_pt_signals_no_delete` y `trg_pt_signals_immutable_snapshot`; implementar `insert_signal`, `get_signal_by_id`, `list_signals`, `settle_signal` (única escritura de cierre/liquidación), `record_manual_gemini_audit`, `list_manual_gemini_audits`, `record_calibration_review`, `get_latest_calibration_review` y `build_metrics_report` con aislamiento estricto por `league_id` y sanitización vía `SecretRedactor`.
  - **Trazabilidad:** Constitución §2, §4; Spec 06 §5, §12 (Q5, Q6).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/services/repository.py` termina con código `0`.

- [x] **TASK-06.5 — `SignalOrchestrator` y API pública (`orchestrator.py`, `__init__.py`)**
  - **Archivos:** `backend/services/orchestrator.py`, `backend/services/__init__.py`.
  - **Acción:** Implementar `analyze_game`, `analyze_slate` (orden determinista con actualización secuencial garantizando `SUM(stake_pct) <= 6.0` por día UTC) y `run_manual_gemini_audit` (integrando Specs 01–05, filtro opcional de líneas alternativas, cortacircuitos con drawdown/exposición reales, Gemini solo si `math_passed=True` salvo `manual_override=True`, `stake_pct = 0.0` fuera de `APROBAR`) y exportaciones explícitas en `__init__.py`.
  - **Trazabilidad:** Constitución §0, §2, §3, §4; Spec 06 §4.1, §4.2, §12 (Q1, Q3).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/services` termina con código `0`.

- [x] **TASK-06.6 — Capa API REST FastAPI (`backend/api/`)**
  - **Archivos:** `backend/api/schemas.py`, `backend/api/dependencies.py`, `backend/api/error_handlers.py`, `backend/api/routes.py`, `backend/api/app.py`, `backend/api/__init__.py`.
  - **Acción:** Implementar los 11 endpoints `/api/v1/...` (incluyendo multipart con imagen opcional en `/gemini/manual-audit` y cero rutas `PUT`/`PATCH`/`DELETE` sobre señales), `AppContainer` inyectable, DTOs estrictos (`extra="forbid"`, `allow_inf_nan=False`, validación UTC estricta) y handlers HTTP sanitizados con `SecretRedactor`.
  - **Trazabilidad:** Constitución §4; Spec 06 §7.1, §7.2, §12 (Q1).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/api` termina con código `0`.

- [x] **TASK-06.7 — Suites offline `tests/test_paper_trading.py` y `tests/test_api.py`**
  - **Archivos:** `tests/test_paper_trading.py`, `tests/test_api.py`.
  - **Acción:** Implementar escenarios `T01–T08`, todos los casos borde `E01–E24`, triggers SQLite directos, test cruzado liquidación ↔ Spec 01, Go-Live Gate con 200 señales, `TestClient` sobre los 11 endpoints + multipart y escáner estático AST/texto `T08` (con bloqueo total de `socket.socket` en `test_paper_trading.py` y bloqueo de `connect`/`connect_ex`/`create_connection`/`getaddrinfo` en `test_api.py` para permitir el *self-pipe* local de `TestClient` en Windows).
  - **Trazabilidad:** Spec 06 §8, §9, §11.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_paper_trading.py tests/test_api.py -v` 100 % verde y sin warnings.

- [x] **TASK-06.8 — Puerta DoD (10 comandos), cierre en `ROADMAP.md` y commit de Spec 06**
  - **Archivos:** `specs/ROADMAP.md`, `tasks/06-paper-trading-tasks.md` (solo si los 10 comandos pasan con código `0`).
  - **Acción:**
    1. `.\.venv\Scripts\pytest.exe -v`
    2. `.\.venv\Scripts\pytest.exe --cov=backend/services --cov-branch --cov-report=term-missing --cov-fail-under=90`
    3. `.\.venv\Scripts\pytest.exe --cov=backend/api --cov-branch --cov-report=term-missing --cov-fail-under=90`
    4. `.\.venv\Scripts\pytest.exe --cov=backend/gemini --cov-branch --cov-report=term-missing --cov-fail-under=85`
    5. `.\.venv\Scripts\pytest.exe --cov=backend/odds --cov-branch --cov-report=term-missing --cov-fail-under=85`
    6. `.\.venv\Scripts\pytest.exe --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90`
    7. `.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85`
    8. `.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90`
    9. `.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95`
    10. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api`
    11. Actualizar `specs/ROADMAP.md` marcando `06-paper-trading.md` como `[x] Completada`, hacer commit de Spec 06 y reportar salidas reales + `git log -8 --oneline`.
  - **Trazabilidad:** Constitución §1 DoD; Spec 06 §11; `specs/ROADMAP.md` §06.
  - **Verificación:** Los 10 comandos terminan con código `0`, sin warnings y cumpliendo todos los umbrales de cobertura y tipado.

---

## Kill Switch de ejecución
Si cualquier test falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Specs 01, 02, 03, 03b, 04, 05 o 06, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
