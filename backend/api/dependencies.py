"""Injectable FastAPI dependency container avoiding mutable global state."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from fastapi import Request

from backend.adapters.clock import utc_now
from backend.adapters.env_settings import EnvSettings
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_contracts import GameRecord
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.gemini import GeminiContextClient
from backend.leagues import LeagueConfig, LeagueId
from backend.modeling import FittedProjectionModel
from backend.odds import OddsClient, OddsSnapshotRepository
from backend.services.exceptions import SignalNotFoundError
from backend.services.orchestrator import SignalOrchestrator
from backend.services.repository import PaperTradingRepository


@dataclass(frozen=True)
class AppContainer:
    """Explicit runtime wiring injected into create_app(container)."""

    env_settings: EnvSettings
    redactor: SecretRedactor
    cache_store: SQLiteCacheStore
    stats_repo: StatsHistoryRepository
    odds_repo: OddsSnapshotRepository
    paper_repo: PaperTradingRepository
    orchestrator: SignalOrchestrator
    league_configs: Mapping[LeagueId, LeagueConfig]
    odds_client: OddsClient
    gemini_client: GeminiContextClient
    model_provider: Callable[[LeagueId, datetime], FittedProjectionModel]
    games_provider: Callable[[LeagueId, datetime], Sequence[GameRecord]]
    clock_fn: Callable[[], datetime] = utc_now
    api_version: str = "1.0.0"


def get_container(request: Request) -> AppContainer:
    """Retrieve the injected AppContainer from FastAPI app state."""
    container: AppContainer = request.app.state.container
    return container


def require_league_config(
    container: AppContainer,
    raw_league_id: str,
) -> LeagueConfig:
    """Resolve a path league_id into its isolated LeagueConfig or raise 404."""
    try:
        league_id = LeagueId(raw_league_id)
    except ValueError as exc:
        raise SignalNotFoundError(f"Unknown league {raw_league_id!r}") from exc
    config = container.league_configs.get(league_id)
    if config is None:
        raise SignalNotFoundError(f"League {raw_league_id!r} is not configured")
    return config


__all__ = [
    "AppContainer",
    "get_container",
    "require_league_config",
]
