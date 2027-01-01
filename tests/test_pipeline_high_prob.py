"""Offline verification suite for Spec 15 (T01-T05, E01-E13, INV-S15-01..09)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket
from typing import Any

from pydantic import SecretStr, ValidationError
import pytest

from backend.adapters import (
    AdapterValidationError,
    DailyHardCapExceededError,
    EnvSettings,
    ExternalAPIError,
    ExternalProvider,
    GameRecord,
    GameStatus,
    SQLiteCacheStore,
    StatsHistoryRepository,
    TeamBoxScoreRecord,
    format_utc_iso,
    parse_utc_iso,
)
from backend.core_math import (
    CircuitBreaker,
    DevigInput,
    DevigMethod,
    MarketType,
    Selection,
    devig,
)
from backend.gemini import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_SCHEMA_VERSION,
    AllowedImageMimeType,
    GeminiAuditRequest,
    GeminiAuditResult,
    GeminiContextReport,
    GeminiWarning,
    GeminiWarningCode,
    ImageAttachment,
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
    OddsWarning,
    OddsWarningCode,
    ReferenceSource,
)
from backend.pipeline import (
    DEFAULT_HIGH_PROB_POLICIES,
    DEFAULT_LEAGUE_SANITY_POLICIES,
    AnalysisMode,
    AnalyzeHighProbRequest,
    DataLeakageError,
    GuardedSignalOrchestrator,
    HighProbFilterAudit,
    HighProbPolicy,
    LeagueInjuriesSnapshot,
    LeagueIsolationError,
    PerGameCapStatus,
    SanityGuardAudit,
    analyze_high_prob_alternates,
    build_alternate_odds_cache_key,
    build_league_odds_cache_key,
    estimate_alt_credits_per_event,
    filter_alternate_consensus_by_vig,
    get_high_prob_budget,
    merge_event_with_alternates,
    normalize_odds_regions,
)
from backend.services import PaperTradingRepository, SignalNotFoundError

REPO_ROOT = Path(__file__).resolve().parents[1]
MODELING_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "modeling"


@pytest.fixture(autouse=True)
def _block_outbound_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Outbound network forbidden in Spec 15 tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


class _StubGemini:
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
            red_flags=("block",) if self.flag is QualitativeFlag.BLOCK else (),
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
        warnings = (
            (
                GeminiWarning(
                    code=GeminiWarningCode.INVALID_RESPONSE_SCHEMA,
                    message="Synthetic gemini warning",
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


class _StubOddsClient:
    def __init__(
        self,
        *,
        league_events: tuple[NormalizedOddsEvent, ...],
        alt_by_event_id: dict[str, NormalizedOddsEvent],
        alt_error_by_event_id: dict[str, Exception] | None = None,
        league_warnings: tuple[OddsWarning, ...] = (),
        alt_warnings: tuple[OddsWarning, ...] = (),
        cache_store: SQLiteCacheStore | None = None,
        daily_limit: int = 15,
        now_utc: datetime | None = None,
    ) -> None:
        self._league_events = league_events
        self._alt_by_event_id = alt_by_event_id
        self._alt_error_by_event_id = alt_error_by_event_id or {}
        self._league_warnings = league_warnings
        self._alt_warnings = alt_warnings
        self._cache_store = cache_store
        self._daily_limit = daily_limit
        self._now_utc = now_utc or datetime(2027, 7, 17, 16, 0, tzinfo=timezone.utc)
        self.league_calls = 0
        self.alt_calls: list[tuple[str, str]] = []

    def fetch_league_odds(
        self,
        *,
        league_config: Any,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = "eu,us",
    ) -> OddsResult[tuple[NormalizedOddsEvent, ...]]:
        _ = (league_config, devig_method, regions)
        self.league_calls += 1
        return OddsResult(
            data=self._league_events,
            provider=ExternalProvider.ODDS_API,
            from_cache=True,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=self._now_utc,
            warnings=self._league_warnings,
        )

    def fetch_event_alternate_odds(
        self,
        *,
        league_config: Any,
        odds_event_id: str,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = "eu",
    ) -> OddsResult[NormalizedOddsEvent]:
        _ = (league_config, devig_method)
        self.alt_calls.append((odds_event_id, regions))
        err = self._alt_error_by_event_id.get(odds_event_id)
        if err is not None:
            raise err
        if self._cache_store is not None:
            usage_id = self._cache_store.reserve_api_call(
                provider=ExternalProvider.ODDS_API,
                sanitized_endpoint=f"/events/{odds_event_id}/odds",
                now_utc=self._now_utc,
                daily_limit=self._daily_limit,
            )
            if usage_id is not None:
                self._cache_store.finalize_api_call(
                    usage_id=usage_id,
                    http_status=200,
                    outcome="OK",
                )
        return OddsResult(
            data=self._alt_by_event_id[odds_event_id],
            provider=ExternalProvider.ODDS_API,
            from_cache=False,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=self._now_utc,
            warnings=self._alt_warnings,
        )


def _seed_league_and_fit(
    tmp_path: Path,
    league_id: LeagueId = LeagueId.NBA,
) -> tuple[
    Any,
    SQLiteCacheStore,
    StatsHistoryRepository,
    PaperTradingRepository,
    FittedProjectionModel,
    GameRecord,
    GameRecord,
    datetime,
]:
    db_path = tmp_path / f"hp_{league_id.value}.db"
    cache_store = SQLiteCacheStore(db_path)
    stats_repo = StatsHistoryRepository(db_path)
    paper_repo = PaperTradingRepository(db_path)
    cfg = load_league_config(league_id)

    league_dir = MODELING_FIXTURES / league_id.value
    raw_games = json.loads((league_dir / "games.json").read_text(encoding="utf-8"))
    raw_boxes = json.loads((league_dir / "box_scores.json").read_text(encoding="utf-8"))
    games = [
        GameRecord.model_validate(
            {
                **g,
                "league_id": LeagueId(g["league_id"]),
                "status": GameStatus(g["status"]),
                "tipoff_utc": parse_utc_iso(g["tipoff_utc"]),
                "updated_at_utc": parse_utc_iso(g["updated_at_utc"]),
            }
        )
        for g in raw_games
    ]
    stats_repo.upsert_games(league_id=league_id, games=games)
    for g in games:
        pair = raw_boxes.get(g.game_id)
        if g.status is GameStatus.FINAL and pair is not None:
            parsed_pair = tuple(
                TeamBoxScoreRecord.model_validate(
                    {
                        **b,
                        "league_id": LeagueId(b["league_id"]),
                        "tipoff_utc": parse_utc_iso(b["tipoff_utc"]),
                    }
                )
                for b in pair
            )
            stats_repo.upsert_game_box_scores(
                league_id=league_id,
                game=g,
                box_scores=(parsed_pair[0], parsed_pair[1]),
            )
    finals = sorted(
        (g for g in games if g.status is GameStatus.FINAL),
        key=lambda item: (item.tipoff_utc, item.game_id),
    )
    cutoff = finals[-1].tipoff_utc + timedelta(hours=5)
    builder = FeatureBuilder(repository=stats_repo, league_config=cfg)
    samples = [
        TrainingSample.from_game(feat, g)
        for g in finals
        if (feat := builder.build_matchup_features(target=TargetGame.from_game_record(g), as_of_utc=g.tipoff_utc)).critical_data_complete
    ]
    model = fit_projection_model(
        league_config=cfg,
        season=finals[0].season,
        samples=samples,
        fit_as_of_utc=cutoff,
    )
    t_prefix = league_id.value.upper()
    g1 = GameRecord(
        league_id=league_id,
        game_id=f"{league_id.value}-hp-1",
        season=finals[0].season,
        tipoff_utc=cutoff + timedelta(hours=3),
        status=GameStatus.SCHEDULED,
        home_team_id=f"{t_prefix}-T01",
        home_team_name=f"Team {t_prefix}-T01",
        away_team_id=f"{t_prefix}-T02",
        away_team_name=f"Team {t_prefix}-T02",
        home_score=None,
        away_score=None,
        overtime_periods=0,
        is_neutral_site=False,
        updated_at_utc=cutoff,
    )
    g2 = GameRecord(
        league_id=league_id,
        game_id=f"{league_id.value}-hp-2",
        season=finals[0].season,
        tipoff_utc=cutoff + timedelta(hours=4),
        status=GameStatus.SCHEDULED,
        home_team_id=f"{t_prefix}-T03",
        home_team_name=f"Team {t_prefix}-T03",
        away_team_id=f"{t_prefix}-T04",
        away_team_name=f"Team {t_prefix}-T04",
        home_score=None,
        away_score=None,
        overtime_periods=0,
        is_neutral_site=False,
        updated_at_utc=cutoff,
    )
    return cfg, cache_store, stats_repo, paper_repo, model, g1, g2, cutoff


def _make_quote(
    *,
    league_id: LeagueId,
    event_id: str,
    bookmaker_key: str,
    is_sharp: bool,
    market: MarketType,
    is_alternate: bool,
    line: float,
    odds_a: float,
    odds_b: float,
    now_utc: datetime,
) -> BookmakerMarketQuote:
    sel_a = Selection.HOME if market is MarketType.SPREAD else Selection.OVER
    sel_b = Selection.AWAY if market is MarketType.SPREAD else Selection.UNDER
    dv = devig(DevigInput(decimal_odds=(odds_a, odds_b), method=DevigMethod.POWER))
    return BookmakerMarketQuote(
        league_id=league_id,
        odds_event_id=event_id,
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
        devig=dv,
        bookmaker_last_update_utc=now_utc - timedelta(minutes=5),
        fetched_at_utc=now_utc,
        raw_market_json="{}",
    )


def _make_consensus(
    quotes: tuple[BookmakerMarketQuote, ...],
    *,
    sharp_key: str | None = "pinnacle",
) -> MarketConsensus:
    sample = quotes[0]
    ref_quote = (
        next((q for q in quotes if q.bookmaker_key == sharp_key), None)
        if sharp_key is not None
        else None
    )
    if ref_quote is not None:
        source = ReferenceSource.SHARP_BOOKMAKER
        ref_key: str | None = ref_quote.bookmaker_key
        p_a, p_b = ref_quote.devig.fair_probabilities
        fo_a, fo_b = ref_quote.devig.fair_odds
    else:
        source = ReferenceSource.CONSENSUS
        ref_key = None
        p_a = sum(q.devig.fair_probabilities[0] for q in quotes) / len(quotes)
        p_b = sum(q.devig.fair_probabilities[1] for q in quotes) / len(quotes)
        tot = p_a + p_b
        p_a, p_b = p_a / tot, p_b / tot
        fo_a, fo_b = 1.0 / p_a, 1.0 / p_b
    best_a = max(quotes, key=lambda q: q.side_a_odds)
    best_b = max(quotes, key=lambda q: q.side_b_odds)
    return MarketConsensus(
        league_id=sample.league_id,
        odds_event_id=sample.odds_event_id,
        market=sample.market,
        is_alternate=sample.is_alternate,
        line=sample.line,
        devig_method=DevigMethod.POWER,
        reference_source=source,
        reference_bookmaker_key=ref_key,
        reference_fair_prob_a=p_a,
        reference_fair_prob_b=p_b,
        reference_fair_odds_a=fo_a,
        reference_fair_odds_b=fo_b,
        best_side_a=BestSideOffer(
            selection=best_a.side_a_selection,
            decimal_odds=best_a.side_a_odds,
            bookmaker_key=best_a.bookmaker_key,
            bookmaker_title=best_a.bookmaker_title,
            is_sharp=best_a.is_sharp,
            bookmaker_last_update_utc=best_a.bookmaker_last_update_utc,
        ),
        best_side_b=BestSideOffer(
            selection=best_b.side_b_selection,
            decimal_odds=best_b.side_b_odds,
            bookmaker_key=best_b.bookmaker_key,
            bookmaker_title=best_b.bookmaker_title,
            is_sharp=best_b.is_sharp,
            bookmaker_last_update_utc=best_b.bookmaker_last_update_utc,
        ),
        quotes=quotes,
    )


def _make_event(
    *,
    game: GameRecord,
    event_id: str,
    markets: tuple[MarketConsensus, ...],
    now_utc: datetime,
    sport_key: str = "basketball_nba",
) -> NormalizedOddsEvent:
    return NormalizedOddsEvent(
        league_id=game.league_id,
        odds_event_id=event_id,
        sport_key=sport_key,
        commence_time_utc=game.tipoff_utc,
        home_team=game.home_team_name,
        away_team=game.away_team_name,
        fetched_at_utc=now_utc,
        markets=markets,
    )


def _make_env(db_path: Path, *, mock_mode: bool = False, daily_limit: int = 15) -> EnvSettings:
    return EnvSettings(
        mock_mode=mock_mode,
        odds_api_key=SecretStr("HP_TEST_ODDS_KEY"),
        gemini_api_key=SecretStr("HP_TEST_GEMINI_KEY"),
        api_basketball_key=SecretStr("HP_TEST_BASKET_KEY"),
        daily_odds_api_limit=daily_limit,
        sqlite_db_path=db_path,
    )


def test_t01_contracts_regions_and_vig_filtering_e04_e05(tmp_path: Path) -> None:
    assert normalize_odds_regions(None, "eu") == ("eu", ("eu",))
    assert normalize_odds_regions(" US , eu , us ") == ("us,eu", ("us", "eu"))
    assert estimate_alt_credits_per_event(("eu",)) == 2
    assert estimate_alt_credits_per_event(("eu", "us")) == 4

    with pytest.raises(AdapterValidationError):
        normalize_odds_regions("   ")
    with pytest.raises(AdapterValidationError):
        normalize_odds_regions("eu,,us")
    with pytest.raises(AdapterValidationError):
        normalize_odds_regions("mars")

    # Request validation (E08)
    now = datetime(2027, 7, 17, 16, 0, tzinfo=timezone.utc)
    with pytest.raises(ValidationError):
        AnalyzeHighProbRequest(as_of_utc=now, max_events=4)
    with pytest.raises(ValidationError):
        AnalyzeHighProbRequest(as_of_utc=now, max_events=0)
    with pytest.raises(ValidationError):
        AnalyzeHighProbRequest(as_of_utc=now, max_events=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AnalyzeHighProbRequest(as_of_utc=now, regions="bad_region")
    with pytest.raises(ValidationError):
        AnalyzeHighProbRequest(as_of_utc=datetime(2027, 7, 17, 16, 0))  # naive
    with pytest.raises(ValidationError):
        HighProbPolicy(league_id=LeagueId.NBA, alternate_regions=123)  # type: ignore[arg-type]
    assert AnalyzeHighProbRequest(as_of_utc=format_utc_iso(now)).regions is None  # type: ignore[arg-type]

    # Vig ceiling boundary: 1.0800 accepted vs 1.0801 rejected (E04)
    policy = DEFAULT_HIGH_PROB_POLICIES[LeagueId.NBA]
    q_exact = _make_quote(
        league_id=LeagueId.NBA,
        event_id="ev-vig",
        bookmaker_key="pinnacle",
        is_sharp=True,
        market=MarketType.SPREAD,
        is_alternate=True,
        line=6.5,
        odds_a=1.50,
        odds_b=1.0 / (1.08 - 1.0 / 1.50),
        now_utc=now,
    )
    assert abs(q_exact.devig.overround - 1.08) < 1e-12
    rebuilt_ok, reason_ok, meta_ok = filter_alternate_consensus_by_vig(
        consensus=_make_consensus((q_exact,)),
        policy=policy,
    )
    assert rebuilt_ok is not None and reason_ok is None and meta_ok is not None
    assert meta_ok.kept_books_count == 1

    # Soft abusive book > 1.08 discarded; best_side recomputed strictly from surviving quote
    q_clean = _make_quote(
        league_id=LeagueId.NBA,
        event_id="ev-vig",
        bookmaker_key="pinnacle",
        is_sharp=True,
        market=MarketType.SPREAD,
        is_alternate=True,
        line=6.5,
        odds_a=1.44,
        odds_b=2.95,
        now_utc=now,
    )
    q_abusive = _make_quote(
        league_id=LeagueId.NBA,
        event_id="ev-vig",
        bookmaker_key="soft_bad",
        is_sharp=False,
        market=MarketType.SPREAD,
        is_alternate=True,
        line=6.5,
        odds_a=1.60,
        odds_b=2.10,  # overround = 1.101 > 1.08
        now_utc=now,
    )
    rebuilt_clean, drop_none, meta_clean = filter_alternate_consensus_by_vig(
        consensus=_make_consensus((q_clean, q_abusive)),
        policy=policy,
    )
    assert rebuilt_clean is not None and drop_none is None and meta_clean is not None
    assert rebuilt_clean.best_side_a.bookmaker_key == "pinnacle"
    assert rebuilt_clean.best_side_a.decimal_odds == 1.44
    assert meta_clean.discarded_high_vig_books_count == 1

    # All quotes > 1.08 -> dropped as high_vig
    q_over = _make_quote(
        league_id=LeagueId.NBA,
        event_id="ev-vig",
        bookmaker_key="soft_only",
        is_sharp=False,
        market=MarketType.SPREAD,
        is_alternate=True,
        line=6.5,
        odds_a=1.40,
        odds_b=1.0 / (1.0802 - 1.0 / 1.40),
        now_utc=now,
    )
    assert filter_alternate_consensus_by_vig(
        consensus=_make_consensus((q_over,), sharp_key=None),
        policy=policy,
    ) == (None, "high_vig", None)

    # Without sharp: 1 clean soft book rejected (E05); 2 clean soft books accepted
    q_soft_1 = _make_quote(
        league_id=LeagueId.NBA,
        event_id="ev-vig",
        bookmaker_key="draftkings",
        is_sharp=False,
        market=MarketType.SPREAD,
        is_alternate=True,
        line=6.5,
        odds_a=1.45,
        odds_b=2.82,
        now_utc=now,
    )
    q_soft_2 = _make_quote(
        league_id=LeagueId.NBA,
        event_id="ev-vig",
        bookmaker_key="fanduel",
        is_sharp=False,
        market=MarketType.SPREAD,
        is_alternate=True,
        line=6.5,
        odds_a=1.48,
        odds_b=2.72,
        now_utc=now,
    )
    assert filter_alternate_consensus_by_vig(
        consensus=_make_consensus((q_soft_1,), sharp_key=None),
        policy=policy,
    ) == (None, "no_sharp_consensus", None)
    rebuilt_cons, reason_cons, meta_cons = filter_alternate_consensus_by_vig(
        consensus=_make_consensus((q_soft_1, q_soft_2), sharp_key=None),
        policy=policy,
    )
    assert rebuilt_cons is not None and reason_cons is None and meta_cons is not None
    assert rebuilt_cons.reference_source is ReferenceSource.CONSENSUS
    assert rebuilt_cons.best_side_a.bookmaker_key == "fanduel"

    _ = tmp_path


def test_t02_double_gate_sanity_rail_quarter_lines_and_zero_signals(tmp_path: Path) -> None:
    cfg, cache_store, stats_repo, paper_repo, model, g1, _g2, cutoff = _seed_league_and_fit(tmp_path)
    env = _make_env(cache_store.db_path, mock_mode=True)

    # Main line: neutral 220.5 (low prob ~0.50)
    main_ev = _make_event(
        game=g1,
        event_id="ev-hp-1",
        markets=(
            _make_consensus(
                (
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-hp-1",
                        bookmaker_key="pinnacle",
                        is_sharp=True,
                        market=MarketType.TOTAL,
                        is_alternate=False,
                        line=220.5,
                        odds_a=1.95,
                        odds_b=1.95,
                        now_utc=cutoff,
                    ),
                )
            ),
        ),
        now_utc=cutoff,
    )
    # Alt lines (all TOTAL so sigma <= max_sigma=19.0 passes math guards cleanly):
    # 1) Qualifying quarter line OVER 216.25 (q_eff~0.7189, EV~7.75% -> APROBAR, stake > 0)
    # 2) Integer line OVER 218.0 with sharp 1.35/3.55 (q_eff~0.7302, EV~-1.39% -> discarded_low_ev)
    # 3) Extreme EV > 15% UNDER 240.5 (q_eff~0.7329, EV~28.25% -> REVISION_MANUAL, stake=0)
    # 4) High-vig abusive line (discarded_high_vig)
    # 5) Single soft book without sharp (discarded_no_sharp_consensus)
    alt_ev = _make_event(
        game=g1,
        event_id="ev-hp-1",
        markets=(
            _make_consensus(
                (
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-hp-1",
                        bookmaker_key="pinnacle",
                        is_sharp=True,
                        market=MarketType.TOTAL,
                        is_alternate=True,
                        line=216.25,
                        odds_a=1.40,
                        odds_b=3.05,
                        now_utc=cutoff,
                    ),
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-hp-1",
                        bookmaker_key="draftkings",
                        is_sharp=False,
                        market=MarketType.TOTAL,
                        is_alternate=True,
                        line=216.25,
                        odds_a=1.50,
                        odds_b=2.68,
                        now_utc=cutoff,
                    ),
                )
            ),
            _make_consensus(
                (
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-hp-1",
                        bookmaker_key="pinnacle",
                        is_sharp=True,
                        market=MarketType.TOTAL,
                        is_alternate=True,
                        line=218.0,
                        odds_a=1.35,
                        odds_b=3.55,
                        now_utc=cutoff,
                    ),
                )
            ),
            _make_consensus(
                (
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-hp-1",
                        bookmaker_key="pinnacle",
                        is_sharp=True,
                        market=MarketType.TOTAL,
                        is_alternate=True,
                        line=240.5,
                        odds_a=3.10,
                        odds_b=1.39,
                        now_utc=cutoff,
                    ),
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-hp-1",
                        bookmaker_key="retail_crazy",
                        is_sharp=False,
                        market=MarketType.TOTAL,
                        is_alternate=True,
                        line=240.5,
                        odds_a=2.22,
                        odds_b=1.75,
                        now_utc=cutoff,
                    ),
                )
            ),
            _make_consensus(
                (
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-hp-1",
                        bookmaker_key="soft_bad",
                        is_sharp=False,
                        market=MarketType.SPREAD,
                        is_alternate=True,
                        line=22.5,
                        odds_a=1.30,
                        odds_b=2.65,
                        now_utc=cutoff,
                    ),
                ),
                sharp_key=None,
            ),
            _make_consensus(
                (
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-hp-1",
                        bookmaker_key="draftkings",
                        is_sharp=False,
                        market=MarketType.TOTAL,
                        is_alternate=True,
                        line=180.5,
                        odds_a=1.44,
                        odds_b=2.90,
                        now_utc=cutoff,
                    ),
                ),
                sharp_key=None,
            ),
        ),
        now_utc=cutoff,
    )

    odds_client = _StubOddsClient(
        league_events=(main_ev,),
        alt_by_event_id={"ev-hp-1": alt_ev},
        now_utc=cutoff,
    )
    gemini = _StubGemini(flag=QualitativeFlag.CLEAR, with_warning=True)
    inj_snap = LeagueInjuriesSnapshot(
        league_id=LeagueId.NBA,
        as_of_utc=cutoff,
        fetched_at_utc=cutoff,
        source="mock_fixture",
        from_cache=True,
        is_stale=False,
        degraded=False,
        teams={},
        warnings=("inj_note",),
    )

    resp = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g1,),
        odds_client=odds_client,
        cache_store=cache_store,
        env_settings=env,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=gemini,
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(
            as_of_utc=cutoff, game_id=g1.game_id, max_events=1, regions="eu"
        ),
        injuries_snapshot_fn=lambda _lid, _dt: inj_snap,
        clock_fn=lambda: cutoff,
    )
    assert resp.mode is AnalysisMode.HIGH_PROB_ALTERNATES
    assert resp.quota_summary.discarded_high_vig == 1
    assert resp.quota_summary.discarded_no_sharp_consensus == 1
    assert resp.quota_summary.discarded_low_prob >= 1
    assert resp.quota_summary.discarded_low_ev >= 1
    assert resp.quota_summary.events_served_from_cache == 1
    assert resp.quota_summary.events_fetched_live == 0
    assert resp.total_signals == 2
    assert len(gemini.calls) == 1  # cached per game across both qualifying candidates

    # Verify INV-S15-01, INV-S15-02, INV-S15-03 and embedded audits
    verdicts_seen: set[SignalVerdict] = set()
    sanity_rail_seen = False
    for sig in resp.game_results[0].signals:
        verdicts_seen.add(sig.verdict)
        assert sig.model_prob is not None and sig.model_prob >= 0.67
        assert sig.ev_pct >= cfg.min_ev_pct
        raw = json.loads(sig.raw_odds_json)
        sg = SanityGuardAudit.model_validate_json(json.dumps(raw["sanity_guard"]))
        hp = HighProbFilterAudit.model_validate_json(json.dumps(raw["high_prob_filter"]))
        assert hp.reference_overround <= 1.08 + 1e-12
        if sig.ev_pct > 15.0:
            sanity_rail_seen = True
            assert sg.ev_sanity_rail_triggered is True
            assert sig.verdict is SignalVerdict.REVISION_MANUAL
            assert sig.stake_pct == 0.0
        else:
            assert sig.verdict is SignalVerdict.APROBAR
            assert sig.stake_pct > 0.0
    assert verdicts_seen == {SignalVerdict.APROBAR, SignalVerdict.REVISION_MANUAL}
    assert sanity_rail_seen is True

    # Zero signals path with BLOCK Gemini check on empty alternates (E12)
    zero_odds = _StubOddsClient(
        league_events=(main_ev,),
        alt_by_event_id={
            "ev-hp-1": _make_event(game=g1, event_id="ev-hp-1", markets=(), now_utc=cutoff)
        },
        now_utc=cutoff,
    )
    zero_resp = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g1,),
        odds_client=zero_odds,
        cache_store=cache_store,
        env_settings=env,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGemini(flag=QualitativeFlag.BLOCK),
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=g1.game_id),
        clock_fn=lambda: cutoff,
    )
    assert zero_resp.total_signals == 0
    assert any("Sin jugadas" in w for w in zero_resp.warnings)


def test_t03_cache_ttl_reserve_standard_isolation_and_live_failures(tmp_path: Path) -> None:
    cfg, cache_store, stats_repo, paper_repo, model, g1, g2, cutoff = _seed_league_and_fit(tmp_path)
    env_live = _make_env(cache_store.db_path, mock_mode=False, daily_limit=4)

    def _ev(game: GameRecord, eid: str) -> NormalizedOddsEvent:
        return _make_event(
            game=game,
            event_id=eid,
            markets=(
                _make_consensus(
                    (
                        _make_quote(
                            league_id=LeagueId.NBA,
                            event_id=eid,
                            bookmaker_key="pinnacle",
                            is_sharp=True,
                            market=MarketType.TOTAL,
                            is_alternate=False,
                            line=220.5,
                            odds_a=1.95,
                            odds_b=1.95,
                            now_utc=cutoff,
                        ),
                    )
                ),
            ),
            now_utc=cutoff,
        )

    ev1, ev2 = _ev(g1, "ev-c-1"), _ev(g2, "ev-c-2")
    raw_alt_1 = json.dumps(
        {
            "id": "ev-c-1",
            "sport_key": "basketball_nba",
            "commence_time": format_utc_iso(g1.tipoff_utc),
            "home_team": g1.home_team_name,
            "away_team": g1.away_team_name,
            "bookmakers": [],
        }
    )
    raw_league = json.dumps(
        [
            {
                "id": "ev-c-1",
                "sport_key": "basketball_nba",
                "commence_time": format_utc_iso(g1.tipoff_utc),
                "home_team": g1.home_team_name,
                "away_team": g1.away_team_name,
                "bookmakers": [],
            }
        ]
    )
    cache_store.set_cached(
        cache_key=build_league_odds_cache_key(league_config=cfg),
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint="/v4/sports/basketball_nba/odds",
        params_canonical_json="{}",
        payload_json=raw_league,
        fetched_at_utc=cutoff,
        ttl_seconds=900,
    )
    cache_store.set_cached(
        cache_key=build_alternate_odds_cache_key(
            league_config=cfg, odds_event_id="ev-c-1", regions="eu"
        ),
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint="/v4/sports/basketball_nba/events/ev-c-1/odds",
        params_canonical_json="{}",
        payload_json=raw_alt_1,
        fetched_at_utc=cutoff,
        ttl_seconds=1800,
    )

    # Budget is 100% read-only and detects fresh cache (0 HTTP calls)
    budget = get_high_prob_budget(
        cache_store=cache_store,
        env_settings=env_live,
        league_config=cfg,
        as_of_utc=cutoff,
        games=(g1, g2),
        game_id=g1.game_id,
        regions="eu",
    )
    assert budget.target_cached is True
    assert budget.can_fetch_live is True
    assert budget.estimated_credits_per_uncached_event == 2

    # E06: fresh 1800s cache hit -> 0 live alt calls; g2 fetches live using slot #1 (remaining 4->3)
    odds_stub = _StubOddsClient(
        league_events=(ev1, ev2),
        alt_by_event_id={"ev-c-1": ev1, "ev-c-2": ev2},
        cache_store=cache_store,
        daily_limit=4,
        now_utc=cutoff,
    )
    # Use 1 slot beforehand so after g2 live call remaining=2 == daily_quota_reserve
    uid = cache_store.reserve_api_call(
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint="/seed",
        now_utc=cutoff,
        daily_limit=4,
    )
    assert uid is not None
    cache_store.finalize_api_call(usage_id=uid, http_status=200, outcome="OK")

    res_batch = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g1, g2),
        odds_client=odds_stub,
        cache_store=cache_store,
        env_settings=env_live,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGemini(),
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, max_events=2, regions="eu"),
        clock_fn=lambda: cutoff,
    )
    assert res_batch.quota_summary.events_served_from_cache == 1
    assert res_batch.quota_summary.events_fetched_live == 1
    assert odds_stub.alt_calls == [("ev-c-2", "eu")]

    # E07: now remaining=2 == reserve -> next uncached event blocked cleanly (partial=True)
    budget_low = get_high_prob_budget(
        cache_store=cache_store,
        env_settings=env_live,
        league_config=cfg,
        as_of_utc=cutoff,
        games=(g2,),
        game_id=g2.game_id,
        regions="eu",
    )
    assert budget_low.can_fetch_live is False
    assert any("Reserva diaria" in w for w in budget_low.warnings)

    res_blocked = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g2,),
        odds_client=odds_stub,
        cache_store=cache_store,
        env_settings=env_live,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGemini(),
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=g2.game_id, regions="eu"),
        clock_fn=lambda: cutoff,
    )
    assert res_blocked.partial is True
    assert res_blocked.hard_cap_blocked is True
    assert res_blocked.quota_summary.skipped_due_to_reserve == 1

    # E13: ExternalAPIError and DailyHardCapExceededError degrade cleanly without mock fallback
    env_high = _make_env(cache_store.db_path, mock_mode=False, daily_limit=50)
    odds_err = _StubOddsClient(
        league_events=(ev2,),
        alt_by_event_id={},
        alt_error_by_event_id={"ev-c-2": ExternalAPIError("upstream 502")},
        now_utc=cutoff,
    )
    res_err = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g2,),
        odds_client=odds_err,
        cache_store=cache_store,
        env_settings=env_high,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGemini(),
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=g2.game_id),
        clock_fn=lambda: cutoff,
    )
    assert res_err.partial is True
    assert res_err.total_signals == 0

    odds_cap = _StubOddsClient(
        league_events=(ev2,),
        alt_by_event_id={},
        alt_error_by_event_id={"ev-c-2": DailyHardCapExceededError("cap hit")},
        now_utc=cutoff,
    )
    res_cap = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g2,),
        odds_client=odds_cap,
        cache_store=cache_store,
        env_settings=env_high,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGemini(),
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=g2.game_id),
        clock_fn=lambda: cutoff,
    )
    assert res_cap.hard_cap_blocked is True

    # E09: Standard Mode (GuardedSignalOrchestrator) never calls fetch_event_alternate_odds
    odds_std = _StubOddsClient(league_events=(ev1,), alt_by_event_id={}, now_utc=cutoff)
    std_orch = GuardedSignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=OddsSnapshotRepository(cache_store.db_path),
        paper_repo=paper_repo,
        gemini_client=_StubGemini(),
        clock_fn=lambda: cutoff,
    )
    std_orch.analyze_slate(
        league_config=cfg,
        games=(g1,),
        odds_events=(ev1,),
        fitted_model=model,
        as_of_utc=cutoff,
    )
    assert odds_std.alt_calls == []


def test_t04_cross_mode_dedup_league_isolation_and_leakage_guards(tmp_path: Path) -> None:
    cfg, cache_store, stats_repo, paper_repo, model, g1, _g2, cutoff = _seed_league_and_fit(tmp_path)
    env = _make_env(cache_store.db_path, mock_mode=True)

    # First approve TOTAL OVER 216.5 in Standard Mode (sigma <= max_sigma=19.0)
    std_ev = _make_event(
        game=g1,
        event_id="ev-xm-1",
        markets=(
            _make_consensus(
                (
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-xm-1",
                        bookmaker_key="pinnacle",
                        is_sharp=True,
                        market=MarketType.TOTAL,
                        is_alternate=False,
                        line=216.5,
                        odds_a=1.40,
                        odds_b=3.05,
                        now_utc=cutoff,
                    ),
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-xm-1",
                        bookmaker_key="draftkings",
                        is_sharp=False,
                        market=MarketType.TOTAL,
                        is_alternate=False,
                        line=216.5,
                        odds_a=1.50,
                        odds_b=2.68,
                        now_utc=cutoff,
                    ),
                )
            ),
        ),
        now_utc=cutoff,
    )
    std_orch = GuardedSignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=OddsSnapshotRepository(cache_store.db_path),
        paper_repo=paper_repo,
        gemini_client=_StubGemini(flag=QualitativeFlag.CLEAR),
        clock_fn=lambda: cutoff,
    )
    std_res = std_orch.analyze_game(
        league_config=cfg,
        game=g1,
        odds_event=std_ev,
        fitted_model=model,
        as_of_utc=cutoff,
        news_text="Plantilla sana.",
    )
    assert any(
        s.verdict is SignalVerdict.APROBAR and s.stake_pct > 0.0 for s in std_res.signals
    )

    # E10: High-Prob mode for the same (total, over) side MUST block duplicate exposure cross-mode
    hp_odds = _StubOddsClient(
        league_events=(std_ev,),
        alt_by_event_id={
            "ev-xm-1": _make_event(
                game=g1,
                event_id="ev-xm-1",
                markets=(
                    _make_consensus(
                        (
                            _make_quote(
                                league_id=LeagueId.NBA,
                                event_id="ev-xm-1",
                                bookmaker_key="pinnacle",
                                is_sharp=True,
                                market=MarketType.TOTAL,
                                is_alternate=True,
                                line=215.5,
                                odds_a=1.38,
                                odds_b=3.15,
                                now_utc=cutoff,
                            ),
                            _make_quote(
                                league_id=LeagueId.NBA,
                                event_id="ev-xm-1",
                                bookmaker_key="draftkings",
                                is_sharp=False,
                                market=MarketType.TOTAL,
                                is_alternate=True,
                                line=215.5,
                                odds_a=1.48,
                                odds_b=2.75,
                                now_utc=cutoff,
                            ),
                        )
                    ),
                ),
                now_utc=cutoff,
            )
        },
        now_utc=cutoff,
    )
    hp_res = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g1,),
        odds_client=hp_odds,
        cache_store=cache_store,
        env_settings=env,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGemini(flag=QualitativeFlag.CLEAR),
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(
            as_of_utc=cutoff, game_id=g1.game_id, news_text="Plantilla sana."
        ),
        clock_fn=lambda: cutoff,
    )
    assert hp_res.total_signals == 1
    sig = hp_res.game_results[0].signals[0]
    assert sig.verdict is SignalVerdict.DESCARTAR
    assert sig.stake_pct == 0.0
    assert "duplicate_side_blocked" in sig.raw_odds_json

    # League isolation and temporal leakage guards
    euro_cfg = load_league_config(LeagueId.EUROLEAGUE)
    with pytest.raises(LeagueIsolationError):
        analyze_high_prob_alternates(
            league_config=euro_cfg,
            games=(g1,),
            odds_client=hp_odds,
            cache_store=cache_store,
            env_settings=env,
            stats_repo=stats_repo,
            paper_repo=paper_repo,
            gemini_client=_StubGemini(),
            fitted_model=model,
            as_of_utc=cutoff,
            request=AnalyzeHighProbRequest(as_of_utc=cutoff),
            clock_fn=lambda: cutoff,
        )
    with pytest.raises(LeagueIsolationError):
        merge_event_with_alternates(
            std_ev,
            _make_event(
                game=g1.model_copy(update={"league_id": LeagueId.EUROLEAGUE}),
                event_id="ev-other",
                markets=(),
                now_utc=cutoff,
                sport_key="basketball_euroleague",
            ),
        )
    with pytest.raises(DataLeakageError):
        analyze_high_prob_alternates(
            league_config=cfg,
            games=(g1,),
            odds_client=hp_odds,
            cache_store=cache_store,
            env_settings=env,
            stats_repo=stats_repo,
            paper_repo=paper_repo,
            gemini_client=_StubGemini(),
            fitted_model=model,
            as_of_utc=cutoff - timedelta(days=1),
            request=AnalyzeHighProbRequest(as_of_utc=cutoff - timedelta(days=1)),
            clock_fn=lambda: cutoff,
        )
    with pytest.raises(DataLeakageError):
        analyze_high_prob_alternates(
            league_config=cfg,
            games=(g1,),
            odds_client=hp_odds,
            cache_store=cache_store,
            env_settings=env,
            stats_repo=stats_repo,
            paper_repo=paper_repo,
            gemini_client=_StubGemini(),
            fitted_model=model,
            as_of_utc=g1.tipoff_utc + timedelta(minutes=1),
            request=AnalyzeHighProbRequest(as_of_utc=g1.tipoff_utc + timedelta(minutes=1)),
            clock_fn=lambda: cutoff,
        )
    with pytest.raises(SignalNotFoundError):
        analyze_high_prob_alternates(
            league_config=cfg,
            games=(g1,),
            odds_client=hp_odds,
            cache_store=cache_store,
            env_settings=env,
            stats_repo=stats_repo,
            paper_repo=paper_repo,
            gemini_client=_StubGemini(),
            fitted_model=model,
            as_of_utc=cutoff,
            request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id="missing-game"),
            clock_fn=lambda: cutoff,
        )


def test_t05_branch_coverage_and_multi_league(tmp_path: Path) -> None:
    cfg, cache_store, stats_repo, paper_repo, model, g1, g2, cutoff = _seed_league_and_fit(tmp_path)
    env_mock = _make_env(cache_store.db_path, mock_mode=True)
    env_live = _make_env(cache_store.db_path, mock_mode=False, daily_limit=15)

    # Contracts validator branches (non-str/non-dt as_of_utc, non-str regions, invalid regions)
    with pytest.raises(ValidationError):
        AnalyzeHighProbRequest(as_of_utc=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AnalyzeHighProbRequest(as_of_utc=cutoff, regions=123)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        HighProbPolicy(league_id=LeagueId.NBA, alternate_regions="invalid")

    # League isolation mismatches on policy & sanity_policy
    dummy_odds = _StubOddsClient(league_events=(), alt_by_event_id={}, now_utc=cutoff)
    with pytest.raises(LeagueIsolationError):
        analyze_high_prob_alternates(
            league_config=cfg,
            games=(g1,),
            odds_client=dummy_odds,
            cache_store=cache_store,
            env_settings=env_mock,
            stats_repo=stats_repo,
            paper_repo=paper_repo,
            gemini_client=_StubGemini(),
            fitted_model=model,
            as_of_utc=cutoff,
            request=AnalyzeHighProbRequest(as_of_utc=cutoff),
            policy=DEFAULT_HIGH_PROB_POLICIES[LeagueId.NCAAB],
            clock_fn=lambda: cutoff,
        )
    with pytest.raises(LeagueIsolationError):
        analyze_high_prob_alternates(
            league_config=cfg,
            games=(g1,),
            odds_client=dummy_odds,
            cache_store=cache_store,
            env_settings=env_mock,
            stats_repo=stats_repo,
            paper_repo=paper_repo,
            gemini_client=_StubGemini(),
            fitted_model=model,
            as_of_utc=cutoff,
            request=AnalyzeHighProbRequest(as_of_utc=cutoff),
            sanity_policy=DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NCAAB],
            clock_fn=lambda: cutoff,
        )

    # Model league mismatch
    with pytest.raises(LeagueIsolationError):
        analyze_high_prob_alternates(
            league_config=cfg,
            games=(g1,),
            odds_client=dummy_odds,
            cache_store=cache_store,
            env_settings=env_mock,
            stats_repo=stats_repo,
            paper_repo=paper_repo,
            gemini_client=_StubGemini(),
            fitted_model=model.model_copy(update={"league_id": LeagueId.EUROLEAGUE}),
            as_of_utc=cutoff,
            request=AnalyzeHighProbRequest(as_of_utc=cutoff),
            clock_fn=lambda: cutoff,
        )

    # get_high_prob_budget: mock mode with target game_id
    budget_mock = get_high_prob_budget(
        cache_store=cache_store,
        env_settings=env_mock,
        league_config=cfg,
        as_of_utc=cutoff,
        games=(g1,),
        game_id=g1.game_id,
    )
    assert budget_mock.target_cached is True
    assert any("MOCK_MODE" in w for w in budget_mock.warnings)

    # get_high_prob_budget: live corrupt league odds cache -> target_cached is None
    cache_store.set_cached(
        cache_key=build_league_odds_cache_key(league_config=cfg),
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint="/v4/sports/basketball_nba/odds",
        params_canonical_json="{}",
        payload_json="{not valid json",
        fetched_at_utc=cutoff,
        ttl_seconds=900,
    )
    budget_corrupt = get_high_prob_budget(
        cache_store=cache_store,
        env_settings=env_live,
        league_config=cfg,
        as_of_utc=cutoff,
        games=(g1,),
        game_id=g1.game_id,
    )
    assert budget_corrupt.target_cached is None

    # get_high_prob_budget: live valid league odds cache but uncached alternate -> target_cached is False
    raw_league_valid = json.dumps(
        [
            {
                "id": "ev-uncached-1",
                "sport_key": "basketball_nba",
                "commence_time": format_utc_iso(g1.tipoff_utc),
                "home_team": g1.home_team_name,
                "away_team": g1.away_team_name,
                "bookmakers": [],
            }
        ]
    )
    cache_store.set_cached(
        cache_key=build_league_odds_cache_key(league_config=cfg),
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint="/v4/sports/basketball_nba/odds",
        params_canonical_json="{}",
        payload_json=raw_league_valid,
        fetched_at_utc=cutoff,
        ttl_seconds=900,
    )
    budget_uncached = get_high_prob_budget(
        cache_store=cache_store,
        env_settings=env_live,
        league_config=cfg,
        as_of_utc=cutoff,
        games=(g1,),
        game_id=g1.game_id,
        regions="eu",
    )
    assert budget_uncached.target_cached is False

    # Build reusable TOTAL OVER 216.5 events (main with CONSENSUS, alt with sharp + retail)
    ev_main_consensus_g1 = _make_event(
        game=g1,
        event_id="ev-t5-1",
        markets=(
            _make_consensus(
                (
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-t5-1",
                        bookmaker_key="draftkings",
                        is_sharp=False,
                        market=MarketType.TOTAL,
                        is_alternate=False,
                        line=216.5,
                        odds_a=1.45,
                        odds_b=2.82,
                        now_utc=cutoff,
                    ),
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-t5-1",
                        bookmaker_key="fanduel",
                        is_sharp=False,
                        market=MarketType.TOTAL,
                        is_alternate=False,
                        line=216.5,
                        odds_a=1.50,
                        odds_b=2.68,
                        now_utc=cutoff,
                    ),
                ),
                sharp_key=None,
            ),
        ),
        now_utc=cutoff,
    )
    ev_main_g2 = _make_event(
        game=g2,
        event_id="ev-t5-2",
        markets=(),
        now_utc=cutoff,
    )
    ev_alt_g1_qual = _make_event(
        game=g1,
        event_id="ev-t5-1",
        markets=(
            _make_consensus(
                (
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-t5-1",
                        bookmaker_key="pinnacle",
                        is_sharp=True,
                        market=MarketType.TOTAL,
                        is_alternate=True,
                        line=216.5,
                        odds_a=1.40,
                        odds_b=3.05,
                        now_utc=cutoff,
                    ),
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-t5-1",
                        bookmaker_key="draftkings",
                        is_sharp=False,
                        market=MarketType.TOTAL,
                        is_alternate=True,
                        line=216.5,
                        odds_a=1.50,
                        odds_b=2.68,
                        now_utc=cutoff,
                    ),
                )
            ),
        ),
        now_utc=cutoff,
    )

    # Batch truncation warning (> max_events) + non-sharp CONSENSUS main line + alt warning + missing news_text
    odds_trunc = _StubOddsClient(
        league_events=(ev_main_consensus_g1, ev_main_g2),
        alt_by_event_id={"ev-t5-1": ev_alt_g1_qual, "ev-t5-2": ev_main_g2},
        alt_warnings=(
            OddsWarning(code=OddsWarningCode.MALFORMED_UPSTREAM_RECORD, message="Skipped bad book"),
        ),
        now_utc=cutoff,
    )
    res_trunc = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g1, g2),
        odds_client=odds_trunc,
        cache_store=cache_store,
        env_settings=env_mock,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGemini(flag=QualitativeFlag.CLEAR),
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, max_events=1),
        clock_fn=lambda: cutoff,
    )
    assert any("Se limito el lote" in w for w in res_trunc.warnings)
    assert any("alt_odds[" in w for w in res_trunc.warnings)
    assert any("Missing news_text/image" in w for w in res_trunc.warnings)
    assert res_trunc.game_results[0].signals[0].verdict is SignalVerdict.REVISION_MANUAL
    assert res_trunc.game_results[0].signals[0].stake_pct == 0.0

    # request.game_id set when batch.matched is empty -> SignalNotFoundError
    with pytest.raises(SignalNotFoundError):
        analyze_high_prob_alternates(
            league_config=cfg,
            games=(g1,),
            odds_client=_StubOddsClient(league_events=(), alt_by_event_id={}, now_utc=cutoff),
            cache_store=cache_store,
            env_settings=env_mock,
            stats_repo=stats_repo,
            paper_repo=paper_repo,
            gemini_client=_StubGemini(),
            fitted_model=model,
            as_of_utc=cutoff,
            request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=g1.game_id),
            clock_fn=lambda: cutoff,
        )

    # critical_data_complete=False (unknown teams with 0 history)
    g_cold = g1.model_copy(
        update={
            "game_id": "cold-game-1",
            "home_team_id": "UNKNOWN_H",
            "home_team_name": "Unknown Home",
            "away_team_id": "UNKNOWN_A",
            "away_team_name": "Unknown Away",
        }
    )
    ev_cold = _make_event(game=g_cold, event_id="ev-cold-1", markets=(), now_utc=cutoff)
    res_cold = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g_cold,),
        odds_client=_StubOddsClient(
            league_events=(ev_cold,),
            alt_by_event_id={"ev-cold-1": ev_cold},
            now_utc=cutoff,
        ),
        cache_store=cache_store,
        env_settings=env_mock,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGemini(),
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=g_cold.game_id),
        clock_fn=lambda: cutoff,
    )
    assert res_cold.game_results[0].critical_data_complete is False
    assert res_cold.game_results[0].signals == ()

    # include_qualifying_main_lines=False + image-only Gemini + PerGameCapStatus.CAPPED & EXHAUSTED
    tight_sanity = DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NBA].model_copy(
        update={
            "max_game_exposure_fraction": 0.002,
            "block_duplicate_approved_side_same_day": False,
        }
    )
    png_img = ImageAttachment(
        mime_type=AllowedImageMimeType.PNG,
        data_bytes=b"\x89PNG\r\n\x1a\n" + b"\x00" * 16,
    )
    gemini_img = _StubGemini(flag=QualitativeFlag.CLEAR)
    odds_cap = _StubOddsClient(
        league_events=(ev_main_consensus_g1,),
        alt_by_event_id={"ev-t5-1": ev_alt_g1_qual},
        now_utc=cutoff,
    )
    policy_alt_only = HighProbPolicy(
        league_id=LeagueId.NBA, include_qualifying_main_lines=False
    )
    res_cap1 = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g1,),
        odds_client=odds_cap,
        cache_store=cache_store,
        env_settings=env_mock,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=gemini_img,
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=g1.game_id),
        policy=policy_alt_only,
        sanity_policy=tight_sanity,
        image=png_img,
        clock_fn=lambda: cutoff,
    )
    assert len(gemini_img.calls) == 1
    assert "Visual lineup/injury attachment" in gemini_img.calls[0].news_text
    sig_cap1 = res_cap1.game_results[0].signals[0]
    assert sig_cap1.verdict is SignalVerdict.APROBAR
    assert abs(sig_cap1.stake_pct - 0.2) < 1e-6
    sg1 = SanityGuardAudit.model_validate_json(
        json.dumps(json.loads(sig_cap1.raw_odds_json)["sanity_guard"])
    )
    assert sg1.per_game_cap_status is PerGameCapStatus.CAPPED

    # Second call with same tight cap hits EXHAUSTED
    res_cap2 = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g1,),
        odds_client=odds_cap,
        cache_store=cache_store,
        env_settings=env_mock,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGemini(flag=QualitativeFlag.CLEAR),
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=g1.game_id, news_text="Sano"),
        policy=policy_alt_only,
        sanity_policy=tight_sanity,
        clock_fn=lambda: cutoff,
    )
    sig_cap2 = res_cap2.game_results[0].signals[0]
    assert sig_cap2.verdict is SignalVerdict.DESCARTAR
    assert sig_cap2.stake_pct == 0.0
    assert CircuitBreaker.DAILY_EXPOSURE_EXHAUSTED in sig_cap2.breakers
    sg2 = SanityGuardAudit.model_validate_json(
        json.dumps(json.loads(sig_cap2.raw_odds_json)["sanity_guard"])
    )
    assert sg2.per_game_cap_status is PerGameCapStatus.EXHAUSTED

    # EV sanity rail triggered + Gemini BLOCK -> DESCARTAR (not REVISION_MANUAL)
    ev_alt_extreme = _make_event(
        game=g1,
        event_id="ev-t5-1",
        markets=(
            _make_consensus(
                (
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-t5-1",
                        bookmaker_key="pinnacle",
                        is_sharp=True,
                        market=MarketType.TOTAL,
                        is_alternate=True,
                        line=240.5,
                        odds_a=3.10,
                        odds_b=1.39,
                        now_utc=cutoff,
                    ),
                    _make_quote(
                        league_id=LeagueId.NBA,
                        event_id="ev-t5-1",
                        bookmaker_key="retail_crazy",
                        is_sharp=False,
                        market=MarketType.TOTAL,
                        is_alternate=True,
                        line=240.5,
                        odds_a=2.22,
                        odds_b=1.75,
                        now_utc=cutoff,
                    ),
                )
            ),
        ),
        now_utc=cutoff,
    )
    open_sanity = DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NBA].model_copy(
        update={
            "max_game_exposure_fraction": 0.02,
            "max_picks_per_game": 2,
            "block_duplicate_approved_side_same_day": False,
        }
    )
    res_block = analyze_high_prob_alternates(
        league_config=cfg,
        games=(g1,),
        odds_client=_StubOddsClient(
            league_events=(ev_main_consensus_g1,),
            alt_by_event_id={"ev-t5-1": ev_alt_extreme},
            now_utc=cutoff,
        ),
        cache_store=cache_store,
        env_settings=env_mock,
        stats_repo=stats_repo,
        paper_repo=paper_repo,
        gemini_client=_StubGemini(flag=QualitativeFlag.BLOCK),
        fitted_model=model,
        as_of_utc=cutoff,
        request=AnalyzeHighProbRequest(as_of_utc=cutoff, game_id=g1.game_id, news_text="Estrella fuera"),
        policy=policy_alt_only,
        sanity_policy=open_sanity,
        clock_fn=lambda: cutoff,
    )
    sig_block = res_block.game_results[0].signals[0]
    assert sig_block.verdict is SignalVerdict.DESCARTAR
    assert sig_block.stake_pct == 0.0
    sg_block = SanityGuardAudit.model_validate_json(
        json.dumps(json.loads(sig_block.raw_odds_json)["sanity_guard"])
    )
    assert sg_block.ev_sanity_rail_triggered is True

    # NCAAB policy invariants
    ncaab_cfg = load_league_config(LeagueId.NCAAB)
    ncaab_hp = DEFAULT_HIGH_PROB_POLICIES[LeagueId.NCAAB]
    ncaab_sanity = DEFAULT_LEAGUE_SANITY_POLICIES[LeagueId.NCAAB]
    assert ncaab_cfg.min_ev_pct == 3.0
    assert ncaab_hp.min_blended_prob == 0.67
    assert ncaab_sanity.max_game_exposure_fraction == 0.015

