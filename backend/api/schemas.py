"""Strict REST request and response DTOs for FastAPI endpoints."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.adapters.clock import parse_utc_iso, validate_as_of_utc
from backend.leagues import LeagueConfig, LeagueId
from backend.services.contracts import (
    GoLiveGateStatus,
    LeagueReadinessStatus,
    ManualGeminiAuditRecord,
    SignalRecord,
)

_API_DTO_CONFIG = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


def _parse_strict_utc(value: object) -> datetime:
    if isinstance(value, str):
        return parse_utc_iso(value)
    if isinstance(value, datetime):
        return validate_as_of_utc(value)
    raise ValueError("Timestamp must be an ISO-8601 UTC string or UTC datetime")


def _reject_bool_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Expected integer value (booleans rejected)")
    return value


class ErrorResponse(BaseModel):
    """Sanitized JSON error envelope returned by all FastAPI exception handlers."""

    model_config = _API_DTO_CONFIG

    error_code: str
    message: str


class AnalyzeGameRequest(BaseModel):
    """Input payload for POST /api/v1/leagues/{league_id}/analyze/game."""

    model_config = _API_DTO_CONFIG

    game_id: str = Field(min_length=1, max_length=128)
    as_of_utc: datetime
    include_alternates: bool = False
    news_text: str | None = Field(default=None, max_length=12_000)
    manual_override: bool = False

    @field_validator("as_of_utc", mode="before")
    @classmethod
    def _validate_as_of(cls, value: object) -> datetime:
        return _parse_strict_utc(value)


class AnalyzeSlateRequest(BaseModel):
    """Input payload for POST /api/v1/leagues/{league_id}/analyze/slate."""

    model_config = _API_DTO_CONFIG

    as_of_utc: datetime
    include_alternates: bool = False
    news_by_game_id: dict[str, str] | None = None
    manual_override: bool = False

    @field_validator("as_of_utc", mode="before")
    @classmethod
    def _validate_as_of(cls, value: object) -> datetime:
        return _parse_strict_utc(value)


class SettleSignalRequest(BaseModel):
    """Input payload for POST /api/v1/leagues/{league_id}/signals/{signal_id}/settle."""

    model_config = _API_DTO_CONFIG

    home_score: int = Field(ge=0, le=300)
    away_score: int = Field(ge=0, le=300)
    settled_at_utc: datetime

    @field_validator("home_score", "away_score", mode="before")
    @classmethod
    def _validate_score(cls, value: object) -> int:
        return _reject_bool_int(value)

    @field_validator("settled_at_utc", mode="before")
    @classmethod
    def _validate_settled(cls, value: object) -> datetime:
        return _parse_strict_utc(value)


class CalibrationReviewRequest(BaseModel):
    """Input payload for POST /api/v1/leagues/{league_id}/calibration-review."""

    model_config = _API_DTO_CONFIG

    calibration_reviewed: bool
    reviewer_note: str = Field(min_length=1, max_length=1_000)
    reviewed_at_utc: datetime

    @field_validator("reviewed_at_utc", mode="before")
    @classmethod
    def _validate_reviewed(cls, value: object) -> datetime:
        return _parse_strict_utc(value)


class LeagueSummaryResponse(BaseModel):
    """Summary entry returned by GET /api/v1/leagues."""

    model_config = _API_DTO_CONFIG

    config: LeagueConfig
    readiness_status: LeagueReadinessStatus


class LeagueStatusResponse(BaseModel):
    """Detailed readiness response for GET /api/v1/leagues/{league_id}/status."""

    model_config = _API_DTO_CONFIG

    league_id: LeagueId
    config: LeagueConfig
    go_live_gate: GoLiveGateStatus


class SignalsListResponse(BaseModel):
    """Paginated append-only history response for GET /api/v1/leagues/{league_id}/signals."""

    model_config = _API_DTO_CONFIG

    league_id: LeagueId
    as_of_utc: datetime
    count: int = Field(ge=0)
    signals: tuple[SignalRecord, ...]


class ManualGeminiResponse(BaseModel):
    """Response wrapper for POST /api/v1/leagues/{league_id}/gemini/manual-audit."""

    model_config = _API_DTO_CONFIG

    audit: ManualGeminiAuditRecord


__all__ = [
    "AnalyzeGameRequest",
    "AnalyzeSlateRequest",
    "CalibrationReviewRequest",
    "ErrorResponse",
    "LeagueStatusResponse",
    "LeagueSummaryResponse",
    "ManualGeminiResponse",
    "SettleSignalRequest",
    "SignalsListResponse",
]
