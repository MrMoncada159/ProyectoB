# PLAN 01 — Core Math (`backend/core_math/`)

| Campo | Valor |
|---|---|
| ID | `01-core-math-plan` |
| Spec asociada | `specs/01-core-math.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0002` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-21) |
| Fecha | 2026-12-20 |
| Cobertura exigida | ≥ 95 % líneas **y** ramas en `backend/core_math/` |

> **Regla SDD:** Ningún archivo de `.venv`, `pyproject.toml`, `backend/` ni `tests/` se crea hasta recibir `APROBADO PLAN 01` y `APROBADAS TASKS 01`.

---

## 1. Entorno y Toolchain (`.venv` + `pyproject.toml`)

El entorno global Python 3.12.10 del sistema no tiene `pydantic` ni `scipy` instalados. Por tanto, el primer paso de implementación creará un entorno virtual aislado y una configuración estricta en la raíz:

1. **Entorno virtual local:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install --upgrade pip
   .\.venv\Scripts\python.exe -m pip install "pydantic>=2.7,<3.0" "scipy>=1.11,<2.0" "pytest>=8.0,<10.0" "pytest-cov>=5.0,<8.0" "mypy>=1.10,<2.0"
   ```
   (`.venv/` ya está bloqueado en `.gitignore`.)

2. **Configuración en `pyproject.toml`:**
   ```toml
   [project]
   name = "basketball-value-engine"
   version = "0.1.0"
   requires-python = ">=3.12"
   dependencies = [
       "pydantic>=2.7,<3.0",
       "scipy>=1.11,<2.0",
   ]

   [project.optional-dependencies]
   dev = [
       "pytest>=8.0,<10.0",
       "pytest-cov>=5.0,<8.0",
       "mypy>=1.10,<2.0",
   ]

   [tool.pytest.ini_options]
   testpaths = ["tests"]
   pythonpath = ["."]
   filterwarnings = ["error"]

   [tool.coverage.run]
   source = ["backend/core_math"]
   branch = true

   [tool.coverage.report]
   fail_under = 95
   show_missing = true

   [tool.mypy]
   python_version = "3.12"
   strict = true
   plugins = ["pydantic.mypy"]
   warn_unreachable = true

   [[tool.mypy.overrides]]
   module = ["scipy", "scipy.*"]
   ignore_missing_imports = true
   ```
   - `filterwarnings = ["error"]` asegura que cualquier warning crítico o de deprecación rompa la suite (Constitución §1 DoD #1).
   - `branch = true` y `fail_under = 95` exigen cobertura ≥ 95 % tanto de líneas como de ramas.
   - `plugins = ["pydantic.mypy"]` habilita verificación estricta de contratos Pydantic v2.

---

## 2. Arquitectura de archivos a crear (tras aprobación)

| Archivo | Responsabilidad exacta | Imports externos permitidos |
|---|---|---|
| `pyproject.toml` | Metadatos del paquete, configuración de `pytest`, `coverage` y `mypy --strict`. | — |
| `backend/__init__.py` | Docstring de paquete raíz `backend`. | Ninguno |
| `backend/core_math/exceptions.py` | `CoreMathError`, `DegenerateProbabilityError`, `ConvergenceError` (solo docstrings; **sin la sentencia `pass`**). | Ninguno |
| `backend/core_math/contracts.py` | `STRICT`, tipos `Annotated` (`DecimalOdds`, `Probability`, `DegreesOfFreedom`), 6 `StrEnum`, 11 modelos Pydantic v2 con `@model_validator(mode="after")` y `@computed_field` `stake_pct`. | `enum`, `math`, `typing`, `pydantic` |
| `backend/core_math/devig.py` | Función `devig(inp: DevigInput) -> DevigResult` con `math.fsum`, rama sin margen (`|S − 1.0| ≤ 1e-12`), rama `PROPORTIONAL` y rama `POWER` (bracket doubling máx. 60 + `brentq`). | `math`, `scipy.optimize.brentq` |
| `backend/core_math/distributions.py` | Función `line_probabilities(inp: LineProbabilityInput) -> OutcomeProbabilities` para `NORMAL` y `STUDENT_T`, líneas `HALF`, `INTEGER` y `QUARTER`, con corrección de continuidad y estabilidad en colas. | `math`, `scipy.stats.norm`, `scipy.stats.t` |
| `backend/core_math/ev_kelly.py` | Funciones `fair_odds`, `expected_value`, `kelly_full_fraction`, `stake_decision`. Kelly cerrado en líneas medias/enteras, `brentq` en cuartos y evaluación exhaustiva de los 5 cortacircuitos. | `math`, `scipy.optimize.brentq` |
| `backend/core_math/__init__.py` | Re-exportación explícita vía `__all__` de enums, contratos, excepciones y las 6 funciones públicas (§7.2). | Módulos internos |
| `tests/test_core_math.py` | Suite completa: T01–T12 + T05b (§9), E01–E27 (§8), invariantes §10.1–§10.10 (incluye higiene AST/texto) y cobertura de ramas defensivas. | `ast`, `math`, `pathlib`, `re`, `pydantic`, `pytest` |

### Restricciones de pureza (Spec 01 §3 y §10.10)
Dentro de `backend/core_math/**/*.py`:
- **Prohibidos:** `requests`, `httpx`, `aiohttp`, `urllib`, `socket`, `sqlite3`, `sqlalchemy`, `os`, `dotenv`, `datetime`.
- **Prohibidos:** tokens `TODO`, `FIXME`, `NotImplementedError`, `except:`, o líneas cuyo contenido sea únicamente `pass`.

---

## 3. Diseño detallado por módulo

### 3.1 `contracts.py`
- `STRICT = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)`.
- `DecimalOdds = Annotated[float, Field(gt=1.0, le=1000.0)]`.
- `Probability = Annotated[float, Field(ge=0.0, le=1.0)]`.
- `DegreesOfFreedom = Annotated[float, Field(gt=2.0, le=1000.0)]`.
- `DevigInput`: `@model_validator(mode="after")` comprueba `math.fsum(1.0 / o for o in self.decimal_odds) >= 1.0 - 1e-12`.
- `DevigResult`: `overround: float = Field(ge=1.0 - 1e-12)`, `margin_pct: float = Field(ge=0.0)`. El validador verifica:
  - longitudes iguales entre `decimal_odds`, `implied_probabilities`, `fair_probabilities` y `fair_odds`;
  - `abs(math.fsum(fair_probabilities) - 1.0) <= 1e-12`;
  - `0.0 < p_i < 1.0` y `abs(fair_odds[i] * p_i - 1.0) <= 1e-12` para todo `i`;
  - rama sin margen (`abs(overround - 1.0) <= 1e-12`): `margin_pct == 0.0`, `fair_probabilities == implied_probabilities`, `fair_odds == decimal_odds`, `power_exponent == 1.0` (`POWER`) o `None` (`PROPORTIONAL`);
  - rama con margen (`overround > 1.0 + 1e-12`): `margin_pct > 0.0`, `fair_odds[i] > decimal_odds[i]` para todo `i`, `power_exponent > 1.0` (`POWER`) o `None` (`PROPORTIONAL`).
- `LineProbabilityInput`: valida compatibilidad `market`/`selection`, `line` múltiplo de `0.25` (`abs(4 * line - round(4 * line)) < 1e-9`), rieles de cordura D8 (`SPREAD`: `|line|, |mu| ≤ 60`; `TOTAL`: `50 ≤ line, mu ≤ 350`), y consistencia `distribution`/`df`.
- `LegProbabilities`: `stake_weight ∈ {1.0, 0.5}` y `abs(p_win + p_push + p_loss - 1.0) < 1e-9`.
- `OutcomeProbabilities`: `abs(math.fsum((p_win, p_half_win, p_push, p_half_loss, p_loss)) - 1.0) < 1e-9` y reglas estructurales exactas para `HALF`, `INTEGER` y `QUARTER` (incluyendo orden ascendente de líneas `(line - 0.25, line + 0.25)` y `stake_weight = 0.5`).
- `EVResult`: `abs(ev_pct - 100.0 * ev) < 1e-9` y coherencia de signo entre `ev` y `(decimal_odds - fair_odds)` con tolerancia `1e-12`.
- `StakeLimits`: defaults `0.25 / 0.02 / 0.06` con topes duros de la Constitución §2 y validador `max_stake_fraction <= max_daily_exposure_fraction`.
- `StakeDecision`: `@computed_field stake_pct -> 100.0 * stake_fraction`; validador comprueba `breakers` sin duplicados y en orden de declaración de `CircuitBreaker`, que `breakers != ()` implique `stake_fraction == 0.0` y ambos flags `False`, y `stake_fraction <= kelly_scaled_fraction + 1e-15`.

### 3.2 `devig.py`
- Calcula `implied = tuple(1.0 / o for o in inp.decimal_odds)` y `overround = math.fsum(implied)`.
- Si `abs(overround - 1.0) <= 1e-12`:
  - devuelve `margin_pct = 0.0`, `fair_probabilities = implied`, `fair_odds = inp.decimal_odds`, `power_exponent = 1.0 if inp.method is DevigMethod.POWER else None`.
- Si `overround > 1.0 + 1e-12`:
  - `margin_pct = 100.0 * (overround - 1.0)`.
  - `PROPORTIONAL`: `fair_p = tuple(pi / overround for pi in implied)`, `power_exponent = None`.
  - `POWER`: define `g(k) = math.fsum(pi ** k for pi in implied) - 1.0`. Busca `k_hi = 2.0` duplicando hasta `g(k_hi) < 0.0` (máximo 60 duplicaciones; si no converge → `ConvergenceError`). Resuelve raíz en `(1.0, k_hi)` con `scipy.optimize.brentq(g, 1.0, k_hi, xtol=1e-15, rtol=1e-15, maxiter=200)` (capturando `ValueError`/`RuntimeError` y relanzando como `ConvergenceError`). Normaliza `raw = tuple(pi ** k for pi in implied)`, `s = math.fsum(raw)`, `fair_p = tuple(x / s for x in raw)`.
  - `fair_odds = tuple(1.0 / p for p in fair_p)`.

### 3.3 `distributions.py`
- Clasificación exacta: `n = round(4.0 * inp.line)`, `rem = n % 4` (`0 → INTEGER`, `2 → HALF`, `1 | 3 → QUARTER`).
- Transformación interna `(z_mean, c)`:
  - `SPREAD + HOME`: `(+mu, +line)`
  - `SPREAD + AWAY`: `(-mu, +line)`
  - `TOTAL + OVER`: `(+mu, -line)`
  - `TOTAL + UNDER`: `(-mu, +line)`
- Evaluación de CDF/SF numéricamente estable usando `scipy.stats.norm` o `scipy.stats.t(df=df)`:
  - Helper `_leg_probs(z_mean, sigma, dist, df, c, is_integer)` con `t = -c`:
    - Si pierna media: `p_win = float(sf(t))`, `p_loss = float(cdf(t))`, `p_push = 0.0`.
    - Si pierna entera: `a = t - 0.5`, `b = t + 0.5`.
      - Si `b <= z_mean` (cola izquierda): `p_loss = float(cdf(a))`, `p_push = max(0.0, float(cdf(b)) - p_loss)`, `p_win = float(sf(b))`.
      - Si `a >= z_mean` (cola derecha): `p_win = float(sf(b))`, `p_push = max(0.0, float(sf(a)) - p_win)`, `p_loss = float(cdf(a))`.
      - Si `a < z_mean < b` (straddling la media): `p_loss = float(cdf(a))`, `p_win = float(sf(b))`, `p_push = max(0.0, 1.0 - p_loss - p_win)`.
- Descomposición de cuartos:
  - Evalúa las dos piernas con líneas de mercado ascendentes `l_lo = line - 0.25` y `l_hi = line + 0.25` y sus `c` internos correspondientes (`c_lo = -l_lo` si `TOTAL + OVER`, si no `l_lo`; análogo para `c_hi`).
  - Ambas piernas se guardan en `legs` con `stake_weight = 0.5` en orden `(l_lo, l_hi)`.
  - Identifica cuál pierna es la entera (`c_int`) y compara contra `c`:
    - Si `c_int < c` (equivalente a `c_int == c - 0.25`, pierna más difícil): `p_win = int_leg.p_win`, `p_half_win = int_leg.p_push`, `p_push = 0.0`, `p_half_loss = 0.0`, `p_loss = int_leg.p_loss`.
    - Si `c_int > c` (equivalente a `c_int == c + 0.25`, pierna más fácil): `p_win = int_leg.p_win`, `p_half_win = 0.0`, `p_push = 0.0`, `p_half_loss = int_leg.p_push`, `p_loss = int_leg.p_loss`.

### 3.4 `ev_kelly.py`
- `_effective_wl(probs)`: `w = probs.p_win + 0.5 * probs.p_half_win`, `l = probs.p_loss + 0.5 * probs.p_half_loss`. Si `w < 1e-12` o `l < 1e-12` → `DegenerateProbabilityError`.
- `fair_odds(probs)`: devuelve `1.0 + l / w`.
- `expected_value(inp)`: `b = inp.decimal_odds - 1.0`, `fo = fair_odds(inp.probabilities)`, `ev = w * b - l`, `ev_pct = 100.0 * ev`.
- `kelly_full_fraction(inp)`:
  - Calcula `ev_res = expected_value(inp)`. Si `ev_res.ev <= 0.0`: devuelve `0.0`.
  - Si `p_half_win == 0.0 and p_half_loss == 0.0` (medias/enteras): forma cerrada `(p_win * b - p_loss) / (b * (p_win + p_loss))`, acotada a `[0.0, 1.0]`.
  - Cuartos: define `g_prime(f) = p_win * b / (1.0 + f * b) + p_half_win * (0.5 * b) / (1.0 + 0.5 * f * b) - p_half_loss * 0.5 / (1.0 - 0.5 * f) - p_loss / (1.0 - f)`.
    - `hi = 1.0 - 1e-12`. Si `g_prime(hi) > 0.0`: devuelve `hi`.
    - Resuelve `brentq(g_prime, 0.0, hi, xtol=1e-14, rtol=1e-14, maxiter=200)` (errores → `ConvergenceError`).
- `stake_decision(inp)`:
  - Calcula `ev_res`, `k_full`, `k_scaled = inp.limits.kelly_fraction * k_full`, `remaining_daily = max(0.0, inp.limits.max_daily_exposure_fraction - inp.guards.daily_exposure_used_fraction)`.
  - Evalúa **todos** los 5 cortacircuitos en el orden fijo de `CircuitBreaker` (sin cortocircuito lógico):
    1. `MISSING_CRITICAL_DATA`: `not guards.critical_data_complete`
    2. `SIGMA_ABOVE_MAX`: `probabilities.sigma > guards.max_sigma_league`
    3. `EV_BELOW_MIN`: `ev_res.ev_pct < guards.min_ev_pct`
    4. `DRAWDOWN_LIMIT`: `guards.current_drawdown_fraction >= guards.max_drawdown_fraction`
    5. `DAILY_EXPOSURE_EXHAUSTED`: `remaining_daily <= 1e-12`
  - Si hay al menos un cortacircuito: `stake = 0.0`, `capped_by_max_stake = False`, `capped_by_daily = False`.
  - Si no: `stake = min(k_scaled, max_stake, remaining_daily)`; `capped_by_max_stake = k_scaled > max_stake`; `capped_by_daily = remaining_daily < min(k_scaled, max_stake)`.

---

## 4. Trampas técnicas identificadas y mitigaciones

| Trampa | Riesgo | Mitigación |
|---|---|---|
| Escalares `numpy.float64` de `scipy.stats` | Fallan con Pydantic `strict=True` y `mypy --strict` | Convertir toda salida numérica de SciPy con `float(...)` en el punto de captura. |
| Sentencia `pass` en excepciones | El escáner estático de §10.10 rechaza cualquier línea `pass` | Declarar clases de excepción con docstrings, nunca `pass`. |
| Orden de `legs` en `TOTAL OVER` de cuarto | En `OVER 220.25`, `220.0` (`c = −220.0`) es la pierna **más fácil** y `220.5` (`c = −220.5`) la **más difícil** (inverso a `SPREAD` y `UNDER`) | Ordenar `legs` por línea de mercado ascendente `(line − 0.25, line + 0.25)` y determinar `p_half_win` vs `p_half_loss` comparando `c_int` con `c`. |
| Cancelación catastrófica en colas extremas (`E16`) | `cdf(b) - cdf(a)` puede dar `0` o `-1e-17` cuando `z = 129` | Seleccionar `cdf` / `sf` según la posición de `[a, b]` respecto a `z_mean` y recortar `max(0.0, ...)`. |
| Ramas defensivas sin ejecutar | Bajar cobertura de ramas por debajo del 95 % | Añadir tests específicos con `monkeypatch` para `ConvergenceError` (bracket agotado y fallo de `brentq`), saturación de Kelly en `1.0 - 1e-12`, y fallos de validadores de salida construidos manualmente. |
| Precision en `overround == 1.0` | `1.0 / o` puede dar `1.0 ± 1e-16` en coma flotante | Usar `math.fsum` y umbral `1e-12` exacto de D5. |

---

## 5. Estrategia de pruebas (`tests/test_core_math.py`)

1. **Bloque A — Casos numéricos verificables (§9):** `T01`, `T02`, `T03`, `T04`, `T05`, `T05b` (sin margen), `T06–T10`, `T11a–T11d`, `T12a–T12e` con `pytest.approx(..., abs=1e-9)` (y `1e-12` donde exige la spec, p. ej. `T12b`).
2. **Bloque B — Casos borde (§8):** `E01–E27` completos (incluyendo `E06` con `(2.10, 2.10)` y `(2.0, 2.0000001)` y `E07` con `(2.0, 2.0)` y `(3.0, 3.0, 3.0)` en ambos métodos).
3. **Bloque C — Invariantes y defensivos (§10.1–§10.10):**
   - Mallas completas Normal y Student-t (`df=6`) para Spread y Total (suma = 1, ceros estructurales, suma por pierna).
   - Simetría Spread, complementariedad Total, monotonía, linealidad de cuartos, identidad EV, óptimo `|G'(f*)| < 1e-9`.
   - De-vig con y sin margen, inmutabilidad (`ValidationError` al mutar).
   - Higiene estática con `ast` + regex sobre `backend/core_math/**/*.py` (imports prohibidos, `TODO`, `FIXME`, `NotImplementedError`, `except:`, líneas `pass`).
   - Bloqueo de red durante los tests (fixture de `socket.socket` no invocado — costo \$0).
   - Ramas defensivas: `ConvergenceError` en `devig` (bracket / `brentq`) y en `kelly_full_fraction` (`brentq`), saturación en `1 - 1e-12`, y validadores de salida de `DevigResult`, `LegProbabilities`, `OutcomeProbabilities`, `EVResult`, `StakeDecision`.

---

## 6. Comandos de verificación (DoD obligatorio)

```powershell
.\.venv\Scripts\pytest.exe tests/test_core_math.py -v
.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95
.\.venv\Scripts\mypy.exe --strict backend/core_math
```

La Spec 01 solo pasará a `[x] Completada` en `specs/ROADMAP.md` cuando los 3 comandos terminen con código de salida `0` y sus salidas reales queden reportadas.

---

## 7. Riesgos y mitigaciones operativas

- **Kill switch:** si un test numérico falla dos iteraciones seguidas por la misma causa, se detiene y se solicita revisión de la Spec 01 (prohibido ajustar tests para pasar).
- **Dependencias SciPy:** si `pip` no encuentra rueda binaria o tarda en OneDrive, reportar antes de cambiar versión o instalar alternativas.
