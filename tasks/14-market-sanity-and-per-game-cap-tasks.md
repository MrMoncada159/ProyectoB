# TASKS 14 — Riel de Cordura de Mercado, Anclaje Bayesiano y Tope por Partido (`14-market-sanity-and-per-game-cap`)

| Campo | Valor |
|---|---|
| ID | `14-market-sanity-and-per-game-cap-tasks` |
| Spec asociada | `specs/14-market-sanity-and-per-game-cap.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/14-market-sanity-and-per-game-cap-plan.md` |
| Estado | 🟢 COMPLETADA (TASK-14.1 a TASK-14.7 verificadas; pendiente commit, promoción NBA `50/300` y reinicio `uvicorn`) |
| Fecha | `2026-12-28` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 14` y `APROBADAS TASKS 14`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-14.1 — Contratos Pydantic v2 (`STRICT`) y políticas aisladas por liga**
  - **Archivos:** `backend/pipeline/contracts.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Añadir `BlendSpace`, `PerGameCapStatus`, `LeagueSanityPolicy`, `DEFAULT_LEAGUE_SANITY_POLICIES` (`MappingProxyType`), `SanityGuardAudit`, `BlendWeightMetrics`, `MarketBlendSummary`, `BlendEvaluationReport` y los 3 campos opcionales retrocompatibles (`default=None`) en `AblationVariantResult` (`spread_oos_mu_std`, `spread_oos_max_abs_mu`, `spread_calibration_slope`). Re-exportar contratos y constante en `__init__.py`.
  - **Trazabilidad:** Spec 14 §4, §8 (`INV-S14-06`, `INV-S14-07`), §12 (`Q1`, `Q2`, `Q4`); `ADR-0018`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-14.2 — Módulo `backend/pipeline/market_sanity.py` (blending, dedup, tope, EV rail y `evaluate_market_blend`)**
  - **Archivos:** `backend/pipeline/market_sanity.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Implementar `blend_outcome_probabilities` (`LINEAR` y `LOG_ODDS`, identidad exacta `w == 1.0`, `HALF` analítico + fallback dominio, `INTEGER`/`QUARTER` vía `brentq` con objetivo seguro `w / (w + l)`), `_deduplicate_candidates` determinista, `GuardedSignalOrchestrator(InjuryAwareSignalOrchestrator)` (ranking `EV%`, paginación causal `_query_game_approved_exposure_today`, `DUPLICATE_SIDE_BLOCKED`/`EXHAUSTED` sin Gemini, `CAPPED`, riel `ev_eff > max_sane_ev_pct` respetando `BLOCK -> DESCARTAR`, `raw_odds_json["sanity_guard"]`), y `evaluate_market_blend` (`mode=ro`, deduplicación al primer snapshot pre-tipoff, malla de pesos, Log-Loss y ECE). Re-exportar en `__init__.py`.
  - **Trazabilidad:** Spec 14 §5, §6, §8 (`INV-S14-01`–`INV-S14-07`), §9 (`E01–E13`), §12 (`Q1–Q4`); `ADR-0018`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-14.3 — Diagnóstico OOS + `--alpha-spread-grid` en `ablation.py`, CLI `evaluate-blend` y cableado en `runtime.py`**
  - **Archivos:** `backend/pipeline/ablation.py`, `backend/pipeline/cli.py`, `backend/web/runtime.py`.
  - **Acción:** Implementar `_compute_spread_oos_calibration(...)` y `alpha_spread_grid` opcional en `run_model_ablation`; añadir subcomando `evaluate-blend` (`--league`, `--as-of-utc`, `--max-sane-ev-pct`, `--db`, `--json`) + `_format_blend_text` y flag `--alpha-spread-grid` en `ablate-model` dentro de `cli.py`; reemplazar `InjuryAwareSignalOrchestrator` por `GuardedSignalOrchestrator` en `_build_live_container` y `_build_mock_container` de `backend/web/runtime.py` sin tocar `backend/web/app.py` (`len(py_files) == 3`).
  - **Trazabilidad:** Spec 14 §6, §7, §8 (`INV-S14-08`), §12 (`Q5`); `ADR-0018`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline backend/web` termina con código `0`.

- [x] **TASK-14.4 — Visualización defensiva de `sanity_guard` en `frontend/js/explainers.mjs` y tests Node v26 (`T07`, `E14`)**
  - **Archivos:** `frontend/js/explainers.mjs`, `tests/frontend/explainers.test.mjs`.
  - **Acción:** Parsear defensivamente `raw_odds_json.sanity_guard` en `extractTechnicalDetails`, priorizar razones claras en español en `summarizeSignalReason` (`ev_sanity_rail_triggered`, `duplicate_side_blocked`, `exhausted`), renderizar filas compactas de probabilidad pura vs. calibrada y guardias de concentración dentro de `<details>` *"Más información / ¿Por qué?"* (todo escapado vía `escapeHtml`, cero archivos nuevos, `len(fe_files) == 10`). Añadir tests `T07` y `E14` (incluyendo anti-XSS y JSON corrupto/legado).
  - **Trazabilidad:** Spec 14 §7, §9 (`E14`), §10 (`T07`), §12 (`Q6`); `ADR-0018`.
  - **Verificación:** `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend/*.test.mjs` termina con código `0`.

- [x] **TASK-14.5 — Nueva suite offline `tests/test_pipeline_market_sanity.py` (`T01–T05`) y extensión de `tests/test_web_e2e.py` (`T06`)**
  - **Archivos:** `tests/test_pipeline_market_sanity.py`, `tests/test_web_e2e.py`.
  - **Acción:** Implementar `T01–T05` (`E01–E13`) con `socket.socket` bloqueado (blending `.5`/`.0`/`.25`/`.75`, permutaciones de dedup, ranking `EV%`, `WITHIN_CAP`/`CAPPED`/`EXHAUSTED`, `DUPLICATE_SIDE_BLOCKED`, frontera `15.00%` vs `15.01%`, `BLOCK -> DESCARTAR`, `evaluate-blend` read-only y `ablate-model --alpha-spread-grid`). Extender `test_web_e2e.py` (`T06`) validando `GuardedSignalOrchestrator` activo en `MOCK_MODE=true` y `false`, presencia de `sanity_guard`, ausencia de duplicados, `<= 2.0 %` por partido, `len(py_files) == 3` y `len(fe_files) == 10`.
  - **Trazabilidad:** Spec 14 §8–§10 (`T01–T06`, `E01–E13`).
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_market_sanity.py tests/test_web_e2e.py -v` termina con código `0`.

- [x] **TASK-14.6 — Cobertura focalizada (`pipeline >= 90 %`, `web >= 85 %`) y `mypy --strict` (10 paquetes)**
  - **Archivos:** ninguno (solo verificación; ampliar tests nuevos en `tests/test_pipeline_market_sanity.py` únicamente si alguna rama nueva quedara por debajo del umbral).
  - **Acción:** Confirmar cobertura por ramas de `backend/pipeline >= 90 %` y `backend/web >= 85 %`, y `mypy --strict` con `0` errores en los 10 paquetes backend.
  - **Trazabilidad:** Spec 14 §11.
  - **Verificación:** `pytest` focalizado con `--cov=backend/pipeline --cov=backend/web --cov-branch` y `mypy --strict` (10 paquetes) terminan con código `0`.

- [x] **TASK-14.7 — Puerta DoD (13 checks), evaluación read-only + promoción `nba` `v2_plus_sos (50/300)` (`Q5`), cierre en `ROADMAP.md` y reporte final**
  - **Archivos:** `specs/ROADMAP.md`, `plans/14-market-sanity-and-per-game-cap-plan.md`, `tasks/14-market-sanity-and-per-game-cap-tasks.md` (solo si los 13 checks pasan con código `0`).
  - **Acción:** Ejecutar los exactos 13 comandos de `plans/14-market-sanity-and-per-game-cap-plan.md` §5; ejecutar `python -m backend.pipeline evaluate-blend --league nba` (`mode=ro`, `0` llamadas API) y `python -m backend.pipeline ablate-model --league nba --season 2026-2027 --alpha-spread-grid 25,50,100 --ridge-alpha-total 300.0 --promote-best` (verificando `beats_baseline and beats_v1` y `artifact_sha256`); confirmar `git status --short` con cero cambios en Specs `01–06`, `backend/web/app.py`, `configs/leagues/*.yaml`, `.env.example` ni `pyproject.toml`; actualizar `ROADMAP.md` (`14-market-sanity-and-per-game-cap.md` → `[x] Completada` con métricas reales); y entregar reporte final antes de hacer commit.
  - **Trazabilidad:** Constitución §1 DoD; Spec 14 §11, §12 (`Q5`).
  - **Verificación:** Los 13 checks terminan con código `0` y sin warnings críticos; `python -m backend.pipeline status` confirma el modelo NBA activo y válido.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa, un partido excede `max_game_exposure_fraction` (`2.0 %` / `1.5 %`), una señal con `ev_pct > max_sane_ev_pct` produce `APROBAR` o `stake_pct > 0.0`, `BLOCK` deja de producir `DESCARTAR`, `MOCK_MODE=true` intenta abrir un socket, o arreglar un fallo exige modificar Specs `01–06`, `backend/web/app.py`, `configs/leagues/*.yaml` o el esquema SQLite, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
