"""Mandatory verification suite for Spec 02 — League Schemas."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
import re
import socket
from types import MappingProxyType
from typing import Any

from pydantic import ValidationError
import pytest
import yaml

from backend.core_math import (
    STRICT,
    DistributionFamily,
    LineProbabilityInput,
    MarketType,
    RiskGuards,
    Selection,
    StakeInput,
    StakeLimits,
    line_probabilities,
    stake_decision,
)
from backend.leagues import (
    DEFAULT_LEAGUES_DIR,
    EXPECTED_REGULATION_MINUTES,
    LeagueConfig,
    LeagueId,
    LeagueSchemaValidationError,
    StatsProvider,
    UnknownLeagueError,
    load_all_league_configs,
    load_league_config,
)

loader_module = importlib.import_module("backend.leagues.loader")
schemas_module = importlib.import_module("backend.leagues.schemas")
exceptions_module = importlib.import_module("backend.leagues.exceptions")
leagues_pkg = importlib.import_module("backend.leagues")

REPO_ROOT = Path(__file__).resolve().parent.parent
LEAGUES_CODE_DIR = REPO_ROOT / "backend" / "leagues"


@pytest.fixture(autouse=True)
def _block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee zero network access across the entire league schemas suite."""

    def _forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Network socket usage is forbidden in league_schemas tests")

    monkeypatch.setattr(socket, "socket", _forbidden)


def _nba_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "league_id": "nba",
        "regulation_minutes": 48,
        "distribution": "student_t",
        "df": 8.0,
        "max_sigma_spread": 14.5,
        "max_sigma_total": 19.0,
        "min_ev_pct": 2.0,
        "max_drawdown_fraction": 0.15,
        "stake_limits": {
            "kelly_fraction": 0.25,
            "max_stake_fraction": 0.02,
            "max_daily_exposure_fraction": 0.06,
        },
        "alt_line_min_prob": 0.70,
        "alt_line_min_ev_pct": 2.5,
        "rolling_games_short": 5,
        "rolling_games_long": 15,
        "min_games_played": 8,
        "odds_api_sport_key": "basketball_nba",
        "stats_provider": "api_basketball",
        "stats_league_id": 12,
        "cache_ttl_seconds": 900,
    }
    payload.update(overrides)
    return payload


def _write_payload(path: Path, payload: dict[str, object]) -> None:
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


def _write_all_valid(base_dir: Path) -> None:
    _write_payload(base_dir / "nba.yaml", _nba_payload())
    _write_payload(
        base_dir / "euroleague.yaml",
        _nba_payload(
            league_id="euroleague",
            regulation_minutes=40,
            df=7.0,
            max_sigma_spread=12.5,
            max_sigma_total=16.5,
            min_ev_pct=2.5,
            alt_line_min_prob=0.72,
            alt_line_min_ev_pct=3.0,
            rolling_games_short=4,
            rolling_games_long=12,
            min_games_played=6,
            odds_api_sport_key="basketball_euroleague",
            stats_league_id=120,
            cache_ttl_seconds=1800,
        ),
    )
    _write_payload(
        base_dir / "ncaab.yaml",
        _nba_payload(
            league_id="ncaab",
            regulation_minutes=40,
            df=5.0,
            max_sigma_spread=13.5,
            max_sigma_total=18.0,
            min_ev_pct=3.0,
            max_drawdown_fraction=0.12,
            stake_limits={
                "kelly_fraction": 0.20,
                "max_stake_fraction": 0.015,
                "max_daily_exposure_fraction": 0.06,
            },
            alt_line_min_prob=None,
            alt_line_min_ev_pct=None,
            rolling_games_short=5,
            rolling_games_long=12,
            min_games_played=6,
            odds_api_sport_key="basketball_ncaab",
            stats_league_id=116,
            cache_ttl_seconds=1200,
        ),
    )


# ---------------------------------------------------------------------------
# Block A — Normative tests and invariants T01–T08 (Spec 02 §9)
# ---------------------------------------------------------------------------


def test_t01_load_real_nba_yaml() -> None:
    cfg = load_league_config(LeagueId.NBA)
    assert cfg.league_id is LeagueId.NBA
    assert cfg.regulation_minutes == 48
    assert cfg.distribution is DistributionFamily.STUDENT_T
    assert cfg.df == 8.0
    assert cfg.max_sigma_spread == 14.5
    assert cfg.max_sigma_total == 19.0
    assert cfg.max_sigma_for_market(MarketType.SPREAD) == 14.5
    assert cfg.max_sigma_for_market(MarketType.TOTAL) == 19.0
    assert cfg.min_ev_pct == 2.0
    assert cfg.max_drawdown_fraction == 0.15
    assert isinstance(cfg.stake_limits, StakeLimits)
    assert cfg.stake_limits.kelly_fraction == 0.25
    assert cfg.stake_limits.max_stake_fraction == 0.02
    assert cfg.stake_limits.max_daily_exposure_fraction == 0.06
    assert cfg.alt_line_min_prob == 0.70
    assert cfg.alt_line_min_ev_pct == 2.5
    assert cfg.rolling_games_short == 5
    assert cfg.rolling_games_long == 15
    assert cfg.min_games_played == 8
    assert cfg.odds_api_sport_key == "basketball_nba"
    assert cfg.stats_provider is StatsProvider.API_BASKETBALL
    assert cfg.stats_league_id == 12
    assert cfg.cache_ttl_seconds == 900


def test_t02_load_real_euroleague_yaml() -> None:
    cfg = load_league_config("euroleague")
    assert cfg.league_id is LeagueId.EUROLEAGUE
    assert cfg.regulation_minutes == 40
    assert cfg.distribution is DistributionFamily.STUDENT_T
    assert cfg.df == 7.0
    assert cfg.max_sigma_spread == 12.5
    assert cfg.max_sigma_total == 16.5
    assert cfg.min_ev_pct == 2.5
    assert cfg.max_drawdown_fraction == 0.15
    assert cfg.alt_line_min_prob == 0.72
    assert cfg.alt_line_min_ev_pct == 3.0
    assert cfg.rolling_games_short == 4
    assert cfg.rolling_games_long == 12
    assert cfg.min_games_played == 6
    assert cfg.odds_api_sport_key == "basketball_euroleague"
    assert cfg.stats_provider is StatsProvider.API_BASKETBALL
    assert cfg.stats_league_id == 120
    assert cfg.cache_ttl_seconds == 1800


def test_t03_load_real_ncaab_yaml() -> None:
    cfg = load_league_config("ncaab")
    assert cfg.league_id is LeagueId.NCAAB
    assert cfg.regulation_minutes == 40
    assert cfg.distribution is DistributionFamily.STUDENT_T
    assert cfg.df == 5.0
    assert cfg.max_sigma_spread == 13.5
    assert cfg.max_sigma_total == 18.0
    assert cfg.min_ev_pct == 3.0
    assert cfg.max_drawdown_fraction == 0.12
    assert cfg.stake_limits.kelly_fraction == 0.20
    assert cfg.stake_limits.max_stake_fraction == 0.015
    assert cfg.stake_limits.max_daily_exposure_fraction == 0.06
    assert cfg.alt_line_min_prob is None
    assert cfg.alt_line_min_ev_pct is None
    assert cfg.rolling_games_short == 5
    assert cfg.rolling_games_long == 12
    assert cfg.min_games_played == 6
    assert cfg.odds_api_sport_key == "basketball_ncaab"
    assert cfg.stats_provider is StatsProvider.API_BASKETBALL
    assert cfg.stats_league_id == 116
    assert cfg.cache_ttl_seconds == 1200


def test_t04_load_all_league_configs_real_readonly_and_disjoint() -> None:
    configs = load_all_league_configs()
    assert isinstance(configs, MappingProxyType)
    assert set(configs.keys()) == {
        LeagueId.NBA,
        LeagueId.EUROLEAGUE,
        LeagueId.NCAAB,
    }
    assert len({cfg.odds_api_sport_key for cfg in configs.values()}) == 3
    assert len({(cfg.stats_provider, cfg.stats_league_id) for cfg in configs.values()}) == 3
    assert isinstance(EXPECTED_REGULATION_MINUTES, MappingProxyType)

    with pytest.raises(TypeError):
        configs[LeagueId.NBA] = configs[LeagueId.EUROLEAGUE]  # type: ignore[index]


def test_t05_normal_distribution_and_nba_api_provider(tmp_path: Path) -> None:
    _write_payload(
        tmp_path / "nba.yaml",
        _nba_payload(
            distribution="normal",
            df=None,
            stats_provider="nba_api",
        ),
    )
    cfg = load_league_config(LeagueId.NBA, configs_dir=tmp_path)
    assert cfg.distribution is DistributionFamily.NORMAL
    assert cfg.df is None
    assert cfg.stats_provider is StatsProvider.NBA_API


def test_t06_integration_with_core_math_risk_guards_and_stake_decision() -> None:
    cfg = load_league_config(LeagueId.NBA)
    probs = line_probabilities(
        LineProbabilityInput(
            market=MarketType.SPREAD,
            selection=Selection.HOME,
            line=-4.5,
            mu=6.0,
            sigma=12.0,
            distribution=cfg.distribution,
            df=cfg.df,
        )
    )
    guards = RiskGuards(
        min_ev_pct=cfg.min_ev_pct,
        max_sigma_league=cfg.max_sigma_for_market(MarketType.SPREAD),
        critical_data_complete=True,
        current_drawdown_fraction=0.0,
        max_drawdown_fraction=cfg.max_drawdown_fraction,
        daily_exposure_used_fraction=0.0,
    )
    decision = stake_decision(
        StakeInput(
            probabilities=probs,
            decimal_odds=1.95,
            guards=guards,
            limits=cfg.stake_limits,
        )
    )
    assert decision.breakers == ()
    assert 0.0 < decision.stake_fraction <= cfg.stake_limits.max_stake_fraction


def test_t07_isolation_immutability_and_no_mutable_module_caches() -> None:
    cfg1 = load_league_config(LeagueId.NBA)
    cfg2 = load_league_config(LeagueId.NBA)
    assert cfg1 == cfg2
    assert cfg1 is not cfg2

    with pytest.raises(ValidationError):
        setattr(cfg1, "min_ev_pct", 5.0)
    with pytest.raises(ValidationError):
        setattr(cfg1.stake_limits, "kelly_fraction", 0.1)

    for module in (leagues_pkg, loader_module, schemas_module, exceptions_module):
        for name, value in vars(module).items():
            if name.startswith("__") or value is STRICT:
                continue
            assert not isinstance(value, (dict, list, set)), (
                f"{module.__name__}.{name} must not be a mutable container"
            )

    yaml_files = sorted(DEFAULT_LEAGUES_DIR.glob("*.yaml"))
    assert [p.name for p in yaml_files] == [
        "euroleague.yaml",
        "nba.yaml",
        "ncaab.yaml",
    ]
    for path in yaml_files:
        text = path.read_text(encoding="utf-8")
        assert "&" not in text and "*" not in text and "<<" not in text
        own_id = path.stem
        other_ids = {lid.value for lid in LeagueId if lid.value != own_id}
        for other in other_ids:
            assert re.search(rf"\b{other}\b", text) is None, (
                f"{path.name} references another league: {other!r}"
            )


def test_t08_static_hygiene() -> None:
    forbidden_modules = {
        "requests",
        "httpx",
        "aiohttp",
        "urllib",
        "socket",
        "sqlite3",
        "sqlalchemy",
        "os",
        "dotenv",
        "datetime",
    }
    forbidden_tokens = (
        "yaml.load(",
        "UnsafeLoader",
        "FullLoader",
        "TODO",
        "FIXME",
        "NotImplementedError",
        "except:",
    )

    py_files = sorted(LEAGUES_CODE_DIR.rglob("*.py"))
    assert py_files, "Expected Python modules in backend/leagues/"

    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden_modules, f"{py_file}: forbidden import {root}"
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                root = node.module.split(".")[0]
                assert root not in forbidden_modules, f"{py_file}: forbidden import {root}"

        for token in forbidden_tokens:
            assert token not in source, f"{py_file}: forbidden token {token!r}"

        for lineno, line in enumerate(source.splitlines(), start=1):
            assert re.fullmatch(r"\s*pass\s*", line) is None, (
                f"{py_file}:{lineno}: standalone pass statement is forbidden"
            )


# ---------------------------------------------------------------------------
# Block B — Mandatory edge cases E01–E26 (Spec 02 §8)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mut_limits", "label"),
    [
        ({"kelly_fraction": 0.30, "max_stake_fraction": 0.02, "max_daily_exposure_fraction": 0.06}, "E01"),
        ({"kelly_fraction": 0.25, "max_stake_fraction": 0.025, "max_daily_exposure_fraction": 0.06}, "E02"),
        ({"kelly_fraction": 0.25, "max_stake_fraction": 0.02, "max_daily_exposure_fraction": 0.08}, "E03"),
        ({"kelly_fraction": 0.25, "max_stake_fraction": 0.02, "max_daily_exposure_fraction": 0.015}, "E04"),
        ({"kelly_fraction": 0.25, "max_stake_fraction": 0.02, "max_daily_exposure_fraction": 0.06, "max_weekly": 0.10}, "E08"),
    ],
)
def test_edge_cases_e01_to_e04_e08_stake_limits(
    tmp_path: Path, mut_limits: dict[str, object], label: str
) -> None:
    _write_payload(tmp_path / "nba.yaml", _nba_payload(stake_limits=mut_limits))
    with pytest.raises(LeagueSchemaValidationError) as exc_info:
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)
    assert isinstance(exc_info.value.__cause__, ValidationError), label


def test_edge_cases_e05_e06_regulation_minutes(tmp_path: Path) -> None:
    # E05: NBA with 40 min
    _write_payload(tmp_path / "nba.yaml", _nba_payload(regulation_minutes=40))
    with pytest.raises(LeagueSchemaValidationError):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)

    # E06: Euroleague / NCAAB with 48 min
    for league in (LeagueId.EUROLEAGUE, LeagueId.NCAAB):
        _write_payload(
            tmp_path / f"{league.value}.yaml",
            _nba_payload(
                league_id=league.value,
                regulation_minutes=48,
                odds_api_sport_key=f"basketball_{league.value}",
            ),
        )
        with pytest.raises(LeagueSchemaValidationError):
            load_league_config(league, configs_dir=tmp_path)


def test_edge_cases_e07_e09_e10_extra_and_missing_keys(tmp_path: Path) -> None:
    # E07: unknown root key
    _write_payload(tmp_path / "nba.yaml", _nba_payload(extra_field=123))
    with pytest.raises(LeagueSchemaValidationError) as exc_info:
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)
    assert isinstance(exc_info.value.__cause__, ValidationError)

    # E09: missing required root keys
    for key in ("min_ev_pct", "cache_ttl_seconds"):
        payload = _nba_payload()
        del payload[key]
        _write_payload(tmp_path / "nba.yaml", payload)
        with pytest.raises(LeagueSchemaValidationError):
            load_league_config(LeagueId.NBA, configs_dir=tmp_path)

    # E10: missing subkeys inside stake_limits
    _write_payload(
        tmp_path / "nba.yaml",
        _nba_payload(stake_limits={"kelly_fraction": 0.25}),
    )
    with pytest.raises(LeagueSchemaValidationError):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)


def test_edge_cases_e11_e12_e13_unknown_missing_and_mismatch(tmp_path: Path) -> None:
    # E11: unknown league or path traversal
    for bad_id in ("acb", "../nba", ""):
        with pytest.raises(UnknownLeagueError):
            load_league_config(bad_id, configs_dir=tmp_path)

    # E12: missing YAML file
    with pytest.raises(UnknownLeagueError):
        load_league_config(LeagueId.NCAAB, configs_dir=tmp_path)

    # E13: file name vs league_id mismatch
    _write_payload(
        tmp_path / "nba.yaml",
        _nba_payload(league_id="euroleague", regulation_minutes=40),
    )
    with pytest.raises(LeagueSchemaValidationError):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)


@pytest.mark.parametrize(
    "overrides",
    [
        {"regulation_minutes": "48"},
        {"regulation_minutes": 48.0},
        {"min_ev_pct": True},
        {"stats_league_id": "12"},
    ],
)
def test_edge_case_e14_strict_type_rejection(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    _write_payload(tmp_path / "nba.yaml", _nba_payload(**overrides))
    with pytest.raises(LeagueSchemaValidationError) as exc_info:
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)
    assert isinstance(exc_info.value.__cause__, ValidationError)


def test_edge_case_e15_nan_and_inf_yaml(tmp_path: Path) -> None:
    base = yaml.safe_dump(_nba_payload(), sort_keys=False)
    for field, bad_val in (("min_ev_pct", ".nan"), ("max_sigma_spread", ".inf")):
        mutated = re.sub(rf"{field}: .*", f"{field}: {bad_val}", base)
        (tmp_path / "nba.yaml").write_text(mutated, encoding="utf-8")
        with pytest.raises(LeagueSchemaValidationError):
            load_league_config(LeagueId.NBA, configs_dir=tmp_path)


@pytest.mark.parametrize(
    "overrides",
    [
        # E16: distribution vs df
        {"distribution": "student_t", "df": None},
        {"distribution": "student_t", "df": 2.0},
        {"distribution": "normal", "df": 6.0},
        # E17: half-configured alt line filter
        {"alt_line_min_prob": 0.70, "alt_line_min_ev_pct": None},
        {"alt_line_min_prob": None, "alt_line_min_ev_pct": 2.5},
        # E18: alt line out of range
        {"alt_line_min_prob": 0.50, "alt_line_min_ev_pct": 2.5},
        {"alt_line_min_prob": 1.0, "alt_line_min_ev_pct": 2.5},
        {"alt_line_min_prob": 0.70, "alt_line_min_ev_pct": 0.0},
        # E19: incoherent rolling windows
        {"rolling_games_short": 15, "rolling_games_long": 10},
        {"rolling_games_short": 5, "rolling_games_long": 15, "min_games_played": 3},
        {"rolling_games_short": 5, "rolling_games_long": 15, "min_games_played": 20},
        # E20: invalid odds_api_sport_key
        {"odds_api_sport_key": "soccer_epl"},
        {"odds_api_sport_key": "NBA"},
        {"odds_api_sport_key": ""},
        # E21: invalid stats_provider / stats_league_id
        {"stats_provider": "espn"},
        {"stats_league_id": 0},
        {"stats_league_id": -5},
        # E22: invalid cache_ttl_seconds / max_drawdown_fraction
        {"cache_ttl_seconds": 30},
        {"cache_ttl_seconds": 100000},
        {"max_drawdown_fraction": 0.0},
        {"max_drawdown_fraction": 0.60},
    ],
)
def test_edge_cases_e16_to_e22_domain_validation(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    _write_payload(tmp_path / "nba.yaml", _nba_payload(**overrides))
    with pytest.raises(LeagueSchemaValidationError) as exc_info:
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)
    assert isinstance(exc_info.value.__cause__, ValidationError)


@pytest.mark.parametrize(
    "raw_yaml",
    [
        # E23: empty, list, scalar, broken syntax
        "",
        "- 1\n- 2\n",
        '"nba"\n',
        "foo: [1,\n",
        # E24: multi-document YAML
        "league_id: nba\n---\nleague_id: nba\n",
        # E25: anchors, aliases, merge keys, non-string key
        "base: &base 0.25\nval: *base\n",
        "base:\n  a: 1\nchild:\n  <<: *base\n",
        "true: 1\n",
    ],
)
def test_edge_cases_e23_to_e25_yaml_structure_and_security(
    tmp_path: Path, raw_yaml: str
) -> None:
    (tmp_path / "nba.yaml").write_text(raw_yaml, encoding="utf-8")
    with pytest.raises(LeagueSchemaValidationError):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)


def test_edge_case_e26_cross_league_id_collisions(tmp_path: Path) -> None:
    # Duplicate odds_api_sport_key
    _write_all_valid(tmp_path)
    _write_payload(
        tmp_path / "euroleague.yaml",
        _nba_payload(
            league_id="euroleague",
            regulation_minutes=40,
            odds_api_sport_key="basketball_nba",
            stats_league_id=120,
        ),
    )
    with pytest.raises(LeagueSchemaValidationError, match="odds_api_sport_key"):
        load_all_league_configs(configs_dir=tmp_path)

    # Duplicate (stats_provider, stats_league_id)
    _write_all_valid(tmp_path)
    _write_payload(
        tmp_path / "ncaab.yaml",
        _nba_payload(
            league_id="ncaab",
            regulation_minutes=40,
            odds_api_sport_key="basketball_ncaab",
            stats_league_id=12,
        ),
    )
    with pytest.raises(LeagueSchemaValidationError, match="stats league identifier"):
        load_all_league_configs(configs_dir=tmp_path)


# ---------------------------------------------------------------------------
# Block C — Defensive branches (>= 90% line and branch coverage)
# ---------------------------------------------------------------------------


def test_defensive_loader_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Merge key without anchor/alias
    (tmp_path / "nba.yaml").write_text('"<<": 1\n', encoding="utf-8")
    with pytest.raises(LeagueSchemaValidationError, match="merge"):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)

    # Duplicate YAML key
    (tmp_path / "nba.yaml").write_text("min_ev_pct: 2.0\nmin_ev_pct: 3.0\n", encoding="utf-8")
    with pytest.raises(LeagueSchemaValidationError, match="duplicate"):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)

    # Non-scalar complex mapping key
    (tmp_path / "nba.yaml").write_text("? [a, b]\n: 1\n", encoding="utf-8")
    with pytest.raises(LeagueSchemaValidationError, match="string scalars"):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)

    # Nested sequence node in YAML (valid traversal path before Pydantic extra/missing check)
    _write_payload(tmp_path / "nba.yaml", _nba_payload(extra_list=[1, 2]))
    with pytest.raises(LeagueSchemaValidationError):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)

    # stake_limits not a dict
    _write_payload(tmp_path / "nba.yaml", _nba_payload(stake_limits="invalid"))
    with pytest.raises(LeagueSchemaValidationError, match="stake_limits"):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)

    # Invalid UTF-8 file
    (tmp_path / "nba.yaml").write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(LeagueSchemaValidationError, match="UTF-8"):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)

    # Valid YAML where safe_load unexpectedly raises YAMLError or returns non-dict
    _write_payload(tmp_path / "nba.yaml", _nba_payload())
    monkeypatch.setattr(loader_module.yaml, "safe_load", lambda text: ["not-a-dict"])
    with pytest.raises(LeagueSchemaValidationError, match="not a dictionary"):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)

    def _raise_yaml_error(text: str) -> Any:
        raise yaml.YAMLError("simulated safe_load failure")

    monkeypatch.setattr(loader_module.yaml, "safe_load", _raise_yaml_error)
    with pytest.raises(LeagueSchemaValidationError, match="safe YAML loading failed"):
        load_league_config(LeagueId.NBA, configs_dir=tmp_path)


def test_direct_league_config_python_construction() -> None:
    cfg = LeagueConfig(
        league_id=LeagueId.NBA,
        regulation_minutes=48,
        distribution=DistributionFamily.NORMAL,
        df=None,
        max_sigma_spread=14.5,
        max_sigma_total=19.0,
        min_ev_pct=2.0,
        max_drawdown_fraction=0.15,
        stake_limits=StakeLimits(),
        rolling_games_short=5,
        rolling_games_long=15,
        min_games_played=8,
        odds_api_sport_key="basketball_nba",
        stats_provider=StatsProvider.NBA_API,
        stats_league_id=12,
        cache_ttl_seconds=900,
    )
    assert cfg.stats_provider is StatsProvider.NBA_API
    assert cfg.alt_line_min_prob is None
    assert cfg.alt_line_min_ev_pct is None
