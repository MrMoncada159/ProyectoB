# SPEC 07 — Frontend UI, Resolución de Riesgo R3 y Composición Web Local (`frontend/`, `backend/web/`)

| Campo | Valor |
|---|---|
| ID | `07-frontend-ui` |
| Versión | `1.1.0` |
| Estado | 🟢 APROBADA (2026-12-21) |
| Fecha | 2026-12-21 |
| Constitución | §0 (Regla Suprema), §1 (Disciplina SDD / DoD), §2 (Aislamiento por liga y `as_of_utc`), §3 (Rol estricto y Fail-Safe de Gemini), §4 (Secretos, `MOCK_MODE`, Hard Cap, Snapshot inmutable y Go-Live Gate) |
| Dependencias | `06-paper-trading` (11 endpoints `/api/v1/...`, `create_app`, `AppContainer`, contratos de `backend/services` y `backend/api`) |
| ADR | `ADR-0009` (Aceptada — Resolución de Riesgo R3) |
| Paquetes objetivo | `frontend/` (HTML5 + CSS3 + ES Modules `.mjs`), `backend/web/` (paquete aditivo de composición FastAPI + runtime local) |

> **Regla SDD:** Spec aprobada. Ningún archivo de código o fixture en `frontend/`, `backend/web/` ni `tests/` se crea o edita hasta recibir `APROBADO PLAN 07` y `APROBADAS TASKS 07`.

---

## 1. Objetivo

Entregar la interfaz web auditable del Basketball Value Engine sobre los 11 endpoints reales de `backend/api/routes.py`, resolviendo el **Riesgo R3** del `ROADMAP.md` con una arquitectura mínima, sin bundler, 100 % offline en desarrollo (`MOCK_MODE=true`), verificable con tests unitarios de lógica UI (`node --test --experimental-test-coverage`) y un smoke E2E en Python (`TestClient` con `MOCK_MODE=true` y red externa bloqueada), además de un arranque local directo con `uvicorn` para abrir la aplicación en el navegador en `http://127.0.0.1:8000/`.

---

## 2. Alcance y resolución de Riesgo R3 (candidato a `ADR-0009`)

### 2.1 Auditoría real del entorno local (2026-12-21)

- **Node.js disponible:** `C:\Program Files\nodejs\node.exe` versión **`v26.13.1`**.
- **Test runner nativo verificado:** `node --help` expone `--test`, `--experimental-test-coverage`, `--test-coverage-lines=...`, `--test-coverage-branches=...`, `--test-coverage-functions=...`, `--test-coverage-include=...` y `--test-coverage-include-all`.
- **`npm.ps1` bloqueado por política del sistema:** `ExecutionPolicy` en PowerShell rechaza `C:\Program Files\nodejs\npm.ps1` (`PSSecurityException / UnauthorizedAccess`), por lo que cualquier stack basado en `npm install` + `node_modules` añadiría fricción operativa innecesaria en Windows.
- **MIME types en Python 3.12 (Windows):** `mimetypes.guess_type('app.js')` y `mimetypes.guess_type('app.mjs')` devuelven `('text/javascript', None)`; `mimetypes.guess_type('styles.css')` devuelve `('text/css', None)`. Se registrará defensivamente `mimetypes.add_type("text/javascript", ".mjs", strict=False)` en `backend/web/app.py`.
- **Dependencias Python existentes (suficientes):** `fastapi 0.168.4`, `starlette 1.11.2`, `uvicorn 0.58.0`, `python-multipart 0.0.37`, `pydantic 2.14.4`, `httpx2 2.18.1` (dev). **Cero dependencias nuevas** en `pyproject.toml`.

### 2.2 Decisión propuesta para Riesgo R3

Adoptar **HTML5 semántico + CSS3 vanilla + ES Modules JavaScript vanilla (`.mjs` en `frontend/js/`, cero `package.json`, cero `node_modules`, cero bundler y cero CDN)** servido directamente por un paquete aditivo fino **`backend/web/`** (`app.py`, `runtime.py`, `__init__.py`) que envuelve `backend.api.create_app(container)` sin editar ningún paquete cerrado de Specs 01–06 (`backend/{core_math,leagues,adapters,modeling,odds,gemini,services,api}`).

| Alternativa | Pros | Contras | Decisión |
|---|---|---|---|
| **HTML5 + CSS3 + JS ESM vanilla (`.mjs`) servido por `backend/web/`** | Cero dependencias nuevas, cero `npm`/bundler (inmune al bloqueo de `npm.ps1`), 100 % offline, CSP estricta trivial (`'self'`), testeable nativamente con `node v26` (`--test` + cobertura de líneas y ramas) | Mayor disciplina manual en renderers puros y escapado XSS (`escapeHtml`) | **Propuesta recomendada (`ADR-0009`)** |
| React / Vue + Vite + Vitest | Ecosistema amplio de componentes y estado | Exige `npm`, `node_modules`, build step y bundling; choca con `npm.ps1` bloqueado en PowerShell y complica el despliegue local con `uvicorn` | Descartada |
| Streamlit / HTMX | Menos JS manual | Streamlit duplica servidor fuera de FastAPI y complica control fino de CSP/multipart/tests offline; HTMX requiere plantillas Jinja2 acopladas al backend | Descartada |

### 2.3 Entregables incluidos en el alcance

1. **Frontend estático (`frontend/`):** `index.html`, `styles.css` y módulos ES puros en `frontend/js/` (`guards.mjs`, `formatters.mjs`, `api_client.mjs`, `calibration_svg.mjs`, `state.mjs`, `renderers.mjs`, `app.mjs`).
2. **Composición web y runtime local (`backend/web/`):** `app.py` (servicio estático + cabeceras CSP/seguridad + wrapper de `backend.api.create_app`), `runtime.py` (`build_runtime_container` para `MOCK_MODE=true` y `MOCK_MODE=false` fail-closed) e `__init__.py`.
3. **Fixtures deterministas para smoke/demo web (`tests/fixtures/web/`):** cuotas y partidos programados deterministas para `nba`, `euroleague` y `ncaab` alineados con `tests/fixtures/modeling/{league}/games.json` y con reloj fijo `MOCK_CLOCK_UTC = 2027-07-17T16:00:00.000000Z` cuando `MOCK_MODE=true`.
4. **Tests:**
   - Tests unitarios JS puros (`tests/frontend/*.test.mjs`) con `node --test --experimental-test-coverage` (`>= 80 %` líneas y ramas).
   - Smoke E2E offline en Python (`tests/test_web_e2e.py`) con `TestClient`, `MOCK_MODE=true` y red saliente bloqueada, más cobertura `>= 85 %` líneas y ramas en `backend/web/` y `mypy --strict` sobre los 9 paquetes.

---

## 3. No-Alcance (prohibido en esta spec)

- Llamar APIs externas (The Odds API, Gemini, API-Basketball, NBA API), fuentes web, CDNs, scripts remotos o telemetría desde el navegador.
- Recalcular probabilidades, cuotas justa, `EV%`, Kelly, `stake_pct`, veredictos (`APROBAR`/`REVISION_MANUAL`/`DESCARTAR`) o el Go-Live Gate (`EN_PRUEBAS`/`LISTA_PARA_OPERAR`) en JavaScript. La UI únicamente muestra y protege (fail-closed) lo emitido por el backend.
- Crear controles o rutas para editar o borrar snapshots de `paper_trading_signals` (`PUT`/`PATCH`/`DELETE` siguen ausentes).
- Incluir claves API, tokens, `SecretStr` o contenido de `.env` en `frontend/`, respuestas HTML, atributos `data-*`, `localStorage`, `sessionStorage` o logs del navegador.
- Modificar cualquier archivo en los paquetes cerrados de Specs 01–06 (`backend/core_math/`, `backend/leagues/`, `backend/adapters/`, `backend/modeling/`, `backend/odds/`, `backend/gemini/`, `backend/services/`, `backend/api/`) o debilitar `pyproject.toml`.

---

## 4. Arquitectura de módulos (`frontend/` y `backend/web/`)

### 4.1 Estructura de `frontend/`

| Archivo | Responsabilidad pura / DOM | Restricciones |
|---|---|---|
| `frontend/index.html` | Documento HTML5 semántico con regiones para las 4 vistas, contenedores ARIA (`aria-live="polite"`, `role="alert"`), carga de `/assets/styles.css` y `<script type="module" src="/assets/js/app.mjs">`. | Cero inline `<script>`, cero inline `style=`, cero CDN/fuentes externas. |
| `frontend/styles.css` | Sistema visual limpio y responsivo (modo oscuro/alto contraste legible, badges de veredicto, tabla de líneas con scroll horizontal, layout de escritorio y móvil). | Cero `@import url(...)` externos. |
| `frontend/js/guards.mjs` | `escapeHtml(value)`, `sanitizeSafeVerdict(rawVerdict)`, `evaluateSafeReadiness(gate)`, `validateImageFile(file)`, `assertRelativeApiPath(path)`, `isValidIsoUtc(value)`. | 100 % pura, cero DOM, cero red. |
| `frontend/js/formatters.mjs` | Formateo determinista de probabilidades (`%`), cuotas decimales, `EV%` con signo, `stake_pct` (`%` y unidades sobre `100`), líneas enteras/medias/cuartos (`-4.5`, `+4.25`, `220.0`), `clv_pct`, `Log-Loss`, `ECE`, timestamps UTC, `CircuitBreaker` legibles y metadatos de `gemini_json` / `features_json` / `raw_odds_json` (pretty-print seguro). | 100 % pura, maneja `null`/`NaN`/`Infinity` devolviendo `"—"`. |
| `frontend/js/api_client.mjs` | `createApiClient(fetchImpl)` con los 11 métodos exactos contra `/api/v1/...`, validación previa vía `assertRelativeApiPath`, envío JSON y `FormData` multipart, y parseo seguro de `ErrorResponse` (`{error_code, message}`). | Prohibido construir URLs absolutas o `PUT`/`PATCH`/`DELETE`. |
| `frontend/js/calibration_svg.mjs` | `renderCalibrationSvg(calibrationBins, ece)` que construye un `<svg>` inline determinista para la curva de calibración de `10` bins: diagonal de calibración perfecta `y = x`, puntos y polilínea sobre bins no vacíos (`count > 0`, `mean_predicted_prob`, `empirical_win_rate`), tamaño de muestra por bin, etiqueta `ECE` y estado vacío accesible cuando no hay datos. | 100 % pura, todo texto escapado con `escapeHtml`. |
| `frontend/js/state.mjs` | `createInitialState()` y `reduceState(state, action)` inmutable (`Object.freeze`). Al cambiar `activeLeagueId`, **limpia** obligatoriamente `leagueStatus`, `lastAnalysis`, `signals`, `selectedSignal`, `metrics`, `lastManualAudit` y advertencias locales de la liga previa para impedir contaminación visual entre ligas. | 100 % pura, cero estado mutable compartido entre ligas. |
| `frontend/js/renderers.mjs` | Renderers puros de cadena HTML para las 4 vistas obligatorias (barra de estado global, tablero/Go-Live Gate, analizador + panel Gemini manual, historial + snapshot inmutable + liquidación + métricas/calibración), más helper seguro `renderPrettyJson(rawJson)`. | Todo string externo (noticias, `summary`, `red_flags`, `warnings`, `blocking_reasons`, `reviewer_note`, nombres de equipos, `error.message`) pasa obligatoriamente por `escapeHtml`. |
| `frontend/js/app.mjs` | Bootstrap fino `initApp(doc, win, apiClient)` que conecta eventos DOM, carga inicial (`/system/status`, `/leagues`, `/leagues/{id}/status`, `/signals`, `/metrics`), subida multipart de imagen (`validateImageFile`), actualización tras liquidación o revisión de calibración, y banners de advertencia/error. | Cero cálculos matemáticos ni reglas de negocio propias. |

### 4.2 Contratos exactos de `frontend/js/guards.mjs`

- **`escapeHtml(value)`:** convierte `null`/`undefined` en `""`, y escapa `&`, `<`, `>`, `"` y `'` a entidades HTML (`&amp;`, `&lt;`, `&gt;`, `&quot;`, `&#39;`).
- **`sanitizeSafeVerdict(rawVerdict)`:**
  - Si `rawVerdict === "APROBAR"` → `{ verdict: "APROBAR", untrusted: false }`.
  - Si `rawVerdict === "DESCARTAR"` → `{ verdict: "DESCARTAR", untrusted: false }`.
  - Si `rawVerdict === "REVISION_MANUAL"` → `{ verdict: "REVISION_MANUAL", untrusted: false }`.
  - Cualquier otro valor (`undefined`, `null`, `"aprobar"`, `""`, string desconocido, objeto) → `{ verdict: "REVISION_MANUAL", untrusted: true }` (fail-safe: **nunca** `APROBAR`).
- **`evaluateSafeReadiness(gate)`:**
  - Devuelve `"LISTA_PARA_OPERAR"` **únicamente** si `gate` es un objeto válido, `gate.readiness_status === "LISTA_PARA_OPERAR"`, `gate.min_signals_met === true`, `gate.positive_clv_met === true`, `gate.beats_market_logloss_met === true` y `gate.calibration_reviewed === true`.
  - En cualquier otro caso (incluida discrepancia entre el string y cualquiera de los 4 booleanos) devuelve `"EN_PRUEBAS"` y añade una marca `inconsistent: true` visible en el panel del Go-Live Gate.
- **`validateImageFile(file)`:**
  - Si `file == null`, devuelve `{ ok: true, reason: null }`.
  - Exige `file.type` en `{"image/png", "image/jpeg", "image/webp"}` y `1 <= file.size <= 4_194_304` (`4 MiB`). Alineado con Spec 05 (`AllowedImageMimeType`, `MAX_IMAGE_BYTES = 4_194_304`).
- **`assertRelativeApiPath(path)`:**
  - Exige `typeof path === "string"`, que comience exactamente por `"/api/v1/"`, sin `"://"`, sin `".."`, sin `"\\"`, y sin espacios ni caracteres de control. Lanza `Error` en cualquier otro caso.

### 4.3 Composición web y runtime local (`backend/web/`)

- **`backend/web/app.py`:**
  - `create_web_app(container: AppContainer | None = None) -> FastAPI`:
    1. Si `container is None`, llama `build_runtime_container()`.
    2. Crea la app con `backend.api.create_app(container)` (reutiliza exactamente los 11 endpoints `/api/v1/...` y los manejadores de error sanitizados de Spec 06).
    3. Registra `mimetypes.add_type("text/javascript", ".mjs", strict=False)`.
    4. Sirve `GET /` → `FileResponse(frontend_dir / "index.html")` (con `include_in_schema=False`).
    5. Monta `StaticFiles(directory=frontend_dir)` en `/assets` (solo sirve archivos dentro de `frontend/`; jamás monta `.env`, `data/`, `configs/`, `backend/` ni la raíz del repositorio).
    6. Middleware HTTP que añade a **todas** las respuestas:
       - `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'`
       - `X-Content-Type-Options: nosniff`
       - `Referrer-Policy: no-referrer`
       - `X-Frame-Options: DENY`
       - En `GET /` y `/assets/*`: `Cache-Control: no-store` en `MOCK_MODE=true` (facilita desarrollo sin caché vieja en el navegador).
- **`backend/web/runtime.py`:**
  - `MOCK_CLOCK_UTC = datetime(2027, 7, 17, 16, 0, 0, tzinfo=timezone.utc)` (fecha alineada con las 3 ligas en los fixtures de modelado: última jornada final NBA `2027-03-02`, NCAAB `2027-04-03`, Euroliga `2027-07-15`, partidos programados disponibles y cero choques de reloj con `tipoff_utc`).
  - `build_runtime_container(env_settings: EnvSettings | None = None, *, db_path: Path | None = None, frontend_fixtures_dir: Path | None = None) -> AppContainer`:
    - Lee `EnvSettings.from_env()` si `env_settings is None` (sin exponer jamás secretos).
    - **Cuando `env_settings.mock_mode is True`:**
      - Crea/siembra SQLite de forma **idempotente** desde `tests/fixtures/modeling/{league}/games.json` y `box_scores.json` para `nba`, `euroleague` y `ncaab`.
      - Entrena y cachea en memoria (solo para el runtime `mock`, un dict aislado por `LeagueId`, inmutable) un `FittedProjectionModel` por liga usando `fit_projection_model` con corte causal `fit_cutoff = last_final.tipoff_utc + 5 h <= MOCK_CLOCK_UTC`.
      - Usa `tests/fixtures/web/` para partidos programados (`nba`, `euroleague`, `ncaab`) con `tipoff_utc > MOCK_CLOCK_UTC` y cuotas deterministas principales/alternativas en `MockOddsClient` + reportes `MockGeminiClient` (`CLEAR` / `CAUTION` / `BLOCK`), permitiendo probar **todos** los flujos (incluido `APROBAR`, `REVISION_MANUAL`, `DESCARTAR`, líneas alternativas, auditoría manual Gemini y liquidación) con costo \$0 y cero red externa.
      - Usa `clock_fn = lambda: MOCK_CLOCK_UTC`.
    - **Cuando `env_settings.mock_mode is False`:**
      - **Prohibido** cualquier fallback silencioso a fixtures mock o reloj congelado.
      - Cablea clientes reales (`ApiBasketballStatsAdapter` / `NbaStatsHttpAdapter`, `OddsApiClient`, `GeminiContextClient`) sobre `ResilientHttpClient` y `SQLiteCacheStore` compartido, `clock_fn = utc_now`, y `model_provider` fail-closed (si aún no existe modelo entrenado persistido para la liga, lanza `ModelUnavailableError` → HTTP `503` limpio sin tumbar la UI ni el servidor).
- **`backend/web/__init__.py`:** exporta únicamente `MOCK_CLOCK_UTC`, `build_runtime_container` y `create_web_app`.

> **Nota de arranque ASGI:** `backend/web/app.py` expone además `create_web_app` como fábrica estándar para `uvicorn backend.web.app:create_web_app --factory --host 127.0.0.1 --port 8000` (sin instanciar estado global al importar el módulo).

---

## 5. Vistas obligatorias y contrato exacto contra los 11 endpoints `/api/v1/...`

| # | Verbo y ruta real (`backend/api/routes.py`) | Payload / Query exacto (`backend/api/schemas.py`) | Respuesta real | Vista UI |
|---|---|---|---|---|
| 1 | `GET /api/v1/system/status` | — | `SystemStatusReport` (`mock_mode`, `server_time_utc`, `usage_date_utc`, `api_version`, `providers[]`, `warnings[]`) | Barra de estado global |
| 2 | `GET /api/v1/leagues` | — | `LeagueSummaryResponse[]` (`config`, `readiness_status`) | Selector de liga |
| 3 | `GET /api/v1/leagues/{league_id}/status` | Query: `as_of_utc` (ISO-8601 UTC) | `LeagueStatusResponse` (`league_id`, `config`, `go_live_gate`) | Tablero por liga + Go-Live Gate |
| 4 | `POST /api/v1/leagues/{league_id}/analyze/slate` | JSON: `as_of_utc`, `include_alternates`, `news_by_game_id`, `manual_override` | `SlateAnalysisResult` (`games_analyzed`, `total_signals`, `approved_signals`, `daily_exposure_used_fraction`, `game_results[]`, `warnings[]`) | Analizador de jornada |
| 5 | `POST /api/v1/leagues/{league_id}/analyze/game` | JSON: `game_id`, `as_of_utc`, `include_alternates`, `news_text`, `manual_override` | `GameAnalysisResult` (`game_id`, `model_version`, `critical_data_complete`, `signals[]`, `warnings[]`) | Analizador de partido |
| 6 | `POST /api/v1/leagues/{league_id}/gemini/manual-audit` | `multipart/form-data`: `game_id`, `home_team`, `away_team`, `tipoff_utc`, `as_of_utc`, `news_text`, `math_passed`, `manual_override`, `signal_id?`, `image?` | `ManualGeminiResponse` (`audit`: `ManualGeminiAuditRecord`) | Botón manual de Gemini |
| 7 | `GET /api/v1/leagues/{league_id}/signals` | Query: `as_of_utc`, `status?`, `verdict?`, `game_id?`, `limit` (`1..500`), `offset` (`>=0`) | `SignalsListResponse` (`league_id`, `as_of_utc`, `count`, `signals[]`) | Historial Paper Trading |
| 8 | `GET /api/v1/leagues/{league_id}/signals/{signal_id}` | — | `SignalRecord` (inmutable) | Visor de snapshot |
| 9 | `POST /api/v1/leagues/{league_id}/signals/{signal_id}/settle` | JSON: `home_score` (`0..300`), `away_score` (`0..300`), `settled_at_utc` | `SignalRecord` (liquidado) | Acción de liquidación |
| 10 | `GET /api/v1/leagues/{league_id}/metrics` | Query: `as_of_utc` | `LeagueMetricsReport` (KPIs, `calibration_bins[]`, `ece`, `go_live_gate`) | Métricas y calibración |
| 11 | `POST /api/v1/leagues/{league_id}/calibration-review` | JSON: `calibration_reviewed`, `reviewer_note` (`1..1000`), `reviewed_at_utc` | `CalibrationReviewRecord` | Registro de revisión |

### 5.1 Vista 1 — Barra de estado global (`GET /api/v1/system/status`)

- Siempre visible en la cabecera de la aplicación (`<header>`).
- **Banner `MOCK_MODE`:** si `mock_mode === true`, muestra un banner prominente ámbar con `MOCK_MODE ACTIVO — Datos deterministas de fixtures (sin APIs externas)`; si `mock_mode === false`, muestra `MODO REAL`.
- **Tarjetas de Hard Cap diario UTC:** una por cada entrada en `providers[]` (`odds_api`, `gemini_api`, `api_basketball`, `nba_api`), mostrando `used / limit`, `remaining`, barra de progreso accesible (`role="progressbar"`) y badge rojo `HARD CAP ALCANZADO` cuando `cap_reached === true`.
- **Banner de advertencias / caché *stale* / bloqueo de red:** agrega `systemStatus.warnings[]` más cualquier advertencia recibida en `warnings[]` de `/analyze/game`, `/analyze/slate`, `/gemini/manual-audit` o HTTP `429`/`502`/`503` (destacando explícitamente palabras clave como `stale`, `hard cap`, `cache`, `blocked`, `cap reached`). Botón **Actualizar estado**.

### 5.2 Vista 2 — Tablero por liga (`NBA`, `Euroliga`, `NCAAB`) y Go-Live Gate

- **Selector de liga aislado:** tres pestañas/botones (`NBA`, `Euroliga`, `NCAAB`) con badge del estado de graduación (`EN_PRUEBAS` o `LISTA_PARA_OPERAR` validado vía `evaluateSafeReadiness`).
- **Resumen de configuración real (`LeagueConfig`):** minutos reglamentarios (`48` / `40` / `40`), distribución y `df`, `max_sigma_spread`, `max_sigma_total`, `min_ev_pct`, `max_drawdown_fraction`, topes `kelly_fraction`, `max_stake_fraction` (`2.0 %`) y `max_daily_exposure_fraction` (`6.0 %`), y filtro de líneas alternativas (`alt_line_min_prob`, `alt_line_min_ev_pct`).
- **Panel del Go-Live Gate (4 condiciones exactas del backend):**
  1. Señales liquidadas: `settled_signals / min_signals_required` (`>= 200`) — `min_signals_met`.
  2. CLV medio: `mean_clv_pct` (`> 0 %`) — `positive_clv_met`.
  3. Log-Loss vs. mercado de-vigged: `model_log_loss` vs `market_log_loss` (`<`) — `beats_market_logloss_met`.
  4. Revisión humana de calibración: `calibration_reviewed`.
- Muestra la lista completa de `blocking_reasons[]` cuando la liga está en `EN_PRUEBAS`. Prohibido mostrar `LISTA_PARA_OPERAR` si falla cualquiera de los 4 booleanos o si `evaluateSafeReadiness` detecta inconsistencia.

### 5.3 Vista 3 — Analizador de partidos / jornada y botón manual de Gemini

- **Controles de análisis:** campo `as_of_utc` (prellenado con `server_time_utc`, editable en ISO-8601 UTC), checkbox `include_alternates` (líneas alternativas), `game_id`, `news_text` opcional, checkbox `manual_override` (con aviso explícito de que **jamás** convierte un descarte matemático en `APROBAR`), botón **Analizar partido** y botón **Analizar jornada completa** (`POST /analyze/slate`).
- **Tabla de líneas principales y alternativas:** separando visualmente `is_alternate = false` (*Principal*) vs `true` (*Alternativa*) con columnas exactas del `SignalRecord`:
  - Partido / `game_id`, Mercado (`spread`/`total`), Tipo (`Principal`/`Alternativa`), Selección y línea (`-4.5`, `+4.25`, `220.5`), Casa y cuota decimal, Probabilidad estimada (`model_prob`), Cuota justa (`fair_odds`), `EV%` (`ev_pct`), `stake_pct` efectivo (y `recommended_stake_pct` entre paréntesis cuando difiere), Cortacircuitos (`breakers[]`), Veredicto exacto (`sanitizeSafeVerdict`: `APROBAR` / `REVISION_MANUAL` / `DESCARTAR`) y botón **Inspeccionar** / **Auditar con Gemini**.
- **Panel / Botón manual de Gemini (`POST /gemini/manual-audit`):**
  - Formulario `multipart/form-data` con `game_id`, `home_team`, `away_team`, `tipoff_utc`, `as_of_utc`, `news_text`, `math_passed`, `manual_override`, `signal_id` opcional e `image` opcional (`accept="image/png,image/jpeg,image/webp"`).
  - Pre-validación cliente `validateImageFile` (`PNG`/`JPEG`/`WEBP`, `<= 4 MiB`); el backend sigue siendo la autoridad final (magic bytes en Spec 05).
  - Muestra el resultado `ManualGeminiAuditRecord` (`verdict`, `math_passed`, `manual_override`, `warnings_json`, `gemini_json` escapado en `<pre>`) dejando visible el mensaje: *"La auditoría manual se guarda en `manual_gemini_audits` y no modifica señales históricas ni rescata descartes matemáticos."* Si el backend devuelve HTTP `409` (`gemini_invocation_blocked`), muestra un alerta clara indicando que `math_passed=false` requiere marcar `manual_override` explícitamente.

### 5.4 Vista 4 — Historial de Paper Trading, Snapshot Inmutable, Liquidación y Calibración

- **Filtros de historial (`GET /signals`):** `as_of_utc`, `status` (`open` / `settled`), `verdict` (`APROBAR` / `REVISION_MANUAL` / `DESCARTAR`), `game_id`, `limit`/`offset` y botón **Actualizar historial**.
- **Tabla de señales:** columnas de auditoría (`signal_id`, `game_id`, mercado/selección/línea, `decimal_odds`, `ev_pct`, `stake_pct`, `verdict`, estado `Abierta`/`Liquidada`, `settlement_outcome`, `pnl_units`, `clv_pct`), con botones **Ver snapshot** y (solo si `settled_at_utc === null`) **Liquidar**. **Cero** botones de editar o borrar.
- **Visor de snapshot inmutable (`GET /signals/{signal_id}`):** panel/modal de **solo lectura** (cero `<input>`/`<textarea>`) con todos los campos constitucionales: `as_of_utc`, `usage_date_utc`, `tipoff_utc`, `league_id`, `game_id`, `odds_event_id`, `market`, `is_alternate`, `selection`, `line`, `bookmaker_key`, `decimal_odds`, `model_version`, `fair_odds`, `model_prob`, `market_fair_prob`, `ev_pct`, `recommended_stake_pct`, `stake_pct`, `breakers`, `verdict`, `closing_odds`, `closing_fair_odds`, `clv_pct`, `home_score`, `away_score`, `settlement_outcome`, `pnl_units`, `settled_at_utc`, y bloques `<pre>` escapados para `features_json`, `raw_odds_json` y `gemini_json`.
- **Acción de liquidación (`POST /signals/{signal_id}/settle`):** únicamente habilitada para señales con `settled_at_utc === null`; campos `home_score` (entero `0..300`), `away_score` (entero `0..300`, avisando que el baloncesto no permite empate) y `settled_at_utc` (UTC ISO-8601). Tras liquidar con éxito, refresca automáticamente tabla de señales, `/metrics` y `/status`.
- **Métricas aisladas por liga (`GET /metrics`):** tarjetas KPI (`total_signals`, `open_approved_signals`, `settled_approved_signals`, distribución `W / HW / P / HL / L`, `mean_clv_pct` + `clv_sample_size`, `yield_pct`, `total_pnl_units` / `total_staked_units`, `current_equity_units`, `peak_equity_units`, `current_drawdown_fraction`, `max_drawdown_fraction`, `daily_exposure_used_fraction`, `model_log_loss` vs `market_log_loss` + `log_loss_weight_sum`, `ece`).
- **Gráfica de calibración de 10 bins + ECE:** `<svg>` inline generado por `calibration_svg.mjs` sobre `calibration_bins[]`, acompañado de una tabla accesible con las cifras exactas de los `10` bins (`bin_lower`–`bin_upper`, `count`, `weight_sum`, `mean_predicted_prob`, `empirical_win_rate`, `abs_gap`).
- **Registro de revisión de calibración (`POST /calibration-review`):** formulario *append-only* con checkbox `calibration_reviewed`, `reviewer_note` obligatoria (`1..1000` caracteres) y `reviewed_at_utc` (prellenado con `as_of_utc`). Al guardar, refresca `/metrics` y `/status` para reflejar el nuevo estado del Go-Live Gate sin alterar nunca lógica en el cliente.

---

## 6. Reglas de seguridad, CSP e invariantes anti-engaño

| ID | Invariante obligatorio |
|---|---|
| `INV-UI-01` | Ninguna ruta o error de renderizado/parseo puede mostrar `APROBAR` si el backend no emitió estrictamente `"APROBAR"`; cualquier valor inválido o ausente degrada a `REVISION_MANUAL` (`sanitizeSafeVerdict`). |
| `INV-UI-02` | Ninguna liga puede mostrarse como `LISTA_PARA_OPERAR` sin que el backend devuelva `readiness_status === "LISTA_PARA_OPERAR"` **y** los 4 booleanos del Go-Live Gate en `true` (`evaluateSafeReadiness`). |
| `INV-UI-03` | Cero claves API (`GEMINI_API_KEY`, `ODDS_API_KEY`, `API_BASKETBALL_KEY`), tokens, `.env` o valores secretos en `frontend/`, HTML, CSS, JS ni respuestas de `/assets/*`. |
| `INV-UI-04` | Escapado anti-XSS (`escapeHtml`) aplicado a **todo** texto dinámico (noticias, `summary`, `red_flags`, `key_injuries`, `warnings`, `blocking_reasons`, `reviewer_note`, `features_json`, `raw_odds_json`, `gemini_json`, nombres de equipos y errores HTTP). Prohibido usar `innerHTML` con interpolación sin escapar o `eval` / `new Function`. |
| `INV-UI-05` | Toda petición `fetch` usa exclusivamente rutas relativas `/api/v1/...` validadas por `assertRelativeApiPath`; reforzado en el navegador por `Content-Security-Policy` con `connect-src 'self'` y `script-src 'self'`. |
| `INV-UI-06` | El visor de snapshot es 100 % solo lectura; `frontend/` y `api_client.mjs` no contienen ninguna llamada `PUT`, `PATCH` ni `DELETE`. |
| `INV-UI-07` | Aislamiento estricto entre ligas en estado UI: cambiar de `nba` a `euroleague` o `ncaab` purga inmediatamente análisis, historial, snapshot abierto y métricas de la liga anterior. |
| `INV-UI-08` | Cero archivos fuera de `frontend/` son servidos por `/assets`; solicitudes como `/assets/../.env` o `/../.env` jamás exponen archivos del repositorio. |

---

## 7. Casos borde obligatorios

| ID | Escenario | Comportamiento esperado |
|---|---|---|
| `E01` | `MOCK_MODE=true` en `/system/status` | Banner visible de `MOCK_MODE` activo desde el primer render. |
| `E02` | Proveedor con `cap_reached=true` (ej. `50/50` o `30/30`) | Badge rojo `HARD CAP ALCANZADO` y alerta global visible. |
| `E03` | Advertencias de caché *stale* o bloqueo en `/system/status` o `/analyze/*` | Banner de advertencia visible con texto escapado (`escapeHtml`). |
| `E04` | Respuesta de señal con `verdict` inválido/inesperado/nulo | `sanitizeSafeVerdict` muestra `REVISION_MANUAL` con marca de valor no confiable; nunca `APROBAR`. |
| `E05` | `GoLiveGateStatus` con `readiness_status="LISTA_PARA_OPERAR"` pero un booleano en `false` | `evaluateSafeReadiness` fuerza `EN_PRUEBAS` con aviso de inconsistencia. |
| `E06` | Carga de XSS `<script>alert(1)</script>` o `<img src=x onerror=alert(1)>` en `news_text`, `gemini_json`, `reviewer_note` o `warnings` | Renderizado como texto literal escapado (`&lt;script&gt;...`), cero ejecución/etiquetas inyectadas. |
| `E07` | Intento de llamar `https://api.the-odds-api.com/...`, `//evil.com/api/v1/x` o `/api/v1/../x` en `api_client.mjs` | `assertRelativeApiPath` lanza error antes de invocar `fetch`. |
| `E08` | Imagen inválida en Gemini manual (`image/gif`, `0` bytes o `4_194_305` bytes) | `validateImageFile` bloquea localmente antes de subir y muestra error claro; además el backend valida magic bytes. |
| `E09` | HTTP `409` en `/gemini/manual-audit` (`math_passed=false`, `manual_override=false`) | Muestra alerta legible explicando que se requiere `manual_override=true`, sin romper la UI. |
| `E10` | HTTP `429`/`502`/`503`/`500` con `ErrorResponse` | Banner de error sanitizado mostrando `error_code` y `message` escapados; cero caída de estado. |
| `E11` | `GET /signals/{id}` en el visor de snapshot | Cero `<input>`, `<textarea>`, botones editar o borrar; todos los campos constitucionales presentes. |
| `E12` | Señal ya liquidada (`settled_at_utc !== null`) | Botón **Liquidar** oculto/deshabilitado; en caso de intento concurrente HTTP `409`, mensaje limpio. |
| `E13` | `POST /settle` con empate (`100-100`) o `home_score` booleano/negativo | Error `422` mostrado limpiamente sin perder el estado de la tabla. |
| `E14` | `calibration_bins` con `0` señales o bins vacíos (`count=0`, `mean_predicted_prob=null`) | SVG renderiza estado vacío accesible + diagonal `y = x` sin `NaN` en coordenadas. |
| `E15` | Valores numéricos `null`, `NaN`, `Infinity` en `formatters.mjs` | Devuelve `"—"` de forma segura sin romper layout ni lanzar excepciones. |
| `E16` | Cambio de liga `nba` → `euroleague` | `state.mjs` borra señales, métricas, snapshot y análisis previo de NBA antes de pintar Euroliga. |
| `E17` | Path traversal `/assets/../.env` o `/assets/..%2f.env` | HTTP `404` (nunca `200` ni contenido de `.env`). |
| `E18` | `runtime.py` con `MOCK_MODE=false` y sin modelo persistido | No hace fallback a fixtures mock; `model_provider` lanza `ModelUnavailableError` → HTTP `503`. |
| `E19` | `runtime.py` con `MOCK_MODE=true` ejecutado dos veces sobre la misma BD SQLite | Siembra idempotente (no duplica partidos/box scores ni rompe el arranque). |
| `E20` | Escaneo estático de `frontend/` | Cero tokens de claves API, `.env`, `http://`/`https://` externos, `eval(`, `new Function`, `PUT`/`PATCH`/`DELETE`, `TODO`/`FIXME`, ni `inline script`. |

---

## 8. Escenarios verificables obligatorios

### 8.1 Suite JS nativa (`tests/frontend/*.test.mjs`, Node v26)

- **`T01` (`guards.test.mjs`):** `escapeHtml`, `sanitizeSafeVerdict` (`APROBAR`/`REVISION_MANUAL`/`DESCARTAR`/inválidos), `evaluateSafeReadiness` (4/4 verdaderos vs cada booleano faltante vs inconsistencia), `validateImageFile` (PNG/JPEG/WEBP, 0 bytes, `4 MiB`, `4 MiB + 1`, GIF) y `assertRelativeApiPath` (válidas vs externas/`..`).
- **`T02` (`formatters.test.mjs`):** probabilidades, cuotas, `EV%`, `stake_pct`, líneas medias/enteras/cuartos, `CLV`, `Log-Loss`, `ECE`, timestamps UTC, `CircuitBreaker` y manejo de `null`/`NaN`/`Infinity`.
- **`T03` (`api_client.test.mjs`):** los 11 métodos con `fetch` simulado verificando verbo exacto, ruta relativa `/api/v1/...`, serialización JSON/`FormData`, rechazo de URLs externas y parseo de `ErrorResponse` (`409`/`422`/`429`/`502`/`503`/`500`).
- **`T04` (`calibration_svg.test.mjs`):** SVG válido para 10 bins poblados, parcialmente vacíos y totalmente vacíos (sin `NaN`), diagonal `y = x`, etiqueta `ECE` y escapado.
- **`T05` (`state_renderers.test.mjs`):** aislamiento al cambiar de liga, banners de `MOCK_MODE`/Hard Cap/`stale`, tabla de líneas principales vs. alternativas, visor de snapshot estrictamente solo lectura, payload XSS escapado en las 4 vistas, e invariantes `INV-UI-01`–`INV-UI-06`.

### 8.2 Suite Python E2E offline (`tests/test_web_e2e.py`)

- **`T06` (Smoke E2E completo en `MOCK_MODE=true`, red externa bloqueada):**
  - Sirve `create_web_app(build_runtime_container(...))` con `TestClient` (bloqueando TCP/DNS salvo el *self-pipe* local `socket.socketpair()` de Windows).
  - Verifica `GET /` (`200`, CSP y headers de seguridad, carga de `/assets/styles.css` y todos los `/assets/js/*.mjs` con `Content-Type` `text/javascript`/`text/css`).
  - Verifica `GET /api/v1/system/status` (`mock_mode=True`, Hard Caps visibles, cero secretos), `GET /api/v1/leagues` (3 ligas en `EN_PRUEBAS`), `GET /api/v1/leagues/nba/status`, `POST /analyze/slate` (con `include_alternates=true`), `POST /analyze/game`, `POST /gemini/manual-audit` (multipart con PNG válido y con `math_passed=false, manual_override=false → 409`), `GET /signals`, `GET /signals/{id}`, `POST /signals/{id}/settle`, `GET /metrics` (10 bins), y `POST /calibration-review` (y verifica que sin 200 señales/CLV/Log-Loss la liga sigue en `EN_PRUEBAS`).
- **`T07` (Seguridad, path traversal e idempotencia + `MOCK_MODE=false` fail-closed):**
  - Verifica `/assets/../.env` → `404`, ausencia de secretos y valores de `.env` en `/` y todos los assets.
  - Verifica doble arranque de `build_runtime_container` en `MOCK_MODE=true` sobre la misma BD SQLite (idempotente).
  - Verifica `MOCK_MODE=false` sin fallback silencioso a mock (lanza `ModelUnavailableError` → `503`).
- **`T08` (Higiene estática de `frontend/` y `backend/web/`):**
  - Escaneo AST/texto sobre `backend/web/**/*.py` (cero `TODO`/`FIXME`/`NotImplementedError`/`except:`/`pass`/`os.environ`/`dotenv`).
  - Escaneo texto sobre `frontend/**/*` (cero claves, `.env`, URLs `http://`/`https://`, `eval(`, `new Function`, `<script>` inline, `PUT`/`PATCH`/`DELETE`, `TODO`/`FIXME`).

---

## 9. Guía corta de arranque local (`uvicorn`)

### 9.1 Modo desarrollo / demo offline (`MOCK_MODE=true`, costo \$0)

En PowerShell, desde la raíz del repositorio:

```powershell
$env:MOCK_MODE = "true"
.\.venv\Scripts\uvicorn.exe backend.web.app:create_web_app --factory --host 127.0.0.1 --port 8000
```

Abrir en el navegador: `http://127.0.0.1:8000/`

*(El runtime en `MOCK_MODE=true` siembra `data/engine.db` de forma idempotente desde `tests/fixtures/modeling/` y usa `tests/fixtures/web/` con `MOCK_CLOCK_UTC = 2027-07-17T16:00:00.000000Z`, sin consumir cuotas reales ni requerir claves API.)*

### 9.2 Modo real (`MOCK_MODE=false`, prerequisitos)

1. Configurar `.env` (ignorado por Git) con `MOCK_MODE=false`, `GEMINI_API_KEY`, `ODDS_API_KEY`, `API_BASKETBALL_KEY` y los límites diarios (`DAILY_ODDS_API_LIMIT`, `DAILY_GEMINI_API_LIMIT`, `DAILY_API_BASKETBALL_LIMIT`).
2. Contar con modelos entrenados persistidos por liga (mientras no existan, los endpoints de análisis responderán HTTP `503 model_unavailable` sin fallback silencioso a datos mock).
3. Ejecutar `.\.venv\Scripts\uvicorn.exe backend.web.app:create_web_app --factory --host 127.0.0.1 --port 8000`.

---

## 10. Dependencias y variables de entorno

- **Nuevas dependencias Python (`pyproject.toml`):** **ninguna**.
- **Nuevas dependencias Node (`package.json` / `npm`):** **ninguna** (usa `node.exe v26.13.1` stdlib `node:test` y `node:assert/strict`).
- **Variables de entorno existentes reutilizadas:** `MOCK_MODE`, `SQLITE_DB_PATH` (default `data/engine.db`), `DAILY_ODDS_API_LIMIT`, `DAILY_GEMINI_API_LIMIT`, `DAILY_API_BASKETBALL_LIMIT`, claves solo en backend (`.env`). Ninguna variable se añade a `.env.example` ni se envía a `frontend/`.

---

## 11. Criterios de aceptación (DoD de la Spec 07)

La Spec 07 solo podrá marcarse `[x] Completada` cuando **todos** los siguientes comandos terminen con código `0` y sin warnings:

1. **Tests + cobertura lógica UI (`>= 80 %` líneas y ramas en `frontend/js/`):**
   ```powershell
   node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-include-all --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend/*.test.mjs
   ```
   *(El archivo `app.mjs` se excluye del umbral unitario Node por ser bootstrap puro de eventos DOM y queda cubierto por el smoke E2E `T06` y las revisiones manuales en navegador.)*
2. **Suite completa `pytest` (incluye `tests/test_web_e2e.py` y las 166 pruebas existentes):** `.\.venv\Scripts\pytest.exe -v`
3. **Cobertura `backend/web` (`>= 85 %` líneas y ramas):** `.\.venv\Scripts\pytest.exe --cov=backend/web --cov-branch --cov-report=term-missing --cov-fail-under=85`
4. **Regresión de cobertura de los 8 paquetes backend cerrados:**
   - `backend/services >= 90`, `backend/api >= 90`, `backend/gemini >= 85`, `backend/odds >= 85`, `backend/modeling >= 90`, `backend/adapters >= 85`, `backend/leagues >= 90`, `backend/core_math >= 95`.
5. **Tipado estricto (9 paquetes):**
   ```powershell
   .\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api backend/web
   ```
6. **Cierre SDD:** `ADR-0009` registrado en `docs/ADR.md`, Riesgo R3 cerrado y `07-frontend-ui.md` marcado `[x] Completada` en `specs/ROADMAP.md`.

---

## 12. Decisiones ratificadas en aprobación (2026-12-21)

1. **Q1 (R3 / `ADR-0009` — Stack frontend) — Aprobado:** HTML5 + CSS3 + ES Modules vanilla (`.mjs`, cero `npm`, cero bundler, cero CDN) servido por FastAPI + tests nativos con `node v26` (`--test --experimental-test-coverage`).
2. **Q2 (Paquete aditivo `backend/web/`) — Aprobado:** crear `backend/web/` (`app.py`, `runtime.py`, `__init__.py`) envolviendo `backend.api.create_app` sin editar ninguno de los 8 paquetes cerrados de Specs 01–06.
3. **Q3 (Reloj y fixtures de demo `MOCK_MODE=true`) — Aprobado:** `MOCK_CLOCK_UTC = 2027-07-17T16:00:00.000000Z` y fixtures propios en `tests/fixtures/web/` (alineados con `tests/fixtures/modeling/{league}`) para las 3 ligas (incluyendo líneas alternativas y casos `CLEAR`/`CAUTION`/`BLOCK`).
4. **Q4 (Exclusión de `frontend/js/app.mjs` del umbral unitario Node) — Aprobado:** cobertura `>= 80 %` líneas/ramas/funciones sobre los 6 módulos puros (`guards.mjs`, `formatters.mjs`, `api_client.mjs`, `calibration_svg.mjs`, `state.mjs`, `renderers.mjs`); `app.mjs` (bootstrap DOM) cubierto vía smoke E2E `T06`.
5. **Q5 (Política `CSP`) — Aprobado:** `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'`.
6. **Q6 (Idioma de la interfaz) — Aprobado:** interfaz en **español**, preservando literalmente los enums exactos del backend (`EN_PRUEBAS`, `LISTA_PARA_OPERAR`, `APROBAR`, `REVISION_MANUAL`, `DESCARTAR`, `nba`/`euroleague`/`ncaab`, `spread`/`total`).
