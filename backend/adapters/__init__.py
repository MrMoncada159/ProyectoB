"""Shared resilience infrastructure, statistics adapters, and temporal repository."""

from backend.adapters.clock import (
    UTC_ISO_FORMAT,
    format_utc_iso,
    parse_upstream_utc,
    parse_utc_iso,
    utc_now,
    validate_as_of_utc,
)
from backend.adapters.env_settings import (
    DEFAULT_DB_PATH,
    DEFAULT_ENV_FILE,
    EnvSettings,
    ExternalProvider,
    load_env_settings,
)
from backend.adapters.exceptions import (
    AdapterError,
    AdapterValidationError,
    DailyHardCapExceededError,
    DataLeakageError,
    ExternalAPIError,
    FixtureLoadError,
    InvalidAsOfUtcError,
    LeagueIsolationError,
    SecretConfigurationError,
    TemporalGuardError,
    UnsupportedProviderForLeagueError,
)
from backend.adapters.http_client import (
    HttpClientConfig,
    RawHttpResult,
    ResilientHttpClient,
)
from backend.adapters.redaction import SecretRedactingFilter, SecretRedactor
from backend.adapters.sqlite_store import (
    CachedResponse,
    SQLiteCacheStore,
    connect_sqlite,
)
from backend.adapters.stats_api_basketball import (
    API_BASKETBALL_BASE_URL,
    ApiBasketballStatsAdapter,
)
from backend.adapters.stats_contracts import (
    AdapterResult,
    AdapterWarning,
    GameRecord,
    GameStatus,
    StatsAdapter,
    TeamBoxScoreRecord,
    UtcDatetime,
    WarningCode,
)
from backend.adapters.stats_mock import (
    DEFAULT_STATS_FIXTURES_DIR,
    MockStatsAdapter,
    build_stats_adapter,
)
from backend.adapters.stats_nba_api import NBA_API_BASE_URL, NbaStatsHttpAdapter
from backend.adapters.stats_repository import StatsHistoryRepository

__all__ = [
    "API_BASKETBALL_BASE_URL",
    "AdapterError",
    "AdapterResult",
    "AdapterValidationError",
    "AdapterWarning",
    "ApiBasketballStatsAdapter",
    "CachedResponse",
    "DEFAULT_DB_PATH",
    "DEFAULT_ENV_FILE",
    "DEFAULT_STATS_FIXTURES_DIR",
    "DailyHardCapExceededError",
    "DataLeakageError",
    "EnvSettings",
    "ExternalAPIError",
    "ExternalProvider",
    "FixtureLoadError",
    "GameRecord",
    "GameStatus",
    "HttpClientConfig",
    "InvalidAsOfUtcError",
    "LeagueIsolationError",
    "MockStatsAdapter",
    "NBA_API_BASE_URL",
    "NbaStatsHttpAdapter",
    "RawHttpResult",
    "ResilientHttpClient",
    "SQLiteCacheStore",
    "SecretConfigurationError",
    "SecretRedactingFilter",
    "SecretRedactor",
    "StatsAdapter",
    "StatsHistoryRepository",
    "TeamBoxScoreRecord",
    "TemporalGuardError",
    "UTC_ISO_FORMAT",
    "UnsupportedProviderForLeagueError",
    "UtcDatetime",
    "WarningCode",
    "build_stats_adapter",
    "connect_sqlite",
    "format_utc_iso",
    "load_env_settings",
    "parse_upstream_utc",
    "parse_utc_iso",
    "utc_now",
    "validate_as_of_utc",
]
