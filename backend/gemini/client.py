"""Live REST v1beta Gemini client enforcing hard caps, redaction, and fail-safe verdicts."""

from collections.abc import Callable
from datetime import datetime
import logging

from pydantic import SecretStr

from backend.adapters.clock import utc_now, validate_as_of_utc
from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import (
    DailyHardCapExceededError,
    ExternalAPIError,
    LeagueIsolationError,
    SecretConfigurationError,
)
from backend.adapters.http_client import RawHttpResult, ResilientHttpClient
from backend.adapters.redaction import SecretRedactingFilter, SecretRedactor
from backend.gemini.contracts import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_SCHEMA_VERSION,
    GeminiAuditRequest,
    GeminiAuditResult,
    GeminiWarning,
    GeminiWarningCode,
    SignalVerdict,
)
from backend.gemini.exceptions import (
    GeminiInvocationBlockedError,
    GeminiValidationError,
)
from backend.gemini.schema import (
    build_cache_identity,
    build_generate_content_payload,
    parse_generate_content_response,
    validate_model_name,
)
from backend.gemini.verdict import resolve_signal_verdict
from backend.leagues import LeagueConfig

_GEMINI_LOGGER_NAME = "backend.gemini"
_LOGGER = logging.getLogger(_GEMINI_LOGGER_NAME)
_MAX_WARNING_LEN = 500


def _install_gemini_logger_filter(redactor: SecretRedactor) -> None:
    target = logging.getLogger(_GEMINI_LOGGER_NAME)
    target.filters = [
        existing
        for existing in target.filters
        if not isinstance(existing, SecretRedactingFilter)
    ]
    target.addFilter(SecretRedactingFilter(redactor))


def _sanitize_warning(
    code: GeminiWarningCode,
    message: str,
    redactor: SecretRedactor,
    provider: ExternalProvider = ExternalProvider.GEMINI_API,
) -> GeminiWarning:
    safe_msg = redactor.sanitize(message)[:_MAX_WARNING_LEN]
    if not safe_msg:
        safe_msg = code.value
    return GeminiWarning(code=code, provider=provider, message=safe_msg)


def _convert_http_warnings(
    raw_result: RawHttpResult,
    redactor: SecretRedactor,
) -> list[GeminiWarning]:
    converted: list[GeminiWarning] = []
    for raw_code, message in raw_result.warning_items:
        if raw_code == GeminiWarningCode.DAILY_HARD_CAP_REACHED.value:
            code = GeminiWarningCode.DAILY_HARD_CAP_REACHED
        elif raw_code == GeminiWarningCode.STALE_CACHE_FALLBACK.value:
            code = GeminiWarningCode.STALE_CACHE_FALLBACK
        else:
            code = GeminiWarningCode.UPSTREAM_API_FAILURE
        converted.append(
            _sanitize_warning(code, message, redactor, provider=raw_result.provider)
        )
    return converted


def _enforce_invocation_guards(
    league_config: LeagueConfig,
    request: GeminiAuditRequest,
) -> None:
    if request.league_id is not league_config.league_id:
        raise LeagueIsolationError(
            f"Audit request league {request.league_id.value} does not match "
            f"LeagueConfig {league_config.league_id.value}"
        )
    validate_as_of_utc(request.as_of_utc)
    validate_as_of_utc(request.tipoff_utc)
    if not request.math_passed and not request.manual_override:
        raise GeminiInvocationBlockedError(
            f"Gemini invocation blocked for {request.league_id.value}/{request.game_id}: "
            "math_passed=False requires explicit manual_override=True"
        )


def _build_fail_safe_result(
    *,
    request: GeminiAuditRequest,
    model_name: str,
    fetched_at_utc: datetime,
    from_cache: bool,
    is_stale: bool,
    hard_cap_blocked: bool,
    warnings: tuple[GeminiWarning, ...],
) -> GeminiAuditResult:
    verdict = resolve_signal_verdict(math_passed=request.math_passed, audit_result=None)
    return GeminiAuditResult(
        league_id=request.league_id,
        game_id=request.game_id,
        model_name=model_name,
        schema_version=GEMINI_SCHEMA_VERSION,
        provider=ExternalProvider.GEMINI_API,
        report=None,
        gemini_json=None,
        audit_succeeded=False,
        verdict=verdict,
        from_cache=from_cache,
        is_stale=is_stale,
        hard_cap_blocked=hard_cap_blocked,
        fetched_at_utc=fetched_at_utc,
        warnings=warnings,
    )


class GeminiRestClient:
    """REST v1beta Gemini qualitative auditor over ResilientHttpClient.post_json."""

    def __init__(
        self,
        *,
        http_client: ResilientHttpClient,
        api_key: SecretStr,
        model: str = DEFAULT_GEMINI_MODEL,
        redactor: SecretRedactor | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        raw_secret = api_key.get_secret_value().strip()
        if not raw_secret:
            raise SecretConfigurationError(
                "GEMINI_API_KEY must be non-empty for GeminiRestClient"
            )
        self._model = validate_model_name(model)
        self._http_client = http_client
        self._api_key = api_key
        self._redactor = (
            SecretRedactor((raw_secret,)) if redactor is None else redactor
        )
        self._clock_fn = clock_fn
        _install_gemini_logger_filter(self._redactor)

    @property
    def model(self) -> str:
        """Return validated Gemini model identifier."""
        return self._model

    def audit_context(
        self,
        *,
        league_config: LeagueConfig,
        request: GeminiAuditRequest,
    ) -> GeminiAuditResult:
        """Execute a strictly qualitative audit and return a fail-safe GeminiAuditResult."""
        _enforce_invocation_guards(league_config, request)
        endpoint = f"/v1beta/models/{self._model}:generateContent"
        cache_identity = build_cache_identity(request, model=self._model)
        payload = build_generate_content_payload(request)
        headers = {
            "x-goog-api-key": self._api_key.get_secret_value(),
            "Content-Type": "application/json",
        }

        try:
            raw_result = self._http_client.post_json(
                endpoint=endpoint,
                json_body=payload,
                headers=headers,
                cache_identity=cache_identity,
                ttl_seconds=league_config.cache_ttl_seconds,
            )
        except DailyHardCapExceededError as exc:
            now_utc = validate_as_of_utc(self._clock_fn())
            warning = _sanitize_warning(
                GeminiWarningCode.DAILY_HARD_CAP_REACHED,
                str(exc),
                self._redactor,
            )
            _LOGGER.warning("%s", warning.message)
            return _build_fail_safe_result(
                request=request,
                model_name=self._model,
                fetched_at_utc=now_utc,
                from_cache=False,
                is_stale=False,
                hard_cap_blocked=True,
                warnings=(warning,),
            )
        except ExternalAPIError as exc:
            now_utc = validate_as_of_utc(self._clock_fn())
            warning = _sanitize_warning(
                GeminiWarningCode.UPSTREAM_API_FAILURE,
                str(exc),
                self._redactor,
            )
            _LOGGER.warning("%s", warning.message)
            return _build_fail_safe_result(
                request=request,
                model_name=self._model,
                fetched_at_utc=now_utc,
                from_cache=False,
                is_stale=False,
                hard_cap_blocked=False,
                warnings=(warning,),
            )

        warnings = _convert_http_warnings(raw_result, self._redactor)
        try:
            report, gemini_json = parse_generate_content_response(
                raw_result.payload_json
            )
        except GeminiValidationError as exc:
            schema_warning = _sanitize_warning(
                GeminiWarningCode.INVALID_RESPONSE_SCHEMA,
                str(exc),
                self._redactor,
            )
            _LOGGER.warning("%s", schema_warning.message)
            warnings.append(schema_warning)
            return _build_fail_safe_result(
                request=request,
                model_name=self._model,
                fetched_at_utc=raw_result.fetched_at_utc,
                from_cache=raw_result.from_cache,
                is_stale=raw_result.is_stale,
                hard_cap_blocked=raw_result.hard_cap_blocked,
                warnings=tuple(warnings),
            )

        provisional = GeminiAuditResult(
            league_id=request.league_id,
            game_id=request.game_id,
            model_name=self._model,
            schema_version=GEMINI_SCHEMA_VERSION,
            provider=ExternalProvider.GEMINI_API,
            report=report,
            gemini_json=gemini_json,
            audit_succeeded=True,
            verdict=SignalVerdict.REVISION_MANUAL,
            from_cache=raw_result.from_cache,
            is_stale=raw_result.is_stale,
            hard_cap_blocked=raw_result.hard_cap_blocked,
            fetched_at_utc=raw_result.fetched_at_utc,
            warnings=tuple(warnings),
        )
        resolved = resolve_signal_verdict(
            math_passed=request.math_passed,
            audit_result=provisional,
        )
        return provisional.model_copy(update={"verdict": resolved})


__all__ = ["GeminiRestClient"]
