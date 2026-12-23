"""Offline tests for Spec 12 auto-settlement, closing odds CLV, line movement, and daily-sync."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import socket
import sqlite3
from typing import Any

import httpx
from pydantic import SecretStr
import pytest

from backend.adapters import (
    EnvSettings,
    ExternalProvider,
    SQLiteCacheStore,
    StatsHistoryRepository,
)
from backend.adapters.stats_contracts import GameRecord, GameStatus
from backend.core_math import DevigMethod, MarketType, Selection
from backend.gemini import SignalVerdict
from backend.leagues import LeagueId, load_league_config
from backend.odds import (
    CLOSING_WINDOW,
    OddsSnapshotRecord,
    OddsSnapshotRepository,
    THE_ODDS_API_BASE_URL,
)
from backend.pipeline import (
    ESPN_SCOREBOARD_ENDPOINT,
    AutoSettleReport,
    ClosingOddsCaptureReport,
    DailySyncReport,
    LineMovementDirection,
    LiveModeRequiredError,
    auto_settle_league_signals,
    capture_closing_odds_for_league,
    classify_line_movement,
    compute_league_line_movements,
    compute_line_move_favorable_pts,
    get_games_by_ids,
    main as pipeline_main,
    run_daily_sync,
)
from backend.pipeline.exceptions import CacheEntryNotFoundError
from backend.services import (
    PaperTradingRepository,
    SettlementOutcome,
    SignalRecord,
    compute_clv_pct,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "pipeline"
BASE_AS_OF = datetime(2026, 12, 23, 18, 0, 0, tzinfo=timezone.utc)
TIPOFF_PAST = datetime(2026, 12, 23, 19, 0, 0, tzinfo=timezone.utc)
SETTLE_NOW = datetime(2026, 12, 23, 22, 0, 0, tzinfo=timezone.utc)
SECRET_ODDS_KEY = "SUPER_SECRET_ODDS_KEY_123456"
SECRET_API_BASKETBALL = "SECRET_BB_KEY_987654"


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in Spec 12 tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _make_env(
    db_path: Path,
    *,
    mock_mode: bool = False,
    daily_odds_limit: int = 15,
    daily_nba_limit: int = 80,
    odds_api_key: str | None = SECRET_ODDS_KEY,
) -> EnvSettings:
    return EnvSettings(
        mock_mode=mock_mode,
        sqlite_db_path=db_path,
        odds_api_key=None if odds_api_key is None else SecretStr(odds_api_key),
        api_basketball_key=SecretStr(SECRET_API_BASKETBALL),
        gemini_api_key=SecretStr("SECRET_GEMINI_KEY_111222"),
        daily_odds_api_limit=daily_odds_limit,
        daily_nba_api_limit=daily_nba_limit,
        daily_api_basketball_limit=80,
        daily_gemini_api_limit=30,
    )


def _make_game(
    *,
    league_id: LeagueId = LeagueId.NBA,
    game_id: str,
    tipoff_utc: datetime = TIPOFF_PAST,
    status: GameStatus = GameStatus.FINAL,
    home_team_id: str = "132",
    home_team_name: str = "Boston Celtics",
    away_team_id: str = "145",
    away_team_name: str = "Los Angeles Lakers",
    home_score: int | None = 112,
    away_score: int | None = 105,
    updated_at_utc: datetime = SETTLE_NOW,
) -> GameRecord:
    return GameRecord(
        league_id=league_id,
        game_id=game_id,
        season="2026-2027",
        tipoff_utc=tipoff_utc,
        status=status,
        home_team_id=home_team_id,
        home_team_name=home_team_name,
        away_team_id=away_team_id,
        away_team_name=away_team_name,
        is_neutral_site=False,
        home_score=home_score,
        away_score=away_score,
        overtime_periods=0,
        updated_at_utc=updated_at_utc,
    )


def _make_signal(
    *,
    league_id: LeagueId = LeagueId.NBA,
    game_id: str,
    as_of_utc: datetime = BASE_AS_OF,
    tipoff_utc: datetime = TIPOFF_PAST,
    market: MarketType = MarketType.SPREAD,
    selection: Selection = Selection.HOME,
    line: float = -4.5,
    decimal_odds: float = 1.95,
    is_alternate: bool = False,
    verdict: SignalVerdict = SignalVerdict.APROBAR,
    stake_pct: float = 0.01,
    odds_event_id: str = "evt-1",
) -> SignalRecord:
    effective_stake = stake_pct if verdict is SignalVerdict.APROBAR else 0.0
    return SignalRecord(
        league_id=league_id,
        game_id=game_id,
        odds_event_id=odds_event_id,
        as_of_utc=as_of_utc,
        usage_date_utc=as_of_utc.strftime("%Y-%m-%d"),
        tipoff_utc=tipoff_utc,
        market=market,
        is_alternate=is_alternate,
        selection=selection,
        line=line,
        bookmaker_key="pinnacle",
        decimal_odds=decimal_odds,
        model_version="nba-ridge-logsigma-v2-test",
        features_json="{}",
        raw_odds_json="{}",
        fair_odds=1.82,
        model_prob=0.55,
        market_fair_prob=0.50,
        ev_pct=7.25,
        recommended_stake_pct=0.01,
        stake_pct=effective_stake,
        breakers=(),
        gemini_json='{"qualitative_flag":"clear"}',
        verdict=verdict,
    )


def _make_snapshot(
    *,
    league_id: LeagueId = LeagueId.NBA,
    game_id: str,
    odds_event_id: str = "evt-1",
    market: MarketType = MarketType.SPREAD,
    is_alternate: bool = False,
    line: float = -4.5,
    bookmaker_key: str = "pinnacle",
    bookmaker_title: str = "Pinnacle",
    is_sharp: bool = True,
    side_a_odds: float = 1.91,
    side_b_odds: float = 1.95,
    fair_prob_a: float = 0.505,
    fair_prob_b: float = 0.495,
    commence_time_utc: datetime = TIPOFF_PAST,
    fetched_at_utc: datetime | None = None,
    last_update_utc: datetime | None = None,
) -> OddsSnapshotRecord:
    fetch_ts = (
        TIPOFF_PAST - timedelta(minutes=10)
        if fetched_at_utc is None
        else fetched_at_utc
    )
    upd_ts = fetch_ts - timedelta(minutes=1) if last_update_utc is None else last_update_utc
    side_a = Selection.HOME if market is MarketType.SPREAD else Selection.OVER
    side_b = Selection.AWAY if market is MarketType.SPREAD else Selection.UNDER
    return OddsSnapshotRecord(
        league_id=league_id,
        game_id=game_id,
        odds_event_id=odds_event_id,
        market=market,
        is_alternate=is_alternate,
        line=line,
        bookmaker_key=bookmaker_key,
        bookmaker_title=bookmaker_title,
        is_sharp=is_sharp,
        side_a_selection=side_a,
        side_a_odds=side_a_odds,
        side_b_selection=side_b,
        side_b_odds=side_b_odds,
        overround=(1.0 / side_a_odds) + (1.0 / side_b_odds),
        devig_method=DevigMethod.POWER,
        fair_prob_a=fair_prob_a,
        fair_prob_b=fair_prob_b,
        fair_odds_a=1.0 / fair_prob_a,
        fair_odds_b=1.0 / fair_prob_b,
        commence_time_utc=commence_time_utc,
        bookmaker_last_update_utc=upd_ts,
        fetched_at_utc=fetch_ts,
        is_closing=False,
        raw_market_json="{}",
    )


def _odds_api_payload(
    *,
    event_id: str,
    home_team: str,
    away_team: str,
    commence_time: datetime,
    last_update: datetime,
    spread_home_line: float = -5.5,
    total_line: float = 221.5,
    bookmaker_key: str = "pinnacle",
) -> str:
    payload = [
        {
            "id": event_id,
            "sport_key": "basketball_nba",
            "sport_title": "NBA",
            "commence_time": commence_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "home_team": home_team,
            "away_team": away_team,
            "bookmakers": [
                {
                    "key": bookmaker_key,
                    "title": bookmaker_key.title(),
                    "last_update": last_update.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "markets": [
                        {
                            "key": "spreads",
                            "last_update": last_update.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "outcomes": [
                                {"name": home_team, "price": 1.92, "point": spread_home_line},
                                {"name": away_team, "price": 1.94, "point": -spread_home_line},
                            ],
                        },
                        {
                            "key": "totals",
                            "last_update": last_update.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "outcomes": [
                                {"name": "Over", "price": 1.91, "point": total_line},
                                {"name": "Under", "price": 1.95, "point": total_line},
                            ],
                        },
                    ],
                }
            ],
        }
    ]
    return json.dumps(payload)


def test_get_games_by_ids_edge_cases_and_league_isolation(tmp_path: Path) -> None:
    missing_db = tmp_path / "missing.db"
    assert get_games_by_ids(db_path=missing_db, league_id=LeagueId.NBA, game_ids=["g1"]) == {}
    assert get_games_by_ids(db_path=missing_db, league_id=LeagueId.NBA, game_ids=[]) == {}

    db_path = tmp_path / "games.db"
    empty_conn = sqlite3.connect(str(db_path))
    empty_conn.execute("CREATE TABLE other_table (id INT)")
    empty_conn.close()
    assert get_games_by_ids(db_path=db_path, league_id=LeagueId.NBA, game_ids=["g1"]) == {}
    assert get_games_by_ids(db_path=db_path, league_id=LeagueId.NBA, game_ids=["  "]) == {}

    repo = StatsHistoryRepository(db_path)
    repo.upsert_games(
        league_id=LeagueId.NBA,
        games=[_make_game(league_id=LeagueId.NBA, game_id="nba_1")],
    )
    repo.upsert_games(
        league_id=LeagueId.EUROLEAGUE,
        games=[
            _make_game(
                league_id=LeagueId.EUROLEAGUE,
                game_id="el_1",
                home_team_id="1",
                home_team_name="Real Madrid",
                away_team_id="2",
                away_team_name="FC Barcelona",
            )
        ],
    )
    found = get_games_by_ids(
        db_path=db_path,
        league_id=LeagueId.NBA,
        game_ids=["nba_1", "el_1", "nba_1"],
    )
    assert list(found.keys()) == ["nba_1"]


def test_t01_five_outcomes_quarters_skips_dry_run_all_verdicts_and_idempotency(
    tmp_path: Path,
) -> None:
    missing_db = tmp_path / "none.db"
    dry_empty = auto_settle_league_signals(
        db_path=missing_db,
        league_id=LeagueId.NBA,
        as_of_utc=SETTLE_NOW,
        dry_run=True,
    )
    assert dry_empty.open_inspected == 0
    assert not missing_db.exists()

    db_path = tmp_path / "settle.db"
    stats_repo = StatsHistoryRepository(db_path)
    paper_repo = PaperTradingRepository(db_path)

    # Games: margin +7 (112-105), total 217; margin +4 (104-100); scheduled; cancelled; postponed; tie; pre-tipoff
    stats_repo.upsert_games(
        league_id=LeagueId.NBA,
        games=[
            _make_game(game_id="g_win", home_score=112, away_score=105),  # +7
            _make_game(game_id="g_hwin", home_score=112, away_score=105),  # +7 vs -6.75 -> half win
            _make_game(game_id="g_push", home_score=112, away_score=105),  # +7 vs -7.0 -> push
            _make_game(game_id="g_hloss", home_score=112, away_score=105),  # +7 vs -7.25 -> half loss
            _make_game(game_id="g_loss", home_score=112, away_score=105),  # +7 vs -8.5 -> loss
            _make_game(game_id="g_sched", status=GameStatus.SCHEDULED, home_score=None, away_score=None),
            _make_game(game_id="g_canc", status=GameStatus.CANCELLED, home_score=None, away_score=None),
            _make_game(game_id="g_post", status=GameStatus.POSTPONED, home_score=None, away_score=None),
            _make_game(game_id="g_future", tipoff_utc=SETTLE_NOW + timedelta(hours=2), home_score=110, away_score=100),
        ],
    )
    # Force an invalid FINAL tie row directly in SQLite (GameRecord validator rejects ties on normal upsert).
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        INSERT INTO games (
            league_id, game_id, season, tipoff_utc, status,
            home_team_id, home_team_name, away_team_id, away_team_name,
            is_neutral_site, home_score, away_score, overtime_periods, updated_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "nba",
            "g_tie",
            "2026-2027",
            TIPOFF_PAST.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "final",
            "132",
            "Boston Celtics",
            "145",
            "Los Angeles Lakers",
            0,
            100,
            100,
            0,
            SETTLE_NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        ),
    )
    conn.commit()
    conn.close()

    paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id="g_win", line=-4.5))
    paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id="g_hwin", line=-6.75))
    paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id="g_push", line=-7.0))
    paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id="g_hloss", line=-7.25))
    paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id="g_loss", line=-8.5))
    paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id="g_missing", line=-4.5))
    paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id="g_sched", line=-4.5))
    paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id="g_canc", line=-4.5))
    paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id="g_post", line=-4.5))
    paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id="g_tie", line=-4.5))
    paper_repo.insert_signal(
        LeagueId.NBA,
        _make_signal(
            game_id="g_future",
            tipoff_utc=SETTLE_NOW + timedelta(hours=2),
            line=-4.5,
        ),
    )
    review_sig = paper_repo.insert_signal(
        LeagueId.NBA,
        _make_signal(game_id="g_win", line=-3.5, verdict=SignalVerdict.REVISION_MANUAL),
    )

    # E07: Dry-run writes zero rows in SQLite
    dry_report = auto_settle_league_signals(
        db_path=db_path,
        league_id=LeagueId.NBA,
        as_of_utc=SETTLE_NOW,
        dry_run=True,
    )
    assert dry_report.settled_count == 0
    assert dry_report.would_settle_count == 5
    assert dry_report.skipped_missing_game == 1
    assert dry_report.skipped_not_final == 1
    assert dry_report.skipped_cancelled_or_postponed == 2
    assert dry_report.skipped_invalid_or_causal == 2
    outcomes = {item.game_id: item.outcome for item in dry_report.items if item.action == "would_settle"}
    assert outcomes == {
        "g_win": SettlementOutcome.WIN,
        "g_hwin": SettlementOutcome.HALF_WIN,
        "g_push": SettlementOutcome.PUSH,
        "g_hloss": SettlementOutcome.HALF_LOSS,
        "g_loss": SettlementOutcome.LOSS,
    }
    assert all(
        s.settled_at_utc is None
        for s in paper_repo.list_signals(
            league_id=LeagueId.NBA,
            as_of_utc=SETTLE_NOW + timedelta(seconds=1),
            limit=200,
        )
    )

    # Default settles only APROBAR (review_sig remains OPEN)
    live_report = auto_settle_league_signals(
        db_path=db_path,
        league_id=LeagueId.NBA,
        as_of_utc=SETTLE_NOW,
    )
    assert live_report.settled_count == 5
    assert len(live_report.warnings) == 3  # cancelled, postponed, tie
    assert review_sig.signal_id is not None
    assert paper_repo.get_signal_by_id(LeagueId.NBA, review_sig.signal_id).settled_at_utc is None

    # E01: Second execution is strictly idempotent (settled_count == 0)
    second_report = auto_settle_league_signals(
        db_path=db_path,
        league_id=LeagueId.NBA,
        as_of_utc=SETTLE_NOW,
    )
    assert second_report.settled_count == 0

    # --all-verdicts settles the REVISION_MANUAL signal
    all_report = auto_settle_league_signals(
        db_path=db_path,
        league_id=LeagueId.NBA,
        as_of_utc=SETTLE_NOW,
        include_all_verdicts=True,
    )
    assert all_report.settled_count == 1
    assert paper_repo.get_signal_by_id(LeagueId.NBA, review_sig.signal_id).settled_at_utc == SETTLE_NOW

    # Re-run at exact same SETTLE_NOW triggers SignalAlreadySettledError idempotency (already_settled == 6)
    same_ts_again = auto_settle_league_signals(
        db_path=db_path,
        league_id=LeagueId.NBA,
        as_of_utc=SETTLE_NOW,
        include_all_verdicts=True,
    )
    assert same_ts_again.settled_count == 0
    assert same_ts_again.already_settled == 6

    # Re-run 1us later sees only the 6 genuinely skipped open signals
    later_again = auto_settle_league_signals(
        db_path=db_path,
        league_id=LeagueId.NBA,
        as_of_utc=SETTLE_NOW + timedelta(microseconds=1),
        include_all_verdicts=True,
    )
    assert later_again.settled_count == 0
    assert later_again.open_inspected == 6


def test_t01_e06_pagination_over_200_open_signals(tmp_path: Path) -> None:
    db_path = tmp_path / "pag.db"
    stats_repo = StatsHistoryRepository(db_path)
    paper_repo = PaperTradingRepository(db_path)
    games = [_make_game(game_id=f"g_{i:03d}") for i in range(205)]
    stats_repo.upsert_games(league_id=LeagueId.NBA, games=games)
    for i in range(205):
        paper_repo.insert_signal(LeagueId.NBA, _make_signal(game_id=f"g_{i:03d}"))

    report = auto_settle_league_signals(
        db_path=db_path,
        league_id=LeagueId.NBA,
        as_of_utc=SETTLE_NOW,
    )
    assert report.open_inspected == 205
    assert report.settled_count == 205


def test_t02_closing_odds_freeze_and_exact_clv(tmp_path: Path) -> None:
    db_path = tmp_path / "clv.db"
    stats_repo = StatsHistoryRepository(db_path)
    paper_repo = PaperTradingRepository(db_path)
    odds_repo = OddsSnapshotRepository(db_path)

    stats_repo.upsert_games(league_id=LeagueId.NBA, games=[_make_game(game_id="g_clv")])
    sig = paper_repo.insert_signal(
        LeagueId.NBA,
        _make_signal(game_id="g_clv", line=-4.5, decimal_odds=2.02),
    )
    odds_repo.save_snapshots(
        LeagueId.NBA,
        [
            _make_snapshot(
                game_id="g_clv",
                line=-4.5,
                fair_prob_a=0.525,
                fair_prob_b=0.475,
                fetched_at_utc=TIPOFF_PAST - timedelta(minutes=12),
            )
        ],
    )
    expected_clv = compute_clv_pct(decimal_odds=2.02, closing_fair_odds=1.0 / 0.525)

    # Dry-run previews CLV without freezing is_closing
    dry = auto_settle_league_signals(
        db_path=db_path, league_id=LeagueId.NBA, as_of_utc=SETTLE_NOW, dry_run=True
    )
    assert dry.clv_captured_count == 1
    assert dry.items[0].clv_pct == pytest.approx(expected_clv, abs=1e-9)
    assert odds_repo.get_closing_line(
        league_id=LeagueId.NBA,
        game_id="g_clv",
        tipoff_utc=TIPOFF_PAST,
        as_of_utc=SETTLE_NOW,
        market=MarketType.SPREAD,
        line=-4.5,
    ) is None

    # Live run freezes closing snapshot and stores exact CLV
    live = auto_settle_league_signals(
        db_path=db_path, league_id=LeagueId.NBA, as_of_utc=SETTLE_NOW
    )
    assert live.settled_count == 1
    assert live.clv_captured_count == 1
    assert live.items[0].clv_pct == pytest.approx(expected_clv, abs=1e-9)
    assert sig.signal_id is not None
    stored = paper_repo.get_signal_by_id(LeagueId.NBA, sig.signal_id)
    assert stored.clv_pct == pytest.approx(expected_clv, abs=1e-9)
    assert odds_repo.get_closing_line(
        league_id=LeagueId.NBA,
        game_id="g_clv",
        tipoff_utc=TIPOFF_PAST,
        as_of_utc=SETTLE_NOW,
        market=MarketType.SPREAD,
        line=-4.5,
    ) is not None


def test_t03_capture_closing_odds_window_cap_mock_redaction_and_post_tipoff(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "capture.db"
    nba_cfg = load_league_config(LeagueId.NBA)
    stats_repo = StatsHistoryRepository(db_path)
    paper_repo = PaperTradingRepository(db_path)
    odds_repo = OddsSnapshotRepository(db_path)

    now_pre = datetime(2026, 12, 23, 18, 40, 0, tzinfo=timezone.utc)
    tipoff_in = now_pre + timedelta(minutes=20)
    tipoff_far = now_pre + timedelta(hours=3)
    stats_repo.upsert_games(
        league_id=LeagueId.NBA,
        games=[
            _make_game(
                game_id="g_in",
                tipoff_utc=tipoff_in,
                status=GameStatus.SCHEDULED,
                home_score=None,
                away_score=None,
                updated_at_utc=now_pre,
            ),
            _make_game(
                game_id="g_far",
                tipoff_utc=tipoff_far,
                status=GameStatus.SCHEDULED,
                home_score=None,
                away_score=None,
                updated_at_utc=now_pre,
            ),
        ],
    )
    paper_repo.insert_signal(
        LeagueId.NBA,
        _make_signal(game_id="g_far", as_of_utc=BASE_AS_OF, tipoff_utc=tipoff_far),
    )

    # Invalid window validation
    with pytest.raises(ValueError, match="window_minutes"):
        capture_closing_odds_for_league(
            env_settings=_make_env(db_path),
            league_config=nba_cfg,
            as_of_utc=now_pre,
            window_minutes=2,
        )

    # E08: No games inside window -> 0 HTTP calls
    no_win = capture_closing_odds_for_league(
        env_settings=_make_env(db_path),
        league_config=nba_cfg,
        as_of_utc=now_pre,
        window_minutes=30,
        clock_fn=lambda: now_pre,
    )
    assert no_win.games_in_window == 0
    assert no_win.http_calls_made == 0

    # Add signal inside window
    sig_in = paper_repo.insert_signal(
        LeagueId.NBA,
        _make_signal(game_id="g_in", as_of_utc=BASE_AS_OF, tipoff_utc=tipoff_in, line=-5.5),
    )

    # E09: MOCK_MODE=true without from_cache_only blocks outbound call
    with pytest.raises(LiveModeRequiredError):
        capture_closing_odds_for_league(
            env_settings=_make_env(db_path, mock_mode=True),
            league_config=nba_cfg,
            as_of_utc=now_pre,
            clock_fn=lambda: now_pre,
        )

    # --from-cache-only with empty cache fails closed
    with pytest.raises(CacheEntryNotFoundError):
        capture_closing_odds_for_league(
            env_settings=_make_env(db_path, mock_mode=True),
            league_config=nba_cfg,
            as_of_utc=now_pre,
            from_cache_only=True,
            clock_fn=lambda: now_pre,
        )

    # Live call: exactly 1 HTTP request, saves snapshots
    calls: list[str] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url.path))
        return httpx.Response(
            200,
            text=_odds_api_payload(
                event_id="evt-in",
                home_team="Boston Celtics",
                away_team="Los Angeles Lakers",
                commence_time=tipoff_in,
                last_update=now_pre - timedelta(minutes=2),
                spread_home_line=-5.5,
            ),
        )

    rep_live = capture_closing_odds_for_league(
        env_settings=_make_env(db_path),
        league_config=nba_cfg,
        as_of_utc=now_pre,
        transport=httpx.MockTransport(_ok_handler),
        clock_fn=lambda: now_pre,
    )
    assert len(calls) == 1
    assert rep_live.http_calls_made == 1
    assert rep_live.snapshots_saved > 0
    assert rep_live.games_in_window == 1

    # Fresh snapshot present -> second call makes 0 HTTP requests
    rep_skip = capture_closing_odds_for_league(
        env_settings=_make_env(db_path),
        league_config=nba_cfg,
        as_of_utc=now_pre + timedelta(minutes=2),
        transport=httpx.MockTransport(_ok_handler),
        clock_fn=lambda: now_pre + timedelta(minutes=2),
    )
    assert len(calls) == 1
    assert rep_skip.http_calls_made == 0

    # force_refresh makes 1 fresh HTTP call
    rep_force = capture_closing_odds_for_league(
        env_settings=_make_env(db_path),
        league_config=nba_cfg,
        as_of_utc=now_pre + timedelta(minutes=3),
        force_refresh=True,
        transport=httpx.MockTransport(_ok_handler),
        clock_fn=lambda: now_pre + timedelta(minutes=3),
    )
    assert len(calls) == 2
    assert rep_force.http_calls_made == 1

    # from_cache_only succeeds with cached response (0 HTTP)
    cache_only_db = tmp_path / "cache_only.db"
    StatsHistoryRepository(cache_only_db).upsert_games(
        league_id=LeagueId.NBA,
        games=[_make_game(game_id="g_in", tipoff_utc=tipoff_in, status=GameStatus.SCHEDULED, home_score=None, away_score=None, updated_at_utc=now_pre)],
    )
    PaperTradingRepository(cache_only_db).insert_signal(
        LeagueId.NBA, _make_signal(game_id="g_in", as_of_utc=BASE_AS_OF, tipoff_utc=tipoff_in, line=-5.5)
    )
    cache_store = SQLiteCacheStore(cache_only_db)
    ep = f"/v4/sports/{nba_cfg.odds_api_sport_key}/odds"
    ckey, cparams = cache_store.build_cache_key(
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint=ep,
        sanitized_params={
            "dateFormat": "iso",
            "markets": "spreads,totals",
            "oddsFormat": "decimal",
            "regions": "eu,us",
        },
    )
    cache_store.set_cached(
        cache_key=ckey,
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint=ep,
        params_canonical_json=cparams,
        payload_json=_odds_api_payload(
            event_id="evt-in",
            home_team="Boston Celtics",
            away_team="Los Angeles Lakers",
            commence_time=tipoff_in,
            last_update=now_pre - timedelta(minutes=2),
            spread_home_line=-5.5,
        ),
        fetched_at_utc=now_pre - timedelta(minutes=2),
        ttl_seconds=nba_cfg.cache_ttl_seconds,
    )
    rep_co = capture_closing_odds_for_league(
        env_settings=_make_env(cache_only_db, mock_mode=True),
        league_config=nba_cfg,
        as_of_utc=now_pre,
        from_cache_only=True,
        clock_fn=lambda: now_pre,
    )
    assert rep_co.http_calls_made == 0
    assert rep_co.snapshots_saved > 0

    # E14: Post-tipoff snapshot must never be frozen or used
    odds_repo.save_snapshots(
        LeagueId.NBA,
        [
            _make_snapshot(
                game_id="g_in",
                odds_event_id="evt-post",
                line=-9.5,
                commence_time_utc=tipoff_in,
                fetched_at_utc=tipoff_in + timedelta(minutes=5),
                last_update_utc=tipoff_in + timedelta(minutes=4),
            )
        ],
    )
    post_tipoff = tipoff_in + timedelta(minutes=15)
    rep_phase2 = capture_closing_odds_for_league(
        env_settings=_make_env(db_path),
        league_config=nba_cfg,
        as_of_utc=post_tipoff,
        clock_fn=lambda: post_tipoff,
    )
    assert rep_phase2.http_calls_made == 0
    assert rep_phase2.lines_frozen_count == 1
    assert odds_repo.get_closing_line(
        league_id=LeagueId.NBA,
        game_id="g_in",
        tipoff_utc=tipoff_in,
        as_of_utc=post_tipoff,
        market=MarketType.SPREAD,
        line=-9.5,
    ) is None
    assert sig_in.signal_id is not None

    # E10: Hard cap reached blocks outbound call (exit code 2 in CLI)
    cap_db = tmp_path / "cap.db"
    StatsHistoryRepository(cap_db).upsert_games(
        league_id=LeagueId.NBA,
        games=[_make_game(game_id="g_cap", tipoff_utc=tipoff_in, status=GameStatus.SCHEDULED, home_score=None, away_score=None, updated_at_utc=now_pre)],
    )
    PaperTradingRepository(cap_db).insert_signal(
        LeagueId.NBA, _make_signal(game_id="g_cap", as_of_utc=BASE_AS_OF, tipoff_utc=tipoff_in)
    )
    cap_store = SQLiteCacheStore(cap_db)
    uid = cap_store.reserve_api_call(
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint=ep,
        now_utc=now_pre,
        daily_limit=1,
    )
    assert uid is not None
    cap_store.finalize_api_call(usage_id=uid, http_status=200, outcome="OK")
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    code = pipeline_main(
        [
            "capture-closing-odds",
            "--league",
            "nba",
            "--as-of-utc",
            now_pre.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--db",
            str(cap_db),
            "--json",
        ],
        env_settings=_make_env(cap_db, daily_odds_limit=1),
        transport=httpx.MockTransport(lambda _r: pytest.fail("Should not hit network")),
        clock_fn=lambda: now_pre,
        stdout=out_buf,
        stderr=err_buf,
    )
    assert code == 2
    parsed_cap = ClosingOddsCaptureReport.model_validate_json(out_buf.getvalue())
    assert parsed_cap.hard_cap_blocked is True
    assert parsed_cap.http_calls_made == 0

    # E16: Secret ODDS_API_KEY redacted on upstream failure
    err_db = tmp_path / "err_secret.db"
    StatsHistoryRepository(err_db).upsert_games(
        league_id=LeagueId.NBA,
        games=[_make_game(game_id="g_err", tipoff_utc=tipoff_in, status=GameStatus.SCHEDULED, home_score=None, away_score=None, updated_at_utc=now_pre)],
    )
    PaperTradingRepository(err_db).insert_signal(
        LeagueId.NBA, _make_signal(game_id="g_err", as_of_utc=BASE_AS_OF, tipoff_utc=tipoff_in)
    )
    out_e = io.StringIO()
    err_e = io.StringIO()
    code_e = pipeline_main(
        [
            "capture-closing-odds",
            "--league",
            "nba",
            "--as-of-utc",
            now_pre.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--db",
            str(err_db),
        ],
        env_settings=_make_env(err_db),
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(500, text=f"bad apiKey={SECRET_ODDS_KEY}")
        ),
        clock_fn=lambda: now_pre,
        stdout=out_e,
        stderr=err_e,
    )
    assert code_e == 3
    assert SECRET_ODDS_KEY not in err_e.getvalue()
    assert SECRET_ODDS_KEY not in out_e.getvalue()


def test_t04_line_movement_math_consensus_alternate_and_no_synthetic_clv(
    tmp_path: Path,
) -> None:
    # Pure directional math (E11, E12, E13)
    d_home = compute_line_move_favorable_pts(
        market=MarketType.SPREAD, selection=Selection.HOME, line_taken=-4.5, closing_selection_line=-6.0
    )
    assert d_home == pytest.approx(1.5)
    assert classify_line_movement(d_home) is LineMovementDirection.FAVORABLE

    d_away = compute_line_move_favorable_pts(
        market=MarketType.SPREAD, selection=Selection.AWAY, line_taken=4.5, closing_selection_line=3.0
    )
    assert d_away == pytest.approx(1.5)
    assert classify_line_movement(d_away) is LineMovementDirection.FAVORABLE

    d_over_bad = compute_line_move_favorable_pts(
        market=MarketType.TOTAL, selection=Selection.OVER, line_taken=220.5, closing_selection_line=218.5
    )
    assert d_over_bad == pytest.approx(-2.0)
    assert classify_line_movement(d_over_bad) is LineMovementDirection.UNFAVORABLE

    d_under_good = compute_line_move_favorable_pts(
        market=MarketType.TOTAL, selection=Selection.UNDER, line_taken=220.5, closing_selection_line=218.5
    )
    assert d_under_good == pytest.approx(2.0)
    assert classify_line_movement(d_under_good) is LineMovementDirection.FAVORABLE

    assert classify_line_movement(0.0) is LineMovementDirection.FLAT
    assert classify_line_movement(None) is LineMovementDirection.UNAVAILABLE

    # Empty/missing DB returns clean empty response
    missing_resp = compute_league_line_movements(
        db_path=tmp_path / "does_not_exist.db",
        league_id=LeagueId.NBA,
        as_of_utc=SETTLE_NOW,
    )
    assert missing_resp.movements == ()

    db_path = tmp_path / "mv.db"
    paper_repo = PaperTradingRepository(db_path)
    odds_repo = OddsSnapshotRepository(db_path)

    s_home = paper_repo.insert_signal(
        LeagueId.NBA,
        _make_signal(game_id="g_move", market=MarketType.SPREAD, selection=Selection.HOME, line=-4.5),
    )
    s_over = paper_repo.insert_signal(
        LeagueId.NBA,
        _make_signal(game_id="g_tot", market=MarketType.TOTAL, selection=Selection.OVER, line=220.5),
    )
    s_alt = paper_repo.insert_signal(
        LeagueId.NBA,
        _make_signal(
            game_id="g_alt",
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-7.5,
            is_alternate=True,
        ),
    )
    s_none = paper_repo.insert_signal(
        LeagueId.NBA,
        _make_signal(game_id="g_none", market=MarketType.SPREAD, selection=Selection.HOME, line=-2.5),
    )

    odds_repo.save_snapshots(
        LeagueId.NBA,
        [
            # Sharp closing moved -4.5 -> -6.0 (no snapshot at -4.5 => clv_pct MUST be None!)
            _make_snapshot(game_id="g_move", market=MarketType.SPREAD, line=-6.0, bookmaker_key="pinnacle", is_sharp=True),
            # Consensus only (no sharp) for totals moved 220.5 -> 218.5
            _make_snapshot(game_id="g_tot", market=MarketType.TOTAL, line=218.5, bookmaker_key="fanduel", is_sharp=False),
            _make_snapshot(game_id="g_tot", market=MarketType.TOTAL, line=218.5, bookmaker_key="draftkings", is_sharp=False),
            # Alternate exact match
            _make_snapshot(game_id="g_alt", market=MarketType.SPREAD, is_alternate=True, line=-7.5, bookmaker_key="pinnacle", is_sharp=True, fair_prob_a=0.42, fair_prob_b=0.58),
            # Post-tipoff snapshot for g_none must be ignored
            _make_snapshot(game_id="g_none", market=MarketType.SPREAD, line=-5.5, fetched_at_utc=TIPOFF_PAST + timedelta(minutes=1), last_update_utc=TIPOFF_PAST),
        ],
    )

    resp = compute_league_line_movements(
        db_path=db_path,
        league_id=LeagueId.NBA,
        as_of_utc=SETTLE_NOW,
    )
    by_id = {m.signal_id: m for m in resp.movements}
    assert s_home.signal_id is not None and s_over.signal_id is not None
    assert s_alt.signal_id is not None and s_none.signal_id is not None

    mh = by_id[s_home.signal_id]
    assert mh.closing_line == pytest.approx(-6.0)
    assert mh.line_move_favorable_pts == pytest.approx(1.5)
    assert mh.direction is LineMovementDirection.FAVORABLE
    assert mh.clv_pct is None
    assert mh.closing_reference_bookmaker == "pinnacle"

    mo = by_id[s_over.signal_id]
    assert mo.closing_line == pytest.approx(218.5)
    assert mo.line_move_favorable_pts == pytest.approx(-2.0)
    assert mo.direction is LineMovementDirection.UNFAVORABLE
    assert mo.closing_reference_bookmaker == "consensus"
    assert mo.clv_pct is None

    ma = by_id[s_alt.signal_id]
    assert ma.clv_pct is not None
    assert ma.direction is LineMovementDirection.FLAT

    mn = by_id[s_none.signal_id]
    assert mn.direction is LineMovementDirection.UNAVAILABLE
    assert mn.closing_line is None


def test_t05_t06_daily_sync_order_degradation_and_cli_json_text(tmp_path: Path) -> None:
    db_path = tmp_path / "daily.db"
    nba_cfg = load_league_config(LeagueId.NBA)
    now_sync = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
    yesterday_game = _make_game(
        game_id="g_prev",
        tipoff_utc=now_sync - timedelta(hours=10),
        status=GameStatus.FINAL,
        home_score=115,
        away_score=102,
        updated_at_utc=now_sync - timedelta(hours=7),
    )
    StatsHistoryRepository(db_path).upsert_games(league_id=LeagueId.NBA, games=[yesterday_game])
    PaperTradingRepository(db_path).insert_signal(
        LeagueId.NBA,
        _make_signal(
            game_id="g_prev",
            as_of_utc=now_sync - timedelta(hours=12),
            tipoff_utc=now_sync - timedelta(hours=10),
            line=-5.5,
        ),
    )

    odds_hosts_hit: list[str] = []

    def _empty_espn_handler(request: httpx.Request) -> httpx.Response:
        if "the-odds-api.com" in str(request.url.host):
            odds_hosts_hit.append(str(request.url.host))
        if request.url.path == ESPN_SCOREBOARD_ENDPOINT:
            return httpx.Response(200, text='{"events": []}')
        return httpx.Response(503, text="unavailable")

    # E15: When history fails with 503, settle-signals & Go-Live Gate STILL run -> exit code 2
    def _failing_history_handler(request: httpx.Request) -> httpx.Response:
        if "the-odds-api.com" in str(request.url.host):
            odds_hosts_hit.append(str(request.url.host))
        return httpx.Response(503, text="upstream down")

    out_deg = io.StringIO()
    err_deg = io.StringIO()
    code_deg = pipeline_main(
        [
            "daily-sync",
            "--league",
            "nba",
            "--season",
            "2026-2027",
            "--history-days",
            "2",
            "--schedule-days",
            "1",
            "--db",
            str(db_path),
            "--json",
        ],
        env_settings=_make_env(db_path),
        transport=httpx.MockTransport(_failing_history_handler),
        clock_fn=lambda: now_sync,
        stdout=out_deg,
        stderr=err_deg,
    )
    assert code_deg == 2
    daily_deg = DailySyncReport.model_validate_json(out_deg.getvalue())
    assert daily_deg.partial is True
    assert daily_deg.closing_report is None
    assert len(odds_hosts_hit) == 0  # The Odds API NOT called without --capture-closing
    assert daily_deg.settlement_report.settled_count == 1
    assert daily_deg.go_live_progress.settled_approved_signals == 1
    assert daily_deg.go_live_progress.min_signals_required == 200
    assert daily_deg.go_live_progress.readiness_status.value == "EN_PRUEBAS"

    # Healthy daily-sync with text output returns 0
    out_ok = io.StringIO()
    err_ok = io.StringIO()
    code_ok = pipeline_main(
        [
            "daily-sync",
            "--league",
            "nba",
            "--season",
            "2026-2027",
            "--history-days",
            "2",
            "--schedule-days",
            "1",
            "--db",
            str(db_path),
        ],
        env_settings=_make_env(db_path),
        transport=httpx.MockTransport(_empty_espn_handler),
        clock_fn=lambda: now_sync,
        stdout=out_ok,
        stderr=err_ok,
    )
    assert code_ok == 0
    assert "[DAILY-SYNC nba 2026-2027]" in out_ok.getvalue()
    assert "Go-Live Gate: EN_PRUEBAS (1/200" in out_ok.getvalue()

    # settle-signals CLI text and --json
    out_s = io.StringIO()
    err_s = io.StringIO()
    assert pipeline_main(
        [
            "settle-signals",
            "--league",
            "nba",
            "--as-of-utc",
            now_sync.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--db",
            str(db_path),
            "--json",
        ],
        env_settings=_make_env(db_path),
        clock_fn=lambda: now_sync,
        stdout=out_s,
        stderr=err_s,
    ) == 0
    assert AutoSettleReport.model_validate_json(out_s.getvalue()).settled_count == 0

    out_st = io.StringIO()
    assert pipeline_main(
        [
            "settle-signals",
            "--league",
            "nba",
            "--as-of-utc",
            now_sync.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--dry-run",
            "--db",
            str(db_path),
        ],
        env_settings=_make_env(db_path),
        clock_fn=lambda: now_sync,
        stdout=out_st,
        stderr=io.StringIO(),
    ) == 0
    assert "[SETTLE nba DRY-RUN]" in out_st.getvalue()

    # capture-closing-odds text output
    out_ct = io.StringIO()
    assert pipeline_main(
        [
            "capture-closing-odds",
            "--league",
            "nba",
            "--as-of-utc",
            now_sync.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--db",
            str(db_path),
        ],
        env_settings=_make_env(db_path),
        clock_fn=lambda: now_sync,
        stdout=out_ct,
        stderr=io.StringIO(),
    ) == 0
    assert "[CLOSING nba]" in out_ct.getvalue()

    # run_daily_sync validation and --capture-closing with 0 games in window
    with pytest.raises(LiveModeRequiredError):
        run_daily_sync(
            env_settings=_make_env(db_path, mock_mode=True),
            league_config=nba_cfg,
            season="2026-2027",
            clock_fn=lambda: now_sync,
        )
    with_closing = run_daily_sync(
        env_settings=_make_env(db_path),
        league_config=nba_cfg,
        season="2026-2027",
        history_days=1,
        schedule_days=1,
        capture_closing=True,
        transport=httpx.MockTransport(_empty_espn_handler),
        clock_fn=lambda: now_sync,
    )
    assert with_closing.closing_report is not None
    assert with_closing.closing_report.http_calls_made == 0
    assert with_closing.partial is False
    assert len(odds_hosts_hit) == 0
    assert THE_ODDS_API_BASE_URL.startswith("https://")
    assert CLOSING_WINDOW == timedelta(minutes=30)


def test_daily_sync_provider_branches_validation_and_hard_caps(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ds_extra.db"
    nba_cfg = load_league_config(LeagueId.NBA)
    el_cfg = load_league_config(LeagueId.EUROLEAGUE)
    now_sync = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)

    from backend.adapters import AdapterValidationError, UnsupportedProviderForLeagueError

    with pytest.raises(AdapterValidationError):
        run_daily_sync(
            env_settings=_make_env(db_path),
            league_config=nba_cfg,
            season="2026-2027",
            history_days=0,
            clock_fn=lambda: now_sync,
        )
    with pytest.raises(AdapterValidationError):
        run_daily_sync(
            env_settings=_make_env(db_path),
            league_config=nba_cfg,
            season="2026-2027",
            schedule_days=0,
            clock_fn=lambda: now_sync,
        )
    with pytest.raises(AdapterValidationError):
        run_daily_sync(
            env_settings=_make_env(db_path),
            league_config=nba_cfg,
            season="2026-2027",
            max_calls=0,
            clock_fn=lambda: now_sync,
        )
    with pytest.raises(UnsupportedProviderForLeagueError):
        run_daily_sync(
            env_settings=_make_env(db_path),
            league_config=el_cfg,
            season="2026-2027",
            provider="espn",
            clock_fn=lambda: now_sync,
        )

    # Hard cap hit on ESPN daily-sync degrades cleanly (partial=True, hard_cap_blocked=True)
    cap_db = tmp_path / "ds_cap.db"
    cap_store = SQLiteCacheStore(cap_db)
    uid = cap_store.reserve_api_call(
        provider=ExternalProvider.NBA_API,
        sanitized_endpoint=ESPN_SCOREBOARD_ENDPOINT,
        now_utc=now_sync,
        daily_limit=1,
    )
    assert uid is not None
    cap_store.finalize_api_call(usage_id=uid, http_status=200, outcome="OK")
    rep_cap = run_daily_sync(
        env_settings=_make_env(cap_db, daily_nba_limit=1),
        league_config=nba_cfg,
        season="2026-2027",
        history_days=1,
        schedule_days=1,
        transport=httpx.MockTransport(lambda _r: pytest.fail("Should not call network")),
        clock_fn=lambda: now_sync,
    )
    assert rep_cap.partial is True
    assert rep_cap.hard_cap_blocked is True

    # Non-NBA daily-sync uses api_basketball and degrades cleanly without aborting
    el_db = tmp_path / "ds_el.db"
    rep_el = run_daily_sync(
        env_settings=_make_env(el_db),
        league_config=el_cfg,
        season="2026-2027",
        from_cache_only=True,
        clock_fn=lambda: now_sync,
    )
    assert rep_el.partial is True
    assert rep_el.settlement_report.settled_count == 0
    assert len(rep_el.warnings) >= 2

    # nba_api provider route hits MockTransport cleanly and handles empty payload
    nba_api_db = tmp_path / "ds_nba_api.db"
    rep_nba_api = run_daily_sync(
        env_settings=_make_env(nba_api_db),
        league_config=nba_cfg,
        season="2026-2027",
        provider="nba_api",
        from_cache_only=True,
        clock_fn=lambda: now_sync,
    )
    assert rep_nba_api.partial is True
    assert rep_nba_api.history_report is None

    # capture_closing=True when odds cache is missing under from_cache_only degrades cleanly
    cc_db = tmp_path / "ds_cc.db"
    tipoff_in = now_sync + timedelta(minutes=15)
    StatsHistoryRepository(cc_db).upsert_games(
        league_id=LeagueId.NBA,
        games=[
            _make_game(
                game_id="g_cc",
                tipoff_utc=tipoff_in,
                status=GameStatus.SCHEDULED,
                home_score=None,
                away_score=None,
                updated_at_utc=now_sync,
            )
        ],
    )
    PaperTradingRepository(cc_db).insert_signal(
        LeagueId.NBA,
        _make_signal(game_id="g_cc", as_of_utc=now_sync - timedelta(minutes=5), tipoff_utc=tipoff_in),
    )
    rep_cc = run_daily_sync(
        env_settings=_make_env(cc_db, mock_mode=True),
        league_config=nba_cfg,
        season="2026-2027",
        history_days=1,
        schedule_days=1,
        from_cache_only=True,
        capture_closing=True,
        clock_fn=lambda: now_sync,
    )
    assert rep_cc.partial is True
    assert rep_cc.closing_report is None

