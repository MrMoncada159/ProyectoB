"""Strict immutable Pydantic v2 contracts for Spec 03b projection modeling."""

from datetime import timedelta
from enum import StrEnum
import json
from typing import Annotated, Self

from pydantic import BaseModel, Field, model_serializer, model_validator

from backend.adapters.clock import format_utc_iso
from backend.adapters.stats_contracts import GameRecord, GameStatus, UtcDatetime
from backend.core_math import (
    STRICT,
    DegreesOfFreedom,
    DistributionFamily,
    LineProbabilityInput,
    MarketType,
    Selection,
)
from backend.leagues import LeagueId
from backend.modeling.exceptions import (
    IncompleteProjectionError,
    LeagueIsolationError,
)

GAME_COMPLETION_BUFFER = timedelta(hours=4)
BACK_TO_BACK_HOURS = 30.0
THREE_IN_FOUR_WINDOW = timedelta(hours=78)
REST_CAP_HOURS = 96.0
LEAGUE_REFERENCE_MIN_TEAM_GAMES = 20
SIGMA_MIN = 1.0
SIGMA_MAX = 50.0
MIN_TRAIN_SAMPLES = 30
DEFAULT_SOS_RIDGE_ALPHA = 10.0
DEFAULT_RECENCY_HALF_LIFE_GAMES = 3.0
DEFAULT_OPP_FG3_PCT_FALLBACK = 0.35
DEFAULT_SIGMA_FEATURE_NAMES: tuple[str, ...] = ("three_par", "pace")
V3_SIGMA_FEATURE_NAMES: tuple[str, ...] = (
    "three_par",
    "pace",
    "inv_sqrt_min_games",
    "abs_mu_spread",
)
DEFAULT_THREE_PT_LUCK_PRIOR_ATTEMPTS = 200.0
OOS_SLOPE_MIN = 0.70
OOS_SLOPE_MAX = 1.80

Ratio = Annotated[float, Field(ge=0.0, le=1.0)]


class FeatureVersion(StrEnum):
    """Supported causal feature schema versions for projection models."""

    V1 = "v1"
    V2 = "v2"
    V3 = "v3"


class FeatureFamily(StrEnum):
    """Optional causal feature families introduced in Spec 11 (model v2)."""

    SOS = "sos"
    RECENCY = "recency"
    TRAVEL = "travel"
    MATCHUPS = "matchups"


CANONICAL_FAMILY_ORDER: tuple[FeatureFamily, ...] = (
    FeatureFamily.SOS,
    FeatureFamily.RECENCY,
    FeatureFamily.TRAVEL,
    FeatureFamily.MATCHUPS,
)

_CANONICAL_FAMILY_INDEX: dict[FeatureFamily, int] = {
    family: idx for idx, family in enumerate(CANONICAL_FAMILY_ORDER)
}


class ModelHyperparams(BaseModel):
    """Deterministic regularization and scale-estimation hyperparameters."""

    model_config = STRICT

    ridge_alpha: float = Field(default=1.0, ge=0.0, le=10_000.0)
    z_clip: float = Field(default=3.0, gt=0.0, le=5.0)
    sigma_theta_bound: float = Field(default=0.5, gt=0.0, le=1.0)
    feature_version: FeatureVersion = FeatureVersion.V1
    enabled_families: tuple[FeatureFamily, ...] = ()
    ridge_alpha_spread: float | None = Field(default=None, ge=0.0, le=10_000.0)
    ridge_alpha_total: float | None = Field(default=None, ge=0.0, le=10_000.0)
    sos_ridge_alpha: float = Field(
        default=DEFAULT_SOS_RIDGE_ALPHA, gt=0.0, le=10_000.0
    )
    recency_half_life_games: float = Field(
        default=DEFAULT_RECENCY_HALF_LIFE_GAMES, gt=0.5, le=20.0
    )
    sos_margin_cap: float | None = Field(default=None, ge=10.0, le=60.0)
    three_pt_luck_weight: float = Field(default=0.0, ge=0.0, le=1.0)
    target_spread_winsor_cap: float | None = Field(default=None, ge=10.0, le=60.0)
    enable_v3_four_factors: bool = False
    enable_v3_luck_feature: bool = False
    enable_v3_sigma: bool = False
    sigma_reg_alpha: float = Field(default=0.0, ge=0.0, le=1000.0)
    enable_oos_slope_calibration: bool = False
    oos_slope_prior_weight: float = Field(default=400.0, ge=1.0, le=10_000.0)
    min_oos_calibration_samples: int = Field(default=40, ge=20, le=500)

    def _has_non_default_v3_fields(self) -> bool:
        return (
            self.sos_margin_cap is not None
            or self.three_pt_luck_weight != 0.0
            or self.target_spread_winsor_cap is not None
            or self.enable_v3_four_factors
            or self.enable_v3_luck_feature
            or self.enable_v3_sigma
            or self.sigma_reg_alpha != 0.0
            or self.enable_oos_slope_calibration
            or self.oos_slope_prior_weight != 400.0
            or self.min_oos_calibration_samples != 40
        )

    @model_validator(mode="after")
    def _validate_version_and_families(self) -> Self:
        if self.feature_version is FeatureVersion.V1:
            if self.enabled_families:
                raise ValueError(
                    "feature_version='v1' requires enabled_families to be empty"
                )
            if self._has_non_default_v3_fields():
                raise ValueError(
                    "feature_version='v1' does not accept non-default v3 parameters"
                )
            return self

        if not self.enabled_families:
            raise ValueError(
                f"feature_version={self.feature_version.value!r} requires at least one enabled feature family"
            )
        if len(set(self.enabled_families)) != len(self.enabled_families):
            raise ValueError("enabled_families must not contain duplicates")
        order_indices = [_CANONICAL_FAMILY_INDEX[f] for f in self.enabled_families]
        if order_indices != sorted(order_indices):
            raise ValueError(
                "enabled_families must follow canonical order "
                f"{tuple(f.value for f in CANONICAL_FAMILY_ORDER)}"
            )
        if (
            self.feature_version is FeatureVersion.V2
            and self._has_non_default_v3_fields()
        ):
            raise ValueError(
                "feature_version='v2' does not accept non-default v3 parameters"
            )
        return self

    def effective_ridge_alpha(self, market: MarketType) -> float:
        """Return market-specific ridge alpha, falling back to shared ridge_alpha."""
        if market is MarketType.SPREAD and self.ridge_alpha_spread is not None:
            return self.ridge_alpha_spread
        if market is MarketType.TOTAL and self.ridge_alpha_total is not None:
            return self.ridge_alpha_total
        return self.ridge_alpha

    @model_serializer(mode="plain")
    def _serialize_backward_compatible(self) -> dict[str, object]:
        has_v3 = self._has_non_default_v3_fields()
        is_legacy_v1 = (
            self.feature_version is FeatureVersion.V1
            and not self.enabled_families
            and self.ridge_alpha_spread is None
            and self.ridge_alpha_total is None
            and self.sos_ridge_alpha == DEFAULT_SOS_RIDGE_ALPHA
            and self.recency_half_life_games == DEFAULT_RECENCY_HALF_LIFE_GAMES
            and not has_v3
        )
        if is_legacy_v1:
            return {
                "ridge_alpha": self.ridge_alpha,
                "z_clip": self.z_clip,
                "sigma_theta_bound": self.sigma_theta_bound,
            }
        payload: dict[str, object] = {
            "ridge_alpha": self.ridge_alpha,
            "z_clip": self.z_clip,
            "sigma_theta_bound": self.sigma_theta_bound,
            "feature_version": self.feature_version.value,
            "enabled_families": [family.value for family in self.enabled_families],
            "ridge_alpha_spread": self.ridge_alpha_spread,
            "ridge_alpha_total": self.ridge_alpha_total,
            "sos_ridge_alpha": self.sos_ridge_alpha,
            "recency_half_life_games": self.recency_half_life_games,
        }
        if self.feature_version is FeatureVersion.V3 or has_v3:
            payload.update(
                {
                    "sos_margin_cap": self.sos_margin_cap,
                    "three_pt_luck_weight": self.three_pt_luck_weight,
                    "target_spread_winsor_cap": self.target_spread_winsor_cap,
                    "enable_v3_four_factors": self.enable_v3_four_factors,
                    "enable_v3_luck_feature": self.enable_v3_luck_feature,
                    "enable_v3_sigma": self.enable_v3_sigma,
                    "sigma_reg_alpha": self.sigma_reg_alpha,
                    "enable_oos_slope_calibration": self.enable_oos_slope_calibration,
                    "oos_slope_prior_weight": self.oos_slope_prior_weight,
                    "min_oos_calibration_samples": self.min_oos_calibration_samples,
                }
            )
        return payload


class WalkForwardConfig(BaseModel):
    """Expanding chronological walk-forward fold sizing configuration."""

    model_config = STRICT

    min_train_games: int = Field(default=80, ge=MIN_TRAIN_SAMPLES, le=5_000)
    test_block_games: int = Field(default=20, ge=5, le=500)


class MissingReason(StrEnum):
    """Structured reasons why matchup features lack critical historical data."""

    HOME_INSUFFICIENT_GAMES = "home_insufficient_games"
    AWAY_INSUFFICIENT_GAMES = "away_insufficient_games"
    HOME_NO_PREVIOUS_GAME = "home_no_previous_game"
    AWAY_NO_PREVIOUS_GAME = "away_no_previous_game"
    LEAGUE_REFERENCE_UNAVAILABLE = "league_reference_unavailable"


class TargetGame(BaseModel):
    """Target scheduled or historical matchup to project causally."""

    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    season: str = Field(min_length=4, max_length=32)
    tipoff_utc: UtcDatetime
    home_team_id: str = Field(min_length=1, max_length=64)
    away_team_id: str = Field(min_length=1, max_length=64)
    is_neutral_site: bool = False

    @model_validator(mode="after")
    def _validate_teams_distinct(self) -> Self:
        if self.home_team_id == self.away_team_id:
            raise ValueError("home_team_id and away_team_id must be distinct")
        return self

    @classmethod
    def from_game_record(cls, game: GameRecord) -> Self:
        """Build a TargetGame directly from a validated GameRecord."""
        return cls(
            league_id=game.league_id,
            game_id=game.game_id,
            season=game.season,
            tipoff_utc=game.tipoff_utc,
            home_team_id=game.home_team_id,
            away_team_id=game.away_team_id,
            is_neutral_site=game.is_neutral_site,
        )


class WindowStats(BaseModel):
    """Exponentially weighted rolling Four Factors, shooting profile, and ratings."""

    model_config = STRICT

    window_games: int = Field(ge=2, le=100)
    games_used: int = Field(ge=1, le=100)
    half_life_games: float = Field(gt=0.0, le=50.0)
    efg_pct: Ratio
    tov_pct: Ratio
    orb_pct: Ratio
    drb_pct: Ratio
    ftr: float = Field(ge=0.0, le=2.0)
    opp_efg_pct: Ratio
    opp_tov_pct: Ratio
    opp_ftr: float = Field(ge=0.0, le=2.0)
    three_par: Ratio
    pace: float = Field(gt=0.0, le=200.0)
    ortg: float = Field(gt=0.0, le=250.0)
    drtg: float = Field(gt=0.0, le=250.0)

    @model_validator(mode="after")
    def _validate_window(self) -> Self:
        if self.games_used > self.window_games:
            raise ValueError("games_used must be <= window_games")
        if abs(self.half_life_games - (self.window_games / 2.0)) > 1e-12:
            raise ValueError("half_life_games must equal window_games / 2.0")
        return self


class TeamFeatureSnapshot(BaseModel):
    """Causal historical summary and rest indicators for one team in a league."""

    model_config = STRICT

    league_id: LeagueId
    team_id: str = Field(min_length=1, max_length=64)
    games_available: int = Field(ge=0)
    critical_data_complete: bool
    short: WindowStats | None
    long: WindowStats | None
    long_window_full: bool
    rest_hours: float | None = Field(default=None, gt=0.0)
    is_back_to_back: bool
    is_three_in_four: bool

    @model_validator(mode="after")
    def _validate_completeness(self) -> Self:
        has_windows = self.short is not None and self.long is not None
        if self.critical_data_complete != has_windows:
            raise ValueError(
                "critical_data_complete must match presence of both short and long windows"
            )
        if not self.critical_data_complete and self.long_window_full:
            raise ValueError("long_window_full cannot be True when data is incomplete")
        if self.long is not None:
            expected_full = self.long.games_used == self.long.window_games
            if self.long_window_full != expected_full:
                raise ValueError(
                    "long_window_full must equal (long.games_used == long.window_games)"
                )
        if self.rest_hours is None and (self.is_back_to_back or self.is_three_in_four):
            raise ValueError(
                "Fatigue flags must be False when rest_hours is None"
            )
        return self


class LeagueReference(BaseModel):
    """Unweighted season-to-date league baseline averages strictly within one league."""

    model_config = STRICT

    lg_pace: float = Field(gt=0.0, le=200.0)
    lg_ortg: float = Field(gt=0.0, le=250.0)
    lg_three_par: Ratio
    team_games_used: int = Field(ge=LEAGUE_REFERENCE_MIN_TEAM_GAMES)


class TeamV2Snapshot(BaseModel):
    """Causal Spec 11 v2 team indicators (SOS, fast recency, 3P defense, travel)."""

    model_config = STRICT

    ortg_sos: float = Field(gt=0.0, le=250.0)
    drtg_sos: float = Field(gt=0.0, le=250.0)
    pace_sos: float = Field(gt=0.0, le=200.0)
    ortg_fast: float = Field(gt=0.0, le=250.0)
    drtg_fast: float = Field(gt=0.0, le=250.0)
    pace_fast: float = Field(gt=0.0, le=200.0)
    efg_fast: Ratio
    tov_fast: Ratio
    orb_fast: Ratio
    drb_fast: Ratio
    ftr_fast: float = Field(ge=0.0, le=2.0)
    opp_three_par: Ratio
    opp_fg3_pct: Ratio
    travel_km: float = Field(ge=0.0, le=5000.0)
    abs_tz_shift: float = Field(ge=0.0, le=3.0)
    road_trip_length: int = Field(ge=0, le=6)


class MatchupFeaturesV2(BaseModel):
    """Causal Spec 11 v2 extension payload attached when critical data is complete."""

    model_config = STRICT

    sos_ridge_alpha: float = Field(gt=0.0, le=10_000.0)
    recency_half_life_games: float = Field(gt=0.5, le=20.0)
    home: TeamV2Snapshot
    away: TeamV2Snapshot
    away_at_altitude: bool
    altitude_game: bool


class TeamV3Snapshot(BaseModel):
    """Causal Spec 16 v3 Bayesian 3-point shooting luck residuals for one team."""

    model_config = STRICT

    off_3p_luck: float = Field(ge=-50.0, le=50.0)
    def_3p_luck: float = Field(ge=-50.0, le=50.0)


class MatchupFeaturesV3(BaseModel):
    """Causal Spec 16 v3 extension payload attached when critical data is complete."""

    model_config = STRICT

    sos_ridge_alpha: float = Field(gt=0.0, le=10_000.0)
    sos_margin_cap: float | None = Field(default=None, ge=10.0, le=60.0)
    three_pt_luck_weight: float = Field(default=0.0, ge=0.0, le=1.0)
    lg_fg3_pct: Ratio
    home: TeamV3Snapshot
    away: TeamV3Snapshot


class MatchupFeatures(BaseModel):
    """Auditable strictly causal feature snapshot for a single matchup."""

    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    season: str = Field(min_length=4, max_length=32)
    as_of_utc: UtcDatetime
    data_cutoff_utc: UtcDatetime
    tipoff_utc: UtcDatetime
    is_neutral_site: bool
    home: TeamFeatureSnapshot
    away: TeamFeatureSnapshot
    league_reference: LeagueReference | None
    critical_data_complete: bool
    missing_reasons: tuple[MissingReason, ...]
    v2_features: MatchupFeaturesV2 | None = None
    v3_features: MatchupFeaturesV3 | None = None

    @model_validator(mode="after")
    def _validate_matchup(self) -> Self:
        if self.home.team_id == self.away.team_id:
            raise ValueError("home and away team_id must be distinct")
        if self.home.league_id is not self.league_id or self.away.league_id is not self.league_id:
            raise ValueError("home and away snapshots must match matchup league_id")
        if self.data_cutoff_utc != self.as_of_utc - GAME_COMPLETION_BUFFER:
            raise ValueError("data_cutoff_utc must equal as_of_utc - GAME_COMPLETION_BUFFER")
        if self.as_of_utc > self.tipoff_utc:
            raise ValueError("as_of_utc must be <= tipoff_utc")
        if len(set(self.missing_reasons)) != len(self.missing_reasons):
            raise ValueError("missing_reasons must not contain duplicates")
        if self.critical_data_complete:
            if self.missing_reasons:
                raise ValueError("complete matchup must have empty missing_reasons")
            if not self.home.critical_data_complete or not self.away.critical_data_complete:
                raise ValueError("complete matchup requires complete home and away snapshots")
            if self.league_reference is None:
                raise ValueError("complete matchup requires league_reference")
            if self.home.rest_hours is None or self.away.rest_hours is None:
                raise ValueError("complete matchup requires rest_hours for both teams")
        elif not self.missing_reasons:
            raise ValueError("incomplete matchup must declare at least one missing reason")
        return self

    def features_json(self) -> str:
        """Serialize features as deterministic canonical JSON with 27-char UTC timestamps."""
        payload = self.model_dump(mode="json")
        if self.v2_features is None:
            payload.pop("v2_features", None)
        if self.v3_features is None:
            payload.pop("v3_features", None)
        payload["as_of_utc"] = format_utc_iso(self.as_of_utc)
        payload["data_cutoff_utc"] = format_utc_iso(self.data_cutoff_utc)
        payload["tipoff_utc"] = format_utc_iso(self.tipoff_utc)
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


class TrainingSample(BaseModel):
    """Complete causal feature snapshot paired with finalized game targets."""

    model_config = STRICT

    features: MatchupFeatures
    y_spread: int = Field(ge=-250, le=250)
    y_total: int = Field(ge=1, le=500)

    @model_validator(mode="after")
    def _validate_sample(self) -> Self:
        if not self.features.critical_data_complete:
            raise ValueError("TrainingSample requires critical_data_complete=True")
        if self.y_spread == 0:
            raise ValueError("y_spread cannot be 0 for a FINAL basketball game")
        return self

    @classmethod
    def from_game(cls, features: MatchupFeatures, game: GameRecord) -> Self:
        """Pair causal features with the finalized outcome of the exact same game."""
        if game.league_id is not features.league_id:
            raise LeagueIsolationError(
                f"Game {game.game_id!r} belongs to {game.league_id.value!r}, "
                f"not {features.league_id.value!r}"
            )
        if game.game_id != features.game_id:
            raise ValueError(f"game_id mismatch: {game.game_id!r} != {features.game_id!r}")
        if game.season != features.season:
            raise ValueError(f"season mismatch: {game.season!r} != {features.season!r}")
        if game.tipoff_utc != features.tipoff_utc:
            raise ValueError(f"tipoff_utc mismatch for game {game.game_id!r}")
        if game.status is not GameStatus.FINAL:
            raise ValueError(
                f"Game {game.game_id!r} must be FINAL, got {game.status.value!r}"
            )
        if game.home_score is None or game.away_score is None:
            raise ValueError(f"FINAL game {game.game_id!r} requires non-null scores")
        return cls(
            features=features,
            y_spread=int(game.home_score - game.away_score),
            y_total=int(game.home_score + game.away_score),
        )


def _validate_distribution_df(distribution: DistributionFamily, df: float | None) -> None:
    if distribution is DistributionFamily.STUDENT_T and df is None:
        raise ValueError("STUDENT_T distribution requires df")
    if distribution is DistributionFamily.NORMAL and df is not None:
        raise ValueError("NORMAL distribution must have df=None")


class FittedMarketModel(BaseModel):
    """Frozen ridge coefficients, scalers, and heteroscedastic log-sigma parameters."""

    model_config = STRICT

    market: MarketType
    feature_names: tuple[str, ...] = Field(min_length=1)
    coefficients: tuple[float, ...]
    feature_center: tuple[float, ...]
    feature_scale: tuple[float, ...]
    sigma_theta: tuple[float, ...]
    z3_center: float
    z3_scale: float = Field(gt=0.0)
    zp_center: float
    zp_scale: float = Field(gt=0.0)
    sigma_feature_names: tuple[str, ...] = DEFAULT_SIGMA_FEATURE_NAMES
    sigma_centers: tuple[float, ...] | None = None
    sigma_scales: tuple[float, ...] | None = None
    mu_calibration_slope: float = Field(default=1.0, ge=0.6, le=2.0)

    @model_validator(mode="after")
    def _validate_lengths_and_scales(self) -> Self:
        n = len(self.feature_names)
        if (
            len(self.coefficients) != n
            or len(self.feature_center) != n
            or len(self.feature_scale) != n
        ):
            raise ValueError(
                "coefficients, feature_center, and feature_scale must match feature_names length"
            )
        if any(scale <= 0.0 for scale in self.feature_scale):
            raise ValueError("All feature_scale entries must be strictly positive")
        n_sigma = len(self.sigma_feature_names)
        if len(self.sigma_theta) != 1 + n_sigma:
            raise ValueError(
                f"sigma_theta length ({len(self.sigma_theta)}) must equal "
                f"1 + len(sigma_feature_names) ({1 + n_sigma})"
            )
        if (self.sigma_centers is None) != (self.sigma_scales is None):
            raise ValueError(
                "sigma_centers and sigma_scales must both be provided or both be None"
            )
        if self.sigma_centers is not None and self.sigma_scales is not None:
            if len(self.sigma_centers) != n_sigma or len(self.sigma_scales) != n_sigma:
                raise ValueError(
                    "sigma_centers and sigma_scales must match sigma_feature_names length"
                )
            if any(scale <= 0.0 for scale in self.sigma_scales):
                raise ValueError("All sigma_scales entries must be strictly positive")
        return self

    @model_serializer(mode="plain")
    def _serialize_backward_compatible(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "market": self.market.value,
            "feature_names": list(self.feature_names),
            "coefficients": list(self.coefficients),
            "feature_center": list(self.feature_center),
            "feature_scale": list(self.feature_scale),
            "sigma_theta": list(self.sigma_theta),
            "z3_center": self.z3_center,
            "z3_scale": self.z3_scale,
            "zp_center": self.zp_center,
            "zp_scale": self.zp_scale,
        }
        is_legacy = (
            self.sigma_feature_names == DEFAULT_SIGMA_FEATURE_NAMES
            and self.sigma_centers is None
            and self.sigma_scales is None
            and self.mu_calibration_slope == 1.0
        )
        if not is_legacy:
            payload.update(
                {
                    "sigma_feature_names": list(self.sigma_feature_names),
                    "sigma_centers": (
                        list(self.sigma_centers)
                        if self.sigma_centers is not None
                        else None
                    ),
                    "sigma_scales": (
                        list(self.sigma_scales)
                        if self.sigma_scales is not None
                        else None
                    ),
                    "mu_calibration_slope": self.mu_calibration_slope,
                }
            )
        return payload


class FittedProjectionModel(BaseModel):
    """Immutable per-league fitted projection model for Spread and Total."""

    model_config = STRICT

    league_id: LeagueId
    season: str = Field(min_length=4, max_length=32)
    model_version: str = Field(
        pattern=r"^(nba|euroleague|ncaab)-ridge-logsigma-v[123]-[0-9a-f]{12}$"
    )
    fit_as_of_utc: UtcDatetime
    trained_through_utc: UtcDatetime
    n_train_games: int = Field(ge=MIN_TRAIN_SAMPLES)
    distribution: DistributionFamily
    df: DegreesOfFreedom | None
    hyperparams: ModelHyperparams
    spread: FittedMarketModel
    total: FittedMarketModel

    @model_validator(mode="after")
    def _validate_model(self) -> Self:
        expected_prefix = (
            f"{self.league_id.value}-ridge-logsigma-"
            f"{self.hyperparams.feature_version.value}-"
        )
        if not self.model_version.startswith(expected_prefix):
            raise ValueError(
                f"model_version {self.model_version!r} must start with {expected_prefix!r}"
            )
        if self.trained_through_utc + GAME_COMPLETION_BUFFER > self.fit_as_of_utc:
            raise ValueError(
                "trained_through_utc + GAME_COMPLETION_BUFFER must be <= fit_as_of_utc"
            )
        _validate_distribution_df(self.distribution, self.df)
        if self.spread.market is not MarketType.SPREAD:
            raise ValueError("spread model must have market=SPREAD")
        if self.total.market is not MarketType.TOTAL:
            raise ValueError("total model must have market=TOTAL")
        return self


class FittedBaselineModel(BaseModel):
    """Constant-mean and constant-MLE-scale benchmark model per league."""

    model_config = STRICT

    league_id: LeagueId
    fit_as_of_utc: UtcDatetime
    distribution: DistributionFamily
    df: DegreesOfFreedom | None
    mu_spread: float
    sigma_spread: float = Field(ge=SIGMA_MIN, le=SIGMA_MAX)
    mu_total: float
    sigma_total: float = Field(ge=SIGMA_MIN, le=SIGMA_MAX)

    @model_validator(mode="after")
    def _validate_baseline(self) -> Self:
        _validate_distribution_df(self.distribution, self.df)
        return self


class MarketProjection(BaseModel):
    """Projected location and scale parameters for a single market."""

    model_config = STRICT

    market: MarketType
    distribution: DistributionFamily
    df: DegreesOfFreedom | None
    mu: float
    sigma: float = Field(ge=SIGMA_MIN, le=SIGMA_MAX)
    max_sigma: float = Field(gt=0.0, le=50.0)
    sigma_above_max: bool

    @model_validator(mode="after")
    def _validate_projection(self) -> Self:
        _validate_distribution_df(self.distribution, self.df)
        if self.market is MarketType.SPREAD:
            if abs(self.mu) > 60.0:
                raise ValueError("SPREAD mu must satisfy |mu| <= 60.0")
        elif not (50.0 <= self.mu <= 350.0):
            raise ValueError("TOTAL mu must lie in [50.0, 350.0]")
        expected_flag = self.sigma > self.max_sigma
        if self.sigma_above_max != expected_flag:
            raise ValueError("sigma_above_max must equal (sigma > max_sigma)")
        return self


class ProjectionResult(BaseModel):
    """Complete auditable matchup projection ready for Spec 01 and Spec 06."""

    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    as_of_utc: UtcDatetime
    model_version: str = Field(
        pattern=r"^(nba|euroleague|ncaab)-ridge-logsigma-v[123]-[0-9a-f]{12}$"
    )
    critical_data_complete: bool
    spread: MarketProjection | None
    total: MarketProjection | None
    features: MatchupFeatures

    @model_validator(mode="after")
    def _validate_result(self) -> Self:
        if self.league_id is not self.features.league_id:
            raise ValueError("ProjectionResult league_id must match features.league_id")
        if self.game_id != self.features.game_id:
            raise ValueError("ProjectionResult game_id must match features.game_id")
        if self.as_of_utc != self.features.as_of_utc:
            raise ValueError("ProjectionResult as_of_utc must match features.as_of_utc")
        if self.critical_data_complete != self.features.critical_data_complete:
            raise ValueError(
                "ProjectionResult critical_data_complete must match features"
            )
        has_both = self.spread is not None and self.total is not None
        if self.critical_data_complete != has_both:
            raise ValueError(
                "critical_data_complete must match presence of both spread and total"
            )
        if self.spread is not None and self.spread.market is not MarketType.SPREAD:
            raise ValueError("spread field must have market=SPREAD")
        if self.total is not None and self.total.market is not MarketType.TOTAL:
            raise ValueError("total field must have market=TOTAL")
        return self

    def to_line_probability_input(
        self, *, market: MarketType, selection: Selection, line: float
    ) -> LineProbabilityInput:
        """Convert a complete market projection into Spec 01 LineProbabilityInput."""
        if not self.critical_data_complete:
            raise IncompleteProjectionError(
                f"Cannot build LineProbabilityInput for incomplete game {self.game_id!r}"
            )
        projection = self.spread if market is MarketType.SPREAD else self.total
        if projection is None:
            raise IncompleteProjectionError(
                f"Missing {market.value!r} projection for game {self.game_id!r}"
            )
        return LineProbabilityInput(
            market=market,
            selection=selection,
            line=line,
            mu=projection.mu,
            sigma=projection.sigma,
            distribution=projection.distribution,
            df=projection.df,
        )


class MarketFoldMetrics(BaseModel):
    """Per-fold out-of-sample NLL and CRPS summary for a single market."""

    model_config = STRICT

    market: MarketType
    n_scored: int = Field(ge=1)
    model_mean_nll: float
    model_mean_crps: float = Field(ge=0.0)
    baseline_mean_nll: float
    baseline_mean_crps: float = Field(ge=0.0)


class FoldMetrics(BaseModel):
    """Audit record for one expanding chronological walk-forward fold."""

    model_config = STRICT

    fold_index: int = Field(ge=0)
    fit_as_of_utc: UtcDatetime
    test_start_utc: UtcDatetime
    test_end_utc: UtcDatetime
    n_train: int = Field(ge=MIN_TRAIN_SAMPLES)
    model_version: str = Field(
        pattern=r"^(nba|euroleague|ncaab)-ridge-logsigma-v[123]-[0-9a-f]{12}$"
    )
    spread: MarketFoldMetrics
    total: MarketFoldMetrics

    @model_validator(mode="after")
    def _validate_fold(self) -> Self:
        if not (self.fit_as_of_utc <= self.test_start_utc <= self.test_end_utc):
            raise ValueError(
                "Fold timestamps must satisfy fit_as_of_utc <= test_start_utc <= test_end_utc"
            )
        if self.spread.market is not MarketType.SPREAD:
            raise ValueError("spread fold metrics must have market=SPREAD")
        if self.total.market is not MarketType.TOTAL:
            raise ValueError("total fold metrics must have market=TOTAL")
        return self


class MarketBacktestSummary(BaseModel):
    """Aggregated out-of-sample walk-forward comparison against the league baseline."""

    model_config = STRICT

    market: MarketType
    n_scored: int = Field(ge=1)
    model_mean_nll: float
    model_mean_crps: float = Field(ge=0.0)
    baseline_mean_nll: float
    baseline_mean_crps: float = Field(ge=0.0)
    nll_improvement: float
    crps_improvement: float
    beats_baseline: bool

    @model_validator(mode="after")
    def _validate_summary(self) -> Self:
        expected_nll_imp = self.baseline_mean_nll - self.model_mean_nll
        expected_crps_imp = self.baseline_mean_crps - self.model_mean_crps
        if abs(self.nll_improvement - expected_nll_imp) > 1e-12:
            raise ValueError(
                "nll_improvement must equal baseline_mean_nll - model_mean_nll"
            )
        if abs(self.crps_improvement - expected_crps_imp) > 1e-12:
            raise ValueError(
                "crps_improvement must equal baseline_mean_crps - model_mean_crps"
            )
        expected_beats = self.nll_improvement > 0.0 and self.crps_improvement > 0.0
        if self.beats_baseline != expected_beats:
            raise ValueError(
                "beats_baseline must equal (nll_improvement > 0 and crps_improvement > 0)"
            )
        return self


class WalkForwardReport(BaseModel):
    """Full reproducible output of an isolated league walk-forward evaluation."""

    model_config = STRICT

    league_id: LeagueId
    season: str = Field(min_length=4, max_length=32)
    evaluation_as_of_utc: UtcDatetime
    config: WalkForwardConfig
    hyperparams: ModelHyperparams
    n_games_universe: int = Field(ge=0)
    n_eligible: int = Field(ge=0)
    n_skipped_incomplete: int = Field(ge=0)
    folds: tuple[FoldMetrics, ...] = Field(min_length=1)
    spread: MarketBacktestSummary
    total: MarketBacktestSummary
    beats_baseline: bool

    @model_validator(mode="after")
    def _validate_report(self) -> Self:
        if self.n_games_universe != self.n_eligible + self.n_skipped_incomplete:
            raise ValueError(
                "n_games_universe must equal n_eligible + n_skipped_incomplete"
            )
        if self.spread.market is not MarketType.SPREAD:
            raise ValueError("spread summary must have market=SPREAD")
        if self.total.market is not MarketType.TOTAL:
            raise ValueError("total summary must have market=TOTAL")
        expected_beats = self.spread.beats_baseline and self.total.beats_baseline
        if self.beats_baseline != expected_beats:
            raise ValueError(
                "beats_baseline must equal (spread.beats_baseline and total.beats_baseline)"
            )
        return self
