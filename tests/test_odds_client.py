"""Comprehensive test suite for Spec 04 (backend/odds): T01-T08 and E01-E24."""

from __future__ import annotations

import ast
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import json
import logging
import math
from pathlib import Path
import socket
import traceback

import httpx
from pydantic import SecretStr, ValidationError
import pytest

from backend.adapters import (
    EnvSettings,
    ExternalProvider,
    GameRecord,
    GameStatus,
    HttpClientConfig,
    SQLiteCacheStore,
    connect_sqlite,
    format_utc_iso,
)
from backend.core_math import (
    DevigInput,
    DevigMethod,
    MarketType,
    Selection,
    devig,
)
from backend.leagues import LeagueId, load_league_config
from backend.odds import (
    CLOSING_WINDOW,
    DEFAULT_ODDS_FIXTURES_DIR,
    DEFAULT_TEAM_ALIASES,
    THE_ODDS_API_BASE_URL,
    AdapterValidationError,
    BestSideOffer,
    BookmakerMarketQuote,
    ClosingLineSnapshot,
    DailyHardCapExceededError,
    DataLeakageError,
    ExternalAPIError,
    FixtureLoadError,
    InvalidAsOfUtcError,
    LeagueIsolationError,
    MarketConsensus,
    MatchedGameOdds,
    MockOddsClient,
    NormalizedOddsEvent,
    OddsSnapshotRecord,
    OddsSnapshotRepository,
    OddsWarningCode,
    ReferenceSource,
    SecretConfigurationError,
    TheOddsApiClient,
    build_odds_client,
    match_odds_events_to_games,
    normalize_event_odds_payload,
    normalize_league_odds_payload,
    normalize_team_name,
    snapshots_from_matched_game,
)
from backend.odds.repository import _row_to_snapshot

REPO_ROOT = Path(__file__).resolve().parents[1]
STATS_FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "stats"
ODDS_PACKAGE_DIR = REPO_ROOT / "backend" / "odds"
SECRET_KEY = "SUPER_SECRET_ODDS_KEY_999"


@pytest.fixture(autouse=True)
def block_real_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent any real outbound network socket usage across the entire suite."""

    def _forbidden(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"Real socket access forbidden in tests: {args!r}")

    monkeypatch.setattr(socket, "socket", _forbidden)


class _ManualClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current = self.current + delta


def _load_stats_games(league_id: LeagueId) -> list[GameRecord]:
    raw = json.loads(
        (STATS_FIXTURES_DIR / league_id.value / "games.json").read_text(encoding="utf-8")
    )
    games: list[GameRecord] = []
    for item in raw:
        games.append(
            GameRecord(
                league_id=LeagueId(item["league_id"]),
                game_id=item["game_id"],
                season=item["season"],
                tipoff_utc=datetime.fromisoformat(
                    item["tipoff_utc"].replace("Z", "+00:00")
                ),
                status=GameStatus(item["status"]),
                home_team_id=item["home_team_id"],
                home_team_name=item["home_team_name"],
                away_team_id=item["away_team_id"],
                away_team_name=item["away_team_name"],
                is_neutral_site=item["is_neutral_site"],
                home_score=item["home_score"],
                away_score=item["away_score"],
                overtime_periods=item["overtime_periods"],
                updated_at_utc=datetime.fromisoformat(
                    item["updated_at_utc"].replace("Z", "+00:00")
                ),
            )
        )
    return games


def _make_event_dict(
    *,
    event_id: str = "ev-1",
    sport_key: str = "basketball_nba",
    commence_time: str = "2026-11-12T00:30:00Z",
    home_team: str = "Boston Celtics",
    away_team: str = "Los Angeles Lakers",
    bookmakers: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    if bookmakers is None:
        bookmakers = [
            {
                "key": "pinnacle",
                "title": "Pinnacle",
                "last_update": "2026-11-12T00:10:00Z",
                "markets": [
                    {
                        "key": "spreads",
                        "last_update": "2026-11-12T00:10:00Z",
                        "outcomes": [
                            {
                                "name": home_team,
                                "price": 1.94,
                                "point": -4.5,
                            },
                            {
                                "name": away_team,
                                "price": 1.96,
                                "point": 4.5,
                            },
                        ],
                    },
                    {
                        "key": "totals",
                        "last_update": "2026-11-12T00:10:00Z",
                        "outcomes": [
                            {"name": "Over", "price": 1.95, "point": 220.5},
                            {"name": "Under", "price": 1.95, "point": 220.5},
                        ],
                    },
                ],
            }
        ]
    return {
        "id": event_id,
        "sport_key": sport_key,
        "commence_time": commence_time,
        "home_team": home_team,
        "away_team": away_team,
        "bookmakers": bookmakers,
    }


def _make_snapshot(
    *,
    league_id: LeagueId = LeagueId.NBA,
    game_id: str = "nba-g1",
    odds_event_id: str = "ev-1",
    market: MarketType = MarketType.SPREAD,
    is_alternate: bool = False,
    line: float = -4.5,
    bookmaker_key: str = "pinnacle",
    bookmaker_title: str = "Pinnacle",
    is_sharp: bool = True,
    side_a_odds: float = 1.94,
    side_b_odds: float = 1.96,
    commence_time_utc: datetime | None = None,
    bookmaker_last_update_utc: datetime | None = None,
    fetched_at_utc: datetime | None = None,
    is_closing: bool = False,
    raw_market_json: str = '{"key":"spreads"}',
) -> OddsSnapshotRecord:
    tipoff = (
        datetime(2026, 11, 12, 0, 30, tzinfo=timezone.utc)
        if commence_time_utc is None
        else commence_time_utc
    )
    fetched = tipoff - timedelta(minutes=10) if fetched_at_utc is None else fetched_at_utc
    updated = (
        fetched - timedelta(minutes=1)
        if bookmaker_last_update_utc is None
        else bookmaker_last_update_utc
    )
    dv = devig(
        DevigInput(decimal_odds=(side_a_odds, side_b_odds), method=DevigMethod.POWER)
    )
    sel_a = Selection.HOME if market is MarketType.SPREAD else Selection.OVER
    sel_b = Selection.AWAY if market is MarketType.SPREAD else Selection.UNDER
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
        side_a_selection=sel_a,
        side_a_odds=side_a_odds,
        side_b_selection=sel_b,
        side_b_odds=side_b_odds,
        overround=dv.overround,
        devig_method=dv.method,
        fair_prob_a=dv.fair_probabilities[0],
        fair_prob_b=dv.fair_probabilities[1],
        fair_odds_a=dv.fair_odds[0],
        fair_odds_b=dv.fair_odds[1],
        commence_time_utc=tipoff,
        bookmaker_last_update_utc=updated,
        fetched_at_utc=fetched,
        is_closing=is_closing,
        raw_market_json=raw_market_json,
    )


def _make_game(
    *,
    league_id: LeagueId = LeagueId.NBA,
    game_id: str = "g-1",
    tipoff_utc: datetime | None = None,
    home_team_name: str = "Boston Celtics",
    away_team_name: str = "Los Angeles Lakers",
) -> GameRecord:
    tip = (
        datetime(2026, 11, 12, 0, 30, tzinfo=timezone.utc)
        if tipoff_utc is None
        else tipoff_utc
    )
    return GameRecord(
        league_id=league_id,
        game_id=game_id,
        season="2026-2027",
        tipoff_utc=tip,
        status=GameStatus.SCHEDULED,
        home_team_id="HOME",
        home_team_name=home_team_name,
        away_team_id="AWAY",
        away_team_name=away_team_name,
        is_neutral_site=False,
        home_score=None,
        away_score=None,
        overtime_periods=0,
        updated_at_utc=tip - timedelta(hours=12),
    )


def _live_env(tmp_path: Path, *, limit: int = 50) -> EnvSettings:
    return EnvSettings(
        mock_mode=False,
        odds_api_key=SecretStr(SECRET_KEY),
        daily_odds_api_limit=limit,
        sqlite_db_path=tmp_path / "engine.db",
    )


def _count_usage(db_path: Path) -> int:
    with connect_sqlite(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM api_usage_log WHERE provider = ?",
            (ExternalProvider.ODDS_API.value,),
        ).fetchone()
    return int(row["cnt"])


# ---------------------------------------------------------------------------
# T01: End-to-end MOCK_MODE=true across NBA, Euroleague, and NCAAB
# ---------------------------------------------------------------------------
def test_t01_end_to_end_mock_mode_all_leagues(tmp_path: Path) -> None:
    clock = _ManualClock(datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc))
    repo = OddsSnapshotRepository(tmp_path / "engine.db")
    env = EnvSettings(mock_mode=True, sqlite_db_path=tmp_path / "engine.db")
    client = build_odds_client(env_settings=env, clock_fn=clock)
    assert isinstance(client, MockOddsClient)
    assert DEFAULT_ODDS_FIXTURES_DIR.is_dir()

    cases = (
        (LeagueId.NBA, "odds-nba-g1"),
        (LeagueId.EUROLEAGUE, "odds-el-g1"),
        (LeagueId.NCAAB, "odds-ncaa-g1"),
    )
    for league_id, alt_event_id in cases:
        cfg = load_league_config(league_id)
        main_res = client.fetch_league_odds(league_config=cfg)
        assert main_res.from_cache is True
        assert main_res.is_stale is False
        assert main_res.hard_cap_blocked is False
        assert any(w.code is OddsWarningCode.MOCK_MODE_ACTIVE for w in main_res.warnings)
        assert len(main_res.data) == 2

        alt_res = client.fetch_event_alternate_odds(
            league_config=cfg, odds_event_id=alt_event_id
        )
        assert any(w.code is OddsWarningCode.MOCK_MODE_ACTIVE for w in alt_res.warnings)
        assert len(alt_res.data.markets) == 4
        assert all(m.is_alternate for m in alt_res.data.markets)

        if league_id is LeagueId.NCAAB:
            assert any(
                w.code is OddsWarningCode.SHARP_BOOKMAKER_UNAVAILABLE
                for w in main_res.warnings
            )
            uconn = next(e for e in main_res.data if e.odds_event_id == "odds-ncaa-g-future")
            assert all(
                m.reference_source is ReferenceSource.CONSENSUS for m in uconn.markets
            )

        games = _load_stats_games(league_id)
        batch = match_odds_events_to_games(
            league_config=cfg,
            odds_events=main_res.data,
            candidate_games=games,
        )
        assert len(batch.matched) == 2
        assert batch.unmatched_events == ()
        assert batch.ambiguous_events == ()

        snaps = [s for m in batch.matched for s in snapshots_from_matched_game(m)]
        inserted_first = repo.save_snapshots(league_id, snaps)
        inserted_second = repo.save_snapshots(league_id, snaps)
        assert inserted_first == len(snaps)
        assert inserted_second == 0
        assert repo.save_snapshots(league_id, ()) == 0

        loaded = repo.list_snapshots(
            league_id=league_id,
            as_of_utc=clock.current + timedelta(seconds=1),
        )
        assert len(loaded) == len(snaps)
        latest = repo.get_latest_market_snapshots(
            league_id=league_id,
            game_id=batch.matched[0].game.game_id,
            as_of_utc=clock.current + timedelta(seconds=1),
        )
        assert len(latest) > 0
        assert repo.db_path == tmp_path / "engine.db"


# ---------------------------------------------------------------------------
# T02: TheOddsApiClient via MockTransport, cache TTL, and api_usage_log
# ---------------------------------------------------------------------------
def test_t02_live_client_endpoints_cache_and_usage_log(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []
    league_payload = json.loads(
        (DEFAULT_ODDS_FIXTURES_DIR / "nba" / "odds.json").read_text(encoding="utf-8")
    )
    # Inject h2h market that must be silently ignored.
    league_payload[0]["bookmakers"][0]["markets"].append(
        {
            "key": "h2h",
            "last_update": "2026-11-12T00:10:00Z",
            "outcomes": [
                {"name": "Boston Celtics", "price": 1.55},
                {"name": "Los Angeles Lakers", "price": 2.55},
            ],
        }
    )
    alt_payload = json.loads(
        (DEFAULT_ODDS_FIXTURES_DIR / "nba" / "alternate_odds.json").read_text(
            encoding="utf-8"
        )
    )["odds-nba-g1"]

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/v4/sports/basketball_nba/odds":
            return httpx.Response(200, json=league_payload)
        if request.url.path == "/v4/sports/basketball_nba/events/odds-nba-g1/odds":
            return httpx.Response(200, json=alt_payload)
        return httpx.Response(404, json={"message": "not found"})

    clock = _ManualClock(datetime(2026, 11, 12, 0, 15, tzinfo=timezone.utc))
    env = _live_env(tmp_path)
    cfg = load_league_config(LeagueId.NBA)
    client = build_odds_client(
        env_settings=env,
        transport=httpx.MockTransport(_handler),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    assert isinstance(client, TheOddsApiClient)

    res_main = client.fetch_league_odds(league_config=cfg)
    assert res_main.from_cache is False
    assert len(res_main.data) == 2
    assert len(calls) == 1
    assert str(calls[0].url).startswith(f"{THE_ODDS_API_BASE_URL}/v4/sports/basketball_nba/odds")
    assert calls[0].url.params["markets"] == "spreads,totals"
    assert calls[0].url.params["regions"] == "eu,us"
    assert calls[0].url.params["oddsFormat"] == "decimal"
    assert calls[0].url.params["dateFormat"] == "iso"

    # Second call inside TTL served from SQLite cache.
    clock.advance(timedelta(seconds=cfg.cache_ttl_seconds - 10))
    res_cached = client.fetch_league_odds(league_config=cfg)
    assert res_cached.from_cache is True
    assert res_cached.is_stale is False
    assert len(calls) == 1

    # Verify half, integer, and quarter lines present in normalized payload.
    future = next(e for e in res_main.data if e.odds_event_id == "odds-nba-g-future")
    lines = {(m.market, m.is_alternate, m.line) for m in future.markets}
    assert (MarketType.SPREAD, False, -4.0) in lines
    assert (MarketType.SPREAD, True, -4.25) in lines
    assert (MarketType.TOTAL, False, 218.0) in lines

    # Alternate event endpoint on demand.
    res_alt = client.fetch_event_alternate_odds(
        league_config=cfg, odds_event_id="odds-nba-g1", regions="eu"
    )
    assert res_alt.from_cache is False
    assert calls[1].url.params["markets"] == "alternate_spreads,alternate_totals"
    assert calls[1].url.params["regions"] == "eu"
    assert len(res_alt.data.markets) == 4
    assert _count_usage(env.sqlite_db_path) == 2

    with connect_sqlite(env.sqlite_db_path) as conn:
        cache_rows = conn.execute(
            "SELECT fetched_at_utc, ttl_seconds, params_canonical_json, payload_json "
            "FROM http_response_cache"
        ).fetchall()
    assert len(cache_rows) == 2
    for row in cache_rows:
        assert int(row["ttl_seconds"]) == cfg.cache_ttl_seconds
        assert SECRET_KEY not in str(row["params_canonical_json"])
        assert SECRET_KEY not in str(row["payload_json"])
        assert len(str(row["fetched_at_utc"])) == 27

    # Input validation on live client.
    with pytest.raises(AdapterValidationError):
        client.fetch_league_odds(league_config=cfg, regions="   ")
    with pytest.raises(AdapterValidationError):
        client.fetch_event_alternate_odds(league_config=cfg, odds_event_id="  ")
    with pytest.raises(AdapterValidationError):
        client.fetch_event_alternate_odds(
            league_config=cfg, odds_event_id="odds-nba-g1", regions=""
        )
    with pytest.raises(SecretConfigurationError):
        TheOddsApiClient(
            http_client=build_odds_client(
                env_settings=env,
                transport=httpx.MockTransport(_handler),
            )._http_client,  # type: ignore[attr-defined]
            api_key=SecretStr("   "),
        )


# ---------------------------------------------------------------------------
# T03: Exact de-vigging, sharp priority, consensus fallback, best side tiebreak
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("method", [DevigMethod.POWER, DevigMethod.PROPORTIONAL])
def test_t03_devig_sharp_priority_and_best_offers(method: DevigMethod) -> None:
    cfg = load_league_config(LeagueId.NBA)
    fetched = datetime(2026, 11, 12, 0, 15, tzinfo=timezone.utc)
    payload = [
        _make_event_dict(
            bookmakers=[
                {
                    "key": "bookmaker",
                    "title": "Bookmaker",
                    "last_update": "2026-11-12T00:09:00Z",
                    "markets": [
                        {
                            "key": "spreads",
                            "outcomes": [
                                {"name": "Boston Celtics", "price": 1.98, "point": -4.5},
                                {"name": "Los Angeles Lakers", "price": 1.90, "point": 4.5},
                            ],
                        }
                    ],
                },
                {
                    "key": "circa",
                    "title": "Circa",
                    "last_update": "2026-11-12T00:10:00Z",
                    "markets": [
                        {
                            "key": "spreads",
                            "outcomes": [
                                {"name": "Boston Celtics", "price": 1.98, "point": -4.5},
                                {"name": "Los Angeles Lakers", "price": 1.94, "point": 4.5},
                            ],
                        }
                    ],
                },
                {
                    "key": "draftkings",
                    "title": "DraftKings",
                    "last_update": "2026-11-12T00:11:00Z",
                    "markets": [
                        {
                            "key": "spreads",
                            "outcomes": [
                                {"name": "Boston Celtics", "price": 1.98, "point": -4.5},
                                {"name": "Los Angeles Lakers", "price": 2.02, "point": 4.5},
                            ],
                        }
                    ],
                },
            ]
        )
    ]
    events, warnings = normalize_league_odds_payload(
        payload_json=json.dumps(payload),
        league_config=cfg,
        fetched_at_utc=fetched,
        devig_method=method,
    )
    assert warnings == ()
    spread = events[0].markets[0]
    assert spread.reference_source is ReferenceSource.SHARP_BOOKMAKER
    # Priority order: ("pinnacle", "circa", "bookmaker") -> circa beats bookmaker
    assert spread.reference_bookmaker_key == "circa"
    expected_circa = devig(DevigInput(decimal_odds=(1.98, 1.94), method=method))
    assert spread.reference_fair_prob_a == pytest.approx(expected_circa.fair_probabilities[0], abs=1e-15)
    assert spread.reference_fair_prob_b == pytest.approx(expected_circa.fair_probabilities[1], abs=1e-15)
    assert abs(spread.reference_fair_prob_a + spread.reference_fair_prob_b - 1.0) < 1e-12
    # Best side A tied at 1.98: sharp beats non-sharp, then alphabetical ('bookmaker' < 'circa').
    assert spread.best_side_a.bookmaker_key == "bookmaker"
    assert spread.best_side_b.bookmaker_key == "draftkings"
    assert spread.best_side_b.decimal_odds == 2.02
    for quote in spread.quotes:
        exp = devig(
            DevigInput(
                decimal_odds=(quote.side_a_odds, quote.side_b_odds),
                method=method,
            )
        )
        assert quote.devig == exp


# ---------------------------------------------------------------------------
# T04, E21, E22: Closing line capture, immutability, window, and consensus CLV
# ---------------------------------------------------------------------------
def test_t04_e21_e22_closing_line_capture_and_immutability(tmp_path: Path) -> None:
    repo = OddsSnapshotRepository(tmp_path / "clv.db")
    tipoff = datetime(2026, 11, 12, 0, 30, tzinfo=timezone.utc)

    # E21: Cannot capture or read before tipoff.
    with pytest.raises(DataLeakageError):
        repo.capture_closing_line(
            league_id=LeagueId.NBA,
            game_id="nba-g1",
            tipoff_utc=tipoff,
            as_of_utc=tipoff - timedelta(seconds=1),
            market=MarketType.SPREAD,
            line=-4.5,
        )
    with pytest.raises(DataLeakageError):
        repo.get_closing_line(
            league_id=LeagueId.NBA,
            game_id="nba-g1",
            tipoff_utc=tipoff,
            as_of_utc=tipoff - timedelta(seconds=1),
            market=MarketType.SPREAD,
            line=-4.5,
        )

    # E22: Only stale (-2h) and in-play (+5m) -> returns None.
    repo.save_snapshots(
        LeagueId.NBA,
        [
            _make_snapshot(
                side_a_odds=1.90,
                side_b_odds=1.98,
                fetched_at_utc=tipoff - timedelta(hours=2),
            ),
            _make_snapshot(
                side_a_odds=2.30,
                side_b_odds=1.65,
                fetched_at_utc=tipoff + timedelta(minutes=5),
            ),
        ],
    )
    assert (
        repo.capture_closing_line(
            league_id=LeagueId.NBA,
            game_id="nba-g1",
            tipoff_utc=tipoff,
            as_of_utc=tipoff + timedelta(minutes=10),
            market=MarketType.SPREAD,
            line=-4.5,
        )
        is None
    )
    assert (
        repo.get_closing_line(
            league_id=LeagueId.NBA,
            game_id="nba-g1",
            tipoff_utc=tipoff,
            as_of_utc=tipoff + timedelta(minutes=10),
            market=MarketType.SPREAD,
            line=-4.5,
        )
        is None
    )

    # Insert opening (-6h), mid (-1h), and pre-tipoff closing (-8m) sharp+soft.
    snap_close_sharp = _make_snapshot(
        bookmaker_key="pinnacle",
        side_a_odds=1.94,
        side_b_odds=1.96,
        fetched_at_utc=tipoff - timedelta(minutes=8),
    )
    snap_close_soft = _make_snapshot(
        bookmaker_key="draftkings",
        bookmaker_title="DraftKings",
        is_sharp=False,
        side_a_odds=1.91,
        side_b_odds=1.99,
        fetched_at_utc=tipoff - timedelta(minutes=7),
    )
    repo.save_snapshots(
        LeagueId.NBA,
        [
            _make_snapshot(
                side_a_odds=1.88,
                side_b_odds=2.02,
                fetched_at_utc=tipoff - timedelta(hours=6),
            ),
            _make_snapshot(
                side_a_odds=1.92,
                side_b_odds=1.98,
                fetched_at_utc=tipoff - timedelta(hours=1),
            ),
            snap_close_sharp,
            snap_close_soft,
        ],
    )
    captured = repo.capture_closing_line(
        league_id=LeagueId.NBA,
        game_id="nba-g1",
        tipoff_utc=tipoff,
        as_of_utc=tipoff + timedelta(minutes=1),
        market=MarketType.SPREAD,
        line=-4.5,
    )
    assert captured is not None
    assert captured.reference_source is ReferenceSource.SHARP_BOOKMAKER
    assert captured.reference_bookmaker_key == "pinnacle"
    assert captured.captured_at_utc == tipoff - timedelta(minutes=8)
    assert captured.closing_odds_a == 1.94
    assert captured.closing_odds_b == 1.96

    # Inserting a later pre-tipoff snapshot must NOT alter the frozen closing line.
    repo.save_snapshots(
        LeagueId.NBA,
        [
            _make_snapshot(
                bookmaker_key="pinnacle",
                side_a_odds=2.10,
                side_b_odds=1.80,
                fetched_at_utc=tipoff - timedelta(minutes=2),
            )
        ],
    )
    captured_again = repo.capture_closing_line(
        league_id=LeagueId.NBA,
        game_id="nba-g1",
        tipoff_utc=tipoff,
        as_of_utc=tipoff + timedelta(minutes=15),
        market=MarketType.SPREAD,
        line=-4.5,
    )
    read_back = repo.get_closing_line(
        league_id=LeagueId.NBA,
        game_id="nba-g1",
        tipoff_utc=tipoff,
        as_of_utc=tipoff + timedelta(minutes=15),
        market=MarketType.SPREAD,
        line=-4.5,
    )
    assert captured_again == captured
    assert read_back == captured

    # Consensus closing line when only soft books exist inside CLOSING_WINDOW.
    repo.save_snapshots(
        LeagueId.NBA,
        [
            _make_snapshot(
                game_id="nba-soft",
                bookmaker_key="draftkings",
                bookmaker_title="DraftKings",
                is_sharp=False,
                side_a_odds=1.91,
                side_b_odds=1.91,
                fetched_at_utc=tipoff - timedelta(minutes=10),
            ),
            _make_snapshot(
                game_id="nba-soft",
                bookmaker_key="fanduel",
                bookmaker_title="FanDuel",
                is_sharp=False,
                side_a_odds=1.95,
                side_b_odds=1.87,
                fetched_at_utc=tipoff - timedelta(minutes=9),
            ),
        ],
    )
    consensus_close = repo.capture_closing_line(
        league_id=LeagueId.NBA,
        game_id="nba-soft",
        tipoff_utc=tipoff,
        as_of_utc=tipoff + timedelta(minutes=1),
        market=MarketType.SPREAD,
        line=-4.5,
    )
    assert consensus_close is not None
    assert consensus_close.reference_source is ReferenceSource.CONSENSUS
    assert consensus_close.reference_bookmaker_key is None
    assert consensus_close.captured_at_utc == tipoff - timedelta(minutes=9)
    assert abs(consensus_close.closing_fair_prob_a + consensus_close.closing_fair_prob_b - 1.0) < 1e-12
    assert any(
        w.code is OddsWarningCode.SHARP_BOOKMAKER_UNAVAILABLE
        for w in consensus_close.warnings
    )
    assert (
        repo.get_closing_line(
            league_id=LeagueId.NBA,
            game_id="nba-soft",
            tipoff_utc=tipoff,
            as_of_utc=tipoff + timedelta(minutes=5),
            market=MarketType.SPREAD,
            line=-4.5,
        )
        == consensus_close
    )


# ---------------------------------------------------------------------------
# T05, E01, E02, E03: Hard Cap 50/day UTC, stale fallback, midnight UTC reset
# ---------------------------------------------------------------------------
def test_t05_hard_cap_50_daily_and_block_51(tmp_path: Path) -> None:
    http_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        event_id = request.url.path.split("/")[-2]
        return httpx.Response(200, json=_make_event_dict(event_id=event_id))

    clock = _ManualClock(datetime(2026, 11, 15, 23, 0, tzinfo=timezone.utc))
    env = _live_env(tmp_path, limit=50)
    cfg = load_league_config(LeagueId.NBA)
    client = build_odds_client(
        env_settings=env,
        transport=httpx.MockTransport(_handler),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    for idx in range(50):
        client.fetch_event_alternate_odds(league_config=cfg, odds_event_id=f"ev-{idx}")
    assert http_calls == 50
    assert _count_usage(env.sqlite_db_path) == 50

    # E02: Call #51 without cache -> blocked with 0 HTTP calls.
    with pytest.raises(DailyHardCapExceededError):
        client.fetch_event_alternate_odds(league_config=cfg, odds_event_id="ev-51")
    assert http_calls == 50

    # E01: Call #51 with expired cache -> stale cache + DAILY_HARD_CAP_REACHED.
    clock.advance(timedelta(seconds=cfg.cache_ttl_seconds + 1))
    stale = client.fetch_event_alternate_odds(league_config=cfg, odds_event_id="ev-0")
    assert http_calls == 50
    assert stale.from_cache is True
    assert stale.is_stale is True
    assert stale.hard_cap_blocked is True
    assert any(w.code is OddsWarningCode.DAILY_HARD_CAP_REACHED for w in stale.warnings)

    # E03: Next UTC day resets budget.
    clock.current = datetime(2026, 11, 16, 0, 5, tzinfo=timezone.utc)
    fresh = client.fetch_event_alternate_odds(league_config=cfg, odds_event_id="ev-0")
    assert http_calls == 51
    assert fresh.from_cache is False
    assert fresh.hard_cap_blocked is False


# ---------------------------------------------------------------------------
# T06, E04, E05, E06: HttpClientConfig bounds, 429/503 retries, 401/404 no retry
# ---------------------------------------------------------------------------
def test_t06_e04_e05_e06_resilience_and_backoff(tmp_path: Path) -> None:
    # E04
    with pytest.raises(ValidationError):
        HttpClientConfig(timeout_seconds=11.0)
    with pytest.raises(ValidationError):
        HttpClientConfig(max_retries=3)

    # E05a: 429 -> 503 -> 200
    sleeps: list[float] = []
    statuses = iter([429, 503, 200])

    def _handler_recover(request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        if status == 200:
            return httpx.Response(200, json=[_make_event_dict()])
        return httpx.Response(status, json={"error": "transient"})

    clock = _ManualClock(datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc))
    env = _live_env(tmp_path)
    cfg = load_league_config(LeagueId.NBA)
    client = build_odds_client(
        env_settings=env,
        transport=httpx.MockTransport(_handler_recover),
        clock_fn=clock,
        sleep_fn=sleeps.append,
    )
    res = client.fetch_league_odds(league_config=cfg)
    assert len(res.data) == 1
    assert sleeps == [0.5, 1.0]
    assert _count_usage(env.sqlite_db_path) == 3

    # E05b: 503 x 3 with stale cache -> STALE_CACHE_FALLBACK
    clock.advance(timedelta(seconds=cfg.cache_ttl_seconds + 1))

    def _handler_503(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "down"})

    client_stale = build_odds_client(
        env_settings=env,
        transport=httpx.MockTransport(_handler_503),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    stale_res = client_stale.fetch_league_odds(league_config=cfg)
    assert stale_res.from_cache is True
    assert stale_res.is_stale is True
    assert stale_res.hard_cap_blocked is False
    assert any(w.code is OddsWarningCode.STALE_CACHE_FALLBACK for w in stale_res.warnings)
    assert _count_usage(env.sqlite_db_path) == 6

    # E05c: 503 x 3 without cache -> ExternalAPIError
    env_empty = _live_env(tmp_path / "empty")
    client_down = build_odds_client(
        env_settings=env_empty,
        transport=httpx.MockTransport(_handler_503),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(ExternalAPIError):
        client_down.fetch_league_odds(league_config=cfg)
    assert _count_usage(env_empty.sqlite_db_path) == 3

    # E06: 401 and 404 -> single attempt, zero retries
    for code in (401, 404):
        attempts = 0

        def _handler_4xx(request: httpx.Request, status: int = code) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(status, json={"error": "client"})

        env_4xx = _live_env(tmp_path / f"err_{code}")
        client_4xx = build_odds_client(
            env_settings=env_4xx,
            transport=httpx.MockTransport(_handler_4xx),
            clock_fn=clock,
            sleep_fn=lambda _: None,
        )
        with pytest.raises(ExternalAPIError):
            client_4xx.fetch_league_odds(league_config=cfg)
        assert attempts == 1


# ---------------------------------------------------------------------------
# E07: Secret redaction across logs, exceptions, tracebacks, cache, snapshots
# ---------------------------------------------------------------------------
def test_e07_secret_redaction_everywhere(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    clock = _ManualClock(datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc))
    env = _live_env(tmp_path)
    cfg = load_league_config(LeagueId.NBA)

    def _handler_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"upstream fail apiKey={SECRET_KEY}")

    def _handler_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout on {request.url}")

    for handler in (_handler_500, _handler_timeout):
        client = build_odds_client(
            env_settings=env,
            transport=httpx.MockTransport(handler),
            clock_fn=clock,
            sleep_fn=lambda _: None,
        )
        with pytest.raises(ExternalAPIError) as exc_info:
            client.fetch_league_odds(league_config=cfg)
        tb_text = "".join(
            traceback.format_exception(
                type(exc_info.value), exc_info.value, exc_info.value.__traceback__
            )
        )
        assert SECRET_KEY not in str(exc_info.value)
        assert SECRET_KEY not in repr(exc_info.value)
        assert SECRET_KEY not in tb_text

    assert SECRET_KEY not in caplog.text

    # Secret echoed inside upstream market JSON must be redacted before raw_market_json.
    event_with_leak = _make_event_dict()
    bm_list = event_with_leak["bookmakers"]
    assert isinstance(bm_list, list)
    markets = bm_list[0]["markets"]
    assert isinstance(markets, list)
    markets[0]["debug_note"] = f"leak={SECRET_KEY}"

    def _handler_leak(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[event_with_leak])

    client_ok = build_odds_client(
        env_settings=env,
        transport=httpx.MockTransport(_handler_leak),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    res = client_ok.fetch_league_odds(league_config=cfg)
    assert SECRET_KEY not in res.data[0].markets[0].quotes[0].raw_market_json

    with connect_sqlite(env.sqlite_db_path) as conn:
        for table in ("http_response_cache", "api_usage_log"):
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            for row in rows:
                if table == "api_usage_log":
                    assert SECRET_KEY not in str(dict(row))
                else:
                    assert SECRET_KEY not in str(row["params_canonical_json"])
                    assert SECRET_KEY not in str(row["endpoint"])


# ---------------------------------------------------------------------------
# E08-E14: Normalizer validation, D5 exact overround, malformed records
# ---------------------------------------------------------------------------
def test_e08_e09_e10_e11_e12_e13_e14_normalizer_edge_cases() -> None:
    cfg = load_league_config(LeagueId.NBA)
    fetched = datetime(2026, 11, 12, 0, 15, tzinfo=timezone.utc)

    # E08: invalid prices (1.0, 0.95, -110, NaN, True, 1001.0)
    for bad_price in (1.0, 0.95, -110, float("nan"), True, 1001.0):
        payload = [
            _make_event_dict(
                bookmakers=[
                    {
                        "key": "pinnacle",
                        "title": "Pinnacle",
                        "last_update": "2026-11-12T00:10:00Z",
                        "markets": [
                            {
                                "key": "spreads",
                                "outcomes": [
                                    {"name": "Boston Celtics", "price": bad_price, "point": -4.5},
                                    {"name": "Los Angeles Lakers", "price": 1.95, "point": 4.5},
                                ],
                            }
                        ],
                    }
                ]
            )
        ]
        events, warnings = normalize_league_odds_payload(
            payload_json=json.dumps(payload),
            league_config=cfg,
            fetched_at_utc=fetched,
        )
        assert events[0].markets == ()
        assert any(w.code is OddsWarningCode.INVALID_MARKET_DISCARDED for w in warnings)

    # E09: incomplete markets + duplicates + malformed outcomes
    bad_markets: list[dict[str, object]] = [
        {
            "key": "spreads",
            "outcomes": [{"name": "Boston Celtics", "price": 1.95, "point": -4.5}],
        },
        {
            "key": "totals",
            "outcomes": [{"name": "Over", "price": 1.95, "point": 220.5}],
        },
        {
            "key": "spreads",
            "outcomes": [
                {"name": "Boston Celtics", "price": 1.95, "point": -4.5},
                {"name": "Boston Celtics", "price": 1.93, "point": -4.5},
                {"name": "Los Angeles Lakers", "price": 1.95, "point": 4.5},
            ],
        },
        {"key": "spreads", "outcomes": []},
        {"key": "spreads", "outcomes": ["bad"]},
        {"key": "spreads", "outcomes": [{"price": 1.95, "point": -4.5}]},
        {
            "key": "spreads",
            "outcomes": [
                {"name": "Unknown Team", "price": 1.95, "point": -4.5},
                {"name": "Los Angeles Lakers", "price": 1.95, "point": 4.5},
            ],
        },
        {
            "key": "totals",
            "outcomes": [
                {"name": "Sideways", "price": 1.95, "point": 220.5},
                {"name": "Under", "price": 1.95, "point": 220.5},
            ],
        },
        # E10: mismatched points, non-0.25, out-of-range
        {
            "key": "spreads",
            "outcomes": [
                {"name": "Boston Celtics", "price": 1.95, "point": -4.5},
                {"name": "Los Angeles Lakers", "price": 1.95, "point": 5.0},
            ],
        },
        {
            "key": "totals",
            "outcomes": [
                {"name": "Over", "price": 1.95, "point": 220.5},
                {"name": "Under", "price": 1.95, "point": 221.0},
            ],
        },
        {
            "key": "spreads",
            "outcomes": [
                {"name": "Boston Celtics", "price": 1.95, "point": -4.3},
                {"name": "Los Angeles Lakers", "price": 1.95, "point": 4.3},
            ],
        },
        {
            "key": "spreads",
            "outcomes": [
                {"name": "Boston Celtics", "price": 1.95, "point": -65.0},
                {"name": "Los Angeles Lakers", "price": 1.95, "point": 65.0},
            ],
        },
        {
            "key": "totals",
            "outcomes": [
                {"name": "Over", "price": 1.95, "point": 40.0},
                {"name": "Under", "price": 1.95, "point": 40.0},
            ],
        },
        # E11: overround < 1.0 - 1e-12
        {
            "key": "spreads",
            "outcomes": [
                {"name": "Boston Celtics", "price": 2.1, "point": -4.5},
                {"name": "Los Angeles Lakers", "price": 2.1, "point": 4.5},
            ],
        },
    ]
    payload_bad = [
        _make_event_dict(
            bookmakers=[
                {
                    "key": "pinnacle",
                    "title": "Pinnacle",
                    "last_update": "2026-11-12T00:10:00Z",
                    "markets": bad_markets,
                }
            ]
        )
    ]
    ev_bad, warn_bad = normalize_league_odds_payload(
        payload_json=json.dumps(payload_bad),
        league_config=cfg,
        fetched_at_utc=fetched,
    )
    assert ev_bad[0].markets == ()
    assert len(warn_bad) >= len(bad_markets)

    # E12: exact overround == 1.0 (D5) + pick'em -0.0 -> 0.0 normalization
    payload_fair = [
        _make_event_dict(
            bookmakers=[
                {
                    "key": "pinnacle",
                    "title": "Pinnacle",
                    "last_update": "2026-11-12T00:10:00Z",
                    "markets": [
                        {
                            "key": "spreads",
                            "outcomes": [
                                {"name": "Boston Celtics", "price": 2.0, "point": -0.0},
                                {"name": "Los Angeles Lakers", "price": 2.0, "point": 0.0},
                            ],
                        }
                    ],
                }
            ]
        )
    ]
    ev_fair, warn_fair = normalize_league_odds_payload(
        payload_json=json.dumps(payload_fair),
        league_config=cfg,
        fetched_at_utc=fetched,
    )
    assert warn_fair == ()
    q = ev_fair[0].markets[0].quotes[0]
    assert q.line == 0.0
    assert math.copysign(1.0, q.line) == 1.0
    assert q.devig.margin_pct == 0.0
    assert q.devig.fair_probabilities == (0.5, 0.5)
    assert q.devig.fair_odds == (2.0, 2.0)

    # E13 & E14: malformed events, missing/invalid last_update, wrong sport_key
    malformed_events: list[object] = [
        "not-a-dict",
        {"id": "missing-fields"},
        _make_event_dict(event_id="wrong-sport", sport_key="basketball_euroleague"),
        _make_event_dict(
            event_id="same-teams",
            home_team="Boston Celtics",
            away_team="Boston Celtics",
        ),
        _make_event_dict(event_id="bad-commence", commence_time="not-a-date"),
        {
            "id": "no-bm",
            "sport_key": "basketball_nba",
            "commence_time": "2026-11-12T00:30:00Z",
            "home_team": "Boston Celtics",
            "away_team": "Los Angeles Lakers",
            "bookmakers": "invalid",
        },
        _make_event_dict(
            event_id="bm-edge",
            bookmakers=[
                "not-a-dict",  # type: ignore[list-item]
                {"key": "", "title": "Bad", "markets": []},
                {
                    "key": "pinnacle",
                    "title": "Pinnacle",
                    "markets": [
                        "bad-market",
                        {"outcomes": []},
                        {"key": "spreads", "outcomes": []},
                        {"key": "spreads", "last_update": "invalid-ts", "outcomes": []},
                    ],
                },
            ],
        ),
    ]
    ev_mal, warn_mal = normalize_league_odds_payload(
        payload_json=json.dumps(malformed_events),
        league_config=cfg,
        fetched_at_utc=fetched,
    )
    assert len(ev_mal) == 1
    assert ev_mal[0].odds_event_id == "bm-edge"
    assert ev_mal[0].markets == ()
    assert any(w.code is OddsWarningCode.MALFORMED_UPSTREAM_RECORD for w in warn_mal)

    # Root envelope rejections
    for bad_root in ("{bad json", "{}"):
        with pytest.raises(AdapterValidationError):
            normalize_league_odds_payload(
                payload_json=bad_root,
                league_config=cfg,
                fetched_at_utc=fetched,
            )
    for bad_event_root in ("{bad json", "[]", json.dumps(_make_event_dict(sport_key="basketball_euroleague"))):
        with pytest.raises(AdapterValidationError):
            normalize_event_odds_payload(
                payload_json=bad_event_root,
                league_config=cfg,
                fetched_at_utc=fetched,
            )


# ---------------------------------------------------------------------------
# T07, E15, E16, E17, E18: Deterministic matching & league isolation
# ---------------------------------------------------------------------------
def test_t07_e15_e16_e17_e18_matching_and_isolation(tmp_path: Path) -> None:
    nba_cfg = load_league_config(LeagueId.NBA)
    el_cfg = load_league_config(LeagueId.EUROLEAGUE)
    ncaa_cfg = load_league_config(LeagueId.NCAAB)
    tip = datetime(2026, 11, 12, 19, 0, tzinfo=timezone.utc)

    # Diacritics & explicit aliases
    assert normalize_team_name("Fenerbahçe Beko", LeagueId.EUROLEAGUE) == normalize_team_name(
        "Fenerbahce Beko", LeagueId.EUROLEAGUE
    )
    assert normalize_team_name("Žalgiris Kaunas", LeagueId.EUROLEAGUE) == normalize_team_name(
        "Zalgiris Kaunas", LeagueId.EUROLEAGUE
    )
    assert normalize_team_name("LA Clippers", LeagueId.NBA) == "los angeles clippers"
    assert normalize_team_name("Custom Nick", LeagueId.NBA, {"Custom Nick": "Denver Nuggets"}) == "denver nuggets"
    assert LeagueId.EUROLEAGUE in DEFAULT_TEAM_ALIASES

    # E17: NCAAB similar names without alias never match
    assert normalize_team_name("Miami (FL) Hurricanes", LeagueId.NCAAB) != normalize_team_name(
        "Miami (OH) RedHawks", LeagueId.NCAAB
    )

    fetched = tip - timedelta(minutes=20)
    el_ev = NormalizedOddsEvent(
        league_id=LeagueId.EUROLEAGUE,
        odds_event_id="el-1",
        sport_key=el_cfg.odds_api_sport_key,
        commence_time_utc=tip,
        home_team="Fenerbahçe Beko",
        away_team="Žalgiris Kaunas",
        fetched_at_utc=fetched,
        markets=(),
    )
    el_game = _make_game(
        league_id=LeagueId.EUROLEAGUE,
        game_id="el-g1",
        tipoff_utc=tip,
        home_team_name="Fenerbahce Beko",
        away_team_name="Zalgiris Kaunas",
    )
    ok_el = match_odds_events_to_games(
        league_config=el_cfg, odds_events=(el_ev,), candidate_games=(el_game,)
    )
    assert len(ok_el.matched) == 1

    # E15: 1 -> N ambiguity
    g_a = _make_game(game_id="g-a", tipoff_utc=tip)
    g_b = _make_game(game_id="g-b", tipoff_utc=tip + timedelta(minutes=30))
    ev_nba = NormalizedOddsEvent(
        league_id=LeagueId.NBA,
        odds_event_id="nba-1",
        sport_key=nba_cfg.odds_api_sport_key,
        commence_time_utc=tip,
        home_team="Boston Celtics",
        away_team="Los Angeles Lakers",
        fetched_at_utc=fetched,
        markets=(),
    )
    res_1n = match_odds_events_to_games(
        league_config=nba_cfg, odds_events=(ev_nba,), candidate_games=(g_a, g_b)
    )
    assert res_1n.matched == ()
    assert len(res_1n.ambiguous_events) == 1
    assert res_1n.warnings[0].code is OddsWarningCode.AMBIGUOUS_GAME_MATCH

    # E15: N -> 1 ambiguity
    ev_nba_2 = ev_nba.model_copy(update={"odds_event_id": "nba-2"})
    res_n1 = match_odds_events_to_games(
        league_config=nba_cfg, odds_events=(ev_nba, ev_nba_2), candidate_games=(g_a,)
    )
    assert res_n1.matched == ()
    assert len(res_n1.ambiguous_events) == 2

    # E16: Inverted home/away and outside ±2h window
    ev_swapped = ev_nba.model_copy(
        update={
            "odds_event_id": "swapped",
            "home_team": "Los Angeles Lakers",
            "away_team": "Boston Celtics",
        }
    )
    ev_far = ev_nba.model_copy(
        update={
            "odds_event_id": "far",
            "commence_time_utc": tip + timedelta(hours=3),
        }
    )
    res_un = match_odds_events_to_games(
        league_config=nba_cfg,
        odds_events=(ev_swapped, ev_far),
        candidate_games=(g_a,),
    )
    assert res_un.matched == ()
    assert len(res_un.unmatched_events) == 2
    assert all(w.code is OddsWarningCode.UNMATCHED_ODDS_EVENT for w in res_un.warnings)

    # E17 match test
    ncaa_ev = NormalizedOddsEvent(
        league_id=LeagueId.NCAAB,
        odds_event_id="miami-1",
        sport_key=ncaa_cfg.odds_api_sport_key,
        commence_time_utc=tip,
        home_team="Miami (FL) Hurricanes",
        away_team="Duke Blue Devils",
        fetched_at_utc=fetched,
        markets=(),
    )
    ncaa_game = _make_game(
        league_id=LeagueId.NCAAB,
        game_id="ncaa-m",
        tipoff_utc=tip,
        home_team_name="Miami (OH) RedHawks",
        away_team_name="Duke Blue Devils",
    )
    res_miami = match_odds_events_to_games(
        league_config=ncaa_cfg, odds_events=(ncaa_ev,), candidate_games=(ncaa_game,)
    )
    assert res_miami.matched == ()
    assert len(res_miami.unmatched_events) == 1

    # Negative max_tipoff_diff rejected
    with pytest.raises(AdapterValidationError):
        match_odds_events_to_games(
            league_config=nba_cfg,
            odds_events=(),
            candidate_games=(),
            max_tipoff_diff=timedelta(seconds=-1),
        )

    # E18: League isolation in matcher and repository
    with pytest.raises(LeagueIsolationError):
        match_odds_events_to_games(
            league_config=nba_cfg, odds_events=(el_ev,), candidate_games=(g_a,)
        )
    with pytest.raises(LeagueIsolationError):
        match_odds_events_to_games(
            league_config=nba_cfg, odds_events=(ev_nba,), candidate_games=(el_game,)
        )

    repo = OddsSnapshotRepository(tmp_path / "iso.db")
    euro_snap = _make_snapshot(league_id=LeagueId.EUROLEAGUE, game_id="el-g1")
    with pytest.raises(LeagueIsolationError):
        repo.save_snapshots(LeagueId.NBA, [euro_snap])


# ---------------------------------------------------------------------------
# E19, E20: Invalid as_of_utc, SQL + Python double temporal lock
# ---------------------------------------------------------------------------
def test_e19_e20_temporal_guards_and_leakage_error(tmp_path: Path) -> None:
    repo = OddsSnapshotRepository(tmp_path / "temp.db")
    cutoff = datetime(2026, 11, 12, 0, 20, tzinfo=timezone.utc)
    naive = datetime(2026, 11, 12, 0, 20)
    non_utc = datetime(2026, 11, 11, 19, 20, tzinfo=timezone(timedelta(hours=-5)))

    for bad_dt in (naive, non_utc):
        with pytest.raises(InvalidAsOfUtcError):
            repo.list_snapshots(league_id=LeagueId.NBA, as_of_utc=bad_dt)
        with pytest.raises(InvalidAsOfUtcError):
            repo.get_snapshot_by_id(
                league_id=LeagueId.NBA, snapshot_id=1, as_of_utc=bad_dt
            )

    s_past = _make_snapshot(
        bookmaker_key="pinnacle",
        fetched_at_utc=cutoff - timedelta(minutes=1),
        bookmaker_last_update_utc=cutoff - timedelta(minutes=2),
    )
    s_boundary = _make_snapshot(
        bookmaker_key="draftkings",
        is_sharp=False,
        fetched_at_utc=cutoff,
        bookmaker_last_update_utc=cutoff - timedelta(minutes=2),
    )
    s_future = _make_snapshot(
        bookmaker_key="fanduel",
        is_sharp=False,
        fetched_at_utc=cutoff + timedelta(minutes=1),
        bookmaker_last_update_utc=cutoff - timedelta(minutes=2),
    )
    s_future_update = _make_snapshot(
        bookmaker_key="bet365",
        is_sharp=False,
        fetched_at_utc=cutoff - timedelta(minutes=1),
        bookmaker_last_update_utc=cutoff,
    )
    repo.save_snapshots(LeagueId.NBA, [s_past, s_boundary, s_future, s_future_update])

    listed = repo.list_snapshots(
        league_id=LeagueId.NBA,
        as_of_utc=cutoff,
        game_id="nba-g1",
        market=MarketType.SPREAD,
        is_alternate=False,
        line=-4.5,
    )
    assert len(listed) == 1
    assert listed[0].bookmaker_key == "pinnacle"

    assert repo.get_snapshot_by_id(league_id=LeagueId.NBA, snapshot_id=999, as_of_utc=cutoff) is None
    with pytest.raises(DataLeakageError):
        repo.get_snapshot_by_id(league_id=LeagueId.NBA, snapshot_id=2, as_of_utc=cutoff)
    with pytest.raises(DataLeakageError):
        repo.get_snapshot_by_id(league_id=LeagueId.NBA, snapshot_id=3, as_of_utc=cutoff)
    with pytest.raises(DataLeakageError):
        repo.get_snapshot_by_id(league_id=LeagueId.NBA, snapshot_id=4, as_of_utc=cutoff)

    # Row-level league isolation check
    with connect_sqlite(tmp_path / "temp.db") as conn:
        raw_row = conn.execute("SELECT * FROM odds_snapshots LIMIT 1").fetchone()
    with pytest.raises(LeagueIsolationError):
        _row_to_snapshot(raw_row, LeagueId.EUROLEAGUE)

    # Verify timestamp serialization is fixed 27 chars UTC
    assert len(format_utc_iso(cutoff)) == 27


# ---------------------------------------------------------------------------
# E23 & E24: Consensus fallback, missing ODDS_API_KEY, corrupt fixtures
# ---------------------------------------------------------------------------
def test_e23_e24_consensus_and_fail_closed_factory(tmp_path: Path) -> None:
    cfg = load_league_config(LeagueId.NBA)
    fetched = datetime(2026, 11, 12, 0, 15, tzinfo=timezone.utc)

    # E23: soft books only
    soft_payload = [
        _make_event_dict(
            bookmakers=[
                {
                    "key": "draftkings",
                    "title": "DraftKings",
                    "last_update": "2026-11-12T00:10:00Z",
                    "markets": [
                        {
                            "key": "spreads",
                            "outcomes": [
                                {"name": "Boston Celtics", "price": 1.91, "point": -4.5},
                                {"name": "Los Angeles Lakers", "price": 1.91, "point": 4.5},
                            ],
                        }
                    ],
                },
                {
                    "key": "fanduel",
                    "title": "FanDuel",
                    "last_update": "2026-11-12T00:11:00Z",
                    "markets": [
                        {
                            "key": "spreads",
                            "outcomes": [
                                {"name": "Boston Celtics", "price": 1.95, "point": -4.5},
                                {"name": "Los Angeles Lakers", "price": 1.87, "point": 4.5},
                            ],
                        }
                    ],
                },
            ]
        )
    ]
    events, warnings = normalize_league_odds_payload(
        payload_json=json.dumps(soft_payload),
        league_config=cfg,
        fetched_at_utc=fetched,
    )
    consensus = events[0].markets[0]
    assert consensus.reference_source is ReferenceSource.CONSENSUS
    assert consensus.reference_bookmaker_key is None
    assert abs(consensus.reference_fair_prob_a + consensus.reference_fair_prob_b - 1.0) < 1e-12
    assert any(w.code is OddsWarningCode.SHARP_BOOKMAKER_UNAVAILABLE for w in warnings)

    # E24a: MOCK_MODE=false without ODDS_API_KEY -> SecretConfigurationError
    env_no_key = EnvSettings(
        mock_mode=False,
        odds_api_key=None,
        sqlite_db_path=tmp_path / "nokey.db",
    )
    with pytest.raises(SecretConfigurationError):
        build_odds_client(env_settings=env_no_key)

    # E24b: Corrupt/missing fixtures in MOCK_MODE=true -> FixtureLoadError
    bad_dir = tmp_path / "fixtures"
    nba_dir = bad_dir / "nba"
    nba_dir.mkdir(parents=True)
    mock = MockOddsClient(fixtures_dir=bad_dir, clock_fn=lambda: fetched)

    with pytest.raises(FixtureLoadError):
        mock.fetch_league_odds(league_config=cfg)

    (nba_dir / "odds.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(FixtureLoadError):
        mock.fetch_league_odds(league_config=cfg)

    (nba_dir / "alternate_odds.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(FixtureLoadError):
        mock.fetch_event_alternate_odds(league_config=cfg, odds_event_id="ev-1")

    (nba_dir / "alternate_odds.json").write_text("{}", encoding="utf-8")
    with pytest.raises(FixtureLoadError):
        mock.fetch_event_alternate_odds(league_config=cfg, odds_event_id="ev-1")

    (nba_dir / "alternate_odds.json").write_text(
        json.dumps({"ev-1": _make_event_dict(sport_key="basketball_euroleague")}),
        encoding="utf-8",
    )
    with pytest.raises(FixtureLoadError):
        mock.fetch_event_alternate_odds(league_config=cfg, odds_event_id="ev-1")

    with pytest.raises(AdapterValidationError):
        mock.fetch_event_alternate_odds(league_config=cfg, odds_event_id="   ")


# ---------------------------------------------------------------------------
# Defensive Pydantic contract validators
# ---------------------------------------------------------------------------
def test_contract_validators_reject_invalid_states() -> None:
    now = datetime(2026, 11, 12, 0, 15, tzinfo=timezone.utc)
    tipoff = datetime(2026, 11, 12, 0, 30, tzinfo=timezone.utc)
    dv = devig(DevigInput(decimal_odds=(1.94, 1.96), method=DevigMethod.POWER))

    valid_quote = BookmakerMarketQuote(
        league_id=LeagueId.NBA,
        odds_event_id="ev-1",
        bookmaker_key="pinnacle",
        bookmaker_title="Pinnacle",
        is_sharp=True,
        market=MarketType.SPREAD,
        is_alternate=False,
        line=-4.5,
        side_a_selection=Selection.HOME,
        side_a_odds=1.94,
        side_b_selection=Selection.AWAY,
        side_b_odds=1.96,
        devig=dv,
        bookmaker_last_update_utc=now,
        fetched_at_utc=now,
        raw_market_json="{}",
    )
    with pytest.raises(ValidationError):
        BookmakerMarketQuote(**{**valid_quote.model_dump(), "side_a_selection": Selection.OVER})
    with pytest.raises(ValidationError):
        BookmakerMarketQuote(**{**valid_quote.model_dump(), "line": -4.3})
    with pytest.raises(ValidationError):
        BookmakerMarketQuote(**{**valid_quote.model_dump(), "line": -70.0})
    with pytest.raises(ValidationError):
        BookmakerMarketQuote(**{**valid_quote.model_dump(), "market": MarketType.TOTAL, "line": 40.0, "side_a_selection": Selection.OVER, "side_b_selection": Selection.UNDER})
    with pytest.raises(ValidationError):
        BookmakerMarketQuote(**{**valid_quote.model_dump(), "side_a_odds": 1.95})

    best_a = BestSideOffer(
        selection=Selection.HOME,
        decimal_odds=1.94,
        bookmaker_key="pinnacle",
        bookmaker_title="Pinnacle",
        is_sharp=True,
        bookmaker_last_update_utc=now,
    )
    best_b = BestSideOffer(
        selection=Selection.AWAY,
        decimal_odds=1.96,
        bookmaker_key="pinnacle",
        bookmaker_title="Pinnacle",
        is_sharp=True,
        bookmaker_last_update_utc=now,
    )
    base_cons = {
        "league_id": LeagueId.NBA,
        "odds_event_id": "ev-1",
        "market": MarketType.SPREAD,
        "is_alternate": False,
        "line": -4.5,
        "devig_method": DevigMethod.POWER,
        "reference_source": ReferenceSource.SHARP_BOOKMAKER,
        "reference_bookmaker_key": "pinnacle",
        "reference_fair_prob_a": dv.fair_probabilities[0],
        "reference_fair_prob_b": dv.fair_probabilities[1],
        "reference_fair_odds_a": dv.fair_odds[0],
        "reference_fair_odds_b": dv.fair_odds[1],
        "best_side_a": best_a,
        "best_side_b": best_b,
        "quotes": (valid_quote,),
    }
    valid_cons = MarketConsensus(**base_cons)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        MarketConsensus(**{**base_cons, "reference_bookmaker_key": None})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        MarketConsensus(**{**base_cons, "reference_source": ReferenceSource.CONSENSUS})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        MarketConsensus(**{**base_cons, "reference_fair_prob_a": 0.6})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        MarketConsensus(**{**base_cons, "best_side_a": best_a.model_copy(update={"selection": Selection.OVER})})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        MarketConsensus(**{**base_cons, "best_side_b": best_b.model_copy(update={"selection": Selection.UNDER})})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        MarketConsensus(**{**base_cons, "line": -5.5})  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        NormalizedOddsEvent(
            league_id=LeagueId.NBA,
            odds_event_id="ev-1",
            sport_key="basketball_nba",
            commence_time_utc=tipoff,
            home_team="Boston Celtics",
            away_team="Boston Celtics",
            fetched_at_utc=now,
            markets=(),
        )
    with pytest.raises(ValidationError):
        NormalizedOddsEvent(
            league_id=LeagueId.NBA,
            odds_event_id="ev-other",
            sport_key="basketball_nba",
            commence_time_utc=tipoff,
            home_team="Boston Celtics",
            away_team="Los Angeles Lakers",
            fetched_at_utc=now,
            markets=(valid_cons,),
        )
    with pytest.raises(ValidationError):
        MatchedGameOdds(
            league_id=LeagueId.EUROLEAGUE,
            game=_make_game(league_id=LeagueId.NBA),
            odds_event=NormalizedOddsEvent(
                league_id=LeagueId.NBA,
                odds_event_id="ev-1",
                sport_key="basketball_nba",
                commence_time_utc=tipoff,
                home_team="Boston Celtics",
                away_team="Los Angeles Lakers",
                fetched_at_utc=now,
                markets=(),
            ),
        )

    snap = _make_snapshot()
    with pytest.raises(ValidationError):
        OddsSnapshotRecord(**{**snap.model_dump(), "fair_prob_a": 0.8})

    base_close = {
        "league_id": LeagueId.NBA,
        "game_id": "nba-g1",
        "market": MarketType.SPREAD,
        "is_alternate": False,
        "line": -4.5,
        "tipoff_utc": tipoff,
        "reference_source": ReferenceSource.SHARP_BOOKMAKER,
        "reference_bookmaker_key": "pinnacle",
        "closing_odds_a": 1.94,
        "closing_odds_b": 1.96,
        "closing_fair_prob_a": dv.fair_probabilities[0],
        "closing_fair_prob_b": dv.fair_probabilities[1],
        "closing_fair_odds_a": dv.fair_odds[0],
        "closing_fair_odds_b": dv.fair_odds[1],
        "bookmaker_last_update_utc": tipoff - timedelta(minutes=10),
        "captured_at_utc": tipoff - timedelta(minutes=5),
    }
    ClosingLineSnapshot(**base_close)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ClosingLineSnapshot(**{**base_close, "reference_bookmaker_key": None})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ClosingLineSnapshot(**{**base_close, "reference_source": ReferenceSource.CONSENSUS})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ClosingLineSnapshot(**{**base_close, "closing_fair_prob_a": 0.7})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ClosingLineSnapshot(**{**base_close, "captured_at_utc": tipoff - CLOSING_WINDOW - timedelta(seconds=1)})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ClosingLineSnapshot(**{**base_close, "bookmaker_last_update_utc": tipoff})  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# T08: Static AST + text hygiene scan over backend/odds/**/*.py
# ---------------------------------------------------------------------------
def test_t08_static_hygiene_scan_backend_odds() -> None:
    forbidden_tokens = (
        "TODO",
        "FIXME",
        "NotImplementedError",
        "except:",
        "dotenv",
        "os.environ",
        "httpx.Client",
        "httpx.AsyncClient",
        "httpx.get",
        "httpx.request",
    )
    forbidden_imports = ("scipy", "difflib", "rapidfuzz", "backend.modeling", "frontend")

    py_files = sorted(ODDS_PACKAGE_DIR.rglob("*.py"))
    assert len(py_files) == 8

    for py_file in py_files:
        text = py_file.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in text, f"Forbidden token {token!r} found in {py_file}"

        tree = ast.parse(text, filename=str(py_file))
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Pass), f"Forbidden pass statement in {py_file}"
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for bad in forbidden_imports:
                        assert not alias.name.startswith(bad), (
                            f"Forbidden import {alias.name!r} in {py_file}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                for bad in forbidden_imports:
                    assert not node.module.startswith(bad), (
                        f"Forbidden from-import {node.module!r} in {py_file}"
                    )
