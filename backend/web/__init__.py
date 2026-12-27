"""Additive FastAPI web host package for the Basketball Value Engine frontend."""

from backend.web.app import (
    CSP_HEADER,
    DEFAULT_FRONTEND_DIR,
    LeagueInjuriesSnapshot,
    LeagueLineMovementsResponse,
    RefreshScheduleRequest,
    RefreshScheduleResponse,
    ScheduledGameSummary,
    ScheduledGamesResponse,
    create_web_app,
)
from backend.web.runtime import (
    DEFAULT_MODELING_FIXTURES_DIR,
    DEFAULT_WEB_FIXTURES_DIR,
    MOCK_CLOCK_UTC,
    build_runtime_container,
)

__all__ = [
    "CSP_HEADER",
    "DEFAULT_FRONTEND_DIR",
    "DEFAULT_MODELING_FIXTURES_DIR",
    "DEFAULT_WEB_FIXTURES_DIR",
    "LeagueInjuriesSnapshot",
    "LeagueLineMovementsResponse",
    "MOCK_CLOCK_UTC",
    "RefreshScheduleRequest",
    "RefreshScheduleResponse",
    "ScheduledGameSummary",
    "ScheduledGamesResponse",
    "build_runtime_container",
    "create_web_app",
]
