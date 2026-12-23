# Spec 10 — Reporte Automático de Lesiones desde ESPN (`10-espn-injuries`)

| Campo | Valor |
| --- | --- |
| ID | `10-espn-injuries` |
| Versión | `v1.1.0` |
| Estado | `🟢 APROBADA (2026-12-22)` |
| Fecha | `2026-12-22` |
| Constitución | `§0, §1, §2, §3, §4` |
| Dependencias | `Spec 03`, `Spec 05`, `Spec 06`, `Spec 07`, `Spec 08`, `Spec 08b`, `Spec 09` |
| ADR | `ADR-0013 (Aceptada)` |
| Ámbito previsto | `backend/pipeline/` (nuevo `espn_injuries.py` + `espn_team_id` en `contracts.py` y `canonical_teams.py`), `backend/web/` (`len(py_files) == 3`), `frontend/` (`10` archivos), `tests/fixtures/web/nba/injuries.json`, tests unitarios Python/Node y `tests/test_web_e2e.py` (**cero cambios en Specs 01–06**) |

---

## 1. Hallazgos Reales de Verificación Read-Only en ESPN (`2026-12-22`)

Se ejecutaron únicamente **2 llamadas GET de solo lectura** (sin guardar archivos ni modificar el repositorio) contra los endpoints públicos de ESPN ($0, sin clave):

### 1.1 `GET /apis/site/v2/sports/basketball/nba/injuries`
- **HTTP:** `200 OK`, tamaño `1,310,646` bytes (`~1.31 MB`).
- **Claves raíz:** `['timestamp', 'status', 'season', 'injuries']`.
- **Cobertura:** `29` equipos con **`117`** lesiones activas. *(Miami Heat, `id="14"`, no apareció porque tenía `0` bajas reportadas en ese instante.)*
- **Hallazgo crítico de mapeo:** cada grupo por equipo solo expone `id` numérico (`"1"`–`"30"`) y `displayName` (p. ej. `"LA Clippers"` en lugar de `"Los Angeles Clippers"`), y **NO incluye `abbreviation`**. Por tanto, es obligatorio añadir `espn_team_id` al catálogo estático de 30 franquicias para enlazar sin ambigüedades ni *fuzzy matching*.
- **Estados reales observados:**
  - `('Out', 'O', 'out', 'OUT')`
  - `('Out', 'O', 'out', 'OFS')` *(Out For Season)*
  - `('Out', 'O', 'out', 'GTD')`
  - `('Day-To-Day', 'DD', 'day-to-day', 'GTD')`
- **Campos de alto valor para Gemini:** cada entrada incluye `status`, `date` UTC (`"2026-12-19T21:43Z"`), `athlete.displayName` / `shortName`, `type.abbreviation`, `details.fantasyStatus.abbreviation`, **`shortComment`** y **`longComment`** (diagnóstico, plazos de reevaluación y beneficiarios en rotación).
- **Coste:** **1 sola llamada HTTP** cubre toda la NBA.

### 1.2 `GET /apis/site/v2/sports/basketball/nba/summary?event=401910169`
- Partido programado consultado desde `data/engine.db`: `espn_401910169` (`Washington Wizards` vs `Toronto Raptors`, `2026-12-23T00:00:00.000000Z`, `scheduled`).
- **HTTP:** `200 OK`, tamaño `486,488` bytes.
- **Bloque `injuries[]`:** `2` equipos (`id="27"`, `abbreviation="WSH"`, `3` bajas; `id="28"`, `abbreviation="TOR"`, `4` bajas).
- **Estados observados:** `('Out', 'O', 'out')`.
- **Diferencias clave frente a `/injuries`:** sí incluye `team.abbreviation`, `athlete.position.abbreviation`, `athlete.jersey` y `details.type`/`location`/`detail`/`side`/`returnDate`/`fantasyStatus`, pero **NO incluye `shortComment` ni `longComment`** y exige **1 llamada por partido**.

### 1.3 Tabla verificada de enlace de las 30 franquicias (`espn_team_id` → `api_basketball_team_id`)

| `espn_team_id` | `espn_tricode` | `api_basketball_team_id` | `canonical_name` |
| --- | --- | --- | --- |
| `"1"` | `ATL` | `"132"` | Atlanta Hawks |
| `"2"` | `BOS` | `"133"` | Boston Celtics |
| `"3"` | `NO` | `"150"` | New Orleans Pelicans |
| `"4"` | `CHI` | `"136"` | Chicago Bulls |
| `"5"` | `CLE` | `"137"` | Cleveland Cavaliers |
| `"6"` | `DAL` | `"138"` | Dallas Mavericks |
| `"7"` | `DEN` | `"139"` | Denver Nuggets |
| `"8"` | `DET` | `"140"` | Detroit Pistons |
| `"9"` | `GS` | `"141"` | Golden State Warriors |
| `"10"` | `HOU` | `"142"` | Houston Rockets |
| `"11"` | `IND` | `"143"` | Indiana Pacers |
| `"12"` | `LAC` | `"144"` | Los Angeles Clippers |
| `"13"` | `LAL` | `"145"` | Los Angeles Lakers |
| `"14"` | `MIA` | `"147"` | Miami Heat *(ausente en el snapshot cuando tiene 0 bajas)* |
| `"15"` | `MIL` | `"148"` | Milwaukee Bucks |
| `"16"` | `MIN` | `"149"` | Minnesota Timberwolves |
| `"17"` | `BKN` | `"134"` | Brooklyn Nets |
| `"18"` | `NY` | `"151"` | New York Knicks |
| `"19"` | `ORL` | `"153"` | Orlando Magic |
| `"20"` | `PHI` | `"154"` | Philadelphia 76ers |
| `"21"` | `PHX` | `"155"` | Phoenix Suns |
| `"22"` | `POR` | `"156"` | Portland Trail Blazers |
| `"23"` | `SAC` | `"157"` | Sacramento Kings |
| `"24"` | `SA` | `"158"` | San Antonio Spurs |
| `"25"` | `OKC` | `"152"` | Oklahoma City Thunder |
| `"26"` | `UTAH` | `"160"` | Utah Jazz |
| `"27"` | `WSH` | `"161"` | Washington Wizards |
| `"28"` | `TOR` | `"159"` | Toronto Raptors |
| `"29"` | `MEM` | `"146"` | Memphis Grizzlies |
| `"30"` | `CHA` | `"135"` | Charlotte Hornets |

---

## 2. Alcance

- Nuevo módulo `backend/pipeline/espn_injuries.py` con cliente HTTP resiliente, caché SQLite de TTL corto (`1200 s` = 20 min), parser de `/injuries` (principal) y parser opcional del bloque `injuries` de `/summary?event=<id>`, doble guardia temporal `as_of_utc` y degradación *fail-safe*.
- Extensión `espn_team_id` (`"1"`–`"30"`) en `CanonicalTeamEntry` (`backend/pipeline/contracts.py`) y `resolve_nba_by_espn_team_id(...)` en `backend/pipeline/canonical_teams.py`.
- Inyección automática del reporte cualitativo de lesiones (local y visitante) en el contexto enviado al auditor **Gemini** mediante `InjuryAwareSignalOrchestrator(SignalOrchestrator)` conectado en `backend/web/runtime.py` (**sin modificar Specs 01–06**).
- Fixture offline determinista `tests/fixtures/web/nba/injuries.json` (usando `NBA-T01`..`NBA-T06`, `updated_at_utc <= MOCK_CLOCK_UTC`) para mantener `MOCK_MODE=true` 100 % offline.
- Endpoint aditivo de solo lectura `GET /api/v1/leagues/{league_id}/injuries` en `backend/web/app.py` (conservando `len(py_files) == 3`).
- Visibilidad clara en **Modo Simple** (`frontend/`, conservando `10` archivos): badge compacto de bajas relevantes en la tarjeta del partido y lista detallada local/visitante dentro de `<details>` *"Más información / ¿Por qué?"*, sin romper tests de Spec 07 ni Spec 09.

---

## 3. No-Alcance

- **Cero modificaciones en Specs 01–06** (`backend/core_math`, `backend/leagues`, `backend/adapters`, `backend/modeling`, `backend/odds`, `backend/gemini`, `backend/services`, `backend/api`).
- **Cero dependencias nuevas** en `pyproject.toml`, y cero `npm`/bundler/CDN en `frontend/`.
- **Separación cuantitativa inviolable (Constitución §3):** las lesiones **jamás** modifican `(mu, sigma)`, probabilidades, `fair_odds`, `EV%` ni `stake_pct` del motor Python; únicamente enriquecen el contexto cualitativo enviado a Gemini y se muestran al usuario.
- **Cero llamadas de red en `MOCK_MODE=true`.**
- **Cero soporte automático para Euroliga o NCAAB en esta spec:** para `euroleague` y `ncaab`, el proveedor devuelve `teams: {}` con `source="unsupported_league"` sin error ni cruce de datos entre ligas.
- **Cero alteración de `len(ExternalProvider) == 4`:** reutiliza `ExternalProvider.NBA_API` con clave de caché disjunta (`/apis/site/v2/sports/basketball/nba/injuries`).

---

## 4. Contratos Pydantic v2 (`STRICT`)

- **`CanonicalTeamEntry` (extensión en `backend/pipeline/contracts.py`):**
  - `espn_team_id: str = Field(pattern=r"^\d{1,2}$")` (único entre las 30 franquicias).
  - Lookup `resolve_nba_by_espn_team_id(espn_team_id: str) -> CanonicalTeamEntry`.
- **`InjuryStatus(StrEnum)`:** `OUT = "out"`, `DOUBTFUL = "doubtful"`, `QUESTIONABLE = "questionable"`, `DAY_TO_DAY = "day_to_day"`, `PROBABLE = "probable"`, `UNKNOWN = "unknown"`.
  - Mapeo determinista desde `status` / `type.abbreviation` (ej. `"Out"`/`"O"` → `OUT`, `"Doubtful"`/`"D"` → `DOUBTFUL`, `"Questionable"`/`"Q"` → `QUESTIONABLE`, `"Day-To-Day"`/`"DD"` → `DAY_TO_DAY`, `"Probable"`/`"P"` → `PROBABLE`; cualquier otro valor → `UNKNOWN`).
- **`PlayerInjuryRecord` (`STRICT`):**
  - `player_name: str = Field(min_length=1, max_length=128)`
  - `status: InjuryStatus`
  - `raw_status: str = Field(min_length=1, max_length=64)`
  - `out_for_season: bool` (`details.fantasyStatus.abbreviation == "OFS"`)
  - `injury_detail: str | None = Field(default=None, max_length=160)` (combinando `details.type`/`location`/`detail`/`side` si existen)
  - `return_date: str | None = Field(default=None, max_length=32)`
  - `short_comment: str | None = Field(default=None, max_length=280)` (sanitizado y truncado)
  - `updated_at_utc: UtcDatetime`
- **`TeamInjuryReport` (`STRICT`):**
  - `team_id: str = Field(min_length=1, max_length=64)` (`api_basketball_team_id` en live; `NBA-T0X` en mock)
  - `team_name: str = Field(min_length=1, max_length=128)`
  - `entries: tuple[PlayerInjuryRecord, ...] = ()`
- **`LeagueInjuriesSnapshot` (`STRICT`):**
  - `league_id: LeagueId`
  - `as_of_utc: UtcDatetime`
  - `fetched_at_utc: UtcDatetime | None = None`
  - `source: Literal["espn_live", "espn_cache", "mock_fixture", "unsupported_league", "unavailable"]`
  - `from_cache: bool`
  - `is_stale: bool`
  - `degraded: bool`
  - `teams: Mapping[str, TeamInjuryReport]`
  - `warnings: tuple[str, ...] = ()`

---

## 5. Cliente ESPN, Caché TTL Corto, Anti-Leakage y Fail-Safe

1. **Reutilización y TTL corto (`Q3`):**
   - `ESPN_INJURIES_ENDPOINT = "/apis/site/v2/sports/basketball/nba/injuries"`.
   - `INJURIES_CACHE_TTL_SECONDS = 1200` (`20` minutos).
   - Pasa obligatoriamente por `ResilientHttpClient` + `SQLiteCacheStore` bajo `ExternalProvider.NBA_API`, timeout `<= 10 s`, máx. `2` reintentos con *exponential backoff* y sanitización de errores.
2. **Doble guardia temporal anti-leakage (`as_of_utc`):**
   - **Guardia 1 (ventana en vivo):** en `MOCK_MODE=false`, solo se permite consultar ESPN por red si `abs(now_utc - as_of_utc) <= timedelta(hours=2)`. Si `as_of_utc` es histórico (`< now_utc - 2 h`), **prohibido salir a red**: únicamente se admite una entrada de caché con `fetched_at_utc <= as_of_utc`; de lo contrario devuelve `LeagueInjuriesSnapshot(source="unavailable", degraded=True, teams={}, warnings=("historical_injury_context_unavailable",))`.
   - **Guardia 2 (filtro por registro):** toda lesión con `updated_at_utc > as_of_utc` se descarta al parsear, y una re-verificación en Python lanza `DataLeakageError` ante cualquier registro remanente con `updated_at_utc > as_of_utc`.
3. **Degradación *fail-safe* absoluta:**
   - Ante error HTTP (`429`/`5xx`), timeout, JSON corrupto o Hard Cap diario alcanzado, el lector nunca tumba el análisis ni la API: si existe caché previa `<= as_of_utc`, la devuelve marcada con `from_cache=True, is_stale=True, degraded=True`; si no, devuelve `teams={}, source="unavailable", degraded=True` con `warning` sanitizado.
4. **Blindaje anti-`APROBAR` sobre datos stale o degradados (`Q5`):**
   - Si `snapshot.degraded` o `snapshot.is_stale` (o `source == "unavailable"`), **NO** se inyecta automáticamente el parte stale/incompleto como si fuera contexto fresco a Gemini. La UI sí puede mostrar el estado con advertencia explícita de desactualización, pero sin `news_text` manual Gemini se omite y el veredicto permanece en `REVISION_MANUAL` (fail-safe Spec 05).

---

## 6. Inyección Automática a Gemini y `MOCK_MODE=true`

- **Subclase `InjuryAwareSignalOrchestrator(SignalOrchestrator)`** en `backend/pipeline/espn_injuries.py`, instanciada en `backend/web/runtime.py` tanto en `_build_mock_container` como en `_build_live_container`.
- **Formateador puro `format_matchup_injury_context(home_team, away_team, snapshot, max_chars=2500)`:**
  - Genera un bloque determinista estrictamente cualitativo (encabezado UTC, bajas de equipo local y visitante ordenadas por severidad `OUT` → `DOUBTFUL` → `QUESTIONABLE` → `DAY_TO_DAY` → `PROBABLE` → `UNKNOWN`, nombre, estado, `OFS` si aplica, `injury_detail` y `short_comment` truncado).
  - Cero cuotas, probabilidades, líneas, `EV%` ni `stake` dentro del texto.
  - Truncado seguro a `<= 2 500` chars (holgadamente por debajo del límite `8 000` de `GeminiAuditRequest.news_text`).
  - Si ambos equipos tienen `0` bajas en un snapshot **fresco** (`degraded=False, is_stale=False`), genera texto explícito (`"Sin bajas reportadas por ESPN para <Local> ni <Visitante> al corte <UTC>."`) (decisión `Q4`).
  - Si el usuario ya suministró `news_text`, se concatena con separador claro (`"[Noticias manuales]\n...\n\n[Reporte automatico ESPN]\n..."`).
- **Regla de presupuesto Spec 05 intacta:** `SignalOrchestrator._get_or_run_gemini` solo llama a Gemini cuando `math_passed=True` (o `manual_override=True`). Las líneas descartadas matemáticamente siguen consumiendo `0` llamadas a Gemini.
- **`MOCK_MODE=true` 100 % offline:** lee `tests/fixtures/web/nba/injuries.json` (equipos `NBA-T01`..`NBA-T06`, bajas realistas y 1 partido sano sin bajas, todas con `updated_at_utc <= MOCK_CLOCK_UTC`). Prohibido abrir sockets.

---

## 7. Endpoint `GET /api/v1/leagues/{league_id}/injuries` y Visibilidad en Modo Simple

### 7.1 Backend (`backend/web/app.py`, `len(py_files) == 3`)
- Ruta aditiva de solo lectura: `GET /api/v1/leagues/{league_id}/injuries`.
- Query param opcional: `as_of_utc: str | None = None`.
  - Sin `as_of_utc`: usa `validate_as_of_utc(active_container.clock_fn())`.
  - Con `as_of_utc`: valida con `parse_utc_iso(...)` (HTTP `422` ante *naive* o malformado).
- Liga inexistente: HTTP `404` vía `require_league_config`.
- Respuesta HTTP `200`: `LeagueInjuriesSnapshot` (fail-safe; nunca expone secretos ni claves). Obtenida vía `active_container.orchestrator.get_league_injuries(cfg.league_id, cutoff)` cuando `isinstance(active_container.orchestrator, InjuryAwareSignalOrchestrator)` (o snapshot degradado `source="unavailable"` si se inyectara un orquestador base), manteniendo `AppContainer` (`backend/api/dependencies.py`) y Specs `01–06` intactos.

### 7.2 Frontend (`frontend/`, conservando exactamente `10` archivos)
- `api_client.mjs`: método #13 `getLeagueInjuries(leagueId, asOfUtc = undefined)`.
- `state.mjs`: campos `injuriesReport: null` e `injuriesByTeamId: Object.freeze({})` (purgados en `SELECT_LEAGUE`).
- `explainers.mjs`:
  - Helper puro `summarizeMatchupInjuries({ homeTeamId, awayTeamId, injuriesByTeamId, injuriesMeta })`.
  - Parámetros opcionales `injuriesByTeamId` e `injuriesMeta` en `renderSimpleSignalCards(analysis, options = {})` (100 % retrocompatible con Spec 07 y Spec 09):
    - **Badge compacto en la tarjeta del partido:** p. ej. `"Bajas: 2 OUT · 1 DD"` (o `"Sin bajas reportadas"` si snapshot fresco sin bajas, o `"Lesiones no disponibles (stale)"` si `degraded`/`is_stale`).
    - **Lista detallada dentro de `<details>` *"Más información / ¿Por qué?"*:** sub-listas escapadas (`escapeHtml`) para equipo local y visitante (nombre, estado, `OFS`, detalle, comentario breve y hora UTC de actualización).
    - Cero `<input>`, `<textarea>` o `<select>` emitidos por renderers puros.
- `app.mjs`: carga no bloqueante en `refreshLeagueSlices()` (un error en lesiones no impide mostrar partidos ni señales).
- `styles.css`: estilos responsivos de badges y lista de bajas sin `style=` inline.

---

## 8. Casos Borde Obligatorios (`E01–E16`)

| ID | Caso borde | Comportamiento esperado |
| --- | --- | --- |
| `E01` | ESPN responde `5xx` o timeout | Degrada fail-safe a caché stale `<= as_of_utc` (`is_stale=True, degraded=True`) o `teams={}, source="unavailable"`; el análisis no se cae. |
| `E02` | Hard Cap diario de `NBA_API` alcanzado | No sale a red; devuelve caché stale marcada `is_stale=True, degraded=True` o vacío con warning explícito. |
| `E03` | Payload JSON de ESPN corrupto o sin clave `injuries` | Emite warning sanitizado y devuelve `degraded=True, teams={}` sin excepción no controlada. |
| `E04` | Equipo con `espn_team_id` desconocido / All-Star | Descartado con warning sin tumbar los 30 equipos oficiales. |
| `E05` | Equipo sano ausente en `/injuries` (como Miami Heat `"14"`) | Se interpreta limpiamente como `0` bajas si el snapshot es fresco (`degraded=False, is_stale=False`). |
| `E06` | Lesión con `updated_at_utc > as_of_utc` | Filtrada antes de construir el snapshot; re-verificación Python lanza `DataLeakageError` ante fuga. |
| `E07` | `as_of_utc` histórico (`> 2 h` respecto a `now_utc`) | Prohibido llamar a ESPN en vivo; solo caché `<= as_of_utc` o `degraded=True` (`historical_injury_context_unavailable`). |
| `E08` | Snapshot `is_stale=True` o `degraded=True` en análisis automático | No se auto-inyecta a Gemini; sin `news_text` manual queda en `REVISION_MANUAL` (fail-safe Spec 05). |
| `E09` | Ambos equipos con `0` bajas en snapshot fresco | Inyecta nota explícita `"Sin bajas reportadas por ESPN..."` (según `Q4`). |
| `E10` | `news_text` manual + reporte automático ESPN fresco | Ambos se fusionan de forma determinista respetando `<= 8 000` chars y cero campos cuantitativos. |
| `E11` | Señal con `math_passed=False` y `manual_override=False` | Gemini consume `0` llamadas aunque existan bajas automáticas en ESPN. |
| `E12` | Liga `euroleague` o `ncaab` | Devuelve `source="unsupported_league", teams={}`, `0` llamadas HTTP, sin error. |
| `E13` | `MOCK_MODE=true` con `socket.socket` bloqueado | Usa `tests/fixtures/web/nba/injuries.json` offline (`0` llamadas de red). |
| `E14` | Payload XSS en `player_name` o `short_comment` | Escapado completo con `escapeHtml` en `explainers.mjs`. |
| `E15` | Cambio de liga (`nba` → `euroleague`) | `SELECT_LEAGUE` purga `injuriesReport` e `injuriesByTeamId` sin cruce entre ligas. |
| `E16` | `GET /api/v1/leagues/{id}/injuries` con liga inválida o `as_of_utc` naive | HTTP `404` liga desconocida; HTTP `422` `as_of_utc` inválido/naive. |

---

## 9. Escenarios de Prueba Verificables (`T01–T07`)

| ID | Suite | Verificación exacta |
| --- | --- | --- |
| `T01` | Python | Catálogo de 30 `espn_team_id` únicos (`"1"`–`"30"`), resolución de `"14"` (MIA), `"12"` (LAC), `"27"` (WSH) y error ante `"99"`. |
| `T02` | Python | Parser de `/injuries` (incluyendo `shortComment`, `OFS`, `DD`, `Out`, equipo sano ausente, equipo desconocido) y parser opcional del bloque `injuries` de `/summary`. |
| `T03` | Python | Caché SQLite TTL `1200 s`, doble guardia `as_of_utc` (`E06`, `E07`), timeout/5xx/Hard Cap/JSON corrupto (`E01–E03`) y `euroleague`/`ncaab` (`E12`). |
| `T04` | Python | `InjuryAwareSignalOrchestrator`: auto-inyección fresca, fusión con `news_text` manual (`E10`), `0` bajas frescas (`E09`), bloqueo de auto-inyección cuando `is_stale`/`degraded` (`E08`) y `0` llamadas a Gemini cuando `math_passed=False` (`E11`). |
| `T05` | Node v26 | `api_client.mjs` (`13` endpoints), `state.mjs` (purga `injuriesByTeamId` en `SELECT_LEAGUE`), `explainers.mjs` (`summarizeMatchupInjuries`, badge compacto, `<details>` con listas local/visitante, XSS neutralizado, cero `<input>`/`<textarea>`/`<select>`). |
| `T06` | `pytest` E2E offline | `GET /api/v1/leagues/nba/injuries` en `MOCK_MODE=true` (0 red), `euroleague` `unsupported_league`, `404`/`422`, y renderizado Node real con JSON del backend. |
| `T07` | Higiene y DoD | `len(py_files) == 3` en `backend/web/`, `len(fe_files) == 10` en `frontend/`, cero secretos, cero `style=`/`<script>` inline/`PUT|PATCH|DELETE`/`http(s)://`, cobertura Node `>= 80 %`, `backend/pipeline >= 90 %`, `backend/web >= 85 %` y `mypy --strict` sobre los 10 paquetes. |

---

## 10. Definition of Done (DoD) y Kill Criteria

- **DoD:** todos los checks `T01–T07` y `E01–E16` en verde, cero regresiones en Specs `01–09`, `mypy --strict` limpio en los 10 paquetes y cobertura mínima intacta (`Node v26 >= 80 %` líneas/ramas/funciones en 7 módulos puros; `backend/pipeline >= 90 %`; `backend/web >= 85 %`).
- **Kill Criteria:** bloquear avance si las lesiones alteran cualquier cálculo cuantitativo (`mu`, `sigma`, `EV%`, `stake`), si se inyectan datos stale como frescos para emitir `APROBAR`, si se filtran datos futuros (`updated_at_utc > as_of_utc`), o si se requiere modificar Specs `01–06`.

---

## 11. Decisiones Ratificadas (`Q1–Q6`)

- **`Q1` — ✅ Aprobada (Opción A):** `InjuryAwareSignalOrchestrator(SignalOrchestrator)` en `backend/pipeline/espn_injuries.py`, conectado en `backend/web/runtime.py` + endpoint aditivo `GET /api/v1/leagues/{league_id}/injuries` en `backend/web/app.py` (`len(py_files) == 3`), sin tocar Specs `01–06` (`backend/services/` ni `backend/api/`).
- **`Q2` — ✅ Aprobada (Opción A):** usar `/injuries` como fuente principal (1 sola llamada HTTP para toda la NBA con `shortComment`/`longComment`) + `espn_team_id` (`"1"`–`"30"`) en `canonical_teams.py` + parser opcional del bloque `injuries` de `/summary`.
- **`Q3` — ✅ Aprobada (Opción A):** TTL de `1200 s` (20 minutos) bajo `ExternalProvider.NBA_API` reutilizando `ResilientHttpClient` y `SQLiteCacheStore` (`len(ExternalProvider) == 4`).
- **`Q4` — ✅ Aprobada (Opción A):** en partidos sanos (`0` bajas dentro de un snapshot fresco), inyectar nota explícita (`"Sin bajas reportadas por ESPN para <Local> ni <Visitante> al corte <UTC>."`) para que Gemini pueda emitir `APROBAR` normalmente.
- **`Q5` — ✅ Aprobada (Opción A):** modo fail-safe ante caché *stale* o ESPN caída: mostrar advertencia en UI pero **NO** auto-inyectar datos vencidos a Gemini (degradando a `REVISION_MANUAL` salvo `news_text` manual).
- **`Q6` — ✅ Aprobada (Opción A):** alcance automático para `LeagueId.NBA` (`euroleague`/`ncaab` retornan `source="unsupported_league"`, `teams={}` sin error) + badge compacto en Modo Simple y listas local/visitante dentro de `<details>` *"Más información / ¿Por qué?"*, manteniendo exactamente `10` archivos en `frontend/`.
