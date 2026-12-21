# SPEC 01 — Core Math (`backend/core_math/`)

| Campo | Valor |
|---|---|
| ID | `01-core-math` |
| Estado | 🟢 APROBADA (2026-12-20) |
| Versión | 1.1.0 |
| Fecha | 2026-12-20 |
| Dependencias | Ninguna |
| Constitución | §0, §1 (SDD, DoD), §2 (invariantes, Kelly, límites) |
| ADR | ADR-0002 (Aceptada) |
| Cobertura mínima | ≥ 95 % líneas **y** ramas en `backend/core_math/` |
| Tests obligatorios | `tests/test_core_math.py` |

## 1. Objetivo
Biblioteca de matemática pura, determinista y tipada que:
1. convierte cuotas de mercado en probabilidades limpias (de-vigging proporcional y Power);
2. convierte una proyección `(mu, sigma)` en probabilidades de liquidación para Spread y Total (Normal y Student-t) en líneas medias, enteras y cuartos;
3. deriva cuota justa, EV y EV% exactos con push y medias liquidaciones;
4. calcula el stake Kelly exacto, fraccional (0.25×) con topes de 2 % por apuesta y 6 % por jornada y cortacircuitos.

## 2. Alcance
- De-vigging para mercados de `n ∈ [2, 20]` resultados.
- Probabilidades por línea para `SPREAD` (HOME/AWAY) y `TOTAL` (OVER/UNDER).
- Familias `NORMAL` y `STUDENT_T`.
- Cuota justa, EV, EV%, Kelly completo, Kelly fraccional, topes y 5 cortacircuitos.
- Contratos Pydantic v2 de entrada y salida con invariantes validados en el propio modelo.

## 3. No-Alcance (prohibido en esta spec)
- **Cero red:** sin `requests`, `httpx`, `aiohttp`, `urllib`, `socket`.
- **Cero persistencia / entorno:** sin `sqlite3`, `sqlalchemy`, lectura/escritura de archivos, `os`, `dotenv`.
- **Cero reloj:** sin `datetime`; no existe `as_of_utc` aquí porque no hay datos temporales (la guardia temporal vive en 03+).
- No estima `mu` ni `sigma` (lo hace el modelo de proyección, `03b-projection-model.md`): los recibe como entrada.
- No lee YAML de ligas (02): los límites llegan como parámetros explícitos.
- No calcula drawdown ni exposición acumulada (06): los recibe ya calculados.
- No hay `MOCK_MODE`: no existe nada externo que simular.
- Dependencias permitidas: biblioteca estándar, `pydantic>=2.7`, `scipy>=1.11` (solo `scipy.stats.norm`, `scipy.stats.t`, `scipy.optimize.brentq`).

## 4. Convenciones

### 4.1 Unidades
- `*_fraction` ∈ [0, 1] → `0.02` = 2 % de banca. `*_pct` en puntos porcentuales → `7.2` = 7.2 %.
- Cuotas decimales (europeas) en el rango `(1.0, 1000.0]`.
- `ev` = beneficio neto esperado por unidad apostada; `ev_pct = 100 · ev`.

### 4.2 Signos
- `SPREAD`: `mu` = margen esperado del local (puntos local − puntos visitante). `line` = hándicap aplicado a la selección (`HOME −4.5`: el local cede 4.5; `AWAY +4.5`: el visitante recibe 4.5).
- `TOTAL`: `mu` = total esperado de puntos del partido; `line` = línea de total.

### 4.3 Variable de liquidación interna
Se define una variable entera `Z` y un hándicap interno `c`. Una pierna **gana** si `Z + c > 0`, es **push** si `Z + c = 0` y **pierde** si `Z + c < 0`.

| Mercado | Selección | Media de `Z` | `c` |
|---|---|---|---|
| SPREAD | HOME | `+mu` | `+line` |
| SPREAD | AWAY | `−mu` | `+line` |
| TOTAL | OVER | `+mu` | `−line` |
| TOTAL | UNDER | `−mu` | `+line` |

`F(x)` = CDF de la familia con `loc = media de Z`, `scale = sigma` (y `df` para Student-t). Ambas familias son simétricas, por lo que la reflexión es exacta.

### 4.4 Discretización (corrección de continuidad)
Los marcadores son enteros: `P(Z = n) = F(n + 0.5) − F(n − 0.5)`. Con `t = −c`:
- **Pierna media** (`t ∈ ℤ + 0.5`): `p_win = 1 − F(t)`, `p_loss = F(t)`, `p_push = 0`.
- **Pierna entera** (`t ∈ ℤ`): `p_win = 1 − F(t + 0.5)`, `p_push = F(t + 0.5) − F(t − 0.5)`, `p_loss = F(t − 0.5)`.
- Se permite usar la función de supervivencia (`sf`) en lugar de `1 − F`.

### 4.5 Clasificación de la línea
`n = round(4 · line)`. Si `|4 · line − n| ≥ 1e-9` → `ValidationError`. Con `n mod 4` (módulo de Python, siempre ≥ 0): `0 → INTEGER`, `2 → HALF`, `1 ó 3 → QUARTER`.

### 4.6 Cuartos de línea (liquidación parcial)
La línea `q` se divide en dos piernas de stake 0.5: `q − 0.25` y `q + 0.25` (una entera y una media). Sean `c1 = c − 0.25` (pierna más difícil) y `c2 = c + 0.25`:
- **`c1` entera** (p. ej. `HOME −4.75` → piernas −5.0 / −4.5; `UNDER 220.25`): `p_win = p_win(c1)`, `p_half_win = p_push(c1)`, `p_loss = p_loss(c1)`, `p_push = p_half_loss = 0`.
- **`c1` media** (p. ej. `HOME −4.25` → piernas −4.5 / −4.0; `OVER 220.25`): `p_win = p_win(c2)`, `p_half_loss = p_push(c2)`, `p_loss = p_loss(c2)`, `p_push = p_half_win = 0`.
- `legs` se ordenan por `line` de mercado ascendente.

### 4.7 Retorno neto por unidad apostada (cuota `o`, `b = o − 1`)

| Resultado | full win | half win | push | half loss | full loss |
|---|---|---|---|---|---|
| Retorno | `b` | `b / 2` | `0` | `−0.5` | `−1` |

## 5. Decisiones de diseño

| ID | Decisión |
|---|---|
| D1 | Discretización con corrección de continuidad (§4.4): habilita `p_push > 0` en líneas enteras. |
| D2 | `sigma` es el parámetro de **escala** (Normal: desviación típica; Student-t: escala, DE = σ·√(df/(df−2))). |
| D3 | Cuartos = dos piernas de 0.5 stake (convención asiática, §4.6). |
| D4 | Kelly exacto: maximiza el crecimiento logarítmico esperado con los 5 resultados (§6.4). |
| D5 | Mercados con overround < `1.0 − 1e-12` se rechazan (`ValidationError`). Si `|overround − 1.0| ≤ 1e-12` (mercado sin margen), se devuelve `p = 1 / odds` sin modificar (`fair_probabilities = implied_probabilities`, `fair_odds = decimal_odds`, `margin_pct = 0.0`, `power_exponent = 1.0` en `POWER` o `None` en `PROPORTIONAL`). Si `overround > 1.0 + 1e-12`, cada `fair_odds[i] > decimal_odds[i]` estrictamente (Constitución §2). |
| D6 | Entrada inválida → `pydantic.ValidationError`. Fallo numérico → subclase de `CoreMathError`. Condición de negocio → stake 0 con cortacircuito (sin excepción). |
| D7 | Modelos inmutables y estrictos: `ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)`. En modo estricto los enums y tuplas se pasan como instancias (`Selection.HOME`, `(1.90, 1.90)`) y `bool` no se acepta como número. |
| D8 | Rieles de cordura: cuotas `(1, 1000]`; `sigma ∈ (0, 50]`; `df ∈ (2, 1000]`; SPREAD `|line| ≤ 60` y `|mu| ≤ 60`; TOTAL `line, mu ∈ [50, 350]`. |
| D9 | Cortacircuito de drawdown con `>=` (conservador). Cortacircuitos evaluados todos (sin cortocircuito lógico) para auditoría. |

## 6. Fórmulas normativas

### 6.1 De-vigging
- `π_i = 1 / o_i`; `S = fsum(π)` (overround).
- Validación: `S ≥ 1.0 − 1e-12`; si `S < 1.0 − 1e-12` → `ValidationError` (arbitraje / suma implícita < 1).
- **Caso sin margen (`|S − 1.0| ≤ 1e-12`):** `margin_pct = 0.0`; `fair_probabilities = implied_probabilities` (`p_i = 1 / o_i` sin modificar); `fair_odds = decimal_odds`; `power_exponent = 1.0` (`POWER`) o `None` (`PROPORTIONAL`).
- **Caso con margen (`S > 1.0 + 1e-12`):** `margin_pct = 100 · (S − 1)`:
  - **Proporcional:** `p_i = π_i / S`; `power_exponent = None`.
  - **Power:** `k > 1` tal que `Σ π_i^k = 1`. Bracket `[1, k_hi]` con `k_hi = 2` duplicado hasta `g(k_hi) < 0` (máx. 60 duplicaciones, si no → `ConvergenceError`); raíz con tolerancia ≤ `1e-14` en `k`; después `p_i = π_i^k / fsum(π^k)`; `power_exponent = k`.
  - `fair_odds_i = 1 / p_i` (estrictamente `> o_i`).

### 6.2 Cuota justa
`W = p_win + p_half_win / 2`, `L = p_loss + p_half_loss / 2`.
`fair_odds = 1 + L / W`. Requiere `W ≥ 1e-12` y `L ≥ 1e-12`; si no → `DegenerateProbabilityError`.
(Línea media: `fair_odds = 1 / p_win`.)

### 6.3 EV
`ev = W · b − L`, con identidad obligatoria `ev = W · (o − fair_odds)`; `ev_pct = 100 · ev`.

### 6.4 Kelly completo
`G'(f) = p_win·b/(1 + f·b) + p_half_win·(b/2)/(1 + f·b/2) − p_half_loss·(1/2)/(1 − f/2) − p_loss/(1 − f)`.
- `ev ≤ 0` → `f* = 0`.
- `p_half_win = p_half_loss = 0` (líneas media y entera): forma cerrada exacta `f* = (p_win·b − p_loss) / (b · (p_win + p_loss))`.
- Cuartos: raíz única de `G'(f) = 0` en `(0, 1)` (Brent o bisección, tolerancia ≤ `1e-12`). Si `G'(1 − 1e-12) > 0` → `f* = 1 − 1e-12`. Sin convergencia en 200 iteraciones → `ConvergenceError`.

### 6.5 Stake fraccional y cortacircuitos
- `kelly_scaled = kelly_fraction · f*`.
- `remaining_daily = max(0, max_daily_exposure_fraction − daily_exposure_used_fraction)`.
- Cortacircuitos, en este orden fijo:
  1. `MISSING_CRITICAL_DATA` si `critical_data_complete is False`.
  2. `SIGMA_ABOVE_MAX` si `probabilities.sigma > max_sigma_league`.
  3. `EV_BELOW_MIN` si `ev_pct < min_ev_pct` (como `min_ev_pct > 0`, todo `EV ≤ 0` lo activa).
  4. `DRAWDOWN_LIMIT` si `current_drawdown_fraction >= max_drawdown_fraction`.
  5. `DAILY_EXPOSURE_EXHAUSTED` si `remaining_daily ≤ 1e-12`.
- Con algún cortacircuito: `stake_fraction = 0`, `capped_by_max_stake = capped_by_daily = False`.
- Sin cortacircuitos: `stake_fraction = min(kelly_scaled, max_stake_fraction, remaining_daily)`; `capped_by_max_stake = kelly_scaled > max_stake_fraction`; `capped_by_daily = remaining_daily < min(kelly_scaled, max_stake_fraction)`.
- `kelly_full_fraction` y `kelly_scaled_fraction` se reportan siempre (auditoría), aunque el stake sea 0.

## 7. Contratos Pydantic v2

```python
from enum import StrEnum
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

STRICT = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)

DecimalOdds = Annotated[float, Field(gt=1.0, le=1000.0)]
Probability = Annotated[float, Field(ge=0.0, le=1.0)]
DegreesOfFreedom = Annotated[float, Field(gt=2.0, le=1000.0)]

class DevigMethod(StrEnum):
    PROPORTIONAL = "proportional"
    POWER = "power"

class MarketType(StrEnum):
    SPREAD = "spread"
    TOTAL = "total"

class Selection(StrEnum):
    HOME = "home"
    AWAY = "away"
    OVER = "over"
    UNDER = "under"

class LineType(StrEnum):
    HALF = "half"
    INTEGER = "integer"
    QUARTER = "quarter"

class DistributionFamily(StrEnum):
    NORMAL = "normal"
    STUDENT_T = "student_t"

class CircuitBreaker(StrEnum):          # el orden de declaración es el orden de reporte
    MISSING_CRITICAL_DATA = "missing_critical_data"
    SIGMA_ABOVE_MAX = "sigma_above_max"
    EV_BELOW_MIN = "ev_below_min"
    DRAWDOWN_LIMIT = "drawdown_limit"
    DAILY_EXPOSURE_EXHAUSTED = "daily_exposure_exhausted"

# ---------- De-vigging ----------
class DevigInput(BaseModel):
    model_config = STRICT
    decimal_odds: tuple[DecimalOdds, ...] = Field(min_length=2, max_length=20)
    method: DevigMethod
    # model_validator(after): fsum(1/o) >= 1.0 - 1e-12

class DevigResult(BaseModel):
    model_config = STRICT
    method: DevigMethod
    decimal_odds: tuple[DecimalOdds, ...]
    implied_probabilities: tuple[Probability, ...]
    overround: float = Field(ge=1.0 - 1e-12)
    margin_pct: float = Field(ge=0.0)
    fair_probabilities: tuple[Probability, ...]
    fair_odds: tuple[float, ...]
    power_exponent: float | None
    # model_validator(after):
    #   longitudes iguales; |fsum(fair_probabilities) − 1| <= 1e-12; 0 < p_i < 1;
    #   |fair_odds[i]·p_i − 1| <= 1e-12 para todo i;
    #   si |overround − 1.0| <= 1e-12:
    #     margin_pct == 0.0; fair_probabilities == implied_probabilities;
    #     fair_odds == decimal_odds;
    #     POWER ⇒ power_exponent == 1.0; PROPORTIONAL ⇒ power_exponent is None
    #   si overround > 1.0 + 1e-12:
    #     margin_pct > 0.0; fair_odds[i] > decimal_odds[i] para todo i;
    #     POWER ⇒ power_exponent > 1.0; PROPORTIONAL ⇒ power_exponent is None

# ---------- Probabilidades por línea ----------
class LineProbabilityInput(BaseModel):
    model_config = STRICT
    market: MarketType
    selection: Selection
    line: float
    mu: float
    sigma: float = Field(gt=0.0, le=50.0)
    distribution: DistributionFamily
    df: DegreesOfFreedom | None = None
    # model_validator(after):
    #   SPREAD ⇒ selection ∈ {HOME, AWAY}; TOTAL ⇒ selection ∈ {OVER, UNDER}
    #   line múltiplo de 0.25 (§4.5)
    #   SPREAD ⇒ |line| ≤ 60 y |mu| ≤ 60; TOTAL ⇒ 50 ≤ line ≤ 350 y 50 ≤ mu ≤ 350
    #   STUDENT_T ⇒ df is not None; NORMAL ⇒ df is None

class LegProbabilities(BaseModel):
    model_config = STRICT
    line: float                  # línea de mercado de la pierna
    stake_weight: float          # 1.0 (media/entera) o 0.5 (cada pierna de un cuarto)
    p_win: Probability
    p_push: Probability
    p_loss: Probability
    # model_validator(after): |p_win + p_push + p_loss − 1| < 1e-9; stake_weight ∈ {1.0, 0.5}

class OutcomeProbabilities(BaseModel):
    model_config = STRICT
    market: MarketType
    selection: Selection
    line: float
    line_type: LineType
    distribution: DistributionFamily
    mu: float
    sigma: float = Field(gt=0.0, le=50.0)
    df: DegreesOfFreedom | None
    p_win: Probability           # ganancia completa
    p_half_win: Probability
    p_push: Probability
    p_half_loss: Probability
    p_loss: Probability          # pérdida completa
    legs: tuple[LegProbabilities, ...]
    # model_validator(after):
    #   |fsum(p_win, p_half_win, p_push, p_half_loss, p_loss) − 1| < 1e-9
    #   HALF    ⇒ p_half_win = p_push = p_half_loss = 0.0; 1 pierna (weight 1.0, p_push = 0.0)
    #   INTEGER ⇒ p_half_win = p_half_loss = 0.0; 1 pierna (weight 1.0)
    #   QUARTER ⇒ p_push = 0.0; p_half_win = 0.0 o p_half_loss = 0.0;
    #             2 piernas (weight 0.5) con líneas (line − 0.25, line + 0.25) en ese orden

# ---------- Precio y EV ----------
class EVInput(BaseModel):
    model_config = STRICT
    probabilities: OutcomeProbabilities
    decimal_odds: DecimalOdds

class EVResult(BaseModel):
    model_config = STRICT
    decimal_odds: DecimalOdds
    fair_odds: float = Field(gt=1.0)
    ev: float = Field(ge=-1.0)
    ev_pct: float
    # model_validator(after): |ev_pct − 100·ev| < 1e-9;
    #   signo de ev coherente con signo de (decimal_odds − fair_odds) (tolerancia 1e-12)

# ---------- Stake ----------
class StakeLimits(BaseModel):
    model_config = STRICT
    kelly_fraction: float = Field(default=0.25, gt=0.0, le=0.25)
    max_stake_fraction: float = Field(default=0.02, gt=0.0, le=0.02)
    max_daily_exposure_fraction: float = Field(default=0.06, gt=0.0, le=0.06)
    # model_validator(after): max_stake_fraction ≤ max_daily_exposure_fraction

class RiskGuards(BaseModel):
    model_config = STRICT
    min_ev_pct: float = Field(gt=0.0, le=100.0)
    max_sigma_league: float = Field(gt=0.0, le=50.0)
    critical_data_complete: bool
    current_drawdown_fraction: float = Field(ge=0.0, le=1.0)
    max_drawdown_fraction: float = Field(gt=0.0, le=1.0)
    daily_exposure_used_fraction: float = Field(ge=0.0, le=1.0)

class StakeInput(BaseModel):
    model_config = STRICT
    probabilities: OutcomeProbabilities
    decimal_odds: DecimalOdds
    guards: RiskGuards
    limits: StakeLimits = Field(default_factory=StakeLimits)

class StakeDecision(BaseModel):
    model_config = STRICT
    ev: EVResult
    kelly_full_fraction: float = Field(ge=0.0, le=1.0)
    kelly_scaled_fraction: float = Field(ge=0.0, le=0.25)
    stake_fraction: float = Field(ge=0.0, le=0.02)
    breakers: tuple[CircuitBreaker, ...]
    capped_by_max_stake: bool
    capped_by_daily: bool

    @computed_field
    @property
    def stake_pct(self) -> float:
        return 100.0 * self.stake_fraction
    # model_validator(after): breakers sin duplicados y en orden de declaración;
    #   breakers ≠ () ⇒ stake_fraction == 0.0 y ambos flags False;
    #   stake_fraction ≤ kelly_scaled_fraction + 1e-15
```

### 7.1 Excepciones
```python
class CoreMathError(Exception): ...                       # base de fallos numéricos
class DegenerateProbabilityError(CoreMathError): ...      # W < 1e-12 o L < 1e-12
class ConvergenceError(CoreMathError): ...                # búsqueda de raíz sin converger
```

### 7.2 Interfaz pública (exportada desde `backend.core_math`)
```python
def devig(inp: DevigInput) -> DevigResult: ...
def line_probabilities(inp: LineProbabilityInput) -> OutcomeProbabilities: ...
def fair_odds(probs: OutcomeProbabilities) -> float: ...
def expected_value(inp: EVInput) -> EVResult: ...
def kelly_full_fraction(inp: EVInput) -> float: ...
def stake_decision(inp: StakeInput) -> StakeDecision: ...
```

## 8. Casos borde obligatorios

| # | Caso | Ejemplo de entrada | Resultado exigido |
|---|---|---|---|
| E01 | Cuota = 1.0 | `DevigInput(decimal_odds=(1.0, 2.0), …)` | `ValidationError` |
| E02 | Cuota < 1.0 | `EVInput(decimal_odds=0.95, …)` | `ValidationError` |
| E03 | Cuota NaN / ±Inf | `(float("nan"), 1.9)`, `decimal_odds=float("inf")` | `ValidationError` |
| E04 | Cuota > 1000 | `1000.5` | `ValidationError` |
| E05 | Menos de 2 cuotas | `(1.9,)` | `ValidationError` |
| E06 | Overround < `1.0 − 1e-12` (arbitraje) | `(2.10, 2.10)` → S ≈ 0.952; `(2.0, 2.0000001)` → S ≈ 0.999999975 | `ValidationError` |
| E07 | Overround == 1.0 (sin margen, `|S − 1| ≤ 1e-12`) | `(2.0, 2.0)` y `(3.0, 3.0, 3.0)` en PROPORTIONAL y POWER | Válido: `fair_probabilities == implied_probabilities`, `fair_odds == decimal_odds`, `margin_pct == 0.0`, `power_exponent = None / 1.0` |
| E08 | `sigma ≤ 0` | `sigma=0.0`, `sigma=-3.0` | `ValidationError` |
| E09 | `sigma` NaN / Inf / > 50 | `float("nan")`, `float("inf")`, `50.5` | `ValidationError` |
| E10 | `mu` o `line` NaN / Inf | `mu=float("nan")` | `ValidationError` |
| E11 | Línea no múltiplo de 0.25 | `line=-4.1` | `ValidationError` |
| E12 | Selección incompatible | `SPREAD` + `OVER` | `ValidationError` |
| E13 | `df` inválido | `STUDENT_T` sin `df`; `df=2.0`; `NORMAL` con `df=6.0` | `ValidationError` |
| E14 | Total fuera de rango | `TOTAL`, `line=0.0` o `mu=400.0` | `ValidationError` |
| E15 | `bool` como número | `sigma=True` | `ValidationError` (modo estricto) |
| E16 | Probabilidad degenerada | `HOME −4.5`, `mu=-60`, `sigma=0.5`, `NORMAL` → `p_win = 0` | `fair_odds`, `expected_value`, `stake_decision` lanzan `DegenerateProbabilityError` |
| E17 | Salida que no suma 1 | `OutcomeProbabilities` construido a mano con suma 0.9 | `ValidationError` |
| E18 | `EV < 0` | T07, T12d | stake 0, `kelly_full_fraction = 0`, `EV_BELOW_MIN` |
| E19 | `EV = 0` | cuota = `fair_odds` de T06 | stake 0, `EV_BELOW_MIN`, `kelly_full_fraction ≤ 1e-12` |
| E20 | `0 < EV < min_ev_pct` | T12c | stake 0, `EV_BELOW_MIN`, `kelly_full_fraction > 0` reportado |
| E21 | `sigma > max_sigma_league` | T12e | `SIGMA_ABOVE_MAX` |
| E22 | Datos críticos ausentes | `critical_data_complete=False` | `MISSING_CRITICAL_DATA` |
| E23 | Drawdown en el límite | `0.15` vs `0.15` | `DRAWDOWN_LIMIT` |
| E24 | Exposición diaria agotada | `daily_exposure_used_fraction=0.06` | `DAILY_EXPOSURE_EXHAUSTED` |
| E25 | Límites por encima de la Constitución | `kelly_fraction=0.5`, `max_stake_fraction=0.03`, `max_daily_exposure_fraction=0.07` | `ValidationError` |
| E26 | `min_ev_pct ≤ 0` | `0.0` | `ValidationError` |
| E27 | Tope por apuesta > tope diario | `max_stake_fraction=0.02`, `max_daily_exposure_fraction=0.01` | `ValidationError` |

## 9. Casos de prueba numéricos verificables (obligatorios en `tests/test_core_math.py`)

Tolerancia: `pytest.approx(valor, abs=1e-9)` salvo indicación. Valores obtenidos con CDF Normal vía `erfc` y CDF Student-t (df = 6) en forma cerrada, verificada contra integración numérica (|Δ| < 3e-15).

**Guardias base `G0`:** `min_ev_pct=2.0`, `max_sigma_league=15.0`, `critical_data_complete=True`, `current_drawdown_fraction=0.0`, `max_drawdown_fraction=0.15`, `daily_exposure_used_fraction=0.0`; `StakeLimits()` por defecto.

### 9.1 De-vigging

| Caso | Entrada | Salidas esperadas |
|---|---|---|
| T01 | `(1.90, 1.90)`, PROPORTIONAL | `implied = (0.5263157894736842, 0.5263157894736842)`; `overround = 1.0526315789473684`; `margin_pct = 5.2631578947368`; `fair_p = (0.5, 0.5)`; `fair_odds = (2.0, 2.0)`; `power_exponent = None` |
| T02 | `(1.90, 1.90)`, POWER | `power_exponent = 1.0799142849993960` (= ln 2 / ln 1.9); `fair_p = (0.5, 0.5)`; `fair_odds = (2.0, 2.0)` |
| T03 | `(1.80, 2.10)`, PROPORTIONAL | `overround = 1.0317460317460317` (= 65/63); `margin_pct = 3.1746031746032`; `fair_p = (0.5384615384615385, 0.4615384615384615)` (= 7/13, 6/13); `fair_odds = (1.8571428571428572, 2.1666666666666667)` (= 13/7, 13/6) |
| T04 | `(1.80, 2.10)`, POWER | `power_exponent = 1.0474390886100178`; `fair_p = (0.5402783935918494, 0.4597216064081507)`; `fair_odds = (1.8508976332587620, 2.1752294998990727)` |
| T05 | `(2.50, 3.40, 2.90)` | `overround = 1.0389452332657200`; PROPORTIONAL `fair_p = (0.3850058570870754, 0.2830925419757907, 0.3319016009371339)`; POWER `power_exponent = 1.0363065509723794`, `fair_p = (0.3869119667077087, 0.2813357461554740, 0.3317522871368173)`, `fair_odds = (2.5845672557226607, 3.5544718851594920, 3.0142972295096550)` |
| T05b | `(2.00, 2.00)` y `(1.50, 3.00)`, PROPORTIONAL y POWER | `overround = 1.0`; `margin_pct = 0.0`; `fair_p = (0.5, 0.5)` y `(0.6666666666666666, 0.3333333333333333)`; `fair_odds = (2.0, 2.0)` y `(1.5, 3.0)`; `power_exponent = None` (PROPORTIONAL) / `1.0` (POWER) |

### 9.2 Spread — Normal, `mu = 6.0`, `sigma = 12.0`

| Caso | Línea | Probabilidades esperadas | `fair_odds` | Cuota | `ev` / `ev_pct` | `kelly_full` | Stake con G0 |
|---|---|---|---|---|---|---|---|
| T06 | HOME −4.5 (HALF) | `p_win = 0.5497382248301129`, `p_loss = 0.4502617751698871`, resto 0 | `1.8190476027186078` | 1.95 | `0.0719895384187201` / `7.198953841872013` | `0.0757784614933896` | `kelly_scaled = stake = 0.0189446153733474`; `breakers = ()`; flags `False/False` |
| T07 | AWAY +4.5 (HALF) | `p_win = 0.4502617751698871`, `p_loss = 0.5497382248301129` | `2.2209302568993174` | 1.95 | `−0.1219895384187202` / `−12.19895384187202` | `0.0` | `0.0`; `breakers = (EV_BELOW_MIN,)` |
| T08 | HOME −4.0 (INTEGER) | `p_win = 0.5497382248301129`, `p_push = 0.0327774219904096`, `p_loss = 0.4174843531794775` | `1.7594239118236572` | 1.95 | `0.1047669604091297` / `10.47669604091297` | `0.1140182347520481` | `kelly_scaled = 0.0285045586880120`; `stake = 0.02`; `capped_by_max_stake = True`, `capped_by_daily = False` |
| T09 | HOME −4.25 (QUARTER) | `p_win = 0.5497382248301129`, `p_half_loss = 0.0327774219904096`, `p_loss = 0.4174843531794775`; `legs = [(−4.5, 0.5, w 0.5497382248301129, push 0.0, l 0.4502617751698871), (−4.0, 0.5, w 0.5497382248301129, push 0.0327774219904096, l 0.4174843531794775)]` | `1.7892357572711326` | 1.95 | `0.0883782494139249` / `8.83782494139249` | `0.0955394841769924` (raíz numérica) | `kelly_scaled = 0.0238848710442481`; `stake = 0.02`; `capped_by_max_stake = True` |
| T10 | HOME −4.75 (QUARTER) | `p_win = 0.5166177864903634`, `p_half_win = 0.0331204383397495`, `p_loss = 0.4502617751698871`; `legs = [(−5.0, 0.5, w 0.5166177864903634, push 0.0331204383397495, l 0.4502617751698871), (−4.5, 0.5, w 0.5497382248301129, push 0.0, l 0.4502617751698871)]` | `1.8444867762546293` | 1.95 | `0.0562573302073391` / `5.62573302073391` | `0.0606584090765791` (raíz numérica) | `kelly_scaled = stake = 0.0151646022691448`; flags `False/False` |

### 9.3 Total — Student-t, `df = 6.0`, `mu = 224.0`, `sigma = 11.0`

| Caso | Línea | Probabilidades esperadas | `fair_odds` | Cuota | `ev` | `kelly_full` | Stake con G0 |
|---|---|---|---|---|---|---|---|
| T11a | OVER 220.5 | `p_win = 0.6194347635032919`, `p_loss = 0.3805652364967082` | `1.6143750059237445` | 1.91 | `0.1831203982912874` | `0.2012312069135026` | `0.02` (`capped_by_max_stake = True`) |
| T11b | OVER 220.0 | `p_win = 0.6194347635032919`, `p_push = 0.0322277441985251`, `p_loss = 0.3483374922981830` | `1.5623473411923414` | 1.91 | `0.2153481424898125` | `0.2445268595061999` | `0.02` |
| T11c | OVER 220.25 | `p_win = 0.6194347635032919`, `p_half_loss = 0.0322277441985251`, `p_loss = 0.3483374922981830`; `legs = [(220.0, 0.5, w 0.6194347635032919, push 0.0322277441985251, l 0.3483374922981830), (220.5, 0.5, w 0.6194347635032919, push 0.0, l 0.3805652364967082)]` | `1.5883611735580430` | 1.91 | `0.1992342703905499` | `0.2252773788304420` | `0.02` |
| T11d | UNDER 220.25 | `p_win = 0.3483374922981830`, `p_half_win = 0.0322277441985251`, `p_loss = 0.6194347635032919`; `legs = [(220.0, 0.5, w 0.3483374922981830, push 0.0322277441985251, l 0.6194347635032919), (220.5, 0.5, w 0.3805652364967082, push 0.0, l 0.6194347635032919)]` | `2.6996362862501977` | 1.91 | `−0.2877840219016165` | `0.0` | `0.0`; `(EV_BELOW_MIN,)` |

### 9.4 Stake, topes y cortacircuitos (probabilidades de T06)

| Caso | Cuota | Guardias | `ev_pct` | `kelly_full` | `kelly_scaled` | `stake_fraction` | `breakers` | Flags (max / daily) |
|---|---|---|---|---|---|---|---|---|
| T12a | 2.10 | G0 | `15.445027214323714` | `0.1404093383120338` | `0.0351023345780084` | `0.02` | `()` | `True / False` |
| T12b | 2.10 | G0 con `daily_exposure_used_fraction=0.05` | `15.445027214323714` | `0.1404093383120338` | `0.0351023345780084` | `0.01` (abs=1e-12) | `()` | `True / True` |
| T12c | 1.85 | G0 | `1.7015715935708942` | `0.0200184893361282` | `0.0050046223340320` | `0.0` | `(EV_BELOW_MIN,)` | `False / False` |
| T12d | 1.70 | G0 | `−6.544501778880807` | `0.0` | `0.0` | `0.0` | `(EV_BELOW_MIN,)` | `False / False` |
| T12e | 1.95 | G0 con `max_sigma_league=10.0`, `critical_data_complete=False`, `current_drawdown_fraction=0.20`, `daily_exposure_used_fraction=0.06` | `7.198953841872013` | `0.0757784614933896` | `0.0189446153733474` | `0.0` | `(MISSING_CRITICAL_DATA, SIGMA_ABOVE_MAX, DRAWDOWN_LIMIT, DAILY_EXPOSURE_EXHAUSTED)` | `False / False` |

## 10. Tests de invariantes obligatorios

1. **Suma = 1:** malla `NORMAL` y `STUDENT_T(df=6)` × `mu ∈ {−20, −6, 0, 6, 20}` × `sigma ∈ {4, 12, 25}` × `line ∈ {−10.75, −10.5, …, +10.75}` (paso 0.25) × `{HOME, AWAY}` → `|Σ5 − 1| < 1e-9`, ceros estructurales por `line_type` y cada pierna suma 1. Totales: `mu ∈ {150, 224}`, `sigma ∈ {8, 15}`, `line ∈ {140.0, …, 230.0}` (paso 0.25) × `{OVER, UNDER}`.
2. **Simetría Spread:** `HOME(line).p_win == AWAY(−line).p_loss`, `p_push` igual, `HOME.p_half_loss == AWAY.p_half_win` y viceversa (`abs=1e-12`).
3. **Complementariedad Total:** para líneas medias y enteras, `OVER(L).p_win == UNDER(L).p_loss` y `p_push` igual (`abs=1e-12`).
4. **Monotonía:** para HOME, `p_win(line − 1) ≤ p_win(line)` en líneas medias consecutivas.
5. **Linealidad de cuartos:** `ev(cuarto, o) == 0.5·ev(pierna_1, o) + 0.5·ev(pierna_2, o)` (`abs=1e-12`), con las piernas calculadas como líneas independientes.
6. **Identidad del EV:** `ev == W·(o − fair_odds)` y `ev(fair_odds) ≈ 0` (`abs=1e-12`).
7. **Óptimo de Kelly en cuartos:** `|G'(f*)| < 1e-9` (G' recalculado en el test).
8. **De-vig:** para mercados con margen `[(1.5, 2.6), (1.01, 30.0), (1.95, 1.95), (2.5, 3.4, 2.9), (1.25, 4.0)]` y ambos métodos: suma 1 (`<= 1e-12`), `fair_odds_i > o_i`, `power_exponent > 1`. Para mercados sin margen `[(2.0, 2.0), (1.5, 3.0), (3.0, 3.0, 3.0)]` y ambos métodos: `fair_probabilities == implied_probabilities`, `fair_odds == decimal_odds`, `margin_pct == 0.0`, `power_exponent == 1.0` (`POWER`) / `None` (`PROPORTIONAL`).
9. **Inmutabilidad:** asignar un atributo de cualquier modelo lanza `ValidationError`.
10. **Higiene estática:** escanear `backend/core_math/**/*.py` y fallar si aparece algún import de `requests`, `httpx`, `aiohttp`, `urllib`, `socket`, `sqlite3`, `sqlalchemy`, `os`, `dotenv`, `datetime`, o los tokens `TODO`, `FIXME`, `NotImplementedError`, `except:`, o una línea cuyo contenido sea solo `pass`.

## 11. Criterios de aceptación (DoD de la Spec 01)
1. `pytest tests/test_core_math.py` 100 % verde, sin warnings críticos.
2. `pytest --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95` pasa.
3. `mypy --strict backend/core_math` sin errores (plugin de Pydantic habilitado).
4. Los 12 grupos T01–T12 (incluido T05b), los 27 casos borde E01–E27 y los 10 invariantes de §10 están implementados como tests.
5. Resumen de verificación con los comandos ejecutados y sus salidas reales.
6. Criterios de bloqueo: ver `specs/ROADMAP.md` § 01.

## 12. Decisiones ratificadas en aprobación (2026-12-20)
1. **D2 — Aprobado:** `sigma` se define como parámetro de **escala** también para Student-t (DE = σ·√(df/(df−2))).
2. **D8 — Aprobado:** rieles de cordura (`odds ∈ (1, 1000]`, `sigma ∈ (0, 50]`, `df ∈ (2, 1000]`, SPREAD `|line|, |mu| ≤ 60`, TOTAL `line, mu ∈ [50, 350]`).
3. **D5 — Ajustado y aprobado:** se permite `overround == 1.0` (`|S − 1.0| ≤ 1e-12`), devolviendo `p = 1 / odds` sin modificar (`fair_probabilities = implied_probabilities`, `fair_odds = decimal_odds`, `margin_pct = 0.0`, `power_exponent = 1.0` en `POWER` / `None` en `PROPORTIONAL`). Se rechaza únicamente `overround < 1.0 − 1e-12`.
4. **D9 — Aprobado:** cortacircuito de drawdown con `>=` (conservador) y evaluación exhaustiva de todos los cortacircuitos.
