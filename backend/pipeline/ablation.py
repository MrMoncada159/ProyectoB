"""Offline scientific walk-forward ablation runner and strict v2 PromotionGate."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from backend.adapters.clock import utc_now, validate_as_of_utc
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.core_math import MarketType
from backend.leagues import LeagueConfig
from backend.modeling import (
    CANONICAL_FAMILY_ORDER,
    DEFAULT_RECENCY_HALF_LIFE_GAMES,
    DEFAULT_SOS_RIDGE_ALPHA,
    FeatureFamily,
    FeatureVersion,
    ModelHyperparams,
    WalkForwardConfig,
    WalkForwardReport,
    build_walk_forward_samples,
    evaluate_walk_forward_samples,
    feature_names_for_hyperparams,
    fit_projection_model,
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


def _build_variant_result(
    *,
    name: str,
    hyperparams: ModelHyperparams,
    report: WalkForwardReport,
    v1_report: WalkForwardReport,
    is_baseline: bool,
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
    promote_best: bool = False,
    clock_fn: Callable[[], datetime] = utc_now,
) -> AblationReport:
    """Evaluate v1 and v2 feature-family ablations on identical chronological folds."""
    validated_eval = validate_as_of_utc(evaluation_as_of_utc)
    stats_repo = StatsHistoryRepository(db_path)

    n_universe, n_skipped, eligible = build_walk_forward_samples(
        repository=stats_repo,
        league_config=league_config,
        season=season,
        evaluation_as_of_utc=validated_eval,
        sos_ridge_alpha=sos_ridge_alpha,
        recency_half_life_games=recency_half_life_games,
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
                ),
                sub_rep,
            )
        )

    qualifying = [
        (res, rep)
        for res, rep in evaluated
        if res.name != BASELINE_VARIANT_NAME and res.beats_baseline and res.beats_v1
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
