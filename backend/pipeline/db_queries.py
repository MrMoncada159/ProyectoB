"""Read-only SQLite queries over games and team_box_scores without modifying Spec 03."""

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
import sqlite3

from pydantic import ValidationError

from backend.adapters.clock import format_utc_iso, parse_utc_iso, validate_as_of_utc
from backend.adapters.exceptions import AdapterValidationError, LeagueIsolationError
from backend.adapters.sqlite_store import connect_sqlite
from backend.adapters.stats_contracts import GameRecord, GameStatus
from backend.leagues import LeagueId


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _row_to_game(row: sqlite3.Row) -> GameRecord:
    return GameRecord(
        league_id=LeagueId(str(row["league_id"])),
        game_id=str(row["game_id"]),
        season=str(row["season"]),
        tipoff_utc=parse_utc_iso(str(row["tipoff_utc"])),
        status=GameStatus(str(row["status"])),
        home_team_id=str(row["home_team_id"]),
        home_team_name=str(row["home_team_name"]),
        away_team_id=str(row["away_team_id"]),
        away_team_name=str(row["away_team_name"]),
        is_neutral_site=bool(int(row["is_neutral_site"])),
        home_score=int(row["home_score"]) if row["home_score"] is not None else None,
        away_score=int(row["away_score"]) if row["away_score"] is not None else None,
        overtime_periods=int(row["overtime_periods"]),
        updated_at_utc=parse_utc_iso(str(row["updated_at_utc"])),
    )


def list_scheduled_games(
    *,
    db_path: Path,
    league_id: LeagueId,
    not_before_utc: datetime,
) -> tuple[GameRecord, ...]:
    """Return scheduled games strictly isolated to league_id with tipoff_utc >= not_before_utc."""
    validated_cutoff = validate_as_of_utc(not_before_utc)
    if not db_path.is_file():
        return ()
    cutoff_iso = format_utc_iso(validated_cutoff)
    with connect_sqlite(db_path) as conn:
        if not _table_exists(conn, "games"):
            return ()
        rows = conn.execute(
            """
            SELECT
                league_id, game_id, season, tipoff_utc, status,
                home_team_id, home_team_name, away_team_id, away_team_name,
                is_neutral_site, home_score, away_score, overtime_periods,
                updated_at_utc
            FROM games
            WHERE league_id = ?
              AND status = ?
              AND tipoff_utc >= ?
            ORDER BY tipoff_utc ASC, game_id ASC
            """,
            (league_id.value, GameStatus.SCHEDULED.value, cutoff_iso),
        ).fetchall()

    results: list[GameRecord] = []
    for row in rows:
        game = _row_to_game(row)
        if game.league_id is not league_id:
            raise LeagueIsolationError(
                f"Cross-league scheduled game {game.game_id!r}: "
                f"{game.league_id.value!r} != {league_id.value!r}"
            )
        if game.status is not GameStatus.SCHEDULED or game.tipoff_utc < validated_cutoff:
            raise AdapterValidationError(
                f"Unexpected non-scheduled or past game returned for {game.game_id!r}"
            )
        results.append(game)
    return tuple(results)


def list_games_for_season(
    *,
    db_path: Path,
    league_id: LeagueId,
    season: str,
) -> tuple[GameRecord, ...]:
    """Return all stored games for a league and season ordered chronologically."""
    if not db_path.is_file():
        return ()
    with connect_sqlite(db_path) as conn:
        if not _table_exists(conn, "games"):
            return ()
        rows = conn.execute(
            """
            SELECT
                league_id, game_id, season, tipoff_utc, status,
                home_team_id, home_team_name, away_team_id, away_team_name,
                is_neutral_site, home_score, away_score, overtime_periods,
                updated_at_utc
            FROM games
            WHERE league_id = ? AND season = ?
            ORDER BY tipoff_utc ASC, game_id ASC
            """,
            (league_id.value, season),
        ).fetchall()

    return tuple(_row_to_game(row) for row in rows)


def list_final_games_missing_box_scores(
    *,
    db_path: Path,
    league_id: LeagueId,
    season: str,
    limit: int | None = None,
) -> tuple[GameRecord, ...]:
    """Return FINAL games for (league_id, season) that have fewer than 2 box scores."""
    if limit is not None and limit <= 0:
        raise AdapterValidationError(f"limit must be > 0, got {limit}")
    if not db_path.is_file():
        return ()
    with connect_sqlite(db_path) as conn:
        if not _table_exists(conn, "games"):
            return ()
        has_boxes = _table_exists(conn, "team_box_scores")
        if has_boxes:
            base_sql = """
                SELECT
                    g.league_id, g.game_id, g.season, g.tipoff_utc, g.status,
                    g.home_team_id, g.home_team_name, g.away_team_id, g.away_team_name,
                    g.is_neutral_site, g.home_score, g.away_score, g.overtime_periods,
                    g.updated_at_utc
                FROM games g
                LEFT JOIN (
                    SELECT league_id, game_id, COUNT(*) AS box_cnt
                    FROM team_box_scores
                    GROUP BY league_id, game_id
                ) b ON b.league_id = g.league_id AND b.game_id = g.game_id
                WHERE g.league_id = ?
                  AND g.season = ?
                  AND g.status = ?
                  AND COALESCE(b.box_cnt, 0) < 2
                ORDER BY g.tipoff_utc ASC, g.game_id ASC
            """
        else:
            base_sql = """
                SELECT
                    league_id, game_id, season, tipoff_utc, status,
                    home_team_id, home_team_name, away_team_id, away_team_name,
                    is_neutral_site, home_score, away_score, overtime_periods,
                    updated_at_utc
                FROM games
                WHERE league_id = ?
                  AND season = ?
                  AND status = ?
                ORDER BY tipoff_utc ASC, game_id ASC
            """
        params: list[str | int] = [league_id.value, season, GameStatus.FINAL.value]
        if limit is not None:
            base_sql += " LIMIT ?"
            params.append(limit)
        rows = conn.execute(base_sql, tuple(params)).fetchall()

    return tuple(_row_to_game(row) for row in rows)


def list_completed_game_ids_with_box_scores(
    *,
    db_path: Path,
    league_id: LeagueId,
    season: str | None = None,
) -> frozenset[str]:
    """Return game_ids of FINAL games in league_id having exactly 2 box scores."""
    if not db_path.is_file():
        return frozenset()
    with connect_sqlite(db_path) as conn:
        if not _table_exists(conn, "games") or not _table_exists(conn, "team_box_scores"):
            return frozenset()
        sql = """
            SELECT g.game_id
            FROM games g
            INNER JOIN (
                SELECT league_id, game_id, COUNT(*) AS box_cnt
                FROM team_box_scores
                GROUP BY league_id, game_id
            ) b ON b.league_id = g.league_id AND b.game_id = g.game_id
            WHERE g.league_id = ?
              AND g.status = ?
              AND b.box_cnt = 2
        """
        params: list[str] = [league_id.value, GameStatus.FINAL.value]
        if season is not None:
            sql += " AND g.season = ?"
            params.append(season)
        rows = conn.execute(sql, tuple(params)).fetchall()

    return frozenset(str(row["game_id"]) for row in rows)


def count_league_rows(
    *,
    db_path: Path,
    league_id: LeagueId,
    season: str | None = None,
) -> dict[str, int]:
    """Return game and box-score completeness counts for one isolated league."""
    zeros = {
        "games_total": 0,
        "games_final": 0,
        "games_scheduled": 0,
        "games_with_both_box_scores": 0,
        "games_missing_box_scores": 0,
    }
    if not db_path.is_file():
        return zeros
    with connect_sqlite(db_path) as conn:
        if not _table_exists(conn, "games"):
            return zeros
        where = "WHERE g.league_id = ?"
        params: list[str] = [league_id.value]
        if season is not None:
            where += " AND g.season = ?"
            params.append(season)
        has_boxes = _table_exists(conn, "team_box_scores")
        box_join = (
            """
            LEFT JOIN (
                SELECT league_id, game_id, COUNT(*) AS box_cnt
                FROM team_box_scores
                GROUP BY league_id, game_id
            ) b ON b.league_id = g.league_id AND b.game_id = g.game_id
            """
            if has_boxes
            else "LEFT JOIN (SELECT '' AS league_id, '' AS game_id, 0 AS box_cnt WHERE 0) b ON 0"
        )
        row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS games_total,
                SUM(CASE WHEN g.status = 'final' THEN 1 ELSE 0 END) AS games_final,
                SUM(CASE WHEN g.status = 'scheduled' THEN 1 ELSE 0 END) AS games_scheduled,
                SUM(CASE WHEN g.status = 'final' AND COALESCE(b.box_cnt, 0) = 2 THEN 1 ELSE 0 END)
                    AS games_with_both_box_scores,
                SUM(CASE WHEN g.status = 'final' AND COALESCE(b.box_cnt, 0) < 2 THEN 1 ELSE 0 END)
                    AS games_missing_box_scores
            FROM games g
            {box_join}
            {where}
            """,
            tuple(params),
        ).fetchone()
    if row is None:
        return zeros
    return {
        "games_total": int(row["games_total"] or 0),
        "games_final": int(row["games_final"] or 0),
        "games_scheduled": int(row["games_scheduled"] or 0),
        "games_with_both_box_scores": int(row["games_with_both_box_scores"] or 0),
        "games_missing_box_scores": int(row["games_missing_box_scores"] or 0),
    }


def get_games_by_ids(
    *,
    db_path: Path,
    league_id: LeagueId,
    game_ids: Sequence[str],
) -> dict[str, GameRecord]:
    """Return games keyed by game_id strictly isolated to league_id."""
    if not game_ids or not db_path.is_file():
        return {}
    unique_ids: list[str] = []
    seen: set[str] = set()
    for raw_id in game_ids:
        cleaned = raw_id.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            unique_ids.append(cleaned)
    if not unique_ids:
        return {}

    results: dict[str, GameRecord] = {}
    chunk_size = 500
    with connect_sqlite(db_path) as conn:
        if not _table_exists(conn, "games"):
            return {}
        for start in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in chunk)
            rows = conn.execute(
                f"""
                SELECT
                    league_id, game_id, season, tipoff_utc, status,
                    home_team_id, home_team_name, away_team_id, away_team_name,
                    is_neutral_site, home_score, away_score, overtime_periods,
                    updated_at_utc
                FROM games
                WHERE league_id = ?
                  AND game_id IN ({placeholders})
                ORDER BY tipoff_utc ASC, game_id ASC
                """,
                (league_id.value, *chunk),
            ).fetchall()
            for row in rows:
                try:
                    game = _row_to_game(row)
                except ValidationError:
                    continue
                if game.league_id is not league_id:
                    raise LeagueIsolationError(
                        f"Cross-league game {game.game_id!r}: "
                        f"{game.league_id.value!r} != {league_id.value!r}"
                    )
                results[game.game_id] = game
    return results


__all__ = [
    "count_league_rows",
    "get_games_by_ids",
    "list_completed_game_ids_with_box_scores",
    "list_final_games_missing_box_scores",
    "list_games_for_season",
    "list_scheduled_games",
]
