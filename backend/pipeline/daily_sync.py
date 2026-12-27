"""Unified daily operational sync: history -> auto-settle -> schedule -> Go-Live Gate."""

from collections.abc import Callable
from datetime import datetime, timedelta

import httpx

from backend.adapters.clock import utc_now, validate_as_of_utc
from backend.adapters.env_settings import EnvSettings, ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    ExternalAPIError,
    SecretConfigurationError,
    UnsupportedProviderForLeagueError,
)
from backend.adapters.http_client import ResilientHttpClient
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_api_basketball import API_BASKETBALL_BASE_URL
from backend.adapters.stats_nba_api import NBA_API_BASE_URL
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.leagues import LeagueConfig, LeagueId
from backend.pipeline.api_basketball_ingestor import ApiBasketballIngestor
from backend.pipeline.closing_odds import capture_closing_odds_for_league
from backend.pipeline.contracts import (
    ClosingOddsCaptureReport,
    DailySyncReport,
    GoLiveProgressSummary,
    IngestionBatchReport,
)
from backend.pipeline.espn_ingestor import ESPN_NBA_BASE_URL, EspnStatsIngestor
from backend.pipeline.exceptions import CacheEntryNotFoundError, LiveModeRequiredError
from backend.pipeline.nba_bulk import NbaLeagueGameLogIngestor
from backend.pipeline.settlement_sync import auto_settle_league_signals
from backend.services.repository import PaperTradingRepository


def _resolve_provider(raw_provider: str, league_id: LeagueId) -> str:
    if raw_provider == "auto":
        return "espn" if league_id in (LeagueId.NBA, LeagueId.NCAAB) else "api_basketball"
    if raw_provider == "espn" and league_id not in (LeagueId.NBA, LeagueId.NCAAB):
        raise UnsupportedProviderForLeagueError(
            f"espn supports only 'nba' and 'ncaab', got {league_id.value!r}"
        )
    if raw_provider == "nba_api" and league_id is not LeagueId.NBA:
        raise UnsupportedProviderForLeagueError(
            f"nba_api supports only 'nba', got {league_id.value!r}"
        )
    return raw_provider


def _run_history_step(
    *,
    env_settings: EnvSettings,
    league_config: LeagueConfig,
    season: str,
    provider: str,
    as_of_utc: datetime,
    history_days: int,
    max_calls: int,
    from_cache_only: bool,
    cache_store: SQLiteCacheStore,
    stats_repo: StatsHistoryRepository,
    redactor: SecretRedactor,
    transport: httpx.BaseTransport | None,
    clock_fn: Callable[[], datetime],
) -> IngestionBatchReport:
    if provider == "espn":
        end_d = as_of_utc.date()
        start_d = end_d - timedelta(days=history_days - 1)
        http_client = (
            None
            if from_cache_only
            else ResilientHttpClient(
                provider=ExternalProvider.NBA_API,
                base_url=ESPN_NBA_BASE_URL,
                cache_store=cache_store,
                daily_limit=env_settings.daily_nba_api_limit,
                redactor=redactor,
                transport=transport,
                clock_fn=clock_fn,
            )
        )
        return EspnStatsIngestor(
            cache_store=cache_store,
            stats_repo=stats_repo,
            daily_limit=env_settings.daily_nba_api_limit,
            http_client=http_client,
            clock_fn=clock_fn,
        ).ingest_history(
            league_config=league_config,
            season=season,
            start_date=start_d,
            end_date=end_d,
            max_calls=max_calls,
            from_cache_only=from_cache_only,
        )

    if provider == "nba_api":
        http_client = (
            None
            if from_cache_only
            else ResilientHttpClient(
                provider=ExternalProvider.NBA_API,
                base_url=NBA_API_BASE_URL,
                cache_store=cache_store,
                daily_limit=env_settings.daily_nba_api_limit,
                redactor=redactor,
                transport=transport,
                clock_fn=clock_fn,
            )
        )
        return NbaLeagueGameLogIngestor(
            cache_store=cache_store,
            stats_repo=stats_repo,
            http_client=http_client,
            clock_fn=clock_fn,
        ).ingest_season(
            league_config=league_config,
            season=season,
            from_cache_only=from_cache_only,
        )

    api_client = (
        None
        if from_cache_only
        else ResilientHttpClient(
            provider=ExternalProvider.API_BASKETBALL,
            base_url=API_BASKETBALL_BASE_URL,
            cache_store=cache_store,
            daily_limit=env_settings.daily_api_basketball_limit,
            redactor=redactor,
            transport=transport,
            clock_fn=clock_fn,
        )
    )
    return ApiBasketballIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=env_settings.daily_api_basketball_limit,
        http_client=api_client,
        api_key=env_settings.api_basketball_key,
        clock_fn=clock_fn,
    ).ingest_history(
        league_config=league_config,
        season=season,
        max_calls=max_calls,
        from_cache_only=from_cache_only,
    )


def _run_schedule_step(
    *,
    env_settings: EnvSettings,
    league_config: LeagueConfig,
    season: str,
    provider: str,
    as_of_utc: datetime,
    schedule_days: int,
    from_cache_only: bool,
    cache_store: SQLiteCacheStore,
    stats_repo: StatsHistoryRepository,
    redactor: SecretRedactor,
    transport: httpx.BaseTransport | None,
    clock_fn: Callable[[], datetime],
) -> IngestionBatchReport:
    if provider == "espn":
        start_d = as_of_utc.date()
        dates = [start_d + timedelta(days=offset) for offset in range(schedule_days)]
        http_client = (
            None
            if from_cache_only
            else ResilientHttpClient(
                provider=ExternalProvider.NBA_API,
                base_url=ESPN_NBA_BASE_URL,
                cache_store=cache_store,
                daily_limit=env_settings.daily_nba_api_limit,
                redactor=redactor,
                transport=transport,
                clock_fn=clock_fn,
            )
        )
        return EspnStatsIngestor(
            cache_store=cache_store,
            stats_repo=stats_repo,
            daily_limit=env_settings.daily_nba_api_limit,
            http_client=http_client,
            clock_fn=clock_fn,
        ).ingest_schedule(
            league_config=league_config,
            season=season,
            dates=dates,
            from_cache_only=from_cache_only,
        )

    api_client = (
        None
        if from_cache_only
        else ResilientHttpClient(
            provider=ExternalProvider.API_BASKETBALL,
            base_url=API_BASKETBALL_BASE_URL,
            cache_store=cache_store,
            daily_limit=env_settings.daily_api_basketball_limit,
            redactor=redactor,
            transport=transport,
            clock_fn=clock_fn,
        )
    )
    return ApiBasketballIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=env_settings.daily_api_basketball_limit,
        http_client=api_client,
        api_key=env_settings.api_basketball_key,
        clock_fn=clock_fn,
    ).ingest_schedule(
        league_config=league_config,
        season=season,
        from_cache_only=from_cache_only,
    )


def run_daily_sync(
    *,
    env_settings: EnvSettings,
    league_config: LeagueConfig,
    season: str,
    history_days: int = 3,
    schedule_days: int = 2,
    max_calls: int = 40,
    include_all_verdicts: bool = False,
    from_cache_only: bool = False,
    capture_closing: bool = False,
    provider: str = "auto",
    transport: httpx.BaseTransport | None = None,
    clock_fn: Callable[[], datetime] = utc_now,
    redactor: SecretRedactor | None = None,
) -> DailySyncReport:
    """Run incremental history, offline settlement, schedule, optional CLV, and Go-Live status."""
    as_of_utc = validate_as_of_utc(clock_fn())
    if history_days < 1:
        raise AdapterValidationError(f"history_days must be >= 1, got {history_days}")
    if schedule_days < 1:
        raise AdapterValidationError(f"schedule_days must be >= 1, got {schedule_days}")
    if max_calls < 1:
        raise AdapterValidationError(f"max_calls must be >= 1, got {max_calls}")
    if env_settings.mock_mode and not from_cache_only:
        raise LiveModeRequiredError(
            "MOCK_MODE=true blocks daily-sync network steps. Set MOCK_MODE=false or pass --from-cache-only."
        )

    resolved_provider = _resolve_provider(provider, league_config.league_id)
    active_redactor = (
        SecretRedactor(env_settings.all_secret_values())
        if redactor is None
        else redactor
    )
    cache_store = SQLiteCacheStore(env_settings.sqlite_db_path)
    stats_repo = StatsHistoryRepository(env_settings.sqlite_db_path)

    warnings: list[str] = []
    partial = False
    hard_cap_blocked = False

    # (a) Incremental history ingestion (degrades gracefully on hard cap / upstream failure)
    history_report: IngestionBatchReport | None = None
    try:
        history_report = _run_history_step(
            env_settings=env_settings,
            league_config=league_config,
            season=season,
            provider=resolved_provider,
            as_of_utc=as_of_utc,
            history_days=history_days,
            max_calls=max_calls,
            from_cache_only=from_cache_only,
            cache_store=cache_store,
            stats_repo=stats_repo,
            redactor=active_redactor,
            transport=transport,
            clock_fn=clock_fn,
        )
    except DailyHardCapExceededError as exc:
        hard_cap_blocked = True
        partial = True
        warnings.append(active_redactor.sanitize(f"history hard cap: {exc}"))
    except (ExternalAPIError, CacheEntryNotFoundError, SecretConfigurationError) as exc:
        partial = True
        warnings.append(active_redactor.sanitize(f"history step incomplete: {exc}"))
    else:
        if history_report.hard_cap_blocked:
            hard_cap_blocked = True
        if history_report.partial or history_report.hard_cap_blocked:
            partial = True
        warnings.extend(
            active_redactor.sanitize(w.message) for w in history_report.warnings
        )

    # (b) Idempotent offline settlement (ALWAYS executes regardless of step (a))
    settlement_report = auto_settle_league_signals(
        db_path=env_settings.sqlite_db_path,
        league_id=league_config.league_id,
        as_of_utc=as_of_utc,
        include_all_verdicts=include_all_verdicts,
        dry_run=False,
        redactor=active_redactor,
    )
    warnings.extend(
        active_redactor.sanitize(w) for w in settlement_report.warnings
    )

    # (c) Upcoming schedule ingestion
    schedule_report: IngestionBatchReport | None = None
    try:
        schedule_report = _run_schedule_step(
            env_settings=env_settings,
            league_config=league_config,
            season=season,
            provider=resolved_provider,
            as_of_utc=as_of_utc,
            schedule_days=schedule_days,
            from_cache_only=from_cache_only,
            cache_store=cache_store,
            stats_repo=stats_repo,
            redactor=active_redactor,
            transport=transport,
            clock_fn=clock_fn,
        )
    except DailyHardCapExceededError as exc:
        hard_cap_blocked = True
        partial = True
        warnings.append(active_redactor.sanitize(f"schedule hard cap: {exc}"))
    except (ExternalAPIError, CacheEntryNotFoundError, SecretConfigurationError) as exc:
        partial = True
        warnings.append(active_redactor.sanitize(f"schedule step incomplete: {exc}"))
    else:
        if schedule_report.hard_cap_blocked:
            hard_cap_blocked = True
        if schedule_report.partial or schedule_report.hard_cap_blocked:
            partial = True
        warnings.extend(
            active_redactor.sanitize(w.message) for w in schedule_report.warnings
        )

    # (d) Optional pre-tipoff closing odds capture (OFF by default to save Odds API quota)
    closing_report: ClosingOddsCaptureReport | None = None
    if capture_closing:
        try:
            closing_report = capture_closing_odds_for_league(
                env_settings=env_settings,
                league_config=league_config,
                as_of_utc=as_of_utc,
                include_all_verdicts=include_all_verdicts,
                from_cache_only=from_cache_only,
                transport=transport,
                clock_fn=clock_fn,
                redactor=active_redactor,
            )
        except DailyHardCapExceededError as exc:
            hard_cap_blocked = True
            partial = True
            warnings.append(active_redactor.sanitize(f"closing odds hard cap: {exc}"))
        except (
            ExternalAPIError,
            CacheEntryNotFoundError,
            SecretConfigurationError,
        ) as exc:
            partial = True
            warnings.append(
                active_redactor.sanitize(f"closing odds step incomplete: {exc}")
            )
        else:
            if closing_report.hard_cap_blocked:
                hard_cap_blocked = True
                partial = True
            warnings.extend(
                active_redactor.sanitize(w) for w in closing_report.warnings
            )

    # (e) Go-Live Gate progress summary reusing Spec 06 metrics engine.
    # Add 1 microsecond so settlements committed in step (b) at as_of_utc are not masked
    # by PaperTradingRepository._mask_future_settlement (settled_at_utc >= cutoff).
    paper_repo = PaperTradingRepository(
        env_settings.sqlite_db_path, redactor=active_redactor
    )
    metrics = paper_repo.build_metrics_report(
        league_id=league_config.league_id,
        as_of_utc=as_of_utc + timedelta(microseconds=1),
    )
    gate = metrics.go_live_gate
    go_live_progress = GoLiveProgressSummary(
        league_id=league_config.league_id,
        as_of_utc=as_of_utc,
        readiness_status=gate.readiness_status,
        settled_approved_signals=metrics.settled_approved_signals,
        min_signals_required=gate.min_signals_required,
        open_approved_signals=metrics.open_approved_signals,
        mean_clv_pct=metrics.mean_clv_pct,
        clv_sample_size=metrics.clv_sample_size,
        model_log_loss=metrics.model_log_loss,
        market_log_loss=metrics.market_log_loss,
        yield_pct=metrics.yield_pct,
        current_drawdown_fraction=metrics.current_drawdown_fraction,
        calibration_reviewed=gate.calibration_reviewed,
        blocking_reasons=gate.blocking_reasons,
    )

    return DailySyncReport(
        league_id=league_config.league_id,
        season=season,
        as_of_utc=as_of_utc,
        from_cache_only=from_cache_only,
        history_report=history_report,
        settlement_report=settlement_report,
        schedule_report=schedule_report,
        closing_report=closing_report,
        go_live_progress=go_live_progress,
        partial=partial,
        hard_cap_blocked=hard_cap_blocked,
        warnings=tuple(active_redactor.sanitize(w) for w in warnings),
    )


__all__ = ["run_daily_sync"]
