# Registro de Decisiones de Arquitectura (ADR)

> Toda decisión significativa (librerías, convenciones matemáticas, esquemas, proveedores externos, stack) se registra aquí **antes** de implementarse.
> Una ADR `Aceptada` es inmutable: para cambiarla se crea una nueva ADR que la reemplace y se marca la anterior como `Reemplazada por ADR-XXXX`.
> Ninguna ADR puede contradecir `constitution.md`; si lo requiere, primero se enmienda la Constitución con aprobación explícita del usuario.

## Índice

| ID | Título | Estado | Fecha | Spec |
|---|---|---|---|---|
| ADR-0001 | Adopción de la Constitución y del flujo SDD | Aceptada | 2026-12-20 | — |
| ADR-0002 | Convenciones matemáticas de Core Math | Aceptada | 2026-12-20 | 01 |
| ADR-0003 | Esquemas y aislamiento de configuración multi-liga | Aceptada | 2026-12-21 | 02 |
| ADR-0004 | Resiliencia compartida, adaptadores de stats y repositorio temporal | Aceptada | 2026-12-21 | 03 |
| ADR-0005 | Modelo de proyección causal walk-forward, métricas propias y DGP determinista | Aceptada | 2026-12-21 | 03b |
| ADR-0006 | Cliente de cuotas The Odds API v4, de-vigging, emparejamiento determinista y snapshots CLV | Aceptada | 2026-12-21 | 04 |
| ADR-0007 | Auditor cualitativo Gemini REST v1beta sobre ResilientHttpClient.post_json y veredicto Fail-Safe | Aceptada | 2026-12-21 | 05 |
| ADR-0008 | Orquestador Paper Trading, libro SQLite inmutable con triggers, Go-Live Gate y API FastAPI | Aceptada | 2026-12-21 | 06 |
| ADR-0009 | Stack frontend vanilla ESM sin bundler, composición web FastAPI y tests nativos Node v26 | Aceptada | 2026-12-21 | 07 |

---

## Plantilla

### ADR-XXXX — <Título corto>

- **Estado:** Propuesta | Aceptada | Rechazada | Reemplazada por ADR-YYYY
- **Fecha:** AAAA-MM-DD
- **Spec relacionada:** `specs/0X-*.md`
- **Autor(es):**

#### Contexto
¿Qué problema o fuerza obliga a decidir? Datos, restricciones y artículos de la Constitución implicados.

#### Decisión
Qué se decide, en forma afirmativa y verificable.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| | | | |

#### Consecuencias
- **Positivas:**
- **Negativas / costes:**
- **Riesgos y mitigación:**

#### Impacto en la Constitución
- Artículos afectados:
- ¿Requiere enmienda? Sí / No

#### Verificación
Tests, métricas o comandos que demuestran que la decisión se cumple.

---

## ADR-0001 — Adopción de la Constitución y del flujo SDD

- **Estado:** Aceptada
- **Fecha:** 2026-12-20
- **Spec relacionada:** todas

#### Contexto
El proyecto es un motor cuantitativo de Spreads y Totales multi-liga donde un error matemático o una fuga temporal invalidan cualquier señal.

#### Decisión
Se trabaja exclusivamente con el flujo `Spec → Plan → Tasks → Implementación + Tests`, una sola spec activa, con aprobación explícita del usuario en cada puerta y el DoD de la Constitución §1. El avance se registra en `specs/ROADMAP.md`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Desarrollo iterativo sin specs | Rapidez inicial | Contratos implícitos, deuda matemática | Viola Constitución §1 |

#### Consecuencias
- **Positivas:** contratos auditables, tests derivados de la spec.
- **Negativas / costes:** mayor tiempo antes de la primera línea de código.

#### Impacto en la Constitución
- Artículos afectados: §1. ¿Requiere enmienda? No.

#### Verificación
Ningún archivo en `backend/` o `frontend/` existe sin spec, plan y tasks aprobados.

---

## ADR-0002 — Convenciones matemáticas de Core Math

- **Estado:** Aceptada (2026-12-20, junto con APROBADA SPEC 01)
- **Fecha:** 2026-12-20
- **Spec relacionada:** `specs/01-core-math.md`

#### Contexto
Las distribuciones continuas (Normal, Student-t) no asignan probabilidad a un push en líneas enteras; los cuartos de línea requieren liquidación parcial; Kelly clásico no contempla push ni medias liquidaciones.

#### Decisión
1. Marcadores discretizados con corrección de continuidad: `P(Z = n) = F(n + 0.5) − F(n − 0.5)`.
2. `sigma` es el parámetro de **escala** de la distribución (Normal: desviación típica; Student-t: escala, DE = σ·√(df/(df−2))).
3. Cuartos de línea = dos piernas de 0.5 stake (convención asiática).
4. Kelly exacto: maximización del crecimiento logarítmico esperado con los 5 resultados posibles.
5. Mercados con overround < 1.0 − 1e-12 se rechazan; si |overround − 1.0| ≤ 1e-12 se devuelve p = 1 / odds sin modificar (fair_odds = decimal_odds, margin_pct = 0.0).
6. Entradas inválidas → `pydantic.ValidationError`; fallos numéricos → `CoreMathError`; condiciones de negocio → stake 0 con cortacircuito.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Push = 0 en líneas enteras | Simple | EV sesgado en líneas enteras | Viola Constitución §2 (soporte exacto de push) |
| Kelly ignorando push | Simple | Sobre/infra-stake en cuartos | Inexacto |

#### Consecuencias
- **Positivas:** EV y stake exactos para todos los tipos de línea.
- **Negativas / costes:** Kelly de cuartos requiere búsqueda de raíz numérica.

#### Impacto en la Constitución
- Artículos afectados: §2. ¿Requiere enmienda? No.

#### Verificación
Casos T01–T12 y tests de invariantes de `specs/01-core-math.md`.

---

## ADR-0003 — Esquemas y aislamiento de configuración multi-liga

- **Estado:** Aceptada (2026-12-21, junto con APROBADA SPEC 02)
- **Fecha:** 2026-12-21
- **Spec relacionada:** `specs/02-league-schemas.md`

#### Contexto
NBA (48 min), Euroliga (40 min) y NCAAB (40 min) requieren configuraciones independientes, estrictas y libres de estado compartido mutable, accesibles desde `adapters/` y `services/` sin invertir dependencias entre capas.

#### Decisión
1. Ubicar el paquete en `backend/leagues/` (`exceptions.py`, `schemas.py`, `loader.py`, `__init__.py`), evitando acoplamiento circular entre `adapters/` y `services/`.
2. Reutilizar directamente `STRICT`, `StakeLimits`, `DistributionFamily`, `DegreesOfFreedom` y `MarketType` de `backend.core_math`.
3. Separar `max_sigma_spread` y `max_sigma_total` por liga y exponer `max_sigma_for_market(market)`.
4. Declarar `StatsProvider` con `API_BASKETBALL = "api_basketball"` y `NBA_API = "nba_api"` para soportar ambos proveedores en Spec 03 sin reabrir Spec 02.
5. Loader YAML *fail-closed* basado exclusivamente en `yaml.SafeLoader`, con rechazo de anclas, alias, merge keys (`<<`), multi-documentos y claves no-string/duplicadas; cero caché global mutable; retorno de `MappingProxyType` y validación de unicidad cruzada entre ligas.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Ubicar `LeagueConfig` dentro de `adapters/` o `services/` | Menos carpetas | Inversión de dependencias entre capas | Acopla `services`↔`adapters` |
| Un único `max_sigma_league` | Un campo menos | Ignora la mayor varianza de Totales frente a Spreads | Calibración subóptima |
| Caché global mutable de configs | Micro-optimización | Riesgo de estado compartido y contaminación en tests | Viola Constitución §2 (aislamiento total) |

#### Consecuencias
- **Positivas:** aislamiento garantizado, límites constitucionales heredados de Spec 01 y soporte tipado para `api_basketball` y `nba_api`.
- **Negativas / costes:** lectura y validación desde disco en cada llamada al loader (coste despreciable para 3 archivos pequeños).

#### Impacto en la Constitución
- Artículos afectados: §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `T01–T08` y `E01–E26` de `specs/02-league-schemas.md`, más `mypy --strict backend/core_math backend/leagues`.

---

## ADR-0004 — Resiliencia compartida, adaptadores de stats y repositorio temporal

- **Estado:** Aceptada (2026-12-21, junto con APROBADA SPEC 03)
- **Fecha:** 2026-12-21
- **Spec relacionada:** `specs/03-stats-adapters.md`

#### Contexto
Las integraciones externas (API-Basketball, NBA Stats, y posteriormente The Odds API y Gemini) requieren control estricto de presupuesto diario, caché con TTL, reintentos acotados, protección absoluta de secretos y una barrera anti-*data-leakage* (`as_of_utc`) reutilizable entre Specs 03, 03b, 04 y 05.

#### Decisión
1. **Persistencia SQLite WAL y presupuesto atómico:** base de datos por defecto en `data/engine.db` con `PRAGMA journal_mode = WAL` y `PRAGMA foreign_keys = ON` (cubierta en `.gitignore` por `data/*.db`, `data/*.db-journal`, `data/*.db-wal` y `data/*.db-shm`); cierre explícito en `finally:` en toda operación. Las tablas `http_response_cache` y `api_usage_log` se operan mediante reserva atómica `BEGIN IMMEDIATE` antes de cada intento físico de red (incluidos reintentos), con `DAILY_API_BASKETBALL_LIMIT=80` (cierre de R2) y `DAILY_NBA_API_LIMIT=80`.
2. **Cliente HTTP y redacción anti-fuga:** `ResilientHttpClient` sobre `httpx.Client` con límites duros `timeout_seconds <= 10.0` y `max_retries <= 2` (backoff exponencial solo en `429`/`5xx`/transitorios). `SecretRedactor` + `SecretRedactingFilter` limpian literales, query params y cabeceras sensibles; todo fallo de transporte se relanza como `raise ExternalAPIError(...) from None` para impedir trazas con URLs crudas.
3. **Configuración segura sin mutación global:** `EnvSettings` con `pydantic.SecretStr`, `mock_mode=True` por defecto y parser propio de `.env` (prohibido `dotenv.load_dotenv()`). Prohibido el fallback silencioso a mock cuando `MOCK_MODE=false`.
4. **Adaptadores concretos y descarte individual en listados:** `ApiBasketballStatsAdapter` (`nba`, `euroleague`, `ncaab`), `NbaStatsHttpAdapter` concreto (exclusivo `LeagueId.NBA`, cero stubs/`NotImplementedError`) y `MockStatsAdapter` desde `tests/fixtures/stats/`. En listados `fetch_games`, un registro upstream corrupto se descarta individualmente emitiendo `WarningCode.MALFORMED_UPSTREAM_RECORD` (sin aprobar datos rotos ni tumbar el lote); en `fetch_game_box_scores(game_id)` se falla cerrado con `AdapterValidationError`.
5. **Repositorio temporal con doble cerrojo:** `StatsHistoryRepository` almacena timestamps en formato canónico UTC fijo de 27 caracteres (`YYYY-MM-DDTHH:MM:SS.ffffffZ`), exige `as_of_utc` tz-aware UTC estricto (`InvalidAsOfUtcError`), aísla por clave primaria compuesta con `league_id` (`LeagueIsolationError`), filtra `tipoff_utc < as_of_utc` en SQL y re-verifica cada fila en Python lanzando `DataLeakageError`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Dejar `NBA_API` como stub con `NotImplementedError` | Menos código inicial | Viola Constitución §1 ("cero código flojo") | Prohibido por Constitución §1 |
| Abortar todo el lote ante un partido `FINAL` corrupto | Simple | Un partido anómalo bloquea toda la jornada sana | Contrario al principio rector §0 |
| `dotenv.load_dotenv()` global | Comodidad | Muta `os.environ` y contamina tests | Dificulta aislamiento determinista |
| Validar Hard Cap solo antes del 1.er intento | Menos queries | Los reintentos `503` pueden rebasar el presupuesto diario | Viola garantía dura de Hard Cap (§4) |

#### Consecuencias
- **Positivas:** infraestructura única reutilizable en Specs 04 y 05, cero fuga de claves, aislamiento estricto por liga y garantía anti-leakage doble (SQL + Python).
- **Negativas / costes:** mayor disciplina en gestión de conexiones SQLite (cierre en `finally:`) y fixtures estructurados para 3 ligas.

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E22` y `T01–T06` de `specs/03-stats-adapters.md`, cobertura ≥ 85 % en `backend/adapters/` y `mypy --strict backend/core_math backend/leagues backend/adapters`.

---

## ADR-0005 — Modelo de proyección causal walk-forward, métricas propias y DGP determinista

- **Estado:** Aceptada (2026-12-21, junto con APROBADA SPEC 03B)
- **Fecha:** 2026-12-21
- **Spec relacionada:** `specs/03b-projection-model.md`

#### Contexto
El motor requiere proyectar `(mu, sigma)` para Spread y Total de forma 100 % aislada por liga (NBA 48 min, Euroliga 40 min, NCAAB 40 min), estrictamente causal respecto a `as_of_utc`, optimizando y evaluando reglas de puntuación propias (NLL y CRPS) bajo validación cronológica *walk-forward*, sin llamadas de red, sin librerías pesadas externas (`scikit-learn`) y con verificación reproducible de mejora frente a un baseline ingenuo.

#### Decisión
1. **Paquete aislado y 100 % offline (`backend/modeling/`):** consume únicamente `LeagueConfig` (Spec 02), `StatsHistoryRepository` (Spec 03) y contratos de `backend.core_math` (Spec 01); declara `"numpy>=1.26,<3.0"` explícitamente en `pyproject.toml`. Prohibidos red, reloj de pared (`datetime.now`), aleatoriedad y cualquier esquema de validación no cronológico (`KFold`, `train_test_split`).
2. **Causalidad reforzada con buffer de finalización (`GAME_COMPLETION_BUFFER = 4 h`):** `FeatureBuilder` exige `as_of_utc <= target.tipoff_utc` y consulta exclusivamente partidos `FINAL` de `target.season` (*season-to-date*) con `tipoff_utc < as_of_utc - 4 h`, evitando filtrar resultados de partidos iniciados antes de `as_of_utc` pero aún no concluidos. Si falta `min_games_played` o `LeagueReference` (`>= 20` team-games), emite `critical_data_complete = False` sin inventar proyecciones (conectando con `CircuitBreaker.MISSING_CRITICAL_DATA`).
3. **Features con decaimiento temporal y calendario:** Four Factors ofensivos/defensivos, `Pace`, `ORtg`, `DRtg` normalizados por `regulation_minutes + 5 * overtime_periods` y `3PAr` agregados con pesos exponenciales `w_k = 0.5**(k / (N_W / 2))`; fatiga con `B2B < 30.0 h`, `3-in-4` (`>= 2` juegos previos en `<= 78 h`) y descanso continuo acotado a `96.0 h` (`4.0` días).
4. **Arquitectura paramétrica por liga:** media `mu` mediante regresión ridge determinista en forma cerrada (`numpy.linalg.solve`, `ridge_alpha = 1.0`, Spread sin intercepto con indicador `h` para antisimetría exacta en sede neutral; Total con intercepto no penalizado) y escala `sigma` log-lineal heterocedástica en `3PAr` y `pace` estimada por MLE (`L-BFGS-B`, `z_clip = 3.0`, `sigma_theta_bound = 0.5`), respetando D2 (`sigma` como parámetro de escala y `df` fijo del YAML en `STUDENT_T`). Emite `model_version` con hash SHA-256 canónico y `features_json` determinista.
5. **Métricas propias y walk-forward expansivo:** NLL continua y CRPS en forma cerrada (Normal y Student-t vía `scipy` en `metrics.py`, verificados contra cuadratura numérica y contra `line_probabilities` en `T06`). Validación *walk-forward* expansiva (`min_train_games = 80`, `test_block_games = 20`) exigiendo `nll_improvement > 0` y `crps_improvement > 0` frente al baseline MLE constante en Spread y Total para las 3 ligas sobre un dataset sintético determinista con SHA-256 verificado en `tests/fixtures/modeling/`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Filtrar solo `tipoff_utc < as_of_utc` sin buffer de 4 h | Usa partidos recién empezados | Fuga temporal real: a mitad de un partido su box score final aún no existe | Viola espíritu de Constitución §0 y §2 |
| Introducir `scikit-learn` / `pandas` | APIs conocidas | Peso extra, stubs parciales bajo `mypy --strict`, superficie de `KFold`/`train_test_split` | Ridge cerrado en `numpy` + `scipy.optimize` es exacto y tipado |
| Intercepto libre en Spread | Implementación uniforme con Total | Rompe antisimetría en sede neutral (`mu(A,B) != -mu(B,A)`) | Incoherencia estructural en canchas neutrales (NCAAB/Final Four) |
| Reabrir Spec 01 para exponer `pdf`/`crps` | Centraliza `scipy.stats` | Rompe inmutabilidad de Spec 01 ya cerrada | Innecesario; `T06` verifica coherencia cruzada D2 |

#### Consecuencias
- **Positivas:** cero fuga temporal incluso intrajornada, antisimetría garantizada en Spread neutral, reproducibilidad exacta byte a byte (`model_version` y fixtures SHA-256) y ejecución rápida offline.
- **Negativas / costes:** las primeras jornadas de temporada quedan con `critical_data_complete = False` hasta alcanzar `min_games_played` y `20` team-games de referencia.

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E22` y `T01–T10` de `specs/03b-projection-model.md`, cobertura ≥ 90 % (líneas y ramas) en `backend/modeling/` y `mypy --strict backend/core_math backend/leagues backend/adapters backend/modeling`.

---

## ADR-0006 — Cliente de cuotas The Odds API v4, de-vigging, emparejamiento determinista y snapshots CLV

- **Estado:** Aceptada (2026-12-21, junto con APROBADA SPEC 04)
- **Fecha:** 2026-12-21
- **Spec relacionada:** `specs/04-odds-client.md`

#### Contexto
El motor necesita ingerir mercados `spreads`, `totals`, `alternate_spreads` y `alternate_totals` desde The Odds API v4 para NBA, Euroliga y NCAAB sin duplicar infraestructura HTTP/caché/presupuesto (Spec 03), eliminar margen delegando en `backend.core_math.devig` (Spec 01), emparejar eventos con partidos sin falsos positivos ni mezcla entre ligas, y registrar snapshots inmutables con `closing_odds` para auditar CLV en Paper Trading (Spec 06) bajo el Hard Cap de `50` llamadas/día UTC.

#### Decisión
1. **Paquete dedicado `backend/odds/` con reutilización estricta:** se crea `backend/odds/` sin modificar Specs 01–03b ni diluir la cobertura de `backend/adapters/`. Toda salida HTTP pasa obligatoriamente por `ResilientHttpClient` (`ExternalProvider.ODDS_API`, `DAILY_ODDS_API_LIMIT=50`, `timeout <= 10s`, máx. `2` reintentos, `SQLiteCacheStore`, `SecretRedactor` + `SecretRedactingFilter` instalado también en `"backend.odds"`). `MockOddsClient` provee fixtures offline en `tests/fixtures/odds/` sin fallback silencioso a mock cuando `MOCK_MODE=false`.
2. **Mercados estándar y alternativos bajo demanda:** `fetch_league_odds` consume `/v4/sports/{sport_key}/odds` (`spreads,totals`, `regions="eu,us"` por defecto, 1 llamada/liga); `fetch_event_alternate_odds` consume `/v4/sports/{sport_key}/events/{odds_event_id}/odds` (`alternate_spreads,alternate_totals`) bajo demanda por evento para proteger el presupuesto diario de 50 llamadas.
3. **Validación cerrada, de-vigging Power y referencia *sharp*:** se descarta individualmente cualquier mercado con cuotas `<= 1.0`, lados incompletos, líneas incompatibles o no múltiplos de `0.25`, `bookmaker_last_update_utc` ausente, `sport_key` de otra liga u `overround < 1.0 - 1e-12` (D5). Se delega el de-vigging en `backend.core_math.devig` (`DevigMethod.POWER` por defecto, `PROPORTIONAL` seleccionable), priorizando casas *sharp* `("pinnacle", "circa", "bookmaker")` con fallback a media de probabilidades limpias de consenso (`SHARP_BOOKMAKER_UNAVAILABLE`) y exposición explícita de mejores cuotas ejecutables por lado.
4. **Emparejamiento determinista sin fuzzy matching:** `normalize_team_name` aplica Unicode `NFKD` sin diacríticos + minúsculas + tabla explícita de alias aislada por `LeagueId`, ventana `|commence_time - tipoff_utc| <= 2 h` y orden estricto Home/Away; cualquier correspondencia `1→N` o `N→1` se descarta con `AMBIGUOUS_GAME_MATCH`.
5. **Persistencia `odds_snapshots` con doble cerrojo `as_of_utc` y cierre pre-partido:** tabla SQLite WAL append-only (`data/engine.db`) con timestamps UTC de 27 caracteres (`fetched_at_utc`, `bookmaker_last_update_utc`), filtrado SQL `< as_of_utc` + re-verificación Python (`DataLeakageError`). La captura de `closing_odds` opera únicamente con `as_of_utc >= tipoff_utc` sobre la ventana `[tipoff_utc - 30 min, tipoff_utc)` (excluyendo cuotas *in-play*) y congela `is_closing = 1` de forma idempotente.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Colocar el cliente dentro de `backend/adapters/` | Menos paquetes | Reabre Spec 03 cerrada y mezcla su puerta de cobertura con Spec 04 | Rompe aislamiento entre specs |
| Emparejamiento con fuzzy matching (Levenshtein / `difflib`) | Cubre variantes no registradas | Alto riesgo de colisiones en NCAAB (`Miami FL` vs `Miami OH`) | Viola Constitución §0 (preferible descartar que emparejar mal) |
| Pedir líneas alternativas para toda la jornada automáticamente | Todo en una llamada de servicio | 10 partidos = 10 llamadas extra, agota rápidamente el Hard Cap de 50/día | Riesgo presupuestario (§4) |
| Permitir cuotas *in-play* como fallback de `closing_odds` | Menos cierres `None` | Contamina el cálculo de CLV con información post-tipoff | Invalida la métrica CLV del Go-Live Gate |

#### Consecuencias
- **Positivas:** cero código duplicado de red/caché/de-vigging, cero fugas de `ODDS_API_KEY`, emparejamiento 100 % auditado y snapshots listos para CLV en Spec 06.
- **Negativas / costes:** equipos con alias nuevos en proveedores externos requieren añadir su entrada explícita a la tabla de alias por liga antes de emparejarse.

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E24` y `T01–T08` de `specs/04-odds-client.md`, cobertura ≥ 85 % (líneas y ramas) en `backend/odds/` y `mypy --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds`.

---

## ADR-0007 — Auditor cualitativo Gemini REST v1beta sobre `ResilientHttpClient.post_json` y veredicto Fail-Safe

- **Estado:** Aceptada (2026-12-21, junto con APROBADA SPEC 05)
- **Fecha:** 2026-12-21
- **Spec relacionada:** `specs/05-gemini-context.md`

#### Contexto
El motor necesita auditar contexto cualitativo (reportes de lesiones, *load management*, noticias y capturas opcionales de alineaciones) usando Gemini API sin vulnerar la separación matemática (Constitución §3), sin exponer `GEMINI_API_KEY`, respetando el Hard Cap `DAILY_GEMINI_API_LIMIT=30` (Constitución §4) y sin duplicar infraestructura HTTP ni sumar dependencias de SDK externos.

#### Decisión
1. **Extensión aditiva `ResilientHttpClient.post_json(...)` (Q1) y cero SDK externo (Q7):** se extrae un helper interno `_request_json(...)` compartido con `get_json(...)` en `backend/adapters/http_client.py` (sin alterar la firma ni el comportamiento de `get_json`) para consumir `POST /v1beta/models/{model}:generateContent` directamente vía `httpx` sobre `ResilientHttpClient` (`ExternalProvider.GEMINI_API`, `DAILY_GEMINI_API_LIMIT=30`, `timeout <= 10s`, máx. `2` reintentos, caché SQLite con `fetched_at_utc` y `ttl_seconds`, `SecretRedactor` + `SecretRedactingFilter` en `"backend.gemini"`). Cero dependencias nuevas en `pyproject.toml`.
2. **Autenticación blindada y modelo validado (Q2):** `GEMINI_API_KEY` viaja exclusivamente en la cabecera `x-goog-api-key` (nunca en URL, query params, prompts, `cache_identity`, logs, SQLite ni excepciones). Modelo por defecto `DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"`, validado contra `^[a-zA-Z0-9._-]+$`.
3. **Structured Outputs multimodales y cortafuegos cuantitativo (Q4, Q5):** `GeminiAuditRequest` y `GeminiContextReport` son contratos Pydantic v2 `STRICT` (`extra="forbid"`) sin ningún campo ni dependencia cuantitativa (cuotas, probabilidades, líneas, `EV%`, `stake`). Se aceptan imágenes opcionales `image/png`, `image/jpeg` o `image/webp` (`1 <= len <= 4_194_304` bytes) verificando *magic bytes*, y la caché usa SHA-256 sin almacenar blobs base64. Se exige `finishReason == "STOP"`, rechazo de `NaN`/`Inf` y se invalida `qualitative_flag="clear"` si existen `red_flags` o `load_management_risk="high"`.
4. **Guardia de invocación y máquina de estados Fail-Safe (Q3, Q6):** se lanza `GeminiInvocationBlockedError` (`0` llamadas/escrituras) si `math_passed=False` y `manual_override=False`; con `manual_override=True` se audita solo para inspección humana manteniendo `DESCARTAR`. En `resolve_signal_verdict`: `BLOCK → DESCARTAR`, `CAUTION → REVISION_MANUAL`, `CLEAR → APROBAR` únicamente con datos frescos y sin bloqueo. Cualquier fallo (`429`/`5xx`/`4xx`, timeout, JSON corrupto, violación de esquema, caché *stale* o Hard Cap en llamada nº 31) degrada limpiamente a `REVISION_MANUAL` (o `DESCARTAR` si `math_passed=False`), nunca a `APROBAR`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Instalar SDK `google-genai` | Wrappers oficiales de alto nivel | Añade dependencia pesada y dificulta pasar por `ResilientHttpClient`/caché SQLite/Hard Cap | Duplica cliente HTTP e incumple Q7 |
| Cliente HTTP paralelo en `backend/gemini/` | No toca `backend/adapters/http_client.py` | Duplica lógica de caché, Hard Cap, backoff y redacción | Riesgo de divergencia en seguridad y costos |
| Permitir `APROBAR` con caché *stale* bajo Hard Cap | Más señales aprobadas | Aprueba señales con contexto potencialmente desactualizado | Viola Constitución §0 y §3 |
| Mapear `BLOCK` a `REVISION_MANUAL` | Deja toda decisión al humano | Suaviza una bandera explícita de bloqueo cualitativo | Constitución §0: preferible descartar ante riesgo claro |

#### Consecuencias
- **Positivas:** cero dependencias nuevas, reutilización total del blindaje de Spec 03, garantía estructural de que ningún fallo ni campo cuantitativo inyectado produce `APROBAR`, y desarrollo costo \$0 con `MockGeminiClient`.
- **Negativas / costes:** una respuesta cacheada expirada o bajo Hard Cap exige revisión humana aunque el reporte previo dijera `CLEAR`; el límite de imagen es `4 MiB`.

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §3, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E22` y `T01–T08` de `specs/05-gemini-context.md`, cobertura ≥ 85 % (líneas y ramas) en `backend/gemini/` y `mypy --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini`.

---

## ADR-0008 — Orquestador Paper Trading, libro SQLite inmutable con triggers, Go-Live Gate y API FastAPI

- **Estado:** Aceptada (2026-12-21, junto con APROBADA SPEC 06)
- **Fecha:** 2026-12-21
- **Spec relacionada:** `specs/06-paper-trading.md`

#### Contexto
Una vez cerradas las capas puras y de adaptadores (Specs 01, 02, 03, 03b, 04 y 05), el sistema necesita orquestar señales de principio a fin respetando estrictamente causalidad temporal (`as_of_utc`), aislamiento por liga, cortacircuitos de riesgo reales, regla de invocación de Gemini y auditoría contable inmutable (Constitución §0–§4), además de exponer una API REST FastAPI segura que alimente la interfaz de Spec 07.

#### Decisión
1. **Separación en `backend/services/` y `backend/api/` (Q1, Q7):** `backend/services/` concentra orquestación (`SignalOrchestrator`), liquidación exacta, métricas aisladas, Go-Live Gate y `PaperTradingRepository`. `backend/api/` expone 11 endpoints REST `/api/v1/...` sobre FastAPI (`fastapi>=0.115,<1.0`, `uvicorn>=0.30,<1.0`, `python-multipart>=0.0.9,<1.0`) con contenedor inyectable `AppContainer` y handlers HTTP que redactan secretos vía `SecretRedactor`.
2. **Libro SQLite *append-only* con triggers y auditoría separada (Q5):** `paper_trading_signals` persiste el snapshot constitucional completo y usa triggers SQLite `BEFORE DELETE` (`trg_pt_signals_no_delete`) y `BEFORE UPDATE` (`trg_pt_signals_immutable_snapshot`) que permiten una única escritura de cierre/liquidación (`OLD.settled_at_utc IS NULL`). Las ejecuciones manuales posteriores de Gemini se registran en `manual_gemini_audits` sin mutar señales históricas.
3. **Stake efectivo vs. recomendado y banca base `100.0` (Q3, Q4):** se persisten `recommended_stake_pct` (salida cruda de Spec 01) y `stake_pct` efectivo (`decision.stake_pct` solo si `verdict == APROBAR`; `0.0` en `REVISION_MANUAL` o `DESCARTAR`). Equity y drawdown cronológico se calculan sobre `PAPER_BANKROLL_BASE_UNITS = 100.0` usando únicamente señales liquidadas con `settled_at_utc < as_of_utc`.
4. **CLV, Log-Loss binario ponderado, calibración y Go-Live Gate (Q2, Q6):** `clv_pct = 100 * (decimal_odds / closing_fair_odds - 1)`. Log-Loss binario ponderado de 5 estados (`WIN: 1.0/1`, `HALF_WIN: 0.5/1`, `PUSH: 0.0`, `HALF_LOSS: 0.5/0`, `LOSS: 1.0/0`) comparando `p_model = 1 / fair_odds` vs. `market_fair_prob`. Curva de calibración de `10` bins + ECE y tabla append-only `league_calibration_reviews` para `calibration_reviewed=True`. Estado `LISTA_PARA_OPERAR` exigiendo simultáneamente las 4 condiciones del Go-Live Gate.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Validar inmutabilidad solo en Python | Menos DDL SQL | Un script SQL directo podría alterar snapshots o re-liquidar | Triggers SQLite blindan el invariante en motor |
| Mezclar `manual_gemini_audits` dentro de `paper_trading_signals` | Una sola tabla | Obliga a hacer `UPDATE` sobre `gemini_json` y `verdict` | Viola inmutabilidad absoluta del snapshot |
| Calcular drawdown sobre todas las liquidaciones sin `as_of_utc` | Query más simple | Introduce *lookahead bias* en simulaciones históricas | Viola Constitución §2 (`as_of_utc`) |

#### Consecuencias
- **Positivas:** trazabilidad contable inviolable a nivel de BD, separación limpia dominio/HTTP lista para Spec 07, cero exposición de secretos en respuestas FastAPI y cobertura cruzada algebraica con Spec 01.
- **Negativas / costes:** añade 3 dependencias de API (`fastapi`, `uvicorn`, `python-multipart`) a `pyproject.toml`; la liquidación y la revisión de calibración son operaciones explícitas append-only.

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §3, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E24` y `T01–T08` de `specs/06-paper-trading.md`, cobertura ≥ 90 % (líneas y ramas) en `backend/services/` y `backend/api/`, y `mypy --strict` sobre los 8 paquetes.

---

## ADR-0009 — Stack frontend vanilla ESM sin bundler, composición web FastAPI y tests nativos Node v26

- **Estado:** Aceptada (2026-12-21, junto con APROBADA SPEC 07)
- **Fecha:** 2026-12-21
- **Spec relacionada:** `specs/07-frontend-ui.md`

#### Contexto
Cerrado el backend completo (Specs 01–06), el **Riesgo R3** exigía definir el stack de `frontend/` antes de implementar la interfaz web sobre los 11 endpoints `/api/v1/...`. La auditoría real del entorno local detectó `C:\Program Files\nodejs\node.exe v26.13.1` con test runner nativo (`--test`, `--experimental-test-coverage`), `npm.ps1` bloqueado por la `ExecutionPolicy` de PowerShell (`UnauthorizedAccess`), y soporte nativo de `mimetypes` en Python 3.12 para `.mjs` → `text/javascript` y `.css` → `text/css`. La Constitución (§0, §1, §3, §4) prohíbe dependencias innecesarias, llamadas externas desde el navegador, exposición de `.env`/claves y modificaciones sobre snapshots o paquetes cerrados.

#### Decisión
1. **Frontend vanilla sin bundler ni `npm` (Q1, Q6):** HTML5 semántico + CSS3 vanilla (cero CDN/fuentes externas) + ES Modules JavaScript (`.mjs` en `frontend/js/`, cero `package.json` y cero `node_modules`). Interfaz visible en español preservando literalmente los enums exactos del backend (`EN_PRUEBAS`, `LISTA_PARA_OPERAR`, `APROBAR`, `REVISION_MANUAL`, `DESCARTAR`, `nba`/`euroleague`/`ncaab`, `spread`/`total`).
2. **Paquete aditivo de composición `backend/web/` (Q2):** `backend/web/` (`app.py`, `runtime.py`, `__init__.py`) envuelve `backend.api.create_app(container)`, registra defensivamente `mimetypes.add_type("text/javascript", ".mjs", strict=False)`, sirve `GET /` (`frontend/index.html`) y monta `frontend/` en `/assets` sin tocar ninguno de los 8 paquetes cerrados de Specs 01–06 ni añadir dependencias a `pyproject.toml`.
3. **Runtime dual estricto `MOCK_MODE` (Q3):** con `MOCK_MODE=true`, `build_runtime_container` siembra SQLite de forma idempotente desde `tests/fixtures/modeling/{league}`, usa `MOCK_CLOCK_UTC = 2027-07-17T16:00:00.000000Z` y lee partidos programados, cuotas principales/alternativas y reportes Gemini desde `tests/fixtures/web/` (costo \$0, cero red externa). Con `MOCK_MODE=false`, prohíbe cualquier fallback silencioso a fixtures mock y responde HTTP `503 model_unavailable` si no existe modelo persistido.
4. **CSP estricta y guardias anti-engaño (Q5):** cabecera `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'` más `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` y `X-Frame-Options: DENY`. La UI escapa todo contenido dinámico (`escapeHtml`), aplica fail-safe a `REVISION_MANUAL` (`sanitizeSafeVerdict`) y `EN_PRUEBAS` (`evaluateSafeReadiness`), y solo invoca rutas relativas `/api/v1/...` (`assertRelativeApiPath`).
5. **Estrategia de tests nativa (Q4):** tests unitarios puros con `node --test --experimental-test-coverage` (`>= 80 %` líneas, ramas y funciones sobre los 6 módulos puros de `frontend/js/`, excluyendo `app.mjs` que queda cubierto por el smoke E2E offline `tests/test_web_e2e.py` con `TestClient` en `MOCK_MODE=true`).

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| React / Vue + Vite + Vitest | Ecosistema de componentes | Exige `npm`, `node_modules` y paso de build; choca con `npm.ps1` bloqueado en PowerShell | Complejidad y fricción operativa innecesarias |
| Streamlit / HTMX | Menos JS manual | Streamlit duplica servidor fuera de FastAPI; HTMX acopla plantillas al backend | Dificulta CSP estricta, multipart y tests offline |

#### Consecuencias
- **Positivas:** cero dependencias Python/JS nuevas, arranque local instantáneo con `uvicorn`, CSP `'self'` real, cobertura de ramas medida nativamente por Node v26 y 100 % de aislamiento respecto a Specs 01–06.
- **Negativas / costes:** requiere disciplina explícita de `escapeHtml` en los renderers puros (mitigada por tests `E06`/`T05` y escáner estático `T08`).

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §3, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E20` y `T01–T08` de `specs/07-frontend-ui.md`, cobertura Node `>= 80 %` (líneas, ramas y funciones) en `frontend/js/` (excluyendo `app.mjs`), cobertura `backend/web >= 85 %` + regresión de los 8 paquetes backend y `mypy --strict` sobre los 9 paquetes.

---

## ADR-0010 — Pipeline operativo en vivo: ingesta masiva NBA (`/leaguegamelog`), puente canónico de 30 franquicias, persistencia atómica y recarga en caliente

- **Estado:** Aceptada (2026-12-21, junto con APROBADA SPEC 08)
- **Fecha:** 2026-12-21
- **Spec relacionada:** `specs/08-live-pipeline.md`

#### Contexto
Cerradas las Specs 01–07, el diagnóstico real de `data/engine.db` (`1 359 872` bytes) confirmó `games = 0` y `team_box_scores = 0`, mientras `http_response_cache` conserva `1 387` partidos NBA `2024-2025` de `API-Basketball /games` (`1 316 FT`, `70 AOT`, `1 CANC`, incluyendo 4 equipos All-Star `7322–7325` sin valor de temporada regular ni box scores). Asimismo, la auditoría de `NbaStatsHttpAdapter` (`backend/adapters/stats_nba_api.py`, Spec 03 cerrada) identificó que espera columnas pre-normalizadas, consume `/boxscoretraditionalv2` a 1 llamada por partido (~1 230 llamadas) y omite cabeceras estándar de `stats.nba.com`. Por último, `FeatureBuilder._pair_and_compute_metrics` (`backend/modeling/features.py:234-240`) exige exactamente 2 filas `team_box_scores` por cada partido `FINAL` almacenado en `games`, y `backend/web/runtime.py` mantenía `_live_model_provider` en fallo fijo y `_live_games_provider` devolviendo `()`.

#### Decisión
1. **Aislamiento en `backend/pipeline/` sin reabrir Specs 01–06 (`Q1`):** toda la ingesta real, mapeo canónico, entrenamiento walk-forward, persistencia atómica y CLI `python -m backend.pipeline` (`argparse`, cero dependencias nuevas en `pyproject.toml`) residen en `backend/pipeline/`. Fuera de este paquete solo se actualiza `_build_live_container` (y parámetro opcional `models_dir`) en `backend/web/runtime.py` y se añade `data/models/` a `.gitignore`.
2. **Estrategia diferenciada por liga e invariante de cero `FINAL` huérfanos (`Q5`):** NBA utiliza `NbaLeagueGameLogIngestor` (`GET /leaguegamelog`, 1 sola llamada HTTP por temporada regular con cabeceras estándar de `stats.nba.com`, emparejamiento estricto `"vs."`/`"@"` por `GAME_ID`). Euroliga, NCAAB y el respaldo de NBA usan `ApiBasketballIngestor` por lotes reanudables capped en `min(--max-calls, remaining_hard_cap)` con soporte `--from-cache-only` y enriquecimiento desde `GameRecord` padre cuando el payload omita campos. Para respetar la invariante de `FeatureBuilder`, `ingest-schedule` persiste únicamente partidos no-`FINAL`, mientras que la ingesta histórica persiste cada `FINAL` junto con sus 2 `team_box_scores` (descartando All-Star `7322–7325`, filas huérfanas y anomalías).
3. **`api_basketball_team_id` como `team_id` canónico NBA y reconciliación de `tipoff_utc` (`Q2`, `Q3`):** diccionario estático inmutable de las 30 franquicias NBA (`132–161` ↔ `1610612737–1610612766` ↔ tricodes oficiales `ATL`–`WAS`), persistiendo `api_basketball_team_id` para coincidir 1:1 con `/games` de `API-Basketball`. Los `tipoff_utc` (y `game_id`) de `/leaguegamelog` se reconcilian primero en memoria contra partidos `API-Basketball` cacheados/persistidos; solo sin cruce se usa el fallback determinista `YYYY-MM-DDT23:00:00Z` registrado en `tipoff_fallback_count`.
4. **Puerta de calidad `beats_baseline` y persistencia atómica (`Q4`):** `train-model` corre 100 % offline, exige `walk_forward_report.beats_baseline == True` (o flag explícito `--allow-below-baseline` auditado en el JSON y visible en `status`) y escribe `PersistedModelArtifact` (`STRICT` + `artifact_sha256` canónico) vía archivo temporal en el mismo directorio + `flush` + `os.fsync` + `os.replace`.
5. **Recarga en caliente fail-closed y `models_dir` derivado (`Q6`):** en `_build_live_container`, `models_dir` por defecto se deriva como `env.sqlite_db_path.parent / "models"` (producción: `data/models/`; tests: `<tmp_path>/models/`, evitando contaminación cruzada). `_live_model_provider` cachea por `(st_mtime_ns, st_size)`, recarga automáticamente tras re-entrenamientos CLI, re-verifica `fit_as_of_utc <= cutoff` incluso en *cache hit* (`DataLeakageError`) y falla cerrado con `ModelUnavailableError` ante ausencia, corrupción, `artifact_sha256` alterado o desacuerdo con `LeagueConfig`. `_live_games_provider` consulta exclusivamente partidos `scheduled` de `data/engine.db`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Modificar `NbaStatsHttpAdapter` dentro de Spec 03 | Menos archivos | Reabre Spec 03 cerrada y mantiene el coste de `/boxscoretraditionalv2` (1 llamada/partido) | Rompe aislamiento SDD y agota el Hard Cap |
| Usar `tricode` (`"DEN"`, `"LAL"`) como `team_id` NBA | Legible en SQL directo | Obliga a traducir todos los `/games` de API-Basketball y rompe coincidencia directa 1:1 | Mayor superficie de error que `api_basketball_team_id` |
| Persistir partidos `FINAL` sin box scores en `ingest-schedule` | Poblar tabla `games` más rápido | Rompe `FeatureBuilder._pair_and_compute_metrics` (`FINAL` requiere exactamente 2 box scores) | Riesgo directo de fallos en entrenamiento/inferencia |
| Fijar `models_dir = REPO_ROOT / "data" / "models"` siempre | Constante global simple | Contamina tests aislados (`tests/test_web_e2e.py`) en cuanto existan modelos reales locales | Rompe reproducibilidad hermética de la suite |

#### Consecuencias
- **Positivas:** temporada NBA completa en 1 llamada HTTP, cero `FINAL` huérfanos, cero fugas temporales ni contaminación entre ligas/tests, recarga de modelos sin reiniciar `uvicorn`, cero dependencias nuevas y trazabilidad completa de calidad (`beats_baseline` + `artifact_sha256`).
- **Negativas / costes:** `/leaguegamelog` depende de la aceptación de cabeceras estándar por `stats.nba.com` desde la IP local (mitigado por el respaldo reanudable de `ApiBasketballIngestor`); el fallback `23:00:00Z` introduce menor precisión intrajornada para descansos cuando no existe cruce con API-Basketball (auditado explícitamente en `tipoff_fallback_count`).

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E20` y `T01–T08` de `specs/08-live-pipeline.md`, cobertura `>= 90 %` (líneas y ramas) en `backend/pipeline/`, regresión intacta de los 9 paquetes backend y Node v26 (`>= 80 %`), y `mypy --strict` sobre los 10 paquetes backend.

---

## ADR-0011 — Ingestor público ESPN para NBA (`espn_ingestor.py`), extensión `espn_tricode` y detección de `errors` en API-Basketball

- **Estado:** Aceptada (2026-12-22, junto con APROBADA SPEC 08B)
- **Fecha:** 2026-12-22
- **Spec relacionada:** `specs/08b-espn-ingestor.md`

#### Contexto
La verificación real realizada el `2026-12-22` demostró dos bloqueos en las fuentes previstas por Spec 08 para la temporada activa NBA `2026-2027`: `stats.nba.com/stats/leaguegamelog` sufre timeout de lectura (`3 × 10 s` sin respuesta HTTP), y el plan gratuito de `API-Basketball` restringe las consultas a las temporadas `2022–2024` (`RESULTS: 0`, `ERRORS: {'plan': 'Free plans do not have access to this season, try from 2022 to 2024.'}`), además de que `ApiBasketballIngestor` ignoraba el campo `errors` emitiendo `warnings: []`. En contraste, los endpoints públicos sin clave de ESPN para NBA (`/apis/site/v2/sports/basketball/nba/scoreboard`, `/summary?event=<id>` y `/teams?limit=50`) respondieron `HTTP 200` en `143–310 ms`, trajeron partidos `STATUS_SCHEDULED` de hoy (`2026-2027`), las **30** franquicias oficiales y todos los campos contables exigidos por `TeamBoxScoreRecord`. Adicionalmente, ESPN devolvió `HTTP 400` ante rangos `dates=YYYYMMDD-YYYYMMDD`, obligando a consultar día a día.

#### Decisión
1. **Reutilización de `ExternalProvider.NBA_API` sin reabrir Spec 03 (`Q1`):** `EspnStatsIngestor` (`backend/pipeline/espn_ingestor.py`) reutiliza `ResilientHttpClient` y `SQLiteCacheStore` bajo `ExternalProvider.NBA_API` con claves de caché disjuntas (`/apis/site/v2/...`), preservando intactos `backend/adapters/`, `len(ExternalProvider) == 4` y `WarningCode`.
2. **Proveedor predeterminado `auto -> espn` para NBA en CLI (`Q2`, `Q5`):** con `--league nba --provider auto`, tanto `ingest-history` (default `--days 60` hasta ayer UTC) como `ingest-schedule` (default `--days 2`: hoy y mañana UTC) seleccionan `espn`, manteniendo `nba_api` y `api_basketball` seleccionables explícitamente.
3. **Presupuesto local para la carga inicial (`Q3`):** se sube `DAILY_NBA_API_LIMIT=600` únicamente en el `.env` local (sin modificar `.env.example` ni código) para absorber la primera carga (~`460–510` llamadas); las corridas posteriores consumen solo ~`10–15/día` gracias al TTL de `30` días para históricos inmutables y a la omisión de `completed_ids`.
4. **Identidad `espn_{event_id}`, `espn_tricode` y mapeo contable exacto (`Q4`):** se añade `espn_tricode` (`^[A-Z]{2,4}$`) al catálogo estático de las 30 franquicias (`GS`, `NO`, `NY`, `SA`, `UTAH`, `WSH` más las 24 idénticas) resolviendo siempre a `api_basketball_team_id`. Se usa `game_id = espn_{event_id}` para transiciones idempotentes `SCHEDULED → FINAL`, `totalTurnovers` para `turnovers` (fallback a `turnovers` solo si falta `totalTurnovers`) y `overtime_periods = max(0, period - 4)`.
5. **Detección explícita de `errors` en `ApiBasketballIngestor` (`Q6`):** cuando `root.get("errors")` sea un `dict` o `list` no vacío en `/games` o `/games/statistics/teams`, emitir `AdapterWarning(code=WarningCode.MALFORMED_UPSTREAM_RECORD, provider=ExternalProvider.API_BASKETBALL, message="API-Basketball upstream error: ...")` truncado a 500 caracteres.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Añadir `ExternalProvider.ESPN` en Spec 03 | Proveedor separado en cuotas | Reabre `backend/adapters/` cerrada y rompe `len(providers) == 4` en tests E2E | Viola aislamiento SDD (`Q1`) |
| Pagar plan `API-Basketball` | Un solo proveedor histórico | Coste recurrente antes de validar el sistema en Paper Trading real | Innecesario habiendo ESPN pública (`HTTP 200`, 143–310 ms) |
| Importar CSVs manuales | Cero llamadas HTTP | Fricción diaria manual y sin partidos `scheduled` automáticos | Menor automatización y mantenibilidad |
| Consultar rangos `dates=YYYYMMDD-YYYYMMDD` | Menos llamadas a `/scoreboard` | ESPN responde `HTTP 400` | No soportado por el API real de ESPN |

#### Consecuencias
- **Positivas:** temporada NBA `2026-2027` desbloqueada sin costo de API ni dependencias nuevas, cero `FINAL` huérfanos, TTL largo (30 días) para históricos inmutables, errores de plan de `API-Basketball` visibles y compatibilidad 1:1 con `api_basketball_team_id`.
- **Negativas / costes:** la primera carga histórica requiere ~`460–510` llamadas rápidas a ESPN y el endpoint público no cuenta con SLA contractual (mitigado por caché persistente de 30 días, reintentos y conservación de `nba_api`/`api_basketball`).

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E14` y `T01–T06` de `specs/08b-espn-ingestor.md`, cobertura `>= 90 %` (líneas y ramas) en `backend/pipeline/`, regresión intacta de los 10 paquetes backend y Node v26 (`>= 80 %`), y `mypy --strict` sobre los 10 paquetes.

---

## ADR-0012 — Interfaz intuitiva con divulgación progresiva, endpoint aditivo de partidos programados y `explainers.mjs`

- **Estado:** Aceptada (2026-12-22, junto con APROBADA SPEC 09)
- **Fecha:** 2026-12-22
- **Spec relacionada:** `specs/09-intuitive-ui.md`

#### Contexto
La interfaz de Spec 07 expuso toda la información técnica simultáneamente (tablas, KPIs, cuotas, calibración y formularios) sin capa introductoria para personas sin experiencia previa en apuestas deportivas. Adicionalmente, la auditoría real previa a Spec 09 detectó dos huecos de contrato: `backend/api/routes.py` expone 11 endpoints pero carece de `GET /api/v1/leagues/{league_id}/games`, y `SignalRecord` solo expone `game_id` (sin `home_team_name`, `away_team_name` ni parámetros crudos `(mu, sigma)`). Por último, la Constitución (§0, §1, §3, §4) exige mantener intactos los enums exactos del backend, la CSP `'self'`, cero dependencias externas y la inmutabilidad de Specs 01–06.

#### Decisión
1. **Endpoint aditivo de solo lectura en `backend/web/app.py` (`Q1` Opción B):** se agrega `GET /api/v1/leagues/{league_id}/games` (query opcional `as_of_utc`, modelos `STRICT` `ScheduledGameSummary` y `ScheduledGamesResponse`, filtrado `league_id`, `status == SCHEDULED`, `tipoff_utc >= cutoff`, orden `(tipoff_utc, game_id)`, cero llamadas externas, HTTP `404` liga inexistente y `422` `as_of_utc` inválido/naive) delegando en `container.games_provider(...)`. Specs 01–06 y `backend/pipeline/` quedan intactos y `backend/web/` conserva exactamente `3` archivos `.py`.
2. **Módulo puro `frontend/js/explainers.mjs` (`Q2`):** se separa toda la traducción humana determinista (`Spread`/`Over`/`Under` en líneas `.5`, `.0`, `.25`, `.75` y alternativas), el cálculo visual de banca de práctica, el resumen en 1 frase, el parseo defensivo de `features_json`/`gemini_json`, las tarjetas de Modo Simple, la barra global compacta y el glosario desplegable en un 7.º módulo puro JS (`10` archivos en `frontend/`, actualizando `assert len(fe_files) == 10` en `tests/test_web_e2e.py`).
3. **Preferencias estrictamente locales en `localStorage` (`Q3`, `Q4`):** se persisten únicamente la banca de práctica, el símbolo visual compacto (`$`, `€`, `u`, por defecto `$` siempre acompañado de `(práctica)`) y la última pestaña activa bajo la clave `"bve_ui_prefs_v1"` con botón `"Limpiar"`; cero datos del backend ni secretos, y manejo seguro si `localStorage` está bloqueado o corrupto.
4. **Divulgación progresiva y alertas compactas (`Q5`, `Q6`):** en **Modo Simple** se muestran primero las tarjetas `APROBAR` y `REVISION_MANUAL` visibles, agrupando las `DESCARTAR` dentro de un `<details>` colapsado (`"Ver partidos descartados (N)"`), y cada tarjeta incluye un `<details>` nativo *"Más información / ¿Por qué?"* (declarando con honestidad si `(μ, σ)` no viene en el snapshot). La barra superior en **Modo Simple** permanece compacta (modo real/mock, `EN_PRUEBAS`/`LISTA_PARA_OPERAR`, y alertas solo si hay `cap_reached === true` o `warnings`), manteniendo el desglose numérico completo de los 4 proveedores en **Panel Avanzado**.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| No añadir `GET /games` (`Q1` Opción A) | Cero cambios en Python | No permite elegir partidos con nombres reales antes de lanzar `/analyze/slate` ni mostrar nombres reales en tarjetas | Peor experiencia para principiantes |
| Añadir `GET /games` en `backend/api/routes.py` | Agrupa los endpoints en `backend/api/` | Reabre Spec 06 cerrada sin necesidad | `backend/web/app.py` ya compone `create_app` |
| Mantener `9` archivos sin `explainers.mjs` | No toca `assert len(fe_files)` | Mezcla traducciones/glosario con `formatters.mjs` y `renderers.mjs`, dificultando pruebas focalizadas | Menor cohesión modular (`Q2`) |
| Persistir preferencias en memoria solamente | Sin código de `localStorage` | El usuario tendría que reescribir su banca de práctica y pestaña en cada recarga | Fricción innecesaria (`Q3`) |
| Mostrar `DESCARTAR` desplegadas junto a `APROBAR` | Todo visible sin clic | Satura al usuario principiante con jugadas que no aplican | Contradice divulgación progresiva (`Q5`) |

#### Consecuencias
- **Positivas:** curva de aprendizaje drásticamente menor sin perder ningún dato técnico, nombres reales de equipos en selector y tarjetas, cero dependencias nuevas (`npm`/bundler/CDN), CSP `'self'` intacta y aislamiento total respecto a Specs 01–06 y `backend/pipeline/`.
- **Negativas / costes:** `frontend/` pasa de `9` a `10` archivos y el cálculo de banca de práctica solo muestra montos cuando `verdict === "APROBAR"` (por diseño conservador).

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §3, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E18` y `T01–T07` de `specs/09-intuitive-ui.md`, cobertura Node v26 `>= 80 %` (líneas, ramas y funciones) sobre los 7 módulos puros de `frontend/js/`, cobertura `backend/web >= 85 %` (líneas y ramas), regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.

---

## ADR-0013 — Reporte automático de lesiones NBA desde ESPN, `InjuryAwareSignalOrchestrator` y visibilidad en Modo Simple

- **Estado:** Aceptada (2026-12-22, junto con APROBADA SPEC 10)
- **Fecha:** 2026-12-22
- **Spec relacionada:** `specs/10-espn-injuries.md`

#### Contexto
En operación real (`MOCK_MODE=false`), `SignalOrchestrator` omitía a Gemini cuando no se suministraba `news_text` manual, enviando las líneas con ventaja matemática a `REVISION_MANUAL` sistemáticamente. La verificación real de solo lectura (`2026-12-22`) demostró que `GET /apis/site/v2/sports/basketball/nba/injuries` responde `HTTP 200` (`1.31 MB`, `29` equipos, `117` lesiones activas) con `shortComment`/`longComment` de alto valor en **1 sola llamada HTTP**, pero **sin `abbreviation`** a nivel de equipo (solo `id` `"1"`–`"30"` y `displayName` como `"LA Clippers"`), y omite equipos sanos como Miami Heat (`id="14"`). Por su parte, `/summary?event=<id>` sí trae `team.abbreviation` y `details.*`, pero carece de `shortComment`/`longComment` y exige 1 llamada por partido.

#### Decisión
1. **Arquitectura sin reabrir Specs 01–06 (`Q1`):** se implementa `InjuryAwareSignalOrchestrator(SignalOrchestrator)` en `backend/pipeline/espn_injuries.py`, conectado en `backend/web/runtime.py`, más el endpoint aditivo `GET /api/v1/leagues/{league_id}/injuries` en `backend/web/app.py` (conservando `len(py_files) == 3`, `AppContainer` y Specs `01–06` intactos).
2. **`/injuries` como fuente principal + `espn_team_id` (`Q2`):** se añade `espn_team_id` (`"1"`–`"30"`) y `resolve_nba_by_espn_team_id` al catálogo estático de 30 franquicias en `backend/pipeline/canonical_teams.py`, además de un parser opcional reutilizable para el bloque `injuries` de `/summary`.
3. **TTL corto y doble guardia `as_of_utc` (`Q3`):** `INJURIES_CACHE_TTL_SECONDS = 1200` (20 min) reutilizando `ResilientHttpClient` y `SQLiteCacheStore` bajo `ExternalProvider.NBA_API` (`len(ExternalProvider) == 4`). Solo se consulta ESPN en vivo si `abs(now_utc - as_of_utc) <= 2 h`, y toda entrada con `updated_at_utc > as_of_utc` se filtra y re-verifica en Python (`DataLeakageError`).
4. **Inyección cualitativa, partidos sanos y fail-safe (`Q4`, `Q5`):** en snapshot fresco con `0` bajas para ambos equipos se inyecta la nota explícita `"Sin bajas reportadas por ESPN..."` para permitir que Gemini emita `APROBAR`. Si ESPN falla o la caché está *stale*/degradada, se muestra advertencia en UI pero **NO** se auto-inyecta contexto vencido a Gemini (degrada a `REVISION_MANUAL` salvo `news_text` manual).
5. **Alcance NBA y Modo Simple (`Q6`):** soporte automático inicial para `LeagueId.NBA` (`euroleague`/`ncaab` retornan `source="unsupported_league"`, `teams={}` sin error); en **Modo Simple**, badge compacto en la tarjeta y listas local/visitante dentro de `<details>` *"Más información / ¿Por qué?"*, manteniendo exactamente `10` archivos en `frontend/`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Modificar `backend/services/` y `backend/api/` | Inyección directa en `SignalOrchestrator` | Reabre Spec 06 ya cerrada y altera `AppContainer` | Rompe aislamiento SDD (`Q1`) |
| Consultar `/summary?event=<id>` por partido | Incluye `team.abbreviation` y posición | Pierde `shortComment`/`longComment` y gasta N llamadas/jornada | Menor contexto y mayor consumo (`Q2`) |
| Auto-inyectar caché *stale* a Gemini | Menos `REVISION_MANUAL` durante caídas | Riesgo de aprobar partidos con lesiones desactualizadas | Viola Constitución §0 y §3 (`Q5`) |
| Dejar `news_text=None` en partidos sanos frescos | Lógica mínima | Fuerza `REVISION_MANUAL` aunque ESPN confirme plantillas completas | Fricción innecesaria en operación real (`Q4`) |

#### Consecuencias
- **Positivas:** enriquecimiento cualitativo automático a costo \$0, `1` llamada cada `20` min para toda la NBA, cero cambios en Specs `01–06`, cero impacto en `(μ, σ)`/`EV%`/`stake`, degradación segura sin tumbar análisis y visibilidad clara para principiantes.
- **Negativas / costes:** `/injuries` solo cubre NBA en esta spec (Euroliga/NCAAB quedan pendientes de fuente gratuita equivalente) y pesa `~1.31 MB` antes de normalizar (mitigado por el TTL de `20` min).

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §3, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E16` y `T01–T07` de `specs/10-espn-injuries.md`, cobertura `backend/pipeline >= 90 %`, `backend/web >= 85 %`, Node v26 `>= 80 %` (líneas, ramas y funciones) sobre los 7 módulos puros de `frontend/js/`, regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.

---

## ADR-0014 — Modelo v2 causal (SOS Ridge, forma reciente rápida, 30 arenas NBA, matchups), regularización por mercado y ablación offline

- **Estado:** Aceptada (2026-12-23, junto con APROBADA SPEC 11)
- **Fecha:** 2026-12-23
- **Spec relacionada:** `specs/11-model-v2-features.md`

#### Contexto
En el entrenamiento real `v1` sobre los `419` partidos `FINAL` de NBA `2026-2027` en `data/engine.db`, **Spread** superó fácilmente al baseline incluso con regularización baja (`ridge_alpha = 1.0`, `nll_improvement ≈ +0.0407`), mientras que **Total** requirió una contracción fuerte (`ridge_alpha = 100.0`) para obtener una mejora modesta (`+0.006245` NLL, `+0.146712` CRPS). Además, el `data/models/nba.json` `v1` actual está firmado con `artifact_sha256` sobre el esquema exacto de `ModelHyperparams`, y `SignalOrchestrator` (`backend/services/orchestrator.py`, Spec 06 cerrada) instancia `FeatureBuilder(repository=..., league_config=...)` sin argumentos extra ni conciencia de versiones de features.

#### Decisión
1. **Solver SOS con Ridge cerrado determinista (`Q1`):** `backend/modeling/sos.py` resuelve en cada corte temporal (`< as_of_utc - 4 h`) dos sistemas Ridge SPD cerrados (`numpy.linalg.solve`, `O(T³)`, `sos_ridge_alpha = 10.0`, equipos en orden lexicográfico) para estimar `ortg_sos`, `drtg_sos`, `beta_hca` y `pace_sos`, generando `s_margin_sos` (antisimétrico) y `s_total_sos` (simétrico).
2. **Forma reciente rápida como momentum adicional (`Q2`):** en vez de alterar el validador `WindowStats.half_life_games == window_games / 2.0` de `v1`, se añade un perfil exponencial rápido (`recency_half_life_games = 3.0`) expresado como momentum `fast - long` para Spread (`delta_net_momentum`, `delta_ff_momentum`) y Total (`sum_pace_momentum`, `sum_scoring_env_momentum`).
3. **Catálogo estático de 30 arenas NBA sin ciclo de paquetes (`Q3`):** `backend/modeling/arenas.py` define `NBA_ARENAS` indexado por `api_basketball_team_id` (`"132"`–`"161"`, `ALTITUDE_HIGH_M = 1200 m` para `DEN` y `UTA`, husos estándar). Distancia Haversine, cambio de huso y altitud degradan limpiamente a `0.0` / `False` en sede neutral, Euroliga y NCAAB, mientras `road_trip_length` permanece activo en las 3 ligas.
4. **Ablación offline y puerta estricta `beats_v1` (`Q4`):** `backend/pipeline/ablation.py` y `python -m backend.pipeline ablate-model` evalúan de forma 100 % offline las 6 variantes base (`v1_baseline_model`, `v2_plus_sos`, `v2_plus_recency`, `v2_plus_travel`, `v2_plus_matchups`, `v2_all`) más `v2_winning_subset` si exactamente `2` o `3` familias individuales mejoran `combined_nll` frente a `v1`. Solo promueve si `beats_baseline == True`, `combined_nll(v2) < combined_nll(v1)` y `combined_crps(v2) < combined_crps(v1)`, permitiendo elegir el mejor subconjunto ganador.
5. **Regularización independiente por mercado (`Q5`):** `ModelHyperparams` añade `ridge_alpha_spread` y `ridge_alpha_total` opcionales (heredando `ridge_alpha` si son `None`) y configurables explícitamente en `train-model` y `ablate-model`, evitando grids ciegos sobre el conjunto de prueba.
6. **Compatibilidad transparente con Spec 06 y SHA-256 `v1` (`Q6`):** `FeatureBuilder` calcula `v2_features` automáticamente cuando `critical_data_complete=True` (con guarda anti-skew train/serve en `project(...)`), `model_version` amplía su regex a `v[12]` verificando coherencia con `feature_version`, y `ModelHyperparams` usa `@model_serializer` retrocompatible para emitir únicamente las 3 claves `v1` cuando todos los campos nuevos están en sus defaults, preservando exacto el `artifact_sha256` del `data/models/nba.json` `v1` existente sin tocar Specs `01–07`, `09` ni `10`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Iteración fija tipo KenPom para SOS | Cercano a la literatura clásica | Sin unicidad garantizada ni convergencia en 1 paso | Ridge SPD es convexo, único y determinista (`Q1`) |
| Reemplazar `half_life_games` de `WindowStats` `v1` | Menos campos | Rompe el validador de Spec 03b y hashes `v1` | Viola retrocompatibilidad (`Q2`) |
| Importar `canonical_teams.py` desde `backend/modeling/` | Reutiliza el listado de 30 IDs | Crea dependencia cíclica `modeling -> pipeline` | `backend/modeling/arenas.py` mantiene capas limpias (`Q3`) |
| Forzar `v2_all` en promoción | Regla única | Familias ruidosas pueden degradar un mercado | Seleccionar el mejor subconjunto ganador mejora generalización (`Q4`) |
| Barrido automático de grid de alphas dentro de `ablate-model` | Automatiza tuning | Riesgo de sobreajuste al set de prueba *walk-forward* | Alphas explícitos por CLI preservan rigor científico (`Q5`) |
| Editar `SignalOrchestrator` o romper SHA-256 `v1` | Esquema plano único | Reabre Spec 06 cerrada e invalida `data/models/nba.json` | `@model_serializer` + `FeatureBuilder` automático mantienen cero regresiones (`Q6`) |

#### Consecuencias
- **Positivas:** mayor expresividad causal (`sos`, `recency`, `travel`, `matchups`), regularización desacoplada Spread vs. Total, validación científica reproducible antes de promover `v2`, cero APIs nuevas, cero dependencias nuevas y compatibilidad byte-a-byte con `v1` y Specs `01–10`.
- **Negativas / costes:** el vector de features de `v2_all` aumenta de `6/6` a `16/17` (mitigado por Ridge y ablación de subconjuntos) y las arenas de Euroliga/NCAAB quedan pendientes de coordenadas verificadas (mitigado por degradación neutra `0.0` y `road_trip_length` activo).

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E14` y `T01–T08` de `specs/11-model-v2-features.md`, cobertura `>= 90 %` líneas y ramas en `backend/modeling/` y `backend/pipeline/`, regresión intacta de los otros 8 paquetes backend y Node v26 (`>= 80 %`), `mypy --strict` sobre los 10 paquetes y escáner AST anti-`KFold` en verde.

---

## ADR-0015 — Auto-liquidación idempotente, captura pre-tipoff de cuotas de cierre (CLV), rutina `daily-sync` y exposición read-only de movimiento de línea

- **Estado:** Aceptada (2026-12-23, junto con APROBADA SPEC 12)
- **Fecha:** 2026-12-23
- **Spec relacionada:** `specs/12-auto-settle-clv.md`

#### Contexto
Con el pipeline en vivo y el modelo `v2` (`nba-ridge-logsigma-v2-9896696c35ef`) ya activos en `MOCK_MODE=false`, avanzar hacia las `200` señales aprobadas liquidadas del **Go-Live Gate** exige eliminar la liquidación manual partido por partido y capturar cuotas de cierre reales pre-tipoff sin exceder el Hard Cap diario de `The Odds API` (`DAILY_ODDS_API_LIMIT=15`). Las primitivas de inmutabilidad (`PaperTradingRepository.settle_signal` con triggers SQLite), liquidación de 5 estados (`settle_signal_outcome`), métricas (`build_metrics_report`), emparejamiento determinista (`match_odds_events_to_games`) y congelación de línea (`capture_closing_line`, `CLOSING_WINDOW = 30 min`) ya existen en Specs `04` y `06`, pero faltaba su orquestación diaria por CLI y la exposición de movimiento de línea en la UI.

#### Decisión
1. **Solo `APROBAR` por defecto en `settle-signals` (`Q1`):** `backend/pipeline/settlement_sync.py` pagina completamente sobre `SignalStatus.OPEN` filtrando `verdict = SignalVerdict.APROBAR` (las únicas que alimentan equity, drawdown y Go-Live Gate), dejando `--all-verdicts` como flag explícito.
2. **Guardia estricta de estados y tiempo (`Q2`):** únicamente se liquidan partidos `FINAL` con marcador válido sin empate y `as_of_utc >= game.tipoff_utc`; `SCHEDULED`, `POSTPONED` y `CANCELLED` se omiten limpiamente con conteos y advertencias visibles. Re-ejecuciones son 100 % idempotentes (`SignalAlreadySettledError` contabilizado como `already_settled`).
3. **Cero `CLV%` sintético ante cambio de línea (`Q3`):** `backend/pipeline/closing_odds.py` reutiliza la convención `_internal_c` de Spec 06 para reportar `line_taken -> closing_line`, `line_move_favorable_pts` y `direction` (`favorable | unfavorable | flat | unavailable`) para las 4 selecciones, manteniendo **`clv_pct = None`** si no existe snapshot exacto de cierre en `line_taken`.
4. **Resiliencia de `daily-sync` y protección de cuota (`Q4`):** `backend/pipeline/daily_sync.py` ejecuta `(a) ingest-history` → `(b) settle-signals` → `(c) ingest-schedule` → `(d) Go-Live Gate` (`paper_repo.build_metrics_report`). Aunque `ingest-history` quede parcial por Hard Cap o fallo upstream (`exit code 2`), la liquidación offline y el resumen Go-Live se ejecutan igual. `capture-closing-odds` queda **desactivado por defecto** dentro de `daily-sync` (activable solo con `--capture-closing`) para cuidar el tope diario de `15` llamadas.
5. **Exposición read-only en API y UI (`Q5` Opción A):** se agrega `GET /api/v1/leagues/{league_id}/line-movements` en `backend/web/app.py` (`len(py_files) == 3`, `0` llamadas externas) delegando en `compute_league_line_movements(...)`, y se muestra `linea_tomada -> linea_cierre (±pts)` + `CLV%` en Panel Avanzado y `<details>` *"Más información / ¿Por qué?"* manteniendo `len(fe_files) == 10`.
6. **Aislamiento total (`Q6`):** toda la nueva lógica vive en `backend/pipeline/` (+ `backend/web/app.py` y `frontend/` por `Q5`), con **cero cambios** en Specs `01–06`, cero migraciones SQLite y cero dependencias nuevas.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Liquidar todos los veredictos por defecto | Cierra toda la tabla | Mezcla señales descartadas/manuales en el flujo operativo diario | `--all-verdicts` cubre ese caso explícito (`Q1`) |
| Interpolar `closing_fair_odds` cuando cambia la línea | Más valores de `CLV%` | Introduce supuestos de distribución no observados en mercado | Viola rigor anti-engaño (`Q3`) |
| Invocar `The Odds API` siempre en `daily-sync` | Todo en un solo paso | Gasta cuota fuera de la ventana pre-tipoff de `30 min` | `--capture-closing` protege el tope de `15/día` (`Q4`) |
| Abortar `daily-sync` ante fallo de ingesta | Falla rápido | Deja partidos ya presentes en SQLite sin liquidar | Ejecutar pasos offline garantiza avance (`Q4`) |
| Dejar Spec 12 solo CLI (`Q5` Opción B) | Cero cambios en `web`/`frontend` | Obliga a abrir terminal para revisar movimiento de línea | Opción A aporta visibilidad con `0` archivos extra (`Q5`) |

#### Consecuencias
- **Positivas:** cierre diario en 1 comando (`daily-sync`), avance auditado hacia `200` señales, `0` `CLV%` fabricados, protección estricta del presupuesto de `The Odds API`, visibilidad directa del movimiento de línea en UI y cero regresiones sobre Specs `01–06`.
- **Negativas / costes:** `capture-closing-odds` sigue requiriendo ejecución dentro de la ventana de `30 min` previa al tipoff (programable externamente por el usuario; sin cron embebido en `uvicorn`).

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E16` y `T01–T07` de `specs/12-auto-settle-clv.md`, cobertura `backend/pipeline >= 90 %`, `backend/web >= 85 %`, Node v26 `>= 80 %` (líneas, ramas y funciones) sobre los 7 módulos puros de `frontend/js/`, regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.

---

## ADR-0016 — Calendario de partidos futuros (UTC), sincronización explícita ESPN desde UI (`POST /games/refresh`) y traducción amigable de partidos sin cuotas

- **Estado:** Aceptada (2026-12-26, junto con APROBADA SPEC 12B)
- **Fecha:** 2026-12-26
- **Spec relacionada:** `specs/12b-schedule-calendar-ui.md`

#### Contexto
Tras desplegar Spec 12 (`05189e8`) y el hotfix de `as_of_utc` (`721ac6a`), el usuario solo podía consultar en **Modo Simple** los partidos futuros previamente descargados por CLI (`ingest-schedule`), sin poder filtrar por fecha ni refrescar la cartelera desde el navegador. Además, al seleccionar un partido programado con varios días de anticipación, la ausencia de cuotas abiertas en `The Odds API` devolvía un `404 not_found` técnico poco claro para un usuario no experto. Se requiere añadir navegación de calendario y sincronización bajo demanda desde ESPN (`$0`) manteniendo intactas Specs `01–06`, CSP `'self'`, `len(py_files) == 3`, `len(fe_files) == 10` y el bloqueo absoluto de red en `MOCK_MODE=true`.

#### Decisión
1. **Ventana por defecto `days = 5` (API `1..7`) (`Q1`):** el botón *"Actualizar calendario"* solicita `days = 5` días a partir de `start_date` (o hoy UTC), acotado estrictamente en backend a `[1, 7]` para cubrir casi una semana NBA con `<= 5` llamadas a ESPN (`0` si ya están cacheadas en SQLite).
2. **Inferencia determinista de temporada NBA (`Q2`):** `infer_nba_season(...)` lee la temporada más reciente registrada para `nba` en `games` de `data/engine.db` (o en el modelo persistido `data/models/nba.json` si aún no hay partidos), y solo si ambos faltan aplica la regla determinista `YYYY-(YYYY+1)` si `mes >= 8`, sino `(YYYY-1)-YYYY`.
3. **Protección de cuota para `euroleague` y `ncaab` (`Q3`):** en `MOCK_MODE=false`, `POST /api/v1/leagues/{league_id}/games/refresh` devuelve `source="unsupported_league"` con `0` llamadas a `API-Basketball` y los partidos ya guardados en SQLite + aviso claro.
4. **Convención UTC estricta y claridad en UI (`Q4`):** el selector nativo `<input type="date">` en Paso 2 de Modo Simple filtra días calendario **UTC** con etiqueta visible `Fecha (UTC)`, alineado con `as_of_utc` y Constitución §2, mostrando fecha/hora exactas en cada opción del desplegable. Un helper puro `formatFriendlyApiError(error)` traduce `404 not_found` (*`No unambiguous odds event matched game`*) a un aviso en español indicando que las casas aún no abrieron líneas para ese partido futuro.
5. **Aislamiento arquitectónico (`Q5`):** toda la lógica de sincronización y degradación reside en el módulo aditivo `backend/pipeline/schedule_refresh.py` (+ contratos `STRICT` en `backend/pipeline/contracts.py` y re-exports en `backend/pipeline/__init__.py`). El filtrado `date`/`days` en `GET /api/v1/leagues/{league_id}/games` y el endpoint `POST /api/v1/leagues/{league_id}/games/refresh` se registran directamente en `backend/web/app.py` (`len(py_files) == 3`), manteniendo `len(fe_files) == 10` y **cero cambios** en Specs `01–06`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Refrescar automáticamente ESPN al abrir `/` | Datos siempre frescos sin clic | Consume cuota diaria inesperadamente en cada recarga y añade latencia al arranque | El refresco explícito con botón protege el Hard Cap y mantiene `/` instantáneo |
| Invocar `API-Basketball` desde `POST /games/refresh` para Euroliga/NCAAB | Unifica el botón para las 3 ligas | Arriesga agotar el plan gratuito / fallar por temporadas bloqueadas | `source="unsupported_league"` preserva cuota y comunica con claridad (`Q3`) |
| Usar zona horaria local del navegador en `<input type="date">` | Coincide con la fecha local del usuario | Diverge de `as_of_utc`, SQLite y los endpoints UTC, dificultando trazabilidad y tests deterministas | UTC estricto con etiqueta `Fecha (UTC)` mantiene coherencia constitucional (`Q4`) |
| Incorporar librería de calendario JS externa | Vistas mensuales avanzadas | Rompe CSP `'self'`, añade dependencias/bundlers y viola `len(fe_files) == 10` | `<input type="date">` nativo cubre el caso sin dependencias |

#### Consecuencias
- **Positivas:** exploración y actualización del calendario de 1–7 días desde la UI sin terminal, `$0` de coste adicional (cero llamadas a `The Odds API`/`Gemini`/`API-Basketball`), degradación segura ante Hard Cap o fallos de ESPN, mensajes amigables en español para partidos futuros sin cuotas y cero regresiones sobre Specs `01–12`.
- **Negativas / costes:** el usuario debe recordar que los partidos nocturnos NBA en América pueden caer en el día calendario UTC siguiente (mitigado por la etiqueta `Fecha (UTC)` y la fecha/hora completa en cada opción del desplegable).

#### Impacto en la Constitución
- Artículos afectados: §0, §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E12` y `T01–T06` de `specs/12b-schedule-calendar-ui.md`, cobertura `backend/pipeline >= 90 %`, `backend/web >= 85 %`, Node v26 `>= 80 %` (líneas, ramas y funciones) sobre los 7 módulos puros de `frontend/js/`, regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.

---

## ADR-0017 — Soporte NCAAB en vivo vía ESPN (`_EspnLeagueProfile`), IDs dinámicos D1 y reutilización de `ExternalProvider.NBA_API`

- **Estado:** Aceptada (2026-12-27, junto con APROBADA SPEC 13)
- **Fecha:** 2026-12-27
- **Spec relacionada:** `specs/13-ncaab-espn-live.md`

#### Contexto
La verificación real de solo lectura realizada el `2026-12-27` (`3` llamadas a ESPN, `0` a `The Odds API`) confirmó que los endpoints públicos de ESPN para baloncesto universitario masculino (`/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard?groups=50&limit=200` y `/summary?event=<id>`) responden `HTTP 200` con `season.year=2027` (`2026-2027`): un sábado típico (`2026-12-19`) devolvió `89` partidos `STATUS_FINAL`, `21` en sede neutral (`neutralSite: true`), `periods: {2: 86, 3: 3}` (2 mitades reglamentarias de 20 min → `overtime_periods = max(0, period - 2)`), y `172` participaciones D1 con `conferenceId` frente a `6` rivales no-D1 con `conferenceId: null`. Además, `/summary?event=401921675` (*Gonzaga Bulldogs at Michigan State Spartans*, sede neutral, `74–76`) expone exactamente el mismo esquema contable que ESPN NBA y ambas entradas validaron `TeamBoxScoreRecord` (`STRICT`). Por último, `team.displayName` (`"Gonzaga Bulldogs"`) coincide carácter por carácter con el formato `"School Mascot"` de `The Odds API`, ya cubierto por `backend/odds/matcher.py` (`NFKD` + alias explícitos).

#### Decisión
1. **Reutilización de `ExternalProvider.NBA_API` y aislamiento total en `backend/pipeline/` (`Q1`):** las consultas NCAAB comparten el presupuesto diario `DAILY_NBA_API_LIMIT` bajo claves de caché SQLite disjuntas (`/apis/site/v2/sports/basketball/mens-college-basketball/...`), manteniendo **cero cambios** en Specs cerradas `01–06`, `backend/web/` (`len(py_files) == 3`), `frontend/` (`len(fe_files) == 10`), `pyproject.toml`, `.env.example` y esquema SQLite.
2. **Fases de temporada NCAAB (`Q2`):** aceptar `season.type in (2, 3)` (temporada regular + torneos de conferencia / March Madness / NIT) rechazando exhibiciones `type == 1`, mientras NBA mantiene `season.type == 2`.
3. **Filtro estricto División I (`Q3`):** exigir `conferenceId` presente y no vacío en **ambos** equipos en `/scoreboard` para excluir partidos frente a rivales D2/D3/NAIA limpiamente (`return None`, sin contaminar `records_discarded` ni emitir warnings espurios).
4. **Identificadores dinámicos sin catálogo estático (`Q4`):** usar `game_id="espn_ncaab_{event_id}"`, `team_id="espn_ncaab_{team_id}"` (`^\d+$`) y `team_name = team.displayName` (fallback `shortDisplayName`), evitando mantener un catálogo cerrado de ~360 equipos D1.
5. **Perfil por defecto `auto -> espn` y actualización de UI (`Q5`):** resolver `--league ncaab --provider auto` a `espn` en `ingest-history`, `ingest-schedule` y `daily-sync`; generalizar `infer_league_season` (preservando `infer_nba_season`); habilitar `refresh_league_schedule` (`POST /api/v1/leagues/ncaab/games/refresh`) para `ncaab` sin editar `backend/web/` ni `frontend/`; dejar `euroleague` en `api_basketball`/`unsupported_league`; y actualizar las 4 aserciones previas listadas en §6 de Spec 13 para que `euroleague` o `--provider api_basketball` sigan cubriendo esas ramas.
6. **Carga inicial reanudable por lotes (`Q6`):** no modificar `.env.example`; poblar el histórico inicial de NCAAB en lotes (`--days` / `--max-calls`) aprovechando el TTL inmutable de `30` días y la omisión automática de `completed_ids`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Añadir `ExternalProvider.ESPN_NCAAB` en Spec 03 | Presupuesto separado por liga | Reabre `backend/adapters/` cerrada y rompe `len(ExternalProvider) == 4` | Viola aislamiento SDD (`Q1`) |
| Mantener un catálogo estático de ~360 equipos D1 | Validación por lista cerrada | Alta fricción por ascensos/cambios de conferencia y nombres entre temporadas | `conferenceId` + ID numérico ESPN cubren D1 limpiamente (`Q3`, `Q4`) |
| Incluir rivales D2/D3/NAIA en SQLite | Más partidos por fecha | Distorsiona Ratings/SOS/Pace al mezclar ligas de nivel distinto sin líneas en `The Odds API` | Filtro D1 estricto mejora calidad del modelo (`Q3`) |
| Aceptar solo `season.type == 2` en NCAAB | Simetría estricta con NBA | Excluye torneos de conferencia y March Madness (`type == 3`) | `type in (2, 3)` captura toda competición oficial (`Q2`) |

#### Consecuencias
- **Positivas:** NCAAB queda operativa en vivo (`$0`) de punta a punta (ingesta, calendario en UI, entrenamiento `Student-t df=5.0` / `40 min`, ablación y auto-liquidación) con cero cambios fuera de `backend/pipeline/`, preservando `euroleague` y `nba` intactos.
- **Negativas / costes:** un sábado pico de `80–150` partidos consume más llamadas iniciales que una jornada NBA, mitigado por lotes reanudables, caché inmutable de `30` días y omisión de `completed_ids`. Las lesiones automáticas ESPN (Spec 10) siguen siendo exclusivas de NBA.

#### Impacto en la Constitución
- Artículos afectados: §0, §2, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E12` y `T01–T06` de `specs/13-ncaab-espn-live.md`, cobertura `backend/pipeline >= 90 %`, `backend/web >= 85 %`, Node v26 `>= 80 %` (líneas, ramas y funciones) sobre los 7 módulos puros de `frontend/js/`, regresión intacta de los 10 paquetes backend y `mypy --strict` sobre los 10 paquetes.

---

## ADR-0018 — Riel de cordura de mercado, anclaje bayesiano, deduplicación y tope por partido (`GuardedSignalOrchestrator`)

- **Estado:** Aceptada (2026-12-28, junto con APROBADA SPEC 14)
- **Fecha:** 2026-12-28
- **Spec relacionada:** `specs/14-market-sanity-and-per-game-cap.md`

#### Contexto
La auditoría forense de solo lectura sobre `data/engine.db` (NBA `2026-2027`, `0` llamadas API) descartó errores de signo en `spread away` o inversión local/visitante, pero evidenció 3 problemas estructurales en modo real (`MOCK_MODE=false`):
1. **Concentración por partido y líneas duplicadas:** `3 656` filas en `paper_trading_signals` corresponden a solo `32` partidos (`64` pares `(game_id, market)`), con `4–8` líneas principales por mercado y hasta `50` filas por `5` líneas tras re-ejecuciones. En `3` jornadas distintas un único partido consumió el `6.00 %` diario completo (`3 302` de `3 515` señales `DESCARTAR` golpearon `daily_exposure_exhausted`).
2. **Discrepancias extremas frente al mercado *sharp*:** sobre `180` líneas únicas de Spread en partidos `FINAL`, `45` (`25.0 %`) tuvieron `EV > 15 %` (máx. `+60.67 %`), y sobre `240` líneas de Total, `42` (`17.5 %`) superaron `EV > 15 %` (máx. `+45.30 %`). El `96.7 %` de los spreads con `EV >= 3 %` eran *underdogs* (`+`).
3. ***Over-shrinkage* en `mu_spread` y calibración:** en el barrido *walk-forward* causal (`454` `FINAL`, `326` elegibles, `v2_plus_sos`, `ridge_alpha_total = 300.0`), el óptimo fue `ridge_alpha_spread = 50.0` (`S_NLL = 4.03400`, `S_CRPS = 7.56442`, `comb_NLL = 8.37772`), pero `cal_slope` permaneció `>= 1.76` en toda la malla. Con blending bayesiano sobre `420` líneas únicas en partidos `FINAL`, `Spread` pasó de `Log-Loss 0.70125` (`w = 1.00`, peor que el mercado `0.69938`) a `0.68877` (`w = 0.25` lineal, `0` líneas `> 15 %` EV) y `Total` obtuvo `0.68016 < 0.69341` (`w = 0.35` lineal, `0` líneas `> 15 %` EV).

#### Decisión
1. **Aislamiento total sin reabrir Specs `01–06` (`Q1`):** implementar toda la lógica nueva en `backend/pipeline/market_sanity.py` (`GuardedSignalOrchestrator(InjuryAwareSignalOrchestrator)`), `backend/pipeline/contracts.py`, `ablation.py`, `cli.py`, `backend/web/runtime.py` y `frontend/js/explainers.mjs`, manteniendo **cero cambios** en Specs `01–06`, `configs/leagues/*.yaml` y el esquema/triggers SQLite. Los datos forenses (`SanityGuardAudit`) se persisten inmutablemente dentro de `raw_odds_json["sanity_guard"]`.
2. **Deduplicación, ranking, tope por partido y guardia anti-re-análisis (`Q2`):** deduplicar determinísticamente por `(market, is_alternate, selection)` eligiendo la mejor línea por `(ev_eff.ev_pct, decimal_odds, is_sharp, -abs(sel_line), bookmaker_key)`; ordenar por `ev_eff.ev_pct` descendente; limitar la exposición por partido y día UTC a `max_game_exposure_fraction = 0.02` (`NBA`/`Euroliga`) y `0.015` (`NCAAB`); y bloquear re-análisis del mismo lado ya `APROBAR` en el mismo día UTC (`DUPLICATE_SIDE_BLOCKED`, sin invocar Gemini).
3. **Riel de cordura de `EV%` (`Q3`):** con `max_sane_ev_pct = 15.0 %` (`>` estricto), impedir `APROBAR` automático degradando a `REVISION_MANUAL` con `stake_pct = 0.0` (conservando `recommended_stake_pct`), manteniendo la invocación a Gemini cuando haya contexto para respetar `BLOCK -> DESCARTAR`.
4. **Blending bayesiano exacto (`Q4`):** usar espacio `LINEAR` por defecto con `blend_weight_spread = 0.25` y `blend_weight_total = 0.35`, soportando también `LOG_ODDS`, reconstruyendo `OutcomeProbabilities` 100 % válidas para Spec 01 (`ppf` analítico / fallback en `.5` y `scipy.optimize.brentq` monótono en `.0`/`.25`/`.75`), y exponer el subcomando offline `evaluate-blend` en CLI para re-calibrar al crecer la muestra.
5. **Runtime unificado y diagnóstico *walk-forward* (`Q5`):** activar `GuardedSignalOrchestrator` tanto en `live` como en `mock` en `backend/web/runtime.py`; añadir `--alpha-spread-grid` y métricas OOS (`spread_oos_mu_std`, `spread_oos_max_abs_mu`, `spread_calibration_slope`) en `ablate-model`; y tras implementar Spec 14, re-entrenar `data/models/nba.json` con `v2_plus_sos` a `50 / 300` bajo las puertas `beats_baseline and beats_v1`.
6. **Transparencia defensiva en UI (`Q6`):** actualizar `frontend/js/explainers.mjs` (`len(fe_files) == 10`, CSP `'self'`, anti-XSS y retrocompatibilidad con snapshots sin `sanity_guard`) para mostrar la razón clara en español ante discrepancia extrema o bloqueo por partido/duplicado y el contraste `p_model_raw` vs. `p_effective` dentro de `<details>` *"Más información / ¿Por qué?"*.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Enmendar Specs `01`, `02` y `06` con columnas SQLite y YAML nuevos | Campos nativos en `SignalRecord` y `LeagueConfig` | Reabre 3 specs cerradas, exige migración SQLite y riesgo de regresión en `tests/` previos | `SanityGuardAudit` en `raw_odds_json["sanity_guard"]` logra inmutabilidad total sin migraciones (`Q1`) |
| Solo reducir `ridge_alpha_spread` sin blending bayesiano | Un solo cambio de hiperparámetro | `a_s < 25` empeora NLL/CRPS fuera de muestra y `cal_slope >= 1.76` mantiene EVs artificiales > 40 % | El blending reduce Log-Loss por debajo del mercado y elimina discrepancias irreales (`Q4`) |
| Omitir Gemini cuando salta el riel `EV > 15 %` | Ahorra llamadas API puntuales | Pierde la oportunidad de detectar una lesión grave y clasificar como `DESCARTAR` (`BLOCK`) | Invocar Gemini cuando hay contexto preserva la seguridad `BLOCK -> DESCARTAR` (`Q3`) |
| Usar `LOG_ODDS` por defecto en vez de `LINEAR` | Ligeramente menor Log-Loss en `0.15–0.35` | `Spread w=0.25` en `LOG_ODDS` aún deja `2` líneas `> 15 %` EV (`max +16.83 %`) vs. `0` en `LINEAR` | `LINEAR` es más interpretable y produce `0` líneas `> 15 %` (`LOG_ODDS` sigue soportado, `Q4`) |
| Dejar `frontend/` intacto | Menos cambios | El usuario no vería por qué se degradó una señal con `EV > 15 %` ni el blending aplicado | `explainers.mjs` aporta transparencia con `0` archivos extra (`Q6`) |

#### Consecuencias
- **Positivas:** elimina la concentración del `6.00 %` diario en un solo partido, evita ruido de líneas/re-análisis duplicados, bloquea aprobaciones automáticas ante discrepancias extremas (`> 15 %` EV), mejora el `Log-Loss` frente al mercado en ambos mercados de NBA y preserva inmutabilidad forense + cero regresiones sobre Specs `01–06`.
- **Negativas / costes:** los pesos `0.25 / 0.35` provienen de una muestra preliminar (`420` líneas únicas en partidos `FINAL`), por lo que deben re-auditarse con `evaluate-blend` al acumular más datos antes de alcanzar el Go-Live Gate (`>= 200` señales `APROBAR` liquidadas). El solver `brentq` en líneas `.0`/`.25`/`.75` añade un coste CPU despreciable (sub-milisegundo).

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §3, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E14` y `T01–T07` de `specs/14-market-sanity-and-per-game-cap.md`, los 13 checks del DoD (`node --test` `>= 80 %` L/R/F, `pytest` completo con los 10 umbrales de cobertura por ramas y `mypy --strict` sobre los 10 paquetes), `evaluate-blend` read-only sobre `data/engine.db` y promoción verificada de `data/models/nba.json` (`v2_plus_sos` a `50 / 300`).

---

## ADR-0019 — Modo Alta Probabilidad (`>= 67 %`) con Líneas Alternativas, Techo de Vig y Protección de Cuota The Odds API

- **Estado:** Aceptada (2026-12-29, junto con APROBADA SPEC 15)
- **Fecha:** 2026-12-29
- **Spec relacionada:** `specs/15-high-probability-alternate-lines.md`

#### Contexto
La auditoría técnica y matemática realizada sobre `backend/odds/`, `backend/core_math/devig.py`, `backend/pipeline/market_sanity.py`, `backend/api/` y `configs/leagues/` evidenció 4 hechos concretos:
1. **`fetch_event_alternate_odds` sin uso en vivo:** `TheOddsApiClient.fetch_event_alternate_odds(...)` existe en `backend/odds/client.py`, pero `backend/api/routes.py` solo consulta mercados principales (`spreads,totals`). En `MOCK_MODE=true`, `tests/fixtures/web/*/alternate_odds.json` solo cubre el evento `*-web-1`.
2. **Coste en créditos de The Odds API v4 (`DAILY_ODDS_API_LIMIT=15` / `500` créditos mes):** `/v4/sports/{sport}/events/{eventId}/odds` factura `(# mercados devueltos) × (# regiones)` créditos por evento no cacheado (`~4` con `"eu,us"`, `~2` con `"eu"` o `"us"`), mientras `api_usage_log` cuenta `1` fila por llamada HTTP. Recorrer jornadas completas sin caché ni tope agotaría rápidamente la cuota gratuita.
3. **De-vig asimétrico sin techo de *overround*:** verificado con `backend.core_math.devig` que `DevigMethod.POWER` es superior a `PROPORTIONAL` en cuotas asimétricas con margen razonable (`1.45/2.85`, `vig 4.05 %`, `+1.00 pp`; `1.38/3.20`, `vig 3.71 %`, `+1.12 pp`). Sin embargo, `backend/odds/normalizer.py` carece de cota superior de *overround*: en casas *soft* abusivas (`13.29 %–14.66 %` de margen), `POWER` eleva `p_fav` `+3.44` a `+4.31 pp` y contamina el blending bayesiano de Spec 14 (`65–75 %` de peso al mercado).
4. **Realidad matemática de `EV >= min_ev_pct`:** con blending de Spec 14 (`w_spread = 0.25`, `w_total = 0.35`), una cuota *sharp* única `1.45` con `+10 pp` de desacuerdo crudo produce `p_blended = 0.6978` y `EV = +1.18 % < 2.0 %` (no califica). Las señales legítimas surgen principalmente por *line shopping* (`1.50` vs. *sharp* `0.6728` + `+5 pp` → `p_blended = 0.6853`, `EV = +2.79 %`, `0.25x Kelly = 1.40 %`) o ventaja calibrada fuerte.

#### Decisión
1. **Aislamiento total sin reabrir Specs `01–06` (`Q1`):** implementar toda la lógica en `backend/pipeline/high_prob_alternates.py` (+ contratos `STRICT` en `backend/pipeline/contracts.py` y re-exports en `__init__.py`) y registrar únicamente 2 endpoints aditivos en `backend/web/app.py` (`GET /api/v1/leagues/{league_id}/high-prob/budget` y `POST /api/v1/leagues/{league_id}/analyze/high-prob`), manteniendo `len(py_files) == 3`, `len(fe_files) == 10`, cero cambios en Specs `01–06`, `configs/leagues/*.yaml`, `.env.example`, `pyproject.toml` ni esquema SQLite (`HighProbFilterAudit` embebido en `raw_odds_json["high_prob_filter"]` junto a `"sanity_guard"`).
2. **Doble puerta matemática unificada por liga (`Q2`):** en `HighProbPolicy`, exigir simultáneamente `p_blended = 1.0 / fair_odds(probs_eff) >= 0.67` y `ev_pct_effective >= league_config.min_ev_pct` (`NBA: 2.0 %`, `Euroliga: 2.5 %`, `NCAAB: 3.0 %`), habilitando NCAAB sin editar `configs/leagues/ncaab.yaml` y dejando intacto el Modo Estándar (`0.70/2.5 %`, `0.72/3.0 %`, `null/null`).
3. **Filtro de *vig* y consenso limpio (`Q3`):** conservar `DevigMethod.POWER`, descartar cuotas alternativas con `overround > 1.08 + OVERROUND_TOL` (`> 8.0 %` margen) y reconstruir `MarketConsensus` exclusivamente con cuotas filtradas, exigiendo `>= 2` casas *soft* limpias cuando falte casa *sharp* (`pinnacle`, `circa`, `bookmaker`).
4. **Protección estricta de cuota (`Q4`):** fijar `alternate_regions = "eu"` por defecto (configurable a `"us"` o `"eu,us"`) para gastar `~2` créditos/evento manteniendo Pinnacle como referencia *sharp*, `max_events = 2` por defecto (tope duro `3`), `daily_quota_reserve = 2` llamadas protegidas por día UTC y `alternate_cache_ttl_seconds = 1800` (`30 min`), con inspección previa de caché SQLite para servir hits con `0` llamadas HTTP y `0` créditos.
5. **Combinación con líneas principales y persistencia selectiva (`Q5`):** evaluar también líneas principales que cumplan `>= 67 %` y `EV >= min_ev_pct`, deduplicar por `(market, selection)`, bloquear lados duplicados entre Modo Estándar y Alta Probabilidad el mismo día UTC (`max_game_exposure_fraction` combinado `<= 2.0 %` / `1.5 %`), aplicar el riel `EV > 15.0 %` y Gemini (fail-safe `BLOCK -> DESCARTAR`), y persistir en `paper_trading_signals` únicamente las líneas calificadas (reportando los descartes en `quota_summary`).
6. **UX transparente y fixtures `MOCK_MODE=true` (`Q6`):** añadir selector **Estándar** vs **Alta Probabilidad (`>= 67 %`)** en Paso 2 de `Modo Simple`, aviso previo de cuota (`/high-prob/budget`), tarjetas con `Prob. estimada`, `Cuota`, `EV%`, auditoría de `vig` en `<details>` y embudo transparente ante `0` resultados; ampliar `tests/fixtures/web/*/alternate_odds.json` para `web-1..3`, preservando CSP `'self'`, responsive y `10` archivos en `frontend/`.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Modificar `backend/odds/normalizer.py` para fijar techo de *overround* | Aplica el filtro de forma global | Reabre Spec 04 cerrada y puede afectar fixtures/tests históricos de mercados principales | Filtrar en `backend/pipeline/high_prob_alternates.py` sobre `consensus.quotes` logra aislamiento total (`Q1`, `Q3`) |
| Usar `"eu,us"` por defecto en alternativas | Mayor número de casas retail | Duplica el coste en créditos (`~4` vs `~2` por evento) sobre un plan de `500` créditos/mes | `"eu"` conserva Pinnacle (*sharp*) a la mitad de coste; `"us"` y `"eu,us"` quedan configurables (`Q4`) |
| Consultar alternativas automáticamente en Modo Estándar | Un solo clic sin cambiar de modo | Agota `DAILY_ODDS_API_LIMIT=15` y créditos mensuales incluso cuando no se desean alternativas | Consulta estrictamente bajo demanda con aviso previo `/high-prob/budget` (`Q4`, `Q6`) |
| Relajar `min_ev_pct` o prometer rentabilidad por `>= 67 %` | Más señales visibles | Viola Constitución §0 y §2; produce *EV* negativo a largo plazo | Doble puerta estricta (`>= 67 %` Y `EV >= min_ev_pct`) con transparencia ante `0` resultados (`Q2`) |
| Persistir cada peldaño descartado de la escalera alternativa en SQLite | Registro exhaustivo en BD | Inunda `paper_trading_signals` con decenas de filas `DESCARTAR` por partido | Persistir solo calificadas y exponer el embudo en `quota_summary` (`Q5`) |

#### Consecuencias
- **Positivas:** acceso seguro, económico (`~2` créditos/evento no cacheado) y matemáticamente honesto a líneas alternativas de alta probabilidad en las 3 ligas, blindaje contra margen abusivo (`> 8.0 %`), protección del presupuesto diario/mensual de The Odds API y cero regresiones sobre Specs `01–14`.
- **Negativas / costes:** en jornadas con mercados muy eficientes es habitual obtener `0` señales calificadas; la región `"eu"` por defecto reduce la cobertura de casas estadounidenses para *line shopping* salvo que el usuario elija `"us"` o `"eu,us"` de forma explícita.

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §3, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E14` y `T01–T07` de `specs/15-high-probability-alternate-lines.md`, los 13 checks del DoD (`node --test` `>= 80 %` L/R/F, `pytest` completo con los 10 umbrales de cobertura por ramas y `mypy --strict` sobre los 10 paquetes) e higiene estática (`len(py_files) == 3`, `len(fe_files) == 10`, CSP `'self'`, cero secretos).

---

## ADR-0020 — Modelo `v3` Causal Ajustado por Oponente, Guardias de Calidad por Liga y Matcher Determinista NCAAB

- **Estado:** Aceptada (2026-12-31, junto con APROBADA SPEC 16)
- **Fecha:** 2026-12-31
- **Spec relacionada:** `specs/16-v3-opponent-adjusted-model-and-quality-gates.md`

#### Contexto
La auditoría empírica de solo lectura sobre `data/engine.db` (`2026-2027`, `0` llamadas API) y el snapshot en caché de `The Odds API` para `NCAAB` (`2026-12-31T03:11:23.957385Z`) revelaron cuatro cuellos de botella medibles:
1. **Mejora real con `v3` causal en NBA (`330` partidos elegibles, `a_s=50`, `a_t=300`):** frente a `v2_plus_sos` (`sos=10`, `S_NLL=4.02910`, `S_CRPS=7.52739`, `T_NLL=4.34424`, `T_CRPS=10.36341`, `comb_NLL=8.37334`, `slp_all=1.10`), la variante `v3_luck_sos_cap22` (`sos=10`, `3P% luck=0.5`, `sos_margin_cap=22.0`, sin recortar `y_spread`) logró `S_NLL=4.02189` (`-0.00721`), `S_CRPS=7.47092` (`-0.05647`), `T_NLL=4.34299`, `T_CRPS=10.34923`, `comb_NLL=8.36489` y `slp_all=1.02` (`beats_v2=True`). Por el contrario, recortar `y_spread` a `±22` o activar `sigma_v3` sin compuerta empeoró NLL (`8.37414` y `8.38316`).
2. **Mejora sustancial con `v3` causal en NCAAB (`371` partidos elegibles, `a_t=300`):** frente a `v2_plus_sos` (`sos=10`, `a_s=100`, `S_NLL=4.17391`, `S_CRPS=8.69087`, `T_NLL=4.31332`, `T_CRPS=9.97747`, `comb_NLL=8.48723`, `slp_all=1.16`), la variante `v3` (`sos=3.0`, `3P% luck=0.5`, `a_s=20.0`, `oos_slope_cal`, sin recortar `y_spread`) alcanzó `S_NLL=4.09272` (`-0.08119`), `S_CRPS=8.01544` (`-0.67543` pts), `T_NLL=4.31014`, `T_CRPS=9.94591`, `comb_NLL=8.40286` (`-0.08437`) y `slp_all=1.02` (`beats_v2=True`). Recortar `y_spread` a `±22` dañó gravemente NCAAB (`S_NLL=4.24970`, `slp_all=1.82`).
3. **Descalibración de `NCAAB SPREAD` y exposición múltiple:** sobre `paper_trading_signals` (`n=49`), `NCAAB TOTAL` ya supera al mercado (`mod_LL=0.67831 < mkt_LL=0.69658`), pero `NCAAB SPREAD` falla (`mod_LL=0.81378` vs `mkt_LL=0.69186`, especialmente en `|line| <= 18`: `mod_LL=1.07016`). Además, se detectó un partido NBA con doble exposición `APROBAR` en el mismo encuentro (`espn_401910196`).
4. **Cobertura insuficiente del matcher NCAAB:** sobre `52` eventos cacheados de `The Odds API`, el matcher actual solo emparejó `30/52` (`57.7 %`), dejando `22` sin emparejar (`0` ambiguos), de los cuales `21` existen en `data/engine.db` dentro de `±2 h` (recuperables hasta `51/52`, `98.1 %`, mediante expansión determinista de abreviaturas y alias explícitos sin *fuzzy matching*).

#### Decisión
1. **Winsorización opcional y separada (`Q1`):** soportar `sos_margin_cap` y `target_spread_winsor_cap` como parámetros opcionales en `ModelHyperparams` evaluados en ablación, sin imponer recorte de `y_spread` por defecto. Los residuos de `log_sigma` se evalúan siempre contra el margen real sin winsorizar (`INV-S16-04`).
2. **Bloques `v3` modulares y puerta estricta `beats_v2` (`Q2`):** exponer `luck_sos`, `Four Factors + 3P luck feature`, `sigma_v3 + L2` (`sigma_reg_alpha`) y `oos_slope_calibration` (walk-forward interno causal con shrinkage Ridge hacia `1.0`, acotado en `[0.70, 1.80]`) como banderas independientes en `ModelHyperparams`. Promover únicamente el mejor subconjunto ganador que cumpla `beats_baseline and beats_v1 and beats_v2`, preservando serialización JSON y `artifact_sha256` bit-a-bit de modelos `v1`/`v2` existentes.
3. **Compuertas de mercado y tope de spread en NCAAB (`Q3`):** configurar por defecto en `DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NCAAB]`: `max_abs_spread = 18.0`, `blend_weight_total = 0.25`, `blend_weight_spread = 0.25`, `spread_gate_mode = MarketGateMode.REVIEW_ONLY` y `total_gate_mode = MarketGateMode.ACTIVE`, manteniendo `REVIEW_ONLY` en `SPREAD` (con `stake_pct = 0.0` y preservando `BLOCK -> DESCARTAR` de Gemini) hasta que `evaluate-blend` confirme que `v3` bate a `mkt_LL`.
4. **`max_picks_per_game = 1` global entre modos (`Q4`):** fijar `max_picks_per_game = 1` señal `APROBAR` por partido y día UTC en las `3` ligas (`NBA`, `EUROLEAGUE`, `NCAAB`), compartiendo conteo entre Modo Estándar y Modo Alta Probabilidad y conservando la señal de mayor `ev_eff.ev_pct`.
5. **Auditoría de cola alta y piso *sharp* en Spec 15 (`Q5`):** añadir `high_prob_ece` y `high_prob_brier` (`p_blend >= 0.65`, `7` bins de `5 %`) en `evaluate-blend`, y fijar `min_market_fair_prob = 0.63` por defecto en `HighProbPolicy` (con `discarded_low_market_prob` en el embudo y auditoría en `HighProbFilterAudit`).
6. **Matcher determinista NCAAB y aviso temporal `> 4 h` en UI (`Q6`):** implementar `_normalize_ncaab_tokens` + alias explícitos exclusivamente para `LeagueId.NCAAB` en `backend/odds/matcher.py` (protegiendo nombres *Saint*, cero *fuzzy matching*, cero efecto en `NBA`/`EUROLEAGUE`, preservando `AMBIGUOUS_GAME_MATCH`), y añadir `computeHoursToTipoff(asOfUtc, tipoffUtc)` + `.early-tipoff-pill` cuando falten `> 4.0` h en `frontend/js/explainers.mjs` y `frontend/styles.css` (sin `Date.now()`, manteniendo exactamente `10` archivos en `frontend/` y CSP `'self'`).
7. **Inmutabilidad estricta:** cero cambios en `backend/core_math/`, `backend/leagues/`, `backend/adapters/`, `backend/gemini/`, `backend/services/`, `backend/api/`, `backend/web/` (`len(py_files) == 3`), `configs/leagues/*.yaml`, `.env.example`, `pyproject.toml` ni en el esquema/triggers SQLite.

#### Alternativas consideradas
| Alternativa | Pros | Contras | Motivo de descarte |
|---|---|---|---|
| Forzar recorte `y_spread` a `±22` por defecto | Reduce influencia de outliers extremos en NBA | Daña gravemente NCAAB (`S_NLL` `+0.089`, `slp=1.82`) y también empeora ligeramente NBA | Las palizas universitarias contienen señal real; mejor mantenerlo opcional y separado de `sos_margin_cap` (`Q1`) |
| Forzar `v3_all` sin ablación modular | Un solo perfil uniforme | En NBA `sigma_v3` y `v3_all` empeoran NLL (`8.38316` y `8.38986` vs `8.36489`) | La selección modular con puerta `beats_v2` solo promueve componentes que aportan ganancia real (`Q2`) |
| Dejar `NCAAB SPREAD` en `ACTIVE` de inmediato | Permite emitir `APROBAR` sin esperar validación | `mod_LL=0.81378` vs `mkt_LL=0.69186` en muestra real (`|line|<=18`: `1.07016`) | `REVIEW_ONLY` permite seguir midiendo sin arriesgar capital simulado ni violar Constitución §2 (`Q3`) |
| Usar *fuzzy matching* (Levenshtein/rapidfuzz) en `matcher.py` | Menos alias manuales | Riesgo de falsos positivos entre escuelas similares y nueva dependencia | Expansión determinista de tokens + alias explícitos recupera `51/52` (`98.1 %`) con `0` riesgo difuso (`Q6`) |
| Reabrir Specs `01–06` o editar `configs/leagues/*.yaml` | Campos nativos en `SignalRecord` / YAML | Rompe congelamiento de specs cerradas y exige migración SQLite | Los campos opcionales en `raw_odds_json`, `matcher.py` y `FeatureBuilder.from_hyperparams` mantienen aislamiento total |

#### Consecuencias
- **Positivas:** mejora demostrada de NLL, CRPS y calibración de pendiente (`slp_all -> 1.02`) en NBA y NCAAB sin llamadas API nuevas, eliminación de exposición doble por partido entre modos, protección explícita sobre `NCAAB SPREAD` y líneas de paliza (`> 18.0`), trazabilidad de calibración en cola alta (`>= 0.65`), salto de emparejamiento NCAAB de `57.7 %` a `98.1 %`, aviso visual determinista `> 4 h` y preservación bit-a-bit de artefactos `v1`/`v2`.
- **Negativas / costes:** el recalibrado OOS interno en `fit_projection_model` añade trabajo CPU adicional durante el entrenamiento (offline); `max_picks_per_game = 1` y `NCAAB SPREAD REVIEW_ONLY` reducen el volumen de señales `APROBAR` diarias en favor de calidad y control de riesgo; los alias institucionales nuevos de NCAAB deberán añadirse explícitamente si aparecen escuelas no vistas.

#### Impacto en la Constitución
- Artículos afectados: §0, §1, §2, §3, §4. ¿Requiere enmienda? No.

#### Verificación
Casos `E01–E16` y `T01–T06` de `specs/16-v3-opponent-adjusted-model-and-quality-gates.md`, los `13` checks del DoD (`node --test` `>= 80 %` L/R/F, `pytest` completo con los `10` umbrales de cobertura por ramas — `modeling >= 90 %`, `pipeline >= 90 %`, `odds >= 85 %`, `web >= 85 %` — y `mypy --strict` sobre los `10` paquetes), higiene estática (`len(py_files) == 3`, `len(fe_files) == 10`, CSP `'self'`, cero secretos) y verificación offline de `ablate-model --include-v3` sobre `data/engine.db` (`0` llamadas API).
