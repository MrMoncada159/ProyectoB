"""Fair odds, expected value, exact Kelly sizing, and circuit breakers."""

from scipy.optimize import brentq

from backend.core_math.contracts import (
    CircuitBreaker,
    EVInput,
    EVResult,
    OutcomeProbabilities,
    StakeDecision,
    StakeInput,
)
from backend.core_math.exceptions import ConvergenceError, DegenerateProbabilityError

_PROB_FLOOR = 1e-12
_KELLY_MAX_F = 1.0 - 1e-12
_KELLY_XTOL = 1e-14
_KELLY_RTOL = 1e-14
_KELLY_MAXITER = 200
_DAILY_EXPOSURE_EPS = 1e-12


def _effective_wl(probs: OutcomeProbabilities) -> tuple[float, float]:
    """Compute effective win and loss weights with degenerate floor guard."""
    w = probs.p_win + 0.5 * probs.p_half_win
    loss = probs.p_loss + 0.5 * probs.p_half_loss
    if w < _PROB_FLOOR or loss < _PROB_FLOOR:
        raise DegenerateProbabilityError(
            f"Effective probabilities below floor {_PROB_FLOOR}: W={w!r}, L={loss!r}"
        )
    return w, loss


def fair_odds(probs: OutcomeProbabilities) -> float:
    """Compute exact fair decimal odds accounting for push and quarter legs."""
    w, loss = _effective_wl(probs)
    return 1.0 + loss / w


def expected_value(inp: EVInput) -> EVResult:
    """Compute exact expected value per unit staked and percentage EV."""
    w, loss = _effective_wl(inp.probabilities)
    fo = 1.0 + loss / w
    b = inp.decimal_odds - 1.0
    ev = w * b - loss
    return EVResult(
        decimal_odds=inp.decimal_odds,
        fair_odds=fo,
        ev=ev,
        ev_pct=100.0 * ev,
    )


def kelly_full_fraction(inp: EVInput) -> float:
    """Compute exact full-Kelly fraction maximizing expected log growth."""
    ev_res = expected_value(inp)
    if ev_res.ev <= 0.0:
        return 0.0

    probs = inp.probabilities
    b = inp.decimal_odds - 1.0

    if probs.p_half_win == 0.0 and probs.p_half_loss == 0.0:
        raw = (probs.p_win * b - probs.p_loss) / (b * (probs.p_win + probs.p_loss))
        return min(1.0, max(0.0, raw))

    def _g_prime(f: float) -> float:
        return (
            probs.p_win * b / (1.0 + f * b)
            + probs.p_half_win * (0.5 * b) / (1.0 + 0.5 * f * b)
            - probs.p_half_loss * 0.5 / (1.0 - 0.5 * f)
            - probs.p_loss / (1.0 - f)
        )

    if _g_prime(_KELLY_MAX_F) > 0.0:
        return _KELLY_MAX_F

    try:
        root = float(
            brentq(
                _g_prime,
                0.0,
                _KELLY_MAX_F,
                xtol=_KELLY_XTOL,
                rtol=_KELLY_RTOL,
                maxiter=_KELLY_MAXITER,
            )
        )
    except (ValueError, RuntimeError) as exc:
        raise ConvergenceError(f"Kelly root finder failed: {exc}") from exc

    return root


def stake_decision(inp: StakeInput) -> StakeDecision:
    """Compute fractional Kelly stake with hard caps and exhaustive circuit breakers."""
    ev_input = EVInput(probabilities=inp.probabilities, decimal_odds=inp.decimal_odds)
    ev_res = expected_value(ev_input)
    k_full = kelly_full_fraction(ev_input)
    k_scaled = inp.limits.kelly_fraction * k_full
    remaining_daily = max(
        0.0,
        inp.limits.max_daily_exposure_fraction - inp.guards.daily_exposure_used_fraction,
    )

    triggered: list[CircuitBreaker] = []
    if not inp.guards.critical_data_complete:
        triggered.append(CircuitBreaker.MISSING_CRITICAL_DATA)
    if inp.probabilities.sigma > inp.guards.max_sigma_league:
        triggered.append(CircuitBreaker.SIGMA_ABOVE_MAX)
    if ev_res.ev_pct < inp.guards.min_ev_pct:
        triggered.append(CircuitBreaker.EV_BELOW_MIN)
    if inp.guards.current_drawdown_fraction >= inp.guards.max_drawdown_fraction:
        triggered.append(CircuitBreaker.DRAWDOWN_LIMIT)
    if remaining_daily <= _DAILY_EXPOSURE_EPS:
        triggered.append(CircuitBreaker.DAILY_EXPOSURE_EXHAUSTED)

    if triggered:
        stake = 0.0
        capped_by_max_stake = False
        capped_by_daily = False
    else:
        max_stake = inp.limits.max_stake_fraction
        stake = min(k_scaled, max_stake, remaining_daily)
        capped_by_max_stake = k_scaled > max_stake
        capped_by_daily = remaining_daily < min(k_scaled, max_stake)

    return StakeDecision(
        ev=ev_res,
        kelly_full_fraction=k_full,
        kelly_scaled_fraction=k_scaled,
        stake_fraction=stake,
        breakers=tuple(triggered),
        capped_by_max_stake=capped_by_max_stake,
        capped_by_daily=capped_by_daily,
    )
