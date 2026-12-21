"""Live HTTP client for The Odds API v4 built on ResilientHttpClient."""

import logging

from pydantic import SecretStr

from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    SecretConfigurationError,
)
from backend.adapters.http_client import RawHttpResult, ResilientHttpClient
from backend.adapters.redaction import SecretRedactingFilter, SecretRedactor
from backend.core_math import DevigMethod
from backend.leagues import LeagueConfig
from backend.odds.contracts import (
    DEFAULT_ODDS_REGIONS,
    DEFAULT_SHARP_BOOKMAKERS,
    NormalizedOddsEvent,
    OddsApiMarketKey,
    OddsResult,
    OddsWarning,
    OddsWarningCode,
)
from backend.odds.normalizer import (
    normalize_event_odds_payload,
    normalize_league_odds_payload,
)

_ODDS_LOGGER_NAME = "backend.odds"
_MAIN_MARKETS = f"{OddsApiMarketKey.SPREADS.value},{OddsApiMarketKey.TOTALS.value}"
_ALT_MARKETS = (
    f"{OddsApiMarketKey.ALTERNATE_SPREADS.value},"
    f"{OddsApiMarketKey.ALTERNATE_TOTALS.value}"
)


def _install_odds_logger_filter(redactor: SecretRedactor) -> None:
    target = logging.getLogger(_ODDS_LOGGER_NAME)
    target.filters = [
        existing
        for existing in target.filters
        if not isinstance(existing, SecretRedactingFilter)
    ]
    target.addFilter(SecretRedactingFilter(redactor))


def _convert_http_warnings(raw_result: RawHttpResult) -> list[OddsWarning]:
    converted: list[OddsWarning] = []
    for raw_code, message in raw_result.warning_items:
        if raw_code == OddsWarningCode.DAILY_HARD_CAP_REACHED.value:
            code = OddsWarningCode.DAILY_HARD_CAP_REACHED
        elif raw_code == OddsWarningCode.STALE_CACHE_FALLBACK.value:
            code = OddsWarningCode.STALE_CACHE_FALLBACK
        else:
            code = OddsWarningCode.MALFORMED_UPSTREAM_RECORD
        converted.append(
            OddsWarning(
                code=code,
                provider=raw_result.provider,
                message=message[:500],
            )
        )
    return converted


class TheOddsApiClient:
    """The Odds API v4 client enforcing caching, daily hard caps, and key redaction."""

    def __init__(
        self,
        *,
        http_client: ResilientHttpClient,
        api_key: SecretStr,
        redactor: SecretRedactor | None = None,
        sharp_bookmakers: tuple[str, ...] = DEFAULT_SHARP_BOOKMAKERS,
    ) -> None:
        raw_secret = api_key.get_secret_value().strip()
        if not raw_secret:
            raise SecretConfigurationError(
                "ODDS_API_KEY must be non-empty for TheOddsApiClient"
            )
        self._http_client = http_client
        self._api_key = api_key
        self._redactor = (
            SecretRedactor((raw_secret,)) if redactor is None else redactor
        )
        self._sharp_bookmakers = sharp_bookmakers
        _install_odds_logger_filter(self._redactor)

    def fetch_league_odds(
        self,
        *,
        league_config: LeagueConfig,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = DEFAULT_ODDS_REGIONS,
    ) -> OddsResult[tuple[NormalizedOddsEvent, ...]]:
        """Fetch main spreads and totals for an entire league (1 API call budget)."""
        clean_regions = regions.strip()
        if not clean_regions:
            raise AdapterValidationError("regions must be a non-empty string")
        endpoint = f"/v4/sports/{league_config.odds_api_sport_key}/odds"
        params: dict[str, str | int] = {
            "apiKey": self._api_key.get_secret_value(),
            "regions": clean_regions,
            "markets": _MAIN_MARKETS,
            "oddsFormat": "decimal",
            "dateFormat": "iso",
        }
        raw_result = self._http_client.get_json(
            endpoint=endpoint,
            params=params,
            ttl_seconds=league_config.cache_ttl_seconds,
        )
        events, norm_warnings = normalize_league_odds_payload(
            payload_json=raw_result.payload_json,
            league_config=league_config,
            fetched_at_utc=raw_result.fetched_at_utc,
            devig_method=devig_method,
            sharp_bookmakers=self._sharp_bookmakers,
            redactor=self._redactor,
        )
        warnings = tuple(_convert_http_warnings(raw_result)) + norm_warnings
        return OddsResult(
            data=events,
            provider=ExternalProvider.ODDS_API,
            from_cache=raw_result.from_cache,
            is_stale=raw_result.is_stale,
            hard_cap_blocked=raw_result.hard_cap_blocked,
            fetched_at_utc=raw_result.fetched_at_utc,
            warnings=warnings,
        )

    def fetch_event_alternate_odds(
        self,
        *,
        league_config: LeagueConfig,
        odds_event_id: str,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = DEFAULT_ODDS_REGIONS,
    ) -> OddsResult[NormalizedOddsEvent]:
        """Fetch alternate spreads and totals on demand for a single odds event."""
        clean_event_id = odds_event_id.strip()
        clean_regions = regions.strip()
        if not clean_event_id:
            raise AdapterValidationError("odds_event_id must be a non-empty string")
        if not clean_regions:
            raise AdapterValidationError("regions must be a non-empty string")
        endpoint = (
            f"/v4/sports/{league_config.odds_api_sport_key}/events/"
            f"{clean_event_id}/odds"
        )
        params: dict[str, str | int] = {
            "apiKey": self._api_key.get_secret_value(),
            "regions": clean_regions,
            "markets": _ALT_MARKETS,
            "oddsFormat": "decimal",
            "dateFormat": "iso",
        }
        raw_result = self._http_client.get_json(
            endpoint=endpoint,
            params=params,
            ttl_seconds=league_config.cache_ttl_seconds,
        )
        event, norm_warnings = normalize_event_odds_payload(
            payload_json=raw_result.payload_json,
            league_config=league_config,
            fetched_at_utc=raw_result.fetched_at_utc,
            devig_method=devig_method,
            sharp_bookmakers=self._sharp_bookmakers,
            redactor=self._redactor,
        )
        warnings = tuple(_convert_http_warnings(raw_result)) + norm_warnings
        return OddsResult(
            data=event,
            provider=ExternalProvider.ODDS_API,
            from_cache=raw_result.from_cache,
            is_stale=raw_result.is_stale,
            hard_cap_blocked=raw_result.hard_cap_blocked,
            fetched_at_utc=raw_result.fetched_at_utc,
            warnings=warnings,
        )


__all__ = ["TheOddsApiClient"]
