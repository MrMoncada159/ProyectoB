"""FastAPI web composition wrapping backend.api.create_app with static UI and strict CSP."""

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta, timezone
import mimetypes
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.adapters.clock import parse_utc_iso, validate_as_of_utc
from backend.adapters.exceptions import AdapterValidationError
from backend.adapters.stats_contracts import GameRecord, GameStatus, UtcDatetime
from backend.api import AppContainer, create_app
from backend.api.dependencies import require_league_config
from backend.core_math import STRICT
from backend.leagues import LeagueId
from backend.pipeline import (
    AnalyzeHighProbRequest,
    HighProbAnalysisResponse,
    HighProbBudgetResponse,
    InjuryAwareSignalOrchestrator,
    LeagueInjuriesSnapshot,
    LeagueLineMovementsResponse,
    RefreshScheduleRequest,
    analyze_high_prob_alternates,
    compute_league_line_movements,
    get_high_prob_budget,
    parse_schedule_date_param,
    refresh_league_schedule,
)
from backend.web.runtime import build_runtime_container

DEFAULT_FRONTEND_DIR: Path = Path(__file__).resolve().parents[2] / "frontend"
CSP_HEADER: str = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' blob: data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)


class ScheduledGameSummary(BaseModel):
    """Read-only scheduled matchup metadata for selector and beginner card display."""

    model_config = STRICT

    league_id: LeagueId
    game_id: str = Field(min_length=1, max_length=128)
    season: str = Field(min_length=4, max_length=32)
    tipoff_utc: UtcDatetime
    home_team_id: str = Field(min_length=1, max_length=64)
    home_team_name: str = Field(min_length=1, max_length=128)
    away_team_id: str = Field(min_length=1, max_length=64)
    away_team_name: str = Field(min_length=1, max_length=128)
    is_neutral_site: bool


class ScheduledGamesResponse(BaseModel):
    """Strict response payload returned by GET /api/v1/leagues/{league_id}/games."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    games: tuple[ScheduledGameSummary, ...]
    date_filter: str | None = None
    days_filter: int | None = None


class RefreshScheduleResponse(BaseModel):
    """Strict response payload returned by POST /api/v1/leagues/{league_id}/games/refresh."""

    model_config = STRICT

    league_id: LeagueId
    as_of_utc: UtcDatetime
    source: Literal[
        "espn_live",
        "espn_cache",
        "mock_fixture",
        "unsupported_league",
        "degraded",
    ]
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    days_requested: int = Field(ge=1, le=7)
    http_calls_made: int = Field(ge=0, le=7)
    games_upserted: int = Field(ge=0)
    hard_cap_blocked: bool = False
    partial: bool = False
    warnings: tuple[str, ...] = ()
    games: tuple[ScheduledGameSummary, ...] = ()


def _summarize_games(
    raw_games: Sequence[GameRecord],
    *,
    league_id: LeagueId,
    cutoff: datetime,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
) -> tuple[ScheduledGameSummary, ...]:
    filtered = sorted(
        (
            game
            for game in raw_games
            if game.league_id is league_id
            and game.status is GameStatus.SCHEDULED
            and game.tipoff_utc >= cutoff
            and (window_start is None or game.tipoff_utc >= window_start)
            and (window_end is None or game.tipoff_utc < window_end)
        ),
        key=lambda game: (game.tipoff_utc, game.game_id),
    )
    return tuple(
        ScheduledGameSummary(
            league_id=game.league_id,
            game_id=game.game_id,
            season=game.season,
            tipoff_utc=game.tipoff_utc,
            home_team_id=game.home_team_id,
            home_team_name=game.home_team_name,
            away_team_id=game.away_team_id,
            away_team_name=game.away_team_name,
            is_neutral_site=game.is_neutral_site,
        )
        for game in filtered
    )


def _resolve_optional_as_of_utc(
    container: AppContainer,
    as_of_utc: str | None,
) -> datetime:
    if as_of_utc is None or not as_of_utc.strip():
        return validate_as_of_utc(container.clock_fn())
    return parse_utc_iso(as_of_utc.strip())


def create_web_app(
    container: AppContainer | None = None,
    *,
    frontend_dir: Path | None = None,
) -> FastAPI:
    """Create FastAPI web application serving /api/v1 plus offline static frontend assets."""
    mimetypes.add_type("text/javascript", ".mjs", strict=False)
    active_container = build_runtime_container() if container is None else container
    static_dir = (
        DEFAULT_FRONTEND_DIR if frontend_dir is None else frontend_dir
    ).resolve()
    index_path = static_dir / "index.html"

    app = create_app(active_container)

    @app.get(
        "/api/v1/leagues/{league_id}/games",
        response_model=ScheduledGamesResponse,
    )
    def list_scheduled_league_games(
        league_id: str,
        as_of_utc: Annotated[str | None, Query()] = None,
        date: Annotated[str | None, Query()] = None,
        days: Annotated[int | None, Query(ge=1, le=7)] = None,
    ) -> ScheduledGamesResponse:
        """Return strictly read-only scheduled matchups for one league (zero network)."""
        cfg = require_league_config(active_container, league_id)
        cutoff = _resolve_optional_as_of_utc(active_container, as_of_utc)
        cleaned_date = None if (date is None or not date.strip()) else date.strip()
        if cleaned_date is not None and days is not None:
            raise AdapterValidationError(
                "Query parameters 'date' and 'days' are mutually exclusive"
            )
        window_start: datetime | None = None
        window_end: datetime | None = None
        if cleaned_date is not None:
            parsed_date = parse_schedule_date_param(cleaned_date, "date")
            window_start = datetime(
                parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=timezone.utc
            )
            window_end = window_start + timedelta(days=1)
        elif days is not None:
            window_start = cutoff
            end_d = cutoff.date() + timedelta(days=days)
            window_end = datetime(end_d.year, end_d.month, end_d.day, tzinfo=timezone.utc)
        raw_games = active_container.games_provider(cfg.league_id, cutoff)
        summaries = _summarize_games(
            raw_games,
            league_id=cfg.league_id,
            cutoff=cutoff,
            window_start=window_start,
            window_end=window_end,
        )
        return ScheduledGamesResponse(
            league_id=cfg.league_id,
            as_of_utc=cutoff,
            games=summaries,
            date_filter=cleaned_date,
            days_filter=days,
        )

    @app.post(
        "/api/v1/leagues/{league_id}/games/refresh",
        response_model=RefreshScheduleResponse,
    )
    def refresh_scheduled_league_games(
        league_id: str,
        body: RefreshScheduleRequest | None = None,
    ) -> RefreshScheduleResponse:
        """Explicitly refresh 1..7 days of upcoming schedule from ESPN with cap/mock safety."""
        cfg = require_league_config(active_container, league_id)
        cutoff = validate_as_of_utc(active_container.clock_fn())
        req = RefreshScheduleRequest() if body is None else body
        report = refresh_league_schedule(
            env_settings=active_container.env_settings,
            league_config=cfg,
            as_of_utc=cutoff,
            days=req.days,
            start_date=req.start_date,
            models_dir=active_container.env_settings.sqlite_db_path.parent / "models",
            clock_fn=active_container.clock_fn,
            redactor=active_container.redactor,
        )
        start_d = parse_schedule_date_param(report.start_date, "start_date")
        win_start = datetime(start_d.year, start_d.month, start_d.day, tzinfo=timezone.utc)
        win_end = win_start + timedelta(days=report.days_requested)
        raw_games = active_container.games_provider(cfg.league_id, cutoff)
        summaries = _summarize_games(
            raw_games,
            league_id=cfg.league_id,
            cutoff=cutoff,
            window_start=win_start,
            window_end=win_end,
        )
        return RefreshScheduleResponse(
            league_id=cfg.league_id,
            as_of_utc=cutoff,
            source=report.source,
            start_date=report.start_date,
            days_requested=report.days_requested,
            http_calls_made=report.http_calls_made,
            games_upserted=report.games_upserted,
            hard_cap_blocked=report.hard_cap_blocked,
            partial=report.partial,
            warnings=report.warnings,
            games=summaries,
        )

    @app.get(
        "/api/v1/leagues/{league_id}/injuries",
        response_model=LeagueInjuriesSnapshot,
    )
    def get_league_injuries_endpoint(
        league_id: str,
        as_of_utc: Annotated[str | None, Query()] = None,
    ) -> LeagueInjuriesSnapshot:
        """Return strictly fail-safe read-only league injuries snapshot (zero secrets)."""
        cfg = require_league_config(active_container, league_id)
        cutoff = _resolve_optional_as_of_utc(active_container, as_of_utc)
        if isinstance(active_container.orchestrator, InjuryAwareSignalOrchestrator):
            return active_container.orchestrator.get_league_injuries(
                cfg.league_id, cutoff
            )
        return LeagueInjuriesSnapshot(
            league_id=cfg.league_id,
            as_of_utc=cutoff,
            fetched_at_utc=None,
            source="unavailable",
            from_cache=False,
            is_stale=False,
            degraded=True,
            teams={},
            warnings=("injuries_provider_not_configured",),
        )

    @app.get(
        "/api/v1/leagues/{league_id}/line-movements",
        response_model=LeagueLineMovementsResponse,
    )
    def get_league_line_movements_endpoint(
        league_id: str,
        as_of_utc: Annotated[str | None, Query()] = None,
    ) -> LeagueLineMovementsResponse:
        """Return strictly read-only causal line movements for one league (zero network)."""
        cfg = require_league_config(active_container, league_id)
        cutoff = _resolve_optional_as_of_utc(active_container, as_of_utc)
        return compute_league_line_movements(
            db_path=active_container.paper_repo.db_path,
            league_id=cfg.league_id,
            as_of_utc=cutoff,
        )

    @app.get(
        "/api/v1/leagues/{league_id}/high-prob/budget",
        response_model=HighProbBudgetResponse,
    )
    def get_high_prob_budget_endpoint(
        league_id: str,
        as_of_utc: Annotated[str | None, Query()] = None,
        game_id: Annotated[str | None, Query()] = None,
        regions: Annotated[str | None, Query()] = None,
    ) -> HighProbBudgetResponse:
        """Return strictly read-only pre-flight quota check for Spec 15 (zero network)."""
        cfg = require_league_config(active_container, league_id)
        cutoff = _resolve_optional_as_of_utc(active_container, as_of_utc)
        games = (
            active_container.games_provider(cfg.league_id, cutoff)
            if game_id is not None and game_id.strip()
            else ()
        )
        return get_high_prob_budget(
            cache_store=active_container.cache_store,
            env_settings=active_container.env_settings,
            league_config=cfg,
            as_of_utc=cutoff,
            games=games,
            game_id=game_id,
            regions=regions,
            redactor=active_container.redactor,
        )

    @app.post(
        "/api/v1/leagues/{league_id}/analyze/high-prob",
        response_model=HighProbAnalysisResponse,
    )
    def analyze_high_prob_endpoint(
        league_id: str,
        body: AnalyzeHighProbRequest,
    ) -> HighProbAnalysisResponse:
        """Run on-demand High-Probability (>= 67%) alternate line analysis."""
        cfg = require_league_config(active_container, league_id)
        cutoff = validate_as_of_utc(body.as_of_utc)
        games = active_container.games_provider(cfg.league_id, cutoff)
        model = active_container.model_provider(cfg.league_id, cutoff)
        injuries_fn = (
            active_container.orchestrator.get_league_injuries
            if isinstance(active_container.orchestrator, InjuryAwareSignalOrchestrator)
            else None
        )
        return analyze_high_prob_alternates(
            league_config=cfg,
            games=games,
            odds_client=active_container.odds_client,
            cache_store=active_container.cache_store,
            env_settings=active_container.env_settings,
            stats_repo=active_container.stats_repo,
            paper_repo=active_container.paper_repo,
            gemini_client=active_container.gemini_client,
            fitted_model=model,
            as_of_utc=cutoff,
            request=body,
            injuries_snapshot_fn=injuries_fn,
            redactor=active_container.redactor,
            clock_fn=active_container.clock_fn,
        )

    @app.middleware("http")
    async def _security_headers_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP_HEADER
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path == "/" or request.url.path.startswith("/assets"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(index_path, media_type="text/html")

    app.mount("/assets", StaticFiles(directory=str(static_dir)), name="assets")
    return app


__all__ = [
    "CSP_HEADER",
    "DEFAULT_FRONTEND_DIR",
    "LeagueInjuriesSnapshot",
    "LeagueLineMovementsResponse",
    "RefreshScheduleRequest",
    "RefreshScheduleResponse",
    "ScheduledGameSummary",
    "ScheduledGamesResponse",
    "create_web_app",
]
