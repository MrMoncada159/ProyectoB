# ROADMAP — Basketball Value Engine (SDD)

> Fuente de verdad del avance. Regido por `constitution.md`. **Una sola spec activa a la vez.**
> Estados: `[ ] Pendiente` · `[~] En curso` · `[x] Completada` (solo con el DoD de la Constitución §1 cumplido y evidencia de comandos reales).

## Reglas globales de bloqueo (aplican a todas las specs)

1. **Puertas de aprobación:** Spec → Plan → Tasks → Implementación + Tests. Cada paso exige la frase explícita del usuario: `APROBADA SPEC 0X`, `APROBADO PLAN 0X`, `APROBADAS TASKS 0X`.
2. **Secuencialidad:** la spec N+1 no se abre mientras la spec N no esté `[x] Completada`.
3. **DoD común:** `pytest` 100 % verde sin warnings críticos · cobertura mínima de la tabla · `mypy --strict` sin errores sobre el código de la spec · contratos Pydantic v2 · resumen de verificación con comandos y salidas reales.
4. **Kill switch universal:** si un test falla dos iteraciones seguidas por la misma causa, o arreglarlo exige cambiar un contrato, se DETIENE el trabajo y se pide al usuario enmendar la spec. Prohibido debilitar, comentar o modificar tests.
5. **Higiene:** cero `TODO`, `FIXME`, `pass` de relleno, `NotImplementedError`, `except: pass`, y cero datos simulados ocultos con `MOCK_MODE=false`.
6. **Costo $0 en tests:** la suite corre con `MOCK_MODE=true` y sockets bloqueados; un test que toca red real es un fallo.

## Resumen

| # | Spec | Estado | Depende de | Cobertura mínima |
|---|---|---|---|---|
| 01 | `01-core-math.md` | [x] Completada | — | ≥ 95 % líneas **y** ramas (`backend/core_math/`) |
| 02 | `02-league-schemas.md` | [x] Completada | 01 | ≥ 90 % |
| 03 | `03-stats-adapters.md` | [x] Completada | 02 | ≥ 85 % |
| 03b | `03b-projection-model.md` | [x] Completada | 01, 02, 03 | ≥ 90 % |
| 04 | `04-odds-client.md` | [x] Completada | 01, 02, 03 | ≥ 85 % |
| 05 | `05-gemini-context.md` | [x] Completada | 02, 03 | ≥ 85 % |
| 06 | `06-paper-trading.md` | [x] Completada | 01, 02, 03, 03b, 04, 05 | ≥ 90 % |
| 07 | `07-frontend-ui.md` | [x] Completada | 06 | ≥ 80 % |
| 08 | `08-live-pipeline.md` | [x] Completada | 01, 02, 03, 03b, 04, 05, 06, 07 | ≥ 90 % (`backend/pipeline/`) |
| 08b | `08b-espn-ingestor.md` | [x] Completada | 01–08 | ≥ 90 % (`backend/pipeline/`) |
| 09 | `09-intuitive-ui.md` | [x] Completada | 01–08b | ≥ 80 % UI / ≥ 85 % (`backend/web/`) |
| 10 | `10-espn-injuries.md` | [x] Completada | 01–09 | ≥ 90 % (`backend/pipeline/`) / ≥ 85 % (`backend/web/`) / ≥ 80 % UI |
| 11 | `11-model-v2-features.md` | [x] Completada | 01, 02, 03, 03b, 08, 08b | ≥ 90 % (`backend/modeling/` y `backend/pipeline/`) |
| 12 | `12-auto-settle-clv.md` | [x] Completada | 01–11 | ≥ 90 % (`backend/pipeline/`) / ≥ 85 % (`backend/web/`) / ≥ 80 % UI |
| 12b | `12b-schedule-calendar-ui.md` | [x] Completada | 01–12 | ≥ 90 % (`backend/pipeline/`) / ≥ 85 % (`backend/web/`) / ≥ 80 % UI |
| 13 | `13-ncaab-espn-live.md` | [x] Completada | 01–12b | ≥ 90 % (`backend/pipeline/`) |
| 14 | `14-market-sanity-and-per-game-cap.md` | [x] Completada | 01–13 | ≥ 90 % (`backend/pipeline/`) / ≥ 85 % (`backend/web/`) / ≥ 80 % UI |
| 15 | `15-high-probability-alternate-lines.md` | [x] Completada | 01–14 | ≥ 90 % (`backend/pipeline/`) / ≥ 85 % (`backend/web/`) / ≥ 80 % UI |
| 16 | `16-v3-opponent-adjusted-model-and-quality-gates.md` | [x] Completada | 01–15 | ≥ 90 % (`backend/modeling/`, `backend/pipeline/`) / ≥ 85 % (`backend/odds/`, `backend/web/`) / ≥ 80 % UI |

---

## 01 — Core Math (`specs/01-core-math.md`)
- **Estado:** [x] Completada (2026-12-21 — 35 passed, 99.66 % cobertura con ramas, `mypy --strict` verde)
- **Objetivo exacto:** biblioteca pura y determinista en `backend/core_math/`: de-vigging proporcional y Power; probabilidades `p_win / p_half_win / p_push / p_half_loss / p_loss` para Spread y Total con Normal y Student-t en líneas medias, enteras y cuartos; cuota justa; EV%; Kelly exacto, fraccional 0.25×, tope 2 % por apuesta y 6 % por jornada, con 5 cortacircuitos.
- **Dependencias:** ninguna (cero APIs, cero BD, cero reloj).
- **Cobertura mínima:** ≥ 95 % líneas y ramas en `backend/core_math/`.
- **Criterios de fallo / bloqueo (impiden abrir 02):**
  - Cualquier caso numérico T01–T12 difiere del valor esperado en más de `1e-9`.
  - Falla cualquier test de invariantes (suma de probabilidades, simetría, complementariedad, linealidad de cuartos, identidad del EV).
  - Cobertura < 95 % (líneas o ramas).
  - El test de higiene detecta imports de red/BD/`os`/`datetime`/`dotenv` o tokens prohibidos dentro de `backend/core_math/`.
  - `mypy --strict backend/core_math` reporta errores.
  - Si se descubre que un valor de referencia de la spec es incorrecto: se detiene y se enmienda la spec con aprobación (nunca se ajusta el test).

## 02 — League Schemas (`specs/02-league-schemas.md`)
- **Estado:** [x] Completada (2026-12-21 — 88 passed, 99.57 % `backend/leagues`, 99.66 % `backend/core_math`, `mypy --strict` verde)
- **Objetivo exacto:** modelo Pydantic `LeagueConfig` y tres YAML independientes en `configs/leagues/` (`nba.yaml`, `euroleague.yaml`, `ncaab.yaml`): minutos de partido (48/40/40), familia de distribución y `df`, `max_sigma_league`, `min_ev_pct`, `StakeLimits` (reutiliza contratos de 01), `max_drawdown_fraction`, ventanas de features, identificadores de liga por proveedor y TTL de caché; loader que falla cerrado.
- **Dependencias:** 01 (`StakeLimits`, `DistributionFamily`).
- **Cobertura mínima:** ≥ 90 %.
- **Criterios de fallo / bloqueo (impiden abrir 03):**
  - Un YAML con `kelly_fraction > 0.25`, stake > 2 %, exposición diaria > 6 % o minutos distintos de 48/40/40 carga sin error.
  - Una clave desconocida o una clave obligatoria ausente es aceptada.
  - Existe estado compartido/mutable entre ligas o un YAML referencia valores de otra liga.
  - Cargar una liga inexistente no lanza error explícito.

## 03 — Stats Adapters (`specs/03-stats-adapters.md`)
- **Estado:** [x] Completada (2026-12-21 — 101 passed, 93.03 % `backend/adapters`, 99.57 % `backend/leagues`, 99.66 % `backend/core_math`, `mypy --strict` verde)
- **Objetivo exacto:**
  - **A. Infra compartida de resiliencia:** caché SQLite con `fetched_at_utc` y `ttl_seconds`; tabla `api_usage_log` con Hard Cap diario por proveedor (día UTC) comprobado antes de cada llamada; cliente HTTP base con timeout 10 s y máximo 2 reintentos con backoff exponencial ante 429/5xx.
  - **B. Adaptadores de estadísticas (`API-Basketball` + `NBA_API`):** proveedor real `ApiBasketballStatsAdapter` (`DAILY_API_BASKETBALL_LIMIT=80` aprobado), `NbaStatsHttpAdapter` concreto (exclusivo `LeagueId.NBA`, tope default 80/día UTC) y proveedor mock determinista con fixtures reales en `tests/fixtures/`; partidos y box scores por liga.
  - **C. Repositorio histórico con guardia temporal:** toda consulta recibe `as_of_utc: datetime` obligatorio (tz-aware UTC) y lanza `DataLeakageError` ante cualquier registro con `timestamp >= as_of_utc`.
- **Dependencias:** 02 (config por liga).
- **Cobertura mínima:** ≥ 85 %.
- **Criterios de fallo / bloqueo (impiden abrir 03b):**
  - Cualquier consulta devuelve un registro con `timestamp >= as_of_utc` o no lanza `DataLeakageError` (tests con fixtures que contienen partidos futuros).
  - Se acepta un `as_of_utc` naive (sin zona horaria).
  - Cualquier intento de red con `MOCK_MODE=true`.
  - La llamada que excede el tope diario llega al proveedor en lugar de responder desde caché con advertencia.
  - Mezcla de registros entre ligas en consultas del repositorio.
  - Una respuesta cacheada sin `fetched_at_utc` o `ttl_seconds`, o una clave API aparece en logs.

## 03b — Projection Model (`specs/03b-projection-model.md`)
- **Estado:** [x] Completada (2026-12-21 — 116 passed, 92.19 % `backend/modeling`, 93.03 % `backend/adapters`, 99.57 % `backend/leagues`, 99.66 % `backend/core_math`, `mypy --strict` verde)
- **Objetivo exacto:** ingeniería de features estrictamente causal (`as_of_utc: datetime` tz-aware UTC obligatorio) y modelos independientes de proyección `(mu, sigma)` para Spread y Total por liga (NBA 48 min, Euroliga 40 min, NCAAB 40 min), entrenados y calibrados exclusivamente con validación cronológica *walk-forward* optimizando NLL / CRPS (Constitución §2), emitiendo `model_version` y `features` auditables.
- **Dependencias:** 01 (distribuciones Normal y Student-t para NLL/CRPS), 02 (`LeagueConfig`, ventanas y `max_sigma_league`), 03 (repositorio histórico con guardia `as_of_utc`).
- **Cobertura mínima:** ≥ 90 %.
- **Criterios de fallo / bloqueo (impiden abrir 04):**
  - Cualquier cálculo de features lee datos con `timestamp >= as_of_utc`, no lanza `DataLeakageError` o acepta `as_of_utc` naive.
  - El test de higiene detecta `KFold`, `StratifiedKFold`, `ShuffleSplit`, `train_test_split` aleatorio o agregados de temporada completa sin corte temporal.
  - Datos, parámetros o varianzas (`sigma`) de una liga entran en el entrenamiento, calibración o inferencia de otra liga.
  - El modelo emite `sigma <= 0` o `NaN/Inf`, se selecciona solo por *accuracy*, o no mejora la NLL / CRPS *walk-forward* de un baseline cronológico ingenuo (`sigma` constante por liga) sobre el dataset de fixtures.
  - La proyección no incluye `model_version` ni el vector auditable de `features` requerido por `paper_trading`.

## 04 — Odds Client (`specs/04-odds-client.md`)
- **Estado:** [x] Completada (2026-12-21 — 130 passed, 97.64 % `backend/odds`, 92.19 % `backend/modeling`, 93.03 % `backend/adapters`, 99.57 % `backend/leagues`, 99.66 % `backend/core_math`, `mypy --strict` verde en 37 archivos)
- **Objetivo exacto:** cliente de The Odds API para mercados `spreads` y `totals` (NBA, Euroliga, NCAAB): normalización a cuotas decimales en contratos Pydantic, de-vig con 01, snapshots con `fetched_at_utc`, captura de cuota de cierre para CLV, Hard Cap `DAILY_ODDS_API_LIMIT` (50), caché y proveedor mock con fixtures reales.
- **Dependencias:** 01, 02, 03 (infra de caché/presupuesto/HTTP).
- **Cobertura mínima:** ≥ 85 %.
- **Criterios de fallo / bloqueo (impiden abrir 05):**
  - La llamada nº 51 del día UTC sale a red.
  - La clave aparece en logs, excepciones o URLs registradas.
  - Timeout > 10 s o más de 2 reintentos.
  - Un mercado con cuota ≤ 1.0 u overround < 1.0 − 1e-12 llega aguas abajo sin rechazo.
  - Snapshot sin `fetched_at_utc` o sin timestamp de la casa.
  - Emparejamiento ambiguo partido↔cuota no descartado, o mezcla de cuotas entre ligas.
  - El servidor FastAPI cae ante 429/5xx simulados.

## 05 — Gemini Context (`specs/05-gemini-context.md`)
- **Estado:** [x] Completada (2026-12-21 — 140 passed, 99.44 % `backend/gemini`, 97.64 % `backend/odds`, 92.19 % `backend/modeling`, 93.08 % `backend/adapters`, 99.57 % `backend/leagues`, 99.66 % `backend/core_math`, `mypy --strict` verde en 44 archivos)
- **Objetivo exacto:** cliente Gemini como auditor cualitativo (lesiones, load management, noticias, alineaciones) con Structured Outputs validados contra `GeminiContextReport`; mapeo a veredicto con fail-safe a `REVISION_MANUAL`; Hard Cap `DAILY_GEMINI_API_LIMIT` (30); proveedor mock con fixtures.
- **Dependencias:** 02, 03.
- **Cobertura mínima:** ≥ 85 %.
- **Criterios de fallo / bloqueo (impiden abrir 06):**
  - Cualquier ruta (timeout, JSON inválido, excepción, cap alcanzado) produce `APROBAR`.
  - El esquema o la salida de Gemini contiene o modifica cuotas, probabilidades o stake del motor.
  - Gemini se invoca sobre un partido descartado sin el flag manual explícito.
  - La llamada nº 31 del día UTC sale a red, o el prompt/log contiene claves.

## 06 — Paper Trading (`specs/06-paper-trading.md`)
- **Estado:** [x] Completada (2026-12-21 — 166 passed, 93.51 % `backend/services`, 95.08 % `backend/api`, 99.62 % `backend/gemini`, 97.64 % `backend/odds`, 92.19 % `backend/modeling`, 93.08 % `backend/adapters`, 99.57 % `backend/leagues`, 99.66 % `backend/core_math`, `mypy --strict` verde en 57 archivos)
- **Objetivo exacto:** orquestación de señales (proyección → probabilidades → EV → stake → Gemini → veredicto); registro append-only con snapshot completo (`as_of_utc`, `league_id`, `model_version`, `features_json`, `raw_odds_json`, `fair_odds`, `ev_pct`, `stake_pct`, `gemini_json`, `verdict`, `closing_odds`); liquidación con push y cuartos; CLV; drawdown y exposición diaria por liga; métricas por liga (Log-Loss vs mercado de-vigged, calibración); estado `EN_PRUEBAS` y Go-Live Gate; endpoints FastAPI.
- **Dependencias:** 01, 02, 03, 03b, 04, 05.
- **Cobertura mínima:** ≥ 90 %.
- **Criterios de fallo / bloqueo (impiden abrir 07):**
  - Falta cualquier campo del snapshot, o un campo es modificable tras la inserción (solo cierre/liquidación, una única escritura).
  - Stake > 2 % o suma de una jornada > 6 %.
  - Liquidación inconsistente con las fórmulas de 01 (test cruzado).
  - Señal con stake > 0 con drawdown por encima del límite del YAML.
  - Liga marcada como lista sin cumplir las 4 condiciones del Go-Live Gate (≥ 200 señales cerradas, CLV medio > 0, Log-Loss < mercado de-vigged, calibración revisada).
  - Métricas que mezclan ligas, o Gemini invocado sobre señal descartada.

## 07 — Frontend UI (`specs/07-frontend-ui.md`)
- **Estado:** [x] Completada (2026-12-21 — 21 passed Node v26 [`99.74 %` líneas / `85.15 %` ramas / `100.00 %` funcs], 169 passed pytest, `88.68 %` `backend/web`, `93.71 %` `backend/services`, `95.41 %` `backend/api`, `99.62 %` `backend/gemini`, `97.64 %` `backend/odds`, `92.19 %` `backend/modeling`, `93.08 %` `backend/adapters`, `99.57 %` `backend/leagues`, `99.66 %` `backend/core_math`, `mypy --strict` verde en 60 archivos)
- **Objetivo exacto:** interfaz web sobre FastAPI: tablero por liga con estado de graduación, señales con veredicto/EV/stake/snapshot, historial de Paper Trading con CLV y calibración, avisos visibles de caché/Hard Cap/`MOCK_MODE`, botón manual de Gemini. Stack decidido por ADR dentro de la spec.
- **Dependencias:** 06.
- **Cobertura mínima:** ≥ 80 % de la lógica de UI + smoke e2e en `MOCK_MODE`.
- **Criterios de fallo / bloqueo (impiden declarar el proyecto listo):**
  - La UI muestra `APROBAR` cuando el backend no lo emitió.
  - Advertencias de Hard Cap, caché o `MOCK_MODE` no visibles (test).
  - Cualquier clave o contenido de `.env` en el bundle del cliente.
  - Liga mostrada como lista sin Go-Live Gate, o la UI puede editar snapshots.
  - El smoke e2e en `MOCK_MODE` falla.

## 08 — Live Pipeline (`specs/08-live-pipeline.md`)
- **Estado:** [x] Completada (2026-12-22 — 182 passed pytest, 21 passed Node v26 [`99.74 %` líneas / `85.15 %` ramas / `100.00 %` funcs], `95 %` `backend/pipeline`, `89 %` `backend/web`, `94 %` `backend/services`, `95 %` `backend/api`, `99 %` `backend/gemini`, `98 %` `backend/odds`, `92 %` `backend/modeling`, `93 %` `backend/adapters`, `99 %` `backend/leagues`, `99 %` `backend/core_math` [total `95.07 %`], `mypy --strict` verde en 71 archivos)
- **Objetivo exacto:** habilitar el flujo completo en `MOCK_MODE=false` mediante paquete dedicado `backend/pipeline/` (ingesta masiva NBA vía `/leaguegamelog` en 1 llamada HTTP + puente estático de 30 franquicias con `api_basketball_team_id` canónico, ingesta incremental reanudable por lotes para Euroliga/NCAAB/respaldo NBA con `--from-cache-only`, entrenamiento walk-forward offline + persistencia atómica `data/models/{league_id}.json` con `artifact_sha256` y puerta `beats_baseline`, CLI `python -m backend.pipeline`) y cableado fail-closed en `_build_live_container` de `backend/web/runtime.py` con recarga en caliente `(st_mtime_ns, st_size)`.
- **Dependencias:** 01, 02, 03, 03b, 04, 05, 06, 07.
- **Cobertura mínima:** ≥ 90 % líneas y ramas en `backend/pipeline/`, sin regresiones en los 9 paquetes backend ni en Node v26 (≥ 80 %).
- **Criterios de fallo / bloqueo (impiden cerrar 08):**
  - `data/models/{league_id}.json` ausente, corrupto, con `artifact_sha256` alterado o `distribution`/`df`/`league_id` inconsistente no falla cerrado con `ModelUnavailableError`, o cae silenciosamente a fixtures mock.
  - Un artefacto con `fit_as_of_utc > as_of_utc` no lanza `DataLeakageError` (en carga fresca o en cache hit).
  - `train-model` persiste un modelo con `beats_baseline == False` sin `--allow-below-baseline`, o corrompe el artefacto anterior ante un error de escritura.
  - La ingesta excede el Hard Cap diario UTC, inserta partidos `FINAL` huérfanos sin sus 2 `team_box_scores`, acepta `MOCK_MODE=true` saliendo a red sin `--from-cache-only`, o filtra secretos.
  - Cobertura < 90 % en `backend/pipeline/`, regresión en cualquier paquete backend/Node, o fallo en `mypy --strict` sobre los 10 paquetes.

## 08b — ESPN Ingestor (`specs/08b-espn-ingestor.md`)
- **Estado:** [x] Completada (2026-12-22 — 188 passed pytest, 21 passed Node v26 [`99.74 %` líneas / `85.15 %` ramas / `100.00 %` funcs], `92 %` `backend/pipeline` [`espn_ingestor.py` `85 %`], `89 %` `backend/web`, `94 %` `backend/services`, `95 %` `backend/api`, `99 %` `backend/gemini`, `98 %` `backend/odds`, `92 %` `backend/modeling`, `93 %` `backend/adapters`, `99 %` `backend/leagues`, `99 %` `backend/core_math` [global `94.35 %`], `mypy --strict` verde en 72 archivos)
- **Objetivo exacto:** añadir `EspnStatsIngestor` en `backend/pipeline/` (endpoints públicos NBA `/scoreboard?dates=YYYYMMDD` y `/summary?event=<id>` bajo `ExternalProvider.NBA_API`, TTL de 30 días para históricos, `espn_{event_id}`, `espn_tricode` en las 30 franquicias NBA, `totalTurnovers`, `max(0, period - 4)`), fijar `auto -> espn` para NBA en CLI (`--days 60` / `--days 2`) y emitir advertencia explícita cuando `API-Basketball` devuelva `errors` no vacío.
- **Dependencias:** 01, 02, 03, 03b, 04, 05, 06, 07, 08.
- **Cobertura mínima:** ≥ 90 % líneas y ramas en `backend/pipeline/`, sin regresiones en los 10 paquetes backend ni en Node v26 (≥ 80 %).
- **Criterios de fallo / bloqueo (impiden cerrar 08b):**
  - Cualquier `espn_tricode` oficial (`GS`, `NO`, `NY`, `SA`, `UTAH`, `WSH`, etc.) falla o colisiona, o se acepta un equipo All-Star/exhibición.
  - `ingest-schedule` persiste partidos `FINAL` huérfanos, o `ingest-history` omite identidades contables de `TeamBoxScoreRecord` o repite `/summary` para `completed_ids`.
  - Se modifica Spec 03 (`backend/adapters/`, `len(ExternalProvider) != 4`) o `ApiBasketballIngestor` devuelve `warnings: []` ante `errors` no vacío.
  - Cobertura < 90 % en `backend/pipeline/`, regresión en cualquier paquete backend/Node, o fallo en `mypy --strict` sobre los 10 paquetes.

## 09 — Interfaz Intuitiva con Divulgación Progresiva (`specs/09-intuitive-ui.md`)
- **Estado:** [x] Completada (2026-12-22 — 28 passed Node v26 [`99.11 %` líneas / `86.38 %` ramas / `99.11 %` funcs en 7 módulos puros], 188 passed pytest [`94.37 %` global], `92 %` `backend/pipeline`, `91 %` `backend/web` [`app.py` `100 %`, `__init__.py` `100 %`], `94 %` `backend/services`, `95 %` `backend/api`, `99 %` `backend/gemini`, `98 %` `backend/odds`, `92 %` `backend/modeling`, `93 %` `backend/adapters`, `99 %` `backend/leagues`, `99 %` `backend/core_math`, `mypy --strict` verde en 72 archivos)
- **Objetivo exacto:** rediseñar `frontend/` con divulgación progresiva (Modo Simple en 2 pasos + selector de partidos programados con nombres reales + banca de práctica local `$`/`€`/`u` persistida con la pestaña activa en `localStorage` y botón `"Limpiar"` + tarjetas traducidas en español + `<details>` "Más información / ¿Por qué?" + `DESCARTAR` agrupados en `<details>` + Panel Avanzado completo con desglose de 4 APIs y glosario desplegable), añadir el módulo puro `frontend/js/explainers.mjs` (`10` archivos en `frontend/`) y exponer el endpoint aditivo de solo lectura `GET /api/v1/leagues/{league_id}/games` en `backend/web/app.py` sin tocar Specs 01–06.
- **Dependencias:** 01, 02, 03, 03b, 04, 05, 06, 07, 08, 08b.
- **Cobertura mínima:** ≥ 80 % líneas, ramas y funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`, ≥ 85 % líneas y ramas en `backend/web/`, regresión intacta en los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.
- **Criterios de fallo / bloqueo (impiden cerrar 09):**
  - La UI oculta `MOCK_MODE`, `EN_PRUEBAS`, un `cap_reached` o `warnings`, muestra `APROBAR` sin literal exacto del backend, o muestra monto > 0 en `REVISION_MANUAL` / `DESCARTAR`.
  - Se modifican Specs 01–06 o `backend/pipeline/`, se añaden archivos extra en `backend/web/` (`len(py_files) != 3`), o se introduce `npm`/bundler/CDN/`style=`/`<script>` inline/`PUT`/`PATCH`/`DELETE`/secretos en `frontend/`.
  - `GET /api/v1/leagues/{league_id}/games` realiza llamadas de red externas, mezcla ligas o acepta `as_of_utc` naive/inválido.
  - Cobertura Node v26 < 80 %, `backend/web` < 85 %, regresión en cualquier paquete backend o fallo en `mypy --strict` sobre los 10 paquetes.

## 10 — Reporte Automático de Lesiones desde ESPN (`specs/10-espn-injuries.md`)
- **Estado:** [x] Completada (2026-12-22 — 29 passed Node v26 [`99.26 %` líneas / `86.63 %` ramas / `99.15 %` funcs en 7 módulos puros], 192 passed pytest [`94 %` global], `92 %` `backend/pipeline` [`espn_injuries.py` `96 %`], `90 %` `backend/web`, `94 %` `backend/services`, `95 %` `backend/api`, `99 %` `backend/gemini`, `98 %` `backend/odds`, `92 %` `backend/modeling`, `93 %` `backend/adapters`, `99 %` `backend/leagues`, `99 %` `backend/core_math`, `mypy --strict` verde en 73 archivos)
- **Objetivo exacto:** añadir cliente/parser de lesiones NBA desde ESPN (`/injuries` 1 llamada TTL `1200 s` bajo `ExternalProvider.NBA_API` + `espn_team_id` `"1"`–`"30"` en `canonical_teams.py` + parser opcional `/summary`), doble guardia anti-leakage `as_of_utc` (ventana viva `<= 2 h` + filtro `updated_at_utc <= as_of_utc`), inyección automática fail-safe al contexto cualitativo de Gemini vía `InjuryAwareSignalOrchestrator(SignalOrchestrator)` (nota explícita en partidos sanos frescos, bloqueo de auto-inyección en caché *stale*/degradada, 0 cambios en Specs `01–06`), endpoint aditivo `GET /api/v1/leagues/{league_id}/injuries` en `backend/web/app.py` (`len(py_files) == 3`), fixture mock offline (`tests/fixtures/web/nba/injuries.json`), y badge compacto + listas local/visitante dentro de `<details>` *"Más información / ¿Por qué?"* en Modo Simple (`10` archivos en `frontend/`).
- **Dependencias:** 01, 02, 03, 03b, 04, 05, 06, 07, 08, 08b, 09.
- **Cobertura mínima:** ≥ 90 % líneas y ramas en `backend/pipeline/`, ≥ 85 % en `backend/web/`, ≥ 80 % líneas/ramas/funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`, regresión intacta en los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.
- **Criterios de fallo / bloqueo (impiden cerrar 10):**
  - Las lesiones alteran `(μ, σ)`, probabilidades, `fair_odds`, `EV%` o `stake_pct`, o se auto-inyecta caché *stale*/degradada a Gemini permitiendo emitir `APROBAR`.
  - Se filtran registros con `updated_at_utc > as_of_utc`, se consulta ESPN en vivo para `as_of_utc` histórico (`> 2 h`), o `MOCK_MODE=true` abre sockets.
  - Se modifican Specs `01–06`, `len(py_files) != 3` en `backend/web/`, o `len(fe_files) != 10` en `frontend/`.
  - Cobertura `backend/pipeline < 90 %`, `backend/web < 85 %`, Node v26 `< 80 %` o fallo en `mypy --strict` sobre los 10 paquetes.

## 11 — Salto Matemático del Modelo v2 (`specs/11-model-v2-features.md`)
- **Estado:** [x] Completada (2026-12-23 — 29 passed Node v26 [`99.26 %` líneas / `86.63 %` ramas / `99.15 %` funcs], 203 passed pytest [`95 %` global], `99 %` `core_math`, `99 %` `leagues`, `93 %` `adapters`, `94 %` `modeling` [`arenas.py 98 %`, `sos.py 98 %`, `features.py 99 %`, `projection.py 96 %`, `walk_forward.py 93 %`], `98 %` `odds`, `99 %` `gemini`, `94 %` `services`, `95 %` `api`, `90 %` `web`, `93 %` `pipeline` [`ablation.py 100 %`, `cli.py 97 %`, `trainer.py 100 %`], `mypy --strict` verde en `76` archivos, `data/models/nba.json` `v1` SHA-256 intacto)
- **Objetivo exacto:** añadir 4 familias causales (`< as_of_utc - 4 h`) sin APIs ni dependencias nuevas (`sos` vía Ridge cerrado SPD, `recency` exponencial rápida `fast - long` preservando `WindowStats` `v1`, `travel` con catálogo estático de 30 arenas NBA `"132"`–`"161"` y degradación neutra `0.0` en Euroliga/NCAAB/sede neutral manteniendo `road_trip_length` activo, y `matchups` de estilo para Totals/Spread), regularización Ridge independiente (`ridge_alpha_spread`/`ridge_alpha_total`), compatibilidad SHA-256 `v1`/`v2` transparente con `SignalOrchestrator` y `runtime.py`, y ablación offline (`ablate-model`) con puerta estricta `beats_baseline and beats_v1`, sin tocar Specs `01–07`, `09` ni `10`.
- **Dependencias:** 01, 02, 03, 03b, 08, 08b.
- **Cobertura mínima:** ≥ 90 % líneas y ramas en `backend/modeling/` y `backend/pipeline/`, regresión intacta en los otros 8 paquetes backend y Node v26 (≥ 80 %), `mypy --strict` sobre los 10 paquetes.
- **Criterios de fallo / bloqueo (impiden cerrar 11):**
  - Ruptura de tests existentes de Specs `01–10` o fallo de validación `artifact_sha256` en artefactos `v1` existentes.
  - Cualquier fuga temporal (`>= as_of_utc - 4 h`) en SOS/Recency/Travel/Matchups o mezcla entre ligas.
  - Violación de antisimetría en Spread o simetría en Total en sede neutral (`> 1e-9`).
  - Promoción a `data/models/{league_id}.json` de un candidato `v2` sin cumplir `beats_baseline and beats_v1`.
  - Modificación no autorizada de Specs `01–07`, `09` o `10`, cobertura por debajo de umbral o fallo en `mypy --strict` / escáner AST anti-`KFold`.

## 12 — Auto-liquidación, Cuotas de Cierre (CLV) y Rutina Diaria (`specs/12-auto-settle-clv.md`)
- **Estado:** [x] Completada (2026-12-23 — Node v26 `30/30` [`99.30 %` líneas / `86.77 %` ramas / `99.17 %` funcs], `pytest` `211 passed` [`95 %` global], `core_math 99 %`, `leagues 99 %`, `adapters 93 %`, `modeling 94 %`, `odds 98 %`, `gemini 99 %`, `services 94 %`, `api 95 %`, `web 90 %`, `pipeline 93 %`, `mypy --strict` `0` issues en `79` archivos)
- **Objetivo exacto:** cerrar el ciclo diario de Paper Trading sin tocar Specs `01–06` ni migrar SQLite: auto-liquidación idempotente (`settle-signals`, solo `APROBAR` por defecto, `--all-verdicts`, `--dry-run`, paginación `> 200`), captura de cuotas de cierre (`capture-closing-odds`, máx. `1` llamada HTTP/liga en ventana pre-tipoff, congelación post-tipoff `0` HTTP, movimiento de línea exacto `line_taken -> closing_line` sin `CLV%` sintético), rutina unificada `daily-sync` (`ingest-history` → `settle-signals` → `ingest-schedule` → Go-Live Gate, `--capture-closing` desactivado por defecto) y exposición read-only `GET /api/v1/leagues/{league_id}/line-movements` + visualización en `frontend/` (`Q5 = Opción A`, manteniendo `len(py_files) == 3` y `len(fe_files) == 10`).
- **Dependencias:** 01–11.
- **Cobertura mínima:** ≥ 90 % líneas y ramas en `backend/pipeline/`, ≥ 85 % en `backend/web/`, ≥ 80 % líneas/ramas/funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`, regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.
- **Criterios de fallo / bloqueo (impiden cerrar 12):**
  - Modificación de snapshots inmutables, salto de triggers SQLite o falta de idempotencia en `settle-signals`.
  - Más de `1` llamada HTTP a `The Odds API` por liga en `capture-closing-odds`, red abierta en `MOCK_MODE=true`, uso de cuotas post-tipoff como cierre o fabricación de `CLV%` sintético.
  - Cambios no autorizados en Specs `01–06`, `len(py_files) != 3` en `backend/web/` o `len(fe_files) != 10` en `frontend/`.
  - Cobertura por debajo de umbral o fallo en `mypy --strict` sobre los 10 paquetes.

## 12b — Calendario de Partidos Futuros y Actualización desde la UI (`specs/12b-schedule-calendar-ui.md`)
- **Estado:** [x] Completada (2026-12-26 — Node v26 `31/31` [`99.33 %` líneas / `86.53 %` ramas / `99.20 %` funcs], `pytest` `215 passed` [`95 %` global], `core_math 99 %`, `leagues 99 %`, `adapters 93 %`, `modeling 94 %`, `odds 98 %`, `gemini 99 %`, `services 94 %`, `api 95 %`, `web 92 %` [`app.py 99 %`], `pipeline 93 %` [`schedule_refresh.py 94 %`, `contracts.py 95 %`], `mypy --strict` `0` issues en `80` archivos)
- **Objetivo exacto:** añadir filtrado read-only (`date=YYYY-MM-DD` o `days=1..7`, `0` red) en `GET /api/v1/leagues/{league_id}/games`, endpoint explícito `POST /api/v1/leagues/{league_id}/games/refresh` respaldado por `backend/pipeline/schedule_refresh.py` (`days=5` por defecto en UI, `1..7` en API, inferencia automática de `season` NBA, `source="unsupported_league"` para `euroleague`/`ncaab` sin gastar `API-Basketball`, bloqueo de red en `MOCK_MODE=true` devolviendo fixtures locales y degradación segura ante Hard Cap/fallos ESPN), selector `<input type="date">` (`Fecha (UTC)`) + botón **"Actualizar calendario"** en Paso 2 de Modo Simple y mensajes amigables en español ante partidos futuros sin cuotas en `The Odds API`, manteniendo `len(py_files) == 3`, `len(fe_files) == 10` y cero cambios en Specs `01–06`.
- **Dependencias:** 01–12.
- **Cobertura mínima:** ≥ 90 % líneas y ramas en `backend/pipeline/`, ≥ 85 % en `backend/web/`, ≥ 80 % líneas/ramas/funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`, regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.
- **Criterios de fallo / bloqueo (impiden cerrar 12b):**
  - Cualquier llamada HTTP en `GET /games` o en `MOCK_MODE=true`.
  - Cualquier llamada a `The Odds API`, `Gemini` o `API-Basketball` desde `POST /games/refresh`.
  - Exceder `days = 7` o evadir el Hard Cap `DAILY_NBA_API_LIMIT`.
  - Cambios no autorizados en Specs `01–06`, `len(py_files) != 3` en `backend/web/`, `len(fe_files) != 10` en `frontend/`, cobertura por debajo de umbral o fallo en `mypy --strict` sobre los 10 paquetes.

## 13 — NCAAB en Vivo vía ESPN (`specs/13-ncaab-espn-live.md`)
- **Estado:** [x] Completada (2026-12-27 — Node v26 `31/31` [`99.33 %` líneas / `86.53 %` ramas / `99.20 %` funcs], `pytest` `220 passed` [`95 %` global], `core_math 99 %`, `leagues 99 %`, `adapters 93 %`, `modeling 94 %`, `odds 98 %`, `gemini 99 %`, `services 94 %`, `api 95 %`, `web 92 %`, `pipeline 93 %` [`espn_ingestor.py 88 %`, `schedule_refresh.py 94 %`, `cli.py 97 %`, `daily_sync.py 91 %`], `mypy --strict` `0` issues en `80` archivos)
- **Objetivo exacto:** habilitar el ciclo completo en vivo (`$0`) para `ncaab` vía ESPN (`/mens-college-basketball/scoreboard?groups=50&limit=200` y `/summary?event=<id>`) mediante perfiles multi-liga `_EspnLeagueProfile` en `backend/pipeline/espn_ingestor.py` (`regulation_periods=2`, `overtime_periods=max(0, period - 2)`, `season.type in (2, 3)`, filtro D1 `conferenceId` en ambos equipos, IDs dinámicos `espn_ncaab_{id}` y `team_name=displayName`), generalizar `infer_league_season` (manteniendo `infer_nba_season`), activar `refresh_league_schedule` (`POST /games/refresh`) y `--provider auto -> espn` en `ingest-history`, `ingest-schedule` y `daily-sync` para `ncaab` (dejando `euroleague` en `api_basketball`/`unsupported_league`), y validar compatibilidad offline con `train-model`/`ablate-model`/`settle-signals`, sin tocar Specs `01–06`, `backend/web/` ni `frontend/`.
- **Dependencias:** 01–12b.
- **Cobertura mínima:** ≥ 90 % líneas y ramas en `backend/pipeline/`, regresión intacta de los 10 paquetes backend y Node v26 (≥ 80 %), `mypy --strict` sobre los 10 paquetes.
- **Criterios de fallo / bloqueo (impiden cerrar 13):**
  - Cualquier cambio requerido en Specs cerradas `01–06`, `backend/web/`, `frontend/` o el esquema SQLite.
  - Admisión de partidos `FINAL` con `period < 2`, partidos no-D1 (`conferenceId` ausente) o identidades contables rotas en `ncaab`.
  - Mezcla de partidos, caché o modelos entre `nba` y `ncaab`, o cualquier red abierta en `MOCK_MODE=true`.
  - Regresión en `euroleague` o `nba`, cobertura por debajo del umbral o fallo en `mypy --strict` sobre los 10 paquetes.

## 14 — Riel de Cordura de Mercado, Anclaje Bayesiano y Tope por Partido (`specs/14-market-sanity-and-per-game-cap.md`)
- **Estado:** [x] Completada (2026-12-28 — Node v26 `32/32` [`99.27 %` líneas / `86.94 %` ramas / `99.21 %` funcs], `pytest` `224 passed` [`95 %` global], `core_math 99 %`, `leagues 99 %`, `adapters 93 %`, `modeling 94 %`, `odds 98 %`, `gemini 99 %`, `services 95 %`, `api 95 %`, `web 92 %`, `pipeline 93 %` [`market_sanity.py 93 %`, `contracts.py 95 %`, `ablation.py 93 %`, `cli.py 96 %`], `mypy --strict` `0` issues en `81` archivos; pendiente commit, promoción `nba` `50/300` y reinicio `uvicorn`)
- **Objetivo exacto:** resolver los 3 hallazgos forenses con cero cambios en Specs `01–06`, `configs/leagues/*.yaml` ni esquema SQLite: deduplicación determinista por `(market, is_alternate, selection)`, tope por partido (`2.0 %` NBA/Euroliga, `1.5 %` NCAAB) y bloqueo de re-análisis del mismo lado ya `APROBAR` el mismo día UTC (`DUPLICATE_SIDE_BLOCKED`); riel de cordura `EV%` (`max_sane_ev_pct = 15.0 %` degradando a `REVISION_MANUAL` con `stake_pct = 0.0`, respetando `BLOCK -> DESCARTAR`); blending bayesiano exacto (`LINEAR` `0.25 / 0.35`, más `LOG_ODDS`) compatible con líneas `.5`/`.0`/`.25`/`.75`, `SanityGuardAudit` inmutable en `raw_odds_json["sanity_guard"]`, CLI offline `evaluate-blend` y `--alpha-spread-grid` + diagnóstico OOS en `ablate-model`, cableado de `GuardedSignalOrchestrator` en `runtime.py` (`live` + `mock`), visualización defensiva en `frontend/js/explainers.mjs` (`10` archivos) y promoción post-implementación de `data/models/nba.json` (`v2_plus_sos` a `50 / 300`).
- **Dependencias:** 01–13.
- **Cobertura mínima:** ≥ 90 % líneas y ramas en `backend/pipeline/`, ≥ 85 % en `backend/web/`, ≥ 80 % líneas/ramas/funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`, regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.
- **Criterios de fallo / bloqueo (impiden cerrar 14):**
  - Cualquier modificación en Specs cerradas `01–06`, `configs/leagues/*.yaml`, esquema SQLite, `len(py_files) != 3` en `backend/web/` o `len(fe_files) != 10` en `frontend/`.
  - Un partido supera `max_game_exposure_fraction` (`2.0 %` / `1.5 %`) en una corrida o tras re-análisis del mismo día UTC, o se emiten líneas duplicadas para la misma clave `(market, is_alternate, selection)`.
  - Una señal con `ev_pct > max_sane_ev_pct` recibe `verdict == APROBAR` o `stake_pct > 0.0`, o un `BLOCK` de Gemini es degradado a `REVISION_MANUAL`.
  - Falla algún invariante matemático de blending Spec 01 (`sum(5 estados) == 1.0`, `1/fair_odds == q_eff`, complementariedad `q_eff(A)+q_eff(B) == 1.0` en `.5`/`.0`/`.25`/`.75`, o `w == 1.0` no es identidad exacta).
  - Fuga temporal en `evaluate-blend` o `ablate-model`, red abierta en tests/`MOCK_MODE=true`, cobertura por debajo de umbral o fallo en `mypy --strict` sobre los 10 paquetes.

## 15 — Modo Alta Probabilidad (`>= 67 %`) con Líneas Alternativas (`specs/15-high-probability-alternate-lines.md`)
- **Estado:** [x] Completada (2026-12-29 — Node v26 `33/33` [`99.26 %` líneas / `85.94 %` ramas / `99.26 %` funcs], `pytest` `229 passed` [`95 %` global], `core_math 99 %`, `leagues 99 %`, `adapters 93 %`, `modeling 94 %`, `odds 98 %`, `gemini 99 %`, `services 95 %`, `api 95 %`, `web 92 %` [`app.py 99 %`, `runtime.py 88 %`], `pipeline 94 %` [`high_prob_alternates.py 97 %`, `contracts.py 96 %`], `mypy --strict` `0` issues en `82` archivos; pendiente commit y reinicio `uvicorn`)
- **Objetivo exacto:** añadir Modo Alta Probabilidad (`>= 67 %`) bajo demanda sin tocar Specs `01–06`, `configs/leagues/*.yaml` ni esquema SQLite: nuevo módulo `backend/pipeline/high_prob_alternates.py` (`DevigMethod.POWER`, techo `max_alt_overround = 1.08`, consenso limpio `>= 2` casas *soft* sin *sharp*, doble puerta `p_blended >= 0.67` Y `ev_pct >= league_config.min_ev_pct`, deduplicación por `(market, selection)`, bloqueo anti-duplicado y tope combinado entre modos, riel `EV > 15.0 %`, Gemini/ESPN, `raw_odds_json["high_prob_filter"]`, caché `1800 s`, `alternate_regions = "eu"` default configurable, `max_events = 2` default / `3` tope duro, `daily_quota_reserve = 2`, persistencia selectiva + embudo en `quota_summary`), 2 endpoints aditivos en `backend/web/app.py` (`GET /high-prob/budget` y `POST /analyze/high-prob`, `len(py_files) == 3`), UI responsive en `frontend/` (`10` archivos, CSP `'self'`) y fixtures `tests/fixtures/web/*/alternate_odds.json` para `web-1..3`.
- **Dependencias:** 01–14.
- **Cobertura mínima:** ≥ 90 % líneas y ramas en `backend/pipeline/`, ≥ 85 % en `backend/web/`, ≥ 80 % líneas/ramas/funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`, regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.
- **Criterios de fallo / bloqueo (impiden cerrar 15):**
  - Cualquier modificación en Specs cerradas `01–06`, `configs/leagues/*.yaml`, `.env.example`, `pyproject.toml`, esquema SQLite, `len(py_files) != 3` en `backend/web/` o `len(fe_files) != 10` en `frontend/`.
  - Cualquier llamada a `fetch_event_alternate_odds` desde el Modo Estándar, más de `min(max_events, 3)` llamadas live en una solicitud o consumo por debajo de `daily_quota_reserve`.
  - Persistencia de una señal en modo Alta Probabilidad con `model_prob < 0.67`, `ev_pct < min_ev_pct_applied` o `reference_overround > 1.08 + OVERROUND_TOL`, o `APROBAR` con `ev_pct > 15.0 %`.
  - Red abierta en tests/`MOCK_MODE=true`, fallback silencioso a fixtures con `MOCK_MODE=false`, fuga de secretos, cobertura por debajo de umbral o fallo en `mypy --strict` sobre los 10 paquetes.

## 16 — Modelo v3 Ajustado por Oponente, Guardias de Calidad por Liga y Matcher NCAAB (`specs/16-v3-opponent-adjusted-model-and-quality-gates.md`)
- **Estado:** [x] Completada (2027-01-01 — Node v26 `35/35` [`99.09 %` líneas / `86.48 %` ramas / `99.31 %` funcs], `pytest` `271 passed` [`95 %` global], `core_math 99 %`, `leagues 99 %`, `adapters 93 %`, `modeling 94 %` [`sos.py 99 %`, `features.py 98 %`, `projection.py 96 %`], `odds 98 %` [`matcher.py 100 %`], `gemini 99 %`, `services 95 %`, `api 95 %`, `web 92 %`, `pipeline 94 %` [`high_prob_alternates.py 97 %`, `cli.py 96 %`, `contracts.py 96 %`, `market_sanity.py 95 %`, `ablation.py 92 %`, `trainer.py 100 %`], `mypy --strict` `0` issues en `82` archivos; dry-run `v3` verde en NBA [`v3_luck_sos_cap22`, `slp_all=1.02`, `beats_v2=True`] y NCAAB [`v3_luck_sos@s3_a100`, `dNLL_Tot=+0.10300`, `beats_v2=True`, 4 variantes explosivas omitidas vía `warnings`]; pendiente commit, promoción de modelos reales y reinicio `uvicorn`)
- **Objetivo exacto:** añadir esquema `v3` causal retrocompatible en `backend/modeling/` (SOS con `margin_cap` y regresión de suerte `3P%`, *Four Factors*, residual bayesiano `3P%`, `log_sigma` `v3` con regularización L2 sobre residuos reales sin recortar, y recalibración causal OOS de pendiente `mu_calibration_slope`), ablación modular `v3` en `backend/pipeline/ablation.py` con puerta estricta `beats_baseline and beats_v1 and beats_v2`, `--sos-alpha-grid` y `cal_slp_all`, guardias por liga (`max_abs_spread=18.0`, `spread_gate_mode=REVIEW_ONLY` en NCAAB, `max_picks_per_game=1` global entre modos Estándar y Alta Probabilidad), métricas de cola alta en `evaluate-blend` (`high_prob_ece`, `high_prob_brier` para `p_blend >= 0.65`) y piso `min_market_fair_prob=0.63` en Spec 15, normalizador determinista `_normalize_ncaab_tokens` + alias explícitos en `backend/odds/matcher.py` (cero *fuzzy matching*, protegiendo *Saint*), y aviso visual determinista `.early-tipoff-pill` (`> 4.0 h` respecto a `as_of_utc`) + soporte de nuevos campos en `frontend/` (`10` archivos, CSP `'self'`), sin tocar Specs `01–06`, `configs/leagues/*.yaml` ni esquema SQLite.
- **Dependencias:** 01–15.
- **Cobertura mínima:** ≥ 90 % líneas y ramas en `backend/modeling/` y `backend/pipeline/`, ≥ 85 % en `backend/odds/` y `backend/web/`, ≥ 80 % líneas/ramas/funciones en Node v26 sobre los 7 módulos puros de `frontend/js/`, regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.
- **Criterios de fallo / bloqueo (impiden cerrar 16):**
  - Ruptura de JSON serializado o `artifact_sha256` en modelos `v1`/`v2` existentes, o fuga temporal (`>= as_of_utc - 4 h`) en `SOS`, `lg_fg3_pct`, *Four Factors* o recalibración OOS de pendiente.
  - Promoción con `--promote-best` de un candidato `v3` sin cumplir `beats_baseline and beats_v1 and beats_v2`, o winsorización de residuos usados para ajustar `log_sigma`.
  - Emisión de `APROBAR`/`REVISION_MANUAL` o llamada a Gemini cuando `|selection_line| > max_abs_spread` (`18.0` en NCAAB), más de `max_picks_per_game` (`1`) señales `APROBAR` en un mismo partido/día UTC entre modos, o `APROBAR`/`stake_pct > 0.0` con `spread_gate_mode=REVIEW_ONLY`.
  - Persistencia en Modo Alta Probabilidad con `market_fair_prob < min_market_fair_prob` (`0.63`), o uso de *fuzzy matching* / alteración de `NBA`/`EUROLEAGUE` / nombres *Saint* en `backend/odds/matcher.py`.
  - Uso de `Date.now()` en `frontend/js/explainers.mjs`, `len(frontend/*) != 10`, `len(backend/web/*.py) != 3`, cambios en Specs `01–06`, `configs/leagues/*.yaml` o esquema SQLite, cobertura por debajo de umbral o fallo en `mypy --strict` sobre los 10 paquetes.

---

## Riesgos y decisiones pendientes

| ID | Riesgo / hueco | Propuesta | Decide |
|---|---|---|---|
| R1 | El modelo de proyección (μ, σ) no tiene spec propia entre las 7 | Resuelto (2026-12-20): separado en `specs/03b-projection-model.md` | Usuario |
| R2 | API-Basketball no tiene Hard Cap en `.env.example` | Resuelto (2026-12-21): aprobado `DAILY_API_BASKETBALL_LIMIT=80` en Spec 03 | Usuario |
| R3 | Stack del frontend sin definir | Resuelto (2026-12-21): `ADR-0009` aprobada (HTML5 + CSS3 + ES Modules `.mjs` vanilla sin `npm`/bundler/CDN servido por `backend/web/` + `node v26 --test`) | Usuario |
| R4 | El directorio no es un repositorio git | Resuelto (2026-12-20): `git init` + commit inicial de documentación | Usuario |
