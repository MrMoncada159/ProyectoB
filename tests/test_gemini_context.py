"""Comprehensive test suite for Spec 05 (backend/gemini & post_json): T01-T08, E01-E22."""

from __future__ import annotations

import ast
import base64
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import socket
import traceback

import httpx
from pydantic import SecretStr, ValidationError
import pytest

from backend.adapters import (
    EnvSettings,
    ExternalProvider,
    HttpClientConfig,
    ResilientHttpClient,
    SQLiteCacheStore,
    SecretRedactor,
    connect_sqlite,
)
from backend.gemini import (
    DEFAULT_GEMINI_FIXTURES_DIR,
    DEFAULT_GEMINI_MODEL,
    GEMINI_API_BASE_URL,
    MAX_IMAGE_BYTES,
    AdapterValidationError,
    AllowedImageMimeType,
    ExternalAPIError,
    FixtureLoadError,
    GeminiAuditRequest,
    GeminiAuditResult,
    GeminiContextReport,
    GeminiInvocationBlockedError,
    GeminiRestClient,
    GeminiValidationError,
    GeminiWarningCode,
    ImageAttachment,
    InjuryEntry,
    InjuryStatus,
    InvalidAsOfUtcError,
    LeagueIsolationError,
    LoadManagementRisk,
    MockGeminiClient,
    QualitativeFlag,
    SecretConfigurationError,
    SignalVerdict,
    TeamSide,
    build_cache_identity,
    build_gemini_client,
    build_generate_content_payload,
    parse_generate_content_response,
    resolve_signal_verdict,
    validate_model_name,
)
from backend.gemini.client import _convert_http_warnings, _sanitize_warning
from backend.leagues import LeagueId, load_league_config

REPO_ROOT = Path(__file__).resolve().parents[1]
GEMINI_PACKAGE_DIR = REPO_ROOT / "backend" / "gemini"
SECRET_KEY = "SUPER_SECRET_GEMINI_KEY_999"

VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
VALID_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
VALID_WEBP = b"RIFF\x14\x00\x00\x00WEBP" + b"\x00" * 12


@pytest.fixture(autouse=True)
def block_real_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent any real outbound network socket usage across the entire suite."""

    def _forbidden(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"Real socket access forbidden in tests: {args!r}")

    monkeypatch.setattr(socket, "socket", _forbidden)


class _ManualClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current = self.current + delta


def _make_request(
    *,
    league_id: LeagueId = LeagueId.NBA,
    game_id: str = "nba-g1",
    home_team: str = "Boston Celtics",
    away_team: str = "Los Angeles Lakers",
    news_text: str = "Standard pregame injury report.",
    image: ImageAttachment | None = None,
    math_passed: bool = True,
    manual_override: bool = False,
    tipoff_utc: datetime | None = None,
    as_of_utc: datetime | None = None,
) -> GeminiAuditRequest:
    tip = (
        datetime(2026, 11, 12, 0, 30, tzinfo=timezone.utc)
        if tipoff_utc is None
        else tipoff_utc
    )
    as_of = tip - timedelta(hours=1) if as_of_utc is None else as_of_utc
    return GeminiAuditRequest(
        league_id=league_id,
        game_id=game_id,
        home_team=home_team,
        away_team=away_team,
        tipoff_utc=tip,
        as_of_utc=as_of,
        news_text=news_text,
        image=image,
        math_passed=math_passed,
        manual_override=manual_override,
    )


def _envelope(
    inner: dict[str, object] | str,
    *,
    finish_reason: str = "STOP",
) -> dict[str, object]:
    text = inner if isinstance(inner, str) else json.dumps(inner)
    return {
        "candidates": [
            {
                "finishReason": finish_reason,
                "content": {"role": "model", "parts": [{"text": text}]},
            }
        ]
    }


def _clear_report_dict() -> dict[str, object]:
    return {
        "key_injuries": [],
        "load_management_risk": "low",
        "red_flags": [],
        "qualitative_flag": "clear",
        "summary": "No notable rotation absences reported.",
    }


def _caution_report_dict() -> dict[str, object]:
    return {
        "key_injuries": [
            {
                "player_name": "Star Guard",
                "team_side": "home",
                "status": "questionable",
                "impact_note": "Shootaround soreness noted.",
            }
        ],
        "load_management_risk": "medium",
        "red_flags": ["Starter questionable"],
        "qualitative_flag": "caution",
        "summary": "Manual review recommended before signal approval.",
    }


def _block_report_dict() -> dict[str, object]:
    return {
        "key_injuries": [
            {
                "player_name": "All-Star Wing",
                "team_side": "away",
                "status": "out",
                "impact_note": "Late scratch before tipoff.",
            }
        ],
        "load_management_risk": "high",
        "red_flags": ["Late core scratch"],
        "qualitative_flag": "block",
        "summary": "Material late absence blocks signal.",
    }


def _live_env(tmp_path: Path, *, limit: int = 30) -> EnvSettings:
    return EnvSettings(
        mock_mode=False,
        gemini_api_key=SecretStr(SECRET_KEY),
        daily_gemini_api_limit=limit,
        sqlite_db_path=tmp_path / "engine.db",
    )


def _count_usage(db_path: Path) -> int:
    with connect_sqlite(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM api_usage_log WHERE provider = ?",
            (ExternalProvider.GEMINI_API.value,),
        ).fetchone()
    return int(row["cnt"])


# ---------------------------------------------------------------------------
# T01: End-to-end MOCK_MODE=true across NBA, Euroleague, and NCAAB
# ---------------------------------------------------------------------------
def test_t01_end_to_end_mock_mode_all_leagues(tmp_path: Path) -> None:
    clock = _ManualClock(datetime(2026, 11, 11, 22, 0, tzinfo=timezone.utc))
    env = EnvSettings(mock_mode=True, sqlite_db_path=tmp_path / "engine.db")
    client = build_gemini_client(env_settings=env, clock_fn=clock)
    assert isinstance(client, MockGeminiClient)
    assert client.model == DEFAULT_GEMINI_MODEL
    assert DEFAULT_GEMINI_FIXTURES_DIR.is_dir()

    cases = (
        (LeagueId.NBA, "nba-g1", SignalVerdict.APROBAR),
        (LeagueId.NBA, "nba-g-future", SignalVerdict.REVISION_MANUAL),
        (LeagueId.EUROLEAGUE, "el-g1", SignalVerdict.APROBAR),
        (LeagueId.EUROLEAGUE, "el-g-future", SignalVerdict.DESCARTAR),
        (LeagueId.NCAAB, "ncaa-g1", SignalVerdict.APROBAR),
        (LeagueId.NCAAB, "ncaa-g-future", SignalVerdict.REVISION_MANUAL),
    )
    for league_id, game_id, expected_verdict in cases:
        cfg = load_league_config(league_id)
        res = client.audit_context(
            league_config=cfg,
            request=_make_request(league_id=league_id, game_id=game_id),
        )
        assert res.audit_succeeded is True
        assert res.report is not None
        assert res.gemini_json is not None
        assert res.from_cache is True
        assert res.is_stale is False
        assert res.hard_cap_blocked is False
        assert res.verdict is expected_verdict
        assert any(w.code is GeminiWarningCode.MOCK_MODE_ACTIVE for w in res.warnings)
        # Round-trip JSON matches strict contract.
        assert GeminiContextReport.model_validate_json(res.gemini_json) == res.report


# ---------------------------------------------------------------------------
# T02: GeminiRestClient via MockTransport, header auth, cache TTL, usage log
# ---------------------------------------------------------------------------
def test_t02_live_client_post_json_cache_and_usage_log(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_envelope(_clear_report_dict()))

    clock = _ManualClock(datetime(2026, 11, 11, 23, 30, tzinfo=timezone.utc))
    env = _live_env(tmp_path)
    cfg = load_league_config(LeagueId.NBA)
    client = build_gemini_client(
        env_settings=env,
        transport=httpx.MockTransport(_handler),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    assert isinstance(client, GeminiRestClient)
    assert client.model == "gemini-3.5-flash-lite"

    req = _make_request()
    res = client.audit_context(league_config=cfg, request=req)
    assert res.audit_succeeded is True
    assert res.from_cache is False
    assert res.verdict is SignalVerdict.APROBAR
    assert len(calls) == 1
    assert calls[0].method == "POST"
    assert str(calls[0].url) == (
        f"{GEMINI_API_BASE_URL}/v1beta/models/gemini-3.5-flash-lite:generateContent"
    )
    assert calls[0].url.query == b""
    assert calls[0].headers["x-goog-api-key"] == SECRET_KEY

    body = json.loads(calls[0].content.decode("utf-8"))
    assert body["generationConfig"]["temperature"] == 0.0
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert "responseSchema" in body["generationConfig"]
    assert "math_passed" not in json.dumps(body)
    assert "manual_override" not in json.dumps(body)
    assert SECRET_KEY not in json.dumps(body)

    # Cache hit inside TTL triggers 0 extra HTTP calls.
    clock.advance(timedelta(seconds=cfg.cache_ttl_seconds - 5))
    res_cached = client.audit_context(league_config=cfg, request=req)
    assert res_cached.from_cache is True
    assert res_cached.is_stale is False
    assert res_cached.verdict is SignalVerdict.APROBAR
    assert len(calls) == 1
    assert _count_usage(env.sqlite_db_path) == 1

    with connect_sqlite(env.sqlite_db_path) as conn:
        cache_rows = conn.execute(
            "SELECT fetched_at_utc, ttl_seconds, params_canonical_json "
            "FROM http_response_cache"
        ).fetchall()
    assert len(cache_rows) == 1
    assert int(cache_rows[0]["ttl_seconds"]) == cfg.cache_ttl_seconds
    assert len(str(cache_rows[0]["fetched_at_utc"])) == 27
    params_obj = json.loads(str(cache_rows[0]["params_canonical_json"]))
    assert params_obj["http_method"] == "POST"
    assert SECRET_KEY not in str(cache_rows[0]["params_canonical_json"])

    # Empty API key rejected directly on GeminiRestClient constructor.
    store = SQLiteCacheStore(tmp_path / "direct.db")
    http_client = ResilientHttpClient(
        provider=ExternalProvider.GEMINI_API,
        base_url=GEMINI_API_BASE_URL,
        cache_store=store,
        daily_limit=30,
        transport=httpx.MockTransport(_handler),
    )
    with pytest.raises(SecretConfigurationError):
        GeminiRestClient(http_client=http_client, api_key=SecretStr("   "))
    with pytest.raises(AdapterValidationError):
        http_client.post_json(
            endpoint="/v1beta/test",
            json_body={},
            cache_identity={"k": "v"},
            ttl_seconds=0,
        )


# ---------------------------------------------------------------------------
# T03, E01, E02, E03: Hard Cap 30/day UTC, call #31 blocked, UTC day reset
# ---------------------------------------------------------------------------
def test_t03_e01_e02_e03_hard_cap_30_daily_and_utc_reset(tmp_path: Path) -> None:
    http_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(200, json=_envelope(_clear_report_dict()))

    clock = _ManualClock(datetime(2026, 11, 15, 23, 0, tzinfo=timezone.utc))
    env = _live_env(tmp_path, limit=30)
    cfg = load_league_config(LeagueId.NBA)
    client = build_gemini_client(
        env_settings=env,
        transport=httpx.MockTransport(_handler),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    for idx in range(30):
        res = client.audit_context(
            league_config=cfg,
            request=_make_request(game_id=f"nba-g-{idx}"),
        )
        assert res.verdict is SignalVerdict.APROBAR
    assert http_calls == 30
    assert _count_usage(env.sqlite_db_path) == 30

    # E02: Call #31 without cache -> blocked cleanly, REVISION_MANUAL, 0 HTTP calls.
    blocked = client.audit_context(
        league_config=cfg,
        request=_make_request(game_id="nba-g-uncached"),
    )
    assert http_calls == 30
    assert blocked.audit_succeeded is False
    assert blocked.report is None
    assert blocked.gemini_json is None
    assert blocked.hard_cap_blocked is True
    assert blocked.verdict is SignalVerdict.REVISION_MANUAL
    assert any(w.code is GeminiWarningCode.DAILY_HARD_CAP_REACHED for w in blocked.warnings)

    # E01: Call #31 with expired cache -> stale report shown, REVISION_MANUAL forced!
    clock.advance(timedelta(seconds=cfg.cache_ttl_seconds + 1))
    stale = client.audit_context(
        league_config=cfg,
        request=_make_request(game_id="nba-g-0"),
    )
    assert http_calls == 30
    assert stale.from_cache is True
    assert stale.is_stale is True
    assert stale.hard_cap_blocked is True
    assert stale.audit_succeeded is True
    assert stale.report is not None
    assert stale.verdict is SignalVerdict.REVISION_MANUAL
    assert any(w.code is GeminiWarningCode.DAILY_HARD_CAP_REACHED for w in stale.warnings)

    # E03: Next UTC day resets budget.
    clock.current = datetime(2026, 11, 16, 0, 5, tzinfo=timezone.utc)
    fresh = client.audit_context(
        league_config=cfg,
        request=_make_request(game_id="nba-g-0"),
    )
    assert http_calls == 31
    assert fresh.from_cache is False
    assert fresh.hard_cap_blocked is False
    assert fresh.verdict is SignalVerdict.APROBAR


# ---------------------------------------------------------------------------
# T04, E04, E05, E06: Fail-safe matrix, retries, timeouts, 4xx no retry
# ---------------------------------------------------------------------------
def test_t04_e04_e05_e06_fail_safe_retries_and_timeouts(tmp_path: Path) -> None:
    # E04
    with pytest.raises(ValidationError):
        HttpClientConfig(timeout_seconds=11.0)
    with pytest.raises(ValidationError):
        HttpClientConfig(max_retries=3)

    cfg = load_league_config(LeagueId.NBA)
    clock = _ManualClock(datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc))

    # E05a: 429 -> 503 -> 200 recovery with exact backoff [0.5, 1.0].
    sleeps: list[float] = []
    statuses = iter([429, 503, 200])

    def _recover(request: httpx.Request) -> httpx.Response:
        status = next(statuses)
        if status == 200:
            return httpx.Response(200, json=_envelope(_clear_report_dict()))
        return httpx.Response(status, json={"error": "transient"})

    env = _live_env(tmp_path)
    client = build_gemini_client(
        env_settings=env,
        transport=httpx.MockTransport(_recover),
        clock_fn=clock,
        sleep_fn=sleeps.append,
    )
    ok = client.audit_context(league_config=cfg, request=_make_request())
    assert ok.verdict is SignalVerdict.APROBAR
    assert sleeps == [0.5, 1.0]
    assert _count_usage(env.sqlite_db_path) == 3

    # E05b: Timeout x 3 with expired cache -> STALE_CACHE_FALLBACK + REVISION_MANUAL.
    clock.advance(timedelta(seconds=cfg.cache_ttl_seconds + 1))

    def _timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated timeout")

    client_stale = build_gemini_client(
        env_settings=env,
        transport=httpx.MockTransport(_timeout),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    stale = client_stale.audit_context(league_config=cfg, request=_make_request())
    assert stale.from_cache is True
    assert stale.is_stale is True
    assert stale.hard_cap_blocked is False
    assert stale.verdict is SignalVerdict.REVISION_MANUAL
    assert any(w.code is GeminiWarningCode.STALE_CACHE_FALLBACK for w in stale.warnings)

    # E05c: Timeout x 3 without cache -> UPSTREAM_API_FAILURE + REVISION_MANUAL.
    env_empty = _live_env(tmp_path / "empty")
    client_down = build_gemini_client(
        env_settings=env_empty,
        transport=httpx.MockTransport(_timeout),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    down = client_down.audit_context(league_config=cfg, request=_make_request())
    assert down.audit_succeeded is False
    assert down.report is None
    assert down.verdict is SignalVerdict.REVISION_MANUAL
    assert any(w.code is GeminiWarningCode.UPSTREAM_API_FAILURE for w in down.warnings)
    assert _count_usage(env_empty.sqlite_db_path) == 3

    # E06: 400 / 401 / 403 -> single HTTP attempt, immediate fail-safe.
    for code in (400, 401, 403):
        attempts = 0

        def _err(request: httpx.Request, status: int = code) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(status, json={"error": "client"})

        env_4xx = _live_env(tmp_path / f"err_{code}")
        client_4xx = build_gemini_client(
            env_settings=env_4xx,
            transport=httpx.MockTransport(_err),
            clock_fn=clock,
            sleep_fn=lambda _: None,
        )
        res_4xx = client_4xx.audit_context(league_config=cfg, request=_make_request())
        assert attempts == 1
        assert res_4xx.audit_succeeded is False
        assert res_4xx.verdict is SignalVerdict.REVISION_MANUAL
        assert any(w.code is GeminiWarningCode.UPSTREAM_API_FAILURE for w in res_4xx.warnings)

    # Schema failure inside live client -> INVALID_RESPONSE_SCHEMA + REVISION_MANUAL.
    env_bad = _live_env(tmp_path / "bad_schema")
    client_bad = build_gemini_client(
        env_settings=env_bad,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=_envelope("{corrupt"))
        ),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    res_bad = client_bad.audit_context(league_config=cfg, request=_make_request())
    assert res_bad.audit_succeeded is False
    assert res_bad.report is None
    assert res_bad.gemini_json is None
    assert res_bad.verdict is SignalVerdict.REVISION_MANUAL
    assert any(
        w.code is GeminiWarningCode.INVALID_RESPONSE_SCHEMA for w in res_bad.warnings
    )


# ---------------------------------------------------------------------------
# T05, E08, E09, E18: Invocation guard, manual_override, league isolation
# ---------------------------------------------------------------------------
def test_t05_e08_e09_e18_invocation_guard_and_manual_override(tmp_path: Path) -> None:
    http_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(200, json=_envelope(_clear_report_dict()))

    clock = _ManualClock(datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc))
    env = _live_env(tmp_path)
    nba_cfg = load_league_config(LeagueId.NBA)
    live = build_gemini_client(
        env_settings=env,
        transport=httpx.MockTransport(_handler),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    mock = MockGeminiClient(clock_fn=clock)

    blocked_req = _make_request(math_passed=False, manual_override=False)
    for client in (live, mock):
        with pytest.raises(GeminiInvocationBlockedError):
            client.audit_context(league_config=nba_cfg, request=blocked_req)
    assert http_calls == 0
    assert _count_usage(env.sqlite_db_path) == 0
    with connect_sqlite(env.sqlite_db_path) as conn:
        assert conn.execute("SELECT COUNT(*) AS cnt FROM http_response_cache").fetchone()["cnt"] == 0

    # E09: manual_override=True executes audit for human inspection, verdict stays DESCARTAR.
    override_req = _make_request(math_passed=False, manual_override=True)
    res_live = live.audit_context(league_config=nba_cfg, request=override_req)
    assert http_calls == 1
    assert res_live.audit_succeeded is True
    assert res_live.report is not None
    assert res_live.report.qualitative_flag is QualitativeFlag.CLEAR
    assert res_live.verdict is SignalVerdict.DESCARTAR

    res_mock = mock.audit_context(league_config=nba_cfg, request=override_req)
    assert res_mock.audit_succeeded is True
    assert res_mock.verdict is SignalVerdict.DESCARTAR

    # E18: League isolation before cache or HTTP.
    euro_req = _make_request(league_id=LeagueId.EUROLEAGUE, game_id="el-g1")
    for client in (live, mock):
        with pytest.raises(LeagueIsolationError):
            client.audit_context(league_config=nba_cfg, request=euro_req)
    assert http_calls == 1


# ---------------------------------------------------------------------------
# T06, E07: Zero leakage of GEMINI_API_KEY anywhere
# ---------------------------------------------------------------------------
def test_t06_e07_secret_redaction_everywhere(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    clock = _ManualClock(datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc))
    cfg = load_league_config(LeagueId.NBA)
    env = _live_env(tmp_path)

    def _handler_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"upstream fail x-goog-api-key={SECRET_KEY}")

    def _handler_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout x-goog-api-key: {SECRET_KEY}")

    for label, handler in (("err500", _handler_500), ("timeout", _handler_timeout)):
        sub_env = _live_env(tmp_path / label)
        client = build_gemini_client(
            env_settings=sub_env,
            transport=httpx.MockTransport(handler),
            clock_fn=clock,
            sleep_fn=lambda _: None,
        )
        res = client.audit_context(league_config=cfg, request=_make_request())
        assert res.verdict is SignalVerdict.REVISION_MANUAL
        for warning in res.warnings:
            assert SECRET_KEY not in warning.message

    # Success 200 where upstream echoes the secret inside summary.
    leaky = _clear_report_dict()
    leaky["summary"] = f"echoed {SECRET_KEY}"
    captured_urls: list[str] = []

    def _handler_ok(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        return httpx.Response(200, json=_envelope(leaky))

    client_ok = build_gemini_client(
        env_settings=env,
        transport=httpx.MockTransport(_handler_ok),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    res_ok = client_ok.audit_context(league_config=cfg, request=_make_request())
    assert res_ok.verdict is SignalVerdict.APROBAR
    assert all(SECRET_KEY not in url for url in captured_urls)
    assert SECRET_KEY not in caplog.text

    # Confirm direct warning redaction helper handles secret-only strings too.
    redactor = SecretRedactor((SECRET_KEY,))
    assert SECRET_KEY not in _sanitize_warning(
        GeminiWarningCode.UPSTREAM_API_FAILURE, f"hdr x-goog-api-key: {SECRET_KEY}", redactor
    ).message
    assert _sanitize_warning(
        GeminiWarningCode.UPSTREAM_API_FAILURE, "", redactor
    ).message == GeminiWarningCode.UPSTREAM_API_FAILURE.value

    # Check SQLite cache and usage log never store the secret.
    with connect_sqlite(env.sqlite_db_path) as conn:
        for table in ("http_response_cache", "api_usage_log"):
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            for row in rows:
                d = dict(row)
                if table == "http_response_cache":
                    assert SECRET_KEY not in str(d["endpoint"])
                    assert SECRET_KEY not in str(d["params_canonical_json"])
                else:
                    assert SECRET_KEY not in str(d)

    # Confirm ExternalAPIError exception path also strips key.
    store = SQLiteCacheStore(tmp_path / "direct_exc.db")
    http_client = ResilientHttpClient(
        provider=ExternalProvider.GEMINI_API,
        base_url=GEMINI_API_BASE_URL,
        cache_store=store,
        daily_limit=30,
        redactor=redactor,
        transport=httpx.MockTransport(_handler_500),
        clock_fn=clock,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(ExternalAPIError) as exc_info:
        http_client.post_json(
            endpoint="/v1beta/models/gemini-3.5-flash-lite:generateContent",
            json_body={"a": 1},
            headers={"x-goog-api-key": SECRET_KEY},
            cache_identity={"k": "1"},
            ttl_seconds=900,
        )
    tb = "".join(traceback.format_exception(type(exc_info.value), exc_info.value, exc_info.value.__traceback__))
    assert SECRET_KEY not in str(exc_info.value)
    assert SECRET_KEY not in tb


# ---------------------------------------------------------------------------
# T07, E15, E16: Multimodal attachments, magic bytes, cache_key isolation
# ---------------------------------------------------------------------------
def test_t07_e15_e16_multimodal_images_and_cache_key_isolation(tmp_path: Path) -> None:
    # E15: invalid MIME, empty, oversized, mismatched magic bytes
    with pytest.raises(ValidationError):
        ImageAttachment(mime_type="image/gif", data_bytes=VALID_PNG)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ImageAttachment(mime_type=AllowedImageMimeType.PNG, data_bytes=b"")
    with pytest.raises(ValidationError):
        ImageAttachment(
            mime_type=AllowedImageMimeType.PNG,
            data_bytes=VALID_PNG + b"\x00" * MAX_IMAGE_BYTES,
        )
    with pytest.raises(ValidationError):
        ImageAttachment(mime_type=AllowedImageMimeType.PNG, data_bytes=VALID_JPEG)
    with pytest.raises(ValidationError):
        ImageAttachment(mime_type=AllowedImageMimeType.JPEG, data_bytes=VALID_PNG)
    with pytest.raises(ValidationError):
        ImageAttachment(mime_type=AllowedImageMimeType.WEBP, data_bytes=b"RIFF1234AVI ")

    # E16: valid PNG, JPEG, WEBP; 1-byte difference alters cache_key without storing base64.
    img_png_1 = ImageAttachment(mime_type=AllowedImageMimeType.PNG, data_bytes=VALID_PNG)
    img_png_2 = ImageAttachment(
        mime_type=AllowedImageMimeType.PNG, data_bytes=VALID_PNG[:-1] + b"\x01"
    )
    img_jpeg = ImageAttachment(mime_type=AllowedImageMimeType.JPEG, data_bytes=VALID_JPEG)
    img_webp = ImageAttachment(mime_type=AllowedImageMimeType.WEBP, data_bytes=VALID_WEBP)

    id1 = build_cache_identity(_make_request(image=img_png_1), model=DEFAULT_GEMINI_MODEL)
    id2 = build_cache_identity(_make_request(image=img_png_2), model=DEFAULT_GEMINI_MODEL)
    assert id1["image_sha256"] != id2["image_sha256"]
    assert id1["image_mime"] == "image/png"

    payload = build_generate_content_payload(_make_request(image=img_webp))
    contents = payload["contents"]
    assert isinstance(contents, list)
    parts = contents[0]["parts"]
    assert len(parts) == 2
    inline = parts[1]["inlineData"]
    assert inline["mimeType"] == "image/webp"
    encoded_webp = base64.b64encode(VALID_WEBP).decode("ascii")
    assert inline["data"] == encoded_webp

    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_envelope(_clear_report_dict()))

    env = _live_env(tmp_path)
    cfg = load_league_config(LeagueId.NBA)
    client = build_gemini_client(
        env_settings=env,
        transport=httpx.MockTransport(_handler),
        clock_fn=_ManualClock(datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc)),
        sleep_fn=lambda _: None,
    )
    client.audit_context(league_config=cfg, request=_make_request(image=img_png_1))
    client.audit_context(league_config=cfg, request=_make_request(image=img_png_2))
    client.audit_context(league_config=cfg, request=_make_request(image=img_jpeg))
    assert calls == 3

    encoded_png = base64.b64encode(VALID_PNG).decode("ascii")
    with connect_sqlite(env.sqlite_db_path) as conn:
        rows = conn.execute("SELECT params_canonical_json FROM http_response_cache").fetchall()
    assert len(rows) == 3
    for row in rows:
        assert encoded_png not in str(row["params_canonical_json"])


# ---------------------------------------------------------------------------
# E10-E14, E17, E19, E20, E21: Parser, schema, model name, factory, fixtures
# ---------------------------------------------------------------------------
def test_e10_to_e14_e17_e19_e20_e21_validation_and_fail_closed(tmp_path: Path) -> None:
    # E10: corrupt JSON and NaN/Inf
    for bad in ("{corrupt", "[]", "null", json.dumps(_envelope("{corrupt")), json.dumps(_envelope('{"a": NaN}')), json.dumps(_envelope("[]")), '{"candidates": NaN}'):
        with pytest.raises(GeminiValidationError):
            parse_generate_content_response(bad)

    # E11: finishReason != STOP, empty candidates, bad content/parts/text
    for bad_env in (
        {"candidates": []},
        {"candidates": ["not-obj"]},
        _envelope(_clear_report_dict(), finish_reason="SAFETY"),
        _envelope(_clear_report_dict(), finish_reason="MAX_TOKENS"),
        {"candidates": [{"finishReason": "STOP"}]},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": []}}]},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": ["bad"]}}]},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": 123}]}}]},
        {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "   "}]}}]},
    ):
        with pytest.raises(GeminiValidationError):
            parse_generate_content_response(json.dumps(bad_env))

    # E12: forbidden quantitative field injections rejected by extra="forbid"
    for bad_field, bad_val in (
        ("odds", 1.95),
        ("fair_odds", 1.92),
        ("probability", 0.54),
        ("ev_pct", 3.2),
        ("stake_pct", 1.0),
        ("line", -4.5),
        ("mu", 5.2),
        ("sigma", 11.4),
    ):
        injected = {**_clear_report_dict(), bad_field: bad_val}
        with pytest.raises(GeminiValidationError):
            parse_generate_content_response(json.dumps(_envelope(injected)))

    # E13: CLEAR contradictions
    for bad_clear in (
        {**_clear_report_dict(), "red_flags": ["Star ruled out"]},
        {**_clear_report_dict(), "load_management_risk": "high"},
    ):
        with pytest.raises(GeminiValidationError):
            parse_generate_content_response(json.dumps(_envelope(bad_clear)))

    # E14: invalid enum, 21 injuries, blank summary/red_flag/injury fields
    with pytest.raises(GeminiValidationError):
        parse_generate_content_response(
            json.dumps(_envelope({**_clear_report_dict(), "qualitative_flag": "maybe"}))
        )
    with pytest.raises(ValidationError):
        GeminiContextReport(
            key_injuries=tuple(
                InjuryEntry(
                    player_name=f"P{i}",
                    team_side=TeamSide.HOME,
                    status=InjuryStatus.OUT,
                    impact_note="Out",
                )
                for i in range(21)
            ),
            load_management_risk=LoadManagementRisk.HIGH,
            qualitative_flag=QualitativeFlag.BLOCK,
            summary="Too many entries",
        )
    with pytest.raises(ValidationError):
        GeminiContextReport(
            load_management_risk=LoadManagementRisk.LOW,
            qualitative_flag=QualitativeFlag.CLEAR,
            summary="   ",
        )
    with pytest.raises(ValidationError):
        GeminiContextReport(
            load_management_risk=LoadManagementRisk.MEDIUM,
            red_flags=("   ",),
            qualitative_flag=QualitativeFlag.CAUTION,
            summary="Blank flag",
        )
    with pytest.raises(ValidationError):
        InjuryEntry(player_name="  ", team_side=TeamSide.HOME, status=InjuryStatus.OUT, impact_note="note")
    with pytest.raises(ValidationError):
        InjuryEntry(player_name="Player", team_side=TeamSide.HOME, status=InjuryStatus.OUT, impact_note="  ")

    # E17: naive and non-UTC timestamps rejected on request
    for bad_dt in (
        datetime(2026, 11, 12, 0, 0),
        datetime(2026, 11, 11, 19, 0, tzinfo=timezone(timedelta(hours=-5))),
    ):
        with pytest.raises((ValidationError, InvalidAsOfUtcError)):
            _make_request(as_of_utc=bad_dt)
        with pytest.raises((ValidationError, InvalidAsOfUtcError)):
            _make_request(tipoff_utc=bad_dt)

    # Blank/duplicate request fields rejected
    with pytest.raises(ValidationError):
        _make_request(game_id="   ")
    with pytest.raises(ValidationError):
        _make_request(home_team="Boston Celtics", away_team="Boston Celtics")
    with pytest.raises(ValidationError):
        _make_request(home_team="   ")
    with pytest.raises(ValidationError):
        _make_request(news_text="   ")

    # E19: invalid model names rejected
    for bad_model in ("", "gemini-3.5-flash-lite?key=leak", "../evil", "bad model", "a" * 65, 123):
        with pytest.raises(AdapterValidationError):
            validate_model_name(bad_model)  # type: ignore[arg-type]

    # E20: MOCK_MODE=false without GEMINI_API_KEY -> SecretConfigurationError
    with pytest.raises(SecretConfigurationError):
        build_gemini_client(
            env_settings=EnvSettings(
                mock_mode=False,
                gemini_api_key=None,
                sqlite_db_path=tmp_path / "nokey.db",
            )
        )

    # E21: missing/corrupt fixtures in MOCK_MODE=true -> FixtureLoadError
    bad_dir = tmp_path / "fixtures"
    nba_dir = bad_dir / "nba"
    nba_dir.mkdir(parents=True)
    cfg = load_league_config(LeagueId.NBA)
    mock = MockGeminiClient(
        fixtures_dir=bad_dir,
        clock_fn=lambda: datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc),
    )
    with pytest.raises(FixtureLoadError):
        mock.audit_context(league_config=cfg, request=_make_request())

    (nba_dir / "reports.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(FixtureLoadError):
        mock.audit_context(league_config=cfg, request=_make_request())

    (nba_dir / "reports.json").write_text("{}", encoding="utf-8")
    with pytest.raises(FixtureLoadError):
        mock.audit_context(league_config=cfg, request=_make_request())

    (nba_dir / "reports.json").write_text(
        json.dumps({"nba-g1": _envelope("{bad-inner")}),
        encoding="utf-8",
    )
    with pytest.raises(FixtureLoadError):
        mock.audit_context(league_config=cfg, request=_make_request())

    # Unknown HTTP warning code maps conservatively to UPSTREAM_API_FAILURE.
    from backend.adapters import RawHttpResult

    raw_unknown = RawHttpResult(
        payload_json="{}",
        provider=ExternalProvider.GEMINI_API,
        from_cache=True,
        is_stale=True,
        hard_cap_blocked=False,
        fetched_at_utc=datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc),
        warning_items=(("unknown_code", "weird"),),
    )
    converted = _convert_http_warnings(raw_unknown, SecretRedactor())
    assert converted[0].code is GeminiWarningCode.UPSTREAM_API_FAILURE


# ---------------------------------------------------------------------------
# E22: Exhaustive resolve_signal_verdict matrix + GeminiAuditResult invariants
# ---------------------------------------------------------------------------
def test_e22_exhaustive_verdict_matrix_and_envelope_invariants() -> None:
    now = datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc)
    reports = {
        QualitativeFlag.CLEAR: GeminiContextReport.model_validate_json(json.dumps(_clear_report_dict())),
        QualitativeFlag.CAUTION: GeminiContextReport.model_validate_json(json.dumps(_caution_report_dict())),
        QualitativeFlag.BLOCK: GeminiContextReport.model_validate_json(json.dumps(_block_report_dict())),
    }

    # math_passed=False ALWAYS yields DESCARTAR regardless of audit_result.
    assert resolve_signal_verdict(math_passed=False, audit_result=None) is SignalVerdict.DESCARTAR
    assert resolve_signal_verdict(math_passed=True, audit_result=None) is SignalVerdict.REVISION_MANUAL

    for flag, report in reports.items():
        for is_stale in (False, True):
            for hard_cap in (False, True):
                res = GeminiAuditResult(
                    league_id=LeagueId.NBA,
                    game_id="nba-g1",
                    model_name=DEFAULT_GEMINI_MODEL,
                    report=report,
                    gemini_json=report.model_dump_json(),
                    audit_succeeded=True,
                    verdict=SignalVerdict.REVISION_MANUAL,
                    from_cache=is_stale,
                    is_stale=is_stale,
                    hard_cap_blocked=hard_cap,
                    fetched_at_utc=now,
                )
                assert (
                    resolve_signal_verdict(math_passed=False, audit_result=res)
                    is SignalVerdict.DESCARTAR
                )
                resolved = resolve_signal_verdict(math_passed=True, audit_result=res)
                if not is_stale and not hard_cap and flag is QualitativeFlag.CLEAR:
                    assert resolved is SignalVerdict.APROBAR
                elif not is_stale and not hard_cap and flag is QualitativeFlag.BLOCK:
                    assert resolved is SignalVerdict.DESCARTAR
                else:
                    assert resolved is SignalVerdict.REVISION_MANUAL

    # Failed audit always yields REVISION_MANUAL when math_passed=True.
    failed = GeminiAuditResult(
        league_id=LeagueId.NBA,
        game_id="nba-g1",
        model_name=DEFAULT_GEMINI_MODEL,
        report=None,
        gemini_json=None,
        audit_succeeded=False,
        verdict=SignalVerdict.REVISION_MANUAL,
        from_cache=False,
        is_stale=False,
        hard_cap_blocked=False,
        fetched_at_utc=now,
    )
    assert resolve_signal_verdict(math_passed=True, audit_result=failed) is SignalVerdict.REVISION_MANUAL

    # Defense-in-depth validator rejects forbidden APROBAR combinations.
    clear = reports[QualitativeFlag.CLEAR]
    caution = reports[QualitativeFlag.CAUTION]
    with pytest.raises(ValidationError):
        GeminiAuditResult(
            league_id=LeagueId.NBA,
            game_id="nba-g1",
            model_name=DEFAULT_GEMINI_MODEL,
            report=None,
            gemini_json=clear.model_dump_json(),
            audit_succeeded=True,
            verdict=SignalVerdict.REVISION_MANUAL,
            from_cache=False,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=now,
        )
    with pytest.raises(ValidationError):
        GeminiAuditResult(
            league_id=LeagueId.NBA,
            game_id="nba-g1",
            model_name=DEFAULT_GEMINI_MODEL,
            report=None,
            gemini_json=None,
            audit_succeeded=False,
            verdict=SignalVerdict.APROBAR,
            from_cache=False,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=now,
        )
    with pytest.raises(ValidationError):
        GeminiAuditResult(
            league_id=LeagueId.NBA,
            game_id="nba-g1",
            model_name=DEFAULT_GEMINI_MODEL,
            report=clear,
            gemini_json=clear.model_dump_json(),
            audit_succeeded=True,
            verdict=SignalVerdict.APROBAR,
            from_cache=True,
            is_stale=True,
            hard_cap_blocked=False,
            fetched_at_utc=now,
        )
    with pytest.raises(ValidationError):
        GeminiAuditResult(
            league_id=LeagueId.NBA,
            game_id="nba-g1",
            model_name=DEFAULT_GEMINI_MODEL,
            report=caution,
            gemini_json=caution.model_dump_json(),
            audit_succeeded=True,
            verdict=SignalVerdict.APROBAR,
            from_cache=False,
            is_stale=False,
            hard_cap_blocked=False,
            fetched_at_utc=now,
        )


# ---------------------------------------------------------------------------
# T08: Static AST + text hygiene scan over backend/gemini/**/*.py
# ---------------------------------------------------------------------------
def test_t08_static_hygiene_scan_backend_gemini() -> None:
    forbidden_tokens = (
        "TODO",
        "FIXME",
        "NotImplementedError",
        "except:",
        "dotenv",
        "os.environ",
        "httpx.Client",
        "httpx.AsyncClient",
        "httpx.post",
        "httpx.get",
        "httpx.request",
    )
    forbidden_imports = (
        "google.genai",
        "google.generativeai",
        "backend.odds",
        "backend.modeling",
        "backend.core_math.devig",
        "backend.core_math.distributions",
        "backend.core_math.ev_kelly",
        "scipy",
        "frontend",
    )

    py_files = sorted(GEMINI_PACKAGE_DIR.rglob("*.py"))
    assert len(py_files) == 7

    for py_file in py_files:
        text = py_file.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in text, f"Forbidden token {token!r} found in {py_file}"

        tree = ast.parse(text, filename=str(py_file))
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Pass), f"Forbidden pass statement in {py_file}"
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for bad in forbidden_imports:
                        assert not alias.name.startswith(bad), (
                            f"Forbidden import {alias.name!r} in {py_file}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                for bad in forbidden_imports:
                    assert not node.module.startswith(bad), (
                        f"Forbidden from-import {node.module!r} in {py_file}"
                    )
