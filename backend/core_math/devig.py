"""Proportional and Power de-vigging functions."""

import math

from scipy.optimize import brentq

from backend.core_math.contracts import (
    OVERROUND_TOL,
    DevigInput,
    DevigMethod,
    DevigResult,
)
from backend.core_math.exceptions import ConvergenceError

_MAX_BRACKET_DOUBLINGS = 60
_POWER_XTOL = 1e-15
_POWER_RTOL = 1e-15
_POWER_MAXITER = 200


def _solve_power_exponent(implied: tuple[float, ...]) -> float:
    """Solve sum(pi_i ** k) == 1.0 for k > 1.0."""

    def _residual(k: float) -> float:
        return math.fsum(pi**k for pi in implied) - 1.0

    k_hi = 2.0
    for _ in range(_MAX_BRACKET_DOUBLINGS):
        if _residual(k_hi) < 0.0:
            break
        k_hi *= 2.0
    else:
        raise ConvergenceError(
            "Power devigging bracket did not converge within 60 doublings"
        )

    try:
        root = float(
            brentq(
                _residual,
                1.0,
                k_hi,
                xtol=_POWER_XTOL,
                rtol=_POWER_RTOL,
                maxiter=_POWER_MAXITER,
            )
        )
    except (ValueError, RuntimeError) as exc:
        raise ConvergenceError(f"Power devigging root finder failed: {exc}") from exc

    return root


def devig(inp: DevigInput) -> DevigResult:
    """Remove bookmaker margin using proportional or Power de-vigging."""
    implied = tuple(1.0 / odd for odd in inp.decimal_odds)
    overround = math.fsum(implied)

    if abs(overround - 1.0) <= OVERROUND_TOL:
        power_exponent = 1.0 if inp.method is DevigMethod.POWER else None
        return DevigResult(
            method=inp.method,
            decimal_odds=inp.decimal_odds,
            implied_probabilities=implied,
            overround=overround,
            margin_pct=0.0,
            fair_probabilities=implied,
            fair_odds=inp.decimal_odds,
            power_exponent=power_exponent,
        )

    margin_pct = 100.0 * (overround - 1.0)
    if inp.method is DevigMethod.PROPORTIONAL:
        fair_probabilities = tuple(pi / overround for pi in implied)
        power_exponent = None
    else:
        power_exponent = _solve_power_exponent(implied)
        powered = tuple(pi**power_exponent for pi in implied)
        total = math.fsum(powered)
        fair_probabilities = tuple(value / total for value in powered)

    fair_odds = tuple(1.0 / prob for prob in fair_probabilities)
    return DevigResult(
        method=inp.method,
        decimal_odds=inp.decimal_odds,
        implied_probabilities=implied,
        overround=overround,
        margin_pct=margin_pct,
        fair_probabilities=fair_probabilities,
        fair_odds=fair_odds,
        power_exponent=power_exponent,
    )
