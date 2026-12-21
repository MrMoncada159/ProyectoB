"""Concrete NBA Stats HTTP adapter restricted exclusively to LeagueId.NBA."""

from collections.abc import Mapping
import json

from pydantic import ValidationError

from backend.adapters.clock import parse_upstream_utc
from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    InvalidAsOfUtcError,
    UnsupportedProviderForLeagueError,
)
from backend.adapters.http_client import RawHttpResult, ResilientHttpClient
from backend.adapters.stats_contracts import (
    AdapterResult,
    AdapterWarning,
    GameRecord,
    GameStatus,
    TeamBoxScoreRecord,
    WarningCode,
)
from backend.leagues import LeagueConfig, LeagueId, StatsProvider

NBA_API_BASE_URL = "https://stats.nba.com/stats"


def _ensure_nba_league(league_config: LeagueConfig) -> None:
    if league_config.league_id is not LeagueId.NBA:
        raise UnsupportedProviderForLeagueError(
            f"NBA_API provider only supports 'nba', got {league_config.league_id.value!r}"
        )


def _extract_result_rows(payload_json: str, endpoint_name: str) -> list[dict[str, object]]:
    root: object = json.loads(payload_json)
    if not isinstance(root, dict):
        raise AdapterValidationError(f"Expected JSON object for NBA_API {endpoint_name}")
    result_sets = root.get("resultSets")
    if not isinstance(result_sets, list) or not result_sets:
        raise AdapterValidationError(
            f"NBA_API {endpoint_name} payload missing non-empty resultSets"
        )
    first_set = result_sets[0]
    if not isinstance(first_set, dict):
        raise AdapterValidationError(f"NBA_API {endpoint_name} resultSets[0] must be object")
    headers = first_set.get("headers")
    row_set = first_set.get("rowSet")
    if (
        not isinstance(headers, list)
        or not all(isinstance(h, str) for h in headers)
        or not isinstance(row_set, list)
    ):
        raise AdapterValidationError(
            f"NBA_API {endpoint_name} resultSets[0] missing valid headers/rowSet"
        )
    rows: list[dict[str, object]] = []
    for raw_row in row_set:
        if not isinstance(raw_row, list) or len(raw_row) != len(headers):
            raise AdapterValidationError(
                f"NBA_API {endpoint_name} row width does not match headers"
            )
        rows.append(dict(zip(headers, raw_row, strict=True)))
    return rows


def _row_int(row: Mapping[str, object], key: str) -> int:
    value = row.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise AdapterValidationError(f"Expected int for NBA_API field {key!r}, got {value!r}")
    return value


def _row_opt_int(row: Mapping[str, object], key: str) -> int | None:
    value = row.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise AdapterValidationError(
            f"Expected int or null for NBA_API field {key!r}, got {value!r}"
        )
    return value


def _row_str(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AdapterValidationError(f"Expected non-empty str for NBA_API field {key!r}")
    return value.strip()


def _convert_warnings(raw_result: RawHttpResult) -> list[AdapterWarning]:
    return [
        AdapterWarning(
            code=WarningCode(code_str),
            provider=ExternalProvider.NBA_API,
            message=message,
        )
        for code_str, message in raw_result.warning_items
    ]


class NbaStatsHttpAdapter:
    """Concrete NBA Stats HTTP adapter backed by the shared ResilientHttpClient."""

    def __init__(self, *, http_client: ResilientHttpClient) -> None:
        self._http_client = http_client

    @property
    def provider(self) -> StatsProvider:
        """Return NBA_API provider identifier."""
        return StatsProvider.NBA_API

    def fetch_games(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
    ) -> AdapterResult[tuple[GameRecord, ...]]:
        """Fetch NBA games via resultSets, discarding malformed individual records."""
        _ensure_nba_league(league_config)
        raw = self._http_client.get_json(
            endpoint="/leaguegamefinder",
            params={"LeagueID": "00", "Season": season},
            ttl_seconds=league_config.cache_ttl_seconds,
        )
        rows = _extract_result_rows(raw.payload_json, "/leaguegamefinder")
        warnings = _convert_warnings(raw)
        games: list[GameRecord] = []
        for idx, row in enumerate(rows):
            try:
                is_neutral = row.get("IS_NEUTRAL_SITE", False)
                if not isinstance(is_neutral, bool):
                    raise AdapterValidationError("IS_NEUTRAL_SITE must be boolean")
                games.append(
                    GameRecord(
                        league_id=LeagueId.NBA,
                        game_id=_row_str(row, "GAME_ID"),
                        season=season,
                        tipoff_utc=parse_upstream_utc(_row_str(row, "TIPOFF_UTC")),
                        status=GameStatus(_row_str(row, "STATUS").lower()),
                        home_team_id=_row_str(row, "HOME_TEAM_ID"),
                        home_team_name=_row_str(row, "HOME_TEAM_NAME"),
                        away_team_id=_row_str(row, "AWAY_TEAM_ID"),
                        away_team_name=_row_str(row, "AWAY_TEAM_NAME"),
                        is_neutral_site=is_neutral,
                        home_score=_row_opt_int(row, "HOME_PTS"),
                        away_score=_row_opt_int(row, "AWAY_PTS"),
                        overtime_periods=_row_int(row, "OT_PERIODS"),
                        updated_at_utc=raw.fetched_at_utc,
                    )
                )
            except (
                AdapterValidationError,
                InvalidAsOfUtcError,
                ValidationError,
                ValueError,
            ) as exc:
                warnings.append(
                    AdapterWarning(
                        code=WarningCode.MALFORMED_UPSTREAM_RECORD,
                        provider=ExternalProvider.NBA_API,
                        message=f"Discarded malformed NBA_API game row {idx}: {exc}"[:500],
                    )
                )

        return AdapterResult[tuple[GameRecord, ...]](
            data=tuple(games),
            provider=ExternalProvider.NBA_API,
            from_cache=raw.from_cache,
            is_stale=raw.is_stale,
            hard_cap_blocked=raw.hard_cap_blocked,
            fetched_at_utc=raw.fetched_at_utc,
            warnings=tuple(warnings),
        )

    def fetch_game_box_scores(
        self,
        *,
        league_config: LeagueConfig,
        game_id: str,
    ) -> AdapterResult[tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]]:
        """Fetch and fail-closed validate both team box scores for an NBA game."""
        _ensure_nba_league(league_config)
        raw = self._http_client.get_json(
            endpoint="/boxscoretraditionalv2",
            params={"GameID": game_id},
            ttl_seconds=league_config.cache_ttl_seconds,
        )
        rows = _extract_result_rows(raw.payload_json, "/boxscoretraditionalv2")
        if len(rows) != 2:
            raise AdapterValidationError(
                f"Expected exactly 2 NBA_API team box scores for game_id={game_id!r}"
            )

        parsed: list[TeamBoxScoreRecord] = []
        for row in rows:
            is_home = row.get("IS_HOME")
            if not isinstance(is_home, bool):
                raise AdapterValidationError("IS_HOME must be boolean")
            try:
                parsed.append(
                    TeamBoxScoreRecord(
                        league_id=LeagueId.NBA,
                        game_id=game_id,
                        tipoff_utc=parse_upstream_utc(_row_str(row, "TIPOFF_UTC")),
                        team_id=_row_str(row, "TEAM_ID"),
                        opponent_team_id=_row_str(row, "OPPONENT_TEAM_ID"),
                        is_home=is_home,
                        points=_row_int(row, "PTS"),
                        fgm=_row_int(row, "FGM"),
                        fga=_row_int(row, "FGA"),
                        fg3m=_row_int(row, "FG3M"),
                        fg3a=_row_int(row, "FG3A"),
                        ftm=_row_int(row, "FTM"),
                        fta=_row_int(row, "FTA"),
                        orb=_row_int(row, "OREB"),
                        drb=_row_int(row, "DREB"),
                        reb=_row_int(row, "REB"),
                        assists=_row_int(row, "AST"),
                        steals=_row_int(row, "STL"),
                        blocks=_row_int(row, "BLK"),
                        turnovers=_row_int(row, "TO"),
                        personal_fouls=_row_int(row, "PF"),
                    )
                )
            except (InvalidAsOfUtcError, ValidationError) as exc:
                raise AdapterValidationError(
                    f"Invalid NBA_API box score for game_id={game_id!r}: {exc}"
                ) from exc

        first, second = parsed[0], parsed[1]
        if first.is_home == second.is_home:
            raise AdapterValidationError(
                f"NBA_API box scores for {game_id!r} must have one home and one away team"
            )
        if first.team_id != second.opponent_team_id or second.team_id != first.opponent_team_id:
            raise AdapterValidationError(
                f"NBA_API box score opponent references mismatch for {game_id!r}"
            )

        home_box, away_box = (first, second) if first.is_home else (second, first)
        return AdapterResult[tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]](
            data=(home_box, away_box),
            provider=ExternalProvider.NBA_API,
            from_cache=raw.from_cache,
            is_stale=raw.is_stale,
            hard_cap_blocked=raw.hard_cap_blocked,
            fetched_at_utc=raw.fetched_at_utc,
            warnings=tuple(_convert_warnings(raw)),
        )
