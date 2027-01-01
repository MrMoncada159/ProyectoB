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
    DegenerateSigmaError,
    FeatureFamily,
    FeatureVersion,
    ModelFitError,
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
    sos_margin_cap: float | None = None,
    three_pt_luck_weight: float = 0.0,
    target_spread_winsor_cap: float | None = None,
    enable_v3_four_factors: bool = False,
    enable_v3_luck_feature: bool = False,
    enable_v3_sigma: bool = False,
    sigma_reg_alpha: float = 0.0,
    enable_oos_slope_calibration: bool = False,
) -> ModelHyperparams:
    return ModelHyperparams(
        ridge_alpha=ridge_alpha,
        feature_version=feature_version,
        enabled_families=enabled_families,
        ridge_alpha_spread=ridge_alpha_spread,
        ridge_alpha_total=ridge_alpha_total,
        sos_ridge_alpha=sos_ridge_alpha,
        recency_half_life_games=recency_half_life_games,
        sos_margin_cap=sos_margin_cap,
        three_pt_luck_weight=three_pt_luck_weight,
        target_spread_winsor_cap=target_spread_winsor_cap,
        enable_v3_four_factors=enable_v3_four_factors,
        enable_v3_luck_feature=enable_v3_luck_feature,
        enable_v3_sigma=enable_v3_sigma,
        sigma_reg_alpha=sigma_reg_alpha,
        enable_oos_slope_calibration=enable_oos_slope_calibration,
    )


def _slope_from_pairs(mus: Sequence[float], actuals: Sequence[float]) -> float | None:
    if len(mus) < 2:
        return None
    mean_mu = math.fsum(mus) / len(mus)
    var_mu = math.fsum((m - mean_mu) ** 2 for m in mus) / len(mus)
    if var_mu <= 1e-12:
        return None
    mean_y = math.fsum(actuals) / len(actuals)
    cov = math.fsum(
        (y - mean_y) * (m - mean_mu) for y, m in zip(actuals, mus, strict=True)
    ) / len(mus)
    return cov / var_mu


def _compute_spread_oos_calibration(
    *,
    league_config: LeagueConfig,
    season: str,
    eligible: Sequence[TrainingSample],
    walk_forward_config: WalkForwardConfig,
    hyperparams: ModelHyperparams,
) -> tuple[float | None, float | None, float | None, float | None]:
    """Compute causal OOS spread std(mu), max|mu|, last-block slope, and all-folds slope."""
    test_block = walk_forward_config.test_block_games
    min_train = walk_forward_config.min_train_games
    if len(eligible) <= test_block or test_block < 2:
        return None, None, None, None

    all_mus: list[float] = []
    all_actuals: list[float] = []
    last_mus: list[float] = []
    last_actuals: list[float] = []

    fold_starts = list(range(min_train, len(eligible), test_block))
    for start in fold_starts:
        block = eligible[start : start + test_block]
        split_cutoff = block[0].features.tipoff_utc
        train_samples = [
            sample
            for sample in eligible[:start]
            if sample.features.tipoff_utc + GAME_COMPLETION_BUFFER <= split_cutoff
        ]
        if len(train_samples) < MIN_TRAIN_SAMPLES:
            continue
        fitted = fit_projection_model(
            league_config=league_config,
            season=season,
            samples=train_samples,
            fit_as_of_utc=split_cutoff,
            hyperparams=hyperparams,
        )
        fold_mus: list[float] = []
        fold_actuals: list[float] = []
        for sample in block:
            proj = project(
                model=fitted,
                features=sample.features,
                league_config=league_config,
            )
            if proj.spread is not None:
                fold_mus.append(proj.spread.mu)
                fold_actuals.append(float(sample.y_spread))
        all_mus.extend(fold_mus)
        all_actuals.extend(fold_actuals)
        last_mus = fold_mus
        last_actuals = fold_actuals

    if len(last_mus) < 2:
        return None, None, None, _slope_from_pairs(all_mus, all_actuals)

    mean_mu = math.fsum(last_mus) / len(last_mus)
    var_mu = math.fsum((m - mean_mu) ** 2 for m in last_mus) / len(last_mus)
    std_mu = math.sqrt(var_mu)
    max_abs_mu = max(abs(m) for m in last_mus)
    slope_last = _slope_from_pairs(last_mus, last_actuals)
    slope_all = _slope_from_pairs(all_mus, all_actuals)
    return std_mu, max_abs_mu, slope_last, slope_all


def _build_variant_result(
    *,
    name: str,
    hyperparams: ModelHyperparams,
    report: WalkForwardReport,
    v1_report: WalkForwardReport,
    is_baseline: bool,
    v2_control_report: WalkForwardReport | None = None,
    is_v2_control: bool = False,
    oos_calibration: tuple[float | None, float | None, float | None, float | None] = (
        None,
        None,
        None,
        None,
    ),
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
    if is_baseline or is_v2_control or v2_control_report is None:
        beats_v2 = False
    else:
        v2_combined_nll = (
            v2_control_report.spread.model_mean_nll
            + v2_control_report.total.model_mean_nll
        )
        v2_combined_crps = (
            v2_control_report.spread.model_mean_crps
            + v2_control_report.total.model_mean_crps
        )
        beats_v2 = (
            report.beats_baseline
            and combined_nll < v2_combined_nll
            and combined_crps < v2_combined_crps
        )
    std_mu, max_abs_mu, cal_slope, cal_slope_all = oos_calibration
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
        beats_v2=beats_v2,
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
        spread_calibration_slope_all=cal_slope_all,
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
    include_v3: bool = False,
    sos_alpha_grid: Sequence[float] | None = None,
    promote_best: bool = False,
    clock_fn: Callable[[], datetime] = utc_now,
) -> AblationReport:
    """Evaluate v1, v2, and optional v3 modular ablations on identical chronological folds."""
    validated_eval = validate_as_of_utc(evaluation_as_of_utc)
    if alpha_spread_grid is not None:
        for alpha_val in alpha_spread_grid:
            if not math.isfinite(alpha_val) or not (0.0 <= alpha_val <= 10_000.0):
                raise ValueError(
                    f"alpha_spread_grid entries must lie in [0.0, 10000.0], got {alpha_val!r}"
                )
    if sos_alpha_grid is not None:
        for sos_val in sos_alpha_grid:
            if not math.isfinite(sos_val) or not (0.0 < sos_val <= 10_000.0):
                raise ValueError(
                    f"sos_alpha_grid entries must lie in (0.0, 10000.0], got {sos_val!r}"
                )
    v3_active = include_v3 or bool(sos_alpha_grid)
    stats_repo = StatsHistoryRepository(db_path)

    samples_cache: dict[
        tuple[float, float, float | None, float],
        tuple[int, int, list[TrainingSample]],
    ] = {}

    def _get_samples(
        hp: ModelHyperparams,
    ) -> tuple[int, int, list[TrainingSample]]:
        key = (
            hp.sos_ridge_alpha,
            hp.recency_half_life_games,
            hp.sos_margin_cap,
            hp.three_pt_luck_weight,
        )
        cached = samples_cache.get(key)
        if cached is not None:
            return cached
        built = build_walk_forward_samples(
            repository=stats_repo,
            league_config=league_config,
            season=season,
            evaluation_as_of_utc=validated_eval,
            sos_ridge_alpha=hp.sos_ridge_alpha,
            recency_half_life_games=hp.recency_half_life_games,
            sos_margin_cap=hp.sos_margin_cap,
            three_pt_luck_weight=hp.three_pt_luck_weight,
        )
        samples_cache[key] = built
        return built

    def _oos_diag(
        hp: ModelHyperparams,
        eligible_rows: Sequence[TrainingSample],
    ) -> tuple[float | None, float | None, float | None, float | None]:
        return _compute_spread_oos_calibration(
            league_config=league_config,
            season=season,
            eligible=eligible_rows,
            walk_forward_config=walk_forward_config,
            hyperparams=hp,
        )

    warnings: list[str] = []
    v1_hp = _make_variant_hyperparams(
        feature_version=FeatureVersion.V1,
        enabled_families=(),
        ridge_alpha=ridge_alpha,
        ridge_alpha_spread=ridge_alpha_spread,
        ridge_alpha_total=ridge_alpha_total,
        sos_ridge_alpha=sos_ridge_alpha,
        recency_half_life_games=recency_half_life_games,
    )
    n_universe, n_skipped, base_eligible = _get_samples(v1_hp)
    v1_report = evaluate_walk_forward_samples(
        league_config=league_config,
        season=season,
        evaluation_as_of_utc=validated_eval,
        n_games_universe=n_universe,
        n_skipped_incomplete=n_skipped,
        eligible=base_eligible,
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
                oos_calibration=_oos_diag(v1_hp, base_eligible),
            ),
            v1_report,
        )
    ]

    v2_control_report: WalkForwardReport | None = None

    def _eval_candidate(
        *,
        name: str,
        hp: ModelHyperparams,
        is_v2_control: bool = False,
        mandatory: bool = False,
    ) -> tuple[AblationVariantResult, WalkForwardReport] | None:
        try:
            n_u, n_sk, elig = _get_samples(hp)
            rep = evaluate_walk_forward_samples(
                league_config=league_config,
                season=season,
                evaluation_as_of_utc=validated_eval,
                n_games_universe=n_u,
                n_skipped_incomplete=n_sk,
                eligible=elig,
                config=walk_forward_config,
                hyperparams=hp,
            )
            oos_cal = _oos_diag(hp, elig)
        except (ModelFitError, DegenerateSigmaError) as exc:
            if mandatory:
                raise
            warnings.append(
                f"Skipped variant {name!r}: {type(exc).__name__}: {exc}"[:500]
            )
            return None
        res = _build_variant_result(
            name=name,
            hyperparams=hp,
            report=rep,
            v1_report=v1_report,
            is_baseline=False,
            v2_control_report=v2_control_report,
            is_v2_control=is_v2_control,
            oos_calibration=oos_cal,
        )
        return (res, rep)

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
        is_ctrl = var_name == "v2_plus_sos"
        pair = _eval_candidate(
            name=var_name,
            hp=hp,
            is_v2_control=is_ctrl,
            mandatory=is_ctrl,
        )
        if pair is None:
            continue
        res, rep = pair
        if is_ctrl:
            v2_control_report = rep
        evaluated.append(pair)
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
    all_pair = _eval_candidate(name="v2_all", hp=all_hp)
    if all_pair is not None:
        evaluated.append(all_pair)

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
        sub_pair = _eval_candidate(name="v2_winning_subset", hp=sub_hp)
        if sub_pair is not None:
            evaluated.append(sub_pair)

    seen_names = {res.name for res, _ in evaluated}
    if alpha_spread_grid:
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
                sos_pair = _eval_candidate(name=sos_name, hp=sos_hp)
                if sos_pair is not None:
                    evaluated.append(sos_pair)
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
                v1_pair = _eval_candidate(name=v1_name, hp=v1_grid_hp)
                if v1_pair is not None:
                    evaluated.append(v1_pair)

    if v3_active:
        v3_specs: list[tuple[str, ModelHyperparams]] = [
            (
                "v3_luck_sos",
                _make_variant_hyperparams(
                    feature_version=FeatureVersion.V3,
                    enabled_families=(FeatureFamily.SOS,),
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=ridge_alpha_spread,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                    three_pt_luck_weight=0.5,
                ),
            ),
            (
                "v3_luck_sos_cap22",
                _make_variant_hyperparams(
                    feature_version=FeatureVersion.V3,
                    enabled_families=(FeatureFamily.SOS,),
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=ridge_alpha_spread,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                    sos_margin_cap=22.0,
                    three_pt_luck_weight=0.5,
                ),
            ),
            (
                "v3_luck_sos_y22",
                _make_variant_hyperparams(
                    feature_version=FeatureVersion.V3,
                    enabled_families=(FeatureFamily.SOS,),
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=ridge_alpha_spread,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                    three_pt_luck_weight=0.5,
                    target_spread_winsor_cap=22.0,
                ),
            ),
            (
                "v3_luck_sos_ff",
                _make_variant_hyperparams(
                    feature_version=FeatureVersion.V3,
                    enabled_families=(FeatureFamily.SOS,),
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=ridge_alpha_spread,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                    three_pt_luck_weight=0.5,
                    enable_v3_four_factors=True,
                ),
            ),
            (
                "v3_luck_sos_3p_feat",
                _make_variant_hyperparams(
                    feature_version=FeatureVersion.V3,
                    enabled_families=(FeatureFamily.SOS,),
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=ridge_alpha_spread,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                    three_pt_luck_weight=0.5,
                    enable_v3_luck_feature=True,
                ),
            ),
            (
                "v3_luck_sos_sigma3",
                _make_variant_hyperparams(
                    feature_version=FeatureVersion.V3,
                    enabled_families=(FeatureFamily.SOS,),
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=ridge_alpha_spread,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                    three_pt_luck_weight=0.5,
                    enable_v3_sigma=True,
                    sigma_reg_alpha=10.0,
                ),
            ),
            (
                "v3_luck_sos_slp",
                _make_variant_hyperparams(
                    feature_version=FeatureVersion.V3,
                    enabled_families=(FeatureFamily.SOS,),
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=ridge_alpha_spread,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                    three_pt_luck_weight=0.5,
                    enable_oos_slope_calibration=True,
                ),
            ),
            (
                "v3_luck_sos_cap22_slp",
                _make_variant_hyperparams(
                    feature_version=FeatureVersion.V3,
                    enabled_families=(FeatureFamily.SOS,),
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=ridge_alpha_spread,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                    sos_margin_cap=22.0,
                    three_pt_luck_weight=0.5,
                    enable_oos_slope_calibration=True,
                ),
            ),
            (
                "v3_all",
                _make_variant_hyperparams(
                    feature_version=FeatureVersion.V3,
                    enabled_families=CANONICAL_FAMILY_ORDER,
                    ridge_alpha=ridge_alpha,
                    ridge_alpha_spread=ridge_alpha_spread,
                    ridge_alpha_total=ridge_alpha_total,
                    sos_ridge_alpha=sos_ridge_alpha,
                    recency_half_life_games=recency_half_life_games,
                    sos_margin_cap=22.0,
                    three_pt_luck_weight=0.5,
                    enable_v3_four_factors=True,
                    enable_v3_luck_feature=True,
                    enable_v3_sigma=True,
                    sigma_reg_alpha=10.0,
                    enable_oos_slope_calibration=True,
                ),
            ),
        ]
        if sos_alpha_grid or alpha_spread_grid:
            sos_vals = tuple(sos_alpha_grid) if sos_alpha_grid else (sos_ridge_alpha,)
            alpha_vals = (
                tuple(alpha_spread_grid)
                if alpha_spread_grid
                else ((ridge_alpha_spread,) if ridge_alpha_spread is not None else (ridge_alpha,))
            )
            for s_alpha in sos_vals:
                for a_spread in alpha_vals:
                    v3_specs.append(
                        (
                            f"v3_luck_sos@s{s_alpha:g}_a{a_spread:g}",
                            _make_variant_hyperparams(
                                feature_version=FeatureVersion.V3,
                                enabled_families=(FeatureFamily.SOS,),
                                ridge_alpha=ridge_alpha,
                                ridge_alpha_spread=a_spread,
                                ridge_alpha_total=ridge_alpha_total,
                                sos_ridge_alpha=s_alpha,
                                recency_half_life_games=recency_half_life_games,
                                three_pt_luck_weight=0.5,
                            ),
                        )
                    )
                    v3_specs.append(
                        (
                            f"v3_luck_sos_slp@s{s_alpha:g}_a{a_spread:g}",
                            _make_variant_hyperparams(
                                feature_version=FeatureVersion.V3,
                                enabled_families=(FeatureFamily.SOS,),
                                ridge_alpha=ridge_alpha,
                                ridge_alpha_spread=a_spread,
                                ridge_alpha_total=ridge_alpha_total,
                                sos_ridge_alpha=s_alpha,
                                recency_half_life_games=recency_half_life_games,
                                three_pt_luck_weight=0.5,
                                enable_oos_slope_calibration=True,
                            ),
                        )
                    )

        for v3_name, v3_hp in v3_specs:
            if v3_name in seen_names:
                continue
            seen_names.add(v3_name)
            v3_pair = _eval_candidate(name=v3_name, hp=v3_hp)
            if v3_pair is not None:
                evaluated.append(v3_pair)

    if v3_active:
        qualifying = [
            (res, rep)
            for res, rep in evaluated
            if res.hyperparams.feature_version is FeatureVersion.V3
            and res.beats_baseline
            and res.beats_v1
            and res.beats_v2
        ]
    else:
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
        gate_msg = (
            "No v3 candidate passed PromotionGate "
            "(requires beats_baseline and beats_v1 and beats_v2)."
            if v3_active
            else "No v2 candidate passed PromotionGate "
            "(requires beats_baseline and combined_nll < v1 and combined_crps < v1)."
        )
        promotion = PromotionDecision(
            promoted=False,
            selected_variant=None,
            reason=gate_msg,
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
        _n_u, _n_sk, fit_eligible = _get_samples(best_variant.hyperparams)
        fitted = fit_projection_model(
            league_config=league_config,
            season=season,
            samples=fit_eligible,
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
        gate_label = (
            "beats_baseline, beats_v1, and beats_v2 gates"
            if v3_active
            else "beats_baseline and beats_v1 gates"
        )
        promotion = PromotionDecision(
            promoted=True,
            selected_variant=best_variant.name,
            reason=(
                f"Promoted {best_variant.name!r} ({fitted.model_version}) after passing "
                f"{gate_label}."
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
        v2_control_variant="v2_plus_sos",
        variants=tuple(res for res, _ in evaluated),
        best_candidate_variant=(
            best_variant.name if best_variant is not None else None
        ),
        promotion=promotion,
        warnings=tuple(warnings),
    )


__all__ = ["BASELINE_VARIANT_NAME", "run_model_ablation"]
