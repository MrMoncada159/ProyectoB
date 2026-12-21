"""Domain exceptions for odds ingestion, normalization, matching, and snapshots."""

from backend.adapters.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    DataLeakageError,
    ExternalAPIError,
    FixtureLoadError,
    InvalidAsOfUtcError,
    LeagueIsolationError,
    SecretConfigurationError,
)


class OddsError(Exception):
    """Base exception for the odds client and snapshot package."""


class OddsValidationError(OddsError):
    """Raised when normalized odds data or domain invariants are violated."""


__all__ = [
    "AdapterValidationError",
    "DailyHardCapExceededError",
    "DataLeakageError",
    "ExternalAPIError",
    "FixtureLoadError",
    "InvalidAsOfUtcError",
    "LeagueIsolationError",
    "OddsError",
    "OddsValidationError",
    "SecretConfigurationError",
]
