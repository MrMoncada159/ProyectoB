"""Immutable environment settings loader without mutating global os.environ."""

from collections.abc import Mapping
from enum import StrEnum
import os
from pathlib import Path

from pydantic import BaseModel, Field, SecretStr, ValidationError

from backend.adapters.exceptions import AdapterValidationError
from backend.core_math import STRICT

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE: Path = REPO_ROOT / ".env"
DEFAULT_DB_PATH: Path = REPO_ROOT / "data" / "engine.db"


class ExternalProvider(StrEnum):
    """Supported external providers governed by caching and daily hard caps."""

    API_BASKETBALL = "api_basketball"
    NBA_API = "nba_api"
    ODDS_API = "odds_api"
    GEMINI_API = "gemini_api"


class EnvSettings(BaseModel):
    """Immutable validated environment configuration for external adapters."""

    model_config = STRICT

    mock_mode: bool = True
    api_basketball_key: SecretStr | None = None
    odds_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    daily_api_basketball_limit: int = Field(default=80, gt=0, le=100_000)
    daily_nba_api_limit: int = Field(default=80, gt=0, le=100_000)
    daily_odds_api_limit: int = Field(default=50, gt=0, le=100_000)
    daily_gemini_api_limit: int = Field(default=30, gt=0, le=100_000)
    sqlite_db_path: Path = DEFAULT_DB_PATH

    def daily_limit_for(self, provider: ExternalProvider) -> int:
        """Return configured daily UTC call limit for the given provider."""
        if provider is ExternalProvider.API_BASKETBALL:
            return self.daily_api_basketball_limit
        if provider is ExternalProvider.NBA_API:
            return self.daily_nba_api_limit
        if provider is ExternalProvider.ODDS_API:
            return self.daily_odds_api_limit
        return self.daily_gemini_api_limit

    def secret_for(self, provider: ExternalProvider) -> SecretStr | None:
        """Return configured API secret for providers that require authentication."""
        if provider is ExternalProvider.API_BASKETBALL:
            return self.api_basketball_key
        if provider is ExternalProvider.ODDS_API:
            return self.odds_api_key
        if provider is ExternalProvider.GEMINI_API:
            return self.gemini_api_key
        return None

    def all_secret_values(self) -> tuple[str, ...]:
        """Return non-empty literal secret values strictly for redaction registration."""
        values: list[str] = []
        for secret in (
            self.api_basketball_key,
            self.odds_api_key,
            self.gemini_api_key,
        ):
            if secret is not None:
                raw = secret.get_secret_value().strip()
                if raw:
                    values.append(raw)
        return tuple(values)


def _parse_env_file(env_file: Path) -> dict[str, str]:
    if not env_file.is_file():
        return {}
    entries: dict[str, str] = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        clean_key = key.strip()
        clean_val = value.strip()
        if len(clean_val) >= 2 and clean_val[0] == clean_val[-1] and clean_val[0] in ("'", '"'):
            clean_val = clean_val[1:-1]
        if clean_key:
            entries[clean_key] = clean_val
    return entries


def _parse_bool(raw: str, name: str) -> bool:
    lowered = raw.strip().lower()
    if lowered in ("true", "1"):
        return True
    if lowered in ("false", "0"):
        return False
    raise AdapterValidationError(
        f"Invalid boolean value for {name}: {raw!r} (expected true/false/1/0)"
    )


def _parse_positive_int(raw: str, name: str) -> int:
    stripped = raw.strip()
    try:
        value = int(stripped)
    except ValueError as exc:
        raise AdapterValidationError(
            f"Invalid integer value for {name}: {raw!r}"
        ) from exc
    if value <= 0:
        raise AdapterValidationError(f"{name} must be > 0, got {value}")
    return value


def _to_secret(raw: str | None) -> SecretStr | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    return SecretStr(cleaned)


def load_env_settings(
    *,
    env_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> EnvSettings:
    """Load EnvSettings from .env file and read-only environ mapping without mutating globals."""
    source_file = DEFAULT_ENV_FILE if env_file is None else env_file
    merged: dict[str, str] = _parse_env_file(source_file)
    active_env: Mapping[str, str] = os.environ if environ is None else environ
    for key, val in active_env.items():
        merged[key] = val

    mock_mode = (
        _parse_bool(merged["MOCK_MODE"], "MOCK_MODE")
        if "MOCK_MODE" in merged and merged["MOCK_MODE"].strip() != ""
        else True
    )

    def _limit(name: str, default: int) -> int:
        raw = merged.get(name)
        if raw is None or raw.strip() == "":
            return default
        return _parse_positive_int(raw, name)

    db_raw = merged.get("SQLITE_DB_PATH")
    db_path = Path(db_raw.strip()) if db_raw and db_raw.strip() else DEFAULT_DB_PATH

    try:
        return EnvSettings(
            mock_mode=mock_mode,
            api_basketball_key=_to_secret(merged.get("API_BASKETBALL_KEY")),
            odds_api_key=_to_secret(merged.get("ODDS_API_KEY")),
            gemini_api_key=_to_secret(merged.get("GEMINI_API_KEY")),
            daily_api_basketball_limit=_limit("DAILY_API_BASKETBALL_LIMIT", 80),
            daily_nba_api_limit=_limit("DAILY_NBA_API_LIMIT", 80),
            daily_odds_api_limit=_limit("DAILY_ODDS_API_LIMIT", 50),
            daily_gemini_api_limit=_limit("DAILY_GEMINI_API_LIMIT", 30),
            sqlite_db_path=db_path,
        )
    except ValidationError as exc:
        raise AdapterValidationError(f"Invalid environment settings: {exc}") from exc
