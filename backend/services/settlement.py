"""Exact 5-state settlement aligned with Spec 01, line sign mapping, and CLV."""

import math

from backend.core_math import MarketType, Selection
from backend.core_math.contracts import LINE_TOL
from backend.services.contracts import SettlementCalculation, SettlementOutcome
from backend.services.exceptions import InvalidSettlementError

_PNL_TOL = 1e-12


def _normalize_zero(value: float) -> float:
    return 0.0 if value == 0.0 else value


def selection_line_from_consensus(
    market: MarketType,
    selection: Selection,
    consensus_line: float,
) -> float:
    """Convert Spec 04 home-anchored consensus line into Spec 01 selection line."""
    if market is MarketType.SPREAD and selection is Selection.AWAY:
        return _normalize_zero(-consensus_line)
    return _normalize_zero(consensus_line)


def consensus_line_from_selection(
    market: MarketType,
    selection: Selection,
    selection_line: float,
) -> float:
    """Convert Spec 01 selection line back to Spec 04 home-anchored consensus line."""
    if market is MarketType.SPREAD and selection is Selection.AWAY:
        return _normalize_zero(-selection_line)
    return _normalize_zero(selection_line)


def _internal_c(market: MarketType, selection: Selection, line: float) -> float:
    if market is MarketType.TOTAL and selection is Selection.OVER:
        return -line
    return line


def _realized_z(
    market: MarketType,
    selection: Selection,
    home_score: int,
    away_score: int,
) -> int:
    if market is MarketType.SPREAD:
        margin = home_score - away_score
        return margin if selection is Selection.HOME else -margin
    total_points = home_score + away_score
    return total_points if selection is Selection.OVER else -total_points


def _leg_pnl(z: int, internal_c: float, profit_mult: float) -> float:
    score = float(z) + internal_c
    if score > 0.0:
        return profit_mult
    if score == 0.0:
        return 0.0
    return -1.0


def settle_signal_outcome(
    *,
    market: MarketType,
    selection: Selection,
    line: float,
    decimal_odds: float,
    stake_pct: float,
    home_score: int,
    away_score: int,
) -> SettlementCalculation:
    """Settle a half, integer, or quarter basketball line identically to Spec 01."""
    if home_score < 0 or away_score < 0:
        raise InvalidSettlementError(
            f"Scores must be non-negative, got ({home_score}, {away_score})"
        )
    if home_score == away_score:
        raise InvalidSettlementError(
            f"Final basketball game cannot end in a tie ({home_score}-{away_score})"
        )
    if not math.isfinite(decimal_odds) or decimal_odds <= 1.0:
        raise InvalidSettlementError(
            f"decimal_odds must be finite and > 1.0, got {decimal_odds!r}"
        )
    if not math.isfinite(stake_pct) or stake_pct < 0.0:
        raise InvalidSettlementError(
            f"stake_pct must be finite and >= 0.0, got {stake_pct!r}"
        )
    if not math.isfinite(line):
        raise InvalidSettlementError(f"line must be finite, got {line!r}")
    scaled = 4.0 * line
    if abs(scaled - round(scaled)) >= LINE_TOL:
        raise InvalidSettlementError(
            f"line must be a multiple of 0.25, got {line!r}"
        )

    if market is MarketType.SPREAD:
        if selection not in (Selection.HOME, Selection.AWAY):
            raise InvalidSettlementError(
                f"SPREAD selection must be HOME or AWAY, got {selection.value!r}"
            )
    elif selection not in (Selection.OVER, Selection.UNDER):
        raise InvalidSettlementError(
            f"TOTAL selection must be OVER or UNDER, got {selection.value!r}"
        )

    profit_mult = decimal_odds - 1.0
    z = _realized_z(market, selection, home_score, away_score)
    remainder = round(scaled) % 4

    if remainder in (0, 2):
        pnl_per_unit = _leg_pnl(z, _internal_c(market, selection, line), profit_mult)
    else:
        pnl_lo = _leg_pnl(
            z, _internal_c(market, selection, line - 0.25), profit_mult
        )
        pnl_hi = _leg_pnl(
            z, _internal_c(market, selection, line + 0.25), profit_mult
        )
        pnl_per_unit = 0.5 * (pnl_lo + pnl_hi)

    if abs(pnl_per_unit - profit_mult) < _PNL_TOL:
        outcome = SettlementOutcome.WIN
        weight = 1.0
        realized_y = 1.0
    elif abs(pnl_per_unit - 0.5 * profit_mult) < _PNL_TOL:
        outcome = SettlementOutcome.HALF_WIN
        weight = 0.5
        realized_y = 1.0
    elif abs(pnl_per_unit) < _PNL_TOL:
        outcome = SettlementOutcome.PUSH
        weight = 0.0
        realized_y = 0.0
    elif abs(pnl_per_unit + 0.5) < _PNL_TOL:
        outcome = SettlementOutcome.HALF_LOSS
        weight = 0.5
        realized_y = 0.0
    else:
        outcome = SettlementOutcome.LOSS
        weight = 1.0
        realized_y = 0.0

    return SettlementCalculation(
        outcome=outcome,
        pnl_per_unit=pnl_per_unit,
        pnl_units=stake_pct * pnl_per_unit,
        log_loss_weight=weight,
        realized_y=realized_y,
    )


def compute_clv_pct(*, decimal_odds: float, closing_fair_odds: float) -> float:
    """Compute Closing Line Value percentage relative to pre-tipoff fair closing odds."""
    if not math.isfinite(decimal_odds) or decimal_odds <= 1.0:
        raise InvalidSettlementError(
            f"decimal_odds must be finite and > 1.0, got {decimal_odds!r}"
        )
    if not math.isfinite(closing_fair_odds) or closing_fair_odds <= 1.0:
        raise InvalidSettlementError(
            f"closing_fair_odds must be finite and > 1.0, got {closing_fair_odds!r}"
        )
    return 100.0 * (decimal_odds / closing_fair_odds - 1.0)


__all__ = [
    "compute_clv_pct",
    "consensus_line_from_selection",
    "selection_line_from_consensus",
    "settle_signal_outcome",
]
