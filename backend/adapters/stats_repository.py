"""SQLite historical stats repository with strict league isolation and as_of_utc guards."""

from datetime import datetime
from pathlib import Path
import sqlite3

from backend.adapters.clock import format_utc_iso, parse_utc_iso, validate_as_of_utc
from backend.adapters.exceptions import (
    AdapterValidationError,
    DataLeakageError,
    LeagueIsolationError,
)
from backend.adapters.sqlite_store import connect_sqlite
from backend.adapters.stats_contracts import (
    GameRecord,
    GameStatus,
    TeamBoxScoreRecord,
)
from backend.leagues import LeagueId


def _assert_strictly_before_as_of(
    record_tipoff_utc: datetime, as_of_utc: datetime, label: str
) -> None:
    if record_tipoff_utc >= as_of_utc:
        raise DataLeakageError(
            f"Anti-leakage violation on {label}: "
            f"tipoff_utc={format_utc_iso(record_tipoff_utc)} >= "
            f"as_of_utc={format_utc_iso(as_of_utc)}"
        )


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


def _row_to_box_score(row: sqlite3.Row) -> TeamBoxScoreRecord:
    return TeamBoxScoreRecord(
        league_id=LeagueId(str(row["league_id"])),
        game_id=str(row["game_id"]),
        tipoff_utc=parse_utc_iso(str(row["tipoff_utc"])),
        team_id=str(row["team_id"]),
        opponent_team_id=str(row["opponent_team_id"]),
        is_home=bool(int(row["is_home"])),
        points=int(row["points"]),
        fgm=int(row["fgm"]),
        fga=int(row["fga"]),
        fg3m=int(row["fg3m"]),
        fg3a=int(row["fg3a"]),
        ftm=int(row["ftm"]),
        fta=int(row["fta"]),
        orb=int(row["orb"]),
        drb=int(row["drb"]),
        reb=int(row["reb"]),
        assists=int(row["assists"]),
        steals=int(row["steals"]),
        blocks=int(row["blocks"]),
        turnovers=int(row["turnovers"]),
        personal_fouls=int(row["personal_fouls"]),
    )


class StatsHistoryRepository:
    """Isolated per-league historical repository enforcing strict as_of_utc temporal safety."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._init_schema()

    def _init_schema(self) -> None:
        with connect_sqlite(self._db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS games (
                    league_id TEXT NOT NULL,
                    game_id TEXT NOT NULL,
                    season TEXT NOT NULL,
                    tipoff_utc TEXT NOT NULL,
                    status TEXT NOT NULL,
                    home_team_id TEXT NOT NULL,
                    home_team_name TEXT NOT NULL,
                    away_team_id TEXT NOT NULL,
                    away_team_name TEXT NOT NULL,
                    is_neutral_site INTEGER NOT NULL CHECK (is_neutral_site IN (0, 1)),
                    home_score INTEGER,
                    away_score INTEGER,
                    overtime_periods INTEGER NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (league_id, game_id)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_games_league_status_tipoff
                    ON games (league_id, status, tipoff_utc)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS team_box_scores (
                    league_id TEXT NOT NULL,
                    game_id TEXT NOT NULL,
                    tipoff_utc TEXT NOT NULL,
                    team_id TEXT NOT NULL,
                    opponent_team_id TEXT NOT NULL,
                    is_home INTEGER NOT NULL CHECK (is_home IN (0, 1)),
                    points INTEGER NOT NULL,
                    fgm INTEGER NOT NULL,
                    fga INTEGER NOT NULL,
                    fg3m INTEGER NOT NULL,
                    fg3a INTEGER NOT NULL,
                    ftm INTEGER NOT NULL,
                    fta INTEGER NOT NULL,
                    orb INTEGER NOT NULL,
                    drb INTEGER NOT NULL,
                    reb INTEGER NOT NULL,
                    assists INTEGER NOT NULL,
                    steals INTEGER NOT NULL,
                    blocks INTEGER NOT NULL,
                    turnovers INTEGER NOT NULL,
                    personal_fouls INTEGER NOT NULL,
                    PRIMARY KEY (league_id, game_id, team_id),
                    FOREIGN KEY (league_id, game_id)
                        REFERENCES games (league_id, game_id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_box_scores_league_team_tipoff
                    ON team_box_scores (league_id, team_id, tipoff_utc)
                """
            )

    @staticmethod
    def _upsert_game_tx(conn: sqlite3.Connection, game: GameRecord) -> None:
        conn.execute(
            """
            INSERT INTO games (
                league_id, game_id, season, tipoff_utc, status,
                home_team_id, home_team_name, away_team_id, away_team_name,
                is_neutral_site, home_score, away_score, overtime_periods,
                updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(league_id, game_id) DO UPDATE SET
                season = excluded.season,
                tipoff_utc = excluded.tipoff_utc,
                status = excluded.status,
                home_team_id = excluded.home_team_id,
                home_team_name = excluded.home_team_name,
                away_team_id = excluded.away_team_id,
                away_team_name = excluded.away_team_name,
                is_neutral_site = excluded.is_neutral_site,
                home_score = excluded.home_score,
                away_score = excluded.away_score,
                overtime_periods = excluded.overtime_periods,
                updated_at_utc = excluded.updated_at_utc
            """,
            (
                game.league_id.value,
                game.game_id,
                game.season,
                format_utc_iso(game.tipoff_utc),
                game.status.value,
                game.home_team_id,
                game.home_team_name,
                game.away_team_id,
                game.away_team_name,
                int(game.is_neutral_site),
                game.home_score,
                game.away_score,
                game.overtime_periods,
                format_utc_iso(game.updated_at_utc),
            ),
        )

    def upsert_games(
        self,
        *,
        league_id: LeagueId,
        games: tuple[GameRecord, ...] | list[GameRecord],
    ) -> int:
        """Persist games strictly isolated to league_id."""
        for game in games:
            if game.league_id is not league_id:
                raise LeagueIsolationError(
                    f"Cannot upsert game {game.game_id!r} from league "
                    f"{game.league_id.value!r} into {league_id.value!r}"
                )

        with connect_sqlite(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for game in games:
                    self._upsert_game_tx(conn, game)
                conn.execute("COMMIT")
            except sqlite3.Error:
                conn.execute("ROLLBACK")
                raise
        return len(games)

    def upsert_game_box_scores(
        self,
        *,
        league_id: LeagueId,
        game: GameRecord,
        box_scores: tuple[TeamBoxScoreRecord, TeamBoxScoreRecord],
    ) -> None:
        """Atomically persist a finalized game and its consistent home/away box scores."""
        if game.league_id is not league_id:
            raise LeagueIsolationError(
                f"Game {game.game_id!r} belongs to {game.league_id.value!r}, "
                f"not {league_id.value!r}"
            )
        if game.status is not GameStatus.FINAL:
            raise AdapterValidationError(
                f"Cannot store box scores for non-FINAL game {game.game_id!r} "
                f"(status={game.status.value!r})"
            )

        for box in box_scores:
            if box.league_id is not league_id:
                raise LeagueIsolationError(
                    f"Box score for game {box.game_id!r} belongs to "
                    f"{box.league_id.value!r}, not {league_id.value!r}"
                )
            if box.game_id != game.game_id:
                raise AdapterValidationError(
                    f"Box score game_id {box.game_id!r} != {game.game_id!r}"
                )
            if box.tipoff_utc != game.tipoff_utc:
                raise AdapterValidationError(
                    f"Box score tipoff_utc mismatch for game {game.game_id!r}"
                )

        first, second = box_scores
        if first.is_home == second.is_home:
            raise AdapterValidationError(
                f"Box scores for {game.game_id!r} must contain one home and one away entry"
            )
        home_box, away_box = (first, second) if first.is_home else (second, first)
        if (
            home_box.team_id != game.home_team_id
            or away_box.team_id != game.away_team_id
            or home_box.opponent_team_id != game.away_team_id
            or away_box.opponent_team_id != game.home_team_id
        ):
            raise AdapterValidationError(
                f"Box score team IDs do not match game {game.game_id!r}"
            )
        if home_box.points != game.home_score or away_box.points != game.away_score:
            raise AdapterValidationError(
                f"Box score points do not match FINAL score for game {game.game_id!r}"
            )

        with connect_sqlite(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._upsert_game_tx(conn, game)
                for box in (home_box, away_box):
                    conn.execute(
                        """
                        INSERT INTO team_box_scores (
                            league_id, game_id, tipoff_utc, team_id, opponent_team_id,
                            is_home, points, fgm, fga, fg3m, fg3a, ftm, fta,
                            orb, drb, reb, assists, steals, blocks, turnovers, personal_fouls
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(league_id, game_id, team_id) DO UPDATE SET
                            tipoff_utc = excluded.tipoff_utc,
                            opponent_team_id = excluded.opponent_team_id,
                            is_home = excluded.is_home,
                            points = excluded.points,
                            fgm = excluded.fgm,
                            fga = excluded.fga,
                            fg3m = excluded.fg3m,
                            fg3a = excluded.fg3a,
                            ftm = excluded.ftm,
                            fta = excluded.fta,
                            orb = excluded.orb,
                            drb = excluded.drb,
                            reb = excluded.reb,
                            assists = excluded.assists,
                            steals = excluded.steals,
                            blocks = excluded.blocks,
                            turnovers = excluded.turnovers,
                            personal_fouls = excluded.personal_fouls
                        """,
                        (
                            box.league_id.value,
                            box.game_id,
                            format_utc_iso(box.tipoff_utc),
                            box.team_id,
                            box.opponent_team_id,
                            int(box.is_home),
                            box.points,
                            box.fgm,
                            box.fga,
                            box.fg3m,
                            box.fg3a,
                            box.ftm,
                            box.fta,
                            box.orb,
                            box.drb,
                            box.reb,
                            box.assists,
                            box.steals,
                            box.blocks,
                            box.turnovers,
                            box.personal_fouls,
                        ),
                    )
                conn.execute("COMMIT")
            except sqlite3.Error:
                conn.execute("ROLLBACK")
                raise

    def _fetch_completed_game_rows(
        self,
        *,
        league_id: LeagueId,
        as_of_iso: str,
        season: str | None,
        team_id: str | None,
        limit: int | None,
    ) -> list[sqlite3.Row]:
        clauses = ["league_id = ?", "status = ?", "tipoff_utc < ?"]
        params: list[str | int] = [league_id.value, GameStatus.FINAL.value, as_of_iso]
        if season is not None:
            clauses.append("season = ?")
            params.append(season)
        if team_id is not None:
            clauses.append("(home_team_id = ? OR away_team_id = ?)")
            params.extend((team_id, team_id))

        sql = (
            f"SELECT * FROM games WHERE {' AND '.join(clauses)} "
            "ORDER BY tipoff_utc ASC, game_id ASC"
        )
        if limit is not None:
            if limit <= 0:
                raise AdapterValidationError(f"limit must be > 0, got {limit}")
            sql = f"{sql} LIMIT ?"
            params.append(limit)

        with connect_sqlite(self._db_path) as conn:
            return conn.execute(sql, tuple(params)).fetchall()

    def list_completed_games(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
        season: str | None = None,
        team_id: str | None = None,
        limit: int | None = None,
    ) -> tuple[GameRecord, ...]:
        """Return completed league games strictly before as_of_utc (SQL + Python guard)."""
        validated_as_of = validate_as_of_utc(as_of_utc)
        as_of_iso = format_utc_iso(validated_as_of)
        rows = self._fetch_completed_game_rows(
            league_id=league_id,
            as_of_iso=as_of_iso,
            season=season,
            team_id=team_id,
            limit=limit,
        )
        records: list[GameRecord] = []
        for row in rows:
            game = _row_to_game(row)
            if game.league_id is not league_id:
                raise LeagueIsolationError(
                    f"Cross-league row leaked for {league_id.value!r}: {game.league_id.value!r}"
                )
            _assert_strictly_before_as_of(
                game.tipoff_utc, validated_as_of, f"game {game.game_id}"
            )
            records.append(game)
        return tuple(records)

    def _fetch_box_score_rows(
        self,
        *,
        league_id: LeagueId,
        as_of_iso: str,
        team_id: str | None,
        season: str | None,
        limit: int | None,
    ) -> list[sqlite3.Row]:
        clauses = [
            "b.league_id = ?",
            "g.status = ?",
            "b.tipoff_utc < ?",
            "g.tipoff_utc < ?",
        ]
        params: list[str | int] = [
            league_id.value,
            GameStatus.FINAL.value,
            as_of_iso,
            as_of_iso,
        ]
        if team_id is not None:
            clauses.append("b.team_id = ?")
            params.append(team_id)
        if season is not None:
            clauses.append("g.season = ?")
            params.append(season)

        sql = (
            "SELECT b.*, g.tipoff_utc AS game_tipoff_utc "
            "FROM team_box_scores b "
            "INNER JOIN games g ON g.league_id = b.league_id AND g.game_id = b.game_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY b.tipoff_utc ASC, b.game_id ASC, b.is_home DESC"
        )
        if limit is not None:
            if limit <= 0:
                raise AdapterValidationError(f"limit must be > 0, got {limit}")
            sql = f"{sql} LIMIT ?"
            params.append(limit)

        with connect_sqlite(self._db_path) as conn:
            return conn.execute(sql, tuple(params)).fetchall()

    def list_team_box_scores(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
        team_id: str | None = None,
        season: str | None = None,
        limit: int | None = None,
    ) -> tuple[TeamBoxScoreRecord, ...]:
        """Return completed team box scores strictly before as_of_utc (SQL + Python guard)."""
        validated_as_of = validate_as_of_utc(as_of_utc)
        as_of_iso = format_utc_iso(validated_as_of)
        rows = self._fetch_box_score_rows(
            league_id=league_id,
            as_of_iso=as_of_iso,
            team_id=team_id,
            season=season,
            limit=limit,
        )
        records: list[TeamBoxScoreRecord] = []
        for row in rows:
            box = _row_to_box_score(row)
            if box.league_id is not league_id:
                raise LeagueIsolationError(
                    f"Cross-league box score leaked for {league_id.value!r}"
                )
            _assert_strictly_before_as_of(
                box.tipoff_utc, validated_as_of, f"box_score {box.game_id}/{box.team_id}"
            )
            game_tipoff = parse_utc_iso(str(row["game_tipoff_utc"]))
            _assert_strictly_before_as_of(
                game_tipoff, validated_as_of, f"game {box.game_id}"
            )
            records.append(box)
        return tuple(records)

    def get_completed_game(
        self,
        *,
        league_id: LeagueId,
        game_id: str,
        as_of_utc: datetime,
    ) -> GameRecord | None:
        """Fetch a single completed game, raising DataLeakageError if tipoff_utc >= as_of_utc."""
        validated_as_of = validate_as_of_utc(as_of_utc)
        with connect_sqlite(self._db_path) as conn:
            row = conn.execute(
                """
                SELECT * FROM games
                WHERE league_id = ? AND game_id = ?
                """,
                (league_id.value, game_id),
            ).fetchone()
        if row is None:
            return None
        game = _row_to_game(row)
        _assert_strictly_before_as_of(
            game.tipoff_utc, validated_as_of, f"game {game.game_id}"
        )
        if game.status is not GameStatus.FINAL:
            raise DataLeakageError(
                f"Game {game.game_id!r} is not FINAL (status={game.status.value!r})"
            )
        return game

    def get_game_box_scores(
        self,
        *,
        league_id: LeagueId,
        game_id: str,
        as_of_utc: datetime,
    ) -> tuple[TeamBoxScoreRecord, TeamBoxScoreRecord] | None:
        """Fetch a game's box score pair, raising DataLeakageError if tipoff_utc >= as_of_utc."""
        validated_as_of = validate_as_of_utc(as_of_utc)
        with connect_sqlite(self._db_path) as conn:
            game_row = conn.execute(
                """
                SELECT tipoff_utc, status FROM games
                WHERE league_id = ? AND game_id = ?
                """,
                (league_id.value, game_id),
            ).fetchone()
            if game_row is not None:
                game_tipoff = parse_utc_iso(str(game_row["tipoff_utc"]))
                _assert_strictly_before_as_of(
                    game_tipoff, validated_as_of, f"game {game_id}"
                )
                game_status = GameStatus(str(game_row["status"]))
                if game_status is not GameStatus.FINAL:
                    raise DataLeakageError(
                        f"Game {game_id!r} is not FINAL (status={game_status.value!r})"
                    )
            rows = conn.execute(
                """
                SELECT * FROM team_box_scores
                WHERE league_id = ? AND game_id = ?
                ORDER BY is_home DESC
                """,
                (league_id.value, game_id),
            ).fetchall()

        if not rows:
            return None
        if len(rows) != 2:
            raise AdapterValidationError(
                f"Expected 2 box scores for game {game_id!r}, found {len(rows)}"
            )

        first = _row_to_box_score(rows[0])
        second = _row_to_box_score(rows[1])
        _assert_strictly_before_as_of(
            first.tipoff_utc, validated_as_of, f"box_score {game_id}/{first.team_id}"
        )
        _assert_strictly_before_as_of(
            second.tipoff_utc, validated_as_of, f"box_score {game_id}/{second.team_id}"
        )
        return (first, second) if first.is_home else (second, first)
