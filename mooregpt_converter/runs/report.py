"""Run reports: ``run.json`` (machine-readable), ``REPORT.md`` (for people) and the ``runs.csv`` index.

``REPORT.md`` is rendered from the ``run.json`` document only, so it can be rebuilt after
re-running validation on an existing run.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from mooregpt_converter.exit_codes import ExitCode
from mooregpt_converter.exporters.base import ExportResult
from mooregpt_converter.exporters.files import dump_json, write_text
from mooregpt_converter.runs.layout import RUN_REPORT, RUN_REPORT_MD, RUNS_INDEX
from mooregpt_converter.runs.validation import STATUSES, ValidationOutcome, validation_counts

SCHEMA = "mooregpt-run/1"
INDEX_COLUMNS = (
    "started_at",
    "name",
    "folder",
    "output_type",
    "exit_code",
    "exit_status",
    "artifacts",
    "manual_review",
    "invalid",
    "validation_passed",
    "validation_failed",
    "validation_errors",
    "duration_seconds",
)
_ICONS = {"passed": "✅", "failed": "❌", "error": "⚠️", "timeout": "⏱️"}
MAX_LISTED = 50


def _relative(path: Path, run_dir: Path) -> str:
    try:
        return path.resolve().relative_to(run_dir.resolve()).as_posix()
    except ValueError:
        return str(path)


def export_section(result: ExportResult, run_dir: Path) -> dict[str, Any]:
    """The ``conversion`` section of ``run.json``."""
    return {
        "exit_code": int(result.exit_code),
        "exit_status": result.exit_code.name,
        "counts": result.counts,
        "artifacts": [
            {
                "kind": artifact.kind,
                "key": artifact.key,
                "name": artifact.name,
                "path": _relative(artifact.path, run_dir),
                "status": artifact.status,
                "category": artifact.category,
                "notes": list(artifact.notes),
            }
            for artifact in result.artifacts
        ],
        "manual_review": [{"key": key, "reason": reason} for key, reason in result.manual_review],
        "invalid": [{"source": source, "reason": reason} for source, reason in result.invalid],
        "reports": [_relative(path, run_dir) for path in result.report_files],
    }


def validation_section(
    enabled: bool,
    fail_on_error: bool,
    steps: list[dict[str, Any]],
    outcomes: list[ValidationOutcome],
) -> dict[str, Any]:
    """The ``validation`` section of ``run.json``."""
    return {
        "enabled": enabled,
        "fail_on_error": fail_on_error,
        "steps": steps,
        "counts": validation_counts(outcomes),
        "results": [outcome.to_dict() for outcome in outcomes],
    }


def validation_failed(section: dict[str, Any]) -> bool:
    counts = section.get("counts", {})
    return any(counts.get(status, 0) for status in STATUSES if status != "passed")


def write_run_report(run_dir: Path, document: dict[str, Any]) -> tuple[Path, Path]:
    """Write ``run.json`` and ``REPORT.md``; returns both paths."""
    json_path = run_dir / RUN_REPORT
    md_path = run_dir / RUN_REPORT_MD
    run_dir.mkdir(parents=True, exist_ok=True)
    write_text(json_path, dump_json(document))
    write_text(md_path, render_markdown(document))
    return json_path, md_path


def read_run_report(run_dir: Path) -> dict[str, Any]:
    path = run_dir / RUN_REPORT
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise ValueError(f"{path} is not a converter run report")
    return document


def append_run_index(root: Path, document: dict[str, Any]) -> Path:
    """Append one row per run to ``<output_root>/runs.csv`` (semicolon-separated, UTF-8 BOM for Excel)."""
    run = document["run"]
    conversion = document.get("conversion", {})
    counts = document.get("validation", {}).get("counts", {})
    row = {
        "started_at": run["started_at"],
        "name": run["name"],
        "folder": run["folder"],
        "output_type": run["output_type"],
        "exit_code": run["exit_code"],
        "exit_status": run["exit_status"],
        "artifacts": len(conversion.get("artifacts", [])),
        "manual_review": len(conversion.get("manual_review", [])),
        "invalid": len(conversion.get("invalid", [])),
        "validation_passed": counts.get("passed", 0),
        "validation_failed": counts.get("failed", 0),
        "validation_errors": counts.get("error", 0) + counts.get("timeout", 0),
        "duration_seconds": run["duration_seconds"],
    }
    path = root / RUNS_INDEX
    new = not path.exists()
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=INDEX_COLUMNS, delimiter=";", lineterminator="\r\n")
    if new:
        writer.writeheader()
    writer.writerow(row)
    root.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8-sig" if new else "utf-8", newline="") as handle:
        handle.write(buffer.getvalue())
    return path


# --- Markdown ------------------------------------------------------------------------------------
def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines.extend("| " + " | ".join(_cell(value) for value in row) + " |" for row in rows)
    return lines


def _overall(document: dict[str, Any]) -> str:
    run = document["run"]
    code = ExitCode(run["exit_code"])
    validation = document.get("validation", {})
    if code is ExitCode.SUCCESS:
        verdict = "✅ Success"
    elif code is ExitCode.VALIDATION_FAILED:
        verdict = "❌ Validation failed"
    elif code is ExitCode.PARTIAL_MANUAL_ACTIONS:
        verdict = "🟡 Converted, manual review needed"
    else:
        verdict = f"❌ {code.name.replace('_', ' ').capitalize()}"
    if validation.get("results") and not validation_failed(validation) and code is not ExitCode.SUCCESS:
        verdict += " (all validations passed)"
    return verdict


def render_markdown(document: dict[str, Any]) -> str:
    run = document["run"]
    inputs = document.get("inputs", {})
    conversion = document.get("conversion", {})
    validation = document.get("validation", {})
    lines = [
        f"# Run report: {run['name']}",
        "",
        f"**Result:** {_overall(document)} — exit code {run['exit_code']} ({run['exit_status']})",
        "",
        *_table(
            ["", ""],
            [
                ["Folder", f"`{run['folder']}`"],
                ["Output type", run["output_type"]],
                ["Started", run["started_at"]],
                ["Duration", f"{run['duration_seconds']} s"],
                ["Converter version", run["converter_version"]],
                ["Input", f"`{inputs.get('input')}`"],
                ["Config", f"`{inputs['config']}`" if inputs.get("config") else "—"],
            ],
        ),
        "",
        "## Conversion",
        "",
        *_table(["Count", "Value"], [[key, str(value)] for key, value in conversion.get("counts", {}).items()]),
        "",
    ]

    results = validation.get("results", [])
    step_names = [step["name"] for step in validation.get("steps", [])]
    by_artifact: dict[str, dict[str, dict[str, Any]]] = {}
    for result in results:
        by_artifact.setdefault(result["artifact"], {})[result["step"]] = result

    artifacts = conversion.get("artifacts", [])
    if artifacts:
        lines += [f"## Artifacts ({len(artifacts)})", ""]
        rows = []
        for artifact in artifacts:
            row = [artifact["name"], artifact["category"], artifact["status"], f"`{artifact['path']}`"]
            for step in step_names:
                outcome = by_artifact.get(artifact["path"], {}).get(step)
                row.append(f"{_ICONS[outcome['status']]} [{outcome['status']}]({outcome['log']})" if outcome else "—")
            rows.append(row)
        lines += [*_table(["Name", "Type", "Status", "Path", *step_names], rows), ""]

    lines += ["## Validation", ""]
    if not validation.get("enabled", False):
        lines += ["Validation was disabled for this run.", ""]
    elif not validation.get("steps"):
        lines += ["No validation steps are configured (see `validation.steps` in the config).", ""]
    else:
        counts = validation.get("counts", {})
        lines += [
            " · ".join(f"{_ICONS[status]} {counts.get(status, 0)} {status}" for status in STATUSES),
            "",
            *_table(
                ["Step", "Applies to", "Command"],
                [[s["name"], s["applies_to"], f"`{' '.join(s['command'])}`"] for s in validation["steps"]],
            ),
            "",
        ]
        run_level = [result for result in results if result["artifact"] == "."]
        problems = [result for result in results if result["status"] != "passed"]
        for result in run_level:
            lines.append(
                f"- {_ICONS[result['status']]} **{result['step']}** (run): [{result['status']}]({result['log']})"
            )
        if run_level:
            lines.append("")
        if problems:
            lines += [f"### Problems ({len(problems)})", ""]
            for result in problems[:MAX_LISTED]:
                code = "" if result["returncode"] is None else f", exit {result['returncode']}"
                lines.append(
                    f"- {_ICONS[result['status']]} **{result['step']}** · `{result['artifact']}`{code} — "
                    f"{result['summary'] or 'no output'} ([log]({result['log']}))"
                )
            if len(problems) > MAX_LISTED:
                lines.append(f"- … and {len(problems) - MAX_LISTED} more (see `run.json`)")
            lines.append("")

    manual = conversion.get("manual_review", [])
    if manual:
        lines += [f"## Manual review ({len(manual)})", ""]
        lines += [f"- `{item['key']}`: {item['reason']}" for item in manual[:MAX_LISTED]]
        if len(manual) > MAX_LISTED:
            lines.append(f"- … and {len(manual) - MAX_LISTED} more (see `run.json`)")
        lines.append("")
    invalid = conversion.get("invalid", [])
    if invalid:
        lines += [f"## Invalid inputs ({len(invalid)})", ""]
        lines += [f"- `{item['source']}`: {item['reason']}" for item in invalid[:MAX_LISTED]]
        lines.append("")

    reports = conversion.get("reports", [])
    lines += ["## Files", "", "- [`run.json`](run.json): this report as JSON"]
    if inputs.get("config"):
        lines.append("- [`config.json`](config.json): the config used for this run")
    lines += [f"- [`{path}`]({path})" for path in reports]
    if results:
        lines.append("- `validation/`: full output of every validation command")
    return "\n".join(lines) + "\n"
