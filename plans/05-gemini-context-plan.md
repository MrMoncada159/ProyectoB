# PLAN 05 — Gemini Qualitative Context Auditor & Fail-Safe Verdict (`backend/gemini/`)

| Campo | Valor |
|---|---|
| ID | `05-gemini-context-plan` |
| Spec asociada | `specs/05-gemini-context.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0007` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-21) |
| Fecha | 2026-12-21 |
| Cobertura exigida | ≥ 85 % líneas **y** ramas en `backend/gemini/` (≥ 95 % `core_math`, ≥ 90 % `leagues`, ≥ 85 % `adapters`, ≥ 90 % `modeling`, ≥ 85 % `odds`) |

> **Regla SDD:** Ningún archivo en `backend/` ni `tests/` se crea o modifica hasta recibir `APROBADO PLAN 05` y `APROBADAS TASKS 05`.

---

## 1. Entorno, dependencias y reutilización

1. **Cero dependencias nuevas y cero cambios en `.env.example`, `pyproject.toml` ni `configs/leagues/*.yaml`:**
   - `GEMINI_API_KEY`, `DAILY_GEMINI_API_LIMIT=30` y `ExternalProvider.GEMINI_API` ya están soportados en `backend/adapters/env_settings.py`.
   - `x-goog-api-key` ya está cubierto por `_HEADER_SECRET_RE` en `backend/adapters/redaction.py`.
   - No se modifica `backend/core_math/`, `backend/leagues/`, `backend/modeling/` ni `backend/odds/`.
2. **Única extensión aditiva en `backend/adapters/http_client.py` (ratificada §12 Q1 / ADR-0007):**
   - Extraer un helper interno `_request_json(...)` en `ResilientHttpClient` compartido por `get_json(...)` (firma y semántica intactas para Specs 03 y 04) y el nuevo `post_json(*, endpoint, json_body, headers=None, cache_identity, ttl_seconds) -> RawHttpResult`.
   - Reutiliza íntegramente `SQLiteCacheStore`, reserva atómica `BEGIN IMMEDIATE` en `api_usage_log`, `HttpClientConfig` (`timeout <= 10.0s`, `max_retries <= 2`, backoff exponencial `0.5s`, `1.0s`) y `SecretRedactor` + `SecretRedactingFilter`.

---

## 2. Arquitectura modular (`backend/adapters/`, `backend/gemini/` y `tests/`)

| Archivo | Responsabilidad exacta |
|---|---|
| `backend/adapters/http_client.py` | **[Extensión aditiva]** Extraer `_request_json(...)` compartido y añadir `ResilientHttpClient.post_json(*, endpoint, json_body, headers=None, cache_identity, ttl_seconds) -> RawHttpResult` sin alterar `get_json(...)` ni romper Specs 03/04. |
| `backend/gemini/exceptions.py` | `GeminiError` (base), `GeminiValidationError(GeminiError)` y `GeminiInvocationBlockedError(GeminiError)` con docstrings únicamente (**cero `pass`**), más re-exportación de `AdapterValidationError`, `DailyHardCapExceededError`, `ExternalAPIError`, `FixtureLoadError`, `InvalidAsOfUtcError`, `LeagueIsolationError` y `SecretConfigurationError` desde `backend.adapters.exceptions`. |
| `backend/gemini/contracts.py` | Constantes (`GEMINI_API_BASE_URL`, `DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"`, `GEMINI_SCHEMA_VERSION = "1.0.0"`, `MAX_IMAGE_BYTES = 4_194_304`), enums (`AllowedImageMimeType`, `TeamSide`, `InjuryStatus`, `LoadManagementRisk`, `QualitativeFlag`, `SignalVerdict`, `GeminiWarningCode`), contratos Pydantic v2 `STRICT` (`ImageAttachment`, `InjuryEntry`, `GeminiAuditRequest`, `GeminiContextReport`, `GeminiWarning`, `GeminiAuditResult`) con validadores de *magic bytes*, coherencia de `CLEAR` y defensa en profundidad en `GeminiAuditResult`, y protocolo `GeminiContextClient`. |
| `backend/gemini/schema.py` | Validación de nombre de modelo (`^[a-zA-Z0-9._-]+$`), `build_cache_identity(request, model)` (SHA-256 de texto e imagen + `"http_method": "POST"`, cero base64 ni secretos), `build_generate_content_payload(request)` (`systemInstruction`, `contents` texto + `inlineData` base64 opcional, `generationConfig` con `temperature=0.0`, `responseMimeType="application/json"`, `responseSchema` cerrado), y `parse_generate_content_response(payload_json)` (`finishReason == "STOP"`, `json.loads` con rechazo de `NaN`/`Inf`, `GeminiContextReport.model_validate_json(...)`). |
| `backend/gemini/verdict.py` | Función pura `resolve_signal_verdict(*, math_passed: bool, audit_result: GeminiAuditResult | None) -> SignalVerdict` implementando la tabla de verdad de Spec 05 §6.2. |
| `backend/gemini/client.py` | `GeminiRestClient` sobre `ResilientHttpClient.post_json(...)` (`ExternalProvider.GEMINI_API`, cabecera exclusiva `x-goog-api-key`, `SecretRedactingFilter` en `"backend.gemini"`), guardias previas (`LeagueIsolationError`, `InvalidAsOfUtcError`, `GeminiInvocationBlockedError`) y degradación limpia ante `DailyHardCapExceededError`, `ExternalAPIError` y `GeminiValidationError`. |
| `backend/gemini/mock_client.py` | `MockGeminiClient` determinista leyendo `tests/fixtures/gemini/<league_id>/reports.json` (sobres reales REST v1beta procesados por `parse_generate_content_response`, emitiendo `MOCK_MODE_ACTIVE` y aplicando las mismas guardias previas) + fábrica estricta `build_gemini_client(...)` (`SecretConfigurationError` si `mock_mode=False` y falta `GEMINI_API_KEY`, cero fallback a mock). |
| `backend/gemini/__init__.py` | Re-exportación explícita vía `__all__`. |
| `tests/fixtures/gemini/{nba,euroleague,ncaab}/reports.json` | Sobres reales REST v1beta (`candidates[0].content.parts[0].text` y `finishReason: "STOP"`) alineados con `game_id` de `tests/fixtures/stats/`, cubriendo `CLEAR`, `CAUTION` y `BLOCK`. |
| `tests/test_gemini_context.py` | Suite completa con `socket.socket` bloqueado: `T01–T08`, `E01–E22`, pruebas unitarias de `ResilientHttpClient.post_json` y validadores defensivos. |

---

## 3. Reglas exactas de detalle y trampas técnicas

| Trampa / Detalle | Riesgo | Mitigación exacta |
|---|---|---|
| Colisión de `cache_key` entre `GET` y `POST` o blobs base64 en SQLite | Guardar imágenes en `params_canonical_json` infla `engine.db` o colisiona con otro método/endpoint | Incluir `"http_method": "POST"` en `cache_identity`, pasar `cache_identity` por `_sanitize_params` para construir `cache_key` y `params_canonical_json`, y nunca persistir `json_body` ni `headers` en SQLite. |
| Exposición de `GEMINI_API_KEY` | Filtración en query params, logs `httpx`, `warnings` o trazas | Enviar la clave exclusivamente en cabecera `x-goog-api-key`, validar `model` contra `^[a-zA-Z0-9._-]+$` (bloquea `?key=...` o `../`), confiar en `SecretRedactor` + `SecretRedactingFilter` instalado en `"backend.gemini"` y propagar excepciones sanitizadas (`from None`). |
| Validación de `GeminiContextReport` bajo Pydantic v2 `STRICT` | `json.loads` de Python acepta `NaN`/`Infinity` por defecto; `model_validate(dict)` bajo `strict=True` rechaza `list`→`tuple` y `str`→`StrEnum` | Ejecutar primero `json.loads(text, parse_constant=_reject_non_finite)` comprobando que la raíz es `dict`, y validar después con `GeminiContextReport.model_validate_json(text)` (acepta tipos JSON nativos bajo `strict=True`, rechaza coerción implícita y claves extra mediante `extra="forbid"`). |
| Falsificación de MIME o imágenes gigantes en `ImageAttachment` | Aceptar ejecutables, buffers vacíos o payloads `> 4 MiB` | Validar `1 <= len(data_bytes) <= 4_194_304` y comprobar *magic bytes* exactos (`PNG`: `\x89PNG\r\n\x1a\n`, `JPEG`: `\xff\xd8\xff`, `WEBP`: `RIFF` en `[0:4]` y `WEBP` en `[8:12]`) antes de consultar caché o red. |
| Defensa en profundidad en `GeminiAuditResult` | Construcción accidental de `verdict=APROBAR` en un objeto fallido, *stale* o bajo Hard Cap | Añadir `@model_validator` en `GeminiAuditResult` verificando: (1) `audit_succeeded == (report is not None and gemini_json is not None)`, y (2) `verdict is SignalVerdict.APROBAR` exige `audit_succeeded=True`, `report is not None`, `is_stale=False`, `hard_cap_blocked=False` y `report.qualitative_flag is QualitativeFlag.CLEAR`. |
| Degradación limpia vs errores de contrato | Silenciar `LeagueIsolationError` o `GeminiInvocationBlockedError` o tumbar FastAPI ante `429`/timeout | Capturar únicamente `DailyHardCapExceededError` (sin caché), `ExternalAPIError` y `GeminiValidationError` devolviendo `GeminiAuditResult(audit_succeeded=False, report=None, gemini_json=None, verdict=...)`. Propagar explícitamente `LeagueIsolationError`, `InvalidAsOfUtcError`, `GeminiInvocationBlockedError`, `SecretConfigurationError` y `AdapterValidationError`. |
| Escáner estático `T08` en `backend/gemini/**/*.py` | Importar `httpx` para llamadas directas, SDKs de Google, módulos cuantitativos o `pass` | Importar `httpx` únicamente para la anotación `httpx.BaseTransport | None` en `mock_client.py`; prohibir `httpx.Client`, `httpx.post`, `google.genai`, `google.generativeai`, `backend.odds`, `backend.modeling`, `scipy`, `backend.core_math.{devig,distributions,ev_kelly}`, `dotenv`, `os.environ` y `ast.Pass`. |

---

## 4. Estrategia de pruebas (`tests/test_gemini_context.py`)

- Fixture `autouse` bloqueando `socket.socket` (costo \$0).
- **Escenarios `T01–T08`:**
  - `T01`: e2e `MOCK_MODE=true` para `nba`, `euroleague`, `ncaab` (`CLEAR → APROBAR`, `CAUTION → REVISION_MANUAL`, `BLOCK → DESCARTAR`) y `gemini_json` auditable.
  - `T02`: `GeminiRestClient` sobre `httpx.MockTransport` (`POST /v1beta/models/gemini-2.5-flash:generateContent`, `x-goog-api-key`, `temperature=0.0`, `responseMimeType`, `responseSchema`, hit de caché dentro de TTL, `http_response_cache` y `api_usage_log`).
  - `T03`: Hard Cap exacto de `30` llamadas/día UTC y bloqueo en la llamada nº `31` con `0` llamadas HTTP adicionales (`hard_cap_blocked=True`, `DAILY_HARD_CAP_REACHED`, `REVISION_MANUAL`).
  - `T04`: matriz Fail-Safe (timeout, `429`, `503`, `401`, JSON corrupto, `finishReason="SAFETY"`, inyección de `ev_pct`/`odds`, caché *stale*, llamada nº 31) → cero `APROBAR`.
  - `T05`: guardia de invocación (`GeminiInvocationBlockedError` con `0` uso HTTP/SQLite si `math_passed=False, manual_override=False`) y `manual_override=True` manteniendo `DESCARTAR` aunque Gemini responda `CLEAR`.
  - `T06`: auditoría anti-fuga de `GEMINI_API_KEY` en URLs, query params, `caplog`, `warnings`, `http_response_cache`, `api_usage_log`, `gemini_json` y excepciones.
  - `T07`: multimodalidad PNG/JPEG/WEBP con *magic bytes*, envío de `inlineData` base64 en `POST`, diferenciación de `cache_key` por cambio de 1 byte y cero base64 en `params_canonical_json`.
  - `T08`: escáner estático AST + texto sobre `backend/gemini/**/*.py`.
- **Casos borde `E01–E22` y ramas defensivas:** cobertura explícita de cada fila de Spec 05 §8, pruebas unitarias directas de `ResilientHttpClient.post_json` (incluido `ttl_seconds <= 0`, sanitización de `cache_identity`, `400/401/403`, JSON inválido en HTTP 200) y validadores defensivos de todos los contratos para superar ≥ 85 % en líneas y ramas.

---

## 5. Comandos obligatorios de verificación (DoD Spec 05)

```powershell
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\pytest.exe --cov=backend/gemini --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/odds --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85
.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95
.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini
```

La Spec 05 solo pasará a `[x] Completada` en `specs/ROADMAP.md` cuando los 8 comandos terminen con código `0` y sus salidas reales queden reportadas.

---

## 6. Kill Switch
Si cualquier test falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Specs 01, 02, 03, 03b, 04 o 05, se **DETIENE** la ejecución de inmediato y se solicita aprobación al usuario antes de continuar.
