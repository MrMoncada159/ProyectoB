"""Single-call bulk NBA historical ingestor using stats.nba.com /leaguegamelog."""

from collections.abc import Callable, Mapping
from datetime import date, datetime, timezone
import json
import math
import re

from pydantic import ValidationError

from backend.adapters.clock import utc_now
from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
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
from backend.pipeline.api_basketball_ingestor import parse_api_basketball_games_payload
from backend.pipeline.canonical_teams import resolve_nba_by_stats_id
from backend.pipeline.contracts import IngestionBatchReport
from backend.pipeline.db_queries import list_games_for_season
from backend.pipeline.exceptions import (
    CacheEntryNotFoundError,
    CanonicalTeamNotFoundError,
)

NBA_STATS_HEADERS: dict[str, str] = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.nba.com",
    "Referer": "https://www.nba.com/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "x-nba-stats-origin": "stats",
    "x-nba-stats-token": "true",
}

_SEASON_FULL_RE = re.compile(r"^(\d{4})-(\d{4})$")
_SEASON_SHORT_RE = re.compile(r"^(\d{4})-(\d{2})$")


def normalize_nba_season(season: str) -> str:
    """Convert '2024-2025' or '2024-25' into stats.nba.com 'YYYY-YY' format."""
    cleaned = season.strip()
    full_match = _SEASON_FULL_RE.match(cleaned)
    if full_match:
        start_yr = int(full_match.group(1))
        end_yr = int(full_match.group(2))
        if end_yr != start_yr + 1:
            raise AdapterValidationError(f"Invalid NBA season span: {season!r}")
        return f"{start_yr}-{end_yr % 100:02d}"
    short_match = _SEASON_SHORT_RE.match(cleaned)
    if short_match:
        start_yr = int(short_match.group(1))
        end_two = int(short_match.group(2))
        if end_two != (start_yr + 1) % 100:
            raise AdapterValidationError(f"Invalid NBA season span: {season!r}")
        return cleaned
    raise AdapterValidationError(
        f"Invalid NBA season format {season!r} (expected YYYY-YYYY or YYYY-YY)"
    )


def _extract_result_rows(payload_json: str) -> list[dict[str, object]]:
    root: object = json.loads(payload_json)
    if not isinstance(root, dict):
        raise AdapterValidationError("Expected JSON object for /leaguegamelog")
    result_sets = root.get("resultSets")
    if not isinstance(result_sets, list) or not result_sets:
        raise AdapterValidationError("/leaguegamelog payload missing resultSets")
    first = result_sets[0]
    if not isinstance(first, dict):
        raise AdapterValidationError("/leaguegamelog resultSets[0] must be object")
    headers = first.get("headers")
    row_set = first.get("rowSet")
    if (
        not isinstance(headers, list)
        or not all(isinstance(h, str) for h in headers)
        or not isinstance(row_set, list)
    ):
        raise AdapterValidationError("/leaguegamelog missing valid headers/rowSet")
    rows: list[dict[str, object]] = []
    for raw_row in row_set:
        if not isinstance(raw_row, list) or len(raw_row) != len(headers):
            raise AdapterValidationError("/leaguegamelog row width mismatch")
        rows.append(dict(zip(headers, raw_row, strict=True)))
    return rows


def _row_int(row: Mapping[str, object], key: str, *, fallback_key: str | None = None) -> int:
    value = row.get(key)
    if value is None and fallback_key is not None:
        value = row.get(fallback_key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise AdapterValidationError(f"Expected int for /leaguegamelog.{key}, got {value!r}")
    return value


def _row_str(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    if value is None:
        raise AdapterValidationError(f"Missing required /leaguegamelog.{key}")
    text = str(value).strip()
    if not text:
        raise AdapterValidationError(f"Empty /leaguegamelog.{key}")
    return text


def _compute_overtime_periods(row: Mapping[str, object]) -> int:
    raw_min = row.get("MIN")
    if not isinstance(raw_min, (int, float)) or isinstance(raw_min, bool):
        raise AdapterValidationError(f"Invalid MIN value in /leaguegamelog: {raw_min!r}")
    min_val = float(raw_min)
    if not math.isfinite(min_val) or min_val < 235.0:
        raise AdapterValidationError(f"Anomalous NBA team minutes: {min_val!r}")
    overtime_periods = max(0, round((min_val - 240.0) / 25.0))
    if overtime_periods > 10 or abs((240.0 + 25.0 * overtime_periods) - min_val) > 8.0:
        raise AdapterValidationError(
            f"Inconsistent NBA team minutes {min_val!r} for OT={overtime_periods}"
        )
    return overtime_periods


def _parse_game_date(raw_date: str) -> date:
    date_part = raw_date.split("T", 1)[0].strip()
    return date.fromisoformat(date_part)


def _matchup_side(matchup: str) -> bool:
    if " vs. " in matchup:
        return True
    if " @ " in matchup:
        return False
    raise AdapterValidationError(f"Unrecognized MATCHUP marker: {matchup!r}")


def _build_box_score(
    *,
    row: Mapping[str, object],
    game_id: str,
    tipoff_utc: datetime,
    team_id: str,
    opponent_team_id: str,
    is_home: bool,
) -> TeamBoxScoreRecord:
    return TeamBoxScoreRecord(
        league_id=LeagueId.NBA,
        game_id=game_id,
        tipoff_utc=tipoff_utc,
        team_id=team_id,
        opponent_team_id=opponent_team_id,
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
        turnovers=_row_int(row, "TOV", fallback_key="TO"),
        personal_fouls=_row_int(row, "PF"),
    )


def _reconcile_reference(
    *,
    refs_by_teams: Mapping[tuple[str, str], list[GameRecord]],
    home_team_id: str,
    away_team_id: str,
    game_date: date,
    home_pts: int,
    away_pts: int,
) -> GameRecord | None:
    candidates = refs_by_teams.get((home_team_id, away_team_id), [])
    matches: list[GameRecord] = []
    for ref in candidates:
        if abs((ref.tipoff_utc.date() - game_date).days) > 1:
            continue
        if (
            ref.home_score is not None
            and ref.away_score is not None
            and (ref.home_score != home_pts or ref.away_score != away_pts)
        ):
            continue
        matches.append(ref)
    if len(matches) == 1:
        return matches[0]
    return None


class NbaLeagueGameLogIngestor:
    """Fetches a full NBA regular season in one /leaguegamelog call and persists atomically."""

    def __init__(
        self,
        *,
        cache_store: SQLiteCacheStore,
        stats_repo: StatsHistoryRepository,
        http_client: ResilientHttpClient | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        self._cache_store = cache_store
        self._stats_repo = stats_repo
        self._http_client = http_client
        self._clock_fn = clock_fn

    def _load_api_basketball_references(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
    ) -> dict[tuple[str, str], list[GameRecord]]:
        refs_by_id: dict[str, GameRecord] = {}
        cache_key, _ = SQLiteCacheStore.build_cache_key(
            provider=ExternalProvider.API_BASKETBALL,
            sanitized_endpoint="/games",
            sanitized_params={"league": league_config.stats_league_id, "season": season},
        )
        cached = self._cache_store.get_cached(cache_key)
        if cached is not None:
            parsed_games, _warnings, _discarded = parse_api_basketball_games_payload(
                payload_json=cached.payload_json,
                league_config=league_config,
                season=season,
                fetched_at_utc=cached.fetched_at_utc,
            )
            for game in parsed_games:
                refs_by_id[game.game_id] = game
        for stored in list_games_for_season(
            db_path=self._cache_store.db_path,
            league_id=LeagueId.NBA,
            season=season,
        ):
            refs_by_id.setdefault(stored.game_id, stored)

        index: dict[tuple[str, str], list[GameRecord]] = {}
        for game in refs_by_id.values():
            index.setdefault((game.home_team_id, game.away_team_id), []).append(game)
        return index

    def ingest_season(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
        season_type: str = "Regular Season",
        from_cache_only: bool = False,
    ) -> IngestionBatchReport:
        """Ingest and validate all complete NBA games from /leaguegamelog."""
        if league_config.league_id is not LeagueId.NBA:
            raise UnsupportedProviderForLeagueError(
                f"NbaLeagueGameLogIngestor supports only 'nba', got "
                f"{league_config.league_id.value!r}"
            )
        nba_season = normalize_nba_season(season)
        params: dict[str, str | int] = {
            "Counter": 0,
            "DateFrom": "",
            "DateTo": "",
            "Direction": "ASC",
            "LeagueID": "00",
            "PlayerOrTeam": "T",
            "Season": nba_season,
            "SeasonType": season_type,
            "Sorter": "DATE",
        }
        warnings: list[AdapterWarning] = []
        if from_cache_only:
            cache_key, _ = SQLiteCacheStore.build_cache_key(
                provider=ExternalProvider.NBA_API,
                sanitized_endpoint="/leaguegamelog",
                sanitized_params=params,
            )
            cached = self._cache_store.get_cached(cache_key)
            if cached is None:
                raise CacheEntryNotFoundError(
                    f"No cached NBA_API /leaguegamelog entry for season {nba_season}"
                )
            payload_json = cached.payload_json
            fetched_at_utc = cached.fetched_at_utc
            http_calls = 0
            hard_cap_blocked = False
        else:
            if self._http_client is None:
                raise AdapterValidationError(
                    "HTTP client is required for live NBA_API /leaguegamelog ingestion"
                )
            raw = self._http_client.get_json(
                endpoint="/leaguegamelog",
                params=params,
                headers=NBA_STATS_HEADERS,
                ttl_seconds=league_config.cache_ttl_seconds,
            )
            payload_json = raw.payload_json
            fetched_at_utc = raw.fetched_at_utc
            http_calls = 0 if raw.from_cache else 1
            hard_cap_blocked = raw.hard_cap_blocked
            warnings.extend(
                AdapterWarning(
                    code=WarningCode(code_str),
                    provider=ExternalProvider.NBA_API,
                    message=msg[:500],
                )
                for code_str, msg in raw.warning_items
            )

        rows = _extract_result_rows(payload_json)
        grouped: dict[str, list[dict[str, object]]] = {}
        for row in rows:
            try:
                gid = _row_str(row, "GAME_ID")
            except AdapterValidationError as exc:
                warnings.append(
                    AdapterWarning(
                        code=WarningCode.MALFORMED_UPSTREAM_RECORD,
                        provider=ExternalProvider.NBA_API,
                        message=f"Discarded /leaguegamelog row without GAME_ID: {exc}"[:500],
                    )
                )
                continue
            grouped.setdefault(gid, []).append(row)

        refs_by_teams = self._load_api_basketball_references(
            league_config=league_config,
            season=season,
        )
        pairs_upserted = 0
        discarded = 0
        tipoff_fallback_count = 0

        for nba_game_id, game_rows in sorted(grouped.items()):
            try:
                if len(game_rows) != 2:
                    raise AdapterValidationError(
                        f"Expected 2 rows for GAME_ID={nba_game_id!r}, got {len(game_rows)}"
                    )
                side_0 = _matchup_side(_row_str(game_rows[0], "MATCHUP"))
                side_1 = _matchup_side(_row_str(game_rows[1], "MATCHUP"))
                if side_0 == side_1:
                    raise AdapterValidationError(
                        f"Ambiguous home/away markers for GAME_ID={nba_game_id!r}"
                    )
                home_row, away_row = (
                    (game_rows[0], game_rows[1]) if side_0 else (game_rows[1], game_rows[0])
                )
                home_canon = resolve_nba_by_stats_id(_row_str(home_row, "TEAM_ID"))
                away_canon = resolve_nba_by_stats_id(_row_str(away_row, "TEAM_ID"))
                home_ot = _compute_overtime_periods(home_row)
                away_ot = _compute_overtime_periods(away_row)
                if home_ot != away_ot:
                    raise AdapterValidationError(
                        f"Mismatched overtime periods ({home_ot} vs {away_ot})"
                    )
                home_pts = _row_int(home_row, "PTS")
                away_pts = _row_int(away_row, "PTS")
                game_date = _parse_game_date(_row_str(home_row, "GAME_DATE"))
                matched_ref = _reconcile_reference(
                    refs_by_teams=refs_by_teams,
                    home_team_id=home_canon.api_basketball_team_id,
                    away_team_id=away_canon.api_basketball_team_id,
                    game_date=game_date,
                    home_pts=home_pts,
                    away_pts=away_pts,
                )
                if matched_ref is not None:
                    resolved_game_id = matched_ref.game_id
                    tipoff_utc = matched_ref.tipoff_utc
                else:
                    resolved_game_id = nba_game_id
                    tipoff_utc = datetime(
                        game_date.year,
                        game_date.month,
                        game_date.day,
                        23,
                        0,
                        0,
                        tzinfo=timezone.utc,
                    )
                    tipoff_fallback_count += 1

                game_record = GameRecord(
                    league_id=LeagueId.NBA,
                    game_id=resolved_game_id,
                    season=season,
                    tipoff_utc=tipoff_utc,
                    status=GameStatus.FINAL,
                    home_team_id=home_canon.api_basketball_team_id,
                    home_team_name=home_canon.canonical_name,
                    away_team_id=away_canon.api_basketball_team_id,
                    away_team_name=away_canon.canonical_name,
                    is_neutral_site=False,
                    home_score=home_pts,
                    away_score=away_pts,
                    overtime_periods=home_ot,
                    updated_at_utc=fetched_at_utc,
                )
                home_box = _build_box_score(
                    row=home_row,
                    game_id=resolved_game_id,
                    tipoff_utc=tipoff_utc,
                    team_id=home_canon.api_basketball_team_id,
                    opponent_team_id=away_canon.api_basketball_team_id,
                    is_home=True,
                )
                away_box = _build_box_score(
                    row=away_row,
                    game_id=resolved_game_id,
                    tipoff_utc=tipoff_utc,
                    team_id=away_canon.api_basketball_team_id,
                    opponent_team_id=home_canon.api_basketball_team_id,
                    is_home=False,
                )
                self._stats_repo.upsert_game_box_scores(
                    league_id=LeagueId.NBA,
                    game=game_record,
                    box_scores=(home_box, away_box),
                )
                pairs_upserted += 1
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
                            f"Discarded /leaguegamelog game {nba_game_id}: {exc}"
                        )[:500],
                    )
                )

        return IngestionBatchReport(
            league_id=LeagueId.NBA,
            season=season,
            provider=ExternalProvider.NBA_API,
            from_cache_only=from_cache_only,
            http_calls_made=http_calls,
            games_upserted=pairs_upserted,
            box_score_pairs_upserted=pairs_upserted,
            records_discarded=discarded,
            tipoff_fallback_count=tipoff_fallback_count,
            remaining_missing_box_scores=0,
            hard_cap_blocked=hard_cap_blocked,
            partial=hard_cap_blocked,
            warnings=tuple(warnings),
        )


__all__ = [
    "NBA_STATS_HEADERS",
    "NbaLeagueGameLogIngestor",
    "normalize_nba_season",
]
