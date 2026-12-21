"""Strict Pydantic v2 contracts and protocols for The Odds API v4 integration."""

from datetime import timedelta
from enum import StrEnum
import math
from typing import Generic, Protocol, Self, TypeVar

from pydantic import BaseModel, Field, model_validator

from backend.adapters.env_settings import ExternalProvider
from backend.adapters.stats_contracts import GameRecord, UtcDatetime
from backend.core_math import (
    STRICT,
    DecimalOdds,
    DevigMethod,
    DevigResult,
    MarketType,
    Probability,
    Selection,
)
from backend.core_math.contracts import LINE_TOL, OVERROUND_TOL
from backend.leagues import LeagueConfig, LeagueId

T = TypeVar("T")

THE_ODDS_API_BASE_URL = "https://api.the-odds-api.com"
DEFAULT_ODDS_REGIONS = "eu,us"
DEFAULT_SHARP_BOOKMAKERS: tuple[str, ...] = ("pinnacle", "circa", "bookmaker")
DEFAULT_MAX_TIPOFF_DIFF = timedelta(hours=2)
CLOSING_WINDOW = timedelta(minutes=30)

_PROB_SUM_TOL = 1e-12
_SPREAD_MAX_ABS_LINE = 60.0
_TOTAL_MIN_LINE = 50.0
_TOTAL_MAX_LINE = 350.0


class OddsApiMarketKey(StrEnum):
    """Supported The Odds API v4 market keys."""

    SPREADS = "spreads"
    TOTALS = "totals"
    ALTERNATE_SPREADS = "alternate_spreads"
    ALTERNATE_TOTALS = "alternate_totals"


class OddsWarningCode(StrEnum):
    """Structured warning codes emitted by odds ingestion and matching."""

    MOCK_MODE_ACTIVE = "mock_mode_active"
    DAILY_HARD_CAP_REACHED = "daily_hard_cap_reached"
    STALE_CACHE_FALLBACK = "stale_cache_fallback"
    MALFORMED_UPSTREAM_RECORD = "malformed_upstream_record"
    INVALID_MARKET_DISCARDED = "invalid_market_discarded"
    SHARP_BOOKMAKER_UNAVAILABLE = "sharp_bookmaker_unavailable"
    AMBIGUOUS_GAME_MATCH = "ambiguous_game_match"
    UNMATCHED_ODDS_EVENT = "unmatched_odds_event"


class ReferenceSource(StrEnum):
    """Origin of fair probability reference for a line."""

    SHARP_BOOKMAKER = "sharp_bookmaker"
    CONSENSUS = "consensus"


def _validate_market_line(market: MarketType, line: float) -> None:
    if not math.isfinite(line):
        raise ValueError(f"line must be finite, got {line!r}")
    scaled = 4.0 * line
    if abs(scaled - round(scaled)) >= LINE_TOL:
        raise ValueError(f"line must be a multiple of 0.25, got {line!r}")
    if market is MarketType.SPREAD:
        if abs(line) > _SPREAD_MAX_ABS_LINE:
            raise ValueError(
                f"SPREAD line must satisfy |line| <= {_SPREAD_MAX_ABS_LINE}, got {line!r}"
            )
    elif not (_TOTAL_MIN_LINE <= line <= _TOTAL_MAX_LINE):
        raise ValueError(
            f"TOTAL line must lie in [{_TOTAL_MIN_LINE}, {_TOTAL_MAX_LINE}], got {line!r}"
        )


def _validate_side_selections(
    market: MarketType,
    side_a_selection: Selection,
    side_b_selection: Selection,
) -> None:
    expected = (
        (Selection.HOME, Selection.AWAY)
        if market is MarketType.SPREAD
        else (Selection.OVER, Selection.UNDER)
    )
    if (side_a_selection, side_b_selection) != expected:
        raise ValueError(
            f"{market.value} requires side selections {expected}, "
            f"got {(side_a_selection, side_b_selection)}"
        )


class OddsWarning(BaseModel):
    """Auditable non-fatal warning from odds fetching, parsing, or matching."""

    model_config = STRICT

    code: OddsWarningCode
    provider: ExternalProvider = ExternalProvider.ODDS_API
    message: str = Field(min_length=1, max_length=500)


class OddsResult(BaseModel, Generic[T]):
    """Envelope carrying odds data alongside cache, staleness, and warning metadata."""

    model_config = STRICT

    data: T
    provider: ExternalProvider = ExternalProvider.ODDS_API
    from_cache: bool
    is_stale: bool
    hard_cap_blocked: bool
    fetched_at_utc: UtcDatetime
    warnings: tuple[OddsWarning, ...] = ()


class BookmakerMarketQuote(BaseModel):
    """Normalized two-way quote from a single bookmaker for a single line."""

    model_config = STRICT

    league_id: LeagueId
    odds_event_id: str = Field(min_length=1, max_length=128)
    bookmaker_key: str = Field(min_length=1, max_length=64)
    bookmaker_title: str = Field(min_length=1, max_length=128)
    is_sharp: bool
    market: MarketType
    is_alternate: bool
    line: float
    side_a_selection: Selection
    side_a_odds: DecimalOdds
    side_b_selection: Selection
    side_b_odds: DecimalOdds
    devig: DevigResult
    bookmaker_last_update_utc: UtcDatetime
    fetched_at_utc: UtcDatetime
    raw_market_json: str = Field(min_length=2)

    @model_validator(mode="after")
    def _validate_quote(self) -> Self:
        _validate_market_line(self.market, self.line)
        _validate_side_selections(
            self.market, self.side_a_selection, self.side_b_selection
        )
        if self.devig.decimal_odds != (self.side_a_odds, self.side_b_odds):
            raise ValueError(
                "devig.decimal_odds must match (side_a_odds, side_b_odds)"
            )
        return self


class BestSideOffer(BaseModel):
    """Best executable decimal price for a single side across valid bookmakers."""

    model_config = STRICT

    selection: Selection
    decimal_odds: DecimalOdds
    bookmaker_key: str = Field(min_length=1, max_length=64)
    bookmaker_title: str = Field(min_length=1, max_length=128)
    is_sharp: bool
    bookmaker_last_update_utc: UtcDatetime


class MarketConsensus(BaseModel):
    """Aggregated reference fair probabilities and best offers for one market line."""

    model_config = STRICT

    league_id: LeagueId
    odds_event_id: str = Field(min_length=1, max_length=128)
    market: MarketType
    is_alternate: bool
    line: float
    devig_method: DevigMethod
    reference_source: ReferenceSource
    reference_bookmaker_key: str | None
    reference_fair_prob_a: Probability
    reference_fair_prob_b: Probability
    reference_fair_odds_a: float = Field(gt=1.0)
    reference_fair_odds_b: float = Field(gt=1.0)
    best_side_a: BestSideOffer
    best_side_b: BestSideOffer
    quotes: tuple[BookmakerMarketQuote, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_consensus(self) -> Self:
        _validate_market_line(self.market, self.line)
        if self.reference_source is ReferenceSource.SHARP_BOOKMAKER:
            if self.reference_bookmaker_key is None or not self.reference_bookmaker_key:
                raise ValueError(
                    "SHARP_BOOKMAKER reference requires non-empty reference_bookmaker_key"
                )
        elif self.reference_bookmaker_key is not None:
            raise ValueError(
                "CONSENSUS reference must have reference_bookmaker_key=None"
            )
        prob_sum = math.fsum(
            (self.reference_fair_prob_a, self.reference_fair_prob_b)
        )
        if abs(prob_sum - 1.0) >= _PROB_SUM_TOL:
            raise ValueError(
                f"reference_fair_prob_a + reference_fair_prob_b must equal 1.0, got {prob_sum!r}"
            )
        expected_a = Selection.HOME if self.market is MarketType.SPREAD else Selection.OVER
        expected_b = Selection.AWAY if self.market is MarketType.SPREAD else Selection.UNDER
        if self.best_side_a.selection is not expected_a:
            raise ValueError(
                f"best_side_a.selection must be {expected_a.value} for {self.market.value}"
            )
        if self.best_side_b.selection is not expected_b:
            raise ValueError(
                f"best_side_b.selection must be {expected_b.value} for {self.market.value}"
            )
        for quote in self.quotes:
            if (
                quote.league_id is not self.league_id
                or quote.odds_event_id != self.odds_event_id
                or quote.market is not self.market
                or quote.is_alternate != self.is_alternate
                or abs(quote.line - self.line) >= LINE_TOL
            ):
                raise ValueError(
                    "All quotes inside MarketConsensus must match event, market, and line"
                )
        return self


class NormalizedOddsEvent(BaseModel):
    """Normalized The Odds API v4 event containing validated market consensuses."""

    model_config = STRICT

    league_id: LeagueId
    odds_event_id: str = Field(min_length=1, max_length=128)
    sport_key: str = Field(min_length=3, max_length=64)
    commence_time_utc: UtcDatetime
    home_team: str = Field(min_length=1, max_length=128)
    away_team: str = Field(min_length=1, max_length=128)
    fetched_at_utc: UtcDatetime
    markets: tuple[MarketConsensus, ...]

    @model_validator(mode="after")
    def _validate_event(self) -> Self:
        if self.home_team.strip() == self.away_team.strip():
            raise ValueError("home_team and away_team must differ")
        for consensus in self.markets:
            if (
                consensus.league_id is not self.league_id
                or consensus.odds_event_id != self.odds_event_id
            ):
                raise ValueError(
                    "All markets inside NormalizedOddsEvent must share league_id and odds_event_id"
                )
        return self


class MatchedGameOdds(BaseModel):
    """Bijective 1-to-1 match between a stats GameRecord and a NormalizedOddsEvent."""

    model_config = STRICT

    league_id: LeagueId
    game: GameRecord
    odds_event: NormalizedOddsEvent

    @model_validator(mode="after")
    def _validate_league(self) -> Self:
        if (
            self.game.league_id is not self.league_id
            or self.odds_event.league_id is not self.league_id
        ):
            raise ValueError(
                "game.league_id and odds_event.league_id must match league_id"
            )
        return self


class MatchBatchResult(BaseModel):
    """Result of deterministic matching across a league slate."""

    model_config = STRICT

    league_id: LeagueId
    matched: tuple[MatchedGameOdds, ...]
    unmatched_events: tuple[NormalizedOddsEvent, ...]
    ambiguous_events: tuple[NormalizedOddsEvent, ...]
    warnings: tuple[OddsWarning, ...]


class OddsSnapshotRecord(BaseModel):
    """Immutable row schema persisted in the SQLite odds_snapshots table."""

    model_config = STRICT

    snapshot_id: int | None = None
    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    odds_event_id: str = Field(min_length=1, max_length=128)
    market: MarketType
    is_alternate: bool
    line: float
    bookmaker_key: str = Field(min_length=1, max_length=64)
    bookmaker_title: str = Field(min_length=1, max_length=128)
    is_sharp: bool
    side_a_selection: Selection
    side_a_odds: DecimalOdds
    side_b_selection: Selection
    side_b_odds: DecimalOdds
    overround: float = Field(ge=1.0 - OVERROUND_TOL)
    devig_method: DevigMethod
    fair_prob_a: Probability
    fair_prob_b: Probability
    fair_odds_a: float = Field(gt=1.0)
    fair_odds_b: float = Field(gt=1.0)
    commence_time_utc: UtcDatetime
    bookmaker_last_update_utc: UtcDatetime
    fetched_at_utc: UtcDatetime
    is_closing: bool = False
    raw_market_json: str = Field(min_length=2)

    @model_validator(mode="after")
    def _validate_snapshot(self) -> Self:
        _validate_market_line(self.market, self.line)
        _validate_side_selections(
            self.market, self.side_a_selection, self.side_b_selection
        )
        prob_sum = math.fsum((self.fair_prob_a, self.fair_prob_b))
        if abs(prob_sum - 1.0) >= _PROB_SUM_TOL:
            raise ValueError(
                f"fair_prob_a + fair_prob_b must equal 1.0, got {prob_sum!r}"
            )
        return self


class ClosingLineSnapshot(BaseModel):
    """Frozen pre-tipoff closing line reference used for CLV computation."""

    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    market: MarketType
    is_alternate: bool
    line: float
    tipoff_utc: UtcDatetime
    reference_source: ReferenceSource
    reference_bookmaker_key: str | None
    closing_odds_a: DecimalOdds
    closing_odds_b: DecimalOdds
    closing_fair_prob_a: Probability
    closing_fair_prob_b: Probability
    closing_fair_odds_a: float = Field(gt=1.0)
    closing_fair_odds_b: float = Field(gt=1.0)
    bookmaker_last_update_utc: UtcDatetime
    captured_at_utc: UtcDatetime
    warnings: tuple[OddsWarning, ...] = ()

    @model_validator(mode="after")
    def _validate_closing(self) -> Self:
        _validate_market_line(self.market, self.line)
        if self.reference_source is ReferenceSource.SHARP_BOOKMAKER:
            if self.reference_bookmaker_key is None or not self.reference_bookmaker_key:
                raise ValueError(
                    "SHARP_BOOKMAKER closing line requires reference_bookmaker_key"
                )
        elif self.reference_bookmaker_key is not None:
            raise ValueError(
                "CONSENSUS closing line must have reference_bookmaker_key=None"
            )
        prob_sum = math.fsum(
            (self.closing_fair_prob_a, self.closing_fair_prob_b)
        )
        if abs(prob_sum - 1.0) >= _PROB_SUM_TOL:
            raise ValueError(
                f"closing_fair_prob_a + closing_fair_prob_b must equal 1.0, got {prob_sum!r}"
            )
        window_start = self.tipoff_utc - CLOSING_WINDOW
        if not (window_start <= self.captured_at_utc < self.tipoff_utc):
            raise ValueError(
                "captured_at_utc must lie in [tipoff_utc - CLOSING_WINDOW, tipoff_utc)"
            )
        if self.bookmaker_last_update_utc >= self.tipoff_utc:
            raise ValueError("bookmaker_last_update_utc must be < tipoff_utc")
        return self


class OddsClient(Protocol):
    """Unified interface implemented by live and mock odds clients."""

    def fetch_league_odds(
        self,
        *,
        league_config: LeagueConfig,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = DEFAULT_ODDS_REGIONS,
    ) -> OddsResult[tuple[NormalizedOddsEvent, ...]]: ...

    def fetch_event_alternate_odds(
        self,
        *,
        league_config: LeagueConfig,
        odds_event_id: str,
        devig_method: DevigMethod = DevigMethod.POWER,
        regions: str = DEFAULT_ODDS_REGIONS,
    ) -> OddsResult[NormalizedOddsEvent]: ...


__all__ = [
    "CLOSING_WINDOW",
    "DEFAULT_MAX_TIPOFF_DIFF",
    "DEFAULT_ODDS_REGIONS",
    "DEFAULT_SHARP_BOOKMAKERS",
    "THE_ODDS_API_BASE_URL",
    "BestSideOffer",
    "BookmakerMarketQuote",
    "ClosingLineSnapshot",
    "MarketConsensus",
    "MatchBatchResult",
    "MatchedGameOdds",
    "NormalizedOddsEvent",
    "OddsApiMarketKey",
    "OddsClient",
    "OddsResult",
    "OddsSnapshotRecord",
    "OddsWarning",
    "OddsWarningCode",
    "ReferenceSource",
]
