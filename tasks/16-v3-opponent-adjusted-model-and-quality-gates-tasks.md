# TASKS 16 — Modelo `v3` Ajustado por Oponente, Guardias de Calidad por Liga y Matcher NCAAB (`16-v3-opponent-adjusted-model-and-quality-gates`)

| Campo | Valor |
|---|---|
| ID | `16-v3-opponent-adjusted-model-and-quality-gates-tasks` |
| Spec asociada | `specs/16-v3-opponent-adjusted-model-and-quality-gates.md` (v1.0.0, APROBADA) |
| Plan asociado | `plans/16-v3-opponent-adjusted-model-and-quality-gates-plan.md` |
| Estado | 🟢 COMPLETADA |
| Fecha | `2026-12-31` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 16` y `APROBADAS TASKS 16`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-16.1 — Contratos `v3` retrocompatibles, SOS con `margin_cap` + suerte `3P%` y `FeatureBuilder` (`backend/modeling/{contracts,sos,features}.py`)**
  - **Archivos:** `backend/modeling/contracts.py`, `backend/modeling/sos.py`, `backend/modeling/features.py`.
  - **Acción:** Añadir `FeatureVersion.V3`, campos `v3` opcionales en `ModelHyperparams` con `@model_serializer` de `3` niveles (`v1` 3 claves, `v2` 9 claves, `v3` completo), `TeamV3Snapshot`/`MatchupFeaturesV3` (omitido en `features_json()` cuando es `None`), `FittedMarketModel` variable (`sigma_feature_names`, `sigma_theta`, `sigma_centers`, `sigma_scales`, `mu_calibration_slope` + serializer legacy de `10` claves) y patrón `v[123]`. En `sos.py`, añadir `RawSosRowV3` y soporte opcional `margin_cap`, `three_pt_luck_weight` y `lg_fg3_pct` (guardia `fg3a == 0`). En `features.py`, extender `_TeamGameMetrics`, añadir `FeatureBuilder.from_hyperparams(...)`, calcular `lg_fg3_pct` causal y adjuntar `v3_features` (residual bayesiano `3P%`, prior `N_0 = 200.0`).
  - **Trazabilidad:** Spec 16 §3.1–§3.3, §8 (`INV-S16-01`, `INV-S16-02`), §9 (`E01`), §12 (`Q1`, `Q2`); `ADR-0020`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/modeling` termina con código `0`.

- [x] **TASK-16.2 — Proyección `v3` (`Four Factors`, `3P% luck`, `log_sigma` `v3` + L2, calibración OOS causal) y `walk_forward.py` (`backend/modeling/`)**
  - **Archivos:** `backend/modeling/projection.py`, `backend/modeling/walk_forward.py`, `backend/modeling/__init__.py`.
  - **Acción:** Actualizar `feature_names_for_hyperparams` y `_extract_features_for_hyperparams` para `V3` (guardia train/serve de `sos_margin_cap` y `three_pt_luck_weight`). En `_fit_market_model`, aplicar `target_spread_winsor_cap` solo a `y_fit` del Ridge de `SPREAD` y medir residuos de `log_sigma` siempre sobre `y_raw` sin recortar. Generalizar `log_sigma` MLE/predicción para `sigma_feature_names` variable + penalización L2 `sigma_reg_alpha * sum(theta[1:] ** 2)`. Añadir `_fit_oos_calibration_slope` (walk-forward expansivo interno causal, shrinkage Ridge hacia `1.0`, clamp `[0.70, 1.80]`, fallback `1.0`) y actualizar `_compute_model_version` conservando SHA-256 `v1`/`v2`. Propagar parámetros en `walk_forward.py` y re-exportar símbolos públicos en `__init__.py`.
  - **Trazabilidad:** Spec 16 §3.3–§3.5, §8 (`INV-S16-01`, `INV-S16-02`, `INV-S16-04`), §9 (`E02–E04`), §12 (`Q1`, `Q2`); `ADR-0020`.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_projection_model.py tests/test_model_v2_features.py -v; .\.venv\Scripts\mypy.exe --strict backend/modeling` termina con código `0`.

- [x] **TASK-16.3 — Normalizador determinista NCAAB y alias explícitos en `backend/odds/matcher.py`**
  - **Archivos:** `backend/odds/matcher.py`.
  - **Acción:** Añadir `_normalize_ncaab_tokens(folded: str) -> str` aplicado exclusivamente cuando `league_id is LeagueId.NCAAB` (`csu`, `se/sw/ne/nw`, prefijos iniciales `n/s/e/w` con `>= 2` tokens restantes, `mt`, `int l`/`intl`, `miss`, `pennsylvania`, `st -> state` protegiendo token inicial/`mt st`/`saint`). Ampliar `DEFAULT_TEAM_ALIASES[LeagueId.NCAAB]` con todos los casos verificados en Spec 16 §2.4 (`loyola chi`, `gw`, `arkansas little rock`, `tenn martin`, `appalachian state`, `sam houston state`, `florida international`, `long beach state 49ers`, `cal baptist`, `liu`, `texas a m cc`, etc.). Evaluar alias antes y después de `_normalize_ncaab_tokens`, conservando `AMBIGUOUS_GAME_MATCH` y cero impacto en `NBA`/`EUROLEAGUE`.
  - **Trazabilidad:** Spec 16 §2.4, §6, §8 (`INV-S16-10`), §9 (`E13`, `E14`), §12 (`Q6`); `ADR-0020`.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_odds_client.py -v; .\.venv\Scripts\mypy.exe --strict backend/odds` termina con código `0`.

- [x] **TASK-16.4 — Contratos de pipeline, ablación modular `v3` (`beats_v2` gate), `trainer.py` y CLI (`backend/pipeline/{contracts,trainer,ablation,cli,__init__}.py`)**
  - **Archivos:** `backend/pipeline/contracts.py`, `backend/pipeline/trainer.py`, `backend/pipeline/ablation.py`, `backend/pipeline/cli.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Añadir `MarketGateMode`, ampliar `PerGameCapStatus` (`SPREAD_CAP_EXCEEDED`, `GAME_PICK_LIMIT_REACHED`), `LeagueSanityPolicy` (NCAAB `max_abs_spread=18.0`, `blend_weight=0.25/0.25`, `spread_gate_mode=REVIEW_ONLY`, `total_gate_mode=ACTIVE`; `max_picks_per_game=1` en las `3` ligas), `SanityGuardAudit`, `AblationVariantResult` (`spread_calibration_slope_all`, `beats_v2`), `AblationReport` (`v2_control_variant`), `BlendWeightMetrics` (`high_prob_threshold=0.65`, `high_prob_count`, `high_prob_ece`, `high_prob_brier`) y `HighProbPolicy`/`Audit`/`Summary` (`min_market_fair_prob=0.63`, `discarded_low_market_prob`). Usar `FeatureBuilder.from_hyperparams(...)` en `trainer.py`. En `ablation.py`, añadir `include_v3=False`, `sos_alpha_grid`, caché por tupla SOS/luck, variantes modulares `v3` y `PromotionGate` estricto (`beats_baseline and beats_v1 and beats_v2`). Actualizar `cli.py` (`--include-v3`, `--sos-alpha-grid`, flags `v3` en `train-model`, columnas `cal_slp_all`/`v2` y `HP_n`/`HP_ECE`/`HP_Brier`) y re-exportar en `__init__.py`.
  - **Trazabilidad:** Spec 16 §3.6, §4.1, §5, §8 (`INV-S16-03`, `INV-S16-09`), §9 (`E05`, `E11`), §12 (`Q2–Q5`); `ADR-0020`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-16.5 — Guardias por liga, métricas de cola alta y piso *sharp* (`backend/pipeline/{market_sanity,high_prob_alternates}.py`)**
  - **Archivos:** `backend/pipeline/market_sanity.py`, `backend/pipeline/high_prob_alternates.py`.
  - **Acción:** Instanciar `FeatureBuilder.from_hyperparams(..., hyperparams=fitted_model.hyperparams)` en ambos módulos. Implementar conteo cross-mode `approved_count_today`, precedencia exacta (`SPREAD_CAP_EXCEEDED` → `BLOCKED` → `DUPLICATE_SIDE_BLOCKED` → `EXHAUSTED` → `GAME_PICK_LIMIT_REACHED` → Kelly → `EV > max_sane_ev_pct` + Gemini → `REVIEW_ONLY` degradando `APROBAR -> REVISION_MANUAL` con `stake_pct = 0.0` y preservando `BLOCK -> DESCARTAR`), nuevos campos de `SanityGuardAudit`/`HighProbFilterAudit`, piso `market_fair_prob >= active_policy.min_market_fair_prob` (`discarded_low_market_prob`) en Spec 15, y cálculo ponderado de `high_prob_ece` (`7` bins de `5 %` en `[0.65, 1.00]`) y `high_prob_brier` en `_evaluate_market_grid`.
  - **Trazabilidad:** Spec 16 §4.2, §5, §8 (`INV-S16-05`–`INV-S16-09`), §9 (`E06–E12`), §12 (`Q3–Q5`); `ADR-0020`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-16.6 — Aviso temporal determinista `> 4 h` y nuevos estados en `frontend/` (`10` archivos, CSP `'self'`) + tests Node v26 (`T05`)**
  - **Archivos:** `frontend/js/explainers.mjs`, `frontend/styles.css`, `tests/frontend/explainers.test.mjs`.
  - **Acción:** Exportar `computeHoursToTipoff(asOfUtc, tipoffUtc)` (cero `Date.now()`), renderizar `.early-tipoff-pill` cuando `hours > 4.0`, ampliar `PER_GAME_CAP_LABELS`, `parseSanityGuard`, `parseHighProbFilter`, `summarizeSignalReason`, `renderPickSubCard` y `renderHighProbFunnel` (retrocompatible con snapshots previos, escapado `escapeHtml`), y añadir estilo responsive `.early-tipoff-pill` en `frontend/styles.css`. Añadir pruebas `E15–E16` y anti-XSS en `tests/frontend/explainers.test.mjs`.
  - **Trazabilidad:** Spec 16 §7, §8 (`INV-S16-11`, `INV-S16-12`), §9 (`E15`, `E16`), §10 (`T05`), §12 (`Q6`); `ADR-0020`.
  - **Verificación:** `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend/*.test.mjs` termina con código `0`.

- [x] **TASK-16.7 — Suites offline Python (`T01–T04`, `T06`) y alineación explícita de 2 políticas sintéticas**
  - **Archivos:** `tests/test_modeling_v3.py`, `tests/test_pipeline_ablation_v3.py`, `tests/test_pipeline_quality_gates.py`, `tests/test_odds_ncaab_matcher.py`, `tests/test_web_e2e.py`, `tests/test_pipeline_market_sanity.py` (solo `max_picks_per_game=2` en `E07` `orch_c`), `tests/test_pipeline_high_prob.py` (solo `max_picks_per_game=2` en `open_sanity`).
  - **Acción:** Implementar con `socket.socket` bloqueado todos los casos `T01–T04` y `E01–E14`, extender `tests/test_web_e2e.py` (`T06`, `len(py_files) == 3`, `len(fe_files) == 10`, CSP `'self'`, cero secretos), y alinear explícitamente `max_picks_per_game=2` únicamente en las `2` políticas sintéticas multi-pick documentadas en Plan 16 §3 sin debilitar aserciones.
  - **Trazabilidad:** Spec 16 §8–§10 (`T01–T04`, `T06`, `E01–E14`).
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_modeling_v3.py tests/test_pipeline_ablation_v3.py tests/test_pipeline_quality_gates.py tests/test_odds_ncaab_matcher.py tests/test_pipeline_market_sanity.py tests/test_pipeline_high_prob.py tests/test_web_e2e.py -v` termina con código `0`.

- [x] **TASK-16.8 — Cobertura por ramas focalizada y `mypy --strict` sobre los `10` paquetes backend**
  - **Archivos:** ninguno (solo verificación; ampliar tests focalizados si alguna rama nueva quedara bajo el umbral).
  - **Acción:** Verificar `modeling >= 90 %`, `pipeline >= 90 %`, `odds >= 85 %`, `web >= 85 %` (con ramas) y `mypy --strict` `0` errores en los `10` paquetes backend.
  - **Trazabilidad:** Spec 16 §11.
  - **Verificación:** `pytest` focalizado con `--cov=backend/modeling --cov=backend/pipeline --cov=backend/odds --cov=backend/web --cov-branch` y `mypy --strict` (10 paquetes) terminan con código `0`.

- [x] **TASK-16.9 — Puerta DoD completa (`13` checks), verificación offline `ablate-model --include-v3` (NBA y NCAAB, sin promover), cierre documental y reporte final**
  - **Archivos:** `specs/ROADMAP.md`, `plans/16-v3-opponent-adjusted-model-and-quality-gates-plan.md`, `tasks/16-v3-opponent-adjusted-model-and-quality-gates-tasks.md` (solo si los `13` checks pasan con código `0`).
  - **Acción:** Ejecutar los exactos `13` comandos de `plans/16-v3-opponent-adjusted-model-and-quality-gates-plan.md` §5; ejecutar en modo solo lectura / *dry-run* (`0` llamadas API, sin `--promote-best`) `ablate-model --include-v3` para `nba` y `ncaab` confirmando `beats_v2=True` y `slp_all` cercano a `1.00`; verificar `git status --short` y `git ls-files .env data/` (cero cambios en Specs `01–06`, `configs/leagues/*.yaml`, `.env.example`, `pyproject.toml`, `data/` o `.env`; `len(backend/web/*.py) == 3`; `len(frontend/*) == 10`); actualizar `ROADMAP.md` (`16-...md` → `[x] Completada` con métricas reales); y presentar el reporte final **antes** de hacer `git commit`, promover modelos reales o reiniciar `uvicorn`.
  - **Trazabilidad:** Constitución §1 DoD; Spec 16 §11.
  - **Verificación:** Los `13` checks terminan con código `0` sin warnings críticos.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa, se rompe `artifact_sha256` o el JSON serializado de modelos `v1`/`v2`, aparece cualquier fuga temporal (`>= as_of_utc - 4 h`), se promueve un candidato `v3` sin cumplir `beats_baseline and beats_v1 and beats_v2`, se winsorizan residuos de `log_sigma`, una señal con `|line| > max_abs_spread` o `spread_gate_mode=REVIEW_ONLY` emite `APROBAR`, un partido supera `max_picks_per_game` (`1`) entre modos, se persiste una señal de Alta Probabilidad con `market_fair_prob < 0.63`, `matcher.py` altera `NBA`/`EUROLEAGUE`/nombres *Saint* o usa *fuzzy matching*, `frontend/` usa `Date.now()` o cambia el conteo `10` de archivos, o arreglar un fallo exige modificar Specs `01–06`, `configs/leagues/*.yaml` o el esquema SQLite, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
