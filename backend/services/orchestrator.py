"""Causal multi-league signal orchestrator integrating Specs 01 through 05."""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
import json

from backend.adapters.clock import format_utc_iso, utc_now, validate_as_of_utc
from backend.adapters.redaction import SecretRedactor
from backend.adapters.stats_contracts import GameRecord
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.core_math import (
    CircuitBreaker,
    EVInput,
    RiskGuards,
    Selection,
    StakeInput,
    expected_value,
    line_probabilities,
    stake_decision,
)
from backend.gemini import (
    GeminiAuditRequest,
    GeminiAuditResult,
    GeminiContextClient,
    ImageAttachment,
    SignalVerdict,
    resolve_signal_verdict,
)
from backend.leagues import LeagueConfig
from backend.modeling import (
    FeatureBuilder,
    FittedProjectionModel,
    TargetGame,
    project,
)
from backend.odds import (
    MarketConsensus,
    NormalizedOddsEvent,
    OddsSnapshotRepository,
    match_odds_events_to_games,
)
from backend.services.contracts import (
    GameAnalysisResult,
    ManualGeminiAuditRecord,
    SignalRecord,
    SlateAnalysisResult,
)
from backend.services.exceptions import DataLeakageError, LeagueIsolationError
from backend.services.repository import PaperTradingRepository
from backend.services.settlement import selection_line_from_consensus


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
) -> str:
    payload = {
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
    return redactor.sanitize(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    )


class SignalOrchestrator:
    """End-to-end causal orchestrator persisting immutable paper trading snapshots."""

    def __init__(
        self,
        *,
        stats_repo: StatsHistoryRepository,
        odds_repo: OddsSnapshotRepository,
        paper_repo: PaperTradingRepository,
        gemini_client: GeminiContextClient,
        redactor: SecretRedactor | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        self._stats_repo = stats_repo
        self._odds_repo = odds_repo
        self._paper_repo = paper_repo
        self._gemini_client = gemini_client
        self._redactor = SecretRedactor() if redactor is None else redactor
        self._clock_fn = clock_fn

    def _get_or_run_gemini(
        self,
        *,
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
        result = self._gemini_client.audit_context(
            league_config=league_config,
            request=req,
        )
        cache[game.game_id] = result
        return result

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
        """Run full causal pipeline for one matchup and persist immutable signals."""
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

        feature_builder = FeatureBuilder(
            repository=self._stats_repo,
            league_config=league_config,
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
        persisted: list[SignalRecord] = []
        gemini_cache: dict[str, GeminiAuditResult] = {}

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

            offers = (
                (consensus.best_side_a, consensus.reference_fair_prob_a),
                (consensus.best_side_b, consensus.reference_fair_prob_b),
            )
            for offer, market_fair_prob in offers:
                sel_line = selection_line_from_consensus(
                    consensus.market, offer.selection, consensus.line
                )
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

                if not projection.critical_data_complete:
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
                    saved = self._paper_repo.insert_signal(league_id, incomplete_rec)
                    persisted.append(saved)
                    continue

                probs = line_probabilities(
                    projection.to_line_probability_input(
                        market=consensus.market,
                        selection=offer.selection,
                        line=sel_line,
                    )
                )
                ev_res = expected_value(
                    EVInput(probabilities=probs, decimal_odds=offer.decimal_odds)
                )
                if consensus.is_alternate:
                    alt_min_prob = league_config.alt_line_min_prob
                    alt_min_ev = league_config.alt_line_min_ev_pct
                    p_effective = probs.p_win + 0.5 * probs.p_half_win
                    if (
                        alt_min_prob is None
                        or alt_min_ev is None
                        or p_effective < alt_min_prob
                        or ev_res.ev_pct < alt_min_ev
                    ):
                        continue

                drawdown = self._paper_repo.get_current_drawdown_fraction(
                    league_id=league_id, as_of_utc=cutoff
                )
                daily_exposure = self._paper_repo.get_daily_exposure_used_fraction(
                    league_id=league_id, as_of_utc=cutoff
                )
                guards = RiskGuards(
                    min_ev_pct=league_config.min_ev_pct,
                    max_sigma_league=league_config.max_sigma_for_market(
                        consensus.market
                    ),
                    critical_data_complete=True,
                    current_drawdown_fraction=drawdown,
                    max_drawdown_fraction=league_config.max_drawdown_fraction,
                    daily_exposure_used_fraction=daily_exposure,
                )
                decision = stake_decision(
                    StakeInput(
                        probabilities=probs,
                        decimal_odds=offer.decimal_odds,
                        guards=guards,
                        limits=league_config.stake_limits,
                    )
                )
                math_passed = (
                    len(decision.breakers) == 0 and decision.stake_fraction > 0.0
                )

                audit_result = self._get_or_run_gemini(
                    cache=gemini_cache,
                    league_config=league_config,
                    game=game,
                    as_of_utc=cutoff,
                    news_text=news_text,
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
                            self._redactor.sanitize(f"gemini[{w.code.value}]: {w.message}")
                        )

                verdict = resolve_signal_verdict(
                    math_passed=math_passed,
                    audit_result=audit_result,
                )
                effective_stake_pct = (
                    decision.stake_pct if verdict is SignalVerdict.APROBAR else 0.0
                )
                model_prob = 1.0 / decision.ev.fair_odds
                record = SignalRecord(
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
                    fair_odds=decision.ev.fair_odds,
                    model_prob=model_prob,
                    market_fair_prob=market_fair_prob,
                    ev_pct=decision.ev.ev_pct,
                    recommended_stake_pct=decision.stake_pct,
                    stake_pct=effective_stake_pct,
                    breakers=decision.breakers,
                    gemini_json=(
                        audit_result.gemini_json if audit_result is not None else None
                    ),
                    verdict=verdict,
                )
                saved = self._paper_repo.insert_signal(league_id, record)
                persisted.append(saved)

        return GameAnalysisResult(
            league_id=league_id,
            game_id=game.game_id,
            as_of_utc=cutoff,
            model_version=projection.model_version,
            critical_data_complete=projection.critical_data_complete,
            signals=tuple(persisted),
            warnings=tuple(warnings),
        )

    def analyze_slate(
        self,
        *,
        league_config: LeagueConfig,
        games: Sequence[GameRecord],
        odds_events: Sequence[NormalizedOddsEvent],
        fitted_model: FittedProjectionModel,
        as_of_utc: datetime,
        include_alternates: bool = False,
        news_by_game_id: Mapping[str, str] | None = None,
        manual_override: bool = False,
    ) -> SlateAnalysisResult:
        """Sequentially analyze a matched league slate enforcing the 6% daily UTC cap."""
        cutoff = validate_as_of_utc(as_of_utc)
        league_id = league_config.league_id
        batch = match_odds_events_to_games(
            league_config=league_config,
            odds_events=odds_events,
            candidate_games=games,
        )
        warnings = [
            self._redactor.sanitize(f"matcher[{w.code.value}]: {w.message}")
            for w in batch.warnings
        ]
        ordered = sorted(
            batch.matched,
            key=lambda m: (m.game.tipoff_utc, m.game.game_id),
        )
        game_results: list[GameAnalysisResult] = []
        total_signals = 0
        approved_signals = 0

        for matched in ordered:
            news = (
                news_by_game_id.get(matched.game.game_id)
                if news_by_game_id is not None
                else None
            )
            res = self.analyze_game(
                league_config=league_config,
                game=matched.game,
                odds_event=matched.odds_event,
                fitted_model=fitted_model,
                as_of_utc=cutoff,
                include_alternates=include_alternates,
                news_text=news,
                manual_override=manual_override,
            )
            game_results.append(res)
            warnings.extend(res.warnings)
            total_signals += len(res.signals)
            approved_signals += sum(
                1 for sig in res.signals if sig.verdict is SignalVerdict.APROBAR
            )

        daily_exp = self._paper_repo.get_daily_exposure_used_fraction(
            league_id=league_id, as_of_utc=cutoff
        )
        return SlateAnalysisResult(
            league_id=league_id,
            as_of_utc=cutoff,
            games_analyzed=len(game_results),
            total_signals=total_signals,
            approved_signals=approved_signals,
            daily_exposure_used_fraction=daily_exp,
            game_results=tuple(game_results),
            warnings=tuple(warnings),
        )

    def run_manual_gemini_audit(
        self,
        *,
        league_config: LeagueConfig,
        request: GeminiAuditRequest,
        signal_id: int | None = None,
        created_at_utc: datetime | None = None,
    ) -> ManualGeminiAuditRecord:
        """Execute a manual Gemini audit and append it without mutating any signal."""
        if request.league_id is not league_config.league_id:
            raise LeagueIsolationError(
                f"Manual audit request league {request.league_id.value} "
                f"does not match {league_config.league_id.value}"
            )
        audit_result = self._gemini_client.audit_context(
            league_config=league_config,
            request=request,
        )
        created_at = validate_as_of_utc(
            self._clock_fn() if created_at_utc is None else created_at_utc
        )
        warnings_json = json.dumps(
            [
                {
                    "code": w.code.value,
                    "message": self._redactor.sanitize(w.message),
                }
                for w in audit_result.warnings
            ],
            separators=(",", ":"),
        )
        record = ManualGeminiAuditRecord(
            league_id=league_config.league_id,
            game_id=request.game_id,
            signal_id=signal_id,
            as_of_utc=request.as_of_utc,
            math_passed=request.math_passed,
            manual_override=request.manual_override,
            gemini_json=audit_result.gemini_json,
            verdict=audit_result.verdict,
            warnings_json=warnings_json,
            created_at_utc=created_at,
        )
        return self._paper_repo.record_manual_gemini_audit(record)


__all__ = ["SignalOrchestrator"]
