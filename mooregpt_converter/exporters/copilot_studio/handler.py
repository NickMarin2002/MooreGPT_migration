"""Copilot Studio exporter: one hand-off folder per agent plus a run summary."""

from __future__ import annotations

import logging

from mooregpt_converter.config import Settings
from mooregpt_converter.exit_codes import ExitCode, most_severe
from mooregpt_converter.exporters.base import ExportedArtifact, ExportResult
from mooregpt_converter.exporters.copilot_studio.writer import SUMMARY_FILES, assign_slugs, find_conflicts, write_all
from mooregpt_converter.exporters.files import check_output_dir
from mooregpt_converter.migration.pipeline import RunOptions, exit_code_for, prepare
from mooregpt_converter.migration.selection.sampling import sampling_config_document
from mooregpt_converter.models import Readiness

logger = logging.getLogger(__name__)


class CopilotStudioExporter:
    """Run the shared conversion steps and write Copilot Studio hand-off files."""

    output_type = "copilot-studio"

    def export(self, options: RunOptions, settings: Settings) -> ExportResult:
        check_output_dir(options.input_path, options.output_dir)
        prepared = prepare(options, settings)
        selected = prepared.selected
        assign_slugs(selected)
        excluded = [
            *prepared.excluded,
            *prepared.unsupported,
            *((component.source_id or component.key, reason) for component, reason in prepared.sampling_excluded),
        ]
        codes = [exit_code_for(selected, prepared.invalid)]
        if prepared.unsupported:
            codes.append(ExitCode.PARTIAL_MANUAL_ACTIONS)
        exit_code = most_severe(codes)

        conflicts: list[str] = []
        if options.dry_run:
            conflicts = find_conflicts(options.output_dir, selected)
        else:
            write_all(
                options.output_dir,
                selected,
                prepared.timestamp,
                excluded,
                prepared.invalid,
                options.force,
                sampling_config_document(options.sampling),
            )

        manual_review = [*prepared.unsupported]
        manual_review.extend(
            (agent.source_agent_id, "; ".join(action.action for action in agent.pre_deployment_actions) or "review")
            for agent in selected
            if agent.readiness is not Readiness.READY
        )
        result = ExportResult(
            output_type=self.output_type,
            exit_code=exit_code,
            dry_run=options.dry_run,
            artifacts=[
                ExportedArtifact(
                    kind="agent",
                    key=agent.source_agent_id,
                    name=agent.name or agent.slug,
                    path=options.output_dir / agent.slug,
                    status=agent.readiness.value,
                    category=agent.complexity.value,
                    notes=tuple(issue.message for issue in [*agent.errors, *agent.warnings]),
                )
                for agent in selected
            ],
            counts={
                "converted": len(selected),
                "excluded": len(excluded),
                "invalid": len(prepared.invalid),
                **{readiness.value: sum(agent.readiness is readiness for agent in selected) for readiness in Readiness},
            },
            manual_review=manual_review,
            invalid=prepared.invalid,
            report_files=[options.output_dir / name for name in SUMMARY_FILES],
        )
        self._print(result, excluded, conflicts)
        return result

    @staticmethod
    def _print(result: ExportResult, excluded: list[tuple[str, str]], conflicts: list[str]) -> None:
        if result.dry_run:
            print("DRY RUN - no files were written.")
        for artifact in result.artifacts:
            print(f"{artifact.status:<20} {artifact.category:<15} {artifact.path.name}")
        for source, reason in result.invalid:
            print(f"invalid              {source}: {reason}")
        for agent_id, reason in excluded:
            logger.debug("Excluded %s: %s", agent_id, reason)
        if conflicts:
            print(f"Existing output would require --force: {', '.join(conflicts)}")
        print(
            f"Total: {len(result.artifacts)} converted, {len(excluded)} excluded, "
            f"{len(result.invalid)} invalid. Exit code {int(result.exit_code)} ({result.exit_code.name})."
        )
