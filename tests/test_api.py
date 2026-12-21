"""Offline FastAPI TestClient suite for Spec 06 (backend/api): T06, T08, E12, E17, E19-E22, E24."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import socket
import threading
from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest

from backend.adapters import (
    EnvSettings,
    ExternalProvider,
    GameRecord,
    GameStatus,
    SQLiteCacheStore,
    SecretRedactor,
    StatsHistoryRepository,
    TeamBoxScoreRecord,
    format_utc_iso,
    parse_utc_iso,
)
from backend.api import AppContainer, create_app
from backend.core_math import DevigInput, DevigMethod, MarketType, Selection, devig
from backend.gemini import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_SCHEMA_VERSION,
    MAX_IMAGE_BYTES,
    GeminiAuditRequest,
    GeminiAuditResult,
    GeminiContextReport,
    LoadManagementRisk,
    QualitativeFlag,
    SignalVerdict,
)
from backend.leagues import LeagueConfig, LeagueId, load_all_league_configs
from backend.modeling import (
    FeatureBuilder,
    FittedProjectionModel,
    TargetGame,
    TrainingSample,
    fit_projection_model,
)
from backend.odds import (
    BestSideOffer,
    BookmakerMarketQuote,
    MarketConsensus,
    NormalizedOddsEvent,
    OddsResult,
    OddsSnapshotRepository,
    ReferenceSource,
)
from backend.services import (
    DailyHardCapExceededError,
    ExternalAPIError,
    FixtureLoadError,
    GeminiInvocationBlockedError,
    ModelUnavailableError,
    PaperTradingRepository,
    SecretConfigurationError,
    SignalOrchestrator,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
API_DIR = REPO_ROOT / "backend" / "api"
MODELING_FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "modeling"

SECRET_ODDS = "SECRET_ODDS_API_999"
SECRET_GEMINI = "SECRET_GEMINI_999"
SECRET_BASKET = "SECRET_BASKETBALL_999"
VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


@pytest.fixture(autouse=True)
def block_outbound_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Block outbound TCP and DNS while preserving Windows TestClient local socketpair."""
    orig_connect = socket.socket.connect
    orig_socketpair = socket.socketpair
    state = threading.local()

    def _wrapped_socketpair(*args: Any, **kwargs: Any) -> tuple[socket.socket, socket.socket]:
        state.in_socketpair = True
        try:
            return orig_socketpair(*args, **kwargs)
        finally:
            state.in_socketpair = False

    def _guarded_connect(self: socket.socket, address: Any) -> Any:
        if (
            getattr(state, "in_socketpair", False)
            and isinstance(address, tuple)
            and len(address) >= 1
            and address[0] in ("127.0.0.1", "::1")
        ):
            return orig_connect(self, address)
        raise RuntimeError(f"Outbound network forbidden in API tests: {address!r}")

    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Outbound network forbidden in API tests: {args!r}")

    monkeypatch.setattr(socket, "socketpair", _wrapped_socketpair)
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


class _StubOddsClient:
    def __init__(
        self,
        events: tuple[NormalizedOddsEvent, ...],
        *,
        error: Exception | None = None,
    ) -> None:
        self._events = events
        self._error = error

    def fetch_league_odds(
        self,
        *,
        league_config: LeagueConfig,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = "eu,us",
    ) -> OddsResult[tuple[NormalizedOddsEvent, ...]]:
        _ = (league_config, devig_method, regions)
        if self._error is not None:
            raise self._error
        fetched = (
            self._events[0].fetched_at_utc
            if self._events
            else datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc)
        )
        return OddsResult(
            data=self._events,
            from_cache=True,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=fetched,
        )

    def fetch_event_alternate_odds(
        self,
        *,
        league_config: LeagueConfig,
        odds_event_id: str,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = "eu,us",
    ) -> OddsResult[NormalizedOddsEvent]:
        _ = (league_config, devig_method, regions)
        event = next(e for e in self._events if e.odds_event_id == odds_event_id)
        return OddsResult(
            data=event,
            from_cache=True,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=event.fetched_at_utc,
        )


class _StubGeminiClient:
    def __init__(self, *, error: Exception | None = None) -> None:
        self._error = error
        self.calls: list[GeminiAuditRequest] = []

    def audit_context(
        self,
        *,
        league_config: LeagueConfig,
        request: GeminiAuditRequest,
    ) -> GeminiAuditResult:
        if not request.math_passed and not request.manual_override:
            raise GeminiInvocationBlockedError(
                f"Gemini invocation blocked for {request.league_id.value}/{request.game_id}: "
                "math_passed=False requires explicit manual_override=True"
            )
        self.calls.append(request)
        if self._error is not None:
            raise self._error
        report = GeminiContextReport(
            load_management_risk=LoadManagementRisk.LOW,
            red_flags=(),
            qualitative_flag=QualitativeFlag.CLEAR,
            summary="Clean report.",
        )
        verdict = (
            SignalVerdict.APROBAR if request.math_passed else SignalVerdict.DESCARTAR
        )
        return GeminiAuditResult(
            league_id=league_config.league_id,
            game_id=request.game_id,
            model_name=DEFAULT_GEMINI_MODEL,
            schema_version=GEMINI_SCHEMA_VERSION,
            report=report,
            gemini_json=report.model_dump_json(),
            audit_succeeded=True,
            verdict=verdict,
            from_cache=True,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=request.as_of_utc,
        )


@pytest.fixture(scope="module")
def nba_seed(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, FittedProjectionModel, tuple[GameRecord, ...], datetime]:
    seed_dir = tmp_path_factory.mktemp("api_nba_seed")
    seed_db = seed_dir / "seed.db"
    stats_repo = StatsHistoryRepository(seed_db)
    nba_cfg = load_all_league_configs()[LeagueId.NBA]

    league_dir = MODELING_FIXTURES_DIR / "nba"
    raw_games = json.loads((league_dir / "games.json").read_text(encoding="utf-8"))
    raw_boxes = json.loads((league_dir / "box_scores.json").read_text(encoding="utf-8"))
    games: list[GameRecord] = []
    for raw in raw_games:
        d = dict(raw)
        d["league_id"] = LeagueId(d["league_id"])
        d["status"] = GameStatus(d["status"])
        d["tipoff_utc"] = parse_utc_iso(d["tipoff_utc"])
        d["updated_at_utc"] = parse_utc_iso(d["updated_at_utc"])
        games.append(GameRecord.model_validate(d))
    boxes: list[TeamBoxScoreRecord] = []
    for pair in raw_boxes.values():
        for raw_box in pair:
            b = dict(raw_box)
            b["league_id"] = LeagueId(b["league_id"])
            b["tipoff_utc"] = parse_utc_iso(b["tipoff_utc"])
            boxes.append(TeamBoxScoreRecord.model_validate(b))
    stats_repo.upsert_games(league_id=LeagueId.NBA, games=games)
    by_gid: dict[str, list[TeamBoxScoreRecord]] = {}
    for box in boxes:
        by_gid.setdefault(box.game_id, []).append(box)
    for g in games:
        pair_boxes = by_gid.get(g.game_id)
        if g.status is GameStatus.FINAL and pair_boxes is not None and len(pair_boxes) == 2:
            stats_repo.upsert_game_box_scores(
                league_id=LeagueId.NBA,
                game=g,
                box_scores=(pair_boxes[0], pair_boxes[1]),
            )

    finals = sorted([g for g in games if g.status is GameStatus.FINAL], key=lambda g: (g.tipoff_utc, g.game_id))
    scheduled = tuple(g for g in games if g.status is GameStatus.SCHEDULED)
    fit_cutoff = finals[-1].tipoff_utc + timedelta(hours=5)
    fb = FeatureBuilder(repository=stats_repo, league_config=nba_cfg)
    samples = [
        TrainingSample.from_game(f, g)
        for g in finals
        if (f := fb.build_matchup_features(target=TargetGame.from_game_record(g), as_of_utc=g.tipoff_utc)).critical_data_complete
    ]
    nba_model = fit_projection_model(
        league_config=nba_cfg,
        season=finals[0].season,
        samples=samples,
        fit_as_of_utc=fit_cutoff,
    )
    return seed_db, nba_model, scheduled, fit_cutoff


def _build_test_env(
    tmp_path: Path,
    nba_seed: tuple[Path, FittedProjectionModel, tuple[GameRecord, ...], datetime],
    *,
    odds_error: Exception | None = None,
    gemini_error: Exception | None = None,
    model_error: Exception | None = None,
) -> tuple[TestClient, GameRecord, datetime, AppContainer]:
    seed_db, nba_model, scheduled, fit_cutoff = nba_seed
    db_path = tmp_path / "api.db"
    shutil.copy2(seed_db, db_path)
    env = EnvSettings(
        mock_mode=True,
        odds_api_key=SecretStr(SECRET_ODDS),
        gemini_api_key=SecretStr(SECRET_GEMINI),
        api_basketball_key=SecretStr(SECRET_BASKET),
        sqlite_db_path=db_path,
    )
    redactor = SecretRedactor(env.all_secret_values())
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    odds_repo = OddsSnapshotRepository(db_path)
    paper_repo = PaperTradingRepository(db_path, redactor=redactor)
    configs = load_all_league_configs()
    nba_cfg = configs[LeagueId.NBA]

    target = scheduled[0]
    as_of = max(fit_cutoff + timedelta(minutes=1), target.tipoff_utc - timedelta(hours=1))
    dv = devig(DevigInput(decimal_odds=(3.20, 1.42), method=DevigMethod.POWER))
    ev_id = f"ev-{target.game_id}"
    quote = BookmakerMarketQuote(
        league_id=LeagueId.NBA,
        odds_event_id=ev_id,
        bookmaker_key="pinnacle",
        bookmaker_title="Pinnacle",
        is_sharp=True,
        market=MarketType.SPREAD,
        is_alternate=False,
        line=-4.5,
        side_a_selection=Selection.HOME,
        side_a_odds=3.20,
        side_b_selection=Selection.AWAY,
        side_b_odds=1.42,
        devig=dv,
        bookmaker_last_update_utc=as_of - timedelta(minutes=2),
        fetched_at_utc=as_of - timedelta(minutes=1),
        raw_market_json='{"key":"spreads"}',
    )
    consensus = MarketConsensus(
        league_id=LeagueId.NBA,
        odds_event_id=ev_id,
        market=MarketType.SPREAD,
        is_alternate=False,
        line=-4.5,
        devig_method=DevigMethod.POWER,
        reference_source=ReferenceSource.SHARP_BOOKMAKER,
        reference_bookmaker_key="pinnacle",
        reference_fair_prob_a=dv.fair_probabilities[0],
        reference_fair_prob_b=dv.fair_probabilities[1],
        reference_fair_odds_a=dv.fair_odds[0],
        reference_fair_odds_b=dv.fair_odds[1],
        best_side_a=BestSideOffer(
            selection=Selection.HOME,
            decimal_odds=3.20,
            bookmaker_key="pinnacle",
            bookmaker_title="Pinnacle",
            is_sharp=True,
            bookmaker_last_update_utc=as_of - timedelta(minutes=2),
        ),
        best_side_b=BestSideOffer(
            selection=Selection.AWAY,
            decimal_odds=1.42,
            bookmaker_key="pinnacle",
            bookmaker_title="Pinnacle",
            is_sharp=True,
            bookmaker_last_update_utc=as_of - timedelta(minutes=2),
        ),
        quotes=(quote,),
    )
    odds_event = NormalizedOddsEvent(
        league_id=LeagueId.NBA,
        odds_event_id=ev_id,
        sport_key=nba_cfg.odds_api_sport_key,
        commence_time_utc=target.tipoff_utc,
        home_team=target.home_team_name,
        away_team=target.away_team_name,
        fetched_at_utc=as_of - timedelta(minutes=1),
        markets=(consensus,),
    )

    odds_client = _StubOddsClient((odds_event,), error=odds_error)
    gemini_client = _StubGeminiClient(error=gemini_error)
    orchestrator = SignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        gemini_client=gemini_client,
        redactor=redactor,
        clock_fn=lambda: as_of,
    )

    def _model_provider(lid: LeagueId, _cutoff: datetime) -> FittedProjectionModel:
        if model_error is not None:
            raise model_error
        if lid is LeagueId.NBA:
            return nba_model
        raise ModelUnavailableError(f"No model for {lid.value}")

    container = AppContainer(
        env_settings=env,
        redactor=redactor,
        cache_store=cache_store,
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        orchestrator=orchestrator,
        league_configs=configs,
        odds_client=odds_client,
        gemini_client=gemini_client,
        model_provider=_model_provider,
        games_provider=lambda lid, _cutoff: scheduled if lid is LeagueId.NBA else (),
        clock_fn=lambda: as_of,
    )
    app = create_app(container)
    return TestClient(app, raise_server_exceptions=False), target, as_of, container


# ---------------------------------------------------------------------------
# T06, E12, E20, E21, E22, E24: Full 11-endpoint REST contract & multipart
# ---------------------------------------------------------------------------
def test_t06_all_eleven_endpoints_and_multipart(
    tmp_path: Path,
    nba_seed: tuple[Path, FittedProjectionModel, tuple[GameRecord, ...], datetime],
) -> None:
    client, target, as_of, container = _build_test_env(tmp_path, nba_seed)
    as_of_iso = format_utc_iso(as_of)

    # 1. GET /system/status (E20: zero secrets exposed!)
    uid = container.cache_store.reserve_api_call(
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint="/v4/sports/basketball_nba/odds",
        now_utc=as_of,
        daily_limit=50,
    )
    assert uid is not None
    r_sys = client.get("/api/v1/system/status")
    assert r_sys.status_code == 200
    body_text = r_sys.text
    for secret in (SECRET_ODDS, SECRET_GEMINI, SECRET_BASKET):
        assert secret not in body_text
    sys_data = r_sys.json()
    assert sys_data["mock_mode"] is True
    odds_quota = next(p for p in sys_data["providers"] if p["provider"] == "odds_api")
    assert odds_quota["used"] == 1 and odds_quota["limit"] == 50

    # 2. GET /leagues
    r_leagues = client.get("/api/v1/leagues")
    assert r_leagues.status_code == 200
    assert len(r_leagues.json()) == 3
    assert all(item["readiness_status"] == "EN_PRUEBAS" for item in r_leagues.json())

    # 3. GET /leagues/{league_id}/status
    r_status = client.get(f"/api/v1/leagues/nba/status?as_of_utc={as_of_iso}")
    assert r_status.status_code == 200
    assert r_status.json()["go_live_gate"]["readiness_status"] == "EN_PRUEBAS"
    assert client.get(f"/api/v1/leagues/unknown/status?as_of_utc={as_of_iso}").status_code == 404

    # 4. POST /leagues/{league_id}/analyze/game
    r_game = client.post(
        "/api/v1/leagues/nba/analyze/game",
        json={
            "game_id": target.game_id,
            "as_of_utc": as_of_iso,
            "news_text": "Clean roster",
        },
    )
    assert r_game.status_code == 200
    signals = r_game.json()["signals"]
    assert len(signals) == 2
    sig_id = signals[0]["signal_id"]

    # Missing game -> 404
    assert (
        client.post(
            "/api/v1/leagues/nba/analyze/game",
            json={"game_id": "missing", "as_of_utc": as_of_iso},
        ).status_code
        == 404
    )

    # 5. POST /leagues/{league_id}/analyze/slate
    r_slate = client.post(
        "/api/v1/leagues/nba/analyze/slate",
        json={"as_of_utc": as_of_iso},
    )
    assert r_slate.status_code == 200
    assert r_slate.json()["games_analyzed"] == 1

    # 6. POST /leagues/{league_id}/gemini/manual-audit (multipart + valid PNG, E12, E21)
    r_manual = client.post(
        "/api/v1/leagues/nba/gemini/manual-audit",
        data={
            "game_id": target.game_id,
            "home_team": target.home_team_name,
            "away_team": target.away_team_name,
            "tipoff_utc": format_utc_iso(target.tipoff_utc),
            "as_of_utc": as_of_iso,
            "news_text": "Manual lineup check",
            "math_passed": "false",
            "manual_override": "true",
            "signal_id": str(sig_id),
        },
        files={"image": ("lineup.png", VALID_PNG, "image/png")},
    )
    assert r_manual.status_code == 200
    assert r_manual.json()["audit"]["verdict"] == "DESCARTAR"

    # E21: Invalid MIME -> 422, bad magic bytes -> 422, oversized -> 422
    for fname, payload, mime in (
        ("bad.gif", VALID_PNG, "image/gif"),
        ("fake.png", b"NOT_PNG_BYTES", "image/png"),
        ("huge.png", VALID_PNG + b"\x00" * MAX_IMAGE_BYTES, "image/png"),
    ):
        r_bad_img = client.post(
            "/api/v1/leagues/nba/gemini/manual-audit",
            data={
                "game_id": target.game_id,
                "home_team": target.home_team_name,
                "away_team": target.away_team_name,
                "tipoff_utc": format_utc_iso(target.tipoff_utc),
                "as_of_utc": as_of_iso,
                "news_text": "Bad image check",
                "math_passed": "true",
            },
            files={"image": (fname, payload, mime)},
        )
        assert r_bad_img.status_code == 422

    # 7. GET /leagues/{league_id}/signals
    r_list = client.get(f"/api/v1/leagues/nba/signals?as_of_utc={as_of_iso}&status=open")
    assert r_list.status_code == 200
    assert r_list.json()["count"] >= 2

    # 8. GET /leagues/{league_id}/signals/{signal_id} & E22 (no PUT/PATCH/DELETE)
    assert client.get(f"/api/v1/leagues/nba/signals/{sig_id}").status_code == 200
    assert client.get("/api/v1/leagues/nba/signals/9999").status_code == 404
    assert client.get(f"/api/v1/leagues/euroleague/signals/{sig_id}").status_code == 422
    for method in ("put", "patch", "delete"):
        url = f"/api/v1/leagues/nba/signals/{sig_id}"
        resp = (
            client.delete(url)
            if method == "delete"
            else getattr(client, method)(url, json={})
        )
        assert resp.status_code == 405

    # 9. POST /leagues/{league_id}/signals/{signal_id}/settle
    settle_time = format_utc_iso(target.tipoff_utc + timedelta(hours=3))
    r_settle = client.post(
        f"/api/v1/leagues/nba/signals/{sig_id}/settle",
        json={"home_score": 112, "away_score": 100, "settled_at_utc": settle_time},
    )
    assert r_settle.status_code == 200
    assert r_settle.json()["settlement_outcome"] in ("win", "half_win", "push", "half_loss", "loss")
    # Double settle -> 409
    assert (
        client.post(
            f"/api/v1/leagues/nba/signals/{sig_id}/settle",
            json={"home_score": 112, "away_score": 100, "settled_at_utc": settle_time},
        ).status_code
        == 409
    )

    # 10. GET /leagues/{league_id}/metrics
    r_metrics = client.get(f"/api/v1/leagues/nba/metrics?as_of_utc={settle_time}")
    assert r_metrics.status_code == 200
    assert len(r_metrics.json()["calibration_bins"]) == 10

    # 11. POST /leagues/{league_id}/calibration-review
    r_rev = client.post(
        "/api/v1/leagues/nba/calibration-review",
        json={
            "calibration_reviewed": True,
            "reviewer_note": "Checked calibration curve.",
            "reviewed_at_utc": settle_time,
        },
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["calibration_reviewed"] is True

    # E24: extra fields, bool score, naive timestamp -> 422
    assert (
        client.post(
            "/api/v1/leagues/nba/analyze/game",
            json={"game_id": target.game_id, "as_of_utc": as_of_iso, "extra": 1},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/leagues/nba/signals/{sig_id}/settle",
            json={"home_score": True, "away_score": 100, "settled_at_utc": settle_time},
        ).status_code
        == 422
    )
    assert (
        client.get("/api/v1/leagues/nba/metrics?as_of_utc=2026-11-12T00:00:00").status_code
        == 422
    )


# ---------------------------------------------------------------------------
# E19: Clean sanitized HTTP error mapping (429, 502, 503, 500)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_code"),
    [
        (DailyHardCapExceededError(f"Cap hit {SECRET_ODDS}"), 429, "daily_hard_cap_reached"),
        (ExternalAPIError(f"Upstream 503 {SECRET_ODDS}"), 502, "upstream_api_error"),
        (SecretConfigurationError(f"Missing {SECRET_ODDS}"), 503, "secret_configuration_error"),
        (FixtureLoadError(f"Corrupt {SECRET_ODDS}"), 503, "fixture_load_error"),
        (RuntimeError(f"Boom {SECRET_ODDS}"), 500, "internal_server_error"),
    ],
)
def test_e19_error_handlers_sanitize_secrets(
    tmp_path: Path,
    nba_seed: tuple[Path, FittedProjectionModel, tuple[GameRecord, ...], datetime],
    exc: Exception,
    expected_status: int,
    expected_code: str,
) -> None:
    client, target, as_of, _ = _build_test_env(tmp_path, nba_seed, odds_error=exc)
    resp = client.post(
        "/api/v1/leagues/nba/analyze/game",
        json={"game_id": target.game_id, "as_of_utc": format_utc_iso(as_of)},
    )
    assert resp.status_code == expected_status
    data = resp.json()
    assert data["error_code"] == expected_code
    assert SECRET_ODDS not in resp.text


def test_e19_model_unavailable_and_409_manual_guard(
    tmp_path: Path,
    nba_seed: tuple[Path, FittedProjectionModel, tuple[GameRecord, ...], datetime],
) -> None:
    client, target, as_of, _ = _build_test_env(
        tmp_path, nba_seed, model_error=ModelUnavailableError("No trained model")
    )
    r_503 = client.post(
        "/api/v1/leagues/nba/analyze/game",
        json={"game_id": target.game_id, "as_of_utc": format_utc_iso(as_of)},
    )
    assert r_503.status_code == 503
    assert r_503.json()["error_code"] == "model_unavailable"

    # Non-override manual audit on rejected game -> 409
    r_409 = client.post(
        "/api/v1/leagues/nba/gemini/manual-audit",
        data={
            "game_id": target.game_id,
            "home_team": target.home_team_name,
            "away_team": target.away_team_name,
            "tipoff_utc": format_utc_iso(target.tipoff_utc),
            "as_of_utc": format_utc_iso(as_of),
            "news_text": "No override",
            "math_passed": "false",
            "manual_override": "false",
        },
    )
    assert r_409.status_code == 409


# ---------------------------------------------------------------------------
# T08 (api): Static AST + text hygiene scan over backend/api/**/*.py
# ---------------------------------------------------------------------------
def test_t08_static_hygiene_backend_api() -> None:
    forbidden_tokens = (
        "TODO",
        "FIXME",
        "NotImplementedError",
        "except:",
        "dotenv",
        "os.environ",
        "httpx.Client",
        "httpx.get",
        "httpx.post",
        "KFold",
        "train_test_split",
    )
    py_files = sorted(API_DIR.rglob("*.py"))
    assert len(py_files) == 6
    for py_file in py_files:
        text = py_file.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in text, f"Forbidden token {token!r} in {py_file}"
        tree = ast.parse(text, filename=str(py_file))
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Pass), f"Forbidden pass in {py_file}"
