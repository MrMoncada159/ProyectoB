"""Pure league-isolated performance, drawdown, Log-Loss, calibration, and Go-Live Gate."""

from collections.abc import Sequence
from datetime import datetime
import math

from backend.adapters.clock import validate_as_of_utc
from backend.gemini.contracts import SignalVerdict
from backend.leagues import LeagueId
from backend.services.contracts import (
    CALIBRATION_DEFAULT_BINS,
    GO_LIVE_MIN_SETTLED_SIGNALS,
    LOG_LOSS_EPS,
    PAPER_BANKROLL_BASE_UNITS,
    CalibrationBin,
    GoLiveGateStatus,
    LeagueMetricsReport,
    LeagueReadinessStatus,
    SettlementOutcome,
    SignalRecord,
)
from backend.services.exceptions import LeagueIsolationError


def _assert_league_isolation(
    league_id: LeagueId,
    signals: Sequence[SignalRecord],
) -> None:
    for sig in signals:
        if sig.league_id is not league_id:
            raise LeagueIsolationError(
                f"Signal {sig.signal_id} belongs to {sig.league_id.value}, "
                f"expected {league_id.value}"
            )


def _outcome_weight_and_y(outcome: SettlementOutcome) -> tuple[float, float]:
    if outcome is SettlementOutcome.WIN:
        return 1.0, 1.0
    if outcome is SettlementOutcome.HALF_WIN:
        return 0.5, 1.0
    if outcome is SettlementOutcome.PUSH:
        return 0.0, 0.0
    if outcome is SettlementOutcome.HALF_LOSS:
        return 0.5, 0.0
    return 1.0, 0.0


def _clip_prob(prob: float) -> float:
    return min(1.0 - LOG_LOSS_EPS, max(LOG_LOSS_EPS, prob))


def _binary_log_loss(prob: float, y: float) -> float:
    p = _clip_prob(prob)
    return -(y * math.log(p) + (1.0 - y) * math.log(1.0 - p))


def _settled_approved_causal(
    signals: Sequence[SignalRecord],
    cutoff_utc: datetime,
) -> list[SignalRecord]:
    settled = [
        sig
        for sig in signals
        if sig.verdict is SignalVerdict.APROBAR
        and sig.settled_at_utc is not None
        and sig.settled_at_utc < cutoff_utc
    ]
    settled.sort(
        key=lambda sig: (
            sig.settled_at_utc if sig.settled_at_utc is not None else cutoff_utc,
            sig.signal_id if sig.signal_id is not None else 0,
        )
    )
    return settled


def compute_equity_and_drawdown(
    league_id: LeagueId,
    signals: Sequence[SignalRecord],
    as_of_utc: datetime,
) -> tuple[float, float, float, float]:
    """Return (current_equity, peak_equity, current_dd, max_dd) strictly before as_of_utc."""
    cutoff = validate_as_of_utc(as_of_utc)
    _assert_league_isolation(league_id, signals)
    settled = _settled_approved_causal(signals, cutoff)

    equity = PAPER_BANKROLL_BASE_UNITS
    peak = PAPER_BANKROLL_BASE_UNITS
    current_dd = 0.0
    max_dd = 0.0

    for sig in settled:
        pnl = sig.pnl_units if sig.pnl_units is not None else 0.0
        equity += pnl
        if equity > peak:
            peak = equity
        dd = min(1.0, max(0.0, (peak - equity) / peak)) if peak > 0.0 else 1.0
        current_dd = dd
        if dd > max_dd:
            max_dd = dd

    return equity, peak, current_dd, max_dd


def compute_daily_exposure_fraction(
    league_id: LeagueId,
    signals: Sequence[SignalRecord],
    as_of_utc: datetime,
) -> float:
    """Return approved stake fraction committed on the UTC calendar date of as_of_utc."""
    cutoff = validate_as_of_utc(as_of_utc)
    _assert_league_isolation(league_id, signals)
    usage_date = cutoff.strftime("%Y-%m-%d")
    total_pct = math.fsum(
        sig.stake_pct
        for sig in signals
        if sig.verdict is SignalVerdict.APROBAR
        and sig.usage_date_utc == usage_date
        and sig.as_of_utc <= cutoff
    )
    return total_pct / 100.0


def compute_mean_clv_pct(
    league_id: LeagueId,
    signals: Sequence[SignalRecord],
    as_of_utc: datetime,
) -> tuple[float | None, int]:
    """Return mean CLV% and sample size over settled approved signals with closing odds."""
    cutoff = validate_as_of_utc(as_of_utc)
    _assert_league_isolation(league_id, signals)
    clvs = [
        sig.clv_pct
        for sig in _settled_approved_causal(signals, cutoff)
        if sig.clv_pct is not None
    ]
    if not clvs:
        return None, 0
    return math.fsum(clvs) / len(clvs), len(clvs)


def compute_yield_pct(
    league_id: LeagueId,
    signals: Sequence[SignalRecord],
    as_of_utc: datetime,
) -> tuple[float, float, float | None]:
    """Return (total_staked_units, total_pnl_units, yield_pct) for settled approved bets."""
    cutoff = validate_as_of_utc(as_of_utc)
    _assert_league_isolation(league_id, signals)
    settled = _settled_approved_causal(signals, cutoff)
    staked = math.fsum(sig.stake_pct for sig in settled)
    pnl = math.fsum(
        sig.pnl_units if sig.pnl_units is not None else 0.0 for sig in settled
    )
    if staked <= 0.0:
        return staked, pnl, None
    return staked, pnl, 100.0 * pnl / staked


def compute_binary_log_loss_pair(
    league_id: LeagueId,
    signals: Sequence[SignalRecord],
    as_of_utc: datetime,
) -> tuple[float | None, float | None, float]:
    """Return weighted (model_log_loss, market_log_loss, weight_sum) excluding PUSH."""
    cutoff = validate_as_of_utc(as_of_utc)
    _assert_league_isolation(league_id, signals)
    settled = _settled_approved_causal(signals, cutoff)

    model_sum = 0.0
    market_sum = 0.0
    weight_sum = 0.0

    for sig in settled:
        if sig.settlement_outcome is None or sig.fair_odds is None:
            continue
        weight, realized_y = _outcome_weight_and_y(sig.settlement_outcome)
        if weight == 0.0:
            continue
        p_model = 1.0 / sig.fair_odds
        p_market = sig.market_fair_prob
        model_sum += weight * _binary_log_loss(p_model, realized_y)
        market_sum += weight * _binary_log_loss(p_market, realized_y)
        weight_sum += weight

    if weight_sum <= 0.0:
        return None, None, 0.0
    return model_sum / weight_sum, market_sum / weight_sum, weight_sum


def compute_calibration_curve(
    league_id: LeagueId,
    signals: Sequence[SignalRecord],
    as_of_utc: datetime,
    *,
    num_bins: int = CALIBRATION_DEFAULT_BINS,
) -> tuple[tuple[CalibrationBin, ...], float | None]:
    """Compute weighted reliability curve across num_bins equal intervals and ECE."""
    cutoff = validate_as_of_utc(as_of_utc)
    _assert_league_isolation(league_id, signals)
    settled = _settled_approved_causal(signals, cutoff)

    counts = [0] * num_bins
    weights = [0.0] * num_bins
    pred_sums = [0.0] * num_bins
    y_sums = [0.0] * num_bins

    total_weight = 0.0
    for sig in settled:
        if sig.settlement_outcome is None or sig.fair_odds is None:
            continue
        weight, realized_y = _outcome_weight_and_y(sig.settlement_outcome)
        if weight == 0.0:
            continue
        p_model = _clip_prob(1.0 / sig.fair_odds)
        idx = min(num_bins - 1, int(p_model * num_bins))
        counts[idx] += 1
        weights[idx] += weight
        pred_sums[idx] += weight * p_model
        y_sums[idx] += weight * realized_y
        total_weight += weight

    bins: list[CalibrationBin] = []
    ece_acc = 0.0
    for idx in range(num_bins):
        lo = idx / num_bins
        hi = (idx + 1) / num_bins
        if weights[idx] > 0.0:
            mean_pred = pred_sums[idx] / weights[idx]
            emp_rate = y_sums[idx] / weights[idx]
            gap = abs(mean_pred - emp_rate)
            ece_acc += (weights[idx] / total_weight) * gap
        else:
            mean_pred = None
            emp_rate = None
            gap = None
        bins.append(
            CalibrationBin(
                bin_index=idx,
                bin_lower=lo,
                bin_upper=hi,
                count=counts[idx],
                weight_sum=weights[idx],
                mean_predicted_prob=mean_pred,
                empirical_win_rate=emp_rate,
                abs_gap=gap,
            )
        )

    ece = ece_acc if total_weight > 0.0 else None
    return tuple(bins), ece


def evaluate_go_live_gate(
    *,
    league_id: LeagueId,
    as_of_utc: datetime,
    settled_signals: int,
    mean_clv_pct: float | None,
    model_log_loss: float | None,
    market_log_loss: float | None,
    calibration_reviewed: bool,
) -> GoLiveGateStatus:
    """Enforce all four simultaneous constitutional graduation criteria."""
    cutoff = validate_as_of_utc(as_of_utc)
    min_met = settled_signals >= GO_LIVE_MIN_SETTLED_SIGNALS
    clv_met = mean_clv_pct is not None and mean_clv_pct > 0.0
    ll_met = (
        model_log_loss is not None
        and market_log_loss is not None
        and model_log_loss < market_log_loss
    )
    reasons: list[str] = []
    if not min_met:
        reasons.append(
            f"Settled signals {settled_signals} < required {GO_LIVE_MIN_SETTLED_SIGNALS}"
        )
    if not clv_met:
        reasons.append("Mean CLV% must be strictly positive (> 0.0)")
    if not ll_met:
        reasons.append("Model Log-Loss must be strictly below de-vigged market Log-Loss")
    if not calibration_reviewed:
        reasons.append("Human calibration review has not been signed off")

    readiness = (
        LeagueReadinessStatus.LISTA_PARA_OPERAR
        if not reasons
        else LeagueReadinessStatus.EN_PRUEBAS
    )
    return GoLiveGateStatus(
        league_id=league_id,
        as_of_utc=cutoff,
        readiness_status=readiness,
        settled_signals=settled_signals,
        min_signals_required=GO_LIVE_MIN_SETTLED_SIGNALS,
        min_signals_met=min_met,
        mean_clv_pct=mean_clv_pct,
        positive_clv_met=clv_met,
        model_log_loss=model_log_loss,
        market_log_loss=market_log_loss,
        beats_market_logloss_met=ll_met,
        calibration_reviewed=calibration_reviewed,
        blocking_reasons=tuple(reasons),
    )


def compute_league_metrics_report(
    *,
    league_id: LeagueId,
    signals: Sequence[SignalRecord],
    as_of_utc: datetime,
    calibration_reviewed: bool,
) -> LeagueMetricsReport:
    """Build complete isolated metrics and Go-Live Gate report for one league."""
    cutoff = validate_as_of_utc(as_of_utc)
    _assert_league_isolation(league_id, signals)
    created_causal = [sig for sig in signals if sig.as_of_utc <= cutoff]
    settled = _settled_approved_causal(created_causal, cutoff)
    open_approved = sum(
        1
        for sig in created_causal
        if sig.verdict is SignalVerdict.APROBAR
        and (sig.settled_at_utc is None or sig.settled_at_utc >= cutoff)
    )

    wins = sum(1 for s in settled if s.settlement_outcome is SettlementOutcome.WIN)
    half_wins = sum(
        1 for s in settled if s.settlement_outcome is SettlementOutcome.HALF_WIN
    )
    pushes = sum(1 for s in settled if s.settlement_outcome is SettlementOutcome.PUSH)
    half_losses = sum(
        1 for s in settled if s.settlement_outcome is SettlementOutcome.HALF_LOSS
    )
    losses = sum(1 for s in settled if s.settlement_outcome is SettlementOutcome.LOSS)

    staked, pnl, yield_pct = compute_yield_pct(league_id, created_causal, cutoff)
    mean_clv, clv_n = compute_mean_clv_pct(league_id, created_causal, cutoff)
    equity, peak, cur_dd, max_dd = compute_equity_and_drawdown(
        league_id, created_causal, cutoff
    )
    daily_exp = compute_daily_exposure_fraction(league_id, created_causal, cutoff)
    model_ll, market_ll, ll_weight = compute_binary_log_loss_pair(
        league_id, created_causal, cutoff
    )
    bins, ece = compute_calibration_curve(league_id, created_causal, cutoff)
    gate = evaluate_go_live_gate(
        league_id=league_id,
        as_of_utc=cutoff,
        settled_signals=len(settled),
        mean_clv_pct=mean_clv,
        model_log_loss=model_ll,
        market_log_loss=market_ll,
        calibration_reviewed=calibration_reviewed,
    )
    return LeagueMetricsReport(
        league_id=league_id,
        as_of_utc=cutoff,
        total_signals=len(created_causal),
        open_approved_signals=open_approved,
        settled_approved_signals=len(settled),
        wins=wins,
        half_wins=half_wins,
        pushes=pushes,
        half_losses=half_losses,
        losses=losses,
        total_staked_units=staked,
        total_pnl_units=pnl,
        yield_pct=yield_pct,
        mean_clv_pct=mean_clv,
        clv_sample_size=clv_n,
        current_equity_units=equity,
        peak_equity_units=peak,
        current_drawdown_fraction=cur_dd,
        max_drawdown_fraction=max_dd,
        daily_exposure_used_fraction=daily_exp,
        model_log_loss=model_ll,
        market_log_loss=market_ll,
        log_loss_weight_sum=ll_weight,
        ece=ece,
        calibration_bins=bins,
        go_live_gate=gate,
    )


__all__ = [
    "compute_binary_log_loss_pair",
    "compute_calibration_curve",
    "compute_daily_exposure_fraction",
    "compute_equity_and_drawdown",
    "compute_league_metrics_report",
    "compute_mean_clv_pct",
    "compute_yield_pct",
    "evaluate_go_live_gate",
]
