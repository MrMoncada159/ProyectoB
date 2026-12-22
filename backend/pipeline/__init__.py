"""Live operational pipeline for ingestion, walk-forward training, persistence, and CLI."""

from backend.pipeline.api_basketball_ingestor import (
    ApiBasketballIngestor,
    parse_api_basketball_games_payload,
    parse_enriched_box_scores_payload,
)
from backend.pipeline.canonical_teams import (
    NBA_CANONICAL_TEAMS,
    resolve_nba_by_api_basketball_id,
    resolve_nba_by_espn_tricode,
    resolve_nba_by_stats_id,
    resolve_nba_by_tricode,
)
from backend.pipeline.cli import build_parser, inspect_pipeline_status, main
from backend.pipeline.contracts import (
    CanonicalTeamEntry,
    IngestionBatchReport,
    LeaguePipelineStatus,
    PersistedModelArtifact,
    PipelineStatusReport,
    ProviderQuotaStatus,
    TrainingCliReport,
    compute_canonical_payload_sha256,
)
from backend.pipeline.db_queries import (
    count_league_rows,
    list_completed_game_ids_with_box_scores,
    list_final_games_missing_box_scores,
    list_games_for_season,
    list_scheduled_games,
)
from backend.pipeline.espn_ingestor import (
    ESPN_NBA_BASE_URL,
    ESPN_SCOREBOARD_ENDPOINT,
    ESPN_SUMMARY_ENDPOINT,
    HISTORICAL_IMMUTABLE_TTL_SECONDS,
    EspnStatsIngestor,
    parse_espn_scoreboard_payload,
    parse_espn_summary_payload,
)
from backend.pipeline.exceptions import (
    CacheEntryNotFoundError,
    CanonicalTeamNotFoundError,
    DataLeakageError,
    InvalidAsOfUtcError,
    LeagueIsolationError,
    LiveModeRequiredError,
    ModelConfigMismatchError,
    ModelQualityGateError,
    ModelUnavailableError,
    PipelineError,
    WalkForwardInsufficientDataError,
)
from backend.pipeline.model_store import (
    compute_artifact_sha256,
    load_persisted_model,
    model_artifact_path,
    persist_model_artifact,
)
from backend.pipeline.nba_bulk import (
    NBA_STATS_HEADERS,
    NbaLeagueGameLogIngestor,
    normalize_nba_season,
)
from backend.pipeline.trainer import train_and_persist_league_model

__all__ = [
    "ApiBasketballIngestor",
    "CacheEntryNotFoundError",
    "CanonicalTeamEntry",
    "CanonicalTeamNotFoundError",
    "DataLeakageError",
    "ESPN_NBA_BASE_URL",
    "ESPN_SCOREBOARD_ENDPOINT",
    "ESPN_SUMMARY_ENDPOINT",
    "EspnStatsIngestor",
    "HISTORICAL_IMMUTABLE_TTL_SECONDS",
    "IngestionBatchReport",
    "InvalidAsOfUtcError",
    "LeagueIsolationError",
    "LeaguePipelineStatus",
    "LiveModeRequiredError",
    "ModelConfigMismatchError",
    "ModelQualityGateError",
    "ModelUnavailableError",
    "NBA_CANONICAL_TEAMS",
    "NBA_STATS_HEADERS",
    "NbaLeagueGameLogIngestor",
    "PersistedModelArtifact",
    "PipelineError",
    "PipelineStatusReport",
    "ProviderQuotaStatus",
    "TrainingCliReport",
    "WalkForwardInsufficientDataError",
    "build_parser",
    "compute_artifact_sha256",
    "compute_canonical_payload_sha256",
    "count_league_rows",
    "inspect_pipeline_status",
    "list_completed_game_ids_with_box_scores",
    "list_final_games_missing_box_scores",
    "list_games_for_season",
    "list_scheduled_games",
    "load_persisted_model",
    "main",
    "model_artifact_path",
    "normalize_nba_season",
    "parse_api_basketball_games_payload",
    "parse_enriched_box_scores_payload",
    "parse_espn_scoreboard_payload",
    "parse_espn_summary_payload",
    "persist_model_artifact",
    "resolve_nba_by_api_basketball_id",
    "resolve_nba_by_espn_tricode",
    "resolve_nba_by_stats_id",
    "resolve_nba_by_tricode",
    "train_and_persist_league_model",
]
