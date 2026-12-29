"""Dual-mode runtime container builder for the local FastAPI web application."""

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from backend.adapters.clock import format_utc_iso, parse_utc_iso, utc_now, validate_as_of_utc
from backend.adapters.env_settings import EnvSettings, ExternalProvider, load_env_settings
from backend.adapters.exceptions import DataLeakageError, FixtureLoadError
from backend.adapters.http_client import ResilientHttpClient
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_contracts import GameRecord, GameStatus, TeamBoxScoreRecord
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.api.dependencies import AppContainer
from backend.gemini import build_gemini_client
from backend.leagues import LeagueConfig, LeagueId, load_all_league_configs
from backend.modeling import (
    FeatureBuilder,
    FittedProjectionModel,
    TargetGame,
    TrainingSample,
    fit_projection_model,
)
from backend.odds import OddsSnapshotRepository, build_odds_client
from backend.pipeline import (
    DEFAULT_LEAGUE_SANITY_POLICIES,
    ESPN_NBA_BASE_URL,
    EspnInjuriesClient,
    GuardedSignalOrchestrator,
    MockInjuriesClient,
    PersistedModelArtifact,
    list_scheduled_games,
    load_persisted_model,
    model_artifact_path,
)
from backend.services import (
    ModelUnavailableError,
    PaperTradingRepository,
)

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
DEFAULT_WEB_FIXTURES_DIR: Path = REPO_ROOT / "tests" / "fixtures" / "web"
DEFAULT_MODELING_FIXTURES_DIR: Path = REPO_ROOT / "tests" / "fixtures" / "modeling"
MOCK_CLOCK_UTC: datetime = datetime(2027, 7, 17, 16, 0, 0, tzinfo=timezone.utc)


def _parse_game_record(raw: object) -> GameRecord:
    if not isinstance(raw, dict):
        raise FixtureLoadError("Expected JSON object for GameRecord fixture entry")
    data = dict(raw)
    data["league_id"] = LeagueId(str(data["league_id"]))
    data["status"] = GameStatus(str(data["status"]))
    data["tipoff_utc"] = parse_utc_iso(str(data["tipoff_utc"]))
    data["updated_at_utc"] = parse_utc_iso(str(data["updated_at_utc"]))
    return GameRecord.model_validate(data)


def _parse_box_score_record(raw: object) -> TeamBoxScoreRecord:
    if not isinstance(raw, dict):
        raise FixtureLoadError(
            "Expected JSON object for TeamBoxScoreRecord fixture entry"
        )
    data = dict(raw)
    data["league_id"] = LeagueId(str(data["league_id"]))
    data["tipoff_utc"] = parse_utc_iso(str(data["tipoff_utc"]))
    return TeamBoxScoreRecord.model_validate(data)


def _load_scheduled_games(web_fixtures_dir: Path, league_id: LeagueId) -> tuple[GameRecord, ...]:
    path = web_fixtures_dir / league_id.value / "scheduled_games.json"
    if not path.is_file():
        raise FixtureLoadError(f"Scheduled games fixture not found: {path}")
    try:
        raw_list: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FixtureLoadError(f"Failed loading scheduled games fixture {path}: {exc}") from exc
    if not isinstance(raw_list, list):
        raise FixtureLoadError(f"Expected JSON list in {path}")
    games = tuple(_parse_game_record(item) for item in raw_list)
    for game in games:
        if game.league_id is not league_id:
            raise FixtureLoadError(
                f"League mismatch in {path}: expected {league_id.value}, got {game.league_id.value}"
            )
    return games


def _load_modeling_league_history(
    modeling_fixtures_dir: Path,
    league_id: LeagueId,
) -> tuple[list[GameRecord], dict[str, tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]]]:
    league_dir = modeling_fixtures_dir / league_id.value
    games_path = league_dir / "games.json"
    boxes_path = league_dir / "box_scores.json"
    if not games_path.is_file() or not boxes_path.is_file():
        raise FixtureLoadError(f"Missing modeling fixtures in {league_dir}")
    try:
        raw_games: object = json.loads(games_path.read_text(encoding="utf-8"))
        raw_boxes: object = json.loads(boxes_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FixtureLoadError(f"Failed reading modeling fixtures in {league_dir}: {exc}") from exc
    if not isinstance(raw_games, list) or not isinstance(raw_boxes, dict):
        raise FixtureLoadError(f"Invalid modeling fixture structure in {league_dir}")

    games = [_parse_game_record(item) for item in raw_games]
    box_pairs: dict[str, tuple[TeamBoxScoreRecord, TeamBoxScoreRecord]] = {}
    for gid, pair in raw_boxes.items():
        if not isinstance(pair, list) or len(pair) != 2:
            raise FixtureLoadError(
                f"Expected exactly 2 box scores for {gid} in {boxes_path}"
            )
        box_pairs[str(gid)] = (
            _parse_box_score_record(pair[0]),
            _parse_box_score_record(pair[1]),
        )
    return games, box_pairs


def _seed_and_fit_mock_league(
    *,
    league_config: LeagueConfig,
    stats_repo: StatsHistoryRepository,
    modeling_fixtures_dir: Path,
    clock_utc: datetime,
) -> FittedProjectionModel:
    league_id = league_config.league_id
    existing = stats_repo.list_completed_games(
        league_id=league_id, as_of_utc=clock_utc
    )
    if not existing:
        games, box_pairs = _load_modeling_league_history(
            modeling_fixtures_dir, league_id
        )
        stats_repo.upsert_games(league_id=league_id, games=games)
        for game in games:
            pair = box_pairs.get(game.game_id)
            if game.status is GameStatus.FINAL and pair is not None:
                stats_repo.upsert_game_box_scores(
                    league_id=league_id,
                    game=game,
                    box_scores=pair,
                )
        finals = sorted(
            (g for g in games if g.status is GameStatus.FINAL),
            key=lambda item: (item.tipoff_utc, item.game_id),
        )
    else:
        finals = sorted(existing, key=lambda item: (item.tipoff_utc, item.game_id))

    if not finals:
        raise ModelUnavailableError(
            f"No completed games available to fit mock model for {league_id.value}"
        )

    fit_cutoff = min(clock_utc, finals[-1].tipoff_utc + timedelta(hours=5))
    builder = FeatureBuilder(repository=stats_repo, league_config=league_config)
    samples: list[TrainingSample] = []
    for game in finals:
        features = builder.build_matchup_features(
            target=TargetGame.from_game_record(game),
            as_of_utc=game.tipoff_utc,
        )
        if features.critical_data_complete:
            samples.append(TrainingSample.from_game(features, game))

    return fit_projection_model(
        league_config=league_config,
        season=finals[0].season,
        samples=samples,
        fit_as_of_utc=fit_cutoff,
    )


def _build_mock_container(
    *,
    env: EnvSettings,
    redactor: SecretRedactor,
    cache_store: SQLiteCacheStore,
    stats_repo: StatsHistoryRepository,
    odds_repo: OddsSnapshotRepository,
    paper_repo: PaperTradingRepository,
    league_configs: Mapping[LeagueId, LeagueConfig],
    web_fixtures_dir: Path,
    modeling_fixtures_dir: Path,
) -> AppContainer:
    clock_utc = validate_as_of_utc(MOCK_CLOCK_UTC)

    def _clock_fn() -> datetime:
        return clock_utc

    odds_client = build_odds_client(
        env_settings=env,
        cache_store=cache_store,
        fixtures_dir=web_fixtures_dir,
        clock_fn=_clock_fn,
    )
    gemini_client = build_gemini_client(
        env_settings=env,
        cache_store=cache_store,
        fixtures_dir=web_fixtures_dir,
        clock_fn=_clock_fn,
    )
    injuries_client = MockInjuriesClient(
        fixtures_dir=web_fixtures_dir,
        redactor=redactor,
        clock_fn=_clock_fn,
    )
    orchestrator = GuardedSignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        gemini_client=gemini_client,
        injuries_provider=injuries_client,
        sanity_policies=DEFAULT_LEAGUE_SANITY_POLICIES,
        redactor=redactor,
        clock_fn=_clock_fn,
    )
    model_cache: dict[LeagueId, FittedProjectionModel] = {}

    def _model_provider(
        league_id: LeagueId,
        _cutoff: datetime,
    ) -> FittedProjectionModel:
        cached = model_cache.get(league_id)
        if cached is not None:
            return cached
        cfg = league_configs.get(league_id)
        if cfg is None:
            raise ModelUnavailableError(f"League {league_id.value!r} is not configured")
        fitted = _seed_and_fit_mock_league(
            league_config=cfg,
            stats_repo=stats_repo,
            modeling_fixtures_dir=modeling_fixtures_dir,
            clock_utc=clock_utc,
        )
        model_cache[league_id] = fitted
        return fitted

    def _games_provider(
        league_id: LeagueId,
        _cutoff: datetime,
    ) -> tuple[GameRecord, ...]:
        return _load_scheduled_games(web_fixtures_dir, league_id)

    return AppContainer(
        env_settings=env,
        redactor=redactor,
        cache_store=cache_store,
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        orchestrator=orchestrator,
        league_configs=league_configs,
        odds_client=odds_client,
        gemini_client=gemini_client,
        model_provider=_model_provider,
        games_provider=_games_provider,
        clock_fn=_clock_fn,
    )


def _build_live_container(
    *,
    env: EnvSettings,
    redactor: SecretRedactor,
    cache_store: SQLiteCacheStore,
    stats_repo: StatsHistoryRepository,
    odds_repo: OddsSnapshotRepository,
    paper_repo: PaperTradingRepository,
    league_configs: Mapping[LeagueId, LeagueConfig],
    models_dir: Path,
) -> AppContainer:
    odds_client = build_odds_client(
        env_settings=env,
        cache_store=cache_store,
        clock_fn=utc_now,
    )
    gemini_client = build_gemini_client(
        env_settings=env,
        cache_store=cache_store,
        clock_fn=utc_now,
    )
    espn_http = ResilientHttpClient(
        provider=ExternalProvider.NBA_API,
        base_url=ESPN_NBA_BASE_URL,
        cache_store=cache_store,
        daily_limit=env.daily_limit_for(ExternalProvider.NBA_API),
        redactor=redactor,
        clock_fn=utc_now,
    )
    injuries_client = EspnInjuriesClient(
        cache_store=cache_store,
        http_client=espn_http,
        redactor=redactor,
        clock_fn=utc_now,
    )
    orchestrator = GuardedSignalOrchestrator(
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        gemini_client=gemini_client,
        injuries_provider=injuries_client,
        sanity_policies=DEFAULT_LEAGUE_SANITY_POLICIES,
        redactor=redactor,
        clock_fn=utc_now,
    )
    live_model_cache: dict[LeagueId, tuple[int, int, PersistedModelArtifact]] = {}

    def _live_model_provider(
        league_id: LeagueId,
        cutoff: datetime,
    ) -> FittedProjectionModel:
        validated_cutoff = validate_as_of_utc(cutoff)
        cfg = league_configs.get(league_id)
        if cfg is None:
            raise ModelUnavailableError(f"League {league_id.value!r} is not configured")
        artifact_path = model_artifact_path(models_dir, league_id)
        try:
            stat = artifact_path.stat()
        except OSError as exc:
            live_model_cache.pop(league_id, None)
            raise ModelUnavailableError(
                f"No persisted live model available for {league_id.value} "
                f"at {artifact_path} (silent fallback to mock fixtures is prohibited)"
            ) from exc

        sig = (stat.st_mtime_ns, stat.st_size)
        cached = live_model_cache.get(league_id)
        if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
            if cached[2].model.fit_as_of_utc > validated_cutoff:
                raise DataLeakageError(
                    f"Persisted model for {league_id.value} has "
                    f"fit_as_of_utc={format_utc_iso(cached[2].model.fit_as_of_utc)} > "
                    f"as_of_utc={format_utc_iso(validated_cutoff)}"
                )
            return cached[2].model

        try:
            artifact = load_persisted_model(
                models_dir=models_dir,
                league_config=cfg,
                as_of_utc=validated_cutoff,
            )
        except ModelUnavailableError:
            live_model_cache.pop(league_id, None)
            raise
        live_model_cache[league_id] = (sig[0], sig[1], artifact)
        return artifact.model

    def _live_games_provider(
        league_id: LeagueId,
        cutoff: datetime,
    ) -> tuple[GameRecord, ...]:
        validated_cutoff = validate_as_of_utc(cutoff)
        return list_scheduled_games(
            db_path=env.sqlite_db_path,
            league_id=league_id,
            not_before_utc=validated_cutoff,
        )

    return AppContainer(
        env_settings=env,
        redactor=redactor,
        cache_store=cache_store,
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        orchestrator=orchestrator,
        league_configs=league_configs,
        odds_client=odds_client,
        gemini_client=gemini_client,
        model_provider=_live_model_provider,
        games_provider=_live_games_provider,
        clock_fn=utc_now,
    )


def build_runtime_container(
    env_settings: EnvSettings | None = None,
    *,
    db_path: Path | None = None,
    web_fixtures_dir: Path | None = None,
    modeling_fixtures_dir: Path | None = None,
    models_dir: Path | None = None,
) -> AppContainer:
    """Build AppContainer for MOCK_MODE=true offline demo or strict live mode."""
    base_env = load_env_settings() if env_settings is None else env_settings
    env = (
        base_env
        if db_path is None
        else base_env.model_copy(update={"sqlite_db_path": db_path})
    )
    redactor = SecretRedactor(env.all_secret_values())
    cache_store = SQLiteCacheStore(env.sqlite_db_path)
    stats_repo = StatsHistoryRepository(env.sqlite_db_path)
    odds_repo = OddsSnapshotRepository(env.sqlite_db_path)
    paper_repo = PaperTradingRepository(env.sqlite_db_path, redactor=redactor)
    league_configs = load_all_league_configs()

    if env.mock_mode:
        return _build_mock_container(
            env=env,
            redactor=redactor,
            cache_store=cache_store,
            stats_repo=stats_repo,
            odds_repo=odds_repo,
            paper_repo=paper_repo,
            league_configs=league_configs,
            web_fixtures_dir=(
                DEFAULT_WEB_FIXTURES_DIR if web_fixtures_dir is None else web_fixtures_dir
            ),
            modeling_fixtures_dir=(
                DEFAULT_MODELING_FIXTURES_DIR
                if modeling_fixtures_dir is None
                else modeling_fixtures_dir
            ),
        )
    resolved_models_dir = (
        env.sqlite_db_path.parent / "models" if models_dir is None else models_dir
    )
    return _build_live_container(
        env=env,
        redactor=redactor,
        cache_store=cache_store,
        stats_repo=stats_repo,
        odds_repo=odds_repo,
        paper_repo=paper_repo,
        league_configs=league_configs,
        models_dir=resolved_models_dir,
    )


__all__ = [
    "DEFAULT_MODELING_FIXTURES_DIR",
    "DEFAULT_WEB_FIXTURES_DIR",
    "MOCK_CLOCK_UTC",
    "build_runtime_container",
]
