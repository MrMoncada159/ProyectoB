# PLAN 14 — Riel de Cordura de Mercado, Anclaje Bayesiano y Tope por Partido (`14-market-sanity-and-per-game-cap`)

| Campo | Valor |
|---|---|
| ID | `14-market-sanity-and-per-game-cap-plan` |
| Spec asociada | `specs/14-market-sanity-and-per-game-cap.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0018` (Aceptada) |
| Estado | 🟢 APROBADO (implementado y verificado con los 13 checks del DoD; pendiente commit y promoción NBA `50/300`) |
| Fecha | `2026-12-28` |
| Cobertura exigida | `≥ 90 %` líneas y ramas en `backend/pipeline/`; `≥ 85 %` líneas y ramas en `backend/web/`; `≥ 80 %` L/R/F en Node v26 sobre los 7 módulos puros de `frontend/js/`; regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes |

> **Regla SDD:** Ningún archivo de código, fixture ni test en `backend/`, `frontend/` o `tests/` se crea o edita hasta recibir `APROBADO PLAN 14` y `APROBADAS TASKS 14`.

---

## 1. Cero dependencias nuevas e inmutabilidad estricta

- **Cero cambios** en `pyproject.toml`, `.env.example`, `configs/leagues/*.yaml`, esquema/triggers SQLite ni en los 8 paquetes cerrados de Specs `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`).
- **Cero cambios** en `backend/web/app.py` (`len(py_files) == 3` en `backend/web/`).
- **Cero archivos nuevos** en `frontend/` (`len(fe_files) == 10`, CSP `'self'`, sin `npm`/bundler/CDN/inline/secretos).
- **Cero llamadas a APIs externas nuevas** y cero relajación de topes constitucionales (`Kelly <= 0.25x`, `stake <= 2.0 %`, `exposición diaria <= 6.0 %`).

---

## 2. Arquitectura exacta de cambios archivo por archivo

| Archivo | Cambios exactos |
|---|---|
| `backend/pipeline/contracts.py` | - Añadir `BlendSpace(StrEnum)` (`linear`, `log_odds`) y `PerGameCapStatus(StrEnum)` (`within_cap`, `capped`, `exhausted`, `duplicate_side_blocked`, `not_applicable`).<br>- Añadir `LeagueSanityPolicy(BaseModel)` (`STRICT`, método `blend_weight_for_market`) y `DEFAULT_LEAGUE_SANITY_POLICIES: Mapping[LeagueId, LeagueSanityPolicy]` en `MappingProxyType` (`NBA` `0.02`, `EUROLEAGUE` `0.02`, `NCAAB` `0.015`, `max_sane_ev_pct=15.0`, `blend_weight_spread=0.25`, `blend_weight_total=0.35`, `blend_space=BlendSpace.LINEAR`).<br>- Añadir `SanityGuardAudit(BaseModel)` (`STRICT`) embebido de forma inmutable en `raw_odds_json["sanity_guard"]`.<br>- Añadir `BlendWeightMetrics`, `MarketBlendSummary` y `BlendEvaluationReport` (`STRICT`).<br>- Añadir 3 campos opcionales retrocompatibles (`default=None`) en `AblationVariantResult`: `spread_oos_mu_std`, `spread_oos_max_abs_mu`, `spread_calibration_slope`. |
| `backend/pipeline/market_sanity.py` | **Nuevo módulo aislado:**<br>- `blend_outcome_probabilities(*, probs_raw, market_fair_prob, weight, blend_space)`: identidad exacta cuando `weight == 1.0`; blending `LINEAR` y `LOG_ODDS` (recorte simétrico `[1e-12, 1.0 - 1e-12]` solo en `logit`); reconstrucción exacta de `OutcomeProbabilities` en `LineType.HALF` (`ppf` analítico + fallback directo si excede dominio `±60`/`[50, 350]`) y en `LineType.INTEGER`/`QUARTER` vía `scipy.optimize.brentq` monótono usando la función objetivo segura `w / (w + l)` (evitando `DegenerateProbabilityError` en colas extremas) dentro de los límites de dominio centrados alrededor de la línea.<br>- `_deduplicate_candidates(...)`: agrupación determinista por `(market, is_alternate, selection)` (o `(market, selection)` si `dedup_group_by_alternate=False`), seleccionando el máximo por `(ev_eff.ev_pct, decimal_odds, is_sharp_ref, -abs(sel_line), bookmaker_key)` y calculando `dedup_collapsed_count`.<br>- `GuardedSignalOrchestrator(InjuryAwareSignalOrchestrator)`: sobre-escribe `analyze_game(...)` (reutilizando `analyze_slate(...)` y la inyección fresca de lesiones de Spec 10): Fase 1 (scoring en memoria con `probs_eff` / `ev_eff`; filtro de líneas alternativas aplicado sobre `probs_eff` y `ev_eff`; caso `critical_data_complete=False` deduplicado con `NOT_APPLICABLE`), Fase 2 (deduplicación), Fase 3 (ranking por `(-ev_eff.ev_pct, market, is_alternate, selection, bookmaker_key)`, consulta causal paginada `_query_game_approved_exposure_today(...)` sobre `paper_repo` con `limit=500`, actualización intra-llamada tras cada `APROBAR`, bloqueo `DUPLICATE_SIDE_BLOCKED` y `EXHAUSTED` sin invocar Gemini, recorte `CAPPED` con `effective_limits = raw_limits.model_copy(update={"max_stake_fraction": min(raw_max, remaining_game)})`, riel de cordura `ev_eff.ev_pct > max_sane_ev_pct` manteniendo Gemini para respetar `BLOCK -> DESCARTAR` y forzando `APROBAR -> REVISION_MANUAL` con `stake_pct = 0.0` y `recommended_stake_pct` conservado), más serialización inmutable de `raw_odds_json["sanity_guard"]`.<br>- `evaluate_market_blend(*, db_path, league_config, as_of_utc, max_sane_ev_pct=...) -> BlendEvaluationReport`: lectura estricta SQLite `mode=ro`, validación `validate_as_of_utc(as_of_utc)`, filtro causal (`as_of_utc <= cutoff`, `game.status == 'final'`, `home_score != away_score`, `tipoff_utc < cutoff` y `signal.as_of_utc <= game.tipoff_utc`), deduplicado al primer snapshot pre-tipoff por `(game_id, market, selection, line)` (`signal_id ASC`), usando `raw_odds_json["sanity_guard"]["p_model_raw"]` cuando exista o `model_prob` en filas legadas, evaluando `w ∈ (0.00, 0.10, 0.15, 0.20, 0.25, 0.35, 0.50, 0.75, 1.00)` en `linear` y `log_odds` (Log-Loss binario ponderado excluyendo `PUSH`, ECE 10 bins, `max_ev_pct`, `count_ev_gte_min`, `count_ev_gt_max_sane`). |
| `backend/pipeline/ablation.py` | - Añadir helper causal `_compute_spread_oos_calibration(...)` sobre el último fold cronológico *walk-forward* (usando `fit_projection_model` + `project`, cero fuga y cero cambios en `backend/modeling/`) para poblar `spread_oos_mu_std`, `spread_oos_max_abs_mu` y `spread_calibration_slope`.<br>- Añadir parámetro opcional retrocompatible `alpha_spread_grid: tuple[float, ...] | None = None` en `run_model_ablation(...)` (cuando es `None` preserva exactamente el comportamiento actual; cuando se informa, evalúa la malla sobre los mismos folds cronológicos y mantiene la puerta `beats_baseline and beats_v1`). |
| `backend/pipeline/cli.py` | - Añadir subcomando `evaluate-blend` (`--league`, `--as-of-utc`, `--max-sane-ev-pct`, `--db`, `--json`) + formateador `_format_blend_text(...)`.<br>- Añadir flag opcional `--alpha-spread-grid` (parser `_parse_alpha_grid_arg`) en `ablate-model` y mostrar estadísticas OOS (`std(mu)`, `max\|mu\|`, `cal_slope`) en `_format_ablation_text(...)`. |
| `backend/pipeline/__init__.py` | - Re-exportar `BlendEvaluationReport`, `BlendSpace`, `BlendWeightMetrics`, `DEFAULT_LEAGUE_SANITY_POLICIES`, `GuardedSignalOrchestrator`, `LeagueSanityPolicy`, `MarketBlendSummary`, `PerGameCapStatus`, `SanityGuardAudit`, `blend_outcome_probabilities` y `evaluate_market_blend`. |
| `backend/web/runtime.py` | - Reemplazar `InjuryAwareSignalOrchestrator` por `GuardedSignalOrchestrator` (subclase directa) tanto en `_build_live_container` como en `_build_mock_container` (`Q5`), usando `DEFAULT_LEAGUE_SANITY_POLICIES`. `backend/web/app.py` permanece intacto (`len(py_files) == 3`). |
| `frontend/js/explainers.mjs` | - Leer defensivamente `raw_odds_json.sanity_guard` dentro de `extractTechnicalDetails(signal)` (sin fallar en señales antiguas o JSON corrupto).<br>- En `summarizeSignalReason(signal)`, priorizar mensajes claros en español cuando `ev_sanity_rail_triggered === true`, `per_game_cap_status === "exhausted"` o `per_game_cap_status === "duplicate_side_blocked"` antes del texto genérico de `daily_exposure_exhausted`.<br>- Mostrar dentro de `<details>` *"Más información / ¿Por qué?"* filas compactas para `Prob. modelo pura vs. calibrada (w)` y `Guardias de concentracion` (`dedup_collapsed_count`, `per_game_cap_status`, `max_game_exposure_pct`), todo escapado con `escapeHtml` (`len(fe_files) == 10`). |
| `tests/test_pipeline_market_sanity.py` | **Nueva suite offline (`T01–T05`, `E01–E13`):** `socket.socket` bloqueado, cubriendo blending exacto `.5`/`.0`/`.25`/`.75`, deduplicación por permutaciones, ranking por `EV%`, tope por partido (`WITHIN_CAP`/`CAPPED`/`EXHAUSTED`), `DUPLICATE_SIDE_BLOCKED`, riel `EV%` frontera `15.00%` vs `15.01%` + `BLOCK -> DESCARTAR`, CLI `evaluate-blend` y `ablate-model --alpha-spread-grid`. |
| `tests/test_web_e2e.py` | Extender `T06` para verificar `GuardedSignalOrchestrator` activo en `runtime.py`, ausencia de duplicados por `(game_id, market, is_alternate, selection)`, suma por partido `<= 2.0 %` (`NBA`), presencia de `sanity_guard` en `raw_odds_json`, renderizado limpio en Node y mantenimiento de `len(py_files) == 3` y `len(fe_files) == 10`. |
| `tests/frontend/explainers.test.mjs` | Extender con `T07` y `E14`: motivos prioritarios (`ev_sanity_rail_triggered`, `exhausted`, `duplicate_side_blocked`), detalle `p_model_raw` vs. `p_effective` / `w` / `dedup_collapsed_count`, retrocompatibilidad sin `sanity_guard` o `raw_odds_json` corrupto y escapado anti-XSS. |

---

## 3. Trampas técnicas y mitigaciones exactas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| `DegenerateProbabilityError` en colas extremas al bracketear `brentq` | `fair_odds(probs)` lanza excepción cuando `W < 1e-12` o `L < 1e-12` en extremos de `[-60, 60]` o `[50, 350]` | En la función escalar pasada a `brentq`, evaluar `w / (w + l) - q_eff` directamente a partir de `probs` (`w = p_win + 0.5 * p_half_win`, `l = p_loss + 0.5 * p_half_loss`) sin invocar `fair_odds`, centrando el bracket alrededor del umbral de la línea y acotando al dominio válido del mercado. |
| `remaining_game <= 1e-12` pasado a `StakeLimits(max_stake_fraction=...)` | `StakeLimits` exige `gt=0.0`, lanzando `ValidationError` | Verificar `remaining_game <= 1e-12` **antes** de construir `effective_limits`, emitiendo directamente `EXHAUSTED` / `DESCARTAR` con `stake_pct = 0.0` y sin invocar Gemini. |
| Exposición intra-llamada y paginación | `list_signals` tiene `limit=200` por defecto; una jornada con > 200 filas omitiría `APROBAR` previos | Paginar con `limit=500` y `offset += 500` hasta recibir `< 500` filas en `_query_game_approved_exposure_today(...)`, y actualizar `game_exposure_used_fraction` + `approved_sides_today` en memoria inmediatamente después de persistir cada señal `APROBAR`. |
| Prioridad de mensajes en `summarizeSignalReason` (`explainers.mjs`) | Una señal `exhausted` también incluye `daily_exposure_exhausted` en `breakers` y mostraría el mensaje genérico de `6%` | Evaluar `sanity_guard.ev_sanity_rail_triggered`, `per_game_cap_status === "duplicate_side_blocked"` y `per_game_cap_status === "exhausted"` **antes** de `breakers.includes("daily_exposure_exhausted")`. |
| Retrocompatibilidad de señales históricas | Filas anteriores a Spec 14 no tienen `raw_odds_json["sanity_guard"]` | En `evaluate-blend`: leer `sanity_guard.p_model_raw` si existe, si no usar `model_prob`. En `explainers.mjs`: tratar ausencia o JSON corrupto sin lanzar excepciones (`E14`). |
| Impacto de `GuardedSignalOrchestrator` en `test_web_e2e.py` (`MOCK_MODE=true`) | La deduplicación podría reducir filas por partido respecto al comportamiento anterior | Verificar con `tests/fixtures/web/nba/odds.json`: 3 partidos × (2 spread + 2 total + 2 alt) = hasta 14+ señales deduplicadas (`>= 6` garantizado). Prohibido debilitar aserciones. |
| Re-entrenamiento NBA post-implementación (`Q5`) | Sobrescribir `data/models/nba.json` antes de verificar `DoD` | Ejecutar `ablate-model --league nba --season 2026-2027 --alpha-spread-grid 25,50,100 --ridge-alpha-total 300.0 --promote-best` **solo** en `TASK-14.7` después de pasar los 13 checks del DoD, confirmando `beats_baseline == True`, `beats_v1 == True` y `artifact_sha256` íntegro. |

---

## 4. Estrategia de pruebas (`T01–T07`, `E01–E14`)

- **`tests/test_pipeline_market_sanity.py` (`T01–T05`):**
  - `T01`: blending `LINEAR` y `LOG_ODDS` en líneas `.5`, `.0`, `.25` y `.75` (Normal y Student-t), identidad `w == 1.0`, validación `E02`, fallback `E04`, complementariedad `q_eff(A) + q_eff(B) == 1.0`, suma 5 estados `== 1.0`.
  - `T02`: deduplicación determinista independiente de permutaciones (`E05`), `dedup_group_by_alternate=True/False` y `dedup_collapsed_count`.
  - `T03`: ranking por `EV%`, `WITHIN_CAP`, `CAPPED`, `EXHAUSTED` (`E06–E07`), `DUPLICATE_SIDE_BLOCKED` (`E08`), suma diaria `<= 6.0 %` en `analyze_slate`, `E12` (`MISSING_CRITICAL_DATA`) y `0` llamadas a Gemini en descartadas.
  - `T04`: frontera exacta `15.00 %` vs `15.01 %` (`E09–E11`), `CLEAR -> REVISION_MANUAL` (`stake_pct = 0.0`, `recommended_stake_pct` conservado), `BLOCK -> DESCARTAR`, preservación inmutable de `SanityGuardAudit` en `raw_odds_json["sanity_guard"]`.
  - `T05`: CLI `evaluate-blend` (`--json` y texto, `mode=ro`, `E13` BD vacía / `as_of_utc` naive / solo `PUSH`, deduplicación al primer snapshot pre-tipoff, aislamiento entre ligas) y `ablate-model --alpha-spread-grid` con métricas OOS causales.
- **`tests/test_web_e2e.py` (`T06`):** `GuardedSignalOrchestrator` activo en `MOCK_MODE=true` y `MOCK_MODE=false`, `sanity_guard` presente, `<= 2.0 %` por partido, sin duplicados, `len(py_files) == 3` y `len(fe_files) == 10`.
- **`tests/frontend/explainers.test.mjs` (`T07`):** motivos prioritarios, bloque `<details>` con `p_model_raw` / `p_effective` / `w` / `dedup_collapsed_count`, `E14` (snapshot antiguo / corrupto) y anti-XSS.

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
