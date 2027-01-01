"""Deterministic closed-form Ridge strength-of-schedule (SOS) solver."""

from collections.abc import Sequence
from datetime import datetime
import math
from typing import TypeGuard

import numpy as np
import numpy.typing as npt
from pydantic import BaseModel, Field

from backend.adapters.stats_contracts import UtcDatetime
from backend.core_math import STRICT
from backend.modeling.exceptions import ModelFitError

DEFAULT_SOS_RIDGE_ALPHA = 10.0
_SOS_RTG_MIN = 40.0
_SOS_RTG_MAX = 200.0
_SOS_PACE_MIN = 40.0
_SOS_PACE_MAX = 150.0

FloatArray = npt.NDArray[np.float64]
RawSosRow = tuple[str, datetime, str, str, bool, bool, float, float]
RawSosRowV3 = tuple[
    str,
    datetime,
    str,
    str,
    bool,
    bool,
    float,
    float,
    float,
    float,
    float,
    int,
    int,
]


class SosObservation(BaseModel):
    """Single causal team-game efficiency and pace observation for SOS adjustment."""

    model_config = STRICT

    game_id: str = Field(min_length=1, max_length=128)
    tipoff_utc: UtcDatetime
    team_id: str = Field(min_length=1, max_length=64)
    opponent_team_id: str = Field(min_length=1, max_length=64)
    is_home: bool
    is_neutral_site: bool
    ortg: float = Field(gt=0.0, le=250.0)
    pace: float = Field(gt=0.0, le=200.0)


class TeamSosRating(BaseModel):
    """Opponent-adjusted offensive rating, defensive rating, and pace for one team."""

    model_config = STRICT

    team_id: str = Field(min_length=1, max_length=64)
    ortg_sos: float = Field(ge=_SOS_RTG_MIN, le=_SOS_RTG_MAX)
    drtg_sos: float = Field(ge=_SOS_RTG_MIN, le=_SOS_RTG_MAX)
    pace_sos: float = Field(ge=_SOS_PACE_MIN, le=_SOS_PACE_MAX)


def _clamp(value: float, low: float, high: float) -> float:
    return min(high, max(low, value))


def _is_v3_row(row: RawSosRow | RawSosRowV3) -> TypeGuard[RawSosRowV3]:
    return len(row) == 13


def solve_causal_sos_raw(
    rows: Sequence[RawSosRow | RawSosRowV3],
    *,
    lg_ortg: float,
    lg_pace: float,
    ridge_alpha: float = DEFAULT_SOS_RIDGE_ALPHA,
    margin_cap: float | None = None,
    three_pt_luck_weight: float = 0.0,
    lg_fg3_pct: float | None = None,
) -> dict[str, tuple[float, float, float]]:
    """Accumulate SPD normal equations in O(N) over raw pre-validated tuples.

    Supports both 8-tuple legacy rows and 13-tuple v3 rows carrying
    ``(points, opp_points, poss_game, fg3m, fg3a)`` for optional margin capping
    and causal 3-point shooting luck regression.
    Returns ``{team_id: (ortg_sos, drtg_sos, pace_sos)}``.
    """
    if not math.isfinite(ridge_alpha) or ridge_alpha <= 0.0:
        raise ValueError(f"SOS ridge_alpha must be finite and > 0, got {ridge_alpha!r}")
    if not math.isfinite(lg_ortg) or lg_ortg <= 0.0:
        raise ValueError(f"lg_ortg must be finite and > 0, got {lg_ortg!r}")
    if not math.isfinite(lg_pace) or lg_pace <= 0.0:
        raise ValueError(f"lg_pace must be finite and > 0, got {lg_pace!r}")
    if margin_cap is not None and (
        not math.isfinite(margin_cap) or not (10.0 <= margin_cap <= 60.0)
    ):
        raise ValueError(
            f"SOS margin_cap must be finite and in [10.0, 60.0], got {margin_cap!r}"
        )
    if not math.isfinite(three_pt_luck_weight) or not (0.0 <= three_pt_luck_weight <= 1.0):
        raise ValueError(
            "three_pt_luck_weight must be finite and in [0.0, 1.0], "
            f"got {three_pt_luck_weight!r}"
        )
    if three_pt_luck_weight > 0.0 and lg_fg3_pct is None:
        raise ValueError("lg_fg3_pct is required when three_pt_luck_weight > 0.0")
    if lg_fg3_pct is not None and (
        not math.isfinite(lg_fg3_pct) or not (0.0 <= lg_fg3_pct <= 1.0)
    ):
        raise ValueError(
            f"lg_fg3_pct must be finite and in [0.0, 1.0], got {lg_fg3_pct!r}"
        )
    if not rows:
        raise ModelFitError("Cannot solve causal SOS with empty observations")

    sorted_rows = sorted(rows, key=lambda r: (r[1], r[0], r[2]))
    team_ids = sorted({r[2] for r in sorted_rows} | {r[3] for r in sorted_rows})
    n_teams = len(team_ids)
    team_idx = {tid: idx for idx, tid in enumerate(team_ids)}

    dim_rtg = 2 * n_teams + 1
    hca_col = 2 * n_teams
    gram_rtg: FloatArray = ridge_alpha * np.eye(dim_rtg, dtype=np.float64)
    rhs_rtg: FloatArray = np.zeros(dim_rtg, dtype=np.float64)

    pace_games: dict[str, RawSosRow | RawSosRowV3] = {}
    for row in sorted_rows:
        if _is_v3_row(row):
            (
                game_id,
                _,
                team_id,
                opp_id,
                is_home,
                is_neutral,
                ortg,
                _,
                pts,
                opp_pts,
                poss_g,
                fg3m,
                fg3a,
            ) = row
            eff_ortg = ortg
            if margin_cap is not None and poss_g > 0.0:
                capped_margin = _clamp(pts - opp_pts, -margin_cap, margin_cap)
                mid = 0.5 * (pts + opp_pts)
                eff_ortg = 100.0 * (mid + 0.5 * capped_margin) / poss_g
            if (
                three_pt_luck_weight > 0.0
                and fg3a > 0
                and poss_g > 0.0
                and lg_fg3_pct is not None
            ):
                eff_ortg -= (
                    three_pt_luck_weight
                    * 3.0
                    * (float(fg3m) - float(fg3a) * lg_fg3_pct)
                    * 100.0
                    / poss_g
                )
        else:
            game_id = row[0]
            team_id = row[2]
            opp_id = row[3]
            is_home = row[4]
            is_neutral = row[5]
            eff_ortg = row[6]
        off_i = team_idx[team_id]
        def_j = n_teams + team_idx[opp_id]
        h_r = 0.0 if is_neutral else (1.0 if is_home else -1.0)
        y_r = eff_ortg - lg_ortg

        gram_rtg[off_i, off_i] += 1.0
        gram_rtg[def_j, def_j] += 1.0
        gram_rtg[off_i, def_j] += 1.0
        gram_rtg[def_j, off_i] += 1.0
        rhs_rtg[off_i] += y_r
        rhs_rtg[def_j] += y_r
        if h_r != 0.0:
            gram_rtg[off_i, hca_col] += h_r
            gram_rtg[hca_col, off_i] += h_r
            gram_rtg[def_j, hca_col] += h_r
            gram_rtg[hca_col, def_j] += h_r
            gram_rtg[hca_col, hca_col] += 1.0
            rhs_rtg[hca_col] += h_r * y_r

        existing = pace_games.get(game_id)
        if existing is None or (is_home and not existing[4]):
            pace_games[game_id] = row

    theta_rtg: FloatArray = np.asarray(np.linalg.solve(gram_rtg, rhs_rtg), dtype=np.float64)

    gram_pace: FloatArray = ridge_alpha * np.eye(n_teams, dtype=np.float64)
    rhs_pace: FloatArray = np.zeros(n_teams, dtype=np.float64)
    for gid in sorted(pace_games):
        row = pace_games[gid]
        i = team_idx[row[2]]
        j = team_idx[row[3]]
        p_g = row[7] - lg_pace
        gram_pace[i, i] += 1.0
        gram_pace[j, j] += 1.0
        gram_pace[i, j] += 1.0
        gram_pace[j, i] += 1.0
        rhs_pace[i] += p_g
        rhs_pace[j] += p_g

    theta_pace: FloatArray = np.asarray(
        np.linalg.solve(gram_pace, rhs_pace), dtype=np.float64
    )

    if not bool(np.all(np.isfinite(theta_rtg))) or not bool(
        np.all(np.isfinite(theta_pace))
    ):
        raise ModelFitError("Non-finite coefficients returned by causal SOS solver")

    return {
        tid: (
            _clamp(lg_ortg + float(theta_rtg[idx]), _SOS_RTG_MIN, _SOS_RTG_MAX),
            _clamp(
                lg_ortg + float(theta_rtg[n_teams + idx]), _SOS_RTG_MIN, _SOS_RTG_MAX
            ),
            _clamp(lg_pace + float(theta_pace[idx]), _SOS_PACE_MIN, _SOS_PACE_MAX),
        )
        for tid, idx in team_idx.items()
    }


def solve_causal_sos(
    observations: Sequence[SosObservation],
    *,
    lg_ortg: float,
    lg_pace: float,
    ridge_alpha: float = DEFAULT_SOS_RIDGE_ALPHA,
) -> dict[str, TeamSosRating]:
    """Solve closed-form SPD Ridge systems for opponent-adjusted ORtg, DRtg, and Pace."""
    raw_rows: list[RawSosRow] = [
        (
            obs.game_id,
            obs.tipoff_utc,
            obs.team_id,
            obs.opponent_team_id,
            obs.is_home,
            obs.is_neutral_site,
            obs.ortg,
            obs.pace,
        )
        for obs in observations
    ]
    solved = solve_causal_sos_raw(
        raw_rows,
        lg_ortg=lg_ortg,
        lg_pace=lg_pace,
        ridge_alpha=ridge_alpha,
    )
    return {
        tid: TeamSosRating(
            team_id=tid,
            ortg_sos=vals[0],
            drtg_sos=vals[1],
            pace_sos=vals[2],
        )
        for tid, vals in solved.items()
    }


__all__ = [
    "DEFAULT_SOS_RIDGE_ALPHA",
    "RawSosRow",
    "RawSosRowV3",
    "SosObservation",
    "TeamSosRating",
    "solve_causal_sos",
    "solve_causal_sos_raw",
]
