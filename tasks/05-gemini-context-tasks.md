# TASKS 05 — Gemini Qualitative Context Auditor & Fail-Safe Verdict (`backend/gemini/`)

| Campo | Valor |
|---|---|
| ID | `05-gemini-context-tasks` |
| Spec asociada | `specs/05-gemini-context.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/05-gemini-context-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-21) |
| Fecha | 2026-12-21 |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 05` y `APROBADAS TASKS 05`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-05.1 — Extensión aditiva `ResilientHttpClient.post_json(...)` (`backend/adapters/http_client.py`)**
  - **Archivos:** `backend/adapters/http_client.py`.
  - **Acción:** Extraer un helper interno `_request_json(...)` compartido con `get_json(...)` (sin alterar firma, semántica ni tests de `get_json`) y añadir `post_json(*, endpoint, json_body, headers=None, cache_identity, ttl_seconds) -> RawHttpResult` reutilizando `SQLiteCacheStore`, reserva atómica `BEGIN IMMEDIATE` en `api_usage_log`, `HttpClientConfig`, backoff exponencial ante `429`/`5xx`/transitorios y `SecretRedactor`.
  - **Trazabilidad:** Constitución §4; Spec 05 §2, §4.1, §12 (Q1); ADR-0007.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/adapters/http_client.py` y `.\.venv\Scripts\pytest.exe tests/test_stats_adapters.py tests/test_odds_client.py -v` terminan con código `0`.

- [x] **TASK-05.2 — Excepciones de dominio y contratos Pydantic v2 `STRICT` (`exceptions.py`, `contracts.py`)**
  - **Archivos:** `backend/gemini/exceptions.py`, `backend/gemini/contracts.py`.
  - **Acción:** Crear `backend/gemini/exceptions.py` (solo docstrings, cero `pass`, re-exportando excepciones compartidas de `backend.adapters.exceptions`) y `backend/gemini/contracts.py` con constantes (`GEMINI_API_BASE_URL`, `DEFAULT_GEMINI_MODEL`, `GEMINI_SCHEMA_VERSION`, `MAX_IMAGE_BYTES`), enums (`AllowedImageMimeType`, `TeamSide`, `InjuryStatus`, `LoadManagementRisk`, `QualitativeFlag`, `SignalVerdict`, `GeminiWarningCode`), contratos `STRICT` (`ImageAttachment` con *magic bytes*, `InjuryEntry`, `GeminiAuditRequest`, `GeminiContextReport` rechazando `CLEAR` contradictorio, `GeminiWarning`, `GeminiAuditResult` con defensa en profundidad) y protocolo `GeminiContextClient`.
  - **Trazabilidad:** Constitución §3; Spec 05 §5.1, §5.3, §7, §12 (Q2, Q4, Q5).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/gemini/exceptions.py backend/gemini/contracts.py` termina con código `0`.

- [x] **TASK-05.3 — Payload REST v1beta, `cache_identity`, parser estricto y veredicto puro (`schema.py`, `verdict.py`)**
  - **Archivos:** `backend/gemini/schema.py`, `backend/gemini/verdict.py`.
  - **Acción:** Implementar validación regex de `model`, `build_cache_identity` (con `"http_method": "POST"` y SHA-256 de texto e imagen, cero base64 ni secretos), `build_generate_content_payload` (`systemInstruction`, `contents` + `inlineData` opcional, `generationConfig` con `temperature=0.0`, `responseMimeType="application/json"`, `responseSchema` cerrado), `parse_generate_content_response` (`finishReason == "STOP"`, rechazo de `NaN`/`Inf` y `GeminiContextReport.model_validate_json(...)`), y `resolve_signal_verdict` puro respetando exactamente la tabla de verdad de Spec 05 §6.2.
  - **Trazabilidad:** Constitución §0, §3; Spec 05 §5.1–§5.3, §6.2, §12 (Q3, Q5, Q6).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/gemini/schema.py backend/gemini/verdict.py` termina con código `0`.

- [x] **TASK-05.4 — `GeminiRestClient`, `MockGeminiClient`, `build_gemini_client` y API pública**
  - **Archivos:** `backend/gemini/client.py`, `backend/gemini/mock_client.py`, `backend/gemini/__init__.py`.
  - **Acción:** Implementar `GeminiRestClient` sobre `ResilientHttpClient.post_json(...)` (cabecera exclusiva `x-goog-api-key`, `SecretRedactingFilter` sobre `"backend.gemini"`, guardias `LeagueIsolationError` / `InvalidAsOfUtcError` / `GeminiInvocationBlockedError` y degradación limpia a `REVISION_MANUAL` o `DESCARTAR`), `MockGeminiClient` determinista leyendo `tests/fixtures/gemini/<league_id>/reports.json` a través de `parse_generate_content_response`, `build_gemini_client` fail-closed (`SecretConfigurationError` si `mock_mode=False` sin `GEMINI_API_KEY`) y exportaciones explícitas en `__init__.py` con `__all__`.
  - **Trazabilidad:** Constitución §3, §4; Spec 05 §4.2, §6.1, §6.3, §12 (Q6, Q7).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/gemini` termina con código `0`.

- [x] **TASK-05.5 — Fixtures deterministas multi-liga (`tests/fixtures/gemini/`)**
  - **Archivos:** `tests/fixtures/gemini/{nba,euroleague,ncaab}/reports.json`.
  - **Acción:** Crear los 3 archivos JSON en formato exacto de sobre REST v1beta (`candidates[0].content.parts[0].text` y `finishReason: "STOP"`) alineados con `game_id` de `tests/fixtures/stats/`, cubriendo reportes `CLEAR`, `CAUTION` y `BLOCK`.
  - **Trazabilidad:** Constitución §4; Spec 05 §2, §9 (`T01`).
  - **Verificación:** Script inline en `.venv` ejecuta `MockGeminiClient` sobre las 3 ligas y valida los tres estados (`APROBAR`, `REVISION_MANUAL`, `DESCARTAR`) terminando con código `0`.

- [x] **TASK-05.6 — Suite completa de pruebas (`tests/test_gemini_context.py`)**
  - **Archivos:** `tests/test_gemini_context.py`.
  - **Acción:** Implementar fixture `autouse` bloqueando `socket.socket`, escenarios `T01–T08` (incluyendo llamada nº 31 bloqueada, matriz Fail-Safe cero `APROBAR`, `GeminiInvocationBlockedError`, anti-fuga de `GEMINI_API_KEY`, multimodalidad + `cache_key` sin base64 y escáner estático AST/texto `T08`), los 22 casos borde `E01–E22`, pruebas de `ResilientHttpClient.post_json` y validadores defensivos para superar ≥ 85 % en líneas y ramas.
  - **Trazabilidad:** Spec 05 §8, §9, §11.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_gemini_context.py -v` 100 % verde y sin warnings.

- [x] **TASK-05.7 — Puerta DoD, cierre en `ROADMAP.md` y commit de Spec 05**
  - **Archivos:** `specs/ROADMAP.md`, `tasks/05-gemini-context-tasks.md` (solo si los 8 comandos pasan con código `0`).
  - **Acción:**
    1. `.\.venv\Scripts\pytest.exe -v`
    2. `.\.venv\Scripts\pytest.exe --cov=backend/gemini --cov-branch --cov-report=term-missing --cov-fail-under=85`
    3. `.\.venv\Scripts\pytest.exe --cov=backend/odds --cov-branch --cov-report=term-missing --cov-fail-under=85`
    4. `.\.venv\Scripts\pytest.exe --cov=backend/modeling --cov-branch --cov-report=term-missing --cov-fail-under=90`
    5. `.\.venv\Scripts\pytest.exe --cov=backend/adapters --cov-branch --cov-report=term-missing --cov-fail-under=85`
    6. `.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90`
    7. `.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95`
    8. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini`
    9. Actualizar `specs/ROADMAP.md` marcando `05-gemini-context.md` como `[x] Completada`, hacer commit de Spec 05 y reportar salidas reales + `git log -7 --oneline`.
  - **Trazabilidad:** Constitución §1 DoD; Spec 05 §11; `specs/ROADMAP.md` §05.
  - **Verificación:** Los 8 comandos terminan con código `0`, sin warnings y cumpliendo todos los umbrales de cobertura y tipado.

---

## Kill Switch de ejecución
Si cualquier test falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato aprobado de Spec 01, Spec 02, Spec 03, Spec 03b, Spec 04 o Spec 05, **DETENER** la ejecución de inmediato e informar al usuario antes de continuar.
