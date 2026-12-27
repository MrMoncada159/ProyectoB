"""Public ESPN NBA and NCAAB scoreboard and summary ingestor reusing ExternalProvider.NBA_API."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import re

from pydantic import ValidationError

from backend.adapters.clock import parse_upstream_utc, utc_now, validate_as_of_utc
from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    InvalidAsOfUtcError,
    UnsupportedProviderForLeagueError,
)
from backend.adapters.http_client import ResilientHttpClient
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_contracts import (
    AdapterWarning,
    GameRecord,
    GameStatus,
    TeamBoxScoreRecord,
    WarningCode,
)
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.leagues import LeagueConfig, LeagueId
from backend.pipeline.canonical_teams import resolve_nba_by_espn_tricode
from backend.pipeline.contracts import IngestionBatchReport
from backend.pipeline.db_queries import list_completed_game_ids_with_box_scores
from backend.pipeline.exceptions import (
    CacheEntryNotFoundError,
    CanonicalTeamNotFoundError,
)
from backend.pipeline.nba_bulk import normalize_nba_season

ESPN_NBA_BASE_URL = "https://site.api.espn.com"
ESPN_SCOREBOARD_ENDPOINT = "/apis/site/v2/sports/basketball/nba/scoreboard"
ESPN_SUMMARY_ENDPOINT = "/apis/site/v2/sports/basketball/nba/summary"
ESPN_NCAAB_SCOREBOARD_ENDPOINT = (
    "/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard"
)
ESPN_NCAAB_SUMMARY_ENDPOINT = (
    "/apis/site/v2/sports/basketball/mens-college-basketball/summary"
)
ESPN_NCAAB_GROUPS = "50"
ESPN_NCAAB_LIMIT = 200
HISTORICAL_IMMUTABLE_TTL_SECONDS = 2_592_000

_NUMERIC_ID_RE = re.compile(r"^\d+$")


@dataclass(frozen=True, slots=True)
class _EspnLeagueProfile:
    league_id: LeagueId
    scoreboard_endpoint: str
    summary_endpoint: str
    extra_scoreboard_params: tuple[tuple[str, str | int], ...]
    regulation_periods: int
    game_id_prefix: str
    accepted_season_types: tuple[int, ...]
    require_d1_conference_id: bool


_ESPN_PROFILES: dict[LeagueId, _EspnLeagueProfile] = {
    LeagueId.NBA: _EspnLeagueProfile(
        league_id=LeagueId.NBA,
        scoreboard_endpoint=ESPN_SCOREBOARD_ENDPOINT,
        summary_endpoint=ESPN_SUMMARY_ENDPOINT,
        extra_scoreboard_params=(),
        regulation_periods=4,
        game_id_prefix="espn_",
        accepted_season_types=(2,),
        require_d1_conference_id=False,
    ),
    LeagueId.NCAAB: _EspnLeagueProfile(
        league_id=LeagueId.NCAAB,
        scoreboard_endpoint=ESPN_NCAAB_SCOREBOARD_ENDPOINT,
        summary_endpoint=ESPN_NCAAB_SUMMARY_ENDPOINT,
        extra_scoreboard_params=(
            ("groups", ESPN_NCAAB_GROUPS),
            ("limit", ESPN_NCAAB_LIMIT),
        ),
        regulation_periods=2,
        game_id_prefix="espn_ncaab_",
        accepted_season_types=(2, 3),
        require_d1_conference_id=True,
    ),
}


def _get_espn_profile(league_config: LeagueConfig) -> _EspnLeagueProfile:
    profile = _ESPN_PROFILES.get(league_config.league_id)
    if profile is None:
        raise UnsupportedProviderForLeagueError(
            f"EspnStatsIngestor supports only 'nba' and 'ncaab', got {league_config.league_id.value!r}"
        )
    return profile


def _build_scoreboard_params(
    profile: _EspnLeagueProfile,
    day: date,
) -> dict[str, str | int]:
    params: dict[str, str | int] = {"dates": day.strftime("%Y%m%d")}
    for key, value in profile.extra_scoreboard_params:
        params[key] = value
    return params


def _has_nonempty_conference_id(team_obj: Mapping[str, object]) -> bool:
    raw = team_obj.get("conferenceId")
    if isinstance(raw, bool) or raw is None:
        return False
    if not isinstance(raw, (str, int)):
        return False
    return bool(str(raw).strip())


def _resolve_ncaab_team_id(team_obj: Mapping[str, object], label: str) -> str:
    raw = team_obj.get("id")
    if isinstance(raw, bool) or raw is None:
        raise AdapterValidationError(f"ESPN NCAAB {label} missing numeric id")
    cleaned = str(raw).strip()
    if not _NUMERIC_ID_RE.match(cleaned):
        raise AdapterValidationError(
            f"ESPN NCAAB {label} has non-numeric id {raw!r}"
        )
    return f"espn_ncaab_{cleaned}"


def _resolve_ncaab_team_name(team_obj: Mapping[str, object], label: str) -> str:
    raw_display = team_obj.get("displayName")
    if isinstance(raw_display, str) and raw_display.strip():
        name = raw_display.strip()
    else:
        raw_short = team_obj.get("shortDisplayName")
        if isinstance(raw_short, str) and raw_short.strip():
            name = raw_short.strip()
        else:
            raise AdapterValidationError(f"ESPN NCAAB {label} missing displayName")
    if len(name) > 128:
        raise AdapterValidationError(
            f"ESPN NCAAB {label} displayName exceeds 128 chars: {name[:40]!r}"
        )
    return name


def _resolve_espn_team_identity(
    profile: _EspnLeagueProfile,
    team_obj: Mapping[str, object],
    label: str,
) -> tuple[str, str]:
    if profile.league_id is LeagueId.NBA:
        canon = resolve_nba_by_espn_tricode(str(team_obj.get("abbreviation", "")))
        return canon.api_basketball_team_id, canon.canonical_name
    team_id = _resolve_ncaab_team_id(team_obj, label)
    team_name = _resolve_ncaab_team_name(team_obj, label)
    return team_id, team_name


def _season_end_year(season: str) -> int:
    normalized = normalize_nba_season(season)
    return int(normalized.split("-", 1)[0]) + 1


def _convert_warnings(
    warning_items: tuple[tuple[str, str], ...],
) -> list[AdapterWarning]:
    return [
        AdapterWarning(
            code=WarningCode(code_str),
            provider=ExternalProvider.NBA_API,
            message=message[:500],
        )
        for code_str, message in warning_items
    ]


def _require_mapping(obj: object, label: str) -> Mapping[str, object]:
    if not isinstance(obj, dict):
        raise AdapterValidationError(f"Expected JSON object for {label}")
    return obj


def _parse_int_str(raw: object, label: str) -> int:
    if isinstance(raw, bool) or raw is None:
        raise AdapterValidationError(f"Expected integer for {label}, got {raw!r}")
    if isinstance(raw, int):
        return raw
    text = str(raw).strip()
    if not text:
        raise AdapterValidationError(f"Empty integer string for {label}")
    try:
        return int(text)
    except ValueError as exc:
        raise AdapterValidationError(f"Invalid integer {raw!r} for {label}") from exc


def _parse_made_attempted(value: str, label: str) -> tuple[int, int]:
    parts = value.strip().split("-", 1)
    if len(parts) != 2:
        raise AdapterValidationError(f"Expected 'M-A' format for {label}, got {value!r}")
    made = _parse_int_str(parts[0], f"{label}.made")
    attempted = _parse_int_str(parts[1], f"{label}.attempted")
    return made, attempted


def _map_espn_status(status_type: Mapping[str, object]) -> GameStatus:
    name = str(status_type.get("name", "")).strip().upper()
    state = str(status_type.get("state", "")).strip().lower()
    completed = status_type.get("completed") is True
    if name == "STATUS_FINAL" or (state == "post" and completed):
        return GameStatus.FINAL
    if name == "STATUS_POSTPONED":
        return GameStatus.POSTPONED
    if name in ("STATUS_CANCELED", "STATUS_CANCELLED"):
        return GameStatus.CANCELLED
    if state == "in" or name in (
        "STATUS_IN_PROGRESS",
        "STATUS_HALFTIME",
        "STATUS_END_PERIOD",
    ):
        return GameStatus.IN_PROGRESS
    if state == "pre" or name == "STATUS_SCHEDULED":
        return GameStatus.SCHEDULED
    raise AdapterValidationError(f"Unsupported ESPN status name={name!r} state={state!r}")


def _extract_season_info(
    event: Mapping[str, object],
    root: Mapping[str, object],
) -> tuple[int | None, int | None]:
    raw_season = event.get("season")
    if not isinstance(raw_season, dict):
        raw_season = root.get("season")
    if not isinstance(raw_season, dict):
        return None, None
    raw_type = raw_season.get("type")
    raw_year = raw_season.get("year")
    s_type = raw_type if isinstance(raw_type, int) and not isinstance(raw_type, bool) else None
    s_year = raw_year if isinstance(raw_year, int) and not isinstance(raw_year, bool) else None
    return s_type, s_year


def _parse_scoreboard_event(
    *,
    profile: _EspnLeagueProfile,
    event_raw: object,
    root: Mapping[str, object],
    season: str,
    expected_end_year: int,
    fetched_at_utc: datetime,
    require_regular_season: bool,
) -> tuple[str, GameRecord] | None:
    """Parse one ESPN scoreboard event; return None when cleanly filtered out."""
    event = _require_mapping(event_raw, "espn.event")
    s_type, s_year = _extract_season_info(event, root)
    if s_type is None:
        if require_regular_season:
            return None
    elif s_type not in profile.accepted_season_types:
        return None
    if s_year is not None and s_year != expected_end_year:
        return None

    raw_event_id = str(event.get("id", "")).strip()
    if not raw_event_id:
        raise AdapterValidationError("ESPN event missing id")
    raw_date = event.get("date")
    if not isinstance(raw_date, str) or not raw_date.strip():
        raise AdapterValidationError(f"ESPN event {raw_event_id} missing date")
    tipoff_utc = parse_upstream_utc(raw_date)

    competitions = event.get("competitions")
    if not isinstance(competitions, list) or not competitions:
        raise AdapterValidationError(f"ESPN event {raw_event_id} missing competitions")
    comp = _require_mapping(competitions[0], "espn.competition")

    status_obj = _require_mapping(comp.get("status"), "espn.status")
    status_type = _require_mapping(status_obj.get("type"), "espn.status.type")
    status = _map_espn_status(status_type)

    competitors = comp.get("competitors")
    if not isinstance(competitors, list) or len(competitors) != 2:
        raise AdapterValidationError(f"ESPN event {raw_event_id} must have 2 competitors")

    home_comp: Mapping[str, object] | None = None
    away_comp: Mapping[str, object] | None = None
    for item in competitors:
        c_map = _require_mapping(item, "espn.competitor")
        side = str(c_map.get("homeAway", "")).strip().lower()
        if side == "home":
            home_comp = c_map
        elif side == "away":
            away_comp = c_map
        else:
            raise AdapterValidationError(f"Invalid homeAway value {side!r}")
    if home_comp is None or away_comp is None:
        raise AdapterValidationError(
            f"ESPN event {raw_event_id} must contain one home and one away competitor"
        )

    home_team = _require_mapping(home_comp.get("team"), "espn.home.team")
    away_team = _require_mapping(away_comp.get("team"), "espn.away.team")

    # Clean D1 filter BEFORE strict team id/name validation so non-D1 opponents
    # never pollute records_discarded or emit spurious malformed warnings.
    if profile.require_d1_conference_id and not (
        _has_nonempty_conference_id(home_team)
        and _has_nonempty_conference_id(away_team)
    ):
        return None

    home_team_id, home_team_name = _resolve_espn_team_identity(
        profile, home_team, "home.team"
    )
    away_team_id, away_team_name = _resolve_espn_team_identity(
        profile, away_team, "away.team"
    )

    neutral_raw = comp.get("neutralSite", False)
    is_neutral = neutral_raw if isinstance(neutral_raw, bool) else False

    if status is GameStatus.FINAL:
        raw_period = status_obj.get("period")
        period = _parse_int_str(raw_period, "espn.status.period")
        if period < profile.regulation_periods:
            raise AdapterValidationError(
                f"ESPN FINAL event {raw_event_id} has invalid period={period} "
                f"(expected >= {profile.regulation_periods})"
            )
        overtime_periods = max(0, period - profile.regulation_periods)
        home_score: int | None = _parse_int_str(home_comp.get("score"), "espn.home.score")
        away_score: int | None = _parse_int_str(away_comp.get("score"), "espn.away.score")
    else:
        overtime_periods = 0
        home_score = None
        away_score = None

    game = GameRecord(
        league_id=profile.league_id,
        game_id=f"{profile.game_id_prefix}{raw_event_id}",
        season=season,
        tipoff_utc=tipoff_utc,
        status=status,
        home_team_id=home_team_id,
        home_team_name=home_team_name,
        away_team_id=away_team_id,
        away_team_name=away_team_name,
        is_neutral_site=is_neutral,
        home_score=home_score,
        away_score=away_score,
        overtime_periods=overtime_periods,
        updated_at_utc=fetched_at_utc,
    )
    return raw_event_id, game


def parse_espn_scoreboard_payload(
    *,
    payload_json: str,
    league_config: LeagueConfig,
    season: str,
    fetched_at_utc: datetime,
    require_regular_season: bool,
) -> tuple[tuple[tuple[str, GameRecord], ...], list[AdapterWarning], int]:
    """Parse ESPN NBA/NCAAB /scoreboard JSON, filtering season/D1 and discarding invalid rows."""
    profile = _get_espn_profile(league_config)
    expected_end_year = _season_end_year(season)
    root = _require_mapping(json.loads(payload_json), "espn.scoreboard")
    events = root.get("events")
    if not isinstance(events, list):
        raise AdapterValidationError("ESPN /scoreboard payload missing events list")

    parsed: list[tuple[str, GameRecord]] = []
    warnings: list[AdapterWarning] = []
    discarded = 0
    for idx, event_raw in enumerate(events):
        try:
            result = _parse_scoreboard_event(
                profile=profile,
                event_raw=event_raw,
                root=root,
                season=season,
                expected_end_year=expected_end_year,
                fetched_at_utc=fetched_at_utc,
                require_regular_season=require_regular_season,
            )
            if result is not None:
                parsed.append(result)
        except (
            AdapterValidationError,
            CanonicalTeamNotFoundError,
            InvalidAsOfUtcError,
            ValidationError,
            ValueError,
        ) as exc:
            discarded += 1
            warnings.append(
                AdapterWarning(
                    code=WarningCode.MALFORMED_UPSTREAM_RECORD,
                    provider=ExternalProvider.NBA_API,
                    message=f"Discarded ESPN scoreboard event[{idx}]: {exc}"[:500],
                )
            )
    return tuple(parsed), warnings, discarded


def _extract_stats_map(team_entry: Mapping[str, object]) -> dict[str, str]:
    stats_list = team_entry.get("statistics")
    if not isinstance(stats_list, list):
        raise AdapterValidationError("ESPN summary team entry missing statistics list")
    stats_map: dict[str, str] = {}
    for item in stats_list:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        val = item.get("displayValue")
        if isinstance(name, str) and name.strip() and val is not None:
            stats_map[name.strip()] = str(val).strip()
    return stats_map


def _build_box_from_espn_team(
    *,
    profile: _EspnLeagueProfile,
    team_entry: Mapping[str, object],
    game: GameRecord,
    is_home: bool,
) -> TeamBoxScoreRecord:
    team_info = _require_mapping(team_entry.get("team"), "espn.summary.team")
    expected_team_id = game.home_team_id if is_home else game.away_team_id
    opponent_id = game.away_team_id if is_home else game.home_team_id
    points = game.home_score if is_home else game.away_score

    if profile.league_id is LeagueId.NBA:
        canon = resolve_nba_by_espn_tricode(str(team_info.get("abbreviation", "")))
        if canon.api_basketball_team_id != expected_team_id:
            raise AdapterValidationError(
                f"ESPN summary team {canon.espn_tricode!r} ({canon.api_basketball_team_id}) "
                f"does not match game {game.game_id!r} expected {expected_team_id}"
            )
    else:
        resolved_team_id = _resolve_ncaab_team_id(team_info, "summary.team")
        if resolved_team_id != expected_team_id:
            raise AdapterValidationError(
                f"ESPN summary team {resolved_team_id!r} "
                f"does not match game {game.game_id!r} expected {expected_team_id}"
            )

    if points is None:
        raise AdapterValidationError(f"FINAL game {game.game_id!r} missing score")

    stats = _extract_stats_map(team_entry)
    fgm, fga = _parse_made_attempted(
        stats.get("fieldGoalsMade-fieldGoalsAttempted", ""),
        "fieldGoalsMade-fieldGoalsAttempted",
    )
    fg3m, fg3a = _parse_made_attempted(
        stats.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted", ""),
        "threePointFieldGoalsMade-threePointFieldGoalsAttempted",
    )
    ftm, fta = _parse_made_attempted(
        stats.get("freeThrowsMade-freeThrowsAttempted", ""),
        "freeThrowsMade-freeThrowsAttempted",
    )
    raw_turnovers = stats.get("totalTurnovers")
    if raw_turnovers is None:
        raw_turnovers = stats.get("turnovers")

    return TeamBoxScoreRecord(
        league_id=profile.league_id,
        game_id=game.game_id,
        tipoff_utc=game.tipoff_utc,
        team_id=expected_team_id,
        opponent_team_id=opponent_id,
        is_home=is_home,
        points=points,
        fgm=fgm,
        fga=fga,
        fg3m=fg3m,
        fg3a=fg3a,
        ftm=ftm,
        fta=fta,
        orb=_parse_int_str(stats.get("offensiveRebounds"), "offensiveRebounds"),
        drb=_parse_int_str(stats.get("defensiveRebounds"), "defensiveRebounds"),
        reb=_parse_int_str(stats.get("totalRebounds"), "totalRebounds"),
        assists=_parse_int_str(stats.get("assists"), "assists"),
        steals=_parse_int_str(stats.get("steals"), "steals"),
        blocks=_parse_int_str(stats.get("blocks"), "blocks"),
        turnovers=_parse_int_str(raw_turnovers, "totalTurnovers"),
        personal_fouls=_parse_int_str(stats.get("fouls"), "fouls"),
    )


def parse_espn_summary_payload(
    *,
    payload_json: str,
    league_config: LeagueConfig,
    game: GameRecord,
) -> tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]:
    """Parse ESPN NBA/NCAAB /summary JSON into validated (home_box, away_box) records."""
    profile = _get_espn_profile(league_config)
    if game.league_id is not profile.league_id:
        raise AdapterValidationError(
            f"ESPN summary game league mismatch: {game.league_id.value!r} != "
            f"{profile.league_id.value!r}"
        )
    root = _require_mapping(json.loads(payload_json), "espn.summary")
    boxscore = _require_mapping(root.get("boxscore"), "espn.summary.boxscore")
    teams = boxscore.get("teams")
    if not isinstance(teams, list) or len(teams) != 2:
        raise AdapterValidationError(
            f"Expected exactly 2 teams in ESPN summary for {game.game_id!r}"
        )

    home_entry: Mapping[str, object] | None = None
    away_entry: Mapping[str, object] | None = None
    for item in teams:
        t_map = _require_mapping(item, "espn.summary.team_entry")
        side = str(t_map.get("homeAway", "")).strip().lower()
        if side == "home":
            home_entry = t_map
        elif side == "away":
            away_entry = t_map
        else:
            raise AdapterValidationError(f"Invalid ESPN summary homeAway={side!r}")
    if home_entry is None or away_entry is None:
        raise AdapterValidationError(
            f"ESPN summary for {game.game_id!r} must include one home and one away team"
        )

    try:
        home_box = _build_box_from_espn_team(
            profile=profile, team_entry=home_entry, game=game, is_home=True
        )
        away_box = _build_box_from_espn_team(
            profile=profile, team_entry=away_entry, game=game, is_home=False
        )
    except ValidationError as exc:
        raise AdapterValidationError(
            f"Invalid ESPN box score for {game.game_id!r}: {exc}"
        ) from exc
    return home_box, away_box


class EspnStatsIngestor:
    """Day-by-day NBA/NCAAB schedule and box-score ingestor backed by ESPN public JSON."""

    def __init__(
        self,
        *,
        cache_store: SQLiteCacheStore,
        stats_repo: StatsHistoryRepository,
        daily_limit: int,
        http_client: ResilientHttpClient | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        self._cache_store = cache_store
        self._stats_repo = stats_repo
        self._daily_limit = daily_limit
        self._http_client = http_client
        self._clock_fn = clock_fn

    def _remaining_daily_budget(self) -> int:
        usage_date = validate_as_of_utc(self._clock_fn()).strftime("%Y-%m-%d")
        used = self._cache_store.count_usage(
            provider=ExternalProvider.NBA_API,
            usage_date_utc=usage_date,
        )
        return max(0, self._daily_limit - used)

    def _has_fresh_cache(
        self,
        endpoint: str,
        params: Mapping[str, str | int],
    ) -> bool:
        cache_key, _ = SQLiteCacheStore.build_cache_key(
            provider=ExternalProvider.NBA_API,
            sanitized_endpoint=endpoint,
            sanitized_params=params,
        )
        cached = self._cache_store.get_cached(cache_key)
        if cached is None:
            return False
        now = validate_as_of_utc(self._clock_fn())
        return now < cached.fetched_at_utc + timedelta(seconds=cached.ttl_seconds)

    def _scoreboard_ttl(self, day: date, league_config: LeagueConfig) -> int:
        today_utc = validate_as_of_utc(self._clock_fn()).date()
        if day < today_utc - timedelta(days=1):
            return HISTORICAL_IMMUTABLE_TTL_SECONDS
        return league_config.cache_ttl_seconds

    def ingest_schedule(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
        dates: Sequence[date],
        from_cache_only: bool = False,
    ) -> IngestionBatchReport:
        """Upsert only non-FINAL NBA/NCAAB games from ESPN /scoreboard for requested dates."""
        profile = _get_espn_profile(league_config)
        unique_dates = sorted(set(dates))
        if not unique_dates:
            raise AdapterValidationError("dates must contain at least one calendar date")

        warnings: list[AdapterWarning] = []
        http_calls = 0
        upserted = 0
        discarded = 0
        hard_cap_blocked = False
        cache_hits = 0

        for day in unique_dates:
            params = _build_scoreboard_params(profile, day)
            if from_cache_only:
                cache_key, _ = SQLiteCacheStore.build_cache_key(
                    provider=ExternalProvider.NBA_API,
                    sanitized_endpoint=profile.scoreboard_endpoint,
                    sanitized_params=params,
                )
                cached = self._cache_store.get_cached(cache_key)
                if cached is None:
                    continue
                cache_hits += 1
                payload_json = cached.payload_json
                fetched_at_utc = cached.fetched_at_utc
            else:
                if self._http_client is None:
                    raise AdapterValidationError(
                        "HTTP client is required for live ESPN schedule ingestion"
                    )
                raw = self._http_client.get_json(
                    endpoint=profile.scoreboard_endpoint,
                    params=params,
                    ttl_seconds=self._scoreboard_ttl(day, league_config),
                )
                warnings.extend(_convert_warnings(raw.warning_items))
                if not raw.from_cache:
                    http_calls += 1
                if raw.hard_cap_blocked:
                    hard_cap_blocked = True
                payload_json = raw.payload_json
                fetched_at_utc = raw.fetched_at_utc

            entries, parse_warnings, day_discarded = parse_espn_scoreboard_payload(
                payload_json=payload_json,
                league_config=league_config,
                season=season,
                fetched_at_utc=fetched_at_utc,
                require_regular_season=False,
            )
            warnings.extend(parse_warnings)
            discarded += day_discarded
            non_final = [game for _eid, game in entries if game.status is not GameStatus.FINAL]
            if non_final:
                upserted += self._stats_repo.upsert_games(
                    league_id=profile.league_id,
                    games=non_final,
                )

        if from_cache_only and cache_hits == 0:
            raise CacheEntryNotFoundError(
                f"No cached ESPN /scoreboard entries found for {profile.league_id.value} "
                f"dates {unique_dates[0].isoformat()}..{unique_dates[-1].isoformat()}"
            )

        return IngestionBatchReport(
            league_id=profile.league_id,
            season=season,
            provider=ExternalProvider.NBA_API,
            from_cache_only=from_cache_only,
            http_calls_made=http_calls,
            games_upserted=upserted,
            box_score_pairs_upserted=0,
            records_discarded=discarded,
            tipoff_fallback_count=0,
            remaining_missing_box_scores=0,
            hard_cap_blocked=hard_cap_blocked,
            partial=hard_cap_blocked,
            warnings=tuple(warnings),
        )

    def ingest_history(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
        start_date: date,
        end_date: date,
        max_calls: int,
        from_cache_only: bool = False,
    ) -> IngestionBatchReport:
        """Ingest FINAL NBA/NCAAB games and box scores day by day under daily hard caps."""
        profile = _get_espn_profile(league_config)
        if start_date > end_date:
            raise AdapterValidationError(
                f"start_date {start_date.isoformat()} must be <= end_date {end_date.isoformat()}"
            )
        if max_calls <= 0:
            raise AdapterValidationError(f"max_calls must be > 0, got {max_calls}")
        if not from_cache_only and self._http_client is None:
            raise AdapterValidationError(
                "HTTP client is required for live ESPN historical ingestion"
            )

        completed_ids = set(
            list_completed_game_ids_with_box_scores(
                db_path=self._cache_store.db_path,
                league_id=profile.league_id,
                season=season,
            )
        )
        warnings: list[AdapterWarning] = []
        http_calls = 0
        network_calls_used = 0
        pairs_upserted = 0
        discarded = 0
        remaining_pending = 0
        hard_cap_blocked = False
        partial = False
        budget = max_calls

        if not from_cache_only:
            remaining_cap = self._remaining_daily_budget()
            if remaining_cap == 0:
                warnings.append(
                    AdapterWarning(
                        code=WarningCode.DAILY_HARD_CAP_REACHED,
                        provider=ExternalProvider.NBA_API,
                        message=(
                            f"Daily hard cap reached for nba_api/ESPN "
                            f"({self._daily_limit}/{self._daily_limit})."
                        ),
                    )
                )
                return IngestionBatchReport(
                    league_id=profile.league_id,
                    season=season,
                    provider=ExternalProvider.NBA_API,
                    from_cache_only=False,
                    http_calls_made=0,
                    games_upserted=0,
                    box_score_pairs_upserted=0,
                    records_discarded=0,
                    tipoff_fallback_count=0,
                    remaining_missing_box_scores=0,
                    hard_cap_blocked=True,
                    partial=True,
                    warnings=tuple(warnings),
                )
            budget = min(max_calls, remaining_cap)

        day_count = (end_date - start_date).days + 1
        days = [start_date + timedelta(days=offset) for offset in range(day_count)]
        stop_loop = False

        for day in days:
            if stop_loop:
                break
            sb_params = _build_scoreboard_params(profile, day)
            if from_cache_only:
                sb_key, _ = SQLiteCacheStore.build_cache_key(
                    provider=ExternalProvider.NBA_API,
                    sanitized_endpoint=profile.scoreboard_endpoint,
                    sanitized_params=sb_params,
                )
                sb_cached = self._cache_store.get_cached(sb_key)
                if sb_cached is None:
                    continue
                sb_payload = sb_cached.payload_json
                sb_fetched = sb_cached.fetched_at_utc
            else:
                if (
                    not self._has_fresh_cache(profile.scoreboard_endpoint, sb_params)
                    and network_calls_used >= budget
                ):
                    partial = True
                    hard_cap_blocked = hard_cap_blocked or (
                        self._remaining_daily_budget() == 0
                    )
                    break
                assert self._http_client is not None
                try:
                    raw_sb = self._http_client.get_json(
                        endpoint=profile.scoreboard_endpoint,
                        params=sb_params,
                        ttl_seconds=self._scoreboard_ttl(day, league_config),
                    )
                except DailyHardCapExceededError as exc:
                    hard_cap_blocked = True
                    partial = True
                    warnings.append(
                        AdapterWarning(
                            code=WarningCode.DAILY_HARD_CAP_REACHED,
                            provider=ExternalProvider.NBA_API,
                            message=str(exc)[:500],
                        )
                    )
                    break
                warnings.extend(_convert_warnings(raw_sb.warning_items))
                if not raw_sb.from_cache:
                    http_calls += 1
                    network_calls_used += 1
                if raw_sb.hard_cap_blocked:
                    hard_cap_blocked = True
                    partial = True
                    break
                sb_payload = raw_sb.payload_json
                sb_fetched = raw_sb.fetched_at_utc

            entries, sb_warnings, sb_discarded = parse_espn_scoreboard_payload(
                payload_json=sb_payload,
                league_config=league_config,
                season=season,
                fetched_at_utc=sb_fetched,
                require_regular_season=True,
            )
            warnings.extend(sb_warnings)
            discarded += sb_discarded

            finals = [
                (event_id, game)
                for event_id, game in entries
                if game.status is GameStatus.FINAL and game.game_id not in completed_ids
            ]
            for idx, (event_id, game) in enumerate(finals):
                sum_params: dict[str, str | int] = {"event": event_id}
                if from_cache_only:
                    sum_key, _ = SQLiteCacheStore.build_cache_key(
                        provider=ExternalProvider.NBA_API,
                        sanitized_endpoint=profile.summary_endpoint,
                        sanitized_params=sum_params,
                    )
                    sum_cached = self._cache_store.get_cached(sum_key)
                    if sum_cached is None:
                        remaining_pending += 1
                        continue
                    sum_payload = sum_cached.payload_json
                else:
                    if (
                        not self._has_fresh_cache(profile.summary_endpoint, sum_params)
                        and network_calls_used >= budget
                    ):
                        remaining_pending += len(finals) - idx
                        partial = True
                        hard_cap_blocked = hard_cap_blocked or (
                            self._remaining_daily_budget() == 0
                        )
                        stop_loop = True
                        break
                    assert self._http_client is not None
                    try:
                        raw_sum = self._http_client.get_json(
                            endpoint=profile.summary_endpoint,
                            params=sum_params,
                            ttl_seconds=HISTORICAL_IMMUTABLE_TTL_SECONDS,
                        )
                    except DailyHardCapExceededError as exc:
                        remaining_pending += len(finals) - idx
                        hard_cap_blocked = True
                        partial = True
                        warnings.append(
                            AdapterWarning(
                                code=WarningCode.DAILY_HARD_CAP_REACHED,
                                provider=ExternalProvider.NBA_API,
                                message=str(exc)[:500],
                            )
                        )
                        stop_loop = True
                        break
                    warnings.extend(_convert_warnings(raw_sum.warning_items))
                    if not raw_sum.from_cache:
                        http_calls += 1
                        network_calls_used += 1
                    if raw_sum.hard_cap_blocked:
                        remaining_pending += len(finals) - idx
                        hard_cap_blocked = True
                        partial = True
                        stop_loop = True
                        break
                    sum_payload = raw_sum.payload_json

                try:
                    box_pair = parse_espn_summary_payload(
                        payload_json=sum_payload,
                        league_config=league_config,
                        game=game,
                    )
                    self._stats_repo.upsert_game_box_scores(
                        league_id=profile.league_id,
                        game=game,
                        box_scores=box_pair,
                    )
                    pairs_upserted += 1
                    completed_ids.add(game.game_id)
                except (
                    AdapterValidationError,
                    CanonicalTeamNotFoundError,
                    ValidationError,
                    ValueError,
                ) as exc:
                    discarded += 1
                    warnings.append(
                        AdapterWarning(
                            code=WarningCode.MALFORMED_UPSTREAM_RECORD,
                            provider=ExternalProvider.NBA_API,
                            message=(
                                f"Discarded ESPN summary for {game.game_id}: {exc}"
                            )[:500],
                        )
                    )

        if from_cache_only and remaining_pending > 0:
            partial = True

        return IngestionBatchReport(
            league_id=profile.league_id,
            season=season,
            provider=ExternalProvider.NBA_API,
            from_cache_only=from_cache_only,
            http_calls_made=http_calls,
            games_upserted=pairs_upserted,
            box_score_pairs_upserted=pairs_upserted,
            records_discarded=discarded,
            tipoff_fallback_count=0,
            remaining_missing_box_scores=remaining_pending,
            hard_cap_blocked=hard_cap_blocked,
            partial=partial,
            warnings=tuple(warnings),
        )


__all__ = [
    "ESPN_NBA_BASE_URL",
    "ESPN_NCAAB_GROUPS",
    "ESPN_NCAAB_LIMIT",
    "ESPN_NCAAB_SCOREBOARD_ENDPOINT",
    "ESPN_NCAAB_SUMMARY_ENDPOINT",
    "ESPN_SCOREBOARD_ENDPOINT",
    "ESPN_SUMMARY_ENDPOINT",
    "HISTORICAL_IMMUTABLE_TTL_SECONDS",
    "EspnStatsIngestor",
    "parse_espn_scoreboard_payload",
    "parse_espn_summary_payload",
]
