"""Offline verification suite for Spec 16 — quality gates, spread cap, pick limit, tail metrics, sharp floor (T03, E06-E12)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
import math
from pathlib import Path
import socket
from typing import Any

import pytest

from backend.adapters import (
    EnvSettings,
    ExternalProvider,
    GameRecord,
    GameStatus,
    SQLiteCacheStore,
    StatsHistoryRepository,
    TeamBoxScoreRecord,
    parse_utc_iso,
)
from backend.core_math import (
    DevigInput,
    DevigMethod,
    MarketType,
    Selection,
    devig,
)
from backend.gemini import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_SCHEMA_VERSION,
    GeminiAuditRequest,
    GeminiAuditResult,
    GeminiContextReport,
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
from backend.pipeline import (
    DEFAULT_HIGH_PROB_POLICIES,
    DEFAULT_LEAGUE_SANITY_POLICIES,
    AnalyzeHighProbRequest,
    GuardedSignalOrchestrator,
    LeagueInjuriesSnapshot,
    MarketGateMode,
    PerGameCapStatus,
    SanityGuardAudit,
    analyze_high_prob_alternates,
    evaluate_market_blend,
    main,
)
from backend.services import PaperTradingRepository, SignalRecord

REPO_ROOT = Path(__file__).resolve().parents[1]
MODELING_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "modeling"


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in Spec 16 gate tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


class _StubGemini:
    def __init__(self, flag: QualitativeFlag = QualitativeFlag.CLEAR) -> None:
        self.flag = flag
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
            red_flags=("flag",) if self.flag is QualitativeFlag.BLOCK else (),
            qualitative_flag=self.flag,
            summary=f"Audit {self.flag.value}",
        )
        verdict = (
            SignalVerdict.DESCARTAR
            if self.flag is QualitativeFlag.BLOCK or not request.math_passed
            else (
                SignalVerdict.APROBAR
                if self.flag is QualitativeFlag.CLEAR
                else SignalVerdict.REVISION_MANUAL
            )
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
            warnings=(),
        )


class _FreshInjuries:
    def get_league_injuries(
        self, *, league_id: LeagueId, as_of_utc: datetime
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
            warnings=(),
        )


class _StubOddsClient:
    def __init__(
        self,
        *,
        league_events: tuple[NormalizedOddsEvent, ...],
        alt_by_event_id: dict[str, NormalizedOddsEvent],
        now_utc: datetime,
    ) -> None:
        self._league_events = league_events
        self._alt_by_event_id = alt_by_event_id
        self._now = now_utc

    def fetch_league_odds(
        self,
        *,
        league_config: Any,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = "eu,us",
    ) -> OddsResult[tuple[NormalizedOddsEvent, ...]]:
        _ = (league_config, devig_method, regions)
        return OddsResult(
            data=self._league_events,
            provider=ExternalProvider.ODDS_API,
            from_cache=True,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=self._now,
            warnings=(),
        )

    def fetch_event_alternate_odds(
        self,
        *,
        league_config: Any,
        odds_event_id: str,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = "eu",
    ) -> OddsResult[NormalizedOddsEvent]:
        _ = (league_config, devig_method, regions)
        ev = self._alt_by_event_id[odds_event_id]
        return OddsResult(
            data=ev,
            provider=ExternalProvider.ODDS_API,
            from_cache=True,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=self._now,
            warnings=(),
        )


def _seed_nba(db_path: Path) -> tuple[StatsHistoryRepository, FittedProjectionModel, list[GameRecord], datetime]:
    league_dir = MODELING_FIXTURES / "nba"
    raw_games = json.loads((league_dir / "games.json").read_text(encoding="utf-8"))
    raw_boxes = json.loads((league_dir / "box_scores.json").read_text(encoding="utf-8"))
    cfg = load_league_config(LeagueId.NBA)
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
    fit_cutoff = finals[-1].tipoff_utc + timedelta(hours=5)
    builder = FeatureBuilder(repository=repo, league_config=cfg)
    samples = [
        TrainingSample.from_game(feats, g)
        for g in finals
        if (feats := builder.build_matchup_features(
            target=TargetGame.from_game_record(g), as_of_utc=g.tipoff_utc
        )).critical_data_complete
    ]
    model = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=samples,
        fit_as_of_utc=fit_cutoff,
    )
    return repo, model, finals, fit_cutoff


def _make_game(
    *, game_id: str, season: str, home_id: str, away_id: str, tipoff_utc: datetime
) -> GameRecord:
    return GameRecord(
        league_id=LeagueId.NBA,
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
    event_id: str,
    market: MarketType,
    line: float,
    odds_a: float,
    odds_b: float,
    now_utc: datetime,
    is_alternate: bool = False,
    sharp_odds_a: float | None = None,
    sharp_odds_b: float | None = None,
) -> MarketConsensus:
    sel_a = Selection.HOME if market is MarketType.SPREAD else Selection.OVER
    sel_b = Selection.AWAY if market is MarketType.SPREAD else Selection.UNDER
    sa = odds_a if sharp_odds_a is None else sharp_odds_a
    sb = odds_b if sharp_odds_b is None else sharp_odds_b
    dv = devig(DevigInput(decimal_odds=(sa, sb), method=DevigMethod.POWER))
    quotes: list[BookmakerMarketQuote] = [
        BookmakerMarketQuote(
            league_id=LeagueId.NBA,
            odds_event_id=event_id,
            bookmaker_key="pinnacle",
            bookmaker_title="Pinnacle",
            is_sharp=True,
            market=market,
            is_alternate=is_alternate,
            line=line,
            side_a_selection=sel_a,
            side_a_odds=sa,
            side_b_selection=sel_b,
            side_b_odds=sb,
            devig=dv,
            bookmaker_last_update_utc=now_utc - timedelta(minutes=2),
            fetched_at_utc=now_utc,
            raw_market_json='{"k":"v"}',
        )
    ]
    if sharp_odds_a is not None or sharp_odds_b is not None:
        dv_dk = devig(DevigInput(decimal_odds=(odds_a, odds_b), method=DevigMethod.POWER))
        quotes.append(
            BookmakerMarketQuote(
                league_id=LeagueId.NBA,
                odds_event_id=event_id,
                bookmaker_key="draftkings",
                bookmaker_title="DraftKings",
                is_sharp=False,
                market=market,
                is_alternate=is_alternate,
                line=line,
                side_a_selection=sel_a,
                side_a_odds=odds_a,
                side_b_selection=sel_b,
                side_b_odds=odds_b,
                devig=dv_dk,
                bookmaker_last_update_utc=now_utc - timedelta(minutes=1),
                fetched_at_utc=now_utc,
                raw_market_json='{"k":"dk"}',
            )
        )
    offer_book = "draftkings" if len(quotes) > 1 else "pinnacle"
    offer_title = offer_book.title()
    offer_sharp = len(quotes) == 1
    return MarketConsensus(
        league_id=LeagueId.NBA,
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
            bookmaker_key=offer_book,
            bookmaker_title=offer_title,
            is_sharp=offer_sharp,
            bookmaker_last_update_utc=now_utc - timedelta(minutes=1),
        ),
        best_side_b=BestSideOffer(
            selection=sel_b,
            decimal_odds=odds_b,
            bookmaker_key=offer_book,
            bookmaker_title=offer_title,
            is_sharp=offer_sharp,
            bookmaker_last_update_utc=now_utc - timedelta(minutes=1),
        ),
        quotes=tuple(quotes),
    )


def _make_event(
    *, game: GameRecord, event_id: str, consensuses: tuple[MarketConsensus, ...], now_utc: datetime
) -> NormalizedOddsEvent:
    return NormalizedOddsEvent(
        league_id=LeagueId.NBA,
        sport_key="basketball_nba",
        odds_event_id=event_id,
        commence_time_utc=game.tipoff_utc,
        home_team=game.home_team_name,
        away_team=game.away_team_name,
        fetched_at_utc=now_utc,
        markets=consensuses,
    )


def _parse_sanity(raw_odds_json: str) -> SanityGuardAudit:
    return SanityGuardAudit.model_validate_json(
        json.dumps(json.loads(raw_odds_json)["sanity_guard"])
    )


def test_t03_default_policies_and_spread_cap_boundary(tmp_path: Path) -> None:
    ncaab_pol = DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NCAAB]
    assert ncaab_pol.max_game_exposure_fraction == 0.015
    assert ncaab_pol.max_abs_spread == 18.0
    assert ncaab_pol.max_picks_per_game == 1
    assert ncaab_pol.blend_weight_spread == 0.25
    assert ncaab_pol.blend_weight_total == 0.25
    assert ncaab_pol.spread_gate_mode is MarketGateMode.REVIEW_ONLY
    assert ncaab_pol.total_gate_mode is MarketGateMode.ACTIVE

    for lid in (LeagueId.NBA, LeagueId.EUROLEAGUE):
        pol = DEFAULT_LEAGUE_SANITY_POLICIES[lid]
        assert pol.max_picks_per_game == 1
        assert pol.spread_gate_mode is MarketGateMode.ACTIVE
        assert pol.total_gate_mode is MarketGateMode.ACTIVE

    assert DEFAULT_HIGH_PROB_POLICIES[LeagueId.NBA].min_market_fair_prob == 0.63

    # E06 / INV-S16-05: |line| == 18.0 passes spread cap; 18.25 and -18.5 -> SPREAD_CAP_EXCEEDED, 0 Gemini
    db_path = tmp_path / "spread_cap.db"
    stats, model, finals, fit_cutoff = _seed_nba(db_path)
    cfg = load_league_config(LeagueId.NBA)
    cutoff = fit_cutoff + timedelta(hours=1)
    tipoff = cutoff + timedelta(hours=2)
    game = _make_game(
        game_id="g-s16-cap",
        season=finals[0].season,
        home_id=finals[-1].home_team_id,
        away_id=finals[-1].away_team_id,
        tipoff_utc=tipoff,
    )
    cap_policy = DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NBA].model_copy(
        update={"max_abs_spread": 18.0, "max_sane_ev_pct": 100.0}
    )
    gemini = _StubGemini(QualitativeFlag.CLEAR)
    orch = GuardedSignalOrchestrator(
        stats_repo=stats,
        odds_repo=OddsSnapshotRepository(db_path),
        paper_repo=PaperTradingRepository(db_path),
        gemini_client=gemini,  # type: ignore[arg-type]
        injuries_provider=_FreshInjuries(),
        sanity_policies={LeagueId.NBA: cap_policy},
        clock_fn=lambda: fit_cutoff,
    )
    ev_over = _make_event(
        game=game,
        event_id="ev-cap-over",
        consensuses=(
            _make_consensus(
                event_id="ev-cap-over",
                market=MarketType.SPREAD,
                line=18.25,
                odds_a=2.10,
                odds_b=1.80,
                now_utc=cutoff,
            ),
        ),
        now_utc=cutoff,
    )
    res_over = orch.analyze_game(
        league_config=cfg, game=game, odds_event=ev_over, fitted_model=model, as_of_utc=cutoff
    )
    assert res_over.signals
    assert len(gemini.calls) == 0
    for sig in res_over.signals:
        assert sig.verdict is SignalVerdict.DESCARTAR
        assert sig.stake_pct == 0.0
        sg = _parse_sanity(sig.raw_odds_json)
        assert sg.per_game_cap_status is PerGameCapStatus.SPREAD_CAP_EXCEEDED
        assert sg.spread_cap_triggered is True
        assert sg.max_abs_spread == 18.0

    # Exact boundary |line| == 18.0 is NOT blocked by spread cap
    ev_exact = _make_event(
        game=game,
        event_id="ev-cap-exact",
        consensuses=(
            _make_consensus(
                event_id="ev-cap-exact",
                market=MarketType.SPREAD,
                line=-18.0,
                odds_a=1.95,
                odds_b=1.95,
                now_utc=cutoff,
            ),
        ),
        now_utc=cutoff,
    )
    res_exact = orch.analyze_game(
        league_config=cfg, game=game, odds_event=ev_exact, fitted_model=model, as_of_utc=cutoff
    )
    assert all(
        _parse_sanity(s.raw_odds_json).per_game_cap_status is not PerGameCapStatus.SPREAD_CAP_EXCEEDED
        for s in res_exact.signals
    )


def test_t03_pick_limit_and_market_gate_modes_standard_and_high_prob(tmp_path: Path) -> None:
    db_path = tmp_path / "gates.db"
    stats, model, finals, fit_cutoff = _seed_nba(db_path)
    cfg = load_league_config(LeagueId.NBA)
    cutoff = fit_cutoff + timedelta(hours=1)
    tipoff = cutoff + timedelta(hours=2)
    game = _make_game(
        game_id="g-s16-gates",
        season=finals[0].season,
        home_id=finals[-1].home_team_id,
        away_id=finals[-1].away_team_id,
        tipoff_utc=tipoff,
    )
    paper = PaperTradingRepository(db_path)
    odds_repo = OddsSnapshotRepository(db_path)

    # E09: REVIEW_ONLY with CLEAR -> REVISION_MANUAL, stake_pct=0.0; with BLOCK -> DESCARTAR
    ev_spread = _make_event(
        game=game,
        event_id="ev-rev-only",
        consensuses=(
            _make_consensus(
                event_id="ev-rev-only",
                market=MarketType.SPREAD,
                line=0.0,
                odds_a=2.15,
                odds_b=1.78,
                now_utc=cutoff,
            ),
        ),
        now_utc=cutoff,
    )
    rev_policy = DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NBA].model_copy(
        update={
            "blend_weight_spread": 1.0,
            "max_sane_ev_pct": 100.0,
            "spread_gate_mode": MarketGateMode.REVIEW_ONLY,
        }
    )
    orch_rev = GuardedSignalOrchestrator(
        stats_repo=stats,
        odds_repo=odds_repo,
        paper_repo=paper,
        gemini_client=_StubGemini(QualitativeFlag.CLEAR),  # type: ignore[arg-type]
        injuries_provider=_FreshInjuries(),
        sanity_policies={LeagueId.NBA: rev_policy},
        clock_fn=lambda: fit_cutoff,
    )
    res_rev = orch_rev.analyze_game(
        league_config=cfg, game=game, odds_event=ev_spread, fitted_model=model, as_of_utc=cutoff
    )
    rev_sigs = [s for s in res_rev.signals if _parse_sanity(s.raw_odds_json).market_gate_triggered]
    assert rev_sigs
    assert all(s.verdict is SignalVerdict.REVISION_MANUAL and s.stake_pct == 0.0 for s in rev_sigs)

    orch_rev_blk = GuardedSignalOrchestrator(
        stats_repo=stats,
        odds_repo=odds_repo,
        paper_repo=PaperTradingRepository(tmp_path / "gates_revblk.db"),
        gemini_client=_StubGemini(QualitativeFlag.BLOCK),  # type: ignore[arg-type]
        injuries_provider=_FreshInjuries(),
        sanity_policies={LeagueId.NBA: rev_policy},
        clock_fn=lambda: fit_cutoff,
    )
    res_rev_blk = orch_rev_blk.analyze_game(
        league_config=cfg, game=game, odds_event=ev_spread, fitted_model=model, as_of_utc=cutoff
    )
    assert all(s.verdict is SignalVerdict.DESCARTAR and s.stake_pct == 0.0 for s in res_rev_blk.signals)

    # E10: BLOCKED -> DESCARTAR, 0 Gemini calls
    gem_blk = _StubGemini(QualitativeFlag.CLEAR)
    blk_policy = rev_policy.model_copy(update={"spread_gate_mode": MarketGateMode.BLOCKED})
    orch_blk = GuardedSignalOrchestrator(
        stats_repo=stats,
        odds_repo=OddsSnapshotRepository(tmp_path / "gates_blk.db"),
        paper_repo=PaperTradingRepository(tmp_path / "gates_blk.db"),
        gemini_client=gem_blk,  # type: ignore[arg-type]
        injuries_provider=_FreshInjuries(),
        sanity_policies={LeagueId.NBA: blk_policy},
        clock_fn=lambda: fit_cutoff,
    )
    res_blk = orch_blk.analyze_game(
        league_config=cfg, game=game, odds_event=ev_spread, fitted_model=model, as_of_utc=cutoff
    )
    assert len(gem_blk.calls) == 0
    assert all(
        s.verdict is SignalVerdict.DESCARTAR
        and s.stake_pct == 0.0
        and _parse_sanity(s.raw_odds_json).market_gate_triggered
        for s in res_blk.signals
    )

    # E07 & E08 / INV-S16-06: intra-mode max_picks_per_game=1 (2 modest-EV markets -> 1st stakes < 2%, 2nd hits GAME_PICK_LIMIT_REACHED)
    db_lim = tmp_path / "limit.db"
    stats_l, model_l, finals_l, fit_l = _seed_nba(db_lim)
    paper_l = PaperTradingRepository(db_lim)
    from backend.modeling import project as _project

    f_lim = FeatureBuilder(repository=stats_l, league_config=cfg).build_matchup_features(
        target=TargetGame.from_game_record(game), as_of_utc=cutoff
    )
    proj_lim = _project(model=model_l, features=f_lim, league_config=cfg)
    assert proj_lim.spread is not None and proj_lim.total is not None
    # Center lines right on model mu so ~50% win prob; at 2.10/1.83 -> +5% EV -> ~1.1% stake (< 2.0% game cap!)
    s_line = -round(proj_lim.spread.mu * 2.0) / 2.0
    t_line = round(proj_lim.total.mu * 2.0) / 2.0 - 0.5
    ev_both = _make_event(
        game=game,
        event_id="ev-two-mkts",
        consensuses=(
            _make_consensus(
                event_id="ev-two-mkts",
                market=MarketType.SPREAD,
                line=s_line,
                odds_a=2.10,
                odds_b=1.83,
                now_utc=cutoff,
            ),
            _make_consensus(
                event_id="ev-two-mkts",
                market=MarketType.TOTAL,
                line=t_line,
                odds_a=2.10,
                odds_b=1.83,
                now_utc=cutoff,
            ),
        ),
        now_utc=cutoff,
    )
    lim_policy = DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NBA].model_copy(
        update={
            "blend_weight_spread": 1.0,
            "blend_weight_total": 1.0,
            "max_sane_ev_pct": 100.0,
            "max_picks_per_game": 1,
        }
    )
    gem_l = _StubGemini(QualitativeFlag.CLEAR)
    orch_l = GuardedSignalOrchestrator(
        stats_repo=stats_l,
        odds_repo=OddsSnapshotRepository(db_lim),
        paper_repo=paper_l,
        gemini_client=gem_l,  # type: ignore[arg-type]
        injuries_provider=_FreshInjuries(),
        sanity_policies={LeagueId.NBA: lim_policy},
        clock_fn=lambda: fit_l,
    )
    res_l = orch_l.analyze_game(
        league_config=cfg, game=game, odds_event=ev_both, fitted_model=model_l, as_of_utc=cutoff
    )
    approved_l = [s for s in res_l.signals if s.verdict is SignalVerdict.APROBAR]
    limited_l = [
        s
        for s in res_l.signals
        if _parse_sanity(s.raw_odds_json).per_game_cap_status is PerGameCapStatus.GAME_PICK_LIMIT_REACHED
    ]
    assert len(approved_l) == 1
    assert len(limited_l) >= 1
    assert all(s.verdict is SignalVerdict.DESCARTAR and s.stake_pct == 0.0 for s in limited_l)

    # E08 + E12 + High-Prob quality gates (spread_cap, BLOCKED, REVIEW_ONLY, GAME_PICK_LIMIT_REACHED, sharp floor 0.63)
    env_mock = EnvSettings(mock_mode=True, sqlite_db_path=db_lim)
    cache_store = SQLiteCacheStore(db_lim)
    # Sharp prob 0.629 (< 0.63) with retail generous odds -> discarded_low_market_prob >= 1
    ev_main = _make_event(
        game=game,
        event_id="ev-hp-1",
        consensuses=(
            _make_consensus(
                event_id="ev-hp-1",
                market=MarketType.SPREAD,
                line=-2.5,
                odds_a=1.95,
                odds_b=1.95,
                now_utc=cutoff,
            ),
        ),
        now_utc=cutoff,
    )
    # Choose sharp odds giving fair prob slightly below 0.63 (~0.625)
    ev_alt_low_sharp = _make_event(
        game=game,
        event_id="ev-hp-1",
        consensuses=(
            _make_consensus(
                event_id="ev-hp-1",
                market=MarketType.TOTAL,
                line=180.5,
                odds_a=1.60,
                odds_b=2.60,
                sharp_odds_a=1.57,
                sharp_odds_b=2.55,
                now_utc=cutoff,
                is_alternate=True,
            ),
            _make_consensus(
                event_id="ev-hp-1",
                market=MarketType.SPREAD,
                line=18.5,
                odds_a=1.40,
                odds_b=3.10,
                now_utc=cutoff,
                is_alternate=True,
            ),
        ),
        now_utc=cutoff,
    )
    hp_policy = DEFAULT_HIGH_PROB_POLICIES[LeagueId.NBA].model_copy(
        update={"include_main_lines": False, "min_market_fair_prob": 0.63, "min_blended_prob": 0.60}
    )
    hp_sanity = DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NBA].model_copy(
        update={
            "max_abs_spread": 18.0,
            "max_picks_per_game": 1,
            "spread_gate_mode": MarketGateMode.REVIEW_ONLY,
            "block_duplicate_approved_side_same_day": False,
        }
    )
    res_hp = analyze_high_prob_alternates(
        league_config=cfg,
        games=(game,),
        odds_client=_StubOddsClient(
            league_events=(ev_main,),
            alt_by_event_id={"ev-hp-1": ev_alt_low_sharp},
            now_utc=cutoff,
        ),
        cache_store=cache_store,
        env_settings=env_mock,
        stats_repo=stats_l,
        paper_repo=paper_l,
        gemini_client=_StubGemini(QualitativeFlag.CLEAR),
        fitted_model=model_l,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=game.game_id, news_text="Sin bajas"),
        policy=hp_policy,
        sanity_policy=hp_sanity,
        clock_fn=lambda: cutoff,
    )
    # 1.57 vs 2.55 -> power fair prob ~0.624 < 0.63 -> discarded
    assert res_hp.quota_summary.discarded_low_market_prob >= 1
    hp_sigs = res_hp.game_results[0].signals
    for sig in hp_sigs:
        assert sig.market_fair_prob >= 0.63
        assert sig.verdict is SignalVerdict.DESCARTAR

    # High-prob BLOCKED + REVIEW_ONLY + cross-mode GAME_PICK_LIMIT_REACHED
    ev_alt_good_spread = _make_event(
        game=game,
        event_id="ev-hp-1",
        consensuses=(
            _make_consensus(
                event_id="ev-hp-1",
                market=MarketType.SPREAD,
                line=16.5,
                odds_a=1.50,
                odds_b=2.85,
                sharp_odds_a=1.45,
                sharp_odds_b=2.80,
                now_utc=cutoff,
                is_alternate=True,
            ),
        ),
        now_utc=cutoff,
    )
    res_hp_lim = analyze_high_prob_alternates(
        league_config=cfg,
        games=(game,),
        odds_client=_StubOddsClient(
            league_events=(ev_main,),
            alt_by_event_id={"ev-hp-1": ev_alt_good_spread},
            now_utc=cutoff,
        ),
        cache_store=cache_store,
        env_settings=env_mock,
        stats_repo=stats_l,
        paper_repo=paper_l,
        gemini_client=_StubGemini(QualitativeFlag.CLEAR),
        fitted_model=model_l,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=game.game_id, news_text="Sin bajas"),
        policy=hp_policy.model_copy(update={"min_blended_prob": 0.60, "min_ev_pct_override": 0.5}),
        sanity_policy=hp_sanity.model_copy(update={"spread_gate_mode": MarketGateMode.ACTIVE}),
        clock_fn=lambda: cutoff,
    )
    # Already has 1 APROBAR today in paper_l -> cross-mode blocked!
    for s in res_hp_lim.game_results[0].signals:
        assert s.verdict is SignalVerdict.DESCARTAR
        assert _parse_sanity(s.raw_odds_json).per_game_cap_status in (
            PerGameCapStatus.GAME_PICK_LIMIT_REACHED,
            PerGameCapStatus.DUPLICATE_SIDE_BLOCKED,
        )

    # Fresh DB for High-Prob REVIEW_ONLY & BLOCKED branches
    db_hp2 = tmp_path / "hp_gates.db"
    stats_h2, model_h2, _, _ = _seed_nba(db_hp2)
    paper_h2 = PaperTradingRepository(db_hp2)
    cache_h2 = SQLiteCacheStore(db_hp2)
    env_h2 = EnvSettings(mock_mode=True, sqlite_db_path=db_hp2)
    res_hp_blk = analyze_high_prob_alternates(
        league_config=cfg,
        games=(game,),
        odds_client=_StubOddsClient(
            league_events=(ev_main,),
            alt_by_event_id={"ev-hp-1": ev_alt_good_spread},
            now_utc=cutoff,
        ),
        cache_store=cache_h2,
        env_settings=env_h2,
        stats_repo=stats_h2,
        paper_repo=paper_h2,
        gemini_client=_StubGemini(QualitativeFlag.CLEAR),
        fitted_model=model_h2,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=game.game_id, news_text="Sin bajas"),
        policy=hp_policy.model_copy(update={"min_blended_prob": 0.60, "min_ev_pct_override": 0.5}),
        sanity_policy=hp_sanity.model_copy(update={"spread_gate_mode": MarketGateMode.BLOCKED}),
        clock_fn=lambda: cutoff,
    )
    assert all(
        s.verdict is SignalVerdict.DESCARTAR
        and _parse_sanity(s.raw_odds_json).market_gate_triggered
        for s in res_hp_blk.game_results[0].signals
    )
    res_hp_rev = analyze_high_prob_alternates(
        league_config=cfg,
        games=(game,),
        odds_client=_StubOddsClient(
            league_events=(ev_main,),
            alt_by_event_id={"ev-hp-1": ev_alt_good_spread},
            now_utc=cutoff,
        ),
        cache_store=cache_h2,
        env_settings=env_h2,
        stats_repo=stats_h2,
        paper_repo=paper_h2,
        gemini_client=_StubGemini(QualitativeFlag.CLEAR),
        fitted_model=model_h2,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=game.game_id, news_text="Sin bajas"),
        policy=hp_policy.model_copy(update={"min_blended_prob": 0.60, "min_ev_pct_override": 0.5}),
        sanity_policy=hp_sanity.model_copy(
            update={"spread_gate_mode": MarketGateMode.REVIEW_ONLY, "max_sane_ev_pct": 100.0}
        ),
        clock_fn=lambda: cutoff,
    )
    assert all(
        s.verdict is SignalVerdict.REVISION_MANUAL
        and s.stake_pct == 0.0
        and _parse_sanity(s.raw_odds_json).market_gate_triggered
        for s in res_hp_rev.game_results[0].signals
    )


def test_t03_evaluate_blend_high_prob_tail_metrics_and_cli(tmp_path: Path) -> None:
    db_path = tmp_path / "blend_hp.db"
    stats = StatsHistoryRepository(db_path)
    paper = PaperTradingRepository(db_path)
    cfg = load_league_config(LeagueId.NBA)
    t0 = datetime(2027, 1, 10, 20, 0, tzinfo=timezone.utc)

    # Seed 2 FINAL games: g1 home wins (110-100), g2 away wins (100-110)
    g1 = GameRecord(
        league_id=LeagueId.NBA,
        game_id="g-bl-1",
        season="2026-2027",
        tipoff_utc=t0,
        status=GameStatus.FINAL,
        home_team_id="132",
        home_team_name="Atlanta Hawks",
        away_team_id="133",
        away_team_name="Boston Celtics",
        is_neutral_site=False,
        home_score=110,
        away_score=100,
        overtime_periods=0,
        updated_at_utc=t0 + timedelta(hours=3),
    )
    g2 = g1.model_copy(
        update={"game_id": "g-bl-2", "tipoff_utc": t0 + timedelta(hours=1), "home_score": 100, "away_score": 110}
    )
    stats.upsert_games(league_id=LeagueId.NBA, games=[g1, g2])

    # E11: zero observations >= 0.65 -> high_prob_count=0, ECE=None, Brier=None
    s_low = SignalRecord(
        league_id=LeagueId.NBA,
        game_id="g-bl-1",
        odds_event_id="ev-bl-1",
        as_of_utc=t0 - timedelta(hours=1),
        usage_date_utc="2027-01-10",
        tipoff_utc=t0,
        market=MarketType.SPREAD,
        is_alternate=False,
        selection=Selection.HOME,
        line=-3.5,
        bookmaker_key="pinnacle",
        decimal_odds=1.91,
        model_version="nba-ridge-logsigma-v2-aaaaaaaaaaaa",
        features_json="{}",
        raw_odds_json="{}",
        fair_odds=1.82,
        model_prob=0.55,
        market_fair_prob=0.52,
        ev_pct=5.0,
        recommended_stake_pct=1.0,
        stake_pct=1.0,
        breakers=(),
        gemini_json=None,
        verdict=SignalVerdict.APROBAR,
    )
    paper.insert_signal(LeagueId.NBA, s_low)
    rep_empty_tail = evaluate_market_blend(
        db_path=db_path, league_config=cfg, as_of_utc=t0 + timedelta(hours=6), weights=(0.0, 1.0)
    )
    spread_empty = rep_empty_tail.spread
    for row in spread_empty.grid:
        assert row.high_prob_count == 0
        assert row.high_prob_ece is None
        assert row.high_prob_brier is None

    # Add high-probability observation (p_model=0.80, outcome=1 -> WIN; g2 p_model=0.70, outcome=0 -> LOSS)
    s_hp1 = s_low.model_copy(
        update={
            "game_id": "g-bl-2",
            "odds_event_id": "ev-bl-2",
            "tipoff_utc": g2.tipoff_utc,
            "model_prob": 0.70,
            "market_fair_prob": 0.66,
            "fair_odds": 1.43,
            "line": -2.5,
            "decimal_odds": 1.50,
            "market": MarketType.TOTAL,
            "selection": Selection.OVER,
        }
    )
    # g2 total = 210 > 205.5 -> y=1.0; g1 total = 210 < 215.5 -> y=0.0
    s_hp2 = s_hp1.model_copy(
        update={
            "game_id": "g-bl-1",
            "odds_event_id": "ev-bl-1",
            "tipoff_utc": g1.tipoff_utc,
            "line": 215.5,
            "model_prob": 0.80,
            "market_fair_prob": 0.68,
            "decimal_odds": 1.45,
        }
    )
    paper.insert_signal(LeagueId.NBA, s_hp1.model_copy(update={"line": 205.5}))
    paper.insert_signal(LeagueId.NBA, s_hp2)

    rep_hp = evaluate_market_blend(
        db_path=db_path, league_config=cfg, as_of_utc=t0 + timedelta(hours=6), weights=(0.0, 1.0)
    )
    total_sum = rep_hp.total
    lin_w1 = next(
        r for r in total_sum.grid if r.blend_space.value == "linear" and r.weight == 1.0
    )
    assert lin_w1.high_prob_count == 2
    expected_brier = ((0.70 - 1.0) ** 2 + (0.80 - 0.0) ** 2) / 2.0
    expected_ece = 0.5 * abs(0.70 - 1.0) + 0.5 * abs(0.80 - 0.0)
    assert lin_w1.high_prob_brier == pytest.approx(expected_brier)
    assert lin_w1.high_prob_ece == pytest.approx(expected_ece)
    assert math.isfinite(lin_w1.high_prob_brier)

    # CLI evaluate-blend prints HP_n, HP_ECE, HP_Brier
    out = io.StringIO()
    err = io.StringIO()
    code = main(
        [
            "evaluate-blend",
            "--league",
            "nba",
            "--as-of-utc",
            (t0 + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "--db",
            str(db_path),
        ],
        stdout=out,
        stderr=err,
    )
    assert code == 0, err.getvalue()
    assert "HP_n" in out.getvalue()
    assert "HP_ECE" in out.getvalue()
    assert "HP_Brier" in out.getvalue()
