"""Defensive The Odds API v4 payload normalizer with strict validation and de-vigging."""

from collections.abc import Mapping, Sequence
from datetime import datetime
import json
import math

from pydantic import ValidationError

from backend.adapters.clock import parse_upstream_utc, validate_as_of_utc
from backend.adapters.exceptions import AdapterValidationError, InvalidAsOfUtcError
from backend.adapters.redaction import SecretRedactor
from backend.core_math import (
    DevigInput,
    DevigMethod,
    MarketType,
    Selection,
    devig,
)
from backend.core_math.contracts import LINE_TOL
from backend.core_math.exceptions import CoreMathError
from backend.leagues import LeagueConfig
from backend.odds.contracts import (
    DEFAULT_SHARP_BOOKMAKERS,
    BestSideOffer,
    BookmakerMarketQuote,
    MarketConsensus,
    NormalizedOddsEvent,
    OddsApiMarketKey,
    OddsWarning,
    OddsWarningCode,
    ReferenceSource,
)

_MARKET_KEY_MAP: Mapping[str, tuple[MarketType, bool]] = {
    OddsApiMarketKey.SPREADS.value: (MarketType.SPREAD, False),
    OddsApiMarketKey.ALTERNATE_SPREADS.value: (MarketType.SPREAD, True),
    OddsApiMarketKey.TOTALS.value: (MarketType.TOTAL, False),
    OddsApiMarketKey.ALTERNATE_TOTALS.value: (MarketType.TOTAL, True),
}

_SPREAD_MAX_ABS_LINE = 60.0
_TOTAL_MIN_LINE = 50.0
_TOTAL_MAX_LINE = 350.0
_MIN_DECIMAL_ODDS = 1.0
_MAX_DECIMAL_ODDS = 1000.0
_MAX_WARNING_LEN = 500


def _append_warning(
    warnings: list[OddsWarning],
    code: OddsWarningCode,
    message: str,
    redactor: SecretRedactor,
) -> None:
    safe_msg = redactor.sanitize(message)[:_MAX_WARNING_LEN]
    if not safe_msg:
        safe_msg = code.value
    warnings.append(OddsWarning(code=code, message=safe_msg))


def _parse_finite_float(raw: object) -> float | None:
    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
        return None
    val = float(raw)
    return val if math.isfinite(val) else None


def _parse_valid_odds(raw: object) -> float | None:
    val = _parse_finite_float(raw)
    if val is None:
        return None
    if not (_MIN_DECIMAL_ODDS < val <= _MAX_DECIMAL_ODDS):
        return None
    return val


def _normalize_quarter_line(raw: object, market: MarketType) -> float | None:
    val = _parse_finite_float(raw)
    if val is None:
        return None
    scaled = 4.0 * val
    if abs(scaled - round(scaled)) >= LINE_TOL:
        return None
    quantized = round(scaled) / 4.0
    line = 0.0 if quantized == 0.0 else quantized
    if market is MarketType.SPREAD:
        if abs(line) > _SPREAD_MAX_ABS_LINE:
            return None
    elif not (_TOTAL_MIN_LINE <= line <= _TOTAL_MAX_LINE):
        return None
    return line


def _build_quote_pairs_for_market(
    *,
    market_obj: Mapping[str, object],
    market_key: str,
    market_type: MarketType,
    is_alternate: bool,
    league_config: LeagueConfig,
    odds_event_id: str,
    home_team: str,
    away_team: str,
    bookmaker_key: str,
    bookmaker_title: str,
    is_sharp: bool,
    bookmaker_last_update_utc: datetime,
    fetched_at_utc: datetime,
    devig_method: DevigMethod,
    redactor: SecretRedactor,
    warnings: list[OddsWarning],
) -> list[BookmakerMarketQuote]:
    raw_outcomes = market_obj.get("outcomes")
    if not isinstance(raw_outcomes, list) or not raw_outcomes:
        _append_warning(
            warnings,
            OddsWarningCode.INVALID_MARKET_DISCARDED,
            f"Discarded {market_key} for {bookmaker_key} ({odds_event_id}): missing outcomes list",
            redactor,
        )
        return []

    raw_market_json = redactor.sanitize(
        json.dumps(market_obj, separators=(",", ":"), sort_keys=True, default=str)
    )
    home_norm = home_team.strip()
    away_norm = away_team.strip()

    sides_by_line: dict[float, dict[Selection, float]] = {}
    corrupted_lines: set[float] = set()

    for raw_outcome in raw_outcomes:
        if not isinstance(raw_outcome, dict):
            _append_warning(
                warnings,
                OddsWarningCode.INVALID_MARKET_DISCARDED,
                f"Discarded {market_key} for {bookmaker_key} ({odds_event_id}): non-object outcome",
                redactor,
            )
            return []
        name_raw = raw_outcome.get("name")
        if not isinstance(name_raw, str) or not name_raw.strip():
            _append_warning(
                warnings,
                OddsWarningCode.INVALID_MARKET_DISCARDED,
                f"Discarded {market_key} for {bookmaker_key} ({odds_event_id}): missing outcome name",
                redactor,
            )
            return []
        outcome_name = name_raw.strip()

        raw_point = raw_outcome.get("point")
        if market_type is MarketType.SPREAD:
            if outcome_name == home_norm:
                selection = Selection.HOME
                canonical_line = _normalize_quarter_line(raw_point, MarketType.SPREAD)
            elif outcome_name == away_norm:
                selection = Selection.AWAY
                away_line = _normalize_quarter_line(raw_point, MarketType.SPREAD)
                canonical_line = (
                    None
                    if away_line is None
                    else (0.0 if away_line == 0.0 else -away_line)
                )
            else:
                _append_warning(
                    warnings,
                    OddsWarningCode.INVALID_MARKET_DISCARDED,
                    f"Discarded {market_key} for {bookmaker_key} ({odds_event_id}): "
                    f"unknown outcome team {outcome_name!r}",
                    redactor,
                )
                return []
        else:
            lowered = outcome_name.lower()
            if lowered == "over":
                selection = Selection.OVER
            elif lowered == "under":
                selection = Selection.UNDER
            else:
                _append_warning(
                    warnings,
                    OddsWarningCode.INVALID_MARKET_DISCARDED,
                    f"Discarded {market_key} for {bookmaker_key} ({odds_event_id}): "
                    f"unknown total outcome {outcome_name!r}",
                    redactor,
                )
                return []
            canonical_line = _normalize_quarter_line(raw_point, MarketType.TOTAL)

        if canonical_line is None:
            _append_warning(
                warnings,
                OddsWarningCode.INVALID_MARKET_DISCARDED,
                f"Discarded {market_key} for {bookmaker_key} ({odds_event_id}): "
                f"invalid line point {raw_point!r}",
                redactor,
            )
            return []

        odds_value = _parse_valid_odds(raw_outcome.get("price"))
        if odds_value is None:
            corrupted_lines.add(canonical_line)
            _append_warning(
                warnings,
                OddsWarningCode.INVALID_MARKET_DISCARDED,
                f"Discarded {market_key} line {canonical_line} for {bookmaker_key} "
                f"({odds_event_id}): invalid decimal odds {raw_outcome.get('price')!r}",
                redactor,
            )
            continue

        line_sides = sides_by_line.setdefault(canonical_line, {})
        if selection in line_sides:
            corrupted_lines.add(canonical_line)
            _append_warning(
                warnings,
                OddsWarningCode.INVALID_MARKET_DISCARDED,
                f"Discarded {market_key} line {canonical_line} for {bookmaker_key} "
                f"({odds_event_id}): duplicate {selection.value} outcome",
                redactor,
            )
            continue
        line_sides[selection] = odds_value

    sel_a = Selection.HOME if market_type is MarketType.SPREAD else Selection.OVER
    sel_b = Selection.AWAY if market_type is MarketType.SPREAD else Selection.UNDER

    quotes: list[BookmakerMarketQuote] = []
    for line in sorted(sides_by_line):
        if line in corrupted_lines:
            continue
        line_sides = sides_by_line[line]
        if sel_a not in line_sides or sel_b not in line_sides:
            _append_warning(
                warnings,
                OddsWarningCode.INVALID_MARKET_DISCARDED,
                f"Discarded {market_key} line {line} for {bookmaker_key} "
                f"({odds_event_id}): incomplete two-way market",
                redactor,
            )
            continue
        side_a_odds = line_sides[sel_a]
        side_b_odds = line_sides[sel_b]
        try:
            devig_result = devig(
                DevigInput(decimal_odds=(side_a_odds, side_b_odds), method=devig_method)
            )
            quote = BookmakerMarketQuote(
                league_id=league_config.league_id,
                odds_event_id=odds_event_id,
                bookmaker_key=bookmaker_key,
                bookmaker_title=bookmaker_title,
                is_sharp=is_sharp,
                market=market_type,
                is_alternate=is_alternate,
                line=line,
                side_a_selection=sel_a,
                side_a_odds=side_a_odds,
                side_b_selection=sel_b,
                side_b_odds=side_b_odds,
                devig=devig_result,
                bookmaker_last_update_utc=bookmaker_last_update_utc,
                fetched_at_utc=fetched_at_utc,
                raw_market_json=raw_market_json,
            )
        except (ValidationError, CoreMathError) as exc:
            _append_warning(
                warnings,
                OddsWarningCode.INVALID_MARKET_DISCARDED,
                f"Discarded {market_key} line {line} for {bookmaker_key} "
                f"({odds_event_id}): {exc}",
                redactor,
            )
            continue
        quotes.append(quote)

    return quotes


def _build_market_consensus(
    *,
    quotes: list[BookmakerMarketQuote],
    devig_method: DevigMethod,
    sharp_priority: Mapping[str, int],
    redactor: SecretRedactor,
    warnings: list[OddsWarning],
) -> MarketConsensus:
    ordered_quotes = tuple(
        sorted(quotes, key=lambda q: (not q.is_sharp, q.bookmaker_key))
    )
    sample = ordered_quotes[0]
    sharp_quotes = [q for q in ordered_quotes if q.is_sharp]
    if sharp_quotes:
        ref_quote = min(
            sharp_quotes,
            key=lambda q: (sharp_priority[q.bookmaker_key], q.bookmaker_key),
        )
        reference_source = ReferenceSource.SHARP_BOOKMAKER
        reference_bookmaker_key: str | None = ref_quote.bookmaker_key
        prob_a = ref_quote.devig.fair_probabilities[0]
        prob_b = ref_quote.devig.fair_probabilities[1]
        fair_odds_a = ref_quote.devig.fair_odds[0]
        fair_odds_b = ref_quote.devig.fair_odds[1]
    else:
        _append_warning(
            warnings,
            OddsWarningCode.SHARP_BOOKMAKER_UNAVAILABLE,
            f"No sharp bookmaker available for {sample.odds_event_id} "
            f"{sample.market.value} line {sample.line}; using consensus mean",
            redactor,
        )
        reference_source = ReferenceSource.CONSENSUS
        reference_bookmaker_key = None
        mean_a = math.fsum(q.devig.fair_probabilities[0] for q in ordered_quotes) / len(
            ordered_quotes
        )
        mean_b = math.fsum(q.devig.fair_probabilities[1] for q in ordered_quotes) / len(
            ordered_quotes
        )
        total = math.fsum((mean_a, mean_b))
        prob_a = mean_a / total
        prob_b = mean_b / total
        fair_odds_a = 1.0 / prob_a
        fair_odds_b = 1.0 / prob_b

    best_a_quote = min(
        ordered_quotes,
        key=lambda q: (-q.side_a_odds, not q.is_sharp, q.bookmaker_key),
    )
    best_b_quote = min(
        ordered_quotes,
        key=lambda q: (-q.side_b_odds, not q.is_sharp, q.bookmaker_key),
    )
    return MarketConsensus(
        league_id=sample.league_id,
        odds_event_id=sample.odds_event_id,
        market=sample.market,
        is_alternate=sample.is_alternate,
        line=sample.line,
        devig_method=devig_method,
        reference_source=reference_source,
        reference_bookmaker_key=reference_bookmaker_key,
        reference_fair_prob_a=prob_a,
        reference_fair_prob_b=prob_b,
        reference_fair_odds_a=fair_odds_a,
        reference_fair_odds_b=fair_odds_b,
        best_side_a=BestSideOffer(
            selection=best_a_quote.side_a_selection,
            decimal_odds=best_a_quote.side_a_odds,
            bookmaker_key=best_a_quote.bookmaker_key,
            bookmaker_title=best_a_quote.bookmaker_title,
            is_sharp=best_a_quote.is_sharp,
            bookmaker_last_update_utc=best_a_quote.bookmaker_last_update_utc,
        ),
        best_side_b=BestSideOffer(
            selection=best_b_quote.side_b_selection,
            decimal_odds=best_b_quote.side_b_odds,
            bookmaker_key=best_b_quote.bookmaker_key,
            bookmaker_title=best_b_quote.bookmaker_title,
            is_sharp=best_b_quote.is_sharp,
            bookmaker_last_update_utc=best_b_quote.bookmaker_last_update_utc,
        ),
        quotes=ordered_quotes,
    )


def _parse_single_event(
    *,
    event_obj: object,
    league_config: LeagueConfig,
    fetched_at_utc: datetime,
    devig_method: DevigMethod,
    sharp_priority: Mapping[str, int],
    redactor: SecretRedactor,
    warnings: list[OddsWarning],
) -> NormalizedOddsEvent | None:
    if not isinstance(event_obj, dict):
        _append_warning(
            warnings,
            OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
            "Discarded non-object odds event record",
            redactor,
        )
        return None

    odds_event_id_raw = event_obj.get("id")
    sport_key_raw = event_obj.get("sport_key")
    commence_raw = event_obj.get("commence_time")
    home_raw = event_obj.get("home_team")
    away_raw = event_obj.get("away_team")

    if (
        not isinstance(odds_event_id_raw, str)
        or not odds_event_id_raw.strip()
        or not isinstance(sport_key_raw, str)
        or not sport_key_raw.strip()
        or not isinstance(home_raw, str)
        or not home_raw.strip()
        or not isinstance(away_raw, str)
        or not away_raw.strip()
        or not isinstance(commence_raw, str)
        or not commence_raw.strip()
    ):
        _append_warning(
            warnings,
            OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
            "Discarded odds event missing mandatory string fields",
            redactor,
        )
        return None

    odds_event_id = odds_event_id_raw.strip()
    sport_key = sport_key_raw.strip()
    home_team = home_raw.strip()
    away_team = away_raw.strip()

    if sport_key != league_config.odds_api_sport_key:
        _append_warning(
            warnings,
            OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
            f"Discarded odds event {odds_event_id}: sport_key {sport_key!r} "
            f"does not match {league_config.odds_api_sport_key!r}",
            redactor,
        )
        return None

    if home_team == away_team:
        _append_warning(
            warnings,
            OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
            f"Discarded odds event {odds_event_id}: identical home and away teams",
            redactor,
        )
        return None

    try:
        commence_time_utc = parse_upstream_utc(commence_raw.strip())
    except InvalidAsOfUtcError as exc:
        _append_warning(
            warnings,
            OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
            f"Discarded odds event {odds_event_id}: invalid commence_time ({exc})",
            redactor,
        )
        return None

    raw_bookmakers = event_obj.get("bookmakers")
    if not isinstance(raw_bookmakers, list):
        _append_warning(
            warnings,
            OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
            f"Discarded odds event {odds_event_id}: missing bookmakers list",
            redactor,
        )
        return None

    grouped_quotes: dict[tuple[MarketType, bool, float], list[BookmakerMarketQuote]] = {}

    for bm_obj in raw_bookmakers:
        if not isinstance(bm_obj, dict):
            _append_warning(
                warnings,
                OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
                f"Discarded non-object bookmaker in event {odds_event_id}",
                redactor,
            )
            continue
        bm_key_raw = bm_obj.get("key")
        bm_title_raw = bm_obj.get("title")
        bm_markets = bm_obj.get("markets")
        if (
            not isinstance(bm_key_raw, str)
            or not bm_key_raw.strip()
            or not isinstance(bm_title_raw, str)
            or not bm_title_raw.strip()
            or not isinstance(bm_markets, list)
        ):
            _append_warning(
                warnings,
                OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
                f"Discarded malformed bookmaker entry in event {odds_event_id}",
                redactor,
            )
            continue
        bm_key = bm_key_raw.strip().lower()
        bm_title = bm_title_raw.strip()
        is_sharp = bm_key in sharp_priority
        bm_last_update_raw = bm_obj.get("last_update")

        for market_obj in bm_markets:
            if not isinstance(market_obj, dict):
                _append_warning(
                    warnings,
                    OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
                    f"Discarded non-object market for {bm_key} in event {odds_event_id}",
                    redactor,
                )
                continue
            market_key_raw = market_obj.get("key")
            if not isinstance(market_key_raw, str) or not market_key_raw.strip():
                _append_warning(
                    warnings,
                    OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
                    f"Discarded market without key for {bm_key} in event {odds_event_id}",
                    redactor,
                )
                continue
            market_key = market_key_raw.strip()
            mapped = _MARKET_KEY_MAP.get(market_key)
            if mapped is None:
                continue
            market_type, is_alternate = mapped

            market_last_update_raw = market_obj.get("last_update")
            last_update_raw = (
                market_last_update_raw
                if market_last_update_raw is not None
                else bm_last_update_raw
            )
            if not isinstance(last_update_raw, str) or not last_update_raw.strip():
                _append_warning(
                    warnings,
                    OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
                    f"Discarded {market_key} for {bm_key} ({odds_event_id}): "
                    "missing bookmaker_last_update_utc",
                    redactor,
                )
                continue
            try:
                last_update_utc = parse_upstream_utc(last_update_raw.strip())
            except InvalidAsOfUtcError as exc:
                _append_warning(
                    warnings,
                    OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
                    f"Discarded {market_key} for {bm_key} ({odds_event_id}): "
                    f"invalid last_update ({exc})",
                    redactor,
                )
                continue

            quotes = _build_quote_pairs_for_market(
                market_obj=market_obj,
                market_key=market_key,
                market_type=market_type,
                is_alternate=is_alternate,
                league_config=league_config,
                odds_event_id=odds_event_id,
                home_team=home_team,
                away_team=away_team,
                bookmaker_key=bm_key,
                bookmaker_title=bm_title,
                is_sharp=is_sharp,
                bookmaker_last_update_utc=last_update_utc,
                fetched_at_utc=fetched_at_utc,
                devig_method=devig_method,
                redactor=redactor,
                warnings=warnings,
            )
            for quote in quotes:
                key = (quote.market, quote.is_alternate, quote.line)
                grouped_quotes.setdefault(key, []).append(quote)

    consensuses: list[MarketConsensus] = []
    for key in sorted(
        grouped_quotes,
        key=lambda item: (item[0].value, item[1], item[2]),
    ):
        consensuses.append(
            _build_market_consensus(
                quotes=grouped_quotes[key],
                devig_method=devig_method,
                sharp_priority=sharp_priority,
                redactor=redactor,
                warnings=warnings,
            )
        )

    try:
        return NormalizedOddsEvent(
            league_id=league_config.league_id,
            odds_event_id=odds_event_id,
            sport_key=sport_key,
            commence_time_utc=commence_time_utc,
            home_team=home_team,
            away_team=away_team,
            fetched_at_utc=fetched_at_utc,
            markets=tuple(consensuses),
        )
    except ValidationError as exc:
        _append_warning(
            warnings,
            OddsWarningCode.MALFORMED_UPSTREAM_RECORD,
            f"Discarded odds event {odds_event_id}: {exc}",
            redactor,
        )
        return None


def _sharp_priority_map(sharp_bookmakers: Sequence[str]) -> dict[str, int]:
    priority: dict[str, int] = {}
    for idx, key in enumerate(sharp_bookmakers):
        cleaned = key.strip().lower()
        if cleaned and cleaned not in priority:
            priority[cleaned] = idx
    return priority


def normalize_league_odds_payload(
    *,
    payload_json: str,
    league_config: LeagueConfig,
    fetched_at_utc: datetime,
    devig_method: DevigMethod = DevigMethod.POWER,
    sharp_bookmakers: Sequence[str] = DEFAULT_SHARP_BOOKMAKERS,
    redactor: SecretRedactor | None = None,
) -> tuple[tuple[NormalizedOddsEvent, ...], tuple[OddsWarning, ...]]:
    """Parse and normalize a The Odds API v4 /odds list payload."""
    validated_fetched = validate_as_of_utc(fetched_at_utc)
    active_redactor = SecretRedactor() if redactor is None else redactor
    try:
        raw_root: object = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise AdapterValidationError(
            active_redactor.sanitize(f"Invalid JSON payload for league odds: {exc}")
        ) from exc
    if not isinstance(raw_root, list):
        raise AdapterValidationError(
            "Expected JSON array root for The Odds API /odds payload"
        )

    warnings: list[OddsWarning] = []
    sharp_priority = _sharp_priority_map(sharp_bookmakers)
    events: list[NormalizedOddsEvent] = []
    for event_obj in raw_root:
        parsed = _parse_single_event(
            event_obj=event_obj,
            league_config=league_config,
            fetched_at_utc=validated_fetched,
            devig_method=devig_method,
            sharp_priority=sharp_priority,
            redactor=active_redactor,
            warnings=warnings,
        )
        if parsed is not None:
            events.append(parsed)
    return tuple(events), tuple(warnings)


def normalize_event_odds_payload(
    *,
    payload_json: str,
    league_config: LeagueConfig,
    fetched_at_utc: datetime,
    devig_method: DevigMethod = DevigMethod.POWER,
    sharp_bookmakers: Sequence[str] = DEFAULT_SHARP_BOOKMAKERS,
    redactor: SecretRedactor | None = None,
) -> tuple[NormalizedOddsEvent, tuple[OddsWarning, ...]]:
    """Parse and normalize a The Odds API v4 /events/{id}/odds object payload."""
    validated_fetched = validate_as_of_utc(fetched_at_utc)
    active_redactor = SecretRedactor() if redactor is None else redactor
    try:
        raw_root: object = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise AdapterValidationError(
            active_redactor.sanitize(f"Invalid JSON payload for event odds: {exc}")
        ) from exc
    if not isinstance(raw_root, dict):
        raise AdapterValidationError(
            "Expected JSON object root for The Odds API /events/{id}/odds payload"
        )

    warnings: list[OddsWarning] = []
    sharp_priority = _sharp_priority_map(sharp_bookmakers)
    parsed = _parse_single_event(
        event_obj=raw_root,
        league_config=league_config,
        fetched_at_utc=validated_fetched,
        devig_method=devig_method,
        sharp_priority=sharp_priority,
        redactor=active_redactor,
        warnings=warnings,
    )
    if parsed is None:
        detail = warnings[-1].message if warnings else "event rejected"
        raise AdapterValidationError(
            active_redactor.sanitize(f"Invalid event odds payload: {detail}")
        )
    return parsed, tuple(warnings)


__all__ = [
    "normalize_event_odds_payload",
    "normalize_league_odds_payload",
]
