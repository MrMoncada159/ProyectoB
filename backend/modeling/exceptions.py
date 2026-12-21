"""Domain exceptions for causal feature engineering, projection models, and backtesting."""

from backend.adapters.exceptions import (
    DataLeakageError,
    InvalidAsOfUtcError,
    LeagueIsolationError,
)


class ModelingError(Exception):
    """Base exception for all modeling, metric, and projection failures."""


class FeatureComputationError(ModelingError):
    """Raised when team-game ratios or possessions cannot be computed validly."""


class ModelFitError(ModelingError):
    """Raised when ridge estimation or MLE optimization fails to converge or validate."""


class DegenerateSigmaError(ModelingError):
    """Raised when residual scale is degenerate or predicted sigma leaves [1.0, 50.0]."""


class IncompleteProjectionError(ModelingError):
    """Raised when an incomplete ProjectionResult is converted into market probabilities."""


class ModelConfigMismatchError(ModelingError):
    """Raised when model distribution parameters differ from the target LeagueConfig."""


class WalkForwardInsufficientDataError(ModelingError):
    """Raised when eligible games cannot fill the minimum train and test blocks."""


__all__ = [
    "DataLeakageError",
    "DegenerateSigmaError",
    "FeatureComputationError",
    "IncompleteProjectionError",
    "InvalidAsOfUtcError",
    "LeagueIsolationError",
    "ModelConfigMismatchError",
    "ModelFitError",
    "ModelingError",
    "WalkForwardInsufficientDataError",
]
