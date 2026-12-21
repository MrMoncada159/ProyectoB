"""Deterministic fixture-backed MockStatsAdapter and strict adapter factory."""

from collections.abc import Callable
from datetime import datetime
import json
from pathlib import Path
import time

import httpx
from pydantic import ValidationError

from backend.adapters.clock import utc_now, validate_as_of_utc
from backend.adapters.env_settings import EnvSettings, ExternalProvider
from backend.adapters.exceptions import (
    FixtureLoadError,
    SecretConfigurationError,
    UnsupportedProviderForLeagueError,
)
from backend.adapters.http_client import HttpClientConfig, ResilientHttpClient
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_api_basketball import (
    API_BASKETBALL_BASE_URL,
    ApiBasketballStatsAdapter,
)
from backend.adapters.stats_contracts import (
    AdapterResult,
    AdapterWarning,
    GameRecord,
    StatsAdapter,
    TeamBoxScoreRecord,
    WarningCode,
)
from backend.adapters.stats_nba_api import NBA_API_BASE_URL, NbaStatsHttpAdapter
from backend.leagues import LeagueConfig, LeagueId, StatsProvider

DEFAULT_STATS_FIXTURES_DIR: Path = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "stats"
)


def _read_json_fixture(path: Path) -> object:
    if not path.is_file():
        raise FixtureLoadError(f"Fixture file not found: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FixtureLoadError(f"Failed to load JSON fixture {path}: {exc}") from exc


class MockStatsAdapter:
    """Deterministic local fixture provider for zero-cost offline testing."""

    def __init__(
        self,
        *,
        provider: StatsProvider = StatsProvider.API_BASKETBALL,
        fixtures_dir: Path | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        self._provider = provider
        self._external_provider = ExternalProvider(provider.value)
        self._fixtures_dir = (
            DEFAULT_STATS_FIXTURES_DIR if fixtures_dir is None else fixtures_dir
        )
        self._clock_fn = clock_fn

    @property
    def provider(self) -> StatsProvider:
        """Return configured stats provider enum."""
        return self._provider

    def _guard_provider_league(self, league_config: LeagueConfig) -> None:
        if (
            self._provider is StatsProvider.NBA_API
            and league_config.league_id is not LeagueId.NBA
        ):
            raise UnsupportedProviderForLeagueError(
                f"NBA_API provider only supports 'nba', got {league_config.league_id.value!r}"
            )

    def _mock_warning(self) -> AdapterWarning:
        return AdapterWarning(
            code=WarningCode.MOCK_MODE_ACTIVE,
            provider=self._external_provider,
            message=f"MOCK_MODE active: serving deterministic fixtures for {self._provider.value}",
        )

    def fetch_games(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
    ) -> AdapterResult[tuple[GameRecord, ...]]:
        """Load validated games from tests/fixtures/stats/<league_id>/games.json."""
        self._guard_provider_league(league_config)
        path = self._fixtures_dir / league_config.league_id.value / "games.json"
        raw = _read_json_fixture(path)
        if not isinstance(raw, list):
            raise FixtureLoadError(f"Games fixture must be a JSON array: {path}")

        games: list[GameRecord] = []
        for idx, item in enumerate(raw):
            try:
                game = GameRecord.model_validate_json(json.dumps(item))
            except ValidationError as exc:
                raise FixtureLoadError(
                    f"Invalid game fixture at {path}[{idx}]: {exc}"
                ) from exc
            if game.league_id is not league_config.league_id:
                raise FixtureLoadError(
                    f"Cross-league fixture record at {path}[{idx}]: "
                    f"expected {league_config.league_id.value!r}, got {game.league_id.value!r}"
                )
            if game.season == season:
                games.append(game)

        return AdapterResult[tuple[GameRecord, ...]](
            data=tuple(games),
            provider=self._external_provider,
            from_cache=False,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=validate_as_of_utc(self._clock_fn()),
            warnings=(self._mock_warning(),),
        )

    def fetch_game_box_scores(
        self,
        *,
        league_config: LeagueConfig,
        game_id: str,
    ) -> AdapterResult[tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]]:
        """Load validated box score pair from tests/fixtures/stats/<league_id>/box_scores.json."""
        self._guard_provider_league(league_config)
        path = self._fixtures_dir / league_config.league_id.value / "box_scores.json"
        raw = _read_json_fixture(path)
        if not isinstance(raw, dict):
            raise FixtureLoadError(f"Box scores fixture must be a JSON object: {path}")
        pair_raw = raw.get(game_id)
        if not isinstance(pair_raw, list) or len(pair_raw) != 2:
            raise FixtureLoadError(
                f"Box scores fixture missing valid 2-team entry for game_id={game_id!r} in {path}"
            )

        parsed: list[TeamBoxScoreRecord] = []
        for idx, item in enumerate(pair_raw):
            try:
                box = TeamBoxScoreRecord.model_validate_json(json.dumps(item))
            except ValidationError as exc:
                raise FixtureLoadError(
                    f"Invalid box score fixture at {path}[{game_id}][{idx}]: {exc}"
                ) from exc
            if box.league_id is not league_config.league_id:
                raise FixtureLoadError(
                    f"Cross-league box score fixture for {game_id!r} in {path}"
                )
            parsed.append(box)

        home_box, away_box = (
            (parsed[0], parsed[1]) if parsed[0].is_home else (parsed[1], parsed[0])
        )
        return AdapterResult[tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]](
            data=(home_box, away_box),
            provider=self._external_provider,
            from_cache=False,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=validate_as_of_utc(self._clock_fn()),
            warnings=(self._mock_warning(),),
        )


def build_stats_adapter(
    *,
    provider: StatsProvider,
    env_settings: EnvSettings,
    cache_store: SQLiteCacheStore | None = None,
    fixtures_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    client_config: HttpClientConfig | None = None,
    clock_fn: Callable[[], datetime] = utc_now,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> StatsAdapter:
    """Construct either MockStatsAdapter (MOCK_MODE=true) or real HTTP adapter (never silent fallback)."""
    if env_settings.mock_mode:
        return MockStatsAdapter(
            provider=provider,
            fixtures_dir=fixtures_dir,
            clock_fn=clock_fn,
        )

    store = (
        SQLiteCacheStore(env_settings.sqlite_db_path)
        if cache_store is None
        else cache_store
    )
    redactor = SecretRedactor(env_settings.all_secret_values())

    if provider is StatsProvider.API_BASKETBALL:
        api_key = env_settings.api_basketball_key
        if api_key is None or not api_key.get_secret_value().strip():
            raise SecretConfigurationError(
                "API_BASKETBALL_KEY is required when MOCK_MODE=false"
            )
        http_client = ResilientHttpClient(
            provider=ExternalProvider.API_BASKETBALL,
            base_url=API_BASKETBALL_BASE_URL,
            cache_store=store,
            daily_limit=env_settings.daily_api_basketball_limit,
            config=client_config,
            redactor=redactor,
            transport=transport,
            clock_fn=clock_fn,
            sleep_fn=sleep_fn,
        )
        return ApiBasketballStatsAdapter(http_client=http_client, api_key=api_key)

    nba_client = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url=NBA_API_BASE_URL,
        cache_store=store,
        daily_limit=env_settings.daily_nba_api_limit,
        config=client_config,
        redactor=redactor,
        transport=transport,
        clock_fn=clock_fn,
        sleep_fn=sleep_fn,
    )
    return NbaStatsHttpAdapter(http_client=nba_client)
