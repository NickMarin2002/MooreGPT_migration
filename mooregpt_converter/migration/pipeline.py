"""Shared conversion steps: parse -> sample -> validate -> map -> select -> classify.

Writing is done by the exporters (:mod:`mooregpt_converter.exporters`); deployment is a separate
step (:mod:`mooregpt_converter.deployment`). Nothing here writes to disk.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from mooregpt_converter.config import Settings
from mooregpt_converter.exit_codes import ExitCode, most_severe
from mooregpt_converter.inputs.components import agent_record_for_component
from mooregpt_converter.inputs.parser import InputError, MooreGPTExportParser
from mooregpt_converter.inputs.validation import validate_record
from mooregpt_converter.migration.classification import classify_complexity, finalize
from mooregpt_converter.migration.mapping import AgentMapper
from mooregpt_converter.migration.selection.sampling import SamplingConfig, select_components
from mooregpt_converter.migration.selection.usage import SelectionCriteria, apply_selection, load_usage_csv
from mooregpt_converter.models import ComponentKind, ConvertedAgent, Issue, Readiness, SourceComponent, SourceRecord

CONVERTIBLE_KINDS = (ComponentKind.MODEL, ComponentKind.PROMPT)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunOptions:
    """Options of one ``convert`` run."""

    input_path: Path
    output_dir: Path
    input_format: str = "auto"
    dry_run: bool = False
    force: bool = False
    strict: bool = False
    criteria: SelectionCriteria = field(default_factory=SelectionCriteria)
    usage_file: Path | None = None
    sampling: SamplingConfig | None = None
    m365_manifest_version: str | None = None


@dataclass
class PreparedRun:
    """Everything the exporters need, produced by the shared conversion steps."""

    timestamp: str
    components: list[SourceComponent]
    sampling_excluded: list[tuple[SourceComponent, str]]
    unsupported: list[tuple[str, str]]
    agents: list[ConvertedAgent]
    selected: list[ConvertedAgent]
    excluded: list[tuple[str, str]]
    invalid_records: list[tuple[str, str]]
    invalid: list[tuple[str, str]]


def conversion_timestamp(env: Mapping[str, str] | None = None) -> str:
    """UTC timestamp for this run; honours ``SOURCE_DATE_EPOCH`` for reproducible output."""
    source = os.environ if env is None else env
    epoch = source.get("SOURCE_DATE_EPOCH", "").strip()
    moment = datetime.fromtimestamp(int(epoch), tz=UTC) if epoch.isdigit() else datetime.now(tz=UTC)
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _canonical(data: object) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


def _updated_at(record: SourceRecord) -> float:
    value = record.data.get("updated_at") if isinstance(record.data, dict) else None
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else float("-inf")


def deduplicate(records: list[SourceRecord]) -> tuple[list[SourceRecord], dict[tuple[ComponentKind, str], str]]:
    """Keep one record per agent ID (newest ``updated_at`` wins; ties keep the first)."""
    groups: dict[tuple[ComponentKind, str], list[SourceRecord]] = {}
    for record in records:
        groups.setdefault((record.kind, str(record.data["id"])), []).append(record)
    kept: list[SourceRecord] = []
    notes: dict[tuple[ComponentKind, str], str] = {}
    for key in sorted(groups, key=lambda item: (item[0].value, item[1])):
        group = groups[key]
        chosen = max(group, key=_updated_at)  # max() returns the first of equal maxima
        kept.append(chosen)
        if len(group) > 1:
            identical = len({_canonical(r.data) for r in group}) == 1
            others = ", ".join(r.location for r in group if r is not chosen)
            notes[key] = (
                f"Agent found {len(group)} times ({'identical' if identical else 'different'} content); "
                f"used {chosen.location}, ignored {others}."
            )
    return kept, notes


def convert_records(
    records: list[SourceRecord], settings: Settings, strict: bool
) -> tuple[list[ConvertedAgent], list[tuple[str, str]]]:
    """Validate and map records. Returns (agents, invalid records as (location, reason))."""
    mapper = AgentMapper(settings, strict=strict)
    valid: list[SourceRecord] = []
    invalid: list[tuple[str, str]] = []
    validation_errors: dict[int, list[Issue]] = {}
    for record in records:
        result = validate_record(record)
        if not result.identifiable:
            invalid.append((record.location, "; ".join(e.message for e in result.errors)))
            continue
        validation_errors[id(record)] = list(result.errors)
        valid.append(record)
    unique, duplicate_notes = deduplicate(valid)
    agents: list[ConvertedAgent] = []
    for record in unique:
        agent = mapper.map(record)
        agent.errors[:0] = validation_errors.get(id(record), [])
        note = duplicate_notes.get((record.kind, agent.source_agent_id))
        if note:
            agent.warn("duplicate_source", note, "id")
        agent.complexity = classify_complexity(agent)
        agents.append(agent)
    return agents, invalid


def exit_code_for(agents: list[ConvertedAgent], invalid: list[tuple[str, str]]) -> ExitCode:
    """Combine per-agent readiness and invalid inputs into one exit code."""
    codes = [ExitCode.INVALID_INPUT] if invalid else []
    for agent in agents:
        if agent.readiness is Readiness.BLOCKED:
            codes.append(ExitCode.DEPLOYMENT_BLOCKED)
        elif agent.readiness is Readiness.NEEDS_MANUAL_REVIEW:
            codes.append(ExitCode.PARTIAL_MANUAL_ACTIONS)
    return most_severe(codes)


def prepare(options: RunOptions, settings: Settings) -> PreparedRun:
    """Run the shared conversion steps. Raises InputError/ConfigError for run-level problems."""
    timestamp = conversion_timestamp()
    parsed = MooreGPTExportParser(settings.max_input_bytes).parse(options.input_path, options.input_format)
    selected_components, sampling_excluded = select_components(parsed.components, options.sampling)
    usage = load_usage_csv(options.usage_file, settings.max_input_bytes) if options.usage_file else None

    candidates = [component for component in selected_components if component.kind in CONVERTIBLE_KINDS]
    unsupported = [
        (
            component.source_id or component.key,
            f"{component.kind.value} requires manual review; no code or behavior was executed.",
        )
        for component in selected_components
        if component.kind not in CONVERTIBLE_KINDS
    ]
    records = [agent_record_for_component(component) for component in candidates]
    agents, invalid_records = convert_records(records, settings, options.strict)
    invalid = parsed.invalid_files + invalid_records
    if options.strict and invalid:
        raise InputError(f"Strict mode: {len(invalid)} invalid input(s); nothing was written")

    selected, excluded = apply_selection(agents, options.criteria, usage)
    for agent in selected:
        finalize(agent)
    logger.info(
        "Converted %d agent(s); %d excluded by selection; %d invalid input(s)",
        len(selected),
        len(excluded) + len(unsupported) + len(sampling_excluded),
        len(invalid),
    )
    return PreparedRun(
        timestamp=timestamp,
        components=parsed.components,
        sampling_excluded=sampling_excluded,
        unsupported=unsupported,
        agents=agents,
        selected=selected,
        excluded=excluded,
        invalid_records=invalid_records,
        invalid=invalid,
    )
