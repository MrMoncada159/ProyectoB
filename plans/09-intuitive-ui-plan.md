# PLAN 09 — Interfaz Intuitiva con Divulgación Progresiva (`09-intuitive-ui`)

| Campo | Valor |
|---|---|
| ID | `09-intuitive-ui-plan` |
| Spec asociada | `specs/09-intuitive-ui.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0012` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-22) |
| Fecha | `2026-12-22` |
| Cobertura exigida | `≥ 80 %` líneas, ramas y funciones en Node v26 sobre los **7 módulos puros** de `frontend/js/` (excluyendo `app.mjs`); `≥ 85 %` líneas y ramas en `backend/web/`; regresión intacta de los 10 paquetes backend (`pipeline ≥ 90`, `web ≥ 85`, `services ≥ 90`, `api ≥ 90`, `gemini ≥ 85`, `odds ≥ 85`, `modeling ≥ 90`, `adapters ≥ 85`, `leagues ≥ 90`, `core_math ≥ 95`) y `mypy --strict` sobre los 10 paquetes |

> **Regla SDD:** Ningún archivo de código, HTML, CSS ni tests en `backend/`, `frontend/` o `tests/` se crea o edita hasta recibir `APROBADO PLAN 09` y `APROBADAS TASKS 09`.

---

## 1. Cero dependencias nuevas e inmutabilidad estricta

- **Cero cambios** en `pyproject.toml`, `.env.example`, `configs/leagues/*.yaml`, `backend/pipeline/` ni en ninguno de los 8 paquetes cerrados de Specs 01–06 (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`).
- En backend únicamente se edita `backend/web/app.py` (y re-export en `backend/web/__init__.py`) para añadir `GET /api/v1/leagues/{league_id}/games`, manteniendo **`len(py_files) == 3`** en `backend/web/`.
- En frontend se mantiene Vanilla HTML5 + CSS3 + ES Modules `.mjs` sin `npm`, bundler, CDN, fuentes externas, `style=` ni `<script>` inline.

---

## 2. Arquitectura exacta de cambios archivo por archivo

| Archivo | Cambios exactos |
|---|---|
| `backend/web/app.py` | Añadir modelos `STRICT` `ScheduledGameSummary` y `ScheduledGamesResponse`, y el endpoint aditivo de solo lectura `GET /api/v1/leagues/{league_id}/games` (query opcional `as_of_utc`, validación `require_league_config` → HTTP `404`, `parse_utc_iso` → HTTP `422`, filtro estricto `league_id` + `GameStatus.SCHEDULED` + `tipoff_utc >= cutoff`, orden `(tipoff_utc, game_id)`, 0 llamadas externas). |
| `backend/web/__init__.py` | Re-exportar `ScheduledGameSummary` y `ScheduledGamesResponse` en `__all__`. |
| `frontend/js/guards.mjs` | Añadir `PRACTICE_CURRENCIES = Object.freeze(["$", "€", "u"])`, `MAX_PRACTICE_BANKROLL = 1_000_000_000`, `parsePracticeBankroll(rawValue)`, `sanitizePracticeCurrency(rawCurrency)` (default `"$"`) y `sanitizeViewMode(rawMode)` (default `"simple"`). |
| `frontend/js/api_client.mjs` | Añadir método #12 `listScheduledGames(leagueId, asOfUtc)` → `GET /api/v1/leagues/{league_id}/games` usando `assertRelativeApiPath` y `encodeSegment`. |
| `frontend/js/state.mjs` | Añadir `UI_PREFS_STORAGE_KEY = "bve_ui_prefs_v1"`, campos `viewMode`, `practiceBankrollInput`, `practiceBankroll`, `practiceCurrency`, `scheduledGames`, `gamesById`, `selectedGameId`, helpers puros con almacenamiento inyectable `loadUiPreferences(storage)`, `saveUiPreferences(storage, prefs)` y `clearUiPreferences(storage)`, más setters (`setViewMode`, `setPracticeBankroll`, `setPracticeCurrency`, `setScheduledGames`, `setSelectedGameId`). `setActiveLeague` purga `analysis`, `signals`, `selectedSnapshot`, `lastError`, `scheduledGames`, `gamesById` y `selectedGameId`, preservando únicamente `viewMode`, `practiceBankrollInput`/`practiceBankroll` y `practiceCurrency`. |
| `frontend/js/explainers.mjs` | **Nuevo 7.º módulo puro JS** (`10` archivos en `frontend/`): `calculatePracticeStakeAmount`, `translateBetHuman`, `summarizeSignalReason`, `extractTechnicalDetails`, `renderSimpleSignalCards`, `renderGlossaryAccordion` y `renderGlobalStatusBanner` (escape XSS estricto con `escapeHtml`, cero `<input>`/`<textarea>`, `<details>` nativo para *"Más información / ¿Por qué?"* y *"Ver partidos descartados (N)"*, declaración honesta de `(μ, σ)` ausentes). |
| `frontend/js/renderers.mjs` | Mantener retrocompatibilidad total de las 5 funciones existentes (`renderSystemStatusBar`, `renderLeagueBoardAndGate`, `renderAnalysisPanel`, `renderImmutableSnapshot`, `renderMetricsAndCalibration`) aceptando `options = {}` opcional (p. ej. `gamesById` para mostrar nombres reales de equipos cuando existan), sin emitir `<input>` ni `<textarea>`. |
| `frontend/index.html` | Barra de estado global persistente en ambas vistas; tabs accesibles `role="tablist"` (**Modo Simple** por defecto / **Panel Avanzado**); **Modo Simple** con flujo guiado en 2 pasos (liga + banca de práctica + selector `$`/`€`/`u` + botón `"Limpiar"` + aviso `EN_PRUEBAS` / práctica; `<select>` de partidos programados + `"Analizar jornada completa"` + `"Analizar partido seleccionado"` + `<details>` opciones adicionales); **Panel Avanzado** preservando íntegramente todos los formularios/tablas/SVG de Spec 07 + sección de glosario desplegable. |
| `frontend/styles.css` | Diseño responsivo mobile-first (`<= 640px`, `641–1024px`, `> 1024px`), estilos de tabs accesibles, barra compacta de alertas, tarjetas de veredicto (`APROBAR`/`REVISION_MANUAL`/`DESCARTAR`), acordeones `<details>/<summary>`, targets táctiles `>= 44px`, `:focus-visible`, cero `style=` inline, cero `@import`/`http(s)://`. |
| `frontend/js/app.mjs` | Carga y persistencia segura de preferencias en `localStorage` (`loadUiPreferences`/`saveUiPreferences`/`clearUiPreferences`), navegación por teclado en tabs (`ArrowLeft`/`ArrowRight`/`Home`/`End`), carga de `listScheduledGames` al iniciar y al cambiar de liga, cableado de banca/moneda/botón `"Limpiar"`, y acciones rápidas *"Ver snapshot completo"* / *"Auditar con Gemini"* cambiando a Panel Avanzado y enfocando el panel correspondiente. |
| `tests/frontend/explainers.test.mjs` | **Nuevo archivo de tests Node v26** cubriendo `T01–T05` y casos borde `E01–E16`, `E18`. |
| `tests/frontend/guards.test.mjs` | Ampliar pruebas para `parsePracticeBankroll`, `sanitizePracticeCurrency` y `sanitizeViewMode`. |
| `tests/frontend/api_client.test.mjs` | Ampliar pruebas para `listScheduledGames(leagueId, asOfUtc)`. |
| `tests/frontend/state_renderers.test.mjs` | Ampliar pruebas para `loadUiPreferences`/`saveUiPreferences`/`clearUiPreferences` (`localStorage` bloqueado/corrupto), aislamiento en `setActiveLeague` preservando preferencias UI, y `gamesById` opcional en `renderAnalysisPanel`. |
| `tests/test_web_e2e.py` | Añadir `T07` (`GET /api/v1/leagues/{league_id}/games` en mock, live vacío, HTTP `404` y HTTP `422`), verificar vía Node los renderers nuevos (`renderSimpleSignalCards`, `renderGlobalStatusBanner`, `renderGlossaryAccordion`) con JSON real del backend (`T06`), y actualizar `assert len(fe_files) == 10` (`Q2`). |

---

## 3. Trampas técnicas y mitigaciones exactas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| `assert len(py_files) == 3` en `tests/test_web_e2e.py:372` | Añadir un archivo Python nuevo en `backend/web/` rompería el chequeo de higiene | Colocar `ScheduledGameSummary`, `ScheduledGamesResponse` y `GET /games` directamente en `backend/web/app.py`. |
| `assert len(fe_files) == 9` en `tests/test_web_e2e.py:398` | Falla al crear `frontend/js/explainers.mjs` | Actualizar a `assert len(fe_files) == 10` en `TASK-09.6` (ratificado en `Q2`). |
| `tests/test_web_e2e.py:302-303` exige cero `<input>`/`<textarea>` en renderers | Introducir el campo de banca de práctica dentro de un renderer JS rompería E2E | Mantener banca de práctica, moneda `$`/`€`/`u`, botón `"Limpiar"` y `<select>` de partidos directamente en `frontend/index.html`. |
| CSP estricta `'self'` e higiene estática (`T08`) | Cualquier `style=`, `<script>` inline, `@import`, `http://`/`https://` o `PUT|PATCH|DELETE` rompe el test | Todo estilo en `frontend/styles.css`, acordeones nativos `<details>/<summary>`, rutas relativas `/api/v1/...`. |
| `localStorage` bloqueado o corrupto (`E18`) | Navegación privada o JSON roto podrían tumbar `app.mjs` al arrancar | Envolver lectura/escritura/borrado en `try/catch` dentro de helpers puros con `storage` inyectable y sanitizar cada clave al cargar. |
| `verdict != "APROBAR"` con `recommended_stake_pct > 0` (`E03–E05`) | Un principiante podría creer que debe apostar en `REVISION_MANUAL` o `DESCARTAR` | `calculatePracticeStakeAmount` fuerza `effectivePct = 0` y `amount = null`/`0` salvo que `sanitizeSafeVerdict(verdict).verdict === "APROBAR"`. |
| Cuartos de línea (`.25`/`.75`) y `line = -0.0` (`E06–E08`) | Mensajes ambiguos o signo `"-0.0"` | Normalizar `-0` a `0` y calcular las dos medias apuestas exactas (`línea - 0.25` y `línea + 0.25`). |
| Cambio de liga con partidos ya cargados (`E12`) | Mostrar nombres de equipos o señales de NBA tras cambiar a Euroliga | Purgar `scheduledGames`, `gamesById`, `selectedGameId`, `analysis`, `signals`, `selectedSnapshot` y `lastError` en `setActiveLeague`. |
| `as_of_utc` opcional vs. inválido en `GET /games` (`E17`) | Aceptar timestamps naive o salir a red | Sin query param usa `validate_as_of_utc(container.clock_fn())`; con query param valida `parse_utc_iso` (HTTP `422` si falla); solo lee `container.games_provider`. |

---

## 4. Estrategia de pruebas (`T01–T07`, `E01–E18`)

- **`T01` (Node v26):** `parsePracticeBankroll`, `sanitizePracticeCurrency`, `calculatePracticeStakeAmount` (`E01–E05`).
- **`T02` (Node v26):** `translateBetHuman` en los 12 casos de `spread` y `total` (`.5`, `.0`, `0.0`, `.25`, `.75`), `is_alternate` y nombres reales (`E06–E09`).
- **`T03` (Node v26):** `summarizeSignalReason` cubriendo las 10 ramas de prioridad.
- **`T04` (Node v26):** `extractTechnicalDetails`, `renderSimpleSignalCards` (`<details>` *"Más información / ¿Por qué?"* + *"Ver partidos descartados (N)"*) y `renderGlossaryAccordion` (`E10–E11`, `E16`, cero `<input>`/`<textarea>`, `hasProjectionParams: false`).
- **`T05` (Node v26):** `renderGlobalStatusBanner`, `state.mjs` (`viewMode`, `localStorage` bloqueado/corrupto `E18`, aislamiento al cambiar de liga `E12`, `MOCK_MODE` `E13`, `cap_reached` `E14`, gate inconsistente `E15`).
- **`T06` (`pytest` E2E offline):** `tests/test_web_e2e.py` validando `CSP 'self'`, cero secretos, higiene estática (`len(py_files) == 3`, `len(fe_files) == 10`) y renderizado Node con JSON real del backend sobre `renderSimpleSignalCards`, `renderGlobalStatusBanner` y `renderGlossaryAccordion`.
- **`T07` (`pytest` E2E offline):** `GET /api/v1/leagues/{league_id}/games` en `MOCK_MODE=true` (orden `(tipoff_utc, game_id)` con nombres reales), en `MOCK_MODE=false` vacío (`games: []`, cero red), HTTP `404` liga inexistente y HTTP `422` `as_of_utc` naive/inválido (`E17`).

---

## 5. Comandos obligatorios de verificación (DoD Spec 09 — 13 verificaciones)

1. `node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-include-all --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend`
2. `.\.venv\Scripts\pytest.exe -v --cov=backend/pipeline --cov=backend/web --cov=backend/services --cov=backend/api --cov=backend/gemini --cov=backend/odds --cov=backend/modeling --cov=backend/adapters --cov=backend/leagues --cov=backend/core_math --cov-branch --cov-report=term-missing`
3–12. Validación individual de los 10 umbrales con `.\.venv\Scripts\coverage.exe report --include="backend/<pkg>/*" --fail-under=<min>` (`pipeline ≥ 90`, `web ≥ 85`, `services ≥ 90`, `api ≥ 90`, `gemini ≥ 85`, `odds ≥ 85`, `modeling ≥ 90`, `adapters ≥ 85`, `leagues ≥ 90`, `core_math ≥ 95`).
13. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api backend/web backend/pipeline`
