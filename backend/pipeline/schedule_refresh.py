"""On-demand bounded schedule refresh for UI calendar with strict cap & mock safety."""

from collections.abc import Callable
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
from typing import Literal

import httpx

from backend.adapters.clock import utc_now, validate_as_of_utc
from backend.adapters.env_settings import EnvSettings, ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    ExternalAPIError,
)
from backend.adapters.http_client import ResilientHttpClient
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.leagues import LeagueConfig, LeagueId
from backend.pipeline.contracts import ScheduleRefreshReport
from backend.pipeline.espn_ingestor import ESPN_NBA_BASE_URL, EspnStatsIngestor
from backend.pipeline.model_store import model_artifact_path
from backend.pipeline.settlement_sync import _table_exists_ro

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MAX_DAYS = 7
_MAX_PAST_DAYS = 1
_MAX_FUTURE_DAYS = 30

RefreshSource = Literal[
    "espn_live",
    "espn_cache",
    "mock_fixture",
    "unsupported_league",
    "degraded",
]


def _calendar_season(reference_date: date) -> str:
    if reference_date.month >= 8:
        return f"{reference_date.year}-{reference_date.year + 1}"
    return f"{reference_date.year - 1}-{reference_date.year}"


def parse_schedule_date_param(raw: str, flag_name: str = "date") -> date:
    """Parse a strict YYYY-MM-DD calendar date or raise AdapterValidationError."""
    cleaned = raw.strip()
    if not _ISO_DATE_RE.match(cleaned):
        raise AdapterValidationError(
            f"Invalid {flag_name} {raw!r} (expected YYYY-MM-DD)"
        )
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise AdapterValidationError(
            f"Invalid {flag_name} {raw!r} (not a valid calendar date)"
        ) from exc


_ESPN_REFRESH_LEAGUES: frozenset[LeagueId] = frozenset({LeagueId.NBA, LeagueId.NCAAB})


def infer_league_season(
    *,
    league_id: LeagueId,
    db_path: Path,
    models_dir: Path | None = None,
    reference_date: date,
) -> str:
    """Infer league season from stored games, persisted model metadata, or UTC calendar."""
    if _table_exists_ro(db_path, "games"):
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            row = conn.execute(
                """
                SELECT season FROM games
                WHERE league_id = ?
                ORDER BY tipoff_utc DESC, game_id DESC
                LIMIT 1
                """,
                (league_id.value,),
            ).fetchone()
        finally:
            conn.close()
        if row is not None:
            raw_season = str(row[0]).strip()
            if raw_season:
                return raw_season

    if models_dir is not None:
        artifact_path = model_artifact_path(models_dir, league_id)
        if artifact_path.is_file():
            try:
                payload = json.loads(artifact_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                payload = None
            if isinstance(payload, dict):
                model_season = payload.get("season")
                if isinstance(model_season, str) and model_season.strip():
                    return model_season.strip()

    return _calendar_season(reference_date)


def infer_nba_season(
    *,
    db_path: Path,
    models_dir: Path | None = None,
    reference_date: date,
) -> str:
    """Backward-compatible wrapper returning the inferred NBA season."""
    return infer_league_season(
        league_id=LeagueId.NBA,
        db_path=db_path,
        models_dir=models_dir,
        reference_date=reference_date,
    )


def refresh_league_schedule(
    *,
    env_settings: EnvSettings,
    league_config: LeagueConfig,
    as_of_utc: datetime,
    days: int = 5,
    start_date: str | None = None,
    models_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    clock_fn: Callable[[], datetime] = utc_now,
    redactor: SecretRedactor | None = None,
) -> ScheduleRefreshReport:
    """Refresh 1..7 days of upcoming schedule from ESPN with strict mock/cap guards."""
    validated_as_of = validate_as_of_utc(as_of_utc)
    if isinstance(days, bool) or days < 1 or days > _MAX_DAYS:
        raise AdapterValidationError(f"days must be in [1, {_MAX_DAYS}], got {days!r}")

    today_utc = validated_as_of.date()
    if start_date is None or not start_date.strip():
        resolved_start = today_utc
    else:
        resolved_start = parse_schedule_date_param(start_date, "start_date")
        min_start = today_utc - timedelta(days=_MAX_PAST_DAYS)
        max_start = today_utc + timedelta(days=_MAX_FUTURE_DAYS)
        if resolved_start < min_start or resolved_start > max_start:
            raise AdapterValidationError(
                f"start_date {resolved_start.isoformat()} must be within "
                f"[{min_start.isoformat()}, {max_start.isoformat()}]"
            )

    active_redactor = (
        SecretRedactor(env_settings.all_secret_values())
        if redactor is None
        else redactor
    )
    resolved_models_dir = (
        env_settings.sqlite_db_path.parent / "models"
        if models_dir is None
        else models_dir
    )
    season = (
        infer_league_season(
            league_id=league_config.league_id,
            db_path=env_settings.sqlite_db_path,
            models_dir=resolved_models_dir,
            reference_date=resolved_start,
        )
        if league_config.league_id in _ESPN_REFRESH_LEAGUES
        else _calendar_season(resolved_start)
    )
    start_iso = resolved_start.isoformat()

    if env_settings.mock_mode:
        return ScheduleRefreshReport(
            league_id=league_config.league_id,
            as_of_utc=validated_as_of,
            season=season,
            source="mock_fixture",
            start_date=start_iso,
            days_requested=days,
            http_calls_made=0,
            games_upserted=0,
            warnings=(
                "MOCK_MODE active: schedule loaded from deterministic fixtures (0 outbound calls)",
            ),
        )

    if league_config.league_id not in _ESPN_REFRESH_LEAGUES:
        return ScheduleRefreshReport(
            league_id=league_config.league_id,
            as_of_utc=validated_as_of,
            season=season,
            source="unsupported_league",
            start_date=start_iso,
            days_requested=days,
            http_calls_made=0,
            games_upserted=0,
            warnings=(
                f"Automatic ESPN schedule refresh is only available for NBA and NCAAB; "
                f"showing stored {league_config.league_id.value} schedule (0 API-Basketball calls)",
            ),
        )

    cache_store = SQLiteCacheStore(env_settings.sqlite_db_path)
    stats_repo = StatsHistoryRepository(env_settings.sqlite_db_path)
    daily_limit = env_settings.daily_limit_for(ExternalProvider.NBA_API)
    http_client = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url=ESPN_NBA_BASE_URL,
        cache_store=cache_store,
        daily_limit=daily_limit,
        redactor=active_redactor,
        transport=transport,
        clock_fn=clock_fn,
    )
    ingestor = EspnStatsIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=daily_limit,
        http_client=http_client,
        clock_fn=clock_fn,
    )

    total_http_calls = 0
    total_upserted = 0
    hard_cap_blocked = False
    partial = False
    warnings: list[str] = []

    for offset in range(days):
        day = resolved_start + timedelta(days=offset)
        try:
            batch = ingestor.ingest_schedule(
                league_config=league_config,
                season=season,
                dates=(day,),
                from_cache_only=False,
            )
        except DailyHardCapExceededError as exc:
            hard_cap_blocked = True
            partial = True
            warnings.append(active_redactor.sanitize(str(exc)))
            break
        except (ExternalAPIError, httpx.HTTPError, OSError, RuntimeError) as exc:
            partial = True
            warnings.append(active_redactor.sanitize(str(exc)))
            break

        total_http_calls += batch.http_calls_made
        total_upserted += batch.games_upserted
        if batch.hard_cap_blocked:
            hard_cap_blocked = True
        if batch.partial or batch.hard_cap_blocked:
            partial = True
        warnings.extend(
            active_redactor.sanitize(item.message) for item in batch.warnings
        )
        if batch.hard_cap_blocked:
            break

    source: RefreshSource
    if hard_cap_blocked or partial:
        source = "degraded"
    elif total_http_calls > 0:
        source = "espn_live"
    else:
        source = "espn_cache"

    return ScheduleRefreshReport(
        league_id=league_config.league_id,
        as_of_utc=validated_as_of,
        season=season,
        source=source,
        start_date=start_iso,
        days_requested=days,
        http_calls_made=total_http_calls,
        games_upserted=total_upserted,
        hard_cap_blocked=hard_cap_blocked,
        partial=partial,
        warnings=tuple(warnings),
    )


__all__ = [
    "infer_league_season",
    "infer_nba_season",
    "parse_schedule_date_param",
    "refresh_league_schedule",
]
