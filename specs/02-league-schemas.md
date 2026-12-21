# SPEC 02 — League Schemas (`backend/leagues/` + `configs/leagues/*.yaml`)

| Campo | Valor |
|---|---|
| ID | `02-league-schemas` |
| Estado | 🟢 APROBADA (2026-12-21) |
| Versión | 1.1.0 |
| Fecha | 2026-12-21 |
| Dependencias | `01-core-math` (`STRICT`, `StakeLimits`, `DistributionFamily`, `DegreesOfFreedom`, `MarketType`) |
| Constitución | §0 (Regla Suprema), §1 (SDD, DoD), §2 (Aislamiento total por liga, límites de stake), §4 (TTL de caché) |
| ADR | ADR-0003 (Aceptada) |
| Cobertura mínima | ≥ 90 % líneas **y** ramas en `backend/leagues/` (manteniendo ≥ 95 % en `backend/core_math/`) |
| Tests obligatorios | `tests/test_league_schemas.py` |

## 1. Objetivo
Definir el esquema de configuración inmutable y estricto por liga (`LeagueConfig`), un cargador *fail-closed* sin estado compartido mutable y los tres archivos YAML independientes (`configs/leagues/nba.yaml`, `configs/leagues/euroleague.yaml`, `configs/leagues/ncaab.yaml`) que gobiernan parámetros matemáticos, límites de riesgo, ventanas causales de features, identificadores de proveedores externos y TTL de caché para NBA, Euroliga y NCAAB.

## 2. Alcance
- Paquete `backend/leagues/` con:
  - `LeagueId` (`nba`, `euroleague`, `ncaab`) y `StatsProvider` (`api_basketball`, `nba_api`) como `StrEnum`.
  - Contrato Pydantic v2 `LeagueConfig` con `model_config = STRICT` reutilizando `STRICT`, `StakeLimits`, `DistributionFamily`, `DegreesOfFreedom` y `MarketType` de `backend.core_math`.
  - Método tipado `LeagueConfig.max_sigma_for_market(market: MarketType) -> float` para alimentar `RiskGuards.max_sigma_league` sin acoplar Spread y Total a una sola varianza máxima.
  - Excepciones de dominio: `LeagueConfigError`, `UnknownLeagueError`, `LeagueSchemaValidationError`.
  - Cargador *fail-closed*: `load_league_config(league_id, configs_dir=None)` y `load_all_league_configs(configs_dir=None)`.
- Tres archivos YAML independientes y autocontenidos en `configs/leagues/`:
  - `configs/leagues/nba.yaml` (`regulation_minutes: 48`)
  - `configs/leagues/euroleague.yaml` (`regulation_minutes: 40`)
  - `configs/leagues/ncaab.yaml` (`regulation_minutes: 40`)
- Dependencias de tipado y parseo YAML en `pyproject.toml`: `pyyaml>=6.0,<7.0` y `types-PyYAML>=6.0,<7.0`.

## 3. No-Alcance (prohibido en esta spec)
- **Cero red:** prohibido `requests`, `httpx`, `aiohttp`, `urllib`, `socket`.
- **Cero base de datos:** prohibido `sqlite3`, `sqlalchemy` o lecturas/escrituras en `data/`.
- **Cero secretos o variables de entorno:** prohibido `os.environ`, `os.getenv`, `dotenv` o lectura de `.env`.
- **Cero reloj:** prohibido `datetime` (los TTL son enteros en segundos; la guardia `as_of_utc` vive en `03` y `03b`).
- **Cero estado global mutable:** prohibido cachear configuraciones en diccionarios globales mutables, singletons o variables de clase mutables.
- No calcula features, no entrena ni calibra modelos (`03b-projection-model.md`) y no ejecuta llamadas a APIs externas (`03`, `04`, `05`).

## 4. Campos obligatorios por liga (`LeagueConfig`)

Todas las claves de nivel raíz (incluidas las opcionales `alt_line_min_prob` y `alt_line_min_ev_pct`, que pueden declararse como `null` en YAML u omitirse en Python) y las 3 sub-claves de `stake_limits` son explícitas en cada archivo YAML:

| Campo | Tipo Python | Restricción / Rango | Uso aguas abajo |
|---|---|---|---|
| `league_id` | `LeagueId` | `"nba"` \| `"euroleague"` \| `"ncaab"` | Clave primaria de aislamiento multi-liga y snapshot (`03`–`07`). |
| `regulation_minutes` | `int` | Exactamente `48` si `nba`; exactamente `40` si `euroleague` o `ncaab` | Normalización de ritmo/posesiones (`03b`). |
| `distribution` | `DistributionFamily` | `"normal"` \| `"student_t"` (de `backend.core_math`) | Familia paramétrica de marcadores (`01`, `03b`, `06`). |
| `df` | `DegreesOfFreedom \| None` | `(2.0, 1000.0]` obligatorio si `student_t`; `None` obligatorio si `normal` | Grados de libertad de Student-t (`01`, `03b`). |
| `max_sigma_spread` | `float` | `(0.0, 50.0]` | Cortacircuito `SIGMA_ABOVE_MAX` en mercado `SPREAD` (`01`, `06`). |
| `max_sigma_total` | `float` | `(0.0, 50.0]` | Cortacircuito `SIGMA_ABOVE_MAX` en mercado `TOTAL` (`01`, `06`). |
| `min_ev_pct` | `float` | `(0.0, 100.0]` | Cortacircuito `EV_BELOW_MIN` (`RiskGuards.min_ev_pct`). |
| `max_drawdown_fraction` | `float` | `(0.0, 0.50]` | Cortacircuito `DRAWDOWN_LIMIT` en Paper Trading (`01`, `06`). |
| `stake_limits` | `StakeLimits` | `kelly_fraction ∈ (0, 0.25]`, `max_stake_fraction ∈ (0, 0.02]`, `max_daily_exposure_fraction ∈ (0, 0.06]`, `max_stake ≤ max_daily` | Límites constitucionales duros de stake (`01`, `06`). |
| `alt_line_min_prob` | `float \| None` | `None` o `(0.5, 1.0)` (todo-o-nada con `alt_line_min_ev_pct`) | Umbral mínimo de probabilidad de acierto efectivo para líneas alternativas (`04`, `06`). |
| `alt_line_min_ev_pct` | `float \| None` | `None` o `(0.0, 100.0]` (todo-o-nada con `alt_line_min_prob`) | Umbral mínimo de EV% exigido a líneas alternativas (`04`, `06`). |
| `rolling_games_short` | `int` | `[2, 50]`, estrictamente `< rolling_games_long` | Ventana móvil corta causal (`03b`). |
| `rolling_games_long` | `int` | `[5, 100]`, estrictamente `> rolling_games_short` | Ventana móvil larga causal (`03b`). |
| `min_games_played` | `int` | `[1, 50]`, con `rolling_games_short ≤ min_games_played ≤ rolling_games_long` | Mínimo de partidos previos requeridos antes de proyectar (`03b`, `MISSING_CRITICAL_DATA`). |
| `odds_api_sport_key` | `str` | Longitud `[3, 64]`, regex `^basketball_[a-z0-9_]+$` | `sport_key` en The Odds API (`04`). |
| `stats_provider` | `StatsProvider` | `"api_basketball"` \| `"nba_api"` | Selector tipado de adaptador de estadísticas (`03`). |
| `stats_league_id` | `int` | `(0, 100000]` | Identificador numérico de liga en el proveedor de stats (`03`). |
| `cache_ttl_seconds` | `int` | `[60, 86400]` | `ttl_seconds` de respuestas cacheadas en SQLite (`03`, `04`). |

## 5. Decisiones de diseño y reglas de aislamiento

| ID | Decisión |
|---|---|
| D1 | **Reutilización estricta de contratos de Spec 01:** `LeagueConfig` importa `STRICT`, `StakeLimits`, `DistributionFamily`, `DegreesOfFreedom` y `MarketType` directamente desde `backend.core_math`. Cero duplicación de validadores constitucionales. |
| D2 | **Separación `max_sigma_spread` / `max_sigma_total`:** la varianza del total de puntos supera estructuralmente a la del margen; `LeagueConfig.max_sigma_for_market(market)` proyecta el tope correspondiente hacia `RiskGuards.max_sigma_league`. |
| D3 | **Minutos bloqueados por liga (Constitución §2):** `nba → 48`, `euroleague → 40`, `ncaab → 40`. Cualquier otra combinación lanza error de validación. |
| D4 | **Filtro de líneas alternativas todo-o-nada:** `alt_line_min_prob` y `alt_line_min_ev_pct` deben ser ambos `None` (desactivado) o ambos `float` válidos (activado). Cuando está activo, `alt_line_min_prob ∈ (0.5, 1.0)` porque filtra líneas de alta probabilidad. |
| D5 | **Consistencia de ventanas causales:** `rolling_games_short < rolling_games_long` y `rolling_games_short ≤ min_games_played ≤ rolling_games_long`, evitando proyectar cuando ni siquiera la ventana corta está completa. |
| D6 | **Coerción mínima y explícita en YAML:** PyYAML `SafeLoader` entrega `str` para enums. El loader convierte **únicamente** los campos `league_id`, `distribution` y `stats_provider` cuando el valor YAML es un `str` perteneciente al `StrEnum` respectivo; cualquier otro tipo (`"48"`, `48.0` en `int`, `bool` como número, `.nan`, `.inf`) llega intacto a `LeagueConfig.model_validate` y es rechazado por `STRICT`. Además, el bloque `stake_limits` en YAML debe declarar explícitamente sus 3 claves (`kelly_fraction`, `max_stake_fraction`, `max_daily_exposure_fraction`). |
| D7 | **Aislamiento total entre ligas (cero referencias ni estado compartido):** el loader usa exclusivamente `yaml.SafeLoader`, exige exactamente **un** documento YAML cuyo nodo raíz sea un mapping con claves `str`, y **rechaza anclas, alias y merge keys YAML (`&`, `*`, `<<`)**. No existe caché mutable de módulo; `load_all_league_configs` devuelve `types.MappingProxyType` (solo lectura) sobre instancias `frozen=True` recién validadas y comprueba unicidad cruzada de `odds_api_sport_key` y de `(stats_provider, stats_league_id)`. |
| D8 | **Anti-*path-traversal* y anti-*copy-paste*:** `load_league_config` valida primero el identificador contra `LeagueId`, construye `configs_dir / f"{league_id.value}.yaml"` sin concatenar rutas arbitrarias y verifica `config.league_id == league_id`. |
| D9 | **Contrato de errores:** instanciar `LeagueConfig(...)` directamente en Python lanza `pydantic.ValidationError` ante datos inválidos. Las funciones del loader (`load_league_config`, `load_all_league_configs`) son *fail-closed* y lanzan `UnknownLeagueError` (liga fuera de `LeagueId` o archivo `.yaml` inexistente) o `LeagueSchemaValidationError` (sintaxis YAML, multi-doc, anclas/alias, claves faltantes/extra, `ValidationError` encadenado con `__cause__`, desajuste nombre↔`league_id` o colisión entre ligas). |

## 6. Archivos YAML normativos (`configs/leagues/`)

### 6.1 `configs/leagues/nba.yaml`
```yaml
league_id: "nba"
regulation_minutes: 48
distribution: "student_t"
df: 8.0
max_sigma_spread: 14.5
max_sigma_total: 19.0
min_ev_pct: 2.0
max_drawdown_fraction: 0.15
stake_limits:
  kelly_fraction: 0.25
  max_stake_fraction: 0.02
  max_daily_exposure_fraction: 0.06
alt_line_min_prob: 0.70
alt_line_min_ev_pct: 2.5
rolling_games_short: 5
rolling_games_long: 15
min_games_played: 8
odds_api_sport_key: "basketball_nba"
stats_provider: "api_basketball"
stats_league_id: 12
cache_ttl_seconds: 900
```

### 6.2 `configs/leagues/euroleague.yaml`
```yaml
league_id: "euroleague"
regulation_minutes: 40
distribution: "student_t"
df: 7.0
max_sigma_spread: 12.5
max_sigma_total: 16.5
min_ev_pct: 2.5
max_drawdown_fraction: 0.15
stake_limits:
  kelly_fraction: 0.25
  max_stake_fraction: 0.02
  max_daily_exposure_fraction: 0.06
alt_line_min_prob: 0.72
alt_line_min_ev_pct: 3.0
rolling_games_short: 4
rolling_games_long: 12
min_games_played: 6
odds_api_sport_key: "basketball_euroleague"
stats_provider: "api_basketball"
stats_league_id: 120
cache_ttl_seconds: 1800
```

### 6.3 `configs/leagues/ncaab.yaml`
```yaml
league_id: "ncaab"
regulation_minutes: 40
distribution: "student_t"
df: 5.0
max_sigma_spread: 13.5
max_sigma_total: 18.0
min_ev_pct: 3.0
max_drawdown_fraction: 0.12
stake_limits:
  kelly_fraction: 0.20
  max_stake_fraction: 0.015
  max_daily_exposure_fraction: 0.06
alt_line_min_prob: null
alt_line_min_ev_pct: null
rolling_games_short: 5
rolling_games_long: 12
min_games_played: 6
odds_api_sport_key: "basketball_ncaab"
stats_provider: "api_basketball"
stats_league_id: 116
cache_ttl_seconds: 1200
```

## 7. Contratos Pydantic v2, excepciones e interfaz pública (`backend/leagues/`)

```python
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import BaseModel, Field, model_validator

from backend.core_math import (
    STRICT,
    DegreesOfFreedom,
    DistributionFamily,
    MarketType,
    StakeLimits,
)


class LeagueId(StrEnum):
    NBA = "nba"
    EUROLEAGUE = "euroleague"
    NCAAB = "ncaab"


class StatsProvider(StrEnum):
    API_BASKETBALL = "api_basketball"
    NBA_API = "nba_api"


EXPECTED_REGULATION_MINUTES: Mapping[LeagueId, int] = ...  # {NBA: 48, EUROLEAGUE: 40, NCAAB: 40} (MappingProxyType)


class LeagueConfig(BaseModel):
    model_config = STRICT

    league_id: LeagueId
    regulation_minutes: int
    distribution: DistributionFamily
    df: DegreesOfFreedom | None = None
    max_sigma_spread: float = Field(gt=0.0, le=50.0)
    max_sigma_total: float = Field(gt=0.0, le=50.0)
    min_ev_pct: float = Field(gt=0.0, le=100.0)
    max_drawdown_fraction: float = Field(gt=0.0, le=0.50)
    stake_limits: StakeLimits
    alt_line_min_prob: float | None = Field(default=None, gt=0.5, lt=1.0)
    alt_line_min_ev_pct: float | None = Field(default=None, gt=0.0, le=100.0)
    rolling_games_short: int = Field(ge=2, le=50)
    rolling_games_long: int = Field(ge=5, le=100)
    min_games_played: int = Field(ge=1, le=50)
    odds_api_sport_key: str = Field(
        min_length=3, max_length=64, pattern=r"^basketball_[a-z0-9_]+$"
    )
    stats_provider: StatsProvider
    stats_league_id: int = Field(gt=0, le=100_000)
    cache_ttl_seconds: int = Field(ge=60, le=86_400)

    def max_sigma_for_market(self, market: MarketType) -> float:
        """Devuelve max_sigma_spread para SPREAD y max_sigma_total para TOTAL."""
        ...

    @model_validator(mode="after")
    def _validate_league_invariants(self) -> Self:
        # 1. regulation_minutes == EXPECTED_REGULATION_MINUTES[self.league_id]
        # 2. STUDENT_T => df is not None; NORMAL => df is None
        # 3. (alt_line_min_prob is None) == (alt_line_min_ev_pct is None)
        # 4. rolling_games_short < rolling_games_long
        # 5. rolling_games_short <= min_games_played <= rolling_games_long
        ...
```

### 7.1 Excepciones
```python
class LeagueConfigError(Exception):
    """Excepción base para errores de configuración de liga."""


class UnknownLeagueError(LeagueConfigError):
    """Liga no soportada o archivo YAML de la liga inexistente."""


class LeagueSchemaValidationError(LeagueConfigError):
    """Archivo YAML inválido, inseguro, incompleto o que viola invariantes."""
```

### 7.2 Interfaz pública del loader (exportada desde `backend.leagues`)
```python
DEFAULT_LEAGUES_DIR: Path  # <repo_root>/configs/leagues

def load_league_config(
    league_id: LeagueId | str,
    configs_dir: Path | None = None,
) -> LeagueConfig: ...

def load_all_league_configs(
    configs_dir: Path | None = None,
) -> Mapping[LeagueId, LeagueConfig]: ...
```

## 8. Casos borde obligatorios (`tests/test_league_schemas.py`)

| # | Caso | Entrada / Mutación | Resultado exigido |
|---|---|---|---|
| E01 | `kelly_fraction > 0.25` | `stake_limits.kelly_fraction: 0.30` | `LeagueSchemaValidationError` (causa `ValidationError`) |
| E02 | `max_stake_fraction > 0.02` | `stake_limits.max_stake_fraction: 0.025` | `LeagueSchemaValidationError` |
| E03 | `max_daily_exposure_fraction > 0.06` | `stake_limits.max_daily_exposure_fraction: 0.08` | `LeagueSchemaValidationError` |
| E04 | `max_stake > max_daily` | `max_stake_fraction: 0.02`, `max_daily_exposure_fraction: 0.015` | `LeagueSchemaValidationError` |
| E05 | Minutos erróneos en NBA | `nba.yaml` con `regulation_minutes: 40` | `LeagueSchemaValidationError` |
| E06 | Minutos erróneos en Euroliga / NCAAB | `euroleague.yaml` o `ncaab.yaml` con `regulation_minutes: 48` | `LeagueSchemaValidationError` |
| E07 | Clave desconocida en raíz | `extra_field: 123` en YAML | `LeagueSchemaValidationError` (`extra="forbid"`) |
| E08 | Clave desconocida en `stake_limits` | `stake_limits.max_weekly: 0.10` | `LeagueSchemaValidationError` |
| E09 | Clave obligatoria ausente en raíz | Eliminar `min_ev_pct` o `cache_ttl_seconds` | `LeagueSchemaValidationError` |
| E10 | Subclave ausente en `stake_limits` | `stake_limits: {kelly_fraction: 0.25}` (faltan las otras 2) | `LeagueSchemaValidationError` |
| E11 | Liga desconocida o *path traversal* | `load_league_config("acb")`, `load_league_config("../nba")`, `load_league_config("")` | `UnknownLeagueError` |
| E12 | Archivo YAML faltante en directorio | `configs_dir` temporal sin `ncaab.yaml` | `UnknownLeagueError` |
| E13 | Desajuste archivo ↔ `league_id` | `nba.yaml` cuyo interior tiene `league_id: "euroleague"` y `40` min | `LeagueSchemaValidationError` |
| E14 | Coerción laxa de tipos | `regulation_minutes: "48"`, `regulation_minutes: 48.0`, `min_ev_pct: true`, `stats_league_id: "12"` | `LeagueSchemaValidationError` |
| E15 | `NaN` / `±Inf` en YAML | `min_ev_pct: .nan`, `max_sigma_spread: .inf` | `LeagueSchemaValidationError` |
| E16 | `distribution` vs `df` inválido | `student_t` con `df: null` o `df: 2.0`; `normal` con `df: 6.0` | `LeagueSchemaValidationError` |
| E17 | Filtro alternativo a medias | `alt_line_min_prob: 0.70` y `alt_line_min_ev_pct: null` (y viceversa) | `LeagueSchemaValidationError` |
| E18 | Filtro alternativo fuera de rango | `alt_line_min_prob: 0.50` o `1.0`; `alt_line_min_ev_pct: 0.0` | `LeagueSchemaValidationError` |
| E19 | Ventanas causales incoherentes | `rolling_games_short: 15, rolling_games_long: 10`; `min_games_played: 3` con `short: 5`; `min_games_played: 20` con `long: 15` | `LeagueSchemaValidationError` |
| E20 | `odds_api_sport_key` inválido | `"soccer_epl"`, `"NBA"`, `""` | `LeagueSchemaValidationError` |
| E21 | `stats_provider` o `stats_league_id` inválido | `stats_provider: "espn"`, `stats_league_id: 0` o `-5` | `LeagueSchemaValidationError` |
| E22 | `cache_ttl_seconds` o `max_drawdown_fraction` fuera de rango | `cache_ttl_seconds: 30` o `100000`; `max_drawdown_fraction: 0.0` o `0.60` | `LeagueSchemaValidationError` |
| E23 | Sintaxis YAML rota / vacío / raíz no-mapping | Archivo vacío, lista `[1, 2]`, escalar `"nba"`, YAML truncado `foo: [1,` | `LeagueSchemaValidationError` |
| E24 | Multi-documento YAML (`---`) | Dos documentos separados por `---` en un mismo archivo | `LeagueSchemaValidationError` |
| E25 | Anclas, alias, merge keys o claves no-string | `&base` / `*base` / `<<: *base` o clave booleana `true: 1` | `LeagueSchemaValidationError` |
| E26 | Colisión de identificadores externos entre ligas | Dos ligas en `load_all_league_configs` con mismo `odds_api_sport_key` o mismo `(stats_provider, stats_league_id)` | `LeagueSchemaValidationError` |

## 9. Casos verificables e invariantes obligatorios (`tests/test_league_schemas.py`)

1. **T01 — Carga real de `configs/leagues/nba.yaml`:** verifica todos los valores exactos de §6.1, `regulation_minutes == 48`, `max_sigma_for_market(MarketType.SPREAD) == 14.5`, `max_sigma_for_market(MarketType.TOTAL) == 19.0` e instancia `StakeLimits` de `backend.core_math`.
2. **T02 — Carga real de `configs/leagues/euroleague.yaml`:** verifica §6.2, `regulation_minutes == 40`, `odds_api_sport_key == "basketball_euroleague"`, `stats_league_id == 120`.
3. **T03 — Carga real de `configs/leagues/ncaab.yaml`:** verifica §6.3, `regulation_minutes == 40`, filtro alternativo desactivado (`None, None`), `stake_limits.kelly_fraction == 0.20`, `stake_limits.max_stake_fraction == 0.015`.
4. **T04 — `load_all_league_configs()` sobre los YAML reales:** devuelve exactamente las 3 ligas (`LeagueId.NBA`, `LeagueId.EUROLEAGUE`, `LeagueId.NCAAB`), con `odds_api_sport_key` y `(stats_provider, stats_league_id)` disjuntos, en un `Mapping` de solo lectura (`TypeError` al intentar `configs[LeagueId.NBA] = ...`).
5. **T05 — Compatibilidad con `NORMAL` (`df: null`) y `StatsProvider.NBA_API`:** carga en `tmp_path` un YAML válido de `nba` con `distribution: "normal"`, `df: null` y `stats_provider: "nba_api"`, y verifica `cfg.distribution is DistributionFamily.NORMAL`, `cfg.df is None` y `cfg.stats_provider is StatsProvider.NBA_API`.
6. **T06 — Integración directa con `backend.core_math.RiskGuards` y `stake_decision`:** construye `RiskGuards` usando `min_ev_pct`, `max_sigma_for_market(...)` y `max_drawdown_fraction` de `LeagueConfig` y pasa `cfg.stake_limits` a `StakeInput` sin adaptadores intermedios.
7. **T07 — Aislamiento e inmutabilidad:**
   - Asignar cualquier atributo de `LeagueConfig` o `cfg.stake_limits` lanza `ValidationError`.
   - Dos invocaciones sucesivas a `load_league_config(LeagueId.NBA)` producen objetos iguales (`==`) sin estado mutable compartido; ningún atributo del módulo `backend.leagues` contiene cachés mutables.
   - Los 3 archivos reales en `configs/leagues/*.yaml` pasan un escaneo que confirma cero anclas/alias YAML y cero referencias a otra liga.
8. **T08 — Higiene estática (`backend/leagues/**/*.py`):** escaneo AST + texto que falla si aparece algún import de `requests`, `httpx`, `aiohttp`, `urllib`, `socket`, `sqlite3`, `sqlalchemy`, `os`, `dotenv`, `datetime`, llamadas a `yaml.load(` / `UnsafeLoader` / `FullLoader`, o los tokens `TODO`, `FIXME`, `NotImplementedError`, `except:`, o una línea cuyo contenido sea solo `pass`.

## 10. Dependencias nuevas requeridas (a instalar en Plan/Tasks 02)

- En `pyproject.toml` → `[project.dependencies]`: `"pyyaml>=6.0,<7.0"`.
- En `pyproject.toml` → `[project.optional-dependencies].dev`: `"types-PyYAML>=6.0,<7.0"`.
- Sin overrides `ignore_missing_imports` para `yaml` en `[tool.mypy]`: `types-PyYAML` provee stubs completos bajo `mypy --strict`.

## 11. Criterios de aceptación (DoD de la Spec 02)
1. `pytest` (toda la suite: `tests/test_core_math.py` + `tests/test_league_schemas.py`) 100 % verde, sin warnings críticos y con red bloqueada.
2. `pytest --cov=backend/leagues --cov-branch --cov-report=term-missing --cov-fail-under=90` pasa con ≥ 90 % en líneas y ramas (y `backend/core_math` mantiene ≥ 95 %).
3. `mypy --strict backend/core_math backend/leagues` sin errores.
4. Existen y validan los 3 archivos reales `configs/leagues/nba.yaml`, `configs/leagues/euroleague.yaml` y `configs/leagues/ncaab.yaml`.
5. Implementados todos los casos borde `E01–E26` y los tests `T01–T08`.
6. Criterios de bloqueo: ver `specs/ROADMAP.md` § 02.

## 12. Decisiones ratificadas en aprobación (2026-12-21)
1. **Valores iniciales de §6 — Aprobados:** `nba.yaml`, `euroleague.yaml` y `ncaab.yaml` con `student_t` (`df` 8.0 / 7.0 / 5.0) y filtro `alt_line_*` desactivado en NCAAB.
2. **Riel prudencial `max_drawdown_fraction ∈ (0.0, 0.50]` — Aprobado.**
3. **Consistencia de ventanas causales `rolling_games_short <= min_games_played <= rolling_games_long` (D5) — Aprobada.**
4. **Ubicación del paquete en `backend/leagues/` — Aprobada:** `exceptions.py`, `schemas.py`, `loader.py`, `__init__.py`.
5. **Ajuste aprobado en `StatsProvider`:** incluye `API_BASKETBALL = "api_basketball"` y `NBA_API = "nba_api"` para soportar ambos proveedores en Spec 03 sin reabrir Spec 02.
