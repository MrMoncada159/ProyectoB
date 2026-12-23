# Spec 09 — Interfaz Intuitiva con Divulgación Progresiva (`09-intuitive-ui`)

| Campo | Valor |
| --- | --- |
| ID | `09-intuitive-ui` |
| Versión | `v1.1.0` |
| Estado | `🟢 APROBADA (2026-12-22)` |
| Fecha | `2026-12-22` |
| Constitución | `§0, §1, §3, §4` |
| Dependencias | `Spec 06 (backend/api)`, `Spec 07 (frontend + backend/web)`, `Spec 08 / 08b (live pipeline)` |
| ADR | `ADR-0012 (Aceptada)` |
| Ámbito | `backend/web/app.py`, `backend/web/__init__.py` (únicamente endpoint aditivo de solo lectura `GET /api/v1/leagues/{league_id}/games`, sin tocar Specs 01–06), `frontend/` (`10` archivos incluyendo `frontend/js/explainers.mjs`), `tests/frontend/` y `tests/test_web_e2e.py` |

---

## 1. Objetivo y Principios de Divulgación Progresiva

Rediseñar la distribución y presentación de `frontend/` para que cualquier persona —incluso sin experiencia previa en apuestas deportivas ni estadística— entienda de inmediato **qué jugada se evalúa, si conviene o no, cuánto arriesgar en práctica y por qué**, manteniendo **intactas** todas las métricas técnicas, auditorías, controles y garantías constitucionales entregadas en Spec 07.

### Principios rectores
1. **Claridad primero, profundidad a un clic:** la vista inicial (**Modo Simple**) muestra únicamente la decisión comprensible, la traducción humana de la línea y el motivo en 1 frase; todo el detalle matemático y cualitativo vive bajo un desplegable nativo `<details>` y en la pestaña **Panel Avanzado**.
2. **Cero mentiras visuales (anti-engaño):** los badges preservan siempre los literales exactos del backend (`APROBAR`, `REVISION_MANUAL`, `DESCARTAR`, `EN_PRUEBAS`, `LISTA_PARA_OPERAR`). La interfaz jamás convierte un fallo, un estado desconocido o una falta de auditoría en `APROBAR`, ni marca una liga lista si el Go-Live Gate no devuelve sus 4 condiciones en `true`.
3. **Banca de práctica puramente local y visual:** el monto en moneda/unidades calculado a partir de una banca de práctica nunca sale del navegador, nunca altera `stake_pct` ni los topes constitucionales (`0.25x Kelly`, `<= 2%` por jugada, `<= 6%` diario), y siempre lleva etiqueta visible de simulación / Paper Trading.
4. **Cero pérdida de funcionalidad:** cada formulario, tabla, snapshot inmutable, gráfica SVG de calibración y cuota de Hard Cap de Spec 07 permanece disponible y operativo.
5. **Cero dependencias externas:** Vanilla HTML5 + CSS3 + ES Modules `.mjs` servidos por FastAPI bajo CSP estricta `'self'`, sin `npm`, bundler, CDN ni fuentes externas.

---

## 2. Alcance

- Rediseño de `frontend/index.html`, `frontend/styles.css` y módulos ES `.mjs` (`10` archivos en total, incorporando `frontend/js/explainers.mjs` según `Q2`) bajo divulgación progresiva en dos vistas accesibles: **Modo Simple** y **Panel Avanzado**.
- Endpoint aditivo de solo lectura `GET /api/v1/leagues/{league_id}/games` en `backend/web/app.py` (sin tocar Specs 01–06 ni añadir archivos en `backend/web/`, según `Q1` Opción B) para poblar el selector de partidos programados con nombres reales de equipos y hora antes de analizar, y mostrarlos en las tarjetas.
- Barra de estado global persistente en ambas vistas con banners de `MOCK_MODE`, `EN_PRUEBAS` / `LISTA_PARA_OPERAR`, alerta de Hard Cap alcanzado y advertencias de caché stale / bloqueo de red.
- Flujo guiado en 2 pasos dentro de **Modo Simple**, con campo opcional de **banca de práctica** validado localmente.
- Traducción humana determinista de jugadas (`Spread` y `Over/Under`) para líneas medias (`.5`), enteras (`.0`) y cuartos de línea (`.25` / `.75`), más etiqueta de *"Línea alternativa"*.
- Desplegable nativo `<details>` **"Más información / ¿Por qué?"** en cada tarjeta de jugada con números técnicos completos, resumen seguro de `features_json`, auditoría completa de `gemini_json` y explicaciones breves en español llano.
- Reubicación ordenada de todos los paneles técnicos de Spec 07 en **Panel Avanzado**, añadiendo un **glosario desplegable** de términos técnicos (`EV%`, `Kelly`, `CLV`, `Log-Loss`, `Calibración / ECE`, `Hándicap`, `Over/Under`, `Cuota justa`, `Go-Live Gate`).
- Diseño responsivo mobile-first (`<= 640px`, `641–1024px`, `> 1024px`), accesible por teclado/ARIA y sin `style=` inline.
- Pruebas unitarias nativas en Node v26 (`>= 80%` líneas, ramas y funciones) y verificación E2E offline en `tests/test_web_e2e.py`.

---

## 3. No-Alcance

- **Cero cambios en Specs 01–06 ni en `backend/pipeline/`:** `backend/core_math`, `backend/leagues`, `backend/adapters`, `backend/modeling`, `backend/odds`, `backend/gemini`, `backend/services`, `backend/api` y `backend/pipeline` permanecen 100 % congelados. La única adición en backend es el endpoint de solo lectura `GET /api/v1/leagues/{league_id}/games` en `backend/web/app.py` aprobado en `Q1` (Opción B), manteniendo `len(py_files) == 3` en `backend/web/`.
  - **Transparencia sobre `(mu, sigma)`:** `SignalRecord` no incluye los parámetros crudos `(mu, sigma)` de la proyección del modelo, por lo que esta spec **no** los agrega al contrato ni los aproxima en el cliente; la UI declara honestamente `"No incluido en el snapshot actual"` si no vienen en `features_json`/`raw_odds_json`.
- **Cero recálculo financiero/estadístico en el cliente:** el navegador no calcula probabilidades, `EV%`, `fair_odds`, `CLV%`, `Log-Loss` ni `Kelly`. La única aritmética local permitida es la traducción visual `monto_practica = banca_practica * (stake_pct / 100)` estrictamente cuando `verdict === "APROBAR"`.
- **Cero llamadas HTTP externas desde el navegador:** solo rutas relativas bajo `/api/v1/` validadas por `assertRelativeApiPath`.
- **Cero edición o borrado de snapshots:** prohibidos `PUT`, `PATCH` y `DELETE` en toda la capa `frontend/`.
- **Cero `npm`, frameworks, bundlers, CDN, `<script>` inline, `style=` inline o secretos/`.env` en `frontend/`.**
- **Cero inferencia o aproximación de datos faltantes:** si `features_json`, `raw_odds_json` o `gemini_json` no contienen un campo (por ejemplo `mu`/`sigma` o nombres de equipo), la UI lo declara con honestidad (`"No incluido en el snapshot"`) sin inventar cifras.

---

## 4. Arquitectura de Navegación y Barra de Estado Global Persistente

### 4.1 Conmutador de vistas accesible
Dos pestañas nativas dentro de un contenedor `role="tablist"` con navegación por teclado (`ArrowLeft`, `ArrowRight`, `Home`, `End`, `Enter`/`Space`) y paneles asociados vía `aria-controls` / `aria-labelledby`:
1. **Modo Simple** (`role="tab"`, `aria-selected="true"` por defecto).
2. **Panel Avanzado** (`role="tab"`, `aria-selected="false"` por defecto).

Cambiar de pestaña **no** dispara llamadas de red nuevas ni borra los datos ya cargados en memoria; únicamente cambia el nivel de detalle visible.

### 4.2 Barra de estado global (visible en ambas vistas)
Permanece fija en la parte superior tanto en **Modo Simple** como en **Panel Avanzado**:
- **Banner `MOCK_MODE ACTIVO`:** obligatorio si `systemStatus.mock_mode === true`.
- **Estado de la liga activa:** badge literal `EN_PRUEBAS` o `LISTA_PARA_OPERAR` evaluado fail-closed con `evaluateSafeReadiness(leagueStatus.go_live_gate)`, acompañado de aclaración breve (`"Simulación / Paper Trading — no apostar dinero real"` cuando es `EN_PRUEBAS`).
- **Alerta prominente de Hard Cap alcanzado:** si cualquier proveedor devuelve `cap_reached === true`, se muestra un banner de advertencia en ambas vistas indicando el nombre del proveedor bloqueado y que no se harán nuevas llamadas externas hasta el cambio de día UTC.
- **Advertencias operativas:** cualquier entrada en `systemStatus.warnings` (caché stale, bloqueo de red, degradaciones) se muestra escapada con `escapeHtml`.
- **Resumen vs. desglose de cuotas (`Q6`):** en **Modo Simple** la barra permanece compacta mostrando únicamente modo real/mock (`MOCK_MODE ACTIVO` cuando aplique), estado del Go-Live Gate (`EN_PRUEBAS` / `LISTA_PARA_OPERAR`) y alertas solo si algún proveedor alcanzó su tope (`cap_reached === true`) o existen `warnings`. El desglose numérico completo de los 4 proveedores (`ODDS_API`, `GEMINI_API`, `API_BASKETBALL`, `NBA_API` con `used / limit / remaining`) vive en **Panel Avanzado**.

---

## 5. Vista 1 — "Modo Simple"

### 5.1 Flujo guiado en 2 pasos
1. **Paso 1 — Elige la liga y (opcional) tu banca de práctica:**
   - Selector de liga (`NBA`, `Euroliga`, `NCAAB`). Al cambiar de liga se purgan resultados, snapshot abierto y errores de la liga previa para impedir cualquier cruce entre ligas.
   - Tarjeta compacta con el estado del Go-Live Gate (`EN_PRUEBAS` / `LISTA_PARA_OPERAR`) y aviso visible de Paper Trading.
   - Campo opcional **Banca de práctica** (en `frontend/index.html`, nunca dentro de los renderers auditados por `test_web_e2e.py`):
     - Selector compacto de símbolo visual (`$`, `€`, `u`, por defecto `$`) siempre acompañado de la etiqueta `(práctica)` (`Q4`).
     - Validado con `parsePracticeBankroll(raw)`: número finito `> 0` y `<= 1_000_000_000` (admite coma o punto decimal en entrada limpia).
     - Si está vacío, se muestra solo el `%` sugerido (`stake_pct`).
     - Si es inválido (texto, negativo, `0`, `NaN`, `Infinity`, exceso), se muestra aviso discreto y **no** se calcula ningún monto (`amount = null`).
     - Persistencia estrictamente local (`Q3`): la banca de práctica, el símbolo visual y la última pestaña activa se guardan en `localStorage` bajo la clave `"bve_ui_prefs_v1"` (cero datos del backend ni secretos), con degradación segura si `localStorage` está bloqueado o corrupto.
     - Incluye leyenda explícita: *"Solo visual en tu navegador. No se envía al servidor ni modifica el % de riesgo del sistema."*
     - Botón **"Limpiar"** para borrar la banca guardada y la clave local de preferencias de banca.
2. **Paso 2 — Analiza los partidos (`Q1` Opción B):**
   - Selector `<select>` de partidos programados (`Equipo Local vs Equipo Visitante · Hora`) alimentado **antes** de analizar por el endpoint aditivo de solo lectura `GET /api/v1/leagues/{league_id}/games`.
   - Botón principal **"Analizar jornada completa"** (`POST /api/v1/leagues/{league_id}/analyze/slate`) y botón secundario **"Analizar partido seleccionado"** (`POST /api/v1/leagues/{league_id}/analyze/game`) usando el `game_id` elegido (con soporte manual opcional para IDs conocidos si el selector está vacío).
   - `<details>` colapsado **"Opciones adicionales"** con:
     - Casilla *"Incluir líneas alternativas"* (`include_alternates`).
     - Campo opcional *"Pegar noticias o parte de lesiones del partido"* (`news_text`, enviado solo al backend en la petición de análisis).

### 5.1.1 Contrato del endpoint aditivo `GET /api/v1/leagues/{league_id}/games` (`backend/web/app.py`)
- **Ubicación:** `backend/web/app.py` (re-exportado en `backend/web/__init__.py`), conservando `len(py_files) == 3` en `backend/web/` y sin tocar Specs 01–06 ni `backend/pipeline/`.
- **Query param opcional:** `as_of_utc: str | None = None`. Si se omite, se usa `validate_as_of_utc(container.clock_fn())`; si se envía, se valida con `parse_utc_iso(as_of_utc)` (rechaza *naive* o formato inválido con HTTP `422`).
- **Aislamiento y filtro:** valida la liga con `require_league_config(container, league_id)` (HTTP `404` si no existe); invoca `container.games_provider(cfg.league_id, cutoff)`, filtra estrictamente `game.league_id is cfg.league_id`, `game.status is GameStatus.SCHEDULED` y `game.tipoff_utc >= cutoff`, y ordena de forma determinista por `(game.tipoff_utc, game.game_id)`. **Cero llamadas HTTP externas.**
- **Modelos Pydantic v2 `STRICT`:**
  - `ScheduledGameSummary`: `league_id: LeagueId`, `game_id: str`, `season: str`, `tipoff_utc: UtcDatetime`, `home_team_id: str`, `home_team_name: str`, `away_team_id: str`, `away_team_name: str`, `is_neutral_site: bool`.
  - `ScheduledGamesResponse`: `league_id: LeagueId`, `as_of_utc: UtcDatetime`, `games: tuple[ScheduledGameSummary, ...]`.

### 5.2 Tarjetas de resultado para principiantes
Cada señal del resultado (`game.signals`) se presenta como una tarjeta legible en escritorio y apilada en móvil:
1. **Encabezado con veredicto exacto:**
   - Badge literal del backend sanitizado vía `sanitizeSafeVerdict`: `APROBAR`, `REVISION_MANUAL` o `DESCARTAR` (si el backend envía un valor desconocido, se degrada fail-closed a `REVISION_MANUAL` con marca de valor no confiable).
   - Subtítulo complementario en español llano:
     - `APROBAR` → *"Pasa filtros matemáticos y revisión cualitativa"*
     - `REVISION_MANUAL` → *"Requiere revisar noticias/contexto antes de decidir"*
     - `DESCARTAR` → *"No cumple los criterios de valor o seguridad"*
   - Etiqueta secundaria **"Línea alternativa"** cuando `signal.is_alternate === true`.
   - Etiqueta **"Simulado / EN_PRUEBAS"** mientras la liga no esté en `LISTA_PARA_OPERAR`.
2. **Traducción humana determinista de la jugada (`translateBetHuman`):**
   - Muestra el identificador del lado (`HOME` / `AWAY` / `OVER` / `UNDER`), el nombre del equipo cuando esté disponible en el estado/endpoint (o `"Equipo local"` / `"Equipo visitante"` si solo existe `game_id`), la línea formateada por `formatLine` y la explicación exacta alineada con Spec 01:

   | Mercado / Selección | Patrón de línea | Traducción humana mostrada |
   | --- | --- | --- |
   | `spread` (`HOME`/`AWAY`) | `-X.5` (`X >= 0`) | *"`Equipo` -X.5 (debe ganar por X+1 puntos o más)"* |
   | `spread` (`HOME`/`AWAY`) | `+X.5` (`X >= 0`) | *"`Equipo` +X.5 (gana o pierde por hasta X puntos)"* |
   | `spread` (`HOME`/`AWAY`) | `-X.0` (`X >= 1`) | *"`Equipo` -X.0 (gana por X+1 o más; si gana por exactamente X, se devuelve)"* |
   | `spread` (`HOME`/`AWAY`) | `+X.0` (`X >= 1`) | *"`Equipo` +X.0 (gana o pierde por menos de X; si pierde por exactamente X, se devuelve)"* |
   | `spread` (`HOME`/`AWAY`) | `0.0` | *"`Equipo` 0.0 (gana si vence el partido; si empata en el marcador, se devuelve)"* |
   | `spread` (`HOME`/`AWAY`) | `±X.25` o `±X.75` | *"Línea partida en dos medias apuestas: `±(línea-0.25)` y `±(línea+0.25)` (la mitad puede devolverse o cobrarse)"* |
   | `total` (`OVER`) | `X.5` | *"Más de X.5 puntos entre ambos equipos (mínimo X+1 puntos)"* |
   | `total` (`OVER`) | `X.0` | *"Más de X.0 puntos (si suman exactamente X, se devuelve)"* |
   | `total` (`OVER`) | `X.25` / `X.75` | *"Más de X puntos (partida en dos medias apuestas: `X-0.25` y `X+0.25`)"* |
   | `total` (`UNDER`) | `X.5` | *"Menos de X.5 puntos entre ambos equipos (máximo X puntos)"* |
   | `total` (`UNDER`) | `X.0` | *"Menos de X.0 puntos (si suman exactamente X, se devuelve)"* |
   | `total` (`UNDER`) | `X.25` / `X.75` | *"Menos de X puntos (partida en dos medias apuestas: `X-0.25` y `X+0.25`)"* |

3. **Monto / porcentaje sugerido (`calculatePracticeStakeAmount`):**
   - Si `verdict === "APROBAR"` y `stake_pct > 0`: muestra `stake_pct` (ej. `0.85% de la banca`) y, si hay banca de práctica válida, el monto visual (`$8.50 de $1,000.00 (práctica)` — formato según `Q4`).
   - Si `verdict === "REVISION_MANUAL"`: muestra siempre **`0.00% efectivo (0.00 en práctica — pendiente de revisión)`**; si `recommended_stake_pct > 0`, lo aclara como dato informativo separado (*"Cálculo matemático previo: X.XX%, bloqueado hasta revisión"*).
   - Si `verdict === "DESCARTAR"` o veredicto desconocido: muestra siempre **`0.00% — No apostar`**.
4. **Resumen en 1 frase del motivo (`summarizeSignalReason`):**
   - Selección determinista por prioridad (cero generación libre):
     1. Si `breakers` contiene `missing_critical_data` → *"Faltan datos históricos suficientes para evaluar este partido con seguridad."*
     2. Si `breakers` contiene `daily_exposure_exhausted` → *"Se alcanzó el tope máximo diario de exposición (6%) para esta liga."*
     3. Si `breakers` contiene `drawdown_limit` → *"Se activó el freno de seguridad por caída acumulada (drawdown)."*
     4. Si `breakers` contiene `sigma_above_max` → *"La incertidumbre proyectada (varianza) supera el límite permitido para esta liga."*
     5. Si `gemini_json` parseado tiene `qualitative_flag === "block"` → *"La revisión cualitativa (Gemini) detectó una señal de alerta que bloquea la jugada."*
     6. Si `gemini_json` parseado tiene `qualitative_flag === "caution"` → *"La revisión cualitativa (Gemini) pide cautela; revisa lesiones o contexto antes de decidir."*
     7. Si `verdict === "REVISION_MANUAL"` y no hay `gemini_json` (y `math_passed` inferible por `breakers.length === 0 && recommended_stake_pct > 0`) → *"Los números son favorables, pero falta completar la auditoría de noticias/lesiones."*
     8. Si `breakers` contiene `ev_below_min` → *"La cuota ofrecida no paga suficiente ventaja matemática (`EV%` bajo el mínimo exigido)."*
     9. Si `verdict === "APROBAR"` → *"Ventaja matemática positiva (`EV%` sobre el mínimo) y sin alertas en la auditoría de contexto."*
     10. Fallback seguro → *"Evaluación conservadora: revisa el detalle técnico y las alertas antes de tomar decisiones."*
5. **Desplegable nativo `<details>` "Más información / ¿Por qué?":**
   - Funciona sin JavaScript extra, accesible por teclado, con `<summary>` claro y sin `style=` inline.
   - Contiene:
     - **Tabla de números clave + micro-explicación en 1 línea cada una:**
       - `model_prob` vs. `market_fair_prob` (*"Probabilidad que estima el modelo frente a lo que descuenta el mercado sin margen."*).
       - `decimal_odds` vs. `fair_odds` (*"Cuánto paga la casa frente a la cuota mínima para empatar según el modelo."*).
       - `ev_pct` (*"Ventaja esperada promedio por cada 100 unidades jugadas a largo plazo."*).
       - `recommended_stake_pct` vs. `stake_pct` (*"Porcentaje calculado por Kelly 0.25x frente al porcentaje efectivo aplicado tras auditoría y topes."*).
       - `breakers` y `bookmaker_key` / `model_version` (*"Frenos de seguridad activos, casa de referencia y versión del modelo."*).
     - **Resumen seguro de `features_json` (proyección y contexto estadístico):**
       - Extrae con `try/catch` campos reales si existen (`home`/`away`: `short.ortg`, `short.drtg`, `short.pace`, `short.efg_pct`, `rest_hours`, `is_back_to_back`, `is_three_in_four`, `is_neutral_site`, `data_cutoff_utc`).
       - **Nota de transparencia obligatoria:** si `mu`/`sigma` crudos de la distribución no están incluidos en el JSON devuelto por el backend, muestra `"Proyección cruda (μ, σ): no incluida en el snapshot actual"` (jamás se aproxima ni inventa).
     - **Auditoría completa de Gemini (`gemini_json`):**
       - `qualitative_flag`, `load_management_risk`, `summary`, `key_injuries`, `red_flags`, `from_cache` / `is_stale`. Si no existe auditoría, indica `"Sin auditoría cualitativa registrada"`.
     - **Acciones rápidas:**
       - Botón *"Ver snapshot completo"* (cambia a **Panel Avanzado** y enfoca el visor de snapshot inmutable).
       - Botón *"Auditar con Gemini"* (cambia a **Panel Avanzado** y precarga `game_id` en el formulario manual de Gemini).
6. **Agrupación por defecto en Modo Simple (`Q5`):**
   - Mostrar primero las tarjetas `APROBAR`, después `REVISION_MANUAL` visibles, y agrupar todas las `DESCARTAR` dentro de un `<details>` colapsado *"Ver partidos descartados (N)"* para evitar ruido visual sin ocultar datos.

---

## 6. Vista 2 — "Panel Avanzado"

Reubica íntegramente todo lo existente en Spec 07 sin eliminar ningún campo, botón ni tabla:
1. **Contexto operativo y cuotas de APIs:**
   - Corte causal `as_of_utc` (`input` manual + botón restaurar reloj actual UTC).
   - Tarjetas/tabla completa de Hard Caps diarios por proveedor (`used`, `limit`, `remaining`, `cap_reached`, `usage_date_utc`).
   - Log de advertencias operativas sanitizadas.
2. **Tablero de liga y Go-Live Gate:**
   - Configuración aislada de la liga activa (distribución, `df`, `max_sigma_spread`, `max_sigma_total`, `min_ev_pct`, `max_drawdown_fraction`, topes Kelly/jugada/diario, ventanas rolling, `stats_provider`).
   - Las **4 condiciones exactas** del Go-Live Gate (`min_signals_met`, `positive_clv_met`, `beats_market_logloss_met`, `calibration_reviewed`) y estado `EN_PRUEBAS` / `LISTA_PARA_OPERAR`.
3. **Auditoría manual de Gemini (`multipart/form-data`):**
   - `game_id`, `news_text`, adjunto opcional de imagen (validado PNG/JPEG/WEBP `<= 4 MiB` vía `validateImageFile`), casilla `manual_override`, respuesta segura y advertencias.
4. **Historial de Paper Trading y Liquidación:**
   - Tabla completa de señales append-only (ID, partido, mercado/línea, cuota, `EV%`, `stake_pct`, veredicto, resultado, `pnl_units`, `CLV%`, acciones `Ver snapshot` / `Liquidar`).
   - Visor de **snapshot inmutable** estrictamente de solo lectura (`<dl>` + `<pre>` para `features_json`, `raw_odds_json`, `gemini_json`; cero `<input>`/`<textarea>`).
   - Formulario de liquidación única (`POST .../signals/{id}/settle` con `home_score`, `away_score`, `settled_at_utc` y captura de `closing_odds` / `CLV%`).
5. **Métricas aisladas por liga y Calibración:**
   - Los 10 KPIs actuales (`CLV`, `Yield / ROI`, `PnL`, `Equity`, `Drawdown`, `Exposición diaria UTC`, `Log-Loss Modelo vs. Mercado`, `ECE`).
   - Gráfica SVG de la curva de calibración de 10 bins (`renderCalibrationSvg`) + tabla exacta de bins.
   - Formulario de revisión humana de calibración (`POST .../calibration-review`).
6. **Glosario desplegable (`<details>`):**
   - Acordeón nativo en español llano cubriendo como mínimo:
     - **EV% (Valor Esperado)**
     - **Criterio de Kelly (0.25x con topes)**
     - **CLV (Closing Line Value)**
     - **Log-Loss (Pérdida Logarítmica)**
     - **Calibración y ECE**
     - **Hándicap / Spread (`.5`, `.0`, `.25/.75`)**
     - **Over / Under (Total de puntos)**
     - **Cuota justa (Fair Odds) y margen (Vig)**
     - **Go-Live Gate y Paper Trading (`EN_PRUEBAS` vs. `LISTA_PARA_OPERAR`)**

---

## 7. Diseño Responsivo, Accesibilidad y Seguridad

- **Breakpoints CSS mobile-first (sin `style=` inline):**
  - Móvil (`<= 640px`): 1 columna, barra de estado apilada, tarjetas a ancho completo, botones/inputs con altura mínima táctil `>= 44px`, pestañas anchas fáciles de pulsar.
  - Tablet (`641–1024px`): rejilla de 2 columnas para tarjetas de jugada y KPIs.
  - Escritorio (`> 1024px`): contenedor centrado (`max-width: 1200px`), rejilla de 2–3 columnas donde aporte legibilidad y tablas completas dentro de `.table-wrap` (`overflow-x: auto`).
- **Accesibilidad:**
  - Contraste mínimo legible entre texto y fondo; el estado nunca se comunica solo por color (siempre texto literal + icono textual/etiqueta).
  - `<details>/<summary>` nativo para acordeones de tarjeta y glosario (`focus-visible` definido en CSS).
  - Atributos `role="tablist"`, `role="tab"`, `role="tabpanel"`, `aria-selected`, `aria-live="polite"` para actualizaciones de estado y `role="alert"` para errores.
- **Seguridad e invariantes heredados:**
  - CSP `'self'` intacta (`backend/web/app.py`).
  - Todo dato externo o de usuario (`team_name`, `game_id`, `news_text`, `gemini_json`, `warnings`, `raw_odds_json`) pasa por `escapeHtml`.
  - Cero `http://`, `https://`, `@import`, `eval(`, `new Function`, `style=`, `<script>` inline, `PUT`, `PATCH`, `DELETE`, claves de API ni referencias a `.env` en `frontend/`.

---

## 8. Contratos JS Puros y Compatibilidad con Spec 07

### 8.1 Retrocompatibilidad obligatoria con `tests/test_web_e2e.py`
Las 5 funciones existentes invocadas por el smoke E2E en Node deben mantener su firma retrocompatible (cualquier parámetro nuevo debe ser opcional con valor por defecto seguro) y **ninguna** puede emitir `<input>` ni `<textarea>`:
- `renderSystemStatusBar(status)` → debe seguir conteniendo `"MOCK_MODE ACTIVO"` cuando `mock_mode === true`.
- `renderLeagueBoardAndGate(leagueStatus)` → debe seguir conteniendo `"EN_PRUEBAS"` cuando la liga no cumpla el gate.
- `renderAnalysisPanel(analysis, options = {})` → mantiene compatibilidad con llamadas de 1 argumento.
- `renderImmutableSnapshot(signal)` → debe seguir conteniendo `"Snapshot inmutable"`.
- `renderMetricsAndCalibration(metrics)` → debe seguir conteniendo `"<svg "`.

### 8.2 Nuevas funciones puras requeridas y ubicación (`Q2`)
Se crea el 7.º módulo puro **`frontend/js/explainers.mjs`** (`10` archivos en total dentro de `frontend/`, actualizando `assert len(fe_files) == 10` en `tests/test_web_e2e.py`):
- **`frontend/js/guards.mjs`:** `PRACTICE_CURRENCIES`, `MAX_PRACTICE_BANKROLL`, `parsePracticeBankroll(rawValue)`, `sanitizePracticeCurrency(rawCurrency)` (default `"$"`), `sanitizeViewMode(rawMode)` (default `"simple"`).
- **`frontend/js/api_client.mjs`:** método #12 `listScheduledGames(leagueId, asOfUtc)` (`GET /api/v1/leagues/{league_id}/games`).
- **`frontend/js/state.mjs`:** `UI_PREFS_STORAGE_KEY = "bve_ui_prefs_v1"`, campos `viewMode`, `practiceBankrollInput`, `practiceBankroll`, `practiceCurrency`, `scheduledGames`, `gamesById`, `selectedGameId`, helpers puros con almacenamiento inyectable `loadUiPreferences(storage)`, `saveUiPreferences(storage, prefs)`, `clearUiPreferences(storage)`, más setters puros preservando preferencias UI al cambiar de liga.
- **`frontend/js/explainers.mjs`:**
  1. `calculatePracticeStakeAmount({ verdict, stakePct, bankroll, currency })` → `{ showAmount: boolean, effectivePct: number, amount: number | null, label: string }`. Nunca devuelve `amount > 0` ni `effectivePct > 0` si `verdict !== "APROBAR"`.
  2. `translateBetHuman({ market, selection, line, homeTeam, awayTeam, isAlternate })` → `{ title: string, explanation: string, isQuarterLine: boolean, isIntegerLine: boolean, isAlternate: boolean }`.
  3. `summarizeSignalReason(signal)` → `string` (1 frase determinista en español según prioridad §5.2.4).
  4. `extractTechnicalDetails(signal)` → `{ featuresSummary, geminiSummary, hasProjectionParams: false, warnings }` (parseo JSON defensivo con `try/catch`, sin lanzar excepciones ante JSON malformado).
  5. `renderSimpleSignalCards(analysis, options = {})` → HTML seguro con tarjetas en español, nombres reales desde `options.gamesById`, `<details>` *"Más información / ¿Por qué?"*, `<details>` colapsado *"Ver partidos descartados (N)"* y cero `<input>`/`<textarea>`.
  6. `renderGlossaryAccordion()` → HTML seguro con el glosario desplegable de términos.
  7. `renderGlobalStatusBanner(systemStatus, leagueStatus)` → HTML compacto para la barra persistente en Modo Simple (modo real/mock, `EN_PRUEBAS`/`LISTA_PARA_OPERAR` y alertas solo cuando `cap_reached === true` o hay `warnings`).

---

## 9. Casos Borde Obligatorios

| ID | Caso borde | Comportamiento esperado |
| --- | --- | --- |
| `E01` | Banca de práctica vacía | Sin error; muestra únicamente `%` sugerido (`stake_pct`) sin monto monetario. |
| `E02` | Banca negativa, `0`, texto, `NaN`, `Infinity` o `> 1e9` | `parsePracticeBankroll` devuelve `valid: false, amount: null`; UI muestra aviso y jamás renderiza `NaN`/`Infinity`. |
| `E03` | `verdict === "REVISION_MANUAL"` con `recommended_stake_pct > 0` | `effectivePct = 0`, monto visual `0`, nunca `APROBAR`, nota separada del cálculo previo bloqueado. |
| `E04` | `verdict === "DESCARTAR"` | `effectivePct = 0`, monto visual `0` ("No apostar"). |
| `E05` | Veredicto desconocido o corrupto del backend (p. ej. `"OK"`) | `sanitizeSafeVerdict` degrada a `REVISION_MANUAL` (`untrusted: true`), monto visual `0`. |
| `E06` | Spread `0.0`, `-7.5`, `+7.5`, `-4.0`, `+4.0` | Traducción exacta de ganador, margen requerido y devolución en empate con la línea. |
| `E07` | Spread y Total en cuartos de línea (`±3.25`, `±3.75`, `221.25`, `221.75`) | Identifica `isQuarterLine: true` y explica las dos medias apuestas exactas (`línea - 0.25` y `línea + 0.25`). |
| `E08` | Total `Over` / `Under` en `.5` y `.0` | Explica mínimo/máximo de puntos exacto y caso de devolución en `.0`. |
| `E09` | `is_alternate === true` | Tarjeta etiquetada visiblemente como *"Línea alternativa"*. |
| `E10` | `features_json`, `raw_odds_json` o `gemini_json` nulo, vacío o corrupto | `extractTechnicalDetails` no lanza excepción y muestra `"No disponible / no parseable"` de forma segura. |
| `E11` | Payload XSS en `game_id`, nombres de equipo, `gemini_json.summary`, `red_flags` o `warnings` | Todo pasa por `escapeHtml`; cero etiquetas ejecutables inyectadas en el DOM. |
| `E12` | Cambio de liga (`nba` → `euroleague`) | Purga `analysis`, `signals`, `selectedSnapshot`, `lastError` y estado del filtro de partido; sin mezcla entre ligas. |
| `E13` | `systemStatus.mock_mode === true` en Modo Simple y Panel Avanzado | Banner `MOCK_MODE ACTIVO` visible en ambas vistas. |
| `E14` | Cualquier proveedor con `cap_reached === true` | Alerta visible en ambas vistas (no solo en Panel Avanzado) con nombre del proveedor y aviso de bloqueo hasta nuevo día UTC. |
| `E15` | Go-Live Gate inconsistente (`LISTA_PARA_OPERAR` con alguna condición `false`) | `evaluateSafeReadiness` fuerza `EN_PRUEBAS` y marca inconsistencia visible en ambas vistas. |
| `E16` | `analysis` vacío (`game_results: []` o `0` señales) | Estado vacío comprensible en español sin errores en consola ni tarjetas rotas. |
| `E17` | `GET /api/v1/leagues/{league_id}/games` con liga inexistente, `as_of_utc` naive/inválido o sin partidos | HTTP `404` para liga desconocida, HTTP `422` para `as_of_utc` inválido/naive y lista vacía `games: []` (0 llamadas externas). |
| `E18` | `localStorage` bloqueado, lanza `SecurityError` o contiene JSON corrupto | `loadUiPreferences`/`saveUiPreferences`/`clearUiPreferences` degradan con seguridad a valores por defecto (`viewMode: "simple"`, `practiceCurrency: "$"`) sin romper la app. |

---

## 10. Escenarios de Prueba Verificables

| ID | Suite | Escenario y verificación exacta |
| --- | --- | --- |
| `T01` | Node v26 | `parsePracticeBankroll`, `sanitizePracticeCurrency` y `calculatePracticeStakeAmount` verifican entradas válidas (`"1000"`, `"500,50"`), inválidas (`E02`), símbolos `$`/`€`/`u` con `(práctica)`, `APROBAR` (`stake_pct = 1.25` sobre `1000` → `$12.50`), `REVISION_MANUAL` (`0`), `DESCARTAR` (`0`) y veredicto corrupto (`0`). |
| `T02` | Node v26 | `translateBetHuman` verifica los 12 casos de la tabla §5.2.2 (`spread` `.5`/`.0`/`0.0`/`.25`/`.75` y `total` `Over`/`Under` `.5`/`.0`/`.25`/`.75`) + `is_alternate` y nombres reales de equipos. |
| `T03` | Node v26 | `summarizeSignalReason` cubre las 10 ramas de prioridad (cada breaker, `block`/`caution` de Gemini, falta de auditoría, `APROBAR` y fallback). |
| `T04` | Node v26 | `extractTechnicalDetails`, `renderSimpleSignalCards` y `renderGlossaryAccordion`: JSON válido/corrupto/nulo, payloads XSS neutralizados, `<details>` *"Más información / ¿Por qué?"* y *"Ver partidos descartados (N)"* presentes, cero `<input>`/`<textarea>` emitidos, `hasProjectionParams: false` honesto. |
| `T05` | Node v26 | `renderGlobalStatusBanner`, conmutación de vista y helpers `localStorage` en `state.mjs`: banners `MOCK_MODE`, `cap_reached`, `warnings`, `EN_PRUEBAS` inconsistente, degradación segura ante `localStorage` corrupto/bloqueado (`E18`) y aislamiento al cambiar de liga (`E12`). |
| `T06` | `pytest` E2E offline | `tests/test_web_e2e.py` continúa pasando intacto (`MOCK_MODE=true`, `socket.socket` bloqueado, `CSP 'self'`, cero secretos, cero `style=`/`<script>` inline/`PUT|PATCH|DELETE`/`http(s)://`, `len(py_files) == 3`, `len(fe_files) == 10`) y valida `renderSimpleSignalCards`, `renderGlobalStatusBanner` y `renderGlossaryAccordion` con JSON real del backend. |
| `T07` | `pytest` E2E offline | `GET /api/v1/leagues/{league_id}/games` en `MOCK_MODE=true` (partidos `SCHEDULED` ordenados con nombres reales), en `MOCK_MODE=false` vacío (`games: []`, cero red), HTTP `404` ante liga inexistente y HTTP `422` ante `as_of_utc` naive/inválido (`E17`). |

---

## 11. Definition of Done (DoD) y Kill Criteria

### Definition of Done
- `node --test --experimental-test-coverage` pasa al 100 % con **cobertura `>= 80 %`** en líneas, ramas y funciones sobre los **7 módulos puros** de `frontend/js/` (excluyendo únicamente `app.mjs`).
- `pytest -v` completo en verde (incluyendo `tests/test_web_e2e.py` offline con sockets bloqueados y `GET /api/v1/leagues/{league_id}/games`).
- Cobertura por ramas de los 10 paquetes backend intacta (`backend/web >= 85 %` sin regresiones en Specs 01–08b).
- `mypy --strict` sobre los 10 paquetes backend limpio.
- Escaneo estático de `frontend/` (`10` archivos) confirma: cero claves/`.env`, cero `http://`/`https://`, cero `style=`, cero `<script>` inline, cero `@import`, cero `PUT`/`PATCH`/`DELETE`.
- Verificación visual responsiva en navegador local (PC y vista móvil) en `MOCK_MODE=true` antes de cerrar la spec.

### Kill Criteria
- Bloquear avance si algún cambio de UI oculta `MOCK_MODE`, `EN_PRUEBAS`, un `cap_reached` o degrada fail-closed a `APROBAR`.
- Bloquear avance si se requiere introducir `npm`, CDN, framework externo o modificar Specs 01–06 o `backend/pipeline/`.
- Bloquear avance si `GET /api/v1/leagues/{league_id}/games` sale a red, mezcla ligas o acepta `as_of_utc` naive/inválido.
- Si una prueba falla dos veces por la misma causa o requiere cambiar un contrato no aprobado, detenerse y replanificar.

---

## 12. Decisiones Ratificadas (`Q1–Q6`)

- **`Q1` — ✅ Aprobada (Opción B):** Añadir el endpoint aditivo de solo lectura `GET /api/v1/leagues/{league_id}/games` en `backend/web/app.py` (sin tocar Specs 01–06) para llenar el selector de partidos con nombres reales de equipos y hora antes de analizar, y mostrar los nombres reales en las tarjetas.
- **`Q2` — ✅ Aprobada (Opción A):** Crear `frontend/js/explainers.mjs` (`10` archivos en `frontend/`, actualizando `assert len(fe_files) == 10` en `tests/test_web_e2e.py`) para mantener las traducciones humanas y el glosario limpios y bien probados.
- **`Q3` — ✅ Aprobada (Opción A):** Guardar la banca de práctica, el símbolo visual y la última pestaña en `localStorage` bajo `"bve_ui_prefs_v1"` (con botón `"Limpiar"`, sin datos del backend ni secretos).
- **`Q4` — ✅ Aprobada (Opción B):** Usar selector compacto de símbolo (`$`, `€`, `u`, por defecto `$`) acompañado de la etiqueta `(práctica)`.
- **`Q5` — ✅ Aprobada (Opción A):** Mostrar primero `APROBAR` y `REVISION_MANUAL` visibles en Modo Simple, y agrupar los `DESCARTAR` dentro de un `<details>` colapsado (`"Ver partidos descartados (N)"`).
- **`Q6` — ✅ Aprobada (Opción A):** En Modo Simple dejar la barra de estado compacta (modo real/mock, estado del Go-Live Gate `EN_PRUEBAS`/`LISTA_PARA_OPERAR` y alertas solo si algún proveedor alcanzó su tope o hay `warnings`), dejando el desglose numérico de los 4 proveedores en Panel Avanzado.
