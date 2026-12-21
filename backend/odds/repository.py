"""SQLite odds snapshots repository with double as_of_utc lock and CLV closing capture."""

from collections.abc import Sequence
from datetime import datetime
import math
from pathlib import Path
import sqlite3

from backend.adapters.clock import format_utc_iso, parse_utc_iso, validate_as_of_utc
from backend.adapters.exceptions import DataLeakageError, LeagueIsolationError
from backend.adapters.sqlite_store import connect_sqlite
from backend.core_math import DevigMethod, MarketType, Selection
from backend.leagues import LeagueId
from backend.odds.contracts import (
    CLOSING_WINDOW,
    DEFAULT_SHARP_BOOKMAKERS,
    ClosingLineSnapshot,
    MatchedGameOdds,
    OddsSnapshotRecord,
    OddsWarning,
    OddsWarningCode,
    ReferenceSource,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS odds_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    game_id TEXT NOT NULL,
    odds_event_id TEXT NOT NULL,
    market TEXT NOT NULL CHECK (market IN ('spread', 'total')),
    is_alternate INTEGER NOT NULL CHECK (is_alternate IN (0, 1)),
    line REAL NOT NULL,
    bookmaker_key TEXT NOT NULL,
    bookmaker_title TEXT NOT NULL,
    is_sharp INTEGER NOT NULL CHECK (is_sharp IN (0, 1)),
    side_a_selection TEXT NOT NULL,
    side_a_odds REAL NOT NULL CHECK (side_a_odds > 1.0),
    side_b_selection TEXT NOT NULL,
    side_b_odds REAL NOT NULL CHECK (side_b_odds > 1.0),
    overround REAL NOT NULL,
    devig_method TEXT NOT NULL,
    fair_prob_a REAL NOT NULL,
    fair_prob_b REAL NOT NULL,
    fair_odds_a REAL NOT NULL,
    fair_odds_b REAL NOT NULL,
    commence_time_utc TEXT NOT NULL,
    bookmaker_last_update_utc TEXT NOT NULL,
    fetched_at_utc TEXT NOT NULL,
    is_closing INTEGER NOT NULL DEFAULT 0 CHECK (is_closing IN (0, 1)),
    raw_market_json TEXT NOT NULL,
    UNIQUE (
        league_id, game_id, market, is_alternate, line,
        bookmaker_key, fetched_at_utc
    )
);

CREATE INDEX IF NOT EXISTS idx_odds_snapshots_league_game_fetched
    ON odds_snapshots (league_id, game_id, fetched_at_utc);

CREATE INDEX IF NOT EXISTS idx_odds_snapshots_league_game_closing
    ON odds_snapshots (league_id, game_id, is_closing, market, line);
"""


def _norm_line(line: float) -> float:
    return 0.0 if line == 0.0 else line


def snapshots_from_matched_game(
    matched: MatchedGameOdds,
) -> tuple[OddsSnapshotRecord, ...]:
    """Flatten every bookmaker quote in a MatchedGameOdds into snapshot records."""
    records: list[OddsSnapshotRecord] = []
    for consensus in matched.odds_event.markets:
        for quote in consensus.quotes:
            records.append(
                OddsSnapshotRecord(
                    league_id=matched.league_id,
                    game_id=matched.game.game_id,
                    odds_event_id=quote.odds_event_id,
                    market=quote.market,
                    is_alternate=quote.is_alternate,
                    line=_norm_line(quote.line),
                    bookmaker_key=quote.bookmaker_key,
                    bookmaker_title=quote.bookmaker_title,
                    is_sharp=quote.is_sharp,
                    side_a_selection=quote.side_a_selection,
                    side_a_odds=quote.side_a_odds,
                    side_b_selection=quote.side_b_selection,
                    side_b_odds=quote.side_b_odds,
                    overround=quote.devig.overround,
                    devig_method=quote.devig.method,
                    fair_prob_a=quote.devig.fair_probabilities[0],
                    fair_prob_b=quote.devig.fair_probabilities[1],
                    fair_odds_a=quote.devig.fair_odds[0],
                    fair_odds_b=quote.devig.fair_odds[1],
                    commence_time_utc=matched.odds_event.commence_time_utc,
                    bookmaker_last_update_utc=quote.bookmaker_last_update_utc,
                    fetched_at_utc=quote.fetched_at_utc,
                    is_closing=False,
                    raw_market_json=quote.raw_market_json,
                )
            )
    return tuple(records)


def _row_to_snapshot(
    row: sqlite3.Row, expected_league: LeagueId
) -> OddsSnapshotRecord:
    row_league = LeagueId(str(row["league_id"]))
    if row_league is not expected_league:
        raise LeagueIsolationError(
            f"Snapshot league {row_league.value} does not match expected "
            f"{expected_league.value}"
        )
    return OddsSnapshotRecord(
        snapshot_id=int(row["snapshot_id"]),
        league_id=row_league,
        game_id=str(row["game_id"]),
        odds_event_id=str(row["odds_event_id"]),
        market=MarketType(str(row["market"])),
        is_alternate=bool(int(row["is_alternate"])),
        line=_norm_line(float(row["line"])),
        bookmaker_key=str(row["bookmaker_key"]),
        bookmaker_title=str(row["bookmaker_title"]),
        is_sharp=bool(int(row["is_sharp"])),
        side_a_selection=Selection(str(row["side_a_selection"])),
        side_a_odds=float(row["side_a_odds"]),
        side_b_selection=Selection(str(row["side_b_selection"])),
        side_b_odds=float(row["side_b_odds"]),
        overround=float(row["overround"]),
        devig_method=DevigMethod(str(row["devig_method"])),
        fair_prob_a=float(row["fair_prob_a"]),
        fair_prob_b=float(row["fair_prob_b"]),
        fair_odds_a=float(row["fair_odds_a"]),
        fair_odds_b=float(row["fair_odds_b"]),
        commence_time_utc=parse_utc_iso(str(row["commence_time_utc"])),
        bookmaker_last_update_utc=parse_utc_iso(str(row["bookmaker_last_update_utc"])),
        fetched_at_utc=parse_utc_iso(str(row["fetched_at_utc"])),
        is_closing=bool(int(row["is_closing"])),
        raw_market_json=str(row["raw_market_json"]),
    )


def _check_temporal_guard(
    record: OddsSnapshotRecord,
    *,
    league_id: LeagueId,
    as_of_utc: datetime,
) -> None:
    if record.league_id is not league_id:
        raise LeagueIsolationError(
            f"Snapshot {record.snapshot_id} belongs to {record.league_id.value}, "
            f"expected {league_id.value}"
        )
    if record.fetched_at_utc >= as_of_utc:
        raise DataLeakageError(
            f"Snapshot {record.snapshot_id} fetched_at_utc "
            f"{format_utc_iso(record.fetched_at_utc)} >= as_of_utc "
            f"{format_utc_iso(as_of_utc)}"
        )
    if record.bookmaker_last_update_utc >= as_of_utc:
        raise DataLeakageError(
            f"Snapshot {record.snapshot_id} bookmaker_last_update_utc "
            f"{format_utc_iso(record.bookmaker_last_update_utc)} >= as_of_utc "
            f"{format_utc_iso(as_of_utc)}"
        )


def _build_closing_snapshot(
    *,
    rows: Sequence[OddsSnapshotRecord],
    league_id: LeagueId,
    game_id: str,
    market: MarketType,
    is_alternate: bool,
    line: float,
    tipoff_utc: datetime,
    sharp_bookmakers: Sequence[str],
) -> tuple[ClosingLineSnapshot, list[OddsSnapshotRecord]]:
    sharp_priority: dict[str, int] = {}
    for idx, key in enumerate(sharp_bookmakers):
        cleaned = key.strip().lower()
        if cleaned and cleaned not in sharp_priority:
            sharp_priority[cleaned] = idx

    sharp_candidates = [
        row for row in rows if row.bookmaker_key.lower() in sharp_priority
    ]
    if sharp_candidates:
        ref = min(
            sharp_candidates,
            key=lambda row: (
                sharp_priority[row.bookmaker_key.lower()],
                row.bookmaker_key.lower(),
            ),
        )
        closing = ClosingLineSnapshot(
            league_id=league_id,
            game_id=game_id,
            market=market,
            is_alternate=is_alternate,
            line=line,
            tipoff_utc=tipoff_utc,
            reference_source=ReferenceSource.SHARP_BOOKMAKER,
            reference_bookmaker_key=ref.bookmaker_key,
            closing_odds_a=ref.side_a_odds,
            closing_odds_b=ref.side_b_odds,
            closing_fair_prob_a=ref.fair_prob_a,
            closing_fair_prob_b=ref.fair_prob_b,
            closing_fair_odds_a=ref.fair_odds_a,
            closing_fair_odds_b=ref.fair_odds_b,
            bookmaker_last_update_utc=ref.bookmaker_last_update_utc,
            captured_at_utc=ref.fetched_at_utc,
            warnings=(),
        )
        return closing, [ref]

    mean_prob_a = math.fsum(row.fair_prob_a for row in rows) / len(rows)
    mean_prob_b = math.fsum(row.fair_prob_b for row in rows) / len(rows)
    total_prob = math.fsum((mean_prob_a, mean_prob_b))
    fair_prob_a = mean_prob_a / total_prob
    fair_prob_b = mean_prob_b / total_prob
    closing_odds_a = math.fsum(row.side_a_odds for row in rows) / len(rows)
    closing_odds_b = math.fsum(row.side_b_odds for row in rows) / len(rows)
    captured_at = max(row.fetched_at_utc for row in rows)
    last_update = max(row.bookmaker_last_update_utc for row in rows)
    warning = OddsWarning(
        code=OddsWarningCode.SHARP_BOOKMAKER_UNAVAILABLE,
        message=(
            f"No sharp bookmaker closing snapshot for {league_id.value}/{game_id} "
            f"{market.value} line {line}; using consensus mean"
        )[:500],
    )
    closing = ClosingLineSnapshot(
        league_id=league_id,
        game_id=game_id,
        market=market,
        is_alternate=is_alternate,
        line=line,
        tipoff_utc=tipoff_utc,
        reference_source=ReferenceSource.CONSENSUS,
        reference_bookmaker_key=None,
        closing_odds_a=closing_odds_a,
        closing_odds_b=closing_odds_b,
        closing_fair_prob_a=fair_prob_a,
        closing_fair_prob_b=fair_prob_b,
        closing_fair_odds_a=1.0 / fair_prob_a,
        closing_fair_odds_b=1.0 / fair_prob_b,
        bookmaker_last_update_utc=last_update,
        captured_at_utc=captured_at,
        warnings=(warning,),
    )
    return closing, list(rows)


def _latest_per_bookmaker(
    rows: Sequence[OddsSnapshotRecord],
) -> list[OddsSnapshotRecord]:
    latest: dict[str, OddsSnapshotRecord] = {}
    for row in rows:
        latest[row.bookmaker_key] = row
    return list(latest.values())


class OddsSnapshotRepository:
    """Append-only SQLite repository enforcing strict league isolation and as_of_utc."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._init_schema()

    @property
    def db_path(self) -> Path:
        """Return path to the backing SQLite database file."""
        return self._db_path

    def _init_schema(self) -> None:
        with connect_sqlite(self._db_path) as conn:
            conn.executescript(_SCHEMA_SQL)

    def save_snapshots(
        self,
        league_id: LeagueId,
        snapshots: Sequence[OddsSnapshotRecord],
    ) -> int:
        """Append immutable odds snapshots for a single league (INSERT OR IGNORE)."""
        for snap in snapshots:
            if snap.league_id is not league_id:
                raise LeagueIsolationError(
                    f"Cannot persist snapshot for {snap.league_id.value} into "
                    f"{league_id.value} batch"
                )
        if not snapshots:
            return 0

        with connect_sqlite(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                before = conn.total_changes
                for snap in snapshots:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO odds_snapshots (
                            league_id, game_id, odds_event_id, market, is_alternate,
                            line, bookmaker_key, bookmaker_title, is_sharp,
                            side_a_selection, side_a_odds, side_b_selection, side_b_odds,
                            overround, devig_method, fair_prob_a, fair_prob_b,
                            fair_odds_a, fair_odds_b, commence_time_utc,
                            bookmaker_last_update_utc, fetched_at_utc, is_closing,
                            raw_market_json
                        ) VALUES (
                            ?, ?, ?, ?, ?,
                            ?, ?, ?, ?,
                            ?, ?, ?, ?,
                            ?, ?, ?, ?,
                            ?, ?, ?,
                            ?, ?, ?,
                            ?
                        )
                        """,
                        (
                            league_id.value,
                            snap.game_id,
                            snap.odds_event_id,
                            snap.market.value,
                            1 if snap.is_alternate else 0,
                            _norm_line(snap.line),
                            snap.bookmaker_key,
                            snap.bookmaker_title,
                            1 if snap.is_sharp else 0,
                            snap.side_a_selection.value,
                            snap.side_a_odds,
                            snap.side_b_selection.value,
                            snap.side_b_odds,
                            snap.overround,
                            snap.devig_method.value,
                            snap.fair_prob_a,
                            snap.fair_prob_b,
                            snap.fair_odds_a,
                            snap.fair_odds_b,
                            format_utc_iso(snap.commence_time_utc),
                            format_utc_iso(snap.bookmaker_last_update_utc),
                            format_utc_iso(snap.fetched_at_utc),
                            1 if snap.is_closing else 0,
                            snap.raw_market_json,
                        ),
                    )
                inserted = conn.total_changes - before
                conn.execute("COMMIT")
                return inserted
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def list_snapshots(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
        game_id: str | None = None,
        market: MarketType | None = None,
        is_alternate: bool | None = None,
        line: float | None = None,
    ) -> tuple[OddsSnapshotRecord, ...]:
        """List snapshots strictly preceding as_of_utc on both fetch and update times."""
        validated_as_of = validate_as_of_utc(as_of_utc)
        cutoff_iso = format_utc_iso(validated_as_of)

        clauses = [
            "league_id = ?",
            "fetched_at_utc < ?",
            "bookmaker_last_update_utc < ?",
        ]
        params: list[str | int | float] = [league_id.value, cutoff_iso, cutoff_iso]

        if game_id is not None:
            clauses.append("game_id = ?")
            params.append(game_id)
        if market is not None:
            clauses.append("market = ?")
            params.append(market.value)
        if is_alternate is not None:
            clauses.append("is_alternate = ?")
            params.append(1 if is_alternate else 0)
        if line is not None:
            clauses.append("line = ?")
            params.append(_norm_line(line))

        sql = (
            "SELECT * FROM odds_snapshots WHERE "
            + " AND ".join(clauses)
            + " ORDER BY fetched_at_utc ASC, snapshot_id ASC"
        )
        with connect_sqlite(self._db_path) as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()

        results: list[OddsSnapshotRecord] = []
        for row in rows:
            record = _row_to_snapshot(row, league_id)
            _check_temporal_guard(
                record, league_id=league_id, as_of_utc=validated_as_of
            )
            results.append(record)
        return tuple(results)

    def get_latest_market_snapshots(
        self,
        *,
        league_id: LeagueId,
        game_id: str,
        as_of_utc: datetime,
        market: MarketType | None = None,
        is_alternate: bool | None = None,
    ) -> tuple[OddsSnapshotRecord, ...]:
        """Return latest causal snapshot per (market, is_alternate, line, bookmaker_key)."""
        records = self.list_snapshots(
            league_id=league_id,
            as_of_utc=as_of_utc,
            game_id=game_id,
            market=market,
            is_alternate=is_alternate,
        )
        latest: dict[tuple[MarketType, bool, float, str], OddsSnapshotRecord] = {}
        for record in records:
            key = (record.market, record.is_alternate, record.line, record.bookmaker_key)
            latest[key] = record
        ordered = sorted(
            latest.values(),
            key=lambda r: (
                r.market.value,
                r.is_alternate,
                r.line,
                not r.is_sharp,
                r.bookmaker_key,
            ),
        )
        return tuple(ordered)

    def get_snapshot_by_id(
        self,
        *,
        league_id: LeagueId,
        snapshot_id: int,
        as_of_utc: datetime,
    ) -> OddsSnapshotRecord | None:
        """Fetch one snapshot by ID; raise DataLeakageError if timestamp >= as_of_utc."""
        validated_as_of = validate_as_of_utc(as_of_utc)
        with connect_sqlite(self._db_path) as conn:
            row = conn.execute(
                "SELECT * FROM odds_snapshots WHERE snapshot_id = ? AND league_id = ?",
                (snapshot_id, league_id.value),
            ).fetchone()
        if row is None:
            return None
        record = _row_to_snapshot(row, league_id)
        _check_temporal_guard(record, league_id=league_id, as_of_utc=validated_as_of)
        return record

    def capture_closing_line(
        self,
        *,
        league_id: LeagueId,
        game_id: str,
        tipoff_utc: datetime,
        as_of_utc: datetime,
        market: MarketType,
        line: float,
        is_alternate: bool = False,
        sharp_bookmakers: Sequence[str] = DEFAULT_SHARP_BOOKMAKERS,
    ) -> ClosingLineSnapshot | None:
        """Freeze and return pre-tipoff closing odds inside [tipoff - 30m, tipoff)."""
        validated_as_of = validate_as_of_utc(as_of_utc)
        validated_tipoff = validate_as_of_utc(tipoff_utc)
        if validated_as_of < validated_tipoff:
            raise DataLeakageError(
                f"Cannot capture closing line before tipoff: as_of_utc "
                f"{format_utc_iso(validated_as_of)} < tipoff_utc "
                f"{format_utc_iso(validated_tipoff)}"
            )

        norm_line = _norm_line(line)
        is_alt_int = 1 if is_alternate else 0
        window_start = validated_tipoff - CLOSING_WINDOW
        start_iso = format_utc_iso(window_start)
        tipoff_iso = format_utc_iso(validated_tipoff)

        with connect_sqlite(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                frozen_rows = conn.execute(
                    """
                    SELECT * FROM odds_snapshots
                    WHERE league_id = ?
                      AND game_id = ?
                      AND market = ?
                      AND is_alternate = ?
                      AND line = ?
                      AND is_closing = 1
                    ORDER BY fetched_at_utc ASC, snapshot_id ASC
                    """,
                    (league_id.value, game_id, market.value, is_alt_int, norm_line),
                ).fetchall()
                if frozen_rows:
                    frozen_records = [
                        _row_to_snapshot(row, league_id) for row in frozen_rows
                    ]
                    for record in frozen_records:
                        _check_temporal_guard(
                            record,
                            league_id=league_id,
                            as_of_utc=validated_tipoff,
                        )
                    closing, _ = _build_closing_snapshot(
                        rows=_latest_per_bookmaker(frozen_records),
                        league_id=league_id,
                        game_id=game_id,
                        market=market,
                        is_alternate=is_alternate,
                        line=norm_line,
                        tipoff_utc=validated_tipoff,
                        sharp_bookmakers=sharp_bookmakers,
                    )
                    conn.execute("COMMIT")
                    return closing

                candidate_rows = conn.execute(
                    """
                    SELECT * FROM odds_snapshots
                    WHERE league_id = ?
                      AND game_id = ?
                      AND market = ?
                      AND is_alternate = ?
                      AND line = ?
                      AND fetched_at_utc >= ?
                      AND fetched_at_utc < ?
                      AND bookmaker_last_update_utc < ?
                    ORDER BY fetched_at_utc ASC, snapshot_id ASC
                    """,
                    (
                        league_id.value,
                        game_id,
                        market.value,
                        is_alt_int,
                        norm_line,
                        start_iso,
                        tipoff_iso,
                        tipoff_iso,
                    ),
                ).fetchall()
                if not candidate_rows:
                    conn.execute("COMMIT")
                    return None

                records = [_row_to_snapshot(row, league_id) for row in candidate_rows]
                eligible: list[OddsSnapshotRecord] = []
                for record in records:
                    _check_temporal_guard(
                        record, league_id=league_id, as_of_utc=validated_tipoff
                    )
                    if record.fetched_at_utc >= window_start:
                        eligible.append(record)
                if not eligible:
                    conn.execute("COMMIT")
                    return None

                closing, selected_rows = _build_closing_snapshot(
                    rows=_latest_per_bookmaker(eligible),
                    league_id=league_id,
                    game_id=game_id,
                    market=market,
                    is_alternate=is_alternate,
                    line=norm_line,
                    tipoff_utc=validated_tipoff,
                    sharp_bookmakers=sharp_bookmakers,
                )
                selected_ids = [
                    row.snapshot_id
                    for row in selected_rows
                    if row.snapshot_id is not None
                ]
                placeholders = ", ".join("?" for _ in selected_ids)
                conn.execute(
                    f"UPDATE odds_snapshots SET is_closing = 1 "
                    f"WHERE league_id = ? AND snapshot_id IN ({placeholders})",
                    (league_id.value, *selected_ids),
                )
                conn.execute("COMMIT")
                return closing
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def get_closing_line(
        self,
        *,
        league_id: LeagueId,
        game_id: str,
        tipoff_utc: datetime,
        as_of_utc: datetime,
        market: MarketType,
        line: float,
        is_alternate: bool = False,
        sharp_bookmakers: Sequence[str] = DEFAULT_SHARP_BOOKMAKERS,
    ) -> ClosingLineSnapshot | None:
        """Read an already frozen closing line snapshot without mutating state."""
        validated_as_of = validate_as_of_utc(as_of_utc)
        validated_tipoff = validate_as_of_utc(tipoff_utc)
        if validated_as_of < validated_tipoff:
            raise DataLeakageError(
                f"Cannot read closing line before tipoff: as_of_utc "
                f"{format_utc_iso(validated_as_of)} < tipoff_utc "
                f"{format_utc_iso(validated_tipoff)}"
            )

        norm_line = _norm_line(line)
        with connect_sqlite(self._db_path) as conn:
            rows = conn.execute(
                """
                SELECT * FROM odds_snapshots
                WHERE league_id = ?
                  AND game_id = ?
                  AND market = ?
                  AND is_alternate = ?
                  AND line = ?
                  AND is_closing = 1
                ORDER BY fetched_at_utc ASC, snapshot_id ASC
                """,
                (
                    league_id.value,
                    game_id,
                    market.value,
                    1 if is_alternate else 0,
                    norm_line,
                ),
            ).fetchall()
        if not rows:
            return None

        records = [_row_to_snapshot(row, league_id) for row in rows]
        for record in records:
            _check_temporal_guard(
                record, league_id=league_id, as_of_utc=validated_tipoff
            )
        closing, _ = _build_closing_snapshot(
            rows=_latest_per_bookmaker(records),
            league_id=league_id,
            game_id=game_id,
            market=market,
            is_alternate=is_alternate,
            line=norm_line,
            tipoff_utc=validated_tipoff,
            sharp_bookmakers=sharp_bookmakers,
        )
        return closing


__all__ = [
    "OddsSnapshotRepository",
    "snapshots_from_matched_game",
]
