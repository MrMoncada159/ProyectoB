"""Atomic JSON persistence and fail-closed loader for persisted league models."""

from datetime import datetime
import json
import os
from pathlib import Path

from pydantic import ValidationError

from backend.adapters.clock import format_utc_iso, validate_as_of_utc
from backend.leagues import LeagueConfig, LeagueId
from backend.pipeline.contracts import (
    PersistedModelArtifact,
    compute_canonical_payload_sha256,
)
from backend.pipeline.exceptions import (
    DataLeakageError,
    LeagueIsolationError,
    ModelConfigMismatchError,
    ModelUnavailableError,
)


def model_artifact_path(models_dir: Path, league_id: LeagueId) -> Path:
    """Return canonical persisted model JSON path for a league."""
    return models_dir / f"{league_id.value}.json"


def compute_artifact_sha256(artifact: PersistedModelArtifact) -> str:
    """Compute canonical SHA-256 hex digest over all signed artifact fields."""
    unsigned = artifact.model_dump(mode="json", exclude={"artifact_sha256"})
    return compute_canonical_payload_sha256(unsigned)


def persist_model_artifact(
    *,
    models_dir: Path,
    artifact: PersistedModelArtifact,
) -> Path:
    """Atomically write a validated PersistedModelArtifact using fsync + os.replace."""
    models_dir.mkdir(parents=True, exist_ok=True)
    target = model_artifact_path(models_dir, artifact.league_id)
    tmp_path = models_dir / f".{artifact.league_id.value}.json.tmp.{os.getpid()}"
    payload_text = (
        json.dumps(
            artifact.model_dump(mode="json"),
            indent=2,
            sort_keys=True,
            ensure_ascii=True,
        )
        + "\n"
    )
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(payload_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def load_persisted_model(
    *,
    models_dir: Path,
    league_config: LeagueConfig,
    as_of_utc: datetime,
) -> PersistedModelArtifact:
    """Load and fail-closed validate a persisted model artifact against config and as_of_utc."""
    validated_as_of = validate_as_of_utc(as_of_utc)
    target = model_artifact_path(models_dir, league_config.league_id)
    if not target.is_file():
        raise ModelUnavailableError(
            f"No persisted model artifact found for {league_config.league_id.value} "
            f"at {target}"
        )
    try:
        raw_text = target.read_text(encoding="utf-8")
        artifact = PersistedModelArtifact.model_validate_json(raw_text)
    except (OSError, UnicodeDecodeError, ValidationError, ValueError) as exc:
        raise ModelUnavailableError(
            f"Invalid persisted model artifact for {league_config.league_id.value}: {exc}"
        ) from exc

    if artifact.league_id is not league_config.league_id:
        mismatch = LeagueIsolationError(
            f"Artifact league_id {artifact.league_id.value!r} != "
            f"{league_config.league_id.value!r}"
        )
        raise ModelUnavailableError(str(mismatch)) from mismatch

    if (
        artifact.model.distribution is not league_config.distribution
        or artifact.model.df != league_config.df
    ):
        cfg_err = ModelConfigMismatchError(
            f"Artifact distribution/df ({artifact.model.distribution.value}, "
            f"{artifact.model.df}) does not match {league_config.league_id.value} config "
            f"({league_config.distribution.value}, {league_config.df})"
        )
        raise ModelUnavailableError(str(cfg_err)) from cfg_err

    if artifact.model.fit_as_of_utc > validated_as_of:
        raise DataLeakageError(
            f"Persisted model for {league_config.league_id.value} has "
            f"fit_as_of_utc={format_utc_iso(artifact.model.fit_as_of_utc)} > "
            f"as_of_utc={format_utc_iso(validated_as_of)}"
        )
    return artifact


__all__ = [
    "compute_artifact_sha256",
    "load_persisted_model",
    "model_artifact_path",
    "persist_model_artifact",
]
