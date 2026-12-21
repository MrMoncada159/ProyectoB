"""Mandatory verification suite for Spec 03 — Stats Adapters & Shared Resilience."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
import socket
import traceback

import httpx
from pydantic import SecretStr, ValidationError
import pytest

from backend.adapters import (
    API_BASKETBALL_BASE_URL,
    NBA_API_BASE_URL,
    AdapterValidationError,
    ApiBasketballStatsAdapter,
    DailyHardCapExceededError,
    DataLeakageError,
    EnvSettings,
    ExternalAPIError,
    ExternalProvider,
    FixtureLoadError,
    GameRecord,
    GameStatus,
    HttpClientConfig,
    InvalidAsOfUtcError,
    LeagueIsolationError,
    MockStatsAdapter,
    NbaStatsHttpAdapter,
    ResilientHttpClient,
    SecretConfigurationError,
    SecretRedactor,
    SQLiteCacheStore,
    StatsHistoryRepository,
    TeamBoxScoreRecord,
    UnsupportedProviderForLeagueError,
    WarningCode,
    build_stats_adapter,
    connect_sqlite,
    format_utc_iso,
    load_env_settings,
    parse_upstream_utc,
    parse_utc_iso,
    validate_as_of_utc,
)
from backend.leagues import LeagueId, StatsProvider, load_all_league_configs, load_league_config

REPO_ROOT = Path(__file__).resolve().parent.parent
ADAPTERS_DIR = REPO_ROOT / "backend" / "adapters"
FIXTURES_ROOT = REPO_ROOT / "tests" / "fixtures"

T_REF = datetime(2026, 11, 15, 0, 0, 0, tzinfo=timezone.utc)
SEASON = "2026-2027"
SUPER_SECRET = "SUPER_SECRET_KEY_999"


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee zero real network calls across the entire adapters test suite."""

    def _forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Network socket usage is forbidden in stats_adapters tests")

    monkeypatch.setattr(socket, "socket", _forbidden)


def _seed_all_leagues(repo: StatsHistoryRepository) -> None:
    adapter = MockStatsAdapter(clock_fn=lambda: T_REF)
    for lid, cfg in load_all_league_configs().items():
        games = adapter.fetch_games(league_config=cfg, season=SEASON).data
        repo.upsert_games(league_id=lid, games=games)
        for game in games:
            if game.status is GameStatus.FINAL:
                boxes = adapter.fetch_game_box_scores(
                    league_config=cfg, game_id=game.game_id
                ).data
                repo.upsert_game_box_scores(league_id=lid, game=game, box_scores=boxes)


def _make_client(
    tmp_path: Path,
    handler: httpx.MockTransport,
    *,
    provider: ExternalProvider = ExternalProvider.API_BASKETBALL,
    daily_limit: int = 10,
    config: HttpClientConfig | None = None,
    redactor: SecretRedactor | None = None,
    clock_box: list[datetime] | None = None,
    sleeps: list[float] | None = None,
) -> tuple[ResilientHttpClient, SQLiteCacheStore]:
    store = SQLiteCacheStore(tmp_path / "cache.db")
    clock_fn = (lambda: T_REF) if clock_box is None else (lambda: clock_box[0])
    sleep_fn = (lambda s: sleeps.append(s)) if sleeps is not None else (lambda s: None)
    client = ResilientHttpClient(
        provider=provider,
        base_url=API_BASKETBALL_BASE_URL,
        cache_store=store,
        daily_limit=daily_limit,
        config=config,
        redactor=redactor,
        transport=handler,
        clock_fn=clock_fn,
        sleep_fn=sleep_fn,
    )
    return client, store


# ---------------------------------------------------------------------------
# Block A — Verifiable scenarios T01–T06 (Spec 03 §9)
# ---------------------------------------------------------------------------


def test_t01_end_to_end_mock_mode_all_leagues_and_cutoff(tmp_path: Path) -> None:
    repo = StatsHistoryRepository(tmp_path / "stats.db")
    _seed_all_leagues(repo)

    nba_games = repo.list_completed_games(league_id=LeagueId.NBA, as_of_utc=T_REF)
    assert [g.game_id for g in nba_games] == ["nba-g1", "nba-g2"]
    # Back-to-back check (< 30h) and OT game check
    rest_hours = (nba_games[1].tipoff_utc - nba_games[0].tipoff_utc).total_seconds() / 3600.0
    assert rest_hours < 30.0
    assert nba_games[1].overtime_periods == 1

    nba_boxes = repo.list_team_box_scores(league_id=LeagueId.NBA, as_of_utc=T_REF)
    assert len(nba_boxes) == 4
    assert all(b.tipoff_utc < T_REF for b in nba_boxes)

    el_games = repo.list_completed_games(league_id=LeagueId.EUROLEAGUE, as_of_utc=T_REF)
    assert [g.game_id for g in el_games] == ["el-g1"]

    ncaa_games = repo.list_completed_games(league_id=LeagueId.NCAAB, as_of_utc=T_REF)
    assert [g.game_id for g in ncaa_games] == ["ncaa-g1"]
    assert ncaa_games[0].is_neutral_site is True


def test_t02_api_basketball_normalization_cache_and_malformed_discard(
    tmp_path: Path,
) -> None:
    raw_games = json.loads(
        (FIXTURES_ROOT / "api_basketball" / "games.json").read_text(encoding="utf-8")
    )
    # Inject one corrupt FINAL tied game in listing (must be discarded with warning, not abort batch)
    raw_games["response"].append(
        {
            "id": 9999,
            "date": "2026-11-12T22:00:00+00:00",
            "status": {"short": "FT"},
            "teams": {
                "home": {"id": "MIA", "name": "Miami Heat"},
                "away": {"id": "NYK", "name": "New York Knicks"},
            },
            "scores": {
                "home": {"total": 100, "over_time": None},
                "away": {"total": 100, "over_time": None},
            },
            "is_neutral_site": False,
        }
    )
    raw_boxes = (FIXTURES_ROOT / "api_basketball" / "box_scores_1001.json").read_text(
        encoding="utf-8"
    )
    seen_headers: list[dict[str, str]] = []

    def _dispatch(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.url.path == "/games":
            return httpx.Response(200, text=json.dumps(raw_games))
        return httpx.Response(200, text=raw_boxes)

    client, store = _make_client(tmp_path, httpx.MockTransport(_dispatch), daily_limit=10)
    adapter = ApiBasketballStatsAdapter(
        http_client=client, api_key=SecretStr(SUPER_SECRET)
    )
    cfg = load_league_config(LeagueId.NBA)

    games_res = adapter.fetch_games(league_config=cfg, season=SEASON)
    assert len(games_res.data) == 3
    assert games_res.data[1].overtime_periods == 1
    assert games_res.data[2].status is GameStatus.SCHEDULED
    assert any(w.code is WarningCode.MALFORMED_UPSTREAM_RECORD for w in games_res.warnings)
    assert seen_headers[0].get("x-apisports-key") == SUPER_SECRET

    # Verify cache row stores fetched_at_utc and league cache_ttl_seconds
    with connect_sqlite(store.db_path) as conn:
        cache_row = conn.execute(
            "SELECT fetched_at_utc, ttl_seconds, endpoint, params_canonical_json "
            "FROM http_response_cache WHERE endpoint = '/games'"
        ).fetchone()
    assert cache_row is not None
    assert str(cache_row["fetched_at_utc"]) == format_utc_iso(T_REF)
    assert int(cache_row["ttl_seconds"]) == cfg.cache_ttl_seconds
    assert SUPER_SECRET not in str(cache_row["params_canonical_json"])
    assert store.count_usage(
        provider=ExternalProvider.API_BASKETBALL, usage_date_utc="2026-11-15"
    ) == 1

    boxes_res = adapter.fetch_game_box_scores(league_config=cfg, game_id="1001")
    home_box, away_box = boxes_res.data
    assert home_box.is_home is True and home_box.team_id == "BOS"
    assert away_box.is_home is False and away_box.team_id == "LAL"
    assert store.count_usage(
        provider=ExternalProvider.API_BASKETBALL, usage_date_utc="2026-11-15"
    ) == 2

    # Invalid root envelope fails closed
    bad_client, _ = _make_client(
        tmp_path / "bad_root",
        httpx.MockTransport(lambda req: httpx.Response(200, text='{"response": "bad"}')),
    )
    bad_adapter = ApiBasketballStatsAdapter(
        http_client=bad_client, api_key=SecretStr("valid-key")
    )
    with pytest.raises(AdapterValidationError):
        bad_adapter.fetch_games(league_config=cfg, season=SEASON)
    with pytest.raises(AdapterValidationError):
        bad_adapter.fetch_game_box_scores(league_config=cfg, game_id="1001")


def test_t03_nba_api_adapter_and_league_restriction(tmp_path: Path) -> None:
    raw_games = json.loads(
        (FIXTURES_ROOT / "nba_api" / "games.json").read_text(encoding="utf-8")
    )
    # Inject a malformed row to exercise individual discard
    raw_games["resultSets"][0]["rowSet"].append(
        ["BAD-OT", "2026-11-12T00:30:00Z", "final", "BOS", "Boston", "LAL", "Lakers", False, 100, 100, 0]
    )
    raw_boxes = (FIXTURES_ROOT / "nba_api" / "box_scores.json").read_text(encoding="utf-8")

    def _dispatch(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/leaguegamefinder"):
            return httpx.Response(200, text=json.dumps(raw_games))
        return httpx.Response(200, text=raw_boxes)

    store = SQLiteCacheStore(tmp_path / "nba.db")
    http_client = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url=NBA_API_BASE_URL,
        cache_store=store,
        daily_limit=80,
        transport=httpx.MockTransport(_dispatch),
        clock_fn=lambda: T_REF,
    )
    adapter = NbaStatsHttpAdapter(http_client=http_client)
    assert adapter.provider is StatsProvider.NBA_API

    nba_cfg = load_league_config(LeagueId.NBA)
    games_res = adapter.fetch_games(league_config=nba_cfg, season=SEASON)
    assert len(games_res.data) == 1
    assert games_res.data[0].game_id == "0022600101"
    assert any(w.code is WarningCode.MALFORMED_UPSTREAM_RECORD for w in games_res.warnings)

    boxes_res = adapter.fetch_game_box_scores(league_config=nba_cfg, game_id="0022600101")
    assert boxes_res.data[0].points == 114
    assert boxes_res.data[1].points == 108

    # E21: NBA_API rejected on Euroleague and NCAAB
    for other_league in (LeagueId.EUROLEAGUE, LeagueId.NCAAB):
        other_cfg = load_league_config(other_league)
        with pytest.raises(UnsupportedProviderForLeagueError):
            adapter.fetch_games(league_config=other_cfg, season=SEASON)
        with pytest.raises(UnsupportedProviderForLeagueError):
            adapter.fetch_game_box_scores(league_config=other_cfg, game_id="x")


def test_t04_four_factors_and_pace_inputs_complete(tmp_path: Path) -> None:
    repo = StatsHistoryRepository(tmp_path / "ff.db")
    _seed_all_leagues(repo)

    nba_cfg = load_league_config(LeagueId.NBA)
    ot_game = repo.get_completed_game(
        league_id=LeagueId.NBA, game_id="nba-g2", as_of_utc=T_REF
    )
    assert ot_game is not None
    actual_minutes = nba_cfg.regulation_minutes + 5 * ot_game.overtime_periods
    assert actual_minutes == 53

    pair = repo.get_game_box_scores(
        league_id=LeagueId.NBA, game_id="nba-g2", as_of_utc=T_REF
    )
    assert pair is not None
    off, opp = pair
    efg = (off.fgm + 0.5 * off.fg3m) / off.fga
    tov_pct = off.turnovers / (off.fga + 0.44 * off.fta + off.turnovers)
    orb_pct = off.orb / (off.orb + opp.drb)
    drb_pct = off.drb / (off.drb + opp.orb)
    ftr = off.ftm / off.fga
    poss = off.fga + 0.44 * off.fta - off.orb + off.turnovers
    pace = 48.0 * poss / actual_minutes

    assert 0.0 < efg < 1.0
    assert 0.0 < tov_pct < 1.0
    assert 0.0 < orb_pct < 1.0
    assert 0.0 < drb_pct < 1.0
    assert 0.0 < ftr < 1.0
    assert 70.0 < pace < 130.0


def test_t05_hard_cap_burst_audit_under_503_retries(tmp_path: Path) -> None:
    calls = 0

    def _always_503(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, text='{"error":"down"}')

    limit = 3
    client, store = _make_client(
        tmp_path,
        httpx.MockTransport(_always_503),
        daily_limit=limit,
        sleeps=[],
    )
    for i in range(5):
        with pytest.raises((ExternalAPIError, DailyHardCapExceededError)):
            client.get_json(endpoint=f"/games/{i}", ttl_seconds=60)

    assert calls == limit
    assert store.count_usage(
        provider=ExternalProvider.API_BASKETBALL, usage_date_utc="2026-11-15"
    ) == limit


def test_t06_static_hygiene() -> None:
    forbidden_modules = {"scipy", "sklearn", "torch", "tensorflow", "frontend"}
    forbidden_tokens = (
        "TODO",
        "FIXME",
        "NotImplementedError",
        "except:",
        "dotenv.load_dotenv",
    )

    py_files = sorted(ADAPTERS_DIR.rglob("*.py"))
    assert py_files

    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden_modules, f"{py_file}: forbidden {root}"
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                root = node.module.split(".")[0]
                assert root not in forbidden_modules, f"{py_file}: forbidden {root}"

        for token in forbidden_tokens:
            assert token not in source, f"{py_file}: forbidden token {token!r}"

        for lineno, line in enumerate(source.splitlines(), start=1):
            assert re.fullmatch(r"\s*pass\s*", line) is None, (
                f"{py_file}:{lineno}: standalone pass statement is forbidden"
            )


# ---------------------------------------------------------------------------
# Block B — Mandatory edge cases E01–E22 (Spec 03 §8)
# ---------------------------------------------------------------------------


def test_edge_cases_e01_to_e07_temporal_guard_and_league_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = StatsHistoryRepository(tmp_path / "temporal.db")
    _seed_all_leagues(repo)

    naive_dt = datetime(2026, 11, 15, 0, 0)
    non_utc_dt = datetime(2026, 11, 14, 19, 0, tzinfo=timezone(timedelta(hours=-5)))

    # E01 & E02 across all 4 read methods
    for bad_dt in (naive_dt, non_utc_dt):
        with pytest.raises(InvalidAsOfUtcError):
            repo.list_completed_games(league_id=LeagueId.NBA, as_of_utc=bad_dt)
        with pytest.raises(InvalidAsOfUtcError):
            repo.list_team_box_scores(league_id=LeagueId.NBA, as_of_utc=bad_dt)
        with pytest.raises(InvalidAsOfUtcError):
            repo.get_completed_game(
                league_id=LeagueId.NBA, game_id="nba-g1", as_of_utc=bad_dt
            )
        with pytest.raises(InvalidAsOfUtcError):
            repo.get_game_box_scores(
                league_id=LeagueId.NBA, game_id="nba-g1", as_of_utc=bad_dt
            )

    # E03: future game in get_completed_game
    with pytest.raises(DataLeakageError):
        repo.get_completed_game(
            league_id=LeagueId.NBA, game_id="nba-g-future", as_of_utc=T_REF
        )

    # E04: future box score in get_game_box_scores
    with pytest.raises(DataLeakageError):
        repo.get_game_box_scores(
            league_id=LeagueId.NBA, game_id="nba-g-future", as_of_utc=T_REF
        )

    # E05: exact boundary tipoff_utc == as_of_utc
    assert "nba-g-boundary" not in {
        g.game_id
        for g in repo.list_completed_games(league_id=LeagueId.NBA, as_of_utc=T_REF)
    }
    assert "nba-g-boundary" not in {
        b.game_id
        for b in repo.list_team_box_scores(league_id=LeagueId.NBA, as_of_utc=T_REF)
    }
    with pytest.raises(DataLeakageError):
        repo.get_completed_game(
            league_id=LeagueId.NBA, game_id="nba-g-boundary", as_of_utc=T_REF
        )
    with pytest.raises(DataLeakageError):
        repo.get_game_box_scores(
            league_id=LeagueId.NBA, game_id="nba-g-boundary", as_of_utc=T_REF
        )

    # E06: Python second lock catches row even if SQL filter is bypassed
    with connect_sqlite(tmp_path / "temporal.db") as conn:
        future_row = conn.execute(
            "SELECT * FROM games WHERE league_id = 'nba' AND game_id = 'nba-g-future'"
        ).fetchall()
    monkeypatch.setattr(repo, "_fetch_completed_game_rows", lambda **kw: future_row)
    with pytest.raises(DataLeakageError):
        repo.list_completed_games(league_id=LeagueId.NBA, as_of_utc=T_REF)

    # E07: cross-league read isolation and upsert rejection
    mock = MockStatsAdapter()
    euro_cfg = load_league_config(LeagueId.EUROLEAGUE)
    euro_games = mock.fetch_games(league_config=euro_cfg, season=SEASON).data
    with pytest.raises(LeagueIsolationError):
        repo.upsert_games(league_id=LeagueId.NBA, games=euro_games)
    monkeypatch.undo()
    nba_only = repo.list_completed_games(league_id=LeagueId.NBA, as_of_utc=T_REF)
    assert all(g.league_id is LeagueId.NBA for g in nba_only)


def test_edge_cases_e08_e09_e21_e22_mock_and_factory(tmp_path: Path) -> None:
    # E08: MOCK_MODE=true works with sockets blocked across all 3 leagues
    env_mock = EnvSettings(mock_mode=True, sqlite_db_path=tmp_path / "m.db")
    adapter = build_stats_adapter(
        provider=StatsProvider.API_BASKETBALL, env_settings=env_mock
    )
    for cfg in load_all_league_configs().values():
        res = adapter.fetch_games(league_config=cfg, season=SEASON)
        assert res.data
        assert any(w.code is WarningCode.MOCK_MODE_ACTIVE for w in res.warnings)

    # E09: MOCK_MODE=false without API_BASKETBALL_KEY raises (never falls back to mock)
    env_missing = EnvSettings(
        mock_mode=False,
        api_basketball_key=None,
        sqlite_db_path=tmp_path / "real.db",
    )
    with pytest.raises(SecretConfigurationError):
        build_stats_adapter(
            provider=StatsProvider.API_BASKETBALL, env_settings=env_missing
        )

    # E21: MockStatsAdapter(NBA_API) rejects Euroleague
    nba_mock = MockStatsAdapter(provider=StatsProvider.NBA_API)
    with pytest.raises(UnsupportedProviderForLeagueError):
        nba_mock.fetch_games(
            league_config=load_league_config(LeagueId.EUROLEAGUE), season=SEASON
        )

    # E22: missing and corrupt fixture files raise FixtureLoadError
    bad_mock = MockStatsAdapter(fixtures_dir=tmp_path / "missing")
    with pytest.raises(FixtureLoadError):
        bad_mock.fetch_games(
            league_config=load_league_config(LeagueId.NBA), season=SEASON
        )
    nba_dir = tmp_path / "bad_json" / "nba"
    nba_dir.mkdir(parents=True)
    (nba_dir / "games.json").write_text("{corrupt", encoding="utf-8")
    corrupt_mock = MockStatsAdapter(fixtures_dir=tmp_path / "bad_json")
    with pytest.raises(FixtureLoadError):
        corrupt_mock.fetch_games(
            league_config=load_league_config(LeagueId.NBA), season=SEASON
        )


def test_edge_cases_e10_to_e18_cache_hard_cap_retries_and_redaction(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    clock_box = [datetime(2026, 11, 15, 23, 55, 0, tzinfo=timezone.utc)]
    sleeps: list[float] = []
    call_count = 0

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(200, text=json.dumps({"seq": call_count}))

    client, store = _make_client(
        tmp_path / "cap",
        httpx.MockTransport(_ok_handler),
        daily_limit=2,
        clock_box=clock_box,
        sleeps=sleeps,
    )

    # Call 1 (miss) -> network call 1
    r1 = client.get_json(endpoint="/games", params={"league": 12}, ttl_seconds=60)
    assert r1.from_cache is False and r1.is_stale is False and call_count == 1

    # E10: Fresh cache hit within TTL -> 0 network calls, usage stays 1
    clock_box[0] = clock_box[0] + timedelta(seconds=30)
    r2 = client.get_json(endpoint="/games", params={"league": 12}, ttl_seconds=60)
    assert r2.from_cache is True and r2.is_stale is False and call_count == 1
    assert store.count_usage(
        provider=ExternalProvider.API_BASKETBALL, usage_date_utc="2026-11-15"
    ) == 1

    # Expire TTL -> call 2 reaches network and consumes slot 2/2
    clock_box[0] = clock_box[0] + timedelta(seconds=60)
    r3 = client.get_json(endpoint="/games", params={"league": 12}, ttl_seconds=60)
    assert r3.from_cache is False and call_count == 2

    # E11: Expire TTL again, hard cap 2/2 reached -> blocked, serves stale cache with warning
    clock_box[0] = clock_box[0] + timedelta(seconds=60)
    with caplog.at_level(logging.WARNING):
        r4 = client.get_json(endpoint="/games", params={"league": 12}, ttl_seconds=60)
    assert r4.from_cache is True and r4.is_stale is True and r4.hard_cap_blocked is True
    assert r4.warning_items[0][0] == WarningCode.DAILY_HARD_CAP_REACHED.value
    assert call_count == 2

    # E12: Hard cap reached with NO cached entry -> DailyHardCapExceededError
    with pytest.raises(DailyHardCapExceededError):
        client.get_json(endpoint="/uncached", ttl_seconds=60)
    assert call_count == 2

    # E13: Reset hard cap on next UTC day (2026-11-16)
    clock_box[0] = datetime(2026, 11, 16, 0, 1, 0, tzinfo=timezone.utc)
    r5 = client.get_json(endpoint="/uncached", ttl_seconds=60)
    assert r5.from_cache is False and call_count == 3
    assert store.count_usage(
        provider=ExternalProvider.API_BASKETBALL, usage_date_utc="2026-11-16"
    ) == 1

    # E14: Retry 429 -> 503 -> 200 with exponential backoff (0.5s, 1.0s)
    seq = iter([429, 503, 200])
    retry_sleeps: list[float] = []
    retry_client, _ = _make_client(
        tmp_path / "retry",
        httpx.MockTransport(
            lambda req: httpx.Response(next(seq), text='{"ok": true}')
        ),
        daily_limit=10,
        sleeps=retry_sleeps,
    )
    rr = retry_client.get_json(endpoint="/retry", ttl_seconds=60)
    assert rr.from_cache is False
    assert retry_sleeps == [0.5, 1.0]

    # E15: Exhaust retries with stale cache fallback AND without cache
    exp_clock = [T_REF]
    mode = {"fail": False}

    def _flaky(req: httpx.Request) -> httpx.Response:
        if mode["fail"]:
            return httpx.Response(503, text="down")
        return httpx.Response(200, text='{"cached": true}')

    stale_client, _ = _make_client(
        tmp_path / "stale",
        httpx.MockTransport(_flaky),
        daily_limit=20,
        clock_box=exp_clock,
        sleeps=[],
    )
    stale_client.get_json(endpoint="/s", ttl_seconds=60)
    exp_clock[0] = T_REF + timedelta(seconds=120)
    mode["fail"] = True
    fallback = stale_client.get_json(endpoint="/s", ttl_seconds=60)
    assert fallback.from_cache is True and fallback.is_stale is True
    assert fallback.warning_items[0][0] == WarningCode.STALE_CACHE_FALLBACK.value
    with pytest.raises(ExternalAPIError):
        stale_client.get_json(endpoint="/no-cache", ttl_seconds=60)

    # E16: 401 and 404 do NOT retry
    for status_code in (401, 404):
        attempts = 0

        def _non_retry(req: httpx.Request, code: int = status_code) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(code, text="client error")

        c4xx, _ = _make_client(
            tmp_path / f"c{status_code}",
            httpx.MockTransport(_non_retry),
            daily_limit=10,
            sleeps=[],
        )
        with pytest.raises(ExternalAPIError):
            c4xx.get_json(endpoint="/bad", ttl_seconds=60)
        assert attempts == 1

    # E17: timeout > 10s or max_retries > 2 rejected
    with pytest.raises(ValidationError):
        HttpClientConfig(timeout_seconds=12.0)
    with pytest.raises(ValidationError):
        HttpClientConfig(max_retries=3)

    # E18: secret redaction across logs, exceptions, tracebacks, and SQLite tables
    caplog.clear()
    redactor = SecretRedactor([SUPER_SECRET])

    def _leak_500(req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"upstream failed for {SUPER_SECRET}")

    def _leak_timeout(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout reaching https://example.com?apiKey={SUPER_SECRET}")

    for idx, fn in enumerate((_leak_500, _leak_timeout)):
        sec_client, sec_store = _make_client(
            tmp_path / f"sec{idx}",
            httpx.MockTransport(fn),
            daily_limit=10,
            redactor=redactor,
            sleeps=[],
        )
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ExternalAPIError) as exc_info:
                sec_client.get_json(
                    endpoint=f"/games?apiKey={SUPER_SECRET}",
                    params={"apiKey": SUPER_SECRET, "league": 12},
                    headers={"x-apisports-key": SUPER_SECRET},
                    ttl_seconds=60,
                )
        rendered_tb = "".join(traceback.format_exception(exc_info.value))
        assert SUPER_SECRET not in str(exc_info.value)
        assert SUPER_SECRET not in repr(exc_info.value)
        assert SUPER_SECRET not in rendered_tb
        assert SUPER_SECRET not in caplog.text
        with connect_sqlite(sec_store.db_path) as conn:
            dump = str(conn.execute("SELECT * FROM http_response_cache").fetchall())
            dump += str(conn.execute("SELECT * FROM api_usage_log").fetchall())
        assert SUPER_SECRET not in dump


def test_edge_cases_e19_e20_game_and_box_score_invariants() -> None:
    base_box: dict[str, object] = {
        "league_id": LeagueId.NBA,
        "game_id": "g1",
        "tipoff_utc": T_REF,
        "team_id": "BOS",
        "opponent_team_id": "LAL",
        "is_home": True,
        "points": 114,
        "fgm": 42,
        "fga": 86,
        "fg3m": 14,
        "fg3a": 36,
        "ftm": 16,
        "fta": 20,
        "orb": 10,
        "drb": 34,
        "reb": 44,
        "assists": 26,
        "steals": 8,
        "blocks": 5,
        "turnovers": 12,
        "personal_fouls": 19,
    }
    # Valid baseline
    TeamBoxScoreRecord.model_validate(base_box)

    # E19: accounting and shooting violations
    for patch in (
        {"points": 115},
        {"fg3m": 43, "points": 145},
        {"reb": 43},
        {"fga": 0},
        {"fgm": 90, "fga": 86},
        {"fg3a": 90, "fga": 86},
        {"fgm": 42, "fg3m": 5, "fg3a": 50, "fga": 86},
        {"ftm": 25, "fta": 20},
        {"opponent_team_id": "BOS"},
    ):
        with pytest.raises(ValidationError):
            TeamBoxScoreRecord.model_validate({**base_box, **patch})

    # E20: FINAL tied game, missing scores, home == away, SCHEDULED with scores
    base_game: dict[str, object] = {
        "league_id": LeagueId.NBA,
        "game_id": "g1",
        "season": SEASON,
        "tipoff_utc": T_REF,
        "status": GameStatus.FINAL,
        "home_team_id": "BOS",
        "home_team_name": "Boston Celtics",
        "away_team_id": "LAL",
        "away_team_name": "Los Angeles Lakers",
        "home_score": 114,
        "away_score": 108,
        "overtime_periods": 0,
        "updated_at_utc": T_REF,
    }
    GameRecord.model_validate(base_game)
    for patch in (
        {"away_score": 114},
        {"home_score": None},
        {"away_team_id": "BOS"},
        {"status": GameStatus.SCHEDULED, "home_score": 10, "away_score": 8},
        {"status": GameStatus.SCHEDULED, "home_score": None, "away_score": None, "overtime_periods": 1},
    ):
        with pytest.raises(ValidationError):
            GameRecord.model_validate({**base_game, **patch})


# ---------------------------------------------------------------------------
# Block C — Defensive branch coverage (>= 85% line & branch coverage)
# ---------------------------------------------------------------------------


def test_env_settings_clock_and_factory_branches(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n\n"
        "MOCK_MODE='false'\n"
        'API_BASKETBALL_KEY="my-key-123"\n'
        "DAILY_API_BASKETBALL_LIMIT=75\n"
        "DAILY_NBA_API_LIMIT=60\n"
        "DAILY_ODDS_API_LIMIT=40\n"
        "DAILY_GEMINI_API_LIMIT=25\n"
        f"SQLITE_DB_PATH={tmp_path / 'custom.db'}\n",
        encoding="utf-8",
    )
    settings = load_env_settings(env_file=env_file, environ={})
    assert settings.mock_mode is False
    assert settings.daily_limit_for(ExternalProvider.API_BASKETBALL) == 75
    assert settings.daily_limit_for(ExternalProvider.NBA_API) == 60
    assert settings.daily_limit_for(ExternalProvider.ODDS_API) == 40
    assert settings.daily_limit_for(ExternalProvider.GEMINI_API) == 25
    assert settings.secret_for(ExternalProvider.API_BASKETBALL) is not None
    assert settings.secret_for(ExternalProvider.NBA_API) is None
    assert settings.secret_for(ExternalProvider.ODDS_API) is None
    assert settings.secret_for(ExternalProvider.GEMINI_API) is None
    assert settings.all_secret_values() == ("my-key-123",)

    # Missing .env file defaults to MOCK_MODE=true
    default_settings = load_env_settings(env_file=tmp_path / "nope.env", environ={})
    assert default_settings.mock_mode is True

    # Invalid boolean and invalid integer limits
    with pytest.raises(AdapterValidationError):
        load_env_settings(env_file=tmp_path / "nope.env", environ={"MOCK_MODE": "maybe"})
    with pytest.raises(AdapterValidationError):
        load_env_settings(
            env_file=tmp_path / "nope.env", environ={"DAILY_ODDS_API_LIMIT": "abc"}
        )
    with pytest.raises(AdapterValidationError):
        load_env_settings(
            env_file=tmp_path / "nope.env", environ={"DAILY_ODDS_API_LIMIT": "0"}
        )

    # Factory creates real HTTP adapters when mock_mode=False
    real_api = build_stats_adapter(
        provider=StatsProvider.API_BASKETBALL,
        env_settings=settings,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text='{"response": []}')),
    )
    assert real_api.provider is StatsProvider.API_BASKETBALL

    real_nba = build_stats_adapter(
        provider=StatsProvider.NBA_API,
        env_settings=settings,
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200, text='{"resultSets":[{"headers":["GAME_ID"],"rowSet":[]}]}'
            )
        ),
    )
    assert real_nba.provider is StatsProvider.NBA_API

    with pytest.raises(SecretConfigurationError):
        ApiBasketballStatsAdapter(
            http_client=_make_client(
                tmp_path / "bk",
                httpx.MockTransport(lambda req: httpx.Response(200, text="{}")),
            )[0],
            api_key=SecretStr("   "),
        )

    # Clock invalid branches
    with pytest.raises(InvalidAsOfUtcError):
        validate_as_of_utc("2026-11-15T00:00:00Z")  # type: ignore[arg-type]
    with pytest.raises(InvalidAsOfUtcError):
        parse_utc_iso("")
    with pytest.raises(InvalidAsOfUtcError):
        parse_utc_iso("not-a-date")
    with pytest.raises(InvalidAsOfUtcError):
        parse_upstream_utc("")
    with pytest.raises(InvalidAsOfUtcError):
        parse_upstream_utc("not-a-date")
    with pytest.raises(InvalidAsOfUtcError):
        parse_upstream_utc("2026-11-15T00:00:00")
    assert parse_upstream_utc("2026-11-14T19:00:00-05:00") == T_REF


def test_http_and_repository_defensive_branches(tmp_path: Path) -> None:
    # Invalid TTL and invalid daily limit
    client, store = _make_client(
        tmp_path / "h",
        httpx.MockTransport(lambda req: httpx.Response(200, text="not-json")),
    )
    with pytest.raises(AdapterValidationError):
        client.get_json(endpoint="/x", ttl_seconds=0)
    with pytest.raises(AdapterValidationError):
        store.set_cached(
            cache_key="k",
            provider=ExternalProvider.API_BASKETBALL,
            sanitized_endpoint="/x",
            params_canonical_json="{}",
            payload_json="{}",
            fetched_at_utc=T_REF,
            ttl_seconds=0,
        )
    with pytest.raises(AdapterValidationError):
        store.reserve_api_call(
            provider=ExternalProvider.API_BASKETBALL,
            sanitized_endpoint="/x",
            now_utc=T_REF,
            daily_limit=0,
        )
    with pytest.raises(ExternalAPIError, match="invalid JSON"):
        client.get_json(endpoint="/invalid-json", ttl_seconds=60)

    # TransportError retry branch
    def _transport_boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection reset")

    boom_client, _ = _make_client(
        tmp_path / "boom",
        httpx.MockTransport(_transport_boom),
        sleeps=[],
    )
    with pytest.raises(ExternalAPIError, match="transport error"):
        boom_client.get_json(endpoint="/down", ttl_seconds=60)

    # Repository optional filters, missing games, non-FINAL game guard, and mismatch errors
    repo = StatsHistoryRepository(tmp_path / "repo.db")
    _seed_all_leagues(repo)
    assert repo.get_completed_game(
        league_id=LeagueId.NBA, game_id="missing", as_of_utc=T_REF
    ) is None
    assert repo.get_game_box_scores(
        league_id=LeagueId.NBA, game_id="missing", as_of_utc=T_REF
    ) is None
    assert (
        len(
            repo.list_completed_games(
                league_id=LeagueId.NBA,
                as_of_utc=T_REF,
                season=SEASON,
                team_id="BOS",
                limit=1,
            )
        )
        == 1
    )
    assert (
        len(
            repo.list_team_box_scores(
                league_id=LeagueId.NBA,
                as_of_utc=T_REF,
                team_id="BOS",
                season=SEASON,
                limit=1,
            )
        )
        == 1
    )
    with pytest.raises(AdapterValidationError):
        repo.list_completed_games(league_id=LeagueId.NBA, as_of_utc=T_REF, limit=0)
    with pytest.raises(AdapterValidationError):
        repo.list_team_box_scores(league_id=LeagueId.NBA, as_of_utc=T_REF, limit=0)

    # Non-FINAL game raises DataLeakageError in get_*
    future_as_of = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(DataLeakageError):
        repo.get_completed_game(
            league_id=LeagueId.NCAAB, game_id="ncaa-g-future", as_of_utc=future_as_of
        )
    with pytest.raises(DataLeakageError):
        repo.get_game_box_scores(
            league_id=LeagueId.NCAAB, game_id="ncaa-g-future", as_of_utc=future_as_of
        )

    # upsert_game_box_scores validation branches
    mock = MockStatsAdapter()
    nba_cfg = load_league_config(LeagueId.NBA)
    g1 = mock.fetch_games(league_config=nba_cfg, season=SEASON).data[0]
    b1, b2 = mock.fetch_game_box_scores(league_config=nba_cfg, game_id=g1.game_id).data
    with pytest.raises(LeagueIsolationError):
        repo.upsert_game_box_scores(
            league_id=LeagueId.EUROLEAGUE, game=g1, box_scores=(b1, b2)
        )
    with pytest.raises(AdapterValidationError):
        repo.upsert_game_box_scores(
            league_id=LeagueId.NBA,
            game=g1.model_copy(
                update={"status": GameStatus.SCHEDULED, "home_score": None, "away_score": None}
            ),
            box_scores=(b1, b2),
        )
    with pytest.raises(LeagueIsolationError):
        repo.upsert_game_box_scores(
            league_id=LeagueId.NBA,
            game=g1,
            box_scores=(b1.model_copy(update={"league_id": LeagueId.EUROLEAGUE}), b2),
        )
    with pytest.raises(AdapterValidationError):
        repo.upsert_game_box_scores(
            league_id=LeagueId.NBA,
            game=g1,
            box_scores=(b1.model_copy(update={"game_id": "other"}), b2),
        )
    with pytest.raises(AdapterValidationError):
        repo.upsert_game_box_scores(
            league_id=LeagueId.NBA,
            game=g1,
            box_scores=(b1.model_copy(update={"tipoff_utc": T_REF}), b2),
        )
    with pytest.raises(AdapterValidationError):
        repo.upsert_game_box_scores(
            league_id=LeagueId.NBA,
            game=g1,
            box_scores=(b1, b2.model_copy(update={"is_home": True})),
        )
    with pytest.raises(AdapterValidationError):
        repo.upsert_game_box_scores(
            league_id=LeagueId.NBA,
            game=g1,
            box_scores=(b1.model_copy(update={"team_id": "MIA"}), b2),
        )
    with pytest.raises(AdapterValidationError):
        repo.upsert_game_box_scores(
            league_id=LeagueId.NBA,
            game=g1.model_copy(update={"home_score": 99}),
            box_scores=(b1, b2),
        )


def test_mock_adapter_fixture_error_branches(tmp_path: Path) -> None:
    nba_dir = tmp_path / "nba"
    nba_dir.mkdir(parents=True)
    nba_cfg = load_league_config(LeagueId.NBA)
    mock = MockStatsAdapter(fixtures_dir=tmp_path)

    # games.json not an array
    (nba_dir / "games.json").write_text("{}", encoding="utf-8")
    with pytest.raises(FixtureLoadError):
        mock.fetch_games(league_config=nba_cfg, season=SEASON)

    # games.json invalid record schema
    (nba_dir / "games.json").write_text('[{"bad": 1}]', encoding="utf-8")
    with pytest.raises(FixtureLoadError):
        mock.fetch_games(league_config=nba_cfg, season=SEASON)

    # box_scores.json not an object / missing game / invalid record
    (nba_dir / "box_scores.json").write_text("[]", encoding="utf-8")
    with pytest.raises(FixtureLoadError):
        mock.fetch_game_box_scores(league_config=nba_cfg, game_id="nba-g1")
    (nba_dir / "box_scores.json").write_text("{}", encoding="utf-8")
    with pytest.raises(FixtureLoadError):
        mock.fetch_game_box_scores(league_config=nba_cfg, game_id="nba-g1")
    (nba_dir / "box_scores.json").write_text(
        '{"nba-g1": [{"bad": 1}, {"bad": 2}]}', encoding="utf-8"
    )
    with pytest.raises(FixtureLoadError):
        mock.fetch_game_box_scores(league_config=nba_cfg, game_id="nba-g1")
