"""Orchestrates parse -> validate -> map -> select -> classify -> write.

Deployment is deliberately *not* part of this pipeline; see :mod:`mooregpt_converter.outputs.deployment`.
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
from mooregpt_converter.migration.selection.sampling import (
    load_sampling_config,
    sampling_config_document,
    select_components,
)
from mooregpt_converter.migration.selection.usage import SelectionCriteria, apply_selection, load_usage_csv
from mooregpt_converter.models import ComponentKind, ConvertedAgent, Issue, Readiness, SourceRecord
from mooregpt_converter.outputs.copilot_studio.writer import OutputError, assign_slugs, find_conflicts, write_all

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
    selection_config: Path | None = None
    m365_manifest_version: str | None = None


@dataclass
class RunResult:
    """Outcome of one run."""

    agents: list[ConvertedAgent]
    excluded: list[tuple[str, str]]
    invalid: list[tuple[str, str]]
    timestamp: str
    exit_code: ExitCode
    written: bool
    conflicts: list[str] = field(default_factory=list)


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


def _exit_code(agents: list[ConvertedAgent], invalid: list[tuple[str, str]]) -> ExitCode:
    codes = [ExitCode.INVALID_INPUT] if invalid else []
    for agent in agents:
        if agent.readiness is Readiness.BLOCKED:
            codes.append(ExitCode.DEPLOYMENT_BLOCKED)
        elif agent.readiness is Readiness.NEEDS_MANUAL_REVIEW:
            codes.append(ExitCode.PARTIAL_MANUAL_ACTIONS)
    return most_severe(codes)


def _check_paths(options: RunOptions) -> None:
    if options.output_dir.resolve() == options.input_path.resolve():
        raise OutputError("Output directory must differ from the input path")


def run(options: RunOptions, settings: Settings) -> RunResult:
    """Execute a conversion run. Raises InputError/OutputError for run-level problems."""
    timestamp = conversion_timestamp()
    _check_paths(options)
    parsed = MooreGPTExportParser(settings.max_input_bytes).parse(options.input_path, options.input_format)
    sampling_config = load_sampling_config(options.selection_config, settings.max_input_bytes)
    selected_components, sampling_excluded = select_components(parsed.components, sampling_config)
    usage = load_usage_csv(options.usage_file, settings.max_input_bytes) if options.usage_file else None

    candidate_components = [
        component for component in selected_components if component.kind in (ComponentKind.MODEL, ComponentKind.PROMPT)
    ]
    unsupported_components = [
        (
            component.source_id or component.key,
            f"{component.kind.value} requires manual review; no code or behavior was executed.",
        )
        for component in selected_components
        if component.kind not in (ComponentKind.MODEL, ComponentKind.PROMPT)
    ]
    records = [agent_record_for_component(component) for component in candidate_components]
    agents, invalid_records = convert_records(records, settings, options.strict)
    invalid = parsed.invalid_files + invalid_records
    if options.strict and invalid:
        raise InputError(f"Strict mode: {len(invalid)} invalid input(s); nothing was written")

    selected, excluded = apply_selection(agents, options.criteria, usage)
    excluded.extend(unsupported_components)
    excluded.extend((component.source_id or component.key, reason) for component, reason in sampling_excluded)
    for agent in selected:
        finalize(agent)
    assign_slugs(selected)
    logger.info(
        "Converted %d agent(s); %d excluded by selection; %d invalid input(s)",
        len(selected),
        len(excluded),
        len(invalid),
    )
    codes = [_exit_code(selected, invalid)]
    if unsupported_components:
        codes.append(ExitCode.PARTIAL_MANUAL_ACTIONS)
    result = RunResult(selected, excluded, invalid, timestamp, most_severe(codes), written=False)
    if options.dry_run:
        result.conflicts = find_conflicts(options.output_dir, selected)
        return result
    write_all(
        options.output_dir,
        selected,
        timestamp,
        excluded,
        invalid,
        options.force,
        sampling_config_document(sampling_config),
    )
    result.written = True
    return result
