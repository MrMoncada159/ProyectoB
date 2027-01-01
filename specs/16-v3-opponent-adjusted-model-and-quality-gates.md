# SPEC 16 — Modelo `v3` Ajustado por Oponente, Guardias de Calidad por Liga y Matcher NCAAB

| Campo | Valor |
|---|---|
| ID | `16-v3-opponent-adjusted-model-and-quality-gates` |
| Versión | `1.0.0` |
| Estado | 🟢 APROBADA (2026-12-31, Q1–Q6 ratificadas; ADR-0020) |
| Fecha | `2026-12-31` |
| Dependencias | Specs `01–15` (todas `[x] Completada`) |
| Cobertura mínima | `≥ 90 %` líneas y ramas en `backend/modeling/` y `backend/pipeline/`; `≥ 85 %` en `backend/odds/` y `backend/web/`; `≥ 80 %` L/R/F en Node v26 sobre los `7` módulos puros de `frontend/js/`; regresión intacta de los `10` paquetes backend y `mypy --strict` sobre los `10` paquetes |

> **Regla SDD:** Spec 16 aprobada (`ADR-0020`). El Plan ([16-v3-opponent-adjusted-model-and-quality-gates-plan.md](file:///c:/Users/julia/OneDrive/Desktop/ProyectoB/plans/16-v3-opponent-adjusted-model-and-quality-gates-plan.md)) y las Tasks ([16-v3-opponent-adjusted-model-and-quality-gates-tasks.md](file:///c:/Users/julia/OneDrive/Desktop/ProyectoB/tasks/16-v3-opponent-adjusted-model-and-quality-gates-tasks.md)) permanecen pendientes de aprobación (`APROBADO PLAN 16` y `APROBADAS TASKS 16`) antes de modificar cualquier archivo en `backend/`, `frontend/`, `configs/` o `tests/`.

---

## 1. Alcance, No-Alcance e Inmutabilidad

### 1.1 Alcance (cambios aditivos permitidos)
1. **`backend/modeling/` (nuevo esquema `v3` retrocompatible con `v1` y `v2`):**
   - `FeatureVersion.V3 = "v3"` y patrón `model_version` extendido a `v[123]`, manteniendo serialización bit-a-bit idéntica y el mismo `artifact_sha256` para modelos `v1`/`v2` ya persistidos.
   - Eficiencia ajustada por oponente tipo KenPom en `sos.py` (Ridge causal con *prior* bayesiano hacia la media de liga, *cap* opcional de margen en SOS y regresión de suerte en `3P%` con `lg_fg3_pct` causal).
   - Diferenciales explícitos de *Four Factors* (`eFG%`, `TOV%`, `ORB% + DRB%`, `FTr`) y residual bayesiano de suerte en `3P%` a nivel equipo (`N_0 = 200` intentos `3PA`).
   - Varianza heterocedástica `log_sigma` `v3` (`3PAr` combinado, `pace`, `inv_sqrt_min_games`, `|mu_spread|`) con regularización L2 `sigma_reg_alpha >= 0.0` sobre los pesos no-intercepto.
   - Recalibración causal *out-of-sample* (walk-forward interno) de pendiente (`mu_calibration_slope`) para `mu_spread`.
2. **`backend/pipeline/`:**
   - Ablación modular `v3` en `ablation.py` con `PromotionGate` estricto (`beats_baseline and beats_v1 and beats_v2`), `--sos-alpha-grid` y reporte de `cal_slp_all` (global OOS además del bloque final).
   - Nuevas guardias aditivas en `LeagueSanityPolicy` (`max_abs_spread`, `max_picks_per_game`, `spread_gate_mode`, `total_gate_mode`) aplicadas de forma consistente en `GuardedSignalOrchestrator` (Modo Estándar) y `analyze_high_prob_alternates` (Modo Alta Probabilidad).
   - Métricas de cola alta en `evaluate-blend`: `high_prob_ece` (`ECE_high_prob`) y `high_prob_brier` (`Brier_high_prob`) para `p_blend >= 0.65`.
   - Piso de probabilidad *sharp* en Spec 15 (`HighProbPolicy.min_market_fair_prob = 0.63`) con contador de embudo `discarded_low_market_prob`.
3. **`backend/odds/matcher.py`:**
   - Normalizador determinista de abreviaturas y tabla ampliada de alias explícitos exclusivamente para `LeagueId.NCAAB` (cero *fuzzy matching*, cero cambios en NBA/Euroliga, guardia de ambigüedad intacta).
4. **`frontend/` (`explainers.mjs` y `styles.css` únicamente):**
   - Aviso temporal determinista en la cabecera de cada partido cuando falten `> 4 horas` para `tipoff_utc` respecto a `as_of_utc` (cero `Date.now()`).
   - Render defensivo de los nuevos estados/campos (`SPREAD_CAP_EXCEEDED`, `GAME_PICK_LIMIT_REACHED`, `market_gate_mode`, `discarded_low_market_prob`) manteniendo exactamente **`10` archivos** en `frontend/` y CSP `'self'`.

### 1.2 No-Alcance e Inmutabilidad Estricta
- **Cero cambios** en `backend/core_math/`, `backend/leagues/`, `backend/adapters/`, `backend/gemini/`, `backend/services/`, `backend/api/`, `backend/web/` (se mantiene en `3` archivos `.py`), `configs/leagues/*.yaml`, `.env.example`, `pyproject.toml` ni en el esquema/triggers de SQLite.
- **Cero llamadas externas nuevas:** `v3`, la ablación, `evaluate-blend` y el matcher operan 100 % sobre datos ya persistidos en `data/engine.db` (`0` llamadas API).
- **Cero relajación constitucional:** `Kelly <= 0.25x`, tope diario `<= 6.0 %`, tope por partido `<= 2.0 %` (NBA/Euroliga) / `<= 1.5 %` (NCAAB), riel `EV > 15.0 %`, `as_of_utc` obligatorio con `GAME_COMPLETION_BUFFER = 4 h` y `MOCK_MODE=true` 100 % offline.

---

## 2. Evidencia Empírica Real (`data/engine.db`, solo lectura, `0` llamadas API)

### 2.1 Inventario actual (`2026-2027`)

| Liga | `final` en BD | Elegibles *walk-forward* | Omitidos (`< min_games_played`) | `scheduled` en BD |
|---|---:|---:|---:|---:|
| `NBA` | `458` | `330` | `128` | `56` |
| `NCAAB` | `1,578` | `371` | `1,207` | `123` |

### 2.2 Experimento *walk-forward* causal `v3` (`min_train_games=80`, `test_block_games=20`, `GAME_COMPLETION_BUFFER=4 h`)

#### NBA (`330` partidos elegibles, `a_s=50.0`, `a_t=300.0`)

| Variante | `S_NLL` | `S_CRPS` | `T_NLL` | `T_CRPS` | `comb_NLL` | `slp_all` | `> v2` |
|---|---:|---:|---:|---:|---:|---:|---|
| Baseline `v0` | `4.08444` | `7.97645` | `4.35334` | — | `8.43778` | — | — |
| `v1` | `4.03781` | `7.59742` | `4.34263` | `10.35773` | `8.38045` | — | — |
| `v2_plus_sos` (`sos=10`, control) | `4.02910` | `7.52739` | `4.34424` | `10.36341` | `8.37334` | `1.10` (`last=2.00`) | ref |
| `v3_win_sos_y22` (recorte `y_spread` `±22`) | `4.02990` | `7.53542` | `4.34424` | `10.36341` | `8.37414` | `1.25` | `False` |
| `v3_luck_sos` (`sos=10`, `3P luck=0.5`, sin recorte `y`) | `4.02268` | `7.47748` | `4.34299` | `10.34923` | `8.36567` | `1.06` | **`True`** |
| **`v3_luck_sos_cap22` (`sos=10`, `3P luck=0.5`, `sos_cap=22`)** | **`4.02189`** | **`7.47092`** | **`4.34299`** | **`10.34923`** | **`8.36489`** | **`1.02`** | **`True`** |
| `v3_luck_sos_cap22 + sig3 (L2=10) + slp` | `4.03512` | `7.49829` | `4.34804` | `10.36934` | `8.38316` | `1.10` | `False` |
| `v3_all (luck+ff+3p+sig3+slp)` | `4.03970` | `7.52678` | `4.35016` | `10.37944` | `8.38986` | `1.02` | `False` |

**Hallazgo clave NBA:** La regresión de suerte en `3P%` (`0.5`) sobre SOS junto con `sos_margin_cap=22.0` (sin recortar `y_spread`) supera claramente a `v2` en ambos mercados (`comb_NLL`: **`-0.00845`**, `S_CRPS`: **`-0.05647`**, `T_CRPS`: **`-0.01418`**) y lleva `slp_all` de `1.10` a **`1.02`**. En contraste, `y_spread` recortado a `±22` y `sigma_v3` sin compuerta empeoran NLL; por ello la ablación modular debe seleccionar solo los componentes que aportan mejora real.

#### NCAAB (`371` partidos elegibles, `a_t=300.0`)

| Variante | `S_NLL` | `S_CRPS` | `T_NLL` | `T_CRPS` | `comb_NLL` | `slp_all` | `> v2` |
|---|---:|---:|---:|---:|---:|---:|---|
| Baseline `v0` | `4.44848` | `11.45479` | `4.41865` | — | `8.86713` | — | — |
| `v1` (`a_s=100`) | `4.22233` | `9.11707` | `4.32662` | `10.11668` | `8.54895` | — | — |
| `v2_plus_sos` (`sos=10`, `a_s=100`, control) | `4.17391` | `8.69087` | `4.31332` | `9.97747` | `8.48723` | `1.16` | ref |
| `v3_luck_sos_y22` (recorte `y_spread` `±22`) | `4.24970` | `9.37846` | `4.30897` | `9.93580` | `8.55868` | `1.82` | `False` |
| `v3_luck_sos` (`sos=3.0`, `3P luck=0.5`, `a_s=100`) | `4.13581` | `8.36330` | `4.31014` | `9.94591` | `8.44595` | `1.19` | **`True`** |
| `v3_luck_sos + sig3 (L2=10) + slp` (`sos=3.0`, `a_s=100`) | `4.14409` | `8.40336` | `4.31858` | `9.98076` | `8.46267` | `1.04` | **`True`** |
| `v3_luck_sos_cap30` (`sos=3.0`, `3P luck=0.5`, `sos_cap=30`) | `4.14103` | `8.41096` | `4.31014` | `9.94591` | `8.45117` | `1.21` | **`True`** |
| **`v3_luck_sos + oos_slp` (`sos=3.0`, `3P luck=0.5`, `a_s=20.0`, sin `y22`)** | **`4.09272`** | **`8.01544`** | **`4.31014`** | **`9.94591`** | **`8.40286`** | **`1.02`** | **`True`** |

**Hallazgo clave NCAAB:** Recortar el objetivo `y_spread` a `±22` **daña severamente** NCAAB (`S_NLL`: `4.13581 -> 4.22496`, `slp_all`: `1.83`) porque en División I existen palizas legítimas de `25–35` puntos que son señal, no ruido. Reducir `sos_ridge_alpha` a `3.0`, aplicar regresión de suerte `3P%` (`0.5`), ajustar `ridge_alpha_spread` a `20.0` y recalibrar `cal_slp` OOS logra una mejora masiva frente a `v2` (`S_NLL`: **`-0.08119`**, `S_CRPS`: **`-0.67543` pts**, `comb_NLL`: **`-0.08437`**) con `slp_all = 1.02`.

### 2.3 Diagnóstico de `paper_trading_signals` y cola de alta probabilidad

| Liga / Mercado | Subconjunto | `n` | `mkt_LL` | `mod_LL` | Cola cruda `p_raw >= 0.65` (`n`, `avg_p` vs `hit`, `|diff|`, `Brier`) |
|---|---|---:|---:|---:|---|
| `NBA` / `SPREAD` | `ALL` (`|line|<=18`) | `178` | `0.69938` | `0.70125` | `n=37`, `0.742` vs `0.568` (`|diff|=0.174`, `Brier=0.2713`) |
| `NBA` / `TOTAL` | `ALL` | `240` | `0.69341` | **`0.67012`** | `n=23`, `0.687` vs `0.609` (`|diff|=0.078`, `Brier=0.2325`) |
| `NCAAB` / `SPREAD` | `ALL` | `49` | `0.69186` | `0.81378` | `n=14`, `0.740` vs `0.357` (`|diff|=0.383`, `Brier=0.3529`) |
| `NCAAB` / `SPREAD` | `|line| <= 18` | `24` | `0.68979` | `1.07016` | `n=8`, `0.749` vs `0.125` (`|diff|=0.624`, `Brier=0.4749`) |
| `NCAAB` / `SPREAD` | `|line| > 18` | `25` | `0.69385` | `0.56766` | `n=6`, `0.728` vs `0.667` (`|diff|=0.061`, `Brier=0.1901`) |
| `NCAAB` / `TOTAL` | `ALL` | `49` | `0.69658` | **`0.67831`** | `n=9`, `0.716` vs `0.667` (`|diff|=0.050`, `Brier=0.1956`) |

- Juegos con múltiples `APROBAR` en un mismo partido: NBA `1` (`espn_401910196`: 2 `spread` perdidos + 1 `total` ganado); NCAAB `0`.
- Con el blending actual (`w=0.25`), `tail(b25 >= 0.65)` dio `n=0` en líneas principales porque aún no se registran suficientes líneas alternativas liquidadas.

### 2.4 Diagnóstico real del matcher NCAAB (snapshot en caché `2026-12-31T03:11:23.957385Z`)

- Total eventos Odds API: **`52`** · Emparejados hoy: **`30`** (`57.7 %`) · No emparejados: **`22`** · Ambiguos: **`0`**.
- De los **`22`** no emparejados, **`21`** existen en `data/engine.db` dentro de `±2 h` y solo **`1`** no tiene partido en BD.
- Patrones exactos observados:
  - **Abreviaturas de token (`13+` partidos):** `St` → `State` (`Colorado St`, `Morehead St`, `Georgia St`, `Arkansas St`, `Missouri St`, `Sacramento St`, `New Mexico St`, `Montana St`, `Portland St`, `Jacksonville St`, `Kennesaw St`, `Wichita St`, `Tennessee St`), `CSU` → `Cal State` (`Bakersfield`, `Northridge`, `Fullerton`), `SE` → `Southeast` (`SE Missouri St`), `N` → `Northern` (`N Colorado`), `Int'l` → `International` (`Florida Int'l`).
  - **Alias institucionales explícitos:**
    - `Loyola (Chi) Ramblers` → `Loyola Chicago Ramblers`
    - `GW Revolutionaries` → `George Washington Revolutionaries`
    - `Arkansas-Little Rock Trojans` → `Little Rock Trojans`
    - `Tenn-Martin Skyhawks` → `UT Martin Skyhawks`
    - `Appalachian St Mountaineers` → `App State Mountaineers`
    - `Sam Houston St Bearkats` → `Sam Houston Bearkats`
    - `Florida Int'l Golden Panthers` → `Florida International Panthers`
    - `Long Beach St 49ers` → `Long Beach State Beach`
    - `Cal Baptist Lancers` → `California Baptist Lancers`
  - **Cobertura esperada tras Spec 16:** **`30/52 (57.7 %)` → `51/52 (98.1 %)`** con `0` *fuzzy matching*.

---

## 3. Modelo `v3` Causal (`backend/modeling/`)

### 3.1 Contratos y retrocompatibilidad (`contracts.py`)
- `FeatureVersion`: añadir `V3 = "v3"`.
- `FittedProjectionModel.model_version` y `ProjectionResult.model_version` / `FoldMetrics.model_version`: patrón `r"^(nba|euroleague|ncaab)-ridge-logsigma-v[123]-[0-9a-f]{12}$"`.
- Nuevos hiperparámetros opcionales en `ModelHyperparams` (preservando `@model_serializer` retrocompatible para que `v1` y `v2` con defaults mantengan exactamente el mismo JSON y `artifact_sha256`):
  - `sos_margin_cap: float | None = Field(default=None, ge=10.0, le=60.0)`
  - `three_pt_luck_weight: float = Field(default=0.0, ge=0.0, le=1.0)`
  - `target_spread_winsor_cap: float | None = Field(default=None, ge=10.0, le=60.0)`
  - `enable_v3_four_factors: bool = False`
  - `enable_v3_luck_feature: bool = False`
  - `enable_v3_sigma: bool = False`
  - `sigma_reg_alpha: float = Field(default=0.0, ge=0.0, le=1000.0)`
  - `enable_oos_slope_calibration: bool = False`
  - `oos_slope_prior_weight: float = Field(default=400.0, ge=1.0, le=10_000.0)`
  - `min_oos_calibration_samples: int = Field(default=40, ge=20, le=500)`
- Nuevos campos opcionales en `FittedMarketModel` (omitidos en serialización cuando conservan sus defaults `v1`/`v2`):
  - `sigma_feature_names: tuple[str, ...] = ("three_par", "pace")` (en `v3` con `enable_v3_sigma=True`: `("three_par", "pace", "inv_sqrt_min_games", "abs_mu_spread")`)
  - `sigma_theta`: generalizar a tupla de longitud igual a `1 + len(sigma_feature_names)` manteniendo `len == 3` en `v1`/`v2`.
  - `sigma_centers: tuple[float, ...] | None = None` y `sigma_scales: tuple[float, ...] | None = None` (fallback transparente a `z3_*`/`zp_*` para modelos `v1`/`v2`).
  - `mu_calibration_slope: float = Field(default=1.0, ge=0.6, le=2.0)`.
- `TeamV3Snapshot` / `MatchupFeaturesV3` opcionales dentro de `MatchupFeatures` (omitidos en `features_json()` si son `None` para preservar hashes previos).

### 3.2 Eficiencia ajustada por oponente tipo KenPom (`sos.py` y `features.py`)
1. `solve_causal_sos_raw` recibe opcionalmente `margin_cap: float | None` y `three_pt_luck_weight: float = 0.0` (con `lg_fg3_pct` calculado **exclusivamente** sobre partidos `tipoff_utc < data_cutoff_utc` de la misma `league_id`).
2. Para cada partido histórico causal `(home, away)` con `poss_game > 0`:
   - Si `margin_cap` está definido: recortar `margin = clamp(pts_h - pts_a, -margin_cap, +margin_cap)` preservando `mid = 0.5 * (pts_h + pts_a)` para obtener `ortg_h_adj = 100 * (mid + 0.5 * margin) / poss_game` y `ortg_a_adj = 100 * (mid - 0.5 * margin) / poss_game`.
   - Si `three_pt_luck_weight > 0.0`: restar `w * 3.0 * (fg3m - fg3a * lg_fg3_pct) * 100.0 / poss_game` a `ortg` ofensivo (eliminando ruido aleatorio de acierto triple sin tocar `pace`).
3. El sistema SPD Ridge conserva su *prior* bayesiano `ridge_alpha * I` hacia `(lg_ortg, lg_pace)`, permitiendo `sos_ridge_alpha` independiente por liga (ej. `NBA: 10.0`, `NCAAB: 3.0`).
4. **Regla anti-leakage:** las `RawSosRow` solo incluyen partidos con `tipoff_utc < as_of_utc - GAME_COMPLETION_BUFFER`.

### 3.3 Four Factors y regresión de suerte en `3P%`
- Diferenciales de *Four Factors* (ventana larga causal ya existente, sin nuevas llamadas API):
  - `ff_efg_diff = (h.efg_pct - h.opp_efg_pct) - (a.efg_pct - a.opp_efg_pct)`
  - `ff_tov_diff = (h.opp_tov_pct - h.tov_pct) - (a.opp_tov_pct - a.tov_pct)`
  - `ff_reb_diff = (h.orb_pct + h.drb_pct) - (a.orb_pct + a.drb_pct)`
  - `ff_ftr_diff = (h.ftr - h.opp_ftr) - (a.ftr - a.opp_ftr)`
- Residual bayesiano de suerte en `3P%` (prior `N_0 = 200.0` intentos `3PA` hacia `lg_fg3_pct` causal):
  - `off_luck = ((fg3m / fg3a) - (fg3m + 200 * lg_fg3_pct) / (fg3a + 200)) * (fg3a / max(poss, 1)) * 300.0`
  - `def_luck` análogo sobre triples permitidos.
  - `delta_3p_luck = (h.off_luck - h.def_luck) - (a.off_luck - a.def_luck)`.

### 3.4 Varianza heterocedástica `log_sigma` (`projection.py`)
- Cuando `enable_v3_sigma=True`, la matriz `Z` de escala incorpora:
  1. `three_par` combinado (`0.5 * (home_long.three_par + away_long.three_par)`)
  2. `pace` proyectado (`home_long.pace * away_long.pace / lg_pace`)
  3. `inv_sqrt_min_games = 1.0 / sqrt(min(home.games_available, away.games_available))`
  4. `abs_mu_spread = abs(mu_spread)`
- Los residuos `y_spread_raw - mu_spread` se evalúan **siempre contra el margen real sin winsorizar** para no subestimar `sigma`.
- La función objetivo MLE suma `sigma_reg_alpha * sum(theta[1:] ** 2)` (sin penalizar el intercepto `theta[0]`), con cotas `[_LOG_SIGMA_MIN, _LOG_SIGMA_MAX]` y `[-sigma_theta_bound, sigma_theta_bound]`.

### 3.5 Recalibración causal OOS de pendiente (`cal_slp`) en `mu_spread`
- Dentro de `fit_projection_model`, si `enable_oos_slope_calibration=True` y `len(samples)` permite al menos `min_oos_calibration_samples` predicciones internas *out-of-sample*:
  1. Ejecutar bloques cronológicos expansivos internos respetando `train.tipoff_utc + 4h <= block_start`.
  2. Acumular pares `(mu_raw_oos, y_actual_oos)`.
  3. Calcular `slope = clamp((sum(mu * y) + prior_w * 1.0) / (sum(mu^2) + prior_w), 0.70, 1.80)` (shrinkage Ridge hacia `1.0`).
  4. En `project(...)`, devolver `mu_spread_cal = mu_calibration_slope * mu_spread_raw`.
- Si no hay suficientes muestras internas, `mu_calibration_slope = 1.0` (fail-safe sin error).

### 3.6 Ablación científica y `PromotionGate` estricto (`backend/pipeline/ablation.py`)
- Variantes evaluadas sobre los mismos folds cronológicos:
  - `v1_baseline_model` (referencia histórica)
  - `v2_plus_sos` (control obligatorio)
  - Familia `v3` modular: `v3_luck_sos`, `v3_luck_sos_cap22`, `v3_luck_sos_y22`, `v3_luck_sos_ff`, `v3_luck_sos_3p_feat`, `v3_luck_sos_sigma3`, `v3_luck_sos_slp`, `v3_all`, más barrido `--sos-alpha-grid` (ej. `3,5,10`) y `--alpha-spread-grid` (ej. `20,50,100`).
- **Compuerta de promoción `v3` (`beats_v2`):**
  - `beats_baseline == True`
  - `beats_v1 == True` (`combined_nll < v1` y `combined_crps < v1`)
  - **`beats_v2 == True`** (`combined_nll < v2_control` y `combined_crps < v2_control`)
- Añadir `spread_calibration_slope_all` (pendiente sobre todos los folds OOS) junto a `spread_calibration_slope` (bloque final) y `beats_v2` en `AblationVariantResult`.
- Empate: preferir menor `combined_nll`, menor `combined_crps` y menor número total de parámetros.

---

## 4. Guardias de Calidad, Blending y Compuerta por Mercado (`backend/pipeline/`)

### 4.1 Nuevos enums y campos en `LeagueSanityPolicy` (`contracts.py`)
- `MarketGateMode(StrEnum)`: `ACTIVE = "active"`, `REVIEW_ONLY = "review_only"`, `BLOCKED = "blocked"`.
- Ampliar `PerGameCapStatus(StrEnum)` con:
  - `SPREAD_CAP_EXCEEDED = "spread_cap_exceeded"`
  - `GAME_PICK_LIMIT_REACHED = "game_pick_limit_reached"`
- Ampliar `LeagueSanityPolicy`:
  - `max_abs_spread: float | None = Field(default=None, gt=0.0, le=60.0)`
  - `max_picks_per_game: int = Field(default=1, ge=1, le=4)`
  - `spread_gate_mode: MarketGateMode = MarketGateMode.ACTIVE`
  - `total_gate_mode: MarketGateMode = MarketGateMode.ACTIVE`
- Defaults propuestos por liga (`DEFAULT_LEAGUE_SANITY_POLICIES`):

| Liga | `max_game_exposure` | `max_abs_spread` | `max_picks_per_game` | `blend_weight_spread` | `blend_weight_total` | `spread_gate_mode` | `total_gate_mode` |
|---|---:|---:|---:|---:|---:|---|---|
| `NBA` | `0.02` | `None` | `1` | `0.25` | `0.35` | `ACTIVE` | `ACTIVE` |
| `EUROLEAGUE` | `0.02` | `None` | `1` | `0.25` | `0.35` | `ACTIVE` | `ACTIVE` |
| `NCAAB` | `0.015` | `18.0` | `1` | `0.25` | `0.25` | `REVIEW_ONLY` | `ACTIVE` |

> **Nota sobre NCAAB `spread_gate_mode`:** Se propone iniciar en `REVIEW_ONLY` (registra señales para seguir midiendo `evaluate-blend` con `stake_pct = 0.0` y sin `APROBAR`, respetando `BLOCK -> DESCARTAR`) hasta confirmar con `n >= 50` que `v3` bate a `mkt_LL` en `SPREAD`.

### 4.2 Semántica exacta de ejecución (Estándar y Alta Probabilidad)
1. **Tope `max_abs_spread`:** antes de invocar Gemini, si `market is MarketType.SPREAD` y `max_abs_spread is not None` y `abs(selection_line) > max_abs_spread`: `verdict = DESCARTAR`, `stake_pct = 0.0`, `per_game_cap_status = SPREAD_CAP_EXCEEDED`, Gemini **no** se invoca.
2. **Compuerta de mercado (`market_gate_mode`):**
   - `BLOCKED`: `verdict = DESCARTAR`, `stake_pct = 0.0`, Gemini **no** se invoca.
   - `REVIEW_ONLY`: si `math_passed` era `True`, degrada `APROBAR -> REVISION_MANUAL` (`stake_pct = 0.0`), manteniendo `BLOCK -> DESCARTAR` de Gemini y emitiendo advertencia explícita (*"Mercado en modo revision hasta superar Log-Loss del mercado"*).
   - `ACTIVE`: comportamiento normal.
3. **Máximo `max_picks_per_game` (default `1`):** tras ordenar los candidatos del partido por `ev_eff.ev_pct` descendente, se contabilizan los picks `APROBAR` ya persistidos en el día UTC para ese `game_id` (entre ambos modos). Al alcanzar `max_picks_per_game`, cualquier candidato adicional del mismo partido se degrada a `DESCARTAR` con `stake_pct = 0.0` y `per_game_cap_status = GAME_PICK_LIMIT_REACHED` (Gemini **no** se invoca para el descartado).
4. **Auditoría en `SanityGuardAudit`:** añadir campos opcionales con default (`max_abs_spread: float | None = None`, `spread_cap_triggered: bool = False`, `market_gate_mode: MarketGateMode = MarketGateMode.ACTIVE`, `market_gate_triggered: bool = False`, `max_picks_per_game: int = 1`), persistidos de forma inmutable en `raw_odds_json["sanity_guard"]`.

---

## 5. Auditoría de Cola Alta (`evaluate-blend`) y Piso Sharp en Spec 15

### 5.1 `BlendWeightMetrics` (`backend/pipeline/contracts.py` y `market_sanity.py`)
- Nuevos campos aditivos:
  - `high_prob_threshold: float = 0.65`
  - `high_prob_count: int = Field(default=0, ge=0)`
  - `high_prob_ece: float | None = Field(default=None, ge=0.0, le=1.0)` (ECE ponderado sobre observaciones `p_blend >= 0.65` en bins de `5 %`: `[0.65, 0.70)`, …, `[0.95, 1.00]`)
  - `high_prob_brier: float | None = Field(default=None, ge=0.0, le=1.0)` (`sum(w * (p_blend - y)^2) / sum(w)` sobre `p_blend >= 0.65`)
- La salida de CLI `evaluate-blend` muestra las columnas `HP_n`, `HP_ECE` y `HP_Brier`.

### 5.2 Piso mínimo de mercado *sharp* en Modo Alta Probabilidad (`high_prob_alternates.py`)
- `HighProbPolicy` añade `min_market_fair_prob: float = Field(default=0.63, ge=0.50, le=0.90)`.
- Un candidato solo califica en Modo Alta Probabilidad si cumple simultáneamente:
  1. `q_eff >= active_policy.min_blended_prob` (`0.67`)
  2. **`market_fair_prob >= active_policy.min_market_fair_prob` (`0.63`)**
  3. `ev_eff.ev_pct >= min_ev_applied`
  4. `reference_overround <= max_alt_overround + OVERROUND_TOL` (`1.08`)
- Los descartados por el nuevo piso se contabilizan en `HighProbQuotaSummary.discarded_low_market_prob: int = 0` y el umbral aplicado se audita en `HighProbFilterAudit.min_market_fair_prob: float | None = None`.

---

## 6. Normalizador Determinista NCAAB (`backend/odds/matcher.py`)

Aplicado **exclusivamente** cuando `league_id is LeagueId.NCAAB` (cero *fuzzy matching*, cero impacto en NBA/Euroliga):

1. **Función pura `_normalize_ncaab_tokens(folded: str) -> str`:**
   - Expansiones posicionales y seguras sobre el texto ya doblado con NFKD:
     - `csu` → `cal state`
     - `se` → `southeast`, `sw` → `southwest`, `ne` → `northeast`, `nw` → `northwest` (cuando NO sean parte del nombre propio ya expandido)
     - Prefijo inicial `n ` → `northern `, `s ` → `southern `, `e ` → `eastern `, `w ` → `western ` (solo si siguen al menos 2 tokens adicionales, evitando colisiones en siglas cortas)
     - `mt` → `mount`
     - `int l` / `intl` → `international`
     - `miss` → `mississippi` (como token independiente, sin alterar `missouri` ni `mississippi`)
     - `pennsylvania` → `penn`
     - `st` → `state` **solo cuando no sea token inicial ni parte de `mt st` / `saint`** (protege `St. John's`, `St. Bonaventure`, `St. Peter's`, `St. Thomas`, `Mt. St. Mary's`).
2. **Ampliación explícita de `DEFAULT_TEAM_ALIASES[LeagueId.NCAAB]`** (evaluado tanto antes como después de `_normalize_ncaab_tokens`):
   - Todos los casos reales detectados en §2.4 (`loyola chi ramblers`, `gw revolutionaries`, `arkansas little rock trojans`, `tenn martin skyhawks`, `appalachian state mountaineers`, `sam houston state bearkats`, `florida international golden panthers`, `long beach state 49ers`, `cal baptist lancers`, etc.) + `liu` (`long island university sharks`), `texas a m cc` (`texas a m corpus christi islanders`), `uconn`, `unc`, `smu`.
3. **Protección anti-colisión:** si dos `GameRecord` distintos normalizan al mismo par `(home, away)` dentro de `±2 h`, ambos se descartan como `AMBIGUOUS_GAME_MATCH` (jamás se adivina).

---

## 7. Aviso Temporal `> 4 horas` y Soporte UI (`frontend/`)

1. **`frontend/js/explainers.mjs` (sin `Date.now()`, 100 % determinista):**
   - Exportar `computeHoursToTipoff(asOfUtc, tipoffUtc)` devolviendo horas decimales finitas o `null`.
   - En `renderGameGroupCard`, si `hoursToTipoff > 4.0`, renderizar en `.game-group-header` una insignia `.early-tipoff-pill`:
     `Faltan {X.X}h para el salto inicial — alineaciones y lesiones aun pueden cambiar`
     (usando `analysis.as_of_utc` o `group.picks[0].as_of_utc`, escapado con `escapeHtml`).
   - Ampliar `PER_GAME_CAP_LABELS` con `spread_cap_exceeded` y `game_pick_limit_reached`, y `summarizeSignalReason` con mensajes claros para tope de spread, límite de `1` pick por partido y compuerta de mercado `REVIEW_ONLY`/`BLOCKED`.
   - Mostrar `discarded_low_market_prob` en `renderHighProbFunnel` y `min_market_fair_prob` dentro de `<details>` cuando estén presentes (retrocompatible con snapshots Spec 15 previos).
2. **`frontend/styles.css`:** estilo responsive `.early-tipoff-pill` (sin `style=` inline, sin CDN, manteniendo `10` archivos en `frontend/`).

---

## 8. Invariantes Verificables

- `INV-S16-01`: Los modelos `v1` y `v2` existentes conservan exactamente su JSON serializado y `artifact_sha256` sin migrar archivos.
- `INV-S16-02`: Todo feature, `lg_fg3_pct`, `sos` y `cal_slp` de `v3` se calcula exclusivamente con datos `< as_of_utc - 4 h` de la misma `league_id` (`DataLeakageError` / `LeagueIsolationError` ante violaciones).
- `INV-S16-03`: Un candidato `v3` solo puede promoverse con `--promote-best` si cumple `beats_baseline and beats_v1 and beats_v2` (NLL y CRPS combinados estrictamente mejores que `v2_plus_sos`).
- `INV-S16-04`: Ningún residuo usado para ajustar `log_sigma` se winsoriza (`sigma` siempre refleja la varianza real del marcador).
- `INV-S16-05`: En una liga con `max_abs_spread=18.0`, ninguna señal con `|selection_line| > 18.0` puede recibir `APROBAR` ni `REVISION_MANUAL` ni invocar Gemini (`DESCARTAR`, `stake_pct = 0.0`).
- `INV-S16-06`: Con `max_picks_per_game=1`, ningún `game_id` puede terminar con `> 1` señal `APROBAR` en el mismo día UTC (ni dentro del mismo modo ni cruzando Estándar + Alta Probabilidad).
- `INV-S16-07`: Con `spread_gate_mode=REVIEW_ONLY`, ningún `SPREAD` puede emitir `APROBAR` ni `stake_pct > 0.0`; Gemini `BLOCK` sigue produciendo `DESCARTAR`.
- `INV-S16-08`: En Modo Alta Probabilidad, ninguna señal persistida puede tener `market_fair_prob < min_market_fair_prob` (`0.63`).
- `INV-S16-09`: `high_prob_brier` está en `[0.0, 1.0]`, `high_prob_ece` está en `[0.0, 1.0]`, y ambos son `None` cuando `high_prob_count == 0`.
- `INV-S16-10`: `_normalize_ncaab_tokens` no afecta en absoluto a `NBA` ni `EUROLEAGUE`, y no utiliza *fuzzy matching*.
- `INV-S16-11`: `computeHoursToTipoff` nunca invoca reloj del sistema (`Date.now()`) y solo muestra `.early-tipoff-pill` cuando `hours > 4.0`.
- `INV-S16-12`: `len(frontend/*) == 10`, `len(backend/web/*.py) == 3`, CSP `'self'`, cero cambios en Specs `01–06` ni en esquema SQLite.

---

## 9. Casos Borde (`E01–E16`)

- `E01`: Partido histórico en SOS con `fg3a == 0` → `adj_3p = 0.0` (cero división por cero).
- `E02`: `sos_margin_cap` activo en `v3` mientras `y_spread` permanece sin recortar en residuos de `log_sigma`.
- `E03`: `enable_oos_slope_calibration=True` con menos de `min_oos_calibration_samples` predicciones internas → `mu_calibration_slope = 1.0` limpio.
- `E04`: `mu_calibration_slope` extremo → recortado deterministamente a `[0.70, 1.80]`.
- `E05`: `v3` mejora a `v1` y al baseline pero NO mejora a `v2_plus_sos` → `beats_v2 = False`, `promoted = False`.
- `E06`: `|selection_line| == 18.0` exacto → aceptado; `18.25` o `-18.5` → `SPREAD_CAP_EXCEEDED`.
- `E07`: Partido con `2` líneas con EV positivo (`spread +8.2%`, `total +5.4%`) y `max_picks_per_game = 1` → solo `spread` puede evaluarse/aprobarse; `total` queda `GAME_PICK_LIMIT_REACHED`.
- `E08`: Re-análisis posterior del mismo `game_id` cuando ya existe `1` `APROBAR` hoy UTC → bloqueado en ambos modos (`GAME_PICK_LIMIT_REACHED` o `DUPLICATE_SIDE_BLOCKED`).
- `E09`: `spread_gate_mode = REVIEW_ONLY` con Gemini `CLEAR` → `REVISION_MANUAL`, `stake_pct = 0.0`; con Gemini `BLOCK` → `DESCARTAR`.
- `E10`: `spread_gate_mode = BLOCKED` → `DESCARTAR`, `stake_pct = 0.0`, `0` llamadas a Gemini.
- `E11`: `evaluate-blend` con `0` observaciones `>= 0.65` → `high_prob_count = 0`, `high_prob_ece = None`, `high_prob_brier = None`.
- `E12`: Oferta alternativa con `q_eff = 0.68` pero `market_fair_prob = 0.629` → descartada (`discarded_low_market_prob += 1`).
- `E13`: Equipos `St. John's` / `St. Bonaventure` / `Saint Mary's` / `Mt. St. Mary's` → **no** se transforman erróneamente a `State John's`.
- `E14`: Snapshot real NCAAB (`52` eventos) → `>= 51` emparejados y `0` falsos positivos / ambiguos.
- `E15`: `hoursToTipoff == 4.0` exacto → sin pill; `4.01` → con pill; `tipoff < as_of` o fecha inválida → sin pill (cero `NaN`).
- `E16`: Snapshots legados de Specs `07–15` sin los nuevos campos opcionales en `raw_odds_json` → render UI limpio sin errores.

---

## 10. Plan de Pruebas Offline (`MOCK_MODE=true`, sockets bloqueados)

- `T01` (`tests/test_modeling_v3.py`): SOS winsorizado + regresión `3P%`, Four Factors, `log_sigma` `v3` con regularización L2, recalibración causal OOS de pendiente, compatibilidad bit-a-bit `v1`/`v2` y guardias `DataLeakageError`/`LeagueIsolationError` (`E01–E04`).
- `T02` (`tests/test_pipeline_ablation_v3.py`): ablación `v3` + `PromotionGate` (`beats_baseline and beats_v1 and beats_v2`) + `--sos-alpha-grid` + `cal_slp_all` (`E05`).
- `T03` (`tests/test_pipeline_quality_gates.py`): `max_abs_spread=18.0`, `max_picks_per_game=1` (intra-modo y cross-mode), `spread_gate_mode` `ACTIVE`/`REVIEW_ONLY`/`BLOCKED`, `evaluate-blend` cola alta (`high_prob_ece`, `high_prob_brier`) y `min_market_fair_prob=0.63` en Spec 15 (`E06–E12`).
- `T04` (`tests/test_odds_ncaab_matcher.py`): los `21` pares reales verificados en §2.4 + `LIU`, `Texas A&M-CC`, `Mt. St. Mary's`, protección de nombres *Saint* (`St. John's`, `St. Bonaventure`, `Stetson`), aislamiento NBA/Euroliga y colisión ambigua (`E13–E14`).
- `T05` (`tests/frontend/explainers.test.mjs`): `computeHoursToTipoff`, `.early-tipoff-pill` (`> 4h` vs `<= 4h`), nuevos estados `sanity_guard`/`high_prob_filter`, compatibilidad legacy y anti-XSS (`E15–E16`).
- `T06` (`tests/test_web_e2e.py`): smoke E2E completo con `len(frontend/*) == 10`, `len(backend/web/*.py) == 3`, CSP `'self'`, cero secretos y cero tokens prohibidos.

---

## 11. Definición de Hecho (DoD)

1. Los `13` comandos DoD estándar (Node v26 `>= 80 %` L/R/F, `pytest --cov=backend --cov-branch -v`, los `10` umbrales de cobertura por ramas individuales con `modeling >= 90 %`, `pipeline >= 90 %`, `odds >= 85 %`, `web >= 85 %`, y `mypy --strict` sobre los `10` paquetes backend) pasan con código `0`.
2. Verificación offline sobre copia temporal o lectura pura de `data/engine.db` confirmando que `ablate-model` con `v3` reporta `beats_v2=True` tanto en `NBA` como en `NCAAB` (con `slp_all` cercano a `1.00`) antes de promover modelos reales.
3. Auditoría `git status --short` y `git ls-files .env data/` limpia (`len(frontend/*) == 10`, `len(backend/web/*.py) == 3`, cero cambios en Specs `01–06`, `configs/leagues/*.yaml` ni esquema SQLite).

---

## 12. Decisiones Clave Aprobadas (`Q1–Q6`)

- **Q1 (Winsorización separada: `sos_margin_cap` vs `target_spread_winsor_cap`) — ✅ APROBADO:**
  - `sos_margin_cap` y `target_spread_winsor_cap` se implementan como parámetros opcionales evaluados en ablación (sin forzar recorte de `y_spread` por defecto; los residuos de `log_sigma` se miden siempre contra el margen real sin recortar).
- **Q2 (Regulación `log_sigma` `v3` y `Four Factors` / `3P% luck` como bloques ablacionables) — ✅ APROBADO:**
  - `luck_sos`, `Four Factors + 3P luck feature`, `sigma_v3 + L2` y `oos_slope_calibration` se exponen como banderas independientes en `ModelHyperparams`, promoviendo únicamente el mejor subconjunto ganador que cumpla `beats_baseline and beats_v1 and beats_v2`.
- **Q3 (Compuerta de mercado NCAAB `SPREAD` y `max_abs_spread`) — ✅ APROBADO:**
  - En `DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NCAAB]`: `max_abs_spread = 18.0`, `blend_weight_total = 0.25`, `blend_weight_spread = 0.25`, `spread_gate_mode = MarketGateMode.REVIEW_ONLY` y `total_gate_mode = MarketGateMode.ACTIVE` hasta que `evaluate-blend` confirme que `v3` bate a `mkt_LL` en `SPREAD`.
- **Q4 (`max_picks_per_game = 1` global) — ✅ APROBADO:**
  - `max_picks_per_game = 1` señal `APROBAR` por partido y día UTC en las `3` ligas (`NBA`, `EUROLEAGUE`, `NCAAB`), combinando Modo Estándar y Modo Alta Probabilidad y conservando la de mayor `ev_eff.ev_pct`.
- **Q5 (Cola alta `evaluate-blend` y piso *sharp* `min_market_fair_prob`) — ✅ APROBADO:**
  - Se añaden `high_prob_ece` y `high_prob_brier` (`p_blend >= 0.65`, bins de `5 %`) en `evaluate-blend`, y se fija `min_market_fair_prob = 0.63` por defecto en `HighProbPolicy` (`Spec 15`), sumado a `min_blended_prob = 0.67` y `ev_pct >= min_ev_pct`.
- **Q6 (Normalizador determinista NCAAB + aviso visual `> 4 h`) — ✅ APROBADO:**
  - Se activa `_normalize_ncaab_tokens` + alias explícitos exclusivamente en `LeagueId.NCAAB` (protegiendo nombres *Saint*, cero *fuzzy matching*) en `backend/odds/matcher.py`, y se muestra `.early-tipoff-pill` cuando falten `> 4.0` h respecto a `as_of_utc` en `frontend/js/explainers.mjs` + `frontend/styles.css`, manteniendo exactamente `10` archivos en `frontend/` y CSP `'self'`.
