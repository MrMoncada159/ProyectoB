"""Strict Pydantic v2 contracts and protocols for qualitative Gemini auditing."""

from enum import StrEnum
from typing import Protocol, Self

from pydantic import BaseModel, Field, model_validator

from backend.adapters.env_settings import ExternalProvider
from backend.adapters.stats_contracts import UtcDatetime
from backend.core_math import STRICT
from backend.leagues import LeagueConfig, LeagueId

GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_SCHEMA_VERSION = "1.0.0"
MAX_IMAGE_BYTES = 4_194_304

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_WEBP_RIFF_MAGIC = b"RIFF"
_WEBP_TAG_MAGIC = b"WEBP"
_MAX_RED_FLAG_LEN = 240


class AllowedImageMimeType(StrEnum):
    """Supported MIME types for optional lineup or injury-report screenshots."""

    PNG = "image/png"
    JPEG = "image/jpeg"
    WEBP = "image/webp"


class TeamSide(StrEnum):
    """Side of the matchup affected by an injury report entry."""

    HOME = "home"
    AWAY = "away"


class InjuryStatus(StrEnum):
    """Standardized qualitative player availability statuses."""

    OUT = "out"
    DOUBTFUL = "doubtful"
    QUESTIONABLE = "questionable"
    PROBABLE = "probable"
    AVAILABLE = "available"


class LoadManagementRisk(StrEnum):
    """Qualitative rest or rotation risk level."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class QualitativeFlag(StrEnum):
    """Overall qualitative clearance emitted by Gemini."""

    CLEAR = "clear"
    CAUTION = "caution"
    BLOCK = "block"


class SignalVerdict(StrEnum):
    """Final fail-safe signal disposition after qualitative auditing."""

    APROBAR = "APROBAR"
    REVISION_MANUAL = "REVISION_MANUAL"
    DESCARTAR = "DESCARTAR"


class GeminiWarningCode(StrEnum):
    """Structured warning codes emitted by the Gemini qualitative auditor."""

    MOCK_MODE_ACTIVE = "mock_mode_active"
    DAILY_HARD_CAP_REACHED = "daily_hard_cap_reached"
    STALE_CACHE_FALLBACK = "stale_cache_fallback"
    UPSTREAM_API_FAILURE = "upstream_api_failure"
    INVALID_RESPONSE_SCHEMA = "invalid_response_schema"


class ImageAttachment(BaseModel):
    """Validated optional image payload verified by MIME, byte limit, and magic bytes."""

    model_config = STRICT

    mime_type: AllowedImageMimeType
    data_bytes: bytes = Field(min_length=1, max_length=MAX_IMAGE_BYTES)

    @model_validator(mode="after")
    def _validate_magic_bytes(self) -> Self:
        payload = self.data_bytes
        if self.mime_type is AllowedImageMimeType.PNG:
            if not payload.startswith(_PNG_MAGIC):
                raise ValueError("data_bytes do not match PNG magic header")
        elif self.mime_type is AllowedImageMimeType.JPEG:
            if not payload.startswith(_JPEG_MAGIC):
                raise ValueError("data_bytes do not match JPEG magic header")
        elif not (
            len(payload) >= 12
            and payload[:4] == _WEBP_RIFF_MAGIC
            and payload[8:12] == _WEBP_TAG_MAGIC
        ):
            raise ValueError("data_bytes do not match WEBP magic header")
        return self


class InjuryEntry(BaseModel):
    """Single structured injury or availability item reported by Gemini."""

    model_config = STRICT

    player_name: str = Field(min_length=1, max_length=120)
    team_side: TeamSide
    status: InjuryStatus
    impact_note: str = Field(min_length=1, max_length=240)

    @model_validator(mode="after")
    def _validate_non_blank(self) -> Self:
        if not self.player_name.strip():
            raise ValueError("player_name must not be blank")
        if not self.impact_note.strip():
            raise ValueError("impact_note must not be blank")
        return self


class GeminiAuditRequest(BaseModel):
    """Purely qualitative audit input; quantitative fields are strictly forbidden."""

    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    home_team: str = Field(min_length=1, max_length=128)
    away_team: str = Field(min_length=1, max_length=128)
    tipoff_utc: UtcDatetime
    as_of_utc: UtcDatetime
    news_text: str = Field(min_length=1, max_length=12_000)
    image: ImageAttachment | None = None
    math_passed: bool
    manual_override: bool = False

    @model_validator(mode="after")
    def _validate_request(self) -> Self:
        if not self.game_id.strip():
            raise ValueError("game_id must not be blank")
        if not self.home_team.strip() or not self.away_team.strip():
            raise ValueError("home_team and away_team must not be blank")
        if self.home_team.strip() == self.away_team.strip():
            raise ValueError("home_team and away_team must differ")
        if not self.news_text.strip():
            raise ValueError("news_text must not be blank")
        return self


class GeminiContextReport(BaseModel):
    """Strict qualitative structured output allowed from Gemini (zero math fields)."""

    model_config = STRICT

    key_injuries: tuple[InjuryEntry, ...] = Field(default=(), max_length=20)
    load_management_risk: LoadManagementRisk
    red_flags: tuple[str, ...] = Field(default=(), max_length=15)
    qualitative_flag: QualitativeFlag
    summary: str = Field(min_length=1, max_length=800)

    @model_validator(mode="after")
    def _validate_report(self) -> Self:
        if not self.summary.strip():
            raise ValueError("summary must not be blank")
        for flag in self.red_flags:
            cleaned = flag.strip()
            if not cleaned or len(flag) > _MAX_RED_FLAG_LEN:
                raise ValueError(
                    f"each red_flag must be non-blank and <= {_MAX_RED_FLAG_LEN} chars"
                )
        if self.qualitative_flag is QualitativeFlag.CLEAR:
            if self.red_flags:
                raise ValueError("qualitative_flag=clear cannot include red_flags")
            if self.load_management_risk is LoadManagementRisk.HIGH:
                raise ValueError(
                    "qualitative_flag=clear cannot have load_management_risk=high"
                )
        return self


class GeminiWarning(BaseModel):
    """Auditable non-fatal warning from Gemini auditing, cache, or schema checks."""

    model_config = STRICT

    code: GeminiWarningCode
    provider: ExternalProvider = ExternalProvider.GEMINI_API
    message: str = Field(min_length=1, max_length=500)


class GeminiAuditResult(BaseModel):
    """Auditable result envelope enforcing fail-safe verdict invariants."""

    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    model_name: str = Field(min_length=1, max_length=64)
    schema_version: str = GEMINI_SCHEMA_VERSION
    provider: ExternalProvider = ExternalProvider.GEMINI_API
    report: GeminiContextReport | None
    gemini_json: str | None
    audit_succeeded: bool
    verdict: SignalVerdict
    from_cache: bool
    is_stale: bool
    hard_cap_blocked: bool
    fetched_at_utc: UtcDatetime
    warnings: tuple[GeminiWarning, ...] = ()

    @model_validator(mode="after")
    def _validate_envelope(self) -> Self:
        has_report = self.report is not None and self.gemini_json is not None
        if self.audit_succeeded != has_report:
            raise ValueError(
                "audit_succeeded must be True iff both report and gemini_json are present"
            )
        if self.verdict is SignalVerdict.APROBAR:
            if not self.audit_succeeded or self.report is None:
                raise ValueError("APROBAR requires a succeeded audit with a valid report")
            if self.is_stale or self.hard_cap_blocked:
                raise ValueError(
                    "APROBAR is forbidden for stale cache or hard-cap blocked results"
                )
            if self.report.qualitative_flag is not QualitativeFlag.CLEAR:
                raise ValueError(
                    "APROBAR requires report.qualitative_flag == QualitativeFlag.CLEAR"
                )
        return self


class GeminiContextClient(Protocol):
    """Unified interface implemented by live REST and deterministic mock clients."""

    def audit_context(
        self,
        *,
        league_config: LeagueConfig,
        request: GeminiAuditRequest,
    ) -> GeminiAuditResult: ...


__all__ = [
    "DEFAULT_GEMINI_MODEL",
    "GEMINI_API_BASE_URL",
    "GEMINI_SCHEMA_VERSION",
    "MAX_IMAGE_BYTES",
    "AllowedImageMimeType",
    "GeminiAuditRequest",
    "GeminiAuditResult",
    "GeminiContextClient",
    "GeminiContextReport",
    "GeminiWarning",
    "GeminiWarningCode",
    "ImageAttachment",
    "InjuryEntry",
    "InjuryStatus",
    "LoadManagementRisk",
    "QualitativeFlag",
    "SignalVerdict",
    "TeamSide",
]
