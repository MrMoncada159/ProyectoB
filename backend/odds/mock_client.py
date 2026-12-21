"""Deterministic mock odds client and strict live/mock odds client factory."""

from collections.abc import Callable
from datetime import datetime
import json
from pathlib import Path
import time

import httpx

from backend.adapters.clock import utc_now, validate_as_of_utc
from backend.adapters.env_settings import EnvSettings, ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    FixtureLoadError,
    SecretConfigurationError,
)
from backend.adapters.http_client import HttpClientConfig, ResilientHttpClient
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.core_math import DevigMethod
from backend.leagues import LeagueConfig
from backend.odds.client import TheOddsApiClient
from backend.odds.contracts import (
    DEFAULT_ODDS_REGIONS,
    DEFAULT_SHARP_BOOKMAKERS,
    THE_ODDS_API_BASE_URL,
    NormalizedOddsEvent,
    OddsClient,
    OddsResult,
    OddsWarning,
    OddsWarningCode,
)
from backend.odds.normalizer import (
    normalize_event_odds_payload,
    normalize_league_odds_payload,
)

DEFAULT_ODDS_FIXTURES_DIR: Path = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "odds"
)


class MockOddsClient:
    """Zero-cost deterministic odds client backed by tests/fixtures/odds JSON files."""

    def __init__(
        self,
        *,
        fixtures_dir: Path | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
        sharp_bookmakers: tuple[str, ...] = DEFAULT_SHARP_BOOKMAKERS,
    ) -> None:
        self._fixtures_dir = (
            DEFAULT_ODDS_FIXTURES_DIR if fixtures_dir is None else fixtures_dir
        )
        self._clock_fn = clock_fn
        self._sharp_bookmakers = sharp_bookmakers

    def _read_fixture_text(self, path: Path) -> str:
        if not path.is_file():
            raise FixtureLoadError(f"Odds fixture file not found: {path}")
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise FixtureLoadError(f"Failed reading odds fixture {path}: {exc}") from exc

    def fetch_league_odds(
        self,
        *,
        league_config: LeagueConfig,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = DEFAULT_ODDS_REGIONS,
    ) -> OddsResult[tuple[NormalizedOddsEvent, ...]]:
        """Load and normalize main market odds fixtures for a single league."""
        _ = regions
        fetched_at = validate_as_of_utc(self._clock_fn())
        fixture_path = self._fixtures_dir / league_config.league_id.value / "odds.json"
        raw_text = self._read_fixture_text(fixture_path)
        try:
            events, norm_warnings = normalize_league_odds_payload(
                payload_json=raw_text,
                league_config=league_config,
                fetched_at_utc=fetched_at,
                devig_method=devig_method,
                sharp_bookmakers=self._sharp_bookmakers,
            )
        except AdapterValidationError as exc:
            raise FixtureLoadError(
                f"Corrupt odds fixture {fixture_path}: {exc}"
            ) from exc
        mock_warning = OddsWarning(
            code=OddsWarningCode.MOCK_MODE_ACTIVE,
            message=f"MOCK_MODE active: serving {league_config.league_id.value} odds from fixture",
        )
        return OddsResult(
            data=events,
            provider=ExternalProvider.ODDS_API,
            from_cache=True,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=fetched_at,
            warnings=(mock_warning,) + norm_warnings,
        )

    def fetch_event_alternate_odds(
        self,
        *,
        league_config: LeagueConfig,
        odds_event_id: str,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = DEFAULT_ODDS_REGIONS,
    ) -> OddsResult[NormalizedOddsEvent]:
        """Load and normalize alternate market fixtures for one odds_event_id."""
        _ = regions
        clean_event_id = odds_event_id.strip()
        if not clean_event_id:
            raise AdapterValidationError("odds_event_id must be a non-empty string")
        fetched_at = validate_as_of_utc(self._clock_fn())
        fixture_path = (
            self._fixtures_dir / league_config.league_id.value / "alternate_odds.json"
        )
        raw_text = self._read_fixture_text(fixture_path)
        try:
            parsed: object = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise FixtureLoadError(
                f"Corrupt alternate odds fixture {fixture_path}: {exc}"
            ) from exc
        if not isinstance(parsed, dict) or clean_event_id not in parsed:
            raise FixtureLoadError(
                f"Alternate odds fixture {fixture_path} does not contain "
                f"event {clean_event_id!r}"
            )
        event_json = json.dumps(parsed[clean_event_id])
        try:
            event, norm_warnings = normalize_event_odds_payload(
                payload_json=event_json,
                league_config=league_config,
                fetched_at_utc=fetched_at,
                devig_method=devig_method,
                sharp_bookmakers=self._sharp_bookmakers,
            )
        except AdapterValidationError as exc:
            raise FixtureLoadError(
                f"Corrupt alternate odds event {clean_event_id!r} in {fixture_path}: {exc}"
            ) from exc
        mock_warning = OddsWarning(
            code=OddsWarningCode.MOCK_MODE_ACTIVE,
            message=(
                f"MOCK_MODE active: serving alternate odds for "
                f"{league_config.league_id.value}/{clean_event_id} from fixture"
            ),
        )
        return OddsResult(
            data=event,
            provider=ExternalProvider.ODDS_API,
            from_cache=True,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=fetched_at,
            warnings=(mock_warning,) + norm_warnings,
        )


def build_odds_client(
    *,
    env_settings: EnvSettings,
    cache_store: SQLiteCacheStore | None = None,
    fixtures_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    client_config: HttpClientConfig | None = None,
    sharp_bookmakers: tuple[str, ...] = DEFAULT_SHARP_BOOKMAKERS,
    clock_fn: Callable[[], datetime] = utc_now,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> OddsClient:
    """Construct MockOddsClient when MOCK_MODE=true or live TheOddsApiClient otherwise."""
    if env_settings.mock_mode:
        return MockOddsClient(
            fixtures_dir=fixtures_dir,
            clock_fn=clock_fn,
            sharp_bookmakers=sharp_bookmakers,
        )

    api_key = env_settings.secret_for(ExternalProvider.ODDS_API)
    if api_key is None or not api_key.get_secret_value().strip():
        raise SecretConfigurationError(
            "ODDS_API_KEY is required when MOCK_MODE=false "
            "(silent fallback to MockOddsClient is prohibited)"
        )

    active_cache = (
        SQLiteCacheStore(env_settings.sqlite_db_path)
        if cache_store is None
        else cache_store
    )
    redactor = SecretRedactor(env_settings.all_secret_values())
    http_client = ResilientHttpClient(
        provider=ExternalProvider.ODDS_API,
        base_url=THE_ODDS_API_BASE_URL,
        cache_store=active_cache,
        daily_limit=env_settings.daily_limit_for(ExternalProvider.ODDS_API),
        config=client_config,
        redactor=redactor,
        transport=transport,
        clock_fn=clock_fn,
        sleep_fn=sleep_fn,
    )
    return TheOddsApiClient(
        http_client=http_client,
        api_key=api_key,
        redactor=redactor,
        sharp_bookmakers=sharp_bookmakers,
    )


__all__ = [
    "DEFAULT_ODDS_FIXTURES_DIR",
    "MockOddsClient",
    "build_odds_client",
]
