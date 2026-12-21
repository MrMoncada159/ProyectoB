# TASKS 01 — Core Math (`backend/core_math/`)

| Campo | Valor |
|---|---|
| ID | `01-core-math-tasks` |
| Spec asociada | `specs/01-core-math.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/01-core-math-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-21) |
| Fecha | 2026-12-20 |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 01` y `APROBADAS TASKS 01`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-01.1 — Bootstrap de entorno `.venv` y `pyproject.toml`**
  - **Archivos:** `.venv/` (ignorado en Git), `pyproject.toml`.
  - **Acción:** Crear entorno virtual Python 3.12, instalar `pydantic>=2.7,<3.0`, `scipy>=1.11,<2.0`, `pytest>=8.0,<10.0`, `pytest-cov>=5.0,<8.0`, `mypy>=1.10,<2.0`; crear `pyproject.toml` según Plan 01 §1 (`filterwarnings = ["error"]`, `branch = true`, `fail_under = 95`, `mypy strict` + `pydantic.mypy`).
  - **Trazabilidad:** Constitución §1 DoD; Plan 01 §1.
  - **Verificación:** `.\.venv\Scripts\python.exe -c "import pydantic, scipy, pytest, mypy; print(pydantic.__version__, scipy.__version__, pytest.__version__, mypy.__version__)"` termina con código `0`.

- [x] **TASK-01.2 — Paquete base y excepciones numéricas**
  - **Archivos:** `backend/__init__.py`, `backend/core_math/exceptions.py`.
  - **Acción:** Crear docstring en `backend/__init__.py` e implementar `CoreMathError`, `DegenerateProbabilityError`, `ConvergenceError` usando solo docstrings (prohibida la sentencia `pass`).
  - **Trazabilidad:** Spec 01 §7.1, §10.10 (D6).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/core_math/exceptions.py` sin errores y sin línea `pass`.

- [x] **TASK-01.3 — Contratos Pydantic v2 estrictos e invariantes**
  - **Archivos:** `backend/core_math/contracts.py`.
  - **Acción:** Implementar `STRICT`, `DecimalOdds`, `Probability`, `DegreesOfFreedom`, los 6 `StrEnum` (`DevigMethod`, `MarketType`, `Selection`, `LineType`, `DistributionFamily`, `CircuitBreaker`) y los 11 modelos Pydantic v2 (`DevigInput`, `DevigResult`, `LineProbabilityInput`, `LegProbabilities`, `OutcomeProbabilities`, `EVInput`, `EVResult`, `StakeLimits`, `RiskGuards`, `StakeInput`, `StakeDecision`) con todos los `@model_validator(mode="after")` y `@computed_field` `stake_pct`, incluido el ajuste D5 (`overround >= 1.0 - 1e-12` y rama sin margen).
  - **Trazabilidad:** Spec 01 §4.1, §4.5, §5 (D5, D7, D8), §7.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/core_math/contracts.py` sin errores.

- [x] **TASK-01.4 — Motor de De-vigging (`PROPORTIONAL`, `POWER` y sin margen)**
  - **Archivos:** `backend/core_math/devig.py`.
  - **Acción:** Implementar `devig(inp: DevigInput) -> DevigResult`: `math.fsum` para `overround`; rama sin margen (`|S − 1.0| ≤ 1e-12` → `p = 1/odds`, `margin_pct = 0.0`, `power_exponent = 1.0` en `POWER` / `None` en `PROPORTIONAL`); rama `PROPORTIONAL`; rama `POWER` con bracket doubling (máx. 60 iteraciones → `ConvergenceError`), `brentq` (`xtol=1e-15, rtol=1e-15, maxiter=200`) y renormalización `π_i^k / fsum(π^k)`.
  - **Trazabilidad:** Spec 01 §5 (D5), §6.1, §9.1 (T01–T05b), §8 (E01–E07).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/core_math/devig.py` sin errores.

- [x] **TASK-01.5 — Motor de distribuciones Normal / Student-t y probabilidades por línea**
  - **Archivos:** `backend/core_math/distributions.py`.
  - **Acción:** Implementar `line_probabilities(inp: LineProbabilityInput) -> OutcomeProbabilities`: clasificación `HALF` / `INTEGER` / `QUARTER` por `round(4 * line) % 4`, transformación `(z_mean, c)`, corrección de continuidad estable en colas (`cdf`/`sf` según posición respecto a `z_mean`), conversión explícita `float(...)` desde SciPy, y descomposición asiática de cuartos con `legs` en orden ascendente de línea de mercado `(line - 0.25, line + 0.25)`.
  - **Trazabilidad:** Spec 01 §4.2–4.6, §5 (D1, D2, D3), §9.2–9.3 (T06–T11d), §8 (E08–E15).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/core_math/distributions.py` sin errores.

- [x] **TASK-01.6 — Cuota justa, EV, Kelly exacto, cortacircuitos y API pública**
  - **Archivos:** `backend/core_math/ev_kelly.py`, `backend/core_math/__init__.py`.
  - **Acción:** Implementar `fair_odds`, `expected_value`, `kelly_full_fraction` (forma cerrada en medias/enteras, `brentq` de `G'(f)` en cuartos con saturación en `1.0 - 1e-12` y `ConvergenceError`), y `stake_decision` (5 cortacircuitos evaluados todos en orden fijo de `CircuitBreaker`, `stake = 0` si se dispara alguno, flags `capped_by_max_stake`/`capped_by_daily`). Re-exportar la interfaz pública en `backend/core_math/__init__.py` con `__all__`.
  - **Trazabilidad:** Spec 01 §4.7, §5 (D4, D6, D9), §6.2–6.5, §7.2, §9.2–9.4 (T06–T12e), §8 (E16–E27).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/core_math` sin errores.

- [x] **TASK-01.7 — Suite completa de tests (`tests/test_core_math.py`)**
  - **Archivos:** `tests/test_core_math.py`.
  - **Acción:** Implementar:
    - **Bloque A:** Casos numéricos `T01–T05`, `T05b`, `T06–T10`, `T11a–T11d`, `T12a–T12e` (`abs=1e-9`; `T12b` `abs=1e-12`).
    - **Bloque B:** Todos los casos borde `E01–E27` (con `E06` y `E07` actualizados según D5).
    - **Bloque C:** Invariantes §10.1–§10.10 (mallas Normal y Student-t, simetría Spread, complementariedad Total, monotonía, linealidad de cuartos, identidad del EV, óptimo `|G'(f*)| < 1e-9`, de-vig con y sin margen, inmutabilidad, escáner AST/texto de higiene estática y bloqueo de red) + tests de ramas defensivas (`ConvergenceError` vía `monkeypatch`, saturación Kelly, validadores de salida).
  - **Trazabilidad:** Spec 01 §8, §9, §10, §11.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_core_math.py -v` 100 % verde sin warnings.

- [x] **TASK-01.8 — Puerta DoD, cierre en `ROADMAP.md` y commit de Spec 01**
  - **Archivos:** `specs/ROADMAP.md` (solo si el DoD pasa 100 %).
  - **Acción:**
    1. Ejecutar `.\.venv\Scripts\pytest.exe tests/test_core_math.py -v`.
    2. Ejecutar `.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95`.
    3. Ejecutar `.\.venv\Scripts\mypy.exe --strict backend/core_math`.
    4. Si y solo si los 3 pasan con código `0`, actualizar `specs/ROADMAP.md` marcando `01-core-math.md` como `[x] Completada`, hacer commit de Spec 01 y reportar las salidas reales.
  - **Trazabilidad:** Constitución §1 DoD; Spec 01 §11; `specs/ROADMAP.md` §01.
  - **Verificación:** Salida real de los 3 comandos con exit code `0` y cobertura ≥ 95 % líneas y ramas.

---

## Kill Switch de ejecución
Si cualquier test numérico `T01–T12` / `T05b` falla dos intentos seguidos por la misma causa, o requiere modificar un contrato/test aprobado, **DETENER** la ejecución e informar al usuario para decidir si se corrige la implementación o se enmienda la Spec 01.
