"""Fail-closed YAML loader for isolated per-league configurations."""

from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

from pydantic import ValidationError
import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from yaml.tokens import AliasToken, AnchorToken

from backend.core_math import DistributionFamily
from backend.leagues.exceptions import (
    LeagueSchemaValidationError,
    UnknownLeagueError,
)
from backend.leagues.schemas import LeagueConfig, LeagueId, StatsProvider

DEFAULT_LEAGUES_DIR: Path = Path(__file__).resolve().parents[2] / "configs" / "leagues"

_REQUIRED_STAKE_LIMIT_KEYS: frozenset[str] = frozenset(
    {
        "kelly_fraction",
        "max_stake_fraction",
        "max_daily_exposure_fraction",
    }
)

_STR_ENUM_FIELDS: tuple[tuple[str, type[StrEnum]], ...] = (
    ("league_id", LeagueId),
    ("distribution", DistributionFamily),
    ("stats_provider", StatsProvider),
)

_YAML_STR_TAG = "tag:yaml.org,2002:str"
_YAML_MERGE_TAG = "tag:yaml.org,2002:merge"


def _resolve_league_id(league_id: LeagueId | str) -> LeagueId:
    """Validate and resolve a league identifier without allowing arbitrary paths."""
    if isinstance(league_id, LeagueId):
        return league_id
    try:
        return LeagueId(league_id)
    except ValueError as exc:
        raise UnknownLeagueError(f"Unsupported league_id: {league_id!r}") from exc


def _validate_yaml_nodes(node: Node, source_name: str) -> None:
    """Reject merge keys, non-string mapping keys, and duplicate keys recursively."""
    if isinstance(node, MappingNode):
        seen_keys: set[str] = set()
        for key_node, val_node in node.value:
            if not isinstance(key_node, ScalarNode):
                raise LeagueSchemaValidationError(
                    f"{source_name}: mapping keys must be string scalars"
                )
            if key_node.tag == _YAML_MERGE_TAG or key_node.value == "<<":
                raise LeagueSchemaValidationError(
                    f"{source_name}: YAML merge keys ('<<') are forbidden"
                )
            if key_node.tag != _YAML_STR_TAG:
                raise LeagueSchemaValidationError(
                    f"{source_name}: non-string YAML key {key_node.value!r} "
                    f"(tag={key_node.tag}) is forbidden"
                )
            if key_node.value in seen_keys:
                raise LeagueSchemaValidationError(
                    f"{source_name}: duplicate YAML key {key_node.value!r}"
                )
            seen_keys.add(key_node.value)
            _validate_yaml_nodes(val_node, source_name)
    elif isinstance(node, SequenceNode):
        for item_node in node.value:
            _validate_yaml_nodes(item_node, source_name)


def _parse_strict_yaml_mapping(raw_text: str, source_name: str) -> dict[str, object]:
    """Parse a single YAML mapping safely while rejecting anchors, aliases, and multi-docs."""
    try:
        for token in yaml.scan(raw_text, Loader=yaml.SafeLoader):
            if isinstance(token, (AnchorToken, AliasToken)):
                raise LeagueSchemaValidationError(
                    f"{source_name}: YAML anchors and aliases are forbidden"
                )
        documents = list(yaml.compose_all(raw_text, Loader=yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise LeagueSchemaValidationError(
            f"{source_name}: malformed YAML syntax: {exc}"
        ) from exc

    if len(documents) != 1:
        raise LeagueSchemaValidationError(
            f"{source_name}: expected exactly 1 YAML document, found {len(documents)}"
        )

    root = documents[0]
    if not isinstance(root, MappingNode):
        raise LeagueSchemaValidationError(
            f"{source_name}: YAML root must be a mapping"
        )

    _validate_yaml_nodes(root, source_name)

    try:
        loaded: object = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise LeagueSchemaValidationError(
            f"{source_name}: safe YAML loading failed: {exc}"
        ) from exc

    if not isinstance(loaded, dict):
        raise LeagueSchemaValidationError(
            f"{source_name}: loaded YAML root is not a dictionary"
        )

    return {str(key): value for key, value in loaded.items()}


def _prepare_payload(
    raw_payload: dict[str, object], source_name: str
) -> dict[str, object]:
    """Enforce explicit stake_limits keys and coerce valid StrEnum strings."""
    stake_limits = raw_payload.get("stake_limits")
    if not isinstance(stake_limits, dict):
        raise LeagueSchemaValidationError(
            f"{source_name}: 'stake_limits' must be an explicit mapping"
        )
    missing_stake_keys = _REQUIRED_STAKE_LIMIT_KEYS - set(stake_limits.keys())
    if missing_stake_keys:
        missing_sorted = ", ".join(sorted(missing_stake_keys))
        raise LeagueSchemaValidationError(
            f"{source_name}: missing required stake_limits keys: {missing_sorted}"
        )

    payload = dict(raw_payload)
    for field_name, enum_cls in _STR_ENUM_FIELDS:
        raw_value = payload.get(field_name)
        if isinstance(raw_value, str):
            try:
                payload[field_name] = enum_cls(raw_value)
            except ValueError:
                payload[field_name] = raw_value
    return payload


def load_league_config(
    league_id: LeagueId | str,
    configs_dir: Path | None = None,
) -> LeagueConfig:
    """Load and strictly validate a single league YAML file without caching."""
    resolved_id = _resolve_league_id(league_id)
    base_dir = DEFAULT_LEAGUES_DIR if configs_dir is None else configs_dir
    config_path = base_dir / f"{resolved_id.value}.yaml"

    if not config_path.is_file():
        raise UnknownLeagueError(
            f"League YAML file not found for {resolved_id.value!r}: {config_path}"
        )

    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LeagueSchemaValidationError(
            f"{config_path.name}: failed to read UTF-8 YAML file: {exc}"
        ) from exc

    raw_payload = _parse_strict_yaml_mapping(raw_text, config_path.name)
    payload = _prepare_payload(raw_payload, config_path.name)

    try:
        config = LeagueConfig.model_validate(payload)
    except ValidationError as exc:
        raise LeagueSchemaValidationError(
            f"{config_path.name}: league schema validation failed"
        ) from exc

    if config.league_id is not resolved_id:
        raise LeagueSchemaValidationError(
            f"{config_path.name}: league_id mismatch "
            f"(expected {resolved_id.value!r}, got {config.league_id.value!r})"
        )

    return config


def load_all_league_configs(
    configs_dir: Path | None = None,
) -> Mapping[LeagueId, LeagueConfig]:
    """Load all leagues independently, verify cross-league uniqueness, and return read-only view."""
    configs: dict[LeagueId, LeagueConfig] = {}
    seen_sport_keys: dict[str, LeagueId] = {}
    seen_stats_ids: dict[tuple[StatsProvider, int], LeagueId] = {}

    for lid in LeagueId:
        cfg = load_league_config(lid, configs_dir=configs_dir)

        if cfg.odds_api_sport_key in seen_sport_keys:
            other = seen_sport_keys[cfg.odds_api_sport_key]
            raise LeagueSchemaValidationError(
                f"Duplicate odds_api_sport_key {cfg.odds_api_sport_key!r} "
                f"shared by {other.value!r} and {lid.value!r}"
            )
        seen_sport_keys[cfg.odds_api_sport_key] = lid

        stats_key = (cfg.stats_provider, cfg.stats_league_id)
        if stats_key in seen_stats_ids:
            other = seen_stats_ids[stats_key]
            raise LeagueSchemaValidationError(
                f"Duplicate stats league identifier {stats_key!r} "
                f"shared by {other.value!r} and {lid.value!r}"
            )
        seen_stats_ids[stats_key] = lid

        configs[lid] = cfg

    return MappingProxyType(configs)
