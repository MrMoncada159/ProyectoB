"""Offline verification suite for Spec 16 — Model v3 causal features, SOS, sigma, OOS slope, and compat."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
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
from backend.core_math import MarketType
from backend.leagues import LeagueId, load_league_config
from backend.modeling import (
    DEFAULT_SIGMA_FEATURE_NAMES,
    DEFAULT_THREE_PT_LUCK_PRIOR_ATTEMPTS,
    GAME_COMPLETION_BUFFER,
    OOS_SLOPE_MAX,
    OOS_SLOPE_MIN,
    V3_SIGMA_FEATURE_NAMES,
    FeatureBuilder,
    FeatureFamily,
    FeatureVersion,
    FittedMarketModel,
    FittedProjectionModel,
    LeagueIsolationError,
    ModelConfigMismatchError,
    ModelHyperparams,
    RawSosRowV3,
    TargetGame,
    TrainingSample,
    feature_names_for_hyperparams,
    fit_projection_model,
    project,
)
from backend.modeling.sos import solve_causal_sos_raw
from backend.pipeline import load_persisted_model

REPO_ROOT = Path(__file__).resolve().parents[1]
MODELING_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "modeling"


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in Spec 16 modeling tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _seed_nba_repo(db_path: Path) -> tuple[StatsHistoryRepository, list[GameRecord], datetime]:
    league_dir = MODELING_FIXTURES / "nba"
    raw_games = json.loads((league_dir / "games.json").read_text(encoding="utf-8"))
    raw_boxes = json.loads((league_dir / "box_scores.json").read_text(encoding="utf-8"))
    repo = StatsHistoryRepository(db_path)

    games: list[GameRecord] = []
    for raw in raw_games:
        d = dict(raw)
        d["league_id"] = LeagueId(str(d["league_id"]))
        d["status"] = GameStatus(str(d["status"]))
        d["tipoff_utc"] = parse_utc_iso(str(d["tipoff_utc"]))
        d["updated_at_utc"] = parse_utc_iso(str(d["updated_at_utc"]))
        games.append(GameRecord.model_validate(d))

    repo.upsert_games(league_id=LeagueId.NBA, games=games)
    for g in games:
        pair_raw = raw_boxes.get(g.game_id)
        if g.status is GameStatus.FINAL and pair_raw is not None:
            parsed: list[TeamBoxScoreRecord] = []
            for item in pair_raw:
                bd = dict(item)
                bd["league_id"] = LeagueId(str(bd["league_id"]))
                bd["tipoff_utc"] = parse_utc_iso(str(bd["tipoff_utc"]))
                parsed.append(TeamBoxScoreRecord.model_validate(bd))
            repo.upsert_game_box_scores(
                league_id=LeagueId.NBA, game=g, box_scores=(parsed[0], parsed[1])
            )

    finals = sorted(
        (g for g in games if g.status is GameStatus.FINAL),
        key=lambda g: (g.tipoff_utc, g.game_id),
    )
    return repo, finals, finals[-1].tipoff_utc + timedelta(hours=5)


def _build_samples(
    repo: StatsHistoryRepository,
    finals: list[GameRecord],
    hyperparams: ModelHyperparams,
) -> list[TrainingSample]:
    cfg = load_league_config(LeagueId.NBA)
    builder = FeatureBuilder.from_hyperparams(
        repository=repo, league_config=cfg, hyperparams=hyperparams
    )
    samples: list[TrainingSample] = []
    for g in finals:
        feats = builder.build_matchup_features(
            target=TargetGame.from_game_record(g), as_of_utc=g.tipoff_utc
        )
        if feats.critical_data_complete:
            samples.append(TrainingSample.from_game(feats, g))
    return samples


def test_t01_hyperparams_and_legacy_serialization_compat() -> None:
    # V1 / V2 reject non-default v3 fields
    with pytest.raises(ValidationError):
        ModelHyperparams(feature_version=FeatureVersion.V1, three_pt_luck_weight=0.5)
    with pytest.raises(ValidationError):
        ModelHyperparams(
            feature_version=FeatureVersion.V2,
            enabled_families=(FeatureFamily.SOS,),
            sos_margin_cap=22.0,
        )
    with pytest.raises(ValidationError):
        ModelHyperparams(
            feature_version=FeatureVersion.V3,
            enabled_families=(),
        )

    # 3-tier serializer preserves legacy v1 (3 keys), v2 (9 keys), v3 (19 keys)
    v1_dump = ModelHyperparams().model_dump(mode="json")
    assert set(v1_dump.keys()) == {"ridge_alpha", "z_clip", "sigma_theta_bound"}

    v2_dump = ModelHyperparams(
        feature_version=FeatureVersion.V2,
        enabled_families=(FeatureFamily.SOS,),
    ).model_dump(mode="json")
    assert len(v2_dump) == 9
    assert "sos_margin_cap" not in v2_dump

    v3_hp = ModelHyperparams(
        feature_version=FeatureVersion.V3,
        enabled_families=(FeatureFamily.SOS,),
        sos_margin_cap=22.0,
        three_pt_luck_weight=0.5,
        enable_v3_four_factors=True,
        enable_v3_luck_feature=True,
        enable_v3_sigma=True,
        sigma_reg_alpha=10.0,
        enable_oos_slope_calibration=True,
    )
    v3_dump = v3_hp.model_dump(mode="json")
    assert len(v3_dump) == 19
    assert v3_dump["feature_version"] == "v3"
    assert v3_dump["sos_margin_cap"] == 22.0

    # FittedMarketModel keeps exact 10-key legacy serializer for default v1/v2 fields
    legacy_market = FittedMarketModel(
        market=MarketType.SPREAD,
        feature_names=("base",),
        feature_center=(0.0,),
        feature_scale=(1.0,),
        coefficients=(1.0,),
        sigma_theta=(2.3, 0.0, 0.0),
        z3_center=0.35,
        z3_scale=0.05,
        zp_center=100.0,
        zp_scale=5.0,
    )
    assert len(legacy_market.model_dump(mode="json")) == 10
    assert "sigma_feature_names" not in legacy_market.model_dump(mode="json")
    assert legacy_market.sigma_feature_names == DEFAULT_SIGMA_FEATURE_NAMES

    # Verify v3 market model serializes extended sigma & slope fields
    v3_market = FittedMarketModel(
        market=MarketType.SPREAD,
        feature_names=("base",),
        feature_center=(0.0,),
        feature_scale=(1.0,),
        coefficients=(1.0,),
        sigma_feature_names=V3_SIGMA_FEATURE_NAMES,
        sigma_theta=(2.3, 0.0, 0.0, 0.0, 0.0),
        sigma_centers=(0.35, 100.0, 0.3, 4.0),
        sigma_scales=(0.05, 5.0, 0.1, 3.0),
        z3_center=0.35,
        z3_scale=0.05,
        zp_center=100.0,
        zp_scale=5.0,
        mu_calibration_slope=1.15,
    )
    v3_m_dump = v3_market.model_dump(mode="json")
    assert v3_m_dump["sigma_feature_names"] == list(V3_SIGMA_FEATURE_NAMES)
    assert v3_m_dump["mu_calibration_slope"] == 1.15

    # Existing real artifact data/models/nba.json preserves SHA-256 if present (INV-S16-01)
    real_models_dir = REPO_ROOT / "data" / "models"
    if (real_models_dir / "nba.json").exists():
        art = load_persisted_model(
            models_dir=real_models_dir,
            league_config=load_league_config(LeagueId.NBA),
            as_of_utc=datetime(2028, 1, 1, 0, 0, tzinfo=timezone.utc),
        )
        assert art.model.model_version.startswith("nba-ridge-logsigma-v")
        assert len(art.artifact_sha256) == 64

    # Feature names for V3 append Four Factors and 3P luck on spread
    s_names = feature_names_for_hyperparams(MarketType.SPREAD, v3_hp)
    t_names = feature_names_for_hyperparams(MarketType.TOTAL, v3_hp)
    assert "ff_efg_diff" in s_names
    assert "ff_tov_diff" in s_names
    assert "ff_reb_diff" in s_names
    assert "ff_ftr_diff" in s_names
    assert "delta_3p_luck" in s_names
    assert len(t_names) > 0


def test_t01_sos_v3_margin_cap_and_three_pt_luck_edge_cases() -> None:
    t0 = datetime(2027, 1, 1, 20, 0, tzinfo=timezone.utc)
    # E01: fg3a == 0 with three_pt_luck_weight > 0 must yield zero adjustment and no ZeroDivisionError
    rows_zero_3pa: list[RawSosRowV3] = [
        ("g1", t0, "A", "B", True, False, 120.0, 100.0, 120.0, 100.0, 100.0, 0, 0),
        ("g1", t0, "B", "A", False, False, 100.0, 100.0, 100.0, 120.0, 100.0, 0, 0),
    ]
    res_zero = solve_causal_sos_raw(
        rows_zero_3pa,
        lg_ortg=110.0,
        lg_pace=100.0,
        ridge_alpha=10.0,
        three_pt_luck_weight=0.5,
        lg_fg3_pct=0.35,
    )
    res_base = solve_causal_sos_raw(
        rows_zero_3pa,
        lg_ortg=110.0,
        lg_pace=100.0,
        ridge_alpha=10.0,
        three_pt_luck_weight=0.0,
    )
    assert res_zero["A"][0] == pytest.approx(res_base["A"][0])
    assert res_zero["B"][0] == pytest.approx(res_base["B"][0])

    # margin_cap clips blowout margins while preserving midpoint & pace_sos
    rows_blowout: list[RawSosRowV3] = [
        ("g2", t0, "A", "B", True, False, 130.0, 98.0, 130.0, 80.0, 100.0, 18, 30),
        ("g2", t0, "B", "A", False, False, 80.0, 98.0, 80.0, 130.0, 100.0, 5, 30),
    ]
    res_uncapped = solve_causal_sos_raw(
        rows_blowout, lg_ortg=105.0, lg_pace=98.0, ridge_alpha=5.0
    )
    res_capped = solve_causal_sos_raw(
        rows_blowout, lg_ortg=105.0, lg_pace=98.0, ridge_alpha=5.0, margin_cap=22.0
    )
    assert res_capped["A"][0] < res_uncapped["A"][0]
    assert res_capped["B"][0] > res_uncapped["B"][0]
    assert res_capped["A"][2] == pytest.approx(res_uncapped["A"][2])

    # Hot 3P shooting regresses ORtg downward toward lg_fg3_pct
    res_luck = solve_causal_sos_raw(
        rows_blowout,
        lg_ortg=105.0,
        lg_pace=98.0,
        ridge_alpha=5.0,
        three_pt_luck_weight=0.5,
        lg_fg3_pct=0.35,
    )
    assert res_luck["A"][0] < res_uncapped["A"][0]
    assert res_luck["B"][0] > res_uncapped["B"][0]

    # Validation guards
    with pytest.raises(ValueError, match="margin_cap"):
        solve_causal_sos_raw(
            rows_blowout, lg_ortg=105.0, lg_pace=98.0, margin_cap=5.0
        )
    with pytest.raises(ValueError, match="three_pt_luck_weight"):
        solve_causal_sos_raw(
            rows_blowout, lg_ortg=105.0, lg_pace=98.0, three_pt_luck_weight=1.5
        )
    with pytest.raises(ValueError, match="lg_fg3_pct is required"):
        solve_causal_sos_raw(
            rows_blowout, lg_ortg=105.0, lg_pace=98.0, three_pt_luck_weight=0.5
        )
    with pytest.raises(ValueError, match="lg_fg3_pct"):
        solve_causal_sos_raw(
            rows_blowout,
            lg_ortg=105.0,
            lg_pace=98.0,
            three_pt_luck_weight=0.5,
            lg_fg3_pct=1.2,
        )


def test_t01_v3_fit_unclipped_residuals_sigma_l2_skew_and_oos_slope(tmp_path: Path) -> None:
    repo, finals, fit_cutoff = _seed_nba_repo(tmp_path / "nba_v3.db")
    cfg = load_league_config(LeagueId.NBA)

    # V1 features_json omits v3_features when include_v3_features=False (INV-S16-01)
    v1_hp = ModelHyperparams(ridge_alpha=50.0)
    b_v1 = FeatureBuilder(repository=repo, league_config=cfg, include_v3_features=False)
    f_v1 = b_v1.build_matchup_features(
        target=TargetGame.from_game_record(finals[-1]), as_of_utc=finals[-1].tipoff_utc
    )
    assert f_v1.v3_features is None
    assert "v3_features" not in json.loads(f_v1.features_json())

    # Causal buffer & league isolation (INV-S16-02)
    with pytest.raises(LeagueIsolationError):
        b_v1.build_matchup_features(
            target=TargetGame.from_game_record(finals[-1]).model_copy(
                update={"league_id": LeagueId.EUROLEAGUE}
            ),
            as_of_utc=finals[-1].tipoff_utc,
        )
    cutoff_early = finals[-1].tipoff_utc - timedelta(hours=1)
    f_early = b_v1.build_matchup_features(
        target=TargetGame.from_game_record(finals[-1]), as_of_utc=cutoff_early
    )
    assert f_early.data_cutoff_utc == cutoff_early - GAME_COMPLETION_BUFFER

    # Full V3 hyperparameters
    v3_hp = ModelHyperparams(
        ridge_alpha=50.0,
        feature_version=FeatureVersion.V3,
        enabled_families=(FeatureFamily.SOS,),
        sos_ridge_alpha=10.0,
        sos_margin_cap=22.0,
        three_pt_luck_weight=0.5,
        enable_v3_four_factors=True,
        enable_v3_luck_feature=True,
        enable_v3_sigma=True,
        sigma_reg_alpha=10.0,
        enable_oos_slope_calibration=True,
        min_oos_calibration_samples=40,
    )
    samples_v3 = _build_samples(repo, finals, v3_hp)
    assert len(samples_v3) >= 100
    sample_v3 = samples_v3[-1].features
    assert sample_v3.v3_features is not None
    assert 0.0 < sample_v3.v3_features.lg_fg3_pct < 1.0
    assert sample_v3.v3_features.sos_margin_cap == 22.0
    assert sample_v3.v3_features.three_pt_luck_weight == 0.5
    assert DEFAULT_THREE_PT_LUCK_PRIOR_ATTEMPTS == 200.0

    # Fit V3 with sigma L2=10 vs L2=0 and check shrinkage + V3_SIGMA_FEATURE_NAMES
    m_v3_l2 = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=samples_v3,
        fit_as_of_utc=fit_cutoff,
        hyperparams=v3_hp,
    )
    m_v3_nopen = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=samples_v3,
        fit_as_of_utc=fit_cutoff,
        hyperparams=v3_hp.model_copy(update={"sigma_reg_alpha": 0.0}),
    )
    assert m_v3_l2.model_version.startswith("nba-ridge-logsigma-v3-")
    assert m_v3_l2.spread.sigma_feature_names == V3_SIGMA_FEATURE_NAMES
    assert len(m_v3_l2.spread.sigma_theta) == 5
    assert m_v3_l2.spread.sigma_centers is not None
    assert m_v3_l2.spread.sigma_scales is not None
    assert OOS_SLOPE_MIN <= m_v3_l2.spread.mu_calibration_slope <= OOS_SLOPE_MAX
    norm_l2 = sum(t * t for t in m_v3_l2.spread.sigma_theta[1:])
    norm_nopen = sum(t * t for t in m_v3_nopen.spread.sigma_theta[1:])
    assert norm_l2 <= norm_nopen + 1e-6

    # Train/serve skew guard: use a future target game (tipoff_utc > fit_cutoff) so causality passes first
    future_target = TargetGame.from_game_record(finals[-1]).model_copy(
        update={
            "game_id": "g-v3-future",
            "tipoff_utc": fit_cutoff + timedelta(hours=2),
        }
    )
    future_as_of = fit_cutoff + timedelta(hours=1)
    f_v1_future = b_v1.build_matchup_features(
        target=future_target, as_of_utc=future_as_of
    )
    with pytest.raises(ModelConfigMismatchError, match="requires v3_features"):
        project(model=m_v3_l2, features=f_v1_future, league_config=cfg)

    mismatched_hp = v3_hp.model_copy(update={"three_pt_luck_weight": 0.0})
    f_mismatch = FeatureBuilder.from_hyperparams(
        repository=repo, league_config=cfg, hyperparams=mismatched_hp
    ).build_matchup_features(target=future_target, as_of_utc=future_as_of)
    with pytest.raises(ModelConfigMismatchError, match="v3_features hyperparameters"):
        project(model=m_v3_l2, features=f_mismatch, league_config=cfg)

    f_v3_future = FeatureBuilder.from_hyperparams(
        repository=repo, league_config=cfg, hyperparams=v3_hp
    ).build_matchup_features(target=future_target, as_of_utc=future_as_of)

    # E02 / INV-S16-04: target_spread_winsor_cap clips ONLY y_fit for Ridge beta, NOT residuals for log_sigma
    blowout_samples = [
        TrainingSample(
            features=s.features,
            y_spread=(
                s.y_spread + (35 if idx % 2 == 0 else -35)
                if s.y_spread + (35 if idx % 2 == 0 else -35) != 0
                else (36 if idx % 2 == 0 else -36)
            ),
            y_total=s.y_total,
        )
        for idx, s in enumerate(samples_v3)
    ]
    hp_no_win = v3_hp.model_copy(
        update={
            "target_spread_winsor_cap": None,
            "enable_v3_sigma": False,
            "sigma_reg_alpha": 0.0,
            "enable_oos_slope_calibration": False,
        }
    )
    hp_win = hp_no_win.model_copy(update={"target_spread_winsor_cap": 22.0})
    m_nowin = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=blowout_samples,
        fit_as_of_utc=fit_cutoff,
        hyperparams=hp_no_win,
    )
    m_win = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=blowout_samples,
        fit_as_of_utc=fit_cutoff,
        hyperparams=hp_win,
    )
    assert m_win.spread.coefficients != m_nowin.spread.coefficients
    # Real unclipped residuals are HUGE (~35+ pts), so exp(sigma_theta[0]) must stay >= 20 pts
    assert math.exp(m_win.spread.sigma_theta[0]) >= 20.0

    # E03: fewer than min_oos_calibration_samples internal predictions -> mu_calibration_slope == 1.0
    hp_few = v3_hp.model_copy(
        update={
            "enable_oos_slope_calibration": True,
            "min_oos_calibration_samples": 500,
        }
    )
    m_few = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=samples_v3,
        fit_as_of_utc=fit_cutoff,
        hyperparams=hp_few,
    )
    assert m_few.spread.mu_calibration_slope == 1.0

    # E04: extreme scaling clamps mu_calibration_slope within [OOS_SLOPE_MIN, OOS_SLOPE_MAX]
    # and project() scales spread.mu by mu_calibration_slope
    hp_scaled = hp_no_win.model_copy(
        update={
            "enable_oos_slope_calibration": True,
            "oos_slope_prior_weight": 1.0,
            "min_oos_calibration_samples": 20,
        }
    )
    m_uncal = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=samples_v3,
        fit_as_of_utc=fit_cutoff,
        hyperparams=hp_no_win,
    )
    m_cal = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=samples_v3,
        fit_as_of_utc=fit_cutoff,
        hyperparams=hp_scaled,
    )
    assert OOS_SLOPE_MIN <= m_cal.spread.mu_calibration_slope <= OOS_SLOPE_MAX
    p_uncal = project(model=m_uncal, features=f_v3_future, league_config=cfg)
    p_cal = project(model=m_cal, features=f_v3_future, league_config=cfg)
    assert p_cal.spread is not None and p_uncal.spread is not None
    assert p_cal.spread.mu == pytest.approx(
        p_uncal.spread.mu * m_cal.spread.mu_calibration_slope, abs=1e-6
    )

    # Round-trip JSON serialization of V3 fitted model preserves model_version
    reloaded = FittedProjectionModel.model_validate_json(m_v3_l2.model_dump_json())
    assert reloaded.model_version == m_v3_l2.model_version
