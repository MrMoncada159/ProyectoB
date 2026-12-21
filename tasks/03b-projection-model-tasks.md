# TASKS 03b — Projection Model `(mu, sigma)` & Walk-Forward (`backend/modeling/`)

| Campo | Valor |
|---|---|
| ID | `03b-projection-model-tasks` |
| Spec asociada | `specs/03b-projection-model.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/03b-projection-model-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-21) |
| Fecha | 2026-12-21 |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 03B` y `APROBADAS TASKS 03B`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-03b.1 — Declaración explícita de `numpy` en `pyproject.toml` y verificación del entorno**
  - **Archivos:** `pyproject.toml`.
  - **Acción:** Añadir `"numpy>=1.26,<3.0"` en `[project.dependencies]` de `pyproject.toml` y verificar en `.venv` que `numpy` y `scipy` importan sin warnings y cumplen el rango de versiones.
  - **Trazabilidad:** Spec 03b §11, §13 (Q7); Plan 03b §1.
  - **Verificación:** `.\.venv\Scripts\python.exe -c "import numpy, scipy; print(numpy.__version__, scipy.__version__)"` termina con código `0`.

- [x] **TASK-03b.2 — Excepciones de dominio y contratos Pydantic v2 `STRICT`**
  - **Archivos:** `backend/modeling/exceptions.py`, `backend/modeling/contracts.py`.
  - **Acción:** Crear `backend/modeling/exceptions.py` (7 excepciones de modelado sin `pass` + re-exportación de `DataLeakageError`, `InvalidAsOfUtcError`, `LeagueIsolationError`) y `backend/modeling/contracts.py` con las constantes canónicas y los 17 contratos `STRICT` (`ModelHyperparams`, `WalkForwardConfig`, `MissingReason`, `TargetGame`, `WindowStats`, `TeamFeatureSnapshot`, `LeagueReference`, `MatchupFeatures` con `features_json()`, `TrainingSample` con `from_game`, `FittedMarketModel`, `FittedProjectionModel`, `FittedBaselineModel`, `MarketProjection`, `ProjectionResult` con `to_line_probability_input`, `MarketFoldMetrics`, `FoldMetrics`, `MarketBacktestSummary`, `WalkForwardReport`).
  - **Trazabilidad:** Spec 03b §2, §4.6, §7.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/modeling/exceptions.py backend/modeling/contracts.py` termina con código `0`.

- [x] **TASK-03b.3 — Métricas propias NLL y CRPS en forma cerrada (`metrics.py`)**
  - **Archivos:** `backend/modeling/metrics.py`.
  - **Acción:** Implementar `nll(...)` y `crps(...)` para `DistributionFamily.NORMAL` y `DistributionFamily.STUDENT_T` respetando D2 (`sigma` como escala), validando entradas finitas, `sigma > 0`, `df is None` en Normal y `df > 2.0` en Student-t (`ModelingError`).
  - **Trazabilidad:** Constitución §2; Spec 03b §6.1, §13 (Q3, Q4).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/modeling/metrics.py` y script inline en `.venv` verificando `M1–M6` de Spec 03b §6.1 dentro de `1e-9` terminan con código `0`.

- [x] **TASK-03b.4 — `FeatureBuilder` estrictamente causal con buffer de 4 h (`features.py`)**
  - **Archivos:** `backend/modeling/features.py`.
  - **Acción:** Implementar `FeatureBuilder` y `build_matchup_features(target, as_of_utc)` con guardias `validate_as_of_utc`, aislamiento por `league_id`, `as_of_utc <= target.tipoff_utc`, `data_cutoff_utc = as_of_utc - timedelta(hours=4)`, lecturas *season-to-date* (`target.season`) con doble cerrojo Python, cálculo de Four Factors ofensivos/defensivos, `Pace`, `ORtg`, `DRtg` normalizados por `regulation_minutes + 5 * overtime_periods`, `3PAr`, decaimiento exponencial `h_W = N_W / 2`, fatiga (`B2B < 30h`, `3-in-4 <= 78h`), `LeagueReference` (`>= 20` team-games) y `critical_data_complete` / `missing_reasons`.
  - **Trazabilidad:** Constitución §2; Spec 03b §4.1–§4.6, §13 (Q1, Q5, Q6).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/modeling/features.py` termina con código `0`.

- [x] **TASK-03b.5 — Modelo ridge + `sigma` log-lineal MLE, baseline e inferencia (`projection.py`)**
  - **Archivos:** `backend/modeling/projection.py`.
  - **Acción:** Implementar `fit_projection_model` (guardia `tipoff_utc + 4h <= fit_as_of_utc`, ridge cerrado con `numpy.linalg.solve` sin intercepto en Spread con indicador `h` y con intercepto en Total, MLE `L-BFGS-B` para `log sigma` en `z_3par` y `z_pace`, `model_version` SHA-256 canónico), `fit_baseline_model` (media + escala constante MLE) y `project` (aislamiento de liga, validación de `distribution`/`df`, guardia `fit_as_of_utc <= tipoff_utc`, retorno limpio si `critical_data_complete=False`, `DegenerateSigmaError` fuera de `[1.0, 50.0]` y cálculo de `sigma_above_max`).
  - **Trazabilidad:** Spec 03b §5.1–§5.6, §13 (Q8).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/modeling/projection.py` termina con código `0`.

- [x] **TASK-03b.6 — Orquestador `run_walk_forward` y API pública (`walk_forward.py`, `__init__.py`)**
  - **Archivos:** `backend/modeling/walk_forward.py`, `backend/modeling/__init__.py`.
  - **Acción:** Implementar `run_walk_forward(...)` con ventana expansiva, pre-cálculo único de features por partido en `as_of_utc = game.tipoff_utc`, asertos anti-fuga por fold (`max(tipoff_train) + 4h <= fit_as_of_utc_k <= min(tipoff_test)`), comparación NLL/CRPS frente al baseline y re-exportación completa en `backend/modeling/__init__.py` con `__all__`.
  - **Trazabilidad:** Constitución §2; Spec 03b §6.2, §6.3, §7.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/modeling` termina con código `0`.

- [x] **TASK-03b.7 — Generador DGP determinista y fixtures multi-liga (`tests/fixtures/modeling/`)**
  - **Archivos:** `tests/fixtures/modeling/generate_synthetic_history.py`, `tests/fixtures/modeling/{nba,euroleague,ncaab}/{games.json,box_scores.json}`.
  - **Acción:** Implementar el generador stdlib exacto de Plan 03b §3 con las semillas y parámetros de Spec 03b §8.2 (`20261`, `20262`, `20263`), generar los 6 archivos JSON versionados (270/252/264 partidos `FINAL` + 3 `SCHEDULED` futuros por liga) y verificar carga `STRICT` y propiedades §8.3.
  - **Trazabilidad:** Spec 03b §8.1–§8.3, §13 (Q2); Plan 03b §3.
  - **Verificación:** Ejecutar `.\.venv\Scripts\python.exe tests/fixtures/modeling/generate_synthetic_history.py` y script inline validando los 6 JSON contra `GameRecord`/`TeamBoxScoreRecord` con código `0`.

- [x] **TASK-03b.8 — Suite completa de tests (`tests/test_projection_model.py`)**
  - **Archivos:** `tests/test_projection_model.py`.
  - **Acción:** Implementar bloqueo `autouse` de `socket.socket`, escenarios `T01–T10` (incluyendo walk-forward multi-liga `T05`, coherencia D2 `T06`, SHA-256 `T07`, escáner estático AST/texto `T08`, aislamiento `T09` y determinismo `T10`), los 22 casos borde `E01–E22` y pruebas de ramas defensivas (familia `NORMAL`, matrices singulares con `alpha=0`, fallo de optimizador, columnas de varianza cero, validadores de contratos).
  - **Trazabilidad:** Spec 03b §9, §10, §12.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_projection_model.py -v` 100 % verde y sin warnings.

- [x] **TASK-03b.9 — Puerta DoD, cierre en `ROADMAP.md` y commit de Spec 03b**
  - **Archivos:** `specs/ROADMAP.md`, `tasks/03b-projection-model-tasks.md` (solo si los 6 comandos pasan con código `0`).
  - **Acción:**
    1. `.\.venv\Scripts\pytest.exe -v`
    2. `.\.venv\Scripts\pytest.exe --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90`
    3. `.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85`
    4. `.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90`
    5. `.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95`
    6. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling`
    7. Actualizar `specs/ROADMAP.md` marcando `03b-projection-model.md` como `[x] Completada`, hacer commit de Spec 03b y reportar salidas reales + `git log -5 --oneline`.
  - **Trazabilidad:** Constitución §1 DoD; Spec 03b §12; `specs/ROADMAP.md` §03b.
  - **Verificación:** Los 6 comandos terminan con código `0`, sin warnings y superando todos los umbrales de cobertura y tipado.

---

## Kill Switch de ejecución
Si cualquier test falla dos iteraciones seguidas por la misma causa, si alguna liga/mercado no supera al baseline en `T05`, o si requiere modificar un contrato aprobado de Spec 01, Spec 02, Spec 03 o Spec 03b, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
