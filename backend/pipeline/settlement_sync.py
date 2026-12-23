"""Idempotent auto-settlement engine reusing Spec 06 append-only repository."""

from datetime import datetime
import math
from pathlib import Path
import sqlite3

from backend.adapters.clock import format_utc_iso, validate_as_of_utc
from backend.adapters.redaction import SecretRedactor
from backend.adapters.stats_contracts import GameStatus
from backend.core_math import Selection
from backend.gemini import SignalVerdict
from backend.leagues import LeagueId
from backend.odds.contracts import (
    CLOSING_WINDOW,
    DEFAULT_SHARP_BOOKMAKERS,
    OddsSnapshotRecord,
)
from backend.odds.repository import OddsSnapshotRepository
from backend.pipeline.contracts import AutoSettleReport, SignalSettlementItem
from backend.pipeline.db_queries import get_games_by_ids
from backend.services.contracts import SignalRecord, SignalStatus
from backend.services.exceptions import (
    InvalidSettlementError,
    SignalAlreadySettledError,
)
from backend.services.repository import (
    PaperTradingRepository,
    _mask_future_settlement,
    _row_to_signal,
)
from backend.services.settlement import (
    compute_clv_pct,
    consensus_line_from_selection,
    settle_signal_outcome,
)

_PAGE_SIZE = 200


def _table_exists_ro(db_path: Path, table_name: str) -> bool:
    if not db_path.is_file():
        return False
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def _read_raw_game_status_ro(
    db_path: Path, league_id: LeagueId, game_id: str
) -> tuple[str, int | None, int | None] | None:
    if not _table_exists_ro(db_path, "games"):
        return None
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT status, home_score, away_score FROM games WHERE league_id = ? AND game_id = ?",
            (league_id.value, game_id),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return (
        str(row["status"]),
        int(row["home_score"]) if row["home_score"] is not None else None,
        int(row["away_score"]) if row["away_score"] is not None else None,
    )


def _list_all_open_signals(
    paper_repo: PaperTradingRepository,
    *,
    league_id: LeagueId,
    as_of_utc: datetime,
    include_all_verdicts: bool,
) -> list[SignalRecord]:
    verdict_filter = None if include_all_verdicts else SignalVerdict.APROBAR
    collected: list[SignalRecord] = []
    offset = 0
    while True:
        batch = paper_repo.list_signals(
            league_id=league_id,
            as_of_utc=as_of_utc,
            status=SignalStatus.OPEN,
            verdict=verdict_filter,
            limit=_PAGE_SIZE,
            offset=offset,
        )
        collected.extend(batch)
        if len(batch) < _PAGE_SIZE:
            break
        offset += len(batch)
    return collected


def _list_all_open_signals_ro(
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

    results: list[SignalRecord] = []
    for row in rows:
        masked = _mask_future_settlement(_row_to_signal(row, league_id), as_of_utc)
        if masked.settled_at_utc is None:
            results.append(masked)
    return results


def _select_fair_odds_from_snapshots(
    records: list[OddsSnapshotRecord],
    *,
    selection: Selection,
    sharp_bookmakers: tuple[str, ...] = DEFAULT_SHARP_BOOKMAKERS,
) -> float | None:
    if not records:
        return None
    latest_by_bookie: dict[str, OddsSnapshotRecord] = {}
    for rec in records:
        latest_by_bookie[rec.bookmaker_key] = rec
    latest_rows = list(latest_by_bookie.values())

    priority: dict[str, int] = {}
    for idx, key in enumerate(sharp_bookmakers):
        cleaned = key.strip().lower()
        if cleaned and cleaned not in priority:
            priority[cleaned] = idx

    sharp_rows = [r for r in latest_rows if r.bookmaker_key.lower() in priority]
    if sharp_rows:
        ref = min(
            sharp_rows,
            key=lambda r: (priority[r.bookmaker_key.lower()], r.bookmaker_key.lower()),
        )
        return (
            ref.fair_odds_a
            if selection in (Selection.HOME, Selection.OVER)
            else ref.fair_odds_b
        )

    mean_a = math.fsum(r.fair_prob_a for r in latest_rows) / len(latest_rows)
    mean_b = math.fsum(r.fair_prob_b for r in latest_rows) / len(latest_rows)
    total = math.fsum((mean_a, mean_b))
    prob_a = mean_a / total
    prob_b = mean_b / total
    return (1.0 / prob_a) if selection in (Selection.HOME, Selection.OVER) else (1.0 / prob_b)


def _preview_closing_clv_ro(
    *,
    db_path: Path,
    sig: SignalRecord,
    as_of_utc: datetime,
) -> float | None:
    if not _table_exists_ro(db_path, "odds_snapshots"):
        return None
    odds_repo = OddsSnapshotRepository(db_path)
    consensus_line = consensus_line_from_selection(
        sig.market, sig.selection, sig.line
    )
    frozen = odds_repo.get_closing_line(
        league_id=sig.league_id,
        game_id=sig.game_id,
        tipoff_utc=sig.tipoff_utc,
        as_of_utc=as_of_utc,
        market=sig.market,
        line=consensus_line,
        is_alternate=sig.is_alternate,
    )
    if frozen is not None:
        fair_odds = (
            frozen.closing_fair_odds_a
            if sig.selection in (Selection.HOME, Selection.OVER)
            else frozen.closing_fair_odds_b
        )
        return compute_clv_pct(
            decimal_odds=sig.decimal_odds,
            closing_fair_odds=fair_odds,
        )

    candidates = odds_repo.list_snapshots(
        league_id=sig.league_id,
        as_of_utc=sig.tipoff_utc,
        game_id=sig.game_id,
        market=sig.market,
        is_alternate=sig.is_alternate,
        line=consensus_line,
    )
    window_start = sig.tipoff_utc - CLOSING_WINDOW
    eligible = [
        rec
        for rec in candidates
        if rec.fetched_at_utc >= window_start
        and rec.fetched_at_utc < sig.tipoff_utc
        and rec.bookmaker_last_update_utc < sig.tipoff_utc
    ]
    fair_candidate = _select_fair_odds_from_snapshots(
        eligible, selection=sig.selection
    )
    if fair_candidate is None:
        return None
    return compute_clv_pct(
        decimal_odds=sig.decimal_odds,
        closing_fair_odds=fair_candidate,
    )


def auto_settle_league_signals(
    *,
    db_path: Path,
    league_id: LeagueId,
    as_of_utc: datetime,
    include_all_verdicts: bool = False,
    dry_run: bool = False,
    redactor: SecretRedactor | None = None,
) -> AutoSettleReport:
    """Settle open signals deterministically against FINAL games in SQLite."""
    validated_as_of = validate_as_of_utc(as_of_utc)
    active_redactor = SecretRedactor() if redactor is None else redactor

    if dry_run:
        if not _table_exists_ro(db_path, "paper_trading_signals"):
            return AutoSettleReport(
                league_id=league_id,
                as_of_utc=validated_as_of,
                dry_run=True,
                include_all_verdicts=include_all_verdicts,
                open_inspected=0,
                settled_count=0,
                would_settle_count=0,
                already_settled=0,
                skipped_not_final=0,
                skipped_cancelled_or_postponed=0,
                skipped_missing_game=0,
                skipped_invalid_or_causal=0,
                clv_captured_count=0,
            )
        paper_repo: PaperTradingRepository | None = None
        odds_repo: OddsSnapshotRepository | None = None
        open_signals = _list_all_open_signals_ro(
            db_path=db_path,
            league_id=league_id,
            as_of_utc=validated_as_of,
            include_all_verdicts=include_all_verdicts,
        )
    else:
        paper_repo = PaperTradingRepository(db_path, redactor=active_redactor)
        odds_repo = OddsSnapshotRepository(db_path)
        open_signals = _list_all_open_signals(
            paper_repo,
            league_id=league_id,
            as_of_utc=validated_as_of,
            include_all_verdicts=include_all_verdicts,
        )

    if not open_signals:
        return AutoSettleReport(
            league_id=league_id,
            as_of_utc=validated_as_of,
            dry_run=dry_run,
            include_all_verdicts=include_all_verdicts,
            open_inspected=0,
            settled_count=0,
            would_settle_count=0,
            already_settled=0,
            skipped_not_final=0,
            skipped_cancelled_or_postponed=0,
            skipped_missing_game=0,
            skipped_invalid_or_causal=0,
            clv_captured_count=0,
        )

    games_by_id = get_games_by_ids(
        db_path=db_path,
        league_id=league_id,
        game_ids=[sig.game_id for sig in open_signals],
    )

    settled_count = 0
    would_settle_count = 0
    already_settled = 0
    skipped_not_final = 0
    skipped_cancelled_or_postponed = 0
    skipped_missing_game = 0
    skipped_invalid_or_causal = 0
    clv_captured_count = 0
    items: list[SignalSettlementItem] = []
    warnings: list[str] = []

    for sig in open_signals:
        if sig.signal_id is None:
            continue
        game = games_by_id.get(sig.game_id)
        if game is None:
            raw_game = _read_raw_game_status_ro(db_path, league_id, sig.game_id)
            if raw_game is not None:
                raw_status, raw_home, raw_away = raw_game
                skipped_invalid_or_causal += 1
                warnings.append(
                    active_redactor.sanitize(
                        f"Signal {sig.signal_id} ({sig.game_id}) skipped: "
                        f"invalid stored game ({raw_status}, {raw_home}-{raw_away})"
                    )
                )
                items.append(
                    SignalSettlementItem(
                        signal_id=sig.signal_id,
                        game_id=sig.game_id,
                        market=sig.market,
                        selection=sig.selection,
                        line=sig.line,
                        action="skipped",
                        reason="invalid_final_score",
                    )
                )
                continue
            skipped_missing_game += 1
            items.append(
                SignalSettlementItem(
                    signal_id=sig.signal_id,
                    game_id=sig.game_id,
                    market=sig.market,
                    selection=sig.selection,
                    line=sig.line,
                    action="skipped",
                    reason="game_not_found",
                )
            )
            continue

        if game.status in (GameStatus.POSTPONED, GameStatus.CANCELLED):
            skipped_cancelled_or_postponed += 1
            warnings.append(
                active_redactor.sanitize(
                    f"Signal {sig.signal_id} ({sig.game_id}) skipped: "
                    f"game status is {game.status.value}; manual review required"
                )
            )
            items.append(
                SignalSettlementItem(
                    signal_id=sig.signal_id,
                    game_id=sig.game_id,
                    market=sig.market,
                    selection=sig.selection,
                    line=sig.line,
                    action="skipped",
                    reason=f"game_{game.status.value}",
                )
            )
            continue

        if game.status is not GameStatus.FINAL:
            skipped_not_final += 1
            items.append(
                SignalSettlementItem(
                    signal_id=sig.signal_id,
                    game_id=sig.game_id,
                    market=sig.market,
                    selection=sig.selection,
                    line=sig.line,
                    action="skipped",
                    reason=f"game_{game.status.value}",
                )
            )
            continue

        if (
            game.home_score is None
            or game.away_score is None
            or game.home_score == game.away_score
        ):
            skipped_invalid_or_causal += 1
            warnings.append(
                active_redactor.sanitize(
                    f"Signal {sig.signal_id} ({sig.game_id}) skipped: "
                    f"invalid final score ({game.home_score}-{game.away_score})"
                )
            )
            items.append(
                SignalSettlementItem(
                    signal_id=sig.signal_id,
                    game_id=sig.game_id,
                    market=sig.market,
                    selection=sig.selection,
                    line=sig.line,
                    action="skipped",
                    reason="invalid_final_score",
                )
            )
            continue

        if validated_as_of < game.tipoff_utc or validated_as_of < sig.tipoff_utc:
            skipped_invalid_or_causal += 1
            items.append(
                SignalSettlementItem(
                    signal_id=sig.signal_id,
                    game_id=sig.game_id,
                    market=sig.market,
                    selection=sig.selection,
                    line=sig.line,
                    action="skipped",
                    reason="as_of_before_tipoff",
                )
            )
            continue

        if dry_run:
            calc = settle_signal_outcome(
                market=sig.market,
                selection=sig.selection,
                line=sig.line,
                decimal_odds=sig.decimal_odds,
                stake_pct=sig.stake_pct,
                home_score=game.home_score,
                away_score=game.away_score,
            )
            preview_clv = _preview_closing_clv_ro(
                db_path=db_path,
                sig=sig,
                as_of_utc=validated_as_of,
            )
            would_settle_count += 1
            if preview_clv is not None:
                clv_captured_count += 1
            items.append(
                SignalSettlementItem(
                    signal_id=sig.signal_id,
                    game_id=sig.game_id,
                    market=sig.market,
                    selection=sig.selection,
                    line=sig.line,
                    action="would_settle",
                    reason="dry_run_preview",
                    outcome=calc.outcome,
                    pnl_units=calc.pnl_units,
                    clv_pct=preview_clv,
                )
            )
            continue

        assert paper_repo is not None
        assert odds_repo is not None
        try:
            settled = paper_repo.settle_signal(
                league_id=league_id,
                signal_id=sig.signal_id,
                home_score=game.home_score,
                away_score=game.away_score,
                settled_at_utc=validated_as_of,
                odds_repo=odds_repo,
            )
        except SignalAlreadySettledError:
            already_settled += 1
            items.append(
                SignalSettlementItem(
                    signal_id=sig.signal_id,
                    game_id=sig.game_id,
                    market=sig.market,
                    selection=sig.selection,
                    line=sig.line,
                    action="already_settled",
                    reason="already_settled",
                )
            )
            continue
        except InvalidSettlementError as exc:
            skipped_invalid_or_causal += 1
            warnings.append(
                active_redactor.sanitize(
                    f"Signal {sig.signal_id} ({sig.game_id}) skipped: {exc}"
                )
            )
            items.append(
                SignalSettlementItem(
                    signal_id=sig.signal_id,
                    game_id=sig.game_id,
                    market=sig.market,
                    selection=sig.selection,
                    line=sig.line,
                    action="skipped",
                    reason="invalid_settlement",
                )
            )
            continue

        settled_count += 1
        if settled.clv_pct is not None:
            clv_captured_count += 1
        items.append(
            SignalSettlementItem(
                signal_id=sig.signal_id,
                game_id=sig.game_id,
                market=sig.market,
                selection=sig.selection,
                line=sig.line,
                action="settled",
                reason="final_score_settled",
                outcome=settled.settlement_outcome,
                pnl_units=settled.pnl_units,
                clv_pct=settled.clv_pct,
            )
        )

    return AutoSettleReport(
        league_id=league_id,
        as_of_utc=validated_as_of,
        dry_run=dry_run,
        include_all_verdicts=include_all_verdicts,
        open_inspected=len(open_signals),
        settled_count=settled_count,
        would_settle_count=would_settle_count,
        already_settled=already_settled,
        skipped_not_final=skipped_not_final,
        skipped_cancelled_or_postponed=skipped_cancelled_or_postponed,
        skipped_missing_game=skipped_missing_game,
        skipped_invalid_or_causal=skipped_invalid_or_causal,
        clv_captured_count=clv_captured_count,
        items=tuple(items),
        warnings=tuple(warnings),
    )


__all__ = ["auto_settle_league_signals"]
