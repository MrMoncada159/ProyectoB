"""On-demand High-Probability (>= 67%) alternate line analysis and quota protection (Spec 15)."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import math

from backend.adapters.clock import format_utc_iso, utc_now, validate_as_of_utc
from backend.adapters.env_settings import EnvSettings, ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    ExternalAPIError,
)
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_contracts import GameRecord
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.core_math import (
    CircuitBreaker,
    EVInput,
    EVResult,
    MarketType,
    OutcomeProbabilities,
    RiskGuards,
    Selection,
    StakeInput,
    expected_value,
    line_probabilities,
    stake_decision,
)
from backend.core_math.contracts import OVERROUND_TOL
from backend.gemini import (
    GeminiAuditRequest,
    GeminiAuditResult,
    GeminiContextClient,
    ImageAttachment,
    SignalVerdict,
    resolve_signal_verdict,
)
from backend.leagues import LeagueConfig, LeagueId
from backend.modeling import (
    FeatureBuilder,
    FittedProjectionModel,
    TargetGame,
    project,
)
from backend.odds import (
    DEFAULT_ODDS_REGIONS,
    DEFAULT_SHARP_BOOKMAKERS,
    BestSideOffer,
    BookmakerMarketQuote,
    MarketConsensus,
    NormalizedOddsEvent,
    OddsApiMarketKey,
    OddsClient,
    ReferenceSource,
    match_odds_events_to_games,
    normalize_event_odds_payload,
    normalize_league_odds_payload,
)
from backend.pipeline.contracts import (
    DEFAULT_HIGH_PROB_POLICIES,
    DEFAULT_LEAGUE_SANITY_POLICIES,
    AnalysisMode,
    AnalyzeHighProbRequest,
    HighProbAnalysisResponse,
    HighProbBudgetResponse,
    HighProbFilterAudit,
    HighProbPolicy,
    HighProbQuotaSummary,
    LeagueInjuriesSnapshot,
    LeagueSanityPolicy,
    MarketGateMode,
    PerGameCapStatus,
    SanityGuardAudit,
    normalize_odds_regions,
)
from backend.pipeline.espn_injuries import format_matchup_injury_context
from backend.pipeline.exceptions import DataLeakageError, LeagueIsolationError
from backend.pipeline.market_sanity import blend_outcome_probabilities
from backend.services.contracts import GameAnalysisResult, SignalRecord
from backend.services.exceptions import SignalNotFoundError
from backend.services.repository import PaperTradingRepository
from backend.services.settlement import selection_line_from_consensus

_MAIN_MARKETS_PARAM = f"{OddsApiMarketKey.SPREADS.value},{OddsApiMarketKey.TOTALS.value}"
_ALT_MARKETS_PARAM = (
    f"{OddsApiMarketKey.ALTERNATE_SPREADS.value},{OddsApiMarketKey.ALTERNATE_TOTALS.value}"
)
_EXPOSURE_EPS = 1e-12
_PAGE_LIMIT = 500
_MAX_WARNING_LEN = 500


@dataclass(frozen=True, slots=True)
class _VigMeta:
    reference_overround: float
    reference_margin_pct: float
    kept_books_count: int
    discarded_high_vig_books_count: int


@dataclass(frozen=True, slots=True)
class _HighProbCandidate:
    consensus: MarketConsensus
    offer: BestSideOffer
    market_fair_prob: float
    selection_line: float
    group_key: tuple[MarketType, Selection]
    probs_raw: OutcomeProbabilities
    ev_raw: EVResult
    probs_eff: OutcomeProbabilities
    ev_eff: EVResult
    q_model_raw: float
    q_eff: float
    blend_weight: float
    vig_meta: _VigMeta


def estimate_alt_credits_per_event(regions_tuple: tuple[str, ...]) -> int:
    """Estimate The Odds API credits per uncached event (2 alt markets x regions)."""
    return 2 * max(1, len(regions_tuple))


def build_alternate_odds_cache_key(
    *,
    league_config: LeagueConfig,
    odds_event_id: str,
    regions: str,
) -> str:
    """Build deterministic SQLite cache key matching TheOddsApiClient alternate endpoint."""
    clean_event_id = odds_event_id.strip()
    normalized, _ = normalize_odds_regions(regions)
    endpoint = (
        f"/v4/sports/{league_config.odds_api_sport_key}/events/{clean_event_id}/odds"
    )
    params: dict[str, str] = {
        "regions": normalized,
        "markets": _ALT_MARKETS_PARAM,
        "oddsFormat": "decimal",
        "dateFormat": "iso",
    }
    cache_key, _ = SQLiteCacheStore.build_cache_key(
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint=endpoint,
        sanitized_params=params,
    )
    return cache_key


def build_league_odds_cache_key(
    *,
    league_config: LeagueConfig,
    regions: str = DEFAULT_ODDS_REGIONS,
) -> str:
    """Build deterministic SQLite cache key matching TheOddsApiClient league odds endpoint."""
    normalized, _ = normalize_odds_regions(regions)
    endpoint = f"/v4/sports/{league_config.odds_api_sport_key}/odds"
    params: dict[str, str] = {
        "regions": normalized,
        "markets": _MAIN_MARKETS_PARAM,
        "oddsFormat": "decimal",
        "dateFormat": "iso",
    }
    cache_key, _ = SQLiteCacheStore.build_cache_key(
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint=endpoint,
        sanitized_params=params,
    )
    return cache_key


def _resolve_policy(
    league_id: LeagueId,
    policy: HighProbPolicy | None,
) -> HighProbPolicy:
    active = DEFAULT_HIGH_PROB_POLICIES[league_id] if policy is None else policy
    if active.league_id is not league_id:
        raise LeagueIsolationError(
            f"HighProbPolicy league {active.league_id.value!r} does not match {league_id.value!r}"
        )
    return active


def _resolve_sanity_policy(
    league_id: LeagueId,
    sanity_policy: LeagueSanityPolicy | None,
) -> LeagueSanityPolicy:
    active = (
        DEFAULT_LEAGUE_SANITY_POLICIES[league_id]
        if sanity_policy is None
        else sanity_policy
    )
    if active.league_id is not league_id:
        raise LeagueIsolationError(
            f"LeagueSanityPolicy league {active.league_id.value!r} does not match {league_id.value!r}"
        )
    return active


def _sharp_priority_map(sharp_bookmakers: Sequence[str]) -> dict[str, int]:
    priority: dict[str, int] = {}
    for idx, key in enumerate(sharp_bookmakers):
        cleaned = key.strip().lower()
        if cleaned and cleaned not in priority:
            priority[cleaned] = idx
    return priority


def _consensus_vig_meta(
    consensus: MarketConsensus,
    sharp_priority: Mapping[str, int],
) -> _VigMeta:
    if (
        consensus.reference_source is ReferenceSource.SHARP_BOOKMAKER
        and consensus.reference_bookmaker_key is not None
    ):
        ref_quote = next(
            (
                q
                for q in consensus.quotes
                if q.bookmaker_key == consensus.reference_bookmaker_key
            ),
            None,
        )
        if ref_quote is not None:
            return _VigMeta(
                reference_overround=ref_quote.devig.overround,
                reference_margin_pct=max(0.0, ref_quote.devig.margin_pct),
                kept_books_count=len(consensus.quotes),
                discarded_high_vig_books_count=0,
            )
    _ = sharp_priority
    count = len(consensus.quotes)
    mean_ovr = math.fsum(q.devig.overround for q in consensus.quotes) / count
    mean_margin = math.fsum(q.devig.margin_pct for q in consensus.quotes) / count
    return _VigMeta(
        reference_overround=mean_ovr,
        reference_margin_pct=max(0.0, mean_margin),
        kept_books_count=count,
        discarded_high_vig_books_count=0,
    )


def filter_alternate_consensus_by_vig(
    *,
    consensus: MarketConsensus,
    policy: HighProbPolicy,
    sharp_bookmakers: Sequence[str] = DEFAULT_SHARP_BOOKMAKERS,
) -> tuple[MarketConsensus | None, str | None, _VigMeta | None]:
    """Filter high-vig quotes on one alternate line and rebuild consensus cleanly."""
    ceiling = policy.max_alt_overround + OVERROUND_TOL
    kept: list[BookmakerMarketQuote] = [
        q for q in consensus.quotes if q.devig.overround <= ceiling
    ]
    discarded_count = len(consensus.quotes) - len(kept)
    if not kept:
        return None, "high_vig", None

    sharp_priority = _sharp_priority_map(sharp_bookmakers)
    ordered = tuple(sorted(kept, key=lambda q: (not q.is_sharp, q.bookmaker_key)))
    sharp_quotes = [
        q for q in ordered if q.is_sharp and q.bookmaker_key in sharp_priority
    ]
    if sharp_quotes:
        ref_quote = min(
            sharp_quotes,
            key=lambda q: (sharp_priority[q.bookmaker_key], q.bookmaker_key),
        )
        reference_source = ReferenceSource.SHARP_BOOKMAKER
        reference_bookmaker_key: str | None = ref_quote.bookmaker_key
        prob_a, prob_b = ref_quote.devig.fair_probabilities
        fair_odds_a, fair_odds_b = ref_quote.devig.fair_odds
        ref_overround = ref_quote.devig.overround
        ref_margin_pct = max(0.0, ref_quote.devig.margin_pct)
    else:
        if len(ordered) < policy.min_consensus_books_without_sharp:
            return None, "no_sharp_consensus", None
        reference_source = ReferenceSource.CONSENSUS
        reference_bookmaker_key = None
        mean_a = math.fsum(q.devig.fair_probabilities[0] for q in ordered) / len(ordered)
        mean_b = math.fsum(q.devig.fair_probabilities[1] for q in ordered) / len(ordered)
        total = math.fsum((mean_a, mean_b))
        prob_a = mean_a / total
        prob_b = mean_b / total
        fair_odds_a = 1.0 / prob_a
        fair_odds_b = 1.0 / prob_b
        ref_overround = math.fsum(q.devig.overround for q in ordered) / len(ordered)
        ref_margin_pct = max(
            0.0, math.fsum(q.devig.margin_pct for q in ordered) / len(ordered)
        )

    best_a = min(
        ordered,
        key=lambda q: (-q.side_a_odds, not q.is_sharp, q.bookmaker_key),
    )
    best_b = min(
        ordered,
        key=lambda q: (-q.side_b_odds, not q.is_sharp, q.bookmaker_key),
    )
    rebuilt = MarketConsensus(
        league_id=consensus.league_id,
        odds_event_id=consensus.odds_event_id,
        market=consensus.market,
        is_alternate=consensus.is_alternate,
        line=consensus.line,
        devig_method=consensus.devig_method,
        reference_source=reference_source,
        reference_bookmaker_key=reference_bookmaker_key,
        reference_fair_prob_a=prob_a,
        reference_fair_prob_b=prob_b,
        reference_fair_odds_a=fair_odds_a,
        reference_fair_odds_b=fair_odds_b,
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
        quotes=ordered,
    )
    meta = _VigMeta(
        reference_overround=ref_overround,
        reference_margin_pct=ref_margin_pct,
        kept_books_count=len(ordered),
        discarded_high_vig_books_count=discarded_count,
    )
    return rebuilt, None, meta


def merge_event_with_alternates(
    main_event: NormalizedOddsEvent,
    alt_event: NormalizedOddsEvent,
) -> NormalizedOddsEvent:
    """Combine main lines from main_event with alternate lines from alt_event."""
    if (
        main_event.league_id is not alt_event.league_id
        or main_event.odds_event_id != alt_event.odds_event_id
    ):
        raise LeagueIsolationError(
            "Cannot merge alternate odds across different league_id or odds_event_id"
        )
    merged: dict[tuple[MarketType, bool, float], MarketConsensus] = {}
    for consensus in main_event.markets:
        if not consensus.is_alternate:
            merged[(consensus.market, False, consensus.line)] = consensus
    for consensus in alt_event.markets:
        if consensus.is_alternate:
            merged[(consensus.market, True, consensus.line)] = consensus
    ordered = tuple(
        merged[k]
        for k in sorted(merged, key=lambda item: (item[0].value, item[1], item[2]))
    )
    return NormalizedOddsEvent(
        league_id=main_event.league_id,
        odds_event_id=main_event.odds_event_id,
        sport_key=main_event.sport_key,
        commence_time_utc=main_event.commence_time_utc,
        home_team=main_event.home_team,
        away_team=main_event.away_team,
        fetched_at_utc=max(main_event.fetched_at_utc, alt_event.fetched_at_utc),
        markets=ordered,
    )


def get_high_prob_budget(
    *,
    cache_store: SQLiteCacheStore,
    env_settings: EnvSettings,
    league_config: LeagueConfig,
    as_of_utc: datetime,
    games: Sequence[GameRecord] = (),
    game_id: str | None = None,
    regions: str | None = None,
    policy: HighProbPolicy | None = None,
    redactor: SecretRedactor | None = None,
) -> HighProbBudgetResponse:
    """Strictly read-only pre-flight quota check (0 outbound HTTP calls)."""
    cutoff = validate_as_of_utc(as_of_utc)
    active_policy = _resolve_policy(league_config.league_id, policy)
    regions_norm, regions_tuple = normalize_odds_regions(
        regions, active_policy.alternate_regions
    )
    active_redactor = SecretRedactor() if redactor is None else redactor
    min_ev = (
        league_config.min_ev_pct
        if active_policy.min_ev_pct_override is None
        else active_policy.min_ev_pct_override
    )
    usage_date = cutoff.strftime("%Y-%m-%d")
    used = cache_store.count_usage(
        provider=ExternalProvider.ODDS_API, usage_date_utc=usage_date
    )
    limit = env_settings.daily_limit_for(ExternalProvider.ODDS_API)
    remaining = max(0, limit - used)
    credits_per_event = estimate_alt_credits_per_event(regions_tuple)

    warnings: list[str] = []
    target_game_id = game_id.strip() if isinstance(game_id, str) and game_id.strip() else None
    target_cached: bool | None = None
    if env_settings.mock_mode:
        warnings.append("MOCK_MODE activo: las lineas alternativas usan fixtures locales (0 creditos).")
        if target_game_id is not None:
            target_cached = True
    elif target_game_id is not None:
        target_game = next(
            (g for g in games if g.game_id == target_game_id and g.league_id is league_config.league_id),
            None,
        )
        if target_game is not None:
            league_key = build_league_odds_cache_key(
                league_config=league_config, regions=DEFAULT_ODDS_REGIONS
            )
            cached_league = cache_store.get_cached(league_key)
            if cached_league is not None:
                try:
                    events, _ = normalize_league_odds_payload(
                        payload_json=cached_league.payload_json,
                        league_config=league_config,
                        fetched_at_utc=cached_league.fetched_at_utc,
                        redactor=active_redactor,
                    )
                    batch = match_odds_events_to_games(
                        league_config=league_config,
                        odds_events=events,
                        candidate_games=(target_game,),
                    )
                    if batch.matched:
                        alt_key = build_alternate_odds_cache_key(
                            league_config=league_config,
                            odds_event_id=batch.matched[0].odds_event.odds_event_id,
                            regions=regions_norm,
                        )
                        cached_alt = cache_store.get_cached(alt_key)
                        target_cached = (
                            cached_alt is not None
                            and cutoff
                            < cached_alt.fetched_at_utc
                            + timedelta(seconds=active_policy.alternate_cache_ttl_seconds)
                        )
                except AdapterValidationError:
                    target_cached = None

    can_fetch_live = (
        env_settings.mock_mode
        or target_cached is True
        or remaining > active_policy.daily_quota_reserve
    )
    if not env_settings.mock_mode and remaining <= active_policy.daily_quota_reserve:
        warnings.append(
            f"Reserva diaria protegida ({remaining}/{limit} restantes <= reserva "
            f"{active_policy.daily_quota_reserve}): nuevas consultas en vivo bloqueadas."
        )

    return HighProbBudgetResponse(
        league_id=league_config.league_id,
        as_of_utc=cutoff,
        mock_mode=env_settings.mock_mode,
        min_blended_prob=active_policy.min_blended_prob,
        min_ev_pct_applied=min_ev,
        max_alt_overround=active_policy.max_alt_overround,
        odds_api_used=used,
        odds_api_limit=limit,
        odds_api_remaining=remaining,
        daily_quota_reserve=active_policy.daily_quota_reserve,
        max_events_per_request=active_policy.max_events_per_request,
        alternate_regions=regions_norm,
        estimated_credits_per_uncached_event=credits_per_event,
        target_game_id=target_game_id,
        target_cached=target_cached,
        can_fetch_live=can_fetch_live,
        warnings=tuple(warnings),
    )


def _serialize_high_prob_offer_json(
    *,
    consensus: MarketConsensus,
    selection: Selection,
    selection_line: float,
    bookmaker_key: str,
    decimal_odds: float,
    market_fair_prob: float,
    bookmaker_last_update_utc: datetime,
    sanity_guard: SanityGuardAudit,
    high_prob_filter: HighProbFilterAudit,
    redactor: SecretRedactor,
) -> str:
    payload: dict[str, object] = {
        "bookmaker_key": bookmaker_key,
        "consensus_line": consensus.line,
        "decimal_odds": decimal_odds,
        "high_prob_filter": high_prob_filter.model_dump(mode="json"),
        "is_alternate": consensus.is_alternate,
        "last_update_utc": format_utc_iso(bookmaker_last_update_utc),
        "market": consensus.market.value,
        "market_fair_prob": market_fair_prob,
        "odds_event_id": consensus.odds_event_id,
        "reference_bookmaker_key": consensus.reference_bookmaker_key,
        "reference_source": consensus.reference_source.value,
        "sanity_guard": sanity_guard.model_dump(mode="json"),
        "selection": selection.value,
        "selection_line": selection_line,
    }
    return redactor.sanitize(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    )


def _query_cross_mode_game_exposure(
    *,
    paper_repo: PaperTradingRepository,
    league_id: LeagueId,
    game_id: str,
    usage_date_utc: str,
    cutoff: datetime,
) -> tuple[float, set[tuple[MarketType, Selection]], int]:
    used_pct = 0.0
    approved_sides: set[tuple[MarketType, Selection]] = set()
    approved_count = 0
    offset = 0
    while True:
        page = paper_repo.list_signals(
            league_id=league_id,
            as_of_utc=cutoff,
            verdict=SignalVerdict.APROBAR,
            game_id=game_id,
            limit=_PAGE_LIMIT,
            offset=offset,
        )
        for sig in page:
            if sig.usage_date_utc == usage_date_utc:
                used_pct += sig.stake_pct
                approved_count += 1
                approved_sides.add((sig.market, sig.selection))
        if len(page) < _PAGE_LIMIT:
            break
        offset += _PAGE_LIMIT
    return used_pct / 100.0, approved_sides, approved_count


def _deduplicate_high_prob_candidates(
    candidates: Sequence[_HighProbCandidate],
) -> tuple[list[tuple[_HighProbCandidate, int]], int]:
    grouped: dict[tuple[MarketType, Selection], list[_HighProbCandidate]] = {}
    for cand in candidates:
        grouped.setdefault(cand.group_key, []).append(cand)

    winners: list[tuple[_HighProbCandidate, int]] = []
    total_collapsed = 0
    for key in sorted(grouped, key=lambda item: (item[0].value, item[1].value)):
        group = grouped[key]
        best = min(
            group,
            key=lambda c: (
                -c.ev_eff.ev_pct,
                -c.q_eff,
                -c.offer.decimal_odds,
                0 if c.consensus.reference_source is ReferenceSource.SHARP_BOOKMAKER else 1,
                abs(c.selection_line),
                c.offer.bookmaker_key,
            ),
        )
        collapsed = len(group) - 1
        total_collapsed += collapsed
        winners.append((best, collapsed))

    winners.sort(
        key=lambda item: (
            -item[0].ev_eff.ev_pct,
            -item[0].q_eff,
            item[0].consensus.market.value,
            item[0].offer.selection.value,
            item[0].offer.bookmaker_key,
        )
    )
    return winners, total_collapsed


def _get_or_run_gemini(
    *,
    gemini_client: GeminiContextClient,
    cache: dict[str, GeminiAuditResult],
    league_config: LeagueConfig,
    game: GameRecord,
    as_of_utc: datetime,
    news_text: str | None,
    image: ImageAttachment | None,
    math_passed: bool,
    manual_override: bool,
) -> GeminiAuditResult | None:
    clean_news = news_text.strip() if news_text is not None else ""
    if not clean_news and image is None:
        return None
    if not math_passed and not manual_override:
        return None
    if game.game_id in cache:
        return cache[game.game_id]
    effective_news = (
        clean_news
        if clean_news
        else "Visual lineup/injury attachment supplied for qualitative audit."
    )
    req = GeminiAuditRequest(
        league_id=league_config.league_id,
        game_id=game.game_id,
        home_team=game.home_team_name,
        away_team=game.away_team_name,
        tipoff_utc=game.tipoff_utc,
        as_of_utc=as_of_utc,
        news_text=effective_news,
        image=image,
        math_passed=math_passed,
        manual_override=manual_override,
    )
    result = gemini_client.audit_context(league_config=league_config, request=req)
    cache[game.game_id] = result
    return result


def analyze_high_prob_alternates(
    *,
    league_config: LeagueConfig,
    games: Sequence[GameRecord],
    odds_client: OddsClient,
    cache_store: SQLiteCacheStore,
    env_settings: EnvSettings,
    stats_repo: StatsHistoryRepository,
    paper_repo: PaperTradingRepository,
    gemini_client: GeminiContextClient,
    fitted_model: FittedProjectionModel,
    as_of_utc: datetime,
    request: AnalyzeHighProbRequest,
    injuries_snapshot_fn: Callable[[LeagueId, datetime], LeagueInjuriesSnapshot] | None = None,
    policy: HighProbPolicy | None = None,
    sanity_policy: LeagueSanityPolicy | None = None,
    sharp_bookmakers: Sequence[str] = DEFAULT_SHARP_BOOKMAKERS,
    image: ImageAttachment | None = None,
    redactor: SecretRedactor | None = None,
    clock_fn: Callable[[], datetime] = utc_now,
) -> HighProbAnalysisResponse:
    """Run on-demand High-Probability (>= 67%) alternate line analysis with strict quota guards."""
    cutoff = validate_as_of_utc(as_of_utc)
    league_id = league_config.league_id
    active_policy = _resolve_policy(league_id, policy)
    active_sanity = _resolve_sanity_policy(league_id, sanity_policy)
    active_redactor = SecretRedactor() if redactor is None else redactor
    regions_norm, regions_tuple = normalize_odds_regions(
        request.regions, active_policy.alternate_regions
    )
    credits_per_event = estimate_alt_credits_per_event(regions_tuple)
    min_ev_applied = (
        league_config.min_ev_pct
        if active_policy.min_ev_pct_override is None
        else active_policy.min_ev_pct_override
    )
    if fitted_model.league_id is not league_id:
        raise LeagueIsolationError(
            f"Model league {fitted_model.league_id.value!r} does not match {league_id.value!r}"
        )
    if fitted_model.fit_as_of_utc > cutoff:
        raise DataLeakageError(
            f"Model {fitted_model.model_version} fit_as_of_utc "
            f"{format_utc_iso(fitted_model.fit_as_of_utc)} > as_of_utc {format_utc_iso(cutoff)}"
        )

    usage_date = cutoff.strftime("%Y-%m-%d")
    daily_limit = env_settings.daily_limit_for(ExternalProvider.ODDS_API)
    odds_result = odds_client.fetch_league_odds(league_config=league_config)
    warnings: list[str] = [
        active_redactor.sanitize(f"odds[{w.code.value}]: {w.message}")[:_MAX_WARNING_LEN]
        for w in odds_result.warnings
    ]

    candidate_games: Sequence[GameRecord]
    if request.game_id is not None:
        target_id = request.game_id.strip()
        target_game = next(
            (g for g in games if g.game_id == target_id and g.league_id is league_id),
            None,
        )
        if target_game is None:
            raise SignalNotFoundError(
                f"Game {target_id!r} not found for league {league_id.value}"
            )
        candidate_games = (target_game,)
    else:
        candidate_games = tuple(g for g in games if g.league_id is league_id)

    batch = match_odds_events_to_games(
        league_config=league_config,
        odds_events=odds_result.data,
        candidate_games=candidate_games,
    )
    for w in batch.warnings:
        warnings.append(
            active_redactor.sanitize(f"matcher[{w.code.value}]: {w.message}")[:_MAX_WARNING_LEN]
        )
    if request.game_id is not None and not batch.matched:
        raise SignalNotFoundError(
            f"No unambiguous odds event matched game {request.game_id!r} in {league_id.value}"
        )

    ordered_matched = sorted(
        batch.matched,
        key=lambda m: (m.game.tipoff_utc, m.game.game_id),
    )
    event_cap = (
        1
        if request.game_id is not None
        else min(request.max_events, active_policy.max_events_per_request)
    )
    selected_matched = ordered_matched[:event_cap]
    if len(ordered_matched) > event_cap:
        warnings.append(
            f"Se limito el lote de Alta Probabilidad a {event_cap} evento(s) "
            f"(de {len(ordered_matched)} emparejados) para proteger la cuota diaria."
        )

    injury_snapshot: LeagueInjuriesSnapshot | None = None
    if injuries_snapshot_fn is not None and selected_matched:
        injury_snapshot = injuries_snapshot_fn(league_id, cutoff)
        for item in injury_snapshot.warnings:
            if item and item not in warnings:
                warnings.append(active_redactor.sanitize(item)[:_MAX_WARNING_LEN])

    sharp_priority = _sharp_priority_map(sharp_bookmakers)
    feature_builder = FeatureBuilder.from_hyperparams(
        repository=stats_repo,
        league_config=league_config,
        hyperparams=fitted_model.hyperparams,
    )
    game_results: list[GameAnalysisResult] = []

    events_served_from_cache = 0
    events_fetched_live = 0
    skipped_due_to_reserve = 0
    candidates_evaluated = 0
    discarded_high_vig = 0
    discarded_no_sharp_consensus = 0
    discarded_low_prob = 0
    discarded_low_market_prob = 0
    discarded_low_ev = 0
    qualifying_persisted = 0
    approved_signals_total = 0
    partial = False
    hard_cap_blocked = odds_result.hard_cap_blocked

    for matched in selected_matched:
        game = matched.game
        main_event = matched.odds_event
        if cutoff > game.tipoff_utc:
            raise DataLeakageError(
                f"Cannot analyze game {game.game_id} after tipoff: "
                f"{format_utc_iso(cutoff)} > {format_utc_iso(game.tipoff_utc)}"
            )

        alt_event: NormalizedOddsEvent | None = None
        if env_settings.mock_mode:
            alt_res = odds_client.fetch_event_alternate_odds(
                league_config=league_config,
                odds_event_id=main_event.odds_event_id,
                regions=regions_norm,
            )
            alt_event = alt_res.data
            events_served_from_cache += 1
            for w in alt_res.warnings:
                warnings.append(
                    active_redactor.sanitize(f"alt_odds[{w.code.value}]: {w.message}")[
                        :_MAX_WARNING_LEN
                    ]
                )
        else:
            alt_cache_key = build_alternate_odds_cache_key(
                league_config=league_config,
                odds_event_id=main_event.odds_event_id,
                regions=regions_norm,
            )
            cached_alt = cache_store.get_cached(alt_cache_key)
            now_utc = validate_as_of_utc(clock_fn())
            if cached_alt is not None and now_utc < cached_alt.fetched_at_utc + timedelta(
                seconds=active_policy.alternate_cache_ttl_seconds
            ):
                alt_event, norm_warnings = normalize_event_odds_payload(
                    payload_json=cached_alt.payload_json,
                    league_config=league_config,
                    fetched_at_utc=cached_alt.fetched_at_utc,
                    sharp_bookmakers=sharp_bookmakers,
                    redactor=active_redactor,
                )
                events_served_from_cache += 1
                for w in norm_warnings:
                    warnings.append(
                        active_redactor.sanitize(f"alt_odds[{w.code.value}]: {w.message}")[
                            :_MAX_WARNING_LEN
                        ]
                    )
            else:
                used_now = cache_store.count_usage(
                    provider=ExternalProvider.ODDS_API, usage_date_utc=usage_date
                )
                remaining_now = max(0, daily_limit - used_now)
                if remaining_now <= active_policy.daily_quota_reserve:
                    skipped_due_to_reserve += 1
                    partial = True
                    hard_cap_blocked = True
                    warnings.append(
                        f"Reserva diaria protegida para {game.game_id}: quedan "
                        f"{remaining_now}/{daily_limit} llamadas (reserva "
                        f"{active_policy.daily_quota_reserve}); se omitio consulta en vivo."
                    )
                    continue
                try:
                    alt_res = odds_client.fetch_event_alternate_odds(
                        league_config=league_config,
                        odds_event_id=main_event.odds_event_id,
                        regions=regions_norm,
                    )
                    alt_event = alt_res.data
                    events_fetched_live += 1
                    hard_cap_blocked = hard_cap_blocked or alt_res.hard_cap_blocked
                    for w in alt_res.warnings:
                        warnings.append(
                            active_redactor.sanitize(
                                f"alt_odds[{w.code.value}]: {w.message}"
                            )[:_MAX_WARNING_LEN]
                        )
                except DailyHardCapExceededError as exc:
                    skipped_due_to_reserve += 1
                    partial = True
                    hard_cap_blocked = True
                    warnings.append(active_redactor.sanitize(str(exc))[:_MAX_WARNING_LEN])
                    continue
                except (ExternalAPIError, AdapterValidationError) as exc:
                    partial = True
                    warnings.append(
                        active_redactor.sanitize(
                            f"No se pudieron cargar alternativas para {game.game_id}: {exc}"
                        )[:_MAX_WARNING_LEN]
                    )
                    continue

        merged_event = merge_event_with_alternates(main_event, alt_event)
        features = feature_builder.build_matchup_features(
            target=TargetGame.from_game_record(game),
            as_of_utc=cutoff,
        )
        projection = project(
            model=fitted_model,
            features=features,
            league_config=league_config,
        )
        if not projection.critical_data_complete:
            warnings.append(
                f"Datos historicos insuficientes para {game.game_id}; "
                "no se evaluaron lineas de Alta Probabilidad."
            )
            game_results.append(
                GameAnalysisResult(
                    league_id=league_id,
                    game_id=game.game_id,
                    as_of_utc=cutoff,
                    model_version=projection.model_version,
                    critical_data_complete=False,
                    signals=(),
                    warnings=(),
                )
            )
            continue

        features_json = features.features_json()
        effective_news = (
            format_matchup_injury_context(
                home_team_id=game.home_team_id,
                home_team_name=game.home_team_name,
                away_team_id=game.away_team_id,
                away_team_name=game.away_team_name,
                snapshot=injury_snapshot,
                user_news_text=request.news_text,
            )
            if injury_snapshot is not None
            else request.news_text
        )

        qualifying: list[_HighProbCandidate] = []
        for consensus in merged_event.markets:
            if consensus.is_alternate:
                filtered_consensus, drop_reason, vig_meta = filter_alternate_consensus_by_vig(
                    consensus=consensus,
                    policy=active_policy,
                    sharp_bookmakers=sharp_bookmakers,
                )
                if filtered_consensus is None or vig_meta is None:
                    if drop_reason == "high_vig":
                        discarded_high_vig += 1
                    else:
                        discarded_no_sharp_consensus += 1
                    continue
                active_consensus = filtered_consensus
                active_vig = vig_meta
            else:
                if not active_policy.include_qualifying_main_lines:
                    continue
                active_consensus = consensus
                active_vig = _consensus_vig_meta(consensus, sharp_priority)

            weight = active_sanity.blend_weight_for_market(active_consensus.market)
            offers = (
                (active_consensus.best_side_a, active_consensus.reference_fair_prob_a),
                (active_consensus.best_side_b, active_consensus.reference_fair_prob_b),
            )
            for offer, market_fair_prob in offers:
                candidates_evaluated += 1
                sel_line = selection_line_from_consensus(
                    active_consensus.market, offer.selection, active_consensus.line
                )
                probs_raw = line_probabilities(
                    projection.to_line_probability_input(
                        market=active_consensus.market,
                        selection=offer.selection,
                        line=sel_line,
                    )
                )
                ev_raw = expected_value(
                    EVInput(probabilities=probs_raw, decimal_odds=offer.decimal_odds)
                )
                probs_eff, q_model_raw, _p_mkt, q_eff = blend_outcome_probabilities(
                    probs_raw=probs_raw,
                    market_fair_prob=market_fair_prob,
                    weight=weight,
                    blend_space=active_sanity.blend_space,
                )
                ev_eff = expected_value(
                    EVInput(probabilities=probs_eff, decimal_odds=offer.decimal_odds)
                )
                if q_eff < active_policy.min_blended_prob:
                    discarded_low_prob += 1
                    continue
                if market_fair_prob < active_policy.min_market_fair_prob:
                    discarded_low_market_prob += 1
                    continue
                if ev_eff.ev_pct < min_ev_applied:
                    discarded_low_ev += 1
                    continue
                qualifying.append(
                    _HighProbCandidate(
                        consensus=active_consensus,
                        offer=offer,
                        market_fair_prob=market_fair_prob,
                        selection_line=sel_line,
                        group_key=(active_consensus.market, offer.selection),
                        probs_raw=probs_raw,
                        ev_raw=ev_raw,
                        probs_eff=probs_eff,
                        ev_eff=ev_eff,
                        q_model_raw=q_model_raw,
                        q_eff=q_eff,
                        blend_weight=weight,
                        vig_meta=active_vig,
                    )
                )

        ranked, total_collapsed = _deduplicate_high_prob_candidates(qualifying)
        game_warnings: list[str] = []
        if total_collapsed > 0:
            game_warnings.append(
                f"high_prob_dedup: collapsed {total_collapsed} lower lines into "
                f"{len(ranked)} best offers for {game.game_id}"
            )
        if not ranked:
            game_warnings.append(
                f"Sin jugadas que cumplan simultaneamente prob. >= {active_policy.min_blended_prob * 100:.0f}% "
                f"y EV >= {min_ev_applied:.1f}% para {game.game_id}."
            )

        game_exposure_used, approved_sides_today, approved_count_today = (
            _query_cross_mode_game_exposure(
                paper_repo=paper_repo,
                league_id=league_id,
                game_id=game.game_id,
                usage_date_utc=usage_date,
                cutoff=cutoff,
            )
        )
        cap_game = min(
            active_sanity.max_game_exposure_fraction,
            league_config.stake_limits.max_stake_fraction,
        )
        gemini_cache: dict[str, GeminiAuditResult] = {}
        persisted: list[SignalRecord] = []

        for cand, collapsed_count in ranked:
            game_exposure_before_pct = min(6.0, max(0.0, game_exposure_used * 100.0))
            remaining_game = max(0.0, cap_game - game_exposure_used)
            audit_result: GeminiAuditResult | None = None
            ev_sanity_triggered = False
            gate_mode = active_sanity.market_gate_mode_for(cand.consensus.market)
            spread_cap_triggered = (
                cand.consensus.market is MarketType.SPREAD
                and active_sanity.max_abs_spread is not None
                and abs(cand.selection_line) > active_sanity.max_abs_spread
            )
            market_gate_triggered = False

            if spread_cap_triggered:
                cap_status = PerGameCapStatus.SPREAD_CAP_EXCEEDED
                breakers: tuple[CircuitBreaker, ...] = ()
                verdict = SignalVerdict.DESCARTAR
                recommended_stake_pct = 0.0
                effective_stake_pct = 0.0
                game_warnings.append(
                    f"spread_cap: |linea|={abs(cand.selection_line):.2f} supera "
                    f"max_abs_spread={active_sanity.max_abs_spread:.2f} en {game.game_id}; "
                    "oferta descartada."
                )
            elif gate_mode is MarketGateMode.BLOCKED:
                market_gate_triggered = True
                cap_status = PerGameCapStatus.NOT_APPLICABLE
                breakers = ()
                verdict = SignalVerdict.DESCARTAR
                recommended_stake_pct = 0.0
                effective_stake_pct = 0.0
                game_warnings.append(
                    f"market_gate: Mercado {cand.consensus.market.value} bloqueado "
                    f"para {league_id.value} hasta superar Log-Loss del mercado."
                )
            elif (
                active_sanity.block_duplicate_approved_side_same_day
                and cand.group_key in approved_sides_today
            ):
                cap_status = PerGameCapStatus.DUPLICATE_SIDE_BLOCKED
                breakers = ()
                verdict = SignalVerdict.DESCARTAR
                recommended_stake_pct = 0.0
                effective_stake_pct = 0.0
                game_warnings.append(
                    f"per_game_cap: Ya existe una senal APROBAR hoy para "
                    f"({game.game_id}, {cand.consensus.market.value}, {cand.offer.selection.value}); "
                    "se bloquea doble exposicion entre modos."
                )
            elif remaining_game <= _EXPOSURE_EPS:
                cap_status = PerGameCapStatus.EXHAUSTED
                breakers = (CircuitBreaker.DAILY_EXPOSURE_EXHAUSTED,)
                verdict = SignalVerdict.DESCARTAR
                recommended_stake_pct = 0.0
                effective_stake_pct = 0.0
                game_warnings.append(
                    f"per_game_cap: Exposicion maxima por partido ({cap_game * 100.0:.2f}%) "
                    f"agotada para {game.game_id}; oferta descartada."
                )
            elif approved_count_today >= active_sanity.max_picks_per_game:
                cap_status = PerGameCapStatus.GAME_PICK_LIMIT_REACHED
                breakers = ()
                verdict = SignalVerdict.DESCARTAR
                recommended_stake_pct = 0.0
                effective_stake_pct = 0.0
                game_warnings.append(
                    f"per_game_cap: Se alcanzo el limite de {active_sanity.max_picks_per_game} "
                    f"pick(s) APROBAR hoy para {game.game_id}; oferta descartada."
                )
            else:
                drawdown = paper_repo.get_current_drawdown_fraction(
                    league_id=league_id, as_of_utc=cutoff
                )
                daily_exposure = paper_repo.get_daily_exposure_used_fraction(
                    league_id=league_id, as_of_utc=cutoff
                )
                guards = RiskGuards(
                    min_ev_pct=min_ev_applied,
                    max_sigma_league=league_config.max_sigma_for_market(
                        cand.consensus.market
                    ),
                    critical_data_complete=True,
                    current_drawdown_fraction=drawdown,
                    max_drawdown_fraction=league_config.max_drawdown_fraction,
                    daily_exposure_used_fraction=daily_exposure,
                )
                raw_max_stake = league_config.stake_limits.max_stake_fraction
                effective_max_stake = min(raw_max_stake, remaining_game)
                effective_limits = league_config.stake_limits.model_copy(
                    update={"max_stake_fraction": effective_max_stake}
                )
                decision = stake_decision(
                    StakeInput(
                        probabilities=cand.probs_eff,
                        decimal_odds=cand.offer.decimal_odds,
                        guards=guards,
                        limits=effective_limits,
                    )
                )
                math_passed = (
                    len(decision.breakers) == 0 and decision.stake_fraction > 0.0
                )
                if not math_passed:
                    cap_status = PerGameCapStatus.NOT_APPLICABLE
                elif (
                    effective_max_stake < raw_max_stake - _EXPOSURE_EPS
                    and decision.capped_by_max_stake
                ):
                    cap_status = PerGameCapStatus.CAPPED
                else:
                    cap_status = PerGameCapStatus.WITHIN_CAP

                ev_sanity_triggered = math_passed and (
                    decision.ev.ev_pct > active_sanity.max_sane_ev_pct
                )
                audit_result = _get_or_run_gemini(
                    gemini_client=gemini_client,
                    cache=gemini_cache,
                    league_config=league_config,
                    game=game,
                    as_of_utc=cutoff,
                    news_text=effective_news,
                    image=image,
                    math_passed=math_passed,
                    manual_override=request.manual_override,
                )
                if math_passed and audit_result is None:
                    game_warnings.append(
                        f"Missing news_text/image for {game.game_id}: "
                        "Gemini skipped and verdict set to REVISION_MANUAL"
                    )
                if audit_result is not None:
                    for gw in audit_result.warnings:
                        game_warnings.append(
                            active_redactor.sanitize(
                                f"gemini[{gw.code.value}]: {gw.message}"
                            )[:_MAX_WARNING_LEN]
                        )
                base_verdict = resolve_signal_verdict(
                    math_passed=math_passed,
                    audit_result=audit_result,
                )
                if ev_sanity_triggered:
                    game_warnings.append(
                        f"Discrepancia extrema frente al mercado sharp "
                        f"(EV {decision.ev.ev_pct:.2f}% > {active_sanity.max_sane_ev_pct:.2f}%); "
                        "degradada a REVISION_MANUAL."
                    )
                    verdict = (
                        SignalVerdict.DESCARTAR
                        if base_verdict is SignalVerdict.DESCARTAR
                        else SignalVerdict.REVISION_MANUAL
                    )
                else:
                    verdict = base_verdict
                if gate_mode is MarketGateMode.REVIEW_ONLY and math_passed:
                    market_gate_triggered = True
                    game_warnings.append(
                        "Mercado en modo revision hasta superar Log-Loss del mercado."
                    )
                    verdict = (
                        SignalVerdict.DESCARTAR
                        if verdict is SignalVerdict.DESCARTAR
                        else SignalVerdict.REVISION_MANUAL
                    )
                breakers = decision.breakers
                recommended_stake_pct = decision.stake_pct
                effective_stake_pct = (
                    decision.stake_pct if verdict is SignalVerdict.APROBAR else 0.0
                )

            sanity_audit = SanityGuardAudit(
                blend_space=active_sanity.blend_space,
                blend_weight=cand.blend_weight,
                p_model_raw=cand.q_model_raw,
                p_market_fair=cand.market_fair_prob,
                p_effective=cand.q_eff,
                ev_pct_raw=cand.ev_raw.ev_pct,
                ev_pct_effective=cand.ev_eff.ev_pct,
                ev_sanity_rail_triggered=ev_sanity_triggered,
                max_sane_ev_pct=active_sanity.max_sane_ev_pct,
                per_game_cap_status=cap_status,
                max_game_exposure_pct=cap_game * 100.0,
                game_exposure_before_pct=game_exposure_before_pct,
                dedup_collapsed_count=collapsed_count,
                max_abs_spread=active_sanity.max_abs_spread,
                spread_cap_triggered=spread_cap_triggered,
                market_gate_mode=gate_mode,
                market_gate_triggered=market_gate_triggered,
                max_picks_per_game=active_sanity.max_picks_per_game,
            )
            hp_audit = HighProbFilterAudit(
                mode=AnalysisMode.HIGH_PROB_ALTERNATES,
                min_blended_prob=active_policy.min_blended_prob,
                min_ev_pct_applied=min_ev_applied,
                max_alt_overround=active_policy.max_alt_overround,
                reference_overround=cand.vig_meta.reference_overround,
                reference_margin_pct=cand.vig_meta.reference_margin_pct,
                kept_books_count=cand.vig_meta.kept_books_count,
                discarded_high_vig_books_count=cand.vig_meta.discarded_high_vig_books_count,
                min_market_fair_prob=active_policy.min_market_fair_prob,
            )
            raw_odds_json = _serialize_high_prob_offer_json(
                consensus=cand.consensus,
                selection=cand.offer.selection,
                selection_line=cand.selection_line,
                bookmaker_key=cand.offer.bookmaker_key,
                decimal_odds=cand.offer.decimal_odds,
                market_fair_prob=cand.market_fair_prob,
                bookmaker_last_update_utc=cand.offer.bookmaker_last_update_utc,
                sanity_guard=sanity_audit,
                high_prob_filter=hp_audit,
                redactor=active_redactor,
            )
            record = SignalRecord(
                league_id=league_id,
                game_id=game.game_id,
                odds_event_id=main_event.odds_event_id,
                as_of_utc=cutoff,
                usage_date_utc=usage_date,
                tipoff_utc=game.tipoff_utc,
                market=cand.consensus.market,
                is_alternate=cand.consensus.is_alternate,
                selection=cand.offer.selection,
                line=cand.selection_line,
                bookmaker_key=cand.offer.bookmaker_key,
                decimal_odds=cand.offer.decimal_odds,
                model_version=projection.model_version,
                features_json=features_json,
                raw_odds_json=raw_odds_json,
                fair_odds=cand.ev_eff.fair_odds,
                model_prob=cand.q_eff,
                market_fair_prob=cand.market_fair_prob,
                ev_pct=cand.ev_eff.ev_pct,
                recommended_stake_pct=recommended_stake_pct,
                stake_pct=effective_stake_pct,
                breakers=breakers,
                gemini_json=(
                    audit_result.gemini_json if audit_result is not None else None
                ),
                verdict=verdict,
            )
            saved = paper_repo.insert_signal(league_id, record)
            persisted.append(saved)
            qualifying_persisted += 1
            if verdict is SignalVerdict.APROBAR and effective_stake_pct > 0.0:
                approved_signals_total += 1
                game_exposure_used += effective_stake_pct / 100.0
                approved_sides_today.add(cand.group_key)
                approved_count_today += 1

        warnings.extend(game_warnings)
        game_results.append(
            GameAnalysisResult(
                league_id=league_id,
                game_id=game.game_id,
                as_of_utc=cutoff,
                model_version=projection.model_version,
                critical_data_complete=True,
                signals=tuple(persisted),
                warnings=tuple(game_warnings),
            )
        )

    final_used = cache_store.count_usage(
        provider=ExternalProvider.ODDS_API, usage_date_utc=usage_date
    )
    final_remaining = max(0, daily_limit - final_used)
    daily_exp = paper_repo.get_daily_exposure_used_fraction(
        league_id=league_id, as_of_utc=cutoff
    )
    quota_summary = HighProbQuotaSummary(
        odds_api_used=final_used,
        odds_api_limit=daily_limit,
        odds_api_remaining=final_remaining,
        daily_quota_reserve=active_policy.daily_quota_reserve,
        max_events_per_request=active_policy.max_events_per_request,
        alternate_regions=regions_norm,
        estimated_credits_per_uncached_event=credits_per_event,
        events_requested=len(selected_matched),
        events_served_from_cache=events_served_from_cache,
        events_fetched_live=events_fetched_live,
        estimated_credits_used=events_fetched_live * credits_per_event,
        skipped_due_to_reserve=skipped_due_to_reserve,
        candidates_evaluated=candidates_evaluated,
        discarded_high_vig=discarded_high_vig,
        discarded_no_sharp_consensus=discarded_no_sharp_consensus,
        discarded_low_prob=discarded_low_prob,
        discarded_low_market_prob=discarded_low_market_prob,
        discarded_low_ev=discarded_low_ev,
        qualifying_persisted=qualifying_persisted,
    )
    return HighProbAnalysisResponse(
        league_id=league_id,
        as_of_utc=cutoff,
        mode=AnalysisMode.HIGH_PROB_ALTERNATES,
        games_analyzed=len(game_results),
        total_signals=qualifying_persisted,
        approved_signals=approved_signals_total,
        daily_exposure_used_fraction=daily_exp,
        partial=partial,
        hard_cap_blocked=hard_cap_blocked,
        game_results=tuple(game_results),
        quota_summary=quota_summary,
        warnings=tuple(warnings),
    )


__all__ = [
    "analyze_high_prob_alternates",
    "build_alternate_odds_cache_key",
    "build_league_odds_cache_key",
    "estimate_alt_credits_per_event",
    "filter_alternate_consensus_by_vig",
    "get_high_prob_budget",
    "merge_event_with_alternates",
]
