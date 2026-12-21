"""Domain exceptions for Gemini qualitative auditing and invocation guards."""

from backend.adapters.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    ExternalAPIError,
    FixtureLoadError,
    InvalidAsOfUtcError,
    LeagueIsolationError,
    SecretConfigurationError,
)


class GeminiError(Exception):
    """Base exception for the Gemini qualitative context package."""


class GeminiValidationError(GeminiError):
    """Raised when a Gemini REST response violates envelope or schema invariants."""


class GeminiInvocationBlockedError(GeminiError):
    """Raised when attempting to audit a math-rejected game without manual override."""


__all__ = [
    "AdapterValidationError",
    "DailyHardCapExceededError",
    "ExternalAPIError",
    "FixtureLoadError",
    "GeminiError",
    "GeminiInvocationBlockedError",
    "GeminiValidationError",
    "InvalidAsOfUtcError",
    "LeagueIsolationError",
    "SecretConfigurationError",
]
