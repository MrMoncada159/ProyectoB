"""Mandatory verification suite for Spec 03b — Projection Model & Walk-Forward."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import json
from pathlib import Path
import re
import shutil
import socket
from types import SimpleNamespace

import numpy as np
from pydantic import ValidationError
import pytest
from scipy.integrate import quad
from scipy.stats import norm, t as student_t

from backend.adapters import (
    GameRecord,
    GameStatus,
    StatsHistoryRepository,
    TeamBoxScoreRecord,
    parse_utc_iso,
)
from backend.core_math import (
    CircuitBreaker,
    DistributionFamily,
    MarketType,
    RiskGuards,
    Selection,
    StakeInput,
    line_probabilities,
    stake_decision,
)
from backend.leagues import LeagueConfig, LeagueId, load_all_league_configs
from backend.modeling import (
    GAME_COMPLETION_BUFFER,
    DataLeakageError,
    DegenerateSigmaError,
    FeatureBuilder,
    FeatureComputationError,
    FittedBaselineModel,
    FittedMarketModel,
    FittedProjectionModel,
    FoldMetrics,
    IncompleteProjectionError,
    InvalidAsOfUtcError,
    LeagueIsolationError,
    LeagueReference,
    MarketBacktestSummary,
    MarketFoldMetrics,
    MarketProjection,
    MatchupFeatures,
    MissingReason,
    ModelConfigMismatchError,
    ModelFitError,
    ModelHyperparams,
    ModelingError,
    ProjectionResult,
    TargetGame,
    TeamFeatureSnapshot,
    TrainingSample,
    WalkForwardConfig,
    WalkForwardInsufficientDataError,
    WalkForwardReport,
    WindowStats,
    crps,
    fit_baseline_model,
    fit_projection_model,
    nll,
    project,
    run_walk_forward,
)
from tests.fixtures.modeling.generate_synthetic_history import (
    SEASON,
    generate_all_leagues,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
MODELING_DIR = REPO_ROOT / "backend" / "modeling"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "modeling"
T_EVAL = datetime(2027, 6, 1, 0, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee zero real network calls across the entire modeling test suite."""

    def _forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Network socket usage is forbidden in modeling tests")

    monkeypatch.setattr(socket, "socket", _forbidden)


def _load_fixture_games_and_boxes(
    league_id: LeagueId,
) -> tuple[list[GameRecord], dict[str, tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]]]:
    league_dir = FIXTURES_DIR / league_id.value
    raw_games = json.loads((league_dir / "games.json").read_text(encoding="utf-8"))
    raw_boxes = json.loads((league_dir / "box_scores.json").read_text(encoding="utf-8"))
    games: list[GameRecord] = []
    for raw in raw_games:
        data = dict(raw)
        data["league_id"] = LeagueId(data["league_id"])
        data["status"] = GameStatus(data["status"])
        data["tipoff_utc"] = parse_utc_iso(data["tipoff_utc"])
        data["updated_at_utc"] = parse_utc_iso(data["updated_at_utc"])
        games.append(GameRecord.model_validate(data))

    boxes: dict[str, tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]] = {}
    for gid, pair in raw_boxes.items():
        first_d = dict(pair[0])
        second_d = dict(pair[1])
        for item in (first_d, second_d):
            item["league_id"] = LeagueId(item["league_id"])
            item["tipoff_utc"] = parse_utc_iso(item["tipoff_utc"])
        boxes[gid] = (
            TeamBoxScoreRecord.model_validate(first_d),
            TeamBoxScoreRecord.model_validate(second_d),
        )
    return games, boxes


def _seed_league(
    repo: StatsHistoryRepository,
    league_id: LeagueId,
    *,
    limit_finals: int | None = None,
) -> list[GameRecord]:
    games, boxes = _load_fixture_games_and_boxes(league_id)
    if limit_finals is not None:
        finals = [g for g in games if g.status is GameStatus.FINAL][:limit_finals]
        games = finals
    repo.upsert_games(league_id=league_id, games=games)
    for game in games:
        if game.status is GameStatus.FINAL:
            repo.upsert_game_box_scores(
                league_id=league_id,
                game=game,
                box_scores=boxes[game.game_id],
            )
    return games


@pytest.fixture(scope="module")
def seeded_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("modeling_db") / "engine.db"
    repo = StatsHistoryRepository(db_path)
    for lid in (LeagueId.NBA, LeagueId.EUROLEAGUE, LeagueId.NCAAB):
        _seed_league(repo, lid)
    return db_path


@pytest.fixture(scope="module")
def league_configs() -> dict[LeagueId, LeagueConfig]:
    return dict(load_all_league_configs())


def _make_box(
    *,
    league_id: LeagueId,
    game_id: str,
    tipoff_utc: datetime,
    team_id: str,
    opp_id: str,
    is_home: bool,
    fgm: int = 40,
    fga: int = 85,
    fg3m: int = 12,
    fg3a: int = 34,
    ftm: int = 18,
    fta: int = 20,
    orb: int = 10,
    drb: int = 32,
    turnovers: int = 12,
) -> TeamBoxScoreRecord:
    points = 2 * fgm + fg3m + ftm
    return TeamBoxScoreRecord(
        league_id=league_id,
        game_id=game_id,
        tipoff_utc=tipoff_utc,
        team_id=team_id,
        opponent_team_id=opp_id,
        is_home=is_home,
        points=points,
        fgm=fgm,
        fga=fga,
        fg3m=fg3m,
        fg3a=fg3a,
        ftm=ftm,
        fta=fta,
        orb=orb,
        drb=drb,
        reb=orb + drb,
        assists=22,
        steals=7,
        blocks=4,
        turnovers=turnovers,
        personal_fouls=18,
    )


def _make_game_pair(
    *,
    league_id: LeagueId,
    game_id: str,
    tipoff_utc: datetime,
    home_id: str,
    away_id: str,
    overtime_periods: int = 0,
    is_neutral_site: bool = False,
    home_box: TeamBoxScoreRecord | None = None,
    away_box: TeamBoxScoreRecord | None = None,
) -> tuple[GameRecord, tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]]:
    hb = home_box or _make_box(
        league_id=league_id,
        game_id=game_id,
        tipoff_utc=tipoff_utc,
        team_id=home_id,
        opp_id=away_id,
        is_home=True,
        fgm=40,
        fga=85,
        fg3m=12,
        fg3a=34,
        ftm=18,
        fta=20,
        orb=10,
        drb=32,
        turnovers=12,
    )
    ab = away_box or _make_box(
        league_id=league_id,
        game_id=game_id,
        tipoff_utc=tipoff_utc,
        team_id=away_id,
        opp_id=home_id,
        is_home=False,
        fgm=39,
        fga=88,
        fg3m=10,
        fg3a=30,
        ftm=16,
        fta=18,
        orb=9,
        drb=30,
        turnovers=14,
    )
    game = GameRecord(
        league_id=league_id,
        game_id=game_id,
        season=SEASON,
        tipoff_utc=tipoff_utc,
        status=GameStatus.FINAL,
        home_team_id=home_id,
        home_team_name=f"Team {home_id}",
        away_team_id=away_id,
        away_team_name=f"Team {away_id}",
        is_neutral_site=is_neutral_site,
        home_score=hb.points,
        away_score=ab.points,
        overtime_periods=overtime_periods,
        updated_at_utc=tipoff_utc + timedelta(hours=3),
    )
    return game, (hb, ab)


def _collect_eligible_samples(
    repo: StatsHistoryRepository,
    cfg: LeagueConfig,
    *,
    limit: int | None = None,
) -> list[TrainingSample]:
    builder = FeatureBuilder(repository=repo, league_config=cfg)
    games = repo.list_completed_games(
        league_id=cfg.league_id,
        as_of_utc=T_EVAL - GAME_COMPLETION_BUFFER,
        season=SEASON,
    )
    samples: list[TrainingSample] = []
    for game in games:
        feat = builder.build_matchup_features(
            target=TargetGame.from_game_record(game),
            as_of_utc=game.tipoff_utc,
        )
        if feat.critical_data_complete:
            samples.append(TrainingSample.from_game(feat, game))
            if limit is not None and len(samples) >= limit:
                break
    return samples


def _make_window(window_games: int, games_used: int | None = None) -> WindowStats:
    used = window_games if games_used is None else games_used
    return WindowStats(
        window_games=window_games,
        games_used=used,
        half_life_games=window_games / 2.0,
        efg_pct=0.54,
        tov_pct=0.13,
        orb_pct=0.25,
        drb_pct=0.75,
        ftr=0.22,
        opp_efg_pct=0.51,
        opp_tov_pct=0.14,
        opp_ftr=0.20,
        three_par=0.39,
        pace=98.0,
        ortg=113.0,
        drtg=110.0,
    )


def _make_synthetic_features(
    league_id: LeagueId,
    *,
    game_id: str = "syn-1",
    tipoff_utc: datetime | None = None,
    is_neutral_site: bool = False,
    home_id: str = "H",
    away_id: str = "A",
) -> MatchupFeatures:
    tip = tipoff_utc or datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    short_w = _make_window(5)
    long_w = _make_window(15, 10)
    home = TeamFeatureSnapshot(
        league_id=league_id,
        team_id=home_id,
        games_available=10,
        critical_data_complete=True,
        short=short_w,
        long=long_w,
        long_window_full=False,
        rest_hours=48.0,
        is_back_to_back=False,
        is_three_in_four=False,
    )
    away = TeamFeatureSnapshot(
        league_id=league_id,
        team_id=away_id,
        games_available=10,
        critical_data_complete=True,
        short=short_w,
        long=long_w,
        long_window_full=False,
        rest_hours=48.0,
        is_back_to_back=False,
        is_three_in_four=False,
    )
    return MatchupFeatures(
        league_id=league_id,
        game_id=game_id,
        season=SEASON,
        as_of_utc=tip,
        data_cutoff_utc=tip - GAME_COMPLETION_BUFFER,
        tipoff_utc=tip,
        is_neutral_site=is_neutral_site,
        home=home,
        away=away,
        league_reference=LeagueReference(
            lg_pace=98.0,
            lg_ortg=112.0,
            lg_three_par=0.39,
            team_games_used=20,
        ),
        critical_data_complete=True,
        missing_reasons=(),
    )


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_t01_metrics_reference_and_quadrature() -> None:
    refs = [
        (DistributionFamily.NORMAL, 0.0, 0.0, 1.0, None, 0.918938533205, 0.233694977255),
        (DistributionFamily.NORMAL, 3.0, 0.0, 10.0, None, 3.266523626199, 2.693329006867),
        (DistributionFamily.STUDENT_T, 0.0, 0.0, 1.0, 8.0, 0.950108612150, 0.247688414643),
        (DistributionFamily.STUDENT_T, 5.0, 2.0, 12.0, 8.0, 3.470034893927, 3.260600353151),
        (DistributionFamily.STUDENT_T, -7.5, 3.5, 11.0, 5.0, 3.913479532235, 6.642136190231),
        (DistributionFamily.NORMAL, -7.5, 3.5, 11.0, None, 3.816833806003, 6.626854933904),
    ]
    for fam, y, mu, sigma, df, exp_nll, exp_crps in refs:
        got_nll = nll(y=y, mu=mu, sigma=sigma, distribution=fam, df=df)
        got_crps = crps(y=y, mu=mu, sigma=sigma, distribution=fam, df=df)
        assert abs(got_nll - exp_nll) < 1e-9
        assert abs(got_crps - exp_crps) < 1e-9

        if df is None:
            left = quad(lambda x: float(norm.cdf(x, mu, sigma)) ** 2, -400.0, y, limit=500)[0]
            right = quad(
                lambda x: float(1.0 - norm.cdf(x, mu, sigma)) ** 2, y, 400.0, limit=500
            )[0]
        else:
            left = quad(
                lambda x: float(student_t.cdf(x, df, mu, sigma)) ** 2, -400.0, y, limit=500
            )[0]
            right = quad(
                lambda x: float(1.0 - student_t.cdf(x, df, mu, sigma)) ** 2,
                y,
                400.0,
                limit=500,
            )[0]
        assert abs(got_crps - (left + right)) < 1e-7


def test_t02_hand_computed_features_and_weights(
    tmp_path: Path,
    league_configs: dict[LeagueId, LeagueConfig],
) -> None:
    cfg = league_configs[LeagueId.NBA]
    repo = StatsHistoryRepository(tmp_path / "t02.db")
    base_tip = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    # Seed 10 NBA games (20 team-games) where game 0 has the exact OT reference box scores.
    games_to_add: list[tuple[GameRecord, tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]]] = []
    for idx in range(10):
        tip = base_tip + timedelta(days=idx)
        ot = 1 if idx == 0 else 0
        hb = _make_box(
            league_id=LeagueId.NBA,
            game_id=f"ff-g{idx}",
            tipoff_utc=tip,
            team_id="T_H",
            opp_id="T_A",
            is_home=True,
            fgm=40,
            fga=85,
            fg3m=12,
            fg3a=34,
            ftm=18,
            fta=20,
            orb=10,
            drb=32,
            turnovers=12,
        )
        ab = _make_box(
            league_id=LeagueId.NBA,
            game_id=f"ff-g{idx}",
            tipoff_utc=tip,
            team_id="T_A",
            opp_id="T_H",
            is_home=False,
            fgm=39,
            fga=88,
            fg3m=10,
            fg3a=30,
            ftm=16,
            fta=18,
            orb=9,
            drb=30,
            turnovers=14,
        )
        games_to_add.append(
            _make_game_pair(
                league_id=LeagueId.NBA,
                game_id=f"ff-g{idx}",
                tipoff_utc=tip,
                home_id="T_H",
                away_id="T_A",
                overtime_periods=ot,
                home_box=hb,
                away_box=ab,
            )
        )
    for game, pair in games_to_add:
        repo.upsert_game_box_scores(league_id=LeagueId.NBA, game=game, box_scores=pair)

    features_mod = importlib.import_module("backend.modeling.features")
    ref_hb = games_to_add[0][1][0]
    ref_ab = games_to_add[0][1][1]
    tg = features_mod._compute_team_game_metrics(
        team=ref_hb,
        opp=ref_ab,
        overtime_periods=1,
        regulation_minutes=48,
    )
    assert abs(features_mod._possessions(ref_hb) - 95.8) < 1e-9
    assert abs(features_mod._possessions(ref_ab) - 100.92) < 1e-9
    assert abs(tg.pace - 89.080754716981) < 1e-9
    assert abs(tg.ortg - 111.834078893859) < 1e-9
    assert abs(tg.drtg - 105.734038226922) < 1e-9

    expected_w = [1.0, 0.757858283255, 0.574349177499, 0.435275281648, 0.329876977693]
    got_w = [0.5 ** (k / 2.5) for k in range(5)]
    for gw, ew in zip(got_w, expected_w, strict=True):
        assert abs(gw - ew) < 1e-9
    assert abs(sum(got_w) - 3.097359720095) < 1e-9

    target = TargetGame(
        league_id=LeagueId.NBA,
        game_id="ff-target",
        season=SEASON,
        tipoff_utc=base_tip + timedelta(days=12),
        home_team_id="T_H",
        away_team_id="T_A",
        is_neutral_site=False,
    )
    feat = FeatureBuilder(repository=repo, league_config=cfg).build_matchup_features(
        target=target,
        as_of_utc=target.tipoff_utc,
    )
    assert feat.critical_data_complete is True
    assert feat.home.short is not None
    assert feat.away.short is not None
    # Verify offensive and defensive Four Factors independently against ref boxes.
    poss_g = 0.5 * (95.8 + 100.92)
    assert abs(feat.home.short.efg_pct - ((40 + 0.5 * 12) / 85)) < 1e-12
    assert abs(feat.home.short.tov_pct - (12 / (85 + 0.44 * 20 + 12))) < 1e-12
    assert abs(feat.home.short.orb_pct - (10 / (10 + 30))) < 1e-12
    assert abs(feat.home.short.drb_pct - (32 / (32 + 9))) < 1e-12
    assert abs(feat.home.short.ftr - (18 / 85)) < 1e-12
    assert abs(feat.home.short.opp_efg_pct - ((39 + 0.5 * 10) / 88)) < 1e-12
    assert abs(feat.home.short.opp_tov_pct - (14 / (88 + 0.44 * 18 + 14))) < 1e-12
    assert abs(feat.home.short.opp_ftr - (16 / 88)) < 1e-12
    assert abs(feat.home.short.three_par - (34 / 85)) < 1e-12
    assert abs(feat.home.short.pace - poss_g) < 1e-12
    assert abs(feat.home.short.ortg - (100.0 * 110.0 / poss_g)) < 1e-12
    assert abs(feat.home.short.drtg - (100.0 * 104.0 / poss_g)) < 1e-12


def test_t03_causality_buffer_and_future_invariance(
    tmp_path: Path,
    league_configs: dict[LeagueId, LeagueConfig],
) -> None:
    for lid in (LeagueId.NBA, LeagueId.EUROLEAGUE, LeagueId.NCAAB):
        cfg = league_configs[lid]
        games, _ = _load_fixture_games_and_boxes(lid)
        finals = [g for g in games if g.status is GameStatus.FINAL]
        cuts = [finals[idx] for idx in (60, 100, 140, 180, 220)]

        clean_db = tmp_path / f"clean_{lid.value}.db"
        repo_clean = StatsHistoryRepository(clean_db)
        _seed_league(repo_clean, lid)
        builder_clean = FeatureBuilder(repository=repo_clean, league_config=cfg)

        for idx, target_game in enumerate(cuts):
            target = TargetGame.from_game_record(target_game)
            as_of = target_game.tipoff_utc
            base_json = builder_clean.build_matchup_features(
                target=target, as_of_utc=as_of
            ).features_json()

            dirty_db = tmp_path / f"dirty_{lid.value}_{idx}.db"
            shutil.copy2(clean_db, dirty_db)
            repo_dirty = StatsHistoryRepository(dirty_db)
            builder_dirty = FeatureBuilder(repository=repo_dirty, league_config=cfg)

            # E07: FINAL game inside (as_of - 4h, as_of) must be ignored.
            in_buffer_game, in_buffer_boxes = _make_game_pair(
                league_id=lid,
                game_id=f"buf-{lid.value}-{idx}",
                tipoff_utc=as_of - timedelta(hours=2),
                home_id=target.home_team_id,
                away_id=target.away_team_id,
            )
            # E08: Future FINAL and SCHEDULED games must be ignored.
            future_final, future_boxes = _make_game_pair(
                league_id=lid,
                game_id=f"fut-{lid.value}-{idx}",
                tipoff_utc=as_of + timedelta(hours=5),
                home_id=target.home_team_id,
                away_id=target.away_team_id,
            )
            future_sched = GameRecord(
                league_id=lid,
                game_id=f"fsched-{lid.value}-{idx}",
                season=SEASON,
                tipoff_utc=as_of + timedelta(days=2),
                status=GameStatus.SCHEDULED,
                home_team_id=target.home_team_id,
                home_team_name="H",
                away_team_id=target.away_team_id,
                away_team_name="A",
                is_neutral_site=False,
                home_score=None,
                away_score=None,
                overtime_periods=0,
                updated_at_utc=as_of,
            )
            repo_dirty.upsert_game_box_scores(
                league_id=lid, game=in_buffer_game, box_scores=in_buffer_boxes
            )
            repo_dirty.upsert_game_box_scores(
                league_id=lid, game=future_final, box_scores=future_boxes
            )
            repo_dirty.upsert_games(league_id=lid, games=[future_sched])

            dirty_json = builder_dirty.build_matchup_features(
                target=target, as_of_utc=as_of
            ).features_json()
            assert dirty_json == base_json


def test_t04_incomplete_projection_triggers_missing_critical_data(
    seeded_db_path: Path,
    league_configs: dict[LeagueId, LeagueConfig],
) -> None:
    cfg = league_configs[LeagueId.NBA]
    repo = StatsHistoryRepository(seeded_db_path)
    samples = _collect_eligible_samples(repo, cfg, limit=40)
    fit_as_of = samples[-1].features.tipoff_utc + timedelta(hours=5)
    model = fit_projection_model(
        league_config=cfg, season=SEASON, samples=samples, fit_as_of_utc=fit_as_of
    )

    future_tip = fit_as_of + timedelta(days=1)
    target = TargetGame(
        league_id=LeagueId.NBA,
        game_id="new-teams-g1",
        season=SEASON,
        tipoff_utc=future_tip,
        home_team_id="NEW_HOME",
        away_team_id="NEW_AWAY",
        is_neutral_site=False,
    )
    incomplete_feat = FeatureBuilder(
        repository=repo, league_config=cfg
    ).build_matchup_features(target=target, as_of_utc=future_tip)
    assert incomplete_feat.critical_data_complete is False
    assert MissingReason.HOME_INSUFFICIENT_GAMES in incomplete_feat.missing_reasons
    assert MissingReason.AWAY_INSUFFICIENT_GAMES in incomplete_feat.missing_reasons
    assert MissingReason.HOME_NO_PREVIOUS_GAME in incomplete_feat.missing_reasons
    assert MissingReason.AWAY_NO_PREVIOUS_GAME in incomplete_feat.missing_reasons

    result = project(model=model, features=incomplete_feat, league_config=cfg)
    assert result.critical_data_complete is False
    assert result.spread is None
    assert result.total is None

    # E22: cannot convert incomplete ProjectionResult to LineProbabilityInput.
    with pytest.raises(IncompleteProjectionError):
        result.to_line_probability_input(
            market=MarketType.SPREAD, selection=Selection.HOME, line=-3.5
        )

    # Connect to Spec 01 stake_decision circuit breaker.
    complete_ref_feat = samples[-1].features.model_copy(
        update={
            "game_id": "ref-eval",
            "tipoff_utc": future_tip,
            "as_of_utc": future_tip,
            "data_cutoff_utc": future_tip - GAME_COMPLETION_BUFFER,
        }
    )
    complete_proj = project(model=model, features=complete_ref_feat, league_config=cfg)
    probs = line_probabilities(
        complete_proj.to_line_probability_input(
            market=MarketType.SPREAD, selection=Selection.HOME, line=-3.5
        )
    )
    decision = stake_decision(
        StakeInput(
            probabilities=probs,
            decimal_odds=2.10,
            guards=RiskGuards(
                min_ev_pct=cfg.min_ev_pct,
                max_sigma_league=cfg.max_sigma_spread,
                critical_data_complete=result.critical_data_complete,
                current_drawdown_fraction=0.0,
                max_drawdown_fraction=cfg.max_drawdown_fraction,
                daily_exposure_used_fraction=0.0,
            ),
            limits=cfg.stake_limits,
        )
    )
    assert CircuitBreaker.MISSING_CRITICAL_DATA in decision.breakers
    assert decision.stake_fraction == 0.0


def test_t05_walk_forward_multi_league_beats_baseline(
    seeded_db_path: Path,
    league_configs: dict[LeagueId, LeagueConfig],
) -> None:
    repo = StatsHistoryRepository(seeded_db_path)
    for lid in (LeagueId.NBA, LeagueId.EUROLEAGUE, LeagueId.NCAAB):
        cfg = league_configs[lid]
        report = run_walk_forward(
            repository=repo,
            league_config=cfg,
            season=SEASON,
            evaluation_as_of_utc=T_EVAL,
            config=WalkForwardConfig(min_train_games=80, test_block_games=20),
        )
        assert len(report.folds) >= 4
        assert report.spread.n_scored >= 100
        assert report.total.n_scored >= 100
        assert report.spread.beats_baseline is True, (lid, report.spread)
        assert report.total.beats_baseline is True, (lid, report.total)
        assert report.beats_baseline is True
        for fold in report.folds:
            assert fold.fit_as_of_utc <= fold.test_start_utc <= fold.test_end_utc


def test_t06_d2_coherence_and_neutral_spread_antisymmetry(
    seeded_db_path: Path,
    league_configs: dict[LeagueId, LeagueConfig],
) -> None:
    cfg = league_configs[LeagueId.NBA]
    repo = StatsHistoryRepository(seeded_db_path)
    samples = _collect_eligible_samples(repo, cfg, limit=60)
    fit_as_of = samples[-1].features.tipoff_utc + timedelta(hours=5)
    model = fit_projection_model(
        league_config=cfg, season=SEASON, samples=samples, fit_as_of_utc=fit_as_of
    )

    future_tip = fit_as_of + timedelta(days=2)
    base_feat = samples[-1].features
    feat_ab = base_feat.model_copy(
        update={
            "game_id": "sym-ab",
            "tipoff_utc": future_tip,
            "as_of_utc": future_tip,
            "data_cutoff_utc": future_tip - GAME_COMPLETION_BUFFER,
            "is_neutral_site": True,
        }
    )
    proj_ab = project(model=model, features=feat_ab, league_config=cfg)
    assert proj_ab.spread is not None and proj_ab.total is not None
    assert cfg.df is not None

    spread_in = proj_ab.to_line_probability_input(
        market=MarketType.SPREAD, selection=Selection.HOME, line=-4.5
    )
    probs = line_probabilities(spread_in)
    assert abs(
        (probs.p_win + probs.p_half_win + probs.p_push + probs.p_half_loss + probs.p_loss) - 1.0
    ) < 1e-9
    expected_win = float(
        student_t.sf(4.5, df=cfg.df, loc=proj_ab.spread.mu, scale=proj_ab.spread.sigma)
    )
    assert abs(probs.p_win - expected_win) < 1e-9

    total_in = proj_ab.to_line_probability_input(
        market=MarketType.TOTAL, selection=Selection.OVER, line=220.5
    )
    total_probs = line_probabilities(total_in)
    expected_over = float(
        student_t.sf(220.5, df=cfg.df, loc=proj_ab.total.mu, scale=proj_ab.total.sigma)
    )
    assert abs(total_probs.p_win - expected_over) < 1e-9

    # Exact antisymmetry on neutral court when swapping home and away teams.
    feat_ba = feat_ab.model_copy(
        update={"game_id": "sym-ba", "home": feat_ab.away, "away": feat_ab.home}
    )
    proj_ba = project(model=model, features=feat_ba, league_config=cfg)
    assert proj_ba.spread is not None
    assert abs(proj_ab.spread.mu + proj_ba.spread.mu) < 1e-12


def test_t07_fixture_sha256_reproducibility_and_properties(tmp_path: Path) -> None:
    regen_dir = tmp_path / "regen"
    generate_all_leagues(regen_dir)

    tot_bounds = {
        LeagueId.NBA: (200.0, 250.0),
        LeagueId.EUROLEAGUE: (140.0, 185.0),
        LeagueId.NCAAB: (120.0, 165.0),
    }
    for lid, (lo, hi) in tot_bounds.items():
        for filename in ("games.json", "box_scores.json"):
            assert _sha256_file(regen_dir / lid.value / filename) == _sha256_file(
                FIXTURES_DIR / lid.value / filename
            )

        games, boxes = _load_fixture_games_and_boxes(lid)
        finals = [g for g in games if g.status is GameStatus.FINAL]
        scheds = [g for g in games if g.status is GameStatus.SCHEDULED]
        assert len(finals) >= 240
        assert len(scheds) >= 3
        assert len(boxes) == len(finals)

        teams = {g.home_team_id for g in finals} | {g.away_team_id for g in finals}
        assert len(teams) >= 8
        ot_pct = 100.0 * sum(1 for g in finals if g.overtime_periods >= 1) / len(finals)
        assert ot_pct >= 3.0
        mean_tot = sum((g.home_score or 0) + (g.away_score or 0) for g in finals) / len(finals)
        assert lo <= mean_tot <= hi

        if lid is LeagueId.NBA:
            hist: dict[str, list[datetime]] = {t: [] for t in teams}
            b2b = 0
            t34 = 0
            for g in sorted(finals, key=lambda item: (item.tipoff_utc, item.game_id)):
                for team_id in (g.home_team_id, g.away_team_id):
                    prev = hist[team_id]
                    if prev and (g.tipoff_utc - prev[-1]).total_seconds() / 3600.0 < 30.0:
                        b2b += 1
                    if (
                        sum(
                            1
                            for pt in prev
                            if 0.0 < (g.tipoff_utc - pt).total_seconds() <= 78.0 * 3600.0
                        )
                        >= 2
                    ):
                        t34 += 1
                    prev.append(g.tipoff_utc)
            assert 100.0 * b2b / (2 * len(finals)) >= 5.0
            assert 100.0 * t34 / (2 * len(finals)) >= 1.0
        if lid is LeagueId.NCAAB:
            neutral_pct = 100.0 * sum(1 for g in finals if g.is_neutral_site) / len(finals)
            assert neutral_pct >= 5.0


def test_t08_static_hygiene_backend_modeling() -> None:
    forbidden_roots = {
        "sklearn",
        "random",
        "httpx",
        "socket",
        "urllib",
        "requests",
        "dotenv",
        "pandas",
        "statsmodels",
        "frontend",
    }
    forbidden_module_substrings = (
        "numpy.random",
        "backend.adapters.http_client",
        "backend.adapters.env_settings",
        "stats_api_basketball",
        "stats_nba_api",
        "stats_mock",
    )
    forbidden_tokens = (
        "KFold",
        "StratifiedKFold",
        "GroupKFold",
        "ShuffleSplit",
        "train_test_split",
        "cross_val_score",
        "cross_validate",
        "accuracy_score",
        "shuffle",
        "permutation",
        "datetime.now",
        "utcnow",
        "time.time",
        "os.environ",
        "TODO",
        "FIXME",
        "NotImplementedError",
        "except:",
        "dotenv",
    )

    py_files = sorted(MODELING_DIR.rglob("*.py"))
    assert len(py_files) == 9
    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_roots
                    for bad in forbidden_module_substrings:
                        assert bad not in alias.name
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                assert node.module.split(".")[0] not in forbidden_roots
                for bad in forbidden_module_substrings:
                    assert bad not in node.module
                for alias in node.names:
                    assert alias.name not in {
                        "http_client",
                        "env_settings",
                        "stats_api_basketball",
                        "stats_nba_api",
                        "stats_mock",
                    }
        for token in forbidden_tokens:
            assert token not in source, f"{py_file}: forbidden token {token!r}"
        for lineno, line in enumerate(source.splitlines(), start=1):
            assert re.fullmatch(r"\s*pass\s*", line) is None, (
                f"{py_file}:{lineno}: standalone pass statement is forbidden"
            )


def test_t09_model_isolation_across_leagues(
    seeded_db_path: Path,
    league_configs: dict[LeagueId, LeagueConfig],
) -> None:
    repo = StatsHistoryRepository(seeded_db_path)
    models: dict[LeagueId, FittedProjectionModel] = {}
    sample_feats: dict[LeagueId, MatchupFeatures] = {}
    for lid in (LeagueId.NBA, LeagueId.EUROLEAGUE, LeagueId.NCAAB):
        cfg = league_configs[lid]
        samples = _collect_eligible_samples(repo, cfg, limit=60)
        fit_as_of = samples[-1].features.tipoff_utc + timedelta(hours=5)
        models[lid] = fit_projection_model(
            league_config=cfg, season=SEASON, samples=samples, fit_as_of_utc=fit_as_of
        )
        sample_feats[lid] = samples[-1].features.model_copy(
            update={
                "tipoff_utc": fit_as_of + timedelta(days=1),
                "as_of_utc": fit_as_of + timedelta(days=1),
                "data_cutoff_utc": fit_as_of + timedelta(days=1) - GAME_COMPLETION_BUFFER,
            }
        )

    assert len({m.model_version for m in models.values()}) == 3
    sigmas = {
        lid: project(
            model=models[lid], features=sample_feats[lid], league_config=league_configs[lid]
        ).spread.sigma  # type: ignore[union-attr]
        for lid in models
    }
    assert len(set(sigmas.values())) == 3

    with pytest.raises(LeagueIsolationError):
        project(
            model=models[LeagueId.NBA],
            features=sample_feats[LeagueId.EUROLEAGUE],
            league_config=league_configs[LeagueId.NBA],
        )


def test_t10_walk_forward_determinism(
    seeded_db_path: Path,
    league_configs: dict[LeagueId, LeagueConfig],
) -> None:
    repo = StatsHistoryRepository(seeded_db_path)
    cfg = league_configs[LeagueId.EUROLEAGUE]
    wf_cfg = WalkForwardConfig(min_train_games=80, test_block_games=20)
    r1 = run_walk_forward(
        repository=repo,
        league_config=cfg,
        season=SEASON,
        evaluation_as_of_utc=T_EVAL,
        config=wf_cfg,
    )
    r2 = run_walk_forward(
        repository=repo,
        league_config=cfg,
        season=SEASON,
        evaluation_as_of_utc=T_EVAL,
        config=wf_cfg,
    )
    assert r1.model_dump_json() == r2.model_dump_json()


def test_edge_cases_e01_to_e06_e09_e20_temporal_completeness_and_calendar(
    tmp_path: Path,
    league_configs: dict[LeagueId, LeagueConfig],
) -> None:
    cfg_nba = league_configs[LeagueId.NBA]
    cfg_el = league_configs[LeagueId.EUROLEAGUE]
    repo = StatsHistoryRepository(tmp_path / "edges.db")
    builder_nba = FeatureBuilder(repository=repo, league_config=cfg_nba)

    tip = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    target_nba = TargetGame(
        league_id=LeagueId.NBA,
        game_id="e-nba",
        season=SEASON,
        tipoff_utc=tip,
        home_team_id="SHARED_1",
        away_team_id="SHARED_2",
        is_neutral_site=False,
    )

    # E01 naive, E02 non-UTC
    for bad_dt in (
        datetime(2026, 12, 1, 0, 0),
        datetime(2026, 11, 30, 19, 0, tzinfo=timezone(timedelta(hours=-5))),
    ):
        with pytest.raises(InvalidAsOfUtcError):
            builder_nba.build_matchup_features(target=target_nba, as_of_utc=bad_dt)
        with pytest.raises(InvalidAsOfUtcError):
            run_walk_forward(
                repository=repo,
                league_config=cfg_nba,
                season=SEASON,
                evaluation_as_of_utc=bad_dt,
            )

    # E03 as_of_utc > target.tipoff_utc
    with pytest.raises(DataLeakageError):
        builder_nba.build_matchup_features(
            target=target_nba, as_of_utc=tip + timedelta(seconds=1)
        )

    # E04 league mismatch
    with pytest.raises(LeagueIsolationError):
        builder_nba.build_matchup_features(
            target=target_nba.model_copy(update={"league_id": LeagueId.EUROLEAGUE}),
            as_of_utc=tip,
        )

    # Seed 7 NBA games (min_games_played=8 -> incomplete, E05) and 3 filler games for league_ref >= 20.
    base = tip - timedelta(days=20)
    for i in range(7):
        g, b = _make_game_pair(
            league_id=LeagueId.NBA,
            game_id=f"s-{i}",
            tipoff_utc=base + timedelta(days=i),
            home_id="SHARED_1",
            away_id="SHARED_2",
        )
        repo.upsert_game_box_scores(league_id=LeagueId.NBA, game=g, box_scores=b)
    for i in range(3):
        g, b = _make_game_pair(
            league_id=LeagueId.NBA,
            game_id=f"f-{i}",
            tipoff_utc=base + timedelta(days=i),
            home_id="OTH_1",
            away_id="OTH_2",
        )
        repo.upsert_game_box_scores(league_id=LeagueId.NBA, game=g, box_scores=b)

    f_inc = builder_nba.build_matchup_features(target=target_nba, as_of_utc=tip)
    assert f_inc.critical_data_complete is False
    assert f_inc.missing_reasons == (
        MissingReason.HOME_INSUFFICIENT_GAMES,
        MissingReason.AWAY_INSUFFICIENT_GAMES,
    )

    # E06 exact min_games_played boundary (8th game at exact 30.0h rest for E20)
    g8, b8 = _make_game_pair(
        league_id=LeagueId.NBA,
        game_id="s-7",
        tipoff_utc=tip - timedelta(hours=30),
        home_id="SHARED_1",
        away_id="SHARED_2",
    )
    repo.upsert_game_box_scores(league_id=LeagueId.NBA, game=g8, box_scores=b8)
    f_exact = builder_nba.build_matchup_features(target=target_nba, as_of_utc=tip)
    assert f_exact.critical_data_complete is True
    assert f_exact.home.short is not None and f_exact.home.short.games_used == 5
    assert f_exact.home.long is not None and f_exact.home.long.games_used == 8
    assert f_exact.home.long_window_full is False
    assert f_exact.home.is_back_to_back is False

    # E09 same team IDs in Euroleague must not affect NBA features.
    json_before = f_exact.features_json()
    for i in range(4):
        ge, be = _make_game_pair(
            league_id=LeagueId.EUROLEAGUE,
            game_id=f"el-{i}",
            tipoff_utc=base + timedelta(days=i),
            home_id="SHARED_1",
            away_id="SHARED_2",
        )
        repo.upsert_game_box_scores(league_id=LeagueId.EUROLEAGUE, game=ge, box_scores=be)
    assert builder_nba.build_matchup_features(target=target_nba, as_of_utc=tip).features_json() == json_before
    # Sanity check Euroleague config was valid & separate.
    assert cfg_el.league_id is LeagueId.EUROLEAGUE

    # E20 calendar boundaries: 29.99h B2B True; 78h vs 78h+1s for 3-in-4.
    repo_cal = StatsHistoryRepository(tmp_path / "cal.db")
    b_cal = FeatureBuilder(repository=repo_cal, league_config=cfg_nba)
    g_a, ba = _make_game_pair(
        league_id=LeagueId.NBA,
        game_id="cal-a",
        tipoff_utc=tip - timedelta(hours=78),
        home_id="CAL_H",
        away_id="CAL_A",
    )
    g_b, bb = _make_game_pair(
        league_id=LeagueId.NBA,
        game_id="cal-b",
        tipoff_utc=tip - timedelta(hours=29, minutes=59, seconds=24),
        home_id="CAL_H",
        away_id="CAL_A",
    )
    repo_cal.upsert_game_box_scores(league_id=LeagueId.NBA, game=g_a, box_scores=ba)
    repo_cal.upsert_game_box_scores(league_id=LeagueId.NBA, game=g_b, box_scores=bb)
    t_cal = TargetGame(
        league_id=LeagueId.NBA,
        game_id="cal-target",
        season=SEASON,
        tipoff_utc=tip,
        home_team_id="CAL_H",
        away_team_id="CAL_A",
    )
    f_cal = b_cal.build_matchup_features(target=t_cal, as_of_utc=tip)
    assert f_cal.home.is_back_to_back is True
    assert f_cal.home.is_three_in_four is True
    assert MissingReason.LEAGUE_REFERENCE_UNAVAILABLE in f_cal.missing_reasons

    # Shift target by +1 second so the older game is at 78h + 1s -> 3-in-4 becomes False.
    t_cal_later = t_cal.model_copy(update={"tipoff_utc": tip + timedelta(seconds=1)})
    f_cal_later = b_cal.build_matchup_features(
        target=t_cal_later, as_of_utc=tip + timedelta(seconds=1)
    )
    assert f_cal_later.home.is_three_in_four is False


def test_edge_cases_e10_to_e15_e18_e19_fit_and_project(
    seeded_db_path: Path,
    league_configs: dict[LeagueId, LeagueConfig],
) -> None:
    cfg_nba = league_configs[LeagueId.NBA]
    cfg_el = league_configs[LeagueId.EUROLEAGUE]
    repo = StatsHistoryRepository(seeded_db_path)
    samples = _collect_eligible_samples(repo, cfg_nba, limit=40)
    fit_as_of = samples[-1].features.tipoff_utc + timedelta(hours=5)

    # E10 cross-league sample in fit_projection_model & fit_baseline_model
    bad_league_sample = TrainingSample(
        features=_make_synthetic_features(LeagueId.EUROLEAGUE),
        y_spread=5,
        y_total=160,
    )
    with pytest.raises(LeagueIsolationError):
        fit_projection_model(
            league_config=cfg_nba,
            season=SEASON,
            samples=[*samples[:-1], bad_league_sample],
            fit_as_of_utc=fit_as_of,
        )
    with pytest.raises(LeagueIsolationError):
        fit_baseline_model(
            league_config=cfg_nba,
            samples=[*samples[:-1], bad_league_sample],
            fit_as_of_utc=fit_as_of,
        )

    # E11 training sample not completed by fit_as_of_utc
    with pytest.raises(DataLeakageError):
        fit_projection_model(
            league_config=cfg_nba,
            season=SEASON,
            samples=samples,
            fit_as_of_utc=samples[-1].features.tipoff_utc + timedelta(hours=3),
        )
    with pytest.raises(DataLeakageError):
        fit_baseline_model(
            league_config=cfg_nba,
            samples=samples,
            fit_as_of_utc=samples[-1].features.tipoff_utc + timedelta(hours=3),
        )

    # E13 degenerate residuals
    flat_samples = [
        TrainingSample(
            features=_make_synthetic_features(
                LeagueId.NBA,
                game_id=f"flat-{i}",
                tipoff_utc=datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
                + timedelta(days=i),
            ),
            y_spread=5,
            y_total=220,
        )
        for i in range(35)
    ]
    flat_fit_as_of = flat_samples[-1].features.tipoff_utc + timedelta(hours=5)
    with pytest.raises(DegenerateSigmaError):
        fit_projection_model(
            league_config=cfg_nba,
            season=SEASON,
            samples=flat_samples,
            fit_as_of_utc=flat_fit_as_of,
        )
    with pytest.raises(DegenerateSigmaError):
        fit_baseline_model(
            league_config=cfg_nba,
            samples=flat_samples,
            fit_as_of_utc=flat_fit_as_of,
        )

    model = fit_projection_model(
        league_config=cfg_nba, season=SEASON, samples=samples, fit_as_of_utc=fit_as_of
    )
    future_feat = samples[-1].features.model_copy(
        update={
            "tipoff_utc": fit_as_of + timedelta(days=1),
            "as_of_utc": fit_as_of + timedelta(days=1),
            "data_cutoff_utc": fit_as_of + timedelta(days=1) - GAME_COMPLETION_BUFFER,
        }
    )

    # E12 model fit after target tipoff
    with pytest.raises(DataLeakageError):
        project(model=model, features=samples[-1].features, league_config=cfg_nba)

    # E18 config mismatch (df and distribution)
    with pytest.raises(ModelConfigMismatchError):
        project(
            model=model,
            features=future_feat,
            league_config=cfg_nba.model_copy(update={"df": 7.0}),
        )
    with pytest.raises(ModelConfigMismatchError):
        project(
            model=model,
            features=future_feat,
            league_config=cfg_nba.model_copy(
                update={"distribution": DistributionFamily.NORMAL, "df": None}
            ),
        )

    # E14 sigma out of [1.0, 50.0] raises DegenerateSigmaError (no silent clipping).
    for bad_theta0 in (-1.0, 5.0):
        bad_spread = model.spread.model_copy(update={"sigma_theta": (bad_theta0, 0.0, 0.0)})
        bad_model = model.model_copy(update={"spread": bad_spread})
        with pytest.raises(DegenerateSigmaError):
            project(model=bad_model, features=future_feat, league_config=cfg_nba)

    # E15 sigma above league max sets sigma_above_max=True without exception.
    high_spread = model.spread.model_copy(update={"sigma_theta": (3.2, 0.0, 0.0)})
    high_model = model.model_copy(update={"spread": high_spread})
    high_proj = project(model=high_model, features=future_feat, league_config=cfg_nba)
    assert high_proj.spread is not None and high_proj.spread.sigma_above_max is True

    # E19 insufficient eligible games for walk-forward
    with pytest.raises(WalkForwardInsufficientDataError):
        run_walk_forward(
            repository=repo,
            league_config=cfg_el,
            season=SEASON,
            evaluation_as_of_utc=T_EVAL,
            config=WalkForwardConfig(min_train_games=500, test_block_games=20),
        )


def test_edge_case_e16_contract_validation_and_e21_metrics() -> None:
    # E16 invalid Pydantic values
    for bad_sigma in (0.0, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            MarketProjection(
                market=MarketType.SPREAD,
                distribution=DistributionFamily.NORMAL,
                df=None,
                mu=2.0,
                sigma=bad_sigma,
                max_sigma=14.5,
                sigma_above_max=False,
            )
    with pytest.raises(ValidationError):
        WindowStats(
            window_games=5,
            games_used=5,
            half_life_games=2.5,
            efg_pct=1.2,
            tov_pct=0.1,
            orb_pct=0.2,
            drb_pct=0.8,
            ftr=0.2,
            opp_efg_pct=0.5,
            opp_tov_pct=0.1,
            opp_ftr=0.2,
            three_par=0.4,
            pace=98.0,
            ortg=110.0,
            drtg=110.0,
        )
    with pytest.raises(ValidationError):
        ModelHyperparams(ridge_alpha=-1.0)
    with pytest.raises(ValidationError):
        WalkForwardConfig(test_block_games=4)

    # Additional contract validator branches
    with pytest.raises(ValidationError):
        TargetGame(
            league_id=LeagueId.NBA,
            game_id="dup",
            season=SEASON,
            tipoff_utc=datetime(2026, 12, 1, tzinfo=timezone.utc),
            home_team_id="A",
            away_team_id="A",
        )
    with pytest.raises(ValidationError):
        _make_window(5, games_used=6)
    with pytest.raises(ValidationError):
        WindowStats(
            window_games=5,
            games_used=5,
            half_life_games=3.0,
            efg_pct=0.5,
            tov_pct=0.1,
            orb_pct=0.2,
            drb_pct=0.8,
            ftr=0.2,
            opp_efg_pct=0.5,
            opp_tov_pct=0.1,
            opp_ftr=0.2,
            three_par=0.4,
            pace=98.0,
            ortg=110.0,
            drtg=110.0,
        )
    with pytest.raises(ValidationError):
        TeamFeatureSnapshot(
            league_id=LeagueId.NBA,
            team_id="T",
            games_available=0,
            critical_data_complete=True,
            short=None,
            long=None,
            long_window_full=False,
            rest_hours=None,
            is_back_to_back=False,
            is_three_in_four=False,
        )
    with pytest.raises(ValidationError):
        TeamFeatureSnapshot(
            league_id=LeagueId.NBA,
            team_id="T",
            games_available=0,
            critical_data_complete=False,
            short=None,
            long=None,
            long_window_full=True,
            rest_hours=None,
            is_back_to_back=False,
            is_three_in_four=False,
        )
    with pytest.raises(ValidationError):
        TeamFeatureSnapshot(
            league_id=LeagueId.NBA,
            team_id="T",
            games_available=10,
            critical_data_complete=True,
            short=_make_window(5),
            long=_make_window(15, 10),
            long_window_full=True,
            rest_hours=48.0,
            is_back_to_back=False,
            is_three_in_four=False,
        )
    with pytest.raises(ValidationError):
        TeamFeatureSnapshot(
            league_id=LeagueId.NBA,
            team_id="T",
            games_available=0,
            critical_data_complete=False,
            short=None,
            long=None,
            long_window_full=False,
            rest_hours=None,
            is_back_to_back=True,
            is_three_in_four=False,
        )

    feat_ok = _make_synthetic_features(LeagueId.NBA)
    with pytest.raises(ValidationError):
        TrainingSample(features=feat_ok, y_spread=0, y_total=220)
    with pytest.raises(ValidationError):
        FittedMarketModel(
            market=MarketType.SPREAD,
            feature_names=("a",),
            coefficients=(1.0, 2.0),
            feature_center=(0.0,),
            feature_scale=(1.0,),
            sigma_theta=(2.0, 0.0, 0.0),
            z3_center=0.4,
            z3_scale=0.1,
            zp_center=98.0,
            zp_scale=3.0,
        )
    with pytest.raises(ValidationError):
        FittedMarketModel(
            market=MarketType.SPREAD,
            feature_names=("a",),
            coefficients=(1.0,),
            feature_center=(0.0,),
            feature_scale=(0.0,),
            sigma_theta=(2.0, 0.0, 0.0),
            z3_center=0.4,
            z3_scale=0.1,
            zp_center=98.0,
            zp_scale=3.0,
        )
    with pytest.raises(ValidationError):
        MarketProjection(
            market=MarketType.SPREAD,
            distribution=DistributionFamily.NORMAL,
            df=None,
            mu=65.0,
            sigma=10.0,
            max_sigma=14.5,
            sigma_above_max=False,
        )
    with pytest.raises(ValidationError):
        MarketProjection(
            market=MarketType.TOTAL,
            distribution=DistributionFamily.NORMAL,
            df=None,
            mu=40.0,
            sigma=10.0,
            max_sigma=19.0,
            sigma_above_max=False,
        )
    with pytest.raises(ValidationError):
        MarketProjection(
            market=MarketType.SPREAD,
            distribution=DistributionFamily.NORMAL,
            df=None,
            mu=2.0,
            sigma=16.0,
            max_sigma=14.5,
            sigma_above_max=False,
        )
    with pytest.raises(ValidationError):
        MarketBacktestSummary(
            market=MarketType.SPREAD,
            n_scored=10,
            model_mean_nll=3.0,
            model_mean_crps=2.0,
            baseline_mean_nll=3.1,
            baseline_mean_crps=2.1,
            nll_improvement=0.5,
            crps_improvement=0.1,
            beats_baseline=True,
        )
    with pytest.raises(ValidationError):
        MarketBacktestSummary(
            market=MarketType.SPREAD,
            n_scored=10,
            model_mean_nll=3.0,
            model_mean_crps=2.0,
            baseline_mean_nll=3.1,
            baseline_mean_crps=2.1,
            nll_improvement=0.1,
            crps_improvement=0.1,
            beats_baseline=False,
        )
    tip = datetime(2026, 12, 1, tzinfo=timezone.utc)
    mfm_s = MarketFoldMetrics(
        market=MarketType.SPREAD,
        n_scored=10,
        model_mean_nll=3.0,
        model_mean_crps=2.0,
        baseline_mean_nll=3.1,
        baseline_mean_crps=2.1,
    )
    mfm_t = MarketFoldMetrics(
        market=MarketType.TOTAL,
        n_scored=10,
        model_mean_nll=3.0,
        model_mean_crps=2.0,
        baseline_mean_nll=3.1,
        baseline_mean_crps=2.1,
    )
    ver = "nba-ridge-logsigma-v1-0123456789ab"
    with pytest.raises(ValidationError):
        FoldMetrics(
            fold_index=0,
            fit_as_of_utc=tip,
            test_start_utc=tip - timedelta(hours=1),
            test_end_utc=tip,
            n_train=30,
            model_version=ver,
            spread=mfm_s,
            total=mfm_t,
        )
    fold_ok = FoldMetrics(
        fold_index=0,
        fit_as_of_utc=tip,
        test_start_utc=tip,
        test_end_utc=tip,
        n_train=30,
        model_version=ver,
        spread=mfm_s,
        total=mfm_t,
    )
    with pytest.raises(ValidationError):
        WalkForwardReport(
            league_id=LeagueId.NBA,
            season=SEASON,
            evaluation_as_of_utc=tip,
            config=WalkForwardConfig(),
            hyperparams=ModelHyperparams(),
            n_games_universe=100,
            n_eligible=50,
            n_skipped_incomplete=40,
            folds=(fold_ok,),
            spread=MarketBacktestSummary(
                market=MarketType.SPREAD,
                n_scored=10,
                model_mean_nll=3.0,
                model_mean_crps=2.0,
                baseline_mean_nll=3.1,
                baseline_mean_crps=2.1,
                nll_improvement=0.1,
                crps_improvement=0.1,
                beats_baseline=True,
            ),
            total=MarketBacktestSummary(
                market=MarketType.TOTAL,
                n_scored=10,
                model_mean_nll=3.0,
                model_mean_crps=2.0,
                baseline_mean_nll=3.1,
                baseline_mean_crps=2.1,
                nll_improvement=0.1,
                crps_improvement=0.1,
                beats_baseline=True,
            ),
            beats_baseline=False,
        )

    # E21 invalid metric inputs
    for kwargs in (
        {"y": 1.0, "mu": 0.0, "sigma": 0.0, "distribution": DistributionFamily.NORMAL, "df": None},
        {"y": float("nan"), "mu": 0.0, "sigma": 1.0, "distribution": DistributionFamily.NORMAL, "df": None},
        {"y": True, "mu": 0.0, "sigma": 1.0, "distribution": DistributionFamily.NORMAL, "df": None},
        {"y": 1.0, "mu": 0.0, "sigma": 1.0, "distribution": DistributionFamily.NORMAL, "df": 8.0},
        {"y": 1.0, "mu": 0.0, "sigma": 1.0, "distribution": DistributionFamily.STUDENT_T, "df": None},
        {"y": 1.0, "mu": 0.0, "sigma": 1.0, "distribution": DistributionFamily.STUDENT_T, "df": 2.0},
    ):
        with pytest.raises(ModelingError):
            nll(**kwargs)  # type: ignore[arg-type]
        with pytest.raises(ModelingError):
            crps(**kwargs)  # type: ignore[arg-type]


def test_edge_case_e17_and_defensive_feature_branches(
    league_configs: dict[LeagueId, LeagueConfig],
) -> None:
    cfg = league_configs[LeagueId.NBA]
    tip = datetime(2026, 11, 10, 0, 0, tzinfo=timezone.utc)
    features_mod = importlib.import_module("backend.modeling.features")

    # Zero rebound denominator (orb + opp.drb == 0)
    hb_zero_orb = _make_box(
        league_id=LeagueId.NBA,
        game_id="z-orb",
        tipoff_utc=tip,
        team_id="H",
        opp_id="A",
        is_home=True,
        orb=0,
        drb=10,
    )
    ab_zero_drb = _make_box(
        league_id=LeagueId.NBA,
        game_id="z-orb",
        tipoff_utc=tip,
        team_id="A",
        opp_id="H",
        is_home=False,
        orb=5,
        drb=0,
    )
    with pytest.raises(FeatureComputationError):
        features_mod._compute_team_game_metrics(
            team=hb_zero_orb, opp=ab_zero_drb, overtime_periods=0, regulation_minutes=48
        )

    # Non-positive possessions
    hb_neg = _make_box(
        league_id=LeagueId.NBA,
        game_id="z-poss",
        tipoff_utc=tip,
        team_id="H",
        opp_id="A",
        is_home=True,
        fgm=1,
        fga=1,
        fg3m=0,
        fg3a=0,
        ftm=0,
        fta=0,
        orb=10,
        drb=10,
        turnovers=0,
    )
    ab_neg = _make_box(
        league_id=LeagueId.NBA,
        game_id="z-poss",
        tipoff_utc=tip,
        team_id="A",
        opp_id="H",
        is_home=False,
        fgm=1,
        fga=1,
        fg3m=0,
        fg3a=0,
        ftm=0,
        fta=0,
        orb=10,
        drb=10,
        turnovers=0,
    )
    with pytest.raises(FeatureComputationError):
        features_mod._compute_team_game_metrics(
            team=hb_neg, opp=ab_neg, overtime_periods=0, regulation_minutes=48
        )

    # Orphan box score, missing opponent row, cross-league row, future row, non-FINAL row
    g, pair = _make_game_pair(
        league_id=LeagueId.NBA,
        game_id="p-1",
        tipoff_utc=tip,
        home_id="H",
        away_id="A",
    )
    cutoff = tip + timedelta(hours=1)
    with pytest.raises(FeatureComputationError):
        features_mod._pair_and_compute_metrics(
            games=(),
            box_scores=(pair[0],),
            league_config=cfg,
            data_cutoff_utc=cutoff,
        )
    with pytest.raises(FeatureComputationError):
        features_mod._pair_and_compute_metrics(
            games=(g,),
            box_scores=(pair[0],),
            league_config=cfg,
            data_cutoff_utc=cutoff,
        )
    with pytest.raises(LeagueIsolationError):
        features_mod._pair_and_compute_metrics(
            games=(g.model_copy(update={"league_id": LeagueId.EUROLEAGUE}),),
            box_scores=pair,
            league_config=cfg,
            data_cutoff_utc=cutoff,
        )
    with pytest.raises(DataLeakageError):
        features_mod._pair_and_compute_metrics(
            games=(g,),
            box_scores=pair,
            league_config=cfg,
            data_cutoff_utc=tip,
        )
    with pytest.raises(DataLeakageError):
        features_mod._pair_and_compute_metrics(
            games=(g.model_copy(update={"status": GameStatus.IN_PROGRESS}),),
            box_scores=pair,
            league_config=cfg,
            data_cutoff_utc=cutoff,
        )
    with pytest.raises(LeagueIsolationError):
        features_mod._pair_and_compute_metrics(
            games=(g,),
            box_scores=(pair[0].model_copy(update={"league_id": LeagueId.EUROLEAGUE}), pair[1]),
            league_config=cfg,
            data_cutoff_utc=cutoff,
        )
    with pytest.raises(DataLeakageError):
        features_mod._pair_and_compute_metrics(
            games=(g,),
            box_scores=(pair[0].model_copy(update={"tipoff_utc": cutoff}), pair[1]),
            league_config=cfg,
            data_cutoff_utc=cutoff,
        )
    with pytest.raises(FeatureComputationError):
        features_mod._pair_and_compute_metrics(
            games=(g,),
            box_scores=(pair[0], pair[1].model_copy(update={"is_home": True})),
            league_config=cfg,
            data_cutoff_utc=cutoff,
        )
    with pytest.raises(FeatureComputationError):
        features_mod._pair_and_compute_metrics(
            games=(g,),
            box_scores=(pair[0].model_copy(update={"team_id": "WRONG"}), pair[1]),
            league_config=cfg,
            data_cutoff_utc=cutoff,
        )


def test_normal_distribution_and_defensive_projection_branches(
    seeded_db_path: Path,
    league_configs: dict[LeagueId, LeagueConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_norm = league_configs[LeagueId.NBA].model_copy(
        update={"distribution": DistributionFamily.NORMAL, "df": None}
    )
    repo = StatsHistoryRepository(seeded_db_path)
    samples = _collect_eligible_samples(repo, cfg_norm, limit=45)
    fit_as_of = samples[-1].features.tipoff_utc + timedelta(hours=5)

    model = fit_projection_model(
        league_config=cfg_norm, season=SEASON, samples=samples, fit_as_of_utc=fit_as_of
    )
    baseline = fit_baseline_model(
        league_config=cfg_norm, samples=samples, fit_as_of_utc=fit_as_of
    )
    assert model.df is None and baseline.df is None

    future_feat = samples[-1].features.model_copy(
        update={
            "tipoff_utc": fit_as_of + timedelta(days=1),
            "as_of_utc": fit_as_of + timedelta(days=1),
            "data_cutoff_utc": fit_as_of + timedelta(days=1) - GAME_COMPLETION_BUFFER,
        }
    )
    res = project(model=model, features=future_feat, league_config=cfg_norm)
    assert res.spread is not None and res.spread.df is None

    # Fewer than 30 samples and season mismatch
    with pytest.raises(ModelFitError):
        fit_projection_model(
            league_config=cfg_norm, season=SEASON, samples=samples[:10], fit_as_of_utc=fit_as_of
        )
    with pytest.raises(ModelFitError):
        fit_projection_model(
            league_config=cfg_norm, season="2025-2026", samples=samples, fit_as_of_utc=fit_as_of
        )

    # Singular matrix (ridge_alpha=0 with constant feature vector -> zero rows in spread/total)
    const_samples = [
        TrainingSample(
            features=_make_synthetic_features(
                LeagueId.NBA,
                game_id=f"c-{i}",
                tipoff_utc=datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
                + timedelta(days=i),
                is_neutral_site=True,
            ),
            y_spread=5 + (i % 7),
            y_total=210 + (i % 11),
        )
        for i in range(35)
    ]
    with pytest.raises(ModelFitError):
        fit_projection_model(
            league_config=cfg_norm,
            season=SEASON,
            samples=const_samples,
            fit_as_of_utc=const_samples[-1].features.tipoff_utc + timedelta(hours=5),
            hyperparams=ModelHyperparams(ridge_alpha=0.0),
        )

    # Non-converging L-BFGS-B and baseline minimize_scalar
    proj_mod = importlib.import_module("backend.modeling.projection")
    monkeypatch.setattr(
        proj_mod,
        "minimize",
        lambda *args, **kwargs: SimpleNamespace(
            success=False, x=np.array([2.0, 0.0, 0.0]), message="forced failure"
        ),
    )
    with pytest.raises(ModelFitError):
        fit_projection_model(
            league_config=cfg_norm, season=SEASON, samples=samples, fit_as_of_utc=fit_as_of
        )

    cfg_t = league_configs[LeagueId.NBA]
    monkeypatch.setattr(
        proj_mod,
        "minimize_scalar",
        lambda *args, **kwargs: SimpleNamespace(success=False, x=10.0),
    )
    with pytest.raises(ModelFitError):
        fit_baseline_model(
            league_config=cfg_t, samples=samples, fit_as_of_utc=fit_as_of
        )

    # Predicted mu out of range
    huge_spread = model.spread.model_copy(
        update={"coefficients": (100.0, 0.0, 0.0, 0.0, 0.0, 0.0)}
    )
    with pytest.raises(ModelFitError):
        project(
            model=model.model_copy(update={"spread": huge_spread}),
            features=future_feat,
            league_config=cfg_norm,
        )
    tiny_total = model.total.model_copy(
        update={"coefficients": (10.0, 0.0, 0.0, 0.0, 0.0, 0.0)}
    )
    with pytest.raises(ModelFitError):
        project(
            model=model.model_copy(update={"total": tiny_total}),
            features=future_feat,
            league_config=cfg_norm,
        )

    # TrainingSample.from_game error branches
    g_ref, _ = _make_game_pair(
        league_id=LeagueId.NBA,
        game_id="syn-1",
        tipoff_utc=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
        home_id="H",
        away_id="A",
    )
    f_ref = _make_synthetic_features(LeagueId.NBA)
    assert TrainingSample.from_game(f_ref, g_ref).y_spread == (g_ref.home_score - g_ref.away_score)  # type: ignore[operator]
    with pytest.raises(LeagueIsolationError):
        TrainingSample.from_game(
            f_ref, g_ref.model_copy(update={"league_id": LeagueId.EUROLEAGUE})
        )
    with pytest.raises(ValueError, match="game_id"):
        TrainingSample.from_game(f_ref, g_ref.model_copy(update={"game_id": "other"}))
    with pytest.raises(ValueError, match="season"):
        TrainingSample.from_game(f_ref, g_ref.model_copy(update={"season": "2025-2026"}))
    with pytest.raises(ValueError, match="tipoff_utc"):
        TrainingSample.from_game(
            f_ref, g_ref.model_copy(update={"tipoff_utc": g_ref.tipoff_utc + timedelta(hours=1)})
        )
    with pytest.raises(ValueError, match="FINAL"):
        TrainingSample.from_game(
            f_ref,
            g_ref.model_copy(
                update={"status": GameStatus.SCHEDULED, "home_score": None, "away_score": None}
            ),
        )
