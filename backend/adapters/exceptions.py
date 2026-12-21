"""Domain exceptions for adapters, resilience infrastructure, and temporal guards."""


class AdapterError(Exception):
    """Base exception for all adapter and repository errors."""


class TemporalGuardError(AdapterError):
    """Base exception for temporal boundary violations."""


class InvalidAsOfUtcError(TemporalGuardError):
    """Raised when as_of_utc or a canonical UTC timestamp is naive or non-UTC."""


class DataLeakageError(TemporalGuardError):
    """Raised when a query attempts to read records with timestamp >= as_of_utc."""


class LeagueIsolationError(AdapterError):
    """Raised when records from one league are mixed with another league."""


class SecretConfigurationError(AdapterError):
    """Raised when a required API key is missing or empty with MOCK_MODE=false."""


class DailyHardCapExceededError(AdapterError):
    """Raised when the daily UTC API cap is reached and no cached response exists."""


class ExternalAPIError(AdapterError):
    """Raised on sanitized HTTP, transport, timeout, or upstream status failures."""


class AdapterValidationError(AdapterError):
    """Raised when configuration, payloads, or invariants fail closed."""


class UnsupportedProviderForLeagueError(AdapterError):
    """Raised when a stats provider does not support the requested league."""


class FixtureLoadError(AdapterError):
    """Raised when deterministic mock fixture files are missing or malformed."""
