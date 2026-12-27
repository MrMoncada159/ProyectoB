"""Offline tests for Spec 08 CLI, live runtime hot-reload, TestClient, and static hygiene (T07-T08)."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import socket
import threading
from typing import Any

from fastapi.testclient import TestClient
import httpx
from pydantic import SecretStr
import pytest

from backend.adapters import (
    EnvSettings,
    ExternalProvider,
    GameRecord,
    GameStatus,
    SQLiteCacheStore,
    StatsHistoryRepository,
    TeamBoxScoreRecord,
    format_utc_iso,
    parse_utc_iso,
)
from backend.leagues import LeagueId, load_league_config
from backend.pipeline import (
    DataLeakageError,
    ModelUnavailableError,
    main as pipeline_main,
    model_artifact_path,
)
from backend.web import build_runtime_container, create_web_app

REPO_ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = REPO_ROOT / "backend" / "pipeline"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "pipeline"
MODELING_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "modeling"

SECRET_ODDS = "CLI_SECRET_ODDS_777"
SECRET_GEMINI = "CLI_SECRET_GEMINI_777"
SECRET_BASKET = "CLI_SECRET_BASKET_777"
FIXED_NOW = datetime(2027, 8, 1, 12, 0, 0, tzinfo=timezone.utc)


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
        raise RuntimeError(f"Outbound network forbidden in pipeline CLI/runtime tests: {address!r}")

    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Outbound network forbidden in pipeline CLI/runtime tests: {args!r}")

    monkeypatch.setattr(socket, "socketpair", _wrapped_socketpair)
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _live_env(db_path: Path, *, limit_basket: int = 80) -> EnvSettings:
    return EnvSettings(
        mock_mode=False,
        odds_api_key=SecretStr(SECRET_ODDS),
        gemini_api_key=SecretStr(SECRET_GEMINI),
        api_basketball_key=SecretStr(SECRET_BASKET),
        daily_api_basketball_limit=limit_basket,
        sqlite_db_path=db_path,
    )


def _seed_modeling_db(db_path: Path, league_id: LeagueId) -> tuple[str, datetime]:
    league_dir = MODELING_FIXTURES / league_id.value
    raw_games = json.loads((league_dir / "games.json").read_text(encoding="utf-8"))
    raw_boxes = json.loads((league_dir / "box_scores.json").read_text(encoding="utf-8"))
    repo = StatsHistoryRepository(db_path)

    games: list[GameRecord] = []
    for entry in raw_games:
        data = dict(entry)
        data["league_id"] = LeagueId(str(data["league_id"]))
        data["status"] = GameStatus(str(data["status"]))
        data["tipoff_utc"] = parse_utc_iso(str(data["tipoff_utc"]))
        data["updated_at_utc"] = parse_utc_iso(str(data["updated_at_utc"]))
        games.append(GameRecord.model_validate(data))
    repo.upsert_games(league_id=league_id, games=games)
    for game in games:
        pair_raw = raw_boxes.get(game.game_id)
        if game.status is GameStatus.FINAL and pair_raw is not None:
            parsed: list[TeamBoxScoreRecord] = []
            for box in pair_raw:
                bdata = dict(box)
                bdata["league_id"] = LeagueId(str(bdata["league_id"]))
                bdata["tipoff_utc"] = parse_utc_iso(str(bdata["tipoff_utc"]))
                parsed.append(TeamBoxScoreRecord.model_validate(bdata))
            repo.upsert_game_box_scores(
                league_id=league_id,
                game=game,
                box_scores=(parsed[0], parsed[1]),
            )
    finals = sorted(
        (g for g in games if g.status is GameStatus.FINAL),
        key=lambda g: (g.tipoff_utc, g.game_id),
    )
    return finals[0].season, finals[-1].tipoff_utc + timedelta(hours=5)


def test_t07_cli_subcommands_exit_codes_and_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "cli.db"
    models_dir = tmp_path / "models"
    mock_env = EnvSettings(
        mock_mode=True,
        odds_api_key=SecretStr(SECRET_ODDS),
        gemini_api_key=SecretStr(SECRET_GEMINI),
        api_basketball_key=SecretStr(SECRET_BASKET),
        sqlite_db_path=db_path,
    )

    # 1. Network ingestion blocked in MOCK_MODE=true without --from-cache-only (exit 1)
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        ["ingest-schedule", "--league", "nba", "--season", "2024-2025"],
        env_settings=mock_env,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 1
    assert "MOCK_MODE=true" in err.getvalue()

    # 2. status on empty DB (exit 0, text and --json)
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        ["status", "--models-dir", str(models_dir)],
        env_settings=mock_env,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert "Estado del pipeline" in out.getvalue()
    assert "ausente" in out.getvalue()

    # 3. Live ingest-schedule (exit 0) + ingest-history nba_api (exit 0)
    live_env = _live_env(db_path, limit_basket=3)
    nba_games_json = (FIXTURES_DIR / "api_basketball_nba_games.json").read_text(encoding="utf-8")
    gamelog_json = (FIXTURES_DIR / "nba_leaguegamelog_sample.json").read_text(encoding="utf-8")
    euro_games_json = (FIXTURES_DIR / "api_basketball_euro_games.json").read_text(encoding="utf-8")
    euro_stats_map = json.loads(
        (FIXTURES_DIR / "api_basketball_team_stats_minimal.json").read_text(encoding="utf-8")
    )

    def _transport_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "stats.nba.com":
            return httpx.Response(200, text=gamelog_json)
        if request.url.path == "/games":
            if request.url.params.get("league") == "12":
                return httpx.Response(200, text=nba_games_json)
            return httpx.Response(200, text=euro_games_json)
        gid = request.url.params["id"]
        return httpx.Response(200, text=json.dumps(euro_stats_map[gid]))

    transport = httpx.MockTransport(_transport_handler)
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        [
            "ingest-schedule",
            "--league",
            "nba",
            "--season",
            "2024-2025",
            "--provider",
            "api_basketball",
            "--json",
        ],
        env_settings=live_env,
        transport=transport,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert json.loads(out.getvalue())["games_upserted"] == 1

    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        ["ingest-history", "--league", "nba", "--season", "2024-2025", "--provider", "nba_api"],
        env_settings=live_env,
        transport=transport,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert "[INGESTA nba 2024-2025]" in out.getvalue()

    # 4. Unsupported provider nba_api on euroleague -> exit 1
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        ["ingest-history", "--league", "euroleague", "--season", "2024-2025", "--provider", "nba_api"],
        env_settings=live_env,
        transport=transport,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 1

    # 5. Partial api_basketball batch -> exit 2
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        ["ingest-history", "--league", "euroleague", "--season", "2024-2025", "--max-calls", "1"],
        env_settings=live_env,
        transport=transport,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 2

    # 5b. Exhausted hard cap on fresh league feed -> exit 2 cleanly (explicit api_basketball)
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        [
            "ingest-schedule",
            "--league",
            "ncaab",
            "--season",
            "2024-2025",
            "--provider",
            "api_basketball",
        ],
        env_settings=live_env,
        transport=transport,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 2
    assert "HARD_CAP" in err.getvalue()

    # 6. Upstream 503 on fresh DB budget -> exit 3 with secret redacted (explicit api_basketball)
    err_env = _live_env(tmp_path / "upstream_err.db", limit_basket=5)
    err_transport = httpx.MockTransport(
        lambda _req: httpx.Response(503, text=f"fail {SECRET_BASKET} {SECRET_ODDS} {SECRET_GEMINI}")
    )
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        [
            "ingest-schedule",
            "--league",
            "ncaab",
            "--season",
            "2024-2025",
            "--provider",
            "api_basketball",
        ],
        env_settings=err_env,
        transport=err_transport,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 3
    for secret in (SECRET_BASKET, SECRET_ODDS, SECRET_GEMINI):
        assert secret not in out.getvalue()
        assert secret not in err.getvalue()

    # 7. Train model via CLI (exit 0) + status JSON shows valid model + corrupt model reported
    train_db = tmp_path / "cli_train.db"
    train_models = tmp_path / "cli_models"
    season, fit_as_of = _seed_modeling_db(train_db, LeagueId.NBA)
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        [
            "train-model",
            "--league",
            "nba",
            "--season",
            season,
            "--as-of-utc",
            format_utc_iso(fit_as_of),
            "--db",
            str(train_db),
            "--models-dir",
            str(train_models),
        ],
        env_settings=live_env,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert "[MODELO nba" in out.getvalue()

    # Quality gate failure via CLI -> exit 1
    from backend.modeling import MarketBacktestSummary, WalkForwardReport, run_walk_forward
    import backend.pipeline.trainer as trainer_mod

    def _below_wf(**kwargs: Any) -> WalkForwardReport:
        base = run_walk_forward(**kwargs)
        bad_nll = base.spread.baseline_mean_nll + 0.1
        bad_crps = base.spread.baseline_mean_crps + 0.1
        worse = MarketBacktestSummary(
            market=base.spread.market,
            n_scored=base.spread.n_scored,
            model_mean_nll=bad_nll,
            model_mean_crps=bad_crps,
            baseline_mean_nll=base.spread.baseline_mean_nll,
            baseline_mean_crps=base.spread.baseline_mean_crps,
            nll_improvement=base.spread.baseline_mean_nll - bad_nll,
            crps_improvement=base.spread.baseline_mean_crps - bad_crps,
            beats_baseline=False,
        )
        return WalkForwardReport(
            league_id=base.league_id,
            season=base.season,
            evaluation_as_of_utc=base.evaluation_as_of_utc,
            config=base.config,
            hyperparams=base.hyperparams,
            n_games_universe=base.n_games_universe,
            n_eligible=base.n_eligible,
            n_skipped_incomplete=base.n_skipped_incomplete,
            folds=base.folds,
            spread=worse,
            total=base.total,
            beats_baseline=False,
        )

    monkeypatch.setattr(trainer_mod, "run_walk_forward", _below_wf)
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        [
            "train-model",
            "--league",
            "nba",
            "--season",
            season,
            "--as-of-utc",
            format_utc_iso(fit_as_of),
            "--db",
            str(train_db),
            "--models-dir",
            str(train_models),
        ],
        env_settings=live_env,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    monkeypatch.undo()
    assert code == 1

    # status --json reports valid nba model, then corrupt file is flagged without crashing
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        [
            "--json",
            "status",
            "--league",
            "nba",
            "--season",
            season,
            "--db",
            str(train_db),
            "--models-dir",
            str(train_models),
        ],
        env_settings=live_env,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 0
    parsed_status = json.loads(out.getvalue())
    assert parsed_status["leagues"][0]["model_valid"] is True

    model_artifact_path(train_models, LeagueId.NBA).write_text("{bad-json", encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()
    code = pipeline_main(
        ["status", "--league", "nba", "--db", str(train_db), "--models-dir", str(train_models)],
        env_settings=live_env,
        clock_fn=lambda: FIXED_NOW,
        stdout=out,
        stderr=err,
    )
    assert code == 0
    assert "invalido" in out.getvalue()


def test_t08_live_runtime_hot_reload_leakage_and_scheduled_games(tmp_path: Path) -> None:
    db_path = tmp_path / "live.db"
    models_dir = tmp_path / "models"
    season, fit_as_of = _seed_modeling_db(db_path, LeagueId.NBA)
    env = _live_env(db_path)

    # Derived models_dir matches db_path.parent / "models"
    container = build_runtime_container(env)
    with pytest.raises(ModelUnavailableError):
        container.model_provider(LeagueId.NBA, FIXED_NOW)

    # Persist model v1 into derived models_dir
    out, err = io.StringIO(), io.StringIO()
    assert (
        pipeline_main(
            [
                "train-model",
                "--league",
                "nba",
                "--season",
                season,
                "--as-of-utc",
                format_utc_iso(fit_as_of),
                "--db",
                str(db_path),
                "--models-dir",
                str(models_dir),
            ],
            env_settings=env,
            clock_fn=lambda: FIXED_NOW,
            stdout=out,
            stderr=err,
        )
        == 0
    )

    m1 = container.model_provider(LeagueId.NBA, FIXED_NOW)
    m1_cached = container.model_provider(LeagueId.NBA, FIXED_NOW)
    assert m1.model_version == m1_cached.model_version

    # Cache hit STILL enforces fit_as_of_utc <= cutoff (DataLeakageError)
    with pytest.raises(DataLeakageError):
        container.model_provider(LeagueId.NBA, fit_as_of - timedelta(seconds=1))

    # Re-train with different ridge_alpha -> hot reload without restarting container (E20)
    old_stat = model_artifact_path(models_dir, LeagueId.NBA).stat()
    out, err = io.StringIO(), io.StringIO()
    assert (
        pipeline_main(
            [
                "train-model",
                "--league",
                "nba",
                "--season",
                season,
                "--as-of-utc",
                format_utc_iso(fit_as_of),
                "--ridge-alpha",
                "2.5",
                "--db",
                str(db_path),
                "--models-dir",
                str(models_dir),
            ],
            env_settings=env,
            clock_fn=lambda: FIXED_NOW,
            stdout=out,
            stderr=err,
        )
        == 0
    )
    artifact_file = model_artifact_path(models_dir, LeagueId.NBA)
    os.utime(artifact_file, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000_000))
    m2 = container.model_provider(LeagueId.NBA, FIXED_NOW)
    assert m2.model_version != m1.model_version

    # Corrupt file invalidates cache and fails closed
    artifact_file.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ModelUnavailableError):
        container.model_provider(LeagueId.NBA, FIXED_NOW)

    # Deleted file invalidates cache and fails closed
    artifact_file.unlink()
    with pytest.raises(ModelUnavailableError):
        container.model_provider(LeagueId.NBA, FIXED_NOW)

    # Unconfigured / empty scheduled games returns () cleanly
    assert container.games_provider(LeagueId.NBA, FIXED_NOW) == ()

    # Insert one future scheduled NBA game and one past scheduled game
    repo = StatsHistoryRepository(db_path)
    repo.upsert_games(
        league_id=LeagueId.NBA,
        games=(
            GameRecord(
                league_id=LeagueId.NBA,
                game_id="live-sched-1",
                season=season,
                tipoff_utc=FIXED_NOW + timedelta(hours=4),
                status=GameStatus.SCHEDULED,
                home_team_id="139",
                home_team_name="Denver Nuggets",
                away_team_id="145",
                away_team_name="Los Angeles Lakers",
                updated_at_utc=FIXED_NOW,
            ),
            GameRecord(
                league_id=LeagueId.NBA,
                game_id="live-sched-past",
                season=season,
                tipoff_utc=FIXED_NOW - timedelta(hours=2),
                status=GameStatus.SCHEDULED,
                home_team_id="133",
                home_team_name="Boston Celtics",
                away_team_id="151",
                away_team_name="New York Knicks",
                updated_at_utc=FIXED_NOW,
            ),
        ),
    )
    live_games = container.games_provider(LeagueId.NBA, FIXED_NOW)
    assert [g.game_id for g in live_games] == ["live-sched-1"]

    # Smoke FastAPI TestClient in live mode without leaking secrets
    client = TestClient(create_web_app(container), raise_server_exceptions=False)
    r_sys = client.get("/api/v1/system/status")
    assert r_sys.status_code == 200
    assert r_sys.json()["mock_mode"] is False
    for secret in (SECRET_ODDS, SECRET_GEMINI, SECRET_BASKET):
        assert secret not in r_sys.text


def test_pipeline_static_hygiene_scanner() -> None:
    forbidden_tokens = (
        "KFold",
        "StratifiedKFold",
        "ShuffleSplit",
        "train_test_split",
        "TODO",
        "FIXME",
        "NotImplementedError",
        "except:",
        "dotenv",
        "os.environ",
        "tests/fixtures",
    )
    py_files = sorted(PIPELINE_DIR.rglob("*.py"))
    assert len(py_files) >= 10
    for path in py_files:
        source = path.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in source, f"Forbidden token {token!r} in {path}"
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Pass), f"Forbidden pass statement in {path}"
