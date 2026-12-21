"""Secret redaction utilities for URLs, headers, exceptions, SQLite, and logs."""

from collections.abc import Iterable
import logging
import re

_REDACTED = "[REDACTED]"

_QUERY_SECRET_RE = re.compile(
    r"(?i)(api[_-]?key|key|token|secret|password)=([^&\s'\"<>]+)"
)
_HEADER_SECRET_RE = re.compile(
    r"(?i)(x-apisports-key|x-goog-api-key|authorization)(\s*[:=]\s*)([^\r\n,;]+)"
)


class SecretRedactor:
    """Sanitize sensitive API keys and credentials out of arbitrary text."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        cleaned = {secret.strip() for secret in secrets if secret and secret.strip()}
        self._secrets: tuple[str, ...] = tuple(sorted(cleaned, key=len, reverse=True))

    def sanitize(self, text: str) -> str:
        """Replace literal secrets, sensitive query parameters, and auth headers."""
        sanitized = text
        for secret in self._secrets:
            sanitized = sanitized.replace(secret, _REDACTED)
        sanitized = _QUERY_SECRET_RE.sub(rf"\1={_REDACTED}", sanitized)
        sanitized = _HEADER_SECRET_RE.sub(rf"\1\2{_REDACTED}", sanitized)
        return sanitized


class SecretRedactingFilter(logging.Filter):
    """Logging filter that rewrites formatted messages with all secrets redacted."""

    def __init__(self, redactor: SecretRedactor) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        """Sanitize record message and drop raw format args to prevent downstream leaks."""
        record.msg = self._redactor.sanitize(record.getMessage())
        record.args = ()
        return True
