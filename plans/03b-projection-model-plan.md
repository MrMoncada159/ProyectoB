# PLAN 03b — Projection Model `(mu, sigma)` & Walk-Forward (`backend/modeling/`)

| Campo | Valor |
|---|---|
| ID | `03b-projection-model-plan` |
| Spec asociada | `specs/03b-projection-model.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0005` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-21) |
| Fecha | 2026-12-21 |
| Cobertura exigida | ≥ 90 % líneas **y** ramas en `backend/modeling/` (≥ 95 % `core_math`, ≥ 90 % `leagues`, ≥ 85 % `adapters`) |

> **Regla SDD:** Ningún archivo en `backend/modeling/`, `tests/`, `pyproject.toml` ni `.venv` se crea o modifica hasta recibir `APROBADO PLAN 03B` y `APROBADAS TASKS 03B`.

---

## 1. Entorno y dependencias (tras aprobación)

1. **Dependencia explícita `numpy` en `pyproject.toml`:**
   - Añadir `"numpy>=1.26,<3.0"` en `[project.dependencies]` (`numpy 2.5.5` ya se encuentra instalada en `.venv` junto con `scipy 1.18.1` e incluye stubs `py.typed` compatibles con `mypy --strict`).
   - Verificar importación y versión en `.venv` sin acceso a red (`python -c "import numpy, scipy; ..."`).
2. **Cero cambios en `.env.example` y `configs/leagues/*.yaml`:**
   - El paquete `backend/modeling/` es 100 % offline y consume los YAML existentes (`nba.yaml`, `euroleague.yaml`, `ncaab.yaml`) sin nuevos parámetros.

---

## 2. Arquitectura modular (`backend/modeling/` y `tests/`)

| Archivo | Responsabilidad exacta |
|---|---|
| `backend/modeling/exceptions.py` | Excepciones propias del dominio (`ModelingError`, `FeatureComputationError`, `ModelFitError`, `DegenerateSigmaError`, `IncompleteProjectionError`, `ModelConfigMismatchError`, `WalkForwardInsufficientDataError`) con docstrings únicamente (**cero `pass`**), y re-exportación explícita de `DataLeakageError`, `InvalidAsOfUtcError` y `LeagueIsolationError` desde `backend.adapters.exceptions`. |
| `backend/modeling/contracts.py` | Constantes canónicas (`GAME_COMPLETION_BUFFER = timedelta(hours=4)`, `BACK_TO_BACK_HOURS = 30.0`, `THREE_IN_FOUR_WINDOW = timedelta(hours=78)`, `REST_CAP_HOURS = 96.0`, `LEAGUE_REFERENCE_MIN_TEAM_GAMES = 20`, `SIGMA_MIN = 1.0`, `SIGMA_MAX = 50.0`), tipo `Ratio`, `MissingReason`, `ModelHyperparams`, `WalkForwardConfig`, `TargetGame` (`from_game_record`), `WindowStats`, `TeamFeatureSnapshot`, `LeagueReference`, `MatchupFeatures` (`features_json()`), `TrainingSample` (`from_game`), `FittedMarketModel`, `FittedProjectionModel`, `FittedBaselineModel`, `MarketProjection`, `ProjectionResult` (`to_line_probability_input`) y contratos de reporte (`MarketFoldMetrics`, `FoldMetrics`, `MarketBacktestSummary`, `WalkForwardReport`), todos con `model_config = STRICT`. |
| `backend/modeling/metrics.py` | Funciones puras `nll(...)` y `crps(...)` en forma cerrada para `DistributionFamily.NORMAL` y `DistributionFamily.STUDENT_T` (`sigma` = parámetro de escala conforme a D2/ADR-0002; validación estricta de finitud, `sigma > 0`, `df > 2.0` en Student-t y `df is None` en Normal → `ModelingError`). |
| `backend/modeling/features.py` | `FeatureBuilder(repository, league_config)` y `build_matchup_features(target, as_of_utc)`: guardias `validate_as_of_utc`, aislamiento `league_id`, `as_of_utc <= target.tipoff_utc`, corte `data_cutoff_utc = as_of_utc - 4h`, dos lecturas acotadas a `target.season` con doble cerrojo Python, cálculo exacto de posesiones, `Pace`, `ORtg`, `DRtg`, Four Factors ofensivos/defensivos y `3PAr`, agregación exponencial `w_k = 0.5**(k / (N_W / 2))`, fatiga (`rest_hours`, `is_back_to_back`, `is_three_in_four`), `LeagueReference` (`>= 20` team-games) y evaluación limpia de `critical_data_complete` + `missing_reasons`. |
| `backend/modeling/projection.py` | Extracción determinista de vectores estructurales (`[h, s_margin_short, s_margin_long, Δrest, Δb2b, Δ3in4]` para Spread y `[1, s_total_short, s_total_long, Σrest, Σb2b, Σ3in4]` para Total) y regresores de escala (`v_3par`, `v_pace`); `fit_projection_model(...)` (ridge cerrado con `numpy.linalg.solve` sin penalizar `h`/intercepto + MLE heterocedástico `L-BFGS-B` sobre `log sigma` + `model_version` SHA-256 canónico + guardia `tipoff_utc + 4h <= fit_as_of_utc`); `fit_baseline_model(...)` (media + escala constante MLE con `minimize_scalar`); y `project(...)` (validación de liga, familia/`df`, `fit_as_of_utc <= tipoff_utc`, manejo de `critical_data_complete=False`, rechazo `DegenerateSigmaError` fuera de `[1.0, 50.0]` y bandera `sigma_above_max`). |
| `backend/modeling/walk_forward.py` | `run_walk_forward(...)`: validación de `evaluation_as_of_utc`, carga causal del universo `FINAL` hasta `evaluation_as_of_utc - 4h`, pre-cálculo único de `MatchupFeatures` en `as_of_utc = game.tipoff_utc`, partición en folds expansivos (`min_train_games`, `test_block_games`), asertos de frontera temporal por fold (`max(tipoff_train) + 4h <= fit_as_of_utc_k <= min(tipoff_test)`), evaluación *out-of-sample* NLL/CRPS frente a `FittedBaselineModel` y construcción de `WalkForwardReport`. |
| `backend/modeling/__init__.py` | API pública explícita mediante `__all__`. |
| `tests/fixtures/modeling/generate_synthetic_history.py` | Generador determinista (solo stdlib: `random.Random`, `math`, `datetime`, `json`, `pathlib`) con el algoritmo exacto fijado en §3 de este Plan; función `generate_all_leagues(output_dir)` reutilizable desde `T07` para auditar SHA-256 en `tmp_path`. |
| `tests/fixtures/modeling/{nba,euroleague,ncaab}/` | `games.json` y `box_scores.json` versionados (270/252/264 partidos `FINAL` + 3 `SCHEDULED` futuros por liga). |
| `tests/test_projection_model.py` | Suite completa con `socket.socket` bloqueado: escenarios `T01–T10`, casos borde `E01–E22` y pruebas unitarias de ramas defensivas. |

---

## 3. Algoritmo exacto del generador sintético DGP (fijado por Spec 03b §8.1)

Para garantizar reproducibilidad byte a byte (SHA-256) y cumplimiento simultáneo de `specs/03b-projection-model.md` §8.2, §8.3 y `T05`, `generate_synthetic_history.py` implementará exactamente estos pasos con `rng = random.Random(seed)` por liga:

1. **Equipos y fuerzas latentes ortonormalizadas:**
   - IDs `f"{league_id.upper()}-T{i:02d}"` (`i = 1..n_teams`), nombres `f"Team {team_id}"`.
   - Se muestrean vectores estándar con `rng.gauss(0.0, 1.0)` de longitud `n_teams`:
     - `offs = norm_vec(raw_off, sd_rating)` (media `0.0`, desviación poblacional exacta `sd_rating`).
     - `defs = orth_norm_vec(raw_def, offs, sd_rating)` (proyección Gram-Schmidt ortogonal a `offs`, re-escalada a desviación poblacional `sd_rating` para evitar colapso muestral de varianza neta cuando `n_teams = 8`).
     - `pace_devs = norm_vec(raw_pace, sd_pace)` → `pace_T = base_pace + pace_devs[i]`.
     - `tpar_devs = norm_vec(raw_3par, sd_3par)` → `tpar_T = min(0.55, max(0.20, base_3par + tpar_devs[i]))`.
2. **Calendario *round-robin* escalonado y partidos futuros:**
   - Método del círculo sobre los `n_teams` equipos (`n_teams - 1` jornadas por vuelta; rotación `[arr[0], arr[-1], *arr[1:-1]]`; localía base alternada por `(r + i) % 2 == 0`, e invertida en vueltas impares `c % 2 == 1`).
   - Al abrir cada jornada: `cur_date += timedelta(days=rng.choice(gaps))`. Para el par `idx_p` de la jornada, se programa en `cur_date + timedelta(days=idx_p % 2)` con hora `(hh, mm) = rng.choice(hours)` UTC e `is_neutral_site = (rng.random() < p_neutral)`. Al cerrar la jornada, `cur_date += timedelta(days=1)` (garantiza separación `>= 15 h` entre partidos de un mismo equipo y genera asimetrías reales de descanso, *back-to-back* y *3-in-4*).
   - Las tuplas programadas se ordenan por `(tipoff_utc, idx_p)` y reciben `game_id = f"{league_id}-g{k:03d}"` (`k = 1..N`).
   - Tras el último partido `FINAL` (`max_tipoff`), se agregan `3` partidos `SCHEDULED` (`home_score=None, away_score=None, overtime_periods=0`) en `max_tipoff + 2d, +3d, +4d` (`game_id = f"{league_id}-sched-{m}"`, `m = 1..3`).
3. **Simulación posesión a posesión y prórrogas:**
   - Para cada equipo `T ∈ {H, A}`, a partir de sus partidos previos ya simulados: `b2b` si `rest_hours < 30.0`, `3in4` si tiene `>= 2` partidos en `(0, 78 h]`; penalización `fatigue_T = (2.0 if b2b else 0.0) + (1.0 if 3in4 else 0.0)`.
   - `pace_exp = pace_H * pace_A / base_pace`; posesiones reglamentarias `n_poss = max(48, round(rng.gauss(pace_exp, 1.5)))`.
   - `hca_per100 = 100.0 * (0.5 * (0.0 if is_neutral_site else hca)) / pace_exp`; `ortg_H = base_ortg + off_H - def_A - fatigue_H + hca_per100` y `ortg_A = base_ortg + off_A - def_H - fatigue_A - hca_per100`.
   - `sim_possessions_team(rng, count, ortg_target, three_par, ...)`: probabilidad de viaje a tiros libres por jugada `p_ft = (0.5 * fta_rate) / (1.0 + 0.5 * fta_rate)`; punto fijo determinista de `8` iteraciones para hallar `p2 ∈ [0.28, 0.78]` con `p3 = min(0.58, max(0.18, 0.67 * p2))` tal que el valor esperado por posesión (descontando pérdidas `tov_rate` y segundas oportunidades `orb_rate`, tope de `5` jugadas por posesión) iguale `ortg_target / 100.0`.
   - Se simulan `n_poss - 1` posesiones base más `1` posesión final de cierre (`sim_endgame_possession`: si `1 <= |pts_H - pts_A| <= 2`, el líder falla un tiro de consumo de reloj `fga += 1` y el equipo en desventaja intenta empatar con tiro de 2 al `0.30` si pierde por 2, o `2` tiros libres con probabilidades `(ft_pct, 0.30)` si pierde por 1).
   - Mientras `pts_H == pts_A` (`overtime_periods < 10`): `overtime_periods += 1` y se suman `max(5, round(n_poss * 5.0 / regulation_minutes))` posesiones adicionales por equipo.
   - Derivación contable exacta para `TeamBoxScoreRecord`: `points = 2 * fgm + fg3m + ftm`, `drb = min(80, max(0, opp_fga - opp_fgm - opp_orb))`, `reb = orb + drb`, `assists = min(80, round(0.58 * fgm))`, `steals = min(50, round(0.55 * opp_tov))`, `blocks = min(50, max(0, round(0.08 * (opp_fga - opp_fgm))))`, `personal_fouls = min(60, max(8, round(0.45 * opp_fta) + 8))`, `updated_at_utc = tipoff_utc + timedelta(hours=3)`.
   - Serialización JSON: `json.dumps(..., indent=2, sort_keys=True) + "\n"`, timestamps con `format_utc_iso` (`27` caracteres).

---

## 4. Trampas técnicas identificadas y mitigaciones

| Trampa | Riesgo | Mitigación |
|---|---|---|
| Escalares `numpy` (`np.float64`, `np.bool_`, `np.int64`) en Pydantic `STRICT` | `ConfigDict(strict=True)` puede rechazar `np.bool_` o generar tipos no nativos al serializar | Convertir explícitamente toda salida numérica/booleana a `float(...)`, `int(...)` y `bool(...)` nativos de Python antes de instanciar contratos Pydantic. |
| `mypy --strict` con `scipy` y `numpy.typing` | `scipy` tiene `ignore_missing_imports = true`, por lo que sus retornos son `Any` (`no-any-return`); `ndarray` sin parámetros falla en modo estricto | Tipar explícitamente arrays como `npt.NDArray[np.float64]` y envolver retornos de `scipy` con `float(...)` / comprobaciones explícitas de `bool(res.success)`. |
| Fuga temporal intrajornada en entrenamiento | Usar en `fit_projection_model` un partido cuyo `tipoff_utc < fit_as_of_utc` pero `tipoff_utc + 4h > fit_as_of_utc` | Re-verificar `sample.features.tipoff_utc + GAME_COMPLETION_BUFFER <= validated_fit_as_of` tanto en `run_walk_forward` como dentro de `fit_projection_model` y en el validador de `FittedProjectionModel`. |
| Antisimetría de Spread en sede neutral | Un intercepto libre o centrar regresores de margen por su media rompe `mu(H, A) == -mu(A, H)` cuando `h = 0.0` | En Spread, `feature_center = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)` y `feature_scale = (1.0, rms_1, ..., rms_5)` sin intercepto; verificar antisimetría por test. |
| Colinealidad o varianza nula en folds pequeños | División por cero al estandarizar si una columna (`3in4` o `b2b`) es constante en un subconjunto de entrenamiento | Si `rms == 0.0` o `std == 0.0`, fijar `scale = 1.0`; la regularización `alpha * P` (`P = diag(0, 1, 1, 1, 1, 1)`) mantiene `X^T X + alpha P` invertible cuando `alpha > 0`, y capturar `np.linalg.LinAlgError` lanzando `ModelFitError`. |
| `JSON` canónico de `model_version` y `features_json` | Diferencias de formato de floats o claves desordenadas cambian el hash entre ejecuciones | Usar `json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)` con timestamps UTC fijos de `27` caracteres. |
| Escáner estático `T08` | Comentarios o docstrings con nombres prohibidos o `pass` en excepciones | Usar solo docstrings en clases de excepción, cero `pass`, y no mencionar símbolos prohibidos (`KFold`, `train_test_split`, etc.) dentro de `backend/modeling/**/*.py`. |

---

## 5. Estrategia de pruebas (`tests/test_projection_model.py`)

- Fixture `autouse` que bloquea `socket.socket` en toda la suite (costo \$0 y garantía 100 % offline).
- **Escenarios obligatorios `T01–T10`:**
  - `T01`: `M1–M6` de NLL y CRPS (±`1e-9`) + verificación contra cuadratura `scipy.integrate.quad` (±`1e-7`).
  - `T02`: cálculo manual §4.2 (posesiones, `pace`, `ORtg`, `DRtg` con OT) y pesos §4.3 (±`1e-9`), más Four Factors completos de una matchup controlada (±`1e-12`).
  - `T03`: causalidad estricta (`E07` buffer 4 h + `E08` invariancia ante partidos futuros) en 5 cortes `as_of_utc` por liga.
  - `T04`: integración de `ProjectionResult(critical_data_complete=False)` con `RiskGuards` y `stake_decision` de `backend.core_math` (`CircuitBreaker.MISSING_CRITICAL_DATA`, `stake_fraction == 0.0`).
  - `T05`: walk-forward completo en `nba`, `euroleague` y `ncaab` con los YAML reales de `configs/leagues/` (`>= 4` folds, `>= 100` puntuados por mercado, `beats_baseline is True` en Spread y Total para NLL y CRPS).
  - `T06`: coherencia D2 (`to_line_probability_input` → `line_probabilities` suma `1.0` y coincide con `1 - student_t.cdf(line, df, loc=mu, scale=sigma)` en línea media ±`1e-9`) + antisimetría exacta de Spread en sede neutral.
  - `T07`: regeneración en `tmp_path` con `generate_synthetic_history.py` comprobando SHA-256 idéntico a los JSON versionados, validación `STRICT` de todos los registros y propiedades §8.3.
  - `T08`: escáner estático AST + texto sobre `backend/modeling/**/*.py`.
  - `T09`: aislamiento total de modelos entre las 3 ligas (`model_version` y `sigma` distintos, rechazo cruzado).
  - `T10`: determinismo exacto de `run_walk_forward` (`model_dump_json()` idéntico byte a byte en doble ejecución).
- **Casos borde `E01–E22` y ramas defensivas:** pruebas dedicadas para cada fila de Spec 03b §9, incluyendo distribución `NORMAL` (`df=None`), `alpha=0.0` singular (`ModelFitError`), fallo de convergencia `L-BFGS-B` simulado, columnas constantes (`std == 0`), denominadores `orb + opp_drb == 0` y validadores de todos los contratos Pydantic para superar ≥ 90 % de cobertura en líneas y ramas.

---

## 6. Comandos obligatorios de verificación (DoD Spec 03b)

```powershell
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\pytest.exe --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95
.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling
```

La Spec 03b solo pasará a `[x] Completada` en `specs/ROADMAP.md` cuando los 6 comandos terminen con código `0` y sus salidas reales queden reportadas.

---

## 7. Kill Switch
Si un test falla dos iteraciones seguidas por la misma causa, si alguna liga/mercado no supera al baseline en `T05`, o si corregir un fallo exige modificar un contrato aprobado de las Specs 01, 02, 03 o 03b, se **DETIENE** la ejecución de inmediato y se solicita decisión al usuario antes de continuar.
