"""Offline verification suite for Spec 11 — Model v2 features, contracts, and compat."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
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
from backend.core_math import DevigInput, DevigMethod, MarketType, Selection, devig
from backend.gemini import MockGeminiClient
from backend.leagues import LeagueId, load_league_config
from backend.modeling import (
    ALTITUDE_HIGH_M,
    CANONICAL_FAMILY_ORDER,
    DEFAULT_OPP_FG3_PCT_FALLBACK,
    DEFAULT_RECENCY_HALF_LIFE_GAMES,
    DEFAULT_SOS_RIDGE_ALPHA,
    GAME_COMPLETION_BUFFER,
    NBA_ARENAS,
    ROAD_TRIP_CAP,
    TRAVEL_KM_CAP,
    TZ_SHIFT_CAP,
    FeatureBuilder,
    FeatureFamily,
    FeatureVersion,
    FittedProjectionModel,
    FoldMetrics,
    LeagueIsolationError,
    MarketFoldMetrics,
    ModelConfigMismatchError,
    ModelFitError,
    ModelHyperparams,
    ProjectionResult,
    SosObservation,
    TargetGame,
    TrainingSample,
    WalkForwardConfig,
    compute_travel_context,
    feature_names_for_hyperparams,
    fit_projection_model,
    get_nba_arena,
    haversine_km,
    project,
    solve_causal_sos,
)
from backend.odds import (
    BestSideOffer,
    BookmakerMarketQuote,
    MarketConsensus,
    NormalizedOddsEvent,
    OddsSnapshotRepository,
    ReferenceSource,
)
from backend.pipeline import (
    NBA_CANONICAL_TEAMS,
    PersistedModelArtifact,
    load_persisted_model,
    persist_model_artifact,
    train_and_persist_league_model,
)
from backend.services import PaperTradingRepository, SignalOrchestrator

REPO_ROOT = Path(__file__).resolve().parent.parent
MODELING_DIR = REPO_ROOT / "backend" / "modeling"
PIPELINE_DIR = REPO_ROOT / "backend" / "pipeline"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "modeling"


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise AssertionError(f"Network socket forbidden in Spec 11 tests: {args!r}")

    monkeypatch.setattr(socket, "socket", _forbidden)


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
    fta: int = 22,
    orb: int = 10,
    drb: int = 32,
    turnovers: int = 12,
    points: int | None = None,
) -> TeamBoxScoreRecord:
    pts = (2 * (fgm - fg3m) + 3 * fg3m + ftm) if points is None else points
    return TeamBoxScoreRecord(
        league_id=league_id,
        game_id=game_id,
        tipoff_utc=tipoff_utc,
        team_id=team_id,
        opponent_team_id=opp_id,
        is_home=is_home,
        points=pts,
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
        blocks=5,
        turnovers=turnovers,
        personal_fouls=18,
    )


def _seed_game(
    repo: StatsHistoryRepository,
    *,
    league_id: LeagueId,
    game_id: str,
    tipoff_utc: datetime,
    home_id: str,
    away_id: str,
    is_neutral_site: bool = False,
    home_box: TeamBoxScoreRecord | None = None,
    away_box: TeamBoxScoreRecord | None = None,
) -> GameRecord:
    hb = (
        _make_box(
            league_id=league_id,
            game_id=game_id,
            tipoff_utc=tipoff_utc,
            team_id=home_id,
            opp_id=away_id,
            is_home=True,
        )
        if home_box is None
        else home_box
    )
    ab = (
        _make_box(
            league_id=league_id,
            game_id=game_id,
            tipoff_utc=tipoff_utc,
            team_id=away_id,
            opp_id=home_id,
            is_home=False,
            fgm=38,
            fg3m=10,
            fg3a=30,
            ftm=16,
            fta=20,
        )
        if away_box is None
        else away_box
    )
    game = GameRecord(
        league_id=league_id,
        game_id=game_id,
        season="2026-2027",
        tipoff_utc=tipoff_utc,
        status=GameStatus.FINAL,
        home_team_id=home_id,
        home_team_name=f"Team {home_id}",
        away_team_id=away_id,
        away_team_name=f"Team {away_id}",
        home_score=hb.points,
        away_score=ab.points,
        overtime_periods=0,
        is_neutral_site=is_neutral_site,
        updated_at_utc=tipoff_utc + timedelta(hours=3),
    )
    repo.upsert_game_box_scores(league_id=league_id, game=game, box_scores=(hb, ab))
    return game


def _seed_modeling_fixture_db(
    db_path: Path,
    league_id: LeagueId,
) -> tuple[str, list[GameRecord]]:
    league_dir = FIXTURES_DIR / league_id.value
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

    repo.upsert_games(league_id=league_id, games=games)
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
                league_id=league_id, game=game, box_scores=(parsed[0], parsed[1])
            )
    finals = sorted(
        (g for g in games if g.status is GameStatus.FINAL),
        key=lambda g: (g.tipoff_utc, g.game_id),
    )
    return finals[0].season, finals


def _build_samples_from_db(
    db_path: Path,
    league_id: LeagueId,
    finals: list[GameRecord],
    *,
    sos_ridge_alpha: float = DEFAULT_SOS_RIDGE_ALPHA,
    recency_half_life_games: float = DEFAULT_RECENCY_HALF_LIFE_GAMES,
) -> list[TrainingSample]:
    cfg = load_league_config(league_id)
    repo = StatsHistoryRepository(db_path)
    builder = FeatureBuilder(
        repository=repo,
        league_config=cfg,
        sos_ridge_alpha=sos_ridge_alpha,
        recency_half_life_games=recency_half_life_games,
    )
    samples: list[TrainingSample] = []
    for game in finals:
        feat = builder.build_matchup_features(
            target=TargetGame.from_game_record(game), as_of_utc=game.tipoff_utc
        )
        if feat.critical_data_complete:
            samples.append(TrainingSample.from_game(feat, game))
    return samples


def test_t01_v2_causality_and_incomplete_e01_e02(tmp_path: Path) -> None:
    cfg = load_league_config(LeagueId.NBA)
    repo = StatsHistoryRepository(tmp_path / "t01.db")
    base = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)

    n_seed = max(cfg.min_games_played, 10)
    for idx in range(n_seed):
        _seed_game(
            repo,
            league_id=LeagueId.NBA,
            game_id=f"hist-{idx}",
            tipoff_utc=base + timedelta(days=idx),
            home_id="139" if idx % 2 == 0 else "145",
            away_id="145" if idx % 2 == 0 else "139",
        )

    builder = FeatureBuilder(repository=repo, league_config=cfg)
    target_tip = base + timedelta(days=n_seed + 1)
    target = TargetGame(
        league_id=LeagueId.NBA,
        game_id="target-g",
        season="2026-2027",
        tipoff_utc=target_tip,
        home_team_id="139",
        away_team_id="145",
    )

    # E02: insufficient games before target -> v2_features is None and omitted in JSON
    early_target = TargetGame(
        league_id=LeagueId.NBA,
        game_id="early-g",
        season="2026-2027",
        tipoff_utc=base + timedelta(days=1),
        home_team_id="139",
        away_team_id="145",
    )
    incomplete = builder.build_matchup_features(
        target=early_target, as_of_utc=base + timedelta(days=1)
    )
    assert incomplete.critical_data_complete is False
    assert incomplete.v2_features is None
    assert "v2_features" not in json.loads(incomplete.features_json())

    before = builder.build_matchup_features(target=target, as_of_utc=target_tip)
    assert before.critical_data_complete is True
    assert before.v2_features is not None
    before_json = before.features_json()
    assert "v2_features" in json.loads(before_json)

    # E01: insert game inside 4h completion buffer and a future game
    _seed_game(
        repo,
        league_id=LeagueId.NBA,
        game_id="buffer-game",
        tipoff_utc=target_tip - timedelta(hours=2),
        home_id="133",
        away_id="145",
    )
    _seed_game(
        repo,
        league_id=LeagueId.NBA,
        game_id="future-game",
        tipoff_utc=target_tip + timedelta(days=1),
        home_id="139",
        away_id="133",
    )
    after = builder.build_matchup_features(target=target, as_of_utc=target_tip)
    assert after.features_json() == before_json
    assert after.v2_features == before.v2_features

    # Builder parameter guards
    with pytest.raises(ValueError, match="sos_ridge_alpha"):
        FeatureBuilder(repository=repo, league_config=cfg, sos_ridge_alpha=0.0)
    with pytest.raises(ValueError, match="recency_half_life_games"):
        FeatureBuilder(repository=repo, league_config=cfg, recency_half_life_games=0.5)

    disabled_builder = FeatureBuilder(
        repository=repo, league_config=cfg, include_v2_features=False
    )
    disabled_feat = disabled_builder.build_matchup_features(
        target=target, as_of_utc=target_tip
    )
    assert disabled_feat.critical_data_complete is True
    assert disabled_feat.v2_features is None


def test_t02_sos_ridge_solver_and_determinism() -> None:
    t0 = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    obs: list[SosObservation] = [
        # Team STRONG scores 110 against ELITE_DEF (which holds others to 95)
        SosObservation(game_id="g1", tipoff_utc=t0, team_id="STRONG", opponent_team_id="ELITE_DEF", is_home=False, is_neutral_site=True, ortg=110.0, pace=100.0),
        SosObservation(game_id="g1", tipoff_utc=t0, team_id="ELITE_DEF", opponent_team_id="STRONG", is_home=True, is_neutral_site=True, ortg=100.0, pace=100.0),
        # Team WEAK scores 110 against BAD_DEF (which allows 120)
        SosObservation(game_id="g2", tipoff_utc=t0 + timedelta(days=1), team_id="WEAK", opponent_team_id="BAD_DEF", is_home=False, is_neutral_site=True, ortg=110.0, pace=96.0),
        SosObservation(game_id="g2", tipoff_utc=t0 + timedelta(days=1), team_id="BAD_DEF", opponent_team_id="WEAK", is_home=True, is_neutral_site=True, ortg=100.0, pace=96.0),
        # Establish ELITE_DEF vs AVERAGE and BAD_DEF vs AVERAGE
        SosObservation(game_id="g3", tipoff_utc=t0 + timedelta(days=2), team_id="AVERAGE", opponent_team_id="ELITE_DEF", is_home=True, is_neutral_site=False, ortg=95.0, pace=98.0),
        SosObservation(game_id="g3", tipoff_utc=t0 + timedelta(days=2), team_id="ELITE_DEF", opponent_team_id="AVERAGE", is_home=False, is_neutral_site=False, ortg=105.0, pace=98.0),
        SosObservation(game_id="g4", tipoff_utc=t0 + timedelta(days=3), team_id="AVERAGE", opponent_team_id="BAD_DEF", is_home=True, is_neutral_site=False, ortg=120.0, pace=104.0),
        SosObservation(game_id="g4", tipoff_utc=t0 + timedelta(days=3), team_id="BAD_DEF", opponent_team_id="AVERAGE", is_home=False, is_neutral_site=False, ortg=102.0, pace=104.0),
    ]
    res_a = solve_causal_sos(obs, lg_ortg=110.0, lg_pace=100.0, ridge_alpha=1.0)
    res_b = solve_causal_sos(list(reversed(obs)), lg_ortg=110.0, lg_pace=100.0, ridge_alpha=1.0)
    assert res_a == res_b
    assert res_a["STRONG"].ortg_sos > res_a["WEAK"].ortg_sos
    assert res_a["ELITE_DEF"].drtg_sos < res_a["BAD_DEF"].drtg_sos

    with pytest.raises(ValueError, match="ridge_alpha"):
        solve_causal_sos(obs, lg_ortg=110.0, lg_pace=100.0, ridge_alpha=0.0)
    with pytest.raises(ValueError, match="lg_ortg"):
        solve_causal_sos(obs, lg_ortg=0.0, lg_pace=100.0)
    with pytest.raises(ValueError, match="lg_pace"):
        solve_causal_sos(obs, lg_ortg=110.0, lg_pace=-1.0)
    with pytest.raises(ModelFitError, match="empty"):
        solve_causal_sos([], lg_ortg=110.0, lg_pace=100.0)


def test_t03_arenas_catalog_travel_altitude_and_multileague_e03_to_e07(
    tmp_path: Path,
) -> None:
    assert len(NBA_ARENAS) == 30
    canonical_ids = {t.api_basketball_team_id for t in NBA_CANONICAL_TEAMS}
    assert set(NBA_ARENAS.keys()) == canonical_ids
    for entry in NBA_CANONICAL_TEAMS:
        arena = NBA_ARENAS[entry.api_basketball_team_id]
        assert arena.tricode == entry.tricode

    tz_counts: dict[int, int] = {}
    for arena in NBA_ARENAS.values():
        tz_counts[arena.utc_offset_std] = tz_counts.get(arena.utc_offset_std, 0) + 1
    assert tz_counts == {-5: 13, -6: 9, -7: 3, -8: 5}

    den = get_nba_arena("139")
    uta = get_nba_arena("160")
    lal = get_nba_arena("145")
    bos = get_nba_arena("133")
    assert den is not None and den.altitude_m == 1609.0 and den.altitude_m >= ALTITUDE_HIGH_M
    assert uta is not None and uta.altitude_m == 1288.0 and uta.altitude_m >= ALTITUDE_HIGH_M
    assert lal is not None and bos is not None
    assert haversine_km(lal, lal) == 0.0
    lal_bos = haversine_km(lal, bos)
    assert abs(lal_bos - 4169.0) <= 15.0
    assert get_nba_arena("unknown_id") is None

    # Sea-level visitor (LAL) flying into Denver -> away_at_altitude=True, altitude_game=True
    ctx_den = compute_travel_context(
        league_id=LeagueId.NBA,
        home_team_id="139",
        away_team_id="145",
        is_neutral_site=False,
        home_prev_games=[("139", True, False)],
        away_prev_games=[("133", False, False)] * 8,
    )
    assert ctx_den.altitude_game is True
    assert ctx_den.away_at_altitude is True
    assert ctx_den.away.road_trip_length == ROAD_TRIP_CAP
    assert 0.0 < ctx_den.away.travel_km <= TRAVEL_KM_CAP
    assert ctx_den.away.abs_tz_shift == 2.0
    assert ctx_den.away.abs_tz_shift <= TZ_SHIFT_CAP

    # E06: Visitor coming from Utah (1288m) into Denver (1609m) -> away_at_altitude=False
    ctx_uta_den = compute_travel_context(
        league_id=LeagueId.NBA,
        home_team_id="139",
        away_team_id="160",
        is_neutral_site=False,
        home_prev_games=[("139", True, False)],
        away_prev_games=[("160", True, False)],
    )
    assert ctx_uta_den.altitude_game is True
    assert ctx_uta_den.away_at_altitude is False

    # E05: Prior game at neutral site -> travel_km=0, abs_tz_shift=0, base arena used for altitude
    ctx_prev_neutral = compute_travel_context(
        league_id=LeagueId.NBA,
        home_team_id="139",
        away_team_id="145",
        is_neutral_site=False,
        home_prev_games=[("133", True, True)],
        away_prev_games=[("133", False, True)],
    )
    assert ctx_prev_neutral.away.travel_km == 0.0
    assert ctx_prev_neutral.away.abs_tz_shift == 0.0
    assert ctx_prev_neutral.away_at_altitude is True

    # E03: Neutral target game -> distance/tz/altitude all neutral
    ctx_neutral = compute_travel_context(
        league_id=LeagueId.NBA,
        home_team_id="139",
        away_team_id="145",
        is_neutral_site=True,
        home_prev_games=[("133", False, False)],
        away_prev_games=[("133", False, False)],
    )
    assert ctx_neutral.home.travel_km == 0.0
    assert ctx_neutral.away.travel_km == 0.0
    assert ctx_neutral.home.abs_tz_shift == 0.0
    assert ctx_neutral.away.abs_tz_shift == 0.0
    assert ctx_neutral.away_at_altitude is False
    assert ctx_neutral.altitude_game is False
    assert ctx_neutral.away.road_trip_length == 1

    # E04: EuroLeague and NCAAB degrade distance/tz/altitude to 0.0, keeping road_trip_length
    ctx_el = compute_travel_context(
        league_id=LeagueId.EUROLEAGUE,
        home_team_id="EL_1",
        away_team_id="EL_2",
        is_neutral_site=False,
        home_prev_games=[("EL_3", True, False)],
        away_prev_games=[("EL_3", False, False), ("EL_4", False, False)],
    )
    assert ctx_el.away.travel_km == 0.0
    assert ctx_el.away.abs_tz_shift == 0.0
    assert ctx_el.altitude_game is False
    assert ctx_el.away_at_altitude is False
    assert ctx_el.away.road_trip_length == 2
    assert ctx_el.home.road_trip_length == 0

    # E07: opp.fg3a == 0 uses deterministic fallback 0.35
    el_cfg = load_league_config(LeagueId.EUROLEAGUE)
    repo = StatsHistoryRepository(tmp_path / "e07.db")
    base = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    n_el = max(el_cfg.min_games_played, 10)
    for idx in range(n_el):
        tip = base + timedelta(days=idx)
        hb = _make_box(
            league_id=LeagueId.EUROLEAGUE,
            game_id=f"el-{idx}",
            tipoff_utc=tip,
            team_id="EL_A",
            opp_id="EL_B",
            is_home=True,
            fg3m=0,
            fg3a=0,
        )
        ab = _make_box(
            league_id=LeagueId.EUROLEAGUE,
            game_id=f"el-{idx}",
            tipoff_utc=tip,
            team_id="EL_B",
            opp_id="EL_A",
            is_home=False,
            fgm=38,
            fg3m=0,
            fg3a=0,
        )
        _seed_game(
            repo,
            league_id=LeagueId.EUROLEAGUE,
            game_id=f"el-{idx}",
            tipoff_utc=tip,
            home_id="EL_A",
            away_id="EL_B",
            home_box=hb,
            away_box=ab,
        )
    el_tip = base + timedelta(days=n_el + 1)
    el_feat = FeatureBuilder(repository=repo, league_config=el_cfg).build_matchup_features(
        target=TargetGame(
            league_id=LeagueId.EUROLEAGUE,
            game_id="el-target",
            season="2026-2027",
            tipoff_utc=el_tip,
            home_team_id="EL_A",
            away_team_id="EL_B",
        ),
        as_of_utc=el_tip,
    )
    assert el_feat.v2_features is not None
    assert el_feat.v2_features.home.opp_fg3_pct == pytest.approx(DEFAULT_OPP_FG3_PCT_FALLBACK)
    assert el_feat.v2_features.away.opp_three_par == 0.0


def test_t04_neutral_site_symmetry_and_antisymmetry_v2_all(tmp_path: Path) -> None:
    db_path = tmp_path / "nba_t04.db"
    season, finals = _seed_modeling_fixture_db(db_path, LeagueId.NBA)
    samples = _build_samples_from_db(db_path, LeagueId.NBA, finals)
    cfg = load_league_config(LeagueId.NBA)
    base_sample = samples[-1].features
    fit_cutoff = base_sample.tipoff_utc
    train_samples = [
        s for s in samples[:-1] if s.features.tipoff_utc + GAME_COMPLETION_BUFFER <= fit_cutoff
    ]

    hp_all = ModelHyperparams(
        ridge_alpha=10.0,
        feature_version=FeatureVersion.V2,
        enabled_families=CANONICAL_FAMILY_ORDER,
    )
    assert len(feature_names_for_hyperparams(MarketType.SPREAD, hp_all)) == 16
    assert len(feature_names_for_hyperparams(MarketType.TOTAL, hp_all)) == 17

    model = fit_projection_model(
        league_config=cfg,
        season=season,
        samples=train_samples,
        fit_as_of_utc=fit_cutoff,
        hyperparams=hp_all,
    )
    assert "-ridge-logsigma-v2-" in model.model_version
    assert base_sample.v2_features is not None
    neutral_v2 = base_sample.v2_features.model_copy(
        update={
            "home": base_sample.v2_features.home.model_copy(
                update={"travel_km": 0.0, "abs_tz_shift": 0.0}
            ),
            "away": base_sample.v2_features.away.model_copy(
                update={"travel_km": 0.0, "abs_tz_shift": 0.0}
            ),
            "away_at_altitude": False,
            "altitude_game": False,
        }
    )
    swapped_v2 = neutral_v2.model_copy(
        update={"home": neutral_v2.away, "away": neutral_v2.home}
    )
    feat_ab = base_sample.model_copy(
        update={"is_neutral_site": True, "v2_features": neutral_v2}
    )
    feat_ba = base_sample.model_copy(
        update={
            "is_neutral_site": True,
            "home": base_sample.away,
            "away": base_sample.home,
            "v2_features": swapped_v2,
        }
    )
    proj_ab = project(model=model, features=feat_ab, league_config=cfg)
    proj_ba = project(model=model, features=feat_ba, league_config=cfg)
    assert proj_ab.spread is not None and proj_ba.spread is not None
    assert proj_ab.total is not None and proj_ba.total is not None

    assert proj_ba.spread.mu == pytest.approx(-proj_ab.spread.mu, abs=1e-9)
    assert proj_ba.spread.sigma == pytest.approx(proj_ab.spread.sigma, abs=1e-9)
    assert proj_ba.total.mu == pytest.approx(proj_ab.total.mu, abs=1e-9)
    assert proj_ba.total.sigma == pytest.approx(proj_ab.total.sigma, abs=1e-9)


def test_t05_independent_ridge_alpha_and_hyperparams_guards_e08_e10_e14(
    tmp_path: Path,
) -> None:
    # E08 / E09: strict version & family validation
    with pytest.raises(ValidationError, match="empty"):
        ModelHyperparams(feature_version=FeatureVersion.V1, enabled_families=(FeatureFamily.SOS,))
    with pytest.raises(ValidationError, match="at least one"):
        ModelHyperparams(feature_version=FeatureVersion.V2, enabled_families=())
    with pytest.raises(ValidationError, match="duplicates"):
        ModelHyperparams(
            feature_version=FeatureVersion.V2,
            enabled_families=(FeatureFamily.SOS, FeatureFamily.SOS),
        )
    with pytest.raises(ValidationError, match="canonical order"):
        ModelHyperparams(
            feature_version=FeatureVersion.V2,
            enabled_families=(FeatureFamily.TRAVEL, FeatureFamily.SOS),
        )

    db_path = tmp_path / "nba_t05.db"
    season, finals = _seed_modeling_fixture_db(db_path, LeagueId.NBA)
    samples = _build_samples_from_db(db_path, LeagueId.NBA, finals)
    cfg = load_league_config(LeagueId.NBA)
    target_feat = samples[-1].features
    fit_cutoff = target_feat.tipoff_utc
    train_samples = [
        s for s in samples[:-1] if s.features.tipoff_utc + GAME_COMPLETION_BUFFER <= fit_cutoff
    ]

    # E14: changing only ridge_alpha_total keeps spread coefficients identical
    hp_base = ModelHyperparams(
        ridge_alpha=10.0,
        feature_version=FeatureVersion.V2,
        enabled_families=(FeatureFamily.SOS, FeatureFamily.MATCHUPS),
        ridge_alpha_spread=5.0,
        ridge_alpha_total=10.0,
    )
    hp_mod_total = hp_base.model_copy(update={"ridge_alpha_total": 100.0})
    m_base = fit_projection_model(
        league_config=cfg,
        season=season,
        samples=train_samples,
        fit_as_of_utc=fit_cutoff,
        hyperparams=hp_base,
    )
    m_mod_total = fit_projection_model(
        league_config=cfg,
        season=season,
        samples=train_samples,
        fit_as_of_utc=fit_cutoff,
        hyperparams=hp_mod_total,
    )
    assert m_base.spread.coefficients == m_mod_total.spread.coefficients
    assert m_base.total.coefficients != m_mod_total.total.coefficients

    # Check serializer emits all 9 keys for v2 and only 3 keys for legacy v1
    assert set(ModelHyperparams(ridge_alpha=5.0).model_dump(mode="json").keys()) == {
        "ridge_alpha",
        "z_clip",
        "sigma_theta_bound",
    }
    assert "feature_version" in hp_base.model_dump(mode="json")
    assert hp_base.effective_ridge_alpha(MarketType.SPREAD) == 5.0
    assert hp_base.effective_ridge_alpha(MarketType.TOTAL) == 10.0
    assert ModelHyperparams(ridge_alpha=7.0).effective_ridge_alpha(MarketType.SPREAD) == 7.0

    # E10: train/serve skew guards
    feat_no_v2 = target_feat.model_copy(update={"v2_features": None})
    with pytest.raises(ModelConfigMismatchError, match="v2_features"):
        project(model=m_base, features=feat_no_v2, league_config=cfg)

    assert target_feat.v2_features is not None
    feat_bad_sos = target_feat.model_copy(
        update={
            "v2_features": target_feat.v2_features.model_copy(
                update={"sos_ridge_alpha": 99.0}
            )
        }
    )
    with pytest.raises(ModelConfigMismatchError, match="hyperparameters"):
        project(model=m_base, features=feat_bad_sos, league_config=cfg)

    m_bad_names = m_base.model_copy(
        update={
            "spread": m_base.spread.model_copy(
                update={"feature_names": tuple(reversed(m_base.spread.feature_names))}
            )
        }
    )
    with pytest.raises(ModelConfigMismatchError, match="feature_names"):
        project(model=m_bad_names, features=target_feat, league_config=cfg)

    # Mismatched model_version prefix vs feature_version
    with pytest.raises(ValidationError, match="must start with"):
        FittedProjectionModel(
            league_id=cfg.league_id,
            season=season,
            model_version="nba-ridge-logsigma-v1-0123456789ab",
            fit_as_of_utc=m_base.fit_as_of_utc,
            trained_through_utc=m_base.trained_through_utc,
            n_train_games=m_base.n_train_games,
            distribution=m_base.distribution,
            df=m_base.df,
            hyperparams=hp_base,
            spread=m_base.spread,
            total=m_base.total,
        )

    # FoldMetrics and ProjectionResult accept v2 tags
    fold = FoldMetrics(
        fold_index=0,
        fit_as_of_utc=m_base.fit_as_of_utc,
        test_start_utc=m_base.fit_as_of_utc,
        test_end_utc=m_base.fit_as_of_utc + timedelta(days=1),
        n_train=m_base.n_train_games,
        model_version=m_base.model_version,
        spread=MarketFoldMetrics(
            market=MarketType.SPREAD,
            n_scored=5,
            model_mean_nll=3.5,
            model_mean_crps=5.0,
            baseline_mean_nll=3.6,
            baseline_mean_crps=5.1,
        ),
        total=MarketFoldMetrics(
            market=MarketType.TOTAL,
            n_scored=5,
            model_mean_nll=4.1,
            model_mean_crps=7.0,
            baseline_mean_nll=4.2,
            baseline_mean_crps=7.1,
        ),
    )
    assert fold.model_version.startswith("nba-ridge-logsigma-v2-")
    proj_res = project(model=m_base, features=target_feat, league_config=cfg)
    assert isinstance(proj_res, ProjectionResult)
    assert proj_res.model_version.startswith("nba-ridge-logsigma-v2-")


def test_t06_legacy_v1_sha256_compat_and_orchestrator_v2_e11(tmp_path: Path) -> None:
    db_path = tmp_path / "nba_t06.db"
    models_dir = tmp_path / "models"
    season, finals = _seed_modeling_fixture_db(db_path, LeagueId.NBA)
    cfg = load_league_config(LeagueId.NBA)
    target_game = finals[-1]
    fit_cutoff = target_game.tipoff_utc - timedelta(minutes=30)

    # E11: v1 persisted artifact preserves exact 3-key hyperparams JSON and SHA-256
    train_report = train_and_persist_league_model(
        db_path=db_path,
        models_dir=models_dir,
        league_config=cfg,
        season=season,
        fit_as_of_utc=fit_cutoff,
        walk_forward_config=WalkForwardConfig(min_train_games=80, test_block_games=20),
        hyperparams=ModelHyperparams(ridge_alpha=1.0),
    )
    raw_v1_json = json.loads((models_dir / "nba.json").read_text(encoding="utf-8"))
    assert set(raw_v1_json["model"]["hyperparams"].keys()) == {
        "ridge_alpha",
        "z_clip",
        "sigma_theta_bound",
    }
    loaded_v1 = load_persisted_model(
        models_dir=models_dir, league_config=cfg, as_of_utc=fit_cutoff
    )
    assert loaded_v1.artifact_sha256 == train_report.artifact_sha256
    assert "-ridge-logsigma-v1-" in loaded_v1.model.model_version

    # Verify v2 model works transparently via untouched SignalOrchestrator (Spec 06)
    samples = _build_samples_from_db(db_path, LeagueId.NBA, finals)
    train_samples = [
        s for s in samples[:-1] if s.features.tipoff_utc + GAME_COMPLETION_BUFFER <= fit_cutoff
    ]
    v2_hp = ModelHyperparams(
        ridge_alpha=1.0,
        feature_version=FeatureVersion.V2,
        enabled_families=(FeatureFamily.SOS, FeatureFamily.RECENCY),
    )
    v2_model = fit_projection_model(
        league_config=cfg,
        season=season,
        samples=train_samples,
        fit_as_of_utc=fit_cutoff,
        hyperparams=v2_hp,
    )
    v2_artifact = PersistedModelArtifact.build(
        league_id=cfg.league_id,
        season=season,
        model=v2_model,
        walk_forward_report=loaded_v1.walk_forward_report.model_copy(
            update={"hyperparams": v2_hp}
        ),
        allow_below_baseline_override=False,
        persisted_at_utc=fit_cutoff,
    )
    persist_model_artifact(models_dir=models_dir, artifact=v2_artifact)
    reloaded = load_persisted_model(
        models_dir=models_dir, league_config=cfg, as_of_utc=fit_cutoff
    )
    assert reloaded.model.model_version.startswith("nba-ridge-logsigma-v2-")

    # Direct call through untouched SignalOrchestrator.analyze_game using v2 model
    fetched_at = fit_cutoff
    dv = devig(DevigInput(decimal_odds=(1.91, 1.91), method=DevigMethod.POWER))
    quote = BookmakerMarketQuote(
        league_id=LeagueId.NBA,
        odds_event_id="evt-v2-1",
        bookmaker_key="pinnacle",
        bookmaker_title="Pinnacle",
        is_sharp=True,
        market=MarketType.SPREAD,
        is_alternate=False,
        line=-3.5,
        side_a_selection=Selection.HOME,
        side_a_odds=1.91,
        side_b_selection=Selection.AWAY,
        side_b_odds=1.91,
        devig=dv,
        bookmaker_last_update_utc=fetched_at - timedelta(minutes=1),
        fetched_at_utc=fetched_at,
        raw_market_json='{"key":"spreads"}',
    )
    consensus = MarketConsensus(
        league_id=LeagueId.NBA,
        odds_event_id="evt-v2-1",
        market=MarketType.SPREAD,
        is_alternate=False,
        line=-3.5,
        devig_method=DevigMethod.POWER,
        reference_source=ReferenceSource.SHARP_BOOKMAKER,
        reference_bookmaker_key="pinnacle",
        reference_fair_prob_a=dv.fair_probabilities[0],
        reference_fair_prob_b=dv.fair_probabilities[1],
        reference_fair_odds_a=dv.fair_odds[0],
        reference_fair_odds_b=dv.fair_odds[1],
        best_side_a=BestSideOffer(
            selection=Selection.HOME,
            decimal_odds=1.91,
            bookmaker_key="pinnacle",
            bookmaker_title="Pinnacle",
            is_sharp=True,
            bookmaker_last_update_utc=fetched_at - timedelta(minutes=1),
        ),
        best_side_b=BestSideOffer(
            selection=Selection.AWAY,
            decimal_odds=1.91,
            bookmaker_key="pinnacle",
            bookmaker_title="Pinnacle",
            is_sharp=True,
            bookmaker_last_update_utc=fetched_at - timedelta(minutes=1),
        ),
        quotes=(quote,),
    )
    odds_event = NormalizedOddsEvent(
        league_id=LeagueId.NBA,
        odds_event_id="evt-v2-1",
        sport_key=cfg.odds_api_sport_key,
        commence_time_utc=target_game.tipoff_utc,
        home_team=target_game.home_team_name,
        away_team=target_game.away_team_name,
        fetched_at_utc=fetched_at,
        markets=(consensus,),
    )
    orchestrator = SignalOrchestrator(
        stats_repo=StatsHistoryRepository(db_path),
        odds_repo=OddsSnapshotRepository(db_path),
        paper_repo=PaperTradingRepository(db_path),
        gemini_client=MockGeminiClient(
            fixtures_dir=REPO_ROOT / "tests" / "fixtures" / "gemini",
            clock_fn=lambda: fetched_at,
        ),
        clock_fn=lambda: fetched_at,
    )
    analysis = orchestrator.analyze_game(
        league_config=cfg,
        game=target_game,
        odds_event=odds_event,
        fitted_model=reloaded.model,
        as_of_utc=fetched_at,
        include_alternates=False,
    )
    assert analysis.model_version.startswith("nba-ridge-logsigma-v2-")


def test_t08_static_hygiene_no_kfold_in_modeling_and_pipeline() -> None:
    forbidden = (
        "KFold",
        "StratifiedKFold",
        "GroupKFold",
        "ShuffleSplit",
        "train_test_split",
        "TODO",
        "FIXME",
        "NotImplementedError",
    )
    for directory in (MODELING_DIR, PIPELINE_DIR):
        for path in sorted(directory.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            ast.parse(source, filename=str(path))
            for token in forbidden:
                assert token not in source, f"Forbidden token {token!r} in {path}"


def test_e13_league_isolation_for_v2_features(tmp_path: Path) -> None:
    nba_cfg = load_league_config(LeagueId.NBA)
    repo = StatsHistoryRepository(tmp_path / "iso.db")
    base = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    _seed_game(
        repo,
        league_id=LeagueId.EUROLEAGUE,
        game_id="el-1",
        tipoff_utc=base,
        home_id="EL_H",
        away_id="EL_A",
    )
    builder = FeatureBuilder(repository=repo, league_config=nba_cfg)
    with pytest.raises(LeagueIsolationError):
        builder.build_matchup_features(
            target=TargetGame(
                league_id=LeagueId.EUROLEAGUE,
                game_id="el-target",
                season="2026-2027",
                tipoff_utc=base + timedelta(days=2),
                home_team_id="EL_H",
                away_team_id="EL_A",
            ),
            as_of_utc=base + timedelta(days=2),
        )
