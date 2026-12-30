# TASKS 15 — Modo Alta Probabilidad (`>= 67 %`) con Líneas Alternativas (`15-high-probability-alternate-lines`)

| Campo | Valor |
|---|---|
| ID | `15-high-probability-alternate-lines-tasks` |
| Spec asociada | `specs/15-high-probability-alternate-lines.md` (v1.0.0, APROBADA) |
| Plan asociado | `plans/15-high-probability-alternate-lines-plan.md` |
| Estado | 🟢 COMPLETADA (DoD 13/13 en verde; pendiente commit y reinicio `uvicorn`) |
| Fecha | `2026-12-29` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 15` y `APROBADAS TASKS 15`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-15.1 — Contratos Pydantic v2 (`STRICT`) y políticas aisladas por liga (`backend/pipeline/contracts.py`, `__init__.py`)**
  - **Archivos:** `backend/pipeline/contracts.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Añadir `AnalysisMode`, `HighProbPolicy`, `DEFAULT_HIGH_PROB_POLICIES` (`MappingProxyType`, `min_blended_prob=0.67`, `max_alt_overround=1.08`, `min_consensus_books_without_sharp=2`, `max_events_per_request=3`, `daily_quota_reserve=2`, `alternate_regions="eu"`, `alternate_cache_ttl_seconds=1800`, `include_qualifying_main_lines=True`), `HighProbFilterAudit`, `HighProbQuotaSummary`, `HighProbBudgetResponse`, `AnalyzeHighProbRequest` (`max_events` `1..3`, default `2`) y `HighProbAnalysisResponse`. Re-exportar en `__init__.py`.
  - **Trazabilidad:** Spec 15 §4, §9 (`INV-S15-01`–`INV-S15-08`), §13 (`Q1–Q4`); `ADR-0019`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-15.2 — Módulo `backend/pipeline/high_prob_alternates.py` (filtro de *vig*, caché `1800 s`, presupuesto/reserva y orquestación)**
  - **Archivos:** `backend/pipeline/high_prob_alternates.py`, `backend/pipeline/__init__.py`.
  - **Acción:** Implementar `normalize_odds_regions`, `estimate_alt_credits_per_event`, `build_alternate_odds_cache_key`, `build_league_odds_cache_key`, `filter_alternate_consensus_by_vig` (techo `1.08 + OVERROUND_TOL`, reconstrucción de `reference` y `best_side_a/b` solo con cuotas válidas, `>= 2` casas *soft* limpias sin *sharp*), `merge_event_with_alternates`, `get_high_prob_budget` (`0` llamadas externas) y `analyze_high_prob_alternates` (TTL `1800 s` vía caché SQLite antes de red, reserva diaria `2`, tope `<= 3`, blending Spec 14 + doble puerta `>= 0.67` Y `EV >= league_config.min_ev_pct`, dedup `(market, selection)`, exposición/bloqueo cross-mode, riel `EV > 15.0 %`, Gemini/ESPN solo si `math_passed`, persistencia selectiva con `raw_odds_json["sanity_guard"]` y `raw_odds_json["high_prob_filter"]`). Re-exportar en `__init__.py`.
  - **Trazabilidad:** Spec 15 §5, §6, §9 (`INV-S15-01`–`INV-S15-09`), §10 (`E01–E13`), §13 (`Q1–Q5`); `ADR-0019`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline` termina con código `0`.

- [x] **TASK-15.3 — Endpoints aditivos en `backend/web/app.py` (`GET /high-prob/budget` y `POST /analyze/high-prob`)**
  - **Archivos:** `backend/web/app.py`.
  - **Acción:** Añadir `GET /api/v1/leagues/{league_id}/high-prob/budget` (read-only, `0` red) y `POST /api/v1/leagues/{league_id}/analyze/high-prob` (validación `STRICT`, `404`/`422`/`503` limpios), manteniendo `len(py_files) == 3` en `backend/web/` y cero cambios en `backend/api/` ni `backend/services/`.
  - **Trazabilidad:** Spec 15 §7, §9 (`INV-S15-10`), §13 (`Q1`, `Q4`); `ADR-0019`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/pipeline backend/web` termina con código `0`.

- [x] **TASK-15.4 — Ampliar fixtures offline `tests/fixtures/web/{nba,euroleague,ncaab}/alternate_odds.json` (`web-1..3`)**
  - **Archivos:** `tests/fixtures/web/nba/alternate_odds.json`, `tests/fixtures/web/euroleague/alternate_odds.json`, `tests/fixtures/web/ncaab/alternate_odds.json`.
  - **Acción:** Conservar `*-web-1` y añadir `*-web-2` y `*-web-3` con escaleras multi-casa deterministas que incluyan referencia *sharp* de bajo *vig*, *line shopping* positivo, casa *soft* de *vig* abusivo (`~13 %`), cuota corta con `EV < min_ev`, y líneas `.0` y `.25`/`.75`.
  - **Trazabilidad:** Spec 15 §11, §13 (`Q6`).
  - **Verificación:** validación JSON limpia y compatibilidad verificada por `tests/test_web_e2e.py` en `TASK-15.6`.

- [x] **TASK-15.5 — UI responsive en `frontend/` (`10` archivos, CSP `'self'`) y tests Node v26 (`T07`, `E14`)**
  - **Archivos:** `frontend/index.html`, `frontend/styles.css`, `frontend/js/guards.mjs`, `frontend/js/api_client.mjs`, `frontend/js/state.mjs`, `frontend/js/explainers.mjs`, `frontend/js/app.mjs`, `tests/frontend/api_client.test.mjs`, `tests/frontend/guards.test.mjs`, `tests/frontend/state_renderers.test.mjs`, `tests/frontend/explainers.test.mjs`.
  - **Acción:** Implementar selector **Estándar** vs **Alta Probabilidad (`>= 67 %`)** en Paso 2 de `Modo Simple`, controles de región (`eu` / `us` / `eu,us`) y `max_events` (`1–3`, default `2`), banner previo `#high-prob-quota-notice`, badge/métricas `Prob. estimada` + `Cuota` + `EV%`, auditoría `high_prob_filter` dentro de `<details>`, embudo transparente cuando hay `0` resultados, responsive `360px–>1024px`, purga en `SELECT_LEAGUE` (`INV-UI-07`) y sanitización XSS (`escapeHtml`). Actualizar/añadir tests unitarios Node v26 (`17` endpoints en `api_client`).
  - **Trazabilidad:** Spec 15 §8, §9 (`INV-S15-10`), §10 (`E12`, `E14`), §13 (`Q4`, `Q6`); `ADR-0019`.
  - **Verificación:** `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend/*.test.mjs` termina con código `0`.

- [x] **TASK-15.6 — Nueva suite offline `tests/test_pipeline_high_prob.py` (`T01–T05`) y extensión de `tests/test_web_e2e.py` (`T06`)**
  - **Archivos:** `tests/test_pipeline_high_prob.py`, `tests/test_web_e2e.py`.
  - **Acción:** Cubrir `E01–E13` e `INV-S15-01..09` con `socket.socket` bloqueado (doble puerta, techo de *vig* `1.0800`/`1.0801`, consenso sin *sharp*, caché `1800 s`, reserva diaria, `max_events` `422`, Modo Estándar `0` llamadas a alternativas, dedup/tope cross-mode, líneas `.0`/`.25`/`.75`, `0` resultados, `MOCK_MODE=false` sin fallback). Extender `test_web_e2e.py` con `/high-prob/budget` y `/analyze/high-prob` en `mock` y `live`, confirmando `len(py_files) == 3` y `len(fe_files) == 10`.
  - **Trazabilidad:** Spec 15 §9–§11 (`T01–T06`, `E01–E13`).
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_pipeline_high_prob.py tests/test_web_e2e.py -v` termina con código `0`.

- [x] **TASK-15.7 — Cobertura por ramas focalizada (`pipeline >= 90 %`, `web >= 85 %`) y `mypy --strict` (10 paquetes)**
  - **Archivos:** ninguno (solo verificación; ampliar tests en `tests/test_pipeline_high_prob.py` si alguna rama nueva quedara bajo el umbral).
  - **Acción:** Confirmar `backend/pipeline >= 90 %` y `backend/web >= 85 %` (con ramas) y `mypy --strict` `0` errores en los `10` paquetes backend.
  - **Trazabilidad:** Spec 15 §12.
  - **Verificación:** `pytest` focalizado con `--cov=backend/pipeline --cov=backend/web --cov-branch` y `mypy --strict` (10 paquetes) terminan con código `0`.

- [x] **TASK-15.8 — Puerta DoD completa (13 checks), cierre documental y reporte final (sin commit)**
  - **Archivos:** `specs/ROADMAP.md`, `plans/15-high-probability-alternate-lines-plan.md`, `tasks/15-high-probability-alternate-lines-tasks.md` (solo si los 13 checks pasan con código `0`).
  - **Acción:** Ejecutar los exactos `13` comandos de `plans/15-high-probability-alternate-lines-plan.md` §5; verificar `git status --short` (cero cambios en Specs `01–06`, `configs/leagues/*.yaml`, `.env.example`, `pyproject.toml`, `data/` o `.env`; `len(backend/web/*.py) == 3`; `len(frontend/*) == 10`); actualizar `ROADMAP.md` (`15-high-probability-alternate-lines.md` → `[x] Completada` con métricas reales); y presentar reporte final antes de hacer `git commit`.
  - **Trazabilidad:** Constitución §1 DoD; Spec 15 §12.
  - **Verificación:** Los `13` checks terminan con código `0` sin warnings críticos.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa, el Modo Estándar invoca `fetch_event_alternate_odds`, una solicitud supera `min(max_events, 3)` llamadas live o baja de `daily_quota_reserve`, una señal en Alta Probabilidad se persiste con `model_prob < 0.67`, `ev_pct < min_ev_pct_applied` o `reference_overround > 1.08 + OVERROUND_TOL`, una señal con `ev_pct > 15.0 %` produce `APROBAR`, `MOCK_MODE=true` intenta abrir sockets, o arreglar un fallo exige modificar Specs `01–06`, `configs/leagues/*.yaml` o el esquema SQLite, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
