"""Deterministic stdlib synthetic basketball history generator for Spec 03b tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import random

SEASON = "2026-2027"
OUTPUT_ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class LeagueDgpParams:
    league_id: str
    seed: int
    n_teams: int
    cycles: int
    reg_minutes: int
    start_date: tuple[int, int, int]
    gaps: tuple[int, ...]
    hours: tuple[tuple[int, int], ...]
    base_pace: float
    sd_pace: float
    base_ortg: float
    sd_rating: float
    base_3par: float
    sd_3par: float
    hca_pts: float
    p_neutral: float
    ft_pct: float
    orb_rate: float
    tov_rate: float
    fta_rate: float


LEAGUE_PARAMS: tuple[LeagueDgpParams, ...] = (
    LeagueDgpParams(
        league_id="nba",
        seed=20261,
        n_teams=10,
        cycles=6,
        reg_minutes=48,
        start_date=(2026, 10, 20),
        gaps=(1, 1, 2, 2, 3),
        hours=((0, 0), (0, 30), (1, 0), (2, 0), (3, 0)),
        base_pace=99.0,
        sd_pace=3.0,
        base_ortg=114.0,
        sd_rating=4.5,
        base_3par=0.40,
        sd_3par=0.05,
        hca_pts=2.5,
        p_neutral=0.0,
        ft_pct=0.77,
        orb_rate=0.26,
        tov_rate=0.125,
        fta_rate=0.26,
    ),
    LeagueDgpParams(
        league_id="euroleague",
        seed=20262,
        n_teams=8,
        cycles=9,
        reg_minutes=40,
        start_date=(2026, 10, 1),
        gaps=(1, 2, 3, 4, 7),
        hours=((17, 0), (18, 0), (19, 0), (20, 0)),
        base_pace=72.0,
        sd_pace=2.5,
        base_ortg=112.0,
        sd_rating=4.0,
        base_3par=0.38,
        sd_3par=0.04,
        hca_pts=3.0,
        p_neutral=0.0,
        ft_pct=0.76,
        orb_rate=0.28,
        tov_rate=0.14,
        fta_rate=0.30,
    ),
    LeagueDgpParams(
        league_id="ncaab",
        seed=20263,
        n_teams=12,
        cycles=4,
        reg_minutes=40,
        start_date=(2026, 11, 3),
        gaps=(1, 2, 3, 4),
        hours=((0, 0), (1, 0), (2, 0)),
        base_pace=68.0,
        sd_pace=3.0,
        base_ortg=104.0,
        sd_rating=6.0,
        base_3par=0.37,
        sd_3par=0.05,
        hca_pts=3.5,
        p_neutral=0.10,
        ft_pct=0.70,
        orb_rate=0.30,
        tov_rate=0.16,
        fta_rate=0.32,
    ),
)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _round_robin_rounds(teams: list[str]) -> list[list[tuple[str, str]]]:
    arr = list(teams)
    n = len(arr)
    rounds: list[list[tuple[str, str]]] = []
    for r in range(n - 1):
        pairs: list[tuple[str, str]] = []
        for i in range(n // 2):
            a, b = arr[i], arr[n - 1 - i]
            pairs.append((a, b) if (r + i) % 2 == 0 else (b, a))
        rounds.append(pairs)
        arr = [arr[0]] + [arr[-1]] + arr[1:-1]
    return rounds


def _norm_vec(values: list[float], target_sd: float) -> list[float]:
    mean = sum(values) / len(values)
    centered = [v - mean for v in values]
    sd = math.sqrt(sum(v * v for v in centered) / len(centered)) or 1.0
    scale = target_sd / sd
    return [v * scale for v in centered]


def _orth_norm_vec(
    values: list[float], basis: list[float], target_sd: float
) -> list[float]:
    mean = sum(values) / len(values)
    centered = [v - mean for v in values]
    denom = sum(b * b for b in basis) or 1.0
    proj = sum(a * b for a, b in zip(centered, basis, strict=True)) / denom
    orthogonal = [a - proj * b for a, b in zip(centered, basis, strict=True)]
    return _norm_vec(orthogonal, target_sd)


def _sim_possessions_team(
    rng: random.Random,
    n_poss: int,
    ortg_target: float,
    three_par: float,
    ft_pct: float,
    orb_rate: float,
    tov_rate: float,
    fta_rate: float,
) -> dict[str, int]:
    p_ft = (0.5 * fta_rate) / (1.0 + 0.5 * fta_rate)
    target_ppp = ortg_target / 100.0
    c_pts = 2.0 * (1.0 - three_par) + 3.0 * 0.67 * three_par
    c_make = (1.0 - three_par) + 0.67 * three_par
    p2 = 0.52
    for _ in range(8):
        fg_miss = max(0.05, 1.0 - p2 * c_make)
        p_orb_play = (1.0 - p_ft) * fg_miss * orb_rate
        plays_per_non_tov = 1.0 / max(0.2, 1.0 - p_orb_play)
        needed_play_pts = target_ppp / max(0.2, (1.0 - tov_rate) * plays_per_non_tov)
        fg_pts_needed = max(
            0.30, (needed_play_pts - p_ft * 2.0 * ft_pct) / max(0.2, 1.0 - p_ft)
        )
        p2 = min(0.78, max(0.28, fg_pts_needed / c_pts))
    p3 = min(0.58, max(0.18, 0.67 * p2))

    fga = fgm = fg3a = fg3m = fta = ftm = orb = tov = 0
    for _ in range(n_poss):
        if rng.random() < tov_rate:
            tov += 1
            continue
        rebounded = True
        safety = 0
        while rebounded and safety < 5:
            safety += 1
            rebounded = False
            if rng.random() < p_ft:
                fta += 2
                if rng.random() < ft_pct:
                    ftm += 1
                if rng.random() < ft_pct:
                    ftm += 1
            else:
                fga += 1
                if rng.random() < three_par:
                    fg3a += 1
                    if rng.random() < p3:
                        fgm += 1
                        fg3m += 1
                    elif rng.random() < orb_rate:
                        orb += 1
                        rebounded = True
                else:
                    if rng.random() < p2:
                        fgm += 1
                    elif rng.random() < orb_rate:
                        orb += 1
                        rebounded = True

    if fga == 0:
        fga = 1
    return {
        "pts": 2 * fgm + fg3m + ftm,
        "fgm": fgm,
        "fga": fga,
        "fg3m": fg3m,
        "fg3a": fg3a,
        "ftm": ftm,
        "fta": fta,
        "orb": orb,
        "tov": tov,
    }


def _add_segment(a: dict[str, int], b: dict[str, int]) -> dict[str, int]:
    return {key: a[key] + b[key] for key in a}


def _sim_endgame_possession(
    rng: random.Random,
    diff: int,
    ft_pct: float,
) -> tuple[dict[str, int], dict[str, int]]:
    zero = {
        "pts": 0,
        "fgm": 0,
        "fga": 0,
        "fg3m": 0,
        "fg3a": 0,
        "ftm": 0,
        "fta": 0,
        "orb": 0,
        "tov": 0,
    }
    if diff == 0 or abs(diff) > 2:
        return dict(zero), dict(zero)
    extra_home = dict(zero)
    extra_away = dict(zero)
    target = extra_home if diff < 0 else extra_away
    leader = extra_away if diff < 0 else extra_home
    leader["fga"] += 1
    if abs(diff) == 2:
        target["fga"] += 1
        if rng.random() < 0.30:
            target["fgm"] += 1
            target["pts"] += 2
    else:
        target["fta"] += 2
        m1 = 1 if rng.random() < ft_pct else 0
        m2 = 1 if rng.random() < 0.30 else 0
        target["ftm"] += m1 + m2
        target["pts"] += m1 + m2
    return extra_home, extra_away


def _generate_league(
    params: LeagueDgpParams,
) -> tuple[list[dict[str, object]], dict[str, list[dict[str, object]]]]:
    rng = random.Random(params.seed)
    teams = [f"{params.league_id.upper()}-T{idx:02d}" for idx in range(1, params.n_teams + 1)]
    offs = _norm_vec([rng.gauss(0.0, 1.0) for _ in teams], params.sd_rating)
    defs = _orth_norm_vec([rng.gauss(0.0, 1.0) for _ in teams], offs, params.sd_rating)
    pdevs = _norm_vec([rng.gauss(0.0, 1.0) for _ in teams], params.sd_pace)
    tpar_devs = _norm_vec([rng.gauss(0.0, 1.0) for _ in teams], params.sd_3par)
    latent: dict[str, dict[str, float]] = {
        team_id: {
            "off": offs[i],
            "def": defs[i],
            "pace": params.base_pace + pdevs[i],
            "tpar": min(0.55, max(0.20, params.base_3par + tpar_devs[i])),
        }
        for i, team_id in enumerate(teams)
    }

    base_rounds = _round_robin_rounds(teams)
    cur_date = datetime(*params.start_date, tzinfo=timezone.utc)
    scheduled: list[tuple[datetime, int, str, str, bool]] = []
    for cycle in range(params.cycles):
        for pairs in base_rounds:
            gap = rng.choice(params.gaps)
            cur_date = cur_date + timedelta(days=gap)
            for idx_p, (h_raw, a_raw) in enumerate(pairs):
                h_id, a_id = (h_raw, a_raw) if cycle % 2 == 0 else (a_raw, h_raw)
                hh, mm = rng.choice(params.hours)
                tip = (cur_date + timedelta(days=idx_p % 2)).replace(hour=hh, minute=mm)
                neutral = rng.random() < params.p_neutral
                scheduled.append((tip, idx_p, h_id, a_id, neutral))
            cur_date = cur_date + timedelta(days=1)

    scheduled.sort(key=lambda item: (item[0], item[1]))
    history_times: dict[str, list[datetime]] = {team_id: [] for team_id in teams}
    games: list[dict[str, object]] = []
    box_scores: dict[str, list[dict[str, object]]] = {}

    for idx_g, (tip, _, h_id, a_id, neutral) in enumerate(scheduled, start=1):
        f_h = 0.0
        f_a = 0.0
        for tid, is_home in ((h_id, True), (a_id, False)):
            prevs = history_times[tid]
            b2b = bool(prevs and (tip - prevs[-1]).total_seconds() / 3600.0 < 30.0)
            in_78h = sum(
                1 for prev in prevs if 0.0 < (tip - prev).total_seconds() <= 78.0 * 3600.0
            )
            t34 = in_78h >= 2
            fatigue = (2.0 if b2b else 0.0) + (1.0 if t34 else 0.0)
            if is_home:
                f_h = fatigue
            else:
                f_a = fatigue

        pace_exp = latent[h_id]["pace"] * latent[a_id]["pace"] / params.base_pace
        n_poss = max(48, round(rng.gauss(pace_exp, 1.5)))
        hca_pts = 0.0 if neutral else params.hca_pts
        hca_per100 = 100.0 * (0.5 * hca_pts) / pace_exp
        ortg_h = (
            params.base_ortg + latent[h_id]["off"] - latent[a_id]["def"] - f_h + hca_per100
        )
        ortg_a = (
            params.base_ortg + latent[a_id]["off"] - latent[h_id]["def"] - f_a - hca_per100
        )

        sh = _sim_possessions_team(
            rng,
            n_poss - 1,
            ortg_h,
            latent[h_id]["tpar"],
            params.ft_pct,
            params.orb_rate,
            params.tov_rate,
            params.fta_rate,
        )
        sa = _sim_possessions_team(
            rng,
            n_poss - 1,
            ortg_a,
            latent[a_id]["tpar"],
            params.ft_pct,
            params.orb_rate,
            params.tov_rate,
            params.fta_rate,
        )
        ch, ca = _sim_endgame_possession(rng, sh["pts"] - sa["pts"], params.ft_pct)
        sh = _add_segment(sh, ch)
        sa = _add_segment(sa, ca)

        ot = 0
        while sh["pts"] == sa["pts"] and ot < 10:
            ot += 1
            n_ot = max(5, round(n_poss * 5.0 / params.reg_minutes))
            oh = _sim_possessions_team(
                rng,
                n_ot,
                ortg_h,
                latent[h_id]["tpar"],
                params.ft_pct,
                params.orb_rate,
                params.tov_rate,
                params.fta_rate,
            )
            oa = _sim_possessions_team(
                rng,
                n_ot,
                ortg_a,
                latent[a_id]["tpar"],
                params.ft_pct,
                params.orb_rate,
                params.tov_rate,
                params.fta_rate,
            )
            sh = _add_segment(sh, oh)
            sa = _add_segment(sa, oa)

        if sh["pts"] == sa["pts"]:
            raise RuntimeError(f"Unresolved tie after 10 OTs in {params.league_id} game {idx_g}")

        game_id = f"{params.league_id}-g{idx_g:03d}"
        tip_iso = _format_utc(tip)
        games.append(
            {
                "league_id": params.league_id,
                "game_id": game_id,
                "season": SEASON,
                "tipoff_utc": tip_iso,
                "status": "final",
                "home_team_id": h_id,
                "home_team_name": f"Team {h_id}",
                "away_team_id": a_id,
                "away_team_name": f"Team {a_id}",
                "is_neutral_site": neutral,
                "home_score": sh["pts"],
                "away_score": sa["pts"],
                "overtime_periods": ot,
                "updated_at_utc": _format_utc(tip + timedelta(hours=3)),
            }
        )

        pair_rows: list[dict[str, object]] = []
        for is_home, tid, oid, st, opp_st in (
            (True, h_id, a_id, sh, sa),
            (False, a_id, h_id, sa, sh),
        ):
            drb = min(80, max(0, opp_st["fga"] - opp_st["fgm"] - opp_st["orb"]))
            reb = st["orb"] + drb
            pair_rows.append(
                {
                    "league_id": params.league_id,
                    "game_id": game_id,
                    "tipoff_utc": tip_iso,
                    "team_id": tid,
                    "opponent_team_id": oid,
                    "is_home": is_home,
                    "points": st["pts"],
                    "fgm": st["fgm"],
                    "fga": st["fga"],
                    "fg3m": st["fg3m"],
                    "fg3a": st["fg3a"],
                    "ftm": st["ftm"],
                    "fta": st["fta"],
                    "orb": st["orb"],
                    "drb": drb,
                    "reb": reb,
                    "assists": min(80, round(0.58 * st["fgm"])),
                    "steals": min(50, round(0.55 * opp_st["tov"])),
                    "blocks": min(50, max(0, round(0.08 * (opp_st["fga"] - opp_st["fgm"])))),
                    "turnovers": st["tov"],
                    "personal_fouls": min(60, max(8, round(0.45 * opp_st["fta"]) + 8)),
                }
            )
        box_scores[game_id] = pair_rows
        history_times[h_id].append(tip)
        history_times[a_id].append(tip)

    max_tipoff = scheduled[-1][0]
    for offset, m in enumerate((1, 2, 3), start=2):
        future_tip = max_tipoff + timedelta(days=offset)
        h_id = teams[(2 * (m - 1)) % len(teams)]
        a_id = teams[(2 * (m - 1) + 1) % len(teams)]
        games.append(
            {
                "league_id": params.league_id,
                "game_id": f"{params.league_id}-sched-{m}",
                "season": SEASON,
                "tipoff_utc": _format_utc(future_tip),
                "status": "scheduled",
                "home_team_id": h_id,
                "home_team_name": f"Team {h_id}",
                "away_team_id": a_id,
                "away_team_name": f"Team {a_id}",
                "is_neutral_site": False,
                "home_score": None,
                "away_score": None,
                "overtime_periods": 0,
                "updated_at_utc": _format_utc(future_tip - timedelta(days=1)),
            }
        )

    return games, box_scores


def generate_all_leagues(output_dir: Path = OUTPUT_ROOT) -> None:
    """Write deterministic games.json and box_scores.json for all 3 leagues."""
    for params in LEAGUE_PARAMS:
        league_dir = output_dir / params.league_id
        league_dir.mkdir(parents=True, exist_ok=True)
        games, box_scores = _generate_league(params)
        games_text = json.dumps(games, indent=2, sort_keys=True) + "\n"
        boxes_text = json.dumps(box_scores, indent=2, sort_keys=True) + "\n"
        (league_dir / "games.json").write_bytes(games_text.encode("utf-8"))
        (league_dir / "box_scores.json").write_bytes(boxes_text.encode("utf-8"))


if __name__ == "__main__":
    generate_all_leagues()
