"""Copilot Studio output handler."""

from __future__ import annotations

import logging

from mooregpt_converter.config import Settings
from mooregpt_converter.exit_codes import ExitCode
from mooregpt_converter.migration.pipeline import RunOptions, RunResult, run

logger = logging.getLogger(__name__)


class CopilotStudioOutputHandler:
    """Run the shared conversion pipeline and write Copilot Studio hand-off files."""

    output_type = "copilot-studio"

    def run(self, options: RunOptions, settings: Settings) -> ExitCode:
        result = run(options, settings)
        self._print_result(result, options.dry_run)
        return result.exit_code

    @staticmethod
    def _print_result(result: RunResult, dry_run: bool) -> None:
        if dry_run:
            print("DRY RUN - no files were written.")
        for agent in result.agents:
            print(f"{agent.readiness:<20} {agent.complexity:<15} {agent.slug}")
        for source, reason in result.invalid:
            print(f"invalid              {source}: {reason}")
        for agent_id, reason in result.excluded:
            logger.debug("Excluded %s: %s", agent_id, reason)
        if result.conflicts:
            print(f"Existing output would require --force: {', '.join(result.conflicts)}")
        print(
            f"Total: {len(result.agents)} converted, {len(result.excluded)} excluded, "
            f"{len(result.invalid)} invalid. Exit code {int(result.exit_code)} ({result.exit_code.name})."
        )
