"""Standard-library argparse CLI for Spec 08 live ingestion, training, and status."""

import argparse
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
import json
import logging
import math
from pathlib import Path
import sys
from typing import TextIO

import httpx
from pydantic import ValidationError

from backend.adapters.clock import parse_utc_iso, utc_now, validate_as_of_utc
from backend.adapters.env_settings import (
    EnvSettings,
    ExternalProvider,
    load_env_settings,
)
from backend.adapters.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    ExternalAPIError,
    SecretConfigurationError,
    UnsupportedProviderForLeagueError,
)
from backend.adapters.http_client import ResilientHttpClient
from backend.adapters.redaction import SecretRedactingFilter, SecretRedactor
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_api_basketball import API_BASKETBALL_BASE_URL
from backend.adapters.stats_nba_api import NBA_API_BASE_URL
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.leagues import LeagueConfig, LeagueId, load_all_league_configs
from backend.modeling import (
    CANONICAL_FAMILY_ORDER,
    DEFAULT_RECENCY_HALF_LIFE_GAMES,
    DEFAULT_SOS_RIDGE_ALPHA,
    FeatureFamily,
    FeatureVersion,
    ModelHyperparams,
    WalkForwardConfig,
)
from backend.pipeline.ablation import run_model_ablation
from backend.pipeline.api_basketball_ingestor import ApiBasketballIngestor
from backend.pipeline.closing_odds import capture_closing_odds_for_league
from backend.pipeline.contracts import (
    AblationReport,
    AutoSettleReport,
    BlendEvaluationReport,
    ClosingOddsCaptureReport,
    DailySyncReport,
    IngestionBatchReport,
    LeaguePipelineStatus,
    PipelineStatusReport,
    ProviderQuotaStatus,
    TrainingCliReport,
)
from backend.pipeline.daily_sync import run_daily_sync
from backend.pipeline.db_queries import count_league_rows
from backend.pipeline.espn_ingestor import (
    ESPN_NBA_BASE_URL,
    EspnStatsIngestor,
)
from backend.pipeline.exceptions import (
    CacheEntryNotFoundError,
    DataLeakageError,
    InvalidAsOfUtcError,
    LiveModeRequiredError,
    ModelQualityGateError,
    ModelUnavailableError,
    PipelineError,
    WalkForwardInsufficientDataError,
)
from backend.pipeline.market_sanity import evaluate_market_blend
from backend.pipeline.model_store import load_persisted_model, model_artifact_path
from backend.pipeline.nba_bulk import NbaLeagueGameLogIngestor
from backend.pipeline.settlement_sync import auto_settle_league_signals
from backend.pipeline.trainer import train_and_persist_league_model

_LEAGUE_CHOICES: tuple[str, ...] = tuple(lid.value for lid in LeagueId)
_HISTORY_PROVIDER_CHOICES: tuple[str, ...] = ("auto", "espn", "nba_api", "api_basketball")
_SCHEDULE_PROVIDER_CHOICES: tuple[str, ...] = ("auto", "espn", "api_basketball")
_FEATURE_VERSION_CHOICES: tuple[str, ...] = tuple(fv.value for fv in FeatureVersion)
_PIPELINE_LOGGER = logging.getLogger("backend.pipeline")


def _parse_families_arg(raw: str | None) -> tuple[FeatureFamily, ...]:
    if raw is None or not raw.strip():
        return ()
    tokens = [part.strip().lower() for part in raw.split(",") if part.strip()]
    parsed: list[FeatureFamily] = []
    for token in tokens:
        try:
            family = FeatureFamily(token)
        except ValueError as exc:
            valid = ", ".join(f.value for f in CANONICAL_FAMILY_ORDER)
            raise ValueError(
                f"Unknown feature family {token!r}. Expected one of: {valid}"
            ) from exc
        if family in parsed:
            raise ValueError(f"Duplicate feature family in --families: {token!r}")
        parsed.append(family)
    return tuple(f for f in CANONICAL_FAMILY_ORDER if f in parsed)


def _parse_alpha_grid_arg(raw: str | None) -> tuple[float, ...] | None:
    if raw is None or not raw.strip():
        return None
    values: list[float] = []
    seen: set[float] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            num = float(token)
        except ValueError as exc:
            raise ValueError(
                f"Invalid --alpha-spread-grid value {token!r}; expected finite numbers"
            ) from exc
        if not math.isfinite(num) or not (0.0 <= num <= 10_000.0):
            raise ValueError(
                f"--alpha-spread-grid entry must lie in [0.0, 10000.0], got {num!r}"
            )
        if num not in seen:
            seen.add(num)
            values.append(num)
    if not values:
        raise ValueError("--alpha-spread-grid must contain at least one number")
    return tuple(values)


def _parse_sos_alpha_grid_arg(raw: str | None) -> tuple[float, ...] | None:
    if raw is None or not raw.strip():
        return None
    values: list[float] = []
    seen: set[float] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            num = float(token)
        except ValueError as exc:
            raise ValueError(
                f"Invalid --sos-alpha-grid value {token!r}; expected finite numbers"
            ) from exc
        if not math.isfinite(num) or not (0.0 < num <= 10_000.0):
            raise ValueError(
                f"--sos-alpha-grid entry must lie in (0.0, 10000.0], got {num!r}"
            )
        if num not in seen:
            seen.add(num)
            values.append(num)
    if not values:
        raise ValueError("--sos-alpha-grid must contain at least one number")
    return tuple(values)


def _install_pipeline_redactor(redactor: SecretRedactor) -> None:
    _PIPELINE_LOGGER.filters = [
        existing
        for existing in _PIPELINE_LOGGER.filters
        if not isinstance(existing, SecretRedactingFilter)
    ]
    _PIPELINE_LOGGER.addFilter(SecretRedactingFilter(redactor))


def build_parser() -> argparse.ArgumentParser:
    """Build the argparse parser for python -m backend.pipeline."""
    parser = argparse.ArgumentParser(
        prog="python -m backend.pipeline",
        description="Pipeline operativo en vivo (ingesta, entrenamiento walk-forward y estado).",
    )
    parser.add_argument(
        "--json",
        dest="json_root",
        action="store_true",
        help="Emitir salida estructurada en JSON.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_hist = sub.add_parser(
        "ingest-history",
        help="Ingerir partidos FINAL y box scores respetando Hard Caps y cache SQLite.",
    )
    p_hist.add_argument("--league", required=True, choices=_LEAGUE_CHOICES)
    p_hist.add_argument("--season", required=True)
    p_hist.add_argument("--provider", choices=_HISTORY_PROVIDER_CHOICES, default="auto")
    p_hist.add_argument("--start-date", default=None, help="Fecha inicial YYYY-MM-DD (ESPN).")
    p_hist.add_argument("--end-date", default=None, help="Fecha final YYYY-MM-DD (ESPN).")
    p_hist.add_argument("--days", type=int, default=60, help="Dias hacia atras si faltan fechas (ESPN).")
    p_hist.add_argument("--max-calls", type=int, default=20)
    p_hist.add_argument("--from-cache-only", action="store_true")
    p_hist.add_argument("--db", type=Path, default=None)
    p_hist.add_argument("--json", dest="json_sub", action="store_true")

    p_sched = sub.add_parser(
        "ingest-schedule",
        help="Ingerir unicamente partidos no-FINAL (scheduled/etc.) en SQLite.",
    )
    p_sched.add_argument("--league", required=True, choices=_LEAGUE_CHOICES)
    p_sched.add_argument("--season", required=True)
    p_sched.add_argument("--provider", choices=_SCHEDULE_PROVIDER_CHOICES, default="auto")
    p_sched.add_argument("--start-date", default=None, help="Fecha inicial YYYY-MM-DD (ESPN).")
    p_sched.add_argument("--end-date", default=None, help="Fecha final YYYY-MM-DD (ESPN).")
    p_sched.add_argument("--days", type=int, default=2, help="Dias desde hoy UTC si faltan fechas (ESPN).")
    p_sched.add_argument("--from-cache-only", action="store_true")
    p_sched.add_argument("--db", type=Path, default=None)
    p_sched.add_argument("--json", dest="json_sub", action="store_true")

    p_train = sub.add_parser(
        "train-model",
        help="Entrenar y persistir modelo walk-forward 100%% offline.",
    )
    p_train.add_argument("--league", required=True, choices=_LEAGUE_CHOICES)
    p_train.add_argument("--season", required=True)
    p_train.add_argument("--as-of-utc", default=None)
    p_train.add_argument("--min-train-games", type=int, default=80)
    p_train.add_argument("--test-block-games", type=int, default=20)
    p_train.add_argument("--ridge-alpha", type=float, default=1.0)
    p_train.add_argument(
        "--feature-version",
        choices=_FEATURE_VERSION_CHOICES,
        default=FeatureVersion.V1.value,
    )
    p_train.add_argument(
        "--families",
        default=None,
        help="Familias v2 separadas por coma: sos,recency,travel,matchups.",
    )
    p_train.add_argument("--ridge-alpha-spread", type=float, default=None)
    p_train.add_argument("--ridge-alpha-total", type=float, default=None)
    p_train.add_argument(
        "--sos-ridge-alpha",
        type=float,
        default=DEFAULT_SOS_RIDGE_ALPHA,
    )
    p_train.add_argument(
        "--recency-half-life",
        type=float,
        default=DEFAULT_RECENCY_HALF_LIFE_GAMES,
    )
    p_train.add_argument("--sos-margin-cap", type=float, default=None)
    p_train.add_argument("--three-pt-luck-weight", type=float, default=0.0)
    p_train.add_argument("--target-spread-winsor-cap", type=float, default=None)
    p_train.add_argument("--enable-v3-four-factors", action="store_true")
    p_train.add_argument("--enable-v3-luck-feature", action="store_true")
    p_train.add_argument("--enable-v3-sigma", action="store_true")
    p_train.add_argument("--sigma-reg-alpha", type=float, default=0.0)
    p_train.add_argument("--enable-oos-slope-calibration", action="store_true")
    p_train.add_argument("--allow-below-baseline", action="store_true")
    p_train.add_argument("--db", type=Path, default=None)
    p_train.add_argument("--models-dir", type=Path, default=None)
    p_train.add_argument("--json", dest="json_sub", action="store_true")

    p_ablate = sub.add_parser(
        "ablate-model",
        help="Evaluar ablacion offline v1 vs. familias v2 sobre los mismos folds.",
    )
    p_ablate.add_argument("--league", required=True, choices=_LEAGUE_CHOICES)
    p_ablate.add_argument("--season", required=True)
    p_ablate.add_argument("--as-of-utc", default=None)
    p_ablate.add_argument("--min-train-games", type=int, default=80)
    p_ablate.add_argument("--test-block-games", type=int, default=20)
    p_ablate.add_argument("--ridge-alpha", type=float, default=100.0)
    p_ablate.add_argument("--ridge-alpha-spread", type=float, default=None)
    p_ablate.add_argument("--ridge-alpha-total", type=float, default=None)
    p_ablate.add_argument(
        "--sos-ridge-alpha",
        type=float,
        default=DEFAULT_SOS_RIDGE_ALPHA,
    )
    p_ablate.add_argument(
        "--recency-half-life",
        type=float,
        default=DEFAULT_RECENCY_HALF_LIFE_GAMES,
    )
    p_ablate.add_argument(
        "--alpha-spread-grid",
        default=None,
        help="Malla opcional de ridge_alpha_spread separada por coma (ej: 25,50,100).",
    )
    p_ablate.add_argument(
        "--include-v3",
        action="store_true",
        help="Evaluar bloques modulares v3 (exige beats_baseline and beats_v1 and beats_v2).",
    )
    p_ablate.add_argument(
        "--sos-alpha-grid",
        default=None,
        help="Malla opcional de sos_ridge_alpha para v3 separada por coma (ej: 3,5,10).",
    )
    p_ablate.add_argument("--promote-best", action="store_true")
    p_ablate.add_argument("--db", type=Path, default=None)
    p_ablate.add_argument("--models-dir", type=Path, default=None)
    p_ablate.add_argument("--json", dest="json_sub", action="store_true")

    p_blend = sub.add_parser(
        "evaluate-blend",
        help="Evaluacion offline solo lectura de pesos de blending frente al mercado.",
    )
    p_blend.add_argument("--league", required=True, choices=_LEAGUE_CHOICES)
    p_blend.add_argument("--as-of-utc", default=None)
    p_blend.add_argument("--max-sane-ev-pct", type=float, default=None)
    p_blend.add_argument("--db", type=Path, default=None)
    p_blend.add_argument("--json", dest="json_sub", action="store_true")

    p_status = sub.add_parser(
        "status",
        help="Mostrar conteos SQLite, cuotas UTC y salud de modelos persistidos.",
    )
    p_status.add_argument("--league", choices=_LEAGUE_CHOICES, default=None)
    p_status.add_argument("--season", default=None)
    p_status.add_argument("--db", type=Path, default=None)
    p_status.add_argument("--models-dir", type=Path, default=None)
    p_status.add_argument("--json", dest="json_sub", action="store_true")

    p_settle = sub.add_parser(
        "settle-signals",
        help="Liquidar senales abiertas de Paper Trading contra partidos FINAL.",
    )
    p_settle.add_argument("--league", required=True, choices=_LEAGUE_CHOICES)
    p_settle.add_argument("--as-of-utc", default=None)
    p_settle.add_argument("--all-verdicts", action="store_true")
    p_settle.add_argument("--dry-run", action="store_true")
    p_settle.add_argument("--db", type=Path, default=None)
    p_settle.add_argument("--json", dest="json_sub", action="store_true")

    p_close = sub.add_parser(
        "capture-closing-odds",
        help="Capturar cuotas de cierre (<= 1 HTTP/liga) y congelar CLV pre-tipoff.",
    )
    p_close.add_argument("--league", required=True, choices=_LEAGUE_CHOICES)
    p_close.add_argument("--as-of-utc", default=None)
    p_close.add_argument("--window-minutes", type=int, default=30)
    p_close.add_argument("--all-verdicts", action="store_true")
    p_close.add_argument("--from-cache-only", action="store_true")
    p_close.add_argument("--force-refresh", action="store_true")
    p_close.add_argument("--db", type=Path, default=None)
    p_close.add_argument("--json", dest="json_sub", action="store_true")

    p_daily = sub.add_parser(
        "daily-sync",
        help="Rutina diaria: ingesta incremental, liquidacion, calendario y Go-Live Gate.",
    )
    p_daily.add_argument("--league", required=True, choices=_LEAGUE_CHOICES)
    p_daily.add_argument("--season", required=True)
    p_daily.add_argument("--provider", choices=_HISTORY_PROVIDER_CHOICES, default="auto")
    p_daily.add_argument("--history-days", type=int, default=3)
    p_daily.add_argument("--schedule-days", type=int, default=2)
    p_daily.add_argument("--max-calls", type=int, default=40)
    p_daily.add_argument("--all-verdicts", action="store_true")
    p_daily.add_argument("--from-cache-only", action="store_true")
    p_daily.add_argument("--capture-closing", action="store_true")
    p_daily.add_argument("--db", type=Path, default=None)
    p_daily.add_argument("--json", dest="json_sub", action="store_true")
    return parser


def inspect_pipeline_status(
    *,
    env_settings: EnvSettings,
    models_dir: Path,
    league_id: LeagueId | None = None,
    season: str | None = None,
    clock_fn: Callable[[], datetime] = utc_now,
    redactor: SecretRedactor | None = None,
) -> PipelineStatusReport:
    """Inspect SQLite completeness, daily UTC provider quotas, and persisted models."""
    now_utc = validate_as_of_utc(clock_fn())
    usage_date = now_utc.strftime("%Y-%m-%d")
    safe_redactor = SecretRedactor(env_settings.all_secret_values()) if redactor is None else redactor
    cache_store = SQLiteCacheStore(env_settings.sqlite_db_path)
    league_configs = load_all_league_configs()

    quotas: list[ProviderQuotaStatus] = []
    for provider in ExternalProvider:
        daily_limit = env_settings.daily_limit_for(provider)
        used = cache_store.count_usage(provider=provider, usage_date_utc=usage_date)
        quotas.append(
            ProviderQuotaStatus(
                provider=provider,
                usage_date_utc=usage_date,
                used=used,
                daily_limit=daily_limit,
                remaining=max(0, daily_limit - used),
            )
        )

    target_leagues: tuple[LeagueId, ...] = (
        (league_id,) if league_id is not None else tuple(LeagueId)
    )
    league_statuses: list[LeaguePipelineStatus] = []
    for lid in target_leagues:
        counts = count_league_rows(
            db_path=env_settings.sqlite_db_path,
            league_id=lid,
            season=season,
        )
        cfg = league_configs[lid]
        target_path = model_artifact_path(models_dir, lid)
        if not target_path.is_file():
            league_statuses.append(
                LeaguePipelineStatus(
                    league_id=lid,
                    games_total=counts["games_total"],
                    games_final=counts["games_final"],
                    games_scheduled=counts["games_scheduled"],
                    games_with_both_box_scores=counts["games_with_both_box_scores"],
                    games_missing_box_scores=counts["games_missing_box_scores"],
                    model_present=False,
                    model_valid=False,
                )
            )
            continue
        try:
            artifact = load_persisted_model(
                models_dir=models_dir,
                league_config=cfg,
                as_of_utc=now_utc,
            )
            league_statuses.append(
                LeaguePipelineStatus(
                    league_id=lid,
                    games_total=counts["games_total"],
                    games_final=counts["games_final"],
                    games_scheduled=counts["games_scheduled"],
                    games_with_both_box_scores=counts["games_with_both_box_scores"],
                    games_missing_box_scores=counts["games_missing_box_scores"],
                    model_present=True,
                    model_valid=True,
                    model_version=artifact.model.model_version,
                    model_season=artifact.season,
                    fit_as_of_utc=artifact.model.fit_as_of_utc,
                    n_train_games=artifact.model.n_train_games,
                    beats_baseline=artifact.walk_forward_report.beats_baseline,
                    allow_below_baseline_override=artifact.allow_below_baseline_override,
                )
            )
        except (ModelUnavailableError, DataLeakageError) as exc:
            league_statuses.append(
                LeaguePipelineStatus(
                    league_id=lid,
                    games_total=counts["games_total"],
                    games_final=counts["games_final"],
                    games_scheduled=counts["games_scheduled"],
                    games_with_both_box_scores=counts["games_with_both_box_scores"],
                    games_missing_box_scores=counts["games_missing_box_scores"],
                    model_present=True,
                    model_valid=False,
                    model_error=safe_redactor.sanitize(str(exc)),
                )
            )

    return PipelineStatusReport(
        as_of_utc=now_utc,
        mock_mode=env_settings.mock_mode,
        db_path=str(env_settings.sqlite_db_path),
        models_dir=str(models_dir),
        quotas=tuple(quotas),
        leagues=tuple(league_statuses),
    )


def _format_ingestion_text(report: IngestionBatchReport) -> str:
    return (
        f"[INGESTA {report.league_id.value} {report.season}] "
        f"proveedor={report.provider.value} cache_only={report.from_cache_only} "
        f"http={report.http_calls_made} partidos={report.games_upserted} "
        f"box_pairs={report.box_score_pairs_upserted} descartados={report.records_discarded} "
        f"tipoff_fallback={report.tipoff_fallback_count} "
        f"pendientes={report.remaining_missing_box_scores} "
        f"hard_cap={report.hard_cap_blocked} parcial={report.partial}"
    )


def _format_training_text(report: TrainingCliReport) -> str:
    return (
        f"[MODELO {report.league_id.value} {report.season}] "
        f"version={report.model_version} train={report.n_train_games} "
        f"elegibles={report.n_eligible} folds={report.n_folds} "
        f"beats_baseline={report.beats_baseline} "
        f"override={report.allow_below_baseline_override} "
        f"ruta={report.artifact_path} sha256={report.artifact_sha256[:12]}"
    )


def _format_ablation_text(report: AblationReport) -> str:
    lines = [
        f"[ABLACION {report.league_id.value} {report.season}] "
        f"as_of={report.evaluation_as_of_utc.isoformat()} "
        f"mejor={report.best_candidate_variant or 'ninguno'} "
        f"promovido={report.promotion.promoted}",
        "Variante                   | Feat(S/T) | dNLL_S   | dNLL_T   | dNLL_Tot | dCRPS_Tot | std(mu) | cal_slp | cal_slp_all | Base | v1    | v2",
    ]
    for var in report.variants:
        std_str = "  n/a " if var.spread_oos_mu_std is None else f"{var.spread_oos_mu_std:>6.2f}"
        slp_str = (
            "  n/a "
            if var.spread_calibration_slope is None
            else f"{var.spread_calibration_slope:>6.2f}"
        )
        slp_all_str = (
            "    n/a   "
            if var.spread_calibration_slope_all is None
            else f"{var.spread_calibration_slope_all:>10.2f}"
        )
        lines.append(
            f"{var.name:<26} | {var.n_features_spread:>2}/{var.n_features_total:<2}     | "
            f"{var.spread_nll_delta_vs_v1:>+8.5f} | {var.total_nll_delta_vs_v1:>+8.5f} | "
            f"{var.combined_nll_delta_vs_v1:>+8.5f} | {var.combined_crps_delta_vs_v1:>+9.5f} | "
            f"{std_str:>7} | {slp_str:>7} | {slp_all_str:>11} | "
            f"{str(var.beats_baseline):<5}| {str(var.beats_v1):<5} | {var.beats_v2}"
        )
    lines.append(f"Promocion: {report.promotion.reason}")
    for warn in report.warnings:
        lines.append(f"  WARN: {warn}")
    return "\n".join(lines)


def _format_blend_text(report: BlendEvaluationReport) -> str:
    lines = [
        f"[EVALUATE-BLEND {report.league_id.value}] "
        f"as_of={report.as_of_utc.isoformat()} "
        f"escaneadas={report.n_total_signals_scanned} "
        f"lineas_finales={report.n_unique_final_lines} "
        f"min_ev={report.min_ev_pct:.1f}% max_sane_ev={report.max_sane_ev_pct:.1f}%"
    ]
    for summary in (report.spread, report.total):
        mkt_ll = "n/a" if summary.market_only_log_loss is None else f"{summary.market_only_log_loss:.5f}"
        mod_ll = "n/a" if summary.model_only_log_loss is None else f"{summary.model_only_log_loss:.5f}"
        best_lin = "n/a" if summary.best_linear_weight is None else f"{summary.best_linear_weight:.2f}"
        best_log = "n/a" if summary.best_log_odds_weight is None else f"{summary.best_log_odds_weight:.2f}"
        lines.append(
            f"  [{summary.market.value.upper()}] n={summary.n_unique_lines} "
            f"mkt_LL={mkt_ll} mod_LL={mod_ll} best_lin_w={best_lin} best_log_w={best_log}"
        )
        for row in summary.grid:
            ll_s = "  n/a  " if row.log_loss is None else f"{row.log_loss:.5f}"
            ece_s = "  n/a  " if row.ece is None else f"{row.ece:.5f}"
            ev_s = "  n/a  " if row.max_ev_pct is None else f"{row.max_ev_pct:+6.2f}%"
            hp_ece_s = "  n/a  " if row.high_prob_ece is None else f"{row.high_prob_ece:.5f}"
            hp_brier_s = (
                "  n/a  " if row.high_prob_brier is None else f"{row.high_prob_brier:.5f}"
            )
            lines.append(
                f"    {row.blend_space.value:<8} w={row.weight:4.2f} | "
                f"LL={ll_s} ECE={ece_s} maxEV={ev_s} "
                f"(>={report.min_ev_pct:.1f}%:{row.count_ev_gte_min:3d}, "
                f">{report.max_sane_ev_pct:.1f}%:{row.count_ev_gt_max_sane:3d}) | "
                f"HP_n={row.high_prob_count:3d} HP_ECE={hp_ece_s} HP_Brier={hp_brier_s}"
            )
    for warn in report.warnings:
        lines.append(f"  WARN: {warn}")
    return "\n".join(lines)


def _format_settle_text(report: AutoSettleReport) -> str:
    mode = "DRY-RUN" if report.dry_run else "LIVE"
    lines = [
        f"[SETTLE {report.league_id.value} {mode}] "
        f"abiertas={report.open_inspected} liquidadas={report.settled_count} "
        f"simularia={report.would_settle_count} ya_liquidadas={report.already_settled} "
        f"no_final={report.skipped_not_final} "
        f"canc_posp={report.skipped_cancelled_or_postponed} "
        f"sin_partido={report.skipped_missing_game} "
        f"invalidas={report.skipped_invalid_or_causal} "
        f"clv={report.clv_captured_count}"
    ]
    for warn in report.warnings:
        lines.append(f"  WARN: {warn}")
    return "\n".join(lines)


def _format_closing_text(report: ClosingOddsCaptureReport) -> str:
    lines = [
        f"[CLOSING {report.league_id.value}] "
        f"ventana={report.window_minutes}m juegos={report.games_in_window} "
        f"http={report.http_calls_made} snapshots={report.snapshots_saved} "
        f"congeladas={report.lines_frozen_count} hard_cap={report.hard_cap_blocked}"
    ]
    for warn in report.warnings:
        lines.append(f"  WARN: {warn}")
    return "\n".join(lines)


def _format_daily_sync_text(report: DailySyncReport) -> str:
    gl = report.go_live_progress
    clv_str = "n/a" if gl.mean_clv_pct is None else f"{gl.mean_clv_pct:+.3f}%"
    mod_ll = "n/a" if gl.model_log_loss is None else f"{gl.model_log_loss:.5f}"
    mkt_ll = "n/a" if gl.market_log_loss is None else f"{gl.market_log_loss:.5f}"
    yld_str = "n/a" if gl.yield_pct is None else f"{gl.yield_pct:+.2f}%"
    lines = [
        f"[DAILY-SYNC {report.league_id.value} {report.season}] "
        f"parcial={report.partial} hard_cap={report.hard_cap_blocked}",
        f"  Liquidadas: {report.settlement_report.settled_count} "
        f"(abiertas inspeccionadas: {report.settlement_report.open_inspected})",
        f"  Go-Live Gate: {gl.readiness_status.value} "
        f"({gl.settled_approved_signals}/{gl.min_signals_required} aprobadas, "
        f"abiertas={gl.open_approved_signals})",
        f"  CLV={clv_str} (n={gl.clv_sample_size}) | Log-Loss modelo={mod_ll} vs mercado={mkt_ll} | "
        f"Yield={yld_str} | Drawdown={gl.current_drawdown_fraction * 100.0:.2f}%",
    ]
    if gl.blocking_reasons:
        lines.append(f"  Bloqueos: {', '.join(gl.blocking_reasons)}")
    for warn in report.warnings:
        lines.append(f"  WARN: {warn}")
    return "\n".join(lines)


def _format_status_text(report: PipelineStatusReport) -> str:
    lines = [
        f"Estado del pipeline ({report.as_of_utc.isoformat()}) mock_mode={report.mock_mode}",
        f"BD: {report.db_path} | Modelos: {report.models_dir}",
        "Cuotas diarias UTC:",
    ]
    for q in report.quotas:
        lines.append(f"  - {q.provider.value}: {q.used}/{q.daily_limit} (restan {q.remaining})")
    lines.append("Ligas:")
    for lg in report.leagues:
        model_desc = "ausente"
        if lg.model_present and lg.model_valid:
            model_desc = (
                f"ok {lg.model_version} (beats_baseline={lg.beats_baseline}, "
                f"override={lg.allow_below_baseline_override})"
            )
        elif lg.model_present:
            model_desc = f"invalido ({lg.model_error})"
        lines.append(
            f"  - {lg.league_id.value}: total={lg.games_total} final={lg.games_final} "
            f"scheduled={lg.games_scheduled} completos={lg.games_with_both_box_scores} "
            f"faltantes={lg.games_missing_box_scores} | modelo={model_desc}"
        )
    return "\n".join(lines)


def _emit_report(
    *,
    stream: TextIO,
    as_json: bool,
    json_payload: str,
    text_payload: str,
    redactor: SecretRedactor,
) -> None:
    content = json_payload if as_json else text_payload
    stream.write(redactor.sanitize(content) + "\n")


def _require_live_mode_if_network(env: EnvSettings, from_cache_only: bool) -> None:
    if env.mock_mode and not from_cache_only:
        raise LiveModeRequiredError(
            "MOCK_MODE=true blocks outbound ingestion. Set MOCK_MODE=false or pass --from-cache-only."
        )


def _parse_iso_date(raw: str, flag_name: str) -> date:
    cleaned = raw.strip()
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise AdapterValidationError(
            f"Invalid {flag_name} {raw!r} (expected YYYY-MM-DD)"
        ) from exc


def _resolve_espn_date_range(
    *,
    raw_start: str | None,
    raw_end: str | None,
    days: int,
    clock_fn: Callable[[], datetime],
    is_history: bool,
) -> tuple[date, date]:
    if days <= 0:
        raise AdapterValidationError(f"--days must be > 0, got {days}")
    today_utc = validate_as_of_utc(clock_fn()).date()
    if raw_start is None and raw_end is None:
        if is_history:
            end_d = today_utc - timedelta(days=1)
            start_d = end_d - timedelta(days=days - 1)
            return start_d, end_d
        start_d = today_utc
        end_d = start_d + timedelta(days=days - 1)
        return start_d, end_d
    if raw_start is not None and raw_end is not None:
        start_d = _parse_iso_date(raw_start, "--start-date")
        end_d = _parse_iso_date(raw_end, "--end-date")
    elif raw_start is not None:
        start_d = _parse_iso_date(raw_start, "--start-date")
        end_d = start_d + timedelta(days=days - 1)
    else:
        assert raw_end is not None
        end_d = _parse_iso_date(raw_end, "--end-date")
        start_d = end_d - timedelta(days=days - 1)
    if start_d > end_d:
        raise AdapterValidationError(
            f"--start-date {start_d.isoformat()} must be <= --end-date {end_d.isoformat()}"
        )
    return start_d, end_d


def _run_ingest_history(
    *,
    args: argparse.Namespace,
    env: EnvSettings,
    league_config: LeagueConfig,
    redactor: SecretRedactor,
    transport: httpx.BaseTransport | None,
    clock_fn: Callable[[], datetime],
) -> IngestionBatchReport:
    from_cache_only = bool(args.from_cache_only)
    _require_live_mode_if_network(env, from_cache_only)
    selected = str(args.provider)
    provider = (
        "espn"
        if selected == "auto" and league_config.league_id in (LeagueId.NBA, LeagueId.NCAAB)
        else ("api_basketball" if selected == "auto" else selected)
    )
    cache_store = SQLiteCacheStore(env.sqlite_db_path)
    stats_repo = StatsHistoryRepository(env.sqlite_db_path)

    if provider == "espn":
        if league_config.league_id not in (LeagueId.NBA, LeagueId.NCAAB):
            raise UnsupportedProviderForLeagueError(
                f"espn supports only 'nba' and 'ncaab', got {league_config.league_id.value!r}"
            )
        start_d, end_d = _resolve_espn_date_range(
            raw_start=args.start_date,
            raw_end=args.end_date,
            days=int(args.days),
            clock_fn=clock_fn,
            is_history=True,
        )
        espn_client = (
            None
            if from_cache_only
            else ResilientHttpClient(
                provider=ExternalProvider.NBA_API,
                base_url=ESPN_NBA_BASE_URL,
                cache_store=cache_store,
                daily_limit=env.daily_nba_api_limit,
                redactor=redactor,
                transport=transport,
                clock_fn=clock_fn,
            )
        )
        return EspnStatsIngestor(
            cache_store=cache_store,
            stats_repo=stats_repo,
            daily_limit=env.daily_nba_api_limit,
            http_client=espn_client,
            clock_fn=clock_fn,
        ).ingest_history(
            league_config=league_config,
            season=str(args.season),
            start_date=start_d,
            end_date=end_d,
            max_calls=int(args.max_calls),
            from_cache_only=from_cache_only,
        )

    if provider == "nba_api":
        if league_config.league_id is not LeagueId.NBA:
            raise UnsupportedProviderForLeagueError(
                f"nba_api supports only 'nba', got {league_config.league_id.value!r}"
            )
        http_client = (
            None
            if from_cache_only
            else ResilientHttpClient(
                provider=ExternalProvider.NBA_API,
                base_url=NBA_API_BASE_URL,
                cache_store=cache_store,
                daily_limit=env.daily_nba_api_limit,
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
            season=str(args.season),
            from_cache_only=from_cache_only,
        )

    api_client = (
        None
        if from_cache_only
        else ResilientHttpClient(
            provider=ExternalProvider.API_BASKETBALL,
            base_url=API_BASKETBALL_BASE_URL,
            cache_store=cache_store,
            daily_limit=env.daily_api_basketball_limit,
            redactor=redactor,
            transport=transport,
            clock_fn=clock_fn,
        )
    )
    return ApiBasketballIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=env.daily_api_basketball_limit,
        http_client=api_client,
        api_key=env.api_basketball_key,
        clock_fn=clock_fn,
    ).ingest_history(
        league_config=league_config,
        season=str(args.season),
        max_calls=int(args.max_calls),
        from_cache_only=from_cache_only,
    )


def _run_ingest_schedule(
    *,
    args: argparse.Namespace,
    env: EnvSettings,
    league_config: LeagueConfig,
    redactor: SecretRedactor,
    transport: httpx.BaseTransport | None,
    clock_fn: Callable[[], datetime],
) -> IngestionBatchReport:
    from_cache_only = bool(args.from_cache_only)
    _require_live_mode_if_network(env, from_cache_only)
    selected = str(args.provider)
    provider = (
        "espn"
        if selected == "auto" and league_config.league_id in (LeagueId.NBA, LeagueId.NCAAB)
        else ("api_basketball" if selected == "auto" else selected)
    )
    cache_store = SQLiteCacheStore(env.sqlite_db_path)
    stats_repo = StatsHistoryRepository(env.sqlite_db_path)

    if provider == "espn":
        if league_config.league_id not in (LeagueId.NBA, LeagueId.NCAAB):
            raise UnsupportedProviderForLeagueError(
                f"espn supports only 'nba' and 'ncaab', got {league_config.league_id.value!r}"
            )
        start_d, end_d = _resolve_espn_date_range(
            raw_start=args.start_date,
            raw_end=args.end_date,
            days=int(args.days),
            clock_fn=clock_fn,
            is_history=False,
        )
        day_count = (end_d - start_d).days + 1
        dates = [start_d + timedelta(days=offset) for offset in range(day_count)]
        espn_client = (
            None
            if from_cache_only
            else ResilientHttpClient(
                provider=ExternalProvider.NBA_API,
                base_url=ESPN_NBA_BASE_URL,
                cache_store=cache_store,
                daily_limit=env.daily_nba_api_limit,
                redactor=redactor,
                transport=transport,
                clock_fn=clock_fn,
            )
        )
        return EspnStatsIngestor(
            cache_store=cache_store,
            stats_repo=stats_repo,
            daily_limit=env.daily_nba_api_limit,
            http_client=espn_client,
            clock_fn=clock_fn,
        ).ingest_schedule(
            league_config=league_config,
            season=str(args.season),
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
            daily_limit=env.daily_api_basketball_limit,
            redactor=redactor,
            transport=transport,
            clock_fn=clock_fn,
        )
    )
    return ApiBasketballIngestor(
        cache_store=cache_store,
        stats_repo=stats_repo,
        daily_limit=env.daily_api_basketball_limit,
        http_client=api_client,
        api_key=env.api_basketball_key,
        clock_fn=clock_fn,
    ).ingest_schedule(
        league_config=league_config,
        season=str(args.season),
        from_cache_only=from_cache_only,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    env_settings: EnvSettings | None = None,
    transport: httpx.BaseTransport | None = None,
    clock_fn: Callable[[], datetime] = utc_now,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Execute the Spec 08 pipeline CLI returning deterministic exit codes 0/1/2/3."""
    out_stream = sys.stdout if stdout is None else stdout
    err_stream = sys.stderr if stderr is None else stderr
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json_root", False) or getattr(args, "json_sub", False))

    base_env = load_env_settings() if env_settings is None else env_settings
    db_override: Path | None = getattr(args, "db", None)
    env = (
        base_env
        if db_override is None
        else base_env.model_copy(update={"sqlite_db_path": db_override})
    )
    redactor = SecretRedactor(env.all_secret_values())
    _install_pipeline_redactor(redactor)
    models_override: Path | None = getattr(args, "models_dir", None)
    models_dir = (
        env.sqlite_db_path.parent / "models" if models_override is None else models_override
    )
    league_configs = load_all_league_configs()

    try:
        command = str(args.command)
        if command == "status":
            lid = LeagueId(str(args.league)) if args.league is not None else None
            status_report = inspect_pipeline_status(
                env_settings=env,
                models_dir=models_dir,
                league_id=lid,
                season=str(args.season) if args.season is not None else None,
                clock_fn=clock_fn,
                redactor=redactor,
            )
            _emit_report(
                stream=out_stream,
                as_json=as_json,
                json_payload=status_report.model_dump_json(indent=2),
                text_payload=_format_status_text(status_report),
                redactor=redactor,
            )
            return 0

        league_config = league_configs[LeagueId(str(args.league))]
        if command == "ingest-history":
            hist_report = _run_ingest_history(
                args=args,
                env=env,
                league_config=league_config,
                redactor=redactor,
                transport=transport,
                clock_fn=clock_fn,
            )
            _emit_report(
                stream=out_stream,
                as_json=as_json,
                json_payload=hist_report.model_dump_json(indent=2),
                text_payload=_format_ingestion_text(hist_report),
                redactor=redactor,
            )
            return 2 if (hist_report.partial or hist_report.hard_cap_blocked) else 0

        if command == "ingest-schedule":
            sched_report = _run_ingest_schedule(
                args=args,
                env=env,
                league_config=league_config,
                redactor=redactor,
                transport=transport,
                clock_fn=clock_fn,
            )
            _emit_report(
                stream=out_stream,
                as_json=as_json,
                json_payload=sched_report.model_dump_json(indent=2),
                text_payload=_format_ingestion_text(sched_report),
                redactor=redactor,
            )
            return 2 if (sched_report.partial or sched_report.hard_cap_blocked) else 0

        if command == "settle-signals":
            settle_as_of = (
                validate_as_of_utc(clock_fn())
                if args.as_of_utc is None
                else parse_utc_iso(str(args.as_of_utc))
            )
            settle_report = auto_settle_league_signals(
                db_path=env.sqlite_db_path,
                league_id=league_config.league_id,
                as_of_utc=settle_as_of,
                include_all_verdicts=bool(args.all_verdicts),
                dry_run=bool(args.dry_run),
                redactor=redactor,
            )
            _emit_report(
                stream=out_stream,
                as_json=as_json,
                json_payload=settle_report.model_dump_json(indent=2),
                text_payload=_format_settle_text(settle_report),
                redactor=redactor,
            )
            return 0

        if command == "capture-closing-odds":
            close_as_of = (
                validate_as_of_utc(clock_fn())
                if args.as_of_utc is None
                else parse_utc_iso(str(args.as_of_utc))
            )
            close_report = capture_closing_odds_for_league(
                env_settings=env,
                league_config=league_config,
                as_of_utc=close_as_of,
                window_minutes=int(args.window_minutes),
                include_all_verdicts=bool(args.all_verdicts),
                from_cache_only=bool(args.from_cache_only),
                force_refresh=bool(args.force_refresh),
                transport=transport,
                clock_fn=clock_fn,
                redactor=redactor,
            )
            _emit_report(
                stream=out_stream,
                as_json=as_json,
                json_payload=close_report.model_dump_json(indent=2),
                text_payload=_format_closing_text(close_report),
                redactor=redactor,
            )
            return 2 if close_report.hard_cap_blocked else 0

        if command == "daily-sync":
            daily_report = run_daily_sync(
                env_settings=env,
                league_config=league_config,
                season=str(args.season),
                history_days=int(args.history_days),
                schedule_days=int(args.schedule_days),
                max_calls=int(args.max_calls),
                include_all_verdicts=bool(args.all_verdicts),
                from_cache_only=bool(args.from_cache_only),
                capture_closing=bool(args.capture_closing),
                provider=str(args.provider),
                transport=transport,
                clock_fn=clock_fn,
                redactor=redactor,
            )
            _emit_report(
                stream=out_stream,
                as_json=as_json,
                json_payload=daily_report.model_dump_json(indent=2),
                text_payload=_format_daily_sync_text(daily_report),
                redactor=redactor,
            )
            return 2 if (daily_report.partial or daily_report.hard_cap_blocked) else 0

        if command == "evaluate-blend":
            blend_as_of = (
                validate_as_of_utc(clock_fn())
                if args.as_of_utc is None
                else parse_utc_iso(str(args.as_of_utc))
            )
            blend_report = evaluate_market_blend(
                db_path=env.sqlite_db_path,
                league_config=league_config,
                as_of_utc=blend_as_of,
                max_sane_ev_pct=(
                    None
                    if args.max_sane_ev_pct is None
                    else float(args.max_sane_ev_pct)
                ),
            )
            _emit_report(
                stream=out_stream,
                as_json=as_json,
                json_payload=blend_report.model_dump_json(indent=2),
                text_payload=_format_blend_text(blend_report),
                redactor=redactor,
            )
            return 0

        if command == "ablate-model":
            eval_as_of = (
                validate_as_of_utc(clock_fn())
                if args.as_of_utc is None
                else parse_utc_iso(str(args.as_of_utc))
            )
            alpha_grid = _parse_alpha_grid_arg(args.alpha_spread_grid)
            sos_grid = _parse_sos_alpha_grid_arg(args.sos_alpha_grid)
            ablation_report = run_model_ablation(
                db_path=env.sqlite_db_path,
                models_dir=models_dir,
                league_config=league_config,
                season=str(args.season),
                evaluation_as_of_utc=eval_as_of,
                walk_forward_config=WalkForwardConfig(
                    min_train_games=int(args.min_train_games),
                    test_block_games=int(args.test_block_games),
                ),
                ridge_alpha=float(args.ridge_alpha),
                ridge_alpha_spread=(
                    None
                    if args.ridge_alpha_spread is None
                    else float(args.ridge_alpha_spread)
                ),
                ridge_alpha_total=(
                    None
                    if args.ridge_alpha_total is None
                    else float(args.ridge_alpha_total)
                ),
                sos_ridge_alpha=float(args.sos_ridge_alpha),
                recency_half_life_games=float(args.recency_half_life),
                alpha_spread_grid=alpha_grid,
                include_v3=bool(args.include_v3),
                sos_alpha_grid=sos_grid,
                promote_best=bool(args.promote_best),
                clock_fn=clock_fn,
            )
            _emit_report(
                stream=out_stream,
                as_json=as_json,
                json_payload=ablation_report.model_dump_json(indent=2),
                text_payload=_format_ablation_text(ablation_report),
                redactor=redactor,
            )
            return 0

        fit_as_of = (
            validate_as_of_utc(clock_fn())
            if args.as_of_utc is None
            else parse_utc_iso(str(args.as_of_utc))
        )
        enabled_families = _parse_families_arg(args.families)
        train_report = train_and_persist_league_model(
            db_path=env.sqlite_db_path,
            models_dir=models_dir,
            league_config=league_config,
            season=str(args.season),
            fit_as_of_utc=fit_as_of,
            walk_forward_config=WalkForwardConfig(
                min_train_games=int(args.min_train_games),
                test_block_games=int(args.test_block_games),
            ),
            hyperparams=ModelHyperparams(
                ridge_alpha=float(args.ridge_alpha),
                feature_version=FeatureVersion(str(args.feature_version)),
                enabled_families=enabled_families,
                ridge_alpha_spread=(
                    None
                    if args.ridge_alpha_spread is None
                    else float(args.ridge_alpha_spread)
                ),
                ridge_alpha_total=(
                    None
                    if args.ridge_alpha_total is None
                    else float(args.ridge_alpha_total)
                ),
                sos_ridge_alpha=float(args.sos_ridge_alpha),
                recency_half_life_games=float(args.recency_half_life),
                sos_margin_cap=(
                    None
                    if args.sos_margin_cap is None
                    else float(args.sos_margin_cap)
                ),
                three_pt_luck_weight=float(args.three_pt_luck_weight),
                target_spread_winsor_cap=(
                    None
                    if args.target_spread_winsor_cap is None
                    else float(args.target_spread_winsor_cap)
                ),
                enable_v3_four_factors=bool(args.enable_v3_four_factors),
                enable_v3_luck_feature=bool(args.enable_v3_luck_feature),
                enable_v3_sigma=bool(args.enable_v3_sigma),
                sigma_reg_alpha=float(args.sigma_reg_alpha),
                enable_oos_slope_calibration=bool(args.enable_oos_slope_calibration),
            ),
            allow_below_baseline=bool(args.allow_below_baseline),
            clock_fn=clock_fn,
        )
        _emit_report(
            stream=out_stream,
            as_json=as_json,
            json_payload=train_report.model_dump_json(indent=2),
            text_payload=_format_training_text(train_report),
            redactor=redactor,
        )
        return 0
    except DailyHardCapExceededError as exc:
        err_stream.write(redactor.sanitize(f"HARD_CAP: {exc}") + "\n")
        return 2
    except ExternalAPIError as exc:
        err_stream.write(redactor.sanitize(f"ERROR_UPSTREAM: {exc}") + "\n")
        return 3
    except (
        AdapterValidationError,
        CacheEntryNotFoundError,
        DataLeakageError,
        InvalidAsOfUtcError,
        LiveModeRequiredError,
        ModelQualityGateError,
        PipelineError,
        SecretConfigurationError,
        UnsupportedProviderForLeagueError,
        ValidationError,
        ValueError,
        WalkForwardInsufficientDataError,
    ) as exc:
        err_stream.write(redactor.sanitize(f"ERROR: {exc}") + "\n")
        return 1


__all__ = [
    "build_parser",
    "inspect_pipeline_status",
    "main",
]
