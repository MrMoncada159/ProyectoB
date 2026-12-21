"""Isolated per-league schemas and fail-closed YAML configuration loader."""

from backend.leagues.exceptions import (
    LeagueConfigError,
    LeagueSchemaValidationError,
    UnknownLeagueError,
)
from backend.leagues.loader import (
    DEFAULT_LEAGUES_DIR,
    load_all_league_configs,
    load_league_config,
)
from backend.leagues.schemas import (
    EXPECTED_REGULATION_MINUTES,
    LeagueConfig,
    LeagueId,
    StatsProvider,
)

__all__ = [
    "DEFAULT_LEAGUES_DIR",
    "EXPECTED_REGULATION_MINUTES",
    "LeagueConfig",
    "LeagueConfigError",
    "LeagueId",
    "LeagueSchemaValidationError",
    "StatsProvider",
    "UnknownLeagueError",
    "load_all_league_configs",
    "load_league_config",
]
