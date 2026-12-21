# PLAN 02 — League Schemas (`backend/leagues/` + `configs/leagues/*.yaml`)

| Campo | Valor |
|---|---|
| ID | `02-league-schemas-plan` |
| Spec asociada | `specs/02-league-schemas.md` (v1.1.0, APROBADA) |
| ADR | `ADR-0003` (Aceptada) |
| Estado | 🟢 APROBADO (2026-12-21) |
| Fecha | 2026-12-21 |
| Cobertura exigida | ≥ 90 % líneas **y** ramas en `backend/leagues/` (≥ 95 % en `backend/core_math/`) |

> **Regla SDD:** Ningún archivo en `backend/leagues/`, `configs/leagues/`, `tests/` ni cambios en `pyproject.toml`/`.venv` se ejecutan hasta recibir `APROBADO PLAN 02` y `APROBADAS TASKS 02`.

---

## 1. Dependencias y ajuste en `pyproject.toml`

1. **Dependencias nuevas (solo tras aprobación):**
   - `[project.dependencies]`: añadir `"pyyaml>=6.0,<7.0"`.
   - `[project.optional-dependencies].dev`: añadir `"types-PyYAML>=6.0,<7.0"`.
   - Instalar en `.venv`:
     ```powershell
     .\.venv\Scripts\python.exe -m pip install "pyyaml>=6.0,<7.0" "types-PyYAML>=6.0,<7.0"
     ```
   - Sin `ignore_missing_imports` para `yaml` en `[tool.mypy]`: `types-PyYAML` entrega stubs completos bajo `mypy --strict`.

2. **Ajuste en `[tool.coverage.run]`:**
   - Quitar `source = ["backend/core_math"]` (manteniendo `branch = true`) para evitar dilución cruzada entre paquetes:
     - `--cov=backend/leagues --cov-fail-under=90` medirá **exclusivamente** `backend/leagues/`.
     - `--cov=backend/core_math --cov-fail-under=95` medirá **exclusivamente** `backend/core_math/`.

---

## 2. Arquitectura de archivos a crear (tras aprobación)

| Archivo | Responsabilidad exacta | Imports externos permitidos |
|---|---|---|
| `configs/leagues/nba.yaml` | Configuración independiente NBA (48 min, `student_t`, `df: 8.0`, valores exactos de Spec 02 §6.1). | — |
| `configs/leagues/euroleague.yaml` | Configuración independiente Euroliga (40 min, `student_t`, `df: 7.0`, Spec 02 §6.2). | — |
| `configs/leagues/ncaab.yaml` | Configuración independiente NCAAB (40 min, `student_t`, `df: 5.0`, filtro alternativo `null`, Spec 02 §6.3). | — |
| `backend/leagues/exceptions.py` | `LeagueConfigError`, `UnknownLeagueError`, `LeagueSchemaValidationError` (solo docstrings; **sin la sentencia `pass`**). | Ninguno |
| `backend/leagues/schemas.py` | `LeagueId`, `StatsProvider` (`API_BASKETBALL`, `NBA_API`), `EXPECTED_REGULATION_MINUTES` (`MappingProxyType`), `LeagueConfig` (`model_config = STRICT`), `max_sigma_for_market`, validador de 5 invariantes. | `collections.abc`, `enum`, `types`, `typing`, `pydantic`, `backend.core_math` |
| `backend/leagues/loader.py` | `DEFAULT_LEAGUES_DIR`, parseo estricto YAML con `SafeLoader` + escaneo de tokens y AST, validación de subclaves de `stake_limits`, coerción mínima de `StrEnum`, anti-*path-traversal*, verificación `league_id` archivo↔contenido, `load_league_config`, `load_all_league_configs` (unicidad cruzada + `MappingProxyType`). | `collections.abc`, `enum`, `pathlib`, `types`, `pydantic`, `yaml`, `yaml.nodes`, `yaml.tokens`, `backend.core_math` |
| `backend/leagues/__init__.py` | Re-exportación explícita con `__all__`. | Módulos internos |
| `tests/test_league_schemas.py` | Suite completa `T01–T08`, `E01–E26`, bloqueo de red (`socket.socket`) y ramas defensivas para ≥ 90 % en líneas y ramas. | `ast`, `pathlib`, `re`, `socket`, `types`, `pydantic`, `pytest`, `backend.core_math`, `backend.leagues` |

### Restricciones de higiene estática (`backend/leagues/**/*.py`, Spec 02 §3 y T08)
- **Prohibidos imports:** `requests`, `httpx`, `aiohttp`, `urllib`, `socket`, `sqlite3`, `sqlalchemy`, `os`, `dotenv`, `datetime`.
- **Prohibido en texto/AST:** llamadas a `yaml.load(`, referencias a `UnsafeLoader` / `FullLoader`, tokens `TODO`, `FIXME`, `NotImplementedError`, `except:`, o cualquier línea cuyo contenido sea solo `pass`.
- **Cero estado mutable global:** `EXPECTED_REGULATION_MINUTES` y el retorno de `load_all_league_configs` usan `types.MappingProxyType`; prohibidas listas/dicts/sets mutables a nivel de módulo como caché.

---

## 3. Diseño detallado del loader (`backend/leagues/loader.py`)

1. **`DEFAULT_LEAGUES_DIR`:** `Path(__file__).resolve().parents[2] / "configs" / "leagues"` (sin `os`).
2. **`_resolve_league_id(league_id: LeagueId | str) -> LeagueId`:**
   - Si ya es `LeagueId`, lo devuelve.
   - Si es `str`, intenta `LeagueId(league_id)`; en `ValueError` lanza `UnknownLeagueError` (cubre `"acb"`, `"../nba"`, `""`).
3. **`_validate_yaml_nodes(node: Node, source_name: str) -> None`:**
   - Recorre recursivamente el AST producido por `yaml.compose_all(raw_text, Loader=yaml.SafeLoader)`.
   - Si encuentra `MappingNode`:
     - Comprueba cada `(key_node, val_node)`:
       - Si `key_node` no es `ScalarNode` o su `tag == "tag:yaml.org,2002:merge"` o `key_node.value == "<<"` (merge key) → `LeagueSchemaValidationError`.
       - Si `key_node.tag != "tag:yaml.org,2002:str"` (rechaza claves booleanas `true:`, numéricas `1:`, `null:`) → `LeagueSchemaValidationError`.
       - Si `key_node.value` ya apareció en `seen_keys` de ese mapping → `LeagueSchemaValidationError` (claves duplicadas).
       - Llama recursivamente sobre `val_node`.
   - Si encuentra `SequenceNode`: recorre cada elemento recursivamente.
4. **`_parse_strict_yaml_mapping(raw_text: str, source_name: str) -> dict[str, object]`:**
   - Llama `yaml.scan(raw_text, Loader=yaml.SafeLoader)` y si hay algún `AnchorToken` o `AliasToken` → `LeagueSchemaValidationError`.
   - Llama `docs = list(yaml.compose_all(raw_text, Loader=yaml.SafeLoader))`; si `len(docs) != 1` o `not isinstance(docs[0], MappingNode)` → `LeagueSchemaValidationError` (captura vacío, multi-doc `---`, listas y escalares).
   - Llama `_validate_yaml_nodes(docs[0], source_name)`.
   - Ejecuta `data = yaml.safe_load(raw_text)` y confirma `isinstance(data, dict)` (capturando `yaml.YAMLError` → `LeagueSchemaValidationError`).
5. **Validación estructural de `stake_limits` y coerción mínima de `StrEnum`:**
   - Comprueba que `"stake_limits"` esté presente y sea `dict` con claves exactamente `{"kelly_fraction", "max_stake_fraction", "max_daily_exposure_fraction"}` (si faltan subclaves → `LeagueSchemaValidationError`; si sobran claves desconocidas, también se rechazan en `LeagueConfig` o explícitamente aquí con `LeagueSchemaValidationError`).
   - Para cada `(field_name, enum_cls)` en `(("league_id", LeagueId), ("distribution", DistributionFamily), ("stats_provider", StatsProvider))`: si `field_name` está en `payload` y `isinstance(payload[field_name], str)`, intenta `enum_cls(payload[field_name])`; si es inválido, deja el valor tal cual (o deja que `ValidationError` lo reporte y se encadene con `raise LeagueSchemaValidationError(...) from exc`).
6. **Validación Pydantic y anti-*copy-paste*:**
   - `config = LeagueConfig.model_validate(payload)` (en `except ValidationError as exc: raise LeagueSchemaValidationError(...) from exc`).
   - Verifica `config.league_id is resolved_id`; si no coincide → `LeagueSchemaValidationError`.
7. **`load_all_league_configs(configs_dir: Path | None = None) -> Mapping[LeagueId, LeagueConfig]`:**
   - Carga cada miembro de `LeagueId` mediante `load_league_config(lid, configs_dir=configs_dir)`.
   - Comprueba unicidad de `odds_api_sport_key` y de `(stats_provider, stats_league_id)` entre las ligas; ante colisión → `LeagueSchemaValidationError`.
   - Devuelve `MappingProxyType(configs)`.

---

## 4. Trampas técnicas identificadas y mitigaciones

| Trampa | Riesgo | Mitigación |
|---|---|---|
| `StrEnum` con `STRICT` en modo Python | `LeagueConfig.model_validate({"league_id": "nba", ...})` rechaza `str` | Coerción previa **exclusiva** de `str` válido en `league_id`, `distribution` y `stats_provider`; el resto de tipos pasa intacto a `STRICT`. |
| YAML 1.1 claves no-string / duplicadas | `yaml.safe_load` convierte `true:` a `bool` y sobrescribe claves duplicadas en silencio | Validación previa de tokens (`AnchorToken`, `AliasToken`) y AST (`yaml.compose_all`: `tag:yaml.org,2002:str`, merge keys `<<`, duplicados). |
| `stake_limits` con defaults ocultos | `StakeLimits()` tiene defaults `0.25/0.02/0.06`, permitiendo omitir subclaves en YAML | El loader exige explícitamente las 3 subclaves en `stake_limits` antes de invocar `LeagueConfig.model_validate`. |
| `source = ["backend/core_math"]` fijo en `pyproject.toml` | Al ejecutar `--cov=backend/leagues` se mezclaría o reportaría mal la cobertura | Eliminar `source` fijo en `[tool.coverage.run]` manteniendo `branch = true`; pasar `--cov=<paquete>` explícito en los comandos DoD. |
| `configs/leagues/.gitkeep` | Ya no es necesario al existir los 3 `.yaml` reales | Eliminarlo en `TASK-02.5` para mantener `configs/leagues/` limpio. |
| Prohibición de `pass` y `yaml.load(` | Escáner `T08` falla si aparecen | Usar docstrings en excepciones y exclusivamente `yaml.SafeLoader` / `yaml.safe_load`. |

---

## 5. Estrategia de pruebas (`tests/test_league_schemas.py`)

- Fixture autouse que bloquea `socket.socket` (costo $0).
- **Bloque A (`T01–T08`):** carga real de `nba.yaml`, `euroleague.yaml`, `ncaab.yaml`, `load_all_league_configs()` en `MappingProxyType`, YAML `NORMAL` + `nba_api` en `tmp_path` (`T05`), integración directa con `RiskGuards` y `stake_decision` (`T06`), inmutabilidad + ausencia de caché mutable + escaneo de los 3 YAML reales (`T07`), escáner estático AST/texto sobre `backend/leagues/**/*.py` (`T08`).
- **Bloque B (`E01–E26`):** mutaciones sobre una copia YAML válida en `tmp_path` verificando `UnknownLeagueError` (`E11`, `E12`) y `LeagueSchemaValidationError` con `__cause__` `ValidationError` cuando corresponde (`E01–E10`, `E13–E26`).
- **Bloque C (ramas defensivas):** pruebas directas de `LeagueConfig(...)` en Python (`ValidationError` al violar cada uno de los 5 invariantes), archivo YAML con secuencia anidada/clave duplicada, `stake_limits` no-dict, y verificación de lectura con `OSError` / encoding inválido para garantizar ≥ 90 % de cobertura en líneas y ramas.

---

## 6. Comandos obligatorios de verificación (DoD Spec 02)

```powershell
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\pytest.exe --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90
.\.venv\Scripts\pytest.exe --cov=backend/core_math --cov-branch --cov-report=term-missing --cov-fail-under=95
.\.venv\Scripts\mypy.exe --strict backend/core_math backend/leagues
```

La Spec 02 solo pasará a `[x] Completada` en `specs/ROADMAP.md` cuando los 4 comandos terminen con código de salida `0` y sus salidas reales queden reportadas.

---

## 7. Kill Switch
Si un test falla dos iteraciones seguidas por la misma causa o requiere modificar un contrato de Spec 01 / Spec 02, se **DETIENE** la ejecución y se informa al usuario antes de continuar.
