"""Public ESPN NBA injuries client, parsers, mock provider, and Gemini orchestrator."""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Protocol

import httpx
from pydantic import ValidationError

from backend.adapters.clock import (
    format_utc_iso,
    parse_upstream_utc,
    utc_now,
    validate_as_of_utc,
)
from backend.adapters.env_settings import ExternalProvider
from backend.adapters.exceptions import (
    AdapterValidationError,
    DailyHardCapExceededError,
    ExternalAPIError,
    InvalidAsOfUtcError,
)
from backend.adapters.http_client import ResilientHttpClient
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.adapters.stats_contracts import GameRecord
from backend.adapters.stats_repository import StatsHistoryRepository
from backend.gemini import GeminiContextClient, ImageAttachment
from backend.leagues import LeagueConfig, LeagueId
from backend.modeling import FittedProjectionModel
from backend.odds import NormalizedOddsEvent, OddsSnapshotRepository
from backend.pipeline.canonical_teams import (
    resolve_nba_by_espn_team_id,
    resolve_nba_by_espn_tricode,
)
from backend.pipeline.contracts import (
    InjuryStatus,
    LeagueInjuriesSnapshot,
    PlayerInjuryRecord,
    TeamInjuryReport,
)
from backend.pipeline.exceptions import CanonicalTeamNotFoundError, DataLeakageError
from backend.services.contracts import GameAnalysisResult, SlateAnalysisResult
from backend.services.orchestrator import SignalOrchestrator
from backend.services.repository import PaperTradingRepository

ESPN_INJURIES_ENDPOINT = "/apis/site/v2/sports/basketball/nba/injuries"
INJURIES_CACHE_TTL_SECONDS = 1200
MAX_LIVE_INJURY_DRIFT = timedelta(hours=2)
MAX_INJURY_CONTEXT_CHARS = 2500
_MAX_MERGED_NEWS_CHARS = 7800
_MAX_SHORT_COMMENT_CHARS = 280
_MAX_DETAIL_CHARS = 160

_SEVERITY_ORDER: dict[InjuryStatus, int] = {
    InjuryStatus.OUT: 0,
    InjuryStatus.DOUBTFUL: 1,
    InjuryStatus.QUESTIONABLE: 2,
    InjuryStatus.DAY_TO_DAY: 3,
    InjuryStatus.PROBABLE: 4,
    InjuryStatus.UNKNOWN: 5,
}

_STATUS_TAGS: dict[InjuryStatus, str] = {
    InjuryStatus.OUT: "OUT",
    InjuryStatus.DOUBTFUL: "DOUBTFUL",
    InjuryStatus.QUESTIONABLE: "QUESTIONABLE",
    InjuryStatus.DAY_TO_DAY: "DAY-TO-DAY",
    InjuryStatus.PROBABLE: "PROBABLE",
    InjuryStatus.UNKNOWN: "UNKNOWN",
}


class InjuriesProvider(Protocol):
    """Contract supplying causal league injury snapshots without failing callers."""

    def get_league_injuries(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
    ) -> LeagueInjuriesSnapshot:
        """Fetch injury snapshot strictly filtered to updated_at_utc <= as_of_utc."""


def normalize_injury_status(
    raw_status: str | None,
    type_abbr: str | None = None,
) -> InjuryStatus:
    """Deterministically normalize ESPN injury designation strings."""
    cleaned = (raw_status or "").strip().lower()
    abbr = (type_abbr or "").strip().upper()
    if cleaned == "out" or abbr == "O":
        return InjuryStatus.OUT
    if cleaned == "doubtful" or abbr == "D":
        return InjuryStatus.DOUBTFUL
    if cleaned == "questionable" or abbr == "Q":
        return InjuryStatus.QUESTIONABLE
    if cleaned in ("day-to-day", "day to day") or abbr == "DD":
        return InjuryStatus.DAY_TO_DAY
    if cleaned == "probable" or abbr == "P":
        return InjuryStatus.PROBABLE
    return InjuryStatus.UNKNOWN


def _enforce_no_future_injuries(
    teams: Mapping[str, TeamInjuryReport],
    as_of_utc: datetime,
) -> None:
    cutoff = validate_as_of_utc(as_of_utc)
    for team_id, report in teams.items():
        for entry in report.entries:
            if entry.updated_at_utc > cutoff:
                raise DataLeakageError(
                    f"Injury leakage detected for {team_id}/{entry.player_name}: "
                    f"{format_utc_iso(entry.updated_at_utc)} > {format_utc_iso(cutoff)}"
                )


def _clean_text(value: object, max_len: int, redactor: SecretRedactor) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.strip().split())
    if not normalized:
        return None
    return redactor.sanitize(normalized)[:max_len]


def _extract_injury_detail(
    details: Mapping[str, object] | None,
    redactor: SecretRedactor,
) -> tuple[str | None, str | None, bool]:
    if not isinstance(details, Mapping):
        return None, None, False
    fantasy = details.get("fantasyStatus")
    out_for_season = (
        isinstance(fantasy, Mapping)
        and str(fantasy.get("abbreviation", "")).strip().upper() == "OFS"
    )
    parts: list[str] = []
    for key in ("side", "location", "type", "detail"):
        val = _clean_text(details.get(key), 60, redactor)
        if val is not None and val not in parts:
            parts.append(val)
    detail_str = " ".join(parts)[:_MAX_DETAIL_CHARS] if parts else None
    return_date = _clean_text(details.get("returnDate"), 32, redactor)
    return detail_str, return_date, out_for_season


def _parse_single_injury_entry(
    raw_item: object,
    *,
    cutoff: datetime,
    redactor: SecretRedactor,
) -> tuple[PlayerInjuryRecord | None, str | None]:
    if not isinstance(raw_item, Mapping):
        return None, "Skipped non-object ESPN injury entry"
    athlete = raw_item.get("athlete")
    if not isinstance(athlete, Mapping):
        return None, "Skipped ESPN injury entry missing athlete object"
    player_name = (
        _clean_text(athlete.get("displayName"), 128, redactor)
        or _clean_text(athlete.get("fullName"), 128, redactor)
        or _clean_text(athlete.get("shortName"), 128, redactor)
    )
    if player_name is None:
        return None, "Skipped ESPN injury entry missing player name"

    raw_date = raw_item.get("date")
    if not isinstance(raw_date, str) or not raw_date.strip():
        return None, f"Skipped ESPN injury entry missing date for {player_name}"
    try:
        updated_at = parse_upstream_utc(raw_date.strip())
    except InvalidAsOfUtcError:
        return None, f"Skipped ESPN injury entry with invalid date for {player_name}"
    if updated_at > cutoff:
        return None, None

    raw_status = _clean_text(raw_item.get("status"), 64, redactor) or "Unknown"
    raw_type = raw_item.get("type")
    type_abbr = (
        str(raw_type.get("abbreviation", ""))
        if isinstance(raw_type, Mapping)
        else None
    )
    status = normalize_injury_status(raw_status, type_abbr)
    details_obj = raw_item.get("details")
    details_map = details_obj if isinstance(details_obj, Mapping) else None
    injury_detail, return_date, out_for_season = _extract_injury_detail(
        details_map, redactor
    )
    short_comment = _clean_text(
        raw_item.get("shortComment"), _MAX_SHORT_COMMENT_CHARS, redactor
    )
    try:
        record = PlayerInjuryRecord(
            player_name=player_name,
            status=status,
            raw_status=raw_status,
            out_for_season=out_for_season,
            injury_detail=injury_detail,
            return_date=return_date,
            short_comment=short_comment,
            updated_at_utc=updated_at,
        )
    except ValidationError:
        return None, f"Skipped invalid ESPN injury record for {player_name}"
    return record, None


def _sort_entries(entries: list[PlayerInjuryRecord]) -> tuple[PlayerInjuryRecord, ...]:
    return tuple(
        sorted(
            entries,
            key=lambda e: (
                _SEVERITY_ORDER[e.status],
                0 if e.out_for_season else 1,
                e.player_name.lower(),
            ),
        )
    )


def parse_espn_injuries_payload(
    payload_json: str,
    *,
    as_of_utc: datetime,
    redactor: SecretRedactor | None = None,
) -> tuple[dict[str, TeamInjuryReport], tuple[str, ...]]:
    """Parse ESPN /injuries payload keyed strictly by espn_team_id ('1'..'30')."""
    cutoff = validate_as_of_utc(as_of_utc)
    active_redactor = SecretRedactor() if redactor is None else redactor
    try:
        root: object = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise AdapterValidationError(f"Malformed ESPN injuries JSON: {exc}") from exc
    if not isinstance(root, Mapping) or not isinstance(root.get("injuries"), list):
        raise AdapterValidationError("ESPN injuries payload missing 'injuries' list")

    teams: dict[str, TeamInjuryReport] = {}
    warnings: list[str] = []
    for raw_group in root["injuries"]:
        if not isinstance(raw_group, Mapping):
            warnings.append("Skipped non-object ESPN team injury group")
            continue
        raw_id = str(raw_group.get("id", "")).strip()
        try:
            canonical = resolve_nba_by_espn_team_id(raw_id)
        except CanonicalTeamNotFoundError:
            warnings.append(f"Skipped unknown ESPN team id: {raw_id!r}")
            continue
        raw_entries = raw_group.get("injuries")
        if not isinstance(raw_entries, list):
            warnings.append(f"Missing injuries list for {canonical.canonical_name}")
            continue
        parsed_entries: list[PlayerInjuryRecord] = []
        for item in raw_entries:
            rec, warn = _parse_single_injury_entry(
                item, cutoff=cutoff, redactor=active_redactor
            )
            if warn is not None:
                warnings.append(active_redactor.sanitize(warn))
            elif rec is not None:
                parsed_entries.append(rec)
        if parsed_entries:
            teams[canonical.api_basketball_team_id] = TeamInjuryReport(
                team_id=canonical.api_basketball_team_id,
                team_name=canonical.canonical_name,
                entries=_sort_entries(parsed_entries),
            )

    _enforce_no_future_injuries(teams, cutoff)
    return teams, tuple(warnings)


def parse_espn_summary_injuries_payload(
    payload_json: str,
    *,
    as_of_utc: datetime,
    redactor: SecretRedactor | None = None,
) -> tuple[dict[str, TeamInjuryReport], tuple[str, ...]]:
    """Optional reusable parser for the injuries[] block inside ESPN /summary."""
    cutoff = validate_as_of_utc(as_of_utc)
    active_redactor = SecretRedactor() if redactor is None else redactor
    try:
        root: object = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise AdapterValidationError(f"Malformed ESPN summary JSON: {exc}") from exc
    if not isinstance(root, Mapping):
        raise AdapterValidationError("ESPN summary payload must be a JSON object")
    raw_groups = root.get("injuries")
    if not isinstance(raw_groups, list):
        return {}, ()

    teams: dict[str, TeamInjuryReport] = {}
    warnings: list[str] = []
    for raw_group in raw_groups:
        if not isinstance(raw_group, Mapping):
            warnings.append("Skipped non-object ESPN summary injury group")
            continue
        team_obj = raw_group.get("team")
        if not isinstance(team_obj, Mapping):
            warnings.append("Skipped ESPN summary injury group missing team")
            continue
        raw_id = str(team_obj.get("id", "")).strip()
        raw_abbr = str(team_obj.get("abbreviation", "")).strip()
        canonical = None
        if raw_id:
            try:
                canonical = resolve_nba_by_espn_team_id(raw_id)
            except CanonicalTeamNotFoundError:
                canonical = None
        if canonical is None and raw_abbr:
            try:
                canonical = resolve_nba_by_espn_tricode(raw_abbr)
            except CanonicalTeamNotFoundError:
                canonical = None
        if canonical is None:
            warnings.append(
                f"Skipped unknown ESPN summary team id={raw_id!r} abbr={raw_abbr!r}"
            )
            continue
        raw_entries = raw_group.get("injuries")
        if not isinstance(raw_entries, list):
            continue
        parsed_entries: list[PlayerInjuryRecord] = []
        for item in raw_entries:
            rec, warn = _parse_single_injury_entry(
                item, cutoff=cutoff, redactor=active_redactor
            )
            if warn is not None:
                warnings.append(active_redactor.sanitize(warn))
            elif rec is not None:
                parsed_entries.append(rec)
        if parsed_entries:
            teams[canonical.api_basketball_team_id] = TeamInjuryReport(
                team_id=canonical.api_basketball_team_id,
                team_name=canonical.canonical_name,
                entries=_sort_entries(parsed_entries),
            )

    _enforce_no_future_injuries(teams, cutoff)
    return teams, tuple(warnings)


def _format_team_lines(
    team_name: str,
    report: TeamInjuryReport | None,
) -> list[str]:
    if report is None or not report.entries:
        return [f"- {team_name}: sin bajas reportadas."]
    lines = [f"- {team_name}:"]
    for entry in report.entries:
        tag = _STATUS_TAGS[entry.status]
        if entry.out_for_season:
            tag = f"{tag}/OFS"
        parts = [f"  * {entry.player_name} [{tag}]"]
        if entry.injury_detail:
            parts.append(entry.injury_detail)
        if entry.short_comment:
            parts.append(entry.short_comment)
        lines.append(" - ".join(parts))
    return lines


def format_matchup_injury_context(
    *,
    home_team_id: str,
    home_team_name: str,
    away_team_id: str,
    away_team_name: str,
    snapshot: LeagueInjuriesSnapshot,
    user_news_text: str | None = None,
    max_chars: int = MAX_INJURY_CONTEXT_CHARS,
) -> str | None:
    """Format strictly qualitative matchup injury context (never injects stale data)."""
    clean_user = user_news_text.strip() if isinstance(user_news_text, str) else ""
    if (
        snapshot.degraded
        or snapshot.is_stale
        or snapshot.source in ("unavailable", "unsupported_league")
    ):
        return clean_user or None

    home_report = snapshot.teams.get(home_team_id)
    away_report = snapshot.teams.get(away_team_id)
    cutoff_iso = format_utc_iso(snapshot.as_of_utc)
    has_any = bool((home_report and home_report.entries) or (away_report and away_report.entries))
    if not has_any:
        auto_block = (
            f"Reporte oficial de lesiones ESPN al corte {cutoff_iso}: "
            f"Sin bajas reportadas por ESPN para {home_team_name} ni {away_team_name}."
        )
    else:
        lines = [f"Reporte oficial de lesiones ESPN al corte {cutoff_iso}:"]
        lines.extend(_format_team_lines(home_team_name, home_report))
        lines.extend(_format_team_lines(away_team_name, away_report))
        auto_block = "\n".join(lines)
    if len(auto_block) > max_chars:
        auto_block = auto_block[: max_chars - 3].rstrip() + "..."

    if clean_user:
        merged = (
            f"[Noticias manuales]\n{clean_user}\n\n"
            f"[Reporte automatico ESPN]\n{auto_block}"
        )
        return merged[:_MAX_MERGED_NEWS_CHARS]
    return auto_block


class EspnInjuriesClient:
    """Fail-safe ESPN NBA injuries reader reusing ResilientHttpClient & SQLiteCacheStore."""

    def __init__(
        self,
        *,
        cache_store: SQLiteCacheStore,
        http_client: ResilientHttpClient,
        ttl_seconds: int = INJURIES_CACHE_TTL_SECONDS,
        redactor: SecretRedactor | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        self._cache_store = cache_store
        self._http_client = http_client
        self._ttl_seconds = ttl_seconds
        self._redactor = SecretRedactor() if redactor is None else redactor
        self._clock_fn = clock_fn

    def _unavailable(
        self,
        league_id: LeagueId,
        cutoff: datetime,
        message: str,
    ) -> LeagueInjuriesSnapshot:
        return LeagueInjuriesSnapshot(
            league_id=league_id,
            as_of_utc=cutoff,
            fetched_at_utc=None,
            source="unavailable",
            from_cache=False,
            is_stale=False,
            degraded=True,
            teams={},
            warnings=(self._redactor.sanitize(message)[:500],),
        )

    def get_league_injuries(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
    ) -> LeagueInjuriesSnapshot:
        """Fetch league injuries enforcing live window and updated_at_utc <= as_of_utc."""
        cutoff = validate_as_of_utc(as_of_utc)
        if league_id is not LeagueId.NBA:
            return LeagueInjuriesSnapshot(
                league_id=league_id,
                as_of_utc=cutoff,
                fetched_at_utc=None,
                source="unsupported_league",
                from_cache=False,
                is_stale=False,
                degraded=False,
                teams={},
                warnings=(),
            )

        cache_key, _ = SQLiteCacheStore.build_cache_key(
            provider=ExternalProvider.NBA_API,
            sanitized_endpoint=ESPN_INJURIES_ENDPOINT,
            sanitized_params={},
        )
        now_utc = validate_as_of_utc(self._clock_fn())
        if abs(now_utc - cutoff) > MAX_LIVE_INJURY_DRIFT:
            cached = self._cache_store.get_cached(cache_key)
            if cached is not None and cached.fetched_at_utc <= cutoff:
                try:
                    teams, parse_warnings = parse_espn_injuries_payload(
                        cached.payload_json,
                        as_of_utc=cutoff,
                        redactor=self._redactor,
                    )
                except AdapterValidationError as exc:
                    return self._unavailable(league_id, cutoff, str(exc))
                is_stale = (cutoff - cached.fetched_at_utc) > timedelta(
                    seconds=self._ttl_seconds
                )
                return LeagueInjuriesSnapshot(
                    league_id=league_id,
                    as_of_utc=cutoff,
                    fetched_at_utc=cached.fetched_at_utc,
                    source="espn_cache",
                    from_cache=True,
                    is_stale=is_stale,
                    degraded=is_stale,
                    teams=teams,
                    warnings=parse_warnings,
                )
            return self._unavailable(
                league_id, cutoff, "historical_injury_context_unavailable"
            )

        try:
            raw = self._http_client.get_json(
                endpoint=ESPN_INJURIES_ENDPOINT,
                ttl_seconds=self._ttl_seconds,
            )
            teams, parse_warnings = parse_espn_injuries_payload(
                raw.payload_json,
                as_of_utc=cutoff,
                redactor=self._redactor,
            )
        except (
            ExternalAPIError,
            DailyHardCapExceededError,
            AdapterValidationError,
            httpx.HTTPError,
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:
            return self._unavailable(
                league_id,
                cutoff,
                f"ESPN injuries unavailable: {exc}",
            )

        is_stale = raw.is_stale or raw.hard_cap_blocked
        warnings = [
            self._redactor.sanitize(msg)[:500] for _code, msg in raw.warning_items
        ]
        warnings.extend(parse_warnings)
        return LeagueInjuriesSnapshot(
            league_id=league_id,
            as_of_utc=cutoff,
            fetched_at_utc=raw.fetched_at_utc,
            source="espn_cache" if raw.from_cache else "espn_live",
            from_cache=raw.from_cache,
            is_stale=is_stale,
            degraded=is_stale,
            teams=teams,
            warnings=tuple(warnings),
        )


class MockInjuriesClient:
    """Offline deterministic fixture reader for MOCK_MODE=true (zero outbound network)."""

    def __init__(
        self,
        *,
        fixtures_dir: Path,
        redactor: SecretRedactor | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        self._fixtures_dir = fixtures_dir
        self._redactor = SecretRedactor() if redactor is None else redactor
        self._clock_fn = clock_fn

    def get_league_injuries(
        self,
        *,
        league_id: LeagueId,
        as_of_utc: datetime,
    ) -> LeagueInjuriesSnapshot:
        """Load offline fixture injuries filtering out any timestamp > as_of_utc."""
        cutoff = validate_as_of_utc(as_of_utc)
        if league_id is not LeagueId.NBA:
            return LeagueInjuriesSnapshot(
                league_id=league_id,
                as_of_utc=cutoff,
                fetched_at_utc=None,
                source="unsupported_league",
                from_cache=False,
                is_stale=False,
                degraded=False,
                teams={},
                warnings=(),
            )
        fixture_path = self._fixtures_dir / league_id.value / "injuries.json"
        try:
            raw_obj: object = json.loads(fixture_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return LeagueInjuriesSnapshot(
                league_id=league_id,
                as_of_utc=cutoff,
                fetched_at_utc=None,
                source="unavailable",
                from_cache=False,
                is_stale=False,
                degraded=True,
                teams={},
                warnings=(self._redactor.sanitize(f"Missing/invalid mock injuries: {exc}")[:500],),
            )
        if not isinstance(raw_obj, Mapping) or not isinstance(raw_obj.get("teams"), Mapping):
            return LeagueInjuriesSnapshot(
                league_id=league_id,
                as_of_utc=cutoff,
                fetched_at_utc=None,
                source="unavailable",
                from_cache=False,
                is_stale=False,
                degraded=True,
                teams={},
                warnings=("Invalid mock injuries fixture structure",),
            )
        raw_fetched = raw_obj.get("fetched_at_utc")
        fetched_at = (
            parse_upstream_utc(raw_fetched)
            if isinstance(raw_fetched, str) and raw_fetched.strip()
            else validate_as_of_utc(self._clock_fn())
        )
        teams: dict[str, TeamInjuryReport] = {}
        for team_id, team_raw in raw_obj["teams"].items():
            if not isinstance(team_raw, Mapping):
                continue
            entries_raw = team_raw.get("entries", [])
            if not isinstance(entries_raw, list):
                continue
            kept: list[PlayerInjuryRecord] = []
            for entry_obj in entries_raw:
                if not isinstance(entry_obj, Mapping):
                    continue
                rec = PlayerInjuryRecord.model_validate_json(json.dumps(entry_obj))
                if rec.updated_at_utc <= cutoff:
                    kept.append(rec)
            if kept:
                teams[str(team_id)] = TeamInjuryReport(
                    team_id=str(team_raw.get("team_id", team_id)),
                    team_name=str(team_raw.get("team_name", team_id)),
                    entries=_sort_entries(kept),
                )
        _enforce_no_future_injuries(teams, cutoff)
        return LeagueInjuriesSnapshot(
            league_id=league_id,
            as_of_utc=cutoff,
            fetched_at_utc=fetched_at,
            source="mock_fixture",
            from_cache=True,
            is_stale=False,
            degraded=False,
            teams=teams,
            warnings=(),
        )


def _merge_warnings(
    existing: tuple[str, ...],
    extra: Sequence[str],
) -> tuple[str, ...]:
    merged = list(existing)
    for item in extra:
        if item and item not in merged:
            merged.append(item)
    return tuple(merged)


class InjuryAwareSignalOrchestrator(SignalOrchestrator):
    """SignalOrchestrator subclass injecting fresh ESPN injury context without touching Specs 01-06."""

    def __init__(
        self,
        *,
        stats_repo: StatsHistoryRepository,
        odds_repo: OddsSnapshotRepository,
        paper_repo: PaperTradingRepository,
        gemini_client: GeminiContextClient,
        injuries_provider: InjuriesProvider | None = None,
        redactor: SecretRedactor | None = None,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        super().__init__(
            stats_repo=stats_repo,
            odds_repo=odds_repo,
            paper_repo=paper_repo,
            gemini_client=gemini_client,
            redactor=redactor,
            clock_fn=clock_fn,
        )
        self._injuries_provider = injuries_provider
        self._active_slate_snapshot: LeagueInjuriesSnapshot | None = None

    def get_league_injuries(
        self,
        league_id: LeagueId,
        as_of_utc: datetime,
    ) -> LeagueInjuriesSnapshot:
        """Return causal injury snapshot for API and orchestrator use."""
        cutoff = validate_as_of_utc(as_of_utc)
        if self._injuries_provider is None:
            return LeagueInjuriesSnapshot(
                league_id=league_id,
                as_of_utc=cutoff,
                fetched_at_utc=None,
                source="unavailable",
                from_cache=False,
                is_stale=False,
                degraded=True,
                teams={},
                warnings=("injuries_provider_not_configured",),
            )
        return self._injuries_provider.get_league_injuries(
            league_id=league_id,
            as_of_utc=cutoff,
        )

    def analyze_game(
        self,
        *,
        league_config: LeagueConfig,
        game: GameRecord,
        odds_event: NormalizedOddsEvent,
        fitted_model: FittedProjectionModel,
        as_of_utc: datetime,
        include_alternates: bool = False,
        news_text: str | None = None,
        image: ImageAttachment | None = None,
        manual_override: bool = False,
    ) -> GameAnalysisResult:
        cutoff = validate_as_of_utc(as_of_utc)
        in_slate = self._active_slate_snapshot is not None
        snapshot = (
            self._active_slate_snapshot
            if self._active_slate_snapshot is not None
            else self.get_league_injuries(league_config.league_id, cutoff)
        )
        effective_news = format_matchup_injury_context(
            home_team_id=game.home_team_id,
            home_team_name=game.home_team_name,
            away_team_id=game.away_team_id,
            away_team_name=game.away_team_name,
            snapshot=snapshot,
            user_news_text=news_text,
        )
        result = super().analyze_game(
            league_config=league_config,
            game=game,
            odds_event=odds_event,
            fitted_model=fitted_model,
            as_of_utc=cutoff,
            include_alternates=include_alternates,
            news_text=effective_news,
            image=image,
            manual_override=manual_override,
        )
        if not in_slate and snapshot.warnings:
            return result.model_copy(
                update={"warnings": _merge_warnings(result.warnings, snapshot.warnings)}
            )
        return result

    def analyze_slate(
        self,
        *,
        league_config: LeagueConfig,
        games: Sequence[GameRecord],
        odds_events: Sequence[NormalizedOddsEvent],
        fitted_model: FittedProjectionModel,
        as_of_utc: datetime,
        include_alternates: bool = False,
        news_by_game_id: Mapping[str, str] | None = None,
        manual_override: bool = False,
    ) -> SlateAnalysisResult:
        cutoff = validate_as_of_utc(as_of_utc)
        snapshot = self.get_league_injuries(league_config.league_id, cutoff)
        self._active_slate_snapshot = snapshot
        try:
            result = super().analyze_slate(
                league_config=league_config,
                games=games,
                odds_events=odds_events,
                fitted_model=fitted_model,
                as_of_utc=cutoff,
                include_alternates=include_alternates,
                news_by_game_id=news_by_game_id,
                manual_override=manual_override,
            )
        finally:
            self._active_slate_snapshot = None
        if snapshot.warnings:
            return result.model_copy(
                update={"warnings": _merge_warnings(result.warnings, snapshot.warnings)}
            )
        return result


__all__ = [
    "ESPN_INJURIES_ENDPOINT",
    "INJURIES_CACHE_TTL_SECONDS",
    "MAX_INJURY_CONTEXT_CHARS",
    "MAX_LIVE_INJURY_DRIFT",
    "EspnInjuriesClient",
    "InjuriesProvider",
    "InjuryAwareSignalOrchestrator",
    "MockInjuriesClient",
    "format_matchup_injury_context",
    "normalize_injury_status",
    "parse_espn_injuries_payload",
    "parse_espn_summary_injuries_payload",
]
