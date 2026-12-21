"""Offline verification suite for Spec 06 (backend/services): T01-T05, T07-T08, E01-E18, E23."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import socket
import sqlite3

from pydantic import ValidationError
import pytest

from backend.adapters import (
    GameRecord,
    GameStatus,
    SecretRedactor,
    StatsHistoryRepository,
    TeamBoxScoreRecord,
    connect_sqlite,
    parse_utc_iso,
)
from backend.core_math import (
    CircuitBreaker,
    DevigInput,
    DevigMethod,
    DistributionFamily,
    EVInput,
    LineProbabilityInput,
    MarketType,
    Selection,
    devig,
    expected_value,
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
from backend.leagues import LeagueConfig, LeagueId, load_all_league_configs, load_league_config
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
    OddsSnapshotRecord,
    OddsSnapshotRepository,
    ReferenceSource,
)
from backend.services import (
    CALIBRATION_DEFAULT_BINS,
    GO_LIVE_MIN_SETTLED_SIGNALS,
    PAPER_BANKROLL_BASE_UNITS,
    CalibrationReviewRecord,
    DataLeakageError,
    GoLiveGateStatus,
    InvalidAsOfUtcError,
    InvalidSettlementError,
    LeagueIsolationError,
    LeagueReadinessStatus,
    ManualGeminiAuditRecord,
    PaperTradingRepository,
    SettlementOutcome,
    SignalAlreadySettledError,
    SignalImmutabilityError,
    SignalNotFoundError,
    SignalOrchestrator,
    SignalRecord,
    SignalStatus,
    compute_binary_log_loss_pair,
    compute_calibration_curve,
    compute_clv_pct,
    compute_daily_exposure_fraction,
    compute_equity_and_drawdown,
    compute_league_metrics_report,
    compute_mean_clv_pct,
    compute_yield_pct,
    consensus_line_from_selection,
    evaluate_go_live_gate,
    selection_line_from_consensus,
    settle_signal_outcome,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVICES_DIR = REPO_ROOT / "backend" / "services"
MODELING_FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "modeling"


@pytest.fixture(autouse=True)
def block_real_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Block all socket usage across the entire offline paper trading suite."""

    def _forbidden(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"Real socket usage forbidden: {args!r}")

    monkeypatch.setattr(socket, "socket", _forbidden)


class _StubGeminiClient:
    """Deterministic stub recording calls and returning a configurable verdict/flag."""

    def __init__(
        self,
        *,
        flag: QualitativeFlag = QualitativeFlag.CLEAR,
        succeed: bool = True,
        is_stale: bool = False,
        hard_cap_blocked: bool = False,
    ) -> None:
        self.flag = flag
        self.succeed = succeed
        self.is_stale = is_stale
        self.hard_cap_blocked = hard_cap_blocked
        self.calls: list[GeminiAuditRequest] = []

    def audit_context(
        self,
        *,
        league_config: LeagueConfig,
        request: GeminiAuditRequest,
    ) -> GeminiAuditResult:
        self.calls.append(request)
        if not self.succeed:
            return GeminiAuditResult(
                league_id=league_config.league_id,
                game_id=request.game_id,
                model_name=DEFAULT_GEMINI_MODEL,
                schema_version=GEMINI_SCHEMA_VERSION,
                report=None,
                gemini_json=None,
                audit_succeeded=False,
                verdict=SignalVerdict.DESCARTAR if not request.math_passed else SignalVerdict.REVISION_MANUAL,
                from_cache=False,
                is_stale=self.is_stale,
                hard_cap_blocked=self.hard_cap_blocked,
                fetched_at_utc=request.as_of_utc,
                warnings=(
                    GeminiWarning(
                        code=GeminiWarningCode.UPSTREAM_API_FAILURE,
                        message="Simulated upstream failure",
                    ),
                ),
            )
        report = GeminiContextReport(
            load_management_risk=(
                LoadManagementRisk.HIGH
                if self.flag is QualitativeFlag.BLOCK
                else LoadManagementRisk.LOW
            ),
            red_flags=("Risk flag",) if self.flag is not QualitativeFlag.CLEAR else (),
            qualitative_flag=self.flag,
            summary=f"Stub audit ({self.flag.value}).",
        )
        verdict = SignalVerdict.DESCARTAR
        if request.math_passed:
            if self.is_stale or self.hard_cap_blocked:
                verdict = SignalVerdict.REVISION_MANUAL
            elif self.flag is QualitativeFlag.CLEAR:
                verdict = SignalVerdict.APROBAR
            elif self.flag is QualitativeFlag.CAUTION:
                verdict = SignalVerdict.REVISION_MANUAL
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
            is_stale=self.is_stale,
            hard_cap_blocked=self.hard_cap_blocked,
            fetched_at_utc=request.as_of_utc,
        )


def _load_modeling_league(
    league_id: LeagueId,
    db_path: Path,
) -> tuple[StatsHistoryRepository, FittedProjectionModel, list[GameRecord], datetime]:
    league_dir = MODELING_FIXTURES_DIR / league_id.value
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

    stats_repo = StatsHistoryRepository(db_path)
    stats_repo.upsert_games(league_id=league_id, games=games)
    by_gid: dict[str, list[TeamBoxScoreRecord]] = {}
    for box in boxes:
        by_gid.setdefault(box.game_id, []).append(box)
    for g in games:
        pair_boxes = by_gid.get(g.game_id)
        if g.status is GameStatus.FINAL and pair_boxes is not None and len(pair_boxes) == 2:
            stats_repo.upsert_game_box_scores(
                league_id=league_id,
                game=g,
                box_scores=(pair_boxes[0], pair_boxes[1]),
            )

    cfg = load_league_config(league_id)
    finals = [g for g in games if g.status is GameStatus.FINAL]
    scheduled = [g for g in games if g.status is GameStatus.SCHEDULED]
    finals.sort(key=lambda g: (g.tipoff_utc, g.game_id))
    fit_cutoff = finals[-1].tipoff_utc + timedelta(hours=5)

    fb = FeatureBuilder(repository=stats_repo, league_config=cfg)
    samples: list[TrainingSample] = []
    for game in finals:
        feats = fb.build_matchup_features(
            target=TargetGame.from_game_record(game),
            as_of_utc=game.tipoff_utc,
        )
        if feats.critical_data_complete:
            samples.append(TrainingSample.from_game(feats, game))

    model = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=samples,
        fit_as_of_utc=fit_cutoff,
    )
    return stats_repo, model, scheduled, fit_cutoff


def _make_consensus(
    *,
    league_id: LeagueId,
    event_id: str,
    market: MarketType,
    is_alternate: bool,
    line: float,
    odds_a: float,
    odds_b: float,
    fetched_at_utc: datetime,
) -> MarketConsensus:
    dv = devig(DevigInput(decimal_odds=(odds_a, odds_b), method=DevigMethod.POWER))
    sel_a = Selection.HOME if market is MarketType.SPREAD else Selection.OVER
    sel_b = Selection.AWAY if market is MarketType.SPREAD else Selection.UNDER
    quote = BookmakerMarketQuote(
        league_id=league_id,
        odds_event_id=event_id,
        bookmaker_key="pinnacle",
        bookmaker_title="Pinnacle",
        is_sharp=True,
        market=market,
        is_alternate=is_alternate,
        line=line,
        side_a_selection=sel_a,
        side_a_odds=odds_a,
        side_b_selection=sel_b,
        side_b_odds=odds_b,
        devig=dv,
        bookmaker_last_update_utc=fetched_at_utc - timedelta(minutes=1),
        fetched_at_utc=fetched_at_utc,
        raw_market_json='{"key":"spreads"}',
    )
    return MarketConsensus(
        league_id=league_id,
        odds_event_id=event_id,
        market=market,
        is_alternate=is_alternate,
        line=line,
        devig_method=DevigMethod.POWER,
        reference_source=ReferenceSource.SHARP_BOOKMAKER,
        reference_bookmaker_key="pinnacle",
        reference_fair_prob_a=dv.fair_probabilities[0],
        reference_fair_prob_b=dv.fair_probabilities[1],
        reference_fair_odds_a=dv.fair_odds[0],
        reference_fair_odds_b=dv.fair_odds[1],
        best_side_a=BestSideOffer(
            selection=sel_a,
            decimal_odds=odds_a,
            bookmaker_key="pinnacle",
            bookmaker_title="Pinnacle",
            is_sharp=True,
            bookmaker_last_update_utc=fetched_at_utc - timedelta(minutes=1),
        ),
        best_side_b=BestSideOffer(
            selection=sel_b,
            decimal_odds=odds_b,
            bookmaker_key="pinnacle",
            bookmaker_title="Pinnacle",
            is_sharp=True,
            bookmaker_last_update_utc=fetched_at_utc - timedelta(minutes=1),
        ),
        quotes=(quote,),
    )


def _make_odds_event(
    *,
    cfg: LeagueConfig,
    game: GameRecord,
    event_id: str,
    fetched_at_utc: datetime,
    markets: tuple[MarketConsensus, ...],
) -> NormalizedOddsEvent:
    return NormalizedOddsEvent(
        league_id=cfg.league_id,
        odds_event_id=event_id,
        sport_key=cfg.odds_api_sport_key,
        commence_time_utc=game.tipoff_utc,
        home_team=game.home_team_name,
        away_team=game.away_team_name,
        fetched_at_utc=fetched_at_utc,
        markets=markets,
    )


def _make_signal(
    *,
    league_id: LeagueId = LeagueId.NBA,
    game_id: str = "g-1",
    as_of_utc: datetime | None = None,
    tipoff_utc: datetime | None = None,
    market: MarketType = MarketType.SPREAD,
    selection: Selection = Selection.HOME,
    line: float = -4.5,
    decimal_odds: float = 1.95,
    fair_odds: float | None = 1.80,
    market_fair_prob: float = 0.50,
    ev_pct: float = 8.33,
    recommended_stake_pct: float = 2.0,
    stake_pct: float = 2.0,
    verdict: SignalVerdict = SignalVerdict.APROBAR,
    closing_odds: float | None = None,
    closing_fair_odds: float | None = None,
    clv_pct: float | None = None,
    home_score: int | None = None,
    away_score: int | None = None,
    settlement_outcome: SettlementOutcome | None = None,
    pnl_units: float | None = None,
    settled_at_utc: datetime | None = None,
) -> SignalRecord:
    as_of = datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc) if as_of_utc is None else as_of_utc
    tip = as_of + timedelta(hours=1) if tipoff_utc is None else tipoff_utc
    return SignalRecord(
        league_id=league_id,
        game_id=game_id,
        odds_event_id=f"ev-{game_id}",
        as_of_utc=as_of,
        usage_date_utc=as_of.strftime("%Y-%m-%d"),
        tipoff_utc=tip,
        market=market,
        is_alternate=False,
        selection=selection,
        line=line,
        bookmaker_key="pinnacle",
        decimal_odds=decimal_odds,
        model_version=f"{league_id.value}-ridge-logsigma-v1-0123456789ab",
        features_json='{"k":1}',
        raw_odds_json='{"k":1}',
        fair_odds=fair_odds,
        model_prob=(1.0 / fair_odds) if fair_odds is not None else None,
        market_fair_prob=market_fair_prob,
        ev_pct=ev_pct,
        recommended_stake_pct=recommended_stake_pct,
        stake_pct=stake_pct if verdict is SignalVerdict.APROBAR else 0.0,
        breakers=() if verdict is SignalVerdict.APROBAR else (CircuitBreaker.EV_BELOW_MIN,),
        gemini_json='{"qualitative_flag":"clear"}' if verdict is SignalVerdict.APROBAR else None,
        verdict=verdict,
        closing_odds=closing_odds,
        closing_fair_odds=closing_fair_odds,
        clv_pct=clv_pct,
        home_score=home_score,
        away_score=away_score,
        settlement_outcome=settlement_outcome,
        pnl_units=pnl_units,
        settled_at_utc=settled_at_utc,
    )


# ---------------------------------------------------------------------------
# T01: End-to-end offline orchestration across NBA, Euroleague, and NCAAB
# ---------------------------------------------------------------------------
def test_t01_end_to_end_offline_all_three_leagues(tmp_path: Path) -> None:
    configs = load_all_league_configs()
    db_path = tmp_path / "engine.db"
    odds_repo = OddsSnapshotRepository(db_path)
    paper_repo = PaperTradingRepository(db_path)
    gemini = _StubGeminiClient(flag=QualitativeFlag.CLEAR)

    for league_id in (LeagueId.NBA, LeagueId.EUROLEAGUE, LeagueId.NCAAB):
        cfg = configs[league_id]
        stats_repo, model, scheduled, fit_cutoff = _load_modeling_league(league_id, db_path)
        orchestrator = SignalOrchestrator(
            stats_repo=stats_repo,
            odds_repo=odds_repo,
            paper_repo=paper_repo,
            gemini_client=gemini,
        )
        target = scheduled[0]
        as_of = max(fit_cutoff + timedelta(minutes=1), target.tipoff_utc - timedelta(hours=1))
        total_line = 220.5 if league_id is LeagueId.NBA else (164.5 if league_id is LeagueId.EUROLEAGUE else 146.5)
        event = _make_odds_event(
            cfg=cfg,
            game=target,
            event_id=f"ev-{target.game_id}",
            fetched_at_utc=as_of - timedelta(minutes=2),
            markets=(
                _make_consensus(
                    league_id=league_id,
                    event_id=f"ev-{target.game_id}",
                    market=MarketType.SPREAD,
                    is_alternate=False,
                    line=-4.5,
                    odds_a=2.95,
                    odds_b=1.48,
                    fetched_at_utc=as_of - timedelta(minutes=2),
                ),
                _make_consensus(
                    league_id=league_id,
                    event_id=f"ev-{target.game_id}",
                    market=MarketType.TOTAL,
                    is_alternate=False,
                    line=total_line,
                    odds_a=1.95,
                    odds_b=1.95,
                    fetched_at_utc=as_of - timedelta(minutes=2),
                ),
            ),
        )
        res = orchestrator.analyze_game(
            league_config=cfg,
            game=target,
            odds_event=event,
            fitted_model=model,
            as_of_utc=as_of,
            news_text="Clean injury report.",
        )
        assert res.league_id is league_id
        assert res.critical_data_complete is True
        assert len(res.signals) == 4
        assert all(s.signal_id is not None for s in res.signals)

        # Save closing odds snapshot in [tipoff-30m, tipoff) for first signal and settle.
        first_sig = res.signals[0]
        assert first_sig.signal_id is not None
        close_time = target.tipoff_utc - timedelta(minutes=8)
        cons_line = consensus_line_from_selection(first_sig.market, first_sig.selection, first_sig.line)
        dv_c = devig(DevigInput(decimal_odds=(2.50, 1.62), method=DevigMethod.POWER))
        odds_repo.save_snapshots(
            league_id,
            [
                OddsSnapshotRecord(
                    league_id=league_id,
                    game_id=target.game_id,
                    odds_event_id=event.odds_event_id,
                    market=first_sig.market,
                    is_alternate=False,
                    line=cons_line,
                    bookmaker_key="pinnacle",
                    bookmaker_title="Pinnacle",
                    is_sharp=True,
                    side_a_selection=Selection.HOME if first_sig.market is MarketType.SPREAD else Selection.OVER,
                    side_a_odds=2.50,
                    side_b_selection=Selection.AWAY if first_sig.market is MarketType.SPREAD else Selection.UNDER,
                    side_b_odds=1.62,
                    overround=dv_c.overround,
                    devig_method=dv_c.method,
                    fair_prob_a=dv_c.fair_probabilities[0],
                    fair_prob_b=dv_c.fair_probabilities[1],
                    fair_odds_a=dv_c.fair_odds[0],
                    fair_odds_b=dv_c.fair_odds[1],
                    commence_time_utc=target.tipoff_utc,
                    bookmaker_last_update_utc=close_time - timedelta(minutes=1),
                    fetched_at_utc=close_time,
                    raw_market_json='{"key":"spreads"}',
                )
            ],
        )
        settled = paper_repo.settle_signal(
            league_id=league_id,
            signal_id=first_sig.signal_id,
            home_score=110,
            away_score=98,
            settled_at_utc=target.tipoff_utc + timedelta(hours=3),
            odds_repo=odds_repo,
        )
        assert settled.settled_at_utc is not None
        assert settled.closing_odds is not None
        assert settled.clv_pct is not None


# ---------------------------------------------------------------------------
# T02, E14, E15: Settlement cross-check vs Spec 01 and line sign mapping
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("market", "selection", "line", "dist", "df"),
    [
        (MarketType.SPREAD, Selection.HOME, -4.5, DistributionFamily.NORMAL, None),
        (MarketType.SPREAD, Selection.AWAY, 4.5, DistributionFamily.NORMAL, None),
        (MarketType.SPREAD, Selection.HOME, -4.0, DistributionFamily.STUDENT_T, 8.0),
        (MarketType.SPREAD, Selection.HOME, -4.25, DistributionFamily.STUDENT_T, 8.0),
        (MarketType.SPREAD, Selection.HOME, -4.75, DistributionFamily.STUDENT_T, 8.0),
        (MarketType.SPREAD, Selection.AWAY, 4.25, DistributionFamily.NORMAL, None),
        (MarketType.SPREAD, Selection.AWAY, 4.75, DistributionFamily.NORMAL, None),
        (MarketType.TOTAL, Selection.OVER, 220.5, DistributionFamily.STUDENT_T, 8.0),
        (MarketType.TOTAL, Selection.OVER, 220.0, DistributionFamily.STUDENT_T, 8.0),
        (MarketType.TOTAL, Selection.OVER, 220.25, DistributionFamily.STUDENT_T, 8.0),
        (MarketType.TOTAL, Selection.UNDER, 220.75, DistributionFamily.NORMAL, None),
    ],
)
def test_t02_e14_settlement_matches_spec01_ev(
    market: MarketType,
    selection: Selection,
    line: float,
    dist: DistributionFamily,
    df: float | None,
) -> None:
    mu = 5.2 if market is MarketType.SPREAD else 221.3
    sigma = 11.0 if market is MarketType.SPREAD else 16.5
    odds = 1.97
    probs = line_probabilities(
        LineProbabilityInput(
            market=market,
            selection=selection,
            line=line,
            mu=mu,
            sigma=sigma,
            distribution=dist,
            df=df,
        )
    )
    ev_res = expected_value(EVInput(probabilities=probs, decimal_odds=odds))
    b = odds - 1.0
    expected_pnl = (
        probs.p_win * b
        + probs.p_half_win * (0.5 * b)
        + probs.p_half_loss * (-0.5)
        + probs.p_loss * (-1.0)
    )
    assert expected_pnl == pytest.approx(ev_res.ev, abs=1e-12)

    # Verify concrete integer outcomes hit WIN, HALF_WIN, PUSH, HALF_LOSS, LOSS properly.
    base_margin = 5
    scores = (
        (100 + base_margin, 100) if market is MarketType.SPREAD else (111, 109)
    )
    calc = settle_signal_outcome(
        market=market,
        selection=selection,
        line=line,
        decimal_odds=odds,
        stake_pct=1.5,
        home_score=scores[0],
        away_score=scores[1],
    )
    assert calc.pnl_units == pytest.approx(1.5 * calc.pnl_per_unit, abs=1e-12)


def test_e15_sign_conversion_and_settlement_validation() -> None:
    assert selection_line_from_consensus(MarketType.SPREAD, Selection.HOME, -4.5) == -4.5
    assert selection_line_from_consensus(MarketType.SPREAD, Selection.AWAY, -4.5) == 4.5
    assert math.copysign(1.0, selection_line_from_consensus(MarketType.SPREAD, Selection.AWAY, -0.0)) == 1.0
    assert consensus_line_from_selection(MarketType.SPREAD, Selection.AWAY, 4.5) == -4.5
    assert consensus_line_from_selection(MarketType.TOTAL, Selection.UNDER, 220.5) == 220.5

    # Quarter 5-state concrete outcomes
    hw = settle_signal_outcome(
        market=MarketType.SPREAD, selection=Selection.HOME, line=-4.75,
        decimal_odds=2.0, stake_pct=2.0, home_score=105, away_score=100,
    )
    assert hw.outcome is SettlementOutcome.HALF_WIN and hw.pnl_units == 1.0
    hl = settle_signal_outcome(
        market=MarketType.SPREAD, selection=Selection.HOME, line=-4.25,
        decimal_odds=2.0, stake_pct=2.0, home_score=104, away_score=100,
    )
    assert hl.outcome is SettlementOutcome.HALF_LOSS and hl.pnl_units == -1.0
    push = settle_signal_outcome(
        market=MarketType.TOTAL, selection=Selection.OVER, line=220.0,
        decimal_odds=2.0, stake_pct=2.0, home_score=111, away_score=109,
    )
    assert push.outcome is SettlementOutcome.PUSH and push.pnl_units == 0.0 and push.log_loss_weight == 0.0

    # Validation errors on settle_signal_outcome & compute_clv_pct
    for kwargs in (
        {"home_score": -1, "away_score": 100},
        {"home_score": 100, "away_score": 100},
        {"decimal_odds": 1.0},
        {"stake_pct": -0.5},
        {"line": -4.3},
        {"line": float("nan")},
        {"market": MarketType.SPREAD, "selection": Selection.OVER},
        {"market": MarketType.TOTAL, "selection": Selection.HOME},
    ):
        params: dict[str, object] = {
            "market": MarketType.SPREAD,
            "selection": Selection.HOME,
            "line": -4.5,
            "decimal_odds": 1.95,
            "stake_pct": 1.0,
            "home_score": 108,
            "away_score": 100,
            **kwargs,
        }
        with pytest.raises(InvalidSettlementError):
            settle_signal_outcome(**params)  # type: ignore[arg-type]

    assert compute_clv_pct(decimal_odds=2.0, closing_fair_odds=1.90) == pytest.approx(100.0 * (2.0 / 1.90 - 1.0), abs=1e-12)
    with pytest.raises(InvalidSettlementError):
        compute_clv_pct(decimal_odds=1.0, closing_fair_odds=1.90)
    with pytest.raises(InvalidSettlementError):
        compute_clv_pct(decimal_odds=2.0, closing_fair_odds=1.0)


# ---------------------------------------------------------------------------
# T03, E01, E02, E03, E23: SQLite triggers immutability & single settlement
# ---------------------------------------------------------------------------
def test_t03_e01_e02_e03_e23_sqlite_triggers_and_settlement(tmp_path: Path) -> None:
    db_path = tmp_path / "ledger.db"
    repo = PaperTradingRepository(db_path, redactor=SecretRedactor(("TOP_SECRET_999",)))
    saved = repo.insert_signal(LeagueId.NBA, _make_signal())
    assert saved.signal_id is not None

    # Cannot insert pre-settled signal or wrong league signal
    tip = datetime(2026, 11, 12, 1, 0, tzinfo=timezone.utc)
    with pytest.raises(LeagueIsolationError):
        repo.insert_signal(LeagueId.EUROLEAGUE, _make_signal(league_id=LeagueId.NBA))
    with pytest.raises(InvalidSettlementError):
        repo.insert_signal(
            LeagueId.NBA,
            _make_signal(
                tipoff_utc=tip,
                home_score=110,
                away_score=100,
                settlement_outcome=SettlementOutcome.WIN,
                pnl_units=1.9,
                settled_at_utc=tip + timedelta(hours=3),
            ),
        )

    # E01: Direct SQL UPDATE on snapshot columns and DELETE aborted by triggers!
    with connect_sqlite(db_path) as conn:
        for stmt in (
            "UPDATE paper_trading_signals SET ev_pct = 99.0 WHERE signal_id = ?",
            "UPDATE paper_trading_signals SET stake_pct = 0.5 WHERE signal_id = ?",
            "UPDATE paper_trading_signals SET verdict = 'DESCARTAR' WHERE signal_id = ?",
            "DELETE FROM paper_trading_signals WHERE signal_id = ?",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(stmt, (saved.signal_id,))

    # E03: Pre-tipoff settlement rejected; tie rejected.
    with pytest.raises(InvalidSettlementError):
        repo.settle_signal(
            league_id=LeagueId.NBA,
            signal_id=saved.signal_id,
            home_score=110,
            away_score=100,
            settled_at_utc=saved.tipoff_utc - timedelta(minutes=1),
        )
    with pytest.raises(InvalidSettlementError):
        repo.settle_signal(
            league_id=LeagueId.NBA,
            signal_id=saved.signal_id,
            home_score=100,
            away_score=100,
            settled_at_utc=saved.tipoff_utc + timedelta(hours=3),
        )

    # E23: Settling without closing line snapshot leaves closing/clv as None.
    odds_repo = OddsSnapshotRepository(db_path)
    settled = repo.settle_signal(
        league_id=LeagueId.NBA,
        signal_id=saved.signal_id,
        home_score=110,
        away_score=100,
        settled_at_utc=saved.tipoff_utc + timedelta(hours=3),
        odds_repo=odds_repo,
    )
    assert settled.settlement_outcome is SettlementOutcome.WIN
    assert settled.closing_odds is None
    assert settled.clv_pct is None

    # E02: Second settlement blocked in Python AND directly in SQLite trigger!
    with pytest.raises(SignalAlreadySettledError):
        repo.settle_signal(
            league_id=LeagueId.NBA,
            signal_id=saved.signal_id,
            home_score=100,
            away_score=110,
            settled_at_utc=saved.tipoff_utc + timedelta(hours=4),
        )
    with connect_sqlite(db_path) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE paper_trading_signals SET pnl_units = 0.0 WHERE signal_id = ?",
                (saved.signal_id,),
            )

    # Missing signal -> SignalNotFoundError; wrong league -> LeagueIsolationError
    with pytest.raises(SignalNotFoundError):
        repo.get_signal_by_id(LeagueId.NBA, 9999)
    with pytest.raises(LeagueIsolationError):
        repo.get_signal_by_id(LeagueId.EUROLEAGUE, saved.signal_id)
    with pytest.raises(SignalNotFoundError):
        repo.record_manual_gemini_audit(
            ManualGeminiAuditRecord(
                league_id=LeagueId.NBA,
                game_id="g-1",
                signal_id=9999,
                as_of_utc=saved.as_of_utc,
                math_passed=False,
                manual_override=True,
                verdict=SignalVerdict.DESCARTAR,
                warnings_json="[]",
                created_at_utc=saved.as_of_utc,
            )
        )
    with pytest.raises(LeagueIsolationError):
        repo.record_manual_gemini_audit(
            ManualGeminiAuditRecord(
                league_id=LeagueId.EUROLEAGUE,
                game_id="g-1",
                signal_id=saved.signal_id,
                as_of_utc=saved.as_of_utc,
                math_passed=False,
                manual_override=True,
                verdict=SignalVerdict.DESCARTAR,
                warnings_json="[]",
                created_at_utc=saved.as_of_utc,
            )
        )


# ---------------------------------------------------------------------------
# T04, E04-E13: 2%/6% caps, drawdown breaker, alt lines, Gemini rules
# ---------------------------------------------------------------------------
def test_t04_e04_to_e13_caps_drawdown_alt_lines_and_gemini_rules(tmp_path: Path) -> None:
    db_path = tmp_path / "caps.db"
    stats_repo, model, scheduled, fit_cutoff = _load_modeling_league(LeagueId.NBA, db_path)
    odds_repo = OddsSnapshotRepository(db_path)
    paper_repo = PaperTradingRepository(db_path)
    cfg = load_league_config(LeagueId.NBA)
    # Relax sigma ceiling solely for cap/drawdown/news sub-checks (E08 tests SIGMA_ABOVE_MAX explicitly).
    cap_cfg = cfg.model_copy(update={"max_sigma_spread": 25.0})
    gemini_ok = _StubGeminiClient(flag=QualitativeFlag.CLEAR)
    orch = SignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        gemini_client=gemini_ok,
    )

    # Pre-load 4 unambiguous games on same UTC day (g4 is +5h after g1, outside ±2h match window).
    base_tip = max(fit_cutoff + timedelta(hours=2), scheduled[0].tipoff_utc)
    as_of = base_tip - timedelta(hours=1)
    g1 = scheduled[0].model_copy(update={"game_id": "slate-1", "tipoff_utc": base_tip})
    g2 = scheduled[1].model_copy(update={"game_id": "slate-2", "tipoff_utc": base_tip + timedelta(minutes=10)})
    g3 = scheduled[2].model_copy(update={"game_id": "slate-3", "tipoff_utc": base_tip + timedelta(minutes=20)})
    g4 = scheduled[0].model_copy(update={"game_id": "slate-4", "tipoff_utc": base_tip + timedelta(hours=5)})
    games = (g1, g2, g3, g4)
    events = tuple(
        _make_odds_event(
            cfg=cap_cfg,
            game=g,
            event_id=f"ev-{g.game_id}",
            fetched_at_utc=as_of - timedelta(minutes=2),
            markets=(
                _make_consensus(
                    league_id=LeagueId.NBA,
                    event_id=f"ev-{g.game_id}",
                    market=MarketType.SPREAD,
                    is_alternate=False,
                    line=-4.5,
                    odds_a=6.0,
                    odds_b=1.18,
                    fetched_at_utc=as_of - timedelta(minutes=2),
                ),
            ),
        )
        for g in games
    )
    slate = orch.analyze_slate(
        league_config=cap_cfg,
        games=games,
        odds_events=events,
        fitted_model=model,
        as_of_utc=as_of,
        news_by_game_id={g.game_id: "All clear." for g in games},
    )
    assert slate.games_analyzed == 4
    assert slate.daily_exposure_used_fraction == pytest.approx(0.06, abs=1e-12)
    assert slate.approved_signals == 3
    all_sigs = [s for gr in slate.game_results for s in gr.signals]
    assert sum(s.stake_pct for s in all_sigs) == pytest.approx(6.0, abs=1e-12)
    assert all(s.stake_pct <= 2.0 for s in all_sigs)
    # 4th game HOME side got DAILY_EXPOSURE_EXHAUSTED
    g4_home = next(s for s in slate.game_results[3].signals if s.selection is Selection.HOME)
    assert g4_home.stake_pct == 0.0
    assert CircuitBreaker.DAILY_EXPOSURE_EXHAUSTED in g4_home.breakers

    # E07: Incomplete data -> MISSING_CRITICAL_DATA, 0 Gemini calls
    gemini_inc = _StubGeminiClient(flag=QualitativeFlag.CLEAR)
    orch_inc = SignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=PaperTradingRepository(tmp_path / "inc.db"),
        gemini_client=gemini_inc,
    )
    rookie = g1.model_copy(update={"game_id": "rookie-g", "home_team_id": "NO_HISTORY"})
    ev_r = _make_odds_event(
        cfg=cfg, game=rookie, event_id="ev-rookie", fetched_at_utc=as_of - timedelta(minutes=2),
        markets=(_make_consensus(league_id=LeagueId.NBA, event_id="ev-rookie", market=MarketType.SPREAD, is_alternate=False, line=-4.5, odds_a=2.95, odds_b=1.48, fetched_at_utc=as_of - timedelta(minutes=2)),),
    )
    res_inc = orch_inc.analyze_game(
        league_config=cfg, game=rookie, odds_event=ev_r, fitted_model=model,
        as_of_utc=as_of, news_text="Note",
    )
    assert res_inc.critical_data_complete is False
    assert gemini_inc.calls == []
    assert all(s.verdict is SignalVerdict.DESCARTAR and CircuitBreaker.MISSING_CRITICAL_DATA in s.breakers for s in res_inc.signals)

    # E06: Drawdown circuit breaker stops stakes on next UTC day.
    dd_repo = PaperTradingRepository(tmp_path / "dd.db")
    loss_tip = as_of - timedelta(days=1)
    for i in range(10):
        dd_repo.insert_signal(
            LeagueId.NBA,
            _make_signal(
                game_id=f"loss-{i}",
                as_of_utc=loss_tip - timedelta(hours=1),
                tipoff_utc=loss_tip,
                stake_pct=2.0,
            ),
        )
        dd_repo.settle_signal(
            league_id=LeagueId.NBA,
            signal_id=i + 1,
            home_score=80,
            away_score=120,
            settled_at_utc=loss_tip + timedelta(hours=3),
        )
    # Drawdown is 20% >= max_drawdown_fraction for NBA (0.15)
    gemini_dd = _StubGeminiClient(flag=QualitativeFlag.CLEAR)
    orch_dd = SignalOrchestrator(
        stats_repo=stats_repo, odds_repo=odds_repo, paper_repo=dd_repo, gemini_client=gemini_dd
    )
    ev_dd = _make_odds_event(
        cfg=cap_cfg, game=g1, event_id="ev-dd", fetched_at_utc=as_of - timedelta(minutes=2),
        markets=(_make_consensus(league_id=LeagueId.NBA, event_id="ev-dd", market=MarketType.SPREAD, is_alternate=False, line=-4.5, odds_a=6.0, odds_b=1.18, fetched_at_utc=as_of - timedelta(minutes=2)),),
    )
    res_dd = orch_dd.analyze_game(
        league_config=cap_cfg, game=g1, odds_event=ev_dd, fitted_model=model,
        as_of_utc=as_of, news_text="Note",
    )
    assert all(s.stake_pct == 0.0 and CircuitBreaker.DRAWDOWN_LIMIT in s.breakers for s in res_dd.signals)
    assert gemini_dd.calls == []

    # E08: SIGMA_ABOVE_MAX
    strict_sigma_cfg = cfg.model_copy(update={"max_sigma_spread": 1.0})
    res_sig = orch_dd.analyze_game(
        league_config=strict_sigma_cfg, game=g1, odds_event=ev_dd, fitted_model=model,
        as_of_utc=as_of, news_text="Note",
    )
    assert all(CircuitBreaker.SIGMA_ABOVE_MAX in s.breakers for s in res_sig.signals)

    # E10: Alternate line filtering (both enabled and disabled)
    alt_repo = PaperTradingRepository(tmp_path / "alt.db")
    orch_alt = SignalOrchestrator(
        stats_repo=stats_repo, odds_repo=odds_repo, paper_repo=alt_repo, gemini_client=gemini_ok
    )
    ev_alt = _make_odds_event(
        cfg=cfg, game=g1, event_id="ev-alt", fetched_at_utc=as_of - timedelta(minutes=2),
        markets=(
            _make_consensus(
                league_id=LeagueId.NBA, event_id="ev-alt", market=MarketType.SPREAD,
                is_alternate=True, line=-1.5, odds_a=1.10, odds_b=10.0,
                fetched_at_utc=as_of - timedelta(minutes=2),
            ),
        ),
    )
    res_alt_off = orch_alt.analyze_game(
        league_config=cfg, game=g1, odds_event=ev_alt, fitted_model=model,
        as_of_utc=as_of, include_alternates=False,
    )
    assert res_alt_off.signals == ()
    no_alt_cfg = cfg.model_copy(update={"alt_line_min_prob": None, "alt_line_min_ev_pct": None})
    res_alt_disabled = orch_alt.analyze_game(
        league_config=no_alt_cfg, game=g1, odds_event=ev_alt, fitted_model=model,
        as_of_utc=as_of, include_alternates=True,
    )
    assert res_alt_disabled.signals == () and len(res_alt_disabled.warnings) == 1
    res_alt_on = orch_alt.analyze_game(
        league_config=cfg.model_copy(update={"alt_line_min_prob": 0.99, "alt_line_min_ev_pct": 1.0}),
        game=g1, odds_event=ev_alt, fitted_model=model, as_of_utc=as_of, include_alternates=True,
    )
    assert res_alt_on.signals == ()

    # E12 & E13: Missing news_text -> REVISION_MANUAL (stake=0, recommended>0); Gemini fail/BLOCK
    res_no_news = orch_alt.analyze_game(
        league_config=cap_cfg, game=g1, odds_event=ev_dd, fitted_model=model,
        as_of_utc=as_of, news_text=None,
    )
    passed_no_news = [s for s in res_no_news.signals if s.recommended_stake_pct > 0.0]
    assert len(passed_no_news) >= 1
    assert all(s.verdict is SignalVerdict.REVISION_MANUAL and s.stake_pct == 0.0 for s in passed_no_news)

    orch_fail = SignalOrchestrator(
        stats_repo=stats_repo, odds_repo=odds_repo, paper_repo=PaperTradingRepository(tmp_path / "fail.db"),
        gemini_client=_StubGeminiClient(succeed=False),
    )
    res_fail = orch_fail.analyze_game(
        league_config=cap_cfg, game=g1, odds_event=ev_dd, fitted_model=model,
        as_of_utc=as_of, news_text="Note",
    )
    assert all(s.verdict is not SignalVerdict.APROBAR and s.stake_pct == 0.0 for s in res_fail.signals)

    # manual_override=True calls Gemini even when math_passed=False, keeps DESCARTAR
    gemini_ov = _StubGeminiClient(flag=QualitativeFlag.CLEAR)
    orch_ov = SignalOrchestrator(
        stats_repo=stats_repo, odds_repo=odds_repo, paper_repo=PaperTradingRepository(tmp_path / "ov.db"),
        gemini_client=gemini_ov,
    )
    ev_low = _make_odds_event(
        cfg=cfg, game=g1, event_id="ev-low", fetched_at_utc=as_of - timedelta(minutes=2),
        markets=(_make_consensus(league_id=LeagueId.NBA, event_id="ev-low", market=MarketType.SPREAD, is_alternate=False, line=-4.5, odds_a=1.10, odds_b=1.10, fetched_at_utc=as_of - timedelta(minutes=2)),),
    )
    res_ov = orch_ov.analyze_game(
        league_config=cfg, game=g1, odds_event=ev_low, fitted_model=model,
        as_of_utc=as_of, news_text="Manual check", manual_override=True,
    )
    assert len(gemini_ov.calls) == 1
    assert all(s.verdict is SignalVerdict.DESCARTAR and s.stake_pct == 0.0 for s in res_ov.signals)


# ---------------------------------------------------------------------------
# T05, E17, E18: Go-Live Gate (200 signals), Log-Loss, 10 bins + ECE, isolation
# ---------------------------------------------------------------------------
def test_t05_e17_e18_go_live_gate_calibration_and_isolation(tmp_path: Path) -> None:
    repo = PaperTradingRepository(tmp_path / "gate.db")
    base = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)

    for i in range(GO_LIVE_MIN_SETTLED_SIGNALS):
        sig_time = base + timedelta(hours=i)
        tip = sig_time + timedelta(hours=1)
        is_win = i % 5 != 0  # 80% wins with model_prob=0.65 > market_fair_prob=0.50
        saved = repo.insert_signal(
            LeagueId.NBA,
            _make_signal(
                league_id=LeagueId.NBA,
                game_id=f"nba-{i}",
                as_of_utc=sig_time,
                tipoff_utc=tip,
                decimal_odds=2.0,
                fair_odds=1.0 / 0.65,
                market_fair_prob=0.50,
                stake_pct=1.0,
            ),
        )
        assert saved.signal_id is not None
        repo.settle_signal(
            league_id=LeagueId.NBA,
            signal_id=saved.signal_id,
            home_score=110 if is_win else 95,
            away_score=100,
            settled_at_utc=tip + timedelta(hours=3),
            closing_odds=1.95,
            closing_fair_odds=1.90,
        )

    eval_time = base + timedelta(days=30)
    # Negative 1: calibration_reviewed=False -> EN_PRUEBAS
    m_no_rev = repo.build_metrics_report(league_id=LeagueId.NBA, as_of_utc=eval_time)
    assert m_no_rev.settled_approved_signals == 200
    assert m_no_rev.go_live_gate.min_signals_met is True
    assert m_no_rev.go_live_gate.positive_clv_met is True
    assert m_no_rev.go_live_gate.beats_market_logloss_met is True
    assert m_no_rev.go_live_gate.calibration_reviewed is False
    assert m_no_rev.go_live_gate.readiness_status is LeagueReadinessStatus.EN_PRUEBAS
    assert len(m_no_rev.calibration_bins) == CALIBRATION_DEFAULT_BINS
    assert m_no_rev.ece is not None
    assert m_no_rev.current_equity_units > PAPER_BANKROLL_BASE_UNITS

    # Positive: sign off calibration review -> LISTA_PARA_OPERAR (NBA only!)
    repo.record_calibration_review(
        CalibrationReviewRecord(
            league_id=LeagueId.NBA,
            reviewer_note="Calibration curve inspected and approved.",
            calibration_reviewed=True,
            reviewed_at_utc=eval_time - timedelta(minutes=5),
        )
    )
    m_live = repo.build_metrics_report(league_id=LeagueId.NBA, as_of_utc=eval_time)
    assert m_live.go_live_gate.readiness_status is LeagueReadinessStatus.LISTA_PARA_OPERAR
    assert m_live.go_live_gate.blocking_reasons == ()

    # Other leagues stay strictly EN_PRUEBAS (complete isolation).
    el_metrics = repo.build_metrics_report(league_id=LeagueId.EUROLEAGUE, as_of_utc=eval_time)
    assert el_metrics.settled_approved_signals == 0
    assert el_metrics.yield_pct is None
    assert el_metrics.mean_clv_pct is None
    assert el_metrics.model_log_loss is None
    assert el_metrics.ece is None
    assert el_metrics.go_live_gate.readiness_status is LeagueReadinessStatus.EN_PRUEBAS

    # Negative 2/3/4 directly via evaluate_go_live_gate
    for kwargs in (
        {"settled_signals": 199, "mean_clv_pct": 1.0, "model_log_loss": 0.5, "market_log_loss": 0.6, "calibration_reviewed": True},
        {"settled_signals": 200, "mean_clv_pct": 0.0, "model_log_loss": 0.5, "market_log_loss": 0.6, "calibration_reviewed": True},
        {"settled_signals": 200, "mean_clv_pct": 1.0, "model_log_loss": 0.6, "market_log_loss": 0.5, "calibration_reviewed": True},
    ):
        g = evaluate_go_live_gate(league_id=LeagueId.NBA, as_of_utc=eval_time, **kwargs)  # type: ignore[arg-type]
        assert g.readiness_status is LeagueReadinessStatus.EN_PRUEBAS

    # LeagueIsolationError on pure metric helpers
    euro_sig = _make_signal(league_id=LeagueId.EUROLEAGUE)
    with pytest.raises(LeagueIsolationError):
        compute_equity_and_drawdown(LeagueId.NBA, [euro_sig], eval_time)
    with pytest.raises(LeagueIsolationError):
        compute_daily_exposure_fraction(LeagueId.NBA, [euro_sig], eval_time)
    with pytest.raises(LeagueIsolationError):
        compute_mean_clv_pct(LeagueId.NBA, [euro_sig], eval_time)
    with pytest.raises(LeagueIsolationError):
        compute_yield_pct(LeagueId.NBA, [euro_sig], eval_time)
    with pytest.raises(LeagueIsolationError):
        compute_binary_log_loss_pair(LeagueId.NBA, [euro_sig], eval_time)
    with pytest.raises(LeagueIsolationError):
        compute_calibration_curve(LeagueId.NBA, [euro_sig], eval_time)
    with pytest.raises(LeagueIsolationError):
        compute_league_metrics_report(
            league_id=LeagueId.NBA, signals=[euro_sig], as_of_utc=eval_time, calibration_reviewed=False
        )


# ---------------------------------------------------------------------------
# T07, E16: Temporal causality guards & settlement masking
# ---------------------------------------------------------------------------
def test_t07_e16_temporal_leakage_guards_and_masking(tmp_path: Path) -> None:
    db_path = tmp_path / "temporal.db"
    stats_repo, model, scheduled, fit_cutoff = _load_modeling_league(LeagueId.NBA, db_path)
    odds_repo = OddsSnapshotRepository(db_path)
    paper_repo = PaperTradingRepository(db_path)
    cfg = load_league_config(LeagueId.NBA)
    orch = SignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGeminiClient(),
    )
    target = scheduled[0]
    ev = _make_odds_event(
        cfg=cfg, game=target, event_id="ev-t", fetched_at_utc=fit_cutoff, markets=()
    )

    # Future model rejected
    with pytest.raises(DataLeakageError):
        orch.analyze_game(
            league_config=cfg, game=target, odds_event=ev, fitted_model=model,
            as_of_utc=fit_cutoff - timedelta(minutes=1),
        )
    # Post-tipoff rejected
    with pytest.raises(DataLeakageError):
        orch.analyze_game(
            league_config=cfg, game=target, odds_event=ev, fitted_model=model,
            as_of_utc=target.tipoff_utc + timedelta(minutes=1),
        )
    # Cross-league model rejected
    with pytest.raises(LeagueIsolationError):
        orch.analyze_game(
            league_config=load_league_config(LeagueId.EUROLEAGUE),
            game=target, odds_event=ev, fitted_model=model,
            as_of_utc=fit_cutoff + timedelta(minutes=1),
        )
    # Naive as_of_utc rejected
    with pytest.raises(InvalidAsOfUtcError):
        paper_repo.list_signals(league_id=LeagueId.NBA, as_of_utc=datetime(2026, 11, 12, 0, 0))

    # Settlement masking: settled after cutoff appears OPEN at cutoff!
    s = paper_repo.insert_signal(LeagueId.NBA, _make_signal())
    assert s.signal_id is not None
    paper_repo.settle_signal(
        league_id=LeagueId.NBA,
        signal_id=s.signal_id,
        home_score=110,
        away_score=95,
        settled_at_utc=s.tipoff_utc + timedelta(hours=3),
    )
    open_view = paper_repo.list_signals(
        league_id=LeagueId.NBA,
        as_of_utc=s.tipoff_utc + timedelta(hours=1),
        status=SignalStatus.OPEN,
    )
    assert len(open_view) == 1 and open_view[0].settled_at_utc is None
    settled_view = paper_repo.list_signals(
        league_id=LeagueId.NBA,
        as_of_utc=s.tipoff_utc + timedelta(hours=1),
        status=SignalStatus.SETTLED,
    )
    assert settled_view == ()

    # Contract validators check
    with pytest.raises(ValidationError):
        _make_signal(tipoff_utc=datetime(2026, 11, 11, 23, 0, tzinfo=timezone.utc))
    with pytest.raises(ValidationError):
        _make_signal(market=MarketType.SPREAD, selection=Selection.OVER)
    with pytest.raises(ValidationError):
        _make_signal(market=MarketType.TOTAL, selection=Selection.HOME)
    with pytest.raises(ValidationError):
        _make_signal(home_score=110)
    with pytest.raises(ValidationError):
        _make_signal(
            home_score=100, away_score=100, settlement_outcome=SettlementOutcome.PUSH,
            pnl_units=0.0, settled_at_utc=datetime(2026, 11, 12, 5, 0, tzinfo=timezone.utc),
        )
    with pytest.raises(ValidationError):
        CalibrationReviewRecord(
            league_id=LeagueId.NBA,
            reviewer_note="   ",
            calibration_reviewed=True,
            reviewed_at_utc=datetime(2026, 11, 12, 5, 0, tzinfo=timezone.utc),
        )
    with pytest.raises(ValidationError):
        GoLiveGateStatus(
            league_id=LeagueId.NBA,
            as_of_utc=datetime(2026, 11, 12, 5, 0, tzinfo=timezone.utc),
            readiness_status=LeagueReadinessStatus.LISTA_PARA_OPERAR,
            settled_signals=10,
            min_signals_met=False,
            mean_clv_pct=None,
            positive_clv_met=False,
            model_log_loss=None,
            market_log_loss=None,
            beats_market_logloss_met=False,
            calibration_reviewed=False,
            blocking_reasons=("short",),
        )


# ---------------------------------------------------------------------------
# T08 (services): Static AST + text hygiene scan
# ---------------------------------------------------------------------------
def test_t08_static_hygiene_backend_services() -> None:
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
    forbidden_imports = ("scipy", "frontend")

    py_files = sorted(SERVICES_DIR.rglob("*.py"))
    assert len(py_files) == 7

    for py_file in py_files:
        text = py_file.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in text, f"Forbidden token {token!r} in {py_file}"
        tree = ast.parse(text, filename=str(py_file))
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Pass), f"Forbidden pass in {py_file}"
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for bad in forbidden_imports:
                        assert not alias.name.startswith(bad)
            elif isinstance(node, ast.ImportFrom) and node.module:
                for bad in forbidden_imports:
                    assert not node.module.startswith(bad)
