# TASKS 11 — Salto Matemático del Modelo v2 (`11-model-v2-features`)

| Campo | Valor |
|---|---|
| ID | `11-model-v2-features-tasks` |
| Spec asociada | `specs/11-model-v2-features.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/11-model-v2-features-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-23) |
| Fecha | `2026-12-23` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 11` y `APROBADAS TASKS 11`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-11.1 — Catálogo de 30 arenas NBA (`arenas.py`) y solver SOS Ridge (`sos.py`)**
  - **Archivos:** `backend/modeling/arenas.py`, `backend/modeling/sos.py`.
  - **Acción:** Crear `ArenaInfo`, `NBA_ARENAS` (`"132"`–`"161"`, `DEN` `1609 m`, `UTA` `1288 m`, husos estándar), `get_nba_arena`, `haversine_km` y `compute_travel_context` (degradación limpia `0.0`/`False` en Euroliga/NCAAB/sede neutral conservando `road_trip_length` activo en las 3 ligas). Crear `SosObservation`, `TeamSosRating` y `solve_causal_sos` (Ridge SPD cerrado determinista `O(T³)` con orden lexicográfico y `DEFAULT_SOS_RIDGE_ALPHA = 10.0`).
  - **Trazabilidad:** Spec 11 §4.1, §4.3, §11 (`Q1`, `Q3`); `ADR-0014`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/modeling` termina con código `0`.

- [x] **TASK-11.2 — Contratos Pydantic v2 retrocompatibles `v1`/`v2`**
  - **Archivos:** `backend/modeling/contracts.py`.
  - **Acción:** Añadir `FeatureVersion`, `FeatureFamily`, `CANONICAL_FAMILY_ORDER`, constantes `DEFAULT_*`, extensión retrocompatible de `ModelHyperparams` (`feature_version`, `enabled_families`, `ridge_alpha_spread`, `ridge_alpha_total`, `sos_ridge_alpha`, `recency_half_life_games`, `effective_ridge_alpha` y `@model_serializer(mode="plain")` que preserva el JSON exacto `v1`), `TeamV2Snapshot`, `MatchupFeaturesV2`, `v2_features: MatchupFeaturesV2 | None = None` en `MatchupFeatures` (omitido en `features_json()` si es `None`) y regex `v[12]` + coherencia `v1`/`v2` en `FittedProjectionModel`, `ProjectionResult` y `FoldMetrics`.
  - **Trazabilidad:** Spec 11 §5.1–§5.4, §8 (`E08–E09`, `E11`), §11 (`Q2`, `Q5`, `Q6`); `ADR-0014`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/modeling` termina con código `0`.

- [x] **TASK-11.3 — Feature Engineering causal `v2` (`features.py`)**
  - **Archivos:** `backend/modeling/features.py`.
  - **Acción:** Ampliar `_TeamGameMetrics` (`opponent_team_id`, `is_home`, `is_neutral_site`, `home_team_id`, `opp_three_par`, `opp_fg3_pct` con fallback `0.35` si `opp.fg3a == 0`), añadir `sos_ridge_alpha`, `recency_half_life_games` e `include_v2_features=True` opcionales en `FeatureBuilder.__init__`, preservar intactos `WindowStats` de `v1` y calcular `MatchupFeaturesV2` automáticamente cuando `critical_data_complete=True` usando únicamente datos `< data_cutoff_utc`.
  - **Trazabilidad:** Spec 11 §4.1–§4.4, §5.5, §7 (`INV-V2-01`, `INV-V2-02`), §8 (`E01–E07`, `E13`), §11 (`Q1–Q3`, `Q6`); `ADR-0014`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/modeling` termina con código `0`.

- [x] **TASK-11.4 — Proyección dual `v1`/`v2`, regularización independiente y `walk_forward.py`**
  - **Archivos:** `backend/modeling/projection.py`, `backend/modeling/walk_forward.py`, `backend/modeling/__init__.py`.
  - **Acción:** Implementar `feature_names_for_hyperparams` y extractor dinámico `_extract_features_for_hyperparams` (exacta antisimetría Spread / simetría Total en sede neutral), generalizar la matriz de penalización Ridge (`np.diag([0.0] + [1.0] * (n_features - 1))`), aplicar `effective_ridge_alpha(market)` por mercado, emitir tag `v1`/`v2` en `_compute_model_version` y validar anti-skew train/serve en `project(...)`. En `walk_forward.py`, propagar `sos_ridge_alpha`/`recency_half_life_games` y extraer `build_walk_forward_samples(...)` + `evaluate_walk_forward_samples(...)`. Re-exportar símbolos públicos en `backend/modeling/__init__.py`.
  - **Trazabilidad:** Spec 11 §4.5, §5.4–§5.5, §7 (`INV-V2-03`, `INV-V2-04`, `INV-V2-05`), §8 (`E10`, `E14`), §11 (`Q5`, `Q6`); `ADR-0014`.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_projection_model.py -v` y `.\.venv\Scripts\mypy.exe --strict backend/modeling` terminan con código `0`.

- [x] **TASK-11.5 — Motor de ablación offline, puerta de promoción y extensión CLI**
  - **Archivos:** `backend/pipeline/contracts.py`, `backend/pipeline/ablation.py`, `backend/pipeline/trainer.py`, `backend/pipeline/cli.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Añadir `AblationVariantResult`, `PromotionDecision` y `AblationReport` (`STRICT`) en `contracts.py`; propagar `sos_ridge_alpha`/`recency_half_life_games` en `trainer.py`; crear `ablation.py` (6 variantes obligatorias + `v2_winning_subset` determinista si `2` o `3` familias mejoran `combined_nll` frente a `v1`, `PromotionGate` estricto `beats_baseline and combined_nll < v1 and combined_crps < v1`, persistencia atómica solo si `promote_best=True` y ganador válido); extender `train-model` y añadir `ablate-model` en `cli.py`; re-exportar en `__init__.py`.
  - **Trazabilidad:** Spec 11 §6.1–§6.4, §8 (`E12`), §11 (`Q4`, `Q5`); `ADR-0014`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-11.6 — Suite de tests `backend/modeling` `v2` (`T01–T06`, `T08`, `E01–E14`)**
  - **Archivos:** `tests/test_model_v2_features.py`.
  - **Acción:** Implementar tests offline (`socket.socket` bloqueado) cubriendo causalidad `< as_of_utc - 4 h`, solver SOS Ridge y determinismo por permutación, correspondencia 1:1 de las 30 arenas con `NBA_CANONICAL_TEAMS`, Haversine/huso/altitud/degradación neutral, simetría/antisimetría en sede neutral (`<= 1e-9`), regularización independiente por mercado, `opp.fg3a == 0`, validadores `v1`/`v2`, guarda anti-skew train/serve, preservación exacta de `artifact_sha256` en `v1`, proyección transparente vía `SignalOrchestrator` con `v2` y escáner AST anti-`KFold`.
  - **Trazabilidad:** Spec 11 §7, §8 (`E01–E11`, `E13–E14`), §9 (`T01–T06`, `T08`), §10.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_model_v2_features.py tests/test_projection_model.py --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90 -v` termina con código `0`.

- [x] **TASK-11.7 — Suite de tests `backend/pipeline` ablación y CLI (`T07`, `E12`)**
  - **Archivos:** `tests/test_pipeline_ablation.py`.
  - **Acción:** Implementar tests offline (`socket.socket` bloqueado) cubriendo las 6 variantes + `v2_winning_subset`, deltas exactos `metric(v1) - metric(variant)`, promoción atómica cuando `beats_baseline and beats_v1`, bloqueo de sobrescritura cuando ningún candidato supera `v1`, y ejecución CLI de `ablate-model` (texto y `--json`) y `train-model --feature-version v2`.
  - **Trazabilidad:** Spec 11 §6, §8 (`E12`), §9 (`T07`), §10.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_ablation.py tests/test_pipeline_training_store.py tests/test_pipeline_cli_runtime.py tests/test_pipeline_ingestion.py tests/test_pipeline_espn.py tests/test_pipeline_espn_injuries.py --cov=backend/pipeline --cov-branch --cov-report=term-missing --cov-fail-under=90 -v` termina con código `0`.

- [x] **TASK-11.8 — Puerta DoD final (13 verificaciones), cierre en `ROADMAP.md` y reporte final**
  - **Archivos:** `specs/ROADMAP.md`, `tasks/11-model-v2-features-tasks.md` (solo si las 13 verificaciones pasan con código `0`).
  - **Acción:** Ejecutar los 13 comandos exactos de `plans/11-model-v2-features-plan.md` §5, marcar `11-model-v2-features.md` como `[x] Completada` en `specs/ROADMAP.md` con métricas reales y mostrar el reporte final antes de hacer commit.
  - **Trazabilidad:** Constitución §1 DoD; Spec 11 §10.
  - **Verificación:** Las 13 verificaciones terminan con código `0` y sin warnings críticos.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa, se invalida el `artifact_sha256` de un artefacto `v1` existente, o arreglar un fallo exige modificar un contrato aprobado de Specs `01–07`, `09` o `10`, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
