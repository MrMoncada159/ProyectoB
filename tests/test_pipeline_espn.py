"""Offline tests for Spec 08b ESPN NBA ingestor, CLI integration, and API-Basketball errors (T01-T06)."""

from __future__ import annotations

from datetime import date, datetime, timezone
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
    ExternalAPIError,
    ExternalProvider,
    HttpClientConfig,
    ResilientHttpClient,
    SQLiteCacheStore,
    StatsHistoryRepository,
    UnsupportedProviderForLeagueError,
    WarningCode,
)
from backend.leagues import LeagueId, load_league_config
from backend.pipeline import (
    ESPN_NBA_BASE_URL,
    ESPN_SCOREBOARD_ENDPOINT,
    ESPN_SUMMARY_ENDPOINT,
    HISTORICAL_IMMUTABLE_TTL_SECONDS,
    NBA_CANONICAL_TEAMS,
    CacheEntryNotFoundError,
    CanonicalTeamNotFoundError,
    EspnStatsIngestor,
    count_league_rows,
    main as pipeline_main,
    parse_api_basketball_games_payload,
    parse_espn_scoreboard_payload,
    parse_espn_summary_payload,
    resolve_nba_by_espn_tricode,
)
from backend.pipeline.api_basketball_ingestor import parse_enriched_box_scores_payload

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "pipeline"
FIXED_NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in ESPN tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _clock() -> datetime:
    return FIXED_NOW


def _fixture_text(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def test_t01_espn_tricode_catalog_complete_and_strict() -> None:
    assert len(NBA_CANONICAL_TEAMS) == 30
    assert len({entry.espn_tricode for entry in NBA_CANONICAL_TEAMS}) == 30
    expected_overrides = {
        "GS": "141",
        "NO": "150",
        "NY": "151",
        "SA": "158",
        "UTAH": "160",
        "WSH": "161",
    }
    for abbr, expected_id in expected_overrides.items():
        assert resolve_nba_by_espn_tricode(abbr.lower()).api_basketball_team_id == expected_id
    with pytest.raises(CanonicalTeamNotFoundError):
        resolve_nba_by_espn_tricode("ALL")


def test_t02_espn_ingest_history_accounting_ot_ttl_and_resume(tmp_path: Path) -> None:
    db_path = tmp_path / "espn_hist.db"
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    nba_cfg = load_league_config(LeagueId.NBA)
    scoreboard_json = _fixture_text("espn_scoreboard_sample.json")
    summaries = json.loads(_fixture_text("espn_summary_sample.json"))
    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.url.path}?{request.url.query.decode()}")
        if request.url.path == ESPN_SCOREBOARD_ENDPOINT:
            return httpx.Response(200, text=scoreboard_json)
        event_id = request.url.params["event"]
        return httpx.Response(200, text=json.dumps(summaries[event_id]))

    http_client = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url=ESPN_NBA_BASE_URL,
        cache_store=cache_store,
        daily_limit=50,
        transport=httpx.MockTransport(_handler),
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

    rep = ingestor.ingest_history(
        league_config=nba_cfg,
        season="2026-2027",
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 20),
        max_calls=20,
    )
    # 1 scoreboard + 3 summaries (401900001, 401900002, 401900003); 401900003 discarded for accounting
    assert rep.http_calls_made == 4
    assert rep.box_score_pairs_upserted == 2
    assert rep.games_upserted == 2
    # 401900006 All-Star on scoreboard + 401900003 broken summary
    assert rep.records_discarded == 2
    assert rep.remaining_missing_box_scores == 0
    assert any(w.code is WarningCode.MALFORMED_UPSTREAM_RECORD for w in rep.warnings)

    # Verify historical scoreboard TTL = 30 days
    sb_key, _ = SQLiteCacheStore.build_cache_key(
        provider=ExternalProvider.NBA_API,
        sanitized_endpoint=ESPN_SCOREBOARD_ENDPOINT,
        sanitized_params={"dates": "20261220"},
    )
    cached_sb = cache_store.get_cached(sb_key)
    assert cached_sb is not None
    assert cached_sb.ttl_seconds == HISTORICAL_IMMUTABLE_TTL_SECONDS

    # Verify OT=1, neutral site, canonical IDs, totalTurnovers vs fallback turnovers
    finals = stats_repo.list_completed_games(
        league_id=LeagueId.NBA,
        as_of_utc=datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
        season="2026-2027",
    )
    by_id = {g.game_id: g for g in finals}
    assert set(by_id) == {"espn_401900001", "espn_401900002"}
    assert by_id["espn_401900001"].home_team_id == "161"
    assert by_id["espn_401900001"].away_team_id == "141"
    assert by_id["espn_401900001"].overtime_periods == 0
    assert by_id["espn_401900002"].overtime_periods == 1
    assert by_id["espn_401900002"].is_neutral_site is True

    boxes_1 = stats_repo.get_game_box_scores(
        league_id=LeagueId.NBA,
        game_id="espn_401900001",
        as_of_utc=datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
    )
    b1_map = {b.team_id: b for b in boxes_1}
    assert b1_map["161"].turnovers == 22  # totalTurnovers used, not player turnovers=20
    assert b1_map["141"].turnovers == 9

    boxes_2 = stats_repo.get_game_box_scores(
        league_id=LeagueId.NBA,
        game_id="espn_401900002",
        as_of_utc=datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
    )
    b2_map = {b.team_id: b for b in boxes_2}
    assert b2_map["151"].turnovers == 11  # fallback to turnovers when totalTurnovers missing

    # Re-run skips already completed game_ids (0 extra /summary calls; scoreboard hits cache)
    calls_before = len(calls)
    rep_2 = ingestor.ingest_history(
        league_config=nba_cfg,
        season="2026-2027",
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 20),
        max_calls=20,
    )
    assert len(calls) == calls_before  # completed games skipped; unpersisted 401900003 hits cache (0 HTTP)
    assert rep_2.http_calls_made == 0


def test_t03_espn_ingest_schedule_only_non_final_and_cache_only(tmp_path: Path) -> None:
    db_path = tmp_path / "espn_sched.db"
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    nba_cfg = load_league_config(LeagueId.NBA)

    # Future date with season=null and score="0"
    future_sb = json.dumps(
        {
            "season": None,
            "events": [
                {
                    "id": "401910169",
                    "date": "2026-12-23T00:00Z",
                    "competitions": [
                        {
                            "neutralSite": False,
                            "status": {
                                "period": 0,
                                "type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False},
                            },
                            "competitors": [
                                {"homeAway": "home", "score": "0", "team": {"abbreviation": "WSH"}},
                                {"homeAway": "away", "score": "0", "team": {"abbreviation": "TOR"}},
                            ],
                        }
                    ],
                },
                {
                    "id": "401910100",
                    "date": "2026-12-22T00:00Z",
                    "competitions": [
                        {
                            "status": {
                                "period": 4,
                                "type": {"name": "STATUS_FINAL", "state": "post", "completed": True},
                            },
                            "competitors": [
                                {"homeAway": "home", "score": "100", "team": {"abbreviation": "BOS"}},
                                {"homeAway": "away", "score": "90", "team": {"abbreviation": "MIA"}},
                            ],
                        }
                    ],
                },
            ],
        }
    )

    bare = EspnStatsIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=10,
        clock_fn=_clock,
    )
    with pytest.raises(CacheEntryNotFoundError):
        bare.ingest_schedule(
            league_config=nba_cfg,
            season="2026-2027",
            dates=(date(2026, 12, 22),),
            from_cache_only=True,
        )
    with pytest.raises(AdapterValidationError):
        bare.ingest_schedule(
            league_config=nba_cfg,
            season="2026-2027",
            dates=(),
            from_cache_only=False,
        )
    with pytest.raises(AdapterValidationError):
        bare.ingest_schedule(
            league_config=nba_cfg,
            season="2026-2027",
            dates=(date(2026, 12, 22),),
            from_cache_only=False,
        )

    http_client = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url=ESPN_NBA_BASE_URL,
        cache_store=cache_store,
        daily_limit=10,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=future_sb)),
        clock_fn=_clock,
        sleep_fn=lambda _s: None,
    )
    ingestor = EspnStatsIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=10,
        http_client=http_client,
        clock_fn=_clock,
    )
    rep = ingestor.ingest_schedule(
        league_config=nba_cfg,
        season="2026-2027",
        dates=(date(2026, 12, 22),),
    )
    assert rep.games_upserted == 1
    assert rep.http_calls_made == 1
    counts = count_league_rows(db_path=db_path, league_id=LeagueId.NBA)
    assert counts["games_scheduled"] == 1
    assert counts["games_final"] == 0

    # Cache-only schedule uses 0 HTTP calls
    rep_cached = ingestor.ingest_schedule(
        league_config=nba_cfg,
        season="2026-2027",
        dates=(date(2026, 12, 22),),
        from_cache_only=True,
    )
    assert rep_cached.http_calls_made == 0
    assert rep_cached.games_upserted == 1


def test_t04_espn_batches_hard_cap_and_upstream_503(tmp_path: Path) -> None:
    db_path = tmp_path / "espn_cap.db"
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    nba_cfg = load_league_config(LeagueId.NBA)
    scoreboard_json = _fixture_text("espn_scoreboard_sample.json")
    summaries = json.loads(_fixture_text("espn_summary_sample.json"))

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == ESPN_SCOREBOARD_ENDPOINT:
            return httpx.Response(200, text=scoreboard_json)
        return httpx.Response(200, text=json.dumps(summaries[request.url.params["event"]]))

    http_client = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url=ESPN_NBA_BASE_URL,
        cache_store=cache_store,
        daily_limit=2,
        transport=httpx.MockTransport(_handler),
        clock_fn=_clock,
        sleep_fn=lambda _s: None,
    )
    ingestor = EspnStatsIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=2,
        http_client=http_client,
        clock_fn=_clock,
    )

    # Budget 2: 1 scoreboard + 1 summary = 2 used; 2 summaries remain pending
    r1 = ingestor.ingest_history(
        league_config=nba_cfg,
        season="2026-2027",
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 20),
        max_calls=10,
    )
    assert r1.http_calls_made == 2
    assert r1.box_score_pairs_upserted == 1
    assert r1.remaining_missing_box_scores == 2
    assert r1.partial is True
    assert r1.hard_cap_blocked is True

    # Already exhausted cap blocks before hitting network
    r2 = ingestor.ingest_history(
        league_config=nba_cfg,
        season="2026-2027",
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 20),
        max_calls=5,
    )
    assert r2.http_calls_made == 0
    assert r2.hard_cap_blocked is True
    assert any(w.code is WarningCode.DAILY_HARD_CAP_REACHED for w in r2.warnings)

    # Cache-only history parses cached scoreboard/summary and marks remaining pending
    r_cache = ingestor.ingest_history(
        league_config=nba_cfg,
        season="2026-2027",
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 20),
        max_calls=5,
        from_cache_only=True,
    )
    assert r_cache.from_cache_only is True
    assert r_cache.remaining_missing_box_scores == 2
    assert r_cache.partial is True

    # Validation checks
    with pytest.raises(UnsupportedProviderForLeagueError):
        ingestor.ingest_history(
            league_config=load_league_config(LeagueId.EUROLEAGUE),
            season="2026-2027",
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 20),
            max_calls=1,
        )
    with pytest.raises(AdapterValidationError):
        ingestor.ingest_history(
            league_config=nba_cfg,
            season="2026-2027",
            start_date=date(2026, 12, 21),
            end_date=date(2026, 12, 20),
            max_calls=1,
        )
    with pytest.raises(AdapterValidationError):
        ingestor.ingest_history(
            league_config=nba_cfg,
            season="2026-2027",
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 20),
            max_calls=0,
        )

    # Upstream 503 raises ExternalAPIError
    err_db = tmp_path / "espn_503.db"
    err_cache = SQLiteCacheStore(err_db)
    err_repo = StatsHistoryRepository(err_db)
    err_client = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url=ESPN_NBA_BASE_URL,
        cache_store=err_cache,
        daily_limit=10,
        config=HttpClientConfig(timeout_seconds=2.0, max_retries=0, base_backoff_seconds=0.0),
        transport=httpx.MockTransport(lambda _r: httpx.Response(503, text="down")),
        clock_fn=_clock,
        sleep_fn=lambda _s: None,
    )
    err_ing = EspnStatsIngestor(
        cache_store=err_cache,
        stats_repo=err_repo,
        daily_limit=10,
        http_client=err_client,
        clock_fn=_clock,
    )
    with pytest.raises(ExternalAPIError):
        err_ing.ingest_history(
            league_config=nba_cfg,
            season="2026-2027",
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 20),
            max_calls=5,
        )


def test_t05_cli_espn_auto_default_and_date_validation(tmp_path: Path) -> None:
    db_path = tmp_path / "cli_espn.db"
    live_env = EnvSettings(
        mock_mode=False,
        daily_nba_api_limit=20,
        api_basketball_key=SecretStr("K1"),
        odds_api_key=SecretStr("K2"),
        gemini_api_key=SecretStr("K3"),
        sqlite_db_path=db_path,
    )
    scoreboard_json = _fixture_text("espn_scoreboard_sample.json")
    summaries = json.loads(_fixture_text("espn_summary_sample.json"))

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == ESPN_SCOREBOARD_ENDPOINT:
            return httpx.Response(200, text=scoreboard_json)
        return httpx.Response(200, text=json.dumps(summaries[request.url.params["event"]]))

    transport = httpx.MockTransport(_handler)

    # Default auto -> espn for NBA ingest-schedule
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        ["ingest-schedule", "--league", "nba", "--season", "2026-2027", "--days", "1", "--json"],
        env_settings=live_env,
        transport=transport,
        clock_fn=_clock,
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert json.loads(out.getvalue())["games_upserted"] == 1

    # Default auto -> espn for NBA ingest-history with explicit start/end dates
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        [
            "ingest-history",
            "--league",
            "nba",
            "--season",
            "2026-2027",
            "--start-date",
            "2026-12-20",
            "--end-date",
            "2026-12-20",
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
    assert json.loads(out.getvalue())["box_score_pairs_upserted"] == 2

    # Partial exit code 2 on fresh DB (1 scoreboard call hits --max-calls=1; summaries stay pending)
    partial_env = live_env.model_copy(update={"sqlite_db_path": tmp_path / "cli_partial.db"})
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        [
            "ingest-history",
            "--league",
            "nba",
            "--season",
            "2026-2027",
            "--provider",
            "espn",
            "--start-date",
            "2026-12-19",
            "--end-date",
            "2026-12-19",
            "--max-calls",
            "1",
        ],
        env_settings=partial_env,
        transport=transport,
        clock_fn=_clock,
        stdout=out,
        stderr=err,
    )
    assert code == 2

    # Validation errors -> exit 1
    for bad_args in (
        ["ingest-history", "--league", "euroleague", "--season", "2026-2027", "--provider", "espn"],
        ["ingest-history", "--league", "ncaab", "--season", "2026-2027", "--provider", "nba_api"],
        ["ingest-history", "--league", "nba", "--season", "2026-2027", "--start-date", "2026-12-21", "--end-date", "2026-12-20"],
        ["ingest-history", "--league", "nba", "--season", "2026-2027", "--start-date", "bad-date"],
        ["ingest-history", "--league", "nba", "--season", "2026-2027", "--days", "0"],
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


def test_t06_api_basketball_errors_field_and_espn_parser_edges() -> None:
    nba_cfg = load_league_config(LeagueId.NBA)
    blocked_payload = json.dumps(
        {
            "results": 0,
            "errors": {"plan": "Free plans do not have access to this season, try from 2022 to 2024."},
            "response": [],
        }
    )
    games, warnings, discarded = parse_api_basketball_games_payload(
        payload_json=blocked_payload,
        league_config=nba_cfg,
        season="2026-2027",
        fetched_at_utc=FIXED_NOW,
    )
    assert games == ()
    assert discarded == 0
    assert len(warnings) == 1
    assert "API-Basketball upstream error:" in warnings[0].message
    assert "Free plans do not have access" in warnings[0].message

    # Empty errors dict produces no warning
    clean_payload = json.dumps({"results": 0, "errors": {}, "response": []})
    _, clean_warnings, _ = parse_api_basketball_games_payload(
        payload_json=clean_payload,
        league_config=nba_cfg,
        season="2024-2025",
        fetched_at_utc=FIXED_NOW,
    )
    assert clean_warnings == []

    # Box scores payload with errors raises descriptive AdapterValidationError
    sample_game = parse_espn_scoreboard_payload(
        payload_json=_fixture_text("espn_scoreboard_sample.json"),
        league_config=nba_cfg,
        season="2026-2027",
        fetched_at_utc=FIXED_NOW,
        require_regular_season=True,
    )[0][0][1]
    with pytest.raises(AdapterValidationError, match="API-Basketball upstream error:"):
        parse_enriched_box_scores_payload(
            payload_json=blocked_payload,
            league_config=nba_cfg,
            game=sample_game,
        )

    # Extra ESPN parser edge branches
    bad_events = json.dumps({"season": {"type": 2, "year": 2027}, "events": [{"id": ""}]})
    _, bad_w, bad_d = parse_espn_scoreboard_payload(
        payload_json=bad_events,
        league_config=nba_cfg,
        season="2026-2027",
        fetched_at_utc=FIXED_NOW,
        require_regular_season=True,
    )
    assert bad_d == 1 and len(bad_w) == 1

    with pytest.raises(AdapterValidationError):
        parse_espn_summary_payload(
            payload_json=json.dumps({"boxscore": {"teams": []}}),
            league_config=nba_cfg,
            game=sample_game,
        )
    with pytest.raises(AdapterValidationError):
        parse_espn_summary_payload(
            payload_json=json.dumps(
                {
                    "boxscore": {
                        "teams": [
                            {"homeAway": "home", "team": {"abbreviation": "WSH"}, "statistics": []},
                            {"homeAway": "home", "team": {"abbreviation": "GS"}, "statistics": []},
                        ]
                    }
                }
            ),
            league_config=nba_cfg,
            game=sample_game,
        )
    # Wrong abbreviation vs GameRecord
    with pytest.raises(AdapterValidationError):
        parse_espn_summary_payload(
            payload_json=json.dumps(
                {
                    "boxscore": {
                        "teams": [
                            {"homeAway": "home", "team": {"abbreviation": "BOS"}, "statistics": []},
                            {"homeAway": "away", "team": {"abbreviation": "GS"}, "statistics": []},
                        ]
                    }
                }
            ),
            league_config=nba_cfg,
            game=sample_game,
        )
