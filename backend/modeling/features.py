"""Strictly causal feature engineering with completion buffer and league isolation."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import math

from backend.adapters.clock import format_utc_iso, validate_as_of_utc
from backend.adapters.stats_contracts import GameRecord, GameStatus, TeamBoxScoreRecord
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.leagues import LeagueConfig
from backend.modeling.arenas import compute_travel_context
from backend.modeling.contracts import (
    BACK_TO_BACK_HOURS,
    DEFAULT_OPP_FG3_PCT_FALLBACK,
    DEFAULT_RECENCY_HALF_LIFE_GAMES,
    DEFAULT_SOS_RIDGE_ALPHA,
    DEFAULT_THREE_PT_LUCK_PRIOR_ATTEMPTS,
    GAME_COMPLETION_BUFFER,
    LEAGUE_REFERENCE_MIN_TEAM_GAMES,
    THREE_IN_FOUR_WINDOW,
    LeagueReference,
    MatchupFeatures,
    MatchupFeaturesV2,
    MatchupFeaturesV3,
    MissingReason,
    ModelHyperparams,
    TargetGame,
    TeamFeatureSnapshot,
    TeamV2Snapshot,
    TeamV3Snapshot,
    WindowStats,
)
from backend.modeling.exceptions import (
    DataLeakageError,
    FeatureComputationError,
    LeagueIsolationError,
)
from backend.modeling.sos import RawSosRowV3, solve_causal_sos_raw


@dataclass(frozen=True, slots=True)
class _TeamGameMetrics:
    game_id: str
    team_id: str
    opponent_team_id: str
    home_team_id: str
    is_home: bool
    is_neutral_site: bool
    tipoff_utc: datetime
    efg_pct: float
    tov_pct: float
    orb_pct: float
    drb_pct: float
    ftr: float
    opp_efg_pct: float
    opp_tov_pct: float
    opp_ftr: float
    three_par: float
    opp_three_par: float
    opp_fg3_pct: float
    pace: float
    ortg: float
    drtg: float
    points: int
    opp_points: int
    poss_game: float
    fg3m: int
    fg3a: int
    opp_fg3m: int
    opp_fg3a: int


def _possessions(box: TeamBoxScoreRecord) -> float:
    return float(box.fga) + 0.44 * float(box.fta) - float(box.orb) + float(box.turnovers)


def _compute_team_game_metrics(
    *,
    team: TeamBoxScoreRecord,
    opp: TeamBoxScoreRecord,
    overtime_periods: int,
    regulation_minutes: int,
    home_team_id: str | None = None,
    is_neutral_site: bool = False,
) -> _TeamGameMetrics:
    poss_team = _possessions(team)
    poss_opp = _possessions(opp)
    poss_game = 0.5 * (poss_team + poss_opp)
    if poss_game <= 0.0:
        raise FeatureComputationError(
            f"Non-positive possessions ({poss_game!r}) in game {team.game_id!r}"
        )

    actual_minutes = float(regulation_minutes + 5 * overtime_periods)
    pace = poss_game * float(regulation_minutes) / actual_minutes
    ortg = 100.0 * float(team.points) / poss_game
    drtg = 100.0 * float(opp.points) / poss_game

    tov_denom_team = float(team.fga) + 0.44 * float(team.fta) + float(team.turnovers)
    tov_denom_opp = float(opp.fga) + 0.44 * float(opp.fta) + float(opp.turnovers)
    orb_denom = team.orb + opp.drb
    drb_denom = team.drb + opp.orb

    if tov_denom_team <= 0.0 or tov_denom_opp <= 0.0:
        raise FeatureComputationError(
            f"Non-positive TOV% denominator in game {team.game_id!r}"
        )
    if orb_denom == 0 or drb_denom == 0:
        raise FeatureComputationError(
            f"Zero rebound denominator in game {team.game_id!r} for team {team.team_id!r}"
        )

    opp_three_par = float(opp.fg3a) / float(opp.fga)
    if opp.fg3a > 0:
        opp_fg3_pct = min(1.0, max(0.0, float(opp.fg3m) / float(opp.fg3a)))
    else:
        opp_fg3_pct = DEFAULT_OPP_FG3_PCT_FALLBACK

    resolved_home_id = (
        home_team_id
        if home_team_id is not None
        else (team.team_id if team.is_home else opp.team_id)
    )
    return _TeamGameMetrics(
        game_id=team.game_id,
        team_id=team.team_id,
        opponent_team_id=opp.team_id,
        home_team_id=resolved_home_id,
        is_home=team.is_home,
        is_neutral_site=is_neutral_site,
        tipoff_utc=team.tipoff_utc,
        efg_pct=(float(team.fgm) + 0.5 * float(team.fg3m)) / float(team.fga),
        tov_pct=float(team.turnovers) / tov_denom_team,
        orb_pct=float(team.orb) / float(orb_denom),
        drb_pct=float(team.drb) / float(drb_denom),
        ftr=float(team.ftm) / float(team.fga),
        opp_efg_pct=(float(opp.fgm) + 0.5 * float(opp.fg3m)) / float(opp.fga),
        opp_tov_pct=float(opp.turnovers) / tov_denom_opp,
        opp_ftr=float(opp.ftm) / float(opp.fga),
        three_par=float(team.fg3a) / float(team.fga),
        opp_three_par=opp_three_par,
        opp_fg3_pct=opp_fg3_pct,
        pace=pace,
        ortg=ortg,
        drtg=drtg,
        points=team.points,
        opp_points=opp.points,
        poss_game=poss_game,
        fg3m=team.fg3m,
        fg3a=team.fg3a,
        opp_fg3m=opp.fg3m,
        opp_fg3a=opp.fg3a,
    )


def _weighted_decay_avg(
    rows: list[_TeamGameMetrics],
    attr_getter: Callable[[_TeamGameMetrics], float],
    half_life_games: float,
) -> float:
    recent = list(reversed(rows))
    weights = [0.5 ** (idx / half_life_games) for idx in range(len(recent))]
    weight_sum = math.fsum(weights)
    return (
        math.fsum(w * attr_getter(row) for w, row in zip(weights, recent, strict=True))
        / weight_sum
    )


def _weighted_window(
    rows: list[_TeamGameMetrics],
    window_games: int,
) -> WindowStats:
    recent = list(reversed(rows[-window_games:]))
    half_life = window_games / 2.0
    weights = [0.5 ** (idx / half_life) for idx in range(len(recent))]
    weight_sum = math.fsum(weights)

    def _wavg(values: list[float]) -> float:
        return math.fsum(w * v for w, v in zip(weights, values, strict=True)) / weight_sum

    return WindowStats(
        window_games=window_games,
        games_used=len(recent),
        half_life_games=half_life,
        efg_pct=_wavg([r.efg_pct for r in recent]),
        tov_pct=_wavg([r.tov_pct for r in recent]),
        orb_pct=_wavg([r.orb_pct for r in recent]),
        drb_pct=_wavg([r.drb_pct for r in recent]),
        ftr=_wavg([r.ftr for r in recent]),
        opp_efg_pct=_wavg([r.opp_efg_pct for r in recent]),
        opp_tov_pct=_wavg([r.opp_tov_pct for r in recent]),
        opp_ftr=_wavg([r.opp_ftr for r in recent]),
        three_par=_wavg([r.three_par for r in recent]),
        pace=_wavg([r.pace for r in recent]),
        ortg=_wavg([r.ortg for r in recent]),
        drtg=_wavg([r.drtg for r in recent]),
    )


def _build_team_snapshot(
    *,
    league_config: LeagueConfig,
    team_id: str,
    team_rows: list[_TeamGameMetrics],
    target_tipoff_utc: datetime,
) -> TeamFeatureSnapshot:
    games_available = len(team_rows)
    complete = games_available >= league_config.min_games_played

    if complete:
        short_built = _weighted_window(team_rows, league_config.rolling_games_short)
        long_built = _weighted_window(team_rows, league_config.rolling_games_long)
        short_win: WindowStats | None = short_built
        long_win: WindowStats | None = long_built
        long_full = long_built.games_used == long_built.window_games
    else:
        short_win = None
        long_win = None
        long_full = False

    if games_available > 0:
        last_tipoff = team_rows[-1].tipoff_utc
        computed_rest = (target_tipoff_utc - last_tipoff).total_seconds() / 3600.0
        rest_hours: float | None = computed_rest
        is_b2b = computed_rest < BACK_TO_BACK_HOURS
        recent_count = sum(
            1
            for row in team_rows
            if timedelta(0) < (target_tipoff_utc - row.tipoff_utc) <= THREE_IN_FOUR_WINDOW
        )
        is_3in4 = recent_count >= 2
    else:
        rest_hours = None
        is_b2b = False
        is_3in4 = False

    return TeamFeatureSnapshot(
        league_id=league_config.league_id,
        team_id=team_id,
        games_available=games_available,
        critical_data_complete=complete,
        short=short_win,
        long=long_win,
        long_window_full=long_full,
        rest_hours=rest_hours,
        is_back_to_back=is_b2b,
        is_three_in_four=is_3in4,
    )


def _pair_and_compute_metrics(
    *,
    games: tuple[GameRecord, ...],
    box_scores: tuple[TeamBoxScoreRecord, ...],
    league_config: LeagueConfig,
    data_cutoff_utc: datetime,
) -> tuple[list[_TeamGameMetrics], dict[str, list[_TeamGameMetrics]]]:
    games_by_id: dict[str, GameRecord] = {}
    for game in games:
        if game.league_id is not league_config.league_id:
            raise LeagueIsolationError(
                f"Cross-league game {game.game_id!r}: "
                f"{game.league_id.value!r} != {league_config.league_id.value!r}"
            )
        if game.status is not GameStatus.FINAL:
            raise DataLeakageError(
                f"Non-FINAL game {game.game_id!r} returned by repository"
            )
        if game.tipoff_utc >= data_cutoff_utc:
            raise DataLeakageError(
                f"Game {game.game_id!r} tipoff_utc={format_utc_iso(game.tipoff_utc)} "
                f">= data_cutoff_utc={format_utc_iso(data_cutoff_utc)}"
            )
        games_by_id[game.game_id] = game

    boxes_by_game: dict[str, list[TeamBoxScoreRecord]] = {}
    for box in box_scores:
        if box.league_id is not league_config.league_id:
            raise LeagueIsolationError(
                f"Cross-league box score {box.game_id!r}/{box.team_id!r}: "
                f"{box.league_id.value!r} != {league_config.league_id.value!r}"
            )
        if box.tipoff_utc >= data_cutoff_utc:
            raise DataLeakageError(
                f"Box score {box.game_id!r}/{box.team_id!r} "
                f"tipoff_utc={format_utc_iso(box.tipoff_utc)} "
                f">= data_cutoff_utc={format_utc_iso(data_cutoff_utc)}"
            )
        if box.game_id not in games_by_id:
            raise FeatureComputationError(
                f"Orphan box score for game {box.game_id!r} without matching FINAL game"
            )
        boxes_by_game.setdefault(box.game_id, []).append(box)

    all_metrics: list[_TeamGameMetrics] = []
    by_team: dict[str, list[_TeamGameMetrics]] = {}
    for game in games:
        pair = boxes_by_game.get(game.game_id)
        if pair is None or len(pair) != 2:
            raise FeatureComputationError(
                f"Game {game.game_id!r} requires exactly 2 box scores, got "
                f"{0 if pair is None else len(pair)}"
            )
        first, second = pair
        if first.is_home == second.is_home:
            raise FeatureComputationError(
                f"Game {game.game_id!r} box scores must have one home and one away row"
            )
        home_box, away_box = (first, second) if first.is_home else (second, first)
        if (
            home_box.team_id != game.home_team_id
            or away_box.team_id != game.away_team_id
            or home_box.tipoff_utc != game.tipoff_utc
            or away_box.tipoff_utc != game.tipoff_utc
        ):
            raise FeatureComputationError(
                f"Box scores do not match game metadata for {game.game_id!r}"
            )

        home_metrics = _compute_team_game_metrics(
            team=home_box,
            opp=away_box,
            overtime_periods=game.overtime_periods,
            regulation_minutes=league_config.regulation_minutes,
            home_team_id=game.home_team_id,
            is_neutral_site=game.is_neutral_site,
        )
        away_metrics = _compute_team_game_metrics(
            team=away_box,
            opp=home_box,
            overtime_periods=game.overtime_periods,
            regulation_minutes=league_config.regulation_minutes,
            home_team_id=game.home_team_id,
            is_neutral_site=game.is_neutral_site,
        )
        all_metrics.extend((home_metrics, away_metrics))
        by_team.setdefault(home_metrics.team_id, []).append(home_metrics)
        by_team.setdefault(away_metrics.team_id, []).append(away_metrics)

    for rows in by_team.values():
        rows.sort(key=lambda item: (item.tipoff_utc, item.game_id))

    return all_metrics, by_team


def _build_team_v2_snapshot(
    *,
    team_rows: list[_TeamGameMetrics],
    sos_rating: tuple[float, float, float],
    long_window_games: int,
    recency_half_life_games: float,
    travel_km: float,
    abs_tz_shift: float,
    road_trip_length: int,
) -> TeamV2Snapshot:
    long_slice = team_rows[-long_window_games:]
    long_half_life = long_window_games / 2.0
    return TeamV2Snapshot(
        ortg_sos=sos_rating[0],
        drtg_sos=sos_rating[1],
        pace_sos=sos_rating[2],
        ortg_fast=_weighted_decay_avg(team_rows, lambda r: r.ortg, recency_half_life_games),
        drtg_fast=_weighted_decay_avg(team_rows, lambda r: r.drtg, recency_half_life_games),
        pace_fast=_weighted_decay_avg(team_rows, lambda r: r.pace, recency_half_life_games),
        efg_fast=_weighted_decay_avg(team_rows, lambda r: r.efg_pct, recency_half_life_games),
        tov_fast=_weighted_decay_avg(team_rows, lambda r: r.tov_pct, recency_half_life_games),
        orb_fast=_weighted_decay_avg(team_rows, lambda r: r.orb_pct, recency_half_life_games),
        drb_fast=_weighted_decay_avg(team_rows, lambda r: r.drb_pct, recency_half_life_games),
        ftr_fast=_weighted_decay_avg(team_rows, lambda r: r.ftr, recency_half_life_games),
        opp_three_par=_weighted_decay_avg(
            long_slice, lambda r: r.opp_three_par, long_half_life
        ),
        opp_fg3_pct=_weighted_decay_avg(
            long_slice, lambda r: r.opp_fg3_pct, long_half_life
        ),
        travel_km=travel_km,
        abs_tz_shift=abs_tz_shift,
        road_trip_length=road_trip_length,
    )


def _compute_three_pt_luck(
    *,
    fg3m_total: int,
    fg3a_total: int,
    poss_total: float,
    lg_fg3_pct: float,
    prior_attempts: float = DEFAULT_THREE_PT_LUCK_PRIOR_ATTEMPTS,
) -> float:
    if fg3a_total <= 0:
        return 0.0
    raw_pct = float(fg3m_total) / float(fg3a_total)
    shrunk_pct = (float(fg3m_total) + prior_attempts * lg_fg3_pct) / (
        float(fg3a_total) + prior_attempts
    )
    luck = (raw_pct - shrunk_pct) * (float(fg3a_total) / max(poss_total, 1.0)) * 300.0
    return min(50.0, max(-50.0, luck))


def _build_team_v3_snapshot(
    *,
    team_rows: list[_TeamGameMetrics],
    lg_fg3_pct: float,
) -> TeamV3Snapshot:
    fg3m_sum = sum(r.fg3m for r in team_rows)
    fg3a_sum = sum(r.fg3a for r in team_rows)
    opp_fg3m_sum = sum(r.opp_fg3m for r in team_rows)
    opp_fg3a_sum = sum(r.opp_fg3a for r in team_rows)
    poss_sum = math.fsum(r.poss_game for r in team_rows)
    return TeamV3Snapshot(
        off_3p_luck=_compute_three_pt_luck(
            fg3m_total=fg3m_sum,
            fg3a_total=fg3a_sum,
            poss_total=poss_sum,
            lg_fg3_pct=lg_fg3_pct,
        ),
        def_3p_luck=_compute_three_pt_luck(
            fg3m_total=opp_fg3m_sum,
            fg3a_total=opp_fg3a_sum,
            poss_total=poss_sum,
            lg_fg3_pct=lg_fg3_pct,
        ),
    )


class FeatureBuilder:
    """Strictly causal matchup feature builder isolated to a single league."""

    def __init__(
        self,
        *,
        repository: StatsHistoryRepository,
        league_config: LeagueConfig,
        sos_ridge_alpha: float = DEFAULT_SOS_RIDGE_ALPHA,
        recency_half_life_games: float = DEFAULT_RECENCY_HALF_LIFE_GAMES,
        include_v2_features: bool = True,
        sos_margin_cap: float | None = None,
        three_pt_luck_weight: float = 0.0,
        include_v3_features: bool = True,
    ) -> None:
        if not math.isfinite(sos_ridge_alpha) or sos_ridge_alpha <= 0.0:
            raise ValueError(
                f"sos_ridge_alpha must be finite and > 0, got {sos_ridge_alpha!r}"
            )
        if not math.isfinite(recency_half_life_games) or not (
            0.5 < recency_half_life_games <= 20.0
        ):
            raise ValueError(
                "recency_half_life_games must be finite and in (0.5, 20.0], "
                f"got {recency_half_life_games!r}"
            )
        if sos_margin_cap is not None and (
            not math.isfinite(sos_margin_cap) or not (10.0 <= sos_margin_cap <= 60.0)
        ):
            raise ValueError(
                f"sos_margin_cap must be finite and in [10.0, 60.0], got {sos_margin_cap!r}"
            )
        if not math.isfinite(three_pt_luck_weight) or not (
            0.0 <= three_pt_luck_weight <= 1.0
        ):
            raise ValueError(
                "three_pt_luck_weight must be finite and in [0.0, 1.0], "
                f"got {three_pt_luck_weight!r}"
            )
        self._repository = repository
        self._league_config = league_config
        self._sos_ridge_alpha = sos_ridge_alpha
        self._recency_half_life_games = recency_half_life_games
        self._include_v2_features = include_v2_features
        self._sos_margin_cap = sos_margin_cap
        self._three_pt_luck_weight = three_pt_luck_weight
        self._include_v3_features = include_v3_features

    @classmethod
    def from_hyperparams(
        cls,
        *,
        repository: StatsHistoryRepository,
        league_config: LeagueConfig,
        hyperparams: ModelHyperparams,
    ) -> "FeatureBuilder":
        """Build a FeatureBuilder aligned exactly with a fitted model's hyperparameters."""
        return cls(
            repository=repository,
            league_config=league_config,
            sos_ridge_alpha=hyperparams.sos_ridge_alpha,
            recency_half_life_games=hyperparams.recency_half_life_games,
            sos_margin_cap=hyperparams.sos_margin_cap,
            three_pt_luck_weight=hyperparams.three_pt_luck_weight,
        )

    def build_matchup_features(
        self,
        *,
        target: TargetGame,
        as_of_utc: datetime,
    ) -> MatchupFeatures:
        """Compute causal matchup features strictly prior to as_of_utc - 4h."""
        validated_as_of = validate_as_of_utc(as_of_utc)
        if target.league_id is not self._league_config.league_id:
            raise LeagueIsolationError(
                f"Target game {target.game_id!r} belongs to "
                f"{target.league_id.value!r}, not {self._league_config.league_id.value!r}"
            )
        if validated_as_of > target.tipoff_utc:
            raise DataLeakageError(
                f"Cannot project game {target.game_id!r} after tipoff: "
                f"as_of_utc={format_utc_iso(validated_as_of)} > "
                f"tipoff_utc={format_utc_iso(target.tipoff_utc)}"
            )

        data_cutoff_utc = validated_as_of - GAME_COMPLETION_BUFFER
        games = self._repository.list_completed_games(
            league_id=self._league_config.league_id,
            as_of_utc=data_cutoff_utc,
            season=target.season,
        )
        box_scores = self._repository.list_team_box_scores(
            league_id=self._league_config.league_id,
            as_of_utc=data_cutoff_utc,
            season=target.season,
        )

        all_metrics, by_team = _pair_and_compute_metrics(
            games=games,
            box_scores=box_scores,
            league_config=self._league_config,
            data_cutoff_utc=data_cutoff_utc,
        )

        home_rows = by_team.get(target.home_team_id, [])
        away_rows = by_team.get(target.away_team_id, [])

        home_snapshot = _build_team_snapshot(
            league_config=self._league_config,
            team_id=target.home_team_id,
            team_rows=home_rows,
            target_tipoff_utc=target.tipoff_utc,
        )
        away_snapshot = _build_team_snapshot(
            league_config=self._league_config,
            team_id=target.away_team_id,
            team_rows=away_rows,
            target_tipoff_utc=target.tipoff_utc,
        )

        if len(all_metrics) >= LEAGUE_REFERENCE_MIN_TEAM_GAMES:
            count = float(len(all_metrics))
            league_ref: LeagueReference | None = LeagueReference(
                lg_pace=math.fsum(r.pace for r in all_metrics) / count,
                lg_ortg=math.fsum(r.ortg for r in all_metrics) / count,
                lg_three_par=math.fsum(r.three_par for r in all_metrics) / count,
                team_games_used=len(all_metrics),
            )
        else:
            league_ref = None

        reasons: list[MissingReason] = []
        if not home_snapshot.critical_data_complete:
            reasons.append(MissingReason.HOME_INSUFFICIENT_GAMES)
        if not away_snapshot.critical_data_complete:
            reasons.append(MissingReason.AWAY_INSUFFICIENT_GAMES)
        if home_snapshot.rest_hours is None:
            reasons.append(MissingReason.HOME_NO_PREVIOUS_GAME)
        if away_snapshot.rest_hours is None:
            reasons.append(MissingReason.AWAY_NO_PREVIOUS_GAME)
        if league_ref is None:
            reasons.append(MissingReason.LEAGUE_REFERENCE_UNAVAILABLE)

        v2_features: MatchupFeaturesV2 | None = None
        v3_features: MatchupFeaturesV3 | None = None
        if not reasons and self._include_v2_features and league_ref is not None:
            total_fg3m = sum(row.fg3m for row in all_metrics)
            total_fg3a = sum(row.fg3a for row in all_metrics)
            lg_fg3_pct = (
                min(1.0, max(0.0, float(total_fg3m) / float(total_fg3a)))
                if total_fg3a > 0
                else DEFAULT_OPP_FG3_PCT_FALLBACK
            )
            sos_rows: list[RawSosRowV3] = [
                (
                    row.game_id,
                    row.tipoff_utc,
                    row.team_id,
                    row.opponent_team_id,
                    row.is_home,
                    row.is_neutral_site,
                    row.ortg,
                    row.pace,
                    float(row.points),
                    float(row.opp_points),
                    row.poss_game,
                    row.fg3m,
                    row.fg3a,
                )
                for row in all_metrics
            ]
            sos_ratings = solve_causal_sos_raw(
                sos_rows,
                lg_ortg=league_ref.lg_ortg,
                lg_pace=league_ref.lg_pace,
                ridge_alpha=self._sos_ridge_alpha,
                margin_cap=self._sos_margin_cap,
                three_pt_luck_weight=self._three_pt_luck_weight,
                lg_fg3_pct=lg_fg3_pct,
            )
            travel_ctx = compute_travel_context(
                league_id=self._league_config.league_id,
                home_team_id=target.home_team_id,
                away_team_id=target.away_team_id,
                is_neutral_site=target.is_neutral_site,
                home_prev_games=[
                    (r.home_team_id, r.is_home, r.is_neutral_site) for r in home_rows
                ],
                away_prev_games=[
                    (r.home_team_id, r.is_home, r.is_neutral_site) for r in away_rows
                ],
            )
            v2_features = MatchupFeaturesV2(
                sos_ridge_alpha=self._sos_ridge_alpha,
                recency_half_life_games=self._recency_half_life_games,
                home=_build_team_v2_snapshot(
                    team_rows=home_rows,
                    sos_rating=sos_ratings[target.home_team_id],
                    long_window_games=self._league_config.rolling_games_long,
                    recency_half_life_games=self._recency_half_life_games,
                    travel_km=travel_ctx.home.travel_km,
                    abs_tz_shift=travel_ctx.home.abs_tz_shift,
                    road_trip_length=travel_ctx.home.road_trip_length,
                ),
                away=_build_team_v2_snapshot(
                    team_rows=away_rows,
                    sos_rating=sos_ratings[target.away_team_id],
                    long_window_games=self._league_config.rolling_games_long,
                    recency_half_life_games=self._recency_half_life_games,
                    travel_km=travel_ctx.away.travel_km,
                    abs_tz_shift=travel_ctx.away.abs_tz_shift,
                    road_trip_length=travel_ctx.away.road_trip_length,
                ),
                away_at_altitude=travel_ctx.away_at_altitude,
                altitude_game=travel_ctx.altitude_game,
            )
            if self._include_v3_features:
                v3_features = MatchupFeaturesV3(
                    sos_ridge_alpha=self._sos_ridge_alpha,
                    sos_margin_cap=self._sos_margin_cap,
                    three_pt_luck_weight=self._three_pt_luck_weight,
                    lg_fg3_pct=lg_fg3_pct,
                    home=_build_team_v3_snapshot(
                        team_rows=home_rows, lg_fg3_pct=lg_fg3_pct
                    ),
                    away=_build_team_v3_snapshot(
                        team_rows=away_rows, lg_fg3_pct=lg_fg3_pct
                    ),
                )

        return MatchupFeatures(
            league_id=self._league_config.league_id,
            game_id=target.game_id,
            season=target.season,
            as_of_utc=validated_as_of,
            data_cutoff_utc=data_cutoff_utc,
            tipoff_utc=target.tipoff_utc,
            is_neutral_site=target.is_neutral_site,
            home=home_snapshot,
            away=away_snapshot,
            league_reference=league_ref,
            critical_data_complete=not reasons,
            missing_reasons=tuple(reasons),
            v2_features=v2_features,
            v3_features=v3_features,
        )
