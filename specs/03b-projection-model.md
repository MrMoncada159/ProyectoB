# SPEC 03b — Projection Model `(mu, sigma)` con features causales y validación walk-forward (`backend/modeling/`)

| Campo | Valor |
|---|---|
| ID | `03b-projection-model` |
| Estado | 🟢 APROBADA (2026-12-21) |
| Versión | 1.1.0 |
| Fecha | 2026-12-21 |
| Dependencias | `01-core-math` (`STRICT`, `DistributionFamily`, `MarketType`, `Selection`, `LineProbabilityInput`, `line_probabilities`, `RiskGuards`), `02-league-schemas` (`LeagueConfig`, `LeagueId`), `03-stats-adapters` (`StatsHistoryRepository`, `GameRecord`, `TeamBoxScoreRecord`, `GameStatus`, `validate_as_of_utc`, `DataLeakageError`, `InvalidAsOfUtcError`, `LeagueIsolationError`) |
| Constitución | §0 (Regla Suprema), §1 (SDD, DoD), §2 (guardia `as_of_utc`, walk-forward obligatorio, aislamiento total por liga, `critical_data_complete`, optimización NLL/CRPS), §4 (`model_version` y `features_json` para el snapshot de Paper Trading) |
| ADR | ADR-0005 (Aceptada) |
| Cobertura mínima | ≥ 90 % líneas **y** ramas en `backend/modeling/` (manteniendo ≥ 95 % en `backend/core_math/`, ≥ 90 % en `backend/leagues/` y ≥ 85 % en `backend/adapters/`) |
| Tests obligatorios | `tests/test_projection_model.py` |

## 1. Objetivo
Construir un paquete **100 % offline y determinista** que, para un partido objetivo de una liga concreta y un instante `as_of_utc`, produzca:
1. Un vector de **features estrictamente causales** (Four Factors ofensivos/defensivos con decaimiento temporal, `Pace`, `ORtg`, `DRtg` normalizados por prórrogas, perfil de tiro `3PAr`, descanso, *back-to-back*, *3-in-4* y sede neutral) calculado solo con partidos `FINAL` de la misma `league_id` cuya información estaba disponible antes de `as_of_utc`.
2. Dos proyecciones paramétricas independientes por liga — `(mu_spread, sigma_spread)` y `(mu_total, sigma_total)` — compatibles 1:1 con `LineProbabilityInput` de Spec 01 (`sigma` = parámetro de **escala**, D2/ADR-0002; `df` del YAML de la liga cuando `distribution = student_t`).
3. Un **backtest walk-forward** expansivo que reporte **NLL** y **CRPS** *out-of-sample* por liga y mercado, y demuestre mejora frente a un baseline ingenuo (media + escala constante por liga) sobre un dataset histórico determinista versionado en `tests/fixtures/modeling/`.
4. Un `model_version` determinista y un `features_json` canónico auditables, listos para el snapshot de `paper_trading` (Spec 06).

## 2. Alcance
- Paquete nuevo `backend/modeling/`:
  - `exceptions.py`: `ModelingError` (base), `FeatureComputationError`, `ModelFitError`, `DegenerateSigmaError`, `IncompleteProjectionError`, `ModelConfigMismatchError`, `WalkForwardInsufficientDataError`. Las violaciones temporales y de liga **reutilizan** `DataLeakageError`, `InvalidAsOfUtcError` y `LeagueIsolationError` de `backend.adapters.exceptions` (misma jerarquía para que Spec 06 las capture de forma uniforme).
  - `contracts.py`: contratos Pydantic v2 `STRICT` del §7.
  - `features.py`: `FeatureBuilder` (Bloque A).
  - `metrics.py`: NLL y CRPS en forma cerrada para Normal y Student-t (Bloque C).
  - `projection.py`: ajuste ridge de `mu`, ajuste MLE de `sigma` log-lineal, baseline ingenuo y `project(...)` (Bloque B).
  - `walk_forward.py`: `run_walk_forward(...)` (Bloque C).
  - `__init__.py`: API pública explícita (`__all__`).
- Dataset histórico sintético determinista en `tests/fixtures/modeling/{nba,euroleague,ncaab}/{games.json,box_scores.json}` (mismo esquema JSON que `tests/fixtures/stats/`) y su generador reproducible `tests/fixtures/modeling/generate_synthetic_history.py` (§8).
- Dependencia explícita `"numpy>=1.26,<3.0"` en `pyproject.toml` (ya instalada transitivamente por `scipy`; se declara porque `backend/modeling/` la importa directamente).

## 3. No-Alcance (prohibido en esta spec)
- **Cero red y cero APIs externas:** `backend/modeling/` no importa `httpx`, `socket`, `urllib`, `requests`, `backend.adapters.http_client`, `backend.adapters.env_settings`, `stats_api_basketball`, `stats_nba_api` ni `stats_mock`. Su única fuente de datos es `StatsHistoryRepository` (lecturas con `as_of_utc` obligatorio).
- **Cero mezcla entre ligas:** ningún ajuste, normalización, referencia de liga, escala de features ni `sigma` usa datos de otra `league_id`. Cada liga tiene su propio `FittedProjectionModel`.
- **Cero reloj de pared:** prohibido `datetime.now`, `datetime.utcnow`, `time.time` o similares; todo instante entra como parámetro explícito.
- **Cero aleatoriedad en `backend/modeling/`:** prohibido `random`, `numpy.random`, `shuffle`, `permutation`; el ajuste es determinista.
- **Cero validación no cronológica:** prohibido `KFold`, `StratifiedKFold`, `GroupKFold`, `ShuffleSplit`, `train_test_split`, `cross_val_score`, `cross_validate` y promedios de temporada completa (solo agregados *season-to-date* con corte temporal).
- **Cero selección por *accuracy*:** prohibido `accuracy_score` o cualquier criterio de selección que no sea NLL/CRPS.
- **Cero cuotas, EV, stake o Gemini:** pertenecen a Specs 04, 05 y 06. Esta spec solo entrega `(mu, sigma)` y features auditables.
- **Cero persistencia de modelos en disco o BD:** los modelos ajustados son objetos inmutables en memoria (la persistencia del snapshot es de Spec 06).
- **Cero `scikit-learn`, `statsmodels`, `pandas` u otras dependencias nuevas** distintas de `numpy` explícito.

---

## 4. Bloque A — Feature engineering estrictamente causal

### 4.1 Guardias temporales y de liga (orden obligatorio en `build_matchup_features`)
1. `validate_as_of_utc(as_of_utc)` → `InvalidAsOfUtcError` si es *naive* o con offset ≠ UTC.
2. `target.league_id is league_config.league_id`, si no → `LeagueIsolationError`.
3. `as_of_utc <= target.tipoff_utc`, si no → `DataLeakageError` (prohibido proyectar un partido ya iniciado).
4. **Buffer de finalización:** `data_cutoff_utc = as_of_utc − GAME_COMPLETION_BUFFER`, con `GAME_COMPLETION_BUFFER = timedelta(hours=4)`. Todas las lecturas del repositorio usan `as_of_utc = data_cutoff_utc`. Motivo: en un backtest, un partido iniciado 1 h antes de `as_of_utc` figura hoy como `FINAL`, pero su resultado **no** era conocible en `as_of_utc`; el buffer elimina esta fuga sutil (más estricto que la Constitución, nunca menos).
5. Lecturas permitidas (únicamente estas dos, una vez por llamada):
   - `repository.list_completed_games(league_id=..., as_of_utc=data_cutoff_utc, season=target.season)`
   - `repository.list_team_box_scores(league_id=..., as_of_utc=data_cutoff_utc, season=target.season)`
6. **Re-verificación en Python:** cada `GameRecord`/`TeamBoxScoreRecord` recibido se comprueba con `league_id is target.league_id` (si no → `LeagueIsolationError`) y `tipoff_utc < data_cutoff_utc` (si no → `DataLeakageError`), aunque el repositorio ya lo garantice (doble cerrojo).
7. Alcance temporal: solo la temporada `target.season` (*season-to-date* causal). No se usan temporadas previas.

### 4.2 Métricas por partido de equipo (team-game `j`)
Para el equipo `T` en el partido `j` (con su rival `O` del mismo `game_id`; si falta la fila del rival → `FeatureComputationError`):

| Métrica | Fórmula |
|---|---|
| Posesiones del equipo | $\text{poss}_T = \text{fga}_T + 0.44\,\text{fta}_T - \text{orb}_T + \text{tov}_T$ |
| Posesiones del partido | $\text{poss}_j = \tfrac{1}{2}(\text{poss}_T + \text{poss}_O)$; si $\text{poss}_j \le 0$ → `FeatureComputationError` |
| Minutos reales | $m_j = \text{regulation\_minutes} + 5\cdot\text{overtime\_periods}_j$ |
| Pace (por duración reglamentaria) | $\text{pace}_j = \text{poss}_j \cdot \text{regulation\_minutes} / m_j$ |
| ORtg / DRtg (por 100 posesiones) | $\text{ORtg}_j = 100\,\text{pts}_T/\text{poss}_j$, $\text{DRtg}_j = 100\,\text{pts}_O/\text{poss}_j$ |
| eFG% ofensivo / defensivo | $(\text{fgm} + 0.5\,\text{fg3m})/\text{fga}$ de `T` / de `O` |
| TOV% ofensivo / defensivo | $\text{tov}/(\text{fga} + 0.44\,\text{fta} + \text{tov})$ de `T` / de `O` |
| ORB% / DRB% | $\text{orb}_T/(\text{orb}_T + \text{drb}_O)$ / $\text{drb}_T/(\text{drb}_T + \text{orb}_O)$ (denominador 0 → `FeatureComputationError`) |
| FTR ofensivo / defensivo | $\text{ftm}/\text{fga}$ de `T` / de `O` |
| 3PAr | $\text{fg3a}_T/\text{fga}_T$ |

Ejemplo de referencia (verificable con tolerancia `1e-9`): NBA, `overtime_periods = 1`, equipo `fga=85, fta=20, orb=10, tov=12, pts=110`, rival `fga=88, fta=18, orb=9, tov=14, pts=104` → `poss_T = 95.8`, `poss_O = 100.92`, `poss_j = 98.36`, `pace_j = 89.080754716981`, `ORtg_j = 111.834078893859`, `DRtg_j = 105.734038226922`.

### 4.3 Ventanas con decaimiento temporal
- Para cada ventana `W ∈ {short, long}` con tamaño `N_W` (`rolling_games_short`, `rolling_games_long` del YAML): se toman los últimos `n = min(N_W, disponibles)` partidos del equipo, ordenados del más reciente (`k = 0`) al más antiguo.
- Pesos: $w_k = 0.5^{\,k / h_W}$ con vida media $h_W = N_W / 2$ partidos (derivada del YAML; sin hiperparámetros nuevos).
- Cada métrica de §4.2 se agrega como media ponderada: $\bar{x}_W = \sum_k w_k x_k / \sum_k w_k$.
- Referencia numérica (`N = 5`, `h = 2.5`): `w = (1.0, 0.757858283255, 0.574349177499, 0.435275281648, 0.329876977693)`, `Σw = 3.097359720095`.
- `WindowStats.games_used = n` y `long_window_full = (n_long == rolling_games_long)`.

### 4.4 Calendario, fatiga y localía (relativo a `target.tipoff_utc`)
- `rest_hours = (target.tipoff_utc − tipoff del último partido previo del equipo) / 1 h`; `None` si no hay partido previo.
- `is_back_to_back = rest_hours is not None and rest_hours < 30.0` (estricto: `30.0 h` exactas **no** es *back-to-back*).
- `is_three_in_four = (nº de partidos previos con 0 < target.tipoff_utc − tipoff ≤ 78 h) ≥ 2` (3 partidos en una ventana de 4 días-calendario: 72 h + 6 h de tolerancia por variación horaria del tip-off).
- `rest_days_capped = min(rest_hours, 96.0) / 24.0` (`None` → la matchup queda incompleta por §4.6).
- `is_neutral_site` se toma de `TargetGame`.

### 4.5 Referencia de liga (*season-to-date*, misma liga)
`LeagueReference` = medias simples (sin ponderar) de `pace_j`, `ORtg_j` y `3PAr_j` sobre **todas** las filas team-game de la liga con `tipoff_utc < data_cutoff_utc` en `target.season`. Requiere `team_games_used ≥ LEAGUE_REFERENCE_MIN_TEAM_GAMES = 20`; si no, `league_reference = None` y razón `LEAGUE_REFERENCE_UNAVAILABLE`.

### 4.6 Completitud crítica (sin inventar proyecciones)
- Un equipo es completo si `games_available ≥ league_config.min_games_played`. Como `rolling_games_short ≤ min_games_played` (Spec 02), la ventana corta siempre está llena cuando el equipo es completo; la larga puede usar `min_games_played ≤ n < rolling_games_long` partidos.
- `MatchupFeatures.critical_data_complete = home completo AND away completo AND league_reference is not None AND ambos rest_hours is not None`.
- Si es `False`: las ventanas del equipo incompleto son `None`, `missing_reasons` lista las causas (`HOME_INSUFFICIENT_GAMES`, `AWAY_INSUFFICIENT_GAMES`, `LEAGUE_REFERENCE_UNAVAILABLE`, `HOME_NO_PREVIOUS_GAME`, `AWAY_NO_PREVIOUS_GAME`), **no se lanza excepción**, y `project(...)` devuelve `ProjectionResult` con `spread = None`, `total = None`. Spec 06 traslada `critical_data_complete = False` a `RiskGuards`, disparando `CircuitBreaker.MISSING_CRITICAL_DATA` (stake = 0).

---

## 5. Bloque B — Modelo de proyección `(mu, sigma)` por liga

### 5.1 Features estructurales (ventana `W ∈ {short, long}`)
- $\text{pace}^{proj}_W = \text{pace}_{H,W}\cdot\text{pace}_{A,W}/\text{lg\_pace}$
- $\text{ortg}^{exp}_{H,W} = \text{ORtg}_{H,W} + \text{DRtg}_{A,W} - \text{lg\_ortg}$; $\text{ortg}^{exp}_{A,W} = \text{ORtg}_{A,W} + \text{DRtg}_{H,W} - \text{lg\_ortg}$
- $s^{total}_W = \text{pace}^{proj}_W\,(\text{ortg}^{exp}_{H,W} + \text{ortg}^{exp}_{A,W})/100$
- $s^{margin}_W = \text{pace}^{proj}_W\,(\text{ortg}^{exp}_{H,W} - \text{ortg}^{exp}_{A,W})/100$
- Calendario: $\Delta\text{rest} = \text{rest}_H - \text{rest}_A$, $\Sigma\text{rest} = \text{rest}_H + \text{rest}_A$ (días con tope 4), y análogos $\Delta/\Sigma$ para `b2b` y `3in4` (0.0/1.0).
- Varianza: $v_{3par} = \tfrac{1}{2}(\text{3PAr}_{H,long} + \text{3PAr}_{A,long})$ y $v_{pace} = \text{pace}^{proj}_{long}$.

### 5.2 Media `mu` — regresión ridge determinista (forma cerrada, `numpy.linalg.solve`)
Objetivos: `y_spread = home_score − away_score` y `y_total = home_score + away_score` (incluyendo prórrogas, como liquidan las casas).

| Mercado | Diseño `x` (en este orden) | Tratamiento |
|---|---|---|
| Spread | `[h, s_margin_short, s_margin_long, Δrest, Δb2b, Δ3in4]` con `h = 0.0` si sede neutral, `1.0` si no | **Sin intercepto** (antisimetría: en sede neutral, intercambiar equipos invierte `mu`). Columnas ≠ `h` escaladas por su RMS de entrenamiento (sin centrar; RMS = 0 → escala 1.0). `h` es la ventaja de cancha en puntos. |
| Total | `[1, s_total_short, s_total_long, Σrest, Σb2b, Σ3in4]` | Intercepto no penalizado. Columnas ≠ intercepto centradas y escaladas por media/desv. típica de entrenamiento (desv. = 0 → escala 1.0). |

$\hat\beta = (X^\top X + \alpha P)^{-1} X^\top y$, con `P = diag(0, 1, 1, 1, 1, 1)` (no se penaliza `h` ni el intercepto) y `α = hyperparams.ridge_alpha`. `numpy.linalg.LinAlgError` o coeficientes no finitos → `ModelFitError`. Las constantes de escalado se congelan con el set de entrenamiento y se reutilizan en inferencia.

### 5.3 Escala `sigma` — modelo log-lineal heterocedástico por MLE
- Residuos in-sample $r_i = y_i - \hat\mu_i$. Si `std(r) < 1e-9` → `DegenerateSigmaError`.
- $\log\sigma_i = \theta_0 + \theta_1\,z^{3par}_i + \theta_2\,z^{pace}_i$, con $z$ = estandarización de entrenamiento de $v_{3par}$ y $v_{pace}$, **recortada** a `[−z_clip, z_clip]` (`z_clip = 3.0` por defecto).
- $\theta$ minimiza $\sum_i \text{NLL}(r_i;\,0,\,\sigma_i)$ con la familia de la liga (`norm` o `t(df)` con `df` del YAML; `sigma` = **escala**, D2) mediante `scipy.optimize.minimize(method="L-BFGS-B")`, `x0 = (log std(r), 0, 0)`, cotas `θ0 ∈ [ln 1, ln 50]`, `θ1, θ2 ∈ [−θ_bound, θ_bound]` (`θ_bound = 0.5`). `success = False` o resultado no finito → `ModelFitError`.
- En inferencia, si `sigma ∉ [SIGMA_MIN = 1.0, SIGMA_MAX = 50.0]` o no es finito → `DegenerateSigmaError` (nunca se recorta silenciosamente).
- `sigma > league_config.max_sigma_for_market(market)` **no** es error: se reporta `sigma_above_max = True` para que el cortacircuito `SIGMA_ABOVE_MAX` de Spec 01 actúe en Spec 06.

### 5.4 Baseline ingenuo (por liga y mercado)
- `mu_baseline` = media de `y` en el set de entrenamiento del fold.
- `sigma_baseline` = escala constante MLE de `y − mu_baseline` con la misma familia/`df` (Normal: desviación típica poblacional; Student-t: `scipy.optimize.minimize_scalar(method="bounded")` en `[1.0, 50.0]`).
- Se entrena con **exactamente** los mismos partidos y folds que el modelo.

### 5.5 Inferencia `project(...)`
Comprobaciones en orden: (1) `features.league_id is model.league_id is league_config.league_id` → si no, `LeagueIsolationError`; (2) `model.distribution`/`model.df` iguales a `league_config` → si no, `ModelConfigMismatchError`; (3) `model.fit_as_of_utc <= features.tipoff_utc` → si no, `DataLeakageError` (un modelo ajustado con información posterior al partido no puede proyectarlo); (4) si `features.critical_data_complete is False` → `ProjectionResult` sin proyecciones; (5) si no, `MarketProjection` para Spread y Total.

### 5.6 `model_version` determinista
`model_version = f"{league_id}-ridge-logsigma-v1-{sha12}"`, donde `sha12` son los 12 primeros hex de `sha256` sobre el JSON canónico (`sort_keys=True`, `separators=(",", ":")`, floats con `repr`) de: `league_id`, `season`, `fit_as_of_utc` (formato canónico de 27 chars), `distribution`, `df`, `hyperparams`, coeficientes, constantes de escalado y `θ` de ambos mercados. Mismo input ⇒ mismo `model_version`.

---

## 6. Bloque C — Validación walk-forward y métricas

### 6.1 Métricas (`metrics.py`, por observación; tolerancia de tests `1e-9`)
- **NLL** (densidad continua): $\text{NLL} = -\log f(y;\mu,\sigma[,\nu])$ con `scipy.stats.norm.logpdf` / `scipy.stats.t.logpdf(y, df, loc=mu, scale=sigma)`.
- **CRPS Normal:** $\sigma\,[\,z(2\Phi(z)-1) + 2\varphi(z) - 1/\sqrt{\pi}\,]$, $z = (y-\mu)/\sigma$.
- **CRPS Student-t** (escala σ, ν > 1): $\sigma\left[z(2F_\nu(z)-1) + 2f_\nu(z)\dfrac{\nu+z^2}{\nu-1} - \dfrac{2\sqrt{\nu}\,B(\tfrac12,\nu-\tfrac12)}{(\nu-1)\,B(\tfrac12,\tfrac{\nu}{2})^2}\right]$.
- Entradas: `sigma > 0` finito, `y`/`mu` finitos, `df > 2` para Student-t; si no → `ModelingError`.

Valores de referencia obligatorios (verificados contra integración numérica `∫F² + ∫(1−F)²`):

| # | Familia | y | mu | sigma | df | NLL | CRPS |
|---|---|---|---|---|---|---|---|
| M1 | Normal | 0 | 0 | 1 | — | 0.918938533205 | 0.233694977255 |
| M2 | Normal | 3 | 0 | 10 | — | 3.266523626199 | 2.693329006867 |
| M3 | Student-t | 0 | 0 | 1 | 8.0 | 0.950108612150 | 0.247688414643 |
| M4 | Student-t | 5 | 2 | 12 | 8.0 | 3.470034893927 | 3.260600353151 |
| M5 | Student-t | −7.5 | 3.5 | 11 | 5.0 | 3.913479532235 | 6.642136190231 |
| M6 | Normal | −7.5 | 3.5 | 11 | — | 3.816833806003 | 6.626854933904 |

### 6.2 Protocolo walk-forward expansivo (`run_walk_forward`)
1. `validate_as_of_utc(evaluation_as_of_utc)`.
2. Universo: `list_completed_games(league_id, as_of_utc=evaluation_as_of_utc − GAME_COMPLETION_BUFFER, season)`, ordenado por `(tipoff_utc, game_id)`.
3. Para cada partido `g` del universo: `features_g = build_matchup_features(target=g, as_of_utc=g.tipoff_utc)` (se calcula **una sola vez** por partido y se reutiliza en todos los folds). Elegibles = partidos con `critical_data_complete = True`; los incompletos se cuentan en `n_skipped_incomplete` y nunca se puntúan.
4. Si `len(elegibles) < min_train_games + test_block_games` → `WalkForwardInsufficientDataError`.
5. Fold `k`: el primer bloque de test empieza en el elegible de índice `min_train_games`; cada bloque tiene `test_block_games` elegibles consecutivos (el último puede ser menor, ≥ 1). `fit_as_of_utc_k = tipoff del primer partido del bloque k`.
6. Entrenamiento del fold: **todos** los elegibles con `tipoff_utc + GAME_COMPLETION_BUFFER ≤ fit_as_of_utc_k` (ventana expansiva). Se ajustan modelo y baseline **solo** con ellos.
7. Test del fold: cada partido del bloque se proyecta con el modelo congelado del fold y sus propias features (`as_of_utc = tipoff` del partido; pueden incluir resultados de partidos anteriores del mismo bloque, lo cual es causal porque los coeficientes están congelados). El resultado `y` se usa únicamente para puntuar.
8. Asertos por fold (violación → `DataLeakageError`): `max(tipoff_train) + buffer ≤ fit_as_of_utc_k ≤ min(tipoff_test)` y todos los `features.as_of_utc ≤ tipoff_utc` del partido.
9. `fit_projection_model(...)` re-verifica por su cuenta que **toda** muestra cumple `tipoff_utc + buffer ≤ fit_as_of_utc` (si no → `DataLeakageError`), de modo que la guardia no depende solo del orquestador.

### 6.3 Criterio de mejora frente al baseline
Por liga y por mercado: `nll_improvement = baseline_mean_nll − model_mean_nll` y `crps_improvement = baseline_mean_crps − model_mean_crps` sobre todas las observaciones *out-of-sample* puntuadas. `beats_baseline = nll_improvement > 0 AND crps_improvement > 0`. `WalkForwardReport.beats_baseline` exige `True` en Spread **y** Total. Si en el dataset de fixtures alguna liga/mercado no supera al baseline, es **criterio de bloqueo** (ROADMAP §03b): se detiene y se informa; prohibido ajustar el generador o los hiperparámetros sin aprobación.

---

## 7. Contratos Pydantic v2 (`STRICT`) e interfaz pública (`backend/modeling/`)

```python
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, Field, model_validator

from backend.adapters import StatsHistoryRepository
from backend.adapters.stats_contracts import UtcDatetime
from backend.core_math import (
    STRICT, DegreesOfFreedom, DistributionFamily, LineProbabilityInput, MarketType, Selection,
)
from backend.leagues import LeagueConfig, LeagueId

GAME_COMPLETION_BUFFER = timedelta(hours=4)
BACK_TO_BACK_HOURS = 30.0
THREE_IN_FOUR_WINDOW = timedelta(hours=78)
REST_CAP_HOURS = 96.0
LEAGUE_REFERENCE_MIN_TEAM_GAMES = 20
SIGMA_MIN = 1.0
SIGMA_MAX = 50.0
Ratio = Annotated[float, Field(ge=0.0, le=1.0)]


class ModelHyperparams(BaseModel):
    model_config = STRICT
    ridge_alpha: float = Field(default=1.0, ge=0.0, le=10_000.0)
    z_clip: float = Field(default=3.0, gt=0.0, le=5.0)
    sigma_theta_bound: float = Field(default=0.5, gt=0.0, le=1.0)


class WalkForwardConfig(BaseModel):
    model_config = STRICT
    min_train_games: int = Field(default=80, ge=30, le=5_000)
    test_block_games: int = Field(default=20, ge=5, le=500)


class MissingReason(StrEnum):
    HOME_INSUFFICIENT_GAMES = "home_insufficient_games"
    AWAY_INSUFFICIENT_GAMES = "away_insufficient_games"
    HOME_NO_PREVIOUS_GAME = "home_no_previous_game"
    AWAY_NO_PREVIOUS_GAME = "away_no_previous_game"
    LEAGUE_REFERENCE_UNAVAILABLE = "league_reference_unavailable"


class TargetGame(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    season: str = Field(min_length=4, max_length=32)
    tipoff_utc: UtcDatetime
    home_team_id: str = Field(min_length=1, max_length=64)
    away_team_id: str = Field(min_length=1, max_length=64)
    is_neutral_site: bool
    # validator: home_team_id != away_team_id
    # classmethod from_game_record(game: GameRecord) -> TargetGame


class WindowStats(BaseModel):
    model_config = STRICT
    window_games: int = Field(ge=2, le=100)          # N_W solicitado
    games_used: int = Field(ge=1, le=100)            # validator: games_used <= window_games
    half_life_games: float = Field(gt=0.0, le=50.0)  # validator: == window_games / 2
    efg_pct: Ratio; tov_pct: Ratio; orb_pct: Ratio; drb_pct: Ratio
    ftr: float = Field(ge=0.0, le=2.0)
    opp_efg_pct: Ratio; opp_tov_pct: Ratio
    opp_ftr: float = Field(ge=0.0, le=2.0)
    three_par: Ratio
    pace: float = Field(gt=0.0, le=200.0)
    ortg: float = Field(gt=0.0, le=250.0)
    drtg: float = Field(gt=0.0, le=250.0)


class TeamFeatureSnapshot(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    team_id: str = Field(min_length=1, max_length=64)
    games_available: int = Field(ge=0)
    critical_data_complete: bool
    short: WindowStats | None
    long: WindowStats | None
    long_window_full: bool
    rest_hours: float | None = Field(default=None, gt=0.0)
    is_back_to_back: bool
    is_three_in_four: bool
    # validator: critical_data_complete <=> (short is not None and long is not None)


class LeagueReference(BaseModel):
    model_config = STRICT
    lg_pace: float = Field(gt=0.0, le=200.0)
    lg_ortg: float = Field(gt=0.0, le=250.0)
    lg_three_par: Ratio
    team_games_used: int = Field(ge=LEAGUE_REFERENCE_MIN_TEAM_GAMES)


class MatchupFeatures(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    game_id: str
    season: str
    as_of_utc: UtcDatetime
    data_cutoff_utc: UtcDatetime     # validator: == as_of_utc - GAME_COMPLETION_BUFFER
    tipoff_utc: UtcDatetime          # validator: as_of_utc <= tipoff_utc
    is_neutral_site: bool
    home: TeamFeatureSnapshot
    away: TeamFeatureSnapshot
    league_reference: LeagueReference | None
    critical_data_complete: bool
    missing_reasons: tuple[MissingReason, ...]
    # validators: league_id coherente en home/away; complete <=> missing_reasons == ();
    #             complete => league_reference is not None and ambos rest_hours is not None
    def features_json(self) -> str: ...  # JSON canónico sort_keys, separators=(",", ":")


class TrainingSample(BaseModel):
    model_config = STRICT
    features: MatchupFeatures        # validator: critical_data_complete is True
    y_spread: int = Field(ge=-250, le=250)   # home_score - away_score (≠ 0)
    y_total: int = Field(ge=1, le=500)
    # classmethod from_game(features, game: GameRecord) -> TrainingSample (game FINAL y mismo game_id/league_id)


class FittedMarketModel(BaseModel):
    model_config = STRICT
    market: MarketType
    feature_names: tuple[str, ...]
    coefficients: tuple[float, ...]
    feature_center: tuple[float, ...]
    feature_scale: tuple[float, ...]       # todos > 0
    sigma_theta: tuple[float, float, float]
    z3_center: float; z3_scale: float = Field(gt=0.0)
    zp_center: float; zp_scale: float = Field(gt=0.0)
    # validator: longitudes iguales a len(feature_names)


class FittedProjectionModel(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    season: str
    model_version: str = Field(pattern=r"^(nba|euroleague|ncaab)-ridge-logsigma-v1-[0-9a-f]{12}$")
    fit_as_of_utc: UtcDatetime
    trained_through_utc: UtcDatetime   # validator: trained_through_utc + GAME_COMPLETION_BUFFER <= fit_as_of_utc
    n_train_games: int = Field(ge=30)
    distribution: DistributionFamily
    df: DegreesOfFreedom | None
    hyperparams: ModelHyperparams
    spread: FittedMarketModel
    total: FittedMarketModel


class FittedBaselineModel(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    fit_as_of_utc: UtcDatetime
    distribution: DistributionFamily
    df: DegreesOfFreedom | None
    mu_spread: float; sigma_spread: float = Field(ge=SIGMA_MIN, le=SIGMA_MAX)
    mu_total: float; sigma_total: float = Field(ge=SIGMA_MIN, le=SIGMA_MAX)


class MarketProjection(BaseModel):
    model_config = STRICT
    market: MarketType
    distribution: DistributionFamily
    df: DegreesOfFreedom | None
    mu: float                                     # validator: rangos de LineProbabilityInput por mercado
    sigma: float = Field(ge=SIGMA_MIN, le=SIGMA_MAX)
    max_sigma: float = Field(gt=0.0, le=50.0)
    sigma_above_max: bool                         # validator: == (sigma > max_sigma)
    # validator: STUDENT_T <=> df is not None


class ProjectionResult(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    game_id: str
    as_of_utc: UtcDatetime
    model_version: str
    critical_data_complete: bool
    spread: MarketProjection | None
    total: MarketProjection | None
    features: MatchupFeatures
    # validator: complete <=> (spread is not None and total is not None); coherencia con features
    def to_line_probability_input(
        self, *, market: MarketType, selection: Selection, line: float
    ) -> LineProbabilityInput: ...   # IncompleteProjectionError si incompleto


class MarketFoldMetrics(BaseModel):
    model_config = STRICT
    market: MarketType
    n_scored: int = Field(ge=1)
    model_mean_nll: float; model_mean_crps: float = Field(ge=0.0)
    baseline_mean_nll: float; baseline_mean_crps: float = Field(ge=0.0)


class FoldMetrics(BaseModel):
    model_config = STRICT
    fold_index: int = Field(ge=0)
    fit_as_of_utc: UtcDatetime
    test_start_utc: UtcDatetime
    test_end_utc: UtcDatetime
    n_train: int = Field(ge=30)
    model_version: str
    spread: MarketFoldMetrics
    total: MarketFoldMetrics


class MarketBacktestSummary(BaseModel):
    model_config = STRICT
    market: MarketType
    n_scored: int = Field(ge=1)
    model_mean_nll: float; model_mean_crps: float
    baseline_mean_nll: float; baseline_mean_crps: float
    nll_improvement: float; crps_improvement: float
    beats_baseline: bool          # validator: == (nll_improvement > 0 and crps_improvement > 0)


class WalkForwardReport(BaseModel):
    model_config = STRICT
    league_id: LeagueId
    season: str
    evaluation_as_of_utc: UtcDatetime
    config: WalkForwardConfig
    hyperparams: ModelHyperparams
    n_games_universe: int; n_eligible: int; n_skipped_incomplete: int
    folds: tuple[FoldMetrics, ...] = Field(min_length=1)
    spread: MarketBacktestSummary
    total: MarketBacktestSummary
    beats_baseline: bool          # validator: == spread.beats_baseline and total.beats_baseline


class FeatureBuilder:
    def __init__(self, *, repository: StatsHistoryRepository, league_config: LeagueConfig) -> None: ...
    def build_matchup_features(self, *, target: TargetGame, as_of_utc: datetime) -> MatchupFeatures: ...

def nll(*, y: float, mu: float, sigma: float, distribution: DistributionFamily, df: float | None) -> float: ...
def crps(*, y: float, mu: float, sigma: float, distribution: DistributionFamily, df: float | None) -> float: ...

def fit_projection_model(*, league_config: LeagueConfig, season: str, samples: Sequence[TrainingSample],
                         fit_as_of_utc: datetime, hyperparams: ModelHyperparams = ModelHyperparams()) -> FittedProjectionModel: ...
def fit_baseline_model(*, league_config: LeagueConfig, samples: Sequence[TrainingSample],
                       fit_as_of_utc: datetime) -> FittedBaselineModel: ...
def project(*, model: FittedProjectionModel, features: MatchupFeatures, league_config: LeagueConfig) -> ProjectionResult: ...
def run_walk_forward(*, repository: StatsHistoryRepository, league_config: LeagueConfig, season: str,
                     evaluation_as_of_utc: datetime, config: WalkForwardConfig = WalkForwardConfig(),
                     hyperparams: ModelHyperparams = ModelHyperparams()) -> WalkForwardReport: ...
```

Reglas: todas las muestras de `fit_*` deben pertenecer a `league_config.league_id` (si no → `LeagueIsolationError`) y a `season`; `len(samples) < 30` → `ModelFitError`. Los defaults Pydantic mutables se declaran con `Field(default_factory=...)` donde aplique.

---

## 8. Dataset histórico determinista (`tests/fixtures/modeling/`)

> **Naturaleza:** dataset **sintético** generado por un proceso generador de datos (DGP) documentado y semillado, con el mismo esquema JSON y las mismas invariantes contables que `tests/fixtures/stats/` (`points == 2*fgm + fg3m + ftm`, `reb ≥ orb + drb`, sin empates `FINAL`). Se versionan los JSON y el generador; un test regenera los archivos y exige igualdad byte a byte (SHA-256).

### 8.1 Generador `generate_synthetic_history.py`
- Solo biblioteca estándar: `random.Random(seed)` (nunca `numpy.random`), `json` con `indent=2`, `sort_keys=True` y `\n` final; timestamps en formato canónico de 27 chars.
- Estructura: calendario *round-robin* repetido (`cycles` vueltas), local/visitante alternado por vuelta, equipos con IDs `"{LIGA}-T01"…`.
- Fuerzas latentes por equipo (constantes en la temporada): `off`, `def ~ N(0, sd_rating)`, `pace_dev ~ N(0, sd_pace)`, `3par = base_3par + N(0, sd_3par)`.
- Por partido: posesiones esperadas `pace_H·pace_A / base_pace`; eficiencia esperada `base_ortg + off_T − def_O − fatiga_T (+ ventaja de cancha repartida si no es neutral)`; tiros de 2 y 3 por Bernoulli con `rng.random()` (los triples aportan más varianza, generando la señal de heterocedasticidad por `3PAr`); tiros libres, rebotes, pérdidas y demás campos dentro de los límites del contrato.
- Empate al final del tiempo reglamentario → se simula prórroga de 5 min (`overtime_periods += 1`) hasta romperlo (máx. 10; si persiste → el generador falla, nunca fuerza el marcador).
- Tras el último partido `FINAL`, se añaden **3 partidos `SCHEDULED` futuros** por liga para auditar anti-leakage.
- El algoritmo exacto (redondeos, fórmulas de intentos) queda fijado en el Plan 03b; cualquier cambio posterior de parámetros o del algoritmo requiere aprobación del usuario.

### 8.2 Parámetros fijos del DGP

| Parámetro | NBA | Euroliga | NCAAB |
|---|---|---|---|
| `seed` | 20261 | 20262 | 20263 |
| Equipos × vueltas | 10 × 6 (270 partidos) | 8 × 9 (252 partidos) | 12 × 4 (264 partidos) |
| Temporada / inicio | `2026-2027` / 2026-10-20 | `2026-2027` / 2026-10-01 | `2026-2027` / 2026-11-03 |
| Separación entre jornadas (días) | `choice([1, 1, 2, 2, 3])` | `choice([1, 2, 3, 4, 7])` | `choice([1, 2, 3, 4])` |
| Hora tip-off UTC | `choice([00:00, 00:30, 01:00, 02:00, 03:00])` | `choice([17:00, 18:00, 19:00, 20:00])` | `choice([00:00, 01:00, 02:00])` |
| `base_pace` / `sd_pace` | 99.0 / 3.0 | 72.0 / 2.5 | 68.0 / 3.0 |
| `base_ortg` / `sd_rating` | 114.0 / 4.5 | 112.0 / 4.0 | 104.0 / 6.0 |
| `base_3par` / `sd_3par` | 0.40 / 0.05 | 0.38 / 0.04 | 0.37 / 0.05 |
| Ventaja de cancha (pts) | 2.5 | 3.0 | 3.5 |
| Prob. sede neutral | 0.0 | 0.0 | 0.10 |
| Fatiga *back-to-back* / extra *3-in-4* (pts/100 poss) | 2.0 / 1.0 | 2.0 / 1.0 | 2.0 / 1.0 |
| `ft_pct` / `orb_rate` / `tov_rate` / `fta_rate` | 0.77 / 0.26 / 0.125 / 0.26 | 0.76 / 0.28 / 0.14 / 0.30 | 0.70 / 0.30 / 0.16 / 0.32 |

### 8.3 Propiedades mínimas verificadas por test
Por liga: ≥ 240 partidos `FINAL` válidos contra `GameRecord`/`TeamBoxScoreRecord`; ≥ 8 equipos; ≥ 3 partidos `SCHEDULED` futuros; ≥ 3 % de partidos con prórroga; NBA ≥ 5 % de team-games en *back-to-back* y ≥ 1 % en *3-in-4*; NCAAB ≥ 5 % de partidos en sede neutral; totales medios plausibles (NBA ∈ [200, 250], Euroliga ∈ [140, 185], NCAAB ∈ [120, 165]).

---

## 9. Casos borde obligatorios (`tests/test_projection_model.py`)

| # | Caso | Escenario / Entrada | Resultado exigido |
|---|---|---|---|
| E01 | `as_of_utc` naive | `build_matchup_features` o `run_walk_forward` con `datetime` sin `tzinfo` | `InvalidAsOfUtcError` |
| E02 | `as_of_utc` con offset no-UTC | `tzinfo=timezone(timedelta(hours=-5))` | `InvalidAsOfUtcError` |
| E03 | Proyectar partido ya iniciado | `as_of_utc > target.tipoff_utc` | `DataLeakageError` |
| E04 | Liga del objetivo ≠ liga del config | `TargetGame(league_id=EUROLEAGUE)` con `LeagueConfig` NBA | `LeagueIsolationError` |
| E05 | Insuficiencia de partidos | Equipo con `min_games_played − 1` partidos previos | `critical_data_complete=False`, `missing_reasons` correcto, `spread=None`, `total=None`, sin excepción |
| E06 | Frontera exacta de completitud | Equipo con exactamente `min_games_played` partidos | Completo; ventana corta llena; `long_window_full` según disponibles |
| E07 | Buffer de finalización | Partido `FINAL` con `tipoff ∈ (as_of − 4 h, as_of)` en la BD | Excluido de features; `features_json` idéntico con o sin ese partido |
| E08 | Invariancia ante el futuro | Insertar partidos con `tipoff ≥ as_of_utc` (incluidos los `SCHEDULED` y `FINAL` futuros) | `features_json` byte a byte idéntico |
| E09 | Aislamiento entre ligas (datos) | Mismos `team_id` en NBA y Euroliga en el mismo `.db` | Features NBA idénticas con o sin datos de Euroliga |
| E10 | Aislamiento entre ligas (modelo) | `project(model_nba, features_euroleague, cfg_nba)` o muestras de otra liga en `fit_*` | `LeagueIsolationError` |
| E11 | Muestra de entrenamiento no conocible | `fit_projection_model` con muestra `tipoff + 4 h > fit_as_of_utc` | `DataLeakageError` |
| E12 | Modelo posterior al partido | `project` con `model.fit_as_of_utc > features.tipoff_utc` | `DataLeakageError` |
| E13 | `sigma` degenerado en ajuste | Muestras con residuos idénticos (`std(r) < 1e-9`) | `DegenerateSigmaError` |
| E14 | `sigma` fuera de rango en inferencia | `θ` que produce `sigma < 1.0`, `> 50.0` o no finito | `DegenerateSigmaError` (sin recorte silencioso) |
| E15 | `sigma` por encima del máximo de liga | `max_sigma < sigma ≤ 50` | `sigma_above_max=True`, sin excepción |
| E16 | Contratos con valores inválidos | `MarketProjection(sigma=0.0 / NaN / Inf)`, `WindowStats(efg_pct=1.2)`, `ridge_alpha=-1`, `test_block_games=4` | `ValidationError` |
| E17 | Posesiones ≤ 0 o rival ausente | Box score con `fga + 0.44·fta − orb + tov ≤ 0` en ambos equipos, o sin fila del rival | `FeatureComputationError` |
| E18 | Desajuste de configuración | Modelo ajustado con `df=8.0` usado con config `df=7.0` o `NORMAL` | `ModelConfigMismatchError` |
| E19 | Datos insuficientes para walk-forward | `elegibles < min_train_games + test_block_games` | `WalkForwardInsufficientDataError` |
| E20 | Fronteras de calendario | Descanso de exactamente `30.0 h` y de `29.99 h`; 2 partidos previos a `78 h` y a `78 h + 1 s` | *b2b* `False`/`True`; *3-in-4* `True`/`False` |
| E21 | Métricas con entradas inválidas | `sigma ≤ 0`, `y` no finito, Student-t con `df ≤ 2` | `ModelingError` |
| E22 | Proyección incompleta usada aguas abajo | `to_line_probability_input` sobre `ProjectionResult` incompleto | `IncompleteProjectionError` |

## 10. Escenarios verificables obligatorios (`tests/test_projection_model.py`)
1. **T01 — Métricas de referencia:** M1–M6 del §6.1 con tolerancia `1e-9`, y CRPS en forma cerrada = integración numérica (`scipy.integrate.quad`) con tolerancia `1e-7`.
2. **T02 — Features a mano:** posesiones/pace/ORtg/DRtg del ejemplo §4.2 y pesos §4.3 con tolerancia `1e-9`; Four Factors ofensivos y defensivos de una matchup pequeña construida en el test recalculados de forma independiente con tolerancia `1e-12`.
3. **T03 — Causalidad total:** E07 + E08 sobre el dataset sintético en 5 cortes `as_of_utc` distintos por liga.
4. **T04 — Integración con cortacircuitos de Spec 01:** `ProjectionResult` incompleto → `RiskGuards(critical_data_complete=False, ...)` → la decisión de stake de `backend.core_math` contiene `CircuitBreaker.MISSING_CRITICAL_DATA` y `stake_fraction == 0.0`.
5. **T05 — Walk-forward multi-liga:** para `nba`, `euroleague` y `ncaab` (YAML reales de `configs/leagues/`, defaults `min_train_games=80`, `test_block_games=20`): ≥ 4 folds, ≥ 100 observaciones puntuadas por mercado, todos los asertos temporales del §6.2 cumplidos, y `beats_baseline is True` en Spread **y** Total (NLL **y** CRPS).
6. **T06 — Coherencia D2 con Spec 01:** `to_line_probability_input` produce `LineProbabilityInput` con `sigma` como escala y el `df` del YAML; `line_probabilities` suma `1.0` (±`1e-9`) y, para una línea media, `p_win` coincide con `1 − F(línea)` calculado con `scipy.stats.t(df, loc=mu, scale=sigma)` (±`1e-9`).
7. **T07 — Reproducibilidad del dataset:** regenerar con el generador y semillas del §8.2 produce archivos con SHA-256 idéntico a los versionados; todos los registros validan contra los contratos de Spec 03; propiedades del §8.3 cumplidas.
8. **T08 — Higiene estática (`backend/modeling/**/*.py`):** escaneo AST + texto que prohíbe `KFold`, `StratifiedKFold`, `GroupKFold`, `ShuffleSplit`, `train_test_split`, `cross_val_score`, `cross_validate`, `accuracy_score`, `shuffle`, `permutation`, imports de `sklearn`, `random`, `numpy.random`, `httpx`, `socket`, `urllib`, `requests`, `dotenv`, `os.environ`, `backend.adapters.http_client`, `backend.adapters.env_settings`, `stats_api_basketball`, `stats_nba_api`, `stats_mock`; llamadas a `datetime.now`/`utcnow`/`time.time`; y `TODO`, `FIXME`, `NotImplementedError`, `except:`, líneas `pass` aisladas.
9. **T09 — Aislamiento de modelos:** los 3 modelos se ajustan por separado, tienen `model_version` distintos, `sigma` distintos, y cada uno rechaza features de las otras ligas.
10. **T10 — Determinismo:** dos ejecuciones de `run_walk_forward` con los mismos insumos producen `WalkForwardReport` idénticos (`model_dump_json()` byte a byte) y los mismos `model_version`.

## 11. Dependencias y entorno (a aplicar en Plan/Tasks 03b)
- `pyproject.toml` → `[project.dependencies]`: añadir `"numpy>=1.26,<3.0"` (instalada hoy: `numpy 2.5.5`, tipada con `py.typed` para `mypy --strict`). `scipy` ya está declarado (`scipy.stats`, `scipy.special`, `scipy.optimize`, `scipy.integrate` solo en tests).
- Sin variables de entorno nuevas; sin cambios en `.env.example`, `configs/leagues/*.yaml` ni en contratos de Specs 01–03.
- Rendimiento objetivo: la suite completa (`pytest -v`) termina en ≤ 180 s en la máquina de desarrollo con `socket.socket` bloqueado.

## 12. Criterios de aceptación (DoD de la Spec 03b)
1. `pytest -v` (toda la suite: Specs 01, 02, 03 y 03b) 100 % verde, sin warnings (`filterwarnings = ["error"]`) y con `socket.socket` bloqueado.
2. `pytest --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90` ≥ 90 % líneas y ramas, manteniendo `backend/core_math` ≥ 95 %, `backend/leagues` ≥ 90 % y `backend/adapters` ≥ 85 %.
3. `mypy --strict backend/core_math backend/leagues backend/adapters backend/modeling` sin errores.
4. Escáner estático T08 verde (anti-`KFold`, anti-red, anti-reloj, anti-aleatoriedad, higiene).
5. Implementados los 22 casos borde `E01–E22`, los 10 escenarios `T01–T10` y el dataset del §8 con SHA-256 reproducible.
6. Criterios de bloqueo: ver `specs/ROADMAP.md` § 03b (incluye no superar al baseline en NLL/CRPS walk-forward).

## 13. Decisiones ratificadas en aprobación (2026-12-21)
1. **Q1 (`GAME_COMPLETION_BUFFER = 4 h`) — Aprobado:** las features solo consumen partidos con `tipoff_utc < as_of_utc - 4 h` (`data_cutoff_utc`), impidiendo usar como `FINAL` partidos aún en juego en `as_of_utc`.
2. **Q2 (Dataset sintético determinista con SHA-256) — Aprobado:** se emplea el DGP semillado de §8 versionado en `tests/fixtures/modeling/` con verificación de igualdad byte a byte (SHA-256).
3. **Q3 (NLL con densidad continua) — Aprobado:** se evalúa `−log f(y; mu, sigma[, df])` continua (consistente con CRPS); la variante discretizada queda fuera de alcance.
4. **Q4 (`scipy` directo en `backend/modeling/metrics.py`) — Aprobado:** se usa `scipy` respetando D2 (`sigma` como escala) sin reabrir Spec 01, verificando coherencia cruzada contra `line_probabilities` en `T06`.
5. **Q5 (Alcance *season-to-date* por `target.season`) — Aprobado:** ventanas y referencia de liga consumen exclusivamente partidos de `target.season` previos a `data_cutoff_utc`.
6. **Q6 (Reglas de calendario) — Aprobado:** *back-to-back* `rest_hours < 30.0`, *3-in-4* = `>= 2` partidos previos en `<= 78 h`, y descanso continuo con tope en `96.0 h` (`4.0` días).
7. **Q7 (Dependencia `numpy` explícita) — Aprobado:** añadir `"numpy>=1.26,<3.0"` en `pyproject.toml` (en `TASK-03b.1`, tras aprobar Plan/Tasks 03b).
8. **Q8 (Familia de modelo e hiperparámetros por defecto) — Aprobado:** regresión ridge determinista en forma cerrada para `mu` (Spread sin intercepto con indicador `h`; Total con intercepto) + escala `sigma` log-lineal en `3PAr` y `pace` por MLE (`L-BFGS-B`) con `df` fijo del YAML y defaults `ridge_alpha=1.0`, `z_clip=3.0`, `sigma_theta_bound=0.5`, `min_train_games=80`, `test_block_games=20`.
