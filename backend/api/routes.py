"""FastAPI REST routes exposing the 11 /api/v1 endpoints for Paper Trading and Spec 07."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile

from backend.adapters.clock import parse_utc_iso, validate_as_of_utc
from backend.adapters.env_settings import ExternalProvider
from backend.api.dependencies import (
    AppContainer,
    get_container,
    require_league_config,
)
from backend.api.schemas import (
    AnalyzeGameRequest,
    AnalyzeSlateRequest,
    CalibrationReviewRequest,
    LeagueStatusResponse,
    LeagueSummaryResponse,
    ManualGeminiResponse,
    SettleSignalRequest,
    SignalsListResponse,
)
from backend.gemini import (
    AllowedImageMimeType,
    GeminiAuditRequest,
    ImageAttachment,
    SignalVerdict,
)
from backend.odds import match_odds_events_to_games
from backend.services.contracts import (
    CalibrationReviewRecord,
    GameAnalysisResult,
    LeagueMetricsReport,
    ProviderQuotaStatus,
    SignalRecord,
    SignalStatus,
    SlateAnalysisResult,
    SystemStatusReport,
)
from backend.services.exceptions import AdapterValidationError, SignalNotFoundError

router = APIRouter(prefix="/api/v1")

ContainerDep = Annotated[AppContainer, Depends(get_container)]


@router.get("/system/status", response_model=SystemStatusReport)
def get_system_status(container: ContainerDep) -> SystemStatusReport:
    """Expose mock mode and daily UTC Hard Cap usage with zero secrets."""
    now_utc = validate_as_of_utc(container.clock_fn())
    usage_date = now_utc.strftime("%Y-%m-%d")
    providers: list[ProviderQuotaStatus] = []
    warnings: list[str] = []
    if container.env_settings.mock_mode:
        warnings.append("MOCK_MODE is active: external APIs use deterministic fixtures")

    for provider in ExternalProvider:
        used = container.cache_store.count_usage(
            provider=provider, usage_date_utc=usage_date
        )
        limit = container.env_settings.daily_limit_for(provider)
        remaining = max(0, limit - used)
        cap_reached = used >= limit
        if cap_reached:
            warnings.append(
                f"Daily hard cap reached for {provider.value} ({used}/{limit})"
            )
        providers.append(
            ProviderQuotaStatus(
                provider=provider,
                usage_date_utc=usage_date,
                used=used,
                limit=limit,
                remaining=remaining,
                cap_reached=cap_reached,
            )
        )

    return SystemStatusReport(
        mock_mode=container.env_settings.mock_mode,
        server_time_utc=now_utc,
        usage_date_utc=usage_date,
        api_version=container.api_version,
        providers=tuple(providers),
        warnings=tuple(warnings),
    )


@router.get("/leagues", response_model=tuple[LeagueSummaryResponse, ...])
def list_leagues(container: ContainerDep) -> tuple[LeagueSummaryResponse, ...]:
    """List isolated configured leagues and their current Go-Live Gate status."""
    now_utc = validate_as_of_utc(container.clock_fn())
    summaries: list[LeagueSummaryResponse] = []
    for league_id in sorted(container.league_configs, key=lambda item: item.value):
        cfg = container.league_configs[league_id]
        metrics = container.paper_repo.build_metrics_report(
            league_id=league_id, as_of_utc=now_utc
        )
        summaries.append(
            LeagueSummaryResponse(
                config=cfg,
                readiness_status=metrics.go_live_gate.readiness_status,
            )
        )
    return tuple(summaries)


@router.get("/leagues/{league_id}/status", response_model=LeagueStatusResponse)
def get_league_status(
    league_id: str,
    as_of_utc: Annotated[str, Query()],
    container: ContainerDep,
) -> LeagueStatusResponse:
    """Return LeagueConfig and Go-Live Gate evaluation at as_of_utc."""
    cfg = require_league_config(container, league_id)
    cutoff = parse_utc_iso(as_of_utc)
    metrics = container.paper_repo.build_metrics_report(
        league_id=cfg.league_id, as_of_utc=cutoff
    )
    return LeagueStatusResponse(
        league_id=cfg.league_id,
        config=cfg,
        go_live_gate=metrics.go_live_gate,
    )


@router.post("/leagues/{league_id}/analyze/game", response_model=GameAnalysisResult)
def analyze_game_endpoint(
    league_id: str,
    body: AnalyzeGameRequest,
    container: ContainerDep,
) -> GameAnalysisResult:
    """Run causal full pipeline for one game and persist immutable signals."""
    cfg = require_league_config(container, league_id)
    games = container.games_provider(cfg.league_id, body.as_of_utc)
    game = next((g for g in games if g.game_id == body.game_id), None)
    if game is None:
        raise SignalNotFoundError(
            f"Game {body.game_id!r} not found for league {cfg.league_id.value}"
        )

    odds_result = container.odds_client.fetch_league_odds(league_config=cfg)
    batch = match_odds_events_to_games(
        league_config=cfg,
        odds_events=odds_result.data,
        candidate_games=(game,),
    )
    if not batch.matched:
        raise SignalNotFoundError(
            f"No unambiguous odds event matched game {body.game_id!r} in {cfg.league_id.value}"
        )

    model = container.model_provider(cfg.league_id, body.as_of_utc)
    return container.orchestrator.analyze_game(
        league_config=cfg,
        game=game,
        odds_event=batch.matched[0].odds_event,
        fitted_model=model,
        as_of_utc=body.as_of_utc,
        include_alternates=body.include_alternates,
        news_text=body.news_text,
        manual_override=body.manual_override,
    )


@router.post("/leagues/{league_id}/analyze/slate", response_model=SlateAnalysisResult)
def analyze_slate_endpoint(
    league_id: str,
    body: AnalyzeSlateRequest,
    container: ContainerDep,
) -> SlateAnalysisResult:
    """Run sequential causal slate evaluation enforcing the 6% daily UTC stake cap."""
    cfg = require_league_config(container, league_id)
    games = container.games_provider(cfg.league_id, body.as_of_utc)
    odds_result = container.odds_client.fetch_league_odds(league_config=cfg)
    model = container.model_provider(cfg.league_id, body.as_of_utc)
    return container.orchestrator.analyze_slate(
        league_config=cfg,
        games=games,
        odds_events=odds_result.data,
        fitted_model=model,
        as_of_utc=body.as_of_utc,
        include_alternates=body.include_alternates,
        news_by_game_id=body.news_by_game_id,
        manual_override=body.manual_override,
    )


@router.post(
    "/leagues/{league_id}/gemini/manual-audit",
    response_model=ManualGeminiResponse,
)
async def manual_gemini_audit_endpoint(
    league_id: str,
    container: ContainerDep,
    game_id: Annotated[str, Form()],
    home_team: Annotated[str, Form()],
    away_team: Annotated[str, Form()],
    tipoff_utc: Annotated[str, Form()],
    as_of_utc: Annotated[str, Form()],
    news_text: Annotated[str, Form()],
    math_passed: Annotated[bool, Form()],
    manual_override: Annotated[bool, Form()] = False,
    signal_id: Annotated[int | None, Form()] = None,
    image: Annotated[UploadFile | None, File()] = None,
) -> ManualGeminiResponse:
    """Trigger manual Gemini qualitative audit (text + optional validated image)."""
    cfg = require_league_config(container, league_id)
    tipoff_dt = parse_utc_iso(tipoff_utc)
    as_of_dt = parse_utc_iso(as_of_utc)

    attachment: ImageAttachment | None = None
    if image is not None:
        raw_bytes = await image.read()
        content_type = image.content_type if image.content_type is not None else ""
        try:
            mime = AllowedImageMimeType(content_type)
        except ValueError as exc:
            raise AdapterValidationError(
                f"Unsupported image MIME type: {content_type!r}"
            ) from exc
        attachment = ImageAttachment(mime_type=mime, data_bytes=raw_bytes)

    audit_request = GeminiAuditRequest(
        league_id=cfg.league_id,
        game_id=game_id,
        home_team=home_team,
        away_team=away_team,
        tipoff_utc=tipoff_dt,
        as_of_utc=as_of_dt,
        news_text=news_text,
        image=attachment,
        math_passed=math_passed,
        manual_override=manual_override,
    )
    audit = container.orchestrator.run_manual_gemini_audit(
        league_config=cfg,
        request=audit_request,
        signal_id=signal_id,
    )
    return ManualGeminiResponse(audit=audit)


@router.get("/leagues/{league_id}/signals", response_model=SignalsListResponse)
def list_signals_endpoint(
    league_id: str,
    as_of_utc: Annotated[str, Query()],
    container: ContainerDep,
    status: Annotated[SignalStatus | None, Query()] = None,
    verdict: Annotated[SignalVerdict | None, Query()] = None,
    game_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SignalsListResponse:
    """Return append-only paper trading history strictly causal as of as_of_utc."""
    cfg = require_league_config(container, league_id)
    cutoff = parse_utc_iso(as_of_utc)
    signals = container.paper_repo.list_signals(
        league_id=cfg.league_id,
        as_of_utc=cutoff,
        status=status,
        verdict=verdict,
        game_id=game_id,
        limit=limit,
        offset=offset,
    )
    return SignalsListResponse(
        league_id=cfg.league_id,
        as_of_utc=cutoff,
        count=len(signals),
        signals=signals,
    )


@router.get("/leagues/{league_id}/signals/{signal_id}", response_model=SignalRecord)
def get_signal_endpoint(
    league_id: str,
    signal_id: int,
    container: ContainerDep,
) -> SignalRecord:
    """Fetch a single immutable paper trading signal scoped to league_id."""
    cfg = require_league_config(container, league_id)
    return container.paper_repo.get_signal_by_id(cfg.league_id, signal_id)


@router.post(
    "/leagues/{league_id}/signals/{signal_id}/settle",
    response_model=SignalRecord,
)
def settle_signal_endpoint(
    league_id: str,
    signal_id: int,
    body: SettleSignalRequest,
    container: ContainerDep,
) -> SignalRecord:
    """Perform the single allowed closing/settlement write on an open signal."""
    cfg = require_league_config(container, league_id)
    return container.paper_repo.settle_signal(
        league_id=cfg.league_id,
        signal_id=signal_id,
        home_score=body.home_score,
        away_score=body.away_score,
        settled_at_utc=body.settled_at_utc,
        odds_repo=container.odds_repo,
    )


@router.get("/leagues/{league_id}/metrics", response_model=LeagueMetricsReport)
def get_metrics_endpoint(
    league_id: str,
    as_of_utc: Annotated[str, Query()],
    container: ContainerDep,
) -> LeagueMetricsReport:
    """Return isolated CLV, Yield, drawdown, Log-Loss, 10-bin calibration, and gate."""
    cfg = require_league_config(container, league_id)
    cutoff = parse_utc_iso(as_of_utc)
    return container.paper_repo.build_metrics_report(
        league_id=cfg.league_id, as_of_utc=cutoff
    )


@router.post(
    "/leagues/{league_id}/calibration-review",
    response_model=CalibrationReviewRecord,
)
def record_calibration_review_endpoint(
    league_id: str,
    body: CalibrationReviewRequest,
    container: ContainerDep,
) -> CalibrationReviewRecord:
    """Append a human calibration review decision for one league."""
    cfg = require_league_config(container, league_id)
    record = CalibrationReviewRecord(
        league_id=cfg.league_id,
        reviewer_note=body.reviewer_note,
        calibration_reviewed=body.calibration_reviewed,
        reviewed_at_utc=body.reviewed_at_utc,
    )
    return container.paper_repo.record_calibration_review(record)


__all__ = ["router"]
