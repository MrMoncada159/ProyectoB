# TASKS 02 — League Schemas (`backend/leagues/` + `configs/leagues/*.yaml`)

| Campo | Valor |
|---|---|
| ID | `02-league-schemas-tasks` |
| Spec asociada | `specs/02-league-schemas.md` (v1.1.0, APROBADA) |
| Plan asociado | `plans/02-league-schemas-plan.md` |
| Estado | 🟢 COMPLETADA (2026-12-21) |
| Fecha | 2026-12-21 |

> **Regla SDD:** Ninguna tarea se ejecuta hasta recibir `APROBADO PLAN 02` y `APROBADAS TASKS 02`. Una tarea solo se marca `[x]` tras ejecutar y ver verde su verificación.

---

## Lista de tareas atómicas

- [x] **TASK-02.1 — Dependencias YAML y ajuste de `pyproject.toml`**
  - **Archivos:** `pyproject.toml`, `.venv/` (ignorado en Git).
  - **Acción:** Añadir `"pyyaml>=6.0,<7.0"` a `[project.dependencies]` y `"types-PyYAML>=6.0,<7.0"` a `[project.optional-dependencies].dev`; quitar `source = ["backend/core_math"]` de `[tool.coverage.run]` manteniendo `branch = true`; instalar ambos paquetes en `.venv`.
  - **Trazabilidad:** Spec 02 §10; Plan 02 §1.
  - **Verificación:** `.\.venv\Scripts\python.exe -c "import importlib.metadata as m, yaml; print(yaml.__version__, m.version('types-PyYAML'))"` termina con código `0`.

- [x] **TASK-02.2 — Excepciones de dominio en `backend/leagues/exceptions.py`**
  - **Archivos:** `backend/leagues/exceptions.py`.
  - **Acción:** Implementar `LeagueConfigError`, `UnknownLeagueError` y `LeagueSchemaValidationError` con docstrings únicamente (sin `pass`).
  - **Trazabilidad:** Spec 02 §7.1, §9 (`T08`).
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/leagues/exceptions.py` termina con código `0`.

- [x] **TASK-02.3 — Esquema Pydantic v2 `backend/leagues/schemas.py`**
  - **Archivos:** `backend/leagues/schemas.py`.
  - **Acción:** Implementar `LeagueId` (`nba`, `euroleague`, `ncaab`), `StatsProvider` (`api_basketball`, `nba_api`), `EXPECTED_REGULATION_MINUTES` (`MappingProxyType`), y `LeagueConfig` (`model_config = STRICT`, reutilizando `STRICT`, `StakeLimits`, `DistributionFamily`, `DegreesOfFreedom` y `MarketType` de `backend.core_math`), incluyendo `max_sigma_for_market(market)` y `@model_validator(mode="after")` para los 5 invariantes.
  - **Trazabilidad:** Spec 02 §4, §5 (D1–D5), §7.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/leagues/schemas.py` termina con código `0`.

- [x] **TASK-02.4 — Loader *fail-closed* `backend/leagues/loader.py` y API pública**
  - **Archivos:** `backend/leagues/loader.py`, `backend/leagues/__init__.py`.
  - **Acción:** Implementar `DEFAULT_LEAGUES_DIR`, escaneo de tokens (`AnchorToken`, `AliasToken`) y AST (`yaml.compose_all` con `SafeLoader` rechazando multi-doc, raíz no-mapping, merge keys `<<`, claves no-string y duplicados), exigencia explícita de las 3 subclaves de `stake_limits`, coerción mínima a `StrEnum` solo para `str` válidos en `league_id` / `distribution` / `stats_provider`, anti-*path-traversal*, verificación `config.league_id is resolved_id`, `load_league_config` y `load_all_league_configs` (unicidad cruzada y retorno `MappingProxyType`). Re-exportar la API pública en `backend/leagues/__init__.py` con `__all__`.
  - **Trazabilidad:** Spec 02 §5 (D6–D9), §7.2; Plan 02 §3.
  - **Verificación:** `.\.venv\Scripts\mypy.exe --strict backend/leagues` termina con código `0`.

- [x] **TASK-02.5 — Archivos YAML independientes por liga**
  - **Archivos:** `configs/leagues/nba.yaml`, `configs/leagues/euroleague.yaml`, `configs/leagues/ncaab.yaml` (eliminar `configs/leagues/.gitkeep`).
  - **Acción:** Escribir los 3 YAML exactos de Spec 02 §6.1, §6.2 y §6.3 sin anclas, alias ni referencias entre ligas.
  - **Trazabilidad:** Constitución §2; Spec 02 §6.
  - **Verificación:** `.\.venv\Scripts\python.exe -c "from backend.leagues import load_all_league_configs; c = load_all_league_configs(); print(sorted(k.value for k in c))"` imprime `['euroleague', 'nba', 'ncaab']` con código `0`.

- [x] **TASK-02.6 — Suite completa de tests (`tests/test_league_schemas.py`)**
  - **Archivos:** `tests/test_league_schemas.py`.
  - **Acción:** Implementar fixture autouse de bloqueo de red (`socket.socket`), casos `T01–T08` (con `T05` validando `NORMAL` + `df: null` y `stats_provider: "nba_api"`), todos los casos borde `E01–E26`, y tests defensivos (validación directa de `LeagueConfig`, claves duplicadas, secuencias anidadas, `stake_limits` no-dict, error de lectura/encoding).
  - **Trazabilidad:** Spec 02 §8, §9, §11.
  - **Verificación:** `.\.venv\Scripts\pytest.exe tests/test_league_schemas.py -v` 100 % verde sin warnings.

- [x] **TASK-02.7 — Puerta DoD, cierre en `ROADMAP.md` y commit de Spec 02**
  - **Archivos:** `specs/ROADMAP.md` (solo si los 4 comandos pasan con código `0`).
  - **Acción:**
    1. `.\.venv\Scripts\pytest.exe -v`
    2. `.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90`
    3. `.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95`
    4. `.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues`
    5. Actualizar `specs/ROADMAP.md` marcando `02-league-schemas.md` como `[x] Completada`, hacer commit de Spec 02 y reportar salidas reales + `git log -3 --oneline`.
  - **Trazabilidad:** Constitución §1 DoD; Spec 02 §11; `specs/ROADMAP.md` §02.
  - **Verificación:** Los 4 comandos terminan con código `0`, sin warnings y con coberturas ≥ 90 % (`backend/leagues`) y ≥ 95 % (`backend/core_math`).

---

## Kill Switch de ejecución
Si cualquier test falla dos iteraciones seguidas por la misma causa, o requiere modificar un contrato de Spec 01 o Spec 02, **DETENER** la ejecución e informar al usuario antes de continuar.
