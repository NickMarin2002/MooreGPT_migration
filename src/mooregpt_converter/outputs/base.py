"""Shared contract implemented by each conversion output handler."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from mooregpt_converter.config import Settings
    from mooregpt_converter.exit_codes import ExitCode
    from mooregpt_converter.migration.pipeline import RunOptions


class OutputHandler(Protocol):
    """A selectable output format for one conversion run."""

    output_type: str

    def run(self, options: RunOptions, settings: Settings) -> ExitCode:
        """Convert shared input models and write this output format."""
        ...
