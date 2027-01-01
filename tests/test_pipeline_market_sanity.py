"""Offline verification suite for Spec 14 (T01-T05, E01-E13)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import math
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
from backend.core_math import (
    CircuitBreaker,
    DevigInput,
    DevigMethod,
    DistributionFamily,
    LineProbabilityInput,
    MarketType,
    Selection,
    devig,
    fair_odds,
    line_probabilities,
)
from backend.gemini import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_SCHEMA_VERSION,
    GeminiAuditRequest,
    GeminiAuditResult,
    GeminiContextReport,
    GeminiWarning,
    GeminiWarningCode,
    LoadManagementRisk,
    QualitativeFlag,
    SignalVerdict,
)
from backend.leagues import LeagueId, load_league_config
from backend.modeling import (
    FeatureBuilder,
    FittedProjectionModel,
    TargetGame,
    TrainingSample,
    WalkForwardConfig,
    fit_projection_model,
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
    DEFAULT_LEAGUE_SANITY_POLICIES,
    BlendSpace,
    GuardedSignalOrchestrator,
    LeagueInjuriesSnapshot,
    LeagueSanityPolicy,
    PerGameCapStatus,
    SanityGuardAudit,
    blend_outcome_probabilities,
    evaluate_market_blend,
    main,
    run_model_ablation,
)
from backend.services import (
    DataLeakageError,
    LeagueIsolationError,
    PaperTradingRepository,
    SignalRecord,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MODELING_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "modeling"


@pytest.fixture(autouse=True)
def _block_outbound_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Outbound network forbidden in Spec 14 tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


class _StubGeminiClient:
    def __init__(
        self,
        *,
        flag: QualitativeFlag = QualitativeFlag.CLEAR,
        with_warning: bool = False,
    ) -> None:
        self.flag = flag
        self.with_warning = with_warning
        self.calls: list[GeminiAuditRequest] = []

    def audit_context(
        self,
        *,
        league_config: Any,
        request: GeminiAuditRequest,
    ) -> GeminiAuditResult:
        self.calls.append(request)
        report = GeminiContextReport(
            load_management_risk=(
                LoadManagementRisk.HIGH
                if self.flag is QualitativeFlag.BLOCK
                else LoadManagementRisk.LOW
            ),
            red_flags=("Block flag",) if self.flag is QualitativeFlag.BLOCK else (),
            qualitative_flag=self.flag,
            summary=f"Audit {self.flag.value}",
        )
        verdict = (
            SignalVerdict.APROBAR
            if (request.math_passed and self.flag is QualitativeFlag.CLEAR)
            else (
                SignalVerdict.DESCARTAR
                if self.flag is QualitativeFlag.BLOCK or not request.math_passed
                else SignalVerdict.REVISION_MANUAL
            )
        )
        warnings = (
            (
                GeminiWarning(
                    code=GeminiWarningCode.INVALID_RESPONSE_SCHEMA,
                    message="Synthetic warning",
                ),
            )
            if self.with_warning
            else ()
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
            from_cache=False,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=request.as_of_utc,
            warnings=warnings,
        )


class _FreshInjuriesProvider:
    def __init__(self, warnings: tuple[str, ...] = ()) -> None:
        self._warnings = warnings

    def get_league_injuries(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
    ) -> LeagueInjuriesSnapshot:
        return LeagueInjuriesSnapshot(
            league_id=league_id,
            as_of_utc=as_of_utc,
            fetched_at_utc=as_of_utc,
            source="espn_live",
            from_cache=False,
            is_stale=False,
            degraded=False,
            teams={},
            warnings=self._warnings,
        )


def _seed_modeling_league(
    db_path: Path,
    league_id: LeagueId = LeagueId.NBA,
) -> tuple[StatsHistoryRepository, FittedProjectionModel, list[GameRecord], datetime]:
    league_dir = MODELING_FIXTURES / league_id.value
    raw_games = json.loads((league_dir / "games.json").read_text(encoding="utf-8"))
    raw_boxes = json.loads((league_dir / "box_scores.json").read_text(encoding="utf-8"))
    cfg = load_league_config(league_id)
    repo = StatsHistoryRepository(db_path)

    games: list[GameRecord] = []
    for raw in raw_games:
        d = dict(raw)
        d["league_id"] = LeagueId(str(d["league_id"]))
        d["status"] = GameStatus(str(d["status"]))
        d["tipoff_utc"] = parse_utc_iso(str(d["tipoff_utc"]))
        d["updated_at_utc"] = parse_utc_iso(str(d["updated_at_utc"]))
        games.append(GameRecord.model_validate(d))

    repo.upsert_games(league_id=league_id, games=games)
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
                league_id=league_id, game=g, box_scores=(parsed[0], parsed[1])
            )

    finals = sorted(
        (g for g in games if g.status is GameStatus.FINAL),
        key=lambda g: (g.tipoff_utc, g.game_id),
    )
    fit_cutoff = finals[-1].tipoff_utc + timedelta(hours=5)
    builder = FeatureBuilder(repository=repo, league_config=cfg)
    samples: list[TrainingSample] = []
    for g in finals:
        feats = builder.build_matchup_features(
            target=TargetGame.from_game_record(g), as_of_utc=g.tipoff_utc
        )
        if feats.critical_data_complete:
            samples.append(TrainingSample.from_game(feats, g))
    model = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=samples,
        fit_as_of_utc=fit_cutoff,
    )
    return repo, model, finals, fit_cutoff


def _make_game(
    *,
    league_id: LeagueId,
    game_id: str,
    season: str,
    home_id: str,
    away_id: str,
    tipoff_utc: datetime,
) -> GameRecord:
    return GameRecord(
        league_id=league_id,
        game_id=game_id,
        season=season,
        tipoff_utc=tipoff_utc,
        status=GameStatus.SCHEDULED,
        home_team_id=home_id,
        home_team_name=f"Home {home_id}",
        away_team_id=away_id,
        away_team_name=f"Away {away_id}",
        is_neutral_site=False,
        home_score=None,
        away_score=None,
        overtime_periods=0,
        updated_at_utc=tipoff_utc - timedelta(hours=1),
    )


def _make_consensus(
    *,
    league_id: LeagueId,
    odds_event_id: str,
    market: MarketType,
    line: float,
    odds_a: float,
    odds_b: float,
    fetched_at_utc: datetime,
    is_alternate: bool = False,
    bookmaker_key: str = "pinnacle",
    is_sharp: bool = True,
) -> MarketConsensus:
    sel_a = Selection.HOME if market is MarketType.SPREAD else Selection.OVER
    sel_b = Selection.AWAY if market is MarketType.SPREAD else Selection.UNDER
    devig_res = devig(DevigInput(decimal_odds=(odds_a, odds_b), method=DevigMethod.POWER))
    quote = BookmakerMarketQuote(
        league_id=league_id,
        odds_event_id=odds_event_id,
        bookmaker_key=bookmaker_key,
        bookmaker_title=bookmaker_key.title(),
        is_sharp=is_sharp,
        market=market,
        is_alternate=is_alternate,
        line=line,
        side_a_selection=sel_a,
        side_a_odds=odds_a,
        side_b_selection=sel_b,
        side_b_odds=odds_b,
        devig=devig_res,
        bookmaker_last_update_utc=fetched_at_utc - timedelta(minutes=2),
        fetched_at_utc=fetched_at_utc,
        raw_market_json='{"k":"v"}',
    )
    return MarketConsensus(
        league_id=league_id,
        odds_event_id=odds_event_id,
        market=market,
        is_alternate=is_alternate,
        line=line,
        devig_method=DevigMethod.POWER,
        reference_source=(
            ReferenceSource.SHARP_BOOKMAKER if is_sharp else ReferenceSource.CONSENSUS
        ),
        reference_bookmaker_key=bookmaker_key if is_sharp else None,
        reference_fair_prob_a=devig_res.fair_probabilities[0],
        reference_fair_prob_b=devig_res.fair_probabilities[1],
        reference_fair_odds_a=devig_res.fair_odds[0],
        reference_fair_odds_b=devig_res.fair_odds[1],
        best_side_a=BestSideOffer(
            selection=sel_a,
            decimal_odds=odds_a,
            bookmaker_key=bookmaker_key,
            bookmaker_title=bookmaker_key.title(),
            is_sharp=is_sharp,
            bookmaker_last_update_utc=fetched_at_utc - timedelta(minutes=2),
        ),
        best_side_b=BestSideOffer(
            selection=sel_b,
            decimal_odds=odds_b,
            bookmaker_key=bookmaker_key,
            bookmaker_title=bookmaker_key.title(),
            is_sharp=is_sharp,
            bookmaker_last_update_utc=fetched_at_utc - timedelta(minutes=2),
        ),
        quotes=(quote,),
    )


def _make_odds_event(
    *,
    league_id: LeagueId,
    sport_key: str,
    odds_event_id: str,
    game: GameRecord,
    markets: tuple[MarketConsensus, ...],
    fetched_at_utc: datetime,
) -> NormalizedOddsEvent:
    return NormalizedOddsEvent(
        league_id=league_id,
        odds_event_id=odds_event_id,
        sport_key=sport_key,
        commence_time_utc=game.tipoff_utc,
        home_team=game.home_team_name,
        away_team=game.away_team_name,
        fetched_at_utc=fetched_at_utc,
        markets=markets,
    )


def _parse_sanity(raw_odds_json: str) -> SanityGuardAudit:
    return SanityGuardAudit.model_validate_json(
        json.dumps(json.loads(raw_odds_json)["sanity_guard"])
    )


def _assert_outcome_invariants(
    probs_eff: Any,
    expected_q: float,
    tol: float = 1e-9,
) -> None:
    total = math.fsum(
        (
            probs_eff.p_win,
            probs_eff.p_half_win,
            probs_eff.p_push,
            probs_eff.p_half_loss,
            probs_eff.p_loss,
        )
    )
    assert abs(total - 1.0) < tol
    assert abs((1.0 / fair_odds(probs_eff)) - expected_q) < tol


def test_t01_blending_exact_all_line_types_and_edges() -> None:
    # E02: invalid weights and market probs rejected
    sample_raw = line_probabilities(
        LineProbabilityInput(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.5,
            mu=6.0,
            sigma=12.0,
            distribution=DistributionFamily.STUDENT_T,
            df=8.0,
        )
    )
    for bad_w in (0.0, -0.1, 1.01, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            blend_outcome_probabilities(
                probs_raw=sample_raw, market_fair_prob=0.5, weight=bad_w
            )
    for bad_p in (0.0, 1.0, -0.2, 1.2, float("nan")):
        with pytest.raises(ValueError):
            blend_outcome_probabilities(
                probs_raw=sample_raw, market_fair_prob=bad_p, weight=0.5
            )

    # E01: weight == 1.0 is exact identity
    p_id, q_m, p_mk, q_e = blend_outcome_probabilities(
        probs_raw=sample_raw, market_fair_prob=0.45, weight=1.0
    )
    assert p_id == sample_raw
    assert q_e == q_m
    assert p_mk == 0.45

    # E03: HALF, INTEGER, QUARTER across LINEAR & LOG_ODDS, Normal & Student-t + complementarity
    cases: list[tuple[MarketType, Selection, Selection, float, float, float, float, DistributionFamily, float | None]] = [
        (MarketType.SPREAD, Selection.HOME, Selection.AWAY, -4.5, 4.5, 7.5, 12.0, DistributionFamily.STUDENT_T, 8.0),
        (MarketType.SPREAD, Selection.HOME, Selection.AWAY, -4.0, 4.0, 8.0, 12.5, DistributionFamily.NORMAL, None),
        (MarketType.SPREAD, Selection.HOME, Selection.AWAY, -2.25, 2.25, 5.5, 11.5, DistributionFamily.STUDENT_T, 7.0),
        (MarketType.SPREAD, Selection.HOME, Selection.AWAY, -4.75, 4.75, 1.0, 12.0, DistributionFamily.NORMAL, None),
        (MarketType.TOTAL, Selection.OVER, Selection.UNDER, 220.5, 220.5, 228.0, 16.0, DistributionFamily.STUDENT_T, 8.0),
        (MarketType.TOTAL, Selection.OVER, Selection.UNDER, 222.0, 222.0, 215.0, 15.0, DistributionFamily.NORMAL, None),
        (MarketType.TOTAL, Selection.OVER, Selection.UNDER, 221.25, 221.25, 226.0, 16.5, DistributionFamily.STUDENT_T, 5.0),
    ]
    for market, sel_a, sel_b, line_a, line_b, mu, sigma, dist, df in cases:
        raw_a = line_probabilities(
            LineProbabilityInput(
                market=market, selection=sel_a, line=line_a, mu=mu, sigma=sigma, distribution=dist, df=df
            )
        )
        raw_b = line_probabilities(
            LineProbabilityInput(
                market=market, selection=sel_b, line=line_b, mu=mu, sigma=sigma, distribution=dist, df=df
            )
        )
        m_a, m_b = 0.42, 0.58
        for space in (BlendSpace.LINEAR, BlendSpace.LOG_ODDS):
            eff_a, qm_a, _pm_a, qe_a = blend_outcome_probabilities(
                probs_raw=raw_a, market_fair_prob=m_a, weight=0.25, blend_space=space
            )
            eff_b, qm_b, _pm_b, qe_b = blend_outcome_probabilities(
                probs_raw=raw_b, market_fair_prob=m_b, weight=0.25, blend_space=space
            )
            assert abs((qm_a + qm_b) - 1.0) < 1e-9
            assert abs((qe_a + qe_b) - 1.0) < 1e-9
            _assert_outcome_invariants(eff_a, qe_a)
            _assert_outcome_invariants(eff_b, qe_b)
            if raw_a.line_type.value == "integer":
                assert eff_a.p_push > 0.0
            elif raw_a.line_type.value == "quarter":
                assert eff_a.p_half_win > 0.0 or eff_a.p_half_loss > 0.0

    # E04: extreme HALF line where ppf exceeds domain bounds -> direct fallback preserves q_eff
    extreme_half = line_probabilities(
        LineProbabilityInput(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-55.5,
            mu=55.0,
            sigma=12.0,
            distribution=DistributionFamily.NORMAL,
            df=None,
        )
    )
    eff_ext, _qm, _pm, qe_ext = blend_outcome_probabilities(
        probs_raw=extreme_half, market_fair_prob=0.999999, weight=0.01, blend_space=BlendSpace.LINEAR
    )
    _assert_outcome_invariants(eff_ext, qe_ext)

    # Extreme INTEGER saturation fallback (stays strictly valid inside domain)
    extreme_int = line_probabilities(
        LineProbabilityInput(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-58.0,
            mu=58.0,
            sigma=1.5,
            distribution=DistributionFamily.NORMAL,
            df=None,
        )
    )
    eff_int, _qm2, _pm2, qe_int = blend_outcome_probabilities(
        probs_raw=extreme_int, market_fair_prob=0.99999999, weight=0.01, blend_space=BlendSpace.LINEAR
    )
    assert math.isclose(
        eff_int.p_win + eff_int.p_push + eff_int.p_loss, 1.0, abs_tol=1e-9
    )
    assert 0.0 < qe_int < 1.0


def test_t02_t03_dedup_ranking_cap_duplicate_and_missing_data(tmp_path: Path) -> None:
    db_path = tmp_path / "sanity.db"
    cfg = load_league_config(LeagueId.NBA)
    stats_repo, model, finals, fit_cutoff = _seed_modeling_league(db_path, LeagueId.NBA)
    odds_repo = OddsSnapshotRepository(db_path)
    paper_repo = PaperTradingRepository(db_path)
    gemini = _StubGeminiClient(flag=QualitativeFlag.CLEAR)

    # Policy with high blend weight so we deterministically get positive EV on both markets
    policy = LeagueSanityPolicy(
        league_id=LeagueId.NBA,
        max_game_exposure_fraction=0.02,
        max_sane_ev_pct=80.0,
        blend_weight_spread=1.0,
        blend_weight_total=1.0,
        blend_space=BlendSpace.LINEAR,
        dedup_group_by_alternate=True,
        block_duplicate_approved_side_same_day=True,
    )
    orch = GuardedSignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        gemini_client=gemini,  # type: ignore[arg-type]
        injuries_provider=_FreshInjuriesProvider(warnings=("inj_warn",)),
        sanity_policies={LeagueId.NBA: policy},
        clock_fn=lambda: fit_cutoff,
    )

    cutoff = fit_cutoff + timedelta(hours=1)
    tipoff = cutoff + timedelta(hours=3)
    h_team = finals[-1].home_team_id
    a_team = finals[-1].away_team_id
    game = _make_game(
        league_id=LeagueId.NBA,
        game_id="nba-dedup-1",
        season=finals[0].season,
        home_id=h_team,
        away_id=a_team,
        tipoff_utc=tipoff,
    )

    # T02 / E05: 8 distinct spread lines in forward and reversed order yield identical winners
    spread_lines = (-2.5, -1.5, -0.5, 0.5, 1.5, 2.5, 3.5, 4.5)
    markets_fwd = tuple(
        _make_consensus(
            league_id=LeagueId.NBA,
            odds_event_id="ev-dedup",
            market=MarketType.SPREAD,
            line=ln,
            odds_a=2.30,
            odds_b=1.70,
            fetched_at_utc=cutoff - timedelta(minutes=5),
            bookmaker_key=f"book{idx}",
            is_sharp=(idx == 0),
        )
        for idx, ln in enumerate(spread_lines)
    ) + (
        _make_consensus(
            league_id=LeagueId.NBA,
            odds_event_id="ev-dedup",
            market=MarketType.TOTAL,
            line=220.5,
            odds_a=2.40,
            odds_b=1.65,
            fetched_at_utc=cutoff - timedelta(minutes=5),
        ),
    )

    ev_fwd = _make_odds_event(
        league_id=LeagueId.NBA,
        sport_key=cfg.odds_api_sport_key,
        odds_event_id="ev-dedup",
        game=game,
        markets=markets_fwd,
        fetched_at_utc=cutoff - timedelta(minutes=5),
    )
    ev_rev = _make_odds_event(
        league_id=LeagueId.NBA,
        sport_key=cfg.odds_api_sport_key,
        odds_event_id="ev-dedup",
        game=game,
        markets=tuple(reversed(markets_fwd)),
        fetched_at_utc=cutoff - timedelta(minutes=5),
    )

    res1 = orch.analyze_game(
        league_config=cfg, game=game, odds_event=ev_fwd, fitted_model=model, as_of_utc=cutoff
    )
    assert len(res1.signals) == 4  # spread home/away + total over/under
    assert any("dedup: collapsed" in w for w in res1.warnings)
    assert any("inj_warn" in w for w in res1.warnings)
    for sig in res1.signals:
        sg = _parse_sanity(sig.raw_odds_json)
        if sig.market is MarketType.SPREAD:
            assert sg.dedup_collapsed_count == 7
        else:
            assert sg.dedup_collapsed_count == 0
    approved_1 = [s for s in res1.signals if s.verdict is SignalVerdict.APROBAR]
    assert sum(s.stake_pct for s in approved_1) <= 2.0 + 1e-9
    # Verify permutation invariance on a fresh DB
    db_path_rev = tmp_path / "sanity_rev.db"
    stats_r, model_r, _, _ = _seed_modeling_league(db_path_rev, LeagueId.NBA)
    orch_r = GuardedSignalOrchestrator(
        stats_repo=stats_r,
        odds_repo=OddsSnapshotRepository(db_path_rev),
        paper_repo=PaperTradingRepository(db_path_rev),
        gemini_client=_StubGeminiClient(flag=QualitativeFlag.CLEAR),  # type: ignore[arg-type]
        injuries_provider=_FreshInjuriesProvider(),
        sanity_policies={LeagueId.NBA: policy},
        clock_fn=lambda: fit_cutoff,
    )
    res_rev = orch_r.analyze_game(
        league_config=cfg, game=game, odds_event=ev_rev, fitted_model=model_r, as_of_utc=cutoff
    )
    sig_keys_1 = [(s.market, s.selection, s.line, round(s.ev_pct, 8)) for s in res1.signals]
    sig_keys_r = [(s.market, s.selection, s.line, round(s.ev_pct, 8)) for s in res_rev.signals]
    assert sig_keys_1 == sig_keys_r

    # E08: same-day re-analysis blocks already-approved side with ZERO extra Gemini calls
    gemini.calls.clear()
    res_repeat = orch.analyze_game(
        league_config=cfg,
        game=game,
        odds_event=ev_fwd,
        fitted_model=model,
        as_of_utc=cutoff + timedelta(minutes=1),
    )
    assert len(gemini.calls) == 0
    statuses = [
        _parse_sanity(s.raw_odds_json).per_game_cap_status
        for s in res_repeat.signals
    ]
    assert PerGameCapStatus.DUPLICATE_SIDE_BLOCKED in statuses
    assert all(s.stake_pct == 0.0 for s in res_repeat.signals)

    # E07: partial remaining per-game cap (1.2% used -> capped to 0.8%)
    db_cap = tmp_path / "partial_cap.db"
    stats_c, model_c, _, _ = _seed_modeling_league(db_cap, LeagueId.NBA)
    paper_c = PaperTradingRepository(db_cap)
    prior_rec = SignalRecord(
        league_id=LeagueId.NBA,
        game_id=game.game_id,
        odds_event_id="prior-ev",
        as_of_utc=cutoff - timedelta(minutes=10),
        usage_date_utc=cutoff.strftime("%Y-%m-%d"),
        tipoff_utc=tipoff,
        market=MarketType.SPREAD,
        is_alternate=False,
        selection=Selection.HOME,
        line=-1.5,
        bookmaker_key="pinnacle",
        decimal_odds=1.95,
        model_version=model_c.model_version,
        features_json="{}",
        raw_odds_json="{}",
        fair_odds=1.8,
        model_prob=1.0 / 1.8,
        market_fair_prob=0.5,
        ev_pct=8.33,
        recommended_stake_pct=1.2,
        stake_pct=1.2,
        breakers=(),
        gemini_json=None,
        verdict=SignalVerdict.APROBAR,
    )
    paper_c.insert_signal(LeagueId.NBA, prior_rec)
    gemini_c = _StubGeminiClient(flag=QualitativeFlag.CLEAR)
    orch_c = GuardedSignalOrchestrator(
        stats_repo=stats_c,
        odds_repo=OddsSnapshotRepository(db_cap),
        paper_repo=paper_c,
        gemini_client=gemini_c,  # type: ignore[arg-type]
        injuries_provider=_FreshInjuriesProvider(),
        sanity_policies={
            LeagueId.NBA: policy.model_copy(update={"max_picks_per_game": 2})
        },
        clock_fn=lambda: fit_cutoff,
    )
    res_c = orch_c.analyze_game(
        league_config=cfg, game=game, odds_event=ev_fwd, fitted_model=model_c, as_of_utc=cutoff
    )
    approved_c = [s for s in res_c.signals if s.verdict is SignalVerdict.APROBAR]
    assert approved_c
    assert sum(s.stake_pct for s in approved_c) <= 0.8 + 1e-9
    capped_statuses = [
        _parse_sanity(s.raw_odds_json).per_game_cap_status
        for s in approved_c
    ]
    assert PerGameCapStatus.CAPPED in capped_statuses

    # E06: EXHAUSTED when remaining_game == 0 -> ZERO Gemini calls
    db_ex = tmp_path / "exhausted.db"
    stats_e, model_e, _, _ = _seed_modeling_league(db_ex, LeagueId.NBA)
    paper_e = PaperTradingRepository(db_ex)
    paper_e.insert_signal(
        LeagueId.NBA,
        prior_rec.model_copy(
            update={
                "model_version": model_e.model_version,
                "recommended_stake_pct": 2.0,
                "stake_pct": 2.0,
                "selection": Selection.AWAY,
                "line": 1.5,
            }
        ),
    )
    gemini_e = _StubGeminiClient(flag=QualitativeFlag.CLEAR)
    orch_e = GuardedSignalOrchestrator(
        stats_repo=stats_e,
        odds_repo=OddsSnapshotRepository(db_ex),
        paper_repo=paper_e,
        gemini_client=gemini_e,  # type: ignore[arg-type]
        injuries_provider=_FreshInjuriesProvider(),
        sanity_policies={LeagueId.NBA: policy},
        clock_fn=lambda: fit_cutoff,
    )
    res_e = orch_e.analyze_game(
        league_config=cfg, game=game, odds_event=ev_fwd, fitted_model=model_e, as_of_utc=cutoff
    )
    assert len(gemini_e.calls) == 0
    assert all(s.verdict is SignalVerdict.DESCARTAR and s.stake_pct == 0.0 for s in res_e.signals)
    assert all(
        _parse_sanity(s.raw_odds_json).per_game_cap_status
        in (PerGameCapStatus.DUPLICATE_SIDE_BLOCKED, PerGameCapStatus.EXHAUSTED)
        for s in res_e.signals
    )

    # E12: incomplete matchup data deduplicates and emits MISSING_CRITICAL_DATA without Gemini
    unknown_game = _make_game(
        league_id=LeagueId.NBA,
        game_id="nba-missing-1",
        season=finals[0].season,
        home_id="NO_HIST_A",
        away_id="NO_HIST_B",
        tipoff_utc=tipoff,
    )
    ev_miss = _make_odds_event(
        league_id=LeagueId.NBA,
        sport_key=cfg.odds_api_sport_key,
        odds_event_id="ev-miss",
        game=unknown_game,
        markets=(
            _make_consensus(
                league_id=LeagueId.NBA,
                odds_event_id="ev-miss",
                market=MarketType.SPREAD,
                line=-3.5,
                odds_a=1.91,
                odds_b=1.91,
                fetched_at_utc=cutoff - timedelta(minutes=5),
                is_sharp=True,
            ),
            _make_consensus(
                league_id=LeagueId.NBA,
                odds_event_id="ev-miss",
                market=MarketType.SPREAD,
                line=-4.5,
                odds_a=1.95,
                odds_b=1.95,
                fetched_at_utc=cutoff - timedelta(minutes=5),
                is_sharp=False,
                bookmaker_key="draftkings",
            ),
        ),
        fetched_at_utc=cutoff - timedelta(minutes=5),
    )
    gemini.calls.clear()
    res_miss = orch.analyze_game(
        league_config=cfg, game=unknown_game, odds_event=ev_miss, fitted_model=model, as_of_utc=cutoff
    )
    assert res_miss.critical_data_complete is False
    assert len(res_miss.signals) == 2
    assert len(gemini.calls) == 0
    assert all(
        s.verdict is SignalVerdict.DESCARTAR and CircuitBreaker.MISSING_CRITICAL_DATA in s.breakers
        for s in res_miss.signals
    )

    # Guard errors: league mismatch & leakage
    with pytest.raises(LeagueIsolationError):
        orch.analyze_game(
            league_config=cfg,
            game=game.model_copy(update={"league_id": LeagueId.NCAAB}),
            odds_event=ev_fwd,
            fitted_model=model,
            as_of_utc=cutoff,
        )
    with pytest.raises(DataLeakageError):
        orch.analyze_game(
            league_config=cfg,
            game=game,
            odds_event=ev_fwd,
            fitted_model=model,
            as_of_utc=fit_cutoff - timedelta(minutes=1),
        )
    with pytest.raises(DataLeakageError):
        orch.analyze_game(
            league_config=cfg,
            game=game,
            odds_event=ev_fwd,
            fitted_model=model,
            as_of_utc=tipoff + timedelta(minutes=1),
        )


def test_t04_ev_sanity_rail_boundary_and_gemini_block(tmp_path: Path) -> None:
    db_path = tmp_path / "rail.db"
    cfg = load_league_config(LeagueId.NBA)
    stats_repo, model, finals, fit_cutoff = _seed_modeling_league(db_path, LeagueId.NBA)
    odds_repo = OddsSnapshotRepository(db_path)
    paper_repo = PaperTradingRepository(db_path)
    cutoff = fit_cutoff + timedelta(hours=1)
    tipoff = cutoff + timedelta(hours=3)
    game = _make_game(
        league_id=LeagueId.NBA,
        game_id="nba-rail-1",
        season=finals[0].season,
        home_id=finals[-1].home_team_id,
        away_id=finals[-1].away_team_id,
        tipoff_utc=tipoff,
    )
    # Huge decimal odds guaranteeing EV > 15%
    ev_huge = _make_odds_event(
        league_id=LeagueId.NBA,
        sport_key=cfg.odds_api_sport_key,
        odds_event_id="ev-huge",
        game=game,
        markets=(
            _make_consensus(
                league_id=LeagueId.NBA,
                odds_event_id="ev-huge",
                market=MarketType.SPREAD,
                line=-0.5,
                odds_a=8.0,
                odds_b=1.12,
                fetched_at_utc=cutoff - timedelta(minutes=5),
            ),
        ),
        fetched_at_utc=cutoff - timedelta(minutes=5),
    )

    # E09: EV > 15% with fresh Gemini CLEAR -> REVISION_MANUAL, stake_pct == 0.0, rec > 0
    gemini_clear = _StubGeminiClient(flag=QualitativeFlag.CLEAR, with_warning=True)
    orch_clear = GuardedSignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        gemini_client=gemini_clear,  # type: ignore[arg-type]
        injuries_provider=_FreshInjuriesProvider(),
        sanity_policies={LeagueId.NBA: DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NBA]},
        clock_fn=lambda: fit_cutoff,
    )
    res_clear = orch_clear.analyze_game(
        league_config=cfg, game=game, odds_event=ev_huge, fitted_model=model, as_of_utc=cutoff
    )
    top = res_clear.signals[0]
    audit = _parse_sanity(top.raw_odds_json)
    assert audit.ev_sanity_rail_triggered is True
    assert audit.ev_pct_effective > 15.0
    assert top.verdict is SignalVerdict.REVISION_MANUAL
    assert top.stake_pct == 0.0
    assert top.recommended_stake_pct > 0.0
    assert any("Discrepancia extrema frente al mercado sharp" in w for w in res_clear.warnings)

    # E10: EV > 15% with Gemini BLOCK -> DESCARTAR preserved
    gemini_block = _StubGeminiClient(flag=QualitativeFlag.BLOCK)
    orch_block = GuardedSignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=PaperTradingRepository(tmp_path / "rail_block.db"),
        gemini_client=gemini_block,  # type: ignore[arg-type]
        injuries_provider=_FreshInjuriesProvider(),
        clock_fn=lambda: fit_cutoff,
    )
    res_block = orch_block.analyze_game(
        league_config=cfg, game=game, odds_event=ev_huge, fitted_model=model, as_of_utc=cutoff
    )
    assert res_block.signals[0].verdict is SignalVerdict.DESCARTAR
    assert res_block.signals[0].stake_pct == 0.0

    # E11: exact boundary ev_eff == max_sane_ev_pct does NOT trigger rail
    exact_ev = top.ev_pct
    boundary_policy = LeagueSanityPolicy(
        league_id=LeagueId.NBA,
        max_game_exposure_fraction=0.02,
        max_sane_ev_pct=exact_ev,
        blend_weight_spread=0.25,
        blend_weight_total=0.35,
    )
    orch_eq = GuardedSignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=PaperTradingRepository(tmp_path / "rail_eq.db"),
        gemini_client=_StubGeminiClient(flag=QualitativeFlag.CLEAR),  # type: ignore[arg-type]
        injuries_provider=_FreshInjuriesProvider(),
        sanity_policies={LeagueId.NBA: boundary_policy},
        clock_fn=lambda: fit_cutoff,
    )
    res_eq = orch_eq.analyze_game(
        league_config=cfg, game=game, odds_event=ev_huge, fitted_model=model, as_of_utc=cutoff
    )
    audit_eq = _parse_sanity(res_eq.signals[0].raw_odds_json)
    assert audit_eq.ev_sanity_rail_triggered is False
    assert res_eq.signals[0].verdict is SignalVerdict.APROBAR
    assert res_eq.signals[0].stake_pct > 0.0


def test_t05_evaluate_blend_and_ablate_alpha_spread_grid(tmp_path: Path) -> None:
    cfg = load_league_config(LeagueId.NBA)
    now = datetime(2027, 8, 1, 12, 0, 0, tzinfo=timezone.utc)

    # E13: missing DB returns empty report cleanly
    missing_rep = evaluate_market_blend(
        db_path=tmp_path / "absent.db", league_config=cfg, as_of_utc=now
    )
    assert missing_rep.n_unique_final_lines == 0
    assert missing_rep.spread.market_only_log_loss is None

    # Invalid parameters rejected
    with pytest.raises(ValueError):
        evaluate_market_blend(
            db_path=tmp_path / "absent.db", league_config=cfg, as_of_utc=now, max_sane_ev_pct=0.0
        )
    with pytest.raises(ValueError):
        evaluate_market_blend(
            db_path=tmp_path / "absent.db", league_config=cfg, as_of_utc=now, weights=(1.5,)
        )

    # Naive as_of_utc rejected by CLI (exit 1)
    env = EnvSettings(mock_mode=True, sqlite_db_path=tmp_path / "blend.db")
    err_buf = io.StringIO()
    assert (
        main(
            ["evaluate-blend", "--league", "nba", "--as-of-utc", "2027-08-01T12:00:00"],
            env_settings=env,
            stderr=err_buf,
        )
        == 1
    )

    # Seed DB with FINAL games (including a PUSH line, legacy row, sanity_guard row, and cross-league row)
    db_path = tmp_path / "blend.db"
    stats_repo, model, finals, fit_cutoff = _seed_modeling_league(db_path, LeagueId.NBA)
    paper_repo = PaperTradingRepository(db_path)
    g1 = finals[-1]
    pre_tip = g1.tipoff_utc - timedelta(hours=1)
    # Spread win (legacy row without sanity_guard)
    paper_repo.insert_signal(
        LeagueId.NBA,
        SignalRecord(
            league_id=LeagueId.NBA,
            game_id=g1.game_id,
            odds_event_id="ev-b1",
            as_of_utc=pre_tip,
            usage_date_utc=pre_tip.strftime("%Y-%m-%d"),
            tipoff_utc=g1.tipoff_utc,
            market=MarketType.SPREAD,
            is_alternate=False,
            selection=Selection.HOME,
            line=-0.5,
            bookmaker_key="pinnacle",
            decimal_odds=1.95,
            model_version=model.model_version,
            features_json="{}",
            raw_odds_json="{}",
            fair_odds=1.5,
            model_prob=1.0 / 1.5,
            market_fair_prob=0.5,
            ev_pct=30.0,
            recommended_stake_pct=0.0,
            stake_pct=0.0,
            breakers=(),
            gemini_json=None,
            verdict=SignalVerdict.REVISION_MANUAL,
        ),
    )
    # Duplicate later pre-tipoff row must be ignored (earliest kept)
    paper_repo.insert_signal(
        LeagueId.NBA,
        SignalRecord(
            league_id=LeagueId.NBA,
            game_id=g1.game_id,
            odds_event_id="ev-b1",
            as_of_utc=pre_tip + timedelta(minutes=10),
            usage_date_utc=pre_tip.strftime("%Y-%m-%d"),
            tipoff_utc=g1.tipoff_utc,
            market=MarketType.SPREAD,
            is_alternate=False,
            selection=Selection.HOME,
            line=-0.5,
            bookmaker_key="pinnacle",
            decimal_odds=1.95,
            model_version=model.model_version,
            features_json="{}",
            raw_odds_json="{}",
            fair_odds=3.0,
            model_prob=1.0 / 3.0,
            market_fair_prob=0.5,
            ev_pct=-35.0,
            recommended_stake_pct=0.0,
            stake_pct=0.0,
            breakers=(),
            gemini_json=None,
            verdict=SignalVerdict.DESCARTAR,
        ),
    )
    # Total row with sanity_guard.p_model_raw
    total_line = float((g1.home_score or 0) + (g1.away_score or 0))
    sg = SanityGuardAudit(
        blend_space=BlendSpace.LINEAR,
        blend_weight=0.35,
        p_model_raw=0.65,
        p_market_fair=0.50,
        p_effective=0.5525,
        ev_pct_raw=23.5,
        ev_pct_effective=4.975,
        ev_sanity_rail_triggered=False,
        max_sane_ev_pct=15.0,
        per_game_cap_status=PerGameCapStatus.WITHIN_CAP,
        max_game_exposure_pct=2.0,
        game_exposure_before_pct=0.0,
        dedup_collapsed_count=0,
    )
    paper_repo.insert_signal(
        LeagueId.NBA,
        SignalRecord(
            league_id=LeagueId.NBA,
            game_id=g1.game_id,
            odds_event_id="ev-b2",
            as_of_utc=pre_tip,
            usage_date_utc=pre_tip.strftime("%Y-%m-%d"),
            tipoff_utc=g1.tipoff_utc,
            market=MarketType.TOTAL,
            is_alternate=False,
            selection=Selection.OVER,
            line=total_line,  # exact PUSH
            bookmaker_key="pinnacle",
            decimal_odds=1.91,
            model_version=model.model_version,
            features_json="{}",
            raw_odds_json=json.dumps({"sanity_guard": sg.model_dump(mode="json")}),
            fair_odds=1.81,
            model_prob=0.5525,
            market_fair_prob=0.50,
            ev_pct=4.975,
            recommended_stake_pct=0.0,
            stake_pct=0.0,
            breakers=(),
            gemini_json=None,
            verdict=SignalVerdict.REVISION_MANUAL,
        ),
    )

    out_txt = io.StringIO()
    rc_txt = main(
        ["evaluate-blend", "--league", "nba", "--as-of-utc", fit_cutoff.strftime("%Y-%m-%dT%H:%M:%S.000000Z")],
        env_settings=env,
        stdout=out_txt,
    )
    assert rc_txt == 0
    assert "[EVALUATE-BLEND nba]" in out_txt.getvalue()
    assert "PUSH" not in out_txt.getvalue()  # clean text summary

    out_json = io.StringIO()
    rc_json = main(
        [
            "evaluate-blend",
            "--league",
            "nba",
            "--as-of-utc",
            fit_cutoff.strftime("%Y-%m-%dT%H:%M:%S.000000Z"),
            "--max-sane-ev-pct",
            "15.0",
            "--json",
        ],
        env_settings=env,
        stdout=out_json,
    )
    assert rc_json == 0
    payload = json.loads(out_json.getvalue())
    assert payload["n_unique_final_lines"] == 2
    assert payload["spread"]["n_unique_lines"] == 1
    assert payload["total"]["n_unique_lines"] == 1
    # PUSH-only total yields log_loss == None cleanly
    assert payload["total"]["market_only_log_loss"] is None

    # ablate-model --alpha-spread-grid (library + CLI + invalid grid)
    ab_rep = run_model_ablation(
        db_path=db_path,
        models_dir=tmp_path / "models",
        league_config=cfg,
        season=finals[0].season,
        evaluation_as_of_utc=fit_cutoff,
        walk_forward_config=WalkForwardConfig(min_train_games=80, test_block_games=20),
        ridge_alpha=100.0,
        alpha_spread_grid=(25.0, 50.0),
    )
    names = [v.name for v in ab_rep.variants]
    assert "v2_plus_sos@a25" in names and "v2_plus_sos@a50" in names
    assert "v1@a25" in names and "v1@a50" in names
    assert ab_rep.variants[0].spread_oos_mu_std is not None
    assert ab_rep.variants[0].spread_oos_max_abs_mu is not None

    out_ab = io.StringIO()
    rc_ab = main(
        [
            "ablate-model",
            "--league",
            "nba",
            "--season",
            finals[0].season,
            "--as-of-utc",
            fit_cutoff.strftime("%Y-%m-%dT%H:%M:%S.000000Z"),
            "--alpha-spread-grid",
            "25,50",
        ],
        env_settings=env,
        stdout=out_ab,
    )
    assert rc_ab == 0
    assert "std(mu)" in out_ab.getvalue() and "cal_slp" in out_ab.getvalue()

    err_ab = io.StringIO()
    assert (
        main(
            [
                "ablate-model",
                "--league",
                "nba",
                "--season",
                finals[0].season,
                "--alpha-spread-grid",
                "not-a-number",
            ],
            env_settings=env,
            stderr=err_ab,
        )
        == 1
    )
    with pytest.raises(ValueError):
        run_model_ablation(
            db_path=db_path,
            models_dir=tmp_path / "models",
            league_config=cfg,
            season=finals[0].season,
            evaluation_as_of_utc=fit_cutoff,
            alpha_spread_grid=(-1.0,),
        )
    with pytest.raises(ValidationError):
        LeagueSanityPolicy(
            league_id=LeagueId.NBA,
            max_game_exposure_fraction=0.03,
            max_sane_ev_pct=15.0,
            blend_weight_spread=0.25,
            blend_weight_total=0.35,
        )
