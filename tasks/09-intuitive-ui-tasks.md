# TASKS 09 — Interfaz Intuitiva con Divulgación Progresiva (`09-intuitive-ui`)

| Campo | Valor |
|---|---|
| ID | `09-intuitive-ui-tasks` |
| Spec asociada | `specs/09-intuitive-ui.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/09-intuitive-ui-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-22) |
| Fecha | `2026-12-22` |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 09` y `APROBADAS TASKS 09`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-09.1 — Endpoint aditivo de solo lectura `GET /api/v1/leagues/{league_id}/games`**
  - **Archivos:** `backend/web/app.py`, `backend/web/__init__.py`.
  - **Acción:** Añadir `ScheduledGameSummary`, `ScheduledGamesResponse` (`STRICT`) y `GET /api/v1/leagues/{league_id}/games` (query opcional `as_of_utc`, HTTP `404` liga inexistente, HTTP `422` `as_of_utc` inválido/naive, filtro `league_id` + `GameStatus.SCHEDULED` + `tipoff_utc >= cutoff`, orden `(tipoff_utc, game_id)`, 0 llamadas externas, conservando `len(py_files) == 3` en `backend/web/`), y re-exportar en `__init__.py`.
  - **Trazabilidad:** Spec 09 §5.1.1, §9 (`E17`), §10 (`T07`), §12 (`Q1` Opción B); `ADR-0012`.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/web` y `.\.venv\Scripts\pytest.exe tests/test_web_e2e.py -v` terminan con código `0`.

- [x] **TASK-09.2 — Guardias, cliente API y estado con persistencia local inyectable**
  - **Archivos:** `frontend/js/guards.mjs`, `frontend/js/api_client.mjs`, `frontend/js/state.mjs`.
  - **Acción:** Añadir `PRACTICE_CURRENCIES`, `MAX_PRACTICE_BANKROLL`, `parsePracticeBankroll`, `sanitizePracticeCurrency`, `sanitizeViewMode` en `guards.mjs`; añadir método #12 `listScheduledGames(leagueId, asOfUtc)` en `api_client.mjs`; añadir `UI_PREFS_STORAGE_KEY = "bve_ui_prefs_v1"`, estado de vista/banca/símbolo/partidos programados, helpers `loadUiPreferences`/`saveUiPreferences`/`clearUiPreferences` con `storage` inyectable y purga en `setActiveLeague` preservando preferencias UI.
  - **Trazabilidad:** Spec 09 §5.1, §8.2, §9 (`E01–E02`, `E12`, `E18`), §12 (`Q3`, `Q4`); `ADR-0012`.
  - **Verificación:** `node --check frontend/js/guards.mjs frontend/js/api_client.mjs frontend/js/state.mjs` termina con código `0`.

- [x] **TASK-09.3 — Crear `frontend/js/explainers.mjs` y ajustes retrocompatibles en `renderers.mjs`**
  - **Archivos:** `frontend/js/explainers.mjs`, `frontend/js/renderers.mjs`.
  - **Acción:** Implementar `calculatePracticeStakeAmount`, `translateBetHuman`, `summarizeSignalReason`, `extractTechnicalDetails`, `renderSimpleSignalCards` (`APROBAR`/`REVISION_MANUAL` visibles primero y `DESCARTAR` agrupadas en `<details>` *"Ver partidos descartados (N)"*, desplegable nativo *"Más información / ¿Por qué?"*, nombres reales vía `gamesById`, transparencia sobre `(μ, σ)` ausentes), `renderGlossaryAccordion` y `renderGlobalStatusBanner`. Mantener retrocompatibles los 5 renderers de `renderers.mjs` aceptando `options = {}` opcional (sin emitir `<input>` ni `<textarea>`).
  - **Trazabilidad:** Spec 09 §4.2, §5.2, §6.6, §8.1–§8.2, §9 (`E03–E11`, `E13–E16`), §12 (`Q2`, `Q5`, `Q6`); `ADR-0012`.
  - **Verificación:** `node --check frontend/js/explainers.mjs frontend/js/renderers.mjs` termina con código `0`.

- [x] **TASK-09.4 — Maquetación accesible, CSS responsivo mobile-first y cableado en `app.mjs`**
  - **Archivos:** `frontend/index.html`, `frontend/styles.css`, `frontend/js/app.mjs`.
  - **Acción:** Reorganizar `index.html` con barra de estado global persistente, pestañas `role="tablist"` (**Modo Simple** / **Panel Avanzado**), flujo en 2 pasos (liga + banca de práctica + selector `$`/`€`/`u` + botón `"Limpiar"` + `<select>` de partidos programados + botones de análisis + `<details>` opciones adicionales), y todos los paneles de Spec 07 + glosario desplegable en **Panel Avanzado**. Actualizar `styles.css` (mobile-first `<= 640px`, `641–1024px`, `> 1024px`, targets `>= 44px`, `:focus-visible`, cero `style=` inline) y cablear en `app.mjs` navegación por teclado, `localStorage` seguro, `listScheduledGames` y acciones rápidas (*"Ver snapshot completo"*, *"Auditar con Gemini"*).
  - **Trazabilidad:** Spec 09 §4, §5, §6, §7, §12 (`Q1–Q6`); `ADR-0012`.
  - **Verificación:** `node --check frontend/js/app.mjs` termina con código `0`.

- [x] **TASK-09.5 — Tests unitarios Node v26 con cobertura `>= 80 %` en los 7 módulos puros**
  - **Archivos:** `tests/frontend/explainers.test.mjs`, `tests/frontend/guards.test.mjs`, `tests/frontend/api_client.test.mjs`, `tests/frontend/state_renderers.test.mjs`.
  - **Acción:** Cubrir exhaustivamente `T01–T05` y casos borde `E01–E16`, `E18` (banca válida/inválida, monedas `$`/`€`/`u`, 12 casos de traducción humana + alternativas, 10 prioridades de resumen, JSON corrupto/XSS, `<details>`, banners compactos, `localStorage` bloqueado/corrupto, aislamiento por liga y `listScheduledGames`).
  - **Trazabilidad:** Spec 09 §9, §10 (`T01–T05`), §11.
  - **Verificación:** `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-include-all --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend` termina con código `0`.

- [x] **TASK-09.6 — Ampliar `tests/test_web_e2e.py` (`T06`, `T07`, `len(fe_files) == 10`)**
  - **Archivos:** `tests/test_web_e2e.py`.
  - **Acción:** Añadir verificación completa de `GET /api/v1/leagues/{league_id}/games` (`MOCK_MODE=true` ordenado con nombres reales, `MOCK_MODE=false` vacío sin red, HTTP `404` liga inexistente, HTTP `422` `as_of_utc` naive/inválido), comprobar vía Node `renderSimpleSignalCards`, `renderGlobalStatusBanner` y `renderGlossaryAccordion` con JSON real del backend, y actualizar `assert len(fe_files) == 10` (manteniendo `len(py_files) == 3`, CSP `'self'`, cero secretos y escáner estático intacto).
  - **Trazabilidad:** Spec 09 §9 (`E17`), §10 (`T06`, `T07`), §11; `ADR-0012`.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_web_e2e.py --cov=backend/web --cov-branch --cov-report=term-missing --cov-fail-under=85 -v` termina con código `0`.

- [x] **TASK-09.7 — Puerta DoD final (13 verificaciones), cierre en `ROADMAP.md` y reporte final**
  - **Archivos:** `specs/ROADMAP.md`, `tasks/09-intuitive-ui-tasks.md` (solo si las 13 verificaciones pasan con código `0`).
  - **Acción:** Ejecutar los 13 comandos de `plans/09-intuitive-ui-plan.md` §5 (Node v26 `≥ 80 %`, `pytest -v` + 10 umbrales `--fail-under` con ramas incluyendo `backend/web ≥ 85 %`, `mypy --strict` sobre los 10 paquetes), actualizar `specs/ROADMAP.md` marcando `09-intuitive-ui.md` como `[x] Completada` y mostrar el reporte final antes de commit (más verificación visual responsiva en navegador local cuando el usuario la autorice).
  - **Trazabilidad:** Constitución §1 DoD; Spec 09 §11.
  - **Verificación:** Todas las 13 verificaciones terminan con código `0` y sin warnings críticos.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Specs `01–06` o `backend/pipeline/`, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
