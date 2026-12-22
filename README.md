# Basketball Value Engine (Multi-Liga SDD)

Motor cuantitativo auditable para **Spreads** y **Totales (Over/Under)** en **NBA (48 min)**, **Euroliga (40 min)** y **NCAAB (40 min)**, desarrollado bajo flujo SDD (`constitution.md` → `specs/` → `plans/` → `tasks/` → implementación + pruebas).

## Arranque local en `MOCK_MODE=true` (costo $0, sin APIs externas)

Desde la raíz del repositorio en PowerShell:

```powershell
$env:MOCK_MODE = "true"
.\.venv\Scripts\uvicorn.exe backend.web.app:create_web_app --factory --host 127.0.0.1 --port 8000
```

Abrir en el navegador: **http://127.0.0.1:8000/**

En `MOCK_MODE=true`, el runtime siembra `data/engine.db` de forma idempotente desde `tests/fixtures/modeling/`, carga partidos/cuotas/reportes Gemini desde `tests/fixtures/web/` con reloj fijo `MOCK_CLOCK_UTC = 2027-07-17T16:00:00.000000Z`, y muestra un banner visible de `MOCK_MODE ACTIVO` junto con el estado de los Hard Caps diarios UTC y el Go-Live Gate (`EN_PRUEBAS` hasta cumplir las 4 condiciones constitucionales).

## Prerequisitos para modo real (`MOCK_MODE=false`)

1. Copiar `.env.example` a `.env` (ignorado por Git) y configurar `MOCK_MODE=false` junto con `GEMINI_API_KEY`, `ODDS_API_KEY`, `API_BASKETBALL_KEY` y los topes diarios (`DAILY_ODDS_API_LIMIT`, `DAILY_GEMINI_API_LIMIT`, `DAILY_API_BASKETBALL_LIMIT`).
2. Contar con modelos entrenados persistidos por liga. Si faltan, el backend falla cerrado (`HTTP 503 model_unavailable`) sin hacer fallback silencioso a fixtures mock.
3. Ejecutar:

```powershell
.\.venv\Scripts\uvicorn.exe backend.web.app:create_web_app --factory --host 127.0.0.1 --port 8000
```

## Verificación rápida

```powershell
# Lógica UI (Node v26, >= 80 % líneas/ramas/funciones)
node --test --experimental-test-coverage --test-coverage-include="frontend/js/*.mjs" --test-coverage-exclude="frontend/js/app.mjs" --test-coverage-include-all --test-coverage-lines=80 --test-coverage-branches=80 --test-coverage-functions=80 tests/frontend

# Suite Python completa + tipado estricto
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues backend/adapters backend/modeling backend/odds backend/gemini backend/services backend/api backend/web
```

## Mapa de paquetes

- `backend/core_math/`: de-vigging, distribuciones Normal/Student-t, EV%, Kelly `0.25×` con topes `2 %` / `6 %` y cortacircuitos.
- `backend/leagues/`: `LeagueConfig` estricto y YAML independientes (`configs/leagues/`).
- `backend/adapters/`: caché SQLite, `api_usage_log` (Hard Caps), `ResilientHttpClient`, redacción de secretos y repositorio temporal `as_of_utc`.
- `backend/modeling/`: features causales (buffer 4 h), Ridge + escala log-lineal y backtest *walk-forward*.
- `backend/odds/`: cliente The Odds API v4, emparejamiento determinista y snapshots CLV.
- `backend/gemini/`: auditor cualitativo REST v1beta con Structured Outputs y fail-safe a `REVISION_MANUAL`.
- `backend/services/`: orquestación, liquidación exacta, libro SQLite *append-only* con triggers, métricas y Go-Live Gate.
- `backend/api/`: 11 endpoints REST `/api/v1/...` sobre FastAPI.
- `backend/web/` y `frontend/`: servidor web con CSP estricta `'self'` e interfaz HTML5 + CSS3 + ES Modules vanilla (`.mjs`, cero `npm`, cero bundler, cero CDN).
