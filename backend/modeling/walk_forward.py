"""Expanding chronological walk-forward validation isolated per league."""

from collections.abc import Sequence
from datetime import datetime
import math

from backend.adapters.clock import validate_as_of_utc
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.core_math import MarketType
from backend.leagues import LeagueConfig
from backend.modeling.contracts import (
    DEFAULT_RECENCY_HALF_LIFE_GAMES,
    DEFAULT_SOS_RIDGE_ALPHA,
    GAME_COMPLETION_BUFFER,
    MIN_TRAIN_SAMPLES,
    FoldMetrics,
    MarketBacktestSummary,
    MarketFoldMetrics,
    ModelHyperparams,
    TargetGame,
    TrainingSample,
    WalkForwardConfig,
    WalkForwardReport,
)
from backend.modeling.exceptions import (
    DataLeakageError,
    WalkForwardInsufficientDataError,
)
from backend.modeling.features import FeatureBuilder
from backend.modeling.metrics import crps, nll
from backend.modeling.projection import (
    fit_baseline_model,
    fit_projection_model,
    project,
)


def _summarize_market(
    *,
    market: MarketType,
    model_nlls: list[float],
    model_crps_vals: list[float],
    base_nlls: list[float],
    base_crps_vals: list[float],
) -> MarketBacktestSummary:
    n_scored = len(model_nlls)
    count = float(n_scored)
    model_mean_nll = math.fsum(model_nlls) / count
    model_mean_crps = math.fsum(model_crps_vals) / count
    baseline_mean_nll = math.fsum(base_nlls) / count
    baseline_mean_crps = math.fsum(base_crps_vals) / count
    nll_improvement = baseline_mean_nll - model_mean_nll
    crps_improvement = baseline_mean_crps - model_mean_crps
    return MarketBacktestSummary(
        market=market,
        n_scored=n_scored,
        model_mean_nll=model_mean_nll,
        model_mean_crps=model_mean_crps,
        baseline_mean_nll=baseline_mean_nll,
        baseline_mean_crps=baseline_mean_crps,
        nll_improvement=nll_improvement,
        crps_improvement=crps_improvement,
        beats_baseline=nll_improvement > 0.0 and crps_improvement > 0.0,
    )


def build_walk_forward_samples(
    *,
    repository: StatsHistoryRepository,
    league_config: LeagueConfig,
    season: str,
    evaluation_as_of_utc: datetime,
    sos_ridge_alpha: float = DEFAULT_SOS_RIDGE_ALPHA,
    recency_half_life_games: float = DEFAULT_RECENCY_HALF_LIFE_GAMES,
    sos_margin_cap: float | None = None,
    three_pt_luck_weight: float = 0.0,
) -> tuple[int, int, list[TrainingSample]]:
    """Build strictly causal season-to-date eligible TrainingSample rows once."""
    validated_eval = validate_as_of_utc(evaluation_as_of_utc)
    universe_cutoff = validated_eval - GAME_COMPLETION_BUFFER
    raw_games = repository.list_completed_games(
        league_id=league_config.league_id,
        as_of_utc=universe_cutoff,
        season=season,
    )
    universe = sorted(raw_games, key=lambda g: (g.tipoff_utc, g.game_id))

    builder = FeatureBuilder(
        repository=repository,
        league_config=league_config,
        sos_ridge_alpha=sos_ridge_alpha,
        recency_half_life_games=recency_half_life_games,
        sos_margin_cap=sos_margin_cap,
        three_pt_luck_weight=three_pt_luck_weight,
    )
    eligible: list[TrainingSample] = []
    n_skipped = 0
    for game in universe:
        features = builder.build_matchup_features(
            target=TargetGame.from_game_record(game),
            as_of_utc=game.tipoff_utc,
        )
        if features.critical_data_complete:
            eligible.append(TrainingSample.from_game(features, game))
        else:
            n_skipped += 1
    return len(universe), n_skipped, eligible


def evaluate_walk_forward_samples(
    *,
    league_config: LeagueConfig,
    season: str,
    evaluation_as_of_utc: datetime,
    n_games_universe: int,
    n_skipped_incomplete: int,
    eligible: Sequence[TrainingSample],
    config: WalkForwardConfig = WalkForwardConfig(),
    hyperparams: ModelHyperparams = ModelHyperparams(),
) -> WalkForwardReport:
    """Evaluate expanding chronological walk-forward folds over prebuilt samples."""
    validated_eval = validate_as_of_utc(evaluation_as_of_utc)
    if n_games_universe != len(eligible) + n_skipped_incomplete:
        raise ValueError(
            "n_games_universe must equal len(eligible) + n_skipped_incomplete"
        )

    min_required = config.min_train_games + config.test_block_games
    if len(eligible) < min_required:
        raise WalkForwardInsufficientDataError(
            f"League {league_config.league_id.value!r} has {len(eligible)} eligible games, "
            f"requires at least {min_required} ({config.min_train_games} train + "
            f"{config.test_block_games} test)"
        )

    all_spread_model_nll: list[float] = []
    all_spread_model_crps: list[float] = []
    all_spread_base_nll: list[float] = []
    all_spread_base_crps: list[float] = []
    all_total_model_nll: list[float] = []
    all_total_model_crps: list[float] = []
    all_total_base_nll: list[float] = []
    all_total_base_crps: list[float] = []
    folds: list[FoldMetrics] = []

    for fold_index, start in enumerate(
        range(config.min_train_games, len(eligible), config.test_block_games)
    ):
        test_block = eligible[start : start + config.test_block_games]
        fit_as_of_utc = test_block[0].features.tipoff_utc
        train_samples = [
            sample
            for sample in eligible[:start]
            if sample.features.tipoff_utc + GAME_COMPLETION_BUFFER <= fit_as_of_utc
        ]
        if len(train_samples) < MIN_TRAIN_SAMPLES:
            raise WalkForwardInsufficientDataError(
                f"Fold {fold_index} has only {len(train_samples)} completed training games "
                f"(minimum {MIN_TRAIN_SAMPLES})"
            )

        max_train_tipoff = max(sample.features.tipoff_utc for sample in train_samples)
        min_test_tipoff = min(sample.features.tipoff_utc for sample in test_block)
        max_test_tipoff = max(sample.features.tipoff_utc for sample in test_block)
        if not (max_train_tipoff + GAME_COMPLETION_BUFFER <= fit_as_of_utc <= min_test_tipoff):
            raise DataLeakageError(
                f"Fold {fold_index} violated chronological buffer boundary"
            )
        for sample in test_block:
            if sample.features.as_of_utc > sample.features.tipoff_utc:
                raise DataLeakageError(
                    f"Test sample {sample.features.game_id!r} has as_of_utc > tipoff_utc"
                )

        fitted_model = fit_projection_model(
            league_config=league_config,
            season=season,
            samples=train_samples,
            fit_as_of_utc=fit_as_of_utc,
            hyperparams=hyperparams,
        )
        baseline_model = fit_baseline_model(
            league_config=league_config,
            samples=train_samples,
            fit_as_of_utc=fit_as_of_utc,
        )

        f_s_mod_nll: list[float] = []
        f_s_mod_crps: list[float] = []
        f_s_base_nll: list[float] = []
        f_s_base_crps: list[float] = []
        f_t_mod_nll: list[float] = []
        f_t_mod_crps: list[float] = []
        f_t_base_nll: list[float] = []
        f_t_base_crps: list[float] = []

        for sample in test_block:
            result = project(
                model=fitted_model,
                features=sample.features,
                league_config=league_config,
            )
            spread_proj = result.spread
            total_proj = result.total
            if spread_proj is None or total_proj is None:
                raise DataLeakageError(
                    f"Unexpected incomplete projection for eligible game "
                    f"{sample.features.game_id!r}"
                )

            y_s = float(sample.y_spread)
            y_t = float(sample.y_total)
            dist = league_config.distribution
            df = league_config.df

            f_s_mod_nll.append(
                nll(y=y_s, mu=spread_proj.mu, sigma=spread_proj.sigma, distribution=dist, df=df)
            )
            f_s_mod_crps.append(
                crps(y=y_s, mu=spread_proj.mu, sigma=spread_proj.sigma, distribution=dist, df=df)
            )
            f_s_base_nll.append(
                nll(
                    y=y_s,
                    mu=baseline_model.mu_spread,
                    sigma=baseline_model.sigma_spread,
                    distribution=dist,
                    df=df,
                )
            )
            f_s_base_crps.append(
                crps(
                    y=y_s,
                    mu=baseline_model.mu_spread,
                    sigma=baseline_model.sigma_spread,
                    distribution=dist,
                    df=df,
                )
            )

            f_t_mod_nll.append(
                nll(y=y_t, mu=total_proj.mu, sigma=total_proj.sigma, distribution=dist, df=df)
            )
            f_t_mod_crps.append(
                crps(y=y_t, mu=total_proj.mu, sigma=total_proj.sigma, distribution=dist, df=df)
            )
            f_t_base_nll.append(
                nll(
                    y=y_t,
                    mu=baseline_model.mu_total,
                    sigma=baseline_model.sigma_total,
                    distribution=dist,
                    df=df,
                )
            )
            f_t_base_crps.append(
                crps(
                    y=y_t,
                    mu=baseline_model.mu_total,
                    sigma=baseline_model.sigma_total,
                    distribution=dist,
                    df=df,
                )
            )

        block_n = len(test_block)
        block_f = float(block_n)
        folds.append(
            FoldMetrics(
                fold_index=fold_index,
                fit_as_of_utc=fit_as_of_utc,
                test_start_utc=min_test_tipoff,
                test_end_utc=max_test_tipoff,
                n_train=len(train_samples),
                model_version=fitted_model.model_version,
                spread=MarketFoldMetrics(
                    market=MarketType.SPREAD,
                    n_scored=block_n,
                    model_mean_nll=math.fsum(f_s_mod_nll) / block_f,
                    model_mean_crps=math.fsum(f_s_mod_crps) / block_f,
                    baseline_mean_nll=math.fsum(f_s_base_nll) / block_f,
                    baseline_mean_crps=math.fsum(f_s_base_crps) / block_f,
                ),
                total=MarketFoldMetrics(
                    market=MarketType.TOTAL,
                    n_scored=block_n,
                    model_mean_nll=math.fsum(f_t_mod_nll) / block_f,
                    model_mean_crps=math.fsum(f_t_mod_crps) / block_f,
                    baseline_mean_nll=math.fsum(f_t_base_nll) / block_f,
                    baseline_mean_crps=math.fsum(f_t_base_crps) / block_f,
                ),
            )
        )

        all_spread_model_nll.extend(f_s_mod_nll)
        all_spread_model_crps.extend(f_s_mod_crps)
        all_spread_base_nll.extend(f_s_base_nll)
        all_spread_base_crps.extend(f_s_base_crps)
        all_total_model_nll.extend(f_t_mod_nll)
        all_total_model_crps.extend(f_t_mod_crps)
        all_total_base_nll.extend(f_t_base_nll)
        all_total_base_crps.extend(f_t_base_crps)

    spread_summary = _summarize_market(
        market=MarketType.SPREAD,
        model_nlls=all_spread_model_nll,
        model_crps_vals=all_spread_model_crps,
        base_nlls=all_spread_base_nll,
        base_crps_vals=all_spread_base_crps,
    )
    total_summary = _summarize_market(
        market=MarketType.TOTAL,
        model_nlls=all_total_model_nll,
        model_crps_vals=all_total_model_crps,
        base_nlls=all_total_base_nll,
        base_crps_vals=all_total_base_crps,
    )

    return WalkForwardReport(
        league_id=league_config.league_id,
        season=season,
        evaluation_as_of_utc=validated_eval,
        config=config,
        hyperparams=hyperparams,
        n_games_universe=n_games_universe,
        n_eligible=len(eligible),
        n_skipped_incomplete=n_skipped_incomplete,
        folds=tuple(folds),
        spread=spread_summary,
        total=total_summary,
        beats_baseline=spread_summary.beats_baseline and total_summary.beats_baseline,
    )


def run_walk_forward(
    *,
    repository: StatsHistoryRepository,
    league_config: LeagueConfig,
    season: str,
    evaluation_as_of_utc: datetime,
    config: WalkForwardConfig = WalkForwardConfig(),
    hyperparams: ModelHyperparams = ModelHyperparams(),
) -> WalkForwardReport:
    """Run expanding chronological walk-forward evaluation against a constant baseline."""
    n_universe, n_skipped, eligible = build_walk_forward_samples(
        repository=repository,
        league_config=league_config,
        season=season,
        evaluation_as_of_utc=evaluation_as_of_utc,
        sos_ridge_alpha=hyperparams.sos_ridge_alpha,
        recency_half_life_games=hyperparams.recency_half_life_games,
        sos_margin_cap=hyperparams.sos_margin_cap,
        three_pt_luck_weight=hyperparams.three_pt_luck_weight,
    )
    return evaluate_walk_forward_samples(
        league_config=league_config,
        season=season,
        evaluation_as_of_utc=evaluation_as_of_utc,
        n_games_universe=n_universe,
        n_skipped_incomplete=n_skipped,
        eligible=eligible,
        config=config,
        hyperparams=hyperparams,
    )


__all__ = [
    "build_walk_forward_samples",
    "evaluate_walk_forward_samples",
    "run_walk_forward",
]
