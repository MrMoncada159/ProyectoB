"""Resumable batch ingestor for API-Basketball schedules and historical box scores."""

from collections.abc import Callable, Mapping
from datetime import datetime
import json

from pydantic import SecretStr, ValidationError

from backend.adapters.clock import parse_upstream_utc, utc_now
from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    InvalidAsOfUtcError,
    SecretConfigurationError,
)
from backend.adapters.http_client import ResilientHttpClient
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_api_basketball import _STATUS_MAP
from backend.adapters.stats_contracts import (
    AdapterWarning,
    GameRecord,
    GameStatus,
    TeamBoxScoreRecord,
    WarningCode,
)
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.leagues import LeagueConfig, LeagueId
from backend.pipeline.canonical_teams import resolve_nba_by_api_basketball_id
from backend.pipeline.contracts import IngestionBatchReport
from backend.pipeline.db_queries import (
    list_completed_game_ids_with_box_scores,
    list_final_games_missing_box_scores,
)
from backend.pipeline.exceptions import (
    CacheEntryNotFoundError,
    CanonicalTeamNotFoundError,
)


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


def _convert_warnings(
    warning_items: tuple[tuple[str, str], ...],
    provider: ExternalProvider,
) -> list[AdapterWarning]:
    return [
        AdapterWarning(
            code=WarningCode(code_str),
            provider=provider,
            message=message[:500],
        )
        for code_str, message in warning_items
    ]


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

    if league_config.league_id is LeagueId.NBA:
        home_entry = resolve_nba_by_api_basketball_id(home_team_id)
        away_entry = resolve_nba_by_api_basketball_id(away_team_id)
        home_team_name = home_entry.canonical_name
        away_team_name = away_entry.canonical_name
    else:
        home_team_name = _require_str(home_team, "name", "game.teams.home")
        away_team_name = _require_str(away_team, "name", "game.teams.away")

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
        home_team_name=home_team_name,
        away_team_id=away_team_id,
        away_team_name=away_team_name,
        is_neutral_site=is_neutral_raw,
        home_score=home_score,
        away_score=away_score,
        overtime_periods=overtime_periods,
        updated_at_utc=fetched_at_utc,
    )


def _extract_api_basketball_errors(root: Mapping[str, object]) -> AdapterWarning | None:
    raw_errors = root.get("errors")
    if raw_errors is None:
        return None
    if isinstance(raw_errors, (dict, list)) and len(raw_errors) == 0:
        return None
    if isinstance(raw_errors, str) and not raw_errors.strip():
        return None
    serialized = json.dumps(raw_errors, ensure_ascii=True, sort_keys=True)
    return AdapterWarning(
        code=WarningCode.MALFORMED_UPSTREAM_RECORD,
        provider=ExternalProvider.API_BASKETBALL,
        message=f"API-Basketball upstream error: {serialized}"[:500],
    )


def parse_api_basketball_games_payload(
    *,
    payload_json: str,
    league_config: LeagueConfig,
    season: str,
    fetched_at_utc: datetime,
) -> tuple[tuple[GameRecord, ...], list[AdapterWarning], int]:
    """Parse API-Basketball /games JSON, discarding malformed or non-NBA franchise rows."""
    root = _require_mapping(json.loads(payload_json), "api_basketball root")
    response_items = root.get("response")
    if not isinstance(response_items, list):
        raise AdapterValidationError("API-Basketball /games response must be a list")

    games: list[GameRecord] = []
    warnings: list[AdapterWarning] = []
    err_warning = _extract_api_basketball_errors(root)
    if err_warning is not None:
        warnings.append(err_warning)
    discarded = 0
    for idx, item in enumerate(response_items):
        try:
            games.append(
                _parse_game_item(item, league_config, season, fetched_at_utc)
            )
        except (
            AdapterValidationError,
            CanonicalTeamNotFoundError,
            InvalidAsOfUtcError,
            ValidationError,
        ) as exc:
            discarded += 1
            warnings.append(
                AdapterWarning(
                    code=WarningCode.MALFORMED_UPSTREAM_RECORD,
                    provider=ExternalProvider.API_BASKETBALL,
                    message=(
                        f"Discarded game at index {idx} for "
                        f"{league_config.league_id.value}: {exc}"
                    )[:500],
                )
            )
    return tuple(games), warnings, discarded


def _parse_enriched_box_item(
    item_raw: object,
    league_config: LeagueConfig,
    game: GameRecord,
) -> TeamBoxScoreRecord:
    item = _require_mapping(item_raw, "team_stats")
    team_obj = _require_mapping(item.get("team"), "team_stats.team")
    fg = _require_mapping(item.get("field_goals"), "team_stats.field_goals")
    fg3 = _require_mapping(item.get("threepoint_goals"), "team_stats.threepoint_goals")
    ft = _require_mapping(item.get("freethrows_goals"), "team_stats.freethrows_goals")
    reb = _require_mapping(item.get("rebounds"), "team_stats.rebounds")

    team_id = str(team_obj.get("id", "")).strip()
    if team_id not in (game.home_team_id, game.away_team_id):
        raise AdapterValidationError(
            f"team_stats team.id {team_id!r} does not match game {game.game_id!r} "
            f"({game.home_team_id!r} vs {game.away_team_id!r})"
        )

    raw_is_home = item.get("is_home")
    if isinstance(raw_is_home, bool):
        is_home = raw_is_home
    elif raw_is_home is None:
        is_home = team_id == game.home_team_id
    else:
        raise AdapterValidationError("team_stats.is_home must be boolean or null")

    raw_opponent = str(team_obj.get("opponent_id", "")).strip()
    if raw_opponent:
        opponent_id = raw_opponent
    else:
        opponent_id = game.away_team_id if is_home else game.home_team_id

    game_obj_raw = item.get("game")
    if isinstance(game_obj_raw, dict) and isinstance(game_obj_raw.get("date"), str):
        raw_date = game_obj_raw["date"].strip()
        tipoff_utc = parse_upstream_utc(raw_date) if raw_date else game.tipoff_utc
    else:
        tipoff_utc = game.tipoff_utc

    raw_points = item.get("points")
    if raw_points is None:
        parent_pts = game.home_score if is_home else game.away_score
        if parent_pts is None:
            raise AdapterValidationError(
                f"Missing points for game {game.game_id!r} team {team_id!r}"
            )
        points = parent_pts
    elif isinstance(raw_points, int) and not isinstance(raw_points, bool):
        points = raw_points
    else:
        raise AdapterValidationError(f"Invalid points value: {raw_points!r}")

    return TeamBoxScoreRecord(
        league_id=league_config.league_id,
        game_id=game.game_id,
        tipoff_utc=tipoff_utc,
        team_id=team_id,
        opponent_team_id=opponent_id,
        is_home=is_home,
        points=points,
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


def parse_enriched_box_scores_payload(
    *,
    payload_json: str,
    league_config: LeagueConfig,
    game: GameRecord,
) -> tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]:
    """Parse API-Basketball /games/statistics/teams enriching missing fields from game."""
    root = _require_mapping(json.loads(payload_json), "api_basketball root")
    err_warning = _extract_api_basketball_errors(root)
    response_items = root.get("response")
    if not isinstance(response_items, list) or len(response_items) != 2:
        if err_warning is not None:
            raise AdapterValidationError(err_warning.message)
        raise AdapterValidationError(
            f"Expected exactly 2 team box scores for game_id={game.game_id!r}"
        )

    try:
        first = _parse_enriched_box_item(response_items[0], league_config, game)
        second = _parse_enriched_box_item(response_items[1], league_config, game)
    except (InvalidAsOfUtcError, ValidationError) as exc:
        raise AdapterValidationError(
            f"Invalid box score payload for game_id={game.game_id!r}: {exc}"
        ) from exc

    if first.is_home == second.is_home:
        raise AdapterValidationError(
            f"Box scores for {game.game_id!r} must include one home and one away team"
        )
    if (
        first.team_id != second.opponent_team_id
        or second.team_id != first.opponent_team_id
    ):
        raise AdapterValidationError(
            f"Box score opponent mismatch for {game.game_id!r}"
        )

    home_box, away_box = (first, second) if first.is_home else (second, first)
    return home_box, away_box


class ApiBasketballIngestor:
    """Budget-enforced, resumable API-Basketball ingestor supporting cache-only mode."""

    def __init__(
        self,
        *,
        cache_store: SQLiteCacheStore,
        stats_repo: StatsHistoryRepository,
        daily_limit: int,
        http_client: ResilientHttpClient | None = None,
        api_key: SecretStr | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        self._cache_store = cache_store
        self._stats_repo = stats_repo
        self._daily_limit = daily_limit
        self._http_client = http_client
        self._api_key = api_key
        self._clock_fn = clock_fn

    def _auth_headers(self) -> dict[str, str]:
        if self._api_key is None or not self._api_key.get_secret_value().strip():
            raise SecretConfigurationError("API_BASKETBALL_KEY must be non-empty")
        return {"x-apisports-key": self._api_key.get_secret_value()}

    def _load_games_feed(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
        from_cache_only: bool,
    ) -> tuple[tuple[GameRecord, ...], list[AdapterWarning], int, int, bool]:
        params: dict[str, str | int] = {
            "league": league_config.stats_league_id,
            "season": season,
        }
        if from_cache_only:
            cache_key, _ = SQLiteCacheStore.build_cache_key(
                provider=ExternalProvider.API_BASKETBALL,
                sanitized_endpoint="/games",
                sanitized_params=params,
            )
            cached = self._cache_store.get_cached(cache_key)
            if cached is None:
                raise CacheEntryNotFoundError(
                    f"No cached API-Basketball /games entry for "
                    f"{league_config.league_id.value} season {season}"
                )
            games, warnings, discarded = parse_api_basketball_games_payload(
                payload_json=cached.payload_json,
                league_config=league_config,
                season=season,
                fetched_at_utc=cached.fetched_at_utc,
            )
            return games, warnings, discarded, 0, False

        if self._http_client is None:
            raise SecretConfigurationError("HTTP client is required for live API-Basketball ingestion")
        raw = self._http_client.get_json(
            endpoint="/games",
            params=params,
            headers=self._auth_headers(),
            ttl_seconds=league_config.cache_ttl_seconds,
        )
        games, parse_warnings, discarded = parse_api_basketball_games_payload(
            payload_json=raw.payload_json,
            league_config=league_config,
            season=season,
            fetched_at_utc=raw.fetched_at_utc,
        )
        warnings = _convert_warnings(raw.warning_items, ExternalProvider.API_BASKETBALL)
        warnings.extend(parse_warnings)
        http_calls = 0 if raw.from_cache else 1
        return games, warnings, discarded, http_calls, raw.hard_cap_blocked

    def ingest_schedule(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
        from_cache_only: bool = False,
    ) -> IngestionBatchReport:
        """Upsert only non-FINAL games so FeatureBuilder never sees orphan FINAL rows."""
        games, warnings, discarded, http_calls, hard_cap_blocked = self._load_games_feed(
            league_config=league_config,
            season=season,
            from_cache_only=from_cache_only,
        )
        non_final = [game for game in games if game.status is not GameStatus.FINAL]
        upserted = (
            self._stats_repo.upsert_games(
                league_id=league_config.league_id,
                games=non_final,
            )
            if non_final
            else 0
        )
        return IngestionBatchReport(
            league_id=league_config.league_id,
            season=season,
            provider=ExternalProvider.API_BASKETBALL,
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

    def _remaining_daily_budget(self) -> int:
        usage_date = self._clock_fn().strftime("%Y-%m-%d")
        used = self._cache_store.count_usage(
            provider=ExternalProvider.API_BASKETBALL,
            usage_date_utc=usage_date,
        )
        return max(0, self._daily_limit - used)

    def _collect_pending_finals(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
        feed_games: tuple[GameRecord, ...],
    ) -> list[GameRecord]:
        completed = list_completed_game_ids_with_box_scores(
            db_path=self._cache_store.db_path,
            league_id=league_config.league_id,
            season=season,
        )
        pending_by_id: dict[str, GameRecord] = {}
        for game in feed_games:
            if game.status is GameStatus.FINAL and game.game_id not in completed:
                pending_by_id[game.game_id] = game
        for orphan in list_final_games_missing_box_scores(
            db_path=self._cache_store.db_path,
            league_id=league_config.league_id,
            season=season,
        ):
            pending_by_id.setdefault(orphan.game_id, orphan)
        return sorted(
            pending_by_id.values(),
            key=lambda g: (g.tipoff_utc, g.game_id),
        )

    def ingest_history(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
        max_calls: int,
        from_cache_only: bool = False,
    ) -> IngestionBatchReport:
        """Fetch missing box scores in resumable chronological batches under daily hard caps."""
        if max_calls <= 0:
            raise AdapterValidationError(f"max_calls must be > 0, got {max_calls}")

        games, warnings, discarded, http_calls, games_cap_blocked = self._load_games_feed(
            league_config=league_config,
            season=season,
            from_cache_only=from_cache_only,
        )
        pending = self._collect_pending_finals(
            league_config=league_config,
            season=season,
            feed_games=games,
        )

        pairs_upserted = 0
        hard_cap_blocked = games_cap_blocked
        partial = games_cap_blocked
        network_calls_used = 0
        processed_ids: set[str] = set()

        if from_cache_only:
            for game in pending:
                params: dict[str, str | int] = {"id": game.game_id}
                cache_key, _ = SQLiteCacheStore.build_cache_key(
                    provider=ExternalProvider.API_BASKETBALL,
                    sanitized_endpoint="/games/statistics/teams",
                    sanitized_params=params,
                )
                cached = self._cache_store.get_cached(cache_key)
                if cached is None:
                    continue
                try:
                    box_pair = parse_enriched_box_scores_payload(
                        payload_json=cached.payload_json,
                        league_config=league_config,
                        game=game,
                    )
                    self._stats_repo.upsert_game_box_scores(
                        league_id=league_config.league_id,
                        game=game,
                        box_scores=box_pair,
                    )
                    pairs_upserted += 1
                    processed_ids.add(game.game_id)
                except (AdapterValidationError, ValidationError) as exc:
                    discarded += 1
                    warnings.append(
                        AdapterWarning(
                            code=WarningCode.MALFORMED_UPSTREAM_RECORD,
                            provider=ExternalProvider.API_BASKETBALL,
                            message=(
                                f"Discarded cached box score for {game.game_id}: {exc}"
                            )[:500],
                        )
                    )
            remaining = len([g for g in pending if g.game_id not in processed_ids])
            return IngestionBatchReport(
                league_id=league_config.league_id,
                season=season,
                provider=ExternalProvider.API_BASKETBALL,
                from_cache_only=True,
                http_calls_made=0,
                games_upserted=pairs_upserted,
                box_score_pairs_upserted=pairs_upserted,
                records_discarded=discarded,
                tipoff_fallback_count=0,
                remaining_missing_box_scores=remaining,
                hard_cap_blocked=False,
                partial=remaining > 0,
                warnings=tuple(warnings),
            )

        if self._http_client is None:
            raise SecretConfigurationError(
                "HTTP client is required for live API-Basketball box-score ingestion"
            )
        headers = self._auth_headers()
        remaining_cap = self._remaining_daily_budget()
        if pending and remaining_cap == 0:
            warnings.append(
                AdapterWarning(
                    code=WarningCode.DAILY_HARD_CAP_REACHED,
                    provider=ExternalProvider.API_BASKETBALL,
                    message=(
                        f"Daily hard cap reached for API-Basketball "
                        f"({self._daily_limit}/{self._daily_limit}); "
                        f"{len(pending)} games remain pending."
                    ),
                )
            )
            return IngestionBatchReport(
                league_id=league_config.league_id,
                season=season,
                provider=ExternalProvider.API_BASKETBALL,
                from_cache_only=False,
                http_calls_made=http_calls,
                games_upserted=0,
                box_score_pairs_upserted=0,
                records_discarded=discarded,
                tipoff_fallback_count=0,
                remaining_missing_box_scores=len(pending),
                hard_cap_blocked=True,
                partial=True,
                warnings=tuple(warnings),
            )

        budget = min(max_calls, remaining_cap)
        for idx, game in enumerate(pending):
            if network_calls_used >= budget:
                partial = True
                hard_cap_blocked = hard_cap_blocked or (self._remaining_daily_budget() == 0)
                break
            try:
                raw = self._http_client.get_json(
                    endpoint="/games/statistics/teams",
                    params={"id": game.game_id},
                    headers=headers,
                    ttl_seconds=league_config.cache_ttl_seconds,
                )
            except DailyHardCapExceededError as exc:
                hard_cap_blocked = True
                partial = True
                warnings.append(
                    AdapterWarning(
                        code=WarningCode.DAILY_HARD_CAP_REACHED,
                        provider=ExternalProvider.API_BASKETBALL,
                        message=str(exc)[:500],
                    )
                )
                break

            warnings.extend(
                _convert_warnings(raw.warning_items, ExternalProvider.API_BASKETBALL)
            )
            if not raw.from_cache:
                http_calls += 1
                network_calls_used += 1
            if raw.hard_cap_blocked:
                hard_cap_blocked = True
                partial = True
                break

            try:
                box_pair = parse_enriched_box_scores_payload(
                    payload_json=raw.payload_json,
                    league_config=league_config,
                    game=game,
                )
                self._stats_repo.upsert_game_box_scores(
                    league_id=league_config.league_id,
                    game=game,
                    box_scores=box_pair,
                )
                pairs_upserted += 1
                processed_ids.add(game.game_id)
            except (AdapterValidationError, ValidationError) as exc:
                discarded += 1
                warnings.append(
                    AdapterWarning(
                        code=WarningCode.MALFORMED_UPSTREAM_RECORD,
                        provider=ExternalProvider.API_BASKETBALL,
                        message=(
                            f"Discarded box score for {game.game_id} "
                            f"(item {idx + 1}/{len(pending)}): {exc}"
                        )[:500],
                    )
                )

        remaining_missing = len(
            [g for g in pending if g.game_id not in processed_ids]
        )
        if remaining_missing > 0 and discarded == 0:
            partial = True
        return IngestionBatchReport(
            league_id=league_config.league_id,
            season=season,
            provider=ExternalProvider.API_BASKETBALL,
            from_cache_only=False,
            http_calls_made=http_calls,
            games_upserted=pairs_upserted,
            box_score_pairs_upserted=pairs_upserted,
            records_discarded=discarded,
            tipoff_fallback_count=0,
            remaining_missing_box_scores=remaining_missing,
            hard_cap_blocked=hard_cap_blocked,
            partial=partial,
            warnings=tuple(warnings),
        )


__all__ = [
    "ApiBasketballIngestor",
    "parse_api_basketball_games_payload",
    "parse_enriched_box_scores_payload",
]
