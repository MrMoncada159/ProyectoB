"""Market sanity rail, Bayesian probability blending, deduplication, and per-game cap (Spec 14)."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
import sqlite3

from scipy.optimize import brentq
from scipy.stats import norm, t as student_t

from backend.adapters.clock import format_utc_iso, parse_utc_iso, utc_now, validate_as_of_utc
from backend.adapters.redaction import SecretRedactor
from backend.adapters.stats_contracts import GameRecord
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.core_math import (
    CircuitBreaker,
    DistributionFamily,
    EVInput,
    EVResult,
    LegProbabilities,
    LineProbabilityInput,
    LineType,
    MarketType,
    OutcomeProbabilities,
    RiskGuards,
    Selection,
    StakeInput,
    expected_value,
    fair_odds,
    line_probabilities,
    stake_decision,
)
from backend.gemini import (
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
    BestSideOffer,
    MarketConsensus,
    NormalizedOddsEvent,
    OddsSnapshotRepository,
    ReferenceSource,
)
from backend.pipeline.contracts import (
    DEFAULT_LEAGUE_SANITY_POLICIES,
    BlendEvaluationReport,
    BlendSpace,
    BlendWeightMetrics,
    LeagueSanityPolicy,
    MarketBlendSummary,
    MarketGateMode,
    PerGameCapStatus,
    SanityGuardAudit,
)
from backend.pipeline.espn_injuries import (
    InjuriesProvider,
    InjuryAwareSignalOrchestrator,
    format_matchup_injury_context,
)
from backend.services.contracts import (
    CALIBRATION_DEFAULT_BINS,
    LOG_LOSS_EPS,
    GameAnalysisResult,
    SettlementOutcome,
    SignalRecord,
)
from backend.services.exceptions import DataLeakageError, LeagueIsolationError
from backend.services.repository import PaperTradingRepository
from backend.services.settlement import (
    selection_line_from_consensus,
    settle_signal_outcome,
)

DEFAULT_BLEND_EVAL_WEIGHTS: tuple[float, ...] = (
    0.0,
    0.10,
    0.15,
    0.20,
    0.25,
    0.35,
    0.50,
    0.75,
    1.0,
)

_EXPOSURE_EPS = 1e-12
_LOGIT_CLIP = 1e-12
_TARGET_PROB_MIN = 1e-9
_TARGET_PROB_MAX = 1.0 - 1e-9
_BRENTQ_TOL = 1e-12
_BRENTQ_MAXITER = 200
_SPREAD_MU_BOUND = 60.0
_TOTAL_MU_MIN = 50.0
_TOTAL_MU_MAX = 350.0
_PAGE_LIMIT = 500
_HP_THRESHOLD = 0.65
_HP_BIN_WIDTH = 0.05
_HP_N_BINS = 7

GroupKey = tuple[MarketType, bool, Selection] | tuple[MarketType, Selection]


@dataclass(frozen=True, slots=True)
class _ScoredOfferCandidate:
    consensus: MarketConsensus
    offer: BestSideOffer
    market_fair_prob: float
    selection_line: float
    group_key: GroupKey
    probs_raw: OutcomeProbabilities
    ev_raw: EVResult
    probs_eff: OutcomeProbabilities
    ev_eff: EVResult
    q_model_raw: float
    q_eff: float
    blend_weight: float


@dataclass(frozen=True, slots=True)
class _EvalRow:
    market: MarketType
    p_model_raw: float
    p_market_fair: float
    decimal_odds: float
    loss_weight: float
    realized_y: float


def _logit(prob: float) -> float:
    clipped = min(1.0 - _LOGIT_CLIP, max(_LOGIT_CLIP, prob))
    return math.log(clipped / (1.0 - clipped))


def _sigmoid(value: float) -> float:
    if value >= 0.0:
        exp_neg = math.exp(-value)
        return 1.0 / (1.0 + exp_neg)
    exp_pos = math.exp(value)
    return exp_pos / (1.0 + exp_pos)


def _combine_probs(
    q_model: float,
    p_market: float,
    weight: float,
    blend_space: BlendSpace,
) -> float:
    if blend_space is BlendSpace.LINEAR:
        blended = weight * q_model + (1.0 - weight) * p_market
    else:
        blended = _sigmoid(weight * _logit(q_model) + (1.0 - weight) * _logit(p_market))
    return min(_TARGET_PROB_MAX, max(_TARGET_PROB_MIN, blended))


def _ppf(prob: float, distribution: DistributionFamily, df: float | None) -> float:
    if distribution is DistributionFamily.NORMAL:
        return float(norm.ppf(prob))
    return float(student_t.ppf(prob, df=df))


def _domain_bounds(market: MarketType) -> tuple[float, float]:
    if market is MarketType.SPREAD:
        return (-_SPREAD_MU_BOUND, _SPREAD_MU_BOUND)
    return (_TOTAL_MU_MIN, _TOTAL_MU_MAX)


def _in_domain(market: MarketType, mu_val: float) -> bool:
    lo, hi = _domain_bounds(market)
    return math.isfinite(mu_val) and lo <= mu_val <= hi


def _build_line_input(probs_raw: OutcomeProbabilities, mu_val: float) -> LineProbabilityInput:
    return LineProbabilityInput(
        market=probs_raw.market,
        selection=probs_raw.selection,
        line=probs_raw.line,
        mu=mu_val,
        sigma=probs_raw.sigma,
        distribution=probs_raw.distribution,
        df=probs_raw.df,
    )


def _safe_conditional_prob(probs_raw: OutcomeProbabilities, mu_val: float) -> float:
    candidate = line_probabilities(_build_line_input(probs_raw, mu_val))
    win_w = candidate.p_win + 0.5 * candidate.p_half_win
    loss_w = candidate.p_loss + 0.5 * candidate.p_half_loss
    denom = win_w + loss_w
    if denom <= 0.0:
        return 0.5
    return win_w / denom


def _half_mu_for_prob(probs_raw: OutcomeProbabilities, q_eff: float) -> float:
    z_q = _ppf(q_eff, probs_raw.distribution, probs_raw.df)
    if probs_raw.market is MarketType.SPREAD:
        threshold = -probs_raw.line
        loc_eff = threshold + probs_raw.sigma * z_q
        return loc_eff if probs_raw.selection is Selection.HOME else -loc_eff
    if probs_raw.selection is Selection.OVER:
        return probs_raw.line + probs_raw.sigma * z_q
    loc_eff = -probs_raw.line + probs_raw.sigma * z_q
    return -loc_eff


def blend_outcome_probabilities(
    *,
    probs_raw: OutcomeProbabilities,
    market_fair_prob: float,
    weight: float,
    blend_space: BlendSpace = BlendSpace.LINEAR,
) -> tuple[OutcomeProbabilities, float, float, float]:
    """Blend model fair probability with de-vigged market probability across all line types."""
    if not math.isfinite(weight) or not (0.0 < weight <= 1.0):
        raise ValueError(f"blend weight must lie in (0.0, 1.0], got {weight!r}")
    if not math.isfinite(market_fair_prob) or not (0.0 < market_fair_prob < 1.0):
        raise ValueError(
            f"market_fair_prob must lie strictly in (0.0, 1.0), got {market_fair_prob!r}"
        )

    q_model = 1.0 / fair_odds(probs_raw)
    if abs(weight - 1.0) <= _EXPOSURE_EPS:
        return probs_raw, q_model, market_fair_prob, q_model

    q_eff = _combine_probs(q_model, market_fair_prob, weight, blend_space)

    if probs_raw.line_type is LineType.HALF:
        mu_eff = _half_mu_for_prob(probs_raw, q_eff)
        if _in_domain(probs_raw.market, mu_eff):
            probs_eff = line_probabilities(_build_line_input(probs_raw, mu_eff))
        else:
            p_loss = 1.0 - q_eff
            probs_eff = OutcomeProbabilities(
                market=probs_raw.market,
                selection=probs_raw.selection,
                line=probs_raw.line,
                line_type=LineType.HALF,
                distribution=probs_raw.distribution,
                mu=probs_raw.mu,
                sigma=probs_raw.sigma,
                df=probs_raw.df,
                p_win=q_eff,
                p_half_win=0.0,
                p_push=0.0,
                p_half_loss=0.0,
                p_loss=p_loss,
                legs=(
                    LegProbabilities(
                        line=probs_raw.line,
                        stake_weight=1.0,
                        p_win=q_eff,
                        p_push=0.0,
                        p_loss=p_loss,
                    ),
                ),
            )
    else:
        dom_lo, dom_hi = _domain_bounds(probs_raw.market)
        f_lo = _safe_conditional_prob(probs_raw, dom_lo) - q_eff
        f_hi = _safe_conditional_prob(probs_raw, dom_hi) - q_eff
        if f_lo == 0.0:
            mu_eff = dom_lo
        elif f_hi == 0.0:
            mu_eff = dom_hi
        elif f_lo * f_hi < 0.0:
            mu_eff = float(
                brentq(
                    lambda mu_val: _safe_conditional_prob(probs_raw, mu_val) - q_eff,
                    dom_lo,
                    dom_hi,
                    xtol=_BRENTQ_TOL,
                    rtol=_BRENTQ_TOL,
                    maxiter=_BRENTQ_MAXITER,
                )
            )
        else:
            mu_eff = dom_lo if abs(f_lo) <= abs(f_hi) else dom_hi
        probs_eff = line_probabilities(_build_line_input(probs_raw, mu_eff))

    return probs_eff, q_model, market_fair_prob, 1.0 / fair_odds(probs_eff)


def _group_key(
    market: MarketType,
    is_alternate: bool,
    selection: Selection,
    dedup_group_by_alternate: bool,
) -> GroupKey:
    if dedup_group_by_alternate:
        return (market, is_alternate, selection)
    return (market, selection)


def _deduplicate_candidates(
    candidates: Sequence[_ScoredOfferCandidate],
) -> tuple[list[tuple[_ScoredOfferCandidate, int]], int]:
    grouped: dict[GroupKey, list[_ScoredOfferCandidate]] = {}
    for cand in candidates:
        grouped.setdefault(cand.group_key, []).append(cand)

    winners: list[tuple[_ScoredOfferCandidate, int]] = []
    total_collapsed = 0
    for key in sorted(grouped, key=lambda item: tuple(str(p) for p in item)):
        group = grouped[key]
        best = min(
            group,
            key=lambda c: (
                -c.ev_eff.ev_pct,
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
            item[0].consensus.market.value,
            item[0].consensus.is_alternate,
            item[0].offer.selection.value,
            item[0].offer.bookmaker_key,
        )
    )
    return winners, total_collapsed


def _serialize_offer_json(
    *,
    consensus: MarketConsensus,
    selection: Selection,
    selection_line: float,
    bookmaker_key: str,
    decimal_odds: float,
    market_fair_prob: float,
    bookmaker_last_update_utc: datetime,
    redactor: SecretRedactor,
    sanity_guard: SanityGuardAudit | None = None,
) -> str:
    payload: dict[str, object] = {
        "bookmaker_key": bookmaker_key,
        "consensus_line": consensus.line,
        "decimal_odds": decimal_odds,
        "is_alternate": consensus.is_alternate,
        "last_update_utc": format_utc_iso(bookmaker_last_update_utc),
        "market": consensus.market.value,
        "market_fair_prob": market_fair_prob,
        "odds_event_id": consensus.odds_event_id,
        "reference_bookmaker_key": consensus.reference_bookmaker_key,
        "reference_source": consensus.reference_source.value,
        "selection": selection.value,
        "selection_line": selection_line,
    }
    if sanity_guard is not None:
        payload["sanity_guard"] = sanity_guard.model_dump(mode="json")
    return redactor.sanitize(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    )


def _merge_warnings(
    existing: tuple[str, ...],
    extra: Sequence[str],
) -> tuple[str, ...]:
    merged = list(existing)
    for item in extra:
        if item and item not in merged:
            merged.append(item)
    return tuple(merged)


class GuardedSignalOrchestrator(InjuryAwareSignalOrchestrator):
    """Injury-aware orchestrator enforcing blending, dedup, per-game cap, and EV sanity rail."""

    def __init__(
        self,
        *,
        stats_repo: StatsHistoryRepository,
        odds_repo: OddsSnapshotRepository,
        paper_repo: PaperTradingRepository,
        gemini_client: GeminiContextClient,
        injuries_provider: InjuriesProvider | None = None,
        sanity_policies: Mapping[LeagueId, LeagueSanityPolicy] | None = None,
        redactor: SecretRedactor | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        super().__init__(
            stats_repo=stats_repo,
            odds_repo=odds_repo,
            paper_repo=paper_repo,
            gemini_client=gemini_client,
            injuries_provider=injuries_provider,
            redactor=redactor,
            clock_fn=clock_fn,
        )
        self._sanity_policies = (
            DEFAULT_LEAGUE_SANITY_POLICIES if sanity_policies is None else sanity_policies
        )

    def _policy_for(self, league_id: LeagueId) -> LeagueSanityPolicy:
        policy = self._sanity_policies.get(league_id)
        if policy is None:
            return DEFAULT_LEAGUE_SANITY_POLICIES[league_id]
        if policy.league_id is not league_id:
            raise LeagueIsolationError(
                f"Sanity policy league {policy.league_id.value!r} does not match {league_id.value!r}"
            )
        return policy

    def _query_game_approved_exposure_today(
        self,
        *,
        league_id: LeagueId,
        game_id: str,
        usage_date_utc: str,
        cutoff: datetime,
        dedup_group_by_alternate: bool,
    ) -> tuple[float, set[GroupKey], int]:
        used_pct = 0.0
        approved_keys: set[GroupKey] = set()
        approved_count = 0
        offset = 0
        while True:
            page = self._paper_repo.list_signals(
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
                    approved_keys.add(
                        _group_key(
                            sig.market,
                            sig.is_alternate,
                            sig.selection,
                            dedup_group_by_alternate,
                        )
                    )
            if len(page) < _PAGE_LIMIT:
                break
            offset += _PAGE_LIMIT
        return used_pct / 100.0, approved_keys, approved_count

    def analyze_game(
        self,
        *,
        league_config: LeagueConfig,
        game: GameRecord,
        odds_event: NormalizedOddsEvent,
        fitted_model: FittedProjectionModel,
        as_of_utc: datetime,
        include_alternates: bool = False,
        news_text: str | None = None,
        image: ImageAttachment | None = None,
        manual_override: bool = False,
    ) -> GameAnalysisResult:
        """Run causal pipeline with blending, deterministic dedup, per-game cap, and EV rail."""
        cutoff = validate_as_of_utc(as_of_utc)
        league_id = league_config.league_id
        if (
            game.league_id is not league_id
            or odds_event.league_id is not league_id
            or fitted_model.league_id is not league_id
        ):
            raise LeagueIsolationError(
                f"League mismatch in analyze_game: config={league_id.value}, "
                f"game={game.league_id.value}, odds={odds_event.league_id.value}, "
                f"model={fitted_model.league_id.value}"
            )
        if fitted_model.fit_as_of_utc > cutoff:
            raise DataLeakageError(
                f"Model {fitted_model.model_version} fit_as_of_utc "
                f"{format_utc_iso(fitted_model.fit_as_of_utc)} > as_of_utc "
                f"{format_utc_iso(cutoff)}"
            )
        if cutoff > game.tipoff_utc:
            raise DataLeakageError(
                f"Cannot analyze game {game.game_id} after tipoff: "
                f"{format_utc_iso(cutoff)} > {format_utc_iso(game.tipoff_utc)}"
            )

        policy = self._policy_for(league_id)
        in_slate = self._active_slate_snapshot is not None
        snapshot = (
            self._active_slate_snapshot
            if self._active_slate_snapshot is not None
            else self.get_league_injuries(league_id, cutoff)
        )
        effective_news = format_matchup_injury_context(
            home_team_id=game.home_team_id,
            home_team_name=game.home_team_name,
            away_team_id=game.away_team_id,
            away_team_name=game.away_team_name,
            snapshot=snapshot,
            user_news_text=news_text,
        )

        feature_builder = FeatureBuilder.from_hyperparams(
            repository=self._stats_repo,
            league_config=league_config,
            hyperparams=fitted_model.hyperparams,
        )
        features = feature_builder.build_matchup_features(
            target=TargetGame.from_game_record(game),
            as_of_utc=cutoff,
        )
        projection = project(
            model=fitted_model,
            features=features,
            league_config=league_config,
        )
        features_json = features.features_json()
        usage_date = cutoff.strftime("%Y-%m-%d")

        ordered_markets = sorted(
            odds_event.markets,
            key=lambda m: (m.market.value, m.is_alternate, m.line),
        )
        warnings: list[str] = []
        eligible_markets: list[MarketConsensus] = []
        for consensus in ordered_markets:
            if consensus.is_alternate:
                if not include_alternates:
                    continue
                if (
                    league_config.alt_line_min_prob is None
                    or league_config.alt_line_min_ev_pct is None
                ):
                    warnings.append(
                        f"Skipped alternate {consensus.market.value} line {consensus.line}: "
                        f"league {league_id.value} has no alt_line filter configured"
                    )
                    continue
            eligible_markets.append(consensus)

        persisted: list[SignalRecord] = []
        if not projection.critical_data_complete:
            incomplete_groups: dict[
                GroupKey, tuple[MarketConsensus, BestSideOffer, float, float]
            ] = {}
            for consensus in eligible_markets:
                offers = (
                    (consensus.best_side_a, consensus.reference_fair_prob_a),
                    (consensus.best_side_b, consensus.reference_fair_prob_b),
                )
                for offer, market_fair_prob in offers:
                    sel_line = selection_line_from_consensus(
                        consensus.market, offer.selection, consensus.line
                    )
                    key = _group_key(
                        consensus.market,
                        consensus.is_alternate,
                        offer.selection,
                        policy.dedup_group_by_alternate,
                    )
                    rank = (
                        0
                        if consensus.reference_source is ReferenceSource.SHARP_BOOKMAKER
                        else 1,
                        abs(sel_line),
                        -offer.decimal_odds,
                        offer.bookmaker_key,
                    )
                    prev = incomplete_groups.get(key)
                    if prev is None:
                        incomplete_groups[key] = (
                            consensus,
                            offer,
                            market_fair_prob,
                            sel_line,
                        )
                    else:
                        prev_c, prev_o, _prev_p, prev_l = prev
                        prev_rank = (
                            0
                            if prev_c.reference_source is ReferenceSource.SHARP_BOOKMAKER
                            else 1,
                            abs(prev_l),
                            -prev_o.decimal_odds,
                            prev_o.bookmaker_key,
                        )
                        if rank < prev_rank:
                            incomplete_groups[key] = (
                                consensus,
                                offer,
                                market_fair_prob,
                                sel_line,
                            )

            for key in sorted(incomplete_groups, key=lambda item: tuple(str(p) for p in item)):
                consensus, offer, market_fair_prob, sel_line = incomplete_groups[key]
                raw_odds_json = _serialize_offer_json(
                    consensus=consensus,
                    selection=offer.selection,
                    selection_line=sel_line,
                    bookmaker_key=offer.bookmaker_key,
                    decimal_odds=offer.decimal_odds,
                    market_fair_prob=market_fair_prob,
                    bookmaker_last_update_utc=offer.bookmaker_last_update_utc,
                    redactor=self._redactor,
                )
                incomplete_rec = SignalRecord(
                    league_id=league_id,
                    game_id=game.game_id,
                    odds_event_id=odds_event.odds_event_id,
                    as_of_utc=cutoff,
                    usage_date_utc=usage_date,
                    tipoff_utc=game.tipoff_utc,
                    market=consensus.market,
                    is_alternate=consensus.is_alternate,
                    selection=offer.selection,
                    line=sel_line,
                    bookmaker_key=offer.bookmaker_key,
                    decimal_odds=offer.decimal_odds,
                    model_version=projection.model_version,
                    features_json=features_json,
                    raw_odds_json=raw_odds_json,
                    fair_odds=None,
                    model_prob=None,
                    market_fair_prob=market_fair_prob,
                    ev_pct=0.0,
                    recommended_stake_pct=0.0,
                    stake_pct=0.0,
                    breakers=(CircuitBreaker.MISSING_CRITICAL_DATA,),
                    gemini_json=None,
                    verdict=SignalVerdict.DESCARTAR,
                )
                persisted.append(
                    self._paper_repo.insert_signal(league_id, incomplete_rec)
                )

            final_warnings = (
                _merge_warnings(tuple(warnings), snapshot.warnings)
                if not in_slate and snapshot.warnings
                else tuple(warnings)
            )
            return GameAnalysisResult(
                league_id=league_id,
                game_id=game.game_id,
                as_of_utc=cutoff,
                model_version=projection.model_version,
                critical_data_complete=False,
                signals=tuple(persisted),
                warnings=final_warnings,
            )

        # Phase 1: Score and blend all eligible offers in memory
        candidates: list[_ScoredOfferCandidate] = []
        for consensus in eligible_markets:
            weight = policy.blend_weight_for_market(consensus.market)
            offers = (
                (consensus.best_side_a, consensus.reference_fair_prob_a),
                (consensus.best_side_b, consensus.reference_fair_prob_b),
            )
            for offer, market_fair_prob in offers:
                sel_line = selection_line_from_consensus(
                    consensus.market, offer.selection, consensus.line
                )
                probs_raw = line_probabilities(
                    projection.to_line_probability_input(
                        market=consensus.market,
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
                    blend_space=policy.blend_space,
                )
                ev_eff = expected_value(
                    EVInput(probabilities=probs_eff, decimal_odds=offer.decimal_odds)
                )
                if consensus.is_alternate:
                    alt_min_prob = league_config.alt_line_min_prob
                    alt_min_ev = league_config.alt_line_min_ev_pct
                    p_effective_alt = probs_eff.p_win + 0.5 * probs_eff.p_half_win
                    if (
                        alt_min_prob is None
                        or alt_min_ev is None
                        or p_effective_alt < alt_min_prob
                        or ev_eff.ev_pct < alt_min_ev
                    ):
                        continue
                candidates.append(
                    _ScoredOfferCandidate(
                        consensus=consensus,
                        offer=offer,
                        market_fair_prob=market_fair_prob,
                        selection_line=sel_line,
                        group_key=_group_key(
                            consensus.market,
                            consensus.is_alternate,
                            offer.selection,
                            policy.dedup_group_by_alternate,
                        ),
                        probs_raw=probs_raw,
                        ev_raw=ev_raw,
                        probs_eff=probs_eff,
                        ev_eff=ev_eff,
                        q_model_raw=q_model_raw,
                        q_eff=q_eff,
                        blend_weight=weight,
                    )
                )

        # Phase 2: Deterministic deduplication keeping best line per group key
        ranked, total_collapsed = _deduplicate_candidates(candidates)
        if total_collapsed > 0:
            warnings.append(
                f"dedup: collapsed {total_collapsed} duplicate lines into {len(ranked)} best offers for {game.game_id}"
            )

        # Phase 3: Ranking, per-game cap, anti-duplicate side guard, EV sanity rail, persist
        game_exposure_used, approved_keys_today, approved_count_today = (
            self._query_game_approved_exposure_today(
                league_id=league_id,
                game_id=game.game_id,
                usage_date_utc=usage_date,
                cutoff=cutoff,
                dedup_group_by_alternate=policy.dedup_group_by_alternate,
            )
        )
        cap_game = min(
            policy.max_game_exposure_fraction,
            league_config.stake_limits.max_stake_fraction,
        )
        gemini_cache: dict[str, GeminiAuditResult] = {}

        for cand, collapsed_count in ranked:
            game_exposure_before_pct = min(6.0, max(0.0, game_exposure_used * 100.0))
            remaining_game = max(0.0, cap_game - game_exposure_used)
            audit_result: GeminiAuditResult | None = None
            ev_sanity_triggered = False
            gate_mode = policy.market_gate_mode_for(cand.consensus.market)
            spread_cap_triggered = (
                cand.consensus.market is MarketType.SPREAD
                and policy.max_abs_spread is not None
                and abs(cand.selection_line) > policy.max_abs_spread
            )
            market_gate_triggered = False

            if spread_cap_triggered:
                cap_status = PerGameCapStatus.SPREAD_CAP_EXCEEDED
                breakers: tuple[CircuitBreaker, ...] = ()
                verdict = SignalVerdict.DESCARTAR
                recommended_stake_pct = 0.0
                effective_stake_pct = 0.0
                warnings.append(
                    f"spread_cap: |linea|={abs(cand.selection_line):.2f} supera "
                    f"max_abs_spread={policy.max_abs_spread:.2f} en {game.game_id}; "
                    "oferta descartada."
                )
            elif gate_mode is MarketGateMode.BLOCKED:
                market_gate_triggered = True
                cap_status = PerGameCapStatus.NOT_APPLICABLE
                breakers = ()
                verdict = SignalVerdict.DESCARTAR
                recommended_stake_pct = 0.0
                effective_stake_pct = 0.0
                warnings.append(
                    f"market_gate: Mercado {cand.consensus.market.value} bloqueado "
                    f"para {league_id.value} hasta superar Log-Loss del mercado."
                )
            elif (
                policy.block_duplicate_approved_side_same_day
                and cand.group_key in approved_keys_today
            ):
                cap_status = PerGameCapStatus.DUPLICATE_SIDE_BLOCKED
                breakers = ()
                verdict = SignalVerdict.DESCARTAR
                recommended_stake_pct = 0.0
                effective_stake_pct = 0.0
                warnings.append(
                    f"per_game_cap: Ya existe una senal APROBAR hoy para "
                    f"({game.game_id}, {cand.consensus.market.value}, {cand.offer.selection.value}); "
                    "se bloquea doble exposicion."
                )
            elif remaining_game <= _EXPOSURE_EPS:
                cap_status = PerGameCapStatus.EXHAUSTED
                breakers = (CircuitBreaker.DAILY_EXPOSURE_EXHAUSTED,)
                verdict = SignalVerdict.DESCARTAR
                recommended_stake_pct = 0.0
                effective_stake_pct = 0.0
                warnings.append(
                    f"per_game_cap: Exposicion maxima por partido ({cap_game * 100.0:.2f}%) "
                    f"agotada para {game.game_id}; oferta descartada."
                )
            elif approved_count_today >= policy.max_picks_per_game:
                cap_status = PerGameCapStatus.GAME_PICK_LIMIT_REACHED
                breakers = ()
                verdict = SignalVerdict.DESCARTAR
                recommended_stake_pct = 0.0
                effective_stake_pct = 0.0
                warnings.append(
                    f"per_game_cap: Se alcanzo el limite de {policy.max_picks_per_game} "
                    f"pick(s) APROBAR hoy para {game.game_id}; oferta descartada."
                )
            else:
                drawdown = self._paper_repo.get_current_drawdown_fraction(
                    league_id=league_id, as_of_utc=cutoff
                )
                daily_exposure = self._paper_repo.get_daily_exposure_used_fraction(
                    league_id=league_id, as_of_utc=cutoff
                )
                guards = RiskGuards(
                    min_ev_pct=league_config.min_ev_pct,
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
                    decision.ev.ev_pct > policy.max_sane_ev_pct
                )
                audit_result = self._get_or_run_gemini(
                    cache=gemini_cache,
                    league_config=league_config,
                    game=game,
                    as_of_utc=cutoff,
                    news_text=effective_news,
                    image=image,
                    math_passed=math_passed,
                    manual_override=manual_override,
                )
                if math_passed and audit_result is None:
                    warnings.append(
                        f"Missing news_text/image for {game.game_id}: "
                        "Gemini skipped and verdict set to REVISION_MANUAL"
                    )
                if audit_result is not None:
                    for w in audit_result.warnings:
                        warnings.append(
                            self._redactor.sanitize(
                                f"gemini[{w.code.value}]: {w.message}"
                            )
                        )
                base_verdict = resolve_signal_verdict(
                    math_passed=math_passed,
                    audit_result=audit_result,
                )
                if ev_sanity_triggered:
                    warnings.append(
                        f"Discrepancia extrema frente al mercado sharp "
                        f"(EV {decision.ev.ev_pct:.2f}% > {policy.max_sane_ev_pct:.2f}%); "
                        "posible informacion de plantel/bajas no reflejada en el modelo — "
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
                    warnings.append(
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

            audit_meta = SanityGuardAudit(
                blend_space=policy.blend_space,
                blend_weight=cand.blend_weight,
                p_model_raw=cand.q_model_raw,
                p_market_fair=cand.market_fair_prob,
                p_effective=cand.q_eff,
                ev_pct_raw=cand.ev_raw.ev_pct,
                ev_pct_effective=cand.ev_eff.ev_pct,
                ev_sanity_rail_triggered=ev_sanity_triggered,
                max_sane_ev_pct=policy.max_sane_ev_pct,
                per_game_cap_status=cap_status,
                max_game_exposure_pct=cap_game * 100.0,
                game_exposure_before_pct=game_exposure_before_pct,
                dedup_collapsed_count=collapsed_count,
                max_abs_spread=policy.max_abs_spread,
                spread_cap_triggered=spread_cap_triggered,
                market_gate_mode=gate_mode,
                market_gate_triggered=market_gate_triggered,
                max_picks_per_game=policy.max_picks_per_game,
            )
            raw_odds_json = _serialize_offer_json(
                consensus=cand.consensus,
                selection=cand.offer.selection,
                selection_line=cand.selection_line,
                bookmaker_key=cand.offer.bookmaker_key,
                decimal_odds=cand.offer.decimal_odds,
                market_fair_prob=cand.market_fair_prob,
                bookmaker_last_update_utc=cand.offer.bookmaker_last_update_utc,
                redactor=self._redactor,
                sanity_guard=audit_meta,
            )
            record = SignalRecord(
                league_id=league_id,
                game_id=game.game_id,
                odds_event_id=odds_event.odds_event_id,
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
            saved = self._paper_repo.insert_signal(league_id, record)
            persisted.append(saved)
            if verdict is SignalVerdict.APROBAR and effective_stake_pct > 0.0:
                game_exposure_used += effective_stake_pct / 100.0
                approved_keys_today.add(cand.group_key)
                approved_count_today += 1

        final_warnings = (
            _merge_warnings(tuple(warnings), snapshot.warnings)
            if not in_slate and snapshot.warnings
            else tuple(warnings)
        )
        return GameAnalysisResult(
            league_id=league_id,
            game_id=game.game_id,
            as_of_utc=cutoff,
            model_version=projection.model_version,
            critical_data_complete=True,
            signals=tuple(persisted),
            warnings=final_warnings,
        )


def _extract_raw_model_prob(raw_odds_json: str, fallback_prob: float) -> float:
    try:
        parsed: object = json.loads(raw_odds_json)
    except json.JSONDecodeError:
        return fallback_prob
    if not isinstance(parsed, dict):
        return fallback_prob
    guard = parsed.get("sanity_guard")
    if not isinstance(guard, dict):
        return fallback_prob
    raw_p = guard.get("p_model_raw")
    if (
        isinstance(raw_p, (int, float))
        and not isinstance(raw_p, bool)
        and math.isfinite(float(raw_p))
        and 0.0 < float(raw_p) < 1.0
    ):
        return float(raw_p)
    return fallback_prob


def _outcome_weight_and_y(outcome: SettlementOutcome) -> tuple[float, float]:
    if outcome is SettlementOutcome.WIN:
        return 1.0, 1.0
    if outcome is SettlementOutcome.HALF_WIN:
        return 0.5, 1.0
    if outcome is SettlementOutcome.PUSH:
        return 0.0, 0.0
    if outcome is SettlementOutcome.HALF_LOSS:
        return 0.5, 0.0
    return 1.0, 0.0


def _binary_log_loss(prob: float, realized_y: float) -> float:
    p = min(1.0 - LOG_LOSS_EPS, max(LOG_LOSS_EPS, prob))
    return -(realized_y * math.log(p) + (1.0 - realized_y) * math.log(1.0 - p))


def _evaluate_market_grid(
    *,
    market: MarketType,
    rows: Sequence[_EvalRow],
    weights: Sequence[float],
    min_ev_pct: float,
    max_sane_ev_pct: float,
) -> MarketBlendSummary:
    if not rows:
        return MarketBlendSummary(
            market=market,
            n_unique_lines=0,
            market_only_log_loss=None,
            model_only_log_loss=None,
            best_linear_weight=None,
            best_log_odds_weight=None,
            grid=(),
        )

    grid: list[BlendWeightMetrics] = []
    market_ll: float | None = None
    model_ll: float | None = None
    best_lin: tuple[float, float] | None = None
    best_log: tuple[float, float] | None = None

    for blend_space in (BlendSpace.LINEAR, BlendSpace.LOG_ODDS):
        for w in weights:
            ll_sum = 0.0
            weight_sum = 0.0
            bin_weights = [0.0] * CALIBRATION_DEFAULT_BINS
            bin_preds = [0.0] * CALIBRATION_DEFAULT_BINS
            bin_ys = [0.0] * CALIBRATION_DEFAULT_BINS
            hp_count = 0
            hp_weight_sum = 0.0
            hp_brier_sum = 0.0
            hp_bin_weights = [0.0] * _HP_N_BINS
            hp_bin_preds = [0.0] * _HP_N_BINS
            hp_bin_ys = [0.0] * _HP_N_BINS
            max_ev: float | None = None
            cnt_gte_min = 0
            cnt_gt_sane = 0
            for item in rows:
                p_blend = _combine_probs(
                    item.p_model_raw, item.p_market_fair, w, blend_space
                )
                if item.loss_weight > 0.0:
                    ll_sum += item.loss_weight * _binary_log_loss(
                        p_blend, item.realized_y
                    )
                    weight_sum += item.loss_weight
                    idx = min(
                        CALIBRATION_DEFAULT_BINS - 1,
                        int(p_blend * CALIBRATION_DEFAULT_BINS),
                    )
                    bin_weights[idx] += item.loss_weight
                    bin_preds[idx] += item.loss_weight * p_blend
                    bin_ys[idx] += item.loss_weight * item.realized_y
                    if p_blend >= _HP_THRESHOLD:
                        hp_count += 1
                        hp_weight_sum += item.loss_weight
                        hp_brier_sum += item.loss_weight * (
                            (p_blend - item.realized_y) ** 2
                        )
                        hp_idx = min(
                            _HP_N_BINS - 1,
                            max(0, int((p_blend - _HP_THRESHOLD) / _HP_BIN_WIDTH)),
                        )
                        hp_bin_weights[hp_idx] += item.loss_weight
                        hp_bin_preds[hp_idx] += item.loss_weight * p_blend
                        hp_bin_ys[hp_idx] += item.loss_weight * item.realized_y
                ev_pct = (p_blend * item.decimal_odds - 1.0) * 100.0
                if max_ev is None or ev_pct > max_ev:
                    max_ev = ev_pct
                if ev_pct >= min_ev_pct:
                    cnt_gte_min += 1
                if ev_pct > max_sane_ev_pct:
                    cnt_gt_sane += 1

            mean_ll = (ll_sum / weight_sum) if weight_sum > 0.0 else None
            if weight_sum > 0.0:
                ece_acc = 0.0
                for bw, bp, by in zip(bin_weights, bin_preds, bin_ys, strict=True):
                    if bw > 0.0:
                        ece_acc += (bw / weight_sum) * abs((bp / bw) - (by / bw))
                ece_val: float | None = ece_acc
            else:
                ece_val = None

            if hp_count > 0 and hp_weight_sum > 0.0:
                hp_brier: float | None = hp_brier_sum / hp_weight_sum
                hp_ece_acc = 0.0
                for bw, bp, by in zip(
                    hp_bin_weights, hp_bin_preds, hp_bin_ys, strict=True
                ):
                    if bw > 0.0:
                        hp_ece_acc += (bw / hp_weight_sum) * abs((bp / bw) - (by / bw))
                hp_ece: float | None = hp_ece_acc
            else:
                hp_brier = None
                hp_ece = None

            if blend_space is BlendSpace.LINEAR:
                if abs(w - 0.0) <= _EXPOSURE_EPS:
                    market_ll = mean_ll
                elif abs(w - 1.0) <= _EXPOSURE_EPS:
                    model_ll = mean_ll

            grid.append(
                BlendWeightMetrics(
                    blend_space=blend_space,
                    weight=w,
                    n_signals=len(rows),
                    log_loss_weight_sum=weight_sum,
                    log_loss=mean_ll,
                    ece=ece_val,
                    max_ev_pct=max_ev,
                    count_ev_gte_min=cnt_gte_min,
                    count_ev_gt_max_sane=cnt_gt_sane,
                    high_prob_threshold=_HP_THRESHOLD,
                    high_prob_count=hp_count,
                    high_prob_ece=hp_ece,
                    high_prob_brier=hp_brier,
                )
            )

            if mean_ll is not None and w > 0.0:
                if blend_space is BlendSpace.LINEAR:
                    if best_lin is None or mean_ll < best_lin[0]:
                        best_lin = (mean_ll, w)
                elif best_log is None or mean_ll < best_log[0]:
                    best_log = (mean_ll, w)

    best_lin_w = (
        best_lin[1]
        if best_lin is not None
        and (market_ll is None or best_lin[0] < market_ll)
        else None
    )
    best_log_w = (
        best_log[1]
        if best_log is not None
        and (market_ll is None or best_log[0] < market_ll)
        else None
    )
    return MarketBlendSummary(
        market=market,
        n_unique_lines=len(rows),
        market_only_log_loss=market_ll,
        model_only_log_loss=model_ll,
        best_linear_weight=best_lin_w,
        best_log_odds_weight=best_log_w,
        grid=tuple(grid),
    )


def evaluate_market_blend(
    *,
    db_path: Path,
    league_config: LeagueConfig,
    as_of_utc: datetime,
    max_sane_ev_pct: float | None = None,
    weights: Sequence[float] = DEFAULT_BLEND_EVAL_WEIGHTS,
) -> BlendEvaluationReport:
    """Strictly read-only offline evaluation of blending weights over FINAL games."""
    cutoff = validate_as_of_utc(as_of_utc)
    league_id = league_config.league_id
    sane_cap = (
        DEFAULT_LEAGUE_SANITY_POLICIES[league_id].max_sane_ev_pct
        if max_sane_ev_pct is None
        else max_sane_ev_pct
    )
    if not math.isfinite(sane_cap) or not (0.0 < sane_cap <= 100.0):
        raise ValueError(
            f"max_sane_ev_pct must lie in (0.0, 100.0], got {sane_cap!r}"
        )
    for w in weights:
        if not math.isfinite(w) or not (0.0 <= w <= 1.0):
            raise ValueError(f"Each blend weight must lie in [0.0, 1.0], got {w!r}")

    if not db_path.is_file():
        empty_s = _evaluate_market_grid(
            market=MarketType.SPREAD,
            rows=(),
            weights=weights,
            min_ev_pct=league_config.min_ev_pct,
            max_sane_ev_pct=sane_cap,
        )
        empty_t = _evaluate_market_grid(
            market=MarketType.TOTAL,
            rows=(),
            weights=weights,
            min_ev_pct=league_config.min_ev_pct,
            max_sane_ev_pct=sane_cap,
        )
        return BlendEvaluationReport(
            league_id=league_id,
            as_of_utc=cutoff,
            min_ev_pct=league_config.min_ev_pct,
            max_sane_ev_pct=sane_cap,
            n_total_signals_scanned=0,
            n_unique_final_lines=0,
            spread=empty_s,
            total=empty_t,
            warnings=(f"SQLite database not found: {db_path}",),
        )

    cutoff_iso = format_utc_iso(cutoff)
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            str(r["name"])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if "paper_trading_signals" not in tables or "games" not in tables:
            empty_s = _evaluate_market_grid(
                market=MarketType.SPREAD,
                rows=(),
                weights=weights,
                min_ev_pct=league_config.min_ev_pct,
                max_sane_ev_pct=sane_cap,
            )
            empty_t = _evaluate_market_grid(
                market=MarketType.TOTAL,
                rows=(),
                weights=weights,
                min_ev_pct=league_config.min_ev_pct,
                max_sane_ev_pct=sane_cap,
            )
            return BlendEvaluationReport(
                league_id=league_id,
                as_of_utc=cutoff,
                min_ev_pct=league_config.min_ev_pct,
                max_sane_ev_pct=sane_cap,
                n_total_signals_scanned=0,
                n_unique_final_lines=0,
                spread=empty_s,
                total=empty_t,
                warnings=("Required tables paper_trading_signals/games not present",),
            )

        game_rows = conn.execute(
            """
            SELECT game_id, tipoff_utc, home_score, away_score
            FROM games
            WHERE league_id = ?
              AND status = 'final'
              AND home_score IS NOT NULL
              AND away_score IS NOT NULL
              AND home_score != away_score
              AND tipoff_utc < ?
            """,
            (league_id.value, cutoff_iso),
        ).fetchall()
        final_games: dict[str, tuple[datetime, int, int]] = {
            str(r["game_id"]): (
                parse_utc_iso(str(r["tipoff_utc"])),
                int(r["home_score"]),
                int(r["away_score"]),
            )
            for r in game_rows
        }

        sig_rows = conn.execute(
            """
            SELECT
                signal_id, game_id, as_of_utc, market, selection, line,
                decimal_odds, model_prob, market_fair_prob, raw_odds_json
            FROM paper_trading_signals
            WHERE league_id = ?
              AND as_of_utc <= ?
              AND model_prob IS NOT NULL
            ORDER BY signal_id ASC
            """,
            (league_id.value, cutoff_iso),
        ).fetchall()
    finally:
        conn.close()

    seen: set[tuple[str, str, str, float]] = set()
    spread_rows: list[_EvalRow] = []
    total_rows: list[_EvalRow] = []
    for row in sig_rows:
        gid = str(row["game_id"])
        game_info = final_games.get(gid)
        if game_info is None:
            continue
        tipoff_dt, home_score, away_score = game_info
        sig_as_of = parse_utc_iso(str(row["as_of_utc"]))
        if sig_as_of > tipoff_dt:
            continue
        market_str = str(row["market"])
        sel_str = str(row["selection"])
        line_val = float(row["line"])
        line_val = 0.0 if line_val == 0.0 else line_val
        dedup_key = (gid, market_str, sel_str, line_val)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        market = MarketType(market_str)
        selection = Selection(sel_str)
        decimal_odds = float(row["decimal_odds"])
        fallback_prob = float(row["model_prob"])
        p_model_raw = _extract_raw_model_prob(str(row["raw_odds_json"]), fallback_prob)
        p_market_fair = float(row["market_fair_prob"])
        calc = settle_signal_outcome(
            market=market,
            selection=selection,
            line=line_val,
            decimal_odds=decimal_odds,
            stake_pct=1.0,
            home_score=home_score,
            away_score=away_score,
        )
        loss_w, realized_y = _outcome_weight_and_y(calc.outcome)
        ev_row = _EvalRow(
            market=market,
            p_model_raw=p_model_raw,
            p_market_fair=p_market_fair,
            decimal_odds=decimal_odds,
            loss_weight=loss_w,
            realized_y=realized_y,
        )
        if market is MarketType.SPREAD:
            spread_rows.append(ev_row)
        else:
            total_rows.append(ev_row)

    spread_summary = _evaluate_market_grid(
        market=MarketType.SPREAD,
        rows=spread_rows,
        weights=weights,
        min_ev_pct=league_config.min_ev_pct,
        max_sane_ev_pct=sane_cap,
    )
    total_summary = _evaluate_market_grid(
        market=MarketType.TOTAL,
        rows=total_rows,
        weights=weights,
        min_ev_pct=league_config.min_ev_pct,
        max_sane_ev_pct=sane_cap,
    )
    return BlendEvaluationReport(
        league_id=league_id,
        as_of_utc=cutoff,
        min_ev_pct=league_config.min_ev_pct,
        max_sane_ev_pct=sane_cap,
        n_total_signals_scanned=len(sig_rows),
        n_unique_final_lines=len(spread_rows) + len(total_rows),
        spread=spread_summary,
        total=total_summary,
    )


__all__ = [
    "DEFAULT_BLEND_EVAL_WEIGHTS",
    "GuardedSignalOrchestrator",
    "blend_outcome_probabilities",
    "evaluate_market_blend",
]
