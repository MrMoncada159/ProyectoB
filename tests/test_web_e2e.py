"""Offline E2E smoke, security, idempotency, and static hygiene tests for Spec 07."""

from __future__ import annotations

import ast
from datetime import timedelta
import json
from pathlib import Path
import re
import socket
import subprocess
import threading
from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest

from backend.adapters import EnvSettings, SecretConfigurationError, format_utc_iso
from backend.leagues import LeagueId
from backend.services import ModelUnavailableError
from backend.web import CSP_HEADER, MOCK_CLOCK_UTC, build_runtime_container, create_web_app

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = REPO_ROOT / "backend" / "web"
FRONTEND_DIR = REPO_ROOT / "frontend"

SECRET_ODDS = "E2E_SECRET_ODDS_888"
SECRET_GEMINI = "E2E_SECRET_GEMINI_888"
SECRET_BASKET = "E2E_SECRET_BASKET_888"
VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

JS_FILES = (
    "guards.mjs",
    "formatters.mjs",
    "api_client.mjs",
    "calibration_svg.mjs",
    "state.mjs",
    "explainers.mjs",
    "renderers.mjs",
    "app.mjs",
)


@pytest.fixture(autouse=True)
def block_outbound_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Block outbound TCP and DNS while preserving Windows TestClient local socketpair."""
    orig_connect = socket.socket.connect
    orig_socketpair = socket.socketpair
    state = threading.local()

    def _wrapped_socketpair(*args: Any, **kwargs: Any) -> tuple[socket.socket, socket.socket]:
        state.in_socketpair = True
        try:
            return orig_socketpair(*args, **kwargs)
        finally:
            state.in_socketpair = False

    def _guarded_connect(self: socket.socket, address: Any) -> Any:
        if (
            getattr(state, "in_socketpair", False)
            and isinstance(address, tuple)
            and len(address) >= 1
            and address[0] in ("127.0.0.1", "::1")
        ):
            return orig_connect(self, address)
        raise RuntimeError(f"Outbound network forbidden in web E2E tests: {address!r}")

    def _forbidden(*args: object, **kwargs: object) -> Any:
        raise RuntimeError(f"Outbound network forbidden in web E2E tests: {args!r}")

    monkeypatch.setattr(socket, "socketpair", _wrapped_socketpair)
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)


def _make_mock_env(db_path: Path) -> EnvSettings:
    return EnvSettings(
        mock_mode=True,
        odds_api_key=SecretStr(SECRET_ODDS),
        gemini_api_key=SecretStr(SECRET_GEMINI),
        api_basketball_key=SecretStr(SECRET_BASKET),
        sqlite_db_path=db_path,
    )


def _render_via_node(payload: dict[str, Any]) -> str:
    script = """
import {
  renderGlobalStatusBanner,
  renderGlossaryAccordion,
  renderSimpleSignalCards,
} from './frontend/js/explainers.mjs';
import {
  renderAnalysisPanel,
  renderImmutableSnapshot,
  renderLeagueBoardAndGate,
  renderMetricsAndCalibration,
  renderSystemStatusBar,
} from './frontend/js/renderers.mjs';
let raw = '';
for await (const chunk of process.stdin) { raw += chunk; }
const data = JSON.parse(raw);
const out = [
  renderGlobalStatusBanner(data.systemStatus, data.leagueStatus),
  renderSimpleSignalCards(data.analysis, {
    gamesById: data.gamesById || {},
    bankroll: 1000,
    currency: '$',
    readinessStatus: data.leagueStatus?.go_live_gate?.readiness_status || 'EN_PRUEBAS',
    injuriesByTeamId: data.injuries?.teams || {},
    injuriesMeta: data.injuries || null,
  }),
  renderGlossaryAccordion(),
  renderSystemStatusBar(data.systemStatus),
  renderLeagueBoardAndGate(data.leagueStatus),
  renderAnalysisPanel(data.analysis, { gamesById: data.gamesById || {} }),
  renderImmutableSnapshot(data.snapshot),
  renderMetricsAndCalibration(data.metrics),
].join('\\n');
process.stdout.write(out);
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps(payload),
        text=True,
        encoding="utf-8",
        capture_output=True,
        cwd=str(REPO_ROOT),
        check=True,
        timeout=15,
    )
    return proc.stdout


def test_t06_full_offline_smoke_e2e_mock_mode(tmp_path: Path) -> None:
    db_path = tmp_path / "web_e2e.db"
    container = build_runtime_container(_make_mock_env(db_path))
    app = create_web_app(container)
    client = TestClient(app, raise_server_exceptions=False)
    as_of_iso = format_utc_iso(MOCK_CLOCK_UTC)

    # Static shell, headers, MIME types, and zero secrets
    r_index = client.get("/")
    assert r_index.status_code == 200
    assert "text/html" in r_index.headers["content-type"]
    assert r_index.headers["content-security-policy"] == CSP_HEADER
    assert r_index.headers["x-content-type-options"] == "nosniff"
    assert r_index.headers["referrer-policy"] == "no-referrer"
    assert r_index.headers["x-frame-options"] == "DENY"
    assert r_index.headers["cache-control"] == "no-store"
    for secret in (SECRET_ODDS, SECRET_GEMINI, SECRET_BASKET):
        assert secret not in r_index.text

    r_css = client.get("/assets/styles.css")
    assert r_css.status_code == 200
    assert "text/css" in r_css.headers["content-type"]

    for name in JS_FILES:
        r_js = client.get(f"/assets/js/{name}")
        assert r_js.status_code == 200
        assert "javascript" in r_js.headers["content-type"]
        for secret in (SECRET_ODDS, SECRET_GEMINI, SECRET_BASKET):
            assert secret not in r_js.text

    # 1. GET /system/status
    r_sys = client.get("/api/v1/system/status")
    assert r_sys.status_code == 200
    sys_json = r_sys.json()
    assert sys_json["mock_mode"] is True
    assert len(sys_json["providers"]) == 4
    for secret in (SECRET_ODDS, SECRET_GEMINI, SECRET_BASKET):
        assert secret not in r_sys.text

    # 2. GET /leagues
    r_leagues = client.get("/api/v1/leagues")
    assert r_leagues.status_code == 200
    leagues_json = r_leagues.json()
    assert len(leagues_json) == 3
    assert all(entry["readiness_status"] == "EN_PRUEBAS" for entry in leagues_json)

    # 3. GET /leagues/nba/status
    r_status = client.get(f"/api/v1/leagues/nba/status?as_of_utc={as_of_iso}")
    assert r_status.status_code == 200
    status_json = r_status.json()
    assert status_json["go_live_gate"]["readiness_status"] == "EN_PRUEBAS"

    # 3b. GET /leagues/nba/games (without and with explicit as_of_utc)
    r_games_default = client.get("/api/v1/leagues/nba/games")
    assert r_games_default.status_code == 200
    games_payload = r_games_default.json()
    assert games_payload["league_id"] == "nba"
    assert len(games_payload["games"]) == 3
    game_keys = [(g["tipoff_utc"], g["game_id"]) for g in games_payload["games"]]
    assert game_keys == sorted(game_keys)
    assert all(g["home_team_name"] and g["away_team_name"] for g in games_payload["games"])
    for secret in (SECRET_ODDS, SECRET_GEMINI, SECRET_BASKET):
        assert secret not in r_games_default.text
    games_by_id = {g["game_id"]: g for g in games_payload["games"]}

    r_games_explicit = client.get(f"/api/v1/leagues/nba/games?as_of_utc={as_of_iso}")
    assert r_games_explicit.status_code == 200
    assert r_games_explicit.json()["games"] == games_payload["games"]

    # 3c. GET /leagues/{id}/injuries (mock offline NBA, unsupported EuroLeague, 404/422)
    r_inj = client.get("/api/v1/leagues/nba/injuries")
    assert r_inj.status_code == 200
    inj_json = r_inj.json()
    assert inj_json["source"] == "mock_fixture"
    assert inj_json["degraded"] is False
    assert "NBA-T03" in inj_json["teams"] and "NBA-T05" in inj_json["teams"]
    for secret in (SECRET_ODDS, SECRET_GEMINI, SECRET_BASKET):
        assert secret not in r_inj.text
    r_inj_explicit = client.get(f"/api/v1/leagues/nba/injuries?as_of_utc={as_of_iso}")
    assert r_inj_explicit.status_code == 200
    r_inj_euro = client.get("/api/v1/leagues/euroleague/injuries")
    assert r_inj_euro.status_code == 200
    assert r_inj_euro.json()["source"] == "unsupported_league"
    assert r_inj_euro.json()["teams"] == {}
    assert client.get("/api/v1/leagues/unknown/injuries").status_code == 404
    assert client.get("/api/v1/leagues/nba/injuries?as_of_utc=2027-07-17T16:00:00").status_code == 422

    # 4. POST /leagues/nba/analyze/slate (including alternate lines, guarded by Spec 14)
    r_slate = client.post(
        "/api/v1/leagues/nba/analyze/slate",
        json={"as_of_utc": as_of_iso, "include_alternates": True},
    )
    assert r_slate.status_code == 200
    slate_json = r_slate.json()
    assert slate_json["games_analyzed"] == 3
    assert slate_json["total_signals"] >= 6
    seen_slate_keys: set[tuple[str, str, bool, str]] = set()
    stake_by_game: dict[str, float] = {}
    for gr in slate_json["game_results"]:
        for sig in gr["signals"]:
            dedup_key = (sig["game_id"], sig["market"], sig["is_alternate"], sig["selection"])
            assert dedup_key not in seen_slate_keys
            seen_slate_keys.add(dedup_key)
            if sig["model_prob"] is not None:
                parsed_raw = json.loads(sig["raw_odds_json"])
                assert "sanity_guard" in parsed_raw
            if sig["verdict"] == "APROBAR":
                stake_by_game[sig["game_id"]] = stake_by_game.get(sig["game_id"], 0.0) + sig["stake_pct"]
    assert all(total <= 2.0 + 1e-9 for total in stake_by_game.values())

    # 5. POST /leagues/euroleague/analyze/game (cached model & league isolation)
    r_euro = client.post(
        "/api/v1/leagues/euroleague/analyze/game",
        json={
            "game_id": "euroleague-web-1",
            "as_of_utc": as_of_iso,
            "news_text": "Plantilla completa.",
        },
    )
    assert r_euro.status_code == 200
    assert r_euro.json()["league_id"] == "euroleague"

    # Second call exercises cached model branch cleanly
    r_euro_2 = client.post(
        "/api/v1/leagues/euroleague/analyze/game",
        json={
            "game_id": "euroleague-web-2",
            "as_of_utc": as_of_iso,
            "news_text": "Duda titular.",
        },
    )
    assert r_euro_2.status_code == 200

    # 6. POST /leagues/nba/gemini/manual-audit (valid PNG + 409 non-override guard)
    r_manual = client.post(
        "/api/v1/leagues/nba/gemini/manual-audit",
        data={
            "game_id": "nba-web-1",
            "home_team": "Team NBA-T01",
            "away_team": "Team NBA-T02",
            "tipoff_utc": "2027-07-17T19:00:00.000000Z",
            "as_of_utc": as_of_iso,
            "news_text": "Revision manual.",
            "math_passed": "false",
            "manual_override": "true",
        },
        files={"image": ("lineup.png", VALID_PNG, "image/png")},
    )
    assert r_manual.status_code == 200
    assert r_manual.json()["audit"]["verdict"] == "DESCARTAR"

    r_409 = client.post(
        "/api/v1/leagues/nba/gemini/manual-audit",
        data={
            "game_id": "nba-web-1",
            "home_team": "Team NBA-T01",
            "away_team": "Team NBA-T02",
            "tipoff_utc": "2027-07-17T19:00:00.000000Z",
            "as_of_utc": as_of_iso,
            "news_text": "Bloqueado.",
            "math_passed": "false",
            "manual_override": "false",
        },
    )
    assert r_409.status_code == 409

    # 7. GET /leagues/nba/signals
    r_sigs = client.get(f"/api/v1/leagues/nba/signals?as_of_utc={as_of_iso}")
    assert r_sigs.status_code == 200
    sigs = r_sigs.json()["signals"]
    assert len(sigs) >= 6
    sig_id = sigs[0]["signal_id"]

    # 8. GET /leagues/nba/signals/{signal_id}
    r_sig = client.get(f"/api/v1/leagues/nba/signals/{sig_id}")
    assert r_sig.status_code == 200
    snap_json = r_sig.json()

    # 9. POST /leagues/nba/signals/{signal_id}/settle (tie -> 422, valid -> 200)
    settle_iso = format_utc_iso(MOCK_CLOCK_UTC + timedelta(hours=6))
    r_tie = client.post(
        f"/api/v1/leagues/nba/signals/{sig_id}/settle",
        json={"home_score": 100, "away_score": 100, "settled_at_utc": settle_iso},
    )
    assert r_tie.status_code == 422

    r_settle = client.post(
        f"/api/v1/leagues/nba/signals/{sig_id}/settle",
        json={"home_score": 112, "away_score": 104, "settled_at_utc": settle_iso},
    )
    assert r_settle.status_code == 200
    settled_json = r_settle.json()
    assert settled_json["settlement_outcome"] is not None

    # 10. GET /leagues/nba/metrics (10 bins)
    metrics_cutoff = format_utc_iso(MOCK_CLOCK_UTC + timedelta(hours=7))
    r_metrics = client.get(f"/api/v1/leagues/nba/metrics?as_of_utc={metrics_cutoff}")
    assert r_metrics.status_code == 200
    metrics_json = r_metrics.json()
    assert len(metrics_json["calibration_bins"]) == 10

    # 11. POST /leagues/nba/calibration-review (still EN_PRUEBAS without 200 signals)
    r_rev = client.post(
        "/api/v1/leagues/nba/calibration-review",
        json={
            "calibration_reviewed": True,
            "reviewer_note": "Smoke E2E review",
            "reviewed_at_utc": as_of_iso,
        },
    )
    assert r_rev.status_code == 200
    r_after = client.get(f"/api/v1/leagues/nba/status?as_of_utc={metrics_cutoff}")
    assert r_after.json()["go_live_gate"]["readiness_status"] == "EN_PRUEBAS"

    # Real backend JSON piped into pure ESM renderers in Node
    rendered = _render_via_node(
        {
            "systemStatus": sys_json,
            "leagueStatus": status_json,
            "analysis": slate_json,
            "snapshot": snap_json,
            "metrics": metrics_json,
            "gamesById": games_by_id,
            "injuries": inj_json,
        }
    )
    assert "MOCK_MODE ACTIVO" in rendered
    assert "EN_PRUEBAS" in rendered
    assert "Snapshot inmutable" in rendered
    assert "Mas informacion / ¿Por que?" in rendered
    assert "Reporte oficial de lesiones (ESPN)" in rendered
    assert ("Bajas ESPN:" in rendered) or ("Sin bajas relevantes (ESPN)" in rendered)
    assert "EV% (Valor Esperado)" in rendered
    assert games_payload["games"][0]["home_team_name"] in rendered
    assert "<details" in rendered
    assert "<svg " in rendered
    assert "<input" not in rendered
    assert "<textarea" not in rendered
    for secret in (SECRET_ODDS, SECRET_GEMINI, SECRET_BASKET):
        assert secret not in rendered


def test_t07_path_traversal_idempotency_and_live_fail_closed(tmp_path: Path) -> None:
    db_path = tmp_path / "idempotent.db"
    c1 = build_runtime_container(_make_mock_env(db_path))
    m1 = c1.model_provider(LeagueId.NBA, MOCK_CLOCK_UTC)
    count_1 = len(c1.stats_repo.list_completed_games(league_id=LeagueId.NBA, as_of_utc=MOCK_CLOCK_UTC))

    # Second startup on the exact same SQLite DB must be idempotent
    c2 = build_runtime_container(_make_mock_env(db_path))
    m2 = c2.model_provider(LeagueId.NBA, MOCK_CLOCK_UTC)
    count_2 = len(c2.stats_repo.list_completed_games(league_id=LeagueId.NBA, as_of_utc=MOCK_CLOCK_UTC))
    assert count_1 == count_2 and count_1 > 0
    assert m1.model_version == m2.model_version

    # Path traversal blocked by StaticFiles
    client = TestClient(create_web_app(c2), raise_server_exceptions=False)
    for bad_path in ("/assets/../.env", "/assets/..%2f.env", "/assets/%2e%2e/pyproject.toml"):
        resp = client.get(bad_path)
        assert resp.status_code == 404

    # T07: GET /leagues/{id}/games validation errors and live empty DB (zero outbound network)
    assert client.get("/api/v1/leagues/unknown/games").status_code == 404
    assert client.get("/api/v1/leagues/nba/games?as_of_utc=2027-07-17T16:00:00").status_code == 422
    assert client.get("/api/v1/leagues/nba/games?as_of_utc=not-a-date").status_code == 422
    # Spec 12b T01: date/days filtering, mutual exclusion, invalid dates, and bounds
    assert client.get("/api/v1/leagues/nba/games?date=2027-07-17&days=3").status_code == 422
    assert client.get("/api/v1/leagues/nba/games?date=2026-02-30").status_code == 422
    assert client.get("/api/v1/leagues/nba/games?days=0").status_code == 422
    assert client.get("/api/v1/leagues/nba/games?days=8").status_code == 422
    r_date = client.get("/api/v1/leagues/nba/games?date=2027-07-17")
    assert r_date.status_code == 200
    assert r_date.json()["date_filter"] == "2027-07-17"
    r_days = client.get("/api/v1/leagues/nba/games?days=3")
    assert r_days.status_code == 200
    assert r_days.json()["days_filter"] == 3
    # Spec 12b T02: POST /games/refresh in MOCK_MODE=true returns mock_fixture (0 network)
    r_ref_mock = client.post("/api/v1/leagues/nba/games/refresh", json={"days": 5})
    assert r_ref_mock.status_code == 200
    assert r_ref_mock.json()["source"] == "mock_fixture"
    assert r_ref_mock.json()["http_calls_made"] == 0
    assert client.post("/api/v1/leagues/unknown/games/refresh").status_code == 404

    # Spec 15 T06: GET /high-prob/budget & POST /analyze/high-prob in MOCK_MODE=true
    r_hp_budget = client.get(
        f"/api/v1/leagues/nba/high-prob/budget?as_of_utc={format_utc_iso(MOCK_CLOCK_UTC)}&game_id=nba-web-1&regions=eu"
    )
    assert r_hp_budget.status_code == 200
    hp_budget = r_hp_budget.json()
    assert hp_budget["alternate_regions"] == "eu"
    assert hp_budget["min_blended_prob"] == 0.67
    assert hp_budget["estimated_credits_per_uncached_event"] == 2
    assert hp_budget["target_cached"] is True
    assert client.get("/api/v1/leagues/unknown/high-prob/budget").status_code == 404
    assert client.get("/api/v1/leagues/nba/high-prob/budget?regions=mars").status_code == 422

    r_hp_game = client.post(
        "/api/v1/leagues/nba/analyze/high-prob",
        json={
            "as_of_utc": format_utc_iso(MOCK_CLOCK_UTC),
            "game_id": "nba-web-1",
            "max_events": 1,
            "regions": "eu",
        },
    )
    assert r_hp_game.status_code == 200
    hp_game = r_hp_game.json()
    assert hp_game["mode"] == "high_prob_alternates"
    assert hp_game["games_analyzed"] == 1
    assert hp_game["quota_summary"]["events_served_from_cache"] == 1
    assert hp_game["quota_summary"]["events_fetched_live"] == 0
    assert hp_game["quota_summary"]["discarded_high_vig"] >= 1
    for gr in hp_game["game_results"]:
        for sig in gr["signals"]:
            assert sig["model_prob"] >= 0.67
            assert sig["ev_pct"] >= 2.0
            parsed = json.loads(sig["raw_odds_json"])
            assert "high_prob_filter" in parsed and "sanity_guard" in parsed

    r_hp_slate = client.post(
        "/api/v1/leagues/nba/analyze/high-prob",
        json={
            "as_of_utc": format_utc_iso(MOCK_CLOCK_UTC),
            "max_events": 2,
            "regions": "eu",
        },
    )
    assert r_hp_slate.status_code == 200
    assert r_hp_slate.json()["games_analyzed"] == 2
    assert (
        client.post(
            "/api/v1/leagues/nba/analyze/high-prob",
            json={"as_of_utc": format_utc_iso(MOCK_CLOCK_UTC), "max_events": 4},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/leagues/nba/analyze/high-prob",
            json={"as_of_utc": format_utc_iso(MOCK_CLOCK_UTC), "game_id": "missing-id"},
        ).status_code
        == 404
    )

    # Spec 12 T07: GET /leagues/{id}/line-movements validation errors and zero outbound network
    assert client.get("/api/v1/leagues/unknown/line-movements").status_code == 404
    assert client.get("/api/v1/leagues/nba/line-movements?as_of_utc=2027-07-17T16:00:00").status_code == 422
    assert client.get("/api/v1/leagues/nba/line-movements?as_of_utc=not-a-date").status_code == 422
    for suffix in ("", "%20"):
        assert client.get(f"/api/v1/leagues/nba/games?as_of_utc={suffix}").status_code == 200
        assert client.get(f"/api/v1/leagues/nba/injuries?as_of_utc={suffix}").status_code == 200
        assert client.get(f"/api/v1/leagues/nba/line-movements?as_of_utc={suffix}").status_code == 200
    r_lm_mock = client.get(
        f"/api/v1/leagues/nba/line-movements?as_of_utc={format_utc_iso(MOCK_CLOCK_UTC)}"
    )
    assert r_lm_mock.status_code == 200
    assert r_lm_mock.json()["league_id"] == "nba"
    assert isinstance(r_lm_mock.json()["movements"], list)

    # MOCK_MODE=false without API keys fails closed
    with pytest.raises(SecretConfigurationError):
        build_runtime_container(
            EnvSettings(mock_mode=False, sqlite_db_path=tmp_path / "live_nokeys.db")
        )

    # MOCK_MODE=false with keys has zero mock fallback -> 503 model_unavailable
    live_container = build_runtime_container(
        EnvSettings(
            mock_mode=False,
            odds_api_key=SecretStr(SECRET_ODDS),
            gemini_api_key=SecretStr(SECRET_GEMINI),
            api_basketball_key=SecretStr(SECRET_BASKET),
            sqlite_db_path=tmp_path / "live_keys.db",
        )
    )
    assert live_container.games_provider(LeagueId.NBA, MOCK_CLOCK_UTC) == ()
    with pytest.raises(ModelUnavailableError):
        live_container.model_provider(LeagueId.NBA, MOCK_CLOCK_UTC)

    live_client = TestClient(create_web_app(live_container), raise_server_exceptions=False)
    r_index_live = live_client.get("/")
    assert r_index_live.status_code == 200
    assert r_index_live.headers.get("cache-control") == "no-store"
    r_live = live_client.get("/api/v1/system/status")
    assert r_live.status_code == 200
    assert r_live.json()["mock_mode"] is False
    for secret in (SECRET_ODDS, SECRET_GEMINI, SECRET_BASKET):
        assert secret not in r_live.text

    r_live_games = live_client.get("/api/v1/leagues/nba/games")
    assert r_live_games.status_code == 200
    assert r_live_games.json()["games"] == []

    r_live_inj = live_client.get("/api/v1/leagues/nba/injuries")
    assert r_live_inj.status_code == 200
    assert r_live_inj.json()["degraded"] is True
    assert r_live_inj.json()["source"] == "unavailable"
    assert r_live_inj.json()["teams"] == {}

    r_live_lm = live_client.get("/api/v1/leagues/nba/line-movements")
    assert r_live_lm.status_code == 200
    assert r_live_lm.json()["movements"] == []
    assert r_live_lm.json()["warnings"] == []

    r_live_hp_budget = live_client.get("/api/v1/leagues/nba/high-prob/budget")
    assert r_live_hp_budget.status_code == 200
    assert r_live_hp_budget.json()["mock_mode"] is False
    assert r_live_hp_budget.json()["alternate_regions"] == "eu"
    r_live_hp = live_client.post(
        "/api/v1/leagues/nba/analyze/high-prob",
        json={"as_of_utc": format_utc_iso(MOCK_CLOCK_UTC)},
    )
    assert r_live_hp.status_code in (500, 502, 503)

    # Spec 12b T04 + Spec 13: euroleague remains unsupported_league; ncaab attempts ESPN and degrades safely offline
    r_ref_el = live_client.post("/api/v1/leagues/euroleague/games/refresh", json={"days": 5})
    assert r_ref_el.status_code == 200
    assert r_ref_el.json()["source"] == "unsupported_league"
    assert r_ref_el.json()["http_calls_made"] == 0

    r_ref_ncaab = live_client.post("/api/v1/leagues/ncaab/games/refresh", json={"days": 2})
    assert r_ref_ncaab.status_code == 200
    assert r_ref_ncaab.json()["source"] == "degraded"
    assert r_ref_ncaab.json()["partial"] is True
    assert r_ref_ncaab.json()["http_calls_made"] == 0

    r_slate_live = live_client.post(
        "/api/v1/leagues/nba/analyze/slate",
        json={"as_of_utc": format_utc_iso(MOCK_CLOCK_UTC)},
    )
    # Without keys valid upstream, live odds client hits blocked network -> clean 502 (never mock!)
    assert r_slate_live.status_code in (500, 502, 503)


def test_t08_static_hygiene_backend_web_and_frontend() -> None:
    py_forbidden = (
        "TODO",
        "FIXME",
        "NotImplementedError",
        "except:",
        "dotenv",
        "os.environ",
    )
    py_files = sorted(WEB_DIR.rglob("*.py"))
    assert len(py_files) == 3
    for path in py_files:
        source = path.read_text(encoding="utf-8")
        for token in py_forbidden:
            assert token not in source, f"Forbidden token {token!r} in {path}"
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Pass), f"Forbidden pass statement in {path}"

    fe_forbidden = (
        "GEMINI_API_KEY",
        "ODDS_API_KEY",
        "API_BASKETBALL_KEY",
        ".env",
        "http://",
        "https://",
        "eval(",
        "new Function",
        "style=",
        "TODO",
        "FIXME",
        "@import",
    )
    verb_re = re.compile(r"\b(PUT|PATCH|DELETE)\b")
    inline_script_re = re.compile(r"<script(?![^>]*\bsrc=)", re.IGNORECASE)
    fe_files = sorted(p for p in FRONTEND_DIR.rglob("*") if p.is_file())
    assert len(fe_files) == 10
    for path in fe_files:
        text = path.read_text(encoding="utf-8")
        for token in fe_forbidden:
            assert token not in text, f"Forbidden token {token!r} in {path}"
        assert verb_re.search(text) is None, f"Forbidden HTTP verb in {path}"
        if path.suffix == ".html":
            assert inline_script_re.search(text) is None, f"Inline script in {path}"

    # Spec 16 T06 / INV-S16-11 & INV-S16-12: zero Date.now() in explainers.mjs and early-tipoff style present
    explainers_text = (FRONTEND_DIR / "js" / "explainers.mjs").read_text(encoding="utf-8")
    assert "Date.now" not in explainers_text
    assert "computeHoursToTipoff" in explainers_text
    assert "early-tipoff-pill" in explainers_text
    styles_text = (FRONTEND_DIR / "styles.css").read_text(encoding="utf-8")
    assert ".early-tipoff-pill" in styles_text
