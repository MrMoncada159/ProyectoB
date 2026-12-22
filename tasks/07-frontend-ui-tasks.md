# TASKS 07 — Frontend UI, Resolución de Riesgo R3 y Composición Web Local (`frontend/`, `backend/web/`)

| Campo | Valor |
|---|---|
| ID | `07-frontend-ui-tasks` |
| Spec asociada | `specs/07-frontend-ui.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/07-frontend-ui-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-21) |
| Fecha | 2026-12-21 |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 07` y `APROBADAS TASKS 07`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-07.1 — Fixtures deterministas `tests/fixtures/web/` (3 ligas)**
  - **Archivos:** `tests/fixtures/web/{nba,euroleague,ncaab}/{scheduled_games,odds,alternate_odds,gemini_reports}.json`.
  - **Acción:** Crear partidos programados (`tipoff_utc > 2027-07-17T16:00:00.000000Z`), cuotas principales/alternativas compatibles con `MockOddsClient` y el matcher determinista 1:1, y reportes Gemini (`CLEAR`, `CAUTION`, `BLOCK`) aislados por liga.
  - **Trazabilidad:** Spec 07 §2.3, §4.3, §12 (Q3); Constitución §2, §4.
  - **Verificación:** Validación rápida Python (`json.loads` + parseo UTC + coincidencia de nombres y `tipoff_utc` en las 3 ligas) termina con código `0`.

- [x] **TASK-07.2 — Paquete aditivo `backend/web/` (`runtime.py`, `app.py`, `__init__.py`)**
  - **Archivos:** `backend/web/runtime.py`, `backend/web/app.py`, `backend/web/__init__.py`.
  - **Acción:** Implementar `MOCK_CLOCK_UTC`, `build_runtime_container(...)` (siembra SQLite idempotente + modelos cacheados inmutables por liga + mocks deterministas en `MOCK_MODE=true`; cableado real fail-closed sin fallback silencioso en `MOCK_MODE=false`) y `create_web_app(...)` (envolviendo `backend.api.create_app`, `mimetypes.add_type("text/javascript", ".mjs", strict=False)`, `GET /`, `StaticFiles` solo en `/assets`, middleware CSP + cabeceras de seguridad + `Cache-Control: no-store` en `MOCK_MODE=true`).
  - **Trazabilidad:** Spec 07 §4.3, §6 (`INV-UI-03`, `INV-UI-05`, `INV-UI-08`), §12 (Q2, Q3, Q5); ADR-0009.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/web` termina con código `0`.

- [x] **TASK-07.3 — 6 módulos ES puros en `frontend/js/`**
  - **Archivos:** `frontend/js/guards.mjs`, `frontend/js/formatters.mjs`, `frontend/js/api_client.mjs`, `frontend/js/calibration_svg.mjs`, `frontend/js/state.mjs`, `frontend/js/renderers.mjs`.
  - **Acción:** Implementar guardias anti-XSS/anti-engaño (`escapeHtml`, `sanitizeSafeVerdict`, `evaluateSafeReadiness`, `validateImageFile`, `assertRelativeApiPath`, `isValidIsoUtc`), formateadores seguros, cliente relativo de los 11 endpoints `/api/v1/...` (sin `PUT`/`PATCH`/`DELETE`), gráfica SVG inline de 10 bins + `ECE`, store inmutable con purga por liga y renderers HTML en español para las 4 vistas obligatorias (snapshot estrictamente solo lectura).
  - **Trazabilidad:** Spec 07 §4.1, §4.2, §5, §6 (`INV-UI-01`–`INV-UI-07`), §12 (Q1, Q6); ADR-0009.
  - **Verificación:** `node --check` sobre los 6 archivos `.mjs` termina con código `0`.

- [x] **TASK-07.4 — Interfaz HTML5, CSS3 y bootstrap DOM (`index.html`, `styles.css`, `app.mjs`)**
  - **Archivos:** `frontend/index.html`, `frontend/styles.css`, `frontend/js/app.mjs`.
  - **Acción:** Construir documento semántico en español con regiones ARIA para barra global (`MOCK_MODE`, Hard Caps, advertencias), tablero/Go-Live Gate (`NBA`/`Euroliga`/`NCAAB`), analizador de jornada/partido + botón manual Gemini (`multipart/form-data` PNG/JPEG/WEBP `<= 4 MiB`) e historial/snapshot inmutable/liquidación/métricas/calibración. Cero inline `<script>`, cero inline `style=`, cero CDN/fuentes externas.
  - **Trazabilidad:** Spec 07 §4.1, §5.1–§5.4, §6, §12 (Q1, Q5, Q6); ADR-0009.
  - **Verificación:** `node --check frontend/js/app.mjs` termina con código `0`.

- [x] **TASK-07.5 — Suite unitaria Node (`tests/frontend/*.test.mjs`) con cobertura ≥ 80 %**
  - **Archivos:** `tests/frontend/guards.test.mjs`, `tests/frontend/formatters.test.mjs`, `tests/frontend/api_client.test.mjs`, `tests/frontend/calibration_svg.test.mjs`, `tests/frontend/state_renderers.test.mjs`.
  - **Acción:** Implementar `T01–T05` y casos borde `E01–E16` (incluyendo escapado XSS, fail-safe de veredicto/gate, validación de imagen, rechazo de URLs externas, SVG vacío/parcial/poblado, aislamiento por liga y snapshot solo lectura).
  - **Trazabilidad:** Spec 07 §7, §8.1, §11, §12 (Q4).
  - **Verificación:** `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-include-all --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend` termina con código `0`.

- [x] **TASK-07.6 — Smoke E2E offline (`tests/test_web_e2e.py`) y guía local (`README.md`)**
  - **Archivos:** `tests/test_web_e2e.py`, `README.md`.
  - **Acción:** Implementar `T06–T08` (`E01–E03`, `E09`, `E13`, `E17–E20`) con `TestClient` en `MOCK_MODE=true` y red saliente bloqueada (permitiendo únicamente `socket.socketpair()` local en Windows vía `threading.local()`), probar path traversal (`/assets/../.env` → `404`), ausencia de secretos, idempotencia de siembra SQLite, `MOCK_MODE=false` fail-closed y escaneo estático de `backend/web/` y `frontend/`. Crear `README.md` con guía corta de arranque local `uvicorn` (`MOCK_MODE=true` y prerequisitos `MOCK_MODE=false`).
  - **Trazabilidad:** Spec 07 §7, §8.2, §9, §11.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_web_e2e.py -v` termina con código `0` y sin warnings.

- [x] **TASK-07.7 — Puerta DoD final (12 comandos), cierre en `ROADMAP.md` y commit de Spec 07**
  - **Archivos:** `specs/ROADMAP.md`, `tasks/07-frontend-ui-tasks.md` (solo si los 12 comandos pasan con código `0`).
  - **Acción:** Ejecutar los 12 comandos obligatorios de verificación (1 Node coverage + `pytest -v` + 9 coberturas con ramas incluyendo `backend/web >= 85` + `mypy --strict` sobre los 9 paquetes), actualizar `specs/ROADMAP.md` marcando `07-frontend-ui.md` como `[x] Completada`, hacer commit de Spec 07 y entregar el reporte final con salidas reales y `git log -9 --oneline`.
  - **Trazabilidad:** Constitución §1 DoD; Spec 07 §11; `specs/ROADMAP.md` §07.
  - **Verificación:** Los 12 comandos terminan con código `0`, sin warnings y cumpliendo todos los umbrales de cobertura y tipado.

---

## Kill Switch de ejecución
Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Specs 01, 02, 03, 03b, 04, 05, 06 o 07, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
