# CONSTITUTION — Basketball Value Engine (Multi-Liga SDD Blindado)

## 0. Regla Suprema
Este proyecto existe para construir un motor cuantitativo auditable de Hándicaps (Spreads) y Totales (Over/Under) en baloncesto multi-liga (NBA, Euroliga, NCAAB).
**Principio rector:** Es preferible descartar 100 partidos dudosos que aprobar 1 señal con datos incompletos, fuga temporal o matemática mal calibrada.

## 1. Disciplina SDD (Cero Atajos del Agente)
- **Orden estricto:** `Spec (specs/0X-*.md)` -> `Plan (plans/0X-*-plan.md)` -> `Tasks (tasks/0X-*-tasks.md)` -> `Implementación + Tests`.
- **Prohibición de código prematuro:** Ningún archivo en `backend/` o `frontend/` puede crearse o editarse sin su Spec, Plan y Tasks aprobados explícitamente por el usuario.
- **Una sola spec activa:** Prohibido mezclar trabajo de dos specs distintas en una misma iteración.
- **Cero código flojo:** Prohibido dejar `TODO`, `FIXME`, `pass`, `NotImplementedError`, excepciones silenciadas (`except: pass`) o valores simulados ocultos cuando `MOCK_MODE=false`.
- **Integridad de pruebas:** Prohibido debilitar, comentar o modificar un test fallido para hacerlo pasar. Si un test falla, se corrige la implementación; si el contrato cambió, se detiene y se solicita aprobación al usuario para actualizar la Spec.
- **Puerta de cierre (DoD obligatorio por Spec):** Una spec solo pasa a `[x] Completada` en `specs/ROADMAP.md` cuando:
  1. `pytest` pasa al 100% sin warnings críticos.
  2. Cobertura mínima: `>= 95%` en `backend/core_math/` y `>= 80%` en el resto.
  3. Validación estricta de tipos (Pydantic v2 + type hints en todas las funciones).
  4. El agente entrega un resumen de verificación con los comandos ejecutados y sus resultados reales.

## 2. Blindaje Matemático y Anti-Data-Leakage (Innegociable)
- **Guardia temporal (`as_of_utc`):** Toda consulta histórica o cálculo de features DEBE recibir un parámetro obligatorio `as_of_utc: datetime` (UTC) y lanzar `DataLeakageError` si intenta leer cualquier partido, box score o cuota con `timestamp >= as_of_utc`.
- **Validación estrictamente cronológica:** Prohibido `K-Fold` aleatorio, `train_test_split` aleatorio o promedios de temporada completa. Solo validación *walk-forward*.
- **Aislamiento total por liga:** NBA (48 min), Euroliga (40 min) y NCAAB (40 min) tienen archivos YAML independientes (`configs/leagues/`), modelos separados, varianzas ($\sigma$) separadas y métricas separadas. Prohibido mezclar sus datos en entrenamiento o calibración.
- **Invariantes matemáticos verificados por código (asserts / tests):**
  - `abs((p_win + p_loss + p_push) - 1.0) < 1e-9` en todo cálculo de probabilidad.
  - Tras *de-vigging* (proporcional y Power), las probabilidades limpias suman exactamente `1.0` y cada cuota justa (`1 / p`) es estrictamente mayor que la cuota original con margen.
  - Soporte exacto para líneas medias (`-4.5`), líneas enteras con *push* (`-4.0`) y cuartos de línea (`-4.25`, `-4.75`) con liquidación parcial.
  - **Kelly fraccional con cortacircuitos (*circuit breakers*):** `stake = 0` obligatorio si `EV < min_ev`, si `sigma > max_sigma_league`, si faltan datos críticos o si el *drawdown* en Paper Trading supera el límite del YAML.
  - **Límites de stake:** Kelly `0.25x`, tope duro de `2.0%` de banca por apuesta y `6.0%` por jornada.
- **Optimización correcta:** Optimizar Log-Loss, NLL o CRPS. Prohibido seleccionar modelos únicamente por *accuracy*.

## 3. Rol Estricto y Seguro de la API de Gemini
- Gemini API actúa **únicamente** como auditor cualitativo (reportes de lesiones, *load management*, noticias, capturas de alineaciones).
- **Structured Outputs obligatorio:** Toda respuesta de Gemini debe validarse contra un esquema Pydantic estricto (`GeminiContextReport`).
- **Fail-Safe:** Si Gemini falla, excede timeout o devuelve JSON inválido, el veredicto del partido nunca puede ser `APROBAR`; pasa automáticamente a `REVISION_MANUAL`.
- **Prohibición:** Gemini jamás inventa cuotas, jamás sobreescribe probabilidades del motor Python y jamás se invoca en partidos que ya fueron descartados por el filtro matemático (salvo botón manual explícito del usuario).

## 4. Resiliencia Operativa, Costos y Auditoría
- **Secretos:** `GEMINI_API_KEY`, `ODDS_API_KEY` y `API_BASKETBALL_KEY` viven exclusivamente en `.env` (bloqueado en `.gitignore`). Prohibido loguear o exponer claves.
- **Modo Mock obligatorio (`MOCK_MODE=true`):** Todo adaptador externo debe tener un proveedor determinista con fixtures reales en `tests/fixtures/` para desarrollar y testear con costo $0.
- **Caché y presupuesto duro (*Hard Cap*):**
  - Toda respuesta de APIs externas se guarda en SQLite con `fetched_at_utc` y `ttl_seconds`.
  - Tabla `api_usage_log` en SQLite con tope diario configurable; si se alcanza el límite, el sistema bloquea nuevas llamadas externas y responde desde caché con advertencia visible.
- **Resiliencia de red:** Timeouts máximos de `10s`, máximo `2` reintentos con *exponential backoff* ante `429/5xx`, y degradación limpia sin tumbar el servidor FastAPI.
- **Snapshot auditable:** Cada señal en `paper_trading` guarda el registro completo e inmutable: `as_of_utc`, `league_id`, `model_version`, `features_json`, `raw_odds_json`, `fair_odds`, `ev_pct`, `stake_pct`, `gemini_json`, `verdict` y `closing_odds` (para calcular CLV real).
- **Puerta de graduación (*Go-Live Gate*):** La interfaz marcará cada liga como `EN_PRUEBAS` hasta cumplir simultáneamente: `>= 200` señales cerradas en Paper Trading, `CLV promedio > 0`, `Log-Loss < Log-Loss del mercado de-vigged` y curva de calibración revisada.