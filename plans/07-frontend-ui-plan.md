# PLAN 07 — Frontend UI, Resolución de Riesgo R3 y Composición Web Local (`frontend/`, `backend/web/`)

| Campo | Valor |
|---|---|
| ID | `07-frontend-ui-plan` |
| Spec asociada | `specs/07-frontend-ui.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0009` (Aceptada — Riesgo R3 resuelto) |
| Estado | 🟢 APROBADO (2026-12-21) |
| Fecha | 2026-12-21 |
| Cobertura exigida | ≥ 80 % líneas, ramas **y** funciones en los 6 módulos puros de `frontend/js/` (Node v26); ≥ 85 % líneas y ramas en `backend/web/`; regresión intacta de los 8 paquetes backend (`services ≥ 90`, `api ≥ 90`, `gemini ≥ 85`, `odds ≥ 85`, `modeling ≥ 90`, `adapters ≥ 85`, `leagues ≥ 90`, `core_math ≥ 95`) |

> **Regla SDD:** Ningún archivo en `backend/web/`, `frontend/`, `tests/fixtures/web/`, `tests/frontend/`, `tests/test_web_e2e.py` ni `README.md` se crea o edita hasta recibir `APROBADO PLAN 07` y `APROBADAS TASKS 07`.

---

## 1. Entorno, cero dependencias nuevas y reutilización

1. **Cero cambios en `pyproject.toml`, `.env.example` y `configs/leagues/*.yaml`:**
   - Python ya cuenta con `fastapi 0.168.4`, `starlette 1.11.2`, `uvicorn 0.58.0`, `python-multipart 0.0.37`, `pydantic 2.14.4` y `httpx2 2.18.1` (dev).
   - Node `C:\Program Files\nodejs\node.exe v26.13.1` aporta `node:test`, `node:assert/strict` y `--experimental-test-coverage` sin `npm` (evitando el bloqueo de `npm.ps1` por `ExecutionPolicy`).
2. **Inmutabilidad de Specs 01–06:**
   - No se modifica ningún archivo dentro de `backend/core_math/`, `backend/leagues/`, `backend/adapters/`, `backend/modeling/`, `backend/odds/`, `backend/gemini/`, `backend/services/` ni `backend/api/`.
   - `backend/web/` únicamente envuelve `backend.api.create_app(container)` y construye el `AppContainer` local para `uvicorn`.

---

## 2. Arquitectura modular (`tests/fixtures/web/`, `backend/web/`, `frontend/`, `tests/`, `README.md`)

| Archivo | Responsabilidad exacta |
|---|---|
| `tests/fixtures/web/nba/{scheduled_games,odds,alternate_odds,gemini_reports}.json` | Fixtures deterministas NBA alineados con `tests/fixtures/modeling/nba/games.json` y `MOCK_CLOCK_UTC = 2027-07-17T16:00:00.000000Z` (con partidos `tipoff_utc > MOCK_CLOCK_UTC`, cuotas principales + alternativas y casos Gemini `CLEAR`/`CAUTION`/`BLOCK`). |
| `tests/fixtures/web/euroleague/{scheduled_games,odds,alternate_odds,gemini_reports}.json` | Fixtures deterministas Euroliga aislados (40 min). |
| `tests/fixtures/web/ncaab/{scheduled_games,odds,alternate_odds,gemini_reports}.json` | Fixtures deterministas NCAAB aislados (40 min). |
| `backend/web/runtime.py` | `MOCK_CLOCK_UTC`, `build_runtime_container(...)` (siembra SQLite idempotente desde `tests/fixtures/modeling/{league}` + entrenamiento/caché inmutable por liga + proveedores mock deterministas cuando `MOCK_MODE=true`; cableado real fail-closed sin fallback a mock ni reloj congelado cuando `MOCK_MODE=false`). |
| `backend/web/app.py` | `create_web_app(container: AppContainer | None = None) -> FastAPI` (registro defensivo `.mjs -> text/javascript`, `backend.api.create_app(container)`, `GET /` → `frontend/index.html`, `StaticFiles` montado exclusivamente en `/assets`, middleware CSP + cabeceras de seguridad + `Cache-Control: no-store` en `MOCK_MODE=true`). |
| `backend/web/__init__.py` | Re-exportación explícita de `MOCK_CLOCK_UTC`, `build_runtime_container` y `create_web_app`. |
| `frontend/js/guards.mjs` | Módulo puro: `escapeHtml`, `sanitizeSafeVerdict`, `evaluateSafeReadiness`, `validateImageFile`, `assertRelativeApiPath`, `isValidIsoUtc`. |
| `frontend/js/formatters.mjs` | Módulo puro: probabilidades, cuotas decimales, `EV%`, `stake_pct`, líneas medias/enteras/cuartos, `CLV`, `Log-Loss`, `ECE`, timestamps UTC, etiquetas de `CircuitBreaker` y pretty-print seguro de JSON (`null`/`NaN`/`Infinity` → `"—"`). |
| `frontend/js/api_client.mjs` | Módulo puro: `createApiClient(fetchImpl)` cubriendo los 11 endpoints `/api/v1/...` (JSON + `FormData` multipart, validación previa con `assertRelativeApiPath`, parseo seguro de `ErrorResponse`, cero `PUT`/`PATCH`/`DELETE`). |
| `frontend/js/calibration_svg.mjs` | Módulo puro: `renderCalibrationSvg(calibrationBins, ece)` generando `<svg>` inline determinista (diagonal `y = x`, 10 bins, etiqueta `ECE`, estado vacío accesible sin `NaN`). |
| `frontend/js/state.mjs` | Módulo puro: `createInitialState()` y `reduceState(state, action)` inmutable (`Object.freeze`) con purga estricta al cambiar `activeLeagueId`. |
| `frontend/js/renderers.mjs` | Módulo puro: renderers HTML escapados para las 4 vistas obligatorias (barra global + banners, tablero/Go-Live Gate, analizador + panel Gemini manual, historial + snapshot solo lectura + liquidación + KPIs + calibración). |
| `frontend/index.html` | Documento HTML5 semántico en español con regiones ARIA, cero inline `<script>`, cero inline `style=`, cero CDN/fuentes externas. |
| `frontend/styles.css` | CSS3 responsivo de alto contraste sin `@import url(...)` externos. |
| `frontend/js/app.mjs` | Bootstrap fino `initApp(doc, win, apiClient)` conectando eventos DOM, formularios, subida multipart, recargas y manejo limpio de errores. |
| `tests/frontend/guards.test.mjs` | Escenario `T01` (`E04`, `E05`, `E07`, `E08`). |
| `tests/frontend/formatters.test.mjs` | Escenario `T02` (`E15`). |
| `tests/frontend/api_client.test.mjs` | Escenario `T03` (`E07`, `E09`, `E10`). |
| `tests/frontend/calibration_svg.test.mjs` | Escenario `T04` (`E14`). |
| `tests/frontend/state_renderers.test.mjs` | Escenario `T05` (`E01–E06`, `E11–E12`, `E16`, `INV-UI-01`–`INV-UI-07`). |
| `tests/test_web_e2e.py` | Escenarios `T06–T08` (`E01–E03`, `E09`, `E13`, `E17–E20`) con `TestClient` en `MOCK_MODE=true` y red saliente bloqueada. |
| `README.md` | Guía corta de arranque local (`uvicorn` en `MOCK_MODE=true`, prerequisitos de `MOCK_MODE=false`, comandos de verificación DoD y arquitectura SDD). |

---

## 3. Reglas exactas de detalle y trampas técnicas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| Globbing de `node --test` en PowerShell 5.1 | `tests/frontend/*.test.mjs` puede no expandirse como en Bash | Pasar el directorio `tests/frontend` a `node --test` (Node v26 descubre `*.test.mjs` recursivamente) y entrecomillar los globs `--test-coverage-include="frontend/js/*.mjs"` / `--test-coverage-exclude="frontend/js/app.mjs"`. |
| MIME type de `.mjs` en Windows | Un registro corrupto en Windows serviría `.mjs` como `text/plain` bloqueando ES Modules | Llamar defensivamente `mimetypes.add_type("text/javascript", ".mjs", strict=False)` en `backend/web/app.py` y verificar `Content-Type` en `T06`. |
| `socket.socketpair()` de `TestClient` en Windows | Bloquear todo `socket.socket.connect` rompe el *self-pipe* interno de `ProactorEventLoop` | Reutilizar el patrón ya verificado en `tests/test_api.py`: permitir `connect` a `127.0.0.1`/`::1` únicamente mientras una bandera `threading.local()` esté activa dentro de `socket.socketpair()`, manteniendo bloqueado cualquier otro `connect`, `connect_ex`, `create_connection` o `getaddrinfo`. |
| Path traversal en `StaticFiles` | Peticiones `/assets/../.env` o `/assets/..%2f.env` podrían filtrar secretos | Montar únicamente `frontend/` en `/assets` (nunca la raíz del repo) y probar explícitamente ambos payloads en `T07` (`404` garantizado). |
| XSS en noticias, `gemini_json`, `warnings` o `reviewer_note` | Inyección de `<script>` o atributos `onerror` al renderizar strings | Prohibir interpolar valores sin `escapeHtml(...)` en `renderers.mjs` y `calibration_svg.mjs`; reforzar con `Content-Security-Policy` `script-src 'self'` y test `E06`. |
| Anti-engaño en veredicto y Go-Live Gate | Mostrar `APROBAR` o `LISTA_PARA_OPERAR` ante datos corruptos/incompletos | Pasar todo veredicto por `sanitizeSafeVerdict` (fail-safe `REVISION_MANUAL`) y todo gate por `evaluateSafeReadiness` (exige string + 4 booleanos en `true`, si no `EN_PRUEBAS` con marca `inconsistent`). |
| Siembra idempotente y reloj en `MOCK_MODE=true` | Dos arranques sobre `data/engine.db` duplican registros o fallan por `fit_as_of_utc > as_of_utc` | `MOCK_CLOCK_UTC = 2027-07-17T16:00:00.000000Z` queda después de los `last_final + 5 h` de las 3 ligas; los partidos de `tests/fixtures/web/` tienen `tipoff_utc > MOCK_CLOCK_UTC` y la siembra verifica/hace upsert idempotente. |
| `MOCK_MODE=false` fail-closed | Riesgo de caer silenciosamente a fixtures mock si falta modelo o clave | En `runtime.py`, la rama `not env_settings.mock_mode` nunca importa ni lee `tests/fixtures/`; `model_provider` lanza `ModelUnavailableError` → HTTP `503`, `clock_fn = utc_now`, y los adaptadores HTTP reales respetan Hard Caps y `SecretRedactor`. |
| Cero inline `style=` / `script=` | Choca con la CSP estricta | Toda clase visual vive en `frontend/styles.css` y todo SVG en `calibration_svg.mjs` usa atributos SVG geométricos (`x`, `y`, `width`, `height`, `cx`, `cy`, `r`, `d`, `class`), cero `style="..."`. |
| `tests/fixtures/web/` + `MockOddsClient` | Verificar alineación entre `game_id` / nombres / `tipoff_utc` del matcher determinista | Usar exactamente los mismos `home_team_name`, `away_team_name` y `tipoff_utc` en `scheduled_games.json` y `odds.json`/`alternate_odds.json` para las 3 ligas, garantizando emparejamiento 1:1 sin ambigüedad. |

---

## 4. Estrategia de pruebas (`tests/frontend/`, `tests/test_web_e2e.py`)

- **Tests Node nativos (`T01–T05`):** ejecutan 100 % en memoria con `node:test` y `node:assert/strict` (cero red, cero DOM real requerido):
  - `T01` (`guards.test.mjs`): `escapeHtml`, `sanitizeSafeVerdict`, `evaluateSafeReadiness`, `validateImageFile`, `assertRelativeApiPath`, `isValidIsoUtc`.
  - `T02` (`formatters.test.mjs`): todos los formateadores y casos `null`/`NaN`/`Infinity`.
  - `T03` (`api_client.test.mjs`): los 11 endpoints `/api/v1/...`, JSON/`FormData`, rechazo de URLs externas y errores `409`/`422`/`429`/`502`/`503`/`500`.
  - `T04` (`calibration_svg.test.mjs`): 10 bins poblados, mixtos y vacíos (sin `NaN`), diagonal `y = x`, `ECE`, escapado.
  - `T05` (`state_renderers.test.mjs`): aislamiento entre ligas, banners `MOCK_MODE`/Hard Cap/`stale`, líneas principales vs. alternativas, visor de snapshot solo lectura, escapado XSS en las 4 vistas.
- **Suite Python E2E offline (`T06–T08`, `tests/test_web_e2e.py`):**
  - `T06`: smoke E2E completo en `MOCK_MODE=true` con `TestClient` y red externa bloqueada, recorriendo `GET /`, `/assets/styles.css`, los 7 `/assets/js/*.mjs`, y los **11 endpoints `/api/v1/...`** (incluyendo `multipart/form-data` PNG válido y guardia `409`).
  - `T07`: path traversal (`/assets/../.env`, `/assets/..%2f.env` → `404`), ausencia de secretos en HTML/assets, doble arranque idempotente en `MOCK_MODE=true` y `MOCK_MODE=false` fail-closed (`503 model_unavailable`).
  - `T08`: escaneo estático AST/texto en `backend/web/**/*.py` y escaneo texto en `frontend/**/*`.

---

## 5. Comandos obligatorios de verificación (DoD Spec 07 — 12 comandos)

```powershell
# 1. Tests y cobertura JS (>= 80% líneas, ramas y funciones sobre los 6 módulos puros)
node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-include-all --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend

# 2. Suite completa pytest (166 existentes + tests/test_web_e2e.py)
.\.venv\Scripts\pytest.exe -v

# 3–11. Cobertura con ramas sobre los 9 paquetes backend
.\.venv\Scripts\pytest.exe --cov=backend/web --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/services --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/api --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/gemini --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/odds --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95

# 12. Tipado estricto sobre los 9 paquetes backend
.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api backend/web
```

La Spec 07 solo pasará a `[x] Completada` en `specs/ROADMAP.md` cuando los 12 comandos terminen con código `0`, sin warnings y con sus salidas reales reportadas.

---

## 6. Guía corta de arranque local (`README.md`)

`README.md` documentará:
- Arranque offline (`MOCK_MODE=true`, costo \$0) en PowerShell:
  ```powershell
  $env:MOCK_MODE = "true"
  .\.venv\Scripts\uvicorn.exe backend.web.app:create_web_app --factory --host 127.0.0.1 --port 8000
  ```
  URL: `http://127.0.0.1:8000/`
- Prerequisitos de modo real (`MOCK_MODE=false` en `.env`, claves API, límites diarios y modelos persistidos por liga).
- Comandos rápidos de test (`node --test ...`, `pytest`, `mypy --strict`) y mapa corto de paquetes SDD.

---

## 7. Kill Switch

Si cualquier test (Node o Python) falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Specs 01–07, se **DETIENE** la ejecución de inmediato y se solicita aprobación al usuario antes de continuar.
