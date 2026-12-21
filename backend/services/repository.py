"""Append-only SQLite paper trading ledger protected by immutability triggers."""

from datetime import datetime
import json
from pathlib import Path
import sqlite3

from backend.adapters.clock import format_utc_iso, parse_utc_iso, validate_as_of_utc
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import connect_sqlite
from backend.core_math import CircuitBreaker, MarketType, Selection
from backend.gemini.contracts import SignalVerdict
from backend.leagues import LeagueId
from backend.odds import OddsSnapshotRepository
from backend.services.contracts import (
    CalibrationReviewRecord,
    LeagueMetricsReport,
    ManualGeminiAuditRecord,
    SettlementOutcome,
    SignalRecord,
    SignalStatus,
)
from backend.services.exceptions import (
    InvalidSettlementError,
    LeagueIsolationError,
    SignalAlreadySettledError,
    SignalImmutabilityError,
    SignalNotFoundError,
)
from backend.services.metrics import (
    compute_daily_exposure_fraction,
    compute_equity_and_drawdown,
    compute_league_metrics_report,
)
from backend.services.settlement import (
    compute_clv_pct,
    consensus_line_from_selection,
    settle_signal_outcome,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS paper_trading_signals (
    signal_id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    game_id TEXT NOT NULL,
    odds_event_id TEXT NOT NULL,
    as_of_utc TEXT NOT NULL,
    usage_date_utc TEXT NOT NULL,
    tipoff_utc TEXT NOT NULL,
    market TEXT NOT NULL CHECK (market IN ('spread', 'total')),
    is_alternate INTEGER NOT NULL CHECK (is_alternate IN (0, 1)),
    selection TEXT NOT NULL CHECK (selection IN ('home', 'away', 'over', 'under')),
    line REAL NOT NULL,
    bookmaker_key TEXT NOT NULL,
    decimal_odds REAL NOT NULL CHECK (decimal_odds > 1.0),
    model_version TEXT NOT NULL,
    features_json TEXT NOT NULL,
    raw_odds_json TEXT NOT NULL,
    fair_odds REAL,
    model_prob REAL,
    market_fair_prob REAL NOT NULL CHECK (market_fair_prob > 0.0 AND market_fair_prob < 1.0),
    ev_pct REAL NOT NULL,
    recommended_stake_pct REAL NOT NULL CHECK (recommended_stake_pct >= 0.0 AND recommended_stake_pct <= 2.0),
    stake_pct REAL NOT NULL CHECK (stake_pct >= 0.0 AND stake_pct <= 2.0),
    breakers_json TEXT NOT NULL,
    gemini_json TEXT,
    verdict TEXT NOT NULL CHECK (verdict IN ('APROBAR', 'REVISION_MANUAL', 'DESCARTAR')),
    closing_odds REAL CHECK (closing_odds IS NULL OR closing_odds > 1.0),
    closing_fair_odds REAL CHECK (closing_fair_odds IS NULL OR closing_fair_odds > 1.0),
    clv_pct REAL,
    home_score INTEGER,
    away_score INTEGER,
    settlement_outcome TEXT CHECK (
        settlement_outcome IS NULL
        OR settlement_outcome IN ('win', 'half_win', 'push', 'half_loss', 'loss')
    ),
    pnl_units REAL,
    settled_at_utc TEXT
);

CREATE INDEX IF NOT EXISTS idx_pt_signals_league_date
    ON paper_trading_signals (league_id, usage_date_utc, verdict);

CREATE INDEX IF NOT EXISTS idx_pt_signals_league_settled
    ON paper_trading_signals (league_id, settled_at_utc, signal_id);

CREATE TRIGGER IF NOT EXISTS trg_pt_signals_no_delete
BEFORE DELETE ON paper_trading_signals
BEGIN
    SELECT RAISE(ABORT, 'paper_trading_signals is append-only; deletes are forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_pt_signals_immutable_snapshot
BEFORE UPDATE ON paper_trading_signals
WHEN OLD.settled_at_utc IS NOT NULL
  OR NEW.signal_id IS NOT OLD.signal_id
  OR NEW.league_id IS NOT OLD.league_id
  OR NEW.game_id IS NOT OLD.game_id
  OR NEW.odds_event_id IS NOT OLD.odds_event_id
  OR NEW.as_of_utc IS NOT OLD.as_of_utc
  OR NEW.usage_date_utc IS NOT OLD.usage_date_utc
  OR NEW.tipoff_utc IS NOT OLD.tipoff_utc
  OR NEW.market IS NOT OLD.market
  OR NEW.is_alternate IS NOT OLD.is_alternate
  OR NEW.selection IS NOT OLD.selection
  OR NEW.line IS NOT OLD.line
  OR NEW.bookmaker_key IS NOT OLD.bookmaker_key
  OR NEW.decimal_odds IS NOT OLD.decimal_odds
  OR NEW.model_version IS NOT OLD.model_version
  OR NEW.features_json IS NOT OLD.features_json
  OR NEW.raw_odds_json IS NOT OLD.raw_odds_json
  OR NEW.fair_odds IS NOT OLD.fair_odds
  OR NEW.model_prob IS NOT OLD.model_prob
  OR NEW.market_fair_prob IS NOT OLD.market_fair_prob
  OR NEW.ev_pct IS NOT OLD.ev_pct
  OR NEW.recommended_stake_pct IS NOT OLD.recommended_stake_pct
  OR NEW.stake_pct IS NOT OLD.stake_pct
  OR NEW.breakers_json IS NOT OLD.breakers_json
  OR NEW.gemini_json IS NOT OLD.gemini_json
  OR NEW.verdict IS NOT OLD.verdict
BEGIN
    SELECT RAISE(ABORT, 'paper_trading_signals snapshot fields are immutable and settle once');
END;

CREATE TABLE IF NOT EXISTS manual_gemini_audits (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    game_id TEXT NOT NULL,
    signal_id INTEGER,
    as_of_utc TEXT NOT NULL,
    math_passed INTEGER NOT NULL CHECK (math_passed IN (0, 1)),
    manual_override INTEGER NOT NULL CHECK (manual_override IN (0, 1)),
    gemini_json TEXT,
    verdict TEXT NOT NULL CHECK (verdict IN ('APROBAR', 'REVISION_MANUAL', 'DESCARTAR')),
    warnings_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    FOREIGN KEY (signal_id) REFERENCES paper_trading_signals(signal_id)
);

CREATE TABLE IF NOT EXISTS league_calibration_reviews (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
    league_id TEXT NOT NULL,
    reviewer_note TEXT NOT NULL,
    calibration_reviewed INTEGER NOT NULL CHECK (calibration_reviewed IN (0, 1)),
    reviewed_at_utc TEXT NOT NULL
);
"""


def _norm_zero(value: float) -> float:
    return 0.0 if value == 0.0 else value


def _row_to_signal(row: sqlite3.Row, expected_league: LeagueId) -> SignalRecord:
    row_league = LeagueId(str(row["league_id"]))
    if row_league is not expected_league:
        raise LeagueIsolationError(
            f"Signal {row['signal_id']} belongs to {row_league.value}, "
            f"expected {expected_league.value}"
        )
    raw_breakers: object = json.loads(str(row["breakers_json"]))
    breakers = (
        tuple(CircuitBreaker(str(item)) for item in raw_breakers)
        if isinstance(raw_breakers, list)
        else ()
    )
    outcome_raw = row["settlement_outcome"]
    settled_raw = row["settled_at_utc"]
    return SignalRecord(
        signal_id=int(row["signal_id"]),
        league_id=row_league,
        game_id=str(row["game_id"]),
        odds_event_id=str(row["odds_event_id"]),
        as_of_utc=parse_utc_iso(str(row["as_of_utc"])),
        usage_date_utc=str(row["usage_date_utc"]),
        tipoff_utc=parse_utc_iso(str(row["tipoff_utc"])),
        market=MarketType(str(row["market"])),
        is_alternate=bool(int(row["is_alternate"])),
        selection=Selection(str(row["selection"])),
        line=_norm_zero(float(row["line"])),
        bookmaker_key=str(row["bookmaker_key"]),
        decimal_odds=float(row["decimal_odds"]),
        model_version=str(row["model_version"]),
        features_json=str(row["features_json"]),
        raw_odds_json=str(row["raw_odds_json"]),
        fair_odds=float(row["fair_odds"]) if row["fair_odds"] is not None else None,
        model_prob=float(row["model_prob"]) if row["model_prob"] is not None else None,
        market_fair_prob=float(row["market_fair_prob"]),
        ev_pct=float(row["ev_pct"]),
        recommended_stake_pct=float(row["recommended_stake_pct"]),
        stake_pct=float(row["stake_pct"]),
        breakers=breakers,
        gemini_json=str(row["gemini_json"]) if row["gemini_json"] is not None else None,
        verdict=SignalVerdict(str(row["verdict"])),
        closing_odds=float(row["closing_odds"]) if row["closing_odds"] is not None else None,
        closing_fair_odds=(
            float(row["closing_fair_odds"])
            if row["closing_fair_odds"] is not None
            else None
        ),
        clv_pct=float(row["clv_pct"]) if row["clv_pct"] is not None else None,
        home_score=int(row["home_score"]) if row["home_score"] is not None else None,
        away_score=int(row["away_score"]) if row["away_score"] is not None else None,
        settlement_outcome=(
            SettlementOutcome(str(outcome_raw)) if outcome_raw is not None else None
        ),
        pnl_units=float(row["pnl_units"]) if row["pnl_units"] is not None else None,
        settled_at_utc=parse_utc_iso(str(settled_raw)) if settled_raw is not None else None,
    )


def _row_to_manual_audit(row: sqlite3.Row) -> ManualGeminiAuditRecord:
    return ManualGeminiAuditRecord(
        audit_id=int(row["audit_id"]),
        league_id=LeagueId(str(row["league_id"])),
        game_id=str(row["game_id"]),
        signal_id=int(row["signal_id"]) if row["signal_id"] is not None else None,
        as_of_utc=parse_utc_iso(str(row["as_of_utc"])),
        math_passed=bool(int(row["math_passed"])),
        manual_override=bool(int(row["manual_override"])),
        gemini_json=str(row["gemini_json"]) if row["gemini_json"] is not None else None,
        verdict=SignalVerdict(str(row["verdict"])),
        warnings_json=str(row["warnings_json"]),
        created_at_utc=parse_utc_iso(str(row["created_at_utc"])),
    )


def _row_to_calibration_review(row: sqlite3.Row) -> CalibrationReviewRecord:
    return CalibrationReviewRecord(
        review_id=int(row["review_id"]),
        league_id=LeagueId(str(row["league_id"])),
        reviewer_note=str(row["reviewer_note"]),
        calibration_reviewed=bool(int(row["calibration_reviewed"])),
        reviewed_at_utc=parse_utc_iso(str(row["reviewed_at_utc"])),
    )


def _mask_future_settlement(record: SignalRecord, cutoff: datetime) -> SignalRecord:
    if record.settled_at_utc is not None and record.settled_at_utc >= cutoff:
        return record.model_copy(
            update={
                "closing_odds": None,
                "closing_fair_odds": None,
                "clv_pct": None,
                "home_score": None,
                "away_score": None,
                "settlement_outcome": None,
                "pnl_units": None,
                "settled_at_utc": None,
            }
        )
    return record


class PaperTradingRepository:
    """Append-only SQLite ledger for paper trading signals, audits, and reviews."""

    def __init__(
        self,
        db_path: Path,
        *,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self._db_path = db_path
        self._redactor = SecretRedactor() if redactor is None else redactor
        self._init_schema()

    @property
    def db_path(self) -> Path:
        """Return path to the backing SQLite database file."""
        return self._db_path

    def _init_schema(self) -> None:
        with connect_sqlite(self._db_path) as conn:
            conn.executescript(_SCHEMA_SQL)

    def insert_signal(self, league_id: LeagueId, record: SignalRecord) -> SignalRecord:
        """Insert a brand-new unsettled immutable snapshot strictly for league_id."""
        if record.league_id is not league_id:
            raise LeagueIsolationError(
                f"Cannot insert {record.league_id.value} signal into {league_id.value}"
            )
        if record.settled_at_utc is not None:
            raise InvalidSettlementError(
                "New paper trading signal must be inserted unsettled"
            )

        safe_raw_odds = self._redactor.sanitize(record.raw_odds_json)
        safe_gemini = (
            self._redactor.sanitize(record.gemini_json)
            if record.gemini_json is not None
            else None
        )
        breakers_json = json.dumps(
            [breaker.value for breaker in record.breakers],
            separators=(",", ":"),
        )
        with connect_sqlite(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = conn.execute(
                    """
                    INSERT INTO paper_trading_signals (
                        league_id, game_id, odds_event_id, as_of_utc, usage_date_utc,
                        tipoff_utc, market, is_alternate, selection, line,
                        bookmaker_key, decimal_odds, model_version, features_json,
                        raw_odds_json, fair_odds, model_prob, market_fair_prob,
                        ev_pct, recommended_stake_pct, stake_pct, breakers_json,
                        gemini_json, verdict
                    ) VALUES (
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?
                    )
                    """,
                    (
                        league_id.value,
                        record.game_id,
                        record.odds_event_id,
                        format_utc_iso(record.as_of_utc),
                        record.usage_date_utc,
                        format_utc_iso(record.tipoff_utc),
                        record.market.value,
                        1 if record.is_alternate else 0,
                        record.selection.value,
                        _norm_zero(record.line),
                        record.bookmaker_key,
                        record.decimal_odds,
                        record.model_version,
                        record.features_json,
                        safe_raw_odds,
                        record.fair_odds,
                        record.model_prob,
                        record.market_fair_prob,
                        record.ev_pct,
                        record.recommended_stake_pct,
                        record.stake_pct,
                        breakers_json,
                        safe_gemini,
                        record.verdict.value,
                    ),
                )
                last_id = cursor.lastrowid
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

        return record.model_copy(
            update={
                "signal_id": int(last_id) if last_id is not None else None,
                "raw_odds_json": safe_raw_odds,
                "gemini_json": safe_gemini,
                "line": _norm_zero(record.line),
            }
        )

    def get_signal_by_id(self, league_id: LeagueId, signal_id: int) -> SignalRecord:
        """Load one signal by ID, enforcing strict league isolation."""
        with connect_sqlite(self._db_path) as conn:
            row = conn.execute(
                "SELECT * FROM paper_trading_signals WHERE signal_id = ?",
                (signal_id,),
            ).fetchone()
        if row is None:
            raise SignalNotFoundError(
                f"Signal {signal_id} not found for league {league_id.value}"
            )
        return _row_to_signal(row, league_id)

    def _load_all_league_signals(self, league_id: LeagueId) -> list[SignalRecord]:
        with connect_sqlite(self._db_path) as conn:
            rows = conn.execute(
                """
                SELECT * FROM paper_trading_signals
                WHERE league_id = ?
                ORDER BY as_of_utc DESC, signal_id DESC
                """,
                (league_id.value,),
            ).fetchall()
        return [_row_to_signal(row, league_id) for row in rows]

    def list_signals(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
        status: SignalStatus | None = None,
        verdict: SignalVerdict | None = None,
        game_id: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[SignalRecord, ...]:
        """List immutable signals created up to as_of_utc with causal settlement masking."""
        cutoff = validate_as_of_utc(as_of_utc)
        cutoff_iso = format_utc_iso(cutoff)
        clauses = ["league_id = ?", "as_of_utc <= ?"]
        params: list[str] = [league_id.value, cutoff_iso]
        if verdict is not None:
            clauses.append("verdict = ?")
            params.append(verdict.value)
        if game_id is not None:
            clauses.append("game_id = ?")
            params.append(game_id)

        sql = (
            "SELECT * FROM paper_trading_signals WHERE "
            + " AND ".join(clauses)
            + " ORDER BY as_of_utc DESC, signal_id DESC"
        )
        with connect_sqlite(self._db_path) as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()

        filtered: list[SignalRecord] = []
        for row in rows:
            masked = _mask_future_settlement(_row_to_signal(row, league_id), cutoff)
            if status is SignalStatus.OPEN and masked.settled_at_utc is not None:
                continue
            if status is SignalStatus.SETTLED and masked.settled_at_utc is None:
                continue
            filtered.append(masked)

        return tuple(filtered[offset : offset + limit])

    def settle_signal(
        self,
        *,
        league_id: LeagueId,
        signal_id: int,
        home_score: int,
        away_score: int,
        settled_at_utc: datetime,
        odds_repo: OddsSnapshotRepository | None = None,
        closing_odds: float | None = None,
        closing_fair_odds: float | None = None,
    ) -> SignalRecord:
        """Perform the single allowed closing/settlement write on an open signal."""
        validated_settled = validate_as_of_utc(settled_at_utc)
        existing = self.get_signal_by_id(league_id, signal_id)
        if existing.settled_at_utc is not None:
            raise SignalAlreadySettledError(
                f"Signal {signal_id} in {league_id.value} is already settled"
            )
        if validated_settled < existing.tipoff_utc:
            raise InvalidSettlementError(
                f"Cannot settle signal {signal_id} before tipoff: "
                f"{format_utc_iso(validated_settled)} < {format_utc_iso(existing.tipoff_utc)}"
            )

        calc = settle_signal_outcome(
            market=existing.market,
            selection=existing.selection,
            line=existing.line,
            decimal_odds=existing.decimal_odds,
            stake_pct=existing.stake_pct,
            home_score=home_score,
            away_score=away_score,
        )

        resolved_closing_odds = closing_odds
        resolved_closing_fair = closing_fair_odds
        if (
            resolved_closing_odds is None
            and resolved_closing_fair is None
            and odds_repo is not None
        ):
            consensus_line = consensus_line_from_selection(
                existing.market, existing.selection, existing.line
            )
            closing_snap = odds_repo.capture_closing_line(
                league_id=league_id,
                game_id=existing.game_id,
                tipoff_utc=existing.tipoff_utc,
                as_of_utc=validated_settled,
                market=existing.market,
                line=consensus_line,
                is_alternate=existing.is_alternate,
            )
            if closing_snap is not None:
                if existing.selection in (Selection.HOME, Selection.OVER):
                    resolved_closing_odds = closing_snap.closing_odds_a
                    resolved_closing_fair = closing_snap.closing_fair_odds_a
                else:
                    resolved_closing_odds = closing_snap.closing_odds_b
                    resolved_closing_fair = closing_snap.closing_fair_odds_b

        clv_pct = (
            compute_clv_pct(
                decimal_odds=existing.decimal_odds,
                closing_fair_odds=resolved_closing_fair,
            )
            if resolved_closing_fair is not None
            else None
        )

        with connect_sqlite(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                current_row = conn.execute(
                    "SELECT settled_at_utc, league_id FROM paper_trading_signals WHERE signal_id = ?",
                    (signal_id,),
                ).fetchone()
                if current_row is None:
                    raise SignalNotFoundError(
                        f"Signal {signal_id} not found for league {league_id.value}"
                    )
                if str(current_row["league_id"]) != league_id.value:
                    raise LeagueIsolationError(
                        f"Signal {signal_id} does not belong to {league_id.value}"
                    )
                if current_row["settled_at_utc"] is not None:
                    raise SignalAlreadySettledError(
                        f"Signal {signal_id} in {league_id.value} is already settled"
                    )
                conn.execute(
                    """
                    UPDATE paper_trading_signals
                    SET closing_odds = ?,
                        closing_fair_odds = ?,
                        clv_pct = ?,
                        home_score = ?,
                        away_score = ?,
                        settlement_outcome = ?,
                        pnl_units = ?,
                        settled_at_utc = ?
                    WHERE signal_id = ? AND league_id = ?
                    """,
                    (
                        resolved_closing_odds,
                        resolved_closing_fair,
                        clv_pct,
                        home_score,
                        away_score,
                        calc.outcome.value,
                        calc.pnl_units,
                        format_utc_iso(validated_settled),
                        signal_id,
                        league_id.value,
                    ),
                )
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as exc:
                conn.execute("ROLLBACK")
                raise SignalImmutabilityError(
                    f"SQLite trigger blocked update on signal {signal_id}: {exc}"
                ) from exc
            except BaseException:
                conn.execute("ROLLBACK")
                raise

        return self.get_signal_by_id(league_id, signal_id)

    def record_manual_gemini_audit(
        self,
        record: ManualGeminiAuditRecord,
    ) -> ManualGeminiAuditRecord:
        """Append a manual Gemini audit without modifying any signal snapshot."""
        safe_gemini = (
            self._redactor.sanitize(record.gemini_json)
            if record.gemini_json is not None
            else None
        )
        safe_warnings = self._redactor.sanitize(record.warnings_json)
        with connect_sqlite(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if record.signal_id is not None:
                    sig_row = conn.execute(
                        "SELECT league_id FROM paper_trading_signals WHERE signal_id = ?",
                        (record.signal_id,),
                    ).fetchone()
                    if sig_row is None:
                        raise SignalNotFoundError(
                            f"Signal {record.signal_id} not found for manual audit"
                        )
                    if str(sig_row["league_id"]) != record.league_id.value:
                        raise LeagueIsolationError(
                            f"Signal {record.signal_id} does not belong to "
                            f"{record.league_id.value}"
                        )
                cursor = conn.execute(
                    """
                    INSERT INTO manual_gemini_audits (
                        league_id, game_id, signal_id, as_of_utc,
                        math_passed, manual_override, gemini_json,
                        verdict, warnings_json, created_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.league_id.value,
                        record.game_id,
                        record.signal_id,
                        format_utc_iso(record.as_of_utc),
                        1 if record.math_passed else 0,
                        1 if record.manual_override else 0,
                        safe_gemini,
                        record.verdict.value,
                        safe_warnings,
                        format_utc_iso(record.created_at_utc),
                    ),
                )
                last_id = cursor.lastrowid
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

        return record.model_copy(
            update={
                "audit_id": int(last_id) if last_id is not None else None,
                "gemini_json": safe_gemini,
                "warnings_json": safe_warnings,
            }
        )

    def list_manual_gemini_audits(
        self,
        *,
        league_id: LeagueId,
        game_id: str | None = None,
    ) -> tuple[ManualGeminiAuditRecord, ...]:
        """List append-only manual Gemini audits for one league."""
        clauses = ["league_id = ?"]
        params: list[str] = [league_id.value]
        if game_id is not None:
            clauses.append("game_id = ?")
            params.append(game_id)
        sql = (
            "SELECT * FROM manual_gemini_audits WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at_utc DESC, audit_id DESC"
        )
        with connect_sqlite(self._db_path) as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return tuple(_row_to_manual_audit(row) for row in rows)

    def record_calibration_review(
        self,
        record: CalibrationReviewRecord,
    ) -> CalibrationReviewRecord:
        """Append a human calibration review decision for one league."""
        safe_note = self._redactor.sanitize(record.reviewer_note)
        with connect_sqlite(self._db_path) as conn:
            cursor = conn.execute(
                """
                INSERT INTO league_calibration_reviews (
                    league_id, reviewer_note, calibration_reviewed, reviewed_at_utc
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    record.league_id.value,
                    safe_note,
                    1 if record.calibration_reviewed else 0,
                    format_utc_iso(record.reviewed_at_utc),
                ),
            )
            last_id = cursor.lastrowid
        return record.model_copy(
            update={
                "review_id": int(last_id) if last_id is not None else None,
                "reviewer_note": safe_note,
            }
        )

    def get_latest_calibration_review(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
    ) -> CalibrationReviewRecord | None:
        """Return latest human calibration review strictly before as_of_utc."""
        cutoff = validate_as_of_utc(as_of_utc)
        with connect_sqlite(self._db_path) as conn:
            row = conn.execute(
                """
                SELECT * FROM league_calibration_reviews
                WHERE league_id = ? AND reviewed_at_utc < ?
                ORDER BY reviewed_at_utc DESC, review_id DESC
                LIMIT 1
                """,
                (league_id.value, format_utc_iso(cutoff)),
            ).fetchone()
        if row is None:
            return None
        return _row_to_calibration_review(row)

    def get_current_drawdown_fraction(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
    ) -> float:
        """Return realized league drawdown strictly before as_of_utc."""
        signals = self._load_all_league_signals(league_id)
        _, _, current_dd, _ = compute_equity_and_drawdown(league_id, signals, as_of_utc)
        return current_dd

    def get_daily_exposure_used_fraction(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
    ) -> float:
        """Return approved stake fraction already committed on as_of_utc UTC date."""
        signals = self._load_all_league_signals(league_id)
        return compute_daily_exposure_fraction(league_id, signals, as_of_utc)

    def build_metrics_report(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
    ) -> LeagueMetricsReport:
        """Compute full isolated metrics and Go-Live Gate status for one league."""
        cutoff = validate_as_of_utc(as_of_utc)
        signals = self._load_all_league_signals(league_id)
        latest_review = self.get_latest_calibration_review(
            league_id=league_id, as_of_utc=cutoff
        )
        cal_reviewed = (
            latest_review.calibration_reviewed if latest_review is not None else False
        )
        return compute_league_metrics_report(
            league_id=league_id,
            signals=signals,
            as_of_utc=cutoff,
            calibration_reviewed=cal_reviewed,
        )


__all__ = ["PaperTradingRepository"]
