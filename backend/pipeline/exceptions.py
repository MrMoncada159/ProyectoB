"""Domain exceptions for Spec 08 live ingestion, persistence, and CLI pipeline."""

from backend.adapters.exceptions import (
    DataLeakageError,
    InvalidAsOfUtcError,
    LeagueIsolationError,
)
from backend.modeling.exceptions import (
    ModelConfigMismatchError,
    WalkForwardInsufficientDataError,
)
from backend.services.exceptions import ModelUnavailableError


class PipelineError(Exception):
    """Base exception for live pipeline ingestion, persistence, and CLI failures."""


class ModelQualityGateError(PipelineError):
    """Raised when walk-forward evaluation does not beat baseline without override."""


class CacheEntryNotFoundError(PipelineError):
    """Raised when --from-cache-only is requested and the SQLite cache entry is absent."""


class LiveModeRequiredError(PipelineError):
    """Raised when network ingestion is attempted while MOCK_MODE=true."""


class CanonicalTeamNotFoundError(PipelineError):
    """Raised when an NBA team identifier is outside the 30 official franchises."""


__all__ = [
    "CacheEntryNotFoundError",
    "CanonicalTeamNotFoundError",
    "DataLeakageError",
    "InvalidAsOfUtcError",
    "LeagueIsolationError",
    "LiveModeRequiredError",
    "ModelConfigMismatchError",
    "ModelQualityGateError",
    "ModelUnavailableError",
    "PipelineError",
    "WalkForwardInsufficientDataError",
]
