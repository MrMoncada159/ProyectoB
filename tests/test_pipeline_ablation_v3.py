"""Offline verification suite for Spec 16 — v3 modular ablation, beats_v2 gate, and CLI (T02, E05)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import socket
from typing import Any

import pytest

from backend.adapters import (
    GameRecord,
    GameStatus,
    StatsHistoryRepository,
    TeamBoxScoreRecord,
    parse_utc_iso,
)
from backend.core_math import MarketType
from backend.leagues import LeagueId, load_league_config
from backend.modeling import (
    DegenerateSigmaError,
    FeatureFamily,
    FeatureVersion,
    MarketBacktestSummary,
    ModelFitError,
    ModelHyperparams,
    WalkForwardConfig,
    WalkForwardReport,
)
import backend.pipeline.ablation as ablation_mod
from backend.pipeline import (
    load_persisted_model,
    main,
    run_model_ablation,
)

MODELING_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "modeling"
FIXED_CLOCK = datetime(2027, 8, 1, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in Spec 16 ablation tests: {args!r}")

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


def _stub_report(
    base: WalkForwardReport,
    *,
    hyperparams: ModelHyperparams,
    s_nll: float,
    s_crps: float,
    t_nll: float,
    t_crps: float,
    beats_baseline: bool = True,
) -> WalkForwardReport:
    base_s_nll = s_nll + (0.05 if beats_baseline else -0.05)
    base_s_crps = s_crps + (0.10 if beats_baseline else -0.10)
    base_t_nll = t_nll + (0.05 if beats_baseline else -0.05)
    base_t_crps = t_crps + (0.10 if beats_baseline else -0.10)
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
        spread=MarketBacktestSummary(
            market=MarketType.SPREAD,
            n_scored=base.spread.n_scored,
            model_mean_nll=s_nll,
            model_mean_crps=s_crps,
            baseline_mean_nll=base_s_nll,
            baseline_mean_crps=base_s_crps,
            nll_improvement=base_s_nll - s_nll,
            crps_improvement=base_s_crps - s_crps,
            beats_baseline=beats_baseline,
        ),
        total=MarketBacktestSummary(
            market=MarketType.TOTAL,
            n_scored=base.total.n_scored,
            model_mean_nll=t_nll,
            model_mean_crps=t_crps,
            baseline_mean_nll=base_t_nll,
            baseline_mean_crps=base_t_crps,
            nll_improvement=base_t_nll - t_nll,
            crps_improvement=base_t_crps - t_crps,
            beats_baseline=beats_baseline,
        ),
        beats_baseline=beats_baseline,
    )


def test_t02_ablation_v3_variants_and_beats_v2_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "nba_ablate_v3.db"
    models_dir = tmp_path / "models"
    season, eval_as_of = _seed_nba_fixture_db(db_path)
    cfg = load_league_config(LeagueId.NBA)
    wf_cfg = WalkForwardConfig(min_train_games=80, test_block_games=20)

    # First run real evaluate_walk_forward_samples once to obtain valid base report metadata
    real_eval = ablation_mod.evaluate_walk_forward_samples
    template_holder: dict[str, WalkForwardReport] = {}

    # E05 / INV-S16-03: v3 beats baseline and v1, but NOT v2_plus_sos -> rejected!
    def _eval_v3_loses_to_v2(**kwargs: Any) -> WalkForwardReport:
        hp: ModelHyperparams = kwargs["hyperparams"]
        if "tpl" not in template_holder:
            template_holder["tpl"] = real_eval(**kwargs)
        tpl = template_holder["tpl"]
        if hp.feature_version is FeatureVersion.V1:
            return _stub_report(tpl, hyperparams=hp, s_nll=4.10, s_crps=7.80, t_nll=4.40, t_crps=10.50)
        if hp.feature_version is FeatureVersion.V2:
            # v2_plus_sos is strong control
            return _stub_report(tpl, hyperparams=hp, s_nll=4.00, s_crps=7.50, t_nll=4.30, t_crps=10.20)
        # v3 beats v1 (4.05 < 4.10) but loses to v2 (4.05 > 4.00)
        return _stub_report(tpl, hyperparams=hp, s_nll=4.05, s_crps=7.60, t_nll=4.35, t_crps=10.30)

    monkeypatch.setattr(ablation_mod, "evaluate_walk_forward_samples", _eval_v3_loses_to_v2)
    monkeypatch.setattr(ablation_mod, "_compute_spread_oos_calibration", lambda **kw: (3.2, 8.5, 1.04, 1.02))

    rep_reject = run_model_ablation(
        db_path=db_path,
        models_dir=models_dir,
        league_config=cfg,
        season=season,
        evaluation_as_of_utc=eval_as_of,
        walk_forward_config=wf_cfg,
        ridge_alpha=50.0,
        include_v3=True,
        sos_alpha_grid=(5.0, 10.0),
        alpha_spread_grid=(50.0,),
        promote_best=True,
        clock_fn=lambda: FIXED_CLOCK,
    )
    assert rep_reject.v2_control_variant == "v2_plus_sos"
    assert rep_reject.promotion.promoted is False
    assert rep_reject.promotion.selected_variant is None
    assert "beats_v2" in rep_reject.promotion.reason
    assert not (models_dir / "nba.json").exists()
    v3_vars = [v for v in rep_reject.variants if v.hyperparams.feature_version is FeatureVersion.V3]
    assert len(v3_vars) >= 8
    assert all(v.beats_v1 and not v.beats_v2 for v in v3_vars)
    assert all(v.spread_calibration_slope_all == pytest.approx(1.02) for v in v3_vars)
    assert any(v.name.startswith("v3_luck_sos@s5") for v in v3_vars)

    # Positive gate: one v3 candidate beats baseline, v1, and v2_plus_sos -> promoted!
    def _eval_v3_wins(**kwargs: Any) -> WalkForwardReport:
        hp: ModelHyperparams = kwargs["hyperparams"]
        tpl = template_holder["tpl"]
        if hp.feature_version is FeatureVersion.V1:
            return _stub_report(tpl, hyperparams=hp, s_nll=4.10, s_crps=7.80, t_nll=4.40, t_crps=10.50)
        if hp.feature_version is FeatureVersion.V2:
            return _stub_report(tpl, hyperparams=hp, s_nll=4.05, s_crps=7.60, t_nll=4.35, t_crps=10.30)
        if hp.sos_margin_cap == 22.0 and hp.three_pt_luck_weight == 0.5 and not hp.enable_v3_sigma:
            return _stub_report(tpl, hyperparams=hp, s_nll=3.99, s_crps=7.40, t_nll=4.29, t_crps=10.10)
        return _stub_report(tpl, hyperparams=hp, s_nll=4.08, s_crps=7.70, t_nll=4.38, t_crps=10.40)

    monkeypatch.setattr(ablation_mod, "evaluate_walk_forward_samples", _eval_v3_wins)
    rep_win = run_model_ablation(
        db_path=db_path,
        models_dir=models_dir,
        league_config=cfg,
        season=season,
        evaluation_as_of_utc=eval_as_of,
        walk_forward_config=wf_cfg,
        ridge_alpha=50.0,
        include_v3=True,
        promote_best=True,
        clock_fn=lambda: FIXED_CLOCK,
    )
    assert rep_win.promotion.promoted is True
    assert rep_win.promotion.selected_variant == "v3_luck_sos_cap22"
    loaded = load_persisted_model(
        models_dir=models_dir,
        league_config=cfg,
        as_of_utc=eval_as_of,
    )
    assert loaded.model.hyperparams.feature_version is FeatureVersion.V3
    assert loaded.model.hyperparams.sos_margin_cap == 22.0
    assert loaded.artifact_sha256 == rep_win.promotion.artifact_sha256


def test_t02_cli_ablate_v3_and_train_v3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "nba_cli_v3.db"
    models_dir = tmp_path / "models_cli"
    season, eval_as_of = _seed_nba_fixture_db(db_path)

    # Invalid --sos-alpha-grid returns error cleanly
    out_bad = io.StringIO()
    err_bad = io.StringIO()
    code_bad = main(
        [
            "ablate-model",
            "--league",
            "nba",
            "--season",
            season,
            "--db",
            str(db_path),
            "--models-dir",
            str(models_dir),
            "--sos-alpha-grid",
            "0,-5",
        ],
        stdout=out_bad,
        stderr=err_bad,
    )
    assert code_bad != 0

    out_bad2 = io.StringIO()
    err_bad2 = io.StringIO()
    code_bad2 = main(
        [
            "ablate-model",
            "--league",
            "nba",
            "--season",
            season,
            "--db",
            str(db_path),
            "--models-dir",
            str(models_dir),
            "--sos-alpha-grid",
            "abc",
        ],
        stdout=out_bad2,
        stderr=err_bad2,
    )
    assert code_bad2 != 0

    out_bad3 = io.StringIO()
    err_bad3 = io.StringIO()
    code_bad3 = main(
        [
            "ablate-model",
            "--league",
            "nba",
            "--season",
            season,
            "--db",
            str(db_path),
            "--models-dir",
            str(models_dir),
            "--sos-alpha-grid",
            " , ",
        ],
        stdout=out_bad3,
        stderr=err_bad3,
    )
    assert code_bad3 != 0

    # Stub ablation evaluation for fast CLI formatting check
    real_eval = ablation_mod.evaluate_walk_forward_samples
    holder: dict[str, WalkForwardReport] = {}

    def _fast_eval(**kwargs: Any) -> WalkForwardReport:
        hp: ModelHyperparams = kwargs["hyperparams"]
        if "tpl" not in holder:
            holder["tpl"] = real_eval(**kwargs)
        return _stub_report(holder["tpl"], hyperparams=hp, s_nll=4.02, s_crps=7.50, t_nll=4.32, t_crps=10.20)

    monkeypatch.setattr(ablation_mod, "evaluate_walk_forward_samples", _fast_eval)
    monkeypatch.setattr(ablation_mod, "_compute_spread_oos_calibration", lambda **kw: (3.0, 7.0, 1.01, 1.02))

    out_ab = io.StringIO()
    err_ab = io.StringIO()
    code_ab = main(
        [
            "ablate-model",
            "--league",
            "nba",
            "--season",
            season,
            "--as-of-utc",
            eval_as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--db",
            str(db_path),
            "--models-dir",
            str(models_dir),
            "--include-v3",
            "--sos-alpha-grid",
            "3,10",
        ],
        stdout=out_ab,
        stderr=err_ab,
    )
    assert code_ab == 0, err_ab.getvalue()
    text_ab = out_ab.getvalue()
    assert "cal_slp_all" in text_ab
    assert "v2" in text_ab
    assert "v3_luck_sos" in text_ab

    # train-model CLI with all Spec 16 v3 flags
    out_tr = io.StringIO()
    err_tr = io.StringIO()
    code_tr = main(
        [
            "train-model",
            "--league",
            "nba",
            "--season",
            season,
            "--as-of-utc",
            eval_as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--db",
            str(db_path),
            "--models-dir",
            str(models_dir),
            "--feature-version",
            "v3",
            "--families",
            "sos",
            "--ridge-alpha-spread",
            "50",
            "--ridge-alpha-total",
            "300",
            "--sos-ridge-alpha",
            "10",
            "--sos-margin-cap",
            "22",
            "--three-pt-luck-weight",
            "0.5",
            "--enable-v3-four-factors",
            "--enable-v3-luck-feature",
            "--enable-v3-sigma",
            "--sigma-reg-alpha",
            "10",
            "--enable-oos-slope-calibration",
            "--allow-below-baseline",
            "--json",
        ],
        stdout=out_tr,
        stderr=err_tr,
    )
    assert code_tr == 0, err_tr.getvalue()
    payload = json.loads(out_tr.getvalue())
    assert payload["model_version"].startswith("nba-ridge-logsigma-v3-")
    loaded = load_persisted_model(
        models_dir=models_dir,
        league_config=load_league_config(LeagueId.NBA),
        as_of_utc=eval_as_of,
    )
    assert loaded.model.hyperparams.enable_v3_four_factors is True
    assert loaded.model.hyperparams.enable_v3_luck_feature is True
    assert loaded.model.hyperparams.enable_v3_sigma is True
    assert loaded.model.hyperparams.enable_oos_slope_calibration is True
    assert loaded.model.hyperparams.sigma_reg_alpha == 10.0


def test_t02_ablation_skips_exploding_candidate_and_records_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "nba_ablate_skip.db"
    models_dir = tmp_path / "models_skip"
    season, eval_as_of = _seed_nba_fixture_db(db_path)
    cfg = load_league_config(LeagueId.NBA)
    wf_cfg = WalkForwardConfig(min_train_games=80, test_block_games=20)

    real_eval = ablation_mod.evaluate_walk_forward_samples
    holder: dict[str, WalkForwardReport] = {}

    def _eval_with_exploding_candidates(**kwargs: Any) -> WalkForwardReport:
        hp: ModelHyperparams = kwargs["hyperparams"]
        if "tpl" not in holder:
            holder["tpl"] = real_eval(**kwargs)
        tpl = holder["tpl"]
        if hp.feature_version is FeatureVersion.V1:
            return _stub_report(tpl, hyperparams=hp, s_nll=4.10, s_crps=7.80, t_nll=4.40, t_crps=10.50)
        if hp.feature_version is FeatureVersion.V2:
            return _stub_report(tpl, hyperparams=hp, s_nll=4.05, s_crps=7.60, t_nll=4.35, t_crps=10.30)
        if hp.enable_oos_slope_calibration and hp.enabled_families == (FeatureFamily.SOS,) and hp.sos_margin_cap is None:
            raise ModelFitError("SPREAD mu out of range: 69.57")
        if len(hp.enabled_families) == 4:
            raise DegenerateSigmaError("Degenerate sigma")
        if (
            hp.three_pt_luck_weight == 0.5
            and hp.sos_margin_cap is None
            and hp.target_spread_winsor_cap is None
            and not hp.enable_v3_four_factors
            and not hp.enable_v3_luck_feature
            and not hp.enable_v3_sigma
            and not hp.enable_oos_slope_calibration
        ):
            return _stub_report(tpl, hyperparams=hp, s_nll=3.99, s_crps=7.40, t_nll=4.29, t_crps=10.10)
        return _stub_report(tpl, hyperparams=hp, s_nll=4.08, s_crps=7.70, t_nll=4.38, t_crps=10.40)

    monkeypatch.setattr(ablation_mod, "evaluate_walk_forward_samples", _eval_with_exploding_candidates)
    monkeypatch.setattr(ablation_mod, "_compute_spread_oos_calibration", lambda **kw: (3.2, 8.5, 1.04, 1.02))

    report = run_model_ablation(
        db_path=db_path,
        models_dir=models_dir,
        league_config=cfg,
        season=season,
        evaluation_as_of_utc=eval_as_of,
        walk_forward_config=wf_cfg,
        ridge_alpha=50.0,
        include_v3=True,
        promote_best=False,
        clock_fn=lambda: FIXED_CLOCK,
    )
    names = {v.name for v in report.variants}
    assert report.best_candidate_variant == "v3_luck_sos"
    assert "v3_luck_sos_slp" not in names
    assert "v3_all" not in names
    assert any("v3_luck_sos_slp" in w and "ModelFitError" in w for w in report.warnings)
    assert any("v3_all" in w and "DegenerateSigmaError" in w for w in report.warnings)

    # CLI renders WARN lines and exits 0
    out = io.StringIO()
    err = io.StringIO()
    code = main(
        [
            "ablate-model",
            "--league",
            "nba",
            "--season",
            season,
            "--as-of-utc",
            eval_as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--db",
            str(db_path),
            "--models-dir",
            str(models_dir),
            "--include-v3",
        ],
        stdout=out,
        stderr=err,
    )
    assert code == 0, err.getvalue()
    assert "WARN: Skipped variant 'v3_luck_sos_slp'" in out.getvalue()
    assert "WARN: Skipped variant 'v3_all'" in out.getvalue()

    # Mandatory baseline v1_baseline_model MUST propagate ModelFitError
    def _fail_v1(**kwargs: Any) -> WalkForwardReport:
        hp: ModelHyperparams = kwargs["hyperparams"]
        if hp.feature_version is FeatureVersion.V1:
            raise ModelFitError("baseline exploded")
        return _stub_report(holder["tpl"], hyperparams=hp, s_nll=4.0, s_crps=7.5, t_nll=4.3, t_crps=10.2)

    monkeypatch.setattr(ablation_mod, "evaluate_walk_forward_samples", _fail_v1)
    with pytest.raises(ModelFitError, match="baseline exploded"):
        run_model_ablation(
            db_path=db_path,
            models_dir=models_dir,
            league_config=cfg,
            season=season,
            evaluation_as_of_utc=eval_as_of,
            walk_forward_config=wf_cfg,
            ridge_alpha=50.0,
            include_v3=True,
            promote_best=False,
            clock_fn=lambda: FIXED_CLOCK,
        )

    # Mandatory control v2_plus_sos MUST propagate ModelFitError
    def _fail_v2_ctrl(**kwargs: Any) -> WalkForwardReport:
        hp: ModelHyperparams = kwargs["hyperparams"]
        if hp.feature_version is FeatureVersion.V2 and hp.enabled_families == (FeatureFamily.SOS,):
            raise ModelFitError("v2 control exploded")
        return _stub_report(holder["tpl"], hyperparams=hp, s_nll=4.0, s_crps=7.5, t_nll=4.3, t_crps=10.2)

    monkeypatch.setattr(ablation_mod, "evaluate_walk_forward_samples", _fail_v2_ctrl)
    with pytest.raises(ModelFitError, match="v2 control exploded"):
        run_model_ablation(
            db_path=db_path,
            models_dir=models_dir,
            league_config=cfg,
            season=season,
            evaluation_as_of_utc=eval_as_of,
            walk_forward_config=wf_cfg,
            ridge_alpha=50.0,
            include_v3=True,
            promote_best=False,
            clock_fn=lambda: FIXED_CLOCK,
        )
