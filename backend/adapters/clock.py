"""Canonical UTC timestamp validation and fixed-width ISO-8601 serialization."""

from datetime import datetime, timedelta, timezone

from backend.adapters.exceptions import InvalidAsOfUtcError

UTC_ISO_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def validate_as_of_utc(value: datetime) -> datetime:
    """Require a strict tz-aware UTC datetime (rejecting naive, non-UTC, and non-datetime)."""
    if not isinstance(value, datetime):
        raise InvalidAsOfUtcError(
            f"as_of_utc must be a datetime instance, got {type(value).__name__}"
        )
    if value.tzinfo is None:
        raise InvalidAsOfUtcError("as_of_utc must be timezone-aware UTC (got naive datetime)")
    offset = value.utcoffset()
    if offset != timedelta(0):
        raise InvalidAsOfUtcError(
            f"as_of_utc must have UTC offset +00:00, got {offset!r}"
        )
    return value.astimezone(timezone.utc)


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def format_utc_iso(value: datetime) -> str:
    """Format a UTC datetime as fixed-width 27-char ISO-8601 for SQLite ordering."""
    normalized = validate_as_of_utc(value)
    return normalized.strftime(UTC_ISO_FORMAT)


def parse_utc_iso(raw: str) -> datetime:
    """Parse a strict UTC ISO-8601 timestamp string into a UTC datetime."""
    if not isinstance(raw, str) or not raw:
        raise InvalidAsOfUtcError("UTC timestamp string must be non-empty")
    normalized_raw = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(normalized_raw)
    except ValueError as exc:
        raise InvalidAsOfUtcError(f"Malformed ISO-8601 UTC timestamp: {raw!r}") from exc
    return validate_as_of_utc(parsed)


def parse_upstream_utc(raw: str) -> datetime:
    """Parse a timezone-aware upstream ISO-8601 string and convert it to UTC."""
    if not isinstance(raw, str) or not raw:
        raise InvalidAsOfUtcError("Upstream timestamp string must be non-empty")
    normalized_raw = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(normalized_raw)
    except ValueError as exc:
        raise InvalidAsOfUtcError(f"Malformed upstream timestamp: {raw!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise InvalidAsOfUtcError(
            f"Upstream timestamp must include timezone offset: {raw!r}"
        )
    return parsed.astimezone(timezone.utc)
