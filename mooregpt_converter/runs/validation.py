"""Run configured external validation commands (e.g. ``wiqd plugin validate``) against run artifacts.

Commands come from the user's own config file and run without a shell, one artifact at a time.
Each invocation's full output goes to ``validation/<step>/<artifact>.log`` inside the run folder.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mooregpt_converter.exporters.copilot_studio.writer import AGENT_FILES
from mooregpt_converter.exporters.files import slugify, write_text
from mooregpt_converter.exporters.m365_declarative_agent.handler import PACKAGES_DIR
from mooregpt_converter.runs.config import ValidationStep
from mooregpt_converter.runs.layout import VALIDATION_DIR

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
STATUSES = ("passed", "failed", "error", "timeout")


@dataclass(frozen=True)
class ValidationOutcome:
    """Result of one step against one artifact."""

    step: str
    artifact: str  # path relative to the run folder ("." for run-level steps)
    status: str  # passed | failed | error | timeout
    returncode: int | None
    duration_seconds: float
    log: str  # path relative to the run folder
    command: tuple[str, ...]
    summary: str

    def to_dict(self) -> dict[str, object]:
        return {
            "step": self.step,
            "artifact": self.artifact,
            "status": self.status,
            "returncode": self.returncode,
            "duration_seconds": self.duration_seconds,
            "log": self.log,
            "command": list(self.command),
            "summary": self.summary,
        }


def discover_artifacts(run_dir: Path, applies_to: str) -> list[Path]:
    """Artifacts of a kind in a run folder: package ZIPs, agent folders, or the run folder itself."""
    if applies_to == "run":
        return [run_dir]
    if applies_to == "package":
        return sorted((run_dir / PACKAGES_DIR).glob("*.zip"))
    return sorted(
        path
        for path in run_dir.iterdir()
        if path.is_dir() and not path.name.startswith(".") and all((path / name).is_file() for name in AGENT_FILES)
    )


def _display_path(path: Path, cwd: Path) -> str:
    """Path as passed to the command: relative to the working directory when possible."""
    try:
        return str(path.resolve().relative_to(cwd.resolve()))
    except ValueError:
        return str(path.resolve())


def _summary_line(text: str) -> str:
    lines = [line.strip() for line in _ANSI.sub("", text).splitlines() if line.strip()]
    return lines[-1][:300] if lines else ""


def _run_one(step: ValidationStep, artifact: Path, run_dir: Path, output_type: str, cwd: Path) -> ValidationOutcome:
    values = {
        "artifact": _display_path(artifact, cwd),
        "artifact_name": artifact.name,
        "run_dir": _display_path(run_dir, cwd),
        "output_type": output_type,
    }
    command = tuple(part.format(**values) for part in step.command)
    relative = "." if artifact == run_dir else artifact.relative_to(run_dir).as_posix()
    log_name = f"{slugify(artifact.stem if artifact != run_dir else 'run', 120) or 'artifact'}.log"
    log_path = run_dir / VALIDATION_DIR / (slugify(step.name) or "step") / log_name
    log_path.parent.mkdir(parents=True, exist_ok=True)

    executable = shutil.which(command[0])
    started = time.monotonic()
    returncode: int | None = None
    stdout = stderr = ""
    if executable is None:
        status, stderr = "error", f"Command not found: {command[0]}"
    else:
        env = {**os.environ, "NO_COLOR": "1"}
        try:
            completed = subprocess.run(  # noqa: S603 - command comes from the user's own config file
                [executable, *command[1:]],
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=step.timeout_seconds,
                env=env,
                check=False,
            )
            returncode = completed.returncode
            stdout, stderr = completed.stdout, completed.stderr
            status = "passed" if returncode == 0 else "failed"
        except subprocess.TimeoutExpired as exc:
            status = "timeout"
            stdout = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = f"Timed out after {step.timeout_seconds} s"
        except OSError as exc:
            status, stderr = "error", f"Could not start {command[0]}: {exc}"
    duration = round(time.monotonic() - started, 2)

    write_text(
        log_path,
        f"step:       {step.name}\n"
        f"artifact:   {relative}\n"
        f"command:    {' '.join(command)}\n"
        f"cwd:        {cwd}\n"
        f"status:     {status}\n"
        f"returncode: {returncode}\n"
        f"duration:   {duration} s\n"
        f"\n----- stdout -----\n{_ANSI.sub('', stdout)}\n----- stderr -----\n{_ANSI.sub('', stderr)}\n",
    )
    return ValidationOutcome(
        step=step.name,
        artifact=relative,
        status=status,
        returncode=returncode,
        duration_seconds=duration,
        log=log_path.relative_to(run_dir).as_posix(),
        command=command,
        summary=_summary_line(stderr) if status != "passed" and stderr.strip() else _summary_line(stdout),
    )


def run_validation(
    run_dir: Path,
    steps: tuple[ValidationStep, ...],
    output_type: str,
    cwd: Path | None = None,
    echo: Callable[[str], None] = print,
) -> list[ValidationOutcome]:
    """Run every applicable step against every matching artifact, in order."""
    working_dir = cwd or Path.cwd()
    outcomes: list[ValidationOutcome] = []
    for step in steps:
        if not step.applies(output_type):
            continue
        artifacts = discover_artifacts(run_dir, step.applies_to)
        echo(f"Validation '{step.name}': {len(artifacts)} {step.applies_to}(s)")
        for index, artifact in enumerate(artifacts, start=1):
            outcome = _run_one(step, artifact, run_dir, output_type, working_dir)
            echo(f"  [{index}/{len(artifacts)}] {outcome.status:<8} {outcome.artifact} ({outcome.duration_seconds} s)")
            outcomes.append(outcome)
    return outcomes


def validation_counts(outcomes: list[ValidationOutcome]) -> dict[str, int]:
    return {status: sum(o.status == status for o in outcomes) for status in STATUSES}
