# Especificación 15 — Modo Alta Probabilidad (`>= 67 %`) con Líneas Alternativas (`15-high-probability-alternate-lines`)

| Campo | Valor |
| --- | --- |
| **ID** | `15-high-probability-alternate-lines` |
| **Versión** | `v1.0.0` |
| **Estado** | 🟢 APROBADA (2026-12-29) |
| **Fecha** | `2026-12-29` |
| **Constitución** | `§0` (Principio rector), `§1` (Disciplina SDD y DoD), `§2` (Blindaje matemático, anti-data-leakage `as_of_utc`, aislamiento por liga, límites Kelly `0.25x` / `2.0%` / `6.0%`), `§3` (Rol estricto de Gemini y Fail-Safe), `§4` (Hard Caps, caché SQLite, `MOCK_MODE=true`, snapshot inmutable y Go-Live Gate) |
| **Dependencias** | Specs `01–14` (en especial `01-core-math`, `02-league-schemas`, `04-odds-client`, `05-gemini-context`, `06-paper-trading`, `09-intuitive-ui`, `10-espn-injuries`, `14-market-sanity-and-per-game-cap`) |
| **ADR** | `ADR-0019` (Aceptada) |
| **Ámbito previsto (tras aprobar Spec, Plan y Tasks)** | `backend/pipeline/` (nuevo `high_prob_alternates.py`, más adiciones en `contracts.py` y `__init__.py`), `backend/web/app.py` (2 endpoints aditivos, manteniendo `len(py_files) == 3`), `frontend/` (`index.html`, `styles.css` y módulos `.mjs` existentes, manteniendo `len(fe_files) == 10` y CSP `'self'`), fixtures `tests/fixtures/web/*/alternate_odds.json` y tests offline en `tests/`. **Cero cambios** en Specs cerradas `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`), `configs/leagues/*.yaml`, `.env.example`, `pyproject.toml` ni esquema/triggers SQLite. |

---

## §1. Objetivo y Auditoría Técnica / Matemática del Código Actual

Añadir un **Modo Alta Probabilidad (`>= 67 %`)** explícito y bajo demanda que combine líneas alternativas (`alternate_spreads`, `alternate_totals`) y, opcionalmente, líneas principales calificadas, exigiendo conjuntamente **alta probabilidad calibrada** y **valor esperado positivo real** —sin promesas falsas de acierto ni gasto descontrolado de créditos en The Odds API—.

### 1.1 Hallazgo 1 — Endpoint por evento ya existe en `backend/odds/`, pero no se invoca en vivo

- `TheOddsApiClient.fetch_event_alternate_odds(...)` ya está implementado en `backend/odds/client.py` (`GET /v4/sports/{sport}/events/{eventId}/odds?markets=alternate_spreads,alternate_totals&oddsFormat=decimal&dateFormat=iso`), apoyado en `ResilientHttpClient`, caché SQLite, `SecretRedactor` y `Hard Cap`.
- Sin embargo, `backend/api/routes.py` (`analyze_game_endpoint` y `analyze_slate_endpoint`) únicamente llama `container.odds_client.fetch_league_odds(...)`, que solicita `spreads,totals`. Por tanto, en `MOCK_MODE=false` **no** se consultan mercados alternativos reales.
- En `MOCK_MODE=true`, `MockOddsClient.fetch_event_alternate_odds(...)` lee `tests/fixtures/web/{league}/alternate_odds.json`, pero actualmente esos 3 archivos solo contienen el evento `*-web-1` (faltan `*-web-2` y `*-web-3`).

### 1.2 Hallazgo 2 — Coste real de créditos en The Odds API (`DAILY_ODDS_API_LIMIT=15` / `500` créditos/mes)

- En The Odds API v4, el endpoint por evento `/v4/sports/{sport}/events/{eventId}/odds` factura aproximadamente **`(# mercados devueltos) × (# regiones)`** créditos por evento no cacheado:
  - Con `markets=alternate_spreads,alternate_totals` y `regions="eu,us"` (default de Spec 04): hasta **`4` créditos por evento** (`2 × 2`).
  - Con `regions="us"` o `regions="eu"` (1 sola región): hasta **`2` créditos por evento** (`2 × 1`).
- En nuestro `api_usage_log` de SQLite (`backend/adapters/sqlite_store.py`), cada petición HTTP cuenta como **`1` fila**, independientemente de los créditos que cobre internamente el proveedor.
- **Implicación directa:** recorrer una jornada completa de `10` partidos sin caché ni tope agotaría `10` llamadas del `DAILY_ODDS_API_LIMIT=15` y hasta **`40` créditos** (`8 %` del plan mensual de `500` créditos) en un solo clic. De ahí la obligatoriedad de consulta **estrictamente bajo demanda**, caché SQLite con TTL, **tope estricto de eventos por solicitud** y **reserva diaria**.

### 1.3 Hallazgo 3 — De-vig asimétrico (`core_math/devig.py`) y ausencia de techo de *overround* (`odds/normalizer.py`)

Se verificó directamente con `backend.core_math.devig` el comportamiento entre `DevigMethod.POWER` (default de Spec 04) y `DevigMethod.PROPORTIONAL` sobre cuotas asimétricas típicas de líneas alternativas:

| Escenario | Cuotas `(fav / dog)` | `overround` (`vig %`) | `POWER` exponente `k` | `POWER` `p_fav` (`cuota justa`) | `PROPORTIONAL` `p_fav` | Δ (`POWER − PROP`) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| Sharp principal | `1.91 / 1.91` | `1.0471` (`4.71 %`) | `1.0712` | `0.5000` (`2.000`) | `0.5000` | `+0.00 pp` |
| Sharp alternativa | `1.45 / 2.85` | `1.0405` (`4.05 %`) | `1.0667` | `0.6728` (`1.486`) | `0.6628` | `+1.00 pp` |
| Sharp alternativa | `1.38 / 3.20` | `1.0371` (`3.71 %`) | `1.0639` | `0.7099` (`1.409`) | `0.6987` | `+1.12 pp` |
| Soft moderada | `1.40 / 2.75` | `1.0779` (`7.79 %`) | `1.1346` | `0.6827` (`1.465`) | `0.6627` | `+2.00 pp` |
| Soft alta | `1.35 / 2.85` | `1.0916` (`9.16 %`) | `1.1653` | `0.7049` (`1.419`) | `0.6786` | `+2.63 pp` |
| Soft abusiva | `1.35 / 2.55` | `1.1329` (`13.29 %`) | `1.2450` | `0.6882` (`1.453`) | `0.6538` | `+3.44 pp` |
| Soft muy abusiva | `1.30 / 2.65` | `1.1466` (`14.66 %`) | `1.2843` | `0.7139` (`1.401`) | `0.6709` | `+4.31 pp` |
| Fixture web actual | `1.35 / 3.55` | `1.0224` (`2.24 %`) | `1.0394` | `0.7320` (`1.366`) | `0.7245` | `+0.75 pp` |

**Conclusiones técnicas clave:**
1. **`DevigMethod.POWER` es correcto y preferible** frente a `PROPORTIONAL` en líneas alternativas asimétricas porque corrige el *favorite-longshot bias* (en mercados con `vig <= 8 %`, la diferencia es `+1.0` a `+2.0 pp` en el favorito).
2. **`backend/odds/normalizer.py` actualmente NO tiene techo máximo de *overround***: solo exige `overround >= 1.0 - OVERROUND_TOL`. Si una casa *soft* publica una línea alternativa con `13–15 %` de *vig*, `POWER` puede empujar `p_fav` hacia arriba (`+3.44 pp` a `+4.31 pp` respecto a `PROPORTIONAL`) y contaminar el `consensus` usado por el blending Bayesiano de Spec 14 (que pondera `65–75 %` sobre `p_market_fair`).
3. **Solución sin tocar Spec 04:** cada `MarketConsensus` ya expone `consensus.quotes`, y cada `BookmakerMarketQuote` incluye `quote.devig.overround` y `quote.devig.margin_pct`. Por tanto, el filtro de *vig* máximo (`max_alt_overround`) y la reconstrucción del consenso limpio viven íntegramente en `backend/pipeline/high_prob_alternates.py`.

### 1.4 Hallazgo 4 — Realidad matemática de `p_blended >= 0.67` y `EV >= min_ev_pct` (cero promesas falsas)

Con los pesos Bayesianos vigentes de Spec 14 (`w_spread = 0.25`, `w_total = 0.35`, espacio `linear`) y Kelly `0.25x` (tope `2.0 %` NBA/Euroliga, `1.5 %` NCAAB):

| Escenario | `p_market_fair` | Cuota ejecutada | `p_model_raw` | `w` | `p_blended` | `EV%` | Kelly pleno `f*` | `0.25x Kelly` | ¿Califica NBA (`>=67%`, `EV>=2.0%`)? |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Sharp única `1.45` (`vig 4.05%`), modelo `+10 pp` | `0.6728` | `1.45` | `0.7728` | `0.25` | `0.6978` | `+1.18 %` | `2.62 %` | `0.66 %` | **No** (`EV < 2.0 %`) |
| Sharp única `1.45` (`vig 4.05%`), modelo `+15 pp` | `0.6728` | `1.45` | `0.8228` | `0.25` | `0.7103` | **`+2.99 %`** | `6.65 %` | `1.66 %` | **Sí** |
| Line shopping `1.50` vs sharp `0.6728`, modelo `+5 pp` | `0.6728` | `1.50` | `0.7228` | `0.25` | `0.6853` | **`+2.79 %`** | `5.59 %` | `1.40 %` | **Sí** |
| Line shopping `1.48` vs sharp `0.6800`, modelo `+8 pp` (total) | `0.6800` | `1.48` | `0.7600` | `0.35` | `0.7080` | **`+4.78 %`** | `9.97 %` | `2.00 %` (cap) | **Sí** |
| Sharp única `1.38` (`vig 3.71%`), modelo `+10 pp` | `0.7099` | `1.38` | `0.8099` | `0.25` | `0.7349` | `+1.42 %` | `3.73 %` | `0.93 %` | **No** (`EV < 2.0 %`) |
| Fixture `1.35` (`vig 2.24%`), modelo `0.8200` | `0.7320` | `1.35` | `0.8200` | `0.25` | `0.7540` | `+1.79 %` | `5.11 %` | `1.28 %` | **No** (`EV < 2.0 %`) |

> **Conclusión honesta y constitucional:** una cuota `~1.35–1.50` con *vig* no es automáticamente rentable solo por «acertar más seguido». En un mercado *sharp* eficiente, muchas jornadas arrojarán **`0` señales calificadas** en Modo Alta Probabilidad. El valor real aparece principalmente por **diferencia de precio entre casas (*line shopping*)** o **discrepancia calibrada significativa** —nunca prometiendo ganancias ni relajando `min_ev_pct`—.

### 1.5 Hallazgo 5 — Estado actual de los YAML por liga

- `configs/leagues/nba.yaml`: `min_ev_pct = 2.0`, `alt_line_min_prob = 0.70`, `alt_line_min_ev_pct = 2.5`.
- `configs/leagues/euroleague.yaml`: `min_ev_pct = 2.5`, `alt_line_min_prob = 0.72`, `alt_line_min_ev_pct = 3.0`.
- `configs/leagues/ncaab.yaml`: `min_ev_pct = 3.0`, `alt_line_min_prob = null`, `alt_line_min_ev_pct = null`.

*(Actualmente `GuardedSignalOrchestrator` descarta toda alternativa de NCAAB por tener `null/null`, y en NBA/Euroliga aplica `0.70/2.5 %` y `0.72/3.0 %` respectivamente. Spec 15 debe definir explícitamente cómo unifica o respeta estos umbrales mediante `HighProbPolicy` sin editar `configs/leagues/*.yaml`; ver `Q2`.)*

---

## §2. Alcance

1. **Nuevo módulo aislado `backend/pipeline/high_prob_alternates.py`** (+ contratos estrictos en `backend/pipeline/contracts.py` y re-exportación en `backend/pipeline/__init__.py`):
   - Política inmutable por liga `HighProbPolicy` con `min_blended_prob = 0.67`, `max_alt_overround = 1.08`, `min_consensus_books_without_sharp = 2`, `max_events_per_request = 3`, `daily_quota_reserve = 2`, `alternate_cache_ttl_seconds = 1800` y `alternate_regions = "eu"` (configurable a `"us"` o `"eu,us"`, `Q4`).
   - Filtrado por *vig* máximo a nivel de `BookmakerMarketQuote` y reconstrucción determinista de `MarketConsensus` limpio.
   - Orquestación bajo demanda que reutiliza `blend_outcome_probabilities` (Spec 14), `stake_decision` + cortacircuitos (Spec 01), riel de cordura `EV <= 15.0 %`, tope por partido (`2.0 %` / `1.5 %`), protección anti-duplicado entre modos y auditoría cualitativa Gemini (Spec 05 + lesiones ESPN Spec 10).
   - Presupuesto previo de lectura (`get_high_prob_budget(...)`) que inspecciona la caché SQLite y `api_usage_log` sin hacer llamadas externas.
2. **Dos endpoints aditivos en `backend/web/app.py`** (manteniendo `len(py_files) == 3`):
   - `GET /api/v1/leagues/{league_id}/high-prob/budget`
   - `POST /api/v1/leagues/{league_id}/analyze/high-prob`
3. **Interfaz en `frontend/`** (manteniendo `len(fe_files) == 10`, CSP `'self'`, responsive `360px–>1024px`):
   - Selector de modo **Estándar** vs **Alta Probabilidad (`>= 67 %`)** en Paso 2 (`Modo Simple`).
   - Aviso previo de consumo de cuota de The Odds API antes de lanzar consultas alternativas.
   - Tarjetas claras mostrando probabilidad estimada blended, cuota, `EV%`, etiqueta de alta probabilidad, resumen de descartes y auditoría de *vig*/blending en `<details>`.
4. **Cobertura `MOCK_MODE=true`:** ampliación de `tests/fixtures/web/{nba,euroleague,ncaab}/alternate_odds.json` con escaleras realistas de líneas alternativas (incluyendo casos que pasan y casos descartados por *vig*, probabilidad o EV).

---

## §3. No-Alcance

- **Cero modificaciones** en los 8 paquetes cerrados de Specs `01–06` (`backend/core_math/`, `leagues/`, `adapters/`, `modeling/`, `odds/`, `gemini/`, `services/`, `api/`).
- **Cero cambios** en `configs/leagues/*.yaml`, `.env.example`, `pyproject.toml` ni en el esquema o triggers de SQLite (`paper_trading_signals`, `games`, `odds_snapshots`, `api_cache`, `api_usage_log`).
- **Cero archivos nuevos** en `frontend/` (`len(fe_files) == 10`) ni en `backend/web/` (`len(py_files) == 3`).
- **Cero llamadas automáticas** a `/events/{eventId}/odds` en el Modo Estándar ni al cargar la página.
- **Cero garantías ni mensajes promocionales** de ganancia/acierto; `EV < min_ev_pct` jamás se relaja y el Go-Live Gate (`>= 200` señales liquidadas) permanece intacto.

---

## §4. Contratos Pydantic v2 (`STRICT`) y Políticas por Liga (`backend/pipeline/contracts.py`)

Todos los modelos usan `model_config = STRICT` (`frozen=True, extra="forbid", allow_inf_nan=False`).

1. **`AnalysisMode(StrEnum)`:**
   - `STANDARD = "standard"`
   - `HIGH_PROB_ALTERNATES = "high_prob_alternates"`
2. **`HighProbPolicy(BaseModel)`:**
   - `league_id: LeagueId`
   - `min_blended_prob: float = Field(default=0.67, ge=0.55, le=0.95)`
   - `min_ev_pct_override: float | None = Field(default=None, gt=0.0, le=50.0)` *(si es `None`, usa `league_config.min_ev_pct`)*
   - `max_alt_overround: float = Field(default=1.08, gt=1.0, le=1.20)` *(máx. `8.0 %` de vig por defecto)*
   - `min_consensus_books_without_sharp: int = Field(default=2, ge=1, le=5)`
   - `max_events_per_request: int = Field(default=3, ge=1, le=3)`
   - `daily_quota_reserve: int = Field(default=2, ge=0, le=10)`
   - `alternate_regions: str = Field(default="eu", min_length=2, max_length=32)` *(default `"eu"` para gastar `~2` créditos/evento conservando Pinnacle como referencia sharp; configurable a `"us"` o `"eu,us"`, `Q4`)*
   - `alternate_cache_ttl_seconds: int = Field(default=1800, ge=300, le=7200)`
   - `include_qualifying_main_lines: bool = True`
3. **`DEFAULT_HIGH_PROB_POLICIES: Mapping[LeagueId, HighProbPolicy]`** (`MappingProxyType`):
   - Entradas aisladas para `NBA`, `EUROLEAGUE` y `NCAAB` con `min_blended_prob = 0.67`, `max_alt_overround = 1.08`, `max_events_per_request = 3`, `daily_quota_reserve = 2`, `alternate_regions = "eu"` y `alternate_cache_ttl_seconds = 1800` (`Q2`, `Q3`, `Q4`).
4. **`HighProbFilterAudit(BaseModel)`** (embebido en `raw_odds_json["high_prob_filter"]` junto a `"sanity_guard"`, cero migración SQLite):
   - `mode: AnalysisMode`
   - `min_blended_prob: float`
   - `min_ev_pct_applied: float`
   - `max_alt_overround: float`
   - `reference_overround: float`
   - `reference_margin_pct: float`
   - `kept_books_count: int = Field(ge=1)`
   - `discarded_high_vig_books_count: int = Field(ge=0)`
5. **`HighProbQuotaSummary(BaseModel)`:**
   - `odds_api_used: int = Field(ge=0)`
   - `odds_api_limit: int = Field(gt=0)`
   - `odds_api_remaining: int = Field(ge=0)`
   - `daily_quota_reserve: int = Field(ge=0)`
   - `max_events_per_request: int = Field(ge=1, le=3)`
   - `alternate_regions: str`
   - `estimated_credits_per_uncached_event: int = Field(ge=1)`
   - `events_requested: int = Field(ge=0)`
   - `events_served_from_cache: int = Field(ge=0)`
   - `events_fetched_live: int = Field(ge=0)`
   - `estimated_credits_used: int = Field(ge=0)`
   - `skipped_due_to_reserve: int = Field(ge=0)`
   - `candidates_evaluated: int = Field(ge=0)`
   - `discarded_high_vig: int = Field(ge=0)`
   - `discarded_no_sharp_consensus: int = Field(ge=0)`
   - `discarded_low_prob: int = Field(ge=0)`
   - `discarded_low_ev: int = Field(ge=0)`
   - `qualifying_persisted: int = Field(ge=0)`
6. **`HighProbBudgetResponse(BaseModel)`:**
   - `league_id: LeagueId`, `as_of_utc: UtcDatetime`, `mock_mode: bool`, `min_blended_prob: float`, `min_ev_pct_applied: float`, `max_alt_overround: float`, `odds_api_used: int`, `odds_api_limit: int`, `odds_api_remaining: int`, `daily_quota_reserve: int`, `max_events_per_request: int`, `alternate_regions: str`, `estimated_credits_per_uncached_event: int`, `target_game_id: str | None`, `target_cached: bool | None`, `can_fetch_live: bool`, `warnings: tuple[str, ...]`.
7. **`AnalyzeHighProbRequest(BaseModel)`:**
   - `as_of_utc: UtcDatetime`
   - `game_id: str | None = Field(default=None, min_length=1, max_length=128)`
   - `max_events: int = Field(default=2, ge=1, le=3)`
   - `regions: str | None = Field(default=None, min_length=2, max_length=32)` *(lista validada de regiones de The Odds API: `eu`, `us`, `us2`, `uk`, `au`)*
   - `news_text: str | None = Field(default=None, max_length=12_000)`
   - `manual_override: bool = False`
8. **`HighProbAnalysisResponse(BaseModel)`:**
   - `league_id: LeagueId`, `as_of_utc: UtcDatetime`, `mode: AnalysisMode = AnalysisMode.HIGH_PROB_ALTERNATES`, `games_analyzed: int`, `total_signals: int`, `approved_signals: int`, `daily_exposure_used_fraction: float`, `partial: bool`, `hard_cap_blocked: bool`, `game_results: tuple[GameAnalysisResult, ...]`, `quota_summary: HighProbQuotaSummary`, `warnings: tuple[str, ...]`.

---

## §5. Filtro Matemático Estricto, Calidad de Líneas Alternativas y Riesgo

Para cada partido analizado bajo `HIGH_PROB_ALTERNATES`:

1. **Pre-validación de *vig* en cuotas alternativas (sin mutar Spec 04):**
   - Para cada `MarketConsensus` con `is_alternate=True`, filtrar `consensus.quotes` conservando solo aquellas con `quote.devig.overround <= policy.max_alt_overround + OVERROUND_TOL` (`1.08 + 1e-12`).
   - Si no queda ninguna cuota válida: descartar línea e incrementar `discarded_high_vig`.
   - Reconstruir la referencia de probabilidad justa:
     - Si hay al menos una casa *sharp* (`pinnacle > circa > bookmaker`) dentro de las cuotas de bajo *vig*, usarla como `SHARP_BOOKMAKER` (`reference_overround` y `margin_pct` de esa casa).
     - En ausencia de *sharp*, exigir `len(kept_quotes) >= policy.min_consensus_books_without_sharp` (`2`); si solo queda `1` casa *soft*, descartar la línea e incrementar `discarded_no_sharp_consensus`.
   - Recalcular `best_side_a` y `best_side_b` únicamente sobre las cuotas filtradas que cumplen el tope de *vig*. *(Evita tomar un precio «inflado» acoplado a un par de líneas abusivas.)*
2. **Blending Bayesiano causal (Spec 14):**
   - Para cada lado de cada línea candidata (alternativas limpias y, si `include_qualifying_main_lines=True`, líneas principales del mismo evento):
     - Calcular `probs_raw = line_probabilities(...)` con `model` (`fit_as_of_utc <= as_of_utc < tipoff_utc`).
     - Combinar con `p_market_fair` mediante `blend_outcome_probabilities(..., weight=sanity_policy.blend_weight_for_market(market), blend_space=sanity_policy.blend_space)`.
     - Calcular `p_blended = q_eff = 1.0 / fair_odds(probs_eff)` y `ev_eff = expected_value(EVInput(probabilities=probs_eff, decimal_odds=offer.decimal_odds))`.
   - **Nota sobre líneas `.0`, `.25`, `.75`:** usar `q_eff = 1.0 / fair_odds(probs_eff)` garantiza consistencia exacta con `fair_odds` y con el blending condicional de Spec 14 (excluyendo masa de *push* de manera matemáticamente justa).
3. **Doble puerta obligatoria (conjunción estricta):**
   - Descartar silenciosamente (contando en `quota_summary`, **sin** contaminar `paper_trading_signals`) si:
     - `p_blended < policy.min_blended_prob` (`0.67`) → `discarded_low_prob += 1`, o
     - `ev_eff.ev_pct < effective_min_ev_pct` (`league_config.min_ev_pct` por defecto según `Q2`) → `discarded_low_ev += 1`.
   - Si no hay ninguna línea que supere ambas puertas, devolver `total_signals = 0`, `game_results` con `signals = ()` y un aviso informativo transparente en español.
4. **Deduplicación, riesgo, riel de cordura y Gemini (Specs 01, 05, 10 y 14):**
   - Agrupar las candidatas que sí califican por **`(market, selection)`** (eligiendo la mejor línea entre principal y alternativas de ese mismo lado por `(-ev_eff.ev_pct, -p_blended, -decimal_odds, is_sharp, abs(line), bookmaker_key)`).
   - Aplicar tope por partido (`2.0 %` NBA/Euroliga, `1.5 %` NCAAB), bloqueo anti-duplicado diario (`DUPLICATE_SIDE_BLOCKED` incluso si ya existe un `APROBAR` del Modo Estándar ese mismo día UTC para el mismo `(game_id, market, selection)`), Kelly fraccional `0.25x` (`0.20x` NCAAB), cortacircuitos (`sigma`, `drawdown`, `6.0 %` diario UTC).
   - Aplicar **riel de cordura `EV > 15.0 %`** (`REVISION_MANUAL`, `stake_pct = 0.0`).
   - Invocar **Gemini** (con contexto de lesiones ESPN de Spec 10) únicamente si `math_passed == True` (o `manual_override == True`), respetando fail-safe a `REVISION_MANUAL` y `BLOCK -> DESCARTAR`.
   - Persistir en `paper_trading_signals` incluyendo **ambos** metadatos inmutables en `raw_odds_json`: `"sanity_guard"` y `"high_prob_filter"`.

---

## §6. Protección de Cuota de The Odds API y Caché SQLite

1. **Aislamiento total del Modo Estándar:** `analyze_game` y `analyze_slate` en modo estándar **jamás** invocan `fetch_event_alternate_odds`.
2. **Inspección previa de caché (`0` llamadas HTTP):**
   - Antes de consultar `/v4/sports/{sport}/events/{eventId}/odds`, calcular la misma `cache_key` determinista que usa `ResilientHttpClient` (endpoint + params no sensibles `regions`, `markets`, `oddsFormat`, `dateFormat`).
   - Si existe entrada fresca dentro de `alternate_cache_ttl_seconds` (`1800 s`), servir desde caché con `events_served_from_cache += 1` y `0` consumo de cuota.
3. **Tope por solicitud y reserva diaria:**
   - Para partido individual (`game_id != None`): máximo `1` evento.
   - Para lote/jornada (`game_id == None`): ordenar determinísticamente partidos emparejados por `(tipoff_utc, game_id)` y procesar como máximo `min(req.max_events, policy.max_events_per_request)` (`<= 3`).
   - **Guardia de reserva (`daily_quota_reserve = 2`):** antes de cada evento *no cacheado*, consultar `cache_store.count_usage(ODDS_API, usage_date_utc)`. Si `remaining <= daily_quota_reserve`, **no** salir a red, marcar `partial = True`, `hard_cap_blocked = True`, incrementar `skipped_due_to_reserve` y emitir aviso claro. *(La reserva protege la cuota para el análisis estándar o captura de cuotas de cierre de Spec 12.)*
4. **Cero fallback silencioso en `MOCK_MODE=false`:** si `odds_client` falla por red, `429/5xx` o Hard Cap sin caché, degradar limpiamente con aviso o error sanitizado —jamás leer `tests/fixtures/`.

---

## §7. Endpoints Aditivos en `backend/web/app.py`

Se mantienen intactos los 15 endpoints actuales y `len(py_files) == 3` en `backend/web/`:

1. **`GET /api/v1/leagues/{league_id}/high-prob/budget`**
   - Parámetros opcionales: `as_of_utc`, `game_id`, `regions`.
   - `0` llamadas HTTP externas; devuelve `HighProbBudgetResponse` para pintar el aviso de cuota **antes** de que el usuario haga clic.
   - Códigos: `200`, `404` (liga desconocida), `422` (`as_of_utc` / `regions` inválidos).
2. **`POST /api/v1/leagues/{league_id}/analyze/high-prob`**
   - Body: `AnalyzeHighProbRequest`.
   - Ejecuta la llamada de liga (`fetch_league_odds` cacheada/compartida) para emparejar `game_id -> odds_event_id`, aplica presupuesto/caché y llama `fetch_event_alternate_odds` solo para los eventos permitidos (`<= max_events`).
   - Devuelve `HighProbAnalysisResponse` (`200`), `404` (liga o `game_id` no encontrado / sin evento emparejado), `422` (validación o `max_events > 3`), `503` (modelo no disponible en vivo).

---

## §8. Interfaz de Usuario (`frontend/`, `10` archivos, CSP `'self'`, Responsive)

1. **Selector limpio en Paso 2 (`Modo Simple`) — `index.html`, `styles.css`, `app.mjs`, `state.mjs`:**
   - Control segmentado / botones radio accesibles (`min-height: 44px`, grid `2` columnas iguales en móvil):
     - **Estándar** (default, `0` llamadas extra a alternativas).
     - **Alta Probabilidad (`>= 67 %`)** (consulta explícita de líneas alternativas filtradas por probabilidad y EV).
2. **Aviso de consumo de cuota previo (`#high-prob-quota-notice`):**
   - Al elegir **Alta Probabilidad (`>= 67 %`)** (o cambiar liga/partido estando en ese modo), llamar `GET /api/v1/leagues/{id}/high-prob/budget` (`0` llamadas externas).
   - Mostrar banner compacto y responsive indicando:
     - Llamadas restantes hoy en `odds_api` (`used / limit`, reserva protegida),
     - Coste estimado (`0` si ya está en caché; o `1` llamada / hasta `~2` créditos por evento con `"eu"` o `"us"` / `~4` créditos con `"eu,us"`),
     - Tope por solicitud (`máx. 2` por defecto, configurable `1–3` si se analiza jornada),
     - Nota honesta: *«Solo se muestran jugadas con prob. calibrada >= 67 % y EV >= mínimo. Es frecuente obtener 0 resultados en mercados ajustados.»*
3. **Renderizado de tarjetas y `<details>` (`explainers.mjs`):**
   - Etiqueta `Alta Probabilidad (>= 67 %)` + `Prob. estimada` (`model_prob`), `Cuota`, `EV%` y `Riesgo sugerido` destacados desde el primer vistazo.
   - Dentro de `«Más información / ¿Por qué?»`: mostrar filas de `high_prob_filter` (umbral aplicado, `vig` de referencia, casas válidas vs descartadas por margen abusivo) junto a `sanity_guard` (Spec 14) y reporte ESPN (Spec 10).
   - Estado vacío explícito mostrando el embudo de `quota_summary`: cuántas líneas se evaluaron y cuántas se descartaron por *vig*, probabilidad `< 67 %` o `EV < mínimo`.
4. **Higiene y aislamiento:**
   - Exactamente `10` archivos en `frontend/`, cero `<style>` / `style=` inline, cero CDN, todo valor escapado con `escapeHtml`.
   - `SELECT_LEAGUE` en `state.mjs` purga `highProbBudget` y `analysisMode` scopeados (`INV-UI-07`).
   - Adaptado a `360px–640px`, `641px–1024px` y `>1024px`.

---

## §9. Invariantes Verificables (`INV-S15-01` – `INV-S15-10`)

- **`INV-S15-01` (Doble puerta):** toda señal persistida en modo `HIGH_PROB_ALTERNATES` cumple `model_prob >= min_blended_prob` (`0.67`) **Y** `ev_pct >= min_ev_pct_applied`.
- **`INV-S15-02` (Riel de cordura):** ninguna señal con `ev_pct > max_sane_ev_pct` (`15.0 %`) produce `APROBAR` ni `stake_pct > 0.0`.
- **`INV-S15-03` (Techo de *vig*):** ninguna línea alternativa con `reference_overround > max_alt_overround + OVERROUND_TOL` se usa para generar señales.
- **`INV-S15-04` (Cero llamadas automáticas):** el Modo Estándar nunca invoca `fetch_event_alternate_odds`.
- **`INV-S15-05` (Tope de eventos y reserva):** ninguna solicitud `analyze/high-prob` realiza más de `min(max_events, 3)` llamadas live ni consume por debajo de `daily_quota_reserve`.
- **`INV-S15-06` (Exposición y dedup entre modos):** el riesgo combinado `APROBAR` del día UTC por `game_id` entre Modo Estándar y Alta Probabilidad jamás excede `max_game_exposure_fraction` (`2.0 %` / `1.5 %`), y no se duplica un lado `(market, selection)` ya aprobado ese día.
- **`INV-S15-07` (Causalidad `as_of_utc`):** `fit_as_of_utc <= as_of_utc <= tipoff_utc`; violaciones lanzan `DataLeakageError`.
- **`INV-S15-08` (Aislamiento por liga):** cero mezcla entre NBA, Euroliga y NCAAB en políticas, cachés, modelos ni ledger.
- **`INV-S15-09` (Cero fallback silencioso):** con `MOCK_MODE=false`, fallos de red/cuota nunca leen `tests/fixtures/`.
- **`INV-S15-10` (Higiene estática y CSP):** `backend/web/` = `3` archivos `.py`, `frontend/` = `10` archivos, CSP `'self'`, cero secretos expuestos.

---

## §10. Casos Borde Obligatorios (`E01` – `E14`)

| ID | Escenario | Resultado esperado |
| --- | --- | --- |
| `E01` | Frontera de probabilidad: `p_blended = 0.6699` vs `0.6700` (con `EV >= min_ev`) | `0.6699` descartada (`discarded_low_prob`); `0.6700` califica. |
| `E02` | Alta probabilidad (`p_blended = 0.74`) pero `EV = +1.18 % < 2.0 %` | Descartada (`discarded_low_ev`), `0` señales inventadas. |
| `E03` | `p_blended = 0.70`, `EV = +16.5 % > 15.0 %` | Riel de cordura activo: `REVISION_MANUAL`, `stake_pct = 0.0` (`DESCARTAR` si Gemini devuelve `BLOCK`). |
| `E04` | Línea alternativa con `overround = 1.0801` vs `1.0800` | `1.0801` descartada (`discarded_high_vig`); `1.0800` aceptada. |
| `E05` | Ausencia de casa *sharp* y solo `1` casa *soft* de bajo *vig* | Descartada (`discarded_no_sharp_consensus`); con `>= 2` casas *soft* limpias usa consenso. |
| `E06` | Evento ya cacheado dentro de `1800 s` | `events_served_from_cache = 1`, `events_fetched_live = 0`, `0` créditos consumidos. |
| `E07` | Reserva diaria alcanzada a mitad de lote (`remaining <= daily_quota_reserve`) | Detiene llamadas live, devuelve `partial = True`, `hard_cap_blocked = True` y aviso visible. |
| `E08` | Request con `max_events = 4` o `0` o `regions` inválida | HTTP `422` sin llamadas a red. |
| `E09` | Ejecución de Modo Estándar (`analyze/game`, `analyze/slate`) | `fetch_event_alternate_odds` recibe exactamente **`0` llamadas**. |
| `E10` | Lado `(spread, home)` ya `APROBAR` en Modo Estándar hoy UTC | En Alta Probabilidad se bloquea (`DUPLICATE_SIDE_BLOCKED`, `stake_pct = 0.0`). |
| `E11` | Alternativas enteras (`.0`) y de cuarto (`.25` / `.75`) | Blending `brentq` y `p_blended = 1 / fair_odds(probs_eff)` exactos sin `NaN`. |
| `E12` | Jornada sin ninguna línea que cumpla `>= 67 %` y `EV >= min_ev` | `200 OK`, `total_signals = 0`, embudo completo en `quota_summary` y mensaje transparente en UI. |
| `E13` | `MOCK_MODE=false` con error `429/5xx` o red caída | Sin fallback a mock; degradación/error sanitizado sin exponer claves. |
| `E14` | Cadenas XSS en `warnings`, `bookmaker_key` o nombres de equipo en UI | Escapadas al 100 % vía `escapeHtml`; cero HTML/script inyectado. |

---

## §11. Estrategia de Pruebas Offline y Fixtures `MOCK_MODE=true`

- **Fixtures deterministas (`tests/fixtures/web/{nba,euroleague,ncaab}/alternate_odds.json`):**
  - Ampliar para cubrir `web-1`, `web-2` y `web-3` con escaleras multi-casa que incluyan:
    - Referencia *sharp* (`pinnacle`) de bajo *vig* (`~3.7–4.2 %`) + casa *soft* con *line shopping* positivo (para probar casos que sí califican),
    - Una línea alternativa con *vig* abusivo (`~13 %`) para probar descarte real en E2E,
    - Una línea de `~1.35` con `EV < min_ev` para probar el embudo de descarte,
    - Una línea entera (`.0`) y una de cuarto (`.25`/`.75`).
  - Verificar compatibilidad total con los tests previos de Specs `07`, `09`, `10`, `12`, `12b`, `13` y `14`.
- **Nuevas pruebas offline (`socket.socket` bloqueado):**
  - `tests/test_pipeline_high_prob.py`: cobertura completa de `E01–E13` e `INV-S15-01..09`.
  - Extensión de `tests/test_web_e2e.py`: endpoints `/high-prob/budget` y `/analyze/high-prob` en `MOCK_MODE=true` y fail-closed en `MOCK_MODE=false`, más higiene `len(py_files) == 3` y `len(fe_files) == 10`.
  - Extensión de `tests/frontend/*.test.mjs`: `api_client.mjs` (`17` endpoints), `state.mjs` (`SELECT_LEAGUE` purge), `explainers.mjs` (aviso de cuota, badge alta probabilidad, embudo `0` resultados y anti-XSS `E14`).

---

## §12. Puerta de Cierre (DoD)

Al finalizar la implementación (tras aprobar Spec, Plan y Tasks), los 13 checks obligatorios deben terminar con código `0`:
1. Node v26 UI tests + cobertura `>= 80 %` líneas / ramas / funciones en `frontend/js/*.mjs` (excl. `app.mjs`).
2. `pytest` completo con `0` llamadas externas y cobertura por ramas: `core_math >= 95 %`, `leagues >= 90 %`, `adapters >= 85 %`, `modeling >= 90 %`, `odds >= 85 %`, `gemini >= 85 %`, `services >= 90 %`, `api >= 90 %`, `web >= 85 %`, `pipeline >= 90 %`.
3. `mypy --strict` sobre los `10` paquetes backend (`0` errores).
4. Higiene estática: `len(backend/web/*.py) == 3`, `len(frontend/*) == 10`, CSP `'self'`, cero secretos y cero cambios en Specs `01–06`.

---

## §13. Decisiones Ratificadas (`Q1–Q6`)

Todas las decisiones fueron aprobadas el `2026-12-29` junto con `APROBADA SPEC 15`:

- **Q1 — Aislamiento arquitectónico — `APROBADO`:** toda la lógica nueva se aísla en `backend/pipeline/high_prob_alternates.py` (+ `contracts.py` y `__init__.py`) y se añaden 2 endpoints aditivos en `backend/web/app.py` (`len(py_files) == 3`), sin modificar Specs `01–06`, `configs/leagues/*.yaml` ni el esquema SQLite (`raw_odds_json["high_prob_filter"]` junto a `"sanity_guard"`).
- **Q2 — Umbrales por liga — `APROBADO`:** `min_blended_prob = 0.67` y `min_ev_pct = league_config.min_ev_pct` (`NBA: 2.0 %`, `Euroliga: 2.5 %`, `NCAAB: 3.0 %`) en `HighProbPolicy` (habilitando también NCAAB sin editar `configs/leagues/ncaab.yaml`), manteniendo intacto el Modo Estándar (`0.70/2.5 %`, `0.72/3.0 %`, `null/null`).
- **Q3 — Techo máximo de *vig* y consenso sin *sharp* — `APROBADO`:** `DevigMethod.POWER`, `max_alt_overround = 1.08` (`<= 8.0 %` de margen por casa) y exigir `>= 2` casas *soft* limpias cuando falte casa *sharp* (`pinnacle`, `circa`, `bookmaker`).
- **Q4 — Protección de cuota gratis de The Odds API — `APROBADO`:** `alternate_regions = "eu"` por defecto (configurable a `"us"` o `"eu,us"`) para gastar `~2` créditos/evento manteniendo Pinnacle como referencia *sharp*, `max_events = 2` por defecto (tope duro `3`), `daily_quota_reserve = 2` y `alternate_cache_ttl_seconds = 1800` (`30 min`).
- **Q5 — Inclusión de principales y persistencia — `APROBADO`:** incluir líneas principales que también cumplan `>= 67 %` y `EV >= min_ev_pct`, deduplicar por `(market, selection)` (conservando la mejor línea de ese lado), bloquear lados duplicados entre modos el mismo día UTC y persistir solo líneas calificadas (reportando descartes en `quota_summary`).
- **Q6 — UX en `frontend/` y fixtures `MOCK_MODE=true` — `APROBADO`:** selector **Estándar** vs **Alta Probabilidad (`>= 67 %`)** en Paso 2 de `Modo Simple`, banner previo `/high-prob/budget`, tarjetas con `Prob. estimada`, `Cuota`, `EV%`, detalles de `vig` en `<details>`, embudo transparente cuando haya `0` resultados y ampliación de `tests/fixtures/web/*/alternate_odds.json` para `web-1..3`, manteniendo `10` archivos en `frontend/` y CSP `'self'`.
