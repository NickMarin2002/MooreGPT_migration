"""Contract shared by every exporter (one per ``--output-type``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from mooregpt_converter.config import Settings
    from mooregpt_converter.exit_codes import ExitCode
    from mooregpt_converter.migration.pipeline import RunOptions


@dataclass(frozen=True)
class ExportedArtifact:
    """One deliverable an exporter produced (or would produce in a dry run)."""

    kind: str  # "package" (a ZIP) or "agent" (a hand-off folder)
    key: str
    name: str
    path: Path
    status: str
    category: str = ""  # complexity class (Copilot Studio) or source component type (M365)
    notes: tuple[str, ...] = ()


@dataclass
class ExportResult:
    """Outcome of one exporter run, used for console output and the run report."""

    output_type: str
    exit_code: ExitCode
    dry_run: bool
    artifacts: list[ExportedArtifact] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    manual_review: list[tuple[str, str]] = field(default_factory=list)
    invalid: list[tuple[str, str]] = field(default_factory=list)
    report_files: list[Path] = field(default_factory=list)


class Exporter(Protocol):
    """A selectable output format for one conversion run."""

    output_type: str

    def export(self, options: RunOptions, settings: Settings) -> ExportResult:
        """Convert the shared input models and write this output format into ``options.output_dir``."""
        ...
