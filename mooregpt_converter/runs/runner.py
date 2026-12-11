"""One ``convert`` run: pick the run folder, export, validate, report.

Without ``--output``, every run gets its own folder ``<output_root>/<folder_name>/`` (default
``output/<YYYYmmdd-HHMMSS>_<name>/``) and a row in ``<output_root>/runs.csv``. With ``--output``
the run writes exactly there (no run folder, no index row); reports are still written.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mooregpt_converter import __version__
from mooregpt_converter.config import ConfigError, Settings
from mooregpt_converter.exit_codes import ExitCode, most_severe
from mooregpt_converter.exporters.files import write_json
from mooregpt_converter.exporters.registry import DEFAULT_OUTPUT_TYPE, EXPORTERS
from mooregpt_converter.migration.pipeline import RunOptions
from mooregpt_converter.migration.selection.sampling import sampling_config_document
from mooregpt_converter.migration.selection.usage import SelectionCriteria
from mooregpt_converter.runs import report
from mooregpt_converter.runs.config import DEFAULT_OUTPUT_ROOT, RunConfig, ValidationStep
from mooregpt_converter.runs.layout import CONFIG_SNAPSHOT, run_folder_name, run_moment, unique_run_dir
from mooregpt_converter.runs.validation import ValidationOutcome, run_validation


@dataclass(frozen=True)
class ConvertRequest:
    """CLI values for one run; ``None`` means "use the config file / default"."""

    config: RunConfig
    input_path: Path | None = None
    output_dir: Path | None = None
    output_root: Path | None = None
    run_name: str | None = None
    output_type: str | None = None
    validate: bool = True
    input_format: str = "auto"
    dry_run: bool = False
    force: bool = False
    strict: bool = False
    criteria: SelectionCriteria = field(default_factory=SelectionCriteria)
    usage_file: Path | None = None
    m365_manifest_version: str | None = None


def _step_document(step: ValidationStep) -> dict[str, Any]:
    return {
        "name": step.name,
        "applies_to": step.applies_to,
        "command": list(step.command),
        "timeout_seconds": step.timeout_seconds,
        "output_types": list(step.output_types),
    }


def _final_exit_code(conversion: ExitCode, validation: dict[str, Any]) -> ExitCode:
    codes = [conversion]
    if validation.get("fail_on_error") and report.validation_failed(validation):
        codes.append(ExitCode.VALIDATION_FAILED)
    return most_severe(codes)


def run_convert(request: ConvertRequest, settings: Settings) -> ExitCode:
    config = request.config
    input_path = request.input_path or config.input
    if input_path is None:
        raise ConfigError("No input: pass --input or set 'run.input' in the config file")
    output_type = request.output_type or config.output_type or DEFAULT_OUTPUT_TYPE
    name = request.run_name or config.name or output_type
    moment = run_moment()

    use_run_folder = request.output_dir is None
    output_root = request.output_root or config.output_root or DEFAULT_OUTPUT_ROOT
    if request.output_dir is not None:
        run_dir = request.output_dir
    else:
        run_dir = unique_run_dir(output_root, run_folder_name(config.folder_name, moment, name, output_type))
    steps = tuple(step for step in config.steps if step.applies(output_type))
    validate = request.validate and config.validation_enabled

    options = RunOptions(
        input_path=input_path,
        output_dir=run_dir,
        input_format=request.input_format,
        dry_run=request.dry_run,
        force=request.force,
        strict=request.strict,
        criteria=request.criteria,
        usage_file=request.usage_file,
        sampling=config.sampling,
        m365_manifest_version=request.m365_manifest_version or config.manifest_version,
    )
    started = time.monotonic()
    result = EXPORTERS[output_type].export(options, settings)

    if request.dry_run:
        print(f"Run folder would be: {run_dir}")
        for step in steps if validate else ():
            print(f"Would validate each {step.applies_to} with '{step.name}': {' '.join(step.command)}")
        return result.exit_code

    outcomes: list[ValidationOutcome] = run_validation(run_dir, steps, output_type) if validate and steps else []
    validation = report.validation_section(
        validate, config.fail_on_validation_error, [_step_document(step) for step in steps], outcomes
    )
    exit_code = _final_exit_code(result.exit_code, validation)

    if config.source is not None:
        write_json(run_dir / CONFIG_SNAPSHOT, config.document)
    document: dict[str, Any] = {
        "schema": report.SCHEMA,
        "run": {
            "name": name,
            "folder": run_dir.name,
            "started_at": moment.isoformat(),
            "duration_seconds": round(time.monotonic() - started, 2),
            "converter_version": __version__,
            "output_type": output_type,
            "exit_code": int(exit_code),
            "exit_status": exit_code.name,
        },
        "inputs": {
            "input": str(input_path),
            "config": str(config.source) if config.source else None,
            "usage_file": str(request.usage_file) if request.usage_file else None,
            "selection": sampling_config_document(config.sampling),
            "filters": {
                "agent_ids": sorted(request.criteria.agent_ids),
                "priorities": sorted(request.criteria.priorities),
                "complexities": sorted(c.value for c in request.criteria.complexities),
                "active_only": request.criteria.active_only,
            },
            "strict": request.strict,
        },
        "conversion": report.export_section(result, run_dir),
        "validation": validation,
    }
    _, markdown = report.write_run_report(run_dir, document)
    if use_run_folder:
        report.append_run_index(output_root, document)

    counts = validation["counts"]
    if outcomes:
        print(
            f"Validation: {counts['passed']} passed, {counts['failed']} failed, "
            f"{counts['error'] + counts['timeout']} error(s)."
        )
    print(f"Run folder: {run_dir}")
    print(f"Report:     {markdown}")
    print(f"Exit code {int(exit_code)} ({exit_code.name}).")
    return exit_code


def revalidate(run_dir: Path, config: RunConfig, only_steps: frozenset[str] = frozenset()) -> ExitCode:
    """Re-run validation on an existing run folder and rebuild its reports."""
    try:
        document = report.read_run_report(run_dir)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Not a run folder (no readable run.json): {run_dir}") from exc
    output_type = str(document["run"]["output_type"])
    steps = tuple(
        step for step in config.steps if step.applies(output_type) and (not only_steps or step.name in only_steps)
    )
    unknown = only_steps - {step.name for step in config.steps}
    if unknown:
        raise ConfigError(f"Unknown validation step(s): {', '.join(sorted(unknown))}")
    if not steps:
        raise ConfigError("No validation steps apply; configure 'validation.steps' in the config file")

    outcomes = run_validation(run_dir, steps, output_type)
    validation = report.validation_section(
        True, config.fail_on_validation_error, [_step_document(step) for step in steps], outcomes
    )
    conversion_code = ExitCode(document.get("conversion", {}).get("exit_code", 0))
    exit_code = _final_exit_code(conversion_code, validation)
    document["validation"] = validation
    document["run"]["exit_code"] = int(exit_code)
    document["run"]["exit_status"] = exit_code.name
    _, markdown = report.write_run_report(run_dir, document)
    counts = validation["counts"]
    print(
        f"Validation: {counts['passed']} passed, {counts['failed']} failed, "
        f"{counts['error'] + counts['timeout']} error(s)."
    )
    print(f"Report: {markdown}")
    return exit_code
