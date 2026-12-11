"""Run configuration file (``config/migration.json``).

Sectioned format (all sections optional)::

    {
      "run":        {"name", "input", "output_root", "output_type", "folder_name"},
      "selection":  {"seed", "limits", "include_inactive"},
      "m365":       {"manifest_version"},
      "validation": {"enabled", "fail_on_error", "steps": [{"name", "applies_to", "command",
                                                              "timeout_seconds", "output_types"}]}
    }

The older flat format (``{"seed", "limits", "include_inactive", "manifest_version"}`` at the top
level) is still accepted and treated as the ``selection`` section. Relative paths are resolved
against the directory the command is run from.
"""

from __future__ import annotations

import os
import shlex
import string
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mooregpt_converter.config import ConfigError
from mooregpt_converter.migration.selection.sampling import SamplingConfig, parse_sampling_config, read_json_object

SECTIONS = frozenset({"run", "selection", "m365", "validation"})
LEGACY_KEYS = frozenset({"seed", "limits", "include_inactive", "manifest_version"})
RUN_KEYS = frozenset({"name", "input", "output_root", "output_type", "folder_name"})
VALIDATION_KEYS = frozenset({"enabled", "fail_on_error", "steps"})
STEP_KEYS = frozenset({"name", "applies_to", "command", "timeout_seconds", "output_types"})
APPLIES_TO = ("package", "agent", "run")
COMMAND_PLACEHOLDERS = frozenset({"artifact", "artifact_name", "run_dir", "output_type"})
FOLDER_PLACEHOLDERS = frozenset({"timestamp", "date", "time", "name", "output_type"})
DEFAULT_FOLDER_NAME = "{timestamp}_{name}"
DEFAULT_OUTPUT_ROOT = Path("output")
DEFAULT_STEP_TIMEOUT = 600


@dataclass(frozen=True)
class ValidationStep:
    """One external command run against every artifact of a kind (or once per run)."""

    name: str
    command: tuple[str, ...]
    applies_to: str = "package"
    timeout_seconds: int = DEFAULT_STEP_TIMEOUT
    output_types: tuple[str, ...] = ()  # empty: every output type

    def applies(self, output_type: str) -> bool:
        return not self.output_types or output_type in self.output_types


@dataclass(frozen=True)
class RunConfig:
    """Everything a config file can set; CLI flags override these values."""

    source: Path | None = None
    name: str | None = None
    input: Path | None = None
    output_root: Path | None = None
    output_type: str | None = None
    folder_name: str = DEFAULT_FOLDER_NAME
    sampling: SamplingConfig | None = None
    manifest_version: str | None = None
    validation_enabled: bool = True
    fail_on_validation_error: bool = True
    steps: tuple[ValidationStep, ...] = ()
    document: dict[str, Any] = field(default_factory=dict)


def _object(value: Any, where: str, allowed: frozenset[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"Config '{where}' must be an object")
    unknown = set(value) - allowed
    if unknown:
        raise ConfigError(f"Unknown key(s) in config '{where}': {', '.join(sorted(unknown))}")
    return value


def _string(value: Any, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"Config '{where}' must be a non-empty string")
    return value.strip()


def _bool(value: Any, where: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ConfigError(f"Config '{where}' must be true or false")
    return value


def _check_placeholders(template: str, allowed: frozenset[str], where: str) -> None:
    try:
        fields = {name for _, name, _, _ in string.Formatter().parse(template) if name is not None}
    except ValueError as exc:
        raise ConfigError(f"Config '{where}' is not a valid template: {exc}") from exc
    unknown = fields - allowed
    if unknown:
        raise ConfigError(
            f"Unknown placeholder(s) in '{where}': {', '.join(sorted(unknown))}; "
            f"available: {', '.join(sorted(allowed))}"
        )


def _step(raw: Any, index: int, output_types: tuple[str, ...]) -> ValidationStep:
    where = f"validation.steps[{index}]"
    data = _object(raw, where, STEP_KEYS)
    name = _string(data.get("name"), f"{where}.name") or f"step-{index + 1}"
    command_raw = data.get("command")
    if isinstance(command_raw, str):
        command = tuple(shlex.split(command_raw, posix=os.name != "nt"))
    elif isinstance(command_raw, list) and all(isinstance(part, str) for part in command_raw):
        command = tuple(command_raw)
    else:
        raise ConfigError(f"Config '{where}.command' must be a list of strings or a string")
    if not command or not command[0].strip():
        raise ConfigError(f"Config '{where}.command' must not be empty")
    for part in command:
        _check_placeholders(part, COMMAND_PLACEHOLDERS, f"{where}.command")
    applies_to = data.get("applies_to", "package")
    if applies_to not in APPLIES_TO:
        raise ConfigError(f"Config '{where}.applies_to' must be one of: {', '.join(APPLIES_TO)}")
    timeout = data.get("timeout_seconds", DEFAULT_STEP_TIMEOUT)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise ConfigError(f"Config '{where}.timeout_seconds' must be a positive integer")
    types_raw = data.get("output_types", [])
    if not isinstance(types_raw, list) or any(t not in output_types for t in types_raw):
        raise ConfigError(f"Config '{where}.output_types' must be a list of: {', '.join(output_types)}")
    return ValidationStep(name, command, applies_to, timeout, tuple(types_raw))


def parse_run_config(document: dict[str, Any], output_types: tuple[str, ...], source: Path | None = None) -> RunConfig:
    """Validate a config document. ``output_types`` are the exporter names known to the CLI."""
    if not SECTIONS & set(document) and LEGACY_KEYS & set(document):
        # Legacy flat selection config.
        legacy = parse_sampling_config(document)
        return RunConfig(source=source, sampling=legacy, manifest_version=legacy.manifest_version, document=document)
    unknown = set(document) - SECTIONS
    if unknown:
        raise ConfigError(
            f"Unknown config section(s): {', '.join(sorted(unknown))}; available: {', '.join(sorted(SECTIONS))}"
        )

    run = _object(document.get("run", {}), "run", RUN_KEYS)
    output_type = _string(run.get("output_type"), "run.output_type")
    if output_type is not None and output_type not in output_types:
        raise ConfigError(f"Config 'run.output_type' must be one of: {', '.join(output_types)}")
    folder_name = _string(run.get("folder_name"), "run.folder_name") or DEFAULT_FOLDER_NAME
    _check_placeholders(folder_name, FOLDER_PLACEHOLDERS, "run.folder_name")
    input_path = _string(run.get("input"), "run.input")
    output_root = _string(run.get("output_root"), "run.output_root")

    selection = document.get("selection")
    if selection is not None and not isinstance(selection, dict):
        raise ConfigError("Config 'selection' must be an object")
    sampling: SamplingConfig | None = None
    if selection is not None:
        sampling = parse_sampling_config(selection, allow_manifest_version=False)

    m365 = _object(document.get("m365", {}), "m365", frozenset({"manifest_version"}))
    manifest_version = _string(m365.get("manifest_version"), "m365.manifest_version")

    validation = _object(document.get("validation", {}), "validation", VALIDATION_KEYS)
    raw_steps = validation.get("steps", [])
    if not isinstance(raw_steps, list):
        raise ConfigError("Config 'validation.steps' must be a list")
    steps = tuple(_step(raw, index, output_types) for index, raw in enumerate(raw_steps))
    names = [step.name for step in steps]
    if len(set(names)) != len(names):
        raise ConfigError("Config 'validation.steps' names must be unique")

    return RunConfig(
        source=source,
        name=_string(run.get("name"), "run.name"),
        input=Path(input_path) if input_path else None,
        output_root=Path(output_root) if output_root else None,
        output_type=output_type,
        folder_name=folder_name,
        sampling=sampling,
        manifest_version=manifest_version,
        validation_enabled=_bool(validation.get("enabled"), "validation.enabled", True),
        fail_on_validation_error=_bool(validation.get("fail_on_error"), "validation.fail_on_error", True),
        steps=steps,
        document=document,
    )


def load_run_config(path: Path | None, max_bytes: int, output_types: tuple[str, ...]) -> RunConfig:
    """Load the config file, or return the defaults when no file is given."""
    if path is None:
        return RunConfig()
    return parse_run_config(read_json_object(path, max_bytes, "Config"), output_types, source=path)
