"""Outcome probability calculations for Normal and Student-t score models."""

from scipy.stats import norm, t as student_t

from backend.core_math.contracts import (
    LegProbabilities,
    LineProbabilityInput,
    LineType,
    MarketType,
    OutcomeProbabilities,
    Selection,
)


def _classify_line(line: float) -> LineType:
    """Classify a quarter-point-validated line as half, integer, or quarter."""
    remainder = round(4.0 * line) % 4
    if remainder == 0:
        return LineType.INTEGER
    if remainder == 2:
        return LineType.HALF
    return LineType.QUARTER


def _market_to_internal_c(
    market: MarketType, selection: Selection, line: float
) -> float:
    """Convert market line into the internal handicap c where Z + c > 0 wins."""
    if market is MarketType.TOTAL and selection is Selection.OVER:
        return -line
    return line


def _z_mean(market: MarketType, selection: Selection, mu: float) -> float:
    """Return the location parameter of the internal settlement variable Z."""
    if market is MarketType.SPREAD:
        return mu if selection is Selection.HOME else -mu
    return mu if selection is Selection.OVER else -mu


def _cdf(x: float, loc: float, scale: float, df: float | None) -> float:
    """Evaluate distribution CDF as a built-in float."""
    if df is None:
        return float(norm.cdf(x, loc=loc, scale=scale))
    return float(student_t.cdf(x, df=df, loc=loc, scale=scale))


def _sf(x: float, loc: float, scale: float, df: float | None) -> float:
    """Evaluate distribution survival function as a built-in float."""
    if df is None:
        return float(norm.sf(x, loc=loc, scale=scale))
    return float(student_t.sf(x, df=df, loc=loc, scale=scale))


def _leg_probabilities(
    market_line: float,
    stake_weight: float,
    internal_c: float,
    is_integer: bool,
    loc: float,
    scale: float,
    df: float | None,
) -> LegProbabilities:
    """Compute win/push/loss probabilities for a single half or integer leg."""
    threshold = -internal_c
    if not is_integer:
        p_win = _sf(threshold, loc, scale, df)
        p_loss = _cdf(threshold, loc, scale, df)
        return LegProbabilities(
            line=market_line,
            stake_weight=stake_weight,
            p_win=p_win,
            p_push=0.0,
            p_loss=p_loss,
        )

    lower = threshold - 0.5
    upper = threshold + 0.5
    if upper <= loc:
        p_loss = _cdf(lower, loc, scale, df)
        p_push = max(0.0, _cdf(upper, loc, scale, df) - p_loss)
        p_win = _sf(upper, loc, scale, df)
    elif lower >= loc:
        p_win = _sf(upper, loc, scale, df)
        p_push = max(0.0, _sf(lower, loc, scale, df) - p_win)
        p_loss = _cdf(lower, loc, scale, df)
    else:
        p_loss = _cdf(lower, loc, scale, df)
        p_win = _sf(upper, loc, scale, df)
        p_push = max(0.0, 1.0 - p_loss - p_win)

    return LegProbabilities(
        line=market_line,
        stake_weight=stake_weight,
        p_win=p_win,
        p_push=p_push,
        p_loss=p_loss,
    )


def line_probabilities(inp: LineProbabilityInput) -> OutcomeProbabilities:
    """Compute full 5-state settlement probabilities for a Spread or Total line."""
    line_type = _classify_line(inp.line)
    loc = _z_mean(inp.market, inp.selection, inp.mu)
    internal_c = _market_to_internal_c(inp.market, inp.selection, inp.line)

    if line_type in (LineType.HALF, LineType.INTEGER):
        leg = _leg_probabilities(
            market_line=inp.line,
            stake_weight=1.0,
            internal_c=internal_c,
            is_integer=line_type is LineType.INTEGER,
            loc=loc,
            scale=inp.sigma,
            df=inp.df,
        )
        return OutcomeProbabilities(
            market=inp.market,
            selection=inp.selection,
            line=inp.line,
            line_type=line_type,
            distribution=inp.distribution,
            mu=inp.mu,
            sigma=inp.sigma,
            df=inp.df,
            p_win=leg.p_win,
            p_half_win=0.0,
            p_push=leg.p_push,
            p_half_loss=0.0,
            p_loss=leg.p_loss,
            legs=(leg,),
        )

    line_lo = inp.line - 0.25
    line_hi = inp.line + 0.25
    c_lo = _market_to_internal_c(inp.market, inp.selection, line_lo)
    c_hi = _market_to_internal_c(inp.market, inp.selection, line_hi)
    lo_is_int = _classify_line(line_lo) is LineType.INTEGER
    hi_is_int = not lo_is_int

    leg_lo = _leg_probabilities(
        market_line=line_lo,
        stake_weight=0.5,
        internal_c=c_lo,
        is_integer=lo_is_int,
        loc=loc,
        scale=inp.sigma,
        df=inp.df,
    )
    leg_hi = _leg_probabilities(
        market_line=line_hi,
        stake_weight=0.5,
        internal_c=c_hi,
        is_integer=hi_is_int,
        loc=loc,
        scale=inp.sigma,
        df=inp.df,
    )

    if lo_is_int:
        int_leg, int_c = leg_lo, c_lo
    else:
        int_leg, int_c = leg_hi, c_hi

    if int_c < internal_c:
        p_half_win = int_leg.p_push
        p_half_loss = 0.0
    else:
        p_half_win = 0.0
        p_half_loss = int_leg.p_push

    return OutcomeProbabilities(
        market=inp.market,
        selection=inp.selection,
        line=inp.line,
        line_type=LineType.QUARTER,
        distribution=inp.distribution,
        mu=inp.mu,
        sigma=inp.sigma,
        df=inp.df,
        p_win=int_leg.p_win,
        p_half_win=p_half_win,
        p_push=0.0,
        p_half_loss=p_half_loss,
        p_loss=int_leg.p_loss,
        legs=(leg_lo, leg_hi),
    )
