# Especificación 12b — Calendario de Partidos Futuros y Actualización desde la UI (`12b-schedule-calendar-ui`)

| Campo | Valor |
| --- | --- |
| **ID** | `12b-schedule-calendar-ui` |
| **Versión** | `v1.1.0` |
| **Estado** | 🟢 APROBADA (2026-12-26) |
| **Fecha** | `2026-12-26` |
| **Constitución** | `§0` (Reglas Absolutas), `§2` (Anti-Leakage `as_of_utc`, `MOCK_MODE` y Hard Cap), `§4` (Gobernanza SDD, Higiene y Calidad) |
| **Dependencias** | `Spec 02 (league-schemas)`, `Spec 03 (stats-adapters)`, `Spec 04 (odds-client)`, `Spec 06 (paper-trading)`, `Spec 07 (frontend-ui)`, `Spec 08 (live-pipeline)`, `Spec 08b (espn-ingestor)`, `Spec 09 (intuitive-ui)`, `Spec 10 (espn-injuries)`, `Spec 12 (auto-settle-clv)` |
| **ADR** | `ADR-0016` (Aceptada) |
| **Ámbito previsto (tras aprobar Plan/Tasks)** | `backend/pipeline/` (`schedule_refresh.py`, `contracts.py`, `__init__.py`), `backend/web/app.py` (`len(py_files) == 3`) y `frontend/` (`index.html`, `styles.css`, `api_client.mjs`, `state.mjs`, `explainers.mjs`, `renderers.mjs`, `app.mjs`, manteniendo `len(fe_files) == 10`). **Cero cambios** en Specs cerradas `01–06` (`core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`), **cero migraciones SQLite** y **cero dependencias nuevas**. |

---

## §1. Objetivo y Motivación Operativa

Permitir al usuario explorar el **calendario de partidos futuros (hasta 7 días)** y **actualizar la cartelera desde ESPN con un clic** directamente desde el **Paso 2 ("Analiza los partidos")** de **Modo Simple**, eliminando la necesidad de abrir la terminal para ejecutar `ingest-schedule`, y ofreciendo una explicación amigable en español cuando un partido futuro todavía no tiene líneas publicadas en `The Odds API`.

Todo el diseño preserva intactos:
- El aislamiento de Specs cerradas `01–06` y el esquema actual de `data/engine.db`.
- La caché SQLite, el Hard Cap diario de `ExternalProvider.NBA_API` (`DAILY_NBA_API_LIMIT`) y el bloqueo absoluto de red en `MOCK_MODE=true`.
- La política de seguridad del navegador: CSP `'self'`, cero CDN/bundlers/librerías externas, `len(py_files) == 3` en `backend/web/` y `len(fe_files) == 10` en `frontend/`.

---

## §2. Alcance

1. **Filtrado read-only por fecha/rango en `GET /api/v1/leagues/{league_id}/games`:**
   - Parámetros opcionales `date=YYYY-MM-DD` o `days=1..7` sobre partidos `SCHEDULED` ya persistidos en `data/engine.db` (`0` llamadas externas).
   - Retrocompatibilidad del 100 % cuando no se envía ninguno de los dos filtros.
2. **Sincronización explícita `POST /api/v1/leagues/{league_id}/games/refresh`:**
   - Descarga incremental bajo demanda de partidos futuros desde ESPN (`days` en `1..7`, `start_date` opcional) reutilizando `EspnStatsIngestor.ingest_schedule(...)`, `ResilientHttpClient` y `SQLiteCacheStore`.
   - En `MOCK_MODE=true`, bloquea la red y devuelve los partidos de fixtures locales en el rango solicitado con `source="mock_fixture"` y advertencia explícita.
   - Respeta el Hard Cap diario y captura fallos upstream (`DailyHardCapExceededError`, `ExternalAPIError`) devolviendo estado degradado + partidos ya almacenados en SQLite en lugar de tumbar el servidor.
3. **Calendario y botón de actualización en `frontend/` (Paso 2 de Modo Simple):**
   - Selector nativo `<input type="date">` (`UTC`), botón rápido **"Todos los proximos"**, botón **"Actualizar calendario"** con indicador de carga (`disabled` + *"Actualizando..."*) y mensaje de estado (`aria-live="polite"`).
4. **Mensaje amigable ante partidos futuros sin cuotas abiertas:**
   - Traducción clara en español (`formatFriendlyApiError`) cuando `POST /analyze/game` devuelve `404 not_found` con `No unambiguous odds event matched game`, explicando que las casas aún no han abierto línea para ese partido.

---

## §3. No-Alcance

- **Cero modificaciones** en los 8 paquetes cerrados de Specs `01–06` (`backend/core_math/`, `leagues/`, `adapters/`, `modeling/`, `odds/`, `gemini/`, `services/`, `api/`).
- **Cero migraciones SQLite** ni tablas/columnas nuevas.
- **Cero dependencias nuevas** en `pyproject.toml`, **cero `npm`**, **cero CDN** y **cero widgets de calendario JS externos**.
- **Cero llamadas automáticas a `The Odds API` o `Gemini`** al refrescar el calendario (solo horarios de ESPN, `$0`).
- **Cero cron/scheduler embebido** dentro de `uvicorn`.
- **Cero modificación de la lógica de veredictos** ni generación de cuotas sintéticas cuando no hay línea publicada.

---

## §4. Contrato Backend — Filtrado en `GET /api/v1/leagues/{league_id}/games`

Endpoint existente en `backend/web/app.py`, ampliado de forma aditiva y 100 % retrocompatible:

```text
GET /api/v1/leagues/{league_id}/games?as_of_utc=...&date=YYYY-MM-DD&days=1..7
```

### 4.1 Parámetros de consulta

| Parámetro | Tipo | Regla |
| --- | --- | --- |
| `as_of_utc` | `str \| None` | Opcional. `None`, `""` o solo espacios → `clock_fn()` (comportamiento vigente desde `721ac6a`). Naive o malformado → HTTP `422 invalid_as_of_utc`. |
| `date` | `str \| None` | Opcional. Formato estricto `YYYY-MM-DD` (día calendario **UTC**). Filtra `max(cutoff, date 00:00:00Z) <= tipoff_utc < (date + 1d) 00:00:00Z`. |
| `days` | `int \| None` | Opcional. Entero en `[1, 7]`. Filtra `cutoff <= tipoff_utc < (cutoff.date() + timedelta(days=days)) 00:00:00Z`. |

### 4.2 Validaciones y errores

- Si se envían `date` **y** `days` simultáneamente → HTTP `422 adapter_validation_error` (filtros mutuamente excluyentes).
- Si `date` no cumple `YYYY-MM-DD` o no es una fecha real (ej. `2026-02-30`) → HTTP `422 adapter_validation_error`.
- Si `days < 1` o `days > 7` (o no es entero) → HTTP `422 request_validation_error`.
- Liga desconocida → HTTP `404 not_found`.
- **Sin `date` ni `days`:** devuelve todos los partidos `SCHEDULED` con `tipoff_utc >= cutoff`, idéntico al comportamiento actual.
- **Cero llamadas HTTP externas** bajo cualquier combinación de parámetros.

### 4.3 Respuesta (`ScheduledGamesResponse`, `STRICT`)

Mantiene intactos los campos actuales y añade dos metadatos opcionales con default `None`:

```python
class ScheduledGamesResponse(BaseModel):
    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    games: tuple[ScheduledGameSummary, ...]
    date_filter: str | None = None
    days_filter: int | None = None
```

---

## §5. Contrato Backend — Sincronización Explícita `POST /api/v1/leagues/{league_id}/games/refresh`

Endpoint nuevo aditivo en `backend/web/app.py` (`len(py_files) == 3`), respaldado por `refresh_league_schedule(...)` en `backend/pipeline/`:

```text
POST /api/v1/leagues/{league_id}/games/refresh
```

### 5.1 Contratos Pydantic v2 (`STRICT`)

```python
class RefreshScheduleRequest(BaseModel):
    model_config = STRICT

    days: int = Field(default=5, ge=1, le=7)
    start_date: str | None = Field(default=None, min_length=10, max_length=10)


class RefreshScheduleResponse(BaseModel):
    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    source: Literal[
        "espn_live",
        "espn_cache",
        "mock_fixture",
        "unsupported_league",
        "degraded",
    ]
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    days_requested: int = Field(ge=1, le=7)
    http_calls_made: int = Field(ge=0, le=7)
    games_upserted: int = Field(ge=0)
    hard_cap_blocked: bool = False
    partial: bool = False
    warnings: tuple[str, ...] = ()
    games: tuple[ScheduledGameSummary, ...] = ()
```

### 5.2 Reglas de validación

- `start_date`: opcional; si se omite (`None`), usa `cutoff.date()`. Si se especifica, debe cumplir `YYYY-MM-DD` real y caer dentro de `[cutoff.date() - 1d, cutoff.date() + 30d]` (de lo contrario → HTTP `422 adapter_validation_error`).
- `days`: entero en `[1, 7]`, defecto `5` (`Q1`).
- Liga desconocida → HTTP `404 not_found`.

### 5.3 Comportamiento por modo y liga

| Escenario | Llamadas red | `source` | Comportamiento exacto |
| --- | --- | --- | --- |
| `MOCK_MODE=true` (cualquier liga) | `0` | `"mock_fixture"` | Bloquea red; devuelve partidos de fixtures locales dentro de `[start_date, start_date + days)` con `tipoff_utc >= cutoff`, `http_calls_made=0`, `games_upserted=0` y advertencia explícita. |
| `MOCK_MODE=false` + `nba` (todo servido desde caché fresca) | `0` | `"espn_cache"` | Reutiliza `EspnStatsIngestor.ingest_schedule(...)`; actualiza SQLite si corresponde y devuelve partidos actualizados. |
| `MOCK_MODE=false` + `nba` (≥ 1 llamada a ESPN) | `1..days` (≤ `7`) | `"espn_live"` | Respeta `SQLiteCacheStore`, TTL de `/scoreboard` y Hard Cap `DAILY_NBA_API_LIMIT`. Re-consulta `games_provider` tras la ingesta y devuelve los partidos futuros persistidos en el rango. |
| `MOCK_MODE=false` + `nba` (Hard Cap alcanzado o error 429/5xx/timeout) | `0..days` | `"degraded"` | Captura `DailyHardCapExceededError` y `ExternalAPIError` sin lanzar HTTP `500`; marca `hard_cap_blocked` / `partial=True`, emite advertencia sanitizada con `SecretRedactor` y devuelve los partidos ya guardados en `data/engine.db`. |
| `MOCK_MODE=false` + `euroleague` / `ncaab` (`Q3`) | `0` | `"unsupported_league"` | No invoca `API-Basketball` (protege cuota/plan gratuito); devuelve partidos ya persistidos en `data/engine.db` + advertencia clara. |

### 5.4 Inferencia determinista de temporada (`season`) para NBA (`Q2`)

Para no hardcodear `"2026-2027"` ni exigir que el usuario sepa el string de temporada en la UI:
1. Consultar el `season` más reciente de `games` para `league_id = 'nba'` en `data/engine.db` (o del modelo persistido si existe y no hay partidos).
2. Si la BD está vacía, aplicar la regla determinista de calendario NBA sobre `start_date`:
   - Si `start_date.month >= 8` → `f"{year}-{year + 1}"`
   - En caso contrario → `f"{year - 1}-{year}"`

### 5.5 Protección de presupuesto antes de salir a red

Antes de llamar a `EspnStatsIngestor.ingest_schedule(...)`, revisar la cuota restante de `ExternalProvider.NBA_API`; si el día ya llegó al Hard Cap y falta caché fresca para una fecha, no intentar red, marcar `hard_cap_blocked=True`, `partial=True`, y responder con `source="degraded"` más las fechas disponibles localmente (y la advertencia sanitizada correspondiente).

---

## §6. Contrato Frontend (`frontend/`, `10` archivos exactos, CSP `'self'`)

### 6.1 Cambios mínimos por archivo

| Archivo | Cambio exacto |
| --- | --- |
| `frontend/index.html` | Dentro del **Paso 2 (`#panel-simple`)**, añadir una barra compacta de calendario (`role="group"`): etiqueta `<label for="simple-schedule-date">Fecha (UTC)</label>`, `<input type="date" id="simple-schedule-date">`, botón `#btn-clear-schedule-date` (*"Todos los proximos"*), botón `#btn-refresh-schedule` (*"Actualizar calendario"*) y `<div id="simple-schedule-feedback" aria-live="polite"></div>`. |
| `frontend/js/api_client.mjs` | Ampliar método #12 `listScheduledGames(leagueId, asOfUtc = undefined, filter = undefined)` para aceptar `{ date, days }` opcionalmente (retrocompatible). Añadir método #15 `refreshScheduledGames(leagueId, payload = {})` (`POST /api/v1/leagues/{league_id}/games/refresh`). |
| `frontend/js/state.mjs` | Añadir `scheduleDateFilter: ""`, `scheduleRefreshing: false`, `scheduleFeedback: null` en `createInitialState()`. Acciones nuevas: `SET_SCHEDULE_DATE`, `SET_SCHEDULE_REFRESHING`, `SET_SCHEDULE_FEEDBACK`. Purgar las 3 en `SELECT_LEAGUE` (`INV-UI-07`). |
| `frontend/js/explainers.mjs` | Añadir helper puro `formatFriendlyApiError(error)` que traduce: (a) `not_found` con `No unambiguous odds event matched game` → *"Las casas de apuestas aun no han abierto lineas para este partido futuro. Prueba de nuevo mas cerca del inicio del partido."* (conservando el contexto original si se requiere depurar); (b) `daily_hard_cap_reached` → mensaje claro de tope diario alcanzado; (c) errores de fecha/rango (`adapter_validation_error`). Añadir helper `renderScheduleFeedback(feedback)` (XSS-safe, cero `<input>`/`<select>`/`<textarea>`). |
| `frontend/js/renderers.mjs` | En `renderErrorBanner(error)`, mantener el código/mensaje sanitizado y admitir opcionalmente una sugerencia/explicación amigable cuando `error.hint` está presente (retrocompatible al 100 % cuando se omite). |
| `frontend/js/app.mjs` | - Al cambiar `#simple-schedule-date`: despachar `SET_SCHEDULE_DATE` y recargar `listScheduledGames(lid, asOf, date ? { date } : undefined)` (sin recargar todo el sistema).<br>- Al pulsar `#btn-clear-schedule-date`: limpiar fecha, despachar `SET_SCHEDULE_DATE` `""` y recargar todos los próximos partidos.<br>- Al pulsar `#btn-refresh-schedule`: despachar `SET_SCHEDULE_REFRESHING=true` (`disabled` + texto *"Actualizando..."*), llamar `refreshScheduledGames(lid, { days: 5, start_date: state.scheduleDateFilter || null })`, actualizar `scheduledGames`, mostrar `scheduleFeedback` (conteo, fuente `espn_live`/`espn_cache`/`mock_fixture`/`degraded`/`unsupported_league` y warnings), y llamar `refreshSystem()` para reflejar el nuevo consumo de Hard Cap.<br>- En `runSafe(task)` o handlers de análisis: enriquecer errores capturados con `formatFriendlyApiError(...)`. |
| `frontend/styles.css` | Estilos compactos `.schedule-bar`, `.schedule-feedback`, `.schedule-feedback-warn`, `.schedule-feedback-ok` con diseño responsive para móvil y PC (cero `style=`, cero `@import`, cero CDN). |

### 6.2 Mensajes amigables cuando un partido futuro no tiene cuotas

- Cuando el usuario elige un partido futuro y pulsa **"Analizar partido seleccionado"**, si el backend responde `404 not_found` con `No unambiguous odds event matched game ...`:
  - La UI **NO** debe mostrar un mensaje críptico de error técnico como única guía.
  - Mostrará una explicación clara en español: **`"Sin cuotas disponibles todavia"`** — *"Las casas de apuestas aun no han abierto linea para este partido (es normal en partidos programados con varios dias de anticipacion). Intenta de nuevo mas cerca del inicio."*
- Cuando el desplegable de partidos está vacío para la fecha elegida, mostrar explícitamente *"Sin partidos programados para la fecha seleccionada"* (diferenciando de cuando no hay partidos cargados en absoluto).

---

## §7. Invariantes (`INV-S12B-01` a `INV-S12B-06`)

| ID | Invariante | Garantía |
| --- | --- | --- |
| `INV-S12B-01` | **Cero red en `GET /games`:** filtrar por `date` o `days` jamás dispara llamadas HTTP ni escribe en SQLite. | Test con `socket.socket` bloqueado |
| `INV-S12B-02` | **Bloqueo de red en `MOCK_MODE=true`:** `POST /games/refresh` jamás toca red con `MOCK_MODE=true` y devuelve `source="mock_fixture"`. | `httpx.MockTransport` + socket bloqueado |
| `INV-S12B-03` | **Techo y presupuesto:** `days` acotado estrictamente a `[1, 7]`; `POST /games/refresh` jamás invoca `The Odds API` ni `Gemini`, y respeta `DAILY_NBA_API_LIMIT` + caché SQLite. | Conteo de llamadas + `api_usage_log` |
| `INV-S12B-04` | **Aislamiento por liga:** cero cruce de partidos ni filtros entre `nba`, `euroleague` y `ncaab`; `SELECT_LEAGUE` purga `scheduleDateFilter`, `scheduleRefreshing` y `scheduleFeedback`. | Tests backend + Node v26 |
| `INV-S12B-05` | **Seguridad y conteos estáticos:** `backend/web/` mantiene exactamente `3` `.py`, `frontend/` mantiene exactamente `10` archivos, CSP `'self'`, cero claves, escape XSS estricto y cero `<input>`/`<select>`/`<textarea>` en `renderers.mjs` / `explainers.mjs`. | `test_t08_static_hygiene_backend_web_and_frontend` |
| `INV-S12B-06` | **Inmutabilidad de Specs cerradas `01–06`:** cero cambios en `core_math`, `leagues`, `adapters`, `modeling`, `odds`, `gemini`, `services`, `api`, `pyproject.toml` ni esquema SQLite. | `git diff` |

---

## §8. Casos Borde Obligatorios (`E01–E12`)

| ID | Escenario | Comportamiento esperado |
| --- | --- | --- |
| `E01` | `GET /games?date=2026-12-27` con partidos en 26, 27 y 28 UTC | Devuelve solo los del `2026-12-27` UTC con `tipoff_utc >= cutoff` y `date_filter="2026-12-27"`. |
| `E02` | `GET /games?days=3` | Devuelve solo partidos `SCHEDULED` en `[cutoff, cutoff.date() + 3d 00:00Z)` y `days_filter=3`. |
| `E03` | `GET /games?date=2026-12-27&days=3` | HTTP `422 adapter_validation_error` (excluyentes). |
| `E04` | `GET /games?date=2026-02-30` o `GET /games?days=0` / `days=8` | HTTP `422`. |
| `E05` | `POST /games/refresh` con `MOCK_MODE=true` | HTTP `200`, `source="mock_fixture"`, `http_calls_made=0`, `games_upserted=0`, warning visible, `0` sockets. |
| `E06` | `POST /games/refresh` para `nba` en modo real con caché caliente | HTTP `200`, `source="espn_cache"`, `http_calls_made=0`. |
| `E07` | `POST /games/refresh` para `nba` con Hard Cap `DAILY_NBA_API_LIMIT` alcanzado | HTTP `200`, `source="degraded"`, `hard_cap_blocked=True`, `partial=True`, partidos locales preservados, warning redactada. |
| `E08` | `POST /games/refresh` para `nba` ante ESPN `503`/timeout | HTTP `200`, `source="degraded"`, `partial=True`, partidos locales preservados, sin stack trace ni secretos. |
| `E09` | `POST /games/refresh` para `euroleague` o `ncaab` en modo real | HTTP `200`, `source="unsupported_league"`, `http_calls_made=0`, partidos locales preservados + aviso. |
| `E10` | `POST /games/refresh` con `start_date` fuera de `[hoy - 1d, hoy + 30d]` o `days=8` | HTTP `422`. |
| `E11` | `POST /analyze/game` devuelve `404 not_found` (`No unambiguous odds event matched game`) | UI muestra mensaje amigable en español indicando que aún no hay cuotas abiertas para ese partido futuro. |
| `E12` | Texto con `<script>` en `warnings` de refresh o en error de API | Renderizado estrictamente escapado (`escapeHtml`), cero XSS. |

---

## §9. Escenarios de Prueba Verificables (`T01–T06`)

| ID | Cobertura | Verificación exigida (`socket.socket` bloqueado) |
| --- | --- | --- |
| `T01` | Filtrado `GET /games` (`E01–E04`) | Valida `date`, `days`, exclusión mutua, límites `1..7`, fecha inválida, retrocompatibilidad sin filtros y `0` red. |
| `T02` | `POST /games/refresh` en `MOCK_MODE=true` (`E05`) | Devuelve fixtures locales con `source="mock_fixture"`, `0` llamadas HTTP y advertencia explícita. |
| `T03` | `POST /games/refresh` NBA en vivo con `httpx.MockTransport` (`E06–E08`, `E10`) | Cubre `espn_live`, `espn_cache` (`0` HTTP), Hard Cap (`degraded`), upstream `503` (`degraded`), inferencia de `season` (BD y fallback calendario) y validación de `start_date`/`days`. |
| `T04` | `POST /games/refresh` multi-liga (`E09`) | Confirma `unsupported_league` con `0` llamadas para `euroleague` y `ncaab`. |
| `T05` | UI Node v26 (`E11–E12`, `INV-UI-07`) | Método #15 `refreshScheduledGames`, filtro `{ date, days }` en `listScheduledGames`, acciones `SET_SCHEDULE_DATE` / `SET_SCHEDULE_REFRESHING` / `SET_SCHEDULE_FEEDBACK` + purga en `SELECT_LEAGUE`, `formatFriendlyApiError`, `renderScheduleFeedback`, escape XSS y cero `<input>` en renderers. |
| `T06` | Higiene estática y E2E (`INV-S12B-05`, `INV-S12B-06`) | `len(py_files) == 3`, `len(fe_files) == 10`, CSP `'self'`, cero `style=` / CDN y cero cambios en Specs `01–06`. |

---

## §10. Definition of Done (DoD) y Kill Criteria

**DoD obligatorio (tras aprobar Spec, Plan y Tasks):**
- `backend/pipeline`: cobertura de ramas `>= 90 %`.
- `backend/web`: cobertura de ramas `>= 85 %`.
- Node v26 (7 módulos puros de `frontend/js/`): cobertura `>= 80 %` en líneas, ramas y funciones.
- Regresión completa de los 10 paquetes backend + `mypy --strict` sobre los 10 paquetes con `0` errores.
- `socket.socket` bloqueado en todos los tests offline y cero cambios en Specs `01–06`.

**Kill Criteria (bloqueo inmediato):**
- Cualquier llamada HTTP en `GET /games` o en `MOCK_MODE=true`.
- Cualquier llamada a `The Odds API` o `API-Basketball` al pulsar *"Actualizar calendario"*.
- Superar `7` días por petición o evadir el Hard Cap diario `DAILY_NBA_API_LIMIT`.
- Romper `len(py_files) == 3`, `len(fe_files) == 10`, CSP `'self'` o cualquier test existente de Specs `01–12`.

---

## §11. Decisiones Ratificadas (`Q1–Q5`, 2026-12-26)

- **`Q1` — Ventana por defecto en UI — Aprobada:** `days = 5` por defecto al pulsar *"Actualizar calendario"* (configurable `1..7` en la API), cubriendo casi una semana con `<= 5` llamadas a ESPN (`0` cuando ya están cacheadas en SQLite).
- **`Q2` — Inferencia automática de `season` NBA — Aprobada:** leer el `season` más reciente de `games` en `data/engine.db` (o del modelo persistido si aún no hay partidos), con fallback determinista por calendario (`YYYY-(YYYY+1)` si `mes >= 8`, sino `(YYYY-1)-YYYY`).
- **`Q3` — `POST /games/refresh` para `euroleague` y `ncaab` en modo real — Aprobada:** devolver `source="unsupported_league"` con los partidos ya guardados en SQLite (`0` llamadas a `API-Basketball` para proteger el plan gratuito) y aviso claro en la UI.
- **`Q4` — Zona horaria del selector `<input type="date">` — Aprobada:** día calendario **UTC estricto** con etiqueta visible `Fecha (UTC)` (alineado con `as_of_utc` y Constitución §2) y fecha/hora exactas en cada opción del desplegable.
- **`Q5` — Ubicación arquitectónica — Aprobada:** `refresh_league_schedule(...)` en `backend/pipeline/schedule_refresh.py` (+ contratos en `backend/pipeline/contracts.py` y re-exports en `backend/pipeline/__init__.py`) y `POST /api/v1/leagues/{league_id}/games/refresh` directamente en `backend/web/app.py`, manteniendo `len(py_files) == 3`, `len(fe_files) == 10` y cero cambios en Specs `01–06`.
