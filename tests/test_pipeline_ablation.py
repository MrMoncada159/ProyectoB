"""Offline tests for Spec 11 walk-forward ablation, PromotionGate, and v2 CLI (T07, E12)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import socket
from typing import Any

from pydantic import ValidationError
import pytest

from backend.adapters import (
    EnvSettings,
    GameRecord,
    GameStatus,
    StatsHistoryRepository,
    TeamBoxScoreRecord,
    parse_utc_iso,
)
from backend.core_math import MarketType
from backend.leagues import LeagueId, load_league_config
from backend.modeling import (
    FeatureFamily,
    FeatureVersion,
    MarketBacktestSummary,
    ModelHyperparams,
    WalkForwardConfig,
    WalkForwardReport,
)
from backend.pipeline import (
    BASELINE_VARIANT_NAME,
    AblationReport,
    PromotionDecision,
    inspect_pipeline_status,
    load_persisted_model,
    main,
    model_artifact_path,
    run_model_ablation,
    train_and_persist_league_model,
)

MODELING_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "modeling"
FIXED_CLOCK = datetime(2027, 8, 1, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in ablation tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _seed_nba_fixture_db(db_path: Path) -> tuple[str, datetime]:
    league_dir = MODELING_FIXTURES / "nba"
    raw_games = json.loads((league_dir / "games.json").read_text(encoding="utf-8"))
    raw_boxes = json.loads((league_dir / "box_scores.json").read_text(encoding="utf-8"))
    repo = StatsHistoryRepository(db_path)

    games: list[GameRecord] = []
    for raw in raw_games:
        data = dict(raw)
        data["league_id"] = LeagueId(str(data["league_id"]))
        data["status"] = GameStatus(str(data["status"]))
        data["tipoff_utc"] = parse_utc_iso(str(data["tipoff_utc"]))
        data["updated_at_utc"] = parse_utc_iso(str(data["updated_at_utc"]))
        games.append(GameRecord.model_validate(data))

    repo.upsert_games(league_id=LeagueId.NBA, games=games)
    for game in games:
        pair_raw = raw_boxes.get(game.game_id)
        if game.status is GameStatus.FINAL and pair_raw is not None:
            parsed: list[TeamBoxScoreRecord] = []
            for item in pair_raw:
                bdata = dict(item)
                bdata["league_id"] = LeagueId(str(bdata["league_id"]))
                bdata["tipoff_utc"] = parse_utc_iso(str(bdata["tipoff_utc"]))
                parsed.append(TeamBoxScoreRecord.model_validate(bdata))
            repo.upsert_game_box_scores(
                league_id=LeagueId.NBA, game=game, box_scores=(parsed[0], parsed[1])
            )

    finals = sorted(
        (g for g in games if g.status is GameStatus.FINAL),
        key=lambda g: (g.tipoff_utc, g.game_id),
    )
    return finals[0].season, finals[-1].tipoff_utc + timedelta(hours=5)


def _make_stub_wf_report(
    base: WalkForwardReport,
    *,
    hyperparams: ModelHyperparams,
    spread_nll: float,
    spread_crps: float,
    total_nll: float,
    total_crps: float,
    beats_baseline: bool = True,
) -> WalkForwardReport:
    base_s_nll = spread_nll + (0.05 if beats_baseline else -0.05)
    base_s_crps = spread_crps + (0.10 if beats_baseline else -0.10)
    base_t_nll = total_nll + (0.05 if beats_baseline else -0.05)
    base_t_crps = total_crps + (0.10 if beats_baseline else -0.10)
    s_sum = MarketBacktestSummary(
        market=MarketType.SPREAD,
        n_scored=base.spread.n_scored,
        model_mean_nll=spread_nll,
        model_mean_crps=spread_crps,
        baseline_mean_nll=base_s_nll,
        baseline_mean_crps=base_s_crps,
        nll_improvement=base_s_nll - spread_nll,
        crps_improvement=base_s_crps - spread_crps,
        beats_baseline=beats_baseline,
    )
    t_sum = MarketBacktestSummary(
        market=MarketType.TOTAL,
        n_scored=base.total.n_scored,
        model_mean_nll=total_nll,
        model_mean_crps=total_crps,
        baseline_mean_nll=base_t_nll,
        baseline_mean_crps=base_t_crps,
        nll_improvement=base_t_nll - total_nll,
        crps_improvement=base_t_crps - total_crps,
        beats_baseline=beats_baseline,
    )
    return WalkForwardReport(
        league_id=base.league_id,
        season=base.season,
        evaluation_as_of_utc=base.evaluation_as_of_utc,
        config=base.config,
        hyperparams=hyperparams,
        n_games_universe=base.n_games_universe,
        n_eligible=base.n_eligible,
        n_skipped_incomplete=base.n_skipped_incomplete,
        folds=base.folds,
        spread=s_sum,
        total=t_sum,
        beats_baseline=beats_baseline,
    )


def test_t07_ablation_determinism_dry_run_and_all_six_variants(tmp_path: Path) -> None:
    db_path = tmp_path / "nba_ablate.db"
    models_dir = tmp_path / "models"
    season, eval_as_of = _seed_nba_fixture_db(db_path)
    cfg = load_league_config(LeagueId.NBA)
    wf_cfg = WalkForwardConfig(min_train_games=80, test_block_games=20)

    rep_a = run_model_ablation(
        db_path=db_path,
        models_dir=models_dir,
        league_config=cfg,
        season=season,
        evaluation_as_of_utc=eval_as_of,
        walk_forward_config=wf_cfg,
        ridge_alpha=10.0,
        promote_best=False,
        clock_fn=lambda: FIXED_CLOCK,
    )
    rep_b = run_model_ablation(
        db_path=db_path,
        models_dir=models_dir,
        league_config=cfg,
        season=season,
        evaluation_as_of_utc=eval_as_of,
        walk_forward_config=wf_cfg,
        ridge_alpha=10.0,
        promote_best=False,
        clock_fn=lambda: FIXED_CLOCK,
    )
    assert rep_a.model_dump_json() == rep_b.model_dump_json()
    assert rep_a.baseline_variant == BASELINE_VARIANT_NAME
    names = [v.name for v in rep_a.variants]
    for expected in (
        "v1_baseline_model",
        "v2_plus_sos",
        "v2_plus_recency",
        "v2_plus_travel",
        "v2_plus_matchups",
        "v2_all",
    ):
        assert expected in names

    v1 = rep_a.variants[0]
    assert v1.spread_nll_delta_vs_v1 == 0.0
    assert v1.total_nll_delta_vs_v1 == 0.0
    assert v1.beats_v1 is False
    for var in rep_a.variants[1:]:
        assert var.spread_nll_delta_vs_v1 == pytest.approx(v1.spread_nll - var.spread_nll)
        assert var.total_nll_delta_vs_v1 == pytest.approx(v1.total_nll - var.total_nll)
        assert var.combined_nll_delta_vs_v1 == pytest.approx(
            v1.combined_nll - var.combined_nll
        )
    assert rep_a.promotion.promoted is False
    assert not model_artifact_path(models_dir, LeagueId.NBA).exists()


def test_t07_winning_subset_promotion_and_e12_no_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.pipeline.ablation as ablation_mod

    db_path = tmp_path / "nba_promo.db"
    models_dir = tmp_path / "models"
    season, eval_as_of = _seed_nba_fixture_db(db_path)
    cfg = load_league_config(LeagueId.NBA)
    wf_cfg = WalkForwardConfig(min_train_games=80, test_block_games=20)

    # Seed an existing v1 model on disk to verify E12 does not overwrite it
    train_and_persist_league_model(
        db_path=db_path,
        models_dir=models_dir,
        league_config=cfg,
        season=season,
        fit_as_of_utc=eval_as_of,
        walk_forward_config=wf_cfg,
        hyperparams=ModelHyperparams(ridge_alpha=1.0),
        clock_fn=lambda: FIXED_CLOCK,
    )
    saved_path = model_artifact_path(models_dir, LeagueId.NBA)
    original_bytes = saved_path.read_bytes()

    real_eval = ablation_mod.evaluate_walk_forward_samples
    template_holder: list[WalkForwardReport] = []

    def _no_winner_eval(**kwargs: Any) -> WalkForwardReport:
        if not template_holder:
            template_holder.append(real_eval(**kwargs))
        hp: ModelHyperparams = kwargs["hyperparams"]
        if hp.feature_version is FeatureVersion.V1:
            return _make_stub_wf_report(
                template_holder[0],
                hyperparams=hp,
                spread_nll=3.50,
                spread_crps=5.00,
                total_nll=4.00,
                total_crps=7.00,
            )
        return _make_stub_wf_report(
            template_holder[0],
            hyperparams=hp,
            spread_nll=3.60,
            spread_crps=5.10,
            total_nll=4.10,
            total_crps=7.10,
        )

    # E12: no v2 candidate improves over v1 -> promotion rejected, file untouched
    monkeypatch.setattr(ablation_mod, "evaluate_walk_forward_samples", _no_winner_eval)
    rep_reject = run_model_ablation(
        db_path=db_path,
        models_dir=models_dir,
        league_config=cfg,
        season=season,
        evaluation_as_of_utc=eval_as_of,
        walk_forward_config=wf_cfg,
        promote_best=True,
        clock_fn=lambda: FIXED_CLOCK,
    )
    assert rep_reject.best_candidate_variant is None
    assert rep_reject.promotion.promoted is False
    assert saved_path.read_bytes() == original_bytes

    # Subset winner path: exactly 2 families improve (SOS + MATCHUPS) -> v2_winning_subset promoted
    def _subset_winner_eval(**kwargs: Any) -> WalkForwardReport:
        hp: ModelHyperparams = kwargs["hyperparams"]
        if hp.feature_version is FeatureVersion.V1:
            return _make_stub_wf_report(
                template_holder[0],
                hyperparams=hp,
                spread_nll=3.50,
                spread_crps=5.00,
                total_nll=4.00,
                total_crps=7.00,
            )
        if hp.enabled_families == (FeatureFamily.SOS,):
            return _make_stub_wf_report(
                template_holder[0],
                hyperparams=hp,
                spread_nll=3.45,
                spread_crps=4.95,
                total_nll=3.98,
                total_crps=6.95,
            )
        if hp.enabled_families == (FeatureFamily.MATCHUPS,):
            return _make_stub_wf_report(
                template_holder[0],
                hyperparams=hp,
                spread_nll=3.48,
                spread_crps=4.98,
                total_nll=3.95,
                total_crps=6.90,
            )
        if hp.enabled_families == (FeatureFamily.SOS, FeatureFamily.MATCHUPS):
            return _make_stub_wf_report(
                template_holder[0],
                hyperparams=hp,
                spread_nll=3.40,
                spread_crps=4.85,
                total_nll=3.90,
                total_crps=6.80,
            )
        return _make_stub_wf_report(
            template_holder[0],
            hyperparams=hp,
            spread_nll=3.55,
            spread_crps=5.05,
            total_nll=4.05,
            total_crps=7.05,
        )

    monkeypatch.setattr(ablation_mod, "evaluate_walk_forward_samples", _subset_winner_eval)
    rep_win = run_model_ablation(
        db_path=db_path,
        models_dir=models_dir,
        league_config=cfg,
        season=season,
        evaluation_as_of_utc=eval_as_of,
        walk_forward_config=wf_cfg,
        promote_best=True,
        clock_fn=lambda: FIXED_CLOCK,
    )
    assert rep_win.best_candidate_variant == "v2_winning_subset"
    assert rep_win.promotion.promoted is True
    assert rep_win.promotion.selected_variant == "v2_winning_subset"
    assert rep_win.promotion.artifact_sha256 is not None

    reloaded = load_persisted_model(
        models_dir=models_dir, league_config=cfg, as_of_utc=eval_as_of
    )
    assert reloaded.model.model_version.startswith("nba-ridge-logsigma-v2-")
    assert reloaded.model.hyperparams.enabled_families == (
        FeatureFamily.SOS,
        FeatureFamily.MATCHUPS,
    )

    env = EnvSettings(
        mock_mode=True,
        sqlite_db_path=db_path,
    )
    status = inspect_pipeline_status(
        env_settings=env,
        models_dir=models_dir,
        league_id=LeagueId.NBA,
        clock_fn=lambda: FIXED_CLOCK,
    )
    assert status.leagues[0].model_valid is True
    assert status.leagues[0].model_version is not None
    assert "-ridge-logsigma-v2-" in status.leagues[0].model_version


def test_t07_cli_ablate_and_train_v2_and_validation_errors(tmp_path: Path) -> None:
    db_path = tmp_path / "nba_cli.db"
    models_dir = tmp_path / "models"
    season, eval_as_of = _seed_nba_fixture_db(db_path)
    env = EnvSettings(mock_mode=True, sqlite_db_path=db_path)
    as_of_str = eval_as_of.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Text output for ablate-model
    out_txt = io.StringIO()
    err_txt = io.StringIO()
    rc_txt = main(
        [
            "ablate-model",
            "--league",
            "nba",
            "--season",
            season,
            "--as-of-utc",
            as_of_str,
            "--min-train-games",
            "80",
            "--test-block-games",
            "20",
            "--ridge-alpha",
            "10.0",
            "--models-dir",
            str(models_dir),
        ],
        env_settings=env,
        clock_fn=lambda: FIXED_CLOCK,
        stdout=out_txt,
        stderr=err_txt,
    )
    assert rc_txt == 0
    assert "[ABLACION nba" in out_txt.getvalue()
    assert "v1_baseline_model" in out_txt.getvalue()

    # JSON output for ablate-model with independent alphas
    out_json = io.StringIO()
    rc_json = main(
        [
            "ablate-model",
            "--league",
            "nba",
            "--season",
            season,
            "--as-of-utc",
            as_of_str,
            "--min-train-games",
            "80",
            "--test-block-games",
            "20",
            "--ridge-alpha-spread",
            "5.0",
            "--ridge-alpha-total",
            "50.0",
            "--models-dir",
            str(models_dir),
            "--json",
        ],
        env_settings=env,
        clock_fn=lambda: FIXED_CLOCK,
        stdout=out_json,
        stderr=io.StringIO(),
    )
    assert rc_json == 0
    parsed = AblationReport.model_validate_json(out_json.getvalue())
    assert parsed.variants[0].hyperparams.ridge_alpha_spread == 5.0
    assert parsed.variants[0].hyperparams.ridge_alpha_total == 50.0

    # train-model with explicit v2 families & independent alphas
    out_train = io.StringIO()
    rc_train = main(
        [
            "train-model",
            "--league",
            "nba",
            "--season",
            season,
            "--as-of-utc",
            as_of_str,
            "--feature-version",
            "v2",
            "--families",
            "matchups,sos",
            "--ridge-alpha-spread",
            "5.0",
            "--ridge-alpha-total",
            "50.0",
            "--allow-below-baseline",
            "--models-dir",
            str(models_dir),
            "--json",
        ],
        env_settings=env,
        clock_fn=lambda: FIXED_CLOCK,
        stdout=out_train,
        stderr=io.StringIO(),
    )
    assert rc_train == 0
    assert "-ridge-logsigma-v2-" in out_train.getvalue()

    # Invalid family token, duplicate family, and v1 + families -> exit code 1
    for bad_args in (
        ["--feature-version", "v2", "--families", "unknown"],
        ["--feature-version", "v2", "--families", "sos,sos"],
        ["--feature-version", "v1", "--families", "sos"],
    ):
        err = io.StringIO()
        rc = main(
            [
                "train-model",
                "--league",
                "nba",
                "--season",
                season,
                "--as-of-utc",
                as_of_str,
                "--models-dir",
                str(models_dir),
                *bad_args,
            ],
            env_settings=env,
            clock_fn=lambda: FIXED_CLOCK,
            stdout=io.StringIO(),
            stderr=err,
        )
        assert rc == 1
        assert err.getvalue().startswith("ERROR:")

    # PromotionDecision strict validation
    with pytest.raises(ValidationError):
        PromotionDecision(promoted=True, reason="missing fields")
    with pytest.raises(ValidationError):
        PromotionDecision(
            promoted=False,
            reason="should not carry path",
            artifact_path="data/models/nba.json",
        )
