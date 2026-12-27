"""Offline tests for Spec 13 ESPN NCAAB ingestion, refresh, CLI, matching, training, and settle."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import io
import json
from pathlib import Path
import socket
from typing import Any

import httpx
from pydantic import SecretStr
import pytest

from backend.adapters import (
    AdapterValidationError,
    EnvSettings,
    ExternalProvider,
    ResilientHttpClient,
    SQLiteCacheStore,
    StatsHistoryRepository,
    UnsupportedProviderForLeagueError,
    WarningCode,
)
from backend.adapters.clock import parse_utc_iso
from backend.adapters.stats_contracts import GameRecord, GameStatus, TeamBoxScoreRecord
from backend.core_math import DistributionFamily, MarketType, Selection
from backend.gemini import SignalVerdict
from backend.leagues import LeagueId, load_league_config
from backend.modeling import FeatureBuilder, TargetGame, WalkForwardConfig
from backend.odds import match_odds_events_to_games, normalize_league_odds_payload
from backend.pipeline import (
    ESPN_NBA_BASE_URL,
    ESPN_NCAAB_GROUPS,
    ESPN_NCAAB_LIMIT,
    ESPN_NCAAB_SCOREBOARD_ENDPOINT,
    ESPN_NCAAB_SUMMARY_ENDPOINT,
    ESPN_SCOREBOARD_ENDPOINT,
    HISTORICAL_IMMUTABLE_TTL_SECONDS,
    CacheEntryNotFoundError,
    EspnStatsIngestor,
    auto_settle_league_signals,
    count_league_rows,
    infer_league_season,
    load_persisted_model,
    main as pipeline_main,
    parse_espn_scoreboard_payload,
    parse_espn_summary_payload,
    refresh_league_schedule,
    run_daily_sync,
    train_and_persist_league_model,
)
from backend.services import PaperTradingRepository, SettlementOutcome, SignalRecord

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
PIPELINE_FIXTURES = FIXTURES_DIR / "pipeline"
ODDS_NCAAB_FIXTURE = FIXTURES_DIR / "odds" / "ncaab" / "odds.json"
MODELING_NCAAB_DIR = FIXTURES_DIR / "modeling" / "ncaab"

FIXED_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
SECRET_KEY = "SUPER_SECRET_NCAAB_TEST_KEY_777"


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in Spec 13 tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _clock() -> datetime:
    return FIXED_NOW


def _fixture_text(name: str) -> str:
    return (PIPELINE_FIXTURES / name).read_text(encoding="utf-8")


def _make_env(
    db_path: Path,
    *,
    mock_mode: bool = False,
    daily_nba_limit: int = 50,
    daily_api_basketball_limit: int = 50,
) -> EnvSettings:
    return EnvSettings(
        mock_mode=mock_mode,
        sqlite_db_path=db_path,
        odds_api_key=SecretStr(SECRET_KEY),
        api_basketball_key=SecretStr("BB_SECRET_NCAAB_123"),
        gemini_api_key=SecretStr("GEM_SECRET_NCAAB_123"),
        daily_nba_api_limit=daily_nba_limit,
        daily_odds_api_limit=15,
        daily_api_basketball_limit=daily_api_basketball_limit,
        daily_gemini_api_limit=30,
    )


def _make_ncaab_transport() -> tuple[httpx.MockTransport, list[httpx.Request]]:
    scoreboard_json = _fixture_text("espn_ncaab_scoreboard_sample.json")
    summaries = json.loads(_fixture_text("espn_ncaab_summary_sample.json"))
    nba_scoreboard_json = _fixture_text("espn_scoreboard_sample.json")
    nba_summaries = json.loads(_fixture_text("espn_summary_sample.json"))
    requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path == ESPN_NCAAB_SCOREBOARD_ENDPOINT:
            return httpx.Response(200, text=scoreboard_json)
        if path == ESPN_NCAAB_SUMMARY_ENDPOINT:
            event_id = request.url.params["event"]
            return httpx.Response(200, text=json.dumps(summaries[event_id]))
        if path == ESPN_SCOREBOARD_ENDPOINT:
            return httpx.Response(200, text=nba_scoreboard_json)
        event_id = request.url.params["event"]
        return httpx.Response(200, text=json.dumps(nba_summaries[event_id]))

    return httpx.MockTransport(_handler), requests


def test_t01_ncaab_scoreboard_and_summary_parsing_edges() -> None:
    ncaab_cfg = load_league_config(LeagueId.NCAAB)
    nba_cfg = load_league_config(LeagueId.NBA)
    el_cfg = load_league_config(LeagueId.EUROLEAGUE)
    scoreboard_json = _fixture_text("espn_ncaab_scoreboard_sample.json")
    summaries = json.loads(_fixture_text("espn_ncaab_summary_sample.json"))

    # EuroLeague still rejected by ESPN parsers
    with pytest.raises(UnsupportedProviderForLeagueError):
        parse_espn_scoreboard_payload(
            payload_json=scoreboard_json,
            league_config=el_cfg,
            season="2026-2027",
            fetched_at_utc=FIXED_NOW,
            require_regular_season=True,
        )

    entries, warnings, discarded = parse_espn_scoreboard_payload(
        payload_json=scoreboard_json,
        league_config=ncaab_cfg,
        season="2026-2027",
        fetched_at_utc=FIXED_NOW,
        require_regular_season=True,
    )
    by_id = {game.game_id: game for _eid, game in entries}
    # Accepted: 401921675 (p=2, neutral), 401917973 (p=3 OT), 401999001 (p=4 2OT, type=3),
    # 401999002 (valid sb, broken summary later), 401999006 (scheduled).
    # Cleanly filtered (not discarded): 401927344 (non-D1 null conferenceId), 401999004 (type=1).
    # Discarded (malformed): 401999003 (period=1 < 2), 401999005 (non-numeric team id).
    assert set(by_id) == {
        "espn_ncaab_401921675",
        "espn_ncaab_401917973",
        "espn_ncaab_401999001",
        "espn_ncaab_401999002",
        "espn_ncaab_401999006",
    }
    assert discarded == 2
    assert len(warnings) == 2
    assert all(w.code is WarningCode.MALFORMED_UPSTREAM_RECORD for w in warnings)

    # E01, E02, E04, E06
    g_reg = by_id["espn_ncaab_401921675"]
    assert g_reg.league_id is LeagueId.NCAAB
    assert g_reg.overtime_periods == 0
    assert g_reg.is_neutral_site is True
    assert g_reg.home_team_id == "espn_ncaab_127"
    assert g_reg.away_team_id == "espn_ncaab_2250"
    assert g_reg.home_team_name == "Michigan State Spartans"
    assert g_reg.away_team_name == "Gonzaga Bulldogs"

    g_ot = by_id["espn_ncaab_401917973"]
    assert g_ot.overtime_periods == 1
    assert g_ot.is_neutral_site is False

    g_2ot = by_id["espn_ncaab_401999001"]
    assert g_2ot.overtime_periods == 2
    assert g_2ot.is_neutral_site is True

    # E07: totalTurnovers vs fallback turnovers
    home_box, away_box = parse_espn_summary_payload(
        payload_json=json.dumps(summaries["401999001"]),
        league_config=ncaab_cfg,
        game=g_2ot,
    )
    assert home_box.league_id is LeagueId.NCAAB
    assert home_box.turnovers == 14  # totalTurnovers=14 overrides turnovers=12
    assert away_box.turnovers == 11  # totalTurnovers=11 overrides turnovers=10

    stet_home, acu_away = parse_espn_summary_payload(
        payload_json=json.dumps(summaries["401917973"]),
        league_config=ncaab_cfg,
        game=g_ot,
    )
    assert stet_home.turnovers == 11  # fallback to turnovers when totalTurnovers omitted
    assert acu_away.turnovers == 13

    # E08: broken accounting in summary rejected
    with pytest.raises(AdapterValidationError):
        parse_espn_summary_payload(
            payload_json=json.dumps(summaries["401999002"]),
            league_config=ncaab_cfg,
            game=by_id["espn_ncaab_401999002"],
        )

    # League mismatch between GameRecord and league_config rejected
    with pytest.raises(AdapterValidationError, match="league mismatch"):
        parse_espn_summary_payload(
            payload_json=json.dumps(summaries["401921675"]),
            league_config=nba_cfg,
            game=g_reg,
        )

    # Mismatched team.id in summary rejected
    wrong_team_summary = json.dumps(
        {
            "boxscore": {
                "teams": [
                    {"homeAway": "home", "team": {"id": "9999"}, "statistics": []},
                    {"homeAway": "away", "team": {"id": "2250"}, "statistics": []},
                ]
            }
        }
    )
    with pytest.raises(AdapterValidationError, match="does not match"):
        parse_espn_summary_payload(
            payload_json=wrong_team_summary,
            league_config=ncaab_cfg,
            game=g_reg,
        )

    # E09 + shortDisplayName fallback + missing/too-long displayName + conferenceId bool/empty
    edge_sb = json.dumps(
        {
            "season": {"type": 2, "year": 2027},
            "events": [
                {
                    "id": "5001",
                    "date": "2026-12-19T18:00Z",
                    "competitions": [
                        {
                            "neutralSite": False,
                            "status": {"period": 0, "type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}},
                            "competitors": [
                                {"homeAway": "home", "score": "0", "team": {"id": "10", "shortDisplayName": "Short Home", "conferenceId": 5}},
                                {"homeAway": "away", "score": "0", "team": {"id": "20", "displayName": "Away Full", "conferenceId": "6"}},
                            ],
                        }
                    ],
                },
                {
                    "id": "5002",
                    "date": "2026-12-19T18:00Z",
                    "competitions": [
                        {
                            "status": {"period": 0, "type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}},
                            "competitors": [
                                {"homeAway": "home", "score": "0", "team": {"id": "10", "conferenceId": True}},
                                {"homeAway": "away", "score": "0", "team": {"id": "20", "displayName": "Away", "conferenceId": "6"}},
                            ],
                        }
                    ],
                },
                {
                    "id": "5003",
                    "date": "2026-12-19T18:00Z",
                    "competitions": [
                        {
                            "status": {"period": 0, "type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}},
                            "competitors": [
                                {"homeAway": "home", "score": "0", "team": {"id": "10", "displayName": " ", "conferenceId": "5"}},
                                {"homeAway": "away", "score": "0", "team": {"id": "20", "displayName": "Away", "conferenceId": "6"}},
                            ],
                        }
                    ],
                },
                {
                    "id": "5004",
                    "date": "2026-12-19T18:00Z",
                    "competitions": [
                        {
                            "status": {"period": 0, "type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}},
                            "competitors": [
                                {"homeAway": "home", "score": "0", "team": {"id": None, "displayName": "No ID", "conferenceId": "5"}},
                                {"homeAway": "away", "score": "0", "team": {"id": "20", "displayName": "Away", "conferenceId": "6"}},
                            ],
                        }
                    ],
                },
                {
                    "id": "5005",
                    "date": "2026-12-19T18:00Z",
                    "competitions": [
                        {
                            "status": {"period": 0, "type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}},
                            "competitors": [
                                {"homeAway": "home", "score": "0", "team": {"id": "10", "displayName": "X" * 130, "conferenceId": "5"}},
                                {"homeAway": "away", "score": "0", "team": {"id": "20", "displayName": "Away", "conferenceId": "6"}},
                            ],
                        }
                    ],
                },
            ],
        }
    )
    edge_entries, _edge_warns, edge_disc = parse_espn_scoreboard_payload(
        payload_json=edge_sb,
        league_config=ncaab_cfg,
        season="2026-2027",
        fetched_at_utc=FIXED_NOW,
        require_regular_season=False,
    )
    assert len(edge_entries) == 1
    assert edge_entries[0][1].home_team_name == "Short Home"
    # 5002 filtered (conferenceId=True treated as non-D1); 5003, 5004, 5005 discarded
    assert edge_disc == 3

    # Non-string/non-int conferenceId (e.g. dict) cleanly filtered out
    dict_conf_sb = json.dumps(
        {
            "season": {"type": 2, "year": 2027},
            "events": [
                {
                    "id": "5006",
                    "date": "2026-12-19T18:00Z",
                    "competitions": [
                        {
                            "status": {"period": 0, "type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}},
                            "competitors": [
                                {"homeAway": "home", "score": "0", "team": {"id": "10", "displayName": "Home", "conferenceId": {"bad": 1}}},
                                {"homeAway": "away", "score": "0", "team": {"id": "20", "displayName": "Away", "conferenceId": "6"}},
                            ],
                        }
                    ],
                }
            ],
        }
    )
    d_entries, d_warns, d_disc = parse_espn_scoreboard_payload(
        payload_json=dict_conf_sb,
        league_config=ncaab_cfg,
        season="2026-2027",
        fetched_at_utc=FIXED_NOW,
        require_regular_season=False,
    )
    assert d_entries == ()
    assert d_warns == []
    assert d_disc == 0


def test_t02_ncaab_espn_ingest_history_schedule_cache_and_nba_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "ncaab_hist.db"
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    ncaab_cfg = load_league_config(LeagueId.NCAAB)
    nba_cfg = load_league_config(LeagueId.NBA)
    transport, requests = _make_ncaab_transport()

    http_client = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url=ESPN_NBA_BASE_URL,
        cache_store=cache_store,
        daily_limit=50,
        transport=transport,
        clock_fn=_clock,
        sleep_fn=lambda _s: None,
    )
    ingestor = EspnStatsIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=50,
        http_client=http_client,
        clock_fn=_clock,
    )

    # Historical day = 2026-12-18 (< today 2026-12-20 - 1d -> TTL 30 days)
    rep_hist = ingestor.ingest_history(
        league_config=ncaab_cfg,
        season="2026-2027",
        start_date=date(2026, 12, 18),
        end_date=date(2026, 12, 18),
        max_calls=20,
    )
    # 1 scoreboard + 4 summaries (401921675, 401917973, 401999001, 401999002)
    assert rep_hist.league_id is LeagueId.NCAAB
    assert rep_hist.http_calls_made == 5
    assert rep_hist.box_score_pairs_upserted == 3
    assert rep_hist.games_upserted == 3
    assert rep_hist.records_discarded == 3  # period=1, non-numeric id, broken summary
    assert rep_hist.remaining_missing_box_scores == 0

    sb_req = next(r for r in requests if r.url.path == ESPN_NCAAB_SCOREBOARD_ENDPOINT)
    assert sb_req.url.params.get("groups") == ESPN_NCAAB_GROUPS
    assert sb_req.url.params.get("limit") == str(ESPN_NCAAB_LIMIT)
    assert sb_req.url.params.get("dates") == "20261218"

    sb_key, _ = SQLiteCacheStore.build_cache_key(
        provider=ExternalProvider.NBA_API,
        sanitized_endpoint=ESPN_NCAAB_SCOREBOARD_ENDPOINT,
        sanitized_params={"dates": "20261218", "groups": ESPN_NCAAB_GROUPS, "limit": ESPN_NCAAB_LIMIT},
    )
    cached_sb = cache_store.get_cached(sb_key)
    assert cached_sb is not None
    assert cached_sb.ttl_seconds == HISTORICAL_IMMUTABLE_TTL_SECONDS

    # Idempotent repeat skips completed game_ids & hits cache (0 new HTTP calls)
    calls_before = len(requests)
    rep_repeat = ingestor.ingest_history(
        league_config=ncaab_cfg,
        season="2026-2027",
        start_date=date(2026, 12, 18),
        end_date=date(2026, 12, 18),
        max_calls=20,
    )
    assert rep_repeat.http_calls_made == 0
    assert len(requests) == calls_before

    # ingest_schedule persists only non-FINAL game (401999006)
    rep_sched = ingestor.ingest_schedule(
        league_config=ncaab_cfg,
        season="2026-2027",
        dates=(date(2026, 12, 20),),
    )
    assert rep_sched.league_id is LeagueId.NCAAB
    assert rep_sched.games_upserted == 1

    # Cache-only schedule read succeeds with 0 HTTP calls
    rep_sched_cache = ingestor.ingest_schedule(
        league_config=ncaab_cfg,
        season="2026-2027",
        dates=(date(2026, 12, 20),),
        from_cache_only=True,
    )
    assert rep_sched_cache.http_calls_made == 0

    # Cache-only miss raises CacheEntryNotFoundError naming ncaab
    with pytest.raises(CacheEntryNotFoundError, match="ncaab"):
        ingestor.ingest_schedule(
            league_config=ncaab_cfg,
            season="2026-2027",
            dates=(date(2026, 12, 29),),
            from_cache_only=True,
        )

    # Coexistence and strict isolation with NBA in the exact same SQLite DB
    rep_nba = ingestor.ingest_history(
        league_config=nba_cfg,
        season="2026-2027",
        start_date=date(2026, 12, 18),
        end_date=date(2026, 12, 18),
        max_calls=20,
    )
    assert rep_nba.league_id is LeagueId.NBA
    assert rep_nba.box_score_pairs_upserted == 2

    ncaab_counts = count_league_rows(db_path=db_path, league_id=LeagueId.NCAAB)
    nba_counts = count_league_rows(db_path=db_path, league_id=LeagueId.NBA)
    assert ncaab_counts["games_final"] == 3
    assert ncaab_counts["games_scheduled"] == 1
    assert ncaab_counts["games_with_both_box_scores"] == 3
    assert nba_counts["games_final"] == 2
    assert nba_counts["games_scheduled"] == 0


def test_t03_ncaab_schedule_refresh_and_infer_league_season(tmp_path: Path) -> None:
    empty_db = tmp_path / "season.db"
    models_dir = tmp_path / "models"
    assert infer_league_season(
        league_id=LeagueId.NCAAB,
        db_path=empty_db,
        models_dir=models_dir,
        reference_date=date(2026, 12, 20),
    ) == "2026-2027"

    models_dir.mkdir(parents=True, exist_ok=True)
    (models_dir / "ncaab.json").write_text(json.dumps({"season": "2025-2026"}), encoding="utf-8")
    assert infer_league_season(
        league_id=LeagueId.NCAAB,
        db_path=empty_db,
        models_dir=models_dir,
        reference_date=date(2026, 12, 20),
    ) == "2025-2026"

    ncaab_cfg = load_league_config(LeagueId.NCAAB)
    el_cfg = load_league_config(LeagueId.EUROLEAGUE)
    transport, requests = _make_ncaab_transport()

    # E10: MOCK_MODE=true -> mock_fixture, 0 calls
    rep_mock = refresh_league_schedule(
        env_settings=_make_env(empty_db, mock_mode=True),
        league_config=ncaab_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        transport=transport,
        clock_fn=_clock,
    )
    assert rep_mock.source == "mock_fixture"
    assert rep_mock.http_calls_made == 0
    assert requests == []

    # EuroLeague remains unsupported_league with 0 API-Basketball calls
    rep_el = refresh_league_schedule(
        env_settings=_make_env(empty_db, mock_mode=False),
        league_config=el_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        transport=httpx.MockTransport(lambda _r: pytest.fail("EuroLeague must not hit network")),
        clock_fn=_clock,
    )
    assert rep_el.source == "unsupported_league"
    assert rep_el.http_calls_made == 0

    # Live refresh -> espn_live, then warm cache -> espn_cache (isolated dir without 2025-2026 model)
    live_dir = tmp_path / "live_refresh"
    live_dir.mkdir(parents=True, exist_ok=True)
    live_db = live_dir / "ncaab_ref.db"
    rep_live = refresh_league_schedule(
        env_settings=_make_env(live_db, mock_mode=False),
        league_config=ncaab_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        start_date="2026-12-20",
        transport=transport,
        clock_fn=_clock,
    )
    assert rep_live.source == "espn_live"
    assert rep_live.http_calls_made == 2
    assert rep_live.games_upserted == 2
    assert all(r.url.params.get("groups") == ESPN_NCAAB_GROUPS for r in requests)

    rep_cache = refresh_league_schedule(
        env_settings=_make_env(live_db, mock_mode=False),
        league_config=ncaab_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        start_date="2026-12-20",
        transport=transport,
        clock_fn=_clock,
    )
    assert rep_cache.source == "espn_cache"
    assert rep_cache.http_calls_made == 0

    # E11: Hard Cap -> degraded
    cap_db = tmp_path / "ncaab_cap.db"
    cap_store = SQLiteCacheStore(cap_db)
    uid = cap_store.reserve_api_call(
        provider=ExternalProvider.NBA_API,
        sanitized_endpoint=ESPN_NCAAB_SCOREBOARD_ENDPOINT,
        now_utc=FIXED_NOW,
        daily_limit=1,
    )
    assert uid is not None
    cap_store.finalize_api_call(usage_id=uid, http_status=200, outcome="OK")
    rep_cap = refresh_league_schedule(
        env_settings=_make_env(cap_db, daily_nba_limit=1),
        league_config=ncaab_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        transport=httpx.MockTransport(lambda _r: pytest.fail("Should respect hard cap")),
        clock_fn=_clock,
    )
    assert rep_cap.source == "degraded"
    assert rep_cap.hard_cap_blocked is True

    # Upstream 503 -> degraded with redacted secret
    err_db = tmp_path / "ncaab_503.db"
    rep_err = refresh_league_schedule(
        env_settings=_make_env(err_db),
        league_config=ncaab_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(503, text=f"upstream fail {SECRET_KEY}")
        ),
        clock_fn=_clock,
    )
    assert rep_err.source == "degraded"
    assert rep_err.partial is True
    assert SECRET_KEY not in " ".join(rep_err.warnings)


def test_t04_ncaab_cli_auto_espn_daily_sync_and_provider_guards(tmp_path: Path) -> None:
    db_path = tmp_path / "cli_ncaab.db"
    live_env = _make_env(db_path, mock_mode=False, daily_nba_limit=30)
    transport, _requests = _make_ncaab_transport()

    # auto -> espn for ncaab ingest-history
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        [
            "ingest-history",
            "--league",
            "ncaab",
            "--season",
            "2026-2027",
            "--start-date",
            "2026-12-18",
            "--end-date",
            "2026-12-18",
            "--max-calls",
            "10",
            "--json",
        ],
        env_settings=live_env,
        transport=transport,
        clock_fn=_clock,
        stdout=out,
        stderr=err,
    )
    assert code == 0
    payload = json.loads(out.getvalue())
    assert payload["league_id"] == "ncaab"
    assert payload["provider"] == "nba_api"
    assert payload["box_score_pairs_upserted"] == 3

    # auto -> espn for ncaab ingest-schedule
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        ["ingest-schedule", "--league", "ncaab", "--season", "2026-2027", "--days", "1", "--json"],
        env_settings=live_env,
        transport=transport,
        clock_fn=_clock,
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert json.loads(out.getvalue())["games_upserted"] == 1

    # E12: euroleague --provider espn and ncaab --provider nba_api -> exit 1
    for bad_args in (
        ["ingest-history", "--league", "euroleague", "--season", "2026-2027", "--provider", "espn"],
        ["ingest-schedule", "--league", "euroleague", "--season", "2026-2027", "--provider", "espn"],
        ["ingest-history", "--league", "ncaab", "--season", "2026-2027", "--provider", "nba_api"],
        ["daily-sync", "--league", "euroleague", "--season", "2026-2027", "--provider", "espn"],
        ["daily-sync", "--league", "ncaab", "--season", "2026-2027", "--provider", "nba_api"],
    ):
        out, err = io.StringIO(), io.StringIO()
        assert (
            pipeline_main(
                bad_args,
                env_settings=live_env,
                transport=transport,
                clock_fn=_clock,
                stdout=out,
                stderr=err,
            )
            == 1
        )

    # E10: MOCK_MODE=true blocked -> exit 1
    mock_env = _make_env(tmp_path / "mock.db", mock_mode=True)
    out, err = io.StringIO(), io.StringIO()
    assert (
        pipeline_main(
            ["ingest-schedule", "--league", "ncaab", "--season", "2026-2027"],
            env_settings=mock_env,
            transport=transport,
            clock_fn=_clock,
            stdout=out,
            stderr=err,
        )
        == 1
    )

    # daily-sync runs settlement even when history is partial (max_calls=1)
    partial_db = tmp_path / "daily_ncaab.db"
    partial_env = _make_env(partial_db, mock_mode=False, daily_nba_limit=30)
    sync_rep = run_daily_sync(
        env_settings=partial_env,
        league_config=load_league_config(LeagueId.NCAAB),
        season="2026-2027",
        history_days=1,
        schedule_days=1,
        max_calls=1,
        provider="auto",
        transport=transport,
        clock_fn=_clock,
    )
    assert sync_rep.league_id is LeagueId.NCAAB
    assert sync_rep.partial is True
    assert sync_rep.settlement_report is not None
    assert sync_rep.schedule_report is not None
    assert sync_rep.schedule_report.games_upserted == 1


def test_t05_ncaab_end_to_end_odds_match_training_and_auto_settle(tmp_path: Path) -> None:
    ncaab_cfg = load_league_config(LeagueId.NCAAB)

    # 1. Deterministic NFKD + alias matching between ESPN displayName and The Odds API fixture
    sb_entries, _, _ = parse_espn_scoreboard_payload(
        payload_json=_fixture_text("espn_ncaab_scoreboard_sample.json"),
        league_config=ncaab_cfg,
        season="2026-2027",
        fetched_at_utc=FIXED_NOW,
        require_regular_season=False,
    )
    uconn_game = next(g for _eid, g in sb_entries if g.game_id == "espn_ncaab_401999006")
    odds_events, _ = normalize_league_odds_payload(
        payload_json=ODDS_NCAAB_FIXTURE.read_text(encoding="utf-8"),
        league_config=ncaab_cfg,
        fetched_at_utc=datetime(2026, 11, 25, 1, 45, 0, tzinfo=timezone.utc),
    )
    match_result = match_odds_events_to_games(
        league_config=ncaab_cfg,
        odds_events=odds_events,
        candidate_games=(uconn_game,),
    )
    assert len(match_result.matched) == 1
    assert match_result.matched[0].game.game_id == "espn_ncaab_401999006"
    assert match_result.matched[0].odds_event.odds_event_id == "odds-ncaa-g-future"

    # 2. Offline walk-forward training on espn_ncaab_* re-keyed NCAAB fixtures
    db_path = tmp_path / "ncaab_e2e.db"
    models_dir = tmp_path / "models"
    repo = StatsHistoryRepository(db_path)

    raw_games = json.loads((MODELING_NCAAB_DIR / "games.json").read_text(encoding="utf-8"))
    raw_boxes = json.loads((MODELING_NCAAB_DIR / "box_scores.json").read_text(encoding="utf-8"))
    team_map: dict[str, str] = {}

    def _map_team(old_id: str) -> str:
        if old_id not in team_map:
            team_map[old_id] = f"espn_ncaab_{9000 + len(team_map)}"
        return team_map[old_id]

    games: list[GameRecord] = []
    for raw in raw_games:
        gid = f"espn_ncaab_{raw['game_id'].replace('ncaab-', '')}"
        game = GameRecord(
            league_id=LeagueId.NCAAB,
            game_id=gid,
            season=str(raw["season"]),
            tipoff_utc=parse_utc_iso(str(raw["tipoff_utc"])),
            status=GameStatus(str(raw["status"])),
            home_team_id=_map_team(str(raw["home_team_id"])),
            home_team_name=str(raw["home_team_name"]),
            away_team_id=_map_team(str(raw["away_team_id"])),
            away_team_name=str(raw["away_team_name"]),
            is_neutral_site=bool(raw["is_neutral_site"]),
            home_score=int(raw["home_score"]) if raw["home_score"] is not None else None,
            away_score=int(raw["away_score"]) if raw["away_score"] is not None else None,
            overtime_periods=int(raw["overtime_periods"]),
            updated_at_utc=parse_utc_iso(str(raw["updated_at_utc"])),
        )
        games.append(game)

    repo.upsert_games(league_id=LeagueId.NCAAB, games=games)
    game_by_old_id = {raw["game_id"]: game for raw, game in zip(raw_games, games, strict=True)}
    for old_gid, pair in raw_boxes.items():
        game = game_by_old_id[old_gid]
        boxes = tuple(
            TeamBoxScoreRecord(
                league_id=LeagueId.NCAAB,
                game_id=game.game_id,
                tipoff_utc=parse_utc_iso(str(item["tipoff_utc"])),
                team_id=_map_team(str(item["team_id"])),
                opponent_team_id=_map_team(str(item["opponent_team_id"])),
                is_home=bool(item["is_home"]),
                points=int(item["points"]),
                fgm=int(item["fgm"]),
                fga=int(item["fga"]),
                fg3m=int(item["fg3m"]),
                fg3a=int(item["fg3a"]),
                ftm=int(item["ftm"]),
                fta=int(item["fta"]),
                orb=int(item["orb"]),
                drb=int(item["drb"]),
                reb=int(item["reb"]),
                assists=int(item["assists"]),
                steals=int(item["steals"]),
                blocks=int(item["blocks"]),
                turnovers=int(item["turnovers"]),
                personal_fouls=int(item["personal_fouls"]),
            )
            for item in pair
        )
        assert len(boxes) == 2
        repo.upsert_game_box_scores(
            league_id=LeagueId.NCAAB,
            game=game,
            box_scores=(boxes[0], boxes[1]),
        )

    last_tipoff = max(g.tipoff_utc for g in games)
    fit_as_of = last_tipoff + timedelta(hours=6)

    # Confirm FeatureBuilder v2 travel degrades neutrally for NCAAB
    sample_target = TargetGame.from_game_record(games[-1])
    feats = FeatureBuilder(repository=repo, league_config=ncaab_cfg).build_matchup_features(
        target=sample_target,
        as_of_utc=sample_target.tipoff_utc,
    )
    assert feats.critical_data_complete is True
    assert feats.v2_features is not None
    assert feats.v2_features.home.travel_km == 0.0
    assert feats.v2_features.home.abs_tz_shift == 0.0
    assert feats.v2_features.altitude_game is False

    train_rep = train_and_persist_league_model(
        db_path=db_path,
        models_dir=models_dir,
        league_config=ncaab_cfg,
        season=games[0].season,
        fit_as_of_utc=fit_as_of,
        walk_forward_config=WalkForwardConfig(min_train_games=40, test_block_games=10),
        allow_below_baseline=True,
        clock_fn=lambda: fit_as_of,
    )
    assert train_rep.league_id is LeagueId.NCAAB
    loaded = load_persisted_model(
        models_dir=models_dir,
        league_config=ncaab_cfg,
        as_of_utc=fit_as_of,
    )
    assert loaded.model.distribution is DistributionFamily.STUDENT_T
    assert loaded.model.df == 5.0

    # 3. Auto-settle an APROBAR paper signal against FINAL game espn_ncaab_401921675 (76-74)
    final_game = next(g for _eid, g in sb_entries if g.game_id == "espn_ncaab_401921675")
    repo.upsert_games(league_id=LeagueId.NCAAB, games=(final_game,))
    paper_repo = PaperTradingRepository(db_path)
    as_of_bet = final_game.tipoff_utc - timedelta(hours=1)
    paper_repo.insert_signal(
        league_id=LeagueId.NCAAB,
        record=SignalRecord(
            league_id=LeagueId.NCAAB,
            game_id=final_game.game_id,
            odds_event_id="odds-ncaa-401921675",
            as_of_utc=as_of_bet,
            usage_date_utc=as_of_bet.strftime("%Y-%m-%d"),
            tipoff_utc=final_game.tipoff_utc,
            market=MarketType.SPREAD,
            is_alternate=False,
            selection=Selection.HOME,
            line=-1.5,
            bookmaker_key="pinnacle",
            decimal_odds=1.95,
            model_version=train_rep.model_version,
            features_json="{}",
            raw_odds_json="{}",
            fair_odds=1.80,
            model_prob=0.56,
            market_fair_prob=0.50,
            ev_pct=9.2,
            recommended_stake_pct=0.01,
            stake_pct=0.01,
            breakers=(),
            gemini_json='{"qualitative_flag":"clear"}',
            verdict=SignalVerdict.APROBAR,
        )
    )
    settle_rep = auto_settle_league_signals(
        db_path=db_path,
        league_id=LeagueId.NCAAB,
        as_of_utc=final_game.tipoff_utc + timedelta(hours=3),
    )
    assert settle_rep.settled_count == 1
    assert settle_rep.items[0].outcome is SettlementOutcome.WIN
