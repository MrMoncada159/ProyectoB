"""Per-league deterministic ridge location model, log-linear scale MLE, and baseline."""

from collections.abc import Sequence
from datetime import datetime
import hashlib
import json
import math

import numpy as np
import numpy.typing as npt
from scipy.optimize import minimize, minimize_scalar
from scipy.stats import norm, t as student_t

from backend.adapters.clock import format_utc_iso, validate_as_of_utc
from backend.core_math import DistributionFamily, MarketType
from backend.leagues import LeagueConfig
from backend.modeling.contracts import (
    DEFAULT_SIGMA_FEATURE_NAMES,
    GAME_COMPLETION_BUFFER,
    MIN_TRAIN_SAMPLES,
    OOS_SLOPE_MAX,
    OOS_SLOPE_MIN,
    REST_CAP_HOURS,
    SIGMA_MAX,
    SIGMA_MIN,
    V3_SIGMA_FEATURE_NAMES,
    FeatureFamily,
    FeatureVersion,
    FittedBaselineModel,
    FittedMarketModel,
    FittedProjectionModel,
    MarketProjection,
    MatchupFeatures,
    ModelHyperparams,
    ProjectionResult,
    TrainingSample,
)
from backend.modeling.exceptions import (
    DataLeakageError,
    DegenerateSigmaError,
    LeagueIsolationError,
    ModelConfigMismatchError,
    ModelFitError,
)

SPREAD_FEATURE_NAMES: tuple[str, ...] = (
    "home_court",
    "s_margin_short",
    "s_margin_long",
    "delta_rest_days",
    "delta_b2b",
    "delta_three_in_four",
)

TOTAL_FEATURE_NAMES: tuple[str, ...] = (
    "intercept",
    "s_total_short",
    "s_total_long",
    "sum_rest_days",
    "sum_b2b",
    "sum_three_in_four",
)

_SPREAD_FAMILY_FEATURE_NAMES: dict[FeatureFamily, tuple[str, ...]] = {
    FeatureFamily.SOS: ("s_margin_sos",),
    FeatureFamily.RECENCY: ("delta_net_momentum", "delta_ff_momentum"),
    FeatureFamily.TRAVEL: (
        "delta_travel_km",
        "delta_tz_shift",
        "away_at_altitude",
        "delta_road_trip",
    ),
    FeatureFamily.MATCHUPS: (
        "delta_three_pt_matchup",
        "delta_ftr_matchup",
        "delta_reb_matchup",
    ),
}

_TOTAL_FAMILY_FEATURE_NAMES: dict[FeatureFamily, tuple[str, ...]] = {
    FeatureFamily.SOS: ("s_total_sos",),
    FeatureFamily.RECENCY: ("sum_pace_momentum", "sum_scoring_env_momentum"),
    FeatureFamily.TRAVEL: (
        "sum_travel_km",
        "sum_tz_shift",
        "altitude_game",
        "sum_road_trip",
    ),
    FeatureFamily.MATCHUPS: (
        "pace_interaction",
        "three_pt_matchup",
        "ftr_matchup",
        "reb_matchup",
    ),
}

_V3_FOUR_FACTORS_SPREAD_NAMES: tuple[str, ...] = (
    "ff_efg_diff",
    "ff_tov_diff",
    "ff_reb_diff",
    "ff_ftr_diff",
)
_V3_LUCK_SPREAD_NAMES: tuple[str, ...] = ("delta_3p_luck",)

_LOG_SIGMA_MIN = math.log(SIGMA_MIN)
_LOG_SIGMA_MAX = math.log(SIGMA_MAX)
_RESIDUAL_STD_FLOOR = 1e-9
_LOG_SIGMA_BOUND_TOL = 1e-15
_HYPERPARAM_MATCH_TOL = 1e-12
_OOS_INNER_MIN_START = 40
_OOS_INNER_STEP = 20

FloatArray = npt.NDArray[np.float64]


def feature_names_for_hyperparams(
    market: MarketType,
    hyperparams: ModelHyperparams,
) -> tuple[str, ...]:
    """Return ordered feature names for a market under the given v1/v2/v3 hyperparameters."""
    base = (
        SPREAD_FEATURE_NAMES
        if market is MarketType.SPREAD
        else TOTAL_FEATURE_NAMES
    )
    if hyperparams.feature_version is FeatureVersion.V1:
        return base
    family_map = (
        _SPREAD_FAMILY_FEATURE_NAMES
        if market is MarketType.SPREAD
        else _TOTAL_FAMILY_FEATURE_NAMES
    )
    extra: list[str] = []
    for family in hyperparams.enabled_families:
        extra.extend(family_map[family])
    if (
        hyperparams.feature_version is FeatureVersion.V3
        and market is MarketType.SPREAD
    ):
        if hyperparams.enable_v3_four_factors:
            extra.extend(_V3_FOUR_FACTORS_SPREAD_NAMES)
        if hyperparams.enable_v3_luck_feature:
            extra.extend(_V3_LUCK_SPREAD_NAMES)
    return base + tuple(extra)


def _optional_float_matches(
    left: float | None,
    right: float | None,
    tol: float = _HYPERPARAM_MATCH_TOL,
) -> bool:
    if left is None and right is None:
        return True
    if left is None or right is None:
        return False
    return abs(left - right) <= tol


def _extract_features_for_hyperparams(
    features: MatchupFeatures,
    hyperparams: ModelHyperparams,
) -> tuple[list[float], list[float], float, float, float]:
    home_short = features.home.short
    home_long = features.home.long
    away_short = features.away.short
    away_long = features.away.long
    league_ref = features.league_reference
    home_rest = features.home.rest_hours
    away_rest = features.away.rest_hours
    if (
        home_short is None
        or home_long is None
        or away_short is None
        or away_long is None
        or league_ref is None
        or home_rest is None
        or away_rest is None
    ):
        raise ModelFitError(
            f"Incomplete features supplied for game {features.game_id!r}"
        )

    pace_proj_short = home_short.pace * away_short.pace / league_ref.lg_pace
    ortg_exp_h_short = home_short.ortg + away_short.drtg - league_ref.lg_ortg
    ortg_exp_a_short = away_short.ortg + home_short.drtg - league_ref.lg_ortg
    s_total_short = pace_proj_short * (ortg_exp_h_short + ortg_exp_a_short) / 100.0
    s_margin_short = pace_proj_short * (ortg_exp_h_short - ortg_exp_a_short) / 100.0

    pace_proj_long = home_long.pace * away_long.pace / league_ref.lg_pace
    ortg_exp_h_long = home_long.ortg + away_long.drtg - league_ref.lg_ortg
    ortg_exp_a_long = away_long.ortg + home_long.drtg - league_ref.lg_ortg
    s_total_long = pace_proj_long * (ortg_exp_h_long + ortg_exp_a_long) / 100.0
    s_margin_long = pace_proj_long * (ortg_exp_h_long - ortg_exp_a_long) / 100.0

    rest_h_days = min(home_rest, REST_CAP_HOURS) / 24.0
    rest_a_days = min(away_rest, REST_CAP_HOURS) / 24.0
    b2b_h = 1.0 if features.home.is_back_to_back else 0.0
    b2b_a = 1.0 if features.away.is_back_to_back else 0.0
    t34_h = 1.0 if features.home.is_three_in_four else 0.0
    t34_a = 1.0 if features.away.is_three_in_four else 0.0

    home_indicator = 0.0 if features.is_neutral_site else 1.0
    x_spread = [
        home_indicator,
        s_margin_short,
        s_margin_long,
        rest_h_days - rest_a_days,
        b2b_h - b2b_a,
        t34_h - t34_a,
    ]
    x_total = [
        1.0,
        s_total_short,
        s_total_long,
        rest_h_days + rest_a_days,
        b2b_h + b2b_a,
        t34_h + t34_a,
    ]
    v_3par = 0.5 * (home_long.three_par + away_long.three_par)
    v_pace = pace_proj_long
    min_games = max(1, min(features.home.games_available, features.away.games_available))
    inv_sqrt_min_games = 1.0 / math.sqrt(float(min_games))

    if hyperparams.feature_version is FeatureVersion.V1:
        return x_spread, x_total, v_3par, v_pace, inv_sqrt_min_games

    v2 = features.v2_features
    if v2 is None:
        raise ModelConfigMismatchError(
            f"Model requires v2_features for game {features.game_id!r}, got None"
        )
    if (
        abs(v2.sos_ridge_alpha - hyperparams.sos_ridge_alpha) > _HYPERPARAM_MATCH_TOL
        or abs(v2.recency_half_life_games - hyperparams.recency_half_life_games)
        > _HYPERPARAM_MATCH_TOL
    ):
        raise ModelConfigMismatchError(
            "v2_features hyperparameters do not match fitted model: "
            f"features(sos={v2.sos_ridge_alpha}, recency={v2.recency_half_life_games}) != "
            f"model(sos={hyperparams.sos_ridge_alpha}, "
            f"recency={hyperparams.recency_half_life_games})"
        )

    hv = v2.home
    av = v2.away
    for family in hyperparams.enabled_families:
        if family is FeatureFamily.SOS:
            pace_proj_sos = hv.pace_sos * av.pace_sos / league_ref.lg_pace
            ortg_exp_h_sos = hv.ortg_sos + av.drtg_sos - league_ref.lg_ortg
            ortg_exp_a_sos = av.ortg_sos + hv.drtg_sos - league_ref.lg_ortg
            x_spread.append(pace_proj_sos * (ortg_exp_h_sos - ortg_exp_a_sos) / 100.0)
            x_total.append(pace_proj_sos * (ortg_exp_h_sos + ortg_exp_a_sos) / 100.0)
        elif family is FeatureFamily.RECENCY:
            net_mom_h = (hv.ortg_fast - hv.drtg_fast) - (home_long.ortg - home_long.drtg)
            net_mom_a = (av.ortg_fast - av.drtg_fast) - (away_long.ortg - away_long.drtg)
            ff_mom_h = (
                (hv.efg_fast - home_long.efg_pct)
                - (hv.tov_fast - home_long.tov_pct)
                + 0.5 * (hv.orb_fast - home_long.orb_pct)
                + 0.25 * (hv.ftr_fast - home_long.ftr)
            )
            ff_mom_a = (
                (av.efg_fast - away_long.efg_pct)
                - (av.tov_fast - away_long.tov_pct)
                + 0.5 * (av.orb_fast - away_long.orb_pct)
                + 0.25 * (av.ftr_fast - away_long.ftr)
            )
            pace_mom_h = hv.pace_fast - home_long.pace
            pace_mom_a = av.pace_fast - away_long.pace
            env_mom_h = (hv.ortg_fast + hv.drtg_fast) - (home_long.ortg + home_long.drtg)
            env_mom_a = (av.ortg_fast + av.drtg_fast) - (away_long.ortg + away_long.drtg)
            x_spread.extend((net_mom_h - net_mom_a, ff_mom_h - ff_mom_a))
            x_total.extend((pace_mom_h + pace_mom_a, env_mom_h + env_mom_a))
        elif family is FeatureFamily.TRAVEL:
            x_spread.extend(
                (
                    (hv.travel_km - av.travel_km) / 1000.0,
                    hv.abs_tz_shift - av.abs_tz_shift,
                    1.0 if v2.away_at_altitude else 0.0,
                    float(hv.road_trip_length - av.road_trip_length),
                )
            )
            x_total.extend(
                (
                    (hv.travel_km + av.travel_km) / 1000.0,
                    hv.abs_tz_shift + av.abs_tz_shift,
                    1.0 if v2.altitude_game else 0.0,
                    float(hv.road_trip_length + av.road_trip_length),
                )
            )
        elif family is FeatureFamily.MATCHUPS:
            pace_inter = (
                (home_long.pace - league_ref.lg_pace)
                * (away_long.pace - league_ref.lg_pace)
                / league_ref.lg_pace
            )
            t3_tot = (
                home_long.three_par * av.opp_three_par
                + away_long.three_par * hv.opp_three_par
            )
            ftr_tot = home_long.ftr * away_long.opp_ftr + away_long.ftr * home_long.opp_ftr
            reb_tot = (
                home_long.orb_pct * (1.0 - away_long.drb_pct)
                + away_long.orb_pct * (1.0 - home_long.drb_pct)
            )
            t3_diff = (
                home_long.three_par * av.opp_fg3_pct
                - away_long.three_par * hv.opp_fg3_pct
            )
            ftr_diff = home_long.ftr * away_long.opp_ftr - away_long.ftr * home_long.opp_ftr
            reb_diff = (
                home_long.orb_pct * (1.0 - away_long.drb_pct)
                - away_long.orb_pct * (1.0 - home_long.drb_pct)
            )
            x_spread.extend((t3_diff, ftr_diff, reb_diff))
            x_total.extend((pace_inter, t3_tot, ftr_tot, reb_tot))

    if hyperparams.feature_version is FeatureVersion.V3:
        v3 = features.v3_features
        if v3 is None:
            raise ModelConfigMismatchError(
                f"Model requires v3_features for game {features.game_id!r}, got None"
            )
        if (
            abs(v3.sos_ridge_alpha - hyperparams.sos_ridge_alpha) > _HYPERPARAM_MATCH_TOL
            or not _optional_float_matches(
                v3.sos_margin_cap, hyperparams.sos_margin_cap
            )
            or abs(v3.three_pt_luck_weight - hyperparams.three_pt_luck_weight)
            > _HYPERPARAM_MATCH_TOL
        ):
            raise ModelConfigMismatchError(
                "v3_features hyperparameters do not match fitted model: "
                f"features(sos={v3.sos_ridge_alpha}, cap={v3.sos_margin_cap}, "
                f"luck={v3.three_pt_luck_weight}) != "
                f"model(sos={hyperparams.sos_ridge_alpha}, cap={hyperparams.sos_margin_cap}, "
                f"luck={hyperparams.three_pt_luck_weight})"
            )
        if hyperparams.enable_v3_four_factors:
            ff_efg_diff = (home_long.efg_pct - home_long.opp_efg_pct) - (
                away_long.efg_pct - away_long.opp_efg_pct
            )
            ff_tov_diff = (home_long.opp_tov_pct - home_long.tov_pct) - (
                away_long.opp_tov_pct - away_long.tov_pct
            )
            ff_reb_diff = (home_long.orb_pct + home_long.drb_pct) - (
                away_long.orb_pct + away_long.drb_pct
            )
            ff_ftr_diff = (home_long.ftr - home_long.opp_ftr) - (
                away_long.ftr - away_long.opp_ftr
            )
            x_spread.extend((ff_efg_diff, ff_tov_diff, ff_reb_diff, ff_ftr_diff))
        if hyperparams.enable_v3_luck_feature:
            delta_3p_luck = (v3.home.off_3p_luck - v3.home.def_3p_luck) - (
                v3.away.off_3p_luck - v3.away.def_3p_luck
            )
            x_spread.append(delta_3p_luck)

    return x_spread, x_total, v_3par, v_pace, inv_sqrt_min_games


def _validate_training_samples(
    *,
    league_config: LeagueConfig,
    samples: Sequence[TrainingSample],
    fit_as_of_utc: datetime,
    season: str | None,
) -> tuple[datetime, datetime]:
    validated_fit_as_of = validate_as_of_utc(fit_as_of_utc)
    if len(samples) < MIN_TRAIN_SAMPLES:
        raise ModelFitError(
            f"At least {MIN_TRAIN_SAMPLES} training samples required, got {len(samples)}"
        )

    latest_tipoff: datetime | None = None
    for sample in samples:
        feat = sample.features
        if feat.league_id is not league_config.league_id:
            raise LeagueIsolationError(
                f"Training sample {feat.game_id!r} belongs to "
                f"{feat.league_id.value!r}, not {league_config.league_id.value!r}"
            )
        if season is not None and feat.season != season:
            raise ModelFitError(
                f"Training sample {feat.game_id!r} season {feat.season!r} != {season!r}"
            )
        if feat.tipoff_utc + GAME_COMPLETION_BUFFER > validated_fit_as_of:
            raise DataLeakageError(
                f"Training sample {feat.game_id!r} not completed by fit_as_of_utc: "
                f"tipoff_utc={format_utc_iso(feat.tipoff_utc)}, "
                f"fit_as_of_utc={format_utc_iso(validated_fit_as_of)}"
            )
        if latest_tipoff is None or feat.tipoff_utc > latest_tipoff:
            latest_tipoff = feat.tipoff_utc

    if latest_tipoff is None:
        raise ModelFitError("No training samples available")
    return validated_fit_as_of, latest_tipoff


def _solve_ridge_market(
    *,
    market: MarketType,
    x_raw: FloatArray,
    y_fit: FloatArray,
    alpha: float,
) -> tuple[FloatArray, FloatArray, FloatArray]:
    if market is MarketType.SPREAD:
        center: FloatArray = np.zeros(x_raw.shape[1], dtype=np.float64)
        rms = np.sqrt(np.mean(x_raw[:, 1:] ** 2, axis=0))
        rms_safe = np.where(rms == 0.0, 1.0, rms)
        scale: FloatArray = np.concatenate(
            (np.array([1.0], dtype=np.float64), rms_safe)
        )
    else:
        means = np.mean(x_raw[:, 1:], axis=0)
        center = np.concatenate((np.array([0.0], dtype=np.float64), means))
        sds = np.std(x_raw[:, 1:], axis=0)
        sds_safe = np.where(sds == 0.0, 1.0, sds)
        scale = np.concatenate((np.array([1.0], dtype=np.float64), sds_safe))

    x_scaled = (x_raw - center) / scale
    penalty_diag = np.concatenate(
        (
            np.array([0.0], dtype=np.float64),
            np.ones(x_raw.shape[1] - 1, dtype=np.float64),
        )
    )
    gram = x_scaled.T @ x_scaled + alpha * np.diag(penalty_diag)
    rhs = x_scaled.T @ y_fit

    try:
        beta: FloatArray = np.asarray(np.linalg.solve(gram, rhs), dtype=np.float64)
    except np.linalg.LinAlgError as exc:
        raise ModelFitError(
            f"Ridge system is singular for market {market.value!r}"
        ) from exc

    if not bool(np.all(np.isfinite(beta))):
        raise ModelFitError(
            f"Non-finite ridge coefficients for market {market.value!r}"
        )
    return beta, center, scale


def _fit_oos_calibration_slope(
    *,
    samples: Sequence[TrainingSample],
    x_spread_arr: FloatArray,
    y_spread_raw: FloatArray,
    hyperparams: ModelHyperparams,
) -> float:
    if not hyperparams.enable_oos_slope_calibration:
        return 1.0
    order = sorted(
        range(len(samples)),
        key=lambda idx: (samples[idx].features.tipoff_utc, samples[idx].features.game_id),
    )
    alpha_spread = hyperparams.effective_ridge_alpha(MarketType.SPREAD)
    win_cap = hyperparams.target_spread_winsor_cap
    mu_oos: list[float] = []
    y_oos: list[float] = []
    start = max(MIN_TRAIN_SAMPLES, _OOS_INNER_MIN_START)
    while start < len(order):
        test_idx = order[start : start + _OOS_INNER_STEP]
        block_start = samples[test_idx[0]].features.tipoff_utc
        tr_idx = [
            idx
            for idx in order[:start]
            if samples[idx].features.tipoff_utc + GAME_COMPLETION_BUFFER <= block_start
        ]
        if len(tr_idx) >= MIN_TRAIN_SAMPLES:
            x_tr = x_spread_arr[tr_idx]
            y_tr_raw = y_spread_raw[tr_idx]
            y_tr_fit = (
                np.clip(y_tr_raw, -win_cap, win_cap)
                if win_cap is not None
                else y_tr_raw
            )
            beta_i, cent_i, scale_i = _solve_ridge_market(
                market=MarketType.SPREAD,
                x_raw=x_tr,
                y_fit=y_tr_fit,
                alpha=alpha_spread,
            )
            preds = ((x_spread_arr[test_idx] - cent_i) / scale_i) @ beta_i
            mu_oos.extend(float(v) for v in preds.tolist())
            y_oos.extend(float(v) for v in y_spread_raw[test_idx].tolist())
        start += _OOS_INNER_STEP

    if len(mu_oos) < hyperparams.min_oos_calibration_samples:
        return 1.0
    prior_w = hyperparams.oos_slope_prior_weight
    num = math.fsum(m * y for m, y in zip(mu_oos, y_oos, strict=True)) + prior_w
    den = math.fsum(m * m for m in mu_oos) + prior_w
    slope = num / den if den > 0.0 else 1.0
    return min(OOS_SLOPE_MAX, max(OOS_SLOPE_MIN, slope))


def _fit_market_model(
    *,
    market: MarketType,
    x_raw: FloatArray,
    y_raw: FloatArray,
    v_3par: FloatArray,
    v_pace: FloatArray,
    inv_sqrt_min_games: FloatArray,
    abs_mu_spread_override: FloatArray | None,
    distribution: DistributionFamily,
    df: float | None,
    hyperparams: ModelHyperparams,
    mu_calibration_slope: float = 1.0,
) -> tuple[FittedMarketModel, FloatArray]:
    feature_names = feature_names_for_hyperparams(market, hyperparams)
    alpha = hyperparams.effective_ridge_alpha(market)
    if market is MarketType.SPREAD and hyperparams.target_spread_winsor_cap is not None:
        win_cap = hyperparams.target_spread_winsor_cap
        y_fit: FloatArray = np.clip(y_raw, -win_cap, win_cap)
    else:
        y_fit = y_raw

    beta, center, scale = _solve_ridge_market(
        market=market, x_raw=x_raw, y_fit=y_fit, alpha=alpha
    )
    x_scaled = (x_raw - center) / scale
    mu_pred = mu_calibration_slope * (x_scaled @ beta)
    # INV-S16-04: residuals for log-sigma MLE always use unclipped real outcomes.
    residuals = y_raw - mu_pred
    residual_std = float(np.std(residuals))
    if not math.isfinite(residual_std) or residual_std < _RESIDUAL_STD_FLOOR:
        raise DegenerateSigmaError(
            f"Degenerate residual standard deviation ({residual_std!r}) "
            f"for market {market.value!r}"
        )

    z3_center = float(np.mean(v_3par))
    z3_raw_std = float(np.std(v_3par))
    z3_scale = 1.0 if z3_raw_std == 0.0 else z3_raw_std

    zp_center = float(np.mean(v_pace))
    zp_raw_std = float(np.std(v_pace))
    zp_scale = 1.0 if zp_raw_std == 0.0 else zp_raw_std

    use_v3_sigma = (
        hyperparams.feature_version is FeatureVersion.V3 and hyperparams.enable_v3_sigma
    )
    if use_v3_sigma:
        abs_mu_vec = (
            np.abs(mu_pred)
            if abs_mu_spread_override is None
            else abs_mu_spread_override
        )
        raw_sigma_cols = (v_3par, v_pace, inv_sqrt_min_games, abs_mu_vec)
        sigma_feature_names = V3_SIGMA_FEATURE_NAMES
        centers_list: list[float] = []
        scales_list: list[float] = []
        z_cols: list[FloatArray] = []
        for col in raw_sigma_cols:
            col_c = float(np.mean(col))
            col_std = float(np.std(col))
            col_s = 1.0 if col_std == 0.0 else col_std
            centers_list.append(col_c)
            scales_list.append(col_s)
            z_cols.append(
                np.clip((col - col_c) / col_s, -hyperparams.z_clip, hyperparams.z_clip)
            )
        z_mat: FloatArray = np.column_stack(z_cols)
        sigma_centers: tuple[float, ...] | None = tuple(centers_list)
        sigma_scales: tuple[float, ...] | None = tuple(scales_list)
    else:
        z3 = np.clip(
            (v_3par - z3_center) / z3_scale, -hyperparams.z_clip, hyperparams.z_clip
        )
        zp = np.clip(
            (v_pace - zp_center) / zp_scale, -hyperparams.z_clip, hyperparams.z_clip
        )
        sigma_feature_names = DEFAULT_SIGMA_FEATURE_NAMES
        z_mat = np.column_stack((z3, zp))
        sigma_centers = None
        sigma_scales = None

    sigma_reg_alpha = hyperparams.sigma_reg_alpha

    def _neg_log_lik(theta: FloatArray) -> float:
        log_sigma = theta[0] + z_mat @ theta[1:]
        sigma_vec = np.exp(log_sigma)
        if distribution is DistributionFamily.NORMAL:
            nll_val = float(-np.sum(norm.logpdf(residuals, loc=0.0, scale=sigma_vec)))
        else:
            nll_val = float(
                -np.sum(student_t.logpdf(residuals, df=df, loc=0.0, scale=sigma_vec))
            )
        if sigma_reg_alpha > 0.0:
            nll_val += sigma_reg_alpha * float(np.sum(theta[1:] ** 2))
        return nll_val

    init_theta0 = min(max(math.log(residual_std), _LOG_SIGMA_MIN), _LOG_SIGMA_MAX)
    bound = hyperparams.sigma_theta_bound
    n_slopes = len(sigma_feature_names)
    result = minimize(
        _neg_log_lik,
        x0=np.array([init_theta0, *([0.0] * n_slopes)], dtype=np.float64),
        method="L-BFGS-B",
        bounds=[
            (_LOG_SIGMA_MIN, _LOG_SIGMA_MAX),
            *[(-bound, bound) for _ in range(n_slopes)],
        ],
    )
    theta_hat = np.asarray(result.x, dtype=np.float64)
    if not bool(result.success) or not bool(np.all(np.isfinite(theta_hat))):
        raise ModelFitError(
            f"Log-sigma MLE failed to converge for market {market.value!r}: "
            f"{result.message}"
        )

    fitted_market = FittedMarketModel(
        market=market,
        feature_names=feature_names,
        coefficients=tuple(float(v) for v in beta.tolist()),
        feature_center=tuple(float(v) for v in center.tolist()),
        feature_scale=tuple(float(v) for v in scale.tolist()),
        sigma_theta=tuple(float(v) for v in theta_hat.tolist()),
        z3_center=z3_center,
        z3_scale=z3_scale,
        zp_center=zp_center,
        zp_scale=zp_scale,
        sigma_feature_names=sigma_feature_names,
        sigma_centers=sigma_centers,
        sigma_scales=sigma_scales,
        mu_calibration_slope=mu_calibration_slope,
    )
    return fitted_market, np.abs(mu_pred)


def _compute_model_version(
    *,
    league_config: LeagueConfig,
    season: str,
    fit_as_of_utc: datetime,
    hyperparams: ModelHyperparams,
    spread_model: FittedMarketModel,
    total_model: FittedMarketModel,
) -> str:
    payload: dict[str, object] = {
        "league_id": league_config.league_id.value,
        "season": season,
        "fit_as_of_utc": format_utc_iso(fit_as_of_utc),
        "distribution": league_config.distribution.value,
        "df": league_config.df,
        "hyperparams": hyperparams.model_dump(mode="json"),
        "spread": spread_model.model_dump(mode="json"),
        "total": total_model.model_dump(mode="json"),
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    return (
        f"{league_config.league_id.value}-ridge-logsigma-"
        f"{hyperparams.feature_version.value}-{digest}"
    )


def fit_projection_model(
    *,
    league_config: LeagueConfig,
    season: str,
    samples: Sequence[TrainingSample],
    fit_as_of_utc: datetime,
    hyperparams: ModelHyperparams = ModelHyperparams(),
) -> FittedProjectionModel:
    """Fit isolated ridge mean and heteroscedastic log-sigma models for one league."""
    validated_fit_as_of, latest_tipoff = _validate_training_samples(
        league_config=league_config,
        samples=samples,
        fit_as_of_utc=fit_as_of_utc,
        season=season,
    )

    spread_rows: list[list[float]] = []
    total_rows: list[list[float]] = []
    v3_rows: list[float] = []
    vp_rows: list[float] = []
    inv_sqrt_rows: list[float] = []
    y_spread_rows: list[float] = []
    y_total_rows: list[float] = []

    for sample in samples:
        x_s, x_t, v_3par, v_pace, inv_sqrt_g = _extract_features_for_hyperparams(
            sample.features, hyperparams
        )
        spread_rows.append(x_s)
        total_rows.append(x_t)
        v3_rows.append(v_3par)
        vp_rows.append(v_pace)
        inv_sqrt_rows.append(inv_sqrt_g)
        y_spread_rows.append(float(sample.y_spread))
        y_total_rows.append(float(sample.y_total))

    x_spread_arr = np.asarray(spread_rows, dtype=np.float64)
    x_total_arr = np.asarray(total_rows, dtype=np.float64)
    v3_arr = np.asarray(v3_rows, dtype=np.float64)
    vp_arr = np.asarray(vp_rows, dtype=np.float64)
    inv_sqrt_arr = np.asarray(inv_sqrt_rows, dtype=np.float64)
    y_spread_arr = np.asarray(y_spread_rows, dtype=np.float64)
    y_total_arr = np.asarray(y_total_rows, dtype=np.float64)

    spread_slope = _fit_oos_calibration_slope(
        samples=samples,
        x_spread_arr=x_spread_arr,
        y_spread_raw=y_spread_arr,
        hyperparams=hyperparams,
    )
    spread_model, spread_abs_mu_arr = _fit_market_model(
        market=MarketType.SPREAD,
        x_raw=x_spread_arr,
        y_raw=y_spread_arr,
        v_3par=v3_arr,
        v_pace=vp_arr,
        inv_sqrt_min_games=inv_sqrt_arr,
        abs_mu_spread_override=None,
        distribution=league_config.distribution,
        df=league_config.df,
        hyperparams=hyperparams,
        mu_calibration_slope=spread_slope,
    )
    total_model, _ = _fit_market_model(
        market=MarketType.TOTAL,
        x_raw=x_total_arr,
        y_raw=y_total_arr,
        v_3par=v3_arr,
        v_pace=vp_arr,
        inv_sqrt_min_games=inv_sqrt_arr,
        abs_mu_spread_override=spread_abs_mu_arr,
        distribution=league_config.distribution,
        df=league_config.df,
        hyperparams=hyperparams,
        mu_calibration_slope=1.0,
    )
    model_version = _compute_model_version(
        league_config=league_config,
        season=season,
        fit_as_of_utc=validated_fit_as_of,
        hyperparams=hyperparams,
        spread_model=spread_model,
        total_model=total_model,
    )

    return FittedProjectionModel(
        league_id=league_config.league_id,
        season=season,
        model_version=model_version,
        fit_as_of_utc=validated_fit_as_of,
        trained_through_utc=latest_tipoff,
        n_train_games=len(samples),
        distribution=league_config.distribution,
        df=league_config.df,
        hyperparams=hyperparams,
        spread=spread_model,
        total=total_model,
    )


def _fit_baseline_market(
    *,
    y: FloatArray,
    distribution: DistributionFamily,
    df: float | None,
    market: MarketType,
) -> tuple[float, float]:
    mu = float(np.mean(y))
    residuals = y - mu
    residual_std = float(np.std(residuals))
    if not math.isfinite(residual_std) or residual_std < _RESIDUAL_STD_FLOOR:
        raise DegenerateSigmaError(
            f"Degenerate baseline residual std ({residual_std!r}) "
            f"for market {market.value!r}"
        )

    if distribution is DistributionFamily.NORMAL:
        if not (SIGMA_MIN <= residual_std <= SIGMA_MAX):
            raise DegenerateSigmaError(
                f"Baseline sigma {residual_std!r} outside [{SIGMA_MIN}, {SIGMA_MAX}]"
            )
        return mu, residual_std

    def _neg_log_lik_scalar(sigma: float) -> float:
        return float(-np.sum(student_t.logpdf(residuals, df=df, loc=0.0, scale=sigma)))

    result = minimize_scalar(
        _neg_log_lik_scalar,
        bounds=(SIGMA_MIN, SIGMA_MAX),
        method="bounded",
    )
    sigma_hat = float(result.x)
    if not bool(result.success) or not math.isfinite(sigma_hat):
        raise ModelFitError(
            f"Baseline scale MLE failed for market {market.value!r}"
        )
    if not (SIGMA_MIN <= sigma_hat <= SIGMA_MAX):
        raise DegenerateSigmaError(
            f"Baseline sigma {sigma_hat!r} outside [{SIGMA_MIN}, {SIGMA_MAX}]"
        )
    return mu, sigma_hat


def fit_baseline_model(
    *,
    league_config: LeagueConfig,
    samples: Sequence[TrainingSample],
    fit_as_of_utc: datetime,
) -> FittedBaselineModel:
    """Fit constant-mean and constant-MLE-scale benchmark strictly within one league."""
    validated_fit_as_of, _ = _validate_training_samples(
        league_config=league_config,
        samples=samples,
        fit_as_of_utc=fit_as_of_utc,
        season=None,
    )
    y_spread = np.asarray([float(s.y_spread) for s in samples], dtype=np.float64)
    y_total = np.asarray([float(s.y_total) for s in samples], dtype=np.float64)

    mu_spread, sigma_spread = _fit_baseline_market(
        y=y_spread,
        distribution=league_config.distribution,
        df=league_config.df,
        market=MarketType.SPREAD,
    )
    mu_total, sigma_total = _fit_baseline_market(
        y=y_total,
        distribution=league_config.distribution,
        df=league_config.df,
        market=MarketType.TOTAL,
    )

    return FittedBaselineModel(
        league_id=league_config.league_id,
        fit_as_of_utc=validated_fit_as_of,
        distribution=league_config.distribution,
        df=league_config.df,
        mu_spread=mu_spread,
        sigma_spread=sigma_spread,
        mu_total=mu_total,
        sigma_total=sigma_total,
    )


def _predict_market(
    *,
    market_model: FittedMarketModel,
    x_raw: list[float],
    v_3par: float,
    v_pace: float,
    inv_sqrt_min_games: float,
    abs_mu_spread_override: float | None,
    z_clip: float,
    league_config: LeagueConfig,
) -> MarketProjection:
    mu_raw = math.fsum(
        coef * ((val - cent) / scale)
        for coef, val, cent, scale in zip(
            market_model.coefficients,
            x_raw,
            market_model.feature_center,
            market_model.feature_scale,
            strict=True,
        )
    )
    mu = market_model.mu_calibration_slope * mu_raw
    if not math.isfinite(mu):
        raise ModelFitError(f"Non-finite mu predicted for {market_model.market.value!r}")
    if market_model.market is MarketType.SPREAD:
        if abs(mu) > 60.0:
            raise ModelFitError(f"SPREAD mu out of range: {mu!r}")
    elif not (50.0 <= mu <= 350.0):
        raise ModelFitError(f"TOTAL mu out of range: {mu!r}")

    if (
        market_model.sigma_feature_names == V3_SIGMA_FEATURE_NAMES
        and market_model.sigma_centers is not None
        and market_model.sigma_scales is not None
    ):
        abs_mu_val = abs(mu) if abs_mu_spread_override is None else abs_mu_spread_override
        raw_sigma_vals = (v_3par, v_pace, inv_sqrt_min_games, abs_mu_val)
        z_terms = [
            theta_i
            * min(z_clip, max(-z_clip, (val - cent) / scale))
            for theta_i, val, cent, scale in zip(
                market_model.sigma_theta[1:],
                raw_sigma_vals,
                market_model.sigma_centers,
                market_model.sigma_scales,
                strict=True,
            )
        ]
        log_sigma = market_model.sigma_theta[0] + math.fsum(z_terms)
    else:
        z3 = min(
            z_clip, max(-z_clip, (v_3par - market_model.z3_center) / market_model.z3_scale)
        )
        zp = min(
            z_clip, max(-z_clip, (v_pace - market_model.zp_center) / market_model.zp_scale)
        )
        log_sigma = (
            market_model.sigma_theta[0]
            + market_model.sigma_theta[1] * z3
            + market_model.sigma_theta[2] * zp
        )
    if (
        not math.isfinite(log_sigma)
        or log_sigma < _LOG_SIGMA_MIN - _LOG_SIGMA_BOUND_TOL
        or log_sigma > _LOG_SIGMA_MAX + _LOG_SIGMA_BOUND_TOL
    ):
        raise DegenerateSigmaError(
            f"Predicted log_sigma {log_sigma!r} outside valid bounds "
            f"for {market_model.market.value!r}"
        )
    sigma = math.exp(log_sigma)
    if not math.isfinite(sigma) or sigma < SIGMA_MIN or sigma > SIGMA_MAX:
        raise DegenerateSigmaError(
            f"Predicted sigma {sigma!r} outside [{SIGMA_MIN}, {SIGMA_MAX}] "
            f"for {market_model.market.value!r}"
        )

    max_sigma = league_config.max_sigma_for_market(market_model.market)
    return MarketProjection(
        market=market_model.market,
        distribution=league_config.distribution,
        df=league_config.df,
        mu=float(mu),
        sigma=float(sigma),
        max_sigma=max_sigma,
        sigma_above_max=bool(sigma > max_sigma),
    )


def project(
    *,
    model: FittedProjectionModel,
    features: MatchupFeatures,
    league_config: LeagueConfig,
) -> ProjectionResult:
    """Project Spread and Total (mu, sigma) from causal features and a frozen model."""
    if (
        features.league_id is not model.league_id
        or model.league_id is not league_config.league_id
    ):
        raise LeagueIsolationError(
            f"League mismatch: model={model.league_id.value!r}, "
            f"features={features.league_id.value!r}, "
            f"config={league_config.league_id.value!r}"
        )
    if (
        model.distribution is not league_config.distribution
        or model.df != league_config.df
    ):
        raise ModelConfigMismatchError(
            f"Model distribution ({model.distribution.value!r}, df={model.df!r}) "
            f"does not match config ({league_config.distribution.value!r}, "
            f"df={league_config.df!r})"
        )
    if model.fit_as_of_utc > features.tipoff_utc:
        raise DataLeakageError(
            f"Model fit_as_of_utc={format_utc_iso(model.fit_as_of_utc)} > "
            f"game tipoff_utc={format_utc_iso(features.tipoff_utc)}"
        )

    if not features.critical_data_complete:
        return ProjectionResult(
            league_id=features.league_id,
            game_id=features.game_id,
            as_of_utc=features.as_of_utc,
            model_version=model.model_version,
            critical_data_complete=False,
            spread=None,
            total=None,
            features=features,
        )

    expected_spread_names = feature_names_for_hyperparams(
        MarketType.SPREAD, model.hyperparams
    )
    expected_total_names = feature_names_for_hyperparams(
        MarketType.TOTAL, model.hyperparams
    )
    if (
        model.spread.feature_names != expected_spread_names
        or model.total.feature_names != expected_total_names
    ):
        raise ModelConfigMismatchError(
            "Model feature_names do not match model.hyperparams schema"
        )

    x_spread, x_total, v_3par, v_pace, inv_sqrt_min_games = (
        _extract_features_for_hyperparams(features, model.hyperparams)
    )
    spread_proj = _predict_market(
        market_model=model.spread,
        x_raw=x_spread,
        v_3par=v_3par,
        v_pace=v_pace,
        inv_sqrt_min_games=inv_sqrt_min_games,
        abs_mu_spread_override=None,
        z_clip=model.hyperparams.z_clip,
        league_config=league_config,
    )
    total_proj = _predict_market(
        market_model=model.total,
        x_raw=x_total,
        v_3par=v_3par,
        v_pace=v_pace,
        inv_sqrt_min_games=inv_sqrt_min_games,
        abs_mu_spread_override=abs(spread_proj.mu),
        z_clip=model.hyperparams.z_clip,
        league_config=league_config,
    )

    return ProjectionResult(
        league_id=features.league_id,
        game_id=features.game_id,
        as_of_utc=features.as_of_utc,
        model_version=model.model_version,
        critical_data_complete=True,
        spread=spread_proj,
        total=total_proj,
        features=features,
    )


__all__ = [
    "SPREAD_FEATURE_NAMES",
    "TOTAL_FEATURE_NAMES",
    "feature_names_for_hyperparams",
    "fit_baseline_model",
    "fit_projection_model",
    "project",
]
