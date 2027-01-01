"""Offline verification suite for Spec 16 — deterministic NCAAB matcher and Saint protection (T04, E13-E14)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import socket
from typing import Any

import pytest

from backend.adapters import GameRecord, GameStatus
from backend.leagues import LeagueId, load_league_config
from backend.odds import (
    NormalizedOddsEvent,
    OddsWarningCode,
    match_odds_events_to_games,
    normalize_team_name,
)


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in Spec 16 matcher tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


REAL_NCAAB_PAIRS: tuple[tuple[str, str], ...] = (
    ("Colorado St Rams", "Colorado State Rams"),
    ("Morehead St Eagles", "Morehead State Eagles"),
    ("Georgia St Panthers", "Georgia State Panthers"),
    ("Arkansas St Red Wolves", "Arkansas State Red Wolves"),
    ("Missouri St Bears", "Missouri State Bears"),
    ("Sacramento St Hornets", "Sacramento State Hornets"),
    ("New Mexico St Aggies", "New Mexico State Aggies"),
    ("Montana St Bobcats", "Montana State Bobcats"),
    ("Portland St Vikings", "Portland State Vikings"),
    ("Jacksonville St Gamecocks", "Jacksonville State Gamecocks"),
    ("Kennesaw St Owls", "Kennesaw State Owls"),
    ("Wichita St Shockers", "Wichita State Shockers"),
    ("Tennessee St Tigers", "Tennessee State Tigers"),
    ("CSU Bakersfield Roadrunners", "Cal State Bakersfield Roadrunners"),
    ("CSU Northridge Matadors", "Cal State Northridge Matadors"),
    ("CSU Fullerton Titans", "Cal State Fullerton Titans"),
    ("SE Missouri St Redhawks", "Southeast Missouri State Redhawks"),
    ("N Colorado Bears", "Northern Colorado Bears"),
    ("Florida Int'l Golden Panthers", "Florida International Panthers"),
    ("Loyola (Chi) Ramblers", "Loyola Chicago Ramblers"),
    ("GW Revolutionaries", "George Washington Revolutionaries"),
    ("Arkansas-Little Rock Trojans", "Little Rock Trojans"),
    ("Tenn-Martin Skyhawks", "UT Martin Skyhawks"),
    ("Appalachian St Mountaineers", "App State Mountaineers"),
    ("Sam Houston St Bearkats", "Sam Houston Bearkats"),
    ("Long Beach St 49ers", "Long Beach State Beach"),
    ("Cal Baptist Lancers", "California Baptist Lancers"),
    ("LIU Sharks", "Long Island University Sharks"),
    ("Texas A&M-CC Islanders", "Texas A&M-Corpus Christi Islanders"),
    ("Southern Miss Golden Eagles", "Southern Mississippi Golden Eagles"),
    ("Pennsylvania Quakers", "Penn Quakers"),
)


@pytest.mark.parametrize(("odds_name", "espn_name"), REAL_NCAAB_PAIRS)
def test_t04_real_ncaab_pairs_normalize_identically(odds_name: str, espn_name: str) -> None:
    assert normalize_team_name(odds_name, LeagueId.NCAAB) == normalize_team_name(
        espn_name, LeagueId.NCAAB
    )


def test_t04_saint_protection_and_directionals_and_isolation() -> None:
    # E13: Saint names and Stetson NEVER turn "st" into "state"
    for protected in (
        "St. John's Red Storm",
        "St. Bonaventure Bonnies",
        "Saint Mary's Gaels",
        "St. Peter's Peacocks",
        "St. Thomas Tommies",
        "Mt. St. Mary's Mountaineers",
        "Stetson Hatters",
    ):
        norm = normalize_team_name(protected, LeagueId.NCAAB)
        assert "state" not in norm.split(), f"{protected!r} wrongly became {norm!r}"

    assert normalize_team_name("Mt. St. Mary's Mountaineers", LeagueId.NCAAB) == normalize_team_name(
        "Mount St. Mary's Mountaineers", LeagueId.NCAAB
    )
    assert normalize_team_name("SW Baptist Bearcats", LeagueId.NCAAB) == "southwest baptist bearcats"
    assert normalize_team_name("NE Huskies", LeagueId.NCAAB) == "northeast huskies"
    assert normalize_team_name("NW Wildcats", LeagueId.NCAAB) == "northwest wildcats"
    assert normalize_team_name("S Illinois Salukis", LeagueId.NCAAB) == "southern illinois salukis"
    assert normalize_team_name("E Michigan Eagles", LeagueId.NCAAB) == "eastern michigan eagles"
    assert normalize_team_name("W Kentucky Hilltoppers", LeagueId.NCAAB) == "western kentucky hilltoppers"
    # Short 2-token leading directional must NOT expand
    assert normalize_team_name("N Team", LeagueId.NCAAB) == "n team"
    assert normalize_team_name("UConn Huskies", LeagueId.NCAAB) == normalize_team_name(
        "Connecticut Huskies", LeagueId.NCAAB
    )
    assert normalize_team_name("UNC Tar Heels", LeagueId.NCAAB) == normalize_team_name(
        "North Carolina Tar Heels", LeagueId.NCAAB
    )
    assert normalize_team_name("SMU Mustangs", LeagueId.NCAAB) == normalize_team_name(
        "Southern Methodist Mustangs", LeagueId.NCAAB
    )
    assert normalize_team_name("   ", LeagueId.NCAAB) == ""

    # INV-S16-10: NBA and EUROLEAGUE are strictly untouched by _normalize_ncaab_tokens
    assert normalize_team_name("Colorado St Rams", LeagueId.NBA) == "colorado st rams"
    assert normalize_team_name("CSU Bakers", LeagueId.EUROLEAGUE) == "csu bakers"
    assert normalize_team_name("N Colorado Bears", LeagueId.NBA) == "n colorado bears"


def test_t04_batch_matching_zero_ambiguous_and_collision_guard() -> None:
    cfg = load_league_config(LeagueId.NCAAB)
    base_tip = datetime(2027, 1, 5, 1, 0, tzinfo=timezone.utc)
    games: list[GameRecord] = []
    events: list[NormalizedOddsEvent] = []
    for idx, (odds_home, espn_home) in enumerate(REAL_NCAAB_PAIRS):
        tip = base_tip + timedelta(minutes=idx * 5)
        games.append(
            GameRecord(
                league_id=LeagueId.NCAAB,
                game_id=f"espn_ncaab_{idx}",
                season="2026-2027",
                tipoff_utc=tip,
                status=GameStatus.SCHEDULED,
                home_team_id=f"espn_ncaab_h_{idx}",
                home_team_name=espn_home,
                away_team_id=f"espn_ncaab_a_{idx}",
                away_team_name="Saint Mary's Gaels",
                is_neutral_site=False,
                home_score=None,
                away_score=None,
                overtime_periods=0,
                updated_at_utc=tip - timedelta(hours=2),
            )
        )
        events.append(
            NormalizedOddsEvent(
                league_id=LeagueId.NCAAB,
                sport_key=cfg.odds_api_sport_key,
                odds_event_id=f"odds_ncaab_{idx}",
                commence_time_utc=tip + timedelta(minutes=15),
                home_team=odds_home,
                away_team="Saint Mary's Gaels",
                fetched_at_utc=tip - timedelta(hours=1),
                markets=(),
            )
        )
    res = match_odds_events_to_games(
        league_config=cfg, odds_events=events, candidate_games=games
    )
    assert len(res.matched) == len(REAL_NCAAB_PAIRS)
    assert len(res.unmatched_events) == 0
    assert len(res.ambiguous_events) == 0

    # Collision guard: two distinct GameRecords normalizing identically inside ±2h -> AMBIGUOUS_GAME_MATCH
    g_a = games[0]
    g_b = g_a.model_copy(
        update={
            "game_id": "espn_ncaab_dup",
            "home_team_name": "Colorado St Rams",
            "tipoff_utc": g_a.tipoff_utc + timedelta(minutes=10),
        }
    )
    res_col = match_odds_events_to_games(
        league_config=cfg, odds_events=(events[0],), candidate_games=(g_a, g_b)
    )
    assert len(res_col.matched) == 0
    assert len(res_col.ambiguous_events) == 1
    assert any(w.code is OddsWarningCode.AMBIGUOUS_GAME_MATCH for w in res_col.warnings)
