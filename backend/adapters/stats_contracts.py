"""Strict immutable contracts and Protocol for basketball statistics adapters."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Generic, Protocol, Self, TypeVar

from pydantic import AfterValidator, BaseModel, Field, model_validator

from backend.adapters.clock import validate_as_of_utc
from backend.adapters.env_settings import ExternalProvider
from backend.core_math import STRICT
from backend.leagues import LeagueConfig, LeagueId, StatsProvider

T = TypeVar("T")


def _check_utc_datetime(value: datetime) -> datetime:
    """Validate strict UTC datetime inside Pydantic models."""
    return validate_as_of_utc(value)


UtcDatetime = Annotated[datetime, AfterValidator(_check_utc_datetime)]


class GameStatus(StrEnum):
    """Normalized basketball game lifecycle states."""

    SCHEDULED = "scheduled"
    IN_PROGRESS = "in_progress"
    FINAL = "final"
    POSTPONED = "postponed"
    CANCELLED = "cancelled"


class WarningCode(StrEnum):
    """Structured operational warning codes emitted by adapters."""

    MOCK_MODE_ACTIVE = "mock_mode_active"
    DAILY_HARD_CAP_REACHED = "daily_hard_cap_reached"
    STALE_CACHE_FALLBACK = "stale_cache_fallback"
    MALFORMED_UPSTREAM_RECORD = "malformed_upstream_record"


class AdapterWarning(BaseModel):
    """Auditable non-fatal warning attached to an AdapterResult."""

    model_config = STRICT

    code: WarningCode
    provider: ExternalProvider
    message: str = Field(min_length=1, max_length=500)


class AdapterResult(BaseModel, Generic[T]):
    """Generic envelope wrapping validated adapter payloads and cache/budget status."""

    model_config = STRICT

    data: T
    provider: ExternalProvider
    from_cache: bool
    is_stale: bool
    hard_cap_blocked: bool
    fetched_at_utc: UtcDatetime
    warnings: tuple[AdapterWarning, ...] = ()


class GameRecord(BaseModel):
    """Immutable normalized game record isolated by league_id."""

    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    season: str = Field(min_length=4, max_length=32)
    tipoff_utc: UtcDatetime
    status: GameStatus
    home_team_id: str = Field(min_length=1, max_length=64)
    home_team_name: str = Field(min_length=1, max_length=128)
    away_team_id: str = Field(min_length=1, max_length=64)
    away_team_name: str = Field(min_length=1, max_length=128)
    is_neutral_site: bool = False
    home_score: int | None = Field(default=None, ge=0, le=250)
    away_score: int | None = Field(default=None, ge=0, le=250)
    overtime_periods: int = Field(default=0, ge=0, le=10)
    updated_at_utc: UtcDatetime

    @model_validator(mode="after")
    def _validate_game_invariants(self) -> Self:
        if self.home_team_id == self.away_team_id:
            raise ValueError("home_team_id and away_team_id must be distinct")

        if self.status is GameStatus.FINAL:
            if self.home_score is None or self.away_score is None:
                raise ValueError("FINAL game requires non-null home_score and away_score")
            if self.home_score == self.away_score:
                raise ValueError("FINAL basketball game cannot end in a tie")
        elif self.status is GameStatus.SCHEDULED:
            if (
                self.home_score is not None
                or self.away_score is not None
                or self.overtime_periods != 0
            ):
                raise ValueError(
                    "SCHEDULED game must have null scores and overtime_periods == 0"
                )

        return self


class TeamBoxScoreRecord(BaseModel):
    """Immutable team box score containing all inputs for Four Factors and Pace."""

    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    tipoff_utc: UtcDatetime
    team_id: str = Field(min_length=1, max_length=64)
    opponent_team_id: str = Field(min_length=1, max_length=64)
    is_home: bool
    points: int = Field(ge=0, le=250)
    fgm: int = Field(ge=0, le=120)
    fga: int = Field(gt=0, le=200)
    fg3m: int = Field(ge=0, le=80)
    fg3a: int = Field(ge=0, le=150)
    ftm: int = Field(ge=0, le=100)
    fta: int = Field(ge=0, le=130)
    orb: int = Field(ge=0, le=60)
    drb: int = Field(ge=0, le=80)
    reb: int = Field(ge=0, le=120)
    assists: int = Field(ge=0, le=80)
    steals: int = Field(ge=0, le=50)
    blocks: int = Field(ge=0, le=50)
    turnovers: int = Field(ge=0, le=60)
    personal_fouls: int = Field(ge=0, le=60)

    @model_validator(mode="after")
    def _validate_box_score_invariants(self) -> Self:
        if self.team_id == self.opponent_team_id:
            raise ValueError("team_id and opponent_team_id must be distinct")

        if self.fgm > self.fga:
            raise ValueError("fgm must be <= fga")
        if self.fg3m > self.fg3a:
            raise ValueError("fg3m must be <= fg3a")
        if self.fg3a > self.fga:
            raise ValueError("fg3a must be <= fga")
        if (self.fgm - self.fg3m) > (self.fga - self.fg3a):
            raise ValueError("2-point field goals made must be <= 2-point attempts")
        if self.ftm > self.fta:
            raise ValueError("ftm must be <= fta")
        if self.reb < self.orb + self.drb:
            raise ValueError("reb must be >= orb + drb")
        expected_points = 2 * self.fgm + self.fg3m + self.ftm
        if self.points != expected_points:
            raise ValueError(
                f"Accounting identity violated: points={self.points} != "
                f"2*fgm + fg3m + ftm = {expected_points}"
            )

        return self


class StatsAdapter(Protocol):
    """Unified contract for real and mock basketball statistics providers."""

    @property
    def provider(self) -> StatsProvider: ...

    def fetch_games(
        self,
        *,
        league_config: LeagueConfig,
        season: str,
    ) -> AdapterResult[tuple[GameRecord, ...]]: ...

    def fetch_game_box_scores(
        self,
        *,
        league_config: LeagueConfig,
        game_id: str,
    ) -> AdapterResult[tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]]: ...
