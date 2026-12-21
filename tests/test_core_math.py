"""Mandatory verification suite for Spec 01 — Core Math."""

from __future__ import annotations

import ast
import importlib
import math
from pathlib import Path
import re
import socket
from typing import Any

from pydantic import ValidationError
import pytest

from backend.core_math import (
    CircuitBreaker,
    ConvergenceError,
    DegenerateProbabilityError,
    DevigInput,
    DevigMethod,
    DevigResult,
    DistributionFamily,
    EVInput,
    EVResult,
    LegProbabilities,
    LineProbabilityInput,
    LineType,
    MarketType,
    OutcomeProbabilities,
    RiskGuards,
    Selection,
    StakeDecision,
    StakeInput,
    StakeLimits,
    devig,
    expected_value,
    fair_odds,
    kelly_full_fraction,
    line_probabilities,
    stake_decision,
)
devig_module = importlib.import_module("backend.core_math.devig")
ev_kelly_module = importlib.import_module("backend.core_math.ev_kelly")

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_MATH_DIR = REPO_ROOT / "backend" / "core_math"

G0 = RiskGuards(
    min_ev_pct=2.0,
    max_sigma_league=15.0,
    critical_data_complete=True,
    current_drawdown_fraction=0.0,
    max_drawdown_fraction=0.15,
    daily_exposure_used_fraction=0.0,
)


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee zero network calls across the entire core_math suite."""

    def _forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Network socket usage is forbidden in core_math tests")

    monkeypatch.setattr(socket, "socket", _forbidden)


def _spread_prob(
    selection: Selection,
    line: float,
    mu: float = 6.0,
    sigma: float = 12.0,
    distribution: DistributionFamily = DistributionFamily.NORMAL,
    df: float | None = None,
) -> OutcomeProbabilities:
    return line_probabilities(
        LineProbabilityInput(
            market=MarketType.SPREAD,
            selection=selection,
            line=line,
            mu=mu,
            sigma=sigma,
            distribution=distribution,
            df=df,
        )
    )


def _total_prob(
    selection: Selection,
    line: float,
    mu: float = 224.0,
    sigma: float = 11.0,
    distribution: DistributionFamily = DistributionFamily.STUDENT_T,
    df: float | None = 6.0,
) -> OutcomeProbabilities:
    return line_probabilities(
        LineProbabilityInput(
            market=MarketType.TOTAL,
            selection=selection,
            line=line,
            mu=mu,
            sigma=sigma,
            distribution=distribution,
            df=df,
        )
    )


def _g_prime(probs: OutcomeProbabilities, odds: float, f: float) -> float:
    b = odds - 1.0
    return (
        probs.p_win * b / (1.0 + f * b)
        + probs.p_half_win * (0.5 * b) / (1.0 + 0.5 * f * b)
        - probs.p_half_loss * 0.5 / (1.0 - 0.5 * f)
        - probs.p_loss / (1.0 - f)
    )


# ---------------------------------------------------------------------------
# Block A — Verifiable numeric cases T01–T12 + T05b (Spec 01 §9)
# ---------------------------------------------------------------------------


def test_t01_devig_symmetric_proportional() -> None:
    res = devig(DevigInput(decimal_odds=(1.90, 1.90), method=DevigMethod.PROPORTIONAL))
    assert res.implied_probabilities == pytest.approx(
        (0.5263157894736842, 0.5263157894736842), abs=1e-9
    )
    assert res.overround == pytest.approx(1.0526315789473684, abs=1e-9)
    assert res.margin_pct == pytest.approx(5.2631578947368, abs=1e-9)
    assert res.fair_probabilities == pytest.approx((0.5, 0.5), abs=1e-9)
    assert res.fair_odds == pytest.approx((2.0, 2.0), abs=1e-9)
    assert res.power_exponent is None


def test_t02_devig_symmetric_power() -> None:
    res = devig(DevigInput(decimal_odds=(1.90, 1.90), method=DevigMethod.POWER))
    assert res.power_exponent == pytest.approx(1.0799142849993960, abs=1e-9)
    assert res.fair_probabilities == pytest.approx((0.5, 0.5), abs=1e-9)
    assert res.fair_odds == pytest.approx((2.0, 2.0), abs=1e-9)


def test_t03_devig_asymmetric_proportional() -> None:
    res = devig(DevigInput(decimal_odds=(1.80, 2.10), method=DevigMethod.PROPORTIONAL))
    assert res.overround == pytest.approx(1.0317460317460317, abs=1e-9)
    assert res.margin_pct == pytest.approx(3.1746031746032, abs=1e-9)
    assert res.fair_probabilities == pytest.approx(
        (0.5384615384615385, 0.4615384615384615), abs=1e-9
    )
    assert res.fair_odds == pytest.approx(
        (1.8571428571428572, 2.1666666666666667), abs=1e-9
    )
    assert res.power_exponent is None


def test_t04_devig_asymmetric_power() -> None:
    res = devig(DevigInput(decimal_odds=(1.80, 2.10), method=DevigMethod.POWER))
    assert res.power_exponent == pytest.approx(1.0474390886100178, abs=1e-9)
    assert res.fair_probabilities == pytest.approx(
        (0.5402783935918494, 0.4597216064081507), abs=1e-9
    )
    assert res.fair_odds == pytest.approx(
        (1.8508976332587620, 2.1752294998990727), abs=1e-9
    )


def test_t05_devig_three_way() -> None:
    prop = devig(
        DevigInput(decimal_odds=(2.50, 3.40, 2.90), method=DevigMethod.PROPORTIONAL)
    )
    assert prop.overround == pytest.approx(1.0389452332657200, abs=1e-9)
    assert prop.fair_probabilities == pytest.approx(
        (0.3850058570870754, 0.2830925419757907, 0.3319016009371339), abs=1e-9
    )
    assert prop.power_exponent is None

    pwr = devig(DevigInput(decimal_odds=(2.50, 3.40, 2.90), method=DevigMethod.POWER))
    assert pwr.power_exponent == pytest.approx(1.0363065509723794, abs=1e-9)
    assert pwr.fair_probabilities == pytest.approx(
        (0.3869119667077087, 0.2813357461554740, 0.3317522871368173), abs=1e-9
    )
    assert pwr.fair_odds == pytest.approx(
        (2.5845672557226607, 3.5544718851594920, 3.0142972295096550), abs=1e-9
    )


@pytest.mark.parametrize(
    ("odds", "expected_p"),
    [
        ((2.00, 2.00), (0.5, 0.5)),
        ((1.50, 3.00), (0.6666666666666666, 0.3333333333333333)),
    ],
)
@pytest.mark.parametrize("method", [DevigMethod.PROPORTIONAL, DevigMethod.POWER])
def test_t05b_devig_zero_margin(
    odds: tuple[float, ...],
    expected_p: tuple[float, ...],
    method: DevigMethod,
) -> None:
    res = devig(DevigInput(decimal_odds=odds, method=method))
    assert res.overround == pytest.approx(1.0, abs=1e-12)
    assert res.margin_pct == 0.0
    assert res.fair_probabilities == pytest.approx(expected_p, abs=1e-9)
    assert res.fair_probabilities == res.implied_probabilities
    assert res.fair_odds == odds
    expected_k = 1.0 if method is DevigMethod.POWER else None
    assert res.power_exponent == expected_k


def test_t06_spread_home_minus_4_5() -> None:
    probs = _spread_prob(Selection.HOME, -4.5)
    assert probs.line_type is LineType.HALF
    assert probs.p_win == pytest.approx(0.5497382248301129, abs=1e-9)
    assert probs.p_loss == pytest.approx(0.4502617751698871, abs=1e-9)
    assert (probs.p_half_win, probs.p_push, probs.p_half_loss) == (0.0, 0.0, 0.0)

    dec = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.95, guards=G0))
    assert dec.ev.fair_odds == pytest.approx(1.8190476027186078, abs=1e-9)
    assert dec.ev.ev == pytest.approx(0.0719895384187201, abs=1e-9)
    assert dec.ev.ev_pct == pytest.approx(7.198953841872013, abs=1e-9)
    assert dec.kelly_full_fraction == pytest.approx(0.0757784614933896, abs=1e-9)
    assert dec.kelly_scaled_fraction == pytest.approx(0.0189446153733474, abs=1e-9)
    assert dec.stake_fraction == pytest.approx(0.0189446153733474, abs=1e-9)
    assert dec.stake_pct == pytest.approx(100.0 * dec.stake_fraction, abs=1e-12)
    assert dec.breakers == ()
    assert dec.capped_by_max_stake is False
    assert dec.capped_by_daily is False


def test_t07_spread_away_plus_4_5() -> None:
    probs = _spread_prob(Selection.AWAY, 4.5)
    assert probs.p_win == pytest.approx(0.4502617751698871, abs=1e-9)
    assert probs.p_loss == pytest.approx(0.5497382248301129, abs=1e-9)

    dec = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.95, guards=G0))
    assert dec.ev.fair_odds == pytest.approx(2.2209302568993174, abs=1e-9)
    assert dec.ev.ev == pytest.approx(-0.1219895384187202, abs=1e-9)
    assert dec.ev.ev_pct == pytest.approx(-12.19895384187202, abs=1e-9)
    assert dec.kelly_full_fraction == 0.0
    assert dec.stake_fraction == 0.0
    assert dec.breakers == (CircuitBreaker.EV_BELOW_MIN,)


def test_t08_spread_home_minus_4_0_integer() -> None:
    probs = _spread_prob(Selection.HOME, -4.0)
    assert probs.line_type is LineType.INTEGER
    assert probs.p_win == pytest.approx(0.5497382248301129, abs=1e-9)
    assert probs.p_push == pytest.approx(0.0327774219904096, abs=1e-9)
    assert probs.p_loss == pytest.approx(0.4174843531794775, abs=1e-9)

    dec = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.95, guards=G0))
    assert dec.ev.fair_odds == pytest.approx(1.7594239118236572, abs=1e-9)
    assert dec.ev.ev == pytest.approx(0.1047669604091297, abs=1e-9)
    assert dec.ev.ev_pct == pytest.approx(10.47669604091297, abs=1e-9)
    assert dec.kelly_full_fraction == pytest.approx(0.1140182347520481, abs=1e-9)
    assert dec.kelly_scaled_fraction == pytest.approx(0.0285045586880120, abs=1e-9)
    assert dec.stake_fraction == pytest.approx(0.02, abs=1e-12)
    assert dec.capped_by_max_stake is True
    assert dec.capped_by_daily is False


def test_t09_spread_home_minus_4_25_quarter() -> None:
    probs = _spread_prob(Selection.HOME, -4.25)
    assert probs.line_type is LineType.QUARTER
    assert probs.p_win == pytest.approx(0.5497382248301129, abs=1e-9)
    assert probs.p_half_win == 0.0
    assert probs.p_push == 0.0
    assert probs.p_half_loss == pytest.approx(0.0327774219904096, abs=1e-9)
    assert probs.p_loss == pytest.approx(0.4174843531794775, abs=1e-9)

    leg_lo, leg_hi = probs.legs
    assert (leg_lo.line, leg_lo.stake_weight) == (-4.5, 0.5)
    assert leg_lo.p_win == pytest.approx(0.5497382248301129, abs=1e-9)
    assert leg_lo.p_push == 0.0
    assert leg_lo.p_loss == pytest.approx(0.4502617751698871, abs=1e-9)

    assert (leg_hi.line, leg_hi.stake_weight) == (-4.0, 0.5)
    assert leg_hi.p_win == pytest.approx(0.5497382248301129, abs=1e-9)
    assert leg_hi.p_push == pytest.approx(0.0327774219904096, abs=1e-9)
    assert leg_hi.p_loss == pytest.approx(0.4174843531794775, abs=1e-9)

    dec = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.95, guards=G0))
    assert dec.ev.fair_odds == pytest.approx(1.7892357572711326, abs=1e-9)
    assert dec.ev.ev == pytest.approx(0.0883782494139249, abs=1e-9)
    assert dec.ev.ev_pct == pytest.approx(8.83782494139249, abs=1e-9)
    assert dec.kelly_full_fraction == pytest.approx(0.0955394841769924, abs=1e-9)
    assert dec.kelly_scaled_fraction == pytest.approx(0.0238848710442481, abs=1e-9)
    assert dec.stake_fraction == pytest.approx(0.02, abs=1e-12)
    assert dec.capped_by_max_stake is True


def test_t10_spread_home_minus_4_75_quarter() -> None:
    probs = _spread_prob(Selection.HOME, -4.75)
    assert probs.line_type is LineType.QUARTER
    assert probs.p_win == pytest.approx(0.5166177864903634, abs=1e-9)
    assert probs.p_half_win == pytest.approx(0.0331204383397495, abs=1e-9)
    assert probs.p_push == 0.0
    assert probs.p_half_loss == 0.0
    assert probs.p_loss == pytest.approx(0.4502617751698871, abs=1e-9)

    leg_lo, leg_hi = probs.legs
    assert (leg_lo.line, leg_lo.stake_weight) == (-5.0, 0.5)
    assert leg_lo.p_win == pytest.approx(0.5166177864903634, abs=1e-9)
    assert leg_lo.p_push == pytest.approx(0.0331204383397495, abs=1e-9)
    assert leg_lo.p_loss == pytest.approx(0.4502617751698871, abs=1e-9)

    assert (leg_hi.line, leg_hi.stake_weight) == (-4.5, 0.5)
    assert leg_hi.p_win == pytest.approx(0.5497382248301129, abs=1e-9)
    assert leg_hi.p_push == 0.0
    assert leg_hi.p_loss == pytest.approx(0.4502617751698871, abs=1e-9)

    dec = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.95, guards=G0))
    assert dec.ev.fair_odds == pytest.approx(1.8444867762546293, abs=1e-9)
    assert dec.ev.ev == pytest.approx(0.0562573302073391, abs=1e-9)
    assert dec.ev.ev_pct == pytest.approx(5.62573302073391, abs=1e-9)
    assert dec.kelly_full_fraction == pytest.approx(0.0606584090765791, abs=1e-9)
    assert dec.kelly_scaled_fraction == pytest.approx(0.0151646022691448, abs=1e-9)
    assert dec.stake_fraction == pytest.approx(0.0151646022691448, abs=1e-9)
    assert dec.capped_by_max_stake is False
    assert dec.capped_by_daily is False


def test_t11a_total_over_220_5_student_t() -> None:
    probs = _total_prob(Selection.OVER, 220.5)
    assert probs.p_win == pytest.approx(0.6194347635032919, abs=1e-9)
    assert probs.p_loss == pytest.approx(0.3805652364967082, abs=1e-9)

    dec = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.91, guards=G0))
    assert dec.ev.fair_odds == pytest.approx(1.6143750059237445, abs=1e-9)
    assert dec.ev.ev == pytest.approx(0.1831203982912874, abs=1e-9)
    assert dec.kelly_full_fraction == pytest.approx(0.2012312069135026, abs=1e-9)
    assert dec.stake_fraction == pytest.approx(0.02, abs=1e-12)
    assert dec.capped_by_max_stake is True


def test_t11b_total_over_220_0_student_t() -> None:
    probs = _total_prob(Selection.OVER, 220.0)
    assert probs.p_win == pytest.approx(0.6194347635032919, abs=1e-9)
    assert probs.p_push == pytest.approx(0.0322277441985251, abs=1e-9)
    assert probs.p_loss == pytest.approx(0.3483374922981830, abs=1e-9)

    dec = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.91, guards=G0))
    assert dec.ev.fair_odds == pytest.approx(1.5623473411923414, abs=1e-9)
    assert dec.ev.ev == pytest.approx(0.2153481424898125, abs=1e-9)
    assert dec.kelly_full_fraction == pytest.approx(0.2445268595061999, abs=1e-9)
    assert dec.stake_fraction == pytest.approx(0.02, abs=1e-12)


def test_t11c_total_over_220_25_student_t() -> None:
    probs = _total_prob(Selection.OVER, 220.25)
    assert probs.p_win == pytest.approx(0.6194347635032919, abs=1e-9)
    assert probs.p_half_loss == pytest.approx(0.0322277441985251, abs=1e-9)
    assert probs.p_loss == pytest.approx(0.3483374922981830, abs=1e-9)

    leg_lo, leg_hi = probs.legs
    assert (leg_lo.line, leg_lo.stake_weight) == (220.0, 0.5)
    assert leg_lo.p_win == pytest.approx(0.6194347635032919, abs=1e-9)
    assert leg_lo.p_push == pytest.approx(0.0322277441985251, abs=1e-9)
    assert leg_lo.p_loss == pytest.approx(0.3483374922981830, abs=1e-9)

    assert (leg_hi.line, leg_hi.stake_weight) == (220.5, 0.5)
    assert leg_hi.p_win == pytest.approx(0.6194347635032919, abs=1e-9)
    assert leg_hi.p_push == 0.0
    assert leg_hi.p_loss == pytest.approx(0.3805652364967082, abs=1e-9)

    dec = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.91, guards=G0))
    assert dec.ev.fair_odds == pytest.approx(1.5883611735580430, abs=1e-9)
    assert dec.ev.ev == pytest.approx(0.1992342703905499, abs=1e-9)
    assert dec.kelly_full_fraction == pytest.approx(0.2252773788304420, abs=1e-9)
    assert dec.stake_fraction == pytest.approx(0.02, abs=1e-12)


def test_t11d_total_under_220_25_student_t() -> None:
    probs = _total_prob(Selection.UNDER, 220.25)
    assert probs.p_win == pytest.approx(0.3483374922981830, abs=1e-9)
    assert probs.p_half_win == pytest.approx(0.0322277441985251, abs=1e-9)
    assert probs.p_loss == pytest.approx(0.6194347635032919, abs=1e-9)

    leg_lo, leg_hi = probs.legs
    assert (leg_lo.line, leg_lo.stake_weight) == (220.0, 0.5)
    assert leg_lo.p_win == pytest.approx(0.3483374922981830, abs=1e-9)
    assert leg_lo.p_push == pytest.approx(0.0322277441985251, abs=1e-9)
    assert leg_lo.p_loss == pytest.approx(0.6194347635032919, abs=1e-9)

    assert (leg_hi.line, leg_hi.stake_weight) == (220.5, 0.5)
    assert leg_hi.p_win == pytest.approx(0.3805652364967082, abs=1e-9)
    assert leg_hi.p_push == 0.0
    assert leg_hi.p_loss == pytest.approx(0.6194347635032919, abs=1e-9)

    dec = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.91, guards=G0))
    assert dec.ev.fair_odds == pytest.approx(2.6996362862501977, abs=1e-9)
    assert dec.ev.ev == pytest.approx(-0.2877840219016165, abs=1e-9)
    assert dec.kelly_full_fraction == 0.0
    assert dec.stake_fraction == 0.0
    assert dec.breakers == (CircuitBreaker.EV_BELOW_MIN,)


def test_t12_stake_caps_and_circuit_breakers() -> None:
    probs = _spread_prob(Selection.HOME, -4.5)

    # T12a
    a = stake_decision(StakeInput(probabilities=probs, decimal_odds=2.10, guards=G0))
    assert a.ev.ev_pct == pytest.approx(15.445027214323714, abs=1e-9)
    assert a.kelly_full_fraction == pytest.approx(0.1404093383120338, abs=1e-9)
    assert a.kelly_scaled_fraction == pytest.approx(0.0351023345780084, abs=1e-9)
    assert a.stake_fraction == pytest.approx(0.02, abs=1e-12)
    assert a.breakers == ()
    assert (a.capped_by_max_stake, a.capped_by_daily) == (True, False)

    # T12b
    b = stake_decision(
        StakeInput(
            probabilities=probs,
            decimal_odds=2.10,
            guards=G0.model_copy(update={"daily_exposure_used_fraction": 0.05}),
        )
    )
    assert b.ev.ev_pct == pytest.approx(15.445027214323714, abs=1e-9)
    assert b.kelly_full_fraction == pytest.approx(0.1404093383120338, abs=1e-9)
    assert b.kelly_scaled_fraction == pytest.approx(0.0351023345780084, abs=1e-9)
    assert b.stake_fraction == pytest.approx(0.01, abs=1e-12)
    assert b.breakers == ()
    assert (b.capped_by_max_stake, b.capped_by_daily) == (True, True)

    # T12c
    c = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.85, guards=G0))
    assert c.ev.ev_pct == pytest.approx(1.7015715935708942, abs=1e-9)
    assert c.kelly_full_fraction == pytest.approx(0.0200184893361282, abs=1e-9)
    assert c.kelly_scaled_fraction == pytest.approx(0.0050046223340320, abs=1e-9)
    assert c.stake_fraction == 0.0
    assert c.breakers == (CircuitBreaker.EV_BELOW_MIN,)
    assert (c.capped_by_max_stake, c.capped_by_daily) == (False, False)

    # T12d
    d = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.70, guards=G0))
    assert d.ev.ev_pct == pytest.approx(-6.544501778880807, abs=1e-9)
    assert d.kelly_full_fraction == 0.0
    assert d.kelly_scaled_fraction == 0.0
    assert d.stake_fraction == 0.0
    assert d.breakers == (CircuitBreaker.EV_BELOW_MIN,)
    assert (d.capped_by_max_stake, d.capped_by_daily) == (False, False)

    # T12e
    e = stake_decision(
        StakeInput(
            probabilities=probs,
            decimal_odds=1.95,
            guards=G0.model_copy(
                update={
                    "max_sigma_league": 10.0,
                    "critical_data_complete": False,
                    "current_drawdown_fraction": 0.20,
                    "daily_exposure_used_fraction": 0.06,
                }
            ),
        )
    )
    assert e.ev.ev_pct == pytest.approx(7.198953841872013, abs=1e-9)
    assert e.kelly_full_fraction == pytest.approx(0.0757784614933896, abs=1e-9)
    assert e.kelly_scaled_fraction == pytest.approx(0.0189446153733474, abs=1e-9)
    assert e.stake_fraction == 0.0
    assert e.breakers == (
        CircuitBreaker.MISSING_CRITICAL_DATA,
        CircuitBreaker.SIGMA_ABOVE_MAX,
        CircuitBreaker.DRAWDOWN_LIMIT,
        CircuitBreaker.DAILY_EXPOSURE_EXHAUSTED,
    )
    assert (e.capped_by_max_stake, e.capped_by_daily) == (False, False)


# ---------------------------------------------------------------------------
# Block B — Mandatory edge cases E01–E27 (Spec 01 §8)
# ---------------------------------------------------------------------------


def test_edge_cases_e01_to_e07_devig_and_odds() -> None:
    probs = _spread_prob(Selection.HOME, -4.5)

    # E01: odds == 1.0
    with pytest.raises(ValidationError):
        DevigInput(decimal_odds=(1.0, 2.0), method=DevigMethod.PROPORTIONAL)

    # E02: odds < 1.0
    with pytest.raises(ValidationError):
        EVInput(probabilities=probs, decimal_odds=0.95)

    # E03: NaN / +/-Inf odds
    with pytest.raises(ValidationError):
        DevigInput(decimal_odds=(float("nan"), 1.9), method=DevigMethod.PROPORTIONAL)
    with pytest.raises(ValidationError):
        EVInput(probabilities=probs, decimal_odds=float("inf"))
    with pytest.raises(ValidationError):
        EVInput(probabilities=probs, decimal_odds=float("-inf"))

    # E04: odds > 1000
    with pytest.raises(ValidationError):
        EVInput(probabilities=probs, decimal_odds=1000.5)

    # E05: fewer than 2 odds
    with pytest.raises(ValidationError):
        DevigInput(decimal_odds=(1.9,), method=DevigMethod.PROPORTIONAL)

    # E06: overround < 1.0 - 1e-12 (arbitrage)
    with pytest.raises(ValidationError):
        DevigInput(decimal_odds=(2.10, 2.10), method=DevigMethod.PROPORTIONAL)
    with pytest.raises(ValidationError):
        DevigInput(decimal_odds=(2.0, 2.0000001), method=DevigMethod.POWER)

    # E07: overround == 1.0 (no margin) accepted under adjusted D5
    for odds in ((2.0, 2.0), (3.0, 3.0, 3.0)):
        for method in (DevigMethod.PROPORTIONAL, DevigMethod.POWER):
            res = devig(DevigInput(decimal_odds=odds, method=method))
            assert res.margin_pct == 0.0
            assert res.fair_probabilities == res.implied_probabilities
            assert res.fair_odds == odds
            assert res.power_exponent == (1.0 if method is DevigMethod.POWER else None)


def test_edge_cases_e08_to_e15_line_inputs() -> None:
    # E08: sigma <= 0
    for bad_sigma in (0.0, -3.0):
        with pytest.raises(ValidationError):
            _spread_prob(Selection.HOME, -4.5, sigma=bad_sigma)

    # E09: sigma NaN / Inf / > 50
    for bad_sigma in (float("nan"), float("inf"), 50.5):
        with pytest.raises(ValidationError):
            _spread_prob(Selection.HOME, -4.5, sigma=bad_sigma)

    # E10: mu or line NaN / Inf
    with pytest.raises(ValidationError):
        _spread_prob(Selection.HOME, -4.5, mu=float("nan"))
    with pytest.raises(ValidationError):
        _spread_prob(Selection.HOME, float("inf"))

    # E11: line not multiple of 0.25
    with pytest.raises(ValidationError):
        _spread_prob(Selection.HOME, -4.1)

    # E12: incompatible market / selection
    with pytest.raises(ValidationError):
        LineProbabilityInput(
            market=MarketType.SPREAD,
            selection=Selection.OVER,
            line=-4.5,
            mu=6.0,
            sigma=12.0,
            distribution=DistributionFamily.NORMAL,
        )
    with pytest.raises(ValidationError):
        LineProbabilityInput(
            market=MarketType.TOTAL,
            selection=Selection.HOME,
            line=220.5,
            mu=224.0,
            sigma=11.0,
            distribution=DistributionFamily.NORMAL,
        )

    # E13: invalid df
    with pytest.raises(ValidationError):
        _spread_prob(Selection.HOME, -4.5, distribution=DistributionFamily.STUDENT_T)
    with pytest.raises(ValidationError):
        _spread_prob(
            Selection.HOME, -4.5, distribution=DistributionFamily.STUDENT_T, df=2.0
        )
    with pytest.raises(ValidationError):
        _spread_prob(
            Selection.HOME, -4.5, distribution=DistributionFamily.NORMAL, df=6.0
        )

    # E14: out-of-range Total or Spread
    with pytest.raises(ValidationError):
        _total_prob(Selection.OVER, 0.0, distribution=DistributionFamily.NORMAL, df=None)
    with pytest.raises(ValidationError):
        _total_prob(
            Selection.OVER, 220.5, mu=400.0, distribution=DistributionFamily.NORMAL, df=None
        )
    with pytest.raises(ValidationError):
        _spread_prob(Selection.HOME, 65.0)
    with pytest.raises(ValidationError):
        _spread_prob(Selection.HOME, -4.5, mu=65.0)

    # E15: bool as float rejected in strict mode
    with pytest.raises(ValidationError):
        LineProbabilityInput(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.5,
            mu=6.0,
            sigma=True,  # type: ignore[arg-type]
            distribution=DistributionFamily.NORMAL,
        )


def test_edge_cases_e16_to_e27_ev_and_stake() -> None:
    # E16: degenerate probability
    degen = _spread_prob(Selection.HOME, -4.5, mu=-60.0, sigma=0.5)
    with pytest.raises(DegenerateProbabilityError):
        fair_odds(degen)
    with pytest.raises(DegenerateProbabilityError):
        expected_value(EVInput(probabilities=degen, decimal_odds=2.0))
    with pytest.raises(DegenerateProbabilityError):
        stake_decision(StakeInput(probabilities=degen, decimal_odds=2.0, guards=G0))

    # E17: manual OutcomeProbabilities whose sum != 1
    bad_leg = LegProbabilities(
        line=-4.5, stake_weight=1.0, p_win=0.5, p_push=0.0, p_loss=0.5
    )
    with pytest.raises(ValidationError):
        OutcomeProbabilities(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.5,
            line_type=LineType.HALF,
            distribution=DistributionFamily.NORMAL,
            mu=6.0,
            sigma=12.0,
            df=None,
            p_win=0.4,
            p_half_win=0.0,
            p_push=0.0,
            p_half_loss=0.0,
            p_loss=0.5,
            legs=(bad_leg,),
        )

    probs = _spread_prob(Selection.HOME, -4.5)

    # E18: EV < 0
    neg = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.70, guards=G0))
    assert neg.stake_fraction == 0.0
    assert neg.kelly_full_fraction == 0.0
    assert neg.breakers == (CircuitBreaker.EV_BELOW_MIN,)

    # E19: EV == 0 (odds == fair_odds)
    fo = fair_odds(probs)
    zero = stake_decision(StakeInput(probabilities=probs, decimal_odds=fo, guards=G0))
    assert zero.stake_fraction == 0.0
    assert zero.kelly_full_fraction <= 1e-12
    assert zero.breakers == (CircuitBreaker.EV_BELOW_MIN,)

    # E20: 0 < EV < min_ev_pct
    low = stake_decision(StakeInput(probabilities=probs, decimal_odds=1.85, guards=G0))
    assert low.stake_fraction == 0.0
    assert low.kelly_full_fraction > 0.0
    assert low.breakers == (CircuitBreaker.EV_BELOW_MIN,)

    # E21: sigma > max_sigma_league
    hi_sigma = stake_decision(
        StakeInput(
            probabilities=probs,
            decimal_odds=1.95,
            guards=G0.model_copy(update={"max_sigma_league": 10.0}),
        )
    )
    assert hi_sigma.stake_fraction == 0.0
    assert hi_sigma.breakers == (CircuitBreaker.SIGMA_ABOVE_MAX,)

    # E22: missing critical data
    miss = stake_decision(
        StakeInput(
            probabilities=probs,
            decimal_odds=1.95,
            guards=G0.model_copy(update={"critical_data_complete": False}),
        )
    )
    assert miss.stake_fraction == 0.0
    assert miss.breakers == (CircuitBreaker.MISSING_CRITICAL_DATA,)

    # E23: drawdown at exact limit (>=)
    dd = stake_decision(
        StakeInput(
            probabilities=probs,
            decimal_odds=1.95,
            guards=G0.model_copy(update={"current_drawdown_fraction": 0.15}),
        )
    )
    assert dd.stake_fraction == 0.0
    assert dd.breakers == (CircuitBreaker.DRAWDOWN_LIMIT,)

    # E24: daily exposure exhausted
    ex = stake_decision(
        StakeInput(
            probabilities=probs,
            decimal_odds=1.95,
            guards=G0.model_copy(update={"daily_exposure_used_fraction": 0.06}),
        )
    )
    assert ex.stake_fraction == 0.0
    assert ex.breakers == (CircuitBreaker.DAILY_EXPOSURE_EXHAUSTED,)

    # E25: constitutional limits exceeded
    with pytest.raises(ValidationError):
        StakeLimits(kelly_fraction=0.5)
    with pytest.raises(ValidationError):
        StakeLimits(max_stake_fraction=0.03)
    with pytest.raises(ValidationError):
        StakeLimits(max_daily_exposure_fraction=0.07)

    # E26: min_ev_pct <= 0
    with pytest.raises(ValidationError):
        RiskGuards(
            min_ev_pct=0.0,
            max_sigma_league=15.0,
            critical_data_complete=True,
            current_drawdown_fraction=0.0,
            max_drawdown_fraction=0.15,
            daily_exposure_used_fraction=0.0,
        )

    # E27: max_stake_fraction > max_daily_exposure_fraction
    with pytest.raises(ValidationError):
        StakeLimits(max_stake_fraction=0.02, max_daily_exposure_fraction=0.01)


# ---------------------------------------------------------------------------
# Block C — Mandatory invariants §10.1–§10.10
# ---------------------------------------------------------------------------


def test_invariant_01_sum_to_one_and_structural_zeros() -> None:
    spread_lines = [-10.75 + 0.25 * i for i in range(87)]
    for dist, df in (
        (DistributionFamily.NORMAL, None),
        (DistributionFamily.STUDENT_T, 6.0),
    ):
        for mu in (-20.0, -6.0, 0.0, 6.0, 20.0):
            for sigma in (4.0, 12.0, 25.0):
                for line in spread_lines:
                    for sel in (Selection.HOME, Selection.AWAY):
                        out = _spread_prob(sel, line, mu, sigma, dist, df)
                        total = math.fsum(
                            (
                                out.p_win,
                                out.p_half_win,
                                out.p_push,
                                out.p_half_loss,
                                out.p_loss,
                            )
                        )
                        assert abs(total - 1.0) < 1e-9
                        for leg in out.legs:
                            assert abs(leg.p_win + leg.p_push + leg.p_loss - 1.0) < 1e-9

    total_lines = [140.0 + 0.25 * i for i in range(361)]
    for dist, df in (
        (DistributionFamily.NORMAL, None),
        (DistributionFamily.STUDENT_T, 6.0),
    ):
        for mu in (150.0, 224.0):
            for sigma in (8.0, 15.0):
                for line in total_lines:
                    for sel in (Selection.OVER, Selection.UNDER):
                        out = _total_prob(sel, line, mu, sigma, dist, df)
                        total = math.fsum(
                            (
                                out.p_win,
                                out.p_half_win,
                                out.p_push,
                                out.p_half_loss,
                                out.p_loss,
                            )
                        )
                        assert abs(total - 1.0) < 1e-9


def test_invariant_02_spread_symmetry() -> None:
    for dist, df in (
        (DistributionFamily.NORMAL, None),
        (DistributionFamily.STUDENT_T, 6.0),
    ):
        for line in (-7.75, -7.5, -7.25, -7.0, 0.0, 3.25, 3.5, 3.75, 4.0):
            home = _spread_prob(Selection.HOME, line, 6.0, 12.0, dist, df)
            away = _spread_prob(Selection.AWAY, -line, 6.0, 12.0, dist, df)
            assert home.p_win == pytest.approx(away.p_loss, abs=1e-12)
            assert home.p_loss == pytest.approx(away.p_win, abs=1e-12)
            assert home.p_push == pytest.approx(away.p_push, abs=1e-12)
            assert home.p_half_loss == pytest.approx(away.p_half_win, abs=1e-12)
            assert home.p_half_win == pytest.approx(away.p_half_loss, abs=1e-12)


def test_invariant_03_total_complementarity() -> None:
    for dist, df in (
        (DistributionFamily.NORMAL, None),
        (DistributionFamily.STUDENT_T, 6.0),
    ):
        for line in (215.0, 215.5, 220.0, 220.5, 224.0, 224.5):
            over = _total_prob(Selection.OVER, line, 224.0, 11.0, dist, df)
            under = _total_prob(Selection.UNDER, line, 224.0, 11.0, dist, df)
            assert over.p_win == pytest.approx(under.p_loss, abs=1e-12)
            assert over.p_loss == pytest.approx(under.p_win, abs=1e-12)
            assert over.p_push == pytest.approx(under.p_push, abs=1e-12)


def test_invariant_04_monotonicity() -> None:
    half_lines = [-10.5 + float(i) for i in range(21)]
    prev = _spread_prob(Selection.HOME, half_lines[0]).p_win
    for line in half_lines[1:]:
        curr = _spread_prob(Selection.HOME, line).p_win
        assert prev <= curr
        prev = curr


def test_invariant_05_quarter_linearity() -> None:
    cases = [
        (MarketType.SPREAD, Selection.HOME, -4.25, 6.0, 12.0, DistributionFamily.NORMAL, None, 1.95),
        (MarketType.SPREAD, Selection.HOME, -4.75, 6.0, 12.0, DistributionFamily.NORMAL, None, 1.95),
        (MarketType.TOTAL, Selection.OVER, 220.25, 224.0, 11.0, DistributionFamily.STUDENT_T, 6.0, 1.91),
        (MarketType.TOTAL, Selection.UNDER, 220.25, 224.0, 11.0, DistributionFamily.STUDENT_T, 6.0, 1.91),
    ]
    for market, sel, line, mu, sigma, dist, df, odds in cases:
        q = line_probabilities(
            LineProbabilityInput(
                market=market, selection=sel, line=line, mu=mu, sigma=sigma, distribution=dist, df=df
            )
        )
        p1 = line_probabilities(
            LineProbabilityInput(
                market=market, selection=sel, line=line - 0.25, mu=mu, sigma=sigma, distribution=dist, df=df
            )
        )
        p2 = line_probabilities(
            LineProbabilityInput(
                market=market, selection=sel, line=line + 0.25, mu=mu, sigma=sigma, distribution=dist, df=df
            )
        )
        ev_q = expected_value(EVInput(probabilities=q, decimal_odds=odds)).ev
        ev_1 = expected_value(EVInput(probabilities=p1, decimal_odds=odds)).ev
        ev_2 = expected_value(EVInput(probabilities=p2, decimal_odds=odds)).ev
        assert ev_q == pytest.approx(0.5 * ev_1 + 0.5 * ev_2, abs=1e-12)


def test_invariant_06_ev_identity() -> None:
    for probs, odds in (
        (_spread_prob(Selection.HOME, -4.5), 1.95),
        (_spread_prob(Selection.HOME, -4.0), 1.95),
        (_spread_prob(Selection.HOME, -4.25), 1.95),
        (_spread_prob(Selection.HOME, -4.75), 1.95),
        (_total_prob(Selection.OVER, 220.25), 1.91),
    ):
        ev_res = expected_value(EVInput(probabilities=probs, decimal_odds=odds))
        w = probs.p_win + 0.5 * probs.p_half_win
        assert ev_res.ev == pytest.approx(w * (odds - ev_res.fair_odds), abs=1e-12)
        ev_at_fair = expected_value(
            EVInput(probabilities=probs, decimal_odds=ev_res.fair_odds)
        ).ev
        assert ev_at_fair == pytest.approx(0.0, abs=1e-12)


def test_invariant_07_quarter_kelly_optimum() -> None:
    for probs, odds in (
        (_spread_prob(Selection.HOME, -4.25), 1.95),
        (_spread_prob(Selection.HOME, -4.75), 1.95),
        (_total_prob(Selection.OVER, 220.25), 1.91),
    ):
        f_star = kelly_full_fraction(EVInput(probabilities=probs, decimal_odds=odds))
        assert abs(_g_prime(probs, odds, f_star)) < 1e-9


def test_invariant_08_devig_with_and_without_margin() -> None:
    margin_markets: list[tuple[float, ...]] = [
        (1.5, 2.6),
        (1.01, 30.0),
        (1.95, 1.95),
        (2.5, 3.4, 2.9),
        (1.25, 4.0),
    ]
    for odds in margin_markets:
        for method in (DevigMethod.PROPORTIONAL, DevigMethod.POWER):
            res = devig(DevigInput(decimal_odds=odds, method=method))
            assert abs(math.fsum(res.fair_probabilities) - 1.0) <= 1e-12
            for fo, raw in zip(res.fair_odds, odds, strict=True):
                assert fo > raw
            if method is DevigMethod.POWER:
                assert res.power_exponent is not None and res.power_exponent > 1.0
            else:
                assert res.power_exponent is None

    zero_margin_markets: list[tuple[float, ...]] = [
        (2.0, 2.0),
        (1.5, 3.0),
        (3.0, 3.0, 3.0),
    ]
    for odds in zero_margin_markets:
        for method in (DevigMethod.PROPORTIONAL, DevigMethod.POWER):
            res = devig(DevigInput(decimal_odds=odds, method=method))
            assert res.fair_probabilities == res.implied_probabilities
            assert res.fair_odds == odds
            assert res.margin_pct == 0.0
            assert res.power_exponent == (1.0 if method is DevigMethod.POWER else None)


def test_invariant_09_immutability() -> None:
    di = DevigInput(decimal_odds=(1.90, 1.90), method=DevigMethod.PROPORTIONAL)
    dr = devig(di)
    lpi = LineProbabilityInput(
        market=MarketType.SPREAD,
        selection=Selection.HOME,
        line=-4.5,
        mu=6.0,
        sigma=12.0,
        distribution=DistributionFamily.NORMAL,
    )
    op = line_probabilities(lpi)
    lp = op.legs[0]
    evi = EVInput(probabilities=op, decimal_odds=1.95)
    evr = expected_value(evi)
    sl = StakeLimits()
    si = StakeInput(probabilities=op, decimal_odds=1.95, guards=G0, limits=sl)
    sd = stake_decision(si)

    mutations: list[tuple[Any, str, Any]] = [
        (di, "method", DevigMethod.POWER),
        (dr, "margin_pct", 1.0),
        (lpi, "mu", 10.0),
        (lp, "p_win", 0.9),
        (op, "p_win", 0.9),
        (evi, "decimal_odds", 2.0),
        (evr, "ev", 0.5),
        (sl, "kelly_fraction", 0.1),
        (G0, "min_ev_pct", 5.0),
        (si, "decimal_odds", 2.0),
        (sd, "stake_fraction", 0.01),
    ]
    for model, field_name, new_value in mutations:
        with pytest.raises(ValidationError):
            setattr(model, field_name, new_value)


def test_invariant_10_static_hygiene() -> None:
    forbidden_modules = {
        "requests",
        "httpx",
        "aiohttp",
        "urllib",
        "socket",
        "sqlite3",
        "sqlalchemy",
        "os",
        "dotenv",
        "datetime",
    }
    forbidden_tokens = ("TODO", "FIXME", "NotImplementedError", "except:")

    py_files = sorted(CORE_MATH_DIR.rglob("*.py"))
    assert py_files, "Expected Python modules in backend/core_math/"

    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden_modules, f"{py_file}: forbidden import {root}"
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                root = node.module.split(".")[0]
                assert root not in forbidden_modules, f"{py_file}: forbidden import {root}"

        for token in forbidden_tokens:
            assert token not in source, f"{py_file}: forbidden token {token!r}"

        for lineno, line in enumerate(source.splitlines(), start=1):
            assert re.fullmatch(r"\s*pass\s*", line) is None, (
                f"{py_file}:{lineno}: standalone pass statement is forbidden"
            )


# ---------------------------------------------------------------------------
# Block D — Defensive branches & output contract validators (>=95% branch cov)
# ---------------------------------------------------------------------------


def test_devig_convergence_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    # Bracket fails to find negative residual within 60 doublings
    monkeypatch.setattr(devig_module.math, "fsum", lambda seq: 2.0)
    with pytest.raises(ConvergenceError, match="bracket"):
        devig_module._solve_power_exponent((0.55, 0.55))

    # brentq raises RuntimeError
    monkeypatch.undo()

    def _boom(*args: object, **kwargs: object) -> float:
        raise RuntimeError("solver did not converge")

    monkeypatch.setattr(devig_module, "brentq", _boom)
    with pytest.raises(ConvergenceError, match="root finder"):
        devig(DevigInput(decimal_odds=(1.90, 1.90), method=DevigMethod.POWER))


def test_kelly_saturation_and_convergence_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Extreme quarter line where G'(1 - 1e-12) > 0 -> saturates at 1 - 1e-12
    leg_lo = LegProbabilities(
        line=-4.5, stake_weight=0.5, p_win=1.0, p_push=0.0, p_loss=0.0
    )
    leg_hi = LegProbabilities(
        line=-4.0, stake_weight=0.5, p_win=1.0 - 1e-8, p_push=1e-8, p_loss=0.0
    )
    sat_probs = OutcomeProbabilities(
        market=MarketType.SPREAD,
        selection=Selection.HOME,
        line=-4.25,
        line_type=LineType.QUARTER,
        distribution=DistributionFamily.NORMAL,
        mu=6.0,
        sigma=12.0,
        df=None,
        p_win=1.0 - 1e-8,
        p_half_win=0.0,
        p_push=0.0,
        p_half_loss=1e-8,
        p_loss=0.0,
        legs=(leg_lo, leg_hi),
    )
    # Wait: effective loss is 0.5e-8 > 1e-12, with high odds 500.0 G'(1 - 1e-12) > 0
    f_sat = kelly_full_fraction(EVInput(probabilities=sat_probs, decimal_odds=500.0))
    assert f_sat == pytest.approx(1.0 - 1e-12, abs=1e-15)

    # brentq failure raises ConvergenceError on quarter Kelly
    q_probs = _spread_prob(Selection.HOME, -4.25)

    def _boom(*args: object, **kwargs: object) -> float:
        raise ValueError("bracket invalid")

    monkeypatch.setattr(ev_kelly_module, "brentq", _boom)
    with pytest.raises(ConvergenceError, match="Kelly root finder"):
        kelly_full_fraction(EVInput(probabilities=q_probs, decimal_odds=1.95))


def test_output_contract_validators() -> None:
    # DevigResult validator branches
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.PROPORTIONAL,
            decimal_odds=(1.90, 1.90),
            implied_probabilities=(0.5,),
            overround=1.0526315789473684,
            margin_pct=5.2631578947368,
            fair_probabilities=(0.5, 0.5),
            fair_odds=(2.0, 2.0),
            power_exponent=None,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.PROPORTIONAL,
            decimal_odds=(1.90, 1.90),
            implied_probabilities=(0.5263157894736842, 0.5263157894736842),
            overround=1.0526315789473684,
            margin_pct=5.2631578947368,
            fair_probabilities=(0.4, 0.4),
            fair_odds=(2.5, 2.5),
            power_exponent=None,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.PROPORTIONAL,
            decimal_odds=(1.90, 1.90),
            implied_probabilities=(0.5263157894736842, 0.5263157894736842),
            overround=1.0526315789473684,
            margin_pct=5.2631578947368,
            fair_probabilities=(1.0, 0.0),
            fair_odds=(1.0, 100.0),
            power_exponent=None,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.PROPORTIONAL,
            decimal_odds=(1.90, 1.90),
            implied_probabilities=(0.5263157894736842, 0.5263157894736842),
            overround=1.0526315789473684,
            margin_pct=5.2631578947368,
            fair_probabilities=(0.5, 0.5),
            fair_odds=(2.1, 2.0),
            power_exponent=None,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.PROPORTIONAL,
            decimal_odds=(2.0, 2.0),
            implied_probabilities=(0.5, 0.5),
            overround=1.0,
            margin_pct=0.1,
            fair_probabilities=(0.5, 0.5),
            fair_odds=(2.0, 2.0),
            power_exponent=None,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.POWER,
            decimal_odds=(2.0, 2.0),
            implied_probabilities=(0.5, 0.5),
            overround=1.0,
            margin_pct=0.0,
            fair_probabilities=(0.5, 0.5),
            fair_odds=(2.0, 2.0),
            power_exponent=1.1,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.PROPORTIONAL,
            decimal_odds=(2.0, 2.0),
            implied_probabilities=(0.5, 0.5),
            overround=1.0,
            margin_pct=0.0,
            fair_probabilities=(0.5, 0.5),
            fair_odds=(2.0, 2.0),
            power_exponent=1.0,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.PROPORTIONAL,
            decimal_odds=(2.0, 2.0),
            implied_probabilities=(0.5, 0.5),
            overround=1.0,
            margin_pct=0.0,
            fair_probabilities=(0.4, 0.6),
            fair_odds=(2.5, 1.0 / 0.6),
            power_exponent=None,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.PROPORTIONAL,
            decimal_odds=(1.90, 1.90),
            implied_probabilities=(0.5263157894736842, 0.5263157894736842),
            overround=1.0526315789473684,
            margin_pct=0.0,
            fair_probabilities=(0.5, 0.5),
            fair_odds=(2.0, 2.0),
            power_exponent=None,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.POWER,
            decimal_odds=(1.90, 1.90),
            implied_probabilities=(0.5263157894736842, 0.5263157894736842),
            overround=1.0526315789473684,
            margin_pct=5.2631578947368,
            fair_probabilities=(0.5, 0.5),
            fair_odds=(2.0, 2.0),
            power_exponent=1.0,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.PROPORTIONAL,
            decimal_odds=(1.90, 1.90),
            implied_probabilities=(0.5263157894736842, 0.5263157894736842),
            overround=1.0526315789473684,
            margin_pct=5.2631578947368,
            fair_probabilities=(0.5, 0.5),
            fair_odds=(2.0, 2.0),
            power_exponent=1.08,
        )
    with pytest.raises(ValidationError):
        DevigResult(
            method=DevigMethod.PROPORTIONAL,
            decimal_odds=(2.0, 1.5),
            implied_probabilities=(0.5, 2.0 / 3.0),
            overround=1.0 + 1.0 / 6.0,
            margin_pct=100.0 / 6.0,
            fair_probabilities=(0.6, 0.4),
            fair_odds=(1.0 / 0.6, 2.5),
            power_exponent=None,
        )

    # LegProbabilities & OutcomeProbabilities validator branches
    with pytest.raises(ValidationError):
        LegProbabilities(line=-4.5, stake_weight=0.25, p_win=0.5, p_push=0.0, p_loss=0.5)
    with pytest.raises(ValidationError):
        LegProbabilities(line=-4.5, stake_weight=1.0, p_win=0.4, p_push=0.0, p_loss=0.4)

    ok_leg = LegProbabilities(line=-4.5, stake_weight=1.0, p_win=0.5, p_push=0.0, p_loss=0.5)
    with pytest.raises(ValidationError):
        OutcomeProbabilities(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.5,
            line_type=LineType.HALF,
            distribution=DistributionFamily.NORMAL,
            mu=6.0,
            sigma=12.0,
            df=None,
            p_win=0.5,
            p_half_win=0.0,
            p_push=0.1,
            p_half_loss=0.0,
            p_loss=0.4,
            legs=(ok_leg,),
        )
    with pytest.raises(ValidationError):
        OutcomeProbabilities(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.5,
            line_type=LineType.HALF,
            distribution=DistributionFamily.NORMAL,
            mu=6.0,
            sigma=12.0,
            df=None,
            p_win=0.5,
            p_half_win=0.0,
            p_push=0.0,
            p_half_loss=0.0,
            p_loss=0.5,
            legs=(ok_leg, ok_leg),
        )
    with pytest.raises(ValidationError):
        OutcomeProbabilities(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.0,
            line_type=LineType.INTEGER,
            distribution=DistributionFamily.NORMAL,
            mu=6.0,
            sigma=12.0,
            df=None,
            p_win=0.4,
            p_half_win=0.1,
            p_push=0.0,
            p_half_loss=0.0,
            p_loss=0.5,
            legs=(ok_leg,),
        )
    with pytest.raises(ValidationError):
        OutcomeProbabilities(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.0,
            line_type=LineType.INTEGER,
            distribution=DistributionFamily.NORMAL,
            mu=6.0,
            sigma=12.0,
            df=None,
            p_win=0.5,
            p_half_win=0.0,
            p_push=0.0,
            p_half_loss=0.0,
            p_loss=0.5,
            legs=(ok_leg, ok_leg),
        )

    leg_a = LegProbabilities(line=-4.5, stake_weight=0.5, p_win=0.5, p_push=0.0, p_loss=0.5)
    leg_b = LegProbabilities(line=-4.0, stake_weight=0.5, p_win=0.5, p_push=0.0, p_loss=0.5)
    with pytest.raises(ValidationError):
        OutcomeProbabilities(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.25,
            line_type=LineType.QUARTER,
            distribution=DistributionFamily.NORMAL,
            mu=6.0,
            sigma=12.0,
            df=None,
            p_win=0.4,
            p_half_win=0.0,
            p_push=0.1,
            p_half_loss=0.0,
            p_loss=0.5,
            legs=(leg_a, leg_b),
        )
    with pytest.raises(ValidationError):
        OutcomeProbabilities(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.25,
            line_type=LineType.QUARTER,
            distribution=DistributionFamily.NORMAL,
            mu=6.0,
            sigma=12.0,
            df=None,
            p_win=0.4,
            p_half_win=0.05,
            p_push=0.0,
            p_half_loss=0.05,
            p_loss=0.5,
            legs=(leg_a, leg_b),
        )
    with pytest.raises(ValidationError):
        OutcomeProbabilities(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.25,
            line_type=LineType.QUARTER,
            distribution=DistributionFamily.NORMAL,
            mu=6.0,
            sigma=12.0,
            df=None,
            p_win=0.5,
            p_half_win=0.0,
            p_push=0.0,
            p_half_loss=0.0,
            p_loss=0.5,
            legs=(leg_a,),
        )
    with pytest.raises(ValidationError):
        OutcomeProbabilities(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.25,
            line_type=LineType.QUARTER,
            distribution=DistributionFamily.NORMAL,
            mu=6.0,
            sigma=12.0,
            df=None,
            p_win=0.5,
            p_half_win=0.0,
            p_push=0.0,
            p_half_loss=0.0,
            p_loss=0.5,
            legs=(ok_leg, leg_b),
        )
    with pytest.raises(ValidationError):
        OutcomeProbabilities(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.25,
            line_type=LineType.QUARTER,
            distribution=DistributionFamily.NORMAL,
            mu=6.0,
            sigma=12.0,
            df=None,
            p_win=0.5,
            p_half_win=0.0,
            p_push=0.0,
            p_half_loss=0.0,
            p_loss=0.5,
            legs=(leg_b, leg_a),
        )

    # EVResult validator branches
    with pytest.raises(ValidationError):
        EVResult(decimal_odds=2.0, fair_odds=1.8, ev=0.1, ev_pct=11.0)
    with pytest.raises(ValidationError):
        EVResult(decimal_odds=2.0, fair_odds=1.8, ev=-0.1, ev_pct=-10.0)
    with pytest.raises(ValidationError):
        EVResult(decimal_odds=1.8, fair_odds=2.0, ev=0.1, ev_pct=10.0)
    with pytest.raises(ValidationError):
        EVResult(decimal_odds=2.0, fair_odds=2.0, ev=0.01, ev_pct=1.0)

    # StakeDecision validator branches
    ok_ev = EVResult(decimal_odds=2.0, fair_odds=1.8, ev=0.1, ev_pct=10.0)
    with pytest.raises(ValidationError):
        StakeDecision(
            ev=ok_ev,
            kelly_full_fraction=0.1,
            kelly_scaled_fraction=0.025,
            stake_fraction=0.0,
            breakers=(CircuitBreaker.EV_BELOW_MIN, CircuitBreaker.SIGMA_ABOVE_MAX),
            capped_by_max_stake=False,
            capped_by_daily=False,
        )
    with pytest.raises(ValidationError):
        StakeDecision(
            ev=ok_ev,
            kelly_full_fraction=0.1,
            kelly_scaled_fraction=0.025,
            stake_fraction=0.01,
            breakers=(CircuitBreaker.EV_BELOW_MIN,),
            capped_by_max_stake=False,
            capped_by_daily=False,
        )
    with pytest.raises(ValidationError):
        StakeDecision(
            ev=ok_ev,
            kelly_full_fraction=0.04,
            kelly_scaled_fraction=0.01,
            stake_fraction=0.02,
            breakers=(),
            capped_by_max_stake=False,
            capped_by_daily=False,
        )
