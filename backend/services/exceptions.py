"""Domain exceptions for paper trading, settlement, immutability, and orchestration."""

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
from backend.gemini.exceptions import GeminiInvocationBlockedError


class PaperTradingError(Exception):
    """Base exception for paper trading orchestration and ledger operations."""


class SignalNotFoundError(PaperTradingError):
    """Raised when a requested paper trading signal does not exist in a league."""


class SignalAlreadySettledError(PaperTradingError):
    """Raised when attempting to settle an already settled paper trading signal."""


class SignalImmutabilityError(PaperTradingError):
    """Raised when attempting to mutate or delete an immutable snapshot record."""


class ModelUnavailableError(PaperTradingError):
    """Raised when no fitted projection model is available for a requested league."""


class InvalidSettlementError(PaperTradingError):
    """Raised when settlement inputs violate basketball or causal invariants."""


__all__ = [
    "AdapterValidationError",
    "DailyHardCapExceededError",
    "DataLeakageError",
    "ExternalAPIError",
    "FixtureLoadError",
    "GeminiInvocationBlockedError",
    "InvalidAsOfUtcError",
    "InvalidSettlementError",
    "LeagueIsolationError",
    "ModelUnavailableError",
    "PaperTradingError",
    "SecretConfigurationError",
    "SignalAlreadySettledError",
    "SignalImmutabilityError",
    "SignalNotFoundError",
]
