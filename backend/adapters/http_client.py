"""Resilient HTTP client with read-through SQLite cache, hard caps, and secret redaction."""

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
import json
import logging
import re
import time
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from backend.adapters.clock import utc_now, validate_as_of_utc
from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    ExternalAPIError,
)
from backend.adapters.redaction import SecretRedactingFilter, SecretRedactor
from backend.adapters.sqlite_store import CachedResponse, SQLiteCacheStore
from backend.core_math import STRICT

_LOGGER = logging.getLogger("backend.adapters.http_client")
_SENSITIVE_PARAM_RE = re.compile(r"(?i)^(api[_-]?key|key|token|secret|password)$")
_FILTERED_LOGGERS: tuple[str, ...] = ("backend.adapters", "httpx", "httpcore")


class HttpClientConfig(BaseModel):
    """Hard operational bounds for outbound HTTP calls (Constitution §4)."""

    model_config = STRICT

    timeout_seconds: float = Field(default=10.0, gt=0.0, le=10.0)
    max_retries: int = Field(default=2, ge=0, le=2)
    base_backoff_seconds: float = Field(default=0.5, ge=0.0, le=5.0)


class RawHttpResult(BaseModel):
    """Validated JSON HTTP result with cache, staleness, and hard-cap metadata."""

    model_config = STRICT

    payload_json: str
    provider: ExternalProvider
    from_cache: bool
    is_stale: bool
    hard_cap_blocked: bool
    fetched_at_utc: datetime
    warning_items: tuple[tuple[str, str], ...] = ()


def _install_redacting_filter(redactor: SecretRedactor) -> None:
    for logger_name in _FILTERED_LOGGERS:
        target = logging.getLogger(logger_name)
        target.filters = [
            existing
            for existing in target.filters
            if not isinstance(existing, SecretRedactingFilter)
        ]
        target.addFilter(SecretRedactingFilter(redactor))


def _sanitize_params(
    params: Mapping[str, str | int], redactor: SecretRedactor
) -> dict[str, str | int]:
    cleaned: dict[str, str | int] = {}
    for key, value in params.items():
        if _SENSITIVE_PARAM_RE.match(key):
            continue
        cleaned[key] = redactor.sanitize(value) if isinstance(value, str) else value
    return cleaned


class ResilientHttpClient:
    """Reusable HTTP JSON client shared by stats, odds, and qualitative adapters."""

    def __init__(
        self,
        *,
        provider: ExternalProvider,
        base_url: str,
        cache_store: SQLiteCacheStore,
        daily_limit: int,
        config: HttpClientConfig | None = None,
        redactor: SecretRedactor | None = None,
        transport: httpx.BaseTransport | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._provider = provider
        self._base_url = base_url
        self._cache_store = cache_store
        self._daily_limit = daily_limit
        self._config = HttpClientConfig() if config is None else config
        self._redactor = SecretRedactor() if redactor is None else redactor
        self._transport = transport
        self._clock_fn = clock_fn
        self._sleep_fn = sleep_fn
        _install_redacting_filter(self._redactor)

    def _stale_fallback(
        self,
        cached: CachedResponse,
        *,
        hard_cap_blocked: bool,
        warning_code: str,
        message: str,
    ) -> RawHttpResult:
        safe_msg = self._redactor.sanitize(message)
        _LOGGER.warning("%s", safe_msg)
        return RawHttpResult(
            payload_json=cached.payload_json,
            provider=self._provider,
            from_cache=True,
            is_stale=True,
            hard_cap_blocked=hard_cap_blocked,
            fetched_at_utc=cached.fetched_at_utc,
            warning_items=((warning_code, safe_msg),),
        )

    def get_json(
        self,
        *,
        endpoint: str,
        params: Mapping[str, str | int] | None = None,
        headers: Mapping[str, str] | None = None,
        ttl_seconds: int,
    ) -> RawHttpResult:
        """Perform a cached, budget-enforced, retried HTTP GET expecting a JSON body."""
        raw_params: Mapping[str, str | int] = {} if params is None else params
        return self._request_json(
            method="GET",
            endpoint=endpoint,
            params=raw_params,
            headers=headers,
            json_body=None,
            cache_identity=raw_params,
            ttl_seconds=ttl_seconds,
        )

    def post_json(
        self,
        *,
        endpoint: str,
        json_body: Mapping[str, object],
        headers: Mapping[str, str] | None = None,
        cache_identity: Mapping[str, str | int],
        ttl_seconds: int,
    ) -> RawHttpResult:
        """Perform a cached, budget-enforced, retried HTTP POST expecting a JSON body."""
        post_identity: dict[str, str | int] = {
            **dict(cache_identity),
            "http_method": "POST",
        }
        return self._request_json(
            method="POST",
            endpoint=endpoint,
            params=None,
            headers=headers,
            json_body=json_body,
            cache_identity=post_identity,
            ttl_seconds=ttl_seconds,
        )

    def _request_json(
        self,
        *,
        method: Literal["GET", "POST"],
        endpoint: str,
        params: Mapping[str, str | int] | None,
        headers: Mapping[str, str] | None,
        json_body: Mapping[str, object] | None,
        cache_identity: Mapping[str, str | int],
        ttl_seconds: int,
    ) -> RawHttpResult:
        if ttl_seconds <= 0:
            raise AdapterValidationError(f"ttl_seconds must be > 0, got {ttl_seconds}")

        raw_params: Mapping[str, str | int] = {} if params is None else params
        request_headers: Mapping[str, str] = {} if headers is None else headers
        sanitized_endpoint = self._redactor.sanitize(endpoint)
        sanitized_identity = _sanitize_params(cache_identity, self._redactor)

        cache_key, params_canonical = self._cache_store.build_cache_key(
            provider=self._provider,
            sanitized_endpoint=sanitized_endpoint,
            sanitized_params=sanitized_identity,
        )

        now = validate_as_of_utc(self._clock_fn())
        cached = self._cache_store.get_cached(cache_key)
        if cached is not None and now < cached.fetched_at_utc + timedelta(
            seconds=cached.ttl_seconds
        ):
            return RawHttpResult(
                payload_json=cached.payload_json,
                provider=self._provider,
                from_cache=True,
                is_stale=False,
                hard_cap_blocked=False,
                fetched_at_utc=cached.fetched_at_utc,
            )

        last_error = f"{self._provider.value} request to {sanitized_endpoint} failed"
        with httpx.Client(
            base_url=self._base_url,
            timeout=self._config.timeout_seconds,
            transport=self._transport,
        ) as client:
            for attempt in range(self._config.max_retries + 1):
                now_attempt = validate_as_of_utc(self._clock_fn())
                usage_id = self._cache_store.reserve_api_call(
                    provider=self._provider,
                    sanitized_endpoint=sanitized_endpoint,
                    now_utc=now_attempt,
                    daily_limit=self._daily_limit,
                )
                if usage_id is None:
                    cap_msg = (
                        f"Daily hard cap ({self._daily_limit}) reached for "
                        f"{self._provider.value}; outbound call blocked"
                    )
                    if cached is not None:
                        return self._stale_fallback(
                            cached,
                            hard_cap_blocked=True,
                            warning_code="daily_hard_cap_reached",
                            message=cap_msg,
                        )
                    raise DailyHardCapExceededError(self._redactor.sanitize(cap_msg))

                retryable = False
                try:
                    if method == "GET":
                        response = client.get(
                            endpoint,
                            params=dict(raw_params),
                            headers=dict(request_headers),
                        )
                    else:
                        response = client.post(
                            endpoint,
                            json=dict(json_body) if json_body is not None else {},
                            headers=dict(request_headers),
                        )
                except httpx.TimeoutException as exc:
                    self._cache_store.finalize_api_call(
                        usage_id=usage_id,
                        http_status=None,
                        outcome="TIMEOUT",
                    )
                    last_error = self._redactor.sanitize(
                        f"{self._provider.value} timeout on {sanitized_endpoint}: {exc}"
                    )
                    _LOGGER.warning("%s", last_error)
                    retryable = True
                except httpx.TransportError as exc:
                    self._cache_store.finalize_api_call(
                        usage_id=usage_id,
                        http_status=None,
                        outcome="TRANSPORT_ERROR",
                    )
                    last_error = self._redactor.sanitize(
                        f"{self._provider.value} transport error on "
                        f"{sanitized_endpoint}: {exc}"
                    )
                    _LOGGER.warning("%s", last_error)
                    retryable = True
                else:
                    status = response.status_code
                    if 200 <= status < 300:
                        try:
                            json.loads(response.text)
                        except json.JSONDecodeError as exc:
                            self._cache_store.finalize_api_call(
                                usage_id=usage_id,
                                http_status=status,
                                outcome="INVALID_JSON",
                            )
                            safe_msg = self._redactor.sanitize(
                                f"{self._provider.value} invalid JSON on "
                                f"{sanitized_endpoint}: {exc}"
                            )
                            raise ExternalAPIError(safe_msg) from None

                        self._cache_store.finalize_api_call(
                            usage_id=usage_id,
                            http_status=status,
                            outcome="SUCCESS",
                        )
                        self._cache_store.set_cached(
                            cache_key=cache_key,
                            provider=self._provider,
                            sanitized_endpoint=sanitized_endpoint,
                            params_canonical_json=params_canonical,
                            payload_json=response.text,
                            fetched_at_utc=now_attempt,
                            ttl_seconds=ttl_seconds,
                        )
                        return RawHttpResult(
                            payload_json=response.text,
                            provider=self._provider,
                            from_cache=False,
                            is_stale=False,
                            hard_cap_blocked=False,
                            fetched_at_utc=now_attempt,
                        )

                    if status == 429:
                        self._cache_store.finalize_api_call(
                            usage_id=usage_id,
                            http_status=status,
                            outcome="HTTP_429",
                        )
                        last_error = self._redactor.sanitize(
                            f"{self._provider.value} HTTP 429 on {sanitized_endpoint}"
                        )
                        _LOGGER.warning("%s", last_error)
                        retryable = True
                    elif 500 <= status <= 599:
                        self._cache_store.finalize_api_call(
                            usage_id=usage_id,
                            http_status=status,
                            outcome="HTTP_5XX",
                        )
                        last_error = self._redactor.sanitize(
                            f"{self._provider.value} HTTP {status} on {sanitized_endpoint}"
                        )
                        _LOGGER.warning("%s", last_error)
                        retryable = True
                    else:
                        self._cache_store.finalize_api_call(
                            usage_id=usage_id,
                            http_status=status,
                            outcome="HTTP_4XX",
                        )
                        safe_msg = self._redactor.sanitize(
                            f"{self._provider.value} HTTP {status} on {sanitized_endpoint}"
                        )
                        raise ExternalAPIError(safe_msg) from None

                if retryable and attempt < self._config.max_retries:
                    backoff = self._config.base_backoff_seconds * (2**attempt)
                    self._sleep_fn(backoff)

        if cached is not None:
            return self._stale_fallback(
                cached,
                hard_cap_blocked=False,
                warning_code="stale_cache_fallback",
                message=f"Serving stale cache after upstream failure: {last_error}",
            )
        raise ExternalAPIError(self._redactor.sanitize(last_error)) from None
