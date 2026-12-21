"""Strict Pydantic v2 contracts and invariants for core math."""

from enum import StrEnum
import math
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

STRICT = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)

OVERROUND_TOL = 1e-12
LINE_TOL = 1e-9
PROB_SUM_TOL = 1e-9
DEVIG_SUM_TOL = 1e-12
EV_SIGN_TOL = 1e-12

DecimalOdds = Annotated[float, Field(gt=1.0, le=1000.0)]
Probability = Annotated[float, Field(ge=0.0, le=1.0)]
DegreesOfFreedom = Annotated[float, Field(gt=2.0, le=1000.0)]


class DevigMethod(StrEnum):
    """Supported de-vigging methods."""

    PROPORTIONAL = "proportional"
    POWER = "power"


class MarketType(StrEnum):
    """Supported basketball markets."""

    SPREAD = "spread"
    TOTAL = "total"


class Selection(StrEnum):
    """Supported market selections."""

    HOME = "home"
    AWAY = "away"
    OVER = "over"
    UNDER = "under"


class LineType(StrEnum):
    """Line granularity classification."""

    HALF = "half"
    INTEGER = "integer"
    QUARTER = "quarter"


class DistributionFamily(StrEnum):
    """Supported parametric score distributions."""

    NORMAL = "normal"
    STUDENT_T = "student_t"


class CircuitBreaker(StrEnum):
    """Risk circuit breakers in fixed reporting order."""

    MISSING_CRITICAL_DATA = "missing_critical_data"
    SIGMA_ABOVE_MAX = "sigma_above_max"
    EV_BELOW_MIN = "ev_below_min"
    DRAWDOWN_LIMIT = "drawdown_limit"
    DAILY_EXPOSURE_EXHAUSTED = "daily_exposure_exhausted"


_BREAKER_ORDER: dict[CircuitBreaker, int] = {
    breaker: idx for idx, breaker in enumerate(CircuitBreaker)
}


class DevigInput(BaseModel):
    """Input odds and method for market de-vigging."""

    model_config = STRICT

    decimal_odds: tuple[DecimalOdds, ...] = Field(min_length=2, max_length=20)
    method: DevigMethod

    @model_validator(mode="after")
    def _validate_overround(self) -> Self:
        overround = math.fsum(1.0 / odd for odd in self.decimal_odds)
        if overround < 1.0 - OVERROUND_TOL:
            raise ValueError(
                f"Overround must be >= {1.0 - OVERROUND_TOL}, got {overround!r}"
            )
        return self


class DevigResult(BaseModel):
    """Validated output of market de-vigging."""

    model_config = STRICT

    method: DevigMethod
    decimal_odds: tuple[DecimalOdds, ...]
    implied_probabilities: tuple[Probability, ...]
    overround: float = Field(ge=1.0 - OVERROUND_TOL)
    margin_pct: float = Field(ge=0.0)
    fair_probabilities: tuple[Probability, ...]
    fair_odds: tuple[float, ...]
    power_exponent: float | None

    @model_validator(mode="after")
    def _validate_invariants(self) -> Self:
        n = len(self.decimal_odds)
        if (
            len(self.implied_probabilities) != n
            or len(self.fair_probabilities) != n
            or len(self.fair_odds) != n
        ):
            raise ValueError("All odds and probability tuples must have equal length")

        if abs(math.fsum(self.fair_probabilities) - 1.0) > DEVIG_SUM_TOL:
            raise ValueError("fair_probabilities must sum to 1.0 within 1e-12")

        for prob, fo in zip(self.fair_probabilities, self.fair_odds, strict=True):
            if not (0.0 < prob < 1.0):
                raise ValueError("Each fair probability must lie strictly in (0, 1)")
            if abs(fo * prob - 1.0) > DEVIG_SUM_TOL:
                raise ValueError("fair_odds[i] * fair_probabilities[i] must equal 1.0")

        if abs(self.overround - 1.0) <= OVERROUND_TOL:
            if self.margin_pct != 0.0:
                raise ValueError("margin_pct must be 0.0 when overround == 1.0")
            if self.fair_probabilities != self.implied_probabilities:
                raise ValueError(
                    "fair_probabilities must equal implied_probabilities when overround == 1.0"
                )
            if self.fair_odds != self.decimal_odds:
                raise ValueError(
                    "fair_odds must equal decimal_odds when overround == 1.0"
                )
            if self.method is DevigMethod.POWER and self.power_exponent != 1.0:
                raise ValueError(
                    "power_exponent must be 1.0 for POWER method when overround == 1.0"
                )
            if self.method is DevigMethod.PROPORTIONAL and self.power_exponent is not None:
                raise ValueError("power_exponent must be None for PROPORTIONAL method")
        else:
            if self.margin_pct <= 0.0:
                raise ValueError("margin_pct must be > 0.0 when overround > 1.0")
            for fo, odd in zip(self.fair_odds, self.decimal_odds, strict=True):
                if fo <= odd:
                    raise ValueError(
                        "Each fair_odds[i] must be strictly greater than decimal_odds[i]"
                    )
            if self.method is DevigMethod.POWER:
                if self.power_exponent is None or self.power_exponent <= 1.0:
                    raise ValueError(
                        "power_exponent must be > 1.0 for POWER method when overround > 1.0"
                    )
            elif self.power_exponent is not None:
                raise ValueError("power_exponent must be None for PROPORTIONAL method")

        return self


class LineProbabilityInput(BaseModel):
    """Input parameters for computing outcome probabilities on a line."""

    model_config = STRICT

    market: MarketType
    selection: Selection
    line: float
    mu: float
    sigma: float = Field(gt=0.0, le=50.0)
    distribution: DistributionFamily
    df: DegreesOfFreedom | None = None

    @model_validator(mode="after")
    def _validate_domain(self) -> Self:
        if self.market is MarketType.SPREAD:
            if self.selection not in (Selection.HOME, Selection.AWAY):
                raise ValueError("SPREAD selection must be HOME or AWAY")
            if abs(self.line) > 60.0 or abs(self.mu) > 60.0:
                raise ValueError("SPREAD line and mu must satisfy |value| <= 60.0")
        else:
            if self.selection not in (Selection.OVER, Selection.UNDER):
                raise ValueError("TOTAL selection must be OVER or UNDER")
            if not (50.0 <= self.line <= 350.0) or not (50.0 <= self.mu <= 350.0):
                raise ValueError("TOTAL line and mu must lie in [50.0, 350.0]")

        scaled = 4.0 * self.line
        if abs(scaled - round(scaled)) >= LINE_TOL:
            raise ValueError(f"line must be a multiple of 0.25, got {self.line!r}")

        if self.distribution is DistributionFamily.STUDENT_T and self.df is None:
            raise ValueError("STUDENT_T distribution requires df")
        if self.distribution is DistributionFamily.NORMAL and self.df is not None:
            raise ValueError("NORMAL distribution must have df=None")

        return self


class LegProbabilities(BaseModel):
    """Single settlement leg probabilities."""

    model_config = STRICT

    line: float
    stake_weight: float
    p_win: Probability
    p_push: Probability
    p_loss: Probability

    @model_validator(mode="after")
    def _validate_leg(self) -> Self:
        if self.stake_weight not in (1.0, 0.5):
            raise ValueError("stake_weight must be 1.0 or 0.5")
        if abs(math.fsum((self.p_win, self.p_push, self.p_loss)) - 1.0) >= PROB_SUM_TOL:
            raise ValueError("Leg probabilities must sum to 1.0 within 1e-9")
        return self


class OutcomeProbabilities(BaseModel):
    """Full 5-state settlement probabilities for a market line."""

    model_config = STRICT

    market: MarketType
    selection: Selection
    line: float
    line_type: LineType
    distribution: DistributionFamily
    mu: float
    sigma: float = Field(gt=0.0, le=50.0)
    df: DegreesOfFreedom | None
    p_win: Probability
    p_half_win: Probability
    p_push: Probability
    p_half_loss: Probability
    p_loss: Probability
    legs: tuple[LegProbabilities, ...]

    @model_validator(mode="after")
    def _validate_outcomes(self) -> Self:
        total = math.fsum(
            (self.p_win, self.p_half_win, self.p_push, self.p_half_loss, self.p_loss)
        )
        if abs(total - 1.0) >= PROB_SUM_TOL:
            raise ValueError("Outcome probabilities must sum to 1.0 within 1e-9")

        if self.line_type is LineType.HALF:
            if (
                self.p_half_win != 0.0
                or self.p_push != 0.0
                or self.p_half_loss != 0.0
            ):
                raise ValueError("HALF line must have zero half-win, push, and half-loss")
            if (
                len(self.legs) != 1
                or self.legs[0].stake_weight != 1.0
                or self.legs[0].p_push != 0.0
            ):
                raise ValueError("HALF line must have 1 leg with weight 1.0 and p_push 0.0")
        elif self.line_type is LineType.INTEGER:
            if self.p_half_win != 0.0 or self.p_half_loss != 0.0:
                raise ValueError("INTEGER line must have zero half-win and half-loss")
            if len(self.legs) != 1 or self.legs[0].stake_weight != 1.0:
                raise ValueError("INTEGER line must have 1 leg with weight 1.0")
        else:
            if self.p_push != 0.0:
                raise ValueError("QUARTER line must have p_push == 0.0")
            if self.p_half_win != 0.0 and self.p_half_loss != 0.0:
                raise ValueError(
                    "QUARTER line cannot have both p_half_win > 0 and p_half_loss > 0"
                )
            if len(self.legs) != 2:
                raise ValueError("QUARTER line must have exactly 2 legs")
            leg_lo, leg_hi = self.legs
            if leg_lo.stake_weight != 0.5 or leg_hi.stake_weight != 0.5:
                raise ValueError("QUARTER legs must each have stake_weight 0.5")
            if (
                abs(leg_lo.line - (self.line - 0.25)) >= LINE_TOL
                or abs(leg_hi.line - (self.line + 0.25)) >= LINE_TOL
            ):
                raise ValueError("QUARTER legs must be ordered (line - 0.25, line + 0.25)")

        return self


class EVInput(BaseModel):
    """Input for expected value and full Kelly calculations."""

    model_config = STRICT

    probabilities: OutcomeProbabilities
    decimal_odds: DecimalOdds


class EVResult(BaseModel):
    """Expected value and fair odds comparison result."""

    model_config = STRICT

    decimal_odds: DecimalOdds
    fair_odds: float = Field(gt=1.0)
    ev: float = Field(ge=-1.0)
    ev_pct: float

    @model_validator(mode="after")
    def _validate_ev(self) -> Self:
        if abs(self.ev_pct - 100.0 * self.ev) >= PROB_SUM_TOL:
            raise ValueError("ev_pct must equal 100 * ev within 1e-9")

        diff = self.decimal_odds - self.fair_odds
        if diff > EV_SIGN_TOL:
            if self.ev <= 0.0:
                raise ValueError("ev must be > 0 when decimal_odds > fair_odds")
        elif diff < -EV_SIGN_TOL:
            if self.ev >= 0.0:
                raise ValueError("ev must be < 0 when decimal_odds < fair_odds")
        elif abs(self.ev) > EV_SIGN_TOL:
            raise ValueError("ev must be ~0 when decimal_odds == fair_odds")

        return self


class StakeLimits(BaseModel):
    """Constitutional hard limits for fractional Kelly sizing."""

    model_config = STRICT

    kelly_fraction: float = Field(default=0.25, gt=0.0, le=0.25)
    max_stake_fraction: float = Field(default=0.02, gt=0.0, le=0.02)
    max_daily_exposure_fraction: float = Field(default=0.06, gt=0.0, le=0.06)

    @model_validator(mode="after")
    def _validate_caps(self) -> Self:
        if self.max_stake_fraction > self.max_daily_exposure_fraction:
            raise ValueError(
                "max_stake_fraction must be <= max_daily_exposure_fraction"
            )
        return self


class RiskGuards(BaseModel):
    """Runtime guard inputs for stake circuit breakers."""

    model_config = STRICT

    min_ev_pct: float = Field(gt=0.0, le=100.0)
    max_sigma_league: float = Field(gt=0.0, le=50.0)
    critical_data_complete: bool
    current_drawdown_fraction: float = Field(ge=0.0, le=1.0)
    max_drawdown_fraction: float = Field(gt=0.0, le=1.0)
    daily_exposure_used_fraction: float = Field(ge=0.0, le=1.0)


class StakeInput(BaseModel):
    """Input for fractional Kelly sizing with circuit breakers."""

    model_config = STRICT

    probabilities: OutcomeProbabilities
    decimal_odds: DecimalOdds
    guards: RiskGuards
    limits: StakeLimits = Field(default_factory=StakeLimits)


class StakeDecision(BaseModel):
    """Auditable sizing decision with triggered circuit breakers."""

    model_config = STRICT

    ev: EVResult
    kelly_full_fraction: float = Field(ge=0.0, le=1.0)
    kelly_scaled_fraction: float = Field(ge=0.0, le=0.25)
    stake_fraction: float = Field(ge=0.0, le=0.02)
    breakers: tuple[CircuitBreaker, ...]
    capped_by_max_stake: bool
    capped_by_daily: bool

    @computed_field  # type: ignore[prop-decorator]
    @property
    def stake_pct(self) -> float:
        """Recommended stake expressed as percentage points."""
        return 100.0 * self.stake_fraction

    @model_validator(mode="after")
    def _validate_decision(self) -> Self:
        positions = [_BREAKER_ORDER[b] for b in self.breakers]
        if positions != sorted(positions) or len(set(positions)) != len(positions):
            raise ValueError("breakers must be unique and in declaration order")

        if self.breakers and (
            self.stake_fraction != 0.0
            or self.capped_by_max_stake
            or self.capped_by_daily
        ):
            raise ValueError(
                "Triggered circuit breakers require stake_fraction == 0.0 and cap flags False"
            )

        if self.stake_fraction > self.kelly_scaled_fraction + 1e-15:
            raise ValueError("stake_fraction cannot exceed kelly_scaled_fraction")

        return self
