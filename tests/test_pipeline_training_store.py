"""Offline tests for Spec 08 walk-forward training, quality gate, and atomic model store (T05-T06)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
from typing import Any

from pydantic import ValidationError
import pytest

from backend.adapters import (
    GameRecord,
    GameStatus,
    StatsHistoryRepository,
    TeamBoxScoreRecord,
    parse_utc_iso,
)
from backend.leagues import LeagueConfig, LeagueId, load_league_config
from backend.modeling import WalkForwardConfig
from backend.pipeline import (
    DataLeakageError,
    InvalidAsOfUtcError,
    ModelQualityGateError,
    ModelUnavailableError,
    PersistedModelArtifact,
    WalkForwardInsufficientDataError,
    compute_artifact_sha256,
    load_persisted_model,
    model_artifact_path,
    persist_model_artifact,
    train_and_persist_league_model,
)

MODELING_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "modeling"
PERSIST_NOW = datetime(2027, 8, 1, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in training/store tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _seed_from_modeling_fixtures(db_path: Path, league_id: LeagueId) -> tuple[str, datetime]:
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
            parsed_pair: list[TeamBoxScoreRecord] = []
            for box in pair_raw:
                bdata = dict(box)
                bdata["league_id"] = LeagueId(str(bdata["league_id"]))
                bdata["tipoff_utc"] = parse_utc_iso(str(bdata["tipoff_utc"]))
                parsed_pair.append(TeamBoxScoreRecord.model_validate(bdata))
            repo.upsert_game_box_scores(
                league_id=league_id,
                game=game,
                box_scores=(parsed_pair[0], parsed_pair[1]),
            )

    finals = sorted(
        (g for g in games if g.status is GameStatus.FINAL),
        key=lambda g: (g.tipoff_utc, g.game_id),
    )
    return finals[0].season, finals[-1].tipoff_utc + timedelta(hours=5)


def test_t05_walk_forward_training_persists_and_verifies_artifact(tmp_path: Path) -> None:
    db_path = tmp_path / "nba_train.db"
    models_dir = tmp_path / "models"
    nba_cfg = load_league_config(LeagueId.NBA)
    season, fit_as_of = _seed_from_modeling_fixtures(db_path, LeagueId.NBA)

    report = train_and_persist_league_model(
        db_path=db_path,
        models_dir=models_dir,
        league_config=nba_cfg,
        season=season,
        fit_as_of_utc=fit_as_of,
        walk_forward_config=WalkForwardConfig(min_train_games=80, test_block_games=20),
        clock_fn=lambda: PERSIST_NOW,
    )
    assert report.league_id is LeagueId.NBA
    assert report.beats_baseline is True
    assert report.allow_below_baseline_override is False
    saved_path = model_artifact_path(models_dir, LeagueId.NBA)
    assert saved_path.is_file()

    loaded = load_persisted_model(
        models_dir=models_dir,
        league_config=nba_cfg,
        as_of_utc=fit_as_of,
    )
    assert loaded.artifact_sha256 == report.artifact_sha256
    assert compute_artifact_sha256(loaded) == loaded.artifact_sha256
    assert loaded.quality_gate_passed is True
    assert loaded.model.model_version == report.model_version


def _make_below_baseline_report(base_report: Any) -> Any:
    """Build a valid WalkForwardReport identical to base_report except below baseline."""
    from backend.modeling import MarketBacktestSummary, WalkForwardReport

    worse_model_nll = base_report.spread.baseline_mean_nll + 0.15
    worse_model_crps = base_report.spread.baseline_mean_crps + 0.15
    worse_spread = MarketBacktestSummary(
        market=base_report.spread.market,
        n_scored=base_report.spread.n_scored,
        model_mean_nll=worse_model_nll,
        model_mean_crps=worse_model_crps,
        baseline_mean_nll=base_report.spread.baseline_mean_nll,
        baseline_mean_crps=base_report.spread.baseline_mean_crps,
        nll_improvement=base_report.spread.baseline_mean_nll - worse_model_nll,
        crps_improvement=base_report.spread.baseline_mean_crps - worse_model_crps,
        beats_baseline=False,
    )
    return WalkForwardReport(
        league_id=base_report.league_id,
        season=base_report.season,
        evaluation_as_of_utc=base_report.evaluation_as_of_utc,
        config=base_report.config,
        hyperparams=base_report.hyperparams,
        n_games_universe=base_report.n_games_universe,
        n_eligible=base_report.n_eligible,
        n_skipped_incomplete=base_report.n_skipped_incomplete,
        folds=base_report.folds,
        spread=worse_spread,
        total=base_report.total,
        beats_baseline=False,
    )


def test_t05_quality_gate_blocks_below_baseline_and_allows_explicit_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.modeling import run_walk_forward as real_run_walk_forward
    import backend.pipeline.trainer as trainer_mod

    db_path = tmp_path / "nba_gate.db"
    models_dir = tmp_path / "models"
    nba_cfg = load_league_config(LeagueId.NBA)
    season, fit_as_of = _seed_from_modeling_fixtures(db_path, LeagueId.NBA)

    # Insufficient data fails without writing artifact
    with pytest.raises(WalkForwardInsufficientDataError):
        train_and_persist_league_model(
            db_path=db_path,
            models_dir=models_dir,
            league_config=nba_cfg,
            season=season,
            fit_as_of_utc=datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
            walk_forward_config=WalkForwardConfig(min_train_games=80, test_block_games=20),
            clock_fn=lambda: PERSIST_NOW,
        )
    assert not model_artifact_path(models_dir, LeagueId.NBA).exists()

    def _below_baseline_wf(**kwargs: Any) -> Any:
        return _make_below_baseline_report(real_run_walk_forward(**kwargs))

    monkeypatch.setattr(trainer_mod, "run_walk_forward", _below_baseline_wf)

    # Below baseline blocked by default without writing artifact
    with pytest.raises(ModelQualityGateError):
        train_and_persist_league_model(
            db_path=db_path,
            models_dir=models_dir,
            league_config=nba_cfg,
            season=season,
            fit_as_of_utc=fit_as_of,
            allow_below_baseline=False,
            clock_fn=lambda: PERSIST_NOW,
        )
    assert not model_artifact_path(models_dir, LeagueId.NBA).exists()

    # Explicit override persists audited artifact
    override_report = train_and_persist_league_model(
        db_path=db_path,
        models_dir=models_dir,
        league_config=nba_cfg,
        season=season,
        fit_as_of_utc=fit_as_of,
        allow_below_baseline=True,
        clock_fn=lambda: PERSIST_NOW,
    )
    assert override_report.beats_baseline is False
    assert override_report.allow_below_baseline_override is True
    loaded = load_persisted_model(
        models_dir=models_dir, league_config=nba_cfg, as_of_utc=fit_as_of
    )
    assert loaded.allow_below_baseline_override is True


def test_t06_atomic_write_tampering_config_mismatch_and_leakage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "nba_store.db"
    models_dir = tmp_path / "models"
    nba_cfg = load_league_config(LeagueId.NBA)
    season, fit_as_of = _seed_from_modeling_fixtures(db_path, LeagueId.NBA)

    train_and_persist_league_model(
        db_path=db_path,
        models_dir=models_dir,
        league_config=nba_cfg,
        season=season,
        fit_as_of_utc=fit_as_of,
        clock_fn=lambda: PERSIST_NOW,
    )
    target = model_artifact_path(models_dir, LeagueId.NBA)
    original_text = target.read_text(encoding="utf-8")
    loaded = load_persisted_model(
        models_dir=models_dir, league_config=nba_cfg, as_of_utc=fit_as_of
    )

    # Atomic write failure keeps prior file intact and deletes temp file
    def _boom_replace(_src: Path | str, _dst: Path | str) -> None:
        raise OSError("simulated disk replace failure")

    monkeypatch.setattr(os, "replace", _boom_replace)
    with pytest.raises(OSError, match="simulated disk replace failure"):
        persist_model_artifact(models_dir=models_dir, artifact=loaded)
    monkeypatch.undo()
    assert target.read_text(encoding="utf-8") == original_text
    tmp_leftovers = [p for p in models_dir.iterdir() if ".tmp." in p.name]
    assert tmp_leftovers == []

    # Naive as_of_utc rejected
    with pytest.raises(InvalidAsOfUtcError):
        load_persisted_model(
            models_dir=models_dir,
            league_config=nba_cfg,
            as_of_utc=datetime(2027, 8, 1, 0, 0, 0),
        )

    # Future fit_as_of_utc raises DataLeakageError
    with pytest.raises(DataLeakageError):
        load_persisted_model(
            models_dir=models_dir,
            league_config=nba_cfg,
            as_of_utc=fit_as_of - timedelta(seconds=1),
        )

    # Distribution/df mismatch rejected as ModelUnavailableError
    alt_cfg = LeagueConfig.model_validate(
        {**nba_cfg.model_dump(), "df": (nba_cfg.df or 7.0) + 2.0}
    )
    with pytest.raises(ModelUnavailableError):
        load_persisted_model(models_dir=models_dir, league_config=alt_cfg, as_of_utc=fit_as_of)

    # Missing file rejected as ModelUnavailableError
    euro_cfg = load_league_config(LeagueId.EUROLEAGUE)
    with pytest.raises(ModelUnavailableError):
        load_persisted_model(models_dir=models_dir, league_config=euro_cfg, as_of_utc=fit_as_of)

    # Cross-league artifact copied to euroleague.json rejected as ModelUnavailableError
    euro_path = model_artifact_path(models_dir, LeagueId.EUROLEAGUE)
    euro_path.write_text(original_text, encoding="utf-8")
    with pytest.raises(ModelUnavailableError):
        load_persisted_model(models_dir=models_dir, league_config=euro_cfg, as_of_utc=fit_as_of)

    # Tampered SHA-256 rejected as ModelUnavailableError
    tampered = json.loads(original_text)
    tampered["artifact_sha256"] = "0" * 64
    target.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ModelUnavailableError):
        load_persisted_model(models_dir=models_dir, league_config=nba_cfg, as_of_utc=fit_as_of)

    # Corrupt JSON rejected as ModelUnavailableError
    target.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(ModelUnavailableError):
        load_persisted_model(models_dir=models_dir, league_config=nba_cfg, as_of_utc=fit_as_of)

    # Contract cross-field validators reject inconsistent payloads
    valid_dict = json.loads(original_text)
    bad_league = dict(valid_dict)
    bad_league["league_id"] = "euroleague"
    with pytest.raises(ValidationError):
        PersistedModelArtifact.model_validate(bad_league)

    bad_season = dict(valid_dict)
    bad_season["season"] = "1999-2000"
    with pytest.raises(ValidationError):
        PersistedModelArtifact.model_validate(bad_season)

    # Trigger remaining cross-field validators in PersistedModelArtifact
    bad_wf_league = json.loads(original_text)
    bad_wf_league["walk_forward_report"]["league_id"] = "euroleague"
    with pytest.raises(ValidationError):
        PersistedModelArtifact.model_validate(bad_wf_league)

    bad_model_season = json.loads(original_text)
    bad_model_season["model"]["season"] = "1999-2000"
    with pytest.raises(ValidationError):
        PersistedModelArtifact.model_validate(bad_model_season)

    bad_wf_season = json.loads(original_text)
    bad_wf_season["walk_forward_report"]["season"] = "1999-2000"
    with pytest.raises(ValidationError):
        PersistedModelArtifact.model_validate(bad_wf_season)

    bad_gate_flag = json.loads(original_text)
    bad_gate_flag["quality_gate_passed"] = False
    with pytest.raises(ValidationError):
        PersistedModelArtifact.model_validate(bad_gate_flag)

    bad_fit_ts = json.loads(original_text)
    bad_fit_ts["walk_forward_report"]["evaluation_as_of_utc"] = "2027-07-01T00:00:00Z"
    with pytest.raises(ValidationError):
        PersistedModelArtifact.model_validate(bad_fit_ts)

    # quality_gate_passed=False and allow_below_baseline_override=False rejected
    no_override = json.loads(original_text)
    no_override["quality_gate_passed"] = False
    no_override["allow_below_baseline_override"] = False
    no_override["walk_forward_report"]["beats_baseline"] = False
    no_override["walk_forward_report"]["spread"]["beats_baseline"] = False
    with pytest.raises(ValidationError):
        PersistedModelArtifact.model_validate(no_override)
