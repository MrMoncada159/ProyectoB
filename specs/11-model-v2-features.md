# Especificación 11 — Salto Matemático del Modelo v2 (`11-model-v2-features`)

| Campo | Valor |
| --- | --- |
| **ID** | `11-model-v2-features` |
| **Versión** | `v1.1.0` |
| **Estado** | 🟢 APROBADA (2026-12-23) |
| **Fecha** | `2026-12-23` |
| **Constitución** | `§0` (Reglas Absolutas), `§1` (Separación Matemática vs. Cualitativa), `§2` (Modelado Causal / Walk-Forward / Aislamiento por Liga), `§4` (Gobernanza SDD y Calidad) |
| **Dependencias** | `Spec 01 (core-math)`, `Spec 02 (league-schemas)`, `Spec 03 (stats-adapters)`, `Spec 03b (projection-model)`, `Spec 08 (live-pipeline)`, `Spec 08b (espn-ingestor)` |
| **ADR** | `ADR-0014` (Aceptada) |
| **Ámbito previsto (tras aprobar Plan/Tasks)** | `backend/modeling/` (`arenas.py`, `sos.py`, `contracts.py`, `features.py`, `projection.py`, `walk_forward.py`, `__init__.py`) y `backend/pipeline/` (`ablation.py`, `contracts.py`, `trainer.py`, `cli.py`, `__init__.py`). **Cero cambios** en Specs `01`, `02`, `03`, `04`, `05`, `06` (`backend/services/`, `backend/api/`), `07`/`09` (`frontend/`, `backend/web/`), ni `10` (`espn_injuries.py`). **Cero APIs nuevas** y **cero dependencias Python nuevas**. |

---

## §1. Objetivo y Motivación Empírica

Evolucionar el motor de proyección causal de `v1` (6 features estructurales por mercado) a una arquitectura `v2` modular, auditable y validada científicamente por ablación *walk-forward*, sin añadir ninguna fuente de datos externa ni romper ningún contrato ni test de las Specs `01`–`10`.

**Motivación empírica real (`data/engine.db`, NBA `2026-2027`, `419` partidos `FINAL`):**
- En el entrenamiento real `v1`, **Spread** superó al baseline constante con margen amplio incluso con regularización baja (`ridge_alpha = 1.0`, `nll_improvement ≈ +0.0407`; con `ridge_alpha = 100.0`, `nll_improvement = +0.035600`, `crps_improvement = +0.288451`).
- **Total**, en cambio, requirió una contracción fuerte (`ridge_alpha = 100.0`) para superar al baseline con un margen modesto (`nll_improvement = +0.006245`, `crps_improvement = +0.146712`).

Esto demuestra dos necesidades concretas:
1. Enriquecer la señal predictiva con variables de dominio estrictamente causales (fuerza del rival / SOS, forma reciente rápida, fatiga geográfica/altitud/gira e interacciones de estilo para Totals).
2. Desacoplar la regularización Ridge por mercado (`ridge_alpha_spread` vs. `ridge_alpha_total`) y exigir una **ablación offline reproducible** que solo promueva `v2` si supera tanto al baseline constante como a `v1` fuera de muestra.

---

## §2. Alcance

- **4 familias nuevas de variables causales** (`sos`, `recency`, `travel`, `matchups`), calculadas exclusivamente con partidos `FINAL` de la misma `league_id` y `season` con `tipoff_utc < as_of_utc - GAME_COMPLETION_BUFFER` (`4 h`).
- **Catálogo estático inmutable de las 30 arenas NBA** en `backend/modeling/arenas.py` (cero dependencias hacia `backend/pipeline/`), con degradación neutra limpia para Euroliga, NCAAB y partidos en sede neutral.
- **Regularización Ridge independiente por mercado** (`ridge_alpha_spread`, `ridge_alpha_total`) y **versionado dual `v1` / `v2`** con retrocompatibilidad SHA-256 byte-a-byte con artefactos `v1` ya persistidos en disco (`data/models/nba.json`).
- **Marco de validación científica por ablación offline** (`backend/pipeline/ablation.py` + subcomando CLI `python -m backend.pipeline ablate-model`) con puerta de promoción estricta (`beats_baseline` **y** `beats_v1`).
- **Extensión retrocompatible de `train-model`** para entrenar `v1` o `v2` con familias y alphas explícitos.
- **Compatibilidad transparente con `SignalOrchestrator` (Spec 06) y `backend/web/runtime.py` (Spec 08)** sin modificar dichos archivos.

---

## §3. No-Alcance

- **Cero llamadas a APIs externas nuevas** y cero cambios en `EnvSettings`, cuotas o `Hard Caps`.
- **Cero cambios en el esquema SQLite** (`games`, `team_box_scores`, `odds_snapshots`, `paper_trading_signals`).
- **Cero cambios en dependencias de `pyproject.toml`** (reutiliza `numpy`, `scipy` y `pydantic` ya instalados).
- **Cero modelado numérico de jugadores o lesiones** (la auditoría cualitativa de bajas ya vive en Spec 05 y Spec 10 vía Gemini).
- **Cero modelos no lineales caja negra** (`XGBoost`, LightGBM, redes neuronales) y **prohibición absoluta** de `KFold`, `train_test_split` o promedios de temporada completa.
- **Cero cambios en frontend/UI** (`frontend/`, `backend/web/`), API REST (`backend/api/`) o orquestador de señales (`backend/services/`).

---

## §4. Las 4 Familias Nuevas de Variables Causales

Todas las familias se calculan dentro de cada corte temporal `data_cutoff_utc = as_of_utc - GAME_COMPLETION_BUFFER` (`4 h`) únicamente con registros de `league_id` y `season` que satisfacen `tipoff_utc < data_cutoff_utc`.

### 4.1 Familia A (`sos`): Eficiencia y Ritmo Ajustados por Fuerza del Rival

Resuelta en un módulo dedicado `backend/modeling/sos.py` dentro de cada corte temporal (cero pre-cálculo global de temporada).

**Sistema Ridge cerrado para `ORtg` y `DRtg`:**
Sobre las observaciones equipo-partido $r$ (equipo ofensivo $i \in \{0,\dots,T-1\}$, rival defensivo $j \in \{0,\dots,T-1\}$, equipos ordenados lexicográficamente por `team_id` para determinismo total, indicador local $h_r = 0$ si `is_neutral_site`, si no $+1$ local / $-1$ visitante):

$$y_r = \text{ortg}_r - \overline{\text{ortg}}_{\text{lg}} \approx \alpha_i^{\text{off}} + \delta_j^{\text{def}} + \beta_{\text{hca}}\, h_r$$

Minimizando $\|X\theta - y\|_2^2 + \lambda_{\text{sos}} \|\theta\|_2^2$ con $\lambda_{\text{sos}} = \text{sos\_ridge\_alpha}$ (`10.0` por defecto, `> 0`), resuelto en un único `numpy.linalg.solve` sobre la matriz simétrica definida positiva $(X^\top X + \lambda_{\text{sos}} I)$ de dimensión $(2T+1) \times (2T+1)$:

- `ortg_sos[t] = clamp(lg_ortg + alpha_off[t], 40.0, 200.0)`
- `drtg_sos[t] = clamp(lg_ortg + delta_def[t], 40.0, 200.0)` *(misma convención que `drtg`: mayor valor = peor defensa)*

**Sistema Ridge cerrado para `Pace`:**
Una fila por partido $g$ entre equipos $i$ y $j$:

$$p_g = \text{pace}_g - \overline{\text{pace}}_{\text{lg}} \approx \pi_i + \pi_j$$

Minimizando $\|X_p \pi - p\|_2^2 + \lambda_{\text{sos}} \|\pi\|_2^2$ ($T \times T$ SPD):

- `pace_sos[t] = clamp(lg_pace + pi[t], 40.0, 150.0)`

**Features estructurales generadas (`+1` Spread, `+1` Total):**
- `pace_proj_sos = pace_sos_h * pace_sos_a / lg_pace`
- `ortg_exp_h_sos = ortg_sos_h + drtg_sos_a - lg_ortg`
- `ortg_exp_a_sos = ortg_sos_a + drtg_sos_h - lg_ortg`
- **Spread (antisimétrico):** `s_margin_sos = pace_proj_sos * (ortg_exp_h_sos - ortg_exp_a_sos) / 100.0`
- **Total (simétrico):** `s_total_sos = pace_proj_sos * (ortg_exp_h_sos + ortg_exp_a_sos) / 100.0`

### 4.2 Familia B (`recency`): Forma Reciente con Decaimiento Exponencial Rápido

En `v1`, `WindowStats` ya aplica decaimiento exponencial fijo `half_life_games = window_games / 2.0` (validador estricto en `backend/modeling/contracts.py:125`). Para **no romper ese contrato `v1`**, la Familia B calcula un perfil exponencial rápido adicional sobre el historial season-to-date `< data_cutoff_utc` de cada equipo:

- Parámetro configurable: `recency_half_life_games` (defecto `3.0` partidos, rango `(0.5, 20.0]`).
- Pesos: $w_k = 0.5^{k / h_{\text{rec}}}$, donde $k = 0$ es el partido más reciente previo a `data_cutoff_utc`.
- Variables ponderadas: `ortg`, `drtg`, `pace`, `efg_pct`, `tov_pct`, `orb_pct`, `drb_pct`, `ftr`.
- Expresa el **momentum (desviación `fast - long`)** para reducir colinealidad con las medias `short` y `long` de `v1`:

**Features estructurales generadas (`+2` Spread, `+2` Total):**
- `ff_mom(t) = (efg_fast - efg_long) - (tov_fast - tov_long) + 0.5 * (orb_fast - orb_long) + 0.25 * (ftr_fast - ftr_long)`
- **Spread (antisimétricos):**
  - `delta_net_momentum = ((ortg_fast_h - drtg_fast_h) - (ortg_long_h - drtg_long_h)) - ((ortg_fast_a - drtg_fast_a) - (ortg_long_a - drtg_long_a))`
  - `delta_ff_momentum = ff_mom_h - ff_mom_a`
- **Total (simétricos):**
  - `sum_pace_momentum = (pace_fast_h - pace_long_h) + (pace_fast_a - pace_long_a)`
  - `sum_scoring_env_momentum = ((ortg_fast_h + drtg_fast_h) - (ortg_long_h + drtg_long_h)) + ((ortg_fast_a + drtg_fast_a) - (ortg_long_a + drtg_long_a))`

### 4.3 Familia C (`travel`): Fatiga Geográfica, Altitud y Calendario Avanzado

Catálogo estático inmutable `NBA_ARENAS` en `backend/modeling/arenas.py`, indexado por el `api_basketball_team_id` canónico (`"132"`–`"161"`), usando `ArenaInfo(api_basketball_team_id, tricode, arena_name, latitude, longitude, altitude_m, utc_offset_std)`:

| ID | Tricode | Arena | Lat | Lon | Altitud (m) | UTC est. |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| `132` | `ATL` | State Farm Arena | `33.7573` | `-84.3963` | `320` | `-5` |
| `133` | `BOS` | TD Garden | `42.3662` | `-71.0621` | `10` | `-5` |
| `134` | `BKN` | Barclays Center | `40.6826` | `-73.9754` | `12` | `-5` |
| `135` | `CHA` | Spectrum Center | `35.2251` | `-80.8392` | `229` | `-5` |
| `136` | `CHI` | United Center | `41.8807` | `-87.6742` | `182` | `-6` |
| `137` | `CLE` | Rocket Arena | `41.4965` | `-81.6882` | `200` | `-5` |
| `138` | `DAL` | American Airlines Center | `32.7905` | `-96.8103` | `131` | `-6` |
| `139` | `DEN` | **Ball Arena** | `39.7487` | `-105.0077` | **`1609`** | `-7` |
| `140` | `DET` | Little Caesars Arena | `42.3411` | `-83.0553` | `183` | `-5` |
| `141` | `GSW` | Chase Center | `37.7680` | `-122.3877` | `5` | `-8` |
| `142` | `HOU` | Toyota Center | `29.7508` | `-95.3621` | `15` | `-6` |
| `143` | `IND` | Gainbridge Fieldhouse | `39.7640` | `-86.1555` | `218` | `-5` |
| `144` | `LAC` | Intuit Dome | `33.9442` | `-118.3425` | `37` | `-8` |
| `145` | `LAL` | Crypto.com Arena | `34.0430` | `-118.2673` | `91` | `-8` |
| `146` | `MEM` | FedExForum | `35.1382` | `-90.0506` | `102` | `-6` |
| `147` | `MIA` | Kaseya Center | `25.7814` | `-80.1870` | `3` | `-5` |
| `148` | `MIL` | Fiserv Forum | `43.0451` | `-87.9173` | `182` | `-6` |
| `149` | `MIN` | Target Center | `44.9795` | `-93.2761` | `253` | `-6` |
| `150` | `NOP` | Smoothie King Center | `29.9490` | `-90.0821` | `2` | `-6` |
| `151` | `NYK` | Madison Square Garden | `40.7505` | `-73.9934` | `11` | `-5` |
| `152` | `OKC` | Paycom Center | `35.4634` | `-97.5151` | `366` | `-6` |
| `153` | `ORL` | Kia Center | `28.5392` | `-81.3839` | `29` | `-5` |
| `154` | `PHI` | Xfinity Mobile Arena | `39.9012` | `-75.1720` | `12` | `-5` |
| `155` | `PHX` | Footprint Center | `33.4457` | `-112.0712` | `331` | `-7` |
| `156` | `POR` | Moda Center | `45.5316` | `-122.6668` | `15` | `-8` |
| `157` | `SAC` | Golden 1 Center | `38.5802` | `-121.4997` | `9` | `-8` |
| `158` | `SAS` | Frost Bank Center | `29.4270` | `-98.4375` | `198` | `-6` |
| `159` | `TOR` | Scotiabank Arena | `43.6435` | `-79.3791` | `76` | `-5` |
| `160` | `UTA` | **Delta Center** | `40.7683` | `-111.9011` | **`1288`** | `-7` |
| `161` | `WAS` | Capital One Arena | `38.8981` | `-77.0209` | `8` | `-5` |

*Distribución de husos estándar:* `13` en `UTC-5`, `9` en `UTC-6`, `3` en `UTC-7` (`DEN`, `PHX`, `UTA`), `5` en `UTC-8`.

**Constantes:**
- `EARTH_RADIUS_KM = 6371.0088`
- `TRAVEL_KM_CAP = 5000.0`
- `TZ_SHIFT_CAP = 3.0`
- `ALTITUDE_HIGH_M = 1200.0`
- `ALTITUDE_LOW_REF_M = 1000.0`
- `ROAD_TRIP_CAP = 6`

**Cálculo estrictamente causal desde partidos previos `< data_cutoff_utc`:**
- `arena_target`: `NBA_ARENAS.get(target.home_team_id)` si `league_id is LeagueId.NBA` y `not target.is_neutral_site`, si no `None`.
- `arena_prev(team)`: arena del último partido `FINAL` previo (`g_prev.home_team_id`) si `league_id is LeagueId.NBA` y `not g_prev.is_neutral_site`, si no `None`.
- `travel_km(team)`: distancia Haversine entre `arena_prev(team)` y `arena_target`, acotada a `[0.0, 5000.0]` si ambas arenas existen, si no `0.0`.
- `abs_tz_shift(team)`: `min(abs(arena_target.utc_offset_std - arena_prev.utc_offset_std), 3.0)` si ambas arenas existen, si no `0.0`.
- `away_at_altitude`: `1.0` si `not target.is_neutral_site`, `arena_target is not None`, `arena_target.altitude_m >= 1200.0`, y la arena previa del visitante (o su arena local base si el partido previo fue neutral) existe y cumple `altitude_m < 1000.0`; si no `0.0`.
- `road_trip_length(team)`: número consecutivo de partidos previos `FINAL` con `is_home == False` inmediatamente anteriores a `target`, acotado a `[0, 6]`. **Solo depende de `is_home`, por lo que funciona en NBA, Euroliga y NCAAB.**

**Degradación limpia multi-liga:**
- En `euroleague`, `ncaab`, `is_neutral_site=True` o `team_id` fuera de `NBA_ARENAS` (p. ej. fixtures sintéticos `"nba_team_01"`), `travel_km`, `abs_tz_shift` y `away_at_altitude` valen exactamente `0.0` sin lanzar errores.

**Features estructurales generadas (`+4` Spread, `+4` Total):**
- **Spread (antisimétricos en sede neutral):**
  - `delta_travel_km = (travel_km_h - travel_km_a) / 1000.0`
  - `delta_tz_shift = abs_tz_shift_h - abs_tz_shift_a`
  - `away_at_altitude` *(vale `0.0` en sede neutral)*
  - `delta_road_trip = float(road_trip_h - road_trip_a)`
- **Total (simétricos en sede neutral):**
  - `sum_travel_km = (travel_km_h + travel_km_a) / 1000.0`
  - `sum_tz_shift = abs_tz_shift_h + abs_tz_shift_a`
  - `altitude_game = 1.0 if (not is_neutral_site and arena_target is not None and arena_target.altitude_m >= 1200.0) else 0.0` *(vale `0.0` en sede neutral)*
  - `sum_road_trip = float(road_trip_h + road_trip_a)`

### 4.4 Familia D (`matchups`): Interacciones de Estilo para Totals y Spread

Calculada 100 % con los box scores ya almacenados en `team_box_scores` (`TeamBoxScoreRecord` ya incluye `fg3a`, `fg3m`, `fga`, `ftm`, `fta`, `orb`, `drb` y `turnovers` para ambos equipos, cero APIs nuevas).

**Métricas defensivas de triple en ventana larga (mismo decaimiento exponencial `long` de Spec 03b):**
- `opp_three_par = opp.fg3a / opp.fga` (acotado a `[0.0, 1.0]`).
- `opp_fg3_pct = opp.fg3m / opp.fg3a` si `opp.fg3a > 0`, acotado a `[0.0, 1.0]`; fallback determinista `0.35` únicamente si `opp.fg3a == 0`.

**Features estructurales generadas (`+3` Spread, `+4` Total):**
- **Total (estrictamente simétricos):**
  - `pace_interaction = ((home_long.pace - lg_pace) * (away_long.pace - lg_pace)) / lg_pace`
  - `three_pt_matchup = (home_long.three_par * away_v2.opp_three_par) + (away_long.three_par * home_v2.opp_three_par)`
  - `ftr_matchup = (home_long.ftr * away_long.opp_ftr) + (away_long.ftr * home_long.opp_ftr)`
  - `reb_matchup = (home_long.orb_pct * (1.0 - away_long.drb_pct)) + (away_long.orb_pct * (1.0 - home_long.drb_pct))`
- **Spread (estrictamente antisimétricos):**
  - `delta_three_pt_matchup = (home_long.three_par * away_v2.opp_fg3_pct) - (away_long.three_par * home_v2.opp_fg3_pct)`
  - `delta_ftr_matchup = (home_long.ftr * away_long.opp_ftr) - (away_long.ftr * home_long.opp_ftr)`
  - `delta_reb_matchup = (home_long.orb_pct * (1.0 - away_long.drb_pct)) - (away_long.orb_pct * (1.0 - home_long.drb_pct))`

### 4.5 Resumen de Dimensionalidad

| Configuración | Features Spread | Features Total |
| --- | ---: | ---: |
| `v1` (baseline model) | `6` | `6` |
| `v2` + `sos` | `7` | `7` |
| `v2` + `recency` | `8` | `8` |
| `v2` + `travel` | `10` | `10` |
| `v2` + `matchups` | `9` | `10` |
| `v2_all` (`sos+recency+travel+matchups`) | `16` | `17` |

*(Dimensionalidad compacta y bien condicionada para regresión Ridge sobre ~290+ partidos de entrenamiento.)*

---

## §5. Contratos Pydantic v2, Regularización Separada y Compatibilidad `v1`/`v2`

### 5.1 Nuevos `StrEnum` en `backend/modeling/contracts.py`

- `FeatureVersion`: `V1 = "v1"`, `V2 = "v2"`.
- `FeatureFamily`: `SOS = "sos"`, `RECENCY = "recency"`, `TRAVEL = "travel"`, `MATCHUPS = "matchups"`.
- Orden canónico único: `CANONICAL_FAMILY_ORDER = (FeatureFamily.SOS, FeatureFamily.RECENCY, FeatureFamily.TRAVEL, FeatureFamily.MATCHUPS)`.

### 5.2 Extensión Retrocompatible de `ModelHyperparams`

```python
class ModelHyperparams(BaseModel):
    model_config = STRICT

    ridge_alpha: float = Field(default=1.0, ge=0.0, le=10_000.0)
    z_clip: float = Field(default=3.0, gt=0.0, le=5.0)
    sigma_theta_bound: float = Field(default=0.5, gt=0.0, le=1.0)
    feature_version: FeatureVersion = FeatureVersion.V1
    enabled_families: tuple[FeatureFamily, ...] = ()
    ridge_alpha_spread: float | None = Field(default=None, ge=0.0, le=10_000.0)
    ridge_alpha_total: float | None = Field(default=None, ge=0.0, le=10_000.0)
    sos_ridge_alpha: float = Field(default=10.0, gt=0.0, le=10_000.0)
    recency_half_life_games: float = Field(default=3.0, gt=0.5, le=20.0)
```

**Validadores (`mode="after"`):**
- Si `feature_version is FeatureVersion.V1`: `enabled_families` **debe** estar vacío (`()`).
- Si `feature_version is FeatureVersion.V2`: `enabled_families` **debe** ser no vacío, sin duplicados y respetar estrictamente `CANONICAL_FAMILY_ORDER`.
- Método helper `effective_ridge_alpha(market: MarketType) -> float`: devuelve `ridge_alpha_spread` (si `market is SPREAD` y no es `None`), `ridge_alpha_total` (si `market is TOTAL` y no es `None`), o `ridge_alpha` como fallback.

**Serialización retrocompatible crítica (`@model_serializer`):**
- Cuando `feature_version is FeatureVersion.V1`, `enabled_families == ()`, `ridge_alpha_spread is None`, `ridge_alpha_total is None`, `sos_ridge_alpha == 10.0` y `recency_half_life_games == 3.0`, `model_dump(mode="json")` emite **exactamente** `{"ridge_alpha": ..., "z_clip": ..., "sigma_theta_bound": ...}`.
- En cualquier otro caso (`v2`, o `v1` con alphas separados / parámetros distintos al default), emite el diccionario completo de todos los campos de forma canónica.
- **Resultado:** el artefacto `data/models/nba.json` `v1` ya existente en disco sigue validando su `artifact_sha256` sin cambiar un solo byte, y todos los hashes `...-ridge-logsigma-v1-<12hex>` de Specs `03b` y `08` permanecen idénticos.

### 5.3 `TeamV2Snapshot` y `MatchupFeaturesV2`

- `TeamV2Snapshot` (`STRICT`): `ortg_sos`, `drtg_sos`, `pace_sos`, `ortg_fast`, `drtg_fast`, `pace_fast`, `efg_fast`, `tov_fast`, `orb_fast`, `drb_fast`, `ftr_fast`, `opp_three_par`, `opp_fg3_pct`, `travel_km` (`>= 0`, `<= 5000`), `abs_tz_shift` (`>= 0`, `<= 3`), `road_trip_length` (`int`, `0..6`).
- `MatchupFeaturesV2` (`STRICT`): `sos_ridge_alpha`, `recency_half_life_games`, `home: TeamV2Snapshot`, `away: TeamV2Snapshot`, `away_at_altitude: bool`, `altitude_game: bool`.
- Campo opcional añadido a `MatchupFeatures`: `v2_features: MatchupFeaturesV2 | None = None`.
  - Si `critical_data_complete` es `False`, `v2_features` puede ser `None`.
  - Para `MatchupFeatures.features_json()`: incluir `v2_features` solo cuando no es `None` (o cuando se habilite), manteniendo salida JSON canónica ordenada (`sort_keys=True`, `allow_nan=False`). *(Si algún test de Spec 03b compara igualdad de `features_json()` entre ejecuciones idénticas, la serialización determinista la preserva 100 %.)*

### 5.4 Versionado `model_version` y Generalización de Ridge

- Regex ampliada en `FittedProjectionModel`, `ProjectionResult` y `FoldMetrics` (`backend/modeling/contracts.py`):
  `r"^(nba|euroleague|ncaab)-ridge-logsigma-v[12]-[0-9a-f]{12}$"`
- Validador adicional en `FittedProjectionModel`: el tag `v1` / `v2` en `model_version` **debe** coincidir exactamente con `self.hyperparams.feature_version.value`.
- `_fit_market_model` en `backend/modeling/projection.py`:
  - Reemplaza `np.diag([0.0, 1.0, 1.0, 1.0, 1.0, 1.0])` por `np.diag([0.0] + [1.0] * (x_raw.shape[1] - 1))` (penaliza todo coeficiente excepto el intercepto / `home_court`).
  - Usa `hyperparams.effective_ridge_alpha(market)` de forma independiente para Spread y Total.
- `_predict_market` y `project`:
  - Extraen exactamente el vector de features definido por `model.hyperparams.feature_version` y `model.hyperparams.enabled_families`, validando coincidencia exacta contra `market_model.feature_names`.
  - **Guardia anti-skew train/serve:** si `model.hyperparams.feature_version is FeatureVersion.V2` y `features.v2_features is None` (o sus `sos_ridge_alpha` / `recency_half_life_games` difieren del modelo en más de `1e-12`), lanza `ModelConfigMismatchError`.

### 5.5 Compatibilidad Transparente con Spec 06 y Spec 08

`SignalOrchestrator` (`backend/services/orchestrator.py`, Spec 06 cerrado) invoca:
```python
feature_builder = FeatureBuilder(repository=self._stats_repo, league_config=league_config)
features = feature_builder.build_matchup_features(target=TargetGame.from_game_record(game), as_of_utc=cutoff)
projection = project(model=fitted_model, features=features, league_config=league_config)
```
Por ello:
- `FeatureBuilder` acepta opcionalmente `sos_ridge_alpha: float = 10.0` y `recency_half_life_games: float = 3.0`, pero **calcula `v2_features` automáticamente por defecto** siempre que `critical_data_complete=True` (`< 2 ms` offline en CPU).
- `project(...)` inspecciona `fitted_model.hyperparams.feature_version` y `enabled_families`: si el artefacto es `v1`, extrae solo las 6 features `v1`; si es `v2`, extrae el vector `v2` exacto.
- `model_store.py` y `backend/web/runtime.py` (recarga en caliente por `(st_mtime_ns, st_size)`) sirven tanto `v1` como `v2` **sin modificar una sola línea** de Specs `06`, `07`, `09` ni `10`.

---

## §6. Validación Científica por Ablación y Puerta de Promoción

### 6.1 Nuevo Módulo `backend/pipeline/ablation.py` y Contratos

Nuevos contratos `STRICT` en `backend/pipeline/contracts.py`:
- `AblationVariantResult`: `name`, `hyperparams`, `spread_nll`, `spread_crps`, `total_nll`, `total_crps`, `combined_nll`, `combined_crps`, `spread_nll_delta_vs_v1`, `total_nll_delta_vs_v1`, `combined_nll_delta_vs_v1`, `combined_crps_delta_vs_v1`, `beats_baseline: bool`, `beats_v1: bool`, `n_features_spread`, `n_features_total`, `n_folds`.
  - Convención de delta vs. `v1`: `delta = metric(v1) - metric(variant)` (positivo = **mejora**).
- `PromotionDecision`: `promoted: bool`, `selected_variant: str | None`, `reason: str`, `artifact_path: str | None`, `artifact_sha256: str | None`.
- `AblationReport`: `league_id`, `season`, `evaluation_as_of_utc`, `walk_forward_config`, `baseline_variant: str` (`"v1_baseline_model"`), `variants: tuple[AblationVariantResult, ...]`, `best_candidate_variant: str | None`, `promotion: PromotionDecision`.

### 6.2 Subcomando CLI `ablate-model` (100 % Offline, `0` Llamadas API)

```text
python -m backend.pipeline ablate-model \
  --league nba --season 2026-2027 \
  [--as-of-utc ...] \
  [--min-train-games 80] [--test-block-games 20] \
  [--ridge-alpha 100.0] \
  [--ridge-alpha-spread ...] [--ridge-alpha-total ...] \
  [--sos-ridge-alpha 10.0] [--recency-half-life 3.0] \
  [--promote-best] [--db ...] [--models-dir ...] [--json]
```

Evalúa las **6 variantes obligatorias** sobre exactamente los mismos folds cronológicos y el mismo `evaluation_as_of_utc`:
1. `v1_baseline_model`: `feature_version="v1"`, `enabled_families=()`
2. `v2_plus_sos`: `feature_version="v2"`, `enabled_families=("sos",)`
3. `v2_plus_recency`: `feature_version="v2"`, `enabled_families=("recency",)`
4. `v2_plus_travel`: `feature_version="v2"`, `enabled_families=("travel",)`
5. `v2_plus_matchups`: `feature_version="v2"`, `enabled_families=("matchups",)`
6. `v2_all`: `feature_version="v2"`, `enabled_families=("sos", "recency", "travel", "matchups")`

Además, si exactamente `2` o `3` familias individuales mejoran `combined_nll` frente a `v1_baseline_model`, `ablate-model` evalúa también de forma determinista la variante **`v2_winning_subset`** (combinación de esas familias en orden canónico `CANONICAL_FAMILY_ORDER`) bajo la misma puerta `PromotionGate`.

### 6.3 Extensión Retrocompatible de `train-model`

Añade banderas opcionales sin cambiar el comportamiento por defecto (`v1`):
- `--feature-version {v1,v2}` (defecto `v1`)
- `--families` (lista separada por comas de `sos,recency,travel,matchups`)
- `--ridge-alpha-spread FLOAT` (defecto `None` -> hereda `--ridge-alpha`)
- `--ridge-alpha-total FLOAT` (defecto `None` -> hereda `--ridge-alpha`)
- `--sos-ridge-alpha FLOAT` (defecto `10.0`)
- `--recency-half-life FLOAT` (defecto `3.0`)

### 6.4 Puerta de Promoción Estricta (`PromotionGate`)

Un candidato `v2` solo puede ser promovido a `data/models/{league_id}.json` (con `--promote-best`) si cumple simultáneamente:
1. `candidate.beats_baseline is True` (Spread y Total superan al baseline constante en NLL **y** CRPS), **Y**
2. `candidate.beats_v1 is True`:
   - `combined_nll(candidate) < combined_nll(v1)`, **Y**
   - `combined_crps(candidate) < combined_crps(v1)`, donde `combined_nll = spread.model_mean_nll + total.model_mean_nll` y `combined_crps = spread.model_mean_crps + total.model_mean_crps`.

Si se elige entre varios candidatos `v2` que cumplen ambas condiciones (incluyendo `v2_winning_subset` cuando aplique), gana el de menor `combined_nll` (desempate determinista: menor `combined_crps`, menor cantidad total de features por parsimonia, y luego nombre lexicográfico). Si **ninguno** cumple, `promotion.promoted = False` y **no se sobrescribe** `data/models/{league_id}.json`.

---

## §7. Invariantes Matemáticos y Anti-Leakage

| ID | Invariante | Tolerancia / Regla |
| --- | --- | --- |
| `INV-V2-01` | **Causalidad estricta `< as_of_utc - 4 h`:** SOS, Recency, Travel y Matchups solo consumen partidos `FINAL` con `tipoff_utc < as_of_utc - 4 h`. | Exacto (`0` partidos futuros o en buffer) |
| `INV-V2-02` | **Aislamiento por liga:** cero cruce de partidos, SOS o referencias entre `nba`, `euroleague` y `ncaab`. | `LeagueIsolationError` |
| `INV-V2-03` | **Antisimetría exacta de Spread en sede neutral:** al intercambiar `home ↔ away` con `is_neutral_site=True`, `mu_spread(B, A) == -mu_spread(A, B)` y `sigma_spread(B, A) == sigma_spread(A, B)`. | `<= 1e-9` |
| `INV-V2-04` | **Simetría exacta de Total en sede neutral:** al intercambiar `home ↔ away` con `is_neutral_site=True`, `mu_total(B, A) == mu_total(A, B)` y `sigma_total(B, A) == sigma_total(A, B)`. | `<= 1e-9` |
| `INV-V2-05` | **Determinismo byte-a-byte:** mismos datos + `as_of_utc` + `ModelHyperparams` producen exactamente el mismo `model_version`, coeficientes y `AblationReport`. | Exacto |
| `INV-V2-06` | **Retrocompatibilidad SHA-256 `v1`:** artefactos `v1` previos en disco cargan y validan `artifact_sha256` sin modificación. | Exacto |
| `INV-V2-07` | **Cero `KFold` / `train_test_split` / red:** escáner AST anti-`KFold` en verde y `socket.socket` bloqueado en todos los tests. | Exacto |

---

## §8. Casos Borde Obligatorios

| ID | Escenario | Comportamiento esperado |
| --- | --- | --- |
| `E01` | Partido futuro o dentro del buffer `< 4 h` presente en SQLite | Ignorado por SOS, Recency, Travel y Matchups; cero cambio en `v2_features`. |
| `E02` | Equipo con `< min_games_played` previos a `data_cutoff_utc` | `critical_data_complete=False`, `v2_features=None` (sin inventar proyecciones). |
| `E03` | `is_neutral_site=True` en partido objetivo | `travel_km = 0.0`, `abs_tz_shift = 0.0`, `away_at_altitude = False`, `altitude_game = False`. |
| `E04` | Liga `euroleague` o `ncaab` (sin catálogo de arenas) | Distancia, huso y altitud degradan a `0.0` / `False`; `road_trip_length` sigue activo. |
| `E05` | Partido previo de un equipo fue en sede neutral | `travel_km = 0.0` y `abs_tz_shift = 0.0` sin error; para `away_at_altitude` se evalúa la arena base del visitante si existe. |
| `E06` | Visitante juega en Denver (`1609 m`) viniendo de Utah (`1288 m`) | `away_at_altitude = False` (no viene de arena `< 1000 m`), mientras `altitude_game = True`. |
| `E07` | Juego histórico con `opp.fg3a == 0` | `opp_fg3_pct` usa fallback determinista `0.35` sin división por cero ni `NaN`. |
| `E08` | `ModelHyperparams(feature_version="v1", enabled_families=("sos",))` | Rechazado con `ValidationError`. |
| `E09` | `ModelHyperparams(feature_version="v2", enabled_families=())` o familias duplicadas/desordenadas | Rechazado con `ValidationError`. |
| `E10` | `project(...)` con modelo `v2` y `features.v2_features is None` o `sos_ridge_alpha`/`recency_half_life_games` distinto | Rechazado con `ModelConfigMismatchError` (anti-skew train/serve). |
| `E11` | Carga de `data/models/nba.json` `v1` existente en disco | Pasa `artifact_sha256`, `model_version` `...-v1-...` y `hyperparams` idénticos. |
| `E12` | `ablate-model --promote-best` cuando ningún `v2` cumple `beats_baseline and beats_v1` | `promotion.promoted = False`; no modifica ni sobrescribe el archivo de modelo existente. |
| `E13` | Mezcla de partidos de otra liga al construir features / SOS | Rechazado con `LeagueIsolationError`. |
| `E14` | `ridge_alpha_spread != ridge_alpha_total` | Solo cambian los coeficientes del mercado cuyo alpha cambió; el otro queda idéntico. |

---

## §9. Escenarios de Prueba Verificables

| ID | Cobertura | Verificación exigida |
| --- | --- | --- |
| `T01` | Causalidad y anti-leakage (`INV-V2-01`) | Insertar partidos futuros y dentro del buffer `< 4 h` no cambia ni un bit de `v2_features` (SOS, Recency, Travel, Matchups). |
| `T02` | Solver SOS Ridge (`sos.py`) | En fixture controlado, el equipo con igual `ORtg` bruto ante rivales más fuertes obtiene mayor `ortg_sos`; determinismo exacto ante permutación del orden de filas. |
| `T03` | Catálogo de 30 arenas (`arenas.py`) | Correspondencia 1:1 con `NBA_CANONICAL_TEAMS`, Haversine `LAL ↔ BOS ≈ 4169 km` (±10 km), huso `3 h`, Denver `1609 m`, Utah `1288 m`, degradación neutra `0.0` en Euroliga/NCAAB/neutral. |
| `T04` | Simetría y antisimetría neutral (`INV-V2-03/04`) | Con `v2_all` y `is_neutral_site=True`, permutar `home ↔ away` cumple `mu_s(B,A) == -mu_s(A,B)`, `sigma_s(B,A) == sigma_s(A,B)`, `mu_t(B,A) == mu_t(A,B)`, `sigma_t(B,A) == sigma_t(A,B)` dentro de `1e-9`. |
| `T05` | Regularización independiente por mercado | Variar `ridge_alpha_total` dejando fijo `ridge_alpha_spread` mantiene idénticos los coeficientes de Spread y modifica los de Total (y viceversa). |
| `T06` | Compatibilidad retroactiva `v1` + integración Spec 06 | Artefacto `v1` firmado con `artifact_sha256` (esquema JSON previo exacto) carga correctamente, y `SignalOrchestrator` proyecta transparentemente un modelo `v2` sin tocar `backend/services/`. |
| `T07` | Ablación offline (`ablate-model`) y puerta de promoción | Ejecuta las 6 variantes determinísticamente con `socket.socket` bloqueado, verifica deltas vs. `v1`, promueve cuando supera `v1` + baseline y bloquea sobrescritura cuando no mejora. |
| `T08` | Gobernanza y calidad | Cobertura de ramas, `mypy --strict` sobre los 10 paquetes y escáner AST anti-`KFold` en verde. |

---

## §10. Definition of Done (DoD) y Kill Criteria

**DoD obligatorio (tras aprobar Plan y Tasks):**
- `backend/modeling`: cobertura de ramas `>= 90 %`.
- `backend/pipeline`: cobertura de ramas `>= 90 %`.
- Cero regresiones en los otros 8 paquetes backend (`core_math >= 95 %`, `leagues >= 90 %`, `adapters >= 85 %`, `odds >= 85 %`, `gemini >= 85 %`, `services >= 90 %`, `api >= 90 %`, `web >= 85 %`).
- Tests UI Node v26: `>= 80 %` en líneas, ramas y funciones.
- `mypy --strict` sin errores en los 10 paquetes backend.
- `socket.socket` bloqueado en todos los tests offline y escáner estático anti-`KFold` en verde.

**Kill Criteria (bloqueo inmediato):**
- Cualquier ruptura en tests existentes de Specs `01`–`10` o fallo de validación `artifact_sha256` en artefactos `v1` existentes.
- Cualquier violación de `INV-V2-01` (leakage temporal), `INV-V2-03` (antisimetría neutral) o `INV-V2-04` (simetría neutral).
- Promoción automática a `data/models/{league_id}.json` de un modelo `v2` que no cumpla `beats_baseline and beats_v1`.

---

## §11. Decisiones Ratificadas (`Q1–Q6`, 2026-12-23)

- **Q1 (Solver SOS — Familia A) — Aprobada:** solver SOS con **Ridge cerrado determinista** (`sos_ridge_alpha = 10.0`, solve `O(T³)` que estima simultáneamente `ortg_sos`, `drtg_sos`, `beta_hca` y `pace_sos`).
- **Q2 (Forma reciente — Familia B) — Aprobada:** ventana exponencial rápida (`recency_half_life_games = 3.0`) expresada como momentum `fast - long`, preservando intactos los `WindowStats` de `v1`.
- **Q3 (Catálogo de 30 arenas NBA — Familia C) — Aprobada:** `backend/modeling/arenas.py` con las 30 arenas NBA (`"132"`–`"161"`, `ALTITUDE_HIGH_M = 1200 m` para `DEN` y `UTA`), degradando distancia/huso/altitud a `0.0` en sede neutral, Euroliga y NCAAB y manteniendo `road_trip_length` activo en las 3 ligas.
- **Q4 (Criterio objetivo `beats_v1` y ganador de ablación) — Aprobada:** criterio estricto `beats_v1` (`beats_baseline == True` y `combined_nll(v2) < combined_nll(v1)` y `combined_crps(v2) < combined_crps(v1)`), permitiendo promover el mejor subconjunto ganador de la ablación (`v2_winning_subset` si `2` o `3` familias mejoran `combined_nll` frente a `v1`) en vez de forzar `v2_all` si alguna familia mete ruido.
- **Q5 (Regularización independiente por mercado) — Aprobada:** `ridge_alpha_spread` y `ridge_alpha_total` opcionales en `ModelHyperparams` (heredando `ridge_alpha` si son `None`) y configurables en `train-model` y `ablate-model`.
- **Q6 (Compatibilidad transparente con Spec 06 y SHA-256 de `v1`) — Aprobada:** `FeatureBuilder` calcula `v2_features` automáticamente cuando `critical_data_complete=True` (con guarda anti-skew en `project(...)`) y `@model_serializer` retrocompatible en `ModelHyperparams` para conservar intacto el `artifact_sha256` del `data/models/nba.json` `v1` actual sin tocar Specs `01`–`07`, `09` ni `10`.
