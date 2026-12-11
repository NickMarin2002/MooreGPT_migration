"""Reproducible, per-component-type sampling from an optional migration config file."""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mooregpt_converter.config import ConfigError
from mooregpt_converter.models import ComponentKind, SourceComponent

_MANIFEST_VERSION = re.compile(r"\d+\.\d+\Z")


@dataclass(frozen=True)
class SamplingConfig:
    """Selection settings compatible with source's ``migration.json``."""

    seed: int
    limits: dict[ComponentKind, int]
    include_inactive: bool
    manifest_version: str | None = None


def read_json_object(path: Path, max_bytes: int, what: str) -> dict[str, Any]:
    """Read a JSON config file that must contain an object."""
    if not path.is_file():
        raise ConfigError(f"{what} file does not exist: {path}")
    if path.stat().st_size > max_bytes:
        raise ConfigError(f"{what} {path.name} exceeds {max_bytes} bytes")
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Cannot read {what.lower()} {path.name}: {exc}") from exc
    if not isinstance(document, dict):
        raise ConfigError(f"{what} must be a JSON object")
    return document


def load_sampling_config(path: Path | None, max_bytes: int) -> SamplingConfig | None:
    """Load a flat (legacy) selection config file, or return None when sampling is not configured."""
    if path is None:
        return None
    return parse_sampling_config(read_json_object(path, max_bytes, "Selection config"))


def parse_sampling_config(document: dict[str, Any], allow_manifest_version: bool = True) -> SamplingConfig:
    """Validate a ``{seed, limits, include_inactive}`` object (the ``selection`` section of a run config)."""
    allowed = {"seed", "limits", "include_inactive"} | ({"manifest_version"} if allow_manifest_version else set())
    unknown_keys = set(document) - allowed
    if unknown_keys:
        raise ConfigError(f"Unknown selection config key(s): {', '.join(sorted(unknown_keys))}")

    seed = document.get("seed")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ConfigError("Selection config 'seed' must be an integer")
    include_inactive = document.get("include_inactive")
    if not isinstance(include_inactive, bool):
        raise ConfigError("Selection config 'include_inactive' must be a boolean")
    raw_limits = document.get("limits")
    if not isinstance(raw_limits, dict):
        raise ConfigError("Selection config 'limits' must be an object")

    limits: dict[ComponentKind, int] = {}
    for raw_kind, limit in raw_limits.items():
        try:
            kind = ComponentKind(raw_kind)
        except (ValueError, TypeError) as exc:
            supported = ", ".join(kind.value for kind in ComponentKind)
            raise ConfigError(
                f"Unknown component type {raw_kind!r} in selection config; supported: {supported}"
            ) from exc
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
            raise ConfigError(f"Selection config limit for {kind.value!r} must be a non-negative integer")
        limits[kind] = limit

    manifest_version = document.get("manifest_version")
    if manifest_version is not None and (
        not isinstance(manifest_version, str) or not _MANIFEST_VERSION.fullmatch(manifest_version)
    ):
        raise ConfigError("Selection config 'manifest_version' must have the form '<major>.<minor>'")

    return SamplingConfig(seed, limits, include_inactive, manifest_version)


def select_components(
    components: list[SourceComponent], config: SamplingConfig | None
) -> tuple[list[SourceComponent], list[tuple[SourceComponent, str]]]:
    """Select a reproducible subset independently per kind and report every excluded component."""
    if config is None:
        return list(components), []

    groups: dict[ComponentKind, list[SourceComponent]] = {kind: [] for kind in ComponentKind}
    excluded: list[tuple[SourceComponent, str]] = []
    for component in components:
        if not config.include_inactive and component.active is False:
            excluded.append((component, "inactive component excluded by selection config"))
            continue
        groups[component.kind].append(component)

    selected: list[SourceComponent] = []
    for kind in ComponentKind:
        pool = sorted(groups[kind], key=lambda item: (item.key, item.source_record.location))
        limit = config.limits.get(kind, 0)
        count = min(limit, len(pool))
        # This seeded RNG is for reproducible sampling, not security-sensitive randomness.
        rng = random.Random(f"{config.seed}:{kind.value}")  # noqa: S311
        chosen = set(rng.sample(range(len(pool)), count))
        selected.extend(component for index, component in enumerate(pool) if index in chosen)
        excluded.extend(
            (component, f"component limit for {kind.value} is {limit}")
            for index, component in enumerate(pool)
            if index not in chosen
        )

    selected.sort(key=lambda item: (item.kind.value, item.key, item.source_record.location))
    excluded.sort(key=lambda item: (item[0].kind.value, item[0].key, item[0].source_record.location))
    return selected, excluded


def sampling_config_document(config: SamplingConfig | None) -> dict[str, object] | None:
    """Return a serializable summary of the applied sampling settings."""
    if config is None:
        return None
    result: dict[str, object] = {
        "seed": config.seed,
        "limits": {kind.value: limit for kind, limit in sorted(config.limits.items(), key=lambda item: item[0].value)},
        "include_inactive": config.include_inactive,
    }
    if config.manifest_version is not None:
        result["manifest_version"] = config.manifest_version
    return result
