# PLAN 11 — Salto Matemático del Modelo v2 (`11-model-v2-features`)

| Campo | Valor |
|---|---|
| ID | `11-model-v2-features-plan` |
| Spec asociada | `specs/11-model-v2-features.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0014` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-23) |
| Fecha | `2026-12-23` |
| Cobertura exigida | `≥ 90 %` líneas y ramas en `backend/modeling/` y `backend/pipeline/`; regresión intacta en los otros 8 paquetes backend; `≥ 80 %` líneas, ramas y funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`; `mypy --strict` sobre los 10 paquetes y escáner AST anti-`KFold` en verde |

> **Regla SDD:** Ningún archivo de código, fixture ni test en `backend/`, `frontend/` o `tests/` se crea o edita hasta recibir `APROBADO PLAN 11` y `APROBADAS TASKS 11`.

---

## 1. Cero dependencias nuevas e inmutabilidad estricta

- **Cero cambios** en `pyproject.toml`, `.env.example`, `configs/leagues/*.yaml`, esquema SQLite ni en los paquetes cerrados de Specs `01–07`, `09` y `10` (`core_math`, `leagues`, `adapters`, `odds`, `gemini`, `services`, `api`, `web`, `frontend`, `espn_injuries.py`).
- **Cero APIs externas nuevas:** toda la ingeniería de features `v2` y la ablación *walk-forward* corren 100 % offline con `socket.socket` bloqueado.
- Se reutilizan únicamente `numpy`, `scipy`, `pydantic` y la librería estándar (`dataclasses`, `datetime`, `hashlib`, `json`, `math`, `types`).

---

## 2. Arquitectura exacta de cambios archivo por archivo

| Archivo | Cambios exactos |
|---|---|
| `backend/modeling/arenas.py` | **Nuevo módulo:** `ArenaInfo` (`STRICT`), constantes (`EARTH_RADIUS_KM = 6371.0088`, `TRAVEL_KM_CAP = 5000.0`, `TZ_SHIFT_CAP = 3.0`, `ALTITUDE_HIGH_M = 1200.0`, `ALTITUDE_LOW_REF_M = 1000.0`, `ROAD_TRIP_CAP = 6`), `NBA_ARENAS` (`MappingProxyType` con las 30 franquicias `"132"`–`"161"` de Spec 11 §4.3, `DEN` `1609.0 m` y `UTA` `1288.0 m`), `get_nba_arena(...)`, `haversine_km(...)` y `compute_travel_context(...)` (degradando distancia/huso/altitud a `0.0`/`False` en Euroliga, NCAAB, sede neutral o IDs desconocidos, manteniendo `road_trip_length` activo en las 3 ligas). |
| `backend/modeling/sos.py` | **Nuevo módulo:** `DEFAULT_SOS_RIDGE_ALPHA = 10.0`, `SosObservation` (`STRICT`), `TeamSosRating` (`STRICT`) y `solve_causal_sos(...)` con dos sistemas Ridge SPD cerrados (`numpy.linalg.solve`, `O(T³)`, filas ordenadas por `(tipoff_utc, game_id, team_id)` y equipos lexicográficos) para `ortg_sos`, `drtg_sos`, `beta_hca` y `pace_sos`. |
| `backend/modeling/contracts.py` | Añadir `FeatureVersion(StrEnum)` (`V1`, `V2`), `FeatureFamily(StrEnum)` (`SOS`, `RECENCY`, `TRAVEL`, `MATCHUPS`), `CANONICAL_FAMILY_ORDER`, `DEFAULT_SOS_RIDGE_ALPHA = 10.0`, `DEFAULT_RECENCY_HALF_LIFE_GAMES = 3.0` y `DEFAULT_OPP_FG3_PCT_FALLBACK = 0.35`. Extender `ModelHyperparams` con defaults 100 % retrocompatibles (`feature_version`, `enabled_families`, `ridge_alpha_spread`, `ridge_alpha_total`, `sos_ridge_alpha`, `recency_half_life_games`), validadores `v1`/`v2`, helper `effective_ridge_alpha(market)` y `@model_serializer(mode="plain")` que emite exactamente las 3 claves `v1` cuando todos los campos nuevos están en sus defaults. Añadir `TeamV2Snapshot` y `MatchupFeaturesV2` (`STRICT`) y el campo opcional `v2_features: MatchupFeaturesV2 | None = None` en `MatchupFeatures` (`features_json()` omite `"v2_features"` si es `None`). Ampliar regex `model_version` a `r"^(nba|euroleague|ncaab)-ridge-logsigma-v[12]-[0-9a-f]{12}$"` en `FittedProjectionModel`, `ProjectionResult` y `FoldMetrics`, verificando coherencia `v1`/`v2` en `FittedProjectionModel`. |
| `backend/modeling/features.py` | Ampliar `_TeamGameMetrics` con `opponent_team_id`, `is_home`, `is_neutral_site`, `home_team_id`, `opp_three_par` y `opp_fg3_pct` (fallback `0.35` solo si `opp.fg3a == 0`). Añadir parámetros opcionales con defaults `sos_ridge_alpha: float = DEFAULT_SOS_RIDGE_ALPHA`, `recency_half_life_games: float = DEFAULT_RECENCY_HALF_LIFE_GAMES` e `include_v2_features: bool = True` en `FeatureBuilder.__init__`. Mantener intactos `WindowStats` y sus validadores `v1`. Calcular y adjuntar `MatchupFeaturesV2` automáticamente cuando `critical_data_complete=True` usando `solve_causal_sos(...)`, perfil exponencial rápido `fast` y `compute_travel_context(...)` sobre los datos `< data_cutoff_utc`. |
| `backend/modeling/projection.py` | Declarar los nombres de features `v1` y las 4 familias `v2` (`feature_names_for_hyperparams`). Implementar extractor dinámico `_extract_features_for_hyperparams(...)` preservando antisimetría exacta de Spread y simetría exacta de Total en sede neutral (`v1`: `6`/`6`, `v2_all`: `16`/`17`). Generalizar penalización Ridge en `_fit_market_model` a `np.diag([0.0] + [1.0] * (x_raw.shape[1] - 1))` usando `hyperparams.effective_ridge_alpha(market)`. Emitir tag dinámico `v1`/`v2` en `_compute_model_version`. En `project(...)`, validar coincidencia exacta con `market_model.feature_names` y añadir guarda anti-skew train/serve (`features.v2_features is None` o `sos_ridge_alpha`/`recency_half_life_games` distintos → `ModelConfigMismatchError`). |
| `backend/modeling/walk_forward.py` | Propagar `sos_ridge_alpha` y `recency_half_life_games` a `FeatureBuilder`. Extraer helpers reutilizables `build_walk_forward_samples(...)` y `evaluate_walk_forward_samples(...)` manteniendo intactas todas las guardas causales `GAME_COMPLETION_BUFFER = 4 h` y `DataLeakageError`. |
| `backend/modeling/__init__.py` | Re-exportar los nuevos símbolos públicos (`ArenaInfo`, `CANONICAL_FAMILY_ORDER`, `DEFAULT_OPP_FG3_PCT_FALLBACK`, `DEFAULT_RECENCY_HALF_LIFE_GAMES`, `DEFAULT_SOS_RIDGE_ALPHA`, `FeatureFamily`, `FeatureVersion`, `MatchupFeaturesV2`, `NBA_ARENAS`, `SosObservation`, `TeamSosRating`, `TeamV2Snapshot`, `build_walk_forward_samples`, `compute_travel_context`, `evaluate_walk_forward_samples`, `feature_names_for_hyperparams`, `get_nba_arena`, `haversine_km`, `solve_causal_sos`). |
| `backend/pipeline/contracts.py` | Añadir `AblationVariantResult`, `PromotionDecision` y `AblationReport` (`STRICT`, deltas con convención `metric(v1) - metric(variant)`). |
| `backend/pipeline/trainer.py` | Propagar `hyperparams.sos_ridge_alpha` y `hyperparams.recency_half_life_games` al construir `FeatureBuilder` en `train_and_persist_league_model`. |
| `backend/pipeline/ablation.py` | **Nuevo módulo:** `run_model_ablation(...)` 100 % offline. Construye `TrainingSample`s una sola vez vía `build_walk_forward_samples(...)` y evalúa las 6 variantes obligatorias (`v1_baseline_model`, `v2_plus_sos`, `v2_plus_recency`, `v2_plus_travel`, `v2_plus_matchups`, `v2_all`) más `v2_winning_subset` determinista (en `CANONICAL_FAMILY_ORDER`) si exactamente `2` o `3` familias individuales mejoran `combined_nll` frente a `v1_baseline_model`. Aplica `PromotionGate` (`beats_baseline and combined_nll < v1 and combined_crps < v1`), desempate (`combined_nll`, `combined_crps`, total de features, nombre lexicográfico) y persiste atómicamente solo si `promote_best=True` y existe ganador válido. |
| `backend/pipeline/cli.py` | Extender `train-model` con `--feature-version {v1,v2}` (defecto `v1`), `--families`, `--ridge-alpha-spread`, `--ridge-alpha-total`, `--sos-ridge-alpha` y `--recency-half-life`. Añadir subcomando `ablate-model` (texto tabular + `--json`, `0` llamadas API) reutilizando los códigos de salida `0`/`1`. |
| `backend/pipeline/__init__.py` | Re-exportar `AblationReport`, `AblationVariantResult`, `PromotionDecision` y `run_model_ablation`. |
| `tests/test_model_v2_features.py` | **Nuevo:** pruebas `T01–T06`, `T08` (escáner AST anti-`KFold`) y casos borde `E01–E11`, `E13–E14` con `socket.socket` bloqueado. |
| `tests/test_pipeline_ablation.py` | **Nuevo:** pruebas `T07` y `E12` (6 variantes + `v2_winning_subset`, `beats_v1`, rechazo de sobrescritura si no mejora, CLI `ablate-model` y `train-model` v2, `--json`, `socket.socket` bloqueado). |

---

## 3. Trampas técnicas y mitigaciones exactas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| `PersistedModelArtifact._validate_integrity` valida `artifact_sha256` del `data/models/nba.json` `v1` existente | Añadir campos nuevos al dump de `ModelHyperparams` invalidaría el hash `v1` | `@model_serializer(mode="plain")` emite exactamente `{"ridge_alpha", "z_clip", "sigma_theta_bound"}` cuando todos los campos nuevos están en sus defaults (`Q6`, `E11`). |
| Importar `NBA_CANONICAL_TEAMS` desde `backend/modeling/` | Crearía dependencia cíclica `modeling -> pipeline` | `backend/modeling/arenas.py` es autónomo e inmutable; el test `T03` verifica correspondencia 1:1 contra `NBA_CANONICAL_TEAMS` (`Q3`). |
| `SignalOrchestrator` (Spec 06 cerrado) invoca `FeatureBuilder` y `project` sin parámetros extra | Un modelo `v2` no podría servirse sin editar Spec 06 | `FeatureBuilder` calcula `v2_features` por defecto cuando `critical_data_complete=True` y `project(...)` selecciona el extractor `v1`/`v2` desde `model.hyperparams` (`Q6`). |
| Skew silencioso de hiperparámetros entre entrenamiento y servicio (`sos_ridge_alpha` / `recency_half_life_games`) | Coeficientes evaluados sobre features con otra escala/suavizado | `project(...)` verifica `features.v2_features is not None` y tolerancia `<= 1e-12` contra `model.hyperparams`; en caso contrario lanza `ModelConfigMismatchError` (`E10`). |
| Antisimetría de Spread en sede neutral con `away_at_altitude` y `altitude_game` | Violación de `INV-V2-03`/`INV-V2-04` | En `is_neutral_site=True`, `away_at_altitude = 0.0`, `altitude_game = 0.0`, `travel_km = 0.0`, `abs_tz_shift = 0.0`; cada feature Spread restante es `f(h) - f(a)` y cada Total `f(h) + f(a)`. |
| `opp.fg3a == 0` en un partido histórico | División por cero o `NaN` | Fallback determinista `DEFAULT_OPP_FG3_PCT_FALLBACK = 0.35` (`E07`). |
| Permutación en el orden de filas devueltas por SQLite en SOS | Pequeñas variaciones de punto flotante o rotura de `INV-V2-05` | Ordenar observaciones por `(tipoff_utc, game_id, team_id)` y equipos lexicográficamente antes de armar `X` e `y` (`T02`). |
| Reconstruir `FeatureBuilder` 6–7 veces dentro de `ablate-model` | Lentitud innecesaria en ablación CLI | Llamar `build_walk_forward_samples(...)` una sola vez y pasar `samples` a `evaluate_walk_forward_samples(...)` para cada variante (`v1` y `v2` comparten el mismo corte causal). |

---

## 4. Estrategia de pruebas (`T01–T08`, `E01–E14`)

- **Modelado `v2` (`tests/test_model_v2_features.py`):**
  - `T01` (`INV-V2-01`, `E01`, `E02`): causalidad y anti-leakage total en SOS, Recency, Travel y Matchups; partidos futuros o dentro de buffer `< 4 h` no alteran ningún bit.
  - `T02`: solver SOS Ridge SPD determinista ante permutación de filas y separación correcta de fuerza de calendario.
  - `T03` (`E03–E06`): correspondencia 1:1 de las 30 arenas con `NBA_CANONICAL_TEAMS`, Haversine `LAL ↔ BOS ≈ 4169 km` (±10 km), huso `3 h`, Denver `1609 m`, Utah `1288 m`, Utah→Denver no activa `away_at_altitude`, sede neutral y Euroliga/NCAAB degradan a `0.0` conservando `road_trip_length`.
  - `T04` (`INV-V2-03`, `INV-V2-04`): antisimetría exacta de Spread y simetría exacta de Total en sede neutral (`<= 1e-9`) para `v2_all`.
  - `T05` (`E14`): `ridge_alpha_spread != ridge_alpha_total` altera únicamente el mercado modificado.
  - `T06` (`INV-V2-06`, `E07–E11`, `E13`): `opp.fg3a == 0`, validadores `v1`/`v2` en `ModelHyperparams`, guarda anti-skew train/serve, `LeagueIsolationError` en SOS, preservación exacta de `artifact_sha256` en un artefacto `v1` firmado con el esquema previo y proyección transparente mediante `SignalOrchestrator` con modelo `v2`.
  - `T08` (`INV-V2-07`): confirmación AST anti-`KFold`/`train_test_split` y cobertura `>= 90 %` ramas en `backend/modeling/`.
- **Ablación y CLI (`tests/test_pipeline_ablation.py`):**
  - `T07` (`INV-V2-05`, `E12`): ejecución determinista offline (`socket.socket` bloqueado) de las 6 variantes + `v2_winning_subset`, cálculo exacto de deltas `metric(v1) - metric(variant)`, promoción atómica cuando cumple `beats_baseline and beats_v1`, preservación intacta del modelo previo cuando ningún candidato supera `v1`, y pruebas CLI de `ablate-model` y `train-model --feature-version v2`.

---

## 5. Puerta DoD obligatoria (13 verificaciones en PowerShell)

1. `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend/*.test.mjs`
2. `.\.venv\Scripts\pytest.exe --cov=backend --cov-branch --cov-fail-under=0 -v`
3. `.\.venv\Scripts\coverage.exe report --include="backend/core_math/*" --fail-under=95`
4. `.\.venv\Scripts\coverage.exe report --include="backend/leagues/*" --fail-under=90`
5. `.\.venv\Scripts\coverage.exe report --include="backend/adapters/*" --fail-under=85`
6. `.\.venv\Scripts\coverage.exe report --include="backend/modeling/*" --fail-under=90`
7. `.\.venv\Scripts\coverage.exe report --include="backend/odds/*" --fail-under=85`
8. `.\.venv\Scripts\coverage.exe report --include="backend/gemini/*" --fail-under=85`
9. `.\.venv\Scripts\coverage.exe report --include="backend/services/*" --fail-under=90`
10. `.\.venv\Scripts\coverage.exe report --include="backend/api/*" --fail-under=90`
11. `.\.venv\Scripts\coverage.exe report --include="backend/web/*" --fail-under=85`
12. `.\.venv\Scripts\coverage.exe report --include="backend/pipeline/*" --fail-under=90`
13. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api backend/web backend/pipeline`
