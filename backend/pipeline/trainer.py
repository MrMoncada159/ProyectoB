"""Offline walk-forward model training and gated atomic persistence."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from backend.adapters.clock import utc_now, validate_as_of_utc
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.leagues import LeagueConfig
from backend.modeling import (
    GAME_COMPLETION_BUFFER,
    FeatureBuilder,
    ModelHyperparams,
    TargetGame,
    TrainingSample,
    WalkForwardConfig,
    fit_projection_model,
    run_walk_forward,
)
from backend.pipeline.contracts import PersistedModelArtifact, TrainingCliReport
from backend.pipeline.exceptions import ModelQualityGateError
from backend.pipeline.model_store import persist_model_artifact


def train_and_persist_league_model(
    *,
    db_path: Path,
    models_dir: Path,
    league_config: LeagueConfig,
    season: str,
    fit_as_of_utc: datetime,
    walk_forward_config: WalkForwardConfig = WalkForwardConfig(),
    hyperparams: ModelHyperparams = ModelHyperparams(),
    allow_below_baseline: bool = False,
    clock_fn: Callable[[], datetime] = utc_now,
) -> TrainingCliReport:
    """Run causal walk-forward validation, enforce beats_baseline gate, and persist."""
    validated_fit_as_of = validate_as_of_utc(fit_as_of_utc)
    stats_repo = StatsHistoryRepository(db_path)

    wf_report = run_walk_forward(
        repository=stats_repo,
        league_config=league_config,
        season=season,
        evaluation_as_of_utc=validated_fit_as_of,
        config=walk_forward_config,
        hyperparams=hyperparams,
    )
    if not wf_report.beats_baseline and not allow_below_baseline:
        raise ModelQualityGateError(
            f"Walk-forward quality gate failed for {league_config.league_id.value} "
            f"season {season}: spread(nll_imp={wf_report.spread.nll_improvement:.6f}, "
            f"crps_imp={wf_report.spread.crps_improvement:.6f}), "
            f"total(nll_imp={wf_report.total.nll_improvement:.6f}, "
            f"crps_imp={wf_report.total.crps_improvement:.6f}). "
            f"Pass --allow-below-baseline only for controlled paper trading tests."
        )

    universe_cutoff = validated_fit_as_of - GAME_COMPLETION_BUFFER
    completed_games = sorted(
        stats_repo.list_completed_games(
            league_id=league_config.league_id,
            as_of_utc=universe_cutoff,
            season=season,
        ),
        key=lambda game: (game.tipoff_utc, game.game_id),
    )
    builder = FeatureBuilder(
        repository=stats_repo,
        league_config=league_config,
        sos_ridge_alpha=hyperparams.sos_ridge_alpha,
        recency_half_life_games=hyperparams.recency_half_life_games,
    )
    samples: list[TrainingSample] = []
    for game in completed_games:
        features = builder.build_matchup_features(
            target=TargetGame.from_game_record(game),
            as_of_utc=game.tipoff_utc,
        )
        if features.critical_data_complete:
            samples.append(TrainingSample.from_game(features, game))

    fitted = fit_projection_model(
        league_config=league_config,
        season=season,
        samples=samples,
        fit_as_of_utc=validated_fit_as_of,
        hyperparams=hyperparams,
    )
    override_applied = allow_below_baseline and not wf_report.beats_baseline
    persisted_at = validate_as_of_utc(clock_fn())
    artifact = PersistedModelArtifact.build(
        league_id=league_config.league_id,
        season=season,
        model=fitted,
        walk_forward_report=wf_report,
        allow_below_baseline_override=override_applied,
        persisted_at_utc=persisted_at,
    )
    saved_path = persist_model_artifact(models_dir=models_dir, artifact=artifact)

    return TrainingCliReport(
        league_id=league_config.league_id,
        season=season,
        model_version=fitted.model_version,
        fit_as_of_utc=fitted.fit_as_of_utc,
        trained_through_utc=fitted.trained_through_utc,
        n_train_games=fitted.n_train_games,
        n_eligible=wf_report.n_eligible,
        n_folds=len(wf_report.folds),
        spread_nll_improvement=wf_report.spread.nll_improvement,
        spread_crps_improvement=wf_report.spread.crps_improvement,
        total_nll_improvement=wf_report.total.nll_improvement,
        total_crps_improvement=wf_report.total.crps_improvement,
        beats_baseline=wf_report.beats_baseline,
        allow_below_baseline_override=override_applied,
        artifact_path=str(saved_path),
        artifact_sha256=artifact.artifact_sha256,
    )


__all__ = ["train_and_persist_league_model"]
