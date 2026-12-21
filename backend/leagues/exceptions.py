"""Domain exceptions for league configuration loading and validation."""


class LeagueConfigError(Exception):
    """Base exception for league configuration errors."""


class UnknownLeagueError(LeagueConfigError):
    """Raised when a league identifier is unsupported or its YAML file is missing."""


class LeagueSchemaValidationError(LeagueConfigError):
    """Raised when a league YAML file is invalid, unsafe, incomplete, or violates invariants."""
