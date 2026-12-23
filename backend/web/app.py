"""FastAPI web composition wrapping backend.api.create_app with static UI and strict CSP."""

from collections.abc import Awaitable, Callable
import mimetypes
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.adapters.clock import parse_utc_iso, validate_as_of_utc
from backend.adapters.stats_contracts import GameStatus, UtcDatetime
from backend.api import AppContainer, create_app
from backend.api.dependencies import require_league_config
from backend.core_math import STRICT
from backend.leagues import LeagueId
from backend.pipeline import (
    InjuryAwareSignalOrchestrator,
    LeagueInjuriesSnapshot,
    LeagueLineMovementsResponse,
    compute_league_line_movements,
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
    ) -> ScheduledGamesResponse:
        """Return strictly read-only scheduled matchups for one league (zero network)."""
        cfg = require_league_config(active_container, league_id)
        cutoff = (
            validate_as_of_utc(active_container.clock_fn())
            if as_of_utc is None
            else parse_utc_iso(as_of_utc)
        )
        raw_games = active_container.games_provider(cfg.league_id, cutoff)
        filtered = sorted(
            (
                game
                for game in raw_games
                if game.league_id is cfg.league_id
                and game.status is GameStatus.SCHEDULED
                and game.tipoff_utc >= cutoff
            ),
            key=lambda game: (game.tipoff_utc, game.game_id),
        )
        summaries = tuple(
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
        return ScheduledGamesResponse(
            league_id=cfg.league_id,
            as_of_utc=cutoff,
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
        cutoff = (
            validate_as_of_utc(active_container.clock_fn())
            if as_of_utc is None
            else parse_utc_iso(as_of_utc)
        )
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
        cutoff = (
            validate_as_of_utc(active_container.clock_fn())
            if as_of_utc is None
            else parse_utc_iso(as_of_utc)
        )
        return compute_league_line_movements(
            db_path=active_container.paper_repo.db_path,
            league_id=cfg.league_id,
            as_of_utc=cutoff,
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
        if active_container.env_settings.mock_mode and (
            request.url.path == "/" or request.url.path.startswith("/assets")
        ):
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
    "ScheduledGameSummary",
    "ScheduledGamesResponse",
    "create_web_app",
]
