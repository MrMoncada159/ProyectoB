"""Strict Pydantic v2 contracts for paper trading, settlement, metrics, and Go-Live Gate."""

from enum import StrEnum
from typing import Self

from pydantic import BaseModel, Field, model_validator

from backend.adapters.env_settings import ExternalProvider
from backend.adapters.stats_contracts import UtcDatetime
from backend.core_math import (
    STRICT,
    CircuitBreaker,
    DecimalOdds,
    MarketType,
    Probability,
    Selection,
)
from backend.gemini.contracts import SignalVerdict
from backend.leagues import LeagueId

GO_LIVE_MIN_SETTLED_SIGNALS = 200
PAPER_BANKROLL_BASE_UNITS = 100.0
CALIBRATION_DEFAULT_BINS = 10
LOG_LOSS_EPS = 1e-15


class SettlementOutcome(StrEnum):
    """Five-state basketball bet settlement outcomes aligned with Spec 01."""

    WIN = "win"
    HALF_WIN = "half_win"
    PUSH = "push"
    HALF_LOSS = "half_loss"
    LOSS = "loss"


class LeagueReadinessStatus(StrEnum):
    """Graduation state governed strictly by the four Go-Live Gate conditions."""

    EN_PRUEBAS = "EN_PRUEBAS"
    LISTA_PARA_OPERAR = "LISTA_PARA_OPERAR"


class SignalStatus(StrEnum):
    """Lifecycle status of an append-only paper trading signal."""

    OPEN = "open"
    SETTLED = "settled"


class SettlementCalculation(BaseModel):
    """Exact settlement result and weighted binary Log-Loss labels for one signal."""

    model_config = STRICT

    outcome: SettlementOutcome
    pnl_per_unit: float
    pnl_units: float
    log_loss_weight: float = Field(ge=0.0, le=1.0)
    realized_y: float = Field(ge=0.0, le=1.0)


class SignalRecord(BaseModel):
    """Immutable snapshot persisted in paper_trading_signals plus single-write settlement."""

    model_config = STRICT

    signal_id: int | None = None
    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    odds_event_id: str = Field(min_length=1, max_length=128)
    as_of_utc: UtcDatetime
    usage_date_utc: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    tipoff_utc: UtcDatetime
    market: MarketType
    is_alternate: bool
    selection: Selection
    line: float
    bookmaker_key: str = Field(min_length=1, max_length=64)
    decimal_odds: DecimalOdds
    model_version: str = Field(min_length=1, max_length=128)
    features_json: str = Field(min_length=2)
    raw_odds_json: str = Field(min_length=2)
    fair_odds: float | None = Field(default=None, gt=1.0)
    model_prob: Probability | None = None
    market_fair_prob: float = Field(gt=0.0, lt=1.0)
    ev_pct: float
    recommended_stake_pct: float = Field(ge=0.0, le=2.0)
    stake_pct: float = Field(ge=0.0, le=2.0)
    breakers: tuple[CircuitBreaker, ...] = ()
    gemini_json: str | None = None
    verdict: SignalVerdict
    closing_odds: DecimalOdds | None = None
    closing_fair_odds: float | None = Field(default=None, gt=1.0)
    clv_pct: float | None = None
    home_score: int | None = Field(default=None, ge=0)
    away_score: int | None = Field(default=None, ge=0)
    settlement_outcome: SettlementOutcome | None = None
    pnl_units: float | None = None
    settled_at_utc: UtcDatetime | None = None

    @model_validator(mode="after")
    def _validate_signal_invariants(self) -> Self:
        if self.as_of_utc > self.tipoff_utc:
            raise ValueError("as_of_utc must be <= tipoff_utc")
        expected_date = self.as_of_utc.strftime("%Y-%m-%d")
        if self.usage_date_utc != expected_date:
            raise ValueError(
                f"usage_date_utc {self.usage_date_utc!r} must match {expected_date!r}"
            )
        if self.verdict is not SignalVerdict.APROBAR and self.stake_pct != 0.0:
            raise ValueError(
                "stake_pct must be 0.0 when verdict is REVISION_MANUAL or DESCARTAR"
            )
        if self.market is MarketType.SPREAD:
            if self.selection not in (Selection.HOME, Selection.AWAY):
                raise ValueError("SPREAD selection must be HOME or AWAY")
        elif self.selection not in (Selection.OVER, Selection.UNDER):
            raise ValueError("TOTAL selection must be OVER or UNDER")

        settlement_fields = (
            self.home_score,
            self.away_score,
            self.settlement_outcome,
            self.pnl_units,
            self.settled_at_utc,
        )
        if self.settled_at_utc is None:
            if any(field is not None for field in settlement_fields):
                raise ValueError(
                    "Unsettled signal cannot populate settlement score/outcome/pnl fields"
                )
        else:
            if any(field is None for field in settlement_fields):
                raise ValueError(
                    "Settled signal must populate scores, outcome, pnl_units, and settled_at_utc"
                )
            if self.settled_at_utc < self.tipoff_utc:
                raise ValueError("settled_at_utc must be >= tipoff_utc")
            if self.home_score == self.away_score:
                raise ValueError("Final basketball score cannot be a tie")
        return self


class ManualGeminiAuditRecord(BaseModel):
    """Append-only audit record for manual Gemini executions (never mutates signals)."""

    model_config = STRICT

    audit_id: int | None = None
    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    signal_id: int | None = None
    as_of_utc: UtcDatetime
    math_passed: bool
    manual_override: bool
    gemini_json: str | None = None
    verdict: SignalVerdict
    warnings_json: str = Field(min_length=2)
    created_at_utc: UtcDatetime


class CalibrationReviewRecord(BaseModel):
    """Append-only human calibration review sign-off for a single league."""

    model_config = STRICT

    review_id: int | None = None
    league_id: LeagueId
    reviewer_note: str = Field(min_length=1, max_length=1_000)
    calibration_reviewed: bool
    reviewed_at_utc: UtcDatetime

    @model_validator(mode="after")
    def _validate_note(self) -> Self:
        if not self.reviewer_note.strip():
            raise ValueError("reviewer_note must not be blank")
        return self


class CalibrationBin(BaseModel):
    """Single bin of the weighted binary reliability curve."""

    model_config = STRICT

    bin_index: int = Field(ge=0, lt=CALIBRATION_DEFAULT_BINS)
    bin_lower: float = Field(ge=0.0, lt=1.0)
    bin_upper: float = Field(gt=0.0, le=1.0)
    count: int = Field(ge=0)
    weight_sum: float = Field(ge=0.0)
    mean_predicted_prob: float | None = Field(default=None, ge=0.0, le=1.0)
    empirical_win_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    abs_gap: float | None = Field(default=None, ge=0.0, le=1.0)


class GoLiveGateStatus(BaseModel):
    """Evaluation of all four constitutional graduation criteria for one league."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    readiness_status: LeagueReadinessStatus
    settled_signals: int = Field(ge=0)
    min_signals_required: int = GO_LIVE_MIN_SETTLED_SIGNALS
    min_signals_met: bool
    mean_clv_pct: float | None
    positive_clv_met: bool
    model_log_loss: float | None = Field(default=None, ge=0.0)
    market_log_loss: float | None = Field(default=None, ge=0.0)
    beats_market_logloss_met: bool
    calibration_reviewed: bool
    blocking_reasons: tuple[str, ...]

    @model_validator(mode="after")
    def _validate_gate_status(self) -> Self:
        all_met = (
            self.min_signals_met
            and self.positive_clv_met
            and self.beats_market_logloss_met
            and self.calibration_reviewed
        )
        expected = (
            LeagueReadinessStatus.LISTA_PARA_OPERAR
            if all_met
            else LeagueReadinessStatus.EN_PRUEBAS
        )
        if self.readiness_status is not expected:
            raise ValueError(
                f"readiness_status must be {expected.value}, got {self.readiness_status.value}"
            )
        return self


class LeagueMetricsReport(BaseModel):
    """Isolated performance, risk, calibration, and graduation metrics for one league."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    total_signals: int = Field(ge=0)
    open_approved_signals: int = Field(ge=0)
    settled_approved_signals: int = Field(ge=0)
    wins: int = Field(ge=0)
    half_wins: int = Field(ge=0)
    pushes: int = Field(ge=0)
    half_losses: int = Field(ge=0)
    losses: int = Field(ge=0)
    total_staked_units: float = Field(ge=0.0)
    total_pnl_units: float
    yield_pct: float | None
    mean_clv_pct: float | None
    clv_sample_size: int = Field(ge=0)
    current_equity_units: float
    peak_equity_units: float
    current_drawdown_fraction: float = Field(ge=0.0, le=1.0)
    max_drawdown_fraction: float = Field(ge=0.0, le=1.0)
    daily_exposure_used_fraction: float = Field(ge=0.0)
    model_log_loss: float | None = Field(default=None, ge=0.0)
    market_log_loss: float | None = Field(default=None, ge=0.0)
    log_loss_weight_sum: float = Field(ge=0.0)
    ece: float | None = Field(default=None, ge=0.0, le=1.0)
    calibration_bins: tuple[CalibrationBin, ...]
    go_live_gate: GoLiveGateStatus


class GameAnalysisResult(BaseModel):
    """Result of running the full causal signal pipeline for one game."""

    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    as_of_utc: UtcDatetime
    model_version: str = Field(min_length=1, max_length=128)
    critical_data_complete: bool
    signals: tuple[SignalRecord, ...]
    warnings: tuple[str, ...] = ()


class SlateAnalysisResult(BaseModel):
    """Result of sequentially evaluating an entire league slate under the 6% daily cap."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    games_analyzed: int = Field(ge=0)
    total_signals: int = Field(ge=0)
    approved_signals: int = Field(ge=0)
    daily_exposure_used_fraction: float = Field(ge=0.0)
    game_results: tuple[GameAnalysisResult, ...]
    warnings: tuple[str, ...] = ()


class ProviderQuotaStatus(BaseModel):
    """Daily UTC budget usage for one external provider (zero secrets exposed)."""

    model_config = STRICT

    provider: ExternalProvider
    usage_date_utc: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    used: int = Field(ge=0)
    limit: int = Field(gt=0)
    remaining: int = Field(ge=0)
    cap_reached: bool


class SystemStatusReport(BaseModel):
    """Operational status snapshot exposed by GET /api/v1/system/status."""

    model_config = STRICT

    mock_mode: bool
    server_time_utc: UtcDatetime
    usage_date_utc: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    api_version: str = Field(min_length=1, max_length=32)
    providers: tuple[ProviderQuotaStatus, ...]
    warnings: tuple[str, ...] = ()


__all__ = [
    "CALIBRATION_DEFAULT_BINS",
    "GO_LIVE_MIN_SETTLED_SIGNALS",
    "LOG_LOSS_EPS",
    "PAPER_BANKROLL_BASE_UNITS",
    "CalibrationBin",
    "CalibrationReviewRecord",
    "GameAnalysisResult",
    "GoLiveGateStatus",
    "LeagueMetricsReport",
    "LeagueReadinessStatus",
    "ManualGeminiAuditRecord",
    "ProviderQuotaStatus",
    "SettlementCalculation",
    "SettlementOutcome",
    "SignalRecord",
    "SignalStatus",
    "SlateAnalysisResult",
    "SystemStatusReport",
]
