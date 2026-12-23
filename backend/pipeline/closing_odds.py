"""Pre-tipoff closing odds capture (<= 1 HTTP/league) and line movement analytics."""

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
import math
from pathlib import Path
import sqlite3

import httpx

from backend.adapters.clock import format_utc_iso, utc_now, validate_as_of_utc
from backend.adapters.env_settings import EnvSettings, ExternalProvider
from backend.adapters.exceptions import (
    DailyHardCapExceededError,
    SecretConfigurationError,
)
from backend.adapters.http_client import ResilientHttpClient
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import CachedResponse, SQLiteCacheStore
from backend.core_math import DevigMethod, MarketType, Selection
from backend.gemini import SignalVerdict
from backend.leagues import LeagueConfig, LeagueId
from backend.odds.client import TheOddsApiClient
from backend.odds.contracts import (
    CLOSING_WINDOW,
    DEFAULT_ODDS_REGIONS,
    DEFAULT_SHARP_BOOKMAKERS,
    THE_ODDS_API_BASE_URL,
    OddsSnapshotRecord,
)
from backend.odds.matcher import match_odds_events_to_games
from backend.odds.normalizer import normalize_league_odds_payload
from backend.odds.repository import OddsSnapshotRepository, snapshots_from_matched_game
from backend.pipeline.contracts import (
    ClosingOddsCaptureReport,
    LeagueLineMovementsResponse,
    LineMovementDirection,
    SignalLineMovement,
)
from backend.pipeline.db_queries import get_games_by_ids
from backend.pipeline.exceptions import CacheEntryNotFoundError, LiveModeRequiredError
from backend.pipeline.settlement_sync import (
    _list_all_open_signals,
    _select_fair_odds_from_snapshots,
    _table_exists_ro,
)
from backend.services.contracts import SignalRecord
from backend.services.repository import (
    PaperTradingRepository,
    _mask_future_settlement,
    _row_to_signal,
)
from backend.services.settlement import (
    compute_clv_pct,
    consensus_line_from_selection,
    selection_line_from_consensus,
)

_LINE_MOVE_EPS = 1e-9
_MAIN_ODDS_MARKETS = "spreads,totals"


class _ForceRefreshCacheStore(SQLiteCacheStore):
    """Cache wrapper that skips fresh cache hits once while budget remains."""

    def __init__(
        self,
        db_path: Path,
        *,
        provider: ExternalProvider,
        usage_date_utc: str,
        daily_limit: int,
    ) -> None:
        super().__init__(db_path)
        self._provider = provider
        self._usage_date_utc = usage_date_utc
        self._daily_limit = daily_limit

    def get_cached(self, cache_key: str) -> CachedResponse | None:
        if (
            self.count_usage(
                provider=self._provider, usage_date_utc=self._usage_date_utc
            )
            < self._daily_limit
        ):
            return None
        return super().get_cached(cache_key)


def _internal_c(market: MarketType, selection: Selection, line: float) -> float:
    return (
        -line
        if (market is MarketType.TOTAL and selection is Selection.OVER)
        else line
    )


def compute_line_move_favorable_pts(
    *,
    market: MarketType,
    selection: Selection,
    line_taken: float,
    closing_selection_line: float,
) -> float:
    """Return favorable line movement in points (> 0 means closing moved our way)."""
    delta = _internal_c(market, selection, line_taken) - _internal_c(
        market, selection, closing_selection_line
    )
    return 0.0 if delta == 0.0 else delta


def classify_line_movement(delta: float | None) -> LineMovementDirection:
    """Classify favorable point delta into a strict movement direction enum."""
    if delta is None or not math.isfinite(delta):
        return LineMovementDirection.UNAVAILABLE
    if delta > _LINE_MOVE_EPS:
        return LineMovementDirection.FAVORABLE
    if delta < -_LINE_MOVE_EPS:
        return LineMovementDirection.UNFAVORABLE
    return LineMovementDirection.FLAT


def _list_all_signals_ro(
    *,
    db_path: Path,
    league_id: LeagueId,
    as_of_utc: datetime,
    include_all_verdicts: bool,
) -> list[SignalRecord]:
    cutoff_iso = format_utc_iso(as_of_utc)
    clauses = ["league_id = ?", "as_of_utc <= ?"]
    params: list[str] = [league_id.value, cutoff_iso]
    if not include_all_verdicts:
        clauses.append("verdict = ?")
        params.append(SignalVerdict.APROBAR.value)
    sql = (
        "SELECT * FROM paper_trading_signals WHERE "
        + " AND ".join(clauses)
        + " ORDER BY as_of_utc DESC, signal_id DESC"
    )
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
    finally:
        conn.close()
    return [_mask_future_settlement(_row_to_signal(row, league_id), as_of_utc) for row in rows]


def _pick_reference_closing_line(
    rows: list[OddsSnapshotRecord],
    *,
    sharp_bookmakers: Sequence[str],
) -> tuple[float, str, datetime]:
    latest_by_key: dict[tuple[str, float], OddsSnapshotRecord] = {}
    for row in rows:
        key = (row.bookmaker_key, row.line)
        existing = latest_by_key.get(key)
        if existing is None or (
            row.fetched_at_utc,
            row.snapshot_id or 0,
        ) >= (
            existing.fetched_at_utc,
            existing.snapshot_id or 0,
        ):
            latest_by_key[key] = row
    latest = list(latest_by_key.values())

    priority: dict[str, int] = {}
    for idx, raw_key in enumerate(sharp_bookmakers):
        cleaned = raw_key.strip().lower()
        if cleaned and cleaned not in priority:
            priority[cleaned] = idx

    sharp_rows = [r for r in latest if r.bookmaker_key.lower() in priority]
    if sharp_rows:
        ref = max(
            sharp_rows,
            key=lambda r: (
                r.fetched_at_utc,
                -priority[r.bookmaker_key.lower()],
                -abs(r.line),
                r.bookmaker_key.lower(),
            ),
        )
        return ref.line, ref.bookmaker_key, ref.fetched_at_utc

    latest_ts = max(r.fetched_at_utc for r in latest)
    newest_rows = [r for r in latest if r.fetched_at_utc == latest_ts]
    counts = Counter(r.line for r in newest_rows)
    chosen_line = min(
        counts.keys(),
        key=lambda val: (-counts[val], abs(val), val),
    )
    return chosen_line, "consensus", latest_ts


def _compute_signal_line_movement(
    *,
    sig: SignalRecord,
    odds_repo: OddsSnapshotRepository | None,
    as_of_utc: datetime,
    sharp_bookmakers: Sequence[str],
) -> SignalLineMovement:
    assert sig.signal_id is not None
    if odds_repo is None:
        if sig.clv_pct is not None:
            return SignalLineMovement(
                signal_id=sig.signal_id,
                game_id=sig.game_id,
                market=sig.market,
                selection=sig.selection,
                is_alternate=sig.is_alternate,
                line_taken=sig.line,
                closing_line=sig.line,
                line_move_favorable_pts=0.0,
                direction=LineMovementDirection.FLAT,
                decimal_odds_taken=sig.decimal_odds,
                closing_fair_odds=sig.closing_fair_odds,
                clv_pct=sig.clv_pct,
            )
        return SignalLineMovement(
            signal_id=sig.signal_id,
            game_id=sig.game_id,
            market=sig.market,
            selection=sig.selection,
            is_alternate=sig.is_alternate,
            line_taken=sig.line,
            direction=LineMovementDirection.UNAVAILABLE,
            decimal_odds_taken=sig.decimal_odds,
            closing_fair_odds=sig.closing_fair_odds,
            clv_pct=sig.clv_pct,
        )

    cutoff_for_odds = min(as_of_utc, sig.tipoff_utc)
    window_start = sig.tipoff_utc - CLOSING_WINDOW
    main_rows = odds_repo.list_snapshots(
        league_id=sig.league_id,
        as_of_utc=cutoff_for_odds,
        game_id=sig.game_id,
        market=sig.market,
        is_alternate=False,
    )
    eligible_main = [
        rec
        for rec in main_rows
        if rec.fetched_at_utc >= window_start
        and rec.fetched_at_utc < sig.tipoff_utc
        and rec.bookmaker_last_update_utc < sig.tipoff_utc
    ]

    consensus_line_taken = consensus_line_from_selection(
        sig.market, sig.selection, sig.line
    )
    if sig.is_alternate:
        alt_rows = odds_repo.list_snapshots(
            league_id=sig.league_id,
            as_of_utc=cutoff_for_odds,
            game_id=sig.game_id,
            market=sig.market,
            is_alternate=True,
        )
        eligible_exact = [
            rec
            for rec in alt_rows
            if rec.fetched_at_utc >= window_start
            and rec.fetched_at_utc < sig.tipoff_utc
            and rec.bookmaker_last_update_utc < sig.tipoff_utc
            and abs(rec.line - consensus_line_taken) <= _LINE_MOVE_EPS
        ]
    else:
        eligible_exact = [
            rec
            for rec in eligible_main
            if abs(rec.line - consensus_line_taken) <= _LINE_MOVE_EPS
        ]

    reference_pool = eligible_main if eligible_main else eligible_exact
    if not reference_pool:
        if sig.clv_pct is not None:
            return SignalLineMovement(
                signal_id=sig.signal_id,
                game_id=sig.game_id,
                market=sig.market,
                selection=sig.selection,
                is_alternate=sig.is_alternate,
                line_taken=sig.line,
                closing_line=sig.line,
                line_move_favorable_pts=0.0,
                direction=LineMovementDirection.FLAT,
                decimal_odds_taken=sig.decimal_odds,
                closing_fair_odds=sig.closing_fair_odds,
                clv_pct=sig.clv_pct,
            )
        return SignalLineMovement(
            signal_id=sig.signal_id,
            game_id=sig.game_id,
            market=sig.market,
            selection=sig.selection,
            is_alternate=sig.is_alternate,
            line_taken=sig.line,
            direction=LineMovementDirection.UNAVAILABLE,
            decimal_odds_taken=sig.decimal_odds,
            closing_fair_odds=sig.closing_fair_odds,
            clv_pct=sig.clv_pct,
        )

    closing_consensus_line, ref_bookie, ref_fetched = _pick_reference_closing_line(
        reference_pool, sharp_bookmakers=sharp_bookmakers
    )
    closing_selection_line = selection_line_from_consensus(
        sig.market, sig.selection, closing_consensus_line
    )
    delta = compute_line_move_favorable_pts(
        market=sig.market,
        selection=sig.selection,
        line_taken=sig.line,
        closing_selection_line=closing_selection_line,
    )
    direction = classify_line_movement(delta)

    if sig.clv_pct is not None:
        closing_fair = sig.closing_fair_odds
        clv_pct: float | None = sig.clv_pct
    elif eligible_exact:
        sharp_tuple = tuple(sharp_bookmakers)
        closing_fair = _select_fair_odds_from_snapshots(
            eligible_exact,
            selection=sig.selection,
            sharp_bookmakers=sharp_tuple,
        )
        clv_pct = (
            compute_clv_pct(
                decimal_odds=sig.decimal_odds,
                closing_fair_odds=closing_fair,
            )
            if closing_fair is not None
            else None
        )
    else:
        closing_fair = None
        clv_pct = None

    return SignalLineMovement(
        signal_id=sig.signal_id,
        game_id=sig.game_id,
        market=sig.market,
        selection=sig.selection,
        is_alternate=sig.is_alternate,
        line_taken=sig.line,
        closing_line=closing_selection_line,
        line_move_favorable_pts=delta,
        direction=direction,
        decimal_odds_taken=sig.decimal_odds,
        closing_fair_odds=closing_fair,
        clv_pct=clv_pct,
        closing_reference_bookmaker=ref_bookie,
        closing_fetched_at_utc=ref_fetched,
    )


def compute_league_line_movements(
    *,
    db_path: Path,
    league_id: LeagueId,
    as_of_utc: datetime,
    include_all_verdicts: bool = True,
    sharp_bookmakers: Sequence[str] = DEFAULT_SHARP_BOOKMAKERS,
) -> LeagueLineMovementsResponse:
    """Read-only causal line movement report for all signals of one league."""
    validated_as_of = validate_as_of_utc(as_of_utc)
    if not _table_exists_ro(db_path, "paper_trading_signals"):
        return LeagueLineMovementsResponse(
            league_id=league_id,
            as_of_utc=validated_as_of,
            movements=(),
            warnings=(),
        )

    signals = _list_all_signals_ro(
        db_path=db_path,
        league_id=league_id,
        as_of_utc=validated_as_of,
        include_all_verdicts=include_all_verdicts,
    )
    odds_repo = (
        OddsSnapshotRepository(db_path)
        if _table_exists_ro(db_path, "odds_snapshots")
        else None
    )
    movements = tuple(
        _compute_signal_line_movement(
            sig=sig,
            odds_repo=odds_repo,
            as_of_utc=validated_as_of,
            sharp_bookmakers=sharp_bookmakers,
        )
        for sig in signals
        if sig.signal_id is not None
    )
    return LeagueLineMovementsResponse(
        league_id=league_id,
        as_of_utc=validated_as_of,
        movements=movements,
        warnings=(),
    )


def _all_games_have_fresh_closing_snapshot(
    *,
    odds_repo: OddsSnapshotRepository,
    league_id: LeagueId,
    in_window_signals: list[SignalRecord],
    as_of_utc: datetime,
    cache_ttl_seconds: int,
) -> bool:
    tipoff_by_game: dict[str, datetime] = {}
    for sig in in_window_signals:
        prev = tipoff_by_game.get(sig.game_id)
        if prev is None or sig.tipoff_utc < prev:
            tipoff_by_game[sig.game_id] = sig.tipoff_utc
    ttl_floor = as_of_utc - timedelta(seconds=cache_ttl_seconds)
    for game_id, tipoff_utc in tipoff_by_game.items():
        min_fresh = max(tipoff_utc - CLOSING_WINDOW, ttl_floor)
        snaps = odds_repo.list_snapshots(
            league_id=league_id,
            as_of_utc=as_of_utc,
            game_id=game_id,
            is_alternate=False,
        )
        if not any(s.fetched_at_utc >= min_fresh for s in snaps):
            return False
    return True


def _load_odds_from_cache_only(
    *,
    cache_store: SQLiteCacheStore,
    league_config: LeagueConfig,
    as_of_utc: datetime,
    redactor: SecretRedactor,
    regions: str = DEFAULT_ODDS_REGIONS,
) -> tuple[str, datetime, bool]:
    endpoint = f"/v4/sports/{league_config.odds_api_sport_key}/odds"
    sanitized_params = {
        "dateFormat": "iso",
        "markets": _MAIN_ODDS_MARKETS,
        "oddsFormat": "decimal",
        "regions": regions.strip(),
    }
    cache_key, _ = cache_store.build_cache_key(
        provider=ExternalProvider.ODDS_API,
        sanitized_endpoint=endpoint,
        sanitized_params=sanitized_params,
    )
    cached = cache_store.get_cached(cache_key)
    if cached is None:
        raise CacheEntryNotFoundError(
            redactor.sanitize(
                f"No cached Odds API response for {league_config.league_id.value} ({endpoint})"
            )
        )
    is_stale = as_of_utc >= cached.fetched_at_utc + timedelta(seconds=cached.ttl_seconds)
    return cached.payload_json, cached.fetched_at_utc, is_stale


def capture_closing_odds_for_league(
    *,
    env_settings: EnvSettings,
    league_config: LeagueConfig,
    as_of_utc: datetime,
    window_minutes: int = 30,
    include_all_verdicts: bool = False,
    from_cache_only: bool = False,
    force_refresh: bool = False,
    transport: httpx.BaseTransport | None = None,
    clock_fn: Callable[[], datetime] = utc_now,
    redactor: SecretRedactor | None = None,
) -> ClosingOddsCaptureReport:
    """Capture pre-tipoff closing odds (<= 1 HTTP call) and freeze post-tipoff rows."""
    validated_as_of = validate_as_of_utc(as_of_utc)
    if window_minutes < 5 or window_minutes > 120:
        raise ValueError(f"window_minutes must be in [5, 120], got {window_minutes}")

    active_redactor = (
        SecretRedactor(env_settings.all_secret_values())
        if redactor is None
        else redactor
    )
    paper_repo = PaperTradingRepository(
        env_settings.sqlite_db_path, redactor=active_redactor
    )
    odds_repo = OddsSnapshotRepository(env_settings.sqlite_db_path)
    open_signals = _list_all_open_signals(
        paper_repo,
        league_id=league_config.league_id,
        as_of_utc=validated_as_of,
        include_all_verdicts=include_all_verdicts,
    )

    window_delta = timedelta(minutes=window_minutes)
    in_window_signals = [
        sig
        for sig in open_signals
        if timedelta(0) < (sig.tipoff_utc - validated_as_of) <= window_delta
    ]
    in_window_game_ids = sorted({sig.game_id for sig in in_window_signals})
    games_in_window = len(in_window_game_ids)

    http_calls_made = 0
    snapshots_saved = 0
    hard_cap_blocked = False
    warnings: list[str] = []

    # Phase 1: pre-tipoff capture (at most 1 outbound call per league)
    if games_in_window > 0:
        already_fresh = (
            False
            if force_refresh
            else _all_games_have_fresh_closing_snapshot(
                odds_repo=odds_repo,
                league_id=league_config.league_id,
                in_window_signals=in_window_signals,
                as_of_utc=validated_as_of,
                cache_ttl_seconds=league_config.cache_ttl_seconds,
            )
        )
        if not already_fresh:
            if env_settings.mock_mode and not from_cache_only:
                raise LiveModeRequiredError(
                    "Cannot call The Odds API while MOCK_MODE=true; "
                    "pass --from-cache-only or set MOCK_MODE=false"
                )
            candidate_games = list(
                get_games_by_ids(
                    db_path=env_settings.sqlite_db_path,
                    league_id=league_config.league_id,
                    game_ids=in_window_game_ids,
                ).values()
            )
            if not candidate_games:
                warnings.append(
                    active_redactor.sanitize(
                        f"Skipping Odds API fetch: no local game rows found for "
                        f"{league_config.league_id.value} games {in_window_game_ids}"
                    )
                )
            elif from_cache_only:
                cache_store = SQLiteCacheStore(env_settings.sqlite_db_path)
                payload_json, fetched_at, is_stale = _load_odds_from_cache_only(
                    cache_store=cache_store,
                    league_config=league_config,
                    as_of_utc=validated_as_of,
                    redactor=active_redactor,
                )
                if is_stale:
                    warnings.append(
                        f"Using stale cached Odds API snapshot for {league_config.league_id.value}"
                    )
                events, norm_warnings = normalize_league_odds_payload(
                    payload_json=payload_json,
                    league_config=league_config,
                    fetched_at_utc=fetched_at,
                    devig_method=DevigMethod.POWER,
                    sharp_bookmakers=DEFAULT_SHARP_BOOKMAKERS,
                    redactor=active_redactor,
                )
                warnings.extend(
                    active_redactor.sanitize(w.message) for w in norm_warnings
                )
                match_result = match_odds_events_to_games(
                    league_config=league_config,
                    odds_events=events,
                    candidate_games=candidate_games,
                )
                warnings.extend(
                    active_redactor.sanitize(w.message) for w in match_result.warnings
                )
                snapshots = [
                    snap
                    for matched in match_result.matched
                    for snap in snapshots_from_matched_game(matched)
                ]
                snapshots_saved = odds_repo.save_snapshots(
                    league_config.league_id, snapshots
                )
            else:
                usage_date = validated_as_of.strftime("%Y-%m-%d")
                cache_store = (
                    _ForceRefreshCacheStore(
                        env_settings.sqlite_db_path,
                        provider=ExternalProvider.ODDS_API,
                        usage_date_utc=usage_date,
                        daily_limit=env_settings.daily_odds_api_limit,
                    )
                    if force_refresh
                    else SQLiteCacheStore(env_settings.sqlite_db_path)
                )
                if (
                    env_settings.odds_api_key is None
                    or not env_settings.odds_api_key.get_secret_value().strip()
                ):
                    raise SecretConfigurationError(
                        "ODDS_API_KEY must be configured for live closing-odds capture"
                    )
                http_client = ResilientHttpClient(
                    provider=ExternalProvider.ODDS_API,
                    base_url=THE_ODDS_API_BASE_URL,
                    cache_store=cache_store,
                    daily_limit=env_settings.daily_odds_api_limit,
                    redactor=active_redactor,
                    transport=transport,
                    clock_fn=clock_fn,
                )
                odds_client = TheOddsApiClient(
                    http_client=http_client,
                    api_key=env_settings.odds_api_key,
                    redactor=active_redactor,
                )
                try:
                    odds_result = odds_client.fetch_league_odds(
                        league_config=league_config
                    )
                except DailyHardCapExceededError as exc:
                    hard_cap_blocked = True
                    warnings.append(active_redactor.sanitize(str(exc)))
                else:
                    if not odds_result.from_cache:
                        http_calls_made = 1
                    if odds_result.hard_cap_blocked:
                        hard_cap_blocked = True
                    warnings.extend(
                        active_redactor.sanitize(w.message)
                        for w in odds_result.warnings
                    )
                    match_result = match_odds_events_to_games(
                        league_config=league_config,
                        odds_events=odds_result.data,
                        candidate_games=candidate_games,
                    )
                    warnings.extend(
                        active_redactor.sanitize(w.message)
                        for w in match_result.warnings
                    )
                    snapshots = [
                        snap
                        for matched in match_result.matched
                        for snap in snapshots_from_matched_game(matched)
                    ]
                    snapshots_saved = odds_repo.save_snapshots(
                        league_config.league_id, snapshots
                    )

    # Phase 2: post-tipoff freeze (0 outbound HTTP calls)
    lines_frozen_count = 0
    seen_keys: set[tuple[str, MarketType, bool, float]] = set()
    for sig in open_signals:
        if sig.tipoff_utc > validated_as_of:
            continue
        consensus_line = consensus_line_from_selection(
            sig.market, sig.selection, sig.line
        )
        dedupe_key = (sig.game_id, sig.market, sig.is_alternate, consensus_line)
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        frozen = odds_repo.capture_closing_line(
            league_id=league_config.league_id,
            game_id=sig.game_id,
            tipoff_utc=sig.tipoff_utc,
            as_of_utc=validated_as_of,
            market=sig.market,
            line=consensus_line,
            is_alternate=sig.is_alternate,
        )
        if frozen is not None:
            lines_frozen_count += 1

    movements = tuple(
        _compute_signal_line_movement(
            sig=sig,
            odds_repo=odds_repo,
            as_of_utc=validated_as_of,
            sharp_bookmakers=DEFAULT_SHARP_BOOKMAKERS,
        )
        for sig in open_signals
        if sig.signal_id is not None
    )

    return ClosingOddsCaptureReport(
        league_id=league_config.league_id,
        as_of_utc=validated_as_of,
        window_minutes=window_minutes,
        from_cache_only=from_cache_only,
        games_in_window=games_in_window,
        http_calls_made=http_calls_made,
        snapshots_saved=snapshots_saved,
        lines_frozen_count=lines_frozen_count,
        hard_cap_blocked=hard_cap_blocked,
        movements=movements,
        warnings=tuple(active_redactor.sanitize(w) for w in warnings),
    )


__all__ = [
    "capture_closing_odds_for_league",
    "classify_line_movement",
    "compute_league_line_movements",
    "compute_line_move_favorable_pts",
]
