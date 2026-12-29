"""Offline scientific walk-forward ablation runner and strict v2 PromotionGate."""

from collections.abc import Callable, Sequence
from datetime import datetime
import math
from pathlib import Path

from backend.adapters.clock import utc_now, validate_as_of_utc
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.core_math import MarketType
from backend.leagues import LeagueConfig
from backend.modeling import (
    CANONICAL_FAMILY_ORDER,
    DEFAULT_RECENCY_HALF_LIFE_GAMES,
    DEFAULT_SOS_RIDGE_ALPHA,
    GAME_COMPLETION_BUFFER,
    MIN_TRAIN_SAMPLES,
    FeatureFamily,
    FeatureVersion,
    ModelHyperparams,
    TrainingSample,
    WalkForwardConfig,
    WalkForwardReport,
    build_walk_forward_samples,
    evaluate_walk_forward_samples,
    feature_names_for_hyperparams,
    fit_projection_model,
    project,
)
from backend.pipeline.contracts import (
    AblationReport,
    AblationVariantResult,
    PersistedModelArtifact,
    PromotionDecision,
)
from backend.pipeline.model_store import persist_model_artifact

BASELINE_VARIANT_NAME = "v1_baseline_model"

_SINGLE_FAMILY_VARIANTS: tuple[tuple[str, FeatureFamily], ...] = (
    ("v2_plus_sos", FeatureFamily.SOS),
    ("v2_plus_recency", FeatureFamily.RECENCY),
    ("v2_plus_travel", FeatureFamily.TRAVEL),
    ("v2_plus_matchups", FeatureFamily.MATCHUPS),
)


def _make_variant_hyperparams(
    *,
    feature_version: FeatureVersion,
    enabled_families: tuple[FeatureFamily, ...],
    ridge_alpha: float,
    ridge_alpha_spread: float | None,
    ridge_alpha_total: float | None,
    sos_ridge_alpha: float,
    recency_half_life_games: float,
) -> ModelHyperparams:
    return ModelHyperparams(
        ridge_alpha=ridge_alpha,
        feature_version=feature_version,
        enabled_families=enabled_families,
        ridge_alpha_spread=ridge_alpha_spread,
        ridge_alpha_total=ridge_alpha_total,
        sos_ridge_alpha=sos_ridge_alpha,
        recency_half_life_games=recency_half_life_games,
    )


def _compute_spread_oos_calibration(
    *,
    league_config: LeagueConfig,
    season: str,
    eligible: Sequence[TrainingSample],
    walk_forward_config: WalkForwardConfig,
    hyperparams: ModelHyperparams,
) -> tuple[float | None, float | None, float | None]:
    """Compute causal OOS spread mu std, max|mu|, and calibration slope on final block."""
    test_block = walk_forward_config.test_block_games
    if len(eligible) <= test_block or test_block < 2:
        return None, None, None

    test_samples = eligible[-test_block:]
    split_cutoff = test_samples[0].features.tipoff_utc
    train_samples = [
        sample
        for sample in eligible[:-test_block]
        if sample.features.tipoff_utc + GAME_COMPLETION_BUFFER <= split_cutoff
    ]
    if len(train_samples) < MIN_TRAIN_SAMPLES:
        return None, None, None

    fitted = fit_projection_model(
        league_config=league_config,
        season=season,
        samples=train_samples,
        fit_as_of_utc=split_cutoff,
        hyperparams=hyperparams,
    )
    mus: list[float] = []
    actuals: list[float] = []
    for sample in test_samples:
        proj = project(
            model=fitted,
            features=sample.features,
            league_config=league_config,
        )
        if proj.spread is not None:
            mus.append(proj.spread.mu)
            actuals.append(float(sample.y_spread))
    if len(mus) < 2:
        return None, None, None

    mean_mu = math.fsum(mus) / len(mus)
    var_mu = math.fsum((m - mean_mu) ** 2 for m in mus) / len(mus)
    std_mu = math.sqrt(var_mu)
    max_abs_mu = max(abs(m) for m in mus)
    if var_mu <= 1e-12:
        return std_mu, max_abs_mu, None
    mean_y = math.fsum(actuals) / len(actuals)
    cov = math.fsum(
        (y - mean_y) * (m - mean_mu) for y, m in zip(actuals, mus, strict=True)
    ) / len(mus)
    return std_mu, max_abs_mu, cov / var_mu


def _build_variant_result(
    *,
    name: str,
    hyperparams: ModelHyperparams,
    report: WalkForwardReport,
    v1_report: WalkForwardReport,
    is_baseline: bool,
    oos_calibration: tuple[float | None, float | None, float | None] = (None, None, None),
) -> AblationVariantResult:
    spread_nll = report.spread.model_mean_nll
    spread_crps = report.spread.model_mean_crps
    total_nll = report.total.model_mean_nll
    total_crps = report.total.model_mean_crps
    combined_nll = spread_nll + total_nll
    combined_crps = spread_crps + total_crps

    v1_spread_nll = v1_report.spread.model_mean_nll
    v1_total_nll = v1_report.total.model_mean_nll
    v1_combined_nll = v1_spread_nll + v1_total_nll
    v1_combined_crps = (
        v1_report.spread.model_mean_crps + v1_report.total.model_mean_crps
    )

    spread_nll_delta = v1_spread_nll - spread_nll
    total_nll_delta = v1_total_nll - total_nll
    combined_nll_delta = spread_nll_delta + total_nll_delta
    combined_crps_delta = v1_combined_crps - combined_crps

    beats_v1 = (
        False
        if is_baseline
        else (
            report.beats_baseline
            and combined_nll < v1_combined_nll
            and combined_crps < v1_combined_crps
        )
    )
    std_mu, max_abs_mu, cal_slope = oos_calibration
    return AblationVariantResult(
        name=name,
        hyperparams=hyperparams,
        spread_nll=spread_nll,
        spread_crps=spread_crps,
        total_nll=total_nll,
        total_crps=total_crps,
        combined_nll=combined_nll,
        combined_crps=combined_crps,
        spread_nll_delta_vs_v1=spread_nll_delta,
        total_nll_delta_vs_v1=total_nll_delta,
        combined_nll_delta_vs_v1=combined_nll_delta,
        combined_crps_delta_vs_v1=combined_crps_delta,
        beats_baseline=report.beats_baseline,
        beats_v1=beats_v1,
        n_features_spread=len(
            feature_names_for_hyperparams(MarketType.SPREAD, hyperparams)
        ),
        n_features_total=len(
            feature_names_for_hyperparams(MarketType.TOTAL, hyperparams)
        ),
        n_folds=len(report.folds),
        spread_oos_mu_std=std_mu,
        spread_oos_max_abs_mu=max_abs_mu,
        spread_calibration_slope=cal_slope,
    )


def run_model_ablation(
    *,
    db_path: Path,
    models_dir: Path,
    league_config: LeagueConfig,
    season: str,
    evaluation_as_of_utc: datetime,
    walk_forward_config: WalkForwardConfig = WalkForwardConfig(),
    ridge_alpha: float = 1.0,
    ridge_alpha_spread: float | None = None,
    ridge_alpha_total: float | None = None,
    sos_ridge_alpha: float = DEFAULT_SOS_RIDGE_ALPHA,
    recency_half_life_games: float = DEFAULT_RECENCY_HALF_LIFE_GAMES,
    alpha_spread_grid: Sequence[float] | None = None,
    promote_best: bool = False,
    clock_fn: Callable[[], datetime] = utc_now,
) -> AblationReport:
    """Evaluate v1 and v2 feature-family ablations on identical chronological folds."""
    validated_eval = validate_as_of_utc(evaluation_as_of_utc)
    if alpha_spread_grid is not None:
        for alpha_val in alpha_spread_grid:
            if not math.isfinite(alpha_val) or not (0.0 <= alpha_val <= 10_000.0):
                raise ValueError(
                    f"alpha_spread_grid entries must lie in [0.0, 10000.0], got {alpha_val!r}"
                )
    stats_repo = StatsHistoryRepository(db_path)

    n_universe, n_skipped, eligible = build_walk_forward_samples(
        repository=stats_repo,
        league_config=league_config,
        season=season,
        evaluation_as_of_utc=validated_eval,
        sos_ridge_alpha=sos_ridge_alpha,
        recency_half_life_games=recency_half_life_games,
    )

    def _oos_diag(hp: ModelHyperparams) -> tuple[float | None, float | None, float | None]:
        return _compute_spread_oos_calibration(
            league_config=league_config,
            season=season,
            eligible=eligible,
            walk_forward_config=walk_forward_config,
            hyperparams=hp,
        )

    v1_hp = _make_variant_hyperparams(
        feature_version=FeatureVersion.V1,
        enabled_families=(),
        ridge_alpha=ridge_alpha,
        ridge_alpha_spread=ridge_alpha_spread,
        ridge_alpha_total=ridge_alpha_total,
        sos_ridge_alpha=sos_ridge_alpha,
        recency_half_life_games=recency_half_life_games,
    )
    v1_report = evaluate_walk_forward_samples(
        league_config=league_config,
        season=season,
        evaluation_as_of_utc=validated_eval,
        n_games_universe=n_universe,
        n_skipped_incomplete=n_skipped,
        eligible=eligible,
        config=walk_forward_config,
        hyperparams=v1_hp,
    )

    evaluated: list[tuple[AblationVariantResult, WalkForwardReport]] = [
        (
            _build_variant_result(
                name=BASELINE_VARIANT_NAME,
                hyperparams=v1_hp,
                report=v1_report,
                v1_report=v1_report,
                is_baseline=True,
                oos_calibration=_oos_diag(v1_hp),
            ),
            v1_report,
        )
    ]

    improving_families: list[FeatureFamily] = []
    for var_name, family in _SINGLE_FAMILY_VARIANTS:
        hp = _make_variant_hyperparams(
            feature_version=FeatureVersion.V2,
            enabled_families=(family,),
            ridge_alpha=ridge_alpha,
            ridge_alpha_spread=ridge_alpha_spread,
            ridge_alpha_total=ridge_alpha_total,
            sos_ridge_alpha=sos_ridge_alpha,
            recency_half_life_games=recency_half_life_games,
        )
        rep = evaluate_walk_forward_samples(
            league_config=league_config,
            season=season,
            evaluation_as_of_utc=validated_eval,
            n_games_universe=n_universe,
            n_skipped_incomplete=n_skipped,
            eligible=eligible,
            config=walk_forward_config,
            hyperparams=hp,
        )
        res = _build_variant_result(
            name=var_name,
            hyperparams=hp,
            report=rep,
            v1_report=v1_report,
            is_baseline=False,
            oos_calibration=_oos_diag(hp),
        )
        evaluated.append((res, rep))
        if res.combined_nll_delta_vs_v1 > 0.0:
            improving_families.append(family)

    all_hp = _make_variant_hyperparams(
        feature_version=FeatureVersion.V2,
        enabled_families=CANONICAL_FAMILY_ORDER,
        ridge_alpha=ridge_alpha,
        ridge_alpha_spread=ridge_alpha_spread,
        ridge_alpha_total=ridge_alpha_total,
        sos_ridge_alpha=sos_ridge_alpha,
        recency_half_life_games=recency_half_life_games,
    )
    all_rep = evaluate_walk_forward_samples(
        league_config=league_config,
        season=season,
        evaluation_as_of_utc=validated_eval,
        n_games_universe=n_universe,
        n_skipped_incomplete=n_skipped,
        eligible=eligible,
        config=walk_forward_config,
        hyperparams=all_hp,
    )
    evaluated.append(
        (
            _build_variant_result(
                name="v2_all",
                hyperparams=all_hp,
                report=all_rep,
                v1_report=v1_report,
                is_baseline=False,
                oos_calibration=_oos_diag(all_hp),
            ),
            all_rep,
        )
    )

    if len(improving_families) in (2, 3):
        ordered_subset = tuple(
            family for family in CANONICAL_FAMILY_ORDER if family in improving_families
        )
        sub_hp = _make_variant_hyperparams(
            feature_version=FeatureVersion.V2,
            enabled_families=ordered_subset,
            ridge_alpha=ridge_alpha,
            ridge_alpha_spread=ridge_alpha_spread,
            ridge_alpha_total=ridge_alpha_total,
            sos_ridge_alpha=sos_ridge_alpha,
            recency_half_life_games=recency_half_life_games,
        )
        sub_rep = evaluate_walk_forward_samples(
            league_config=league_config,
            season=season,
            evaluation_as_of_utc=validated_eval,
            n_games_universe=n_universe,
            n_skipped_incomplete=n_skipped,
            eligible=eligible,
            config=walk_forward_config,
            hyperparams=sub_hp,
        )
        evaluated.append(
            (
                _build_variant_result(
                    name="v2_winning_subset",
                    hyperparams=sub_hp,
                    report=sub_rep,
                    v1_report=v1_report,
                    is_baseline=False,
                    oos_calibration=_oos_diag(sub_hp),
                ),
                sub_rep,
            )
        )

    if alpha_spread_grid:
        seen_names = {res.name for res, _ in evaluated}
        for alpha_s in alpha_spread_grid:
            sos_name = f"v2_plus_sos@a{alpha_s:g}"
            if sos_name not in seen_names:
                seen_names.add(sos_name)
                sos_hp = _make_variant_hyperparams(
                    feature_version=FeatureVersion.V2,
                    enabled_families=(FeatureFamily.SOS,),
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=alpha_s,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                )
                sos_rep = evaluate_walk_forward_samples(
                    league_config=league_config,
                    season=season,
                    evaluation_as_of_utc=validated_eval,
                    n_games_universe=n_universe,
                    n_skipped_incomplete=n_skipped,
                    eligible=eligible,
                    config=walk_forward_config,
                    hyperparams=sos_hp,
                )
                evaluated.append(
                    (
                        _build_variant_result(
                            name=sos_name,
                            hyperparams=sos_hp,
                            report=sos_rep,
                            v1_report=v1_report,
                            is_baseline=False,
                            oos_calibration=_oos_diag(sos_hp),
                        ),
                        sos_rep,
                    )
                )
            v1_name = f"v1@a{alpha_s:g}"
            if v1_name not in seen_names:
                seen_names.add(v1_name)
                v1_grid_hp = _make_variant_hyperparams(
                    feature_version=FeatureVersion.V1,
                    enabled_families=(),
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=alpha_s,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                )
                v1_grid_rep = evaluate_walk_forward_samples(
                    league_config=league_config,
                    season=season,
                    evaluation_as_of_utc=validated_eval,
                    n_games_universe=n_universe,
                    n_skipped_incomplete=n_skipped,
                    eligible=eligible,
                    config=walk_forward_config,
                    hyperparams=v1_grid_hp,
                )
                evaluated.append(
                    (
                        _build_variant_result(
                            name=v1_name,
                            hyperparams=v1_grid_hp,
                            report=v1_grid_rep,
                            v1_report=v1_report,
                            is_baseline=False,
                            oos_calibration=_oos_diag(v1_grid_hp),
                        ),
                        v1_grid_rep,
                    )
                )

    qualifying = [
        (res, rep)
        for res, rep in evaluated
        if res.name != BASELINE_VARIANT_NAME
        and res.hyperparams.feature_version is FeatureVersion.V2
        and res.beats_baseline
        and res.beats_v1
    ]
    qualifying.sort(
        key=lambda pair: (
            pair[0].combined_nll,
            pair[0].combined_crps,
            pair[0].n_features_spread + pair[0].n_features_total,
            pair[0].name,
        )
    )

    best_variant: AblationVariantResult | None = None
    best_wf_report: WalkForwardReport | None = None
    if qualifying:
        best_variant, best_wf_report = qualifying[0]

    if best_variant is None or best_wf_report is None:
        promotion = PromotionDecision(
            promoted=False,
            selected_variant=None,
            reason=(
                "No v2 candidate passed PromotionGate "
                "(requires beats_baseline and combined_nll < v1 and combined_crps < v1)."
            ),
        )
    elif not promote_best:
        promotion = PromotionDecision(
            promoted=False,
            selected_variant=best_variant.name,
            reason=(
                f"Best candidate {best_variant.name!r} passed PromotionGate "
                "(dry-run; pass --promote-best to persist)."
            ),
        )
    else:
        fitted = fit_projection_model(
            league_config=league_config,
            season=season,
            samples=eligible,
            fit_as_of_utc=validated_eval,
            hyperparams=best_variant.hyperparams,
        )
        artifact = PersistedModelArtifact.build(
            league_id=league_config.league_id,
            season=season,
            model=fitted,
            walk_forward_report=best_wf_report,
            allow_below_baseline_override=False,
            persisted_at_utc=validate_as_of_utc(clock_fn()),
        )
        saved_path = persist_model_artifact(models_dir=models_dir, artifact=artifact)
        promotion = PromotionDecision(
            promoted=True,
            selected_variant=best_variant.name,
            reason=(
                f"Promoted {best_variant.name!r} ({fitted.model_version}) after passing "
                "beats_baseline and beats_v1 gates."
            ),
            artifact_path=str(saved_path),
            artifact_sha256=artifact.artifact_sha256,
        )

    return AblationReport(
        league_id=league_config.league_id,
        season=season,
        evaluation_as_of_utc=validated_eval,
        walk_forward_config=walk_forward_config,
        baseline_variant=BASELINE_VARIANT_NAME,
        variants=tuple(res for res, _ in evaluated),
        best_candidate_variant=(
            best_variant.name if best_variant is not None else None
        ),
        promotion=promotion,
    )


__all__ = ["BASELINE_VARIANT_NAME", "run_model_ablation"]
