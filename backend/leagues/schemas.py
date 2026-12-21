"""Strict immutable Pydantic v2 schemas for multi-league configuration."""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Self

from pydantic import BaseModel, Field, model_validator

from backend.core_math import (
    STRICT,
    DegreesOfFreedom,
    DistributionFamily,
    MarketType,
    StakeLimits,
)


class LeagueId(StrEnum):
    """Supported isolated basketball leagues."""

    NBA = "nba"
    EUROLEAGUE = "euroleague"
    NCAAB = "ncaab"


class StatsProvider(StrEnum):
    """Supported external statistics providers."""

    API_BASKETBALL = "api_basketball"
    NBA_API = "nba_api"


EXPECTED_REGULATION_MINUTES: Mapping[LeagueId, int] = MappingProxyType(
    {
        LeagueId.NBA: 48,
        LeagueId.EUROLEAGUE: 40,
        LeagueId.NCAAB: 40,
    }
)


class LeagueConfig(BaseModel):
    """Immutable validated configuration for a single basketball league."""

    model_config = STRICT

    league_id: LeagueId
    regulation_minutes: int
    distribution: DistributionFamily
    df: DegreesOfFreedom | None = None
    max_sigma_spread: float = Field(gt=0.0, le=50.0)
    max_sigma_total: float = Field(gt=0.0, le=50.0)
    min_ev_pct: float = Field(gt=0.0, le=100.0)
    max_drawdown_fraction: float = Field(gt=0.0, le=0.50)
    stake_limits: StakeLimits
    alt_line_min_prob: float | None = Field(default=None, gt=0.5, lt=1.0)
    alt_line_min_ev_pct: float | None = Field(default=None, gt=0.0, le=100.0)
    rolling_games_short: int = Field(ge=2, le=50)
    rolling_games_long: int = Field(ge=5, le=100)
    min_games_played: int = Field(ge=1, le=50)
    odds_api_sport_key: str = Field(
        min_length=3, max_length=64, pattern=r"^basketball_[a-z0-9_]+$"
    )
    stats_provider: StatsProvider
    stats_league_id: int = Field(gt=0, le=100_000)
    cache_ttl_seconds: int = Field(ge=60, le=86_400)

    def max_sigma_for_market(self, market: MarketType) -> float:
        """Return max_sigma_spread for SPREAD and max_sigma_total for TOTAL."""
        if market is MarketType.SPREAD:
            return self.max_sigma_spread
        return self.max_sigma_total

    @model_validator(mode="after")
    def _validate_league_invariants(self) -> Self:
        expected_minutes = EXPECTED_REGULATION_MINUTES[self.league_id]
        if self.regulation_minutes != expected_minutes:
            raise ValueError(
                f"League {self.league_id.value!r} requires "
                f"regulation_minutes={expected_minutes}, got {self.regulation_minutes}"
            )

        if self.distribution is DistributionFamily.STUDENT_T and self.df is None:
            raise ValueError("STUDENT_T distribution requires df")
        if self.distribution is DistributionFamily.NORMAL and self.df is not None:
            raise ValueError("NORMAL distribution must have df=None")

        if (self.alt_line_min_prob is None) != (self.alt_line_min_ev_pct is None):
            raise ValueError(
                "alt_line_min_prob and alt_line_min_ev_pct must both be set or both be None"
            )

        if self.rolling_games_short >= self.rolling_games_long:
            raise ValueError(
                "rolling_games_short must be strictly less than rolling_games_long"
            )

        if not (
            self.rolling_games_short <= self.min_games_played <= self.rolling_games_long
        ):
            raise ValueError(
                "min_games_played must satisfy "
                "rolling_games_short <= min_games_played <= rolling_games_long"
            )

        return self
