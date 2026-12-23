"""Offline tests for Spec 08 ingestion, canonical teams, cache-only, and db queries (T01-T04)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
import socket

import httpx
from pydantic import SecretStr
import pytest

from backend.adapters import (
    AdapterValidationError,
    ExternalAPIError,
    ExternalProvider,
    GameRecord,
    GameStatus,
    HttpClientConfig,
    InvalidAsOfUtcError,
    ResilientHttpClient,
    SecretConfigurationError,
    SecretRedactor,
    SQLiteCacheStore,
    StatsHistoryRepository,
    UnsupportedProviderForLeagueError,
    WarningCode,
    format_utc_iso,
)
from backend.leagues import LeagueId, load_league_config
from backend.pipeline import (
    NBA_CANONICAL_TEAMS,
    NBA_STATS_HEADERS,
    ApiBasketballIngestor,
    CacheEntryNotFoundError,
    CanonicalTeamNotFoundError,
    NbaLeagueGameLogIngestor,
    count_league_rows,
    list_completed_game_ids_with_box_scores,
    list_final_games_missing_box_scores,
    list_scheduled_games,
    normalize_nba_season,
    parse_api_basketball_games_payload,
    parse_enriched_box_scores_payload,
    resolve_nba_by_api_basketball_id,
    resolve_nba_by_espn_team_id,
    resolve_nba_by_espn_tricode,
    resolve_nba_by_stats_id,
    resolve_nba_by_tricode,
)
from backend.pipeline.nba_bulk import (
    _compute_overtime_periods,
    _extract_result_rows,
    _matchup_side,
    _row_int,
    _row_str,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "pipeline"
FIXED_NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
SECRET_KEY = "SUPER_SECRET_BASKET_KEY_999"


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in pipeline ingestion tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _clock() -> datetime:
    return FIXED_NOW


def _load_fixture_text(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def test_t02_canonical_teams_unique_and_strict_resolution() -> None:
    assert len(NBA_CANONICAL_TEAMS) == 30
    assert len({e.api_basketball_team_id for e in NBA_CANONICAL_TEAMS}) == 30
    assert len({e.stats_nba_team_id for e in NBA_CANONICAL_TEAMS}) == 30
    assert len({e.tricode for e in NBA_CANONICAL_TEAMS}) == 30
    assert len({e.espn_tricode for e in NBA_CANONICAL_TEAMS}) == 30
    assert len({e.espn_team_id for e in NBA_CANONICAL_TEAMS}) == 30
    assert len({e.canonical_name for e in NBA_CANONICAL_TEAMS}) == 30

    den = resolve_nba_by_stats_id("1610612743")
    assert den.api_basketball_team_id == "139"
    assert den.tricode == "DEN"
    assert resolve_nba_by_api_basketball_id("139") == den
    assert resolve_nba_by_tricode("den") == den
    assert resolve_nba_by_espn_tricode("wsh").api_basketball_team_id == "161"
    assert resolve_nba_by_espn_tricode("utah").api_basketball_team_id == "160"
    assert resolve_nba_by_espn_team_id("14").tricode == "MIA"
    assert resolve_nba_by_espn_team_id("12").api_basketball_team_id == "144"

    with pytest.raises(CanonicalTeamNotFoundError):
        resolve_nba_by_stats_id("9999999999")
    with pytest.raises(CanonicalTeamNotFoundError):
        resolve_nba_by_api_basketball_id("7322")
    with pytest.raises(CanonicalTeamNotFoundError):
        resolve_nba_by_tricode("ALL")
    with pytest.raises(CanonicalTeamNotFoundError):
        resolve_nba_by_espn_tricode("ALL")
    with pytest.raises(CanonicalTeamNotFoundError):
        resolve_nba_by_espn_team_id("99")


def test_t01_nba_leaguegamelog_bulk_reconciliation_and_validation(tmp_path: Path) -> None:
    db_path = tmp_path / "nba_bulk.db"
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    nba_cfg = load_league_config(LeagueId.NBA)

    # Preload API-Basketball /games cache entry for reconciliation (game 415001 DEN vs LAL)
    api_games_payload = _load_fixture_text("api_basketball_nba_games.json")
    api_key_hash, api_canon = SQLiteCacheStore.build_cache_key(
        provider=ExternalProvider.API_BASKETBALL,
        sanitized_endpoint="/games",
        sanitized_params={"league": nba_cfg.stats_league_id, "season": "2024-2025"},
    )
    cache_store.set_cached(
        cache_key=api_key_hash,
        provider=ExternalProvider.API_BASKETBALL,
        sanitized_endpoint="/games",
        params_canonical_json=api_canon,
        payload_json=api_games_payload,
        fetched_at_utc=FIXED_NOW,
        ttl_seconds=900,
    )

    gamelog_payload = _load_fixture_text("nba_leaguegamelog_sample.json")
    captured_requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(200, text=gamelog_payload)

    http_client = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url="https://stats.nba.com/stats",
        cache_store=cache_store,
        daily_limit=80,
        transport=httpx.MockTransport(_handler),
        clock_fn=_clock,
        sleep_fn=lambda _s: None,
    )
    ingestor = NbaLeagueGameLogIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        http_client=http_client,
        clock_fn=_clock,
    )

    report = ingestor.ingest_season(league_config=nba_cfg, season="2024-2025")
    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.url.path == "/stats/leaguegamelog"
    for hdr_k, hdr_v in NBA_STATS_HEADERS.items():
        assert req.headers.get(hdr_k.lower()) == hdr_v

    assert report.http_calls_made == 1
    assert report.games_upserted == 2
    assert report.box_score_pairs_upserted == 2
    # 0022400003 orphan, 0022400004 dual vs., 0032400001 non-NBA, 0022400005 MIN=100
    assert report.records_discarded == 4
    # Game 0022400001 reconciled with 415001; game 0022400002 used 23:00:00Z fallback
    assert report.tipoff_fallback_count == 1
    assert any(w.code is WarningCode.MALFORMED_UPSTREAM_RECORD for w in report.warnings)

    finals = stats_repo.list_completed_games(
        league_id=LeagueId.NBA,
        as_of_utc=datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
        season="2024-2025",
    )
    by_id = {g.game_id: g for g in finals}
    assert set(by_id) == {"415001", "0022400002"}
    assert by_id["415001"].home_team_id == "139"
    assert by_id["415001"].away_team_id == "145"
    assert by_id["415001"].tipoff_utc == datetime(2025, 1, 10, 21, 30, 0, tzinfo=timezone.utc)
    assert by_id["0022400002"].overtime_periods == 1
    assert by_id["0022400002"].tipoff_utc == datetime(2025, 1, 12, 23, 0, 0, tzinfo=timezone.utc)

    # Idempotent cache-only re-run makes 0 HTTP calls
    cached_report = ingestor.ingest_season(
        league_config=nba_cfg, season="2024-25", from_cache_only=True
    )
    assert cached_report.http_calls_made == 0
    assert cached_report.games_upserted == 2
    assert len(captured_requests) == 1

    # Non-NBA league rejected
    euro_cfg = load_league_config(LeagueId.EUROLEAGUE)
    with pytest.raises(UnsupportedProviderForLeagueError):
        ingestor.ingest_season(league_config=euro_cfg, season="2024-2025")


def test_nba_bulk_helpers_and_edge_cases(tmp_path: Path) -> None:
    assert normalize_nba_season("2024-2025") == "2024-25"
    assert normalize_nba_season("2024-25") == "2024-25"
    for bad_season in ("2024-2027", "2024-27", "2024"):
        with pytest.raises(AdapterValidationError):
            normalize_nba_season(bad_season)

    for bad_payload in (
        "[]",
        "{}",
        json.dumps({"resultSets": ["bad"]}),
        json.dumps({"resultSets": [{"headers": [1], "rowSet": []}]}),
        json.dumps({"resultSets": [{"headers": ["A", "B"], "rowSet": [["only_one"]]}]}),
    ):
        with pytest.raises(AdapterValidationError):
            _extract_result_rows(bad_payload)

    assert _row_int({"TO": 12}, "TOV", fallback_key="TO") == 12
    with pytest.raises(AdapterValidationError):
        _row_int({"TOV": True}, "TOV")
    with pytest.raises(AdapterValidationError):
        _row_str({"X": None}, "X")
    with pytest.raises(AdapterValidationError):
        _row_str({"X": "  "}, "X")
    with pytest.raises(AdapterValidationError):
        _compute_overtime_periods({"MIN": True})
    with pytest.raises(AdapterValidationError):
        _compute_overtime_periods({"MIN": 200})
    with pytest.raises(AdapterValidationError):
        _compute_overtime_periods({"MIN": 252})
    assert _compute_overtime_periods({"MIN": 265}) == 1
    assert _matchup_side("DEN vs. LAL") is True
    assert _matchup_side("LAL @ DEN") is False
    with pytest.raises(AdapterValidationError):
        _matchup_side("DEN - LAL")

    # Missing cache entry in cache-only & missing HTTP client in live mode
    db_path = tmp_path / "nba_edges.db"
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    nba_cfg = load_league_config(LeagueId.NBA)
    bare_ingestor = NbaLeagueGameLogIngestor(
        cache_store=cache_store, stats_repo=stats_repo, http_client=None, clock_fn=_clock
    )
    with pytest.raises(CacheEntryNotFoundError):
        bare_ingestor.ingest_season(
            league_config=nba_cfg, season="2024-2025", from_cache_only=True
        )
    with pytest.raises(AdapterValidationError):
        bare_ingestor.ingest_season(
            league_config=nba_cfg, season="2024-2025", from_cache_only=False
        )


def test_t03_api_basketball_resumable_batches_enrichment_and_hard_cap(tmp_path: Path) -> None:
    db_path = tmp_path / "euro.db"
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    redactor = SecretRedactor((SECRET_KEY,))
    euro_cfg = load_league_config(LeagueId.EUROLEAGUE)
    games_payload = _load_fixture_text("api_basketball_euro_games.json")
    stats_map = json.loads(_load_fixture_text("api_basketball_team_stats_minimal.json"))

    seen_headers: list[str | None] = []
    stats_calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers.get("x-apisports-key"))
        if request.url.path == "/games":
            return httpx.Response(200, text=games_payload)
        gid = request.url.params["id"]
        stats_calls.append(gid)
        return httpx.Response(200, text=json.dumps(stats_map[gid]))

    http_client = ResilientHttpClient(
        provider=ExternalProvider.API_BASKETBALL,
        base_url="https://v1.basketball.api-sports.io",
        cache_store=cache_store,
        daily_limit=4,
        redactor=redactor,
        transport=httpx.MockTransport(_handler),
        clock_fn=_clock,
        sleep_fn=lambda _s: None,
    )
    ingestor = ApiBasketballIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=4,
        http_client=http_client,
        api_key=SecretStr(SECRET_KEY),
        clock_fn=_clock,
    )

    # Run 1: /games (1 call) + 2 box scores = 3 total calls used; 3 games remain
    r1 = ingestor.ingest_history(league_config=euro_cfg, season="2024-2025", max_calls=2)
    assert r1.http_calls_made == 3
    assert r1.box_score_pairs_upserted == 2
    assert r1.remaining_missing_box_scores == 3
    assert r1.partial is True
    assert r1.hard_cap_blocked is False
    assert all(h == SECRET_KEY for h in seen_headers)
    assert SECRET_KEY not in r1.model_dump_json()

    # Run 2: /games hits cache (0 calls); only 1 daily budget slot left out of 4
    r2 = ingestor.ingest_history(league_config=euro_cfg, season="2024-2025", max_calls=10)
    assert r2.box_score_pairs_upserted == 1
    assert r2.remaining_missing_box_scores == 2
    assert r2.partial is True
    assert r2.hard_cap_blocked is True

    # Run 3: cap already exhausted (0 remaining) -> blocks immediately with 0 new network calls
    before_calls = len(stats_calls)
    r3 = ingestor.ingest_history(league_config=euro_cfg, season="2024-2025", max_calls=5)
    assert len(stats_calls) == before_calls
    assert r3.hard_cap_blocked is True
    assert r3.partial is True
    assert r3.remaining_missing_box_scores == 2
    assert any(w.code is WarningCode.DAILY_HARD_CAP_REACHED for w in r3.warnings)

    # Validate schedule-only + cache-only + max_calls <= 0
    with pytest.raises(AdapterValidationError):
        ingestor.ingest_history(league_config=euro_cfg, season="2024-2025", max_calls=0)

    r_sched = ingestor.ingest_schedule(
        league_config=euro_cfg, season="2024-2025", from_cache_only=True
    )
    assert r_sched.http_calls_made == 0
    assert r_sched.games_upserted == 1
    counts = count_league_rows(db_path=db_path, league_id=LeagueId.EUROLEAGUE, season="2024-2025")
    assert counts["games_scheduled"] == 1
    assert counts["games_final"] == 3
    assert counts["games_with_both_box_scores"] == 3
    assert counts["games_missing_box_scores"] == 0

    # Cache-only history parses cached boxes and reports remaining uncached games
    r_hist_cache = ingestor.ingest_history(
        league_config=euro_cfg, season="2024-2025", max_calls=10, from_cache_only=True
    )
    assert r_hist_cache.from_cache_only is True
    assert r_hist_cache.http_calls_made == 0
    assert r_hist_cache.remaining_missing_box_scores == 2


def test_t04_cache_only_and_upstream_errors(tmp_path: Path) -> None:
    db_path = tmp_path / "cache_only.db"
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    nba_cfg = load_league_config(LeagueId.NBA)

    bare = ApiBasketballIngestor(
        cache_store=cache_store, stats_repo=stats_repo, daily_limit=10, clock_fn=_clock
    )
    with pytest.raises(CacheEntryNotFoundError):
        bare.ingest_schedule(league_config=nba_cfg, season="2024-2025", from_cache_only=True)
    with pytest.raises(SecretConfigurationError):
        bare.ingest_schedule(league_config=nba_cfg, season="2024-2025", from_cache_only=False)
    with pytest.raises(SecretConfigurationError):
        bare.ingest_history(
            league_config=nba_cfg, season="2024-2025", max_calls=1, from_cache_only=False
        )

    # Preload NBA /games cache with FT + NS + All-Star + invalid row
    cache_key, canon = SQLiteCacheStore.build_cache_key(
        provider=ExternalProvider.API_BASKETBALL,
        sanitized_endpoint="/games",
        sanitized_params={"league": nba_cfg.stats_league_id, "season": "2024-2025"},
    )
    cache_store.set_cached(
        cache_key=cache_key,
        provider=ExternalProvider.API_BASKETBALL,
        sanitized_endpoint="/games",
        params_canonical_json=canon,
        payload_json=_load_fixture_text("api_basketball_nba_games.json"),
        fetched_at_utc=FIXED_NOW,
        ttl_seconds=900,
    )
    report = bare.ingest_schedule(league_config=nba_cfg, season="2024-2025", from_cache_only=True)
    assert report.http_calls_made == 0
    # Only the non-FINAL valid game (415999) is persisted; zero orphan FINAL rows!
    assert report.games_upserted == 1
    assert report.records_discarded == 2
    counts = count_league_rows(db_path=db_path, league_id=LeagueId.NBA)
    assert counts["games_final"] == 0
    assert counts["games_scheduled"] == 1

    # Upstream 503 propagates cleanly as ExternalAPIError with secret redacted
    redactor = SecretRedactor((SECRET_KEY,))

    def _err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text=f"upstream down key={SECRET_KEY}")

    err_client = ResilientHttpClient(
        provider=ExternalProvider.API_BASKETBALL,
        base_url="https://v1.basketball.api-sports.io",
        cache_store=cache_store,
        daily_limit=10,
        config=HttpClientConfig(timeout_seconds=2.0, max_retries=0, base_backoff_seconds=0.0),
        redactor=redactor,
        transport=httpx.MockTransport(_err_handler),
        clock_fn=_clock,
        sleep_fn=lambda _s: None,
    )
    err_ingestor = ApiBasketballIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=10,
        http_client=err_client,
        api_key=SecretStr(SECRET_KEY),
        clock_fn=_clock,
    )
    with pytest.raises(ExternalAPIError) as exc_info:
        err_ingestor.ingest_schedule(league_config=nba_cfg, season="2025-2026")
    assert SECRET_KEY not in str(exc_info.value)


def test_parse_helpers_and_db_queries_edge_cases(tmp_path: Path) -> None:
    euro_cfg = load_league_config(LeagueId.EUROLEAGUE)
    parent = GameRecord(
        league_id=LeagueId.EUROLEAGUE,
        game_id="9001",
        season="2024-2025",
        tipoff_utc=datetime(2025, 1, 5, 19, 0, 0, tzinfo=timezone.utc),
        status=GameStatus.FINAL,
        home_team_id="501",
        home_team_name="Real Madrid",
        away_team_id="502",
        away_team_name="FC Barcelona",
        home_score=84,
        away_score=78,
        overtime_periods=0,
        updated_at_utc=FIXED_NOW,
    )
    minimal_payload = json.loads(_load_fixture_text("api_basketball_team_stats_minimal.json"))["9001"]
    home_box, away_box = parse_enriched_box_scores_payload(
        payload_json=json.dumps(minimal_payload),
        league_config=euro_cfg,
        game=parent,
    )
    assert home_box.team_id == "501"
    assert home_box.opponent_team_id == "502"
    assert home_box.points == 84
    assert away_box.team_id == "502"
    assert away_box.is_home is False

    # Bad response shapes
    with pytest.raises(AdapterValidationError):
        parse_api_basketball_games_payload(
            payload_json='{"response": "bad"}',
            league_config=euro_cfg,
            season="2024-2025",
            fetched_at_utc=FIXED_NOW,
        )
    with pytest.raises(AdapterValidationError):
        parse_enriched_box_scores_payload(
            payload_json='{"response": []}',
            league_config=euro_cfg,
            game=parent,
        )

    # Bad team ID in box score
    wrong_team = json.loads(json.dumps(minimal_payload))
    wrong_team["response"][0]["team"]["id"] = 999
    with pytest.raises(AdapterValidationError):
        parse_enriched_box_scores_payload(
            payload_json=json.dumps(wrong_team),
            league_config=euro_cfg,
            game=parent,
        )

    # Non-existent DB and naive cutoff
    missing_db = tmp_path / "does_not_exist.db"
    assert list_scheduled_games(db_path=missing_db, league_id=LeagueId.NBA, not_before_utc=FIXED_NOW) == ()
    assert list_final_games_missing_box_scores(db_path=missing_db, league_id=LeagueId.NBA, season="2024-2025") == ()
    assert list_completed_game_ids_with_box_scores(db_path=missing_db, league_id=LeagueId.NBA) == frozenset()
    assert count_league_rows(db_path=missing_db, league_id=LeagueId.NBA)["games_total"] == 0

    with pytest.raises(InvalidAsOfUtcError):
        list_scheduled_games(
            db_path=missing_db,
            league_id=LeagueId.NBA,
            not_before_utc=datetime(2026, 1, 1, 0, 0, 0),
        )
    with pytest.raises(AdapterValidationError):
        list_final_games_missing_box_scores(
            db_path=missing_db, league_id=LeagueId.NBA, season="2024-2025", limit=0
        )

    # SQLite DB initialized with cache table only (no games table yet)
    cache_only_db = tmp_path / "cache_only_tables.db"
    SQLiteCacheStore(cache_only_db)
    assert list_scheduled_games(db_path=cache_only_db, league_id=LeagueId.NBA, not_before_utc=FIXED_NOW) == ()
    assert list_final_games_missing_box_scores(db_path=cache_only_db, league_id=LeagueId.NBA, season="2024-2025") == ()
    assert count_league_rows(db_path=cache_only_db, league_id=LeagueId.NBA)["games_total"] == 0

    # Scheduled games isolation & cutoff filtering
    real_db = tmp_path / "sched.db"
    repo = StatsHistoryRepository(real_db)
    future_nba = GameRecord(
        league_id=LeagueId.NBA,
        game_id="sched-1",
        season="2026-2027",
        tipoff_utc=datetime(2027, 1, 10, 0, 0, 0, tzinfo=timezone.utc),
        status=GameStatus.SCHEDULED,
        home_team_id="139",
        home_team_name="Denver Nuggets",
        away_team_id="145",
        away_team_name="Los Angeles Lakers",
        updated_at_utc=FIXED_NOW,
    )
    past_nba = GameRecord(
        league_id=LeagueId.NBA,
        game_id="sched-past",
        season="2026-2027",
        tipoff_utc=datetime(2026, 1, 10, 0, 0, 0, tzinfo=timezone.utc),
        status=GameStatus.SCHEDULED,
        home_team_id="139",
        home_team_name="Denver Nuggets",
        away_team_id="145",
        away_team_name="Los Angeles Lakers",
        updated_at_utc=FIXED_NOW,
    )
    repo.upsert_games(league_id=LeagueId.NBA, games=(future_nba, past_nba))
    repo.upsert_games(
        league_id=LeagueId.EUROLEAGUE,
        games=(parent,),
    )
    listed = list_scheduled_games(db_path=real_db, league_id=LeagueId.NBA, not_before_utc=FIXED_NOW)
    assert [g.game_id for g in listed] == ["sched-1"]
    missing = list_final_games_missing_box_scores(
        db_path=real_db, league_id=LeagueId.EUROLEAGUE, season="2024-2025", limit=1
    )
    assert [g.game_id for g in missing] == ["9001"]
    assert format_utc_iso(listed[0].tipoff_utc) == "2027-01-10T00:00:00.000000Z"


def test_api_basketball_extra_validation_and_malformed_box_branches(tmp_path: Path) -> None:
    euro_cfg = load_league_config(LeagueId.EUROLEAGUE)
    parent = GameRecord(
        league_id=LeagueId.EUROLEAGUE,
        game_id="9001",
        season="2024-2025",
        tipoff_utc=datetime(2025, 1, 5, 19, 0, 0, tzinfo=timezone.utc),
        status=GameStatus.FINAL,
        home_team_id="501",
        home_team_name="Real Madrid",
        away_team_id="502",
        away_team_name="FC Barcelona",
        home_score=84,
        away_score=78,
        overtime_periods=0,
        updated_at_utc=FIXED_NOW,
    )

    # Games payload validation edge branches
    bad_games = {
        "response": [
            "not-a-dict",
            {"id": "", "date": "2025-01-05T19:00:00Z"},
            {"id": 1, "date": "2025-01-05T19:00:00Z", "status": {"short": "BAD"}},
            {
                "id": 2,
                "date": "2025-01-05T19:00:00Z",
                "status": {"short": "FT"},
                "teams": {"home": {"id": "", "name": "A"}, "away": {"id": "2", "name": "B"}},
                "scores": {"home": {"total": 80}, "away": {"total": 70}},
            },
            {
                "id": 3,
                "date": "2025-01-05T19:00:00Z",
                "status": {"short": "AOT"},
                "is_neutral_site": "yes",
                "teams": {"home": {"id": "1", "name": "A"}, "away": {"id": "2", "name": "B"}},
                "scores": {"home": {"total": 80, "over_time": 10}, "away": {"total": 75, "over_time": 5}},
            },
            {
                "id": 4,
                "date": "2025-01-05T19:00:00Z",
                "status": {"short": "AOT"},
                "overtime_periods": 2,
                "teams": {"home": {"id": "1", "name": "A"}, "away": {"id": "2", "name": "B"}},
                "scores": {"home": {"total": 90, "over_time": 14}, "away": {"total": 88, "over_time": 12}},
            },
            {
                "id": 5,
                "date": "2025-01-05T19:00:00Z",
                "status": {"short": "AOT"},
                "teams": {"home": {"id": "1", "name": "A"}, "away": {"id": "2", "name": "B"}},
                "scores": {"home": {"total": 80, "over_time": 10}, "away": {"total": 75, "over_time": 5}},
            },
        ]
    }
    parsed, warnings, discarded = parse_api_basketball_games_payload(
        payload_json=json.dumps(bad_games),
        league_config=euro_cfg,
        season="2024-2025",
        fetched_at_utc=FIXED_NOW,
    )
    assert [g.game_id for g in parsed] == ["4", "5"]
    assert parsed[0].overtime_periods == 2
    assert parsed[1].overtime_periods == 1
    assert discarded == 5
    assert len(warnings) == 5

    # Box-score edge validation branches
    minimal = json.loads(_load_fixture_text("api_basketball_team_stats_minimal.json"))["9001"]

    with_explicit = json.loads(json.dumps(minimal))
    with_explicit["response"][0]["is_home"] = True
    with_explicit["response"][0]["team"]["opponent_id"] = "502"
    with_explicit["response"][0]["game"] = {"date": "2025-01-05T19:00:00+00:00"}
    with_explicit["response"][0]["points"] = 84
    with_explicit["response"][1]["is_home"] = False
    with_explicit["response"][1]["team"]["opponent_id"] = "501"
    with_explicit["response"][1]["points"] = 78
    h_b, a_b = parse_enriched_box_scores_payload(
        payload_json=json.dumps(with_explicit),
        league_config=euro_cfg,
        game=parent,
    )
    assert h_b.points == 84 and a_b.points == 78

    for mutator in (
        lambda p: p["response"][0].__setitem__("is_home", "true"),
        lambda p: p["response"][0].__setitem__("points", "84"),
        lambda p: p["response"][0].__setitem__("is_home", False),
        lambda p: p["response"][0]["team"].__setitem__("opponent_id", "999"),
        lambda p: p["response"][0]["field_goals"].__setitem__("attempts", "bad"),
        lambda p: p["response"][0]["rebounds"].__setitem__("total", 1),
    ):
        broken = json.loads(json.dumps(minimal))
        mutator(broken)
        with pytest.raises(AdapterValidationError):
            parse_enriched_box_scores_payload(
                payload_json=json.dumps(broken),
                league_config=euro_cfg,
                game=parent,
            )

    # Cached malformed box score in from_cache_only mode is discarded cleanly
    db_path = tmp_path / "malformed_cache.db"
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    games_key, games_canon = SQLiteCacheStore.build_cache_key(
        provider=ExternalProvider.API_BASKETBALL,
        sanitized_endpoint="/games",
        sanitized_params={"league": euro_cfg.stats_league_id, "season": "2024-2025"},
    )
    cache_store.set_cached(
        cache_key=games_key,
        provider=ExternalProvider.API_BASKETBALL,
        sanitized_endpoint="/games",
        params_canonical_json=games_canon,
        payload_json=_load_fixture_text("api_basketball_euro_games.json"),
        fetched_at_utc=FIXED_NOW,
        ttl_seconds=900,
    )
    bad_box_key, bad_box_canon = SQLiteCacheStore.build_cache_key(
        provider=ExternalProvider.API_BASKETBALL,
        sanitized_endpoint="/games/statistics/teams",
        sanitized_params={"id": "9001"},
    )
    cache_store.set_cached(
        cache_key=bad_box_key,
        provider=ExternalProvider.API_BASKETBALL,
        sanitized_endpoint="/games/statistics/teams",
        params_canonical_json=bad_box_canon,
        payload_json='{"response": []}',
        fetched_at_utc=FIXED_NOW,
        ttl_seconds=900,
    )
    ingestor = ApiBasketballIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=10,
        clock_fn=_clock,
    )
    cache_rep = ingestor.ingest_history(
        league_config=euro_cfg, season="2024-2025", max_calls=5, from_cache_only=True
    )
    assert cache_rep.records_discarded == 1
    assert cache_rep.partial is True

    # Live loop discards malformed box score without stopping batch
    stats_map = json.loads(_load_fixture_text("api_basketball_team_stats_minimal.json"))

    def _mixed_handler(request: httpx.Request) -> httpx.Response:
        gid = request.url.params["id"]
        if gid == "9001":
            return httpx.Response(200, text='{"response": []}')
        return httpx.Response(200, text=json.dumps(stats_map[gid]))

    live_db = tmp_path / "mixed_live.db"
    live_cache = SQLiteCacheStore(live_db)
    live_repo = StatsHistoryRepository(live_db)
    live_cache.set_cached(
        cache_key=games_key,
        provider=ExternalProvider.API_BASKETBALL,
        sanitized_endpoint="/games",
        params_canonical_json=games_canon,
        payload_json=_load_fixture_text("api_basketball_euro_games.json"),
        fetched_at_utc=FIXED_NOW,
        ttl_seconds=900,
    )
    live_client = ResilientHttpClient(
        provider=ExternalProvider.API_BASKETBALL,
        base_url="https://v1.basketball.api-sports.io",
        cache_store=live_cache,
        daily_limit=5,
        transport=httpx.MockTransport(_mixed_handler),
        clock_fn=_clock,
        sleep_fn=lambda _s: None,
    )
    live_ing = ApiBasketballIngestor(
        cache_store=live_cache,
        stats_repo=live_repo,
        daily_limit=5,
        http_client=live_client,
        api_key=SecretStr(SECRET_KEY),
        clock_fn=_clock,
    )
    mixed_rep = live_ing.ingest_history(
        league_config=euro_cfg, season="2024-2025", max_calls=2
    )
    assert mixed_rep.records_discarded == 1
    assert mixed_rep.box_score_pairs_upserted == 1
    assert mixed_rep.partial is True
