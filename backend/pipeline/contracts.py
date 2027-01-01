"""Strict immutable Pydantic v2 contracts for Spec 08 live pipeline."""

from collections.abc import Mapping
from enum import StrEnum
import hashlib
import json
from types import MappingProxyType
from typing import Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from backend.adapters.clock import parse_utc_iso, validate_as_of_utc
from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import AdapterValidationError, InvalidAsOfUtcError
from backend.adapters.stats_contracts import AdapterWarning, UtcDatetime
from backend.core_math import STRICT, MarketType, Selection
from backend.leagues import LeagueId
from backend.modeling import (
    FittedProjectionModel,
    ModelHyperparams,
    WalkForwardConfig,
    WalkForwardReport,
)
from backend.services.contracts import (
    GameAnalysisResult,
    LeagueReadinessStatus,
    SettlementOutcome,
)


def compute_canonical_payload_sha256(payload_dict: Mapping[str, object]) -> str:
    """Compute deterministic lowercase SHA-256 hex digest of a JSON-ready mapping."""
    canonical = json.dumps(
        dict(payload_dict),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class CanonicalTeamEntry(BaseModel):
    """Immutable cross-provider identifier mapping for one official NBA franchise."""

    model_config = STRICT

    api_basketball_team_id: str = Field(pattern=r"^[0-9]+$")
    stats_nba_team_id: str = Field(pattern=r"^[0-9]+$")
    tricode: str = Field(pattern=r"^[A-Z]{3}$")
    espn_tricode: str = Field(pattern=r"^[A-Z]{2,4}$")
    espn_team_id: str = Field(pattern=r"^\d{1,2}$")
    canonical_name: str = Field(min_length=3, max_length=64)


class _PersistedModelPayload(BaseModel):
    """Internal unsigned payload used to compute artifact_sha256 deterministically."""

    model_config = STRICT

    schema_version: Literal["1.0.0"] = "1.0.0"
    league_id: LeagueId
    season: str = Field(min_length=4, max_length=32)
    model: FittedProjectionModel
    walk_forward_report: WalkForwardReport
    quality_gate_passed: bool
    allow_below_baseline_override: bool = False
    persisted_at_utc: UtcDatetime


class PersistedModelArtifact(BaseModel):
    """Signed immutable envelope persisted to data/models/{league_id}.json."""

    model_config = STRICT

    schema_version: Literal["1.0.0"] = "1.0.0"
    league_id: LeagueId
    season: str = Field(min_length=4, max_length=32)
    model: FittedProjectionModel
    walk_forward_report: WalkForwardReport
    quality_gate_passed: bool
    allow_below_baseline_override: bool = False
    persisted_at_utc: UtcDatetime
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _validate_integrity(self) -> Self:
        if self.model.league_id is not self.league_id:
            raise ValueError("model.league_id must match artifact league_id")
        if self.walk_forward_report.league_id is not self.league_id:
            raise ValueError("walk_forward_report.league_id must match artifact league_id")
        if self.model.season != self.season:
            raise ValueError("model.season must match artifact season")
        if self.walk_forward_report.season != self.season:
            raise ValueError("walk_forward_report.season must match artifact season")
        if self.quality_gate_passed != self.walk_forward_report.beats_baseline:
            raise ValueError(
                "quality_gate_passed must equal walk_forward_report.beats_baseline"
            )
        if not self.quality_gate_passed and not self.allow_below_baseline_override:
            raise ValueError(
                "Cannot persist model below baseline without allow_below_baseline_override=True"
            )
        if self.model.fit_as_of_utc != self.walk_forward_report.evaluation_as_of_utc:
            raise ValueError(
                "model.fit_as_of_utc must equal walk_forward_report.evaluation_as_of_utc"
            )
        unsigned = self.model_dump(mode="json", exclude={"artifact_sha256"})
        expected = compute_canonical_payload_sha256(unsigned)
        if self.artifact_sha256 != expected:
            raise ValueError(
                f"artifact_sha256 mismatch: expected {expected}, got {self.artifact_sha256}"
            )
        return self

    @classmethod
    def build(
        cls,
        *,
        league_id: LeagueId,
        season: str,
        model: FittedProjectionModel,
        walk_forward_report: WalkForwardReport,
        allow_below_baseline_override: bool,
        persisted_at_utc: UtcDatetime,
    ) -> Self:
        """Construct and SHA-256-sign a validated PersistedModelArtifact."""
        payload = _PersistedModelPayload(
            league_id=league_id,
            season=season,
            model=model,
            walk_forward_report=walk_forward_report,
            quality_gate_passed=walk_forward_report.beats_baseline,
            allow_below_baseline_override=allow_below_baseline_override,
            persisted_at_utc=persisted_at_utc,
        )
        digest = compute_canonical_payload_sha256(payload.model_dump(mode="json"))
        return cls(
            schema_version=payload.schema_version,
            league_id=payload.league_id,
            season=payload.season,
            model=payload.model,
            walk_forward_report=payload.walk_forward_report,
            quality_gate_passed=payload.quality_gate_passed,
            allow_below_baseline_override=payload.allow_below_baseline_override,
            persisted_at_utc=payload.persisted_at_utc,
            artifact_sha256=digest,
        )


class IngestionBatchReport(BaseModel):
    """Structured audit summary of one historical or schedule ingestion run."""

    model_config = STRICT

    league_id: LeagueId
    season: str = Field(min_length=4, max_length=32)
    provider: ExternalProvider
    from_cache_only: bool
    http_calls_made: int = Field(ge=0)
    games_upserted: int = Field(ge=0)
    box_score_pairs_upserted: int = Field(ge=0)
    records_discarded: int = Field(ge=0)
    tipoff_fallback_count: int = Field(default=0, ge=0)
    remaining_missing_box_scores: int = Field(default=0, ge=0)
    hard_cap_blocked: bool = False
    partial: bool = False
    warnings: tuple[AdapterWarning, ...] = ()


class TrainingCliReport(BaseModel):
    """Structured audit summary emitted after offline walk-forward training."""

    model_config = STRICT

    league_id: LeagueId
    season: str = Field(min_length=4, max_length=32)
    model_version: str = Field(min_length=1, max_length=128)
    fit_as_of_utc: UtcDatetime
    trained_through_utc: UtcDatetime
    n_train_games: int = Field(ge=1)
    n_eligible: int = Field(ge=1)
    n_folds: int = Field(ge=1)
    spread_nll_improvement: float
    spread_crps_improvement: float
    total_nll_improvement: float
    total_crps_improvement: float
    beats_baseline: bool
    allow_below_baseline_override: bool
    artifact_path: str = Field(min_length=1)
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ProviderQuotaStatus(BaseModel):
    """Daily UTC API budget consumption snapshot for one external provider."""

    model_config = STRICT

    provider: ExternalProvider
    usage_date_utc: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    used: int = Field(ge=0)
    daily_limit: int = Field(gt=0)
    remaining: int = Field(ge=0)


class LeaguePipelineStatus(BaseModel):
    """Database row counts and persisted-model health snapshot for one league."""

    model_config = STRICT

    league_id: LeagueId
    games_total: int = Field(ge=0)
    games_final: int = Field(ge=0)
    games_scheduled: int = Field(ge=0)
    games_with_both_box_scores: int = Field(ge=0)
    games_missing_box_scores: int = Field(ge=0)
    model_present: bool
    model_valid: bool
    model_version: str | None = None
    model_season: str | None = None
    fit_as_of_utc: UtcDatetime | None = None
    n_train_games: int | None = None
    beats_baseline: bool | None = None
    allow_below_baseline_override: bool | None = None
    model_error: str | None = None


class PipelineStatusReport(BaseModel):
    """Top-level pipeline health report returned by the status CLI subcommand."""

    model_config = STRICT

    as_of_utc: UtcDatetime
    mock_mode: bool
    db_path: str = Field(min_length=1)
    models_dir: str = Field(min_length=1)
    quotas: tuple[ProviderQuotaStatus, ...]
    leagues: tuple[LeaguePipelineStatus, ...]


class InjuryStatus(StrEnum):
    """Normalized injury designation aligned with ESPN status values."""

    OUT = "out"
    DOUBTFUL = "doubtful"
    QUESTIONABLE = "questionable"
    DAY_TO_DAY = "day_to_day"
    PROBABLE = "probable"
    UNKNOWN = "unknown"


class PlayerInjuryRecord(BaseModel):
    """Strict normalized player injury entry strictly qualitative (zero pricing fields)."""

    model_config = STRICT

    player_name: str = Field(min_length=1, max_length=128)
    status: InjuryStatus
    raw_status: str = Field(min_length=1, max_length=64)
    out_for_season: bool = False
    injury_detail: str | None = Field(default=None, max_length=160)
    return_date: str | None = Field(default=None, max_length=32)
    short_comment: str | None = Field(default=None, max_length=280)
    updated_at_utc: UtcDatetime


class TeamInjuryReport(BaseModel):
    """Normalized injury report grouped for one canonical team identifier."""

    model_config = STRICT

    team_id: str = Field(min_length=1, max_length=64)
    team_name: str = Field(min_length=1, max_length=128)
    entries: tuple[PlayerInjuryRecord, ...] = ()


class LeagueInjuriesSnapshot(BaseModel):
    """Causal injury snapshot exposed to Gemini orchestrator and GET /injuries."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    fetched_at_utc: UtcDatetime | None = None
    source: Literal[
        "espn_live",
        "espn_cache",
        "mock_fixture",
        "unsupported_league",
        "unavailable",
    ]
    from_cache: bool
    is_stale: bool
    degraded: bool
    teams: dict[str, TeamInjuryReport]
    warnings: tuple[str, ...] = ()


class AblationVariantResult(BaseModel):
    """Out-of-sample walk-forward evaluation for one candidate in an ablation run."""

    model_config = STRICT

    name: str = Field(min_length=1, max_length=64)
    hyperparams: ModelHyperparams
    spread_nll: float
    spread_crps: float = Field(ge=0.0)
    total_nll: float
    total_crps: float = Field(ge=0.0)
    combined_nll: float
    combined_crps: float = Field(ge=0.0)
    spread_nll_delta_vs_v1: float
    total_nll_delta_vs_v1: float
    combined_nll_delta_vs_v1: float
    combined_crps_delta_vs_v1: float
    beats_baseline: bool
    beats_v1: bool
    n_features_spread: int = Field(ge=1)
    n_features_total: int = Field(ge=1)
    n_folds: int = Field(ge=1)
    spread_oos_mu_std: float | None = Field(default=None, ge=0.0)
    spread_oos_max_abs_mu: float | None = Field(default=None, ge=0.0)
    spread_calibration_slope: float | None = None
    spread_calibration_slope_all: float | None = None
    beats_v2: bool = False

    @model_validator(mode="after")
    def _validate_combined(self) -> Self:
        if abs(self.combined_nll - (self.spread_nll + self.total_nll)) > 1e-12:
            raise ValueError("combined_nll must equal spread_nll + total_nll")
        if abs(self.combined_crps - (self.spread_crps + self.total_crps)) > 1e-12:
            raise ValueError("combined_crps must equal spread_crps + total_crps")
        expected_comb_nll_delta = (
            self.spread_nll_delta_vs_v1 + self.total_nll_delta_vs_v1
        )
        if abs(self.combined_nll_delta_vs_v1 - expected_comb_nll_delta) > 1e-12:
            raise ValueError(
                "combined_nll_delta_vs_v1 must equal spread + total NLL deltas"
            )
        return self


class PromotionDecision(BaseModel):
    """Explicit outcome of the strict v2 ablation PromotionGate."""

    model_config = STRICT

    promoted: bool
    selected_variant: str | None = None
    reason: str = Field(min_length=1, max_length=500)
    artifact_path: str | None = None
    artifact_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _validate_decision(self) -> Self:
        if self.promoted:
            if (
                self.selected_variant is None
                or self.artifact_path is None
                or self.artifact_sha256 is None
            ):
                raise ValueError(
                    "promoted=True requires selected_variant, artifact_path, and artifact_sha256"
                )
        elif self.artifact_path is not None or self.artifact_sha256 is not None:
            raise ValueError(
                "promoted=False must not declare artifact_path or artifact_sha256"
            )
        return self


class AblationReport(BaseModel):
    """Structured offline walk-forward ablation comparison of v1 vs. v2 families."""

    model_config = STRICT

    league_id: LeagueId
    season: str = Field(min_length=4, max_length=32)
    evaluation_as_of_utc: UtcDatetime
    walk_forward_config: WalkForwardConfig
    baseline_variant: str = "v1_baseline_model"
    v2_control_variant: str = "v2_plus_sos"
    variants: tuple[AblationVariantResult, ...] = Field(min_length=2)
    best_candidate_variant: str | None = None
    promotion: PromotionDecision
    warnings: tuple[str, ...] = ()


class SignalSettlementItem(BaseModel):
    """Per-signal outcome produced by idempotent auto-settlement."""

    model_config = STRICT

    signal_id: int = Field(ge=1)
    game_id: str = Field(min_length=1, max_length=128)
    market: MarketType
    selection: Selection
    line: float
    action: Literal["settled", "would_settle", "already_settled", "skipped"]
    reason: str = Field(min_length=1, max_length=256)
    outcome: SettlementOutcome | None = None
    pnl_units: float | None = None
    clv_pct: float | None = None


class AutoSettleReport(BaseModel):
    """Summary report for one settle-signals execution on a single league."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    dry_run: bool
    include_all_verdicts: bool
    open_inspected: int = Field(ge=0)
    settled_count: int = Field(ge=0)
    would_settle_count: int = Field(ge=0)
    already_settled: int = Field(ge=0)
    skipped_not_final: int = Field(ge=0)
    skipped_cancelled_or_postponed: int = Field(ge=0)
    skipped_missing_game: int = Field(ge=0)
    skipped_invalid_or_causal: int = Field(ge=0)
    clv_captured_count: int = Field(ge=0)
    items: tuple[SignalSettlementItem, ...] = ()
    warnings: tuple[str, ...] = ()


class LineMovementDirection(StrEnum):
    """Direction of line movement from the bettor perspective."""

    FAVORABLE = "favorable"
    UNFAVORABLE = "unfavorable"
    FLAT = "flat"
    UNAVAILABLE = "unavailable"


class SignalLineMovement(BaseModel):
    """Read-only comparison between taken line and pre-tipoff closing line."""

    model_config = STRICT

    signal_id: int = Field(ge=1)
    game_id: str = Field(min_length=1, max_length=128)
    market: MarketType
    selection: Selection
    is_alternate: bool
    line_taken: float
    closing_line: float | None = None
    line_move_favorable_pts: float | None = None
    direction: LineMovementDirection
    decimal_odds_taken: float = Field(gt=1.0)
    closing_fair_odds: float | None = Field(default=None, gt=1.0)
    clv_pct: float | None = None
    closing_reference_bookmaker: str | None = Field(default=None, max_length=64)
    closing_fetched_at_utc: UtcDatetime | None = None


class LeagueLineMovementsResponse(BaseModel):
    """API response payload for GET /api/v1/leagues/{league_id}/line-movements."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    movements: tuple[SignalLineMovement, ...] = ()
    warnings: tuple[str, ...] = ()


class ClosingOddsCaptureReport(BaseModel):
    """Summary report for one capture-closing-odds execution on a single league."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    window_minutes: int = Field(ge=5, le=120)
    from_cache_only: bool
    games_in_window: int = Field(ge=0)
    http_calls_made: int = Field(ge=0, le=1)
    snapshots_saved: int = Field(ge=0)
    lines_frozen_count: int = Field(ge=0)
    hard_cap_blocked: bool = False
    movements: tuple[SignalLineMovement, ...] = ()
    warnings: tuple[str, ...] = ()


class GoLiveProgressSummary(BaseModel):
    """Compact progress snapshot toward the constitutional 200-signal Go-Live Gate."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    readiness_status: LeagueReadinessStatus
    settled_approved_signals: int = Field(ge=0)
    min_signals_required: int = Field(ge=1)
    open_approved_signals: int = Field(ge=0)
    mean_clv_pct: float | None = None
    clv_sample_size: int = Field(ge=0)
    model_log_loss: float | None = Field(default=None, ge=0.0)
    market_log_loss: float | None = Field(default=None, ge=0.0)
    yield_pct: float | None = None
    current_drawdown_fraction: float = Field(ge=0.0, le=1.0)
    calibration_reviewed: bool
    blocking_reasons: tuple[str, ...] = ()


class DailySyncReport(BaseModel):
    """Summary report for one unified daily-sync execution."""

    model_config = STRICT

    league_id: LeagueId
    season: str = Field(min_length=4, max_length=32)
    as_of_utc: UtcDatetime
    from_cache_only: bool
    history_report: IngestionBatchReport | None = None
    settlement_report: AutoSettleReport
    schedule_report: IngestionBatchReport | None = None
    closing_report: ClosingOddsCaptureReport | None = None
    go_live_progress: GoLiveProgressSummary
    partial: bool = False
    hard_cap_blocked: bool = False
    warnings: tuple[str, ...] = ()


class RefreshScheduleRequest(BaseModel):
    """Strict request DTO for POST /api/v1/leagues/{league_id}/games/refresh."""

    model_config = STRICT

    days: int = Field(default=5, ge=1, le=7)
    start_date: str | None = Field(default=None, min_length=10, max_length=10)


class ScheduleRefreshReport(BaseModel):
    """Outcome of an explicit bounded schedule refresh from ESPN or safe fallback."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    season: str = Field(min_length=4, max_length=32)
    source: Literal[
        "espn_live",
        "espn_cache",
        "mock_fixture",
        "unsupported_league",
        "degraded",
    ]
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    days_requested: int = Field(ge=1, le=7)
    http_calls_made: int = Field(ge=0, le=7)
    games_upserted: int = Field(ge=0)
    hard_cap_blocked: bool = False
    partial: bool = False
    warnings: tuple[str, ...] = ()


class BlendSpace(StrEnum):
    """Space used to combine model fair probability and de-vigged market probability."""

    LINEAR = "linear"
    LOG_ODDS = "log_odds"


class MarketGateMode(StrEnum):
    """Per-market authorization gate controlled by league calibration quality."""

    ACTIVE = "active"
    REVIEW_ONLY = "review_only"
    BLOCKED = "blocked"


class PerGameCapStatus(StrEnum):
    """Outcome of per-game exposure budgeting and duplicate-side protection."""

    WITHIN_CAP = "within_cap"
    CAPPED = "capped"
    EXHAUSTED = "exhausted"
    DUPLICATE_SIDE_BLOCKED = "duplicate_side_blocked"
    SPREAD_CAP_EXCEEDED = "spread_cap_exceeded"
    GAME_PICK_LIMIT_REACHED = "game_pick_limit_reached"
    NOT_APPLICABLE = "not_applicable"


class LeagueSanityPolicy(BaseModel):
    """Immutable per-league market sanity, blending, deduplication, and per-game cap policy."""

    model_config = STRICT

    league_id: LeagueId
    max_game_exposure_fraction: float = Field(gt=0.0, le=0.02)
    max_sane_ev_pct: float = Field(gt=0.0, le=100.0)
    blend_weight_spread: float = Field(gt=0.0, le=1.0)
    blend_weight_total: float = Field(gt=0.0, le=1.0)
    blend_space: BlendSpace = BlendSpace.LINEAR
    dedup_group_by_alternate: bool = True
    block_duplicate_approved_side_same_day: bool = True
    max_abs_spread: float | None = Field(default=None, gt=0.0, le=60.0)
    max_picks_per_game: int = Field(default=1, ge=1, le=4)
    spread_gate_mode: MarketGateMode = MarketGateMode.ACTIVE
    total_gate_mode: MarketGateMode = MarketGateMode.ACTIVE

    def blend_weight_for_market(self, market: MarketType) -> float:
        """Return blending weight configured for SPREAD or TOTAL."""
        return (
            self.blend_weight_spread
            if market is MarketType.SPREAD
            else self.blend_weight_total
        )

    def market_gate_mode_for(self, market: MarketType) -> MarketGateMode:
        """Return authorization gate mode configured for SPREAD or TOTAL."""
        return (
            self.spread_gate_mode
            if market is MarketType.SPREAD
            else self.total_gate_mode
        )


DEFAULT_LEAGUE_SANITY_POLICIES: Mapping[LeagueId, LeagueSanityPolicy] = (
    MappingProxyType(
        {
            LeagueId.NBA: LeagueSanityPolicy(
                league_id=LeagueId.NBA,
                max_game_exposure_fraction=0.02,
                max_sane_ev_pct=15.0,
                blend_weight_spread=0.25,
                blend_weight_total=0.35,
                blend_space=BlendSpace.LINEAR,
                max_abs_spread=None,
                max_picks_per_game=1,
                spread_gate_mode=MarketGateMode.ACTIVE,
                total_gate_mode=MarketGateMode.ACTIVE,
            ),
            LeagueId.EUROLEAGUE: LeagueSanityPolicy(
                league_id=LeagueId.EUROLEAGUE,
                max_game_exposure_fraction=0.02,
                max_sane_ev_pct=15.0,
                blend_weight_spread=0.25,
                blend_weight_total=0.35,
                blend_space=BlendSpace.LINEAR,
                max_abs_spread=None,
                max_picks_per_game=1,
                spread_gate_mode=MarketGateMode.ACTIVE,
                total_gate_mode=MarketGateMode.ACTIVE,
            ),
            LeagueId.NCAAB: LeagueSanityPolicy(
                league_id=LeagueId.NCAAB,
                max_game_exposure_fraction=0.015,
                max_sane_ev_pct=15.0,
                blend_weight_spread=0.25,
                blend_weight_total=0.25,
                blend_space=BlendSpace.LINEAR,
                max_abs_spread=18.0,
                max_picks_per_game=1,
                spread_gate_mode=MarketGateMode.REVIEW_ONLY,
                total_gate_mode=MarketGateMode.ACTIVE,
            ),
        }
    )
)


class SanityGuardAudit(BaseModel):
    """Immutable audit record embedded inside raw_odds_json['sanity_guard']."""

    model_config = STRICT

    blend_space: BlendSpace
    blend_weight: float = Field(gt=0.0, le=1.0)
    p_model_raw: float = Field(gt=0.0, lt=1.0)
    p_market_fair: float = Field(gt=0.0, lt=1.0)
    p_effective: float = Field(gt=0.0, lt=1.0)
    ev_pct_raw: float
    ev_pct_effective: float
    ev_sanity_rail_triggered: bool
    max_sane_ev_pct: float = Field(gt=0.0, le=100.0)
    per_game_cap_status: PerGameCapStatus
    max_game_exposure_pct: float = Field(gt=0.0, le=2.0)
    game_exposure_before_pct: float = Field(ge=0.0, le=6.0)
    dedup_collapsed_count: int = Field(ge=0)
    max_abs_spread: float | None = Field(default=None, gt=0.0, le=60.0)
    spread_cap_triggered: bool = False
    market_gate_mode: MarketGateMode = MarketGateMode.ACTIVE
    market_gate_triggered: bool = False
    max_picks_per_game: int = Field(default=1, ge=1, le=4)


class BlendWeightMetrics(BaseModel):
    """Offline calibration and EV dispersion metrics for one (blend_space, weight)."""

    model_config = STRICT

    blend_space: BlendSpace
    weight: float = Field(ge=0.0, le=1.0)
    n_signals: int = Field(ge=0)
    log_loss_weight_sum: float = Field(ge=0.0)
    log_loss: float | None = Field(default=None, ge=0.0)
    ece: float | None = Field(default=None, ge=0.0, le=1.0)
    max_ev_pct: float | None = None
    count_ev_gte_min: int = Field(ge=0)
    count_ev_gt_max_sane: int = Field(ge=0)
    high_prob_threshold: float = Field(default=0.65, ge=0.50, le=0.95)
    high_prob_count: int = Field(default=0, ge=0)
    high_prob_ece: float | None = Field(default=None, ge=0.0, le=1.0)
    high_prob_brier: float | None = Field(default=None, ge=0.0, le=1.0)


class MarketBlendSummary(BaseModel):
    """Summary of offline blending evaluation grid for one market."""

    model_config = STRICT

    market: MarketType
    n_unique_lines: int = Field(ge=0)
    market_only_log_loss: float | None = Field(default=None, ge=0.0)
    model_only_log_loss: float | None = Field(default=None, ge=0.0)
    best_linear_weight: float | None = Field(default=None, ge=0.0, le=1.0)
    best_log_odds_weight: float | None = Field(default=None, ge=0.0, le=1.0)
    grid: tuple[BlendWeightMetrics, ...] = ()


class BlendEvaluationReport(BaseModel):
    """Read-only offline blending evaluation report emitted by evaluate-blend CLI."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    min_ev_pct: float = Field(gt=0.0, le=100.0)
    max_sane_ev_pct: float = Field(gt=0.0, le=100.0)
    n_total_signals_scanned: int = Field(ge=0)
    n_unique_final_lines: int = Field(ge=0)
    spread: MarketBlendSummary
    total: MarketBlendSummary
    warnings: tuple[str, ...] = ()


ALLOWED_ODDS_REGIONS: tuple[str, ...] = ("eu", "us", "us2", "uk", "au")
_ALLOWED_ODDS_REGIONS_SET: frozenset[str] = frozenset(ALLOWED_ODDS_REGIONS)


def normalize_odds_regions(
    raw: str | None,
    default_regions: str = "eu",
) -> tuple[str, tuple[str, ...]]:
    """Validate and deduplicate comma-separated The Odds API region keys."""
    source = default_regions if raw is None else raw
    cleaned = source.strip().lower()
    if not cleaned:
        raise AdapterValidationError("regions must be a non-empty comma-separated list")
    parts: list[str] = []
    seen: set[str] = set()
    for token in cleaned.split(","):
        region = token.strip()
        if not region:
            raise AdapterValidationError(f"Empty region entry in regions={raw!r}")
        if region not in _ALLOWED_ODDS_REGIONS_SET:
            allowed_str = ", ".join(ALLOWED_ODDS_REGIONS)
            raise AdapterValidationError(
                f"Unsupported Odds API region {region!r}; allowed: {allowed_str}"
            )
        if region not in seen:
            seen.add(region)
            parts.append(region)
    normalized = ",".join(parts)
    return normalized, tuple(parts)


class AnalysisMode(StrEnum):
    """Execution mode separating Standard analysis from on-demand High-Probability mode."""

    STANDARD = "standard"
    HIGH_PROB_ALTERNATES = "high_prob_alternates"


class HighProbPolicy(BaseModel):
    """Immutable per-league policy governing high-probability alternate line evaluation."""

    model_config = STRICT

    league_id: LeagueId
    min_blended_prob: float = Field(default=0.67, ge=0.55, le=0.95)
    min_market_fair_prob: float = Field(default=0.63, ge=0.50, le=0.90)
    min_ev_pct_override: float | None = Field(default=None, gt=0.0, le=50.0)
    max_alt_overround: float = Field(default=1.08, gt=1.0, le=1.20)
    min_consensus_books_without_sharp: int = Field(default=2, ge=1, le=5)
    max_events_per_request: int = Field(default=3, ge=1, le=3)
    daily_quota_reserve: int = Field(default=2, ge=0, le=10)
    alternate_regions: str = Field(default="eu", min_length=2, max_length=32)
    alternate_cache_ttl_seconds: int = Field(default=1800, ge=300, le=7200)
    include_qualifying_main_lines: bool = True

    @field_validator("alternate_regions", mode="before")
    @classmethod
    def _validate_regions(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("alternate_regions must be a string")
        try:
            normalized, _parts = normalize_odds_regions(value)
        except AdapterValidationError as exc:
            raise ValueError(str(exc)) from exc
        return normalized


DEFAULT_HIGH_PROB_POLICIES: Mapping[LeagueId, HighProbPolicy] = MappingProxyType(
    {
        LeagueId.NBA: HighProbPolicy(league_id=LeagueId.NBA),
        LeagueId.EUROLEAGUE: HighProbPolicy(league_id=LeagueId.EUROLEAGUE),
        LeagueId.NCAAB: HighProbPolicy(league_id=LeagueId.NCAAB),
    }
)


class HighProbFilterAudit(BaseModel):
    """Immutable audit record embedded inside raw_odds_json['high_prob_filter']."""

    model_config = STRICT

    mode: AnalysisMode
    min_blended_prob: float = Field(ge=0.55, le=0.95)
    min_ev_pct_applied: float = Field(gt=0.0, le=100.0)
    max_alt_overround: float = Field(gt=1.0, le=1.20)
    reference_overround: float = Field(gt=0.99, le=1.50)
    reference_margin_pct: float = Field(ge=0.0, le=50.0)
    kept_books_count: int = Field(ge=1)
    discarded_high_vig_books_count: int = Field(ge=0)
    min_market_fair_prob: float | None = Field(default=None, ge=0.50, le=0.90)


class HighProbQuotaSummary(BaseModel):
    """API quota, cache hit, and candidate rejection funnel summary for Spec 15."""

    model_config = STRICT

    odds_api_used: int = Field(ge=0)
    odds_api_limit: int = Field(gt=0)
    odds_api_remaining: int = Field(ge=0)
    daily_quota_reserve: int = Field(ge=0)
    max_events_per_request: int = Field(ge=1, le=3)
    alternate_regions: str = Field(min_length=2, max_length=32)
    estimated_credits_per_uncached_event: int = Field(ge=1)
    events_requested: int = Field(ge=0)
    events_served_from_cache: int = Field(ge=0)
    events_fetched_live: int = Field(ge=0)
    estimated_credits_used: int = Field(ge=0)
    skipped_due_to_reserve: int = Field(ge=0)
    candidates_evaluated: int = Field(ge=0)
    discarded_high_vig: int = Field(ge=0)
    discarded_no_sharp_consensus: int = Field(ge=0)
    discarded_low_prob: int = Field(ge=0)
    discarded_low_market_prob: int = Field(default=0, ge=0)
    discarded_low_ev: int = Field(ge=0)
    qualifying_persisted: int = Field(ge=0)


class HighProbBudgetResponse(BaseModel):
    """Read-only pre-flight quota response returned by GET /high-prob/budget."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    mock_mode: bool
    min_blended_prob: float = Field(ge=0.55, le=0.95)
    min_ev_pct_applied: float = Field(gt=0.0, le=100.0)
    max_alt_overround: float = Field(gt=1.0, le=1.20)
    odds_api_used: int = Field(ge=0)
    odds_api_limit: int = Field(gt=0)
    odds_api_remaining: int = Field(ge=0)
    daily_quota_reserve: int = Field(ge=0)
    max_events_per_request: int = Field(ge=1, le=3)
    alternate_regions: str = Field(min_length=2, max_length=32)
    estimated_credits_per_uncached_event: int = Field(ge=1)
    target_game_id: str | None = None
    target_cached: bool | None = None
    can_fetch_live: bool
    warnings: tuple[str, ...] = ()


class AnalyzeHighProbRequest(BaseModel):
    """Strict input payload for POST /api/v1/leagues/{league_id}/analyze/high-prob."""

    model_config = STRICT

    as_of_utc: UtcDatetime
    game_id: str | None = Field(default=None, min_length=1, max_length=128)
    max_events: int = Field(default=2, ge=1, le=3)
    regions: str | None = Field(default=None, min_length=2, max_length=32)
    news_text: str | None = Field(default=None, max_length=12_000)
    manual_override: bool = False

    @field_validator("as_of_utc", mode="before")
    @classmethod
    def _validate_as_of(cls, value: object) -> object:
        try:
            if isinstance(value, str):
                return parse_utc_iso(value)
            if hasattr(value, "tzinfo"):
                return validate_as_of_utc(value)  # type: ignore[arg-type]
        except InvalidAsOfUtcError as exc:
            raise ValueError(str(exc)) from exc
        raise ValueError("as_of_utc must be an ISO-8601 UTC string or UTC datetime")

    @field_validator("max_events", mode="before")
    @classmethod
    def _reject_bool_max_events(cls, value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("max_events must be an integer between 1 and 3")
        return value

    @field_validator("regions", mode="before")
    @classmethod
    def _validate_optional_regions(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("regions must be a string or null")
        try:
            normalized, _parts = normalize_odds_regions(value)
        except AdapterValidationError as exc:
            raise ValueError(str(exc)) from exc
        return normalized


class HighProbAnalysisResponse(BaseModel):
    """Strict output payload returned by POST /api/v1/leagues/{league_id}/analyze/high-prob."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    mode: AnalysisMode = AnalysisMode.HIGH_PROB_ALTERNATES
    games_analyzed: int = Field(ge=0)
    total_signals: int = Field(ge=0)
    approved_signals: int = Field(ge=0)
    daily_exposure_used_fraction: float = Field(ge=0.0, le=0.06 + 1e-12)
    partial: bool
    hard_cap_blocked: bool
    game_results: tuple[GameAnalysisResult, ...]
    quota_summary: HighProbQuotaSummary
    warnings: tuple[str, ...] = ()


__all__ = [
    "ALLOWED_ODDS_REGIONS",
    "DEFAULT_HIGH_PROB_POLICIES",
    "DEFAULT_LEAGUE_SANITY_POLICIES",
    "AblationReport",
    "AblationVariantResult",
    "AnalysisMode",
    "AnalyzeHighProbRequest",
    "AutoSettleReport",
    "BlendEvaluationReport",
    "BlendSpace",
    "BlendWeightMetrics",
    "CanonicalTeamEntry",
    "ClosingOddsCaptureReport",
    "DailySyncReport",
    "GoLiveProgressSummary",
    "HighProbAnalysisResponse",
    "HighProbBudgetResponse",
    "HighProbFilterAudit",
    "HighProbPolicy",
    "HighProbQuotaSummary",
    "IngestionBatchReport",
    "InjuryStatus",
    "LeagueInjuriesSnapshot",
    "LeagueLineMovementsResponse",
    "LeaguePipelineStatus",
    "LeagueSanityPolicy",
    "LineMovementDirection",
    "MarketBlendSummary",
    "MarketGateMode",
    "PerGameCapStatus",
    "PersistedModelArtifact",
    "PipelineStatusReport",
    "PlayerInjuryRecord",
    "PromotionDecision",
    "ProviderQuotaStatus",
    "RefreshScheduleRequest",
    "SanityGuardAudit",
    "ScheduleRefreshReport",
    "SignalLineMovement",
    "SignalSettlementItem",
    "TeamInjuryReport",
    "TrainingCliReport",
    "compute_canonical_payload_sha256",
    "normalize_odds_regions",
]
