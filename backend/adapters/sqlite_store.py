"""SQLite WAL connection helper, HTTP response cache, and atomic daily usage log."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3

from backend.adapters.clock import format_utc_iso, parse_utc_iso, validate_as_of_utc
from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import AdapterValidationError


@dataclass(frozen=True)
class CachedResponse:
    """Immutable cache entry loaded from http_response_cache."""

    payload_json: str
    fetched_at_utc: datetime
    ttl_seconds: int


@contextmanager
def connect_sqlite(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open a WAL-enabled SQLite connection and guarantee closure in finally."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        yield conn
    finally:
        conn.close()


class SQLiteCacheStore:
    """Shared SQLite persistence for response caching and daily API hard caps."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._init_schema()

    @property
    def db_path(self) -> Path:
        """Return path to the backing SQLite database file."""
        return self._db_path

    def _init_schema(self) -> None:
        with connect_sqlite(self._db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS http_response_cache (
                    cache_key TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    params_canonical_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at_utc TEXT NOT NULL,
                    ttl_seconds INTEGER NOT NULL CHECK (ttl_seconds > 0)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS api_usage_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider TEXT NOT NULL,
                    usage_date_utc TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    requested_at_utc TEXT NOT NULL,
                    http_status INTEGER,
                    outcome TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_api_usage_provider_date
                    ON api_usage_log (provider, usage_date_utc)
                """
            )

    @staticmethod
    def build_cache_key(
        *,
        provider: ExternalProvider,
        sanitized_endpoint: str,
        sanitized_params: Mapping[str, object],
    ) -> tuple[str, str]:
        """Compute deterministic SHA-256 cache key excluding any secret values."""
        canonical_json = json.dumps(
            dict(sanitized_params),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        raw = f"{provider.value}|{sanitized_endpoint}|{canonical_json}"
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return digest, canonical_json

    def get_cached(self, cache_key: str) -> CachedResponse | None:
        """Fetch a cached response entry by key, or None if absent."""
        with connect_sqlite(self._db_path) as conn:
            row = conn.execute(
                """
                SELECT payload_json, fetched_at_utc, ttl_seconds
                FROM http_response_cache
                WHERE cache_key = ?
                """,
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        return CachedResponse(
            payload_json=str(row["payload_json"]),
            fetched_at_utc=parse_utc_iso(str(row["fetched_at_utc"])),
            ttl_seconds=int(row["ttl_seconds"]),
        )

    def set_cached(
        self,
        *,
        cache_key: str,
        provider: ExternalProvider,
        sanitized_endpoint: str,
        params_canonical_json: str,
        payload_json: str,
        fetched_at_utc: datetime,
        ttl_seconds: int,
    ) -> None:
        """Upsert a validated upstream JSON response into http_response_cache."""
        if ttl_seconds <= 0:
            raise AdapterValidationError(f"ttl_seconds must be > 0, got {ttl_seconds}")
        fetched_iso = format_utc_iso(fetched_at_utc)
        with connect_sqlite(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO http_response_cache (
                    cache_key,
                    provider,
                    endpoint,
                    params_canonical_json,
                    payload_json,
                    fetched_at_utc,
                    ttl_seconds
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    provider = excluded.provider,
                    endpoint = excluded.endpoint,
                    params_canonical_json = excluded.params_canonical_json,
                    payload_json = excluded.payload_json,
                    fetched_at_utc = excluded.fetched_at_utc,
                    ttl_seconds = excluded.ttl_seconds
                """,
                (
                    cache_key,
                    provider.value,
                    sanitized_endpoint,
                    params_canonical_json,
                    payload_json,
                    fetched_iso,
                    ttl_seconds,
                ),
            )

    def reserve_api_call(
        self,
        *,
        provider: ExternalProvider,
        sanitized_endpoint: str,
        now_utc: datetime,
        daily_limit: int,
    ) -> int | None:
        """Atomically reserve one daily UTC budget slot before issuing a network call."""
        if daily_limit <= 0:
            raise AdapterValidationError(f"daily_limit must be > 0, got {daily_limit}")
        normalized_now = validate_as_of_utc(now_utc)
        usage_date = normalized_now.strftime("%Y-%m-%d")
        requested_iso = format_utc_iso(normalized_now)

        with connect_sqlite(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                count_row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM api_usage_log
                    WHERE provider = ? AND usage_date_utc = ?
                    """,
                    (provider.value, usage_date),
                ).fetchone()
                used = int(count_row["cnt"]) if count_row is not None else 0
                if used >= daily_limit:
                    conn.execute("ROLLBACK")
                    return None
                cursor = conn.execute(
                    """
                    INSERT INTO api_usage_log (
                        provider,
                        usage_date_utc,
                        endpoint,
                        requested_at_utc,
                        http_status,
                        outcome
                    ) VALUES (?, ?, ?, ?, NULL, 'IN_FLIGHT')
                    """,
                    (provider.value, usage_date, sanitized_endpoint, requested_iso),
                )
                last_id = cursor.lastrowid
                conn.execute("COMMIT")
            except sqlite3.Error:
                conn.execute("ROLLBACK")
                raise
        return int(last_id) if last_id is not None else None

    def finalize_api_call(
        self,
        *,
        usage_id: int,
        http_status: int | None,
        outcome: str,
    ) -> None:
        """Update an already-reserved api_usage_log row with its final status and outcome."""
        with connect_sqlite(self._db_path) as conn:
            conn.execute(
                """
                UPDATE api_usage_log
                SET http_status = ?, outcome = ?
                WHERE id = ?
                """,
                (http_status, outcome, usage_id),
            )

    def count_usage(
        self,
        *,
        provider: ExternalProvider,
        usage_date_utc: str,
    ) -> int:
        """Return total recorded API calls for a provider on a given UTC date."""
        with connect_sqlite(self._db_path) as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM api_usage_log
                WHERE provider = ? AND usage_date_utc = ?
                """,
                (provider.value, usage_date_utc),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0
