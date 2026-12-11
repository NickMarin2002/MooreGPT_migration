"""Microsoft 365 declarative-agent exporter.

Writes into the output directory::

    packages/<slug>.zip        one app package per convertible model/prompt
    reports/inventory.json     every parsed component with its status
    reports/selected.json      the components that made it through selection
    reports/result.json        packages, manual review, exclusions, invalid inputs
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from mooregpt_converter import __version__
from mooregpt_converter.config import Settings
from mooregpt_converter.exit_codes import ExitCode, most_severe
from mooregpt_converter.exporters.base import ExportedArtifact, ExportResult
from mooregpt_converter.exporters.files import OutputError, check_output_dir, make_slug, safe_child, write_json
from mooregpt_converter.exporters.m365_declarative_agent.package import (
    OUTPUT_TYPE,
    is_converter_package,
    write_package,
)
from mooregpt_converter.inputs.parser import InputError
from mooregpt_converter.migration.pipeline import CONVERTIBLE_KINDS, RunOptions, prepare
from mooregpt_converter.migration.selection.sampling import sampling_config_document
from mooregpt_converter.models import ComponentKind, ConvertedAgent, JsonDict, SourceComponent

MAX_M365_INSTRUCTIONS_CHARS = 8000
DEFAULT_MANIFEST_VERSION = "1.19"
PACKAGES_DIR = "packages"
REPORTS_DIR = "reports"
_MANIFEST_VERSION = re.compile(r"\d+\.\d+\Z")


def _component_assessment(
    component: SourceComponent, agent: ConvertedAgent, settings: Settings
) -> tuple[str, list[str]]:
    warnings = [issue.message for issue in agent.warnings]
    if agent.errors:
        return "blocked", warnings + [issue.message for issue in agent.errors]
    if not component.active:
        warnings.append("Inactive in OpenWebUI.")
    if component.dependencies:
        warnings.append("Dependencies need review: " + ", ".join(component.dependencies))
    if component.kind is ComponentKind.MODEL and isinstance(component.source_record.data, dict):
        if component.source_record.data.get("pipe"):
            return "manual_review", [*warnings, "Pipe model implementation is not available in a declarative agent."]
        warnings.append("Model behavior and linked tools are not automatically transferred.")
    if not agent.instructions or not agent.instructions.strip():
        return "manual_review", [*warnings, "No explicit instructions were available."]
    instruction_limit = min(settings.max_instructions_chars, MAX_M365_INSTRUCTIONS_CHARS)
    if len(agent.instructions) > instruction_limit:
        return "manual_review", [
            *warnings,
            f"Instructions exceed the applicable {instruction_limit}-character limit.",
        ]
    return "convertible", warnings


def _component_summary(component: SourceComponent, status: str, warnings: list[str]) -> dict[str, Any]:
    return {
        "key": component.key,
        "component_type": component.kind.value,
        "source_id": component.source_id,
        "name": component.name,
        "active": component.active,
        "dependencies": list(component.dependencies),
        "status": status,
        "warnings": warnings,
        "source_file": component.source_record.location,
    }


def _is_converter_report(path: Path) -> bool:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(document, dict) and bool(document.get("output_type") == OUTPUT_TYPE)


def _check_overwrite(package_paths: list[Path], report_paths: list[Path], force: bool) -> None:
    package_conflicts = [path for path in package_paths if path.exists()]
    foreign_packages = [path for path in package_conflicts if not is_converter_package(path)]
    if foreign_packages:
        raise OutputError(f"Refusing to overwrite non-converter package: {foreign_packages[0].name}")
    report_conflicts = [path for path in report_paths if path.exists()]
    foreign_reports = [path for path in report_conflicts if not _is_converter_report(path)]
    if foreign_reports:
        raise OutputError(f"Refusing to overwrite non-converter report: {foreign_reports[0].name}")
    if not force and (package_conflicts or report_conflicts):
        existing = [path.name for path in package_conflicts + report_conflicts]
        raise OutputError(f"Output already exists ({', '.join(existing[:5])}); use --force to overwrite")


def resolve_manifest_version(options: RunOptions) -> str:
    """CLI/config value, then the legacy value inside the sampling config, then the default."""
    version = (
        options.m365_manifest_version
        or (options.sampling.manifest_version if options.sampling is not None else None)
        or DEFAULT_MANIFEST_VERSION
    )
    if not _MANIFEST_VERSION.fullmatch(version):
        raise InputError("Microsoft 365 manifest version must have the form '<major>.<minor>'")
    return version


class M365DeclarativeAgentExporter:
    """Write Microsoft 365 declarative-agent packages from the shared input models."""

    output_type = OUTPUT_TYPE

    def export(self, options: RunOptions, settings: Settings) -> ExportResult:
        check_output_dir(options.input_path, options.output_dir)
        manifest_version = resolve_manifest_version(options)
        prepared = prepare(options, settings)

        def location(component: SourceComponent) -> tuple[ComponentKind, str, str]:
            return (component.kind, component.source_id or "", component.source_record.location)

        selected_locations = {(a.source_kind, a.source_agent_id, a.source_file) for a in prepared.selected}
        agent_by_location = {(a.source_kind, a.source_agent_id, a.source_file): a for a in prepared.agents}
        invalid_locations = {source for source, _ in prepared.invalid_records}
        sampling_excluded = {location(component): reason for component, reason in prepared.sampling_excluded}
        package_dir = options.output_dir / PACKAGES_DIR
        report_dir = options.output_dir / REPORTS_DIR

        inventory: list[JsonDict] = []
        manual_review: list[JsonDict] = []
        jobs: list[tuple[Path, SourceComponent, ConvertedAgent, list[str]]] = []
        for component in prepared.components:
            key = location(component)
            agent = agent_by_location.get(key)
            if key in sampling_excluded:
                summary = _component_summary(component, "excluded", [sampling_excluded[key]])
            elif component.kind not in CONVERTIBLE_KINDS:
                warnings = ["Code and behavior require manual implementation; no embedded code was executed."]
                if component.dependencies:
                    warnings.append("Dependencies need review: " + ", ".join(component.dependencies))
                summary = _component_summary(component, "manual_review", warnings)
                manual_review.append({"key": component.key, "reason": warnings})
            elif agent is None:
                status = "invalid" if component.source_record.location in invalid_locations else "duplicate_source"
                summary = _component_summary(component, status, [])
            elif key not in selected_locations:
                reason = next(
                    (reason for agent_id, reason in prepared.excluded if agent_id == agent.source_agent_id),
                    "Not selected by the requested filters.",
                )
                summary = _component_summary(component, "excluded", [reason])
            else:
                status, warnings = _component_assessment(component, agent, settings)
                summary = _component_summary(component, status, warnings)
                if status == "convertible":
                    path = safe_child(package_dir, f"{make_slug(agent.name, component.key)}.zip")
                    jobs.append((path, component, agent, warnings))
                else:
                    manual_review.append({"key": component.key, "reason": warnings})
            inventory.append(summary)

        counts: dict[str, int] = {}
        for row in inventory:
            counts[row["component_type"]] = counts.get(row["component_type"], 0) + 1
        reports: dict[str, JsonDict] = {
            "inventory.json": {"output_type": OUTPUT_TYPE, "components": inventory},
            "selected.json": {
                "output_type": OUTPUT_TYPE,
                "components": [
                    row for row in inventory if row["status"] in ("convertible", "manual_review", "blocked")
                ],
            },
            "result.json": {
                "output_type": OUTPUT_TYPE,
                "converter_version": __version__,
                "manifest_version": manifest_version,
                "inventory_counts": counts,
                "packages": [
                    {"key": component.key, "file": path.name, "warnings": warnings}
                    for path, component, _, warnings in jobs
                ],
                "manual_review": manual_review,
                "excluded": [{"component_id": cid, "reason": reason} for cid, reason in prepared.excluded],
                "invalid_inputs": [{"source": source, "reason": reason} for source, reason in prepared.invalid],
                "selection_config": sampling_config_document(options.sampling),
                "sampling_excluded": [
                    {"component_id": component.source_id or component.key, "reason": reason}
                    for component, reason in prepared.sampling_excluded
                ],
                "validation_note": (
                    "Local package structure checks do not replace Microsoft's schema validation, tenant "
                    "installation, or functional equivalence testing. Configure external validation steps "
                    "in the run config to check packages after export."
                ),
            },
        }
        report_paths = [safe_child(report_dir, name) for name in reports]
        _check_overwrite([path for path, _, _, _ in jobs], report_paths, options.force)

        if not options.dry_run:
            package_dir.mkdir(parents=True, exist_ok=True)
            for path, component, agent, warnings in jobs:
                write_package(path, component, agent, warnings, manifest_version)
            for path, document in zip(report_paths, reports.values(), strict=True):
                write_json(path, document)

        codes: list[ExitCode] = []
        if prepared.invalid:
            codes.append(ExitCode.INVALID_INPUT)
        if manual_review:
            codes.append(ExitCode.PARTIAL_MANUAL_ACTIONS)
        if any(row["status"] == "blocked" for row in inventory):
            codes.append(ExitCode.DEPLOYMENT_BLOCKED)
        statuses = [str(row["status"]) for row in inventory]
        result = ExportResult(
            output_type=OUTPUT_TYPE,
            exit_code=most_severe(codes),
            dry_run=options.dry_run,
            artifacts=[
                ExportedArtifact(
                    kind="package",
                    key=component.key,
                    name=agent.name or component.key,
                    path=path,
                    status="packaged",
                    category=component.kind.value,
                    notes=tuple(warnings),
                )
                for path, component, agent, warnings in jobs
            ],
            counts={
                "components": len(inventory),
                "packages": len(jobs),
                **{status: statuses.count(status) for status in sorted(set(statuses))},
                "invalid": len(prepared.invalid),
            },
            manual_review=[(str(item["key"]), "; ".join(item["reason"])) for item in manual_review],
            invalid=prepared.invalid,
            report_files=report_paths,
        )
        print(
            f"Output type: {OUTPUT_TYPE}. "
            f"{len(jobs)} package(s), {len(manual_review)} component(s) need manual review, "
            f"{len(prepared.invalid)} invalid input(s). "
            f"Exit code {int(result.exit_code)} ({result.exit_code.name})."
        )
        if options.dry_run:
            print("DRY RUN - no files were written.")
        return result
