"""Sanitized exception-to-HTTP handlers preventing secret leaks and server crashes."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from backend.adapters.redaction import SecretRedactor
from backend.services.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    DataLeakageError,
    ExternalAPIError,
    FixtureLoadError,
    GeminiInvocationBlockedError,
    InvalidAsOfUtcError,
    InvalidSettlementError,
    LeagueIsolationError,
    ModelUnavailableError,
    SecretConfigurationError,
    SignalAlreadySettledError,
    SignalImmutabilityError,
    SignalNotFoundError,
)

_MAX_ERROR_MSG_LEN = 500


def _error_response(
    *,
    status_code: int,
    error_code: str,
    message: str,
    redactor: SecretRedactor,
) -> JSONResponse:
    safe_msg = redactor.sanitize(message)[:_MAX_ERROR_MSG_LEN]
    return JSONResponse(
        status_code=status_code,
        content={"error_code": error_code, "message": safe_msg},
    )


def register_error_handlers(app: FastAPI, redactor: SecretRedactor) -> None:
    """Install sanitized global exception handlers on a FastAPI instance."""
    mapping: tuple[tuple[type[Exception], int, str], ...] = (
        (SignalNotFoundError, 404, "not_found"),
        (SignalAlreadySettledError, 409, "already_settled"),
        (SignalImmutabilityError, 409, "immutable_snapshot"),
        (GeminiInvocationBlockedError, 409, "gemini_invocation_blocked"),
        (DataLeakageError, 422, "data_leakage_blocked"),
        (InvalidAsOfUtcError, 422, "invalid_as_of_utc"),
        (LeagueIsolationError, 422, "league_isolation_error"),
        (InvalidSettlementError, 422, "invalid_settlement"),
        (AdapterValidationError, 422, "adapter_validation_error"),
        (ValidationError, 422, "validation_error"),
        (DailyHardCapExceededError, 429, "daily_hard_cap_reached"),
        (ExternalAPIError, 502, "upstream_api_error"),
        (ModelUnavailableError, 503, "model_unavailable"),
        (SecretConfigurationError, 503, "secret_configuration_error"),
        (FixtureLoadError, 503, "fixture_load_error"),
    )

    for exc_type, status_code, error_code in mapping:

        def _make_handler(
            sc: int, code: str
        ) -> object:
            async def _handler(_request: Request, exc: Exception) -> JSONResponse:
                return _error_response(
                    status_code=sc,
                    error_code=code,
                    message=str(exc),
                    redactor=redactor,
                )

            return _handler

        app.add_exception_handler(exc_type, _make_handler(status_code, error_code))  # type: ignore[arg-type]

    async def _req_validation_handler(
        _request: Request,
        exc: Exception,
    ) -> JSONResponse:
        if isinstance(exc, RequestValidationError):
            detail = "; ".join(
                f"{'.'.join(str(part) for part in err.get('loc', ()))}: {err.get('msg', 'invalid')}"
                for err in exc.errors()
            )
        else:
            detail = str(exc)
        return _error_response(
            status_code=422,
            error_code="request_validation_error",
            message=detail or "Invalid request payload",
            redactor=redactor,
        )

    async def _unexpected_handler(
        _request: Request,
        _exc: Exception,
    ) -> JSONResponse:
        return _error_response(
            status_code=500,
            error_code="internal_server_error",
            message="Internal server error",
            redactor=redactor,
        )

    app.add_exception_handler(RequestValidationError, _req_validation_handler)
    app.add_exception_handler(Exception, _unexpected_handler)


__all__ = ["register_error_handlers"]
