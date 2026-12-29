# Especificación 14 — Riel de Cordura de Mercado, Anclaje Bayesiano y Tope por Partido (`14-market-sanity-and-per-game-cap`)

| Campo | Valor |
| --- | --- |
| **ID** | `14-market-sanity-and-per-game-cap` |
| **Versión** | `v1.1.0` |
| **Estado** | 🟢 APROBADA (2026-12-28) |
| **Fecha** | `2026-12-28` |
| **Constitución** | `§0` (Principio rector), `§1` (Disciplina SDD y DoD), `§2` (Blindaje matemático, anti-data-leakage `as_of_utc`, aislamiento por liga, límites Kelly `0.25x` / `2.0%` / `6.0%`), `§3` (Rol estricto de Gemini y Fail-Safe), `§4` (Snapshot auditable inmutable y Go-Live Gate) |
| **Dependencias** | Specs `01–13` (en especial `01-core-math`, `02-league-schemas`, `03b-projection-model`, `04-odds-client`, `05-gemini-context`, `06-paper-trading`, `08-live-pipeline`, `09-intuitive-ui`, `10-espn-injuries`, `11-model-v2-features`, `12-auto-settle-clv`, `13-ncaab-espn-live`) |
| **ADR** | `ADR-0018` (Aceptada) |
| **Ámbito previsto (tras aprobar Plan/Tasks)** | `backend/pipeline/` (nuevo `market_sanity.py`, más `contracts.py`, `ablation.py`, `cli.py`, `__init__.py`), `backend/web/runtime.py` (`len(py_files) == 3`, sin tocar `app.py`), `frontend/js/explainers.mjs` (`len(fe_files) == 10`, opcional según `Q6`) y tests offline en `tests/`. **Cero cambios** en Specs cerradas `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`), `configs/leagues/*.yaml`, esquema/triggers SQLite, `.env.example` ni `pyproject.toml`. |

---

## §1. Objetivo y Evidencia Forense Reproducible (`data/engine.db`, NBA `2026-2027`, `0` llamadas API)

Resolver con evidencia cuantitativa reproducible los 3 hallazgos forenses detectados sobre el motor en vivo (`MOCK_MODE=false`) —sin modificar ninguna Spec cerrada `01–06` ni relajar ningún límite constitucional—:

1. Deduplicar líneas redundantes y aplicar un **tope de exposición por partido** + guardia anti-duplicado diario para impedir que un solo encuentro consuma el `6.00 %` diario completo.
2. Incorporar un **riel de cordura de `EV%` (*Market Discrepancy / EV Sanity Rail*)** que impida `APROBAR` automático ante discrepancias extremas frente al mercado *sharp* y degrade a `REVISION_MANUAL` con advertencia explícita.
3. Corregir el sesgo de ***over-shrinkage* en `mu_spread`** mediante evaluación offline de `ridge_alpha_spread` y un **blending bayesiano configurable** entre `p_model` y `p_market` *de-vigged*, mejorando el `Log-Loss` frente al mercado y eliminando los `EV` artificiales en *underdogs* grandes.

> **Confirmación forense previa:** la auditoría de solo lectura sobre `signal_id = 3568` (`espn_401910203`), `signal_id = 3452` (`espn_401910198`) y las `6` señales `APROBAR` liquidadas descartó cualquier bug de signo en `spread away` o inversión local/visitante. Los 3 problemas son de diseño de cartera/exposición, control de discrepancia extrema y calibración/anclaje estadístico.

### 1.1 Hallazgo 1 — Proliferación de líneas duplicadas, concentración por partido y re-análisis

Medido en solo lectura sobre `paper_trading_signals` (`league_id = 'nba'`):

- **`3 656` filas NBA** corresponden únicamente a **`32` partidos distintos** (`64` pares `(game_id, market)` y `128` ternas `(game_id, market, selection)`).
- En una sola corrida (`as_of_utc`), múltiples bookmakers generan entre `4` y `8` líneas principales distintas por mercado (p. ej. `215.5, 216.5, 217.0, 217.5, 218.5` en `espn_401910175`; hasta **`50` filas para solo `5` líneas** tras re-ejecuciones; **`208` filas en `5` corridas** para `espn_401910172`).
- En **`3` jornadas UTC distintas**, un único partido consumió el **`6.00 %` diario completo**:

| Fecha UTC | `game_id` | Señales `APROBAR` | Suma `stake_pct` | Detalle |
| --- | --- | ---: | ---: | --- |
| `2026-12-23` | `espn_401910177` | `3` | `6.00 %` | 3 líneas del mismo spread `away` (`+9.5 / +9.0 / +8.5`: `2.0% + 2.0% + 2.0%`) |
| `2026-12-24` | `espn_401909097` | `5` | `6.00 %` | 2 líneas `spread home` (`+3.5 / +4.0`) + 3 líneas `total over` (`212.5 / 214.5 / 215.0`) |
| `2026-12-27` | `espn_401910196` | `3` | `6.00 %` | 2 líneas `spread away` (`+11.5 / +11.0`: `2.0% + 2.0%`) + `total under 227.5` (`2.0%`) |

- De **`3 515` señales NBA `DESCARTAR`**, **`3 302`** dispararon `daily_exposure_exhausted` (`1 308` bloqueadas *exclusivamente* por ese cortacircuito).

### 1.2 Hallazgo 2 — Discrepancias extremas frente al mercado *sharp* sin riel de cordura

- Sobre **`180` líneas únicas de Spread** en partidos `FINAL` de `data/engine.db`: **`45` (`25.0 %`)** presentaron `EV > 15 %` (máximo **`+60.67 %`**).
- Sobre **`240` líneas únicas de Total** en partidos `FINAL` de `data/engine.db`: **`42` (`17.5 %`)** presentaron `EV > 15 %` (máximo **`+45.30 %`**).
- De `570` señales de Spread con `EV >= 3 %`, **`551` (`96.7 %`)** fueron *underdogs* (`+`). Caso representativo: `signal_id = 3568` (`espn_401910203`, `DEN 125–102 IND`), donde Pinnacle fijó `DEN -11.5` y el modelo proyectó `mu = +0.17` (`EV > +40 %`) por ausencia de información de plantel/mercado dentro de las features numéricas.

### 1.3 Hallazgo 3 — *Over-shrinkage* en `mu_spread` y evidencia walk-forward + blending

**Tabla 1 — Barrido walk-forward causal `ridge_alpha_spread` (`data/engine.db`, NBA `2026-2027`, `454` partidos `FINAL`, `326` elegibles, `v2_plus_sos`, `ridge_alpha_total = 300.0`):**

| `ridge_alpha_spread` | `S_NLL` (`imp` vs. base) | `S_CRPS` (`imp` vs. base) | `comb_NLL` | `comb_CRPS` | `beats_baseline` | `OOS50 std(mu)` | `OOS50 max\|mu\|` | `cal_slope` |
| ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: |
| `0.5` | `4.04277 (+0.04460)` | `7.63789 (+0.36141)` | — | — | `True` | `4.35` | `10.83` | `1.76` |
| `1.0` | `4.04178 (+0.04558)` | `7.63024 (+0.36907)` | — | — | `True` | `4.36` | `10.86` | `1.76` |
| `2.0` | `4.04058 (+0.04679)` | `7.62081 (+0.37849)` | — | — | `True` | `4.36` | `10.91` | `1.76` |
| `5.0` | `4.03874 (+0.04863)` | `7.60605 (+0.39325)` | — | — | `True` | `4.37` | `10.99` | `1.76` |
| `10.0` | `4.03718 (+0.05018)` | `7.59305 (+0.40626)` | — | — | `True` | `4.35` | `11.02` | `1.77` |
| `25.0` | `4.03507 (+0.05229)` | `7.57458 (+0.42472)` | — | — | `True` | `4.23` | `10.89` | `1.84` |
| **`50.0` (óptimo WF)** | **`4.03400 (+0.05336)`** | **`7.56442 (+0.43488)`** | **`8.37772`** | **`17.91889`** | **`True`** | **`4.02`** | **`10.54`** | **`1.95`** |
| `100.0` (actual) | `4.03449 (+0.05288)` | `7.56657 (+0.43273)` | `8.37821` | `17.92104` | `True` | `3.69` | `9.90` | `2.15` |
| `200.0` | `4.03804 (+0.04933)` | `7.59290 (+0.40640)` | — | — | `True` | `3.21` | `8.88` | `2.49` |

*(Comparativa `v1` vs. `v2_plus_sos` verificada en la misma malla: `v1 (100/300)` `comb_NLL=8.38700`, `v1 (50/300)` `comb_NLL=8.38427`, `v2_sos (100/300)` `comb_NLL=8.37821`, **`v2_sos (50/300)` `comb_NLL=8.37772`**; `T_NLL=4.34372 (+0.00838)`, `T_CRPS=10.35447 (+0.14157)`.)*

**Conclusión científica de la Tabla 1:** bajar `ridge_alpha_spread` de `100.0` a **`50.0`** mejora NLL, CRPS y dispersión (`std(mu): 3.69 -> 4.02`, `cal_slope: 2.15 -> 1.95`), pero bajar por debajo de `25.0` **empeora** el error fuera de muestra por sobreajuste a ruido de box scores y aun así mantiene `cal_slope >= 1.76`. Por tanto, re-ajustar `ridge_alpha_spread` por sí solo no elimina el *over-shrinkage* estructural; se requiere **anclaje bayesiano al mercado *sharp* + riel de cordura `EV%`**.

**Tabla 2 — Log-Loss binario ponderado y EV máximo vs. peso `w` de blending (`420` líneas únicas en partidos `FINAL` de `data/engine.db`):**

*Spread (`n = 180` líneas únicas):*

| Peso `w` | `lin_LL` | `lin maxEV` | `lin >=2% / >15%` | `logodds_LL` | `logit maxEV` | `logit >=2% / >15%` |
| ---: | ---: | ---: | :---: | ---: | ---: | :---: |
| `0.00` (solo mercado) | `0.69938` | `+0.82%` | `0 / 0` | `0.69938` | `+0.82%` | `0 / 0` |
| `0.10` | `0.69432` | `+6.23%` | `15 / 0` | `0.69389` | `+7.06%` | `19 / 0` |
| `0.15` | `0.69220` | `+9.12%` | `27 / 0` | `0.69164` | `+10.34%` | `29 / 0` |
| `0.20` | `0.69035` | `+12.01%` | `36 / 0` | `0.68973` | `+13.60%` | `37 / 0` |
| **`0.25`** | **`0.68877`** | **`+14.90%`** | **`42 / 0`** | **`0.68814`** | **`+16.83%`** | **`42 / 2`** |
| `0.35` | `0.68644` | `+20.68%` | `46 / 12` | `0.68595` | `+23.18%` | `47 / 17` |
| `0.50` | `0.68502` | `+29.35%` | `55 / 30` | `0.68505` | `+32.51%` | `55 / 30` |
| `0.75` | `0.68866` | `+44.71%` | `65 / 38` | `0.68965` | `+47.85%` | `65 / 38` |
| `1.00` (solo modelo) | `0.70125` | `+60.67%` | `74 / 45` | `0.70125` | `+60.67%` | `74 / 45` |

*Total (`n = 240` líneas únicas):*

| Peso `w` | `lin_LL` | `lin maxEV` | `lin >=2% / >15%` | `logodds_LL` | `logit maxEV` | `logit >=2% / >15%` |
| ---: | ---: | ---: | :---: | ---: | ---: | :---: |
| `0.00` (solo mercado) | `0.69341` | `+3.94%` | `1 / 0` | `0.69341` | `+3.94%` | `1 / 0` |
| `0.10` | `0.68906` | `+3.78%` | `2 / 0` | `0.68886` | `+3.78%` | `2 / 0` |
| `0.15` | `0.68705` | `+3.91%` | `11 / 0` | `0.68677` | `+4.54%` | `13 / 0` |
| `0.20` | `0.68516` | `+6.31%` | `25 / 0` | `0.68481` | `+7.14%` | `26 / 0` |
| `0.25` | `0.68339` | `+8.71%` | `35 / 0` | `0.68298` | `+9.72%` | `35 / 0` |
| **`0.35`** | **`0.68016`** | **`+13.51%`** | **`50 / 0`** | **`0.67968`** | **`+14.85%`** | **`52 / 0`** |
| `0.50` | `0.67616` | `+20.71%` | `76 / 7` | `0.67568` | `+22.58%` | `76 / 10` |
| `0.75` | `0.67171` | `+32.96%` | `91 / 31` | `0.67143` | `+34.60%` | `91 / 31` |
| `1.00` (solo modelo) | `0.67012` | `+45.30%` | `97 / 42` | `0.67012` | `+45.30%` | `97 / 42` |

> **Lectura metodológica (`n = 420` aún preliminar):** con `w = 1.00`, Spread rinde **peor** que el mercado (`0.70125 > 0.69938`). Con `w_spread = 0.25` y `w_total = 0.35` en espacio lineal, ambos mercados mejoran sustancialmente el `Log-Loss` respecto al mercado (`0.68877 < 0.69938` y `0.68016 < 0.69341`) con **`0` líneas `> 15 %` de `EV`**. Esta muestra no sustituye el Go-Live Gate (`>= 200` señales `APROBAR` liquidadas).

---

## §2. Alcance

1. **Pilar 1 — Deduplicación determinista, tope por partido y guardia anti-re-análisis (`backend/pipeline/market_sanity.py`):**
   - `GuardedSignalOrchestrator(InjuryAwareSignalOrchestrator)` selecciona únicamente la mejor línea por clave de deduplicación, ordena candidatas por `ev_eff.ev_pct` descendente, impone `max_game_exposure_fraction` por `game_id` y día UTC y bloquea lados duplicados ya aprobados en la misma jornada UTC.
2. **Pilar 2 — Riel de cordura de `EV%` (*Market Discrepancy / EV Sanity Rail*):**
   - Impide `APROBAR` automático cuando `ev_pct_effective > max_sane_ev_pct`, degradando a `REVISION_MANUAL` con `stake_pct = 0.0` y advertencia explícita en español.
3. **Pilar 3 — Blending bayesiano exacto compatible con `.5`, `.0` y `.25`/`.75`:**
   - `blend_outcome_probabilities(...)` en espacio `linear` o `log_odds`, reconstruyendo `OutcomeProbabilities` 100 % válidas para Spec 01 (`brentq` monótono en líneas enteras y cuartos).
4. **Herramienta offline de evaluación de blending (`evaluate-blend`) y diagnóstico en `ablate-model`:**
   - Subcomando CLI `python -m backend.pipeline evaluate-blend` (`0` llamadas API) y flag aditivo `--alpha-spread-grid` + métricas *out-of-sample* (`spread_oos_mu_std`, `spread_oos_max_abs_mu`, `spread_calibration_slope`) en `ablate-model`.
5. **Auditoría inmutable dentro de `raw_odds_json["sanity_guard"]`** (cero migraciones SQLite).
6. **Integración en `backend/web/runtime.py`** (`GuardedSignalOrchestrator`) y visualización defensiva opcional en `frontend/js/explainers.mjs` (`Q6`).

---

## §3. No-Alcance

- **Cero modificaciones** en los 8 paquetes cerrados de Specs `01–06` (`backend/core_math/`, `leagues/`, `adapters/`, `modeling/`, `odds/`, `gemini/`, `services/`, `api/`).
- **Cero cambios** en `backend/web/app.py` (`len(py_files) == 3`), en el conteo de archivos de `frontend/` (`len(fe_files) == 10`), en `configs/leagues/*.yaml`, en `.env.example`, en `pyproject.toml` ni en el esquema/triggers SQLite (`paper_trading_signals`, `games`, `odds_snapshots`).
- **Cero nuevas APIs externas**, cero nuevas dependencias Python/JS y cero relajación de los topes constitucionales (`Kelly <= 0.25x`, `stake <= 2.0%`, `exposición diaria <= 6.0%`).
- **Cero re-entrenamiento destructivo automático:** `evaluate-blend` es solo lectura y `ablate-model` mantiene `promote_best=False` por defecto; cualquier promoción a `data/models/nba.json` sigue pasando por `beats_baseline and beats_v1`.
- **Cero alteración de señales históricas** ya persistidas en `paper_trading_signals` (inmutables por triggers SQLite).

---

## §4. Contratos Pydantic v2 (`STRICT`) en `backend/pipeline/`

Reutiliza `STRICT` de `backend.core_math`, `MarketType` de `backend.core_math`, `LeagueId` de `backend.leagues` y `UtcDatetime` de `backend.adapters.stats_contracts`.

### 4.1 Enumeraciones y política por liga

```python
class BlendSpace(StrEnum):
    """Space used to combine model fair probability and de-vigged market probability."""

    LINEAR = "linear"
    LOG_ODDS = "log_odds"


class PerGameCapStatus(StrEnum):
    """Outcome of per-game exposure budgeting and duplicate-side protection."""

    WITHIN_CAP = "within_cap"
    CAPPED = "capped"
    EXHAUSTED = "exhausted"
    DUPLICATE_SIDE_BLOCKED = "duplicate_side_blocked"
    NOT_APPLICABLE = "not_applicable"


class LeagueSanityPolicy(BaseModel):
    """Immutable per-league market sanity, blending, deduplication, and per-game cap policy."""

    model_config = STRICT

    league_id: LeagueId
    max_game_exposure_fraction: float = Field(gt=0.0, le=0.02)
    max_sane_ev_pct: float = Field(gt=0.0, le=100.0)
    blend_weight_spread: float = Field(gt=0.0, le=1.0)
    blend_weight_total: float = Field(gt=0.0, le=1.0)
    blend_space: BlendSpace = BlendSpace.LINEAR
    dedup_group_by_alternate: bool = True
    block_duplicate_approved_side_same_day: bool = True

    def blend_weight_for_market(self, market: MarketType) -> float:
        return (
            self.blend_weight_spread
            if market is MarketType.SPREAD
            else self.blend_weight_total
        )
```

Defaults aislados en `MappingProxyType` (cero estado mutable compartido entre ligas):

```python
DEFAULT_LEAGUE_SANITY_POLICIES: Mapping[LeagueId, LeagueSanityPolicy] = MappingProxyType(
    {
        LeagueId.NBA: LeagueSanityPolicy(
            league_id=LeagueId.NBA,
            max_game_exposure_fraction=0.02,
            max_sane_ev_pct=15.0,
            blend_weight_spread=0.25,
            blend_weight_total=0.35,
            blend_space=BlendSpace.LINEAR,
        ),
        LeagueId.EUROLEAGUE: LeagueSanityPolicy(
            league_id=LeagueId.EUROLEAGUE,
            max_game_exposure_fraction=0.02,
            max_sane_ev_pct=15.0,
            blend_weight_spread=0.25,
            blend_weight_total=0.35,
            blend_space=BlendSpace.LINEAR,
        ),
        LeagueId.NCAAB: LeagueSanityPolicy(
            league_id=LeagueId.NCAAB,
            max_game_exposure_fraction=0.015,
            max_sane_ev_pct=15.0,
            blend_weight_spread=0.25,
            blend_weight_total=0.35,
            blend_space=BlendSpace.LINEAR,
        ),
    }
)
```

*(Nota: `NCAAB` fija `0.015` para mantenerse coherente con `configs/leagues/ncaab.yaml`, cuyo `max_stake_fraction = 0.015`.)*

### 4.2 Snapshot auditable `SanityGuardAudit` (embebido en `raw_odds_json["sanity_guard"]`)

```python
class SanityGuardAudit(BaseModel):
    """Immutable audit record embedded inside raw_odds_json['sanity_guard'] (zero DB migration)."""

    model_config = STRICT

    blend_space: BlendSpace
    blend_weight: float = Field(gt=0.0, le=1.0)
    p_model_raw: float = Field(gt=0.0, lt=1.0)
    p_market_fair: float = Field(gt=0.0, lt=1.0)
    p_effective: float = Field(gt=0.0, lt=1.0)
    ev_pct_raw: float
    ev_pct_effective: float
    ev_sanity_rail_triggered: bool
    max_sane_ev_pct: float = Field(gt=0.0, le=100.0)
    per_game_cap_status: PerGameCapStatus
    max_game_exposure_pct: float = Field(gt=0.0, le=2.0)
    game_exposure_before_pct: float = Field(ge=0.0, le=6.0)
    dedup_collapsed_count: int = Field(ge=0)
```

### 4.3 Contratos de calibración offline (`evaluate-blend` y diagnóstico `ablate-model`)

- `BlendWeightMetrics(BaseModel)` (`STRICT`): `blend_space`, `weight` (`[0.0, 1.0]`), `n_signals` (`>= 0`), `log_loss_weight_sum` (`>= 0.0`), `log_loss` (`float | None`), `ece` (`float | None`), `max_ev_pct` (`float | None`), `count_ev_gte_min` (`>= 0`), `count_ev_gt_max_sane` (`>= 0`).
- `MarketBlendSummary(BaseModel)` (`STRICT`): `market`, `n_unique_lines` (`>= 0`), `market_only_log_loss` (`float | None`), `model_only_log_loss` (`float | None`), `best_linear_weight` (`float | None`), `best_log_odds_weight` (`float | None`), `grid` (`tuple[BlendWeightMetrics, ...]`).
- `BlendEvaluationReport(BaseModel)` (`STRICT`): `league_id`, `as_of_utc`, `min_ev_pct`, `max_sane_ev_pct`, `n_total_signals_scanned`, `n_unique_final_lines`, `spread: MarketBlendSummary`, `total: MarketBlendSummary`, `warnings: tuple[str, ...] = ()`.
- Diagnóstico opcional retrocompatible en `AblationVariantResult` (`default=None` para no romper tests existentes): `spread_oos_mu_std: float | None = None`, `spread_oos_max_abs_mu: float | None = None`, `spread_calibration_slope: float | None = None`.

---

## §5. Diseño Matemático y Algorítmico de los 3 Pilares (`backend/pipeline/market_sanity.py`)

### 5.1 Blending Bayesiano exacto compatible con `.5`, `.0` y `.25`/`.75`

Función pura `blend_outcome_probabilities(*, probs_raw: OutcomeProbabilities, market_fair_prob: float, weight: float, blend_space: BlendSpace = BlendSpace.LINEAR) -> tuple[OutcomeProbabilities, float, float, float]`:

1. Validar `0.0 < weight <= 1.0` y `0.0 < market_fair_prob < 1.0` (finitos).
2. Calcular probabilidad efectiva del modelo sin push: `q_model = 1.0 / fair_odds(probs_raw)` (`0 < q_model < 1`).
3. Si `weight == 1.0`: retornar identidad exacta `(probs_raw, q_model, market_fair_prob, q_model)`.
4. Calcular `q_eff`:
   - `BlendSpace.LINEAR`: `q_eff = weight * q_model + (1.0 - weight) * market_fair_prob`.
   - `BlendSpace.LOG_ODDS`: `q_eff = sigmoid(weight * logit(q_model) + (1.0 - weight) * logit(market_fair_prob))`, con recorte simétrico `[1e-12, 1.0 - 1e-12]` solo en `logit`.
5. Reconstruir un `OutcomeProbabilities` 100 % válido para `backend.core_math`:
   - **`LineType.HALF`:** `p_win = q_eff`, `p_loss = 1.0 - q_eff`, `p_half_win = p_push = p_half_loss = 0.0`, conservando `line`, `market`, `selection`, `distribution`, `sigma`, `df` y ajustando `mu_eff` analíticamente mediante `ppf` (`norm.ppf` o `student_t.ppf`) acotado al dominio Spec 01 (`|mu| <= 60.0` en Spread, `[50.0, 350.0]` en Total); si el `mu` analítico excediera el dominio, construir el `OutcomeProbabilities` directamente con `mu = probs_raw.mu` preservando exactamente `p_win = q_eff`, `p_loss = 1.0 - q_eff` y `legs` coherentes.
   - **`LineType.INTEGER` y `LineType.QUARTER`:** resolver `f(mu_eff) = (1.0 / fair_odds(line_probabilities(mu=mu_eff, ...))) - q_eff == 0` mediante `scipy.optimize.brentq` (`xtol=1e-12, rtol=1e-12, maxiter=200`) sobre el dominio válido del mercado (`[-60.0, 60.0]` en Spread o `[50.0, 350.0]` en Total), verificando monotonicidad estricta respecto a `mu`.
   - Si los extremos del dominio no encierran la raíz (extremos patológicos), recortar `q_eff` al extremo alcanzable más cercano de `probs` o lanzar `PipelineError` solo ante fallo numérico/NaN, garantizando en todo caso que:
     - `abs((p_win + p_half_win + p_push + p_half_loss + p_loss) - 1.0) < 1e-9`
     - `abs((1.0 / fair_odds(probs_eff)) - q_eff) < 1e-9`
     - Complementariedad exacta: para las dos caras de un mismo mercado (`A` y `B`) con `market_fair_prob_a + market_fair_prob_b == 1.0` y `q_model_a + q_model_b == 1.0`, se cumple `q_eff_a + q_eff_b == 1.0` en `LINEAR` y `LOG_ODDS`.

### 5.2 Deduplicación determinista, ranking por `EV%`, tope por partido y guardia anti-re-análisis

`GuardedSignalOrchestrator(InjuryAwareSignalOrchestrator)` sobre-escribe `analyze_game(...)` y reutiliza el flujo de `analyze_slate(...)` (y la inyección de lesiones frescas de Spec 10):

- **Validación previa:** idéntica a `SignalOrchestrator` (`validate_as_of_utc`, `LeagueIsolationError`, `DataLeakageError` para `fitted_model.fit_as_of_utc > cutoff` y `cutoff > game.tipoff_utc`).
- **Caso `critical_data_complete == False`:** persiste señales `DESCARTAR` con `CircuitBreaker.MISSING_CRITICAL_DATA` deduplicadas por clave (sin blending ni llamada a Gemini) y `per_game_cap_status = NOT_APPLICABLE`.
- **Fase 1 — Scoring en memoria (cero escrituras SQLite todavía):**
  - Para cada `(consensus, offer)` habilitado (`include_alternates` y `alt_line_min_prob`/`alt_line_min_ev_pct` evaluados sobre `probs_eff` y `ev_eff`):
    - Calcular `probs_raw = line_probabilities(...)` y `ev_raw = expected_value(...)`.
    - Aplicar `blend_outcome_probabilities(...)` usando `policy.blend_weight_for_market(consensus.market)` y `policy.blend_space`.
    - Calcular `ev_eff = expected_value(EVInput(probabilities=probs_eff, decimal_odds=offer.decimal_odds))`.
- **Fase 2 — Deduplicación determinista por mejor línea:**
  - Clave de agrupación: `(market, is_alternate, selection)` si `policy.dedup_group_by_alternate=True`, o `(market, selection)` si `False` (`Q2`).
  - Criterio determinista de selección del ganador (desempate total, independiente del orden del JSON upstream):
    1. Mayor `ev_eff.ev_pct`
    2. Mayor `offer.decimal_odds`
    3. Casa de referencia *sharp* (`consensus.reference_source == SHARP_BOOKMAKER`)
    4. Menor `abs(selection_line)` (línea menos extrema en empate exacto)
    5. `offer.bookmaker_key` lexicográfico ascendente
  - Registrar `dedup_collapsed_count = len(grupo) - 1` en `SanityGuardAudit`.
- **Fase 3 — Ranking, presupuesto por partido, anti-duplicado diario y persistencia:**
  - Ordenar los candidatos ganadores por `(-ev_eff.ev_pct, market.value, is_alternate, selection.value, bookmaker_key)` para que la **mejor oportunidad del partido** consuma primero el presupuesto.
  - Leer de forma causal desde `paper_repo` (`as_of_utc <= cutoff`, misma `league_id`, mismo `usage_date_utc`):
    - `game_exposure_used_fraction`: suma de `stake_pct / 100.0` de señales `APROBAR` del mismo `(league_id, usage_date_utc, game_id)`.
    - `approved_sides_today`: conjunto de `(market, is_alternate, selection)` (o `(market, selection)` si `dedup_group_by_alternate=False`) ya aprobados hoy para ese `game_id`.
  - Para cada candidato:
    1. Leer `drawdown` y `daily_exposure` desde `paper_repo` (estado actualizado tras cada inserción).
    2. Calcular `remaining_game = max(0.0, policy.max_game_exposure_fraction - game_exposure_used_fraction)`.
    3. Evaluar si `policy.block_duplicate_approved_side_same_day` bloquea el lado (`key in approved_sides_today`) o si `remaining_game <= 1e-12`:
       - En ambos casos, **NO invocar Gemini**, fijar `stake_pct = 0.0`, `recommended_stake_pct = 0.0`, `verdict = SignalVerdict.DESCARTAR`, `per_game_cap_status = DUPLICATE_SIDE_BLOCKED` o `EXHAUSTED`, y añadir `CircuitBreaker.DAILY_EXPOSURE_EXHAUSTED` cuando `remaining_game <= 1e-12` (o advertencia explícita + `DESCARTAR` cuando sea `DUPLICATE_SIDE_BLOCKED`).
    4. En caso contrario, calcular:
       - `raw_limits = league_config.stake_limits`
       - `effective_max_stake = min(raw_limits.max_stake_fraction, remaining_game)`
       - `effective_limits = raw_limits.model_copy(update={"max_stake_fraction": effective_max_stake})`
       - Invocar `stake_decision(StakeInput(probabilities=probs_eff, decimal_odds=..., guards=guards, limits=effective_limits))`.
       - Si `decision.stake_fraction > 0` y `decision.stake_fraction < raw_limits.max_stake_fraction` y `effective_max_stake < raw_limits.max_stake_fraction`: marcar `per_game_cap_status = CAPPED`; si `decision.stake_fraction > 0`: `WITHIN_CAP`; si `decision.breakers`: `NOT_APPLICABLE`.
       - *(Nota: como `effective_max_stake <= remaining_game <= max_game_exposure_fraction <= 0.02`, es matemáticamente imposible exceder el tope por partido ni el `6.0%` diario, sin editar `backend/core_math`.)*

### 5.3 Riel de Cordura de `EV%` (*Market Discrepancy / EV Sanity Rail*)

- Evaluado inmediatamente después de `stake_decision(...)`:
  - `ev_sanity_rail_triggered = math_passed and (ev_eff.ev_pct > policy.max_sane_ev_pct)`.
- **Interacción con Gemini (`Q3`):**
  - Se sigue invocando Gemini (con inyección de lesiones ESPN frescas de Spec 10) cuando `math_passed` (o `manual_override=True`) y existe contexto.
  - Si Gemini devuelve `QualitativeFlag.BLOCK` → veredicto final sigue siendo **`DESCARTAR`**.
  - Si `ev_sanity_rail_triggered == True` y el veredicto base de `resolve_signal_verdict(...)` habría sido `APROBAR` → **forzar `verdict = SignalVerdict.REVISION_MANUAL`**, **`stake_pct = 0.0`** (conservando `recommended_stake_pct = decision.stake_pct` para inspección forense) y emitir advertencia explícita:
    > `"Discrepancia extrema frente al mercado sharp (EV {ev_eff:.2f}% > {max_sane:.2f}%); posible informacion de plantel/bajas no reflejada en el modelo — degradada a REVISION_MANUAL."`
- **Coherencia con Go-Live Gate (`paper_trading_signals`):**
  - `model_prob`, `fair_odds`, `ev_pct` y `stake_pct` almacenados en las columnas de `paper_trading_signals` corresponden a la distribución **efectiva calibrada** (`probs_eff`), de modo que `Log-Loss modelo` y calibración en Spec 06 midan exactamente las probabilidades que gobiernan las decisiones.
  - `raw_odds_json["sanity_guard"]` conserva `p_model_raw`, `ev_pct_raw`, `p_market_fair`, `p_effective`, `ev_pct_effective` y el resto de `SanityGuardAudit` de forma **inmutable**.

---

## §6. Calibración Offline en CLI (`evaluate-blend` y diagnóstico `ablate-model`)

1. **`python -m backend.pipeline evaluate-blend`** (`0` llamadas API, solo lectura SQLite `mode=ro`):
   - Flags: `--league {nba,euroleague,ncaab}` (obligatorio), `--as-of-utc <ISO>` (opcional, defecto `clock_fn()`), `--max-sane-ev-pct <float>` (opcional, defecto política de liga `15.0`), `--db <path>`, `--json`.
   - Cruza `paper_trading_signals` (`as_of_utc <= cutoff`) con partidos `FINAL` sin empate (`tipoff_utc < cutoff`) de la misma `league_id`.
   - Deduplica al **primer snapshot pre-tipoff** por `(game_id, market, selection, line)` (si `raw_odds_json` ya contiene `sanity_guard.p_model_raw`, usa `p_model_raw` como base pura del modelo; si no, usa `model_prob` de señales antiguas).
   - Evalúa la malla `w ∈ (0.00, 0.10, 0.15, 0.20, 0.25, 0.35, 0.50, 0.75, 1.00)` en `linear` y `log_odds`: Log-Loss ponderado (excluyendo `PUSH`, pesos `0.5` en cuartos), ECE, `max_ev_pct`, `count_ev_gte_min`, `count_ev_gt_max_sane`.
   - Devuelve `BlendEvaluationReport` legible en tabla o JSON, sin escribir en SQLite ni en `data/models/`.

2. **Extensión diagnóstica retrocompatible de `ablate-model` (`Q5`):**
   - Añadir flag opcional `--alpha-spread-grid` (ej. `"25,50,100"`). Si se omite, `ablate-model` mantiene **exactamente** su comportamiento actual (`variants >= 6`, `promote_best=False` por defecto).
   - Si se proporciona `--alpha-spread-grid`, evalúa las combinaciones sobre los mismos folds cronológicos *walk-forward* y calcula métricas causales *out-of-sample* del último bloque (`spread_oos_mu_std`, `spread_oos_max_abs_mu`, `spread_calibration_slope = cov(y, mu) / var(mu)`), permitiendo auditar el *over-shrinkage* antes de promover un nuevo `data/models/{league_id}.json`.
   - Mantiene intacta la puerta estricta `beats_baseline and beats_v1`.

---

## §7. Integración en `backend/web/runtime.py` y `frontend/js/explainers.mjs`

- **`backend/web/runtime.py`:** reemplazar la instanciación de `InjuryAwareSignalOrchestrator` por `GuardedSignalOrchestrator` (subclase directa → `isinstance(..., InjuryAwareSignalOrchestrator)` sigue siendo `True`, por lo que `backend/web/app.py` no cambia ni una línea y `len(py_files) == 3`).
  - En `_build_live_container`: siempre activo con `DEFAULT_LEAGUE_SANITY_POLICIES`.
  - En `_build_mock_container`: activo con `DEFAULT_LEAGUE_SANITY_POLICIES` (`Q5`) para que el smoke E2E y `MOCK_MODE=true` prueben el mismo comportamiento productivo que `MOCK_MODE=false`.
- **`frontend/js/explainers.mjs` (`Q6`, manteniendo `len(fe_files) == 10`, CSP `'self'`, cero CDN/inline/secretos):**
  - Leer defensivamente `raw_odds_json.sanity_guard` dentro de `extractTechnicalDetails(signal)` (sin fallar en señales históricas que carezcan de ese objeto).
  - Priorizar en `summarizeSignalReason(signal)` el mensaje claro en español cuando `ev_sanity_rail_triggered === true` (*"Discrepancia extrema frente al mercado sharp; posible informacion de plantel/bajas no reflejada en el modelo."*) y cuando `per_game_cap_status === "duplicate_side_blocked"`.
  - Mostrar dentro de `<details>` *"Más información / ¿Por qué?"* (sin sobrecargar la tarjeta simple): `p_model_raw`, `p_market_fair`, `p_effective`, `w`, `ev_pct_raw` vs. `ev_pct_effective`, y `dedup_collapsed_count` / `per_game_cap_status` cuando estén presentes.

---

## §8. Invariantes (`INV-S14-01` a `INV-S14-08`)

| ID | Invariante | Garantía |
| --- | --- | --- |
| `INV-S14-01` | **Tope duro por partido:** para toda `(league_id, usage_date_utc, game_id)`, la suma de `stake_pct` de señales `APROBAR` nunca excede `max_game_exposure_fraction * 100` (`<= 2.0 %` NBA/Euroliga, `<= 1.5 %` NCAAB), y la suma diaria nunca excede `6.0 %`. | `T03`, `T04` |
| `INV-S14-02` | **Deduplicación determinista:** en una ejecución de `analyze_game`, jamás se emiten dos señales para la misma clave `(market, is_alternate, selection)` (o `(market, selection)` si `dedup_group_by_alternate=False`); el resultado es independiente del orden de `odds_event.markets`. | `T02` |
| `INV-S14-03` | **Riel de cordura `EV%` innegociable:** si `ev_pct_effective > max_sane_ev_pct`, ninguna ruta de código puede producir `verdict == APROBAR` ni `stake_pct > 0.0` (solo `REVISION_MANUAL` o `DESCARTAR` si Gemini emite `BLOCK`). | `T04` |
| `INV-S14-04` | **Invariantes de probabilidad tras blending:** `abs(sum(5 estados) - 1.0) < 1e-9`, `abs(1/fair_odds(probs_eff) - q_eff) < 1e-9` en líneas `.5`, `.0`, `.25` y `.75`, y `q_eff(A) + q_eff(B) == 1.0`. | `T01` |
| `INV-S14-05` | **Anti-re-análisis idempotente:** re-ejecutar `analyze_game` o `analyze_slate` el mismo día UTC sobre un lado ya `APROBAR` bloquea el duplicado (`DUPLICATE_SIDE_BLOCKED`, `stake_pct == 0.0`, sin invocar Gemini). | `T03` |
| `INV-S14-06` | **Aislamiento total por liga y causalidad `as_of_utc`:** políticas en `MappingProxyType`, exposición por partido/día filtrada por `league_id` y `as_of_utc <= cutoff`; `evaluate-blend` rechaza `as_of_utc` naive y nunca mezcla ligas ni filtra partidos futuros. | `T05`, `T06` |
| `INV-S14-07` | **Inmutabilidad y auditoría forense:** `raw_odds_json["sanity_guard"]` preserva `p_model_raw` y `ev_pct_raw` inmutables; cero cambios en triggers ni esquema SQLite. | `T04`, `T06` |
| `INV-S14-08` | **Cero cambios en Specs cerradas `01–06` ni en conteos de archivos:** `backend/web/` = `3` `.py`, `frontend/` = `10` archivos, cero red en tests y `MOCK_MODE=true`. | `T07` |

---

## §9. Casos Borde Obligatorios (`E01`–`E14`)

| ID | Caso borde | Comportamiento obligatorio |
| --- | --- | --- |
| `E01` | `weight == 1.0` | Identidad exacta: `probs_eff == probs_raw` (sin pérdida numérica por `brentq`). |
| `E02` | `weight <= 0.0`, `weight > 1.0`, `NaN/Inf`, o `market_fair_prob` fuera de `(0, 1)` | Rechazo estricto (`ValidationError` / `ValueError`). |
| `E03` | Línea entera (`-4.0`, `222.0`) y cuarto de línea (`-2.25`, `+4.75`) con blending `LINEAR` y `LOG_ODDS` | `brentq` converge con error `< 1e-9` preservando `p_push` / `p_half_win` / `p_half_loss` y suma `1.0`. |
| `E04` | Línea `.5` muy extrema donde `ppf` excede `±60` (Spread) o `[50, 350]` (Total) | Fallback seguro directo preservando `p_win = q_eff`, `p_loss = 1 - q_eff`, suma `1.0`. |
| `E05` | `odds_event` con 8 líneas distintas de `spread` en distinto orden | Deduplica exactamente al ganador por `(ev_eff, decimal_odds, is_sharp, -abs(line), bookmaker_key)` con `dedup_collapsed_count = 7`. |
| `E06` | Partido con `spread` (`EV +8%`) y `total` (`EV +12%`) ambos `math_passed` bajo `max_game_exposure_fraction = 0.02` | El ranking asigna primero al `total` (`+12%`, p. ej. `2.0%`); el `spread` ve `remaining_game = 0.0`, queda `EXHAUSTED` (`DESCARTAR`, `0.0%`, sin invocar Gemini). |
| `E07` | Partido ya tiene `1.2%` aprobado hoy (`max_game = 2.0%`) y nueva señal pide `1.5%` | `effective_max_stake = 0.8%` → `stake_pct = 0.8%`, `per_game_cap_status = CAPPED`. |
| `E08` | Re-análisis del mismo partido y mismo lado ya `APROBAR` el mismo día UTC | Bloqueado con `DUPLICATE_SIDE_BLOCKED`, `verdict = DESCARTAR`, `stake_pct = 0.0`, `0` llamadas a Gemini. |
| `E09` | `ev_pct_effective = 15.01%` (`> 15.0%`) con Gemini fresco devolviendo `CLEAR` | `ev_sanity_rail_triggered=True` → `verdict = REVISION_MANUAL`, `stake_pct = 0.0`, `recommended_stake_pct` conservado, advertencia explícita. |
| `E10` | `ev_pct_effective = 15.01%` con Gemini fresco devolviendo `BLOCK` | Se respeta `DESCARTAR` (nunca degrada un bloqueo a revisión ni permite aprobar). |
| `E11` | `ev_pct_effective == 15.00%` (frontera exacta) | **No** dispara el riel (`>` estricto); procede normal a `resolve_signal_verdict`. |
| `E12` | `critical_data_complete == False` | Persiste `DESCARTAR` + `MISSING_CRITICAL_DATA` deduplicado, `per_game_cap_status = NOT_APPLICABLE`, sin blending ni Gemini. |
| `E13` | `evaluate-blend` sobre BD vacía, `as_of_utc` naive o señales solo con `PUSH` | `as_of_utc` naive → error explícito (`exit 1`); BD vacía / solo `PUSH` → `log_loss = None`, `exit 0`, cero división por cero. |
| `E14` | Señal histórica sin `sanity_guard` o con `raw_odds_json` corrupto en `explainers.mjs` | Renderizado limpio y seguro (anti-XSS) sin lanzar excepciones. |

---

## §10. Pruebas Obligatorias (`T01`–`T07`, 100 % offline)

| Test | Cobertura verificada |
| --- | --- |
| `T01` (`test_pipeline_market_sanity.py`) | Blending exacto `LINEAR` y `LOG_ODDS` en `.5`, `.0`, `.25` y `.75` (Normal y Student-t): identidad `w=1.0`, complementariedad `q_eff(A)+q_eff(B)==1.0`, invariantes Spec 01 (`< 1e-9`), extremos `E01–E04`. |
| `T02` (`test_pipeline_market_sanity.py`) | Deduplicación determinista independiente de permutaciones del JSON upstream (`E05`), modo `dedup_group_by_alternate=True/False` y `dedup_collapsed_count`. |
| `T03` (`test_pipeline_market_sanity.py`) | Tope por partido (`WITHIN_CAP`, `CAPPED`, `EXHAUSTED`), ranking por `EV%` (`E06–E07`), anti-duplicado diario (`E08`), suma diaria `<= 6.0%` en `analyze_slate` multi-partido, y `0` llamadas a Gemini en descartadas. |
| `T04` (`test_pipeline_market_sanity.py`) | Riel `EV%` en frontera `15.00%` vs. `15.01%`, interacción `CLEAR -> REVISION_MANUAL` (`stake_pct=0.0`), `BLOCK -> DESCARTAR`, preservación inmutable de `SanityGuardAudit` en `raw_odds_json["sanity_guard"]`. |
| `T05` (`test_pipeline_market_sanity.py`) | CLI `evaluate-blend` (`--json` y texto, `0` red, BD read-only, deduplicación al primer snapshot pre-tipoff, aislamiento entre ligas, `E13`) + `ablate-model --alpha-spread-grid` y métricas OOS de calibración. |
| `T06` (`test_web_e2e.py`) | Smoke E2E offline confirmando `GuardedSignalOrchestrator` activo en `runtime.py`, sin exceso por partido ni duplicados, `sanity_guard` presente en snapshots nuevos y retrocompatibilidad con `explainers.mjs`. |
| `T07` (`tests/ui/` + higiene) | Tests Node v26 para `explainers.mjs` (razón `ev_sanity_rail_triggered`, `duplicate_side_blocked`, detalle técnico `p_model_raw` vs. `p_effective`, `E14`, anti-XSS), más verificación `len(py_files) == 3` en `backend/web/` y `len(fe_files) == 10` en `frontend/`. |

---

## §11. Criterios de Aceptación / DoD (13 Checks Obligatorios)

Una vez aprobada la Spec, Plan y Tasks, Spec 14 solo se marca `[x] Completada` cuando pasen los 13 checks:

1. Tests Node v26 al 100 % con cobertura `>= 80 %` en líneas, ramas y funciones sobre los 7 módulos puros de `frontend/js/`.
2. `pytest -v` al 100 % verde con sockets bloqueados (cero warnings críticos).
3. Cobertura con ramas en los 10 paquetes backend: `core_math >= 95 %`, `leagues >= 90 %`, `adapters >= 85 %`, `modeling >= 90 %`, `odds >= 85 %`, `gemini >= 85 %`, `services >= 90 %`, `api >= 90 %`, `web >= 85 %`, `pipeline >= 90 %`.
4. `mypy --strict` con `0` issues sobre los 10 paquetes backend.
5. Escáner de higiene sin `TODO`/`FIXME`/`pass`/`NotImplementedError`/secretos, `len(py_files) == 3` en `backend/web/` y `len(fe_files) == 10` en `frontend/`.
6. Reporte de `evaluate-blend` y `ablate-model --alpha-spread-grid` verificado en solo lectura sobre `data/engine.db` (`0` llamadas API) antes de decidir cualquier re-entrenamiento.

---

## §12. Decisiones Ratificadas por el Usuario (`Q1`–`Q6`)

Decisiones ratificadas el `2026-12-28` junto con `APROBADA SPEC 14`:

| ID | Estado | Decisión ratificada |
| --- | --- | --- |
| **Q1** | ✅ Aprobada | Aislar todo en `backend/pipeline/market_sanity.py` + `runtime.py` + `explainers.mjs`, con **cero cambios** en Specs cerradas `01–06`, `configs/leagues/*.yaml` ni esquema SQLite (`SanityGuardAudit` inmutable dentro de `raw_odds_json["sanity_guard"]`). |
| **Q2** | ✅ Aprobada | Deduplicar por `(market, is_alternate, selection)`, tope por partido `0.02` (`NBA`/`Euroliga`) y `0.015` (`NCAAB`), y bloquear re-análisis del mismo lado ya `APROBAR` el mismo día UTC (`DUPLICATE_SIDE_BLOCKED`). |
| **Q3** | ✅ Aprobada | `max_sane_ev_pct = 15.0 %` (`>` estricto) degradando a `REVISION_MANUAL` (`stake_pct = 0.0`, `recommended_stake_pct` conservado), manteniendo la llamada a Gemini para respetar `BLOCK -> DESCARTAR`. |
| **Q4** | ✅ Aprobada | Blending `LINEAR` por defecto con `blend_weight_spread = 0.25` y `blend_weight_total = 0.35`, soportando también `LOG_ODDS` y el subcomando CLI `evaluate-blend`. |
| **Q5** | ✅ Aprobada | Activar `GuardedSignalOrchestrator` en `live` y `mock`, añadir `--alpha-spread-grid` + diagnóstico OOS en `ablate-model`, y tras implementar re-entrenar `data/models/nba.json` con `v2_plus_sos` a `50 / 300`. |
| **Q6** | ✅ Aprobada | Actualizar `frontend/js/explainers.mjs` manteniendo `10` archivos en `frontend/`, CSP `'self'`, anti-XSS y retrocompatibilidad con snapshots antiguos. |
