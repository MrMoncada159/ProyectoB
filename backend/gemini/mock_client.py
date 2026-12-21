"""Deterministic mock Gemini client and strict live/mock factory."""

from collections.abc import Callable
from datetime import datetime
import json
from pathlib import Path
import time

import httpx

from backend.adapters.clock import utc_now, validate_as_of_utc
from backend.adapters.env_settings import EnvSettings, ExternalProvider
from backend.adapters.exceptions import (
    FixtureLoadError,
    SecretConfigurationError,
)
from backend.adapters.http_client import HttpClientConfig, ResilientHttpClient
from backend.adapters.redaction import SecretRedactor
from backend.adapters.sqlite_store import SQLiteCacheStore
from backend.gemini.client import GeminiRestClient, _enforce_invocation_guards
from backend.gemini.contracts import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_API_BASE_URL,
    GEMINI_SCHEMA_VERSION,
    GeminiAuditRequest,
    GeminiAuditResult,
    GeminiContextClient,
    GeminiWarning,
    GeminiWarningCode,
    SignalVerdict,
)
from backend.gemini.exceptions import GeminiValidationError
from backend.gemini.schema import (
    parse_generate_content_response,
    validate_model_name,
)
from backend.gemini.verdict import resolve_signal_verdict
from backend.leagues import LeagueConfig

DEFAULT_GEMINI_FIXTURES_DIR: Path = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "gemini"
)


class MockGeminiClient:
    """Zero-cost deterministic Gemini client backed by tests/fixtures/gemini JSON files."""

    def __init__(
        self,
        *,
        fixtures_dir: Path | None = None,
        model: str = DEFAULT_GEMINI_MODEL,
        clock_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        self._fixtures_dir = (
            DEFAULT_GEMINI_FIXTURES_DIR if fixtures_dir is None else fixtures_dir
        )
        self._model = validate_model_name(model)
        self._clock_fn = clock_fn

    @property
    def model(self) -> str:
        """Return validated Gemini model identifier."""
        return self._model

    def _read_fixture_text(self, path: Path) -> str:
        if not path.is_file():
            raise FixtureLoadError(f"Gemini fixture file not found: {path}")
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise FixtureLoadError(f"Failed reading Gemini fixture {path}: {exc}") from exc

    def audit_context(
        self,
        *,
        league_config: LeagueConfig,
        request: GeminiAuditRequest,
    ) -> GeminiAuditResult:
        """Load and validate a deterministic Gemini REST v1beta fixture report."""
        _enforce_invocation_guards(league_config, request)
        fetched_at = validate_as_of_utc(self._clock_fn())
        fixture_path = (
            self._fixtures_dir / league_config.league_id.value / "reports.json"
        )
        raw_text = self._read_fixture_text(fixture_path)
        try:
            parsed: object = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise FixtureLoadError(
                f"Corrupt Gemini fixture {fixture_path}: {exc}"
            ) from exc
        if not isinstance(parsed, dict) or request.game_id not in parsed:
            raise FixtureLoadError(
                f"Gemini fixture {fixture_path} missing game_id {request.game_id!r}"
            )
        envelope_json = json.dumps(parsed[request.game_id])
        try:
            report, gemini_json = parse_generate_content_response(envelope_json)
        except GeminiValidationError as exc:
            raise FixtureLoadError(
                f"Invalid Gemini fixture envelope for {request.game_id!r} "
                f"in {fixture_path}: {exc}"
            ) from exc

        mock_warning = GeminiWarning(
            code=GeminiWarningCode.MOCK_MODE_ACTIVE,
            message=(
                f"MOCK_MODE active: serving Gemini context for "
                f"{league_config.league_id.value}/{request.game_id} from fixture"
            ),
        )
        provisional = GeminiAuditResult(
            league_id=request.league_id,
            game_id=request.game_id,
            model_name=self._model,
            schema_version=GEMINI_SCHEMA_VERSION,
            provider=ExternalProvider.GEMINI_API,
            report=report,
            gemini_json=gemini_json,
            audit_succeeded=True,
            verdict=SignalVerdict.REVISION_MANUAL,
            from_cache=True,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=fetched_at,
            warnings=(mock_warning,),
        )
        resolved = resolve_signal_verdict(
            math_passed=request.math_passed,
            audit_result=provisional,
        )
        return provisional.model_copy(update={"verdict": resolved})


def build_gemini_client(
    *,
    env_settings: EnvSettings,
    model: str = DEFAULT_GEMINI_MODEL,
    cache_store: SQLiteCacheStore | None = None,
    fixtures_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    client_config: HttpClientConfig | None = None,
    clock_fn: Callable[[], datetime] = utc_now,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> GeminiContextClient:
    """Construct MockGeminiClient when MOCK_MODE=true or live GeminiRestClient otherwise."""
    clean_model = validate_model_name(model)
    if env_settings.mock_mode:
        return MockGeminiClient(
            fixtures_dir=fixtures_dir,
            model=clean_model,
            clock_fn=clock_fn,
        )

    api_key = env_settings.secret_for(ExternalProvider.GEMINI_API)
    if api_key is None or not api_key.get_secret_value().strip():
        raise SecretConfigurationError(
            "GEMINI_API_KEY is required when MOCK_MODE=false "
            "(silent fallback to MockGeminiClient is prohibited)"
        )

    active_cache = (
        SQLiteCacheStore(env_settings.sqlite_db_path)
        if cache_store is None
        else cache_store
    )
    redactor = SecretRedactor(env_settings.all_secret_values())
    http_client = ResilientHttpClient(
        provider=ExternalProvider.GEMINI_API,
        base_url=GEMINI_API_BASE_URL,
        cache_store=active_cache,
        daily_limit=env_settings.daily_limit_for(ExternalProvider.GEMINI_API),
        config=client_config,
        redactor=redactor,
        transport=transport,
        clock_fn=clock_fn,
        sleep_fn=sleep_fn,
    )
    return GeminiRestClient(
        http_client=http_client,
        api_key=api_key,
        model=clean_model,
        redactor=redactor,
        clock_fn=clock_fn,
    )


__all__ = [
    "DEFAULT_GEMINI_FIXTURES_DIR",
    "MockGeminiClient",
    "build_gemini_client",
]
