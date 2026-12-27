"""Offline tests for Spec 12b schedule refresh, season inference, and cap/mock guards."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import socket
from typing import Any

import httpx
from pydantic import SecretStr
import pytest

from backend.adapters import (
    AdapterValidationError,
    EnvSettings,
    ExternalProvider,
    SQLiteCacheStore,
    StatsHistoryRepository,
)
from backend.adapters.stats_contracts import GameRecord, GameStatus
from backend.leagues import LeagueId, load_league_config
from backend.pipeline import (
    ESPN_SCOREBOARD_ENDPOINT,
    infer_nba_season,
    parse_schedule_date_param,
    refresh_league_schedule,
)

FIXED_NOW = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
SECRET_KEY = "SUPER_SECRET_ESPN_TEST_KEY_999"


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Network socket forbidden in Spec 12b tests: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _env(
    db_path: Path,
    *,
    mock_mode: bool = False,
    daily_nba_limit: int = 20,
) -> EnvSettings:
    return EnvSettings(
        mock_mode=mock_mode,
        sqlite_db_path=db_path,
        odds_api_key=SecretStr(SECRET_KEY),
        api_basketball_key=SecretStr("BB_SECRET_123"),
        gemini_api_key=SecretStr("GEM_SECRET_123"),
        daily_nba_api_limit=daily_nba_limit,
        daily_odds_api_limit=15,
        daily_api_basketball_limit=80,
        daily_gemini_api_limit=30,
    )


def _espn_scheduled_payload(event_id: str, tipoff_iso: str) -> str:
    return json.dumps(
        {
            "events": [
                {
                    "id": event_id,
                    "date": tipoff_iso,
                    "season": {"year": 2027, "type": 2},
                    "status": {"period": 0, "type": {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False}},
                    "competitions": [
                        {
                            "date": tipoff_iso,
                            "neutralSite": False,
                            "status": {
                                "period": 0,
                                "type": {
                                    "name": "STATUS_SCHEDULED",
                                    "state": "pre",
                                    "completed": False,
                                },
                            },
                            "competitors": [
                                {
                                    "homeAway": "home",
                                    "score": "0",
                                    "team": {
                                        "abbreviation": "BOS",
                                        "displayName": "Boston Celtics",
                                    },
                                },
                                {
                                    "homeAway": "away",
                                    "score": "0",
                                    "team": {
                                        "abbreviation": "LAL",
                                        "displayName": "Los Angeles Lakers",
                                    },
                                },
                            ],
                        }
                    ],
                }
            ]
        }
    )


def test_parse_schedule_date_param_strict() -> None:
    assert parse_schedule_date_param("2026-12-27") == date(2026, 12, 27)
    assert parse_schedule_date_param(" 2026-12-27 ") == date(2026, 12, 27)
    for bad in ("2026/12/27", "26-12-27", "not-a-date", "2026-02-30", ""):
        with pytest.raises(AdapterValidationError):
            parse_schedule_date_param(bad)


def test_infer_nba_season_db_model_and_calendar_fallback(tmp_path: Path) -> None:
    empty_db = tmp_path / "empty.db"
    models_dir = tmp_path / "models"
    assert infer_nba_season(
        db_path=empty_db,
        models_dir=models_dir,
        reference_date=date(2026, 12, 26),
    ) == "2026-2027"
    assert infer_nba_season(
        db_path=empty_db,
        models_dir=models_dir,
        reference_date=date(2027, 2, 10),
    ) == "2026-2027"
    assert infer_nba_season(
        db_path=empty_db,
        models_dir=models_dir,
        reference_date=date(2027, 9, 1),
    ) == "2027-2028"

    # Corrupt model JSON safely falls back to calendar
    models_dir.mkdir(parents=True, exist_ok=True)
    model_file = models_dir / "nba.json"
    model_file.write_text("{invalid json", encoding="utf-8")
    assert infer_nba_season(
        db_path=empty_db,
        models_dir=models_dir,
        reference_date=date(2026, 12, 26),
    ) == "2026-2027"

    # Valid model JSON wins when DB has no games
    model_file.write_text(json.dumps({"season": "2025-2026"}), encoding="utf-8")
    assert infer_nba_season(
        db_path=empty_db,
        models_dir=models_dir,
        reference_date=date(2026, 12, 26),
    ) == "2025-2026"

    # DB row wins over model JSON
    repo = StatsHistoryRepository(empty_db)
    repo.upsert_games(
        league_id=LeagueId.NBA,
        games=[
            GameRecord(
                league_id=LeagueId.NBA,
                game_id="g_s1",
                season="2028-2029",
                tipoff_utc=FIXED_NOW + timedelta(days=1),
                status=GameStatus.SCHEDULED,
                home_team_id="132",
                home_team_name="Boston Celtics",
                away_team_id="145",
                away_team_name="Los Angeles Lakers",
                is_neutral_site=False,
                home_score=None,
                away_score=None,
                overtime_periods=0,
                updated_at_utc=FIXED_NOW,
            )
        ],
    )
    assert infer_nba_season(
        db_path=empty_db,
        models_dir=models_dir,
        reference_date=date(2026, 12, 26),
    ) == "2028-2029"


def test_refresh_league_schedule_mock_unsupported_and_validation(tmp_path: Path) -> None:
    db_path = tmp_path / "sr.db"
    nba_cfg = load_league_config(LeagueId.NBA)
    el_cfg = load_league_config(LeagueId.EUROLEAGUE)
    ncaab_cfg = load_league_config(LeagueId.NCAAB)

    # Validation bounds
    for bad_days in (0, 8, -1):
        with pytest.raises(AdapterValidationError):
            refresh_league_schedule(
                env_settings=_env(db_path),
                league_config=nba_cfg,
                as_of_utc=FIXED_NOW,
                days=bad_days,
                clock_fn=lambda: FIXED_NOW,
            )
    with pytest.raises(AdapterValidationError):
        refresh_league_schedule(
            env_settings=_env(db_path),
            league_config=nba_cfg,
            as_of_utc=FIXED_NOW,
            start_date=(FIXED_NOW.date() - timedelta(days=2)).isoformat(),
            clock_fn=lambda: FIXED_NOW,
        )
    with pytest.raises(AdapterValidationError):
        refresh_league_schedule(
            env_settings=_env(db_path),
            league_config=nba_cfg,
            as_of_utc=FIXED_NOW,
            start_date=(FIXED_NOW.date() + timedelta(days=31)).isoformat(),
            clock_fn=lambda: FIXED_NOW,
        )

    # E05: MOCK_MODE=true -> mock_fixture, 0 outbound calls
    rep_mock = refresh_league_schedule(
        env_settings=_env(db_path, mock_mode=True),
        league_config=nba_cfg,
        as_of_utc=FIXED_NOW,
        days=5,
        clock_fn=lambda: FIXED_NOW,
    )
    assert rep_mock.source == "mock_fixture"
    assert rep_mock.http_calls_made == 0
    assert rep_mock.games_upserted == 0
    assert len(rep_mock.warnings) == 1

    # E09: EuroLeague in live mode -> unsupported_league, 0 API-Basketball calls
    rep_unsup = refresh_league_schedule(
        env_settings=_env(db_path, mock_mode=False),
        league_config=el_cfg,
        as_of_utc=FIXED_NOW,
        days=3,
        transport=httpx.MockTransport(lambda _r: pytest.fail("Should not hit network")),
        clock_fn=lambda: FIXED_NOW,
    )
    assert rep_unsup.source == "unsupported_league"
    assert rep_unsup.http_calls_made == 0
    assert "0 API-Basketball calls" in rep_unsup.warnings[0]

    # Spec 13: NCAAB now refreshes via ESPN (/mens-college-basketball, groups=50, limit=200)
    ncaab_seen: list[tuple[str, str | None, str | None]] = []

    def _ncaab_handler(request: httpx.Request) -> httpx.Response:
        ncaab_seen.append(
            (
                request.url.path,
                request.url.params.get("groups"),
                request.url.params.get("limit"),
            )
        )
        return httpx.Response(200, text=json.dumps({"season": {"type": 2, "year": 2027}, "events": []}))

    rep_ncaab = refresh_league_schedule(
        env_settings=_env(tmp_path / "ncaab_sr.db", mock_mode=False),
        league_config=ncaab_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        start_date="2026-12-27",
        transport=httpx.MockTransport(_ncaab_handler),
        clock_fn=lambda: FIXED_NOW,
    )
    assert rep_ncaab.source == "espn_live"
    assert rep_ncaab.http_calls_made == 2
    assert all(
        path.endswith("/mens-college-basketball/scoreboard") and g == "50" and lim == "200"
        for path, g, lim in ncaab_seen
    )


def test_refresh_league_schedule_live_cache_hard_cap_and_503(tmp_path: Path) -> None:
    db_path = tmp_path / "live.db"
    nba_cfg = load_league_config(LeagueId.NBA)
    calls: list[str] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params.get("dates", ""))
        d = request.url.params["dates"]
        tip_iso = f"{d[:4]}-{d[4:6]}-{d[6:8]}T23:30:00Z"
        return httpx.Response(200, text=_espn_scheduled_payload(f"evt_{d}", tip_iso))

    # E06 live: 2 days -> 2 HTTP calls, games upserted
    rep_live = refresh_league_schedule(
        env_settings=_env(db_path),
        league_config=nba_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        start_date="2026-12-27",
        transport=httpx.MockTransport(_ok_handler),
        clock_fn=lambda: FIXED_NOW,
    )
    assert rep_live.source == "espn_live"
    assert rep_live.http_calls_made == 2
    assert rep_live.games_upserted == 2
    assert rep_live.start_date == "2026-12-27"
    assert calls == ["20261227", "20261228"]

    # Immediate repeat uses warm SQLite cache -> espn_cache, 0 HTTP calls
    rep_cache = refresh_league_schedule(
        env_settings=_env(db_path),
        league_config=nba_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        start_date="2026-12-27",
        transport=httpx.MockTransport(_ok_handler),
        clock_fn=lambda: FIXED_NOW,
    )
    assert rep_cache.source == "espn_cache"
    assert rep_cache.http_calls_made == 0
    assert len(calls) == 2

    # E07: Hard cap reached -> degraded, hard_cap_blocked=True, 0 network calls
    cap_db = tmp_path / "cap.db"
    cap_store = SQLiteCacheStore(cap_db)
    uid = cap_store.reserve_api_call(
        provider=ExternalProvider.NBA_API,
        sanitized_endpoint=ESPN_SCOREBOARD_ENDPOINT,
        now_utc=FIXED_NOW,
        daily_limit=1,
    )
    assert uid is not None
    cap_store.finalize_api_call(usage_id=uid, http_status=200, outcome="OK")
    rep_cap = refresh_league_schedule(
        env_settings=_env(cap_db, daily_nba_limit=1),
        league_config=nba_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        transport=httpx.MockTransport(lambda _r: pytest.fail("Should not call network")),
        clock_fn=lambda: FIXED_NOW,
    )
    assert rep_cap.source == "degraded"
    assert rep_cap.hard_cap_blocked is True
    assert rep_cap.partial is True
    assert rep_cap.http_calls_made == 0

    # E08: Upstream 503 -> degraded, partial=True, secret redacted
    err_db = tmp_path / "err.db"
    rep_err = refresh_league_schedule(
        env_settings=_env(err_db),
        league_config=nba_cfg,
        as_of_utc=FIXED_NOW,
        days=2,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(503, text=f"upstream boom {SECRET_KEY}")
        ),
        clock_fn=lambda: FIXED_NOW,
    )
    assert rep_err.source == "degraded"
    assert rep_err.partial is True
    assert rep_err.hard_cap_blocked is False
    assert SECRET_KEY not in " ".join(rep_err.warnings)
