"""HTTP adapter for API-Basketball supporting NBA, Euroleague, and NCAAB."""

from collections.abc import Mapping
from datetime import datetime
import json

from pydantic import SecretStr, ValidationError

from backend.adapters.clock import parse_upstream_utc
from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    InvalidAsOfUtcError,
    SecretConfigurationError,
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
from backend.leagues import LeagueConfig, StatsProvider

API_BASKETBALL_BASE_URL = "https://v1.basketball.api-sports.io"

_STATUS_MAP: Mapping[str, GameStatus] = {
    "FT": GameStatus.FINAL,
    "AOT": GameStatus.FINAL,
    "NS": GameStatus.SCHEDULED,
    "Q1": GameStatus.IN_PROGRESS,
    "Q2": GameStatus.IN_PROGRESS,
    "Q3": GameStatus.IN_PROGRESS,
    "Q4": GameStatus.IN_PROGRESS,
    "OT": GameStatus.IN_PROGRESS,
    "HT": GameStatus.IN_PROGRESS,
    "BT": GameStatus.IN_PROGRESS,
    "PST": GameStatus.POSTPONED,
    "CANC": GameStatus.CANCELLED,
}


def _require_mapping(obj: object, label: str) -> Mapping[str, object]:
    if not isinstance(obj, dict):
        raise AdapterValidationError(f"Expected JSON object for {label}")
    return obj


def _require_int(obj: Mapping[str, object], key: str, label: str) -> int:
    value = obj.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise AdapterValidationError(f"Expected integer {label}.{key}, got {value!r}")
    return value


def _optional_int(obj: Mapping[str, object], key: str, label: str) -> int | None:
    value = obj.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise AdapterValidationError(
            f"Expected integer or null {label}.{key}, got {value!r}"
        )
    return value


def _require_str(obj: Mapping[str, object], key: str, label: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AdapterValidationError(f"Expected non-empty string {label}.{key}")
    return value.strip()


def _parse_overtime_periods(
    status_short: str,
    home_scores: Mapping[str, object],
    away_scores: Mapping[str, object],
    item: Mapping[str, object],
) -> int:
    explicit = item.get("overtime_periods")
    if isinstance(explicit, int) and not isinstance(explicit, bool):
        return explicit
    home_ot = home_scores.get("over_time")
    away_ot = away_scores.get("over_time")
    if home_ot is not None or away_ot is not None or status_short == "AOT":
        return 1
    return 0


def _convert_warnings(raw_result: RawHttpResult) -> list[AdapterWarning]:
    warnings: list[AdapterWarning] = []
    for code_str, message in raw_result.warning_items:
        warnings.append(
            AdapterWarning(
                code=WarningCode(code_str),
                provider=ExternalProvider.API_BASKETBALL,
                message=message,
            )
        )
    return warnings


def _parse_game_item(
    item_raw: object,
    league_config: LeagueConfig,
    season: str,
    fetched_at_utc: datetime,
) -> GameRecord:
    item = _require_mapping(item_raw, "game")
    game_id = str(item.get("id", "")).strip()
    if not game_id:
        raise AdapterValidationError("game.id must be present")

    tipoff_utc = parse_upstream_utc(_require_str(item, "date", "game"))
    status_obj = _require_mapping(item.get("status"), "game.status")
    status_short = _require_str(status_obj, "short", "game.status").upper()
    if status_short not in _STATUS_MAP:
        raise AdapterValidationError(f"Unsupported game status: {status_short!r}")
    status = _STATUS_MAP[status_short]

    teams = _require_mapping(item.get("teams"), "game.teams")
    home_team = _require_mapping(teams.get("home"), "game.teams.home")
    away_team = _require_mapping(teams.get("away"), "game.teams.away")
    home_team_id = str(home_team.get("id", "")).strip()
    away_team_id = str(away_team.get("id", "")).strip()
    if not home_team_id or not away_team_id:
        raise AdapterValidationError("Team IDs must be present")

    scores = _require_mapping(item.get("scores"), "game.scores")
    home_scores = _require_mapping(scores.get("home"), "game.scores.home")
    away_scores = _require_mapping(scores.get("away"), "game.scores.away")
    home_score = _optional_int(home_scores, "total", "game.scores.home")
    away_score = _optional_int(away_scores, "total", "game.scores.away")
    overtime_periods = _parse_overtime_periods(
        status_short, home_scores, away_scores, item
    )

    is_neutral_raw = item.get("is_neutral_site", False)
    if not isinstance(is_neutral_raw, bool):
        raise AdapterValidationError("game.is_neutral_site must be boolean")

    return GameRecord(
        league_id=league_config.league_id,
        game_id=game_id,
        season=season,
        tipoff_utc=tipoff_utc,
        status=status,
        home_team_id=home_team_id,
        home_team_name=_require_str(home_team, "name", "game.teams.home"),
        away_team_id=away_team_id,
        away_team_name=_require_str(away_team, "name", "game.teams.away"),
        is_neutral_site=is_neutral_raw,
        home_score=home_score,
        away_score=away_score,
        overtime_periods=overtime_periods,
        updated_at_utc=fetched_at_utc,
    )


def _parse_box_score_item(
    item_raw: object,
    league_config: LeagueConfig,
    game_id: str,
) -> TeamBoxScoreRecord:
    item = _require_mapping(item_raw, "team_stats")
    team_obj = _require_mapping(item.get("team"), "team_stats.team")
    game_obj = _require_mapping(item.get("game"), "team_stats.game")
    fg = _require_mapping(item.get("field_goals"), "team_stats.field_goals")
    fg3 = _require_mapping(item.get("threepoint_goals"), "team_stats.threepoint_goals")
    ft = _require_mapping(item.get("freethrows_goals"), "team_stats.freethrows_goals")
    reb = _require_mapping(item.get("rebounds"), "team_stats.rebounds")

    team_id = str(team_obj.get("id", "")).strip()
    opponent_id = str(team_obj.get("opponent_id", "")).strip()
    if not team_id or not opponent_id:
        raise AdapterValidationError("team_stats team/opponent IDs must be present")

    is_home = item.get("is_home")
    if not isinstance(is_home, bool):
        raise AdapterValidationError("team_stats.is_home must be boolean")

    tipoff_utc = parse_upstream_utc(_require_str(game_obj, "date", "team_stats.game"))

    return TeamBoxScoreRecord(
        league_id=league_config.league_id,
        game_id=game_id,
        tipoff_utc=tipoff_utc,
        team_id=team_id,
        opponent_team_id=opponent_id,
        is_home=is_home,
        points=_require_int(item, "points", "team_stats"),
        fgm=_require_int(fg, "total", "field_goals"),
        fga=_require_int(fg, "attempts", "field_goals"),
        fg3m=_require_int(fg3, "total", "threepoint_goals"),
        fg3a=_require_int(fg3, "attempts", "threepoint_goals"),
        ftm=_require_int(ft, "total", "freethrows_goals"),
        fta=_require_int(ft, "attempts", "freethrows_goals"),
        orb=_require_int(reb, "offence", "rebounds"),
        drb=_require_int(reb, "defense", "rebounds"),
        reb=_require_int(reb, "total", "rebounds"),
        assists=_require_int(item, "assists", "team_stats"),
        steals=_require_int(item, "steals", "team_stats"),
        blocks=_require_int(item, "blocks", "team_stats"),
        turnovers=_require_int(item, "turnovers", "team_stats"),
        personal_fouls=_require_int(item, "personal_fouls", "team_stats"),
    )


class ApiBasketballStatsAdapter:
    """Real HTTP adapter for API-Basketball backed by ResilientHttpClient."""

    def __init__(
        self,
        *,
        http_client: ResilientHttpClient,
        api_key: SecretStr,
    ) -> None:
        raw_key = api_key.get_secret_value().strip()
        if not raw_key:
            raise SecretConfigurationError("API_BASKETBALL_KEY must be non-empty")
        self._http_client = http_client
        self._api_key = api_key

    @property
    def provider(self) -> StatsProvider:
        """Return API_BASKETBALL provider identifier."""
        return StatsProvider.API_BASKETBALL

    def _auth_headers(self) -> dict[str, str]:
        return {"x-apisports-key": self._api_key.get_secret_value()}

    def fetch_games(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
    ) -> AdapterResult[tuple[GameRecord, ...]]:
        """Fetch league games, discarding individual malformed records with warnings."""
        raw = self._http_client.get_json(
            endpoint="/games",
            params={"league": league_config.stats_league_id, "season": season},
            headers=self._auth_headers(),
            ttl_seconds=league_config.cache_ttl_seconds,
        )
        root = _require_mapping(json.loads(raw.payload_json), "api_basketball root")
        response_items = root.get("response")
        if not isinstance(response_items, list):
            raise AdapterValidationError("API-Basketball /games response must be a list")

        warnings = _convert_warnings(raw)
        games: list[GameRecord] = []
        for idx, item in enumerate(response_items):
            try:
                games.append(
                    _parse_game_item(item, league_config, season, raw.fetched_at_utc)
                )
            except (
                AdapterValidationError,
                InvalidAsOfUtcError,
                ValidationError,
            ) as exc:
                warnings.append(
                    AdapterWarning(
                        code=WarningCode.MALFORMED_UPSTREAM_RECORD,
                        provider=ExternalProvider.API_BASKETBALL,
                        message=(
                            f"Discarded malformed game at index {idx} for "
                            f"{league_config.league_id.value}: {exc}"
                        )[:500],
                    )
                )

        return AdapterResult[tuple[GameRecord, ...]](
            data=tuple(games),
            provider=ExternalProvider.API_BASKETBALL,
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
        """Fetch and fail-closed validate both team box scores for a single game."""
        raw = self._http_client.get_json(
            endpoint="/games/statistics/teams",
            params={"id": game_id},
            headers=self._auth_headers(),
            ttl_seconds=league_config.cache_ttl_seconds,
        )
        root = _require_mapping(json.loads(raw.payload_json), "api_basketball root")
        response_items = root.get("response")
        if not isinstance(response_items, list) or len(response_items) != 2:
            raise AdapterValidationError(
                f"Expected exactly 2 team box scores for game_id={game_id!r}"
            )

        try:
            first = _parse_box_score_item(response_items[0], league_config, game_id)
            second = _parse_box_score_item(response_items[1], league_config, game_id)
        except (InvalidAsOfUtcError, ValidationError) as exc:
            raise AdapterValidationError(
                f"Invalid box score payload for game_id={game_id!r}: {exc}"
            ) from exc

        if first.is_home == second.is_home:
            raise AdapterValidationError(
                f"Box scores for game_id={game_id!r} must include one home and one away team"
            )
        if first.team_id != second.opponent_team_id or second.team_id != first.opponent_team_id:
            raise AdapterValidationError(
                f"Box score opponent references mismatch for game_id={game_id!r}"
            )

        home_box, away_box = (first, second) if first.is_home else (second, first)
        return AdapterResult[tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]](
            data=(home_box, away_box),
            provider=ExternalProvider.API_BASKETBALL,
            from_cache=raw.from_cache,
            is_stale=raw.is_stale,
            hard_cap_blocked=raw.hard_cap_blocked,
            fetched_at_utc=raw.fetched_at_utc,
            warnings=tuple(_convert_warnings(raw)),
        )
