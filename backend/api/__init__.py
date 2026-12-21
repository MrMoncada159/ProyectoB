"""Public API for the FastAPI REST layer serving Paper Trading and Spec 07 UI."""

from backend.api.app import create_app
from backend.api.dependencies import AppContainer, get_container, require_league_config
from backend.api.error_handlers import register_error_handlers
from backend.api.routes import router
from backend.api.schemas import (
    AnalyzeGameRequest,
    AnalyzeSlateRequest,
    CalibrationReviewRequest,
    ErrorResponse,
    LeagueStatusResponse,
    LeagueSummaryResponse,
    ManualGeminiResponse,
    SettleSignalRequest,
    SignalsListResponse,
)

__all__ = [
    "AnalyzeGameRequest",
    "AnalyzeSlateRequest",
    "AppContainer",
    "CalibrationReviewRequest",
    "ErrorResponse",
    "LeagueStatusResponse",
    "LeagueSummaryResponse",
    "ManualGeminiResponse",
    "SettleSignalRequest",
    "SignalsListResponse",
    "create_app",
    "get_container",
    "register_error_handlers",
    "require_league_config",
    "router",
]
