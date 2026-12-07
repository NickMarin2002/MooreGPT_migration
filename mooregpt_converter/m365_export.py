"""Export eligible shared components as Microsoft 365 declarative-agent app packages."""

from __future__ import annotations

import json
import re
import struct
import tempfile
import uuid
import zipfile
import zlib
from pathlib import Path
from typing import Any

from mooregpt_converter import __version__
from mooregpt_converter.classification import finalize
from mooregpt_converter.components import agent_record_for_component
from mooregpt_converter.config import Settings
from mooregpt_converter.exit_codes import ExitCode, most_severe
from mooregpt_converter.models import ComponentKind, ConvertedAgent, JsonDict, SourceComponent
from mooregpt_converter.parsing import InputError, discover_input_files, parse_inputs
from mooregpt_converter.pipeline import RunOptions, convert_records
from mooregpt_converter.sampling import (
    load_sampling_config,
    sampling_config_document,
    select_components,
)
from mooregpt_converter.usage import apply_selection, load_usage_csv
from mooregpt_converter.writer import OutputError, make_slug, safe_child

OUTPUT_TYPE = "m365-declarative-agent"
PACKAGE_NAMESPACE = uuid.UUID("638b0d4a-69ae-4d32-8aa4-fc12fd1cb912")
MAX_M365_INSTRUCTIONS_CHARS = 8000
PACKAGE_FILES = frozenset(
    {"manifest.json", "declarativeAgent.json", "color.png", "outline.png", "migration-provenance.json"}
)
_MANIFEST_VERSION = re.compile(r"\d+\.\d+\Z")


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def _icon(size: int, outline: bool) -> bytes:
    pixels = bytearray()
    center = (size - 1) / 2
    radius = size * 0.34
    stroke = max(2, size // 14)
    for y in range(size):
        pixels.append(0)
        for x in range(size):
            distance = ((x - center) ** 2 + (y - center) ** 2) ** 0.5
            on_ring = radius - stroke <= distance <= radius
            if outline:
                color = (255, 255, 255, 255) if on_ring else (0, 0, 0, 0)
            else:
                color = (22, 75, 126, 255) if not on_ring else (255, 255, 255, 255)
            pixels.extend(color)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(pixels)) + _chunk(b"IEND", b"")
    )


def _identity(component: SourceComponent) -> str:
    return str(uuid.uuid5(PACKAGE_NAMESPACE, component.key))


def _manifest(component: SourceComponent, agent: ConvertedAgent, manifest_version: str) -> tuple[JsonDict, JsonDict]:
    title = (agent.name or "").strip()[:100]
    description = (agent.description or f"Migration of OpenWebUI {component.kind.value}: {title}").strip()[:1000]
    identity = _identity(component)
    declarative_agent = {
        "$schema": "https://developer.microsoft.com/json-schemas/copilot/declarative-agent/v1.9/schema.json",
        "version": "v1.9",
        "name": title,
        "description": description,
        "instructions": agent.instructions,
    }
    app_manifest = {
        "$schema": (
            f"https://developer.microsoft.com/json-schemas/teams/v{manifest_version}/MicrosoftTeams.schema.json"
        ),
        "manifestVersion": manifest_version,
        "version": "1.0.0",
        "id": identity,
        "developer": {
            "name": "MooreGPT converter",
            "websiteUrl": "https://example.org",
            "privacyUrl": "https://example.org/privacy",
            "termsOfUseUrl": "https://example.org/terms",
        },
        "name": {"short": title[:30], "full": title},
        "description": {"short": description[:80], "full": description},
        "icons": {"color": "color.png", "outline": "outline.png"},
        "accentColor": "#164B7E",
        "copilotAgents": {"declarativeAgents": [{"id": identity, "file": "declarativeAgent.json"}]},
    }
    return app_manifest, declarative_agent


def _validate_package(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        if set(archive.namelist()) != PACKAGE_FILES:
            raise OutputError(f"Generated package has an unexpected file set: {path.name}")
        app = json.loads(archive.read("manifest.json"))
        agent = json.loads(archive.read("declarativeAgent.json"))
        provenance = json.loads(archive.read("migration-provenance.json"))
        if app["copilotAgents"]["declarativeAgents"][0]["file"] != "declarativeAgent.json":
            raise OutputError(f"Generated package manifest does not reference its agent: {path.name}")
        if not isinstance(agent.get("instructions"), str) or not agent["instructions"].strip():
            raise OutputError(f"Generated package has no instructions: {path.name}")
        if provenance.get("output_type") != OUTPUT_TYPE:
            raise OutputError(f"Generated package is missing migration provenance: {path.name}")
        for name, expected_size in (("color.png", 192), ("outline.png", 32)):
            image = archive.read(name)
            if image[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", image[16:24]) != (
                expected_size,
                expected_size,
            ):
                raise OutputError(f"Generated package has an invalid {name}: {path.name}")


def _write_package(
    path: Path,
    component: SourceComponent,
    agent: ConvertedAgent,
    warnings: list[str],
    manifest_version: str,
) -> None:
    app_manifest, declarative_agent = _manifest(component, agent, manifest_version)
    provenance = {
        "output_type": OUTPUT_TYPE,
        "converter_version": __version__,
        "source_component_type": component.kind.value,
        "source_component_id": component.source_id,
        "source_file": component.source_record.location,
        "dependencies": list(component.dependencies),
        "warnings": warnings,
    }
    package_content = {
        "manifest.json": app_manifest,
        "declarativeAgent.json": declarative_agent,
        "migration-provenance.json": provenance,
    }
    with tempfile.NamedTemporaryFile(prefix=".m365-", suffix=".zip", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, document in package_content.items():
                archive.writestr(name, json.dumps(document, ensure_ascii=False, indent=2))
            archive.writestr("color.png", _icon(192, outline=False))
            archive.writestr("outline.png", _icon(32, outline=True))
        _validate_package(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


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


def _is_our_package(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as archive:
            provenance = json.loads(archive.read("migration-provenance.json"))
        return bool(provenance.get("output_type") == OUTPUT_TYPE)
    except (OSError, KeyError, json.JSONDecodeError, zipfile.BadZipFile):
        return False


def _is_our_report(path: Path) -> bool:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(document, dict) and bool(document.get("output_type") == OUTPUT_TYPE)


def _write_report(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_declarative_agent_export(options: RunOptions, settings: Settings) -> ExitCode:
    """Run the Microsoft 365 output adapter over the shared parsed component inventory."""
    if options.output_dir.resolve() == options.input_path.resolve():
        raise OutputError("Output directory must differ from the input path")
    if options.output_dir.exists() and not options.output_dir.is_dir():
        raise OutputError(f"Output path exists and is not a directory: {options.output_dir}")
    sampling_config = load_sampling_config(options.selection_config, settings.max_input_bytes)
    manifest_version = (
        options.m365_manifest_version
        or (sampling_config.manifest_version if sampling_config is not None else None)
        or "1.19"
    )
    if not _MANIFEST_VERSION.fullmatch(manifest_version):
        raise InputError("Microsoft 365 manifest version must have the form '<major>.<minor>'")

    files = discover_input_files(options.input_path)
    parsed = parse_inputs(files, options.input_format, settings.max_input_bytes)
    components = parsed.components
    selected_components, sampling_excluded = select_components(components, sampling_config)
    candidate_components = [
        component for component in selected_components if component.kind in (ComponentKind.MODEL, ComponentKind.PROMPT)
    ]
    source_records = [agent_record_for_component(component) for component in candidate_components]
    agents, invalid_records = convert_records(source_records, settings, options.strict)
    invalid = parsed.invalid_files + invalid_records
    if options.strict and invalid:
        raise InputError(f"Strict mode: {len(invalid)} invalid input(s); nothing was written")

    usage = load_usage_csv(options.usage_file, settings.max_input_bytes) if options.usage_file else None
    selected, excluded = apply_selection(agents, options.criteria, usage)
    for agent in selected:
        finalize(agent)

    selected_locations = {(agent.source_kind, agent.source_agent_id, agent.source_file) for agent in selected}
    agent_by_record = {(agent.source_kind, agent.source_agent_id, agent.source_file): agent for agent in agents}
    invalid_locations = {source for source, _ in invalid_records}
    inventory: list[JsonDict] = []
    manual_review: list[JsonDict] = []
    package_jobs: list[tuple[Path, SourceComponent, ConvertedAgent, list[str]]] = []
    output_root = options.output_dir / OUTPUT_TYPE
    package_dir = output_root / "packages"
    sampling_excluded_by_location = {
        (component.kind, component.source_id or "", component.source_record.location): reason
        for component, reason in sampling_excluded
    }

    for component in components:
        record_key = (component.kind, component.source_id or "", component.source_record.location)
        mapped_agent = agent_by_record.get(record_key)
        if record_key in sampling_excluded_by_location:
            summary = _component_summary(component, "excluded", [sampling_excluded_by_location[record_key]])
        elif component.kind not in (ComponentKind.MODEL, ComponentKind.PROMPT):
            warnings = ["Code and behavior require manual implementation; no embedded code was executed."]
            if component.dependencies:
                warnings.append("Dependencies need review: " + ", ".join(component.dependencies))
            summary = _component_summary(component, "manual_review", warnings)
            manual_review.append({"key": component.key, "reason": warnings})
        elif mapped_agent is None:
            status = "invalid" if component.source_record.location in invalid_locations else "duplicate_source"
            summary = _component_summary(component, status, [])
        elif record_key not in selected_locations:
            reason = next(
                (reason for agent_id, reason in excluded if agent_id == mapped_agent.source_agent_id),
                "Not selected by the requested filters.",
            )
            summary = _component_summary(component, "excluded", [reason])
        else:
            status, warnings = _component_assessment(component, mapped_agent, settings)
            summary = _component_summary(component, status, warnings)
            if status == "convertible":
                package_name = f"{make_slug(mapped_agent.name, component.key)}.zip"
                package_path = safe_child(package_dir, package_name)
                package_jobs.append((package_path, component, mapped_agent, warnings))
            else:
                manual_review.append({"key": component.key, "reason": warnings})
        inventory.append(summary)

    reports: dict[str, JsonDict] = {
        "inventory.json": {"output_type": OUTPUT_TYPE, "components": inventory},
        "selected.json": {
            "output_type": OUTPUT_TYPE,
            "components": [row for row in inventory if row["status"] in ("convertible", "manual_review", "blocked")],
        },
    }
    result_document: JsonDict = {
        "output_type": OUTPUT_TYPE,
        "converter_version": __version__,
        "inventory_counts": {},
        "packages": [],
        "manual_review": manual_review,
        "excluded": [{"component_id": component_id, "reason": reason} for component_id, reason in excluded],
        "invalid_inputs": [{"source": source, "reason": reason} for source, reason in invalid],
        "selection_config": sampling_config_document(sampling_config),
        "sampling_excluded": [
            {"component_id": component.source_id or component.key, "reason": reason}
            for component, reason in sampling_excluded
        ],
        "validation_note": (
            "Local package structure checks do not replace Microsoft's schema validation, tenant installation, "
            "or functional equivalence testing."
        ),
    }
    for row in inventory:
        result_document["inventory_counts"][row["component_type"]] = (
            result_document["inventory_counts"].get(row["component_type"], 0) + 1
        )
    reports["result.json"] = result_document

    report_dir = output_root / "reports"
    report_paths = [safe_child(report_dir, name) for name in reports]
    package_conflicts = [path for path, _, _, _ in package_jobs if path.exists()]
    foreign_packages = [path for path in package_conflicts if not _is_our_package(path)]
    if foreign_packages:
        raise OutputError(f"Refusing to overwrite non-converter package: {foreign_packages[0].name}")
    report_conflicts = [path for path in report_paths if path.exists()]
    foreign_reports = [path for path in report_conflicts if not _is_our_report(path)]
    if foreign_reports:
        raise OutputError(f"Refusing to overwrite non-converter report: {foreign_reports[0].name}")
    if not options.force and (package_conflicts or report_conflicts):
        existing = [path.name for path in package_conflicts + report_conflicts]
        raise OutputError(f"Output already exists ({', '.join(existing[:5])}); use --force to overwrite")

    if not options.dry_run:
        package_dir.mkdir(parents=True, exist_ok=True)
        for path, component, agent, warnings in package_jobs:
            _write_package(path, component, agent, warnings, manifest_version)
            result_document["packages"].append({"key": component.key, "file": path.name, "warnings": warnings})
        for name, report in reports.items():
            report_path = safe_child(report_dir, name)
            if name == "result.json":
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(
                    json.dumps(result_document, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            else:
                _write_report(report_path, report)
    else:
        result_document["packages"] = [
            {"key": component.key, "file": path.name, "warnings": warnings}
            for path, component, _, warnings in package_jobs
        ]

    codes: list[ExitCode] = []
    if invalid:
        codes.append(ExitCode.INVALID_INPUT)
    if manual_review:
        codes.append(ExitCode.PARTIAL_MANUAL_ACTIONS)
    if any(row["status"] == "blocked" for row in inventory):
        codes.append(ExitCode.DEPLOYMENT_BLOCKED)
    exit_code = most_severe(codes)
    print(
        f"Output type: {OUTPUT_TYPE}. "
        f"{len(package_jobs)} package(s), {len(manual_review)} component(s) need manual review, "
        f"{len(invalid)} invalid input(s). Exit code {int(exit_code)} ({exit_code.name})."
    )
    if options.dry_run:
        print("DRY RUN - no files were written.")
    return exit_code
