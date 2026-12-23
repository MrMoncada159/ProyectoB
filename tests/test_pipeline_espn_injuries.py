"""Offline unit and integration tests for Spec 10 ESPN NBA injuries (T01-T04, E01-E13)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket
from typing import Any

import httpx
import pytest

from backend.adapters import (
    AdapterValidationError,
    EnvSettings,
    ExternalProvider,
    HttpClientConfig,
    InvalidAsOfUtcError,
    ResilientHttpClient,
    SecretRedactor,
    SQLiteCacheStore,
)
from backend.gemini import (
    GeminiAuditRequest,
    GeminiAuditResult,
    GeminiContextReport,
    LoadManagementRisk,
    QualitativeFlag,
    SignalVerdict,
)
from backend.leagues import LeagueId
from backend.pipeline import (
    ESPN_INJURIES_ENDPOINT,
    ESPN_NBA_BASE_URL,
    INJURIES_CACHE_TTL_SECONDS,
    NBA_CANONICAL_TEAMS,
    CanonicalTeamNotFoundError,
    DataLeakageError,
    EspnInjuriesClient,
    InjuryAwareSignalOrchestrator,
    InjuryStatus,
    LeagueInjuriesSnapshot,
    MockInjuriesClient,
    PlayerInjuryRecord,
    TeamInjuryReport,
    format_matchup_injury_context,
    normalize_injury_status,
    parse_espn_injuries_payload,
    parse_espn_summary_injuries_payload,
    resolve_nba_by_espn_team_id,
)
from backend.pipeline.espn_injuries import _enforce_no_future_injuries
from backend.web import MOCK_CLOCK_UTC, build_runtime_container

REPO_ROOT = Path(__file__).resolve().parents[1]
PIPELINE_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "pipeline"
WEB_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "web"
FIXED_NOW = datetime(2026, 12, 22, 23, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def block_outbound_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Outbound network forbidden in injury tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _sample_payload() -> str:
    return (PIPELINE_FIXTURES / "espn_injuries_sample.json").read_text(encoding="utf-8")


def _make_espn_client(
    tmp_path: Path,
    handler: Any,
    *,
    daily_limit: int = 80,
    now: datetime = FIXED_NOW,
    ttl_seconds: int = INJURIES_CACHE_TTL_SECONDS,
) -> tuple[EspnInjuriesClient, SQLiteCacheStore]:
    cache_store = SQLiteCacheStore(tmp_path / "injuries.db")
    http_client = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url=ESPN_NBA_BASE_URL,
        cache_store=cache_store,
        daily_limit=daily_limit,
        config=HttpClientConfig(timeout_seconds=10.0, max_retries=0, base_backoff_seconds=0.0),
        transport=httpx.MockTransport(handler),
        clock_fn=lambda: now,
        sleep_fn=lambda _s: None,
    )
    client = EspnInjuriesClient(
        cache_store=cache_store,
        http_client=http_client,
        ttl_seconds=ttl_seconds,
        clock_fn=lambda: now,
    )
    return client, cache_store


class _CapturingGeminiClient:
    """Stub GeminiContextClient recording every audit request sent by the orchestrator."""

    def __init__(self) -> None:
        self.requests: list[GeminiAuditRequest] = []

    def audit_context(
        self,
        *,
        league_config: Any,
        request: GeminiAuditRequest,
    ) -> GeminiAuditResult:
        self.requests.append(request)
        report = GeminiContextReport(
            load_management_risk=LoadManagementRisk.LOW,
            qualitative_flag=QualitativeFlag.CLEAR,
            summary="OK",
        )
        return GeminiAuditResult(
            league_id=request.league_id,
            game_id=request.game_id,
            model_name="gemini-test",
            report=report,
            gemini_json=report.model_dump_json(),
            audit_succeeded=True,
            verdict=SignalVerdict.APROBAR,
            from_cache=False,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=request.as_of_utc,
            warnings=(),
        )


class _StaticInjuriesProvider:
    def __init__(self, snapshot: LeagueInjuriesSnapshot) -> None:
        self._snapshot = snapshot
        self.calls = 0

    def get_league_injuries(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
    ) -> LeagueInjuriesSnapshot:
        self.calls += 1
        return self._snapshot


def test_t01_canonical_espn_team_ids() -> None:
    ids = {e.espn_team_id for e in NBA_CANONICAL_TEAMS}
    assert ids == {str(i) for i in range(1, 31)}
    assert resolve_nba_by_espn_team_id("14").tricode == "MIA"
    assert resolve_nba_by_espn_team_id("12").canonical_name == "Los Angeles Clippers"
    assert resolve_nba_by_espn_team_id("27").api_basketball_team_id == "161"
    with pytest.raises(CanonicalTeamNotFoundError):
        resolve_nba_by_espn_team_id("99")


def test_t02_parsers_normalization_and_leakage_guard() -> None:
    assert normalize_injury_status("Out") is InjuryStatus.OUT
    assert normalize_injury_status("Doubtful") is InjuryStatus.DOUBTFUL
    assert normalize_injury_status("Questionable") is InjuryStatus.QUESTIONABLE
    assert normalize_injury_status("Day-To-Day") is InjuryStatus.DAY_TO_DAY
    assert normalize_injury_status("Probable") is InjuryStatus.PROBABLE
    assert normalize_injury_status("Other", "O") is InjuryStatus.OUT
    assert normalize_injury_status("Other", "DD") is InjuryStatus.DAY_TO_DAY
    assert normalize_injury_status("Mystery") is InjuryStatus.UNKNOWN

    teams, warnings = parse_espn_injuries_payload(
        _sample_payload(),
        as_of_utc=FIXED_NOW,
        redactor=SecretRedactor(),
    )
    # MIA ("14" -> "147") absent cleanly; unknown "99" warned; "13" invalid list warned
    assert "147" not in teams
    assert "144" in teams  # LA Clippers
    assert "161" in teams  # Washington Wizards
    assert "159" in teams  # Toronto Raptors
    lac_entries = teams["144"].entries
    assert [e.player_name for e in lac_entries] == ["Kawhi Leonard", "Norman Powell"]
    assert lac_entries[0].out_for_season is True
    assert lac_entries[0].injury_detail == "Right Leg Knee Inflammation"
    assert lac_entries[1].status is InjuryStatus.DAY_TO_DAY
    # Future entry filtered silently
    assert all(e.player_name != "Future Player" for e in lac_entries)
    assert len(warnings) >= 6

    with pytest.raises(AdapterValidationError):
        parse_espn_injuries_payload("{broken", as_of_utc=FIXED_NOW)
    with pytest.raises(AdapterValidationError):
        parse_espn_injuries_payload('{"status":"ok"}', as_of_utc=FIXED_NOW)

    # Summary optional parser: match by id, abbreviation fallback, unknown, missing team, non-list
    summary_payload = json.dumps(
        {
            "injuries": [
                {
                    "team": {"id": "27", "abbreviation": "WSH"},
                    "injuries": [
                        {
                            "status": "Out",
                            "date": "2026-12-22T18:00Z",
                            "athlete": {"displayName": "Tristan Vukcevic"},
                            "type": {"abbreviation": "O"},
                        }
                    ],
                },
                {
                    "team": {"id": "999", "abbreviation": "TOR"},
                    "injuries": [
                        {
                            "status": "Day-To-Day",
                            "date": "2026-12-22T18:00Z",
                            "athlete": {"displayName": "Bench Guard"},
                            "type": {"abbreviation": "DD"},
                        }
                    ],
                },
                {"team": {"id": "999", "abbreviation": "ALL"}, "injuries": []},
                {"team": None, "injuries": []},
                {"team": {"id": "28"}, "injuries": "bad"},
                "not-a-dict",
            ]
        }
    )
    sum_teams, sum_warns = parse_espn_summary_injuries_payload(
        summary_payload, as_of_utc=FIXED_NOW
    )
    assert set(sum_teams.keys()) == {"161", "159"}
    assert len(sum_warns) >= 3
    assert parse_espn_summary_injuries_payload('{"other":1}', as_of_utc=FIXED_NOW) == ({}, ())
    with pytest.raises(AdapterValidationError):
        parse_espn_summary_injuries_payload("{bad", as_of_utc=FIXED_NOW)
    with pytest.raises(AdapterValidationError):
        parse_espn_summary_injuries_payload("[]", as_of_utc=FIXED_NOW)

    # Direct leakage re-verification guard
    future_team = {
        "144": TeamInjuryReport(
            team_id="144",
            team_name="Los Angeles Clippers",
            entries=(
                PlayerInjuryRecord(
                    player_name="Late",
                    status=InjuryStatus.OUT,
                    raw_status="Out",
                    updated_at_utc=FIXED_NOW + timedelta(minutes=1),
                ),
            ),
        )
    }
    with pytest.raises(DataLeakageError):
        _enforce_no_future_injuries(future_team, FIXED_NOW)


def test_t03_client_ttl_fail_safe_historical_guard_and_mock(tmp_path: Path) -> None:
    calls = {"n": 0}

    def _ok_handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        assert req.url.path == ESPN_INJURIES_ENDPOINT
        return httpx.Response(200, text=_sample_payload())

    client, cache_store = _make_espn_client(tmp_path, _ok_handler)

    # Non-NBA unsupported_league (0 HTTP calls)
    euro = client.get_league_injuries(league_id=LeagueId.EUROLEAGUE, as_of_utc=FIXED_NOW)
    assert euro.source == "unsupported_league" and euro.teams == {} and calls["n"] == 0

    # Naive datetime rejected
    with pytest.raises(InvalidAsOfUtcError):
        client.get_league_injuries(
            league_id=LeagueId.NBA, as_of_utc=datetime(2026, 12, 22, 23, 0)
        )

    # First live call + second cached hit within TTL 1200 s
    snap1 = client.get_league_injuries(league_id=LeagueId.NBA, as_of_utc=FIXED_NOW)
    snap2 = client.get_league_injuries(league_id=LeagueId.NBA, as_of_utc=FIXED_NOW)
    assert calls["n"] == 1
    assert snap1.source == "espn_live" and snap1.degraded is False
    assert snap2.source == "espn_cache" and snap2.from_cache is True and snap2.is_stale is False

    # Historical as_of_utc > 2 h: cache fetched AFTER cutoff -> unavailable (0 network!)
    hist_early = FIXED_NOW - timedelta(hours=5)
    snap_hist_miss = client.get_league_injuries(league_id=LeagueId.NBA, as_of_utc=hist_early)
    assert snap_hist_miss.source == "unavailable" and snap_hist_miss.degraded is True
    assert "historical_injury_context_unavailable" in snap_hist_miss.warnings
    assert calls["n"] == 1

    # Historical as_of_utc > 2 h WITH cache fetched <= cutoff (stale vs fresh)
    future_cutoff = FIXED_NOW + timedelta(hours=3)
    snap_hist_stale = client.get_league_injuries(league_id=LeagueId.NBA, as_of_utc=future_cutoff)
    assert snap_hist_stale.source == "espn_cache" and snap_hist_stale.is_stale is True
    assert snap_hist_stale.degraded is True
    assert calls["n"] == 1

    # Historical corrupt cache entry -> unavailable
    bad_dir = tmp_path / "bad_hist"
    bad_client, bad_cache = _make_espn_client(bad_dir, lambda _r: httpx.Response(500))
    ckey, ccanon = SQLiteCacheStore.build_cache_key(
        provider=ExternalProvider.NBA_API,
        sanitized_endpoint=ESPN_INJURIES_ENDPOINT,
        sanitized_params={},
    )
    bad_cache.set_cached(
        cache_key=ckey,
        provider=ExternalProvider.NBA_API,
        sanitized_endpoint=ESPN_INJURIES_ENDPOINT,
        params_canonical_json=ccanon,
        payload_json="{corrupt",
        fetched_at_utc=FIXED_NOW - timedelta(hours=4),
        ttl_seconds=1200,
    )
    assert (
        bad_client.get_league_injuries(
            league_id=LeagueId.NBA, as_of_utc=FIXED_NOW - timedelta(hours=3)
        ).source
        == "unavailable"
    )

    # E01: 500 error with no cache -> fail-safe unavailable
    err_client, _ = _make_espn_client(tmp_path / "err500", lambda _r: httpx.Response(503))
    snap_err = err_client.get_league_injuries(league_id=LeagueId.NBA, as_of_utc=FIXED_NOW)
    assert snap_err.source == "unavailable" and snap_err.degraded is True and snap_err.teams == {}

    # E02: Hard cap reached with no cache -> fail-safe unavailable
    cap_client, _ = _make_espn_client(tmp_path / "cap0", _ok_handler, daily_limit=1)
    usage_id = cap_client._cache_store.reserve_api_call(
        provider=ExternalProvider.NBA_API,
        sanitized_endpoint="/other",
        now_utc=FIXED_NOW,
        daily_limit=1,
    )
    assert usage_id is not None
    cap_client._cache_store.finalize_api_call(
        usage_id=usage_id,
        http_status=200,
        outcome="ok",
    )
    snap_cap = cap_client.get_league_injuries(league_id=LeagueId.NBA, as_of_utc=FIXED_NOW)
    assert snap_cap.source == "unavailable" and snap_cap.degraded is True

    # E03: Live JSON corrupt -> fail-safe unavailable
    bad_live, _ = _make_espn_client(
        tmp_path / "corrupt", lambda _r: httpx.Response(200, text="{bad")
    )
    assert bad_live.get_league_injuries(league_id=LeagueId.NBA, as_of_utc=FIXED_NOW).degraded is True

    # MockInjuriesClient offline (NBA, non-NBA, missing fixture, bad structure)
    mock_client = MockInjuriesClient(fixtures_dir=WEB_FIXTURES, clock_fn=lambda: MOCK_CLOCK_UTC)
    mock_nba = mock_client.get_league_injuries(league_id=LeagueId.NBA, as_of_utc=MOCK_CLOCK_UTC)
    assert mock_nba.source == "mock_fixture" and mock_nba.degraded is False
    assert "NBA-T03" in mock_nba.teams and "NBA-T05" in mock_nba.teams
    assert (
        mock_client.get_league_injuries(
            league_id=LeagueId.NCAAB, as_of_utc=MOCK_CLOCK_UTC
        ).source
        == "unsupported_league"
    )
    missing_mock = MockInjuriesClient(fixtures_dir=tmp_path / "missing")
    assert (
        missing_mock.get_league_injuries(
            league_id=LeagueId.NBA, as_of_utc=MOCK_CLOCK_UTC
        ).degraded
        is True
    )
    bad_struct_dir = tmp_path / "bad_mock" / "nba"
    bad_struct_dir.mkdir(parents=True)
    (bad_struct_dir / "injuries.json").write_text('{"teams":[]}', encoding="utf-8")
    assert (
        MockInjuriesClient(fixtures_dir=tmp_path / "bad_mock")
        .get_league_injuries(league_id=LeagueId.NBA, as_of_utc=MOCK_CLOCK_UTC)
        .degraded
        is True
    )


def test_t04_formatter_and_injury_aware_orchestrator(tmp_path: Path) -> None:
    fresh_teams = {
        "NBA-T03": TeamInjuryReport(
            team_id="NBA-T03",
            team_name="Team NBA-T03",
            entries=(
                PlayerInjuryRecord(
                    player_name="Star Wing",
                    status=InjuryStatus.OUT,
                    raw_status="Out",
                    out_for_season=True,
                    injury_detail="Knee",
                    short_comment="Out for season.",
                    updated_at_utc=MOCK_CLOCK_UTC - timedelta(hours=1),
                ),
            ),
        )
    }
    fresh_snap = LeagueInjuriesSnapshot(
        league_id=LeagueId.NBA,
        as_of_utc=MOCK_CLOCK_UTC,
        fetched_at_utc=MOCK_CLOCK_UTC,
        source="espn_live",
        from_cache=False,
        is_stale=False,
        degraded=False,
        teams=fresh_teams,
        warnings=("sample_warning",),
    )

    # E09: Healthy matchup explicit note (Q4)
    healthy_ctx = format_matchup_injury_context(
        home_team_id="NBA-T01",
        home_team_name="Team NBA-T01",
        away_team_id="NBA-T02",
        away_team_name="Team NBA-T02",
        snapshot=fresh_snap,
    )
    assert healthy_ctx is not None
    assert "Sin bajas reportadas por ESPN" in healthy_ctx
    assert "ev_pct" not in healthy_ctx.lower() and "stake" not in healthy_ctx.lower()

    # E10: Merging with manual news + truncation bound
    merged_ctx = format_matchup_injury_context(
        home_team_id="NBA-T03",
        home_team_name="Team NBA-T03",
        away_team_id="NBA-T04",
        away_team_name="Team NBA-T04",
        snapshot=fresh_snap,
        user_news_text="Manual scout note.",
        max_chars=120,
    )
    assert merged_ctx is not None
    assert "[Noticias manuales]" in merged_ctx and "[Reporte automatico ESPN]" in merged_ctx
    assert "Star Wing" in merged_ctx or merged_ctx.endswith("...")

    # E08: Stale / degraded snapshot NEVER auto-injects into Gemini (Q5)
    stale_snap = fresh_snap.model_copy(update={"is_stale": True, "degraded": True})
    assert (
        format_matchup_injury_context(
            home_team_id="NBA-T03",
            home_team_name="Team NBA-T03",
            away_team_id="NBA-T04",
            away_team_name="Team NBA-T04",
            snapshot=stale_snap,
        )
        is None
    )
    assert (
        format_matchup_injury_context(
            home_team_id="NBA-T03",
            home_team_name="Team NBA-T03",
            away_team_id="NBA-T04",
            away_team_name="Team NBA-T04",
            snapshot=stale_snap,
            user_news_text="Manual only.",
        )
        == "Manual only."
    )

    # Orchestrator integration using real mock container slices + capturing Gemini stub
    env = EnvSettings(mock_mode=True, sqlite_db_path=tmp_path / "orch.db")
    base_container = build_runtime_container(env)
    nba_cfg = base_container.league_configs[LeagueId.NBA]
    games = base_container.games_provider(LeagueId.NBA, MOCK_CLOCK_UTC)
    odds_res = base_container.odds_client.fetch_league_odds(league_config=nba_cfg)
    model = base_container.model_provider(LeagueId.NBA, MOCK_CLOCK_UTC)

    capturing = _CapturingGeminiClient()
    provider = _StaticInjuriesProvider(fresh_snap)
    orch = InjuryAwareSignalOrchestrator(
        stats_repo=base_container.stats_repo,
        odds_repo=base_container.odds_repo,
        paper_repo=base_container.paper_repo,
        gemini_client=capturing,  # type: ignore[arg-type]
        injuries_provider=provider,
        redactor=base_container.redactor,
        clock_fn=lambda: MOCK_CLOCK_UTC,
    )

    slate_res = orch.analyze_slate(
        league_config=nba_cfg,
        games=games,
        odds_events=odds_res.data,
        fitted_model=model,
        as_of_utc=MOCK_CLOCK_UTC,
    )
    # Single injury snapshot fetch for the entire slate!
    assert provider.calls == 1
    assert "sample_warning" in slate_res.warnings

    # Standalone analyze_game merges snapshot warnings and passes injury context only when math passes
    single_res = orch.analyze_game(
        league_config=nba_cfg,
        game=games[0],
        odds_event=odds_res.data[0],
        fitted_model=model,
        as_of_utc=MOCK_CLOCK_UTC,
    )
    assert provider.calls == 2
    assert "sample_warning" in single_res.warnings

    # Unconfigured injuries_provider degrades cleanly
    bare = InjuryAwareSignalOrchestrator(
        stats_repo=base_container.stats_repo,
        odds_repo=base_container.odds_repo,
        paper_repo=base_container.paper_repo,
        gemini_client=capturing,  # type: ignore[arg-type]
        injuries_provider=None,
    )
    bare_snap = bare.get_league_injuries(LeagueId.NBA, MOCK_CLOCK_UTC)
    assert bare_snap.degraded is True and bare_snap.source == "unavailable"
