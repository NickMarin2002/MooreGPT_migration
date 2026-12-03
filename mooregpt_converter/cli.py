"""Command-line interface: ``python -m mooregpt_converter <command>`` (see ``--help``)."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from mooregpt_converter import __version__
from mooregpt_converter.archive import archive as archive_agents
from mooregpt_converter.archive_validate import (
    find_agent,
    load_manifest,
    load_original_record,
    validate_archive,
    verify_agent,
)
from mooregpt_converter.config import ConfigError, Settings
from mooregpt_converter.deploy import (
    ADAPTERS,
    DeploymentAdapter,
    DeploymentError,
    FileBundleAdapter,
    NoOpAdapter,
    load_bundles,
)
from mooregpt_converter.exit_codes import ExitCode, most_severe
from mooregpt_converter.models import Complexity, Readiness
from mooregpt_converter.parsing import SUPPORTED_FORMATS, InputError
from mooregpt_converter.pipeline import RunOptions, RunResult, conversion_timestamp, run, run_records
from mooregpt_converter.sharepoint import plan_upload
from mooregpt_converter.usage import PRIORITIES, SelectionCriteria
from mooregpt_converter.writer import OutputError

logger = logging.getLogger("mooregpt_converter")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mooregpt_converter",
        description="Convert MooreGPT agent exports into a Copilot Studio migration format.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    convert = sub.add_parser("convert", help="Convert MooreGPT export file(s).")
    convert.add_argument("--input", required=True, type=Path, help="Export file or directory with *.json exports.")
    convert.add_argument("--output", required=True, type=Path, help="Output directory.")
    convert.add_argument("--dry-run", action="store_true", help="Convert and report, but write nothing.")
    convert.add_argument("--force", action="store_true", help="Overwrite existing output for these agents.")
    convert.add_argument("--format", default="auto", choices=SUPPORTED_FORMATS, help="Input format (JSON only).")
    convert.add_argument("--strict", action="store_true", help="Unknown fields and invalid inputs are errors.")
    convert.add_argument("--verbose", "-v", action="store_true", help="Debug logging (never logs prompt text).")
    convert.add_argument("--usage-file", type=Path, help="CSV export of AgentMigratieTabel (usage/priority).")
    convert.add_argument("--agent-id", action="append", default=[], help="Only this agent ID (repeatable).")
    convert.add_argument("--priority", action="append", default=[], choices=PRIORITIES, help="Only P1/P2/P3.")
    convert.add_argument(
        "--complexity", action="append", default=[], choices=[c.value for c in Complexity], help="Only this class."
    )
    convert.add_argument("--active-only", action="store_true", help="Only agents used in the last 30 days.")

    deploy = sub.add_parser("deploy", help="Hand converted agents to a deployment adapter.")
    deploy.add_argument("--input", required=True, type=Path, help="Output directory of 'convert'.")
    deploy.add_argument("--adapter", choices=ADAPTERS, help="Adapter (default: COPILOT_DEPLOY_ADAPTER or noop).")
    deploy.add_argument("--target", type=Path, help="Staging directory for the 'file' adapter.")
    deploy.add_argument(
        "--include-manual-review", action="store_true", help="Also stage agents with open manual actions."
    )
    deploy.add_argument("--dry-run", action="store_true", help="Show what would happen.")
    deploy.add_argument("--force", action="store_true", help="Overwrite existing staged agents.")
    deploy.add_argument("--verbose", "-v", action="store_true", help="Debug logging.")

    archive = sub.add_parser("archive", help="Archive ALL agents (incl. inactive) with checksums.")
    archive.add_argument("--input", required=True, type=Path, help="Export file or directory with *.json exports.")
    archive.add_argument("--output", required=True, type=Path, help="Archive directory (outside the input).")
    archive.add_argument("--usage-file", type=Path, help="CSV export of AgentMigratieTabel (usage columns).")
    archive.add_argument("--force", action="store_true", help="Replace a previous archive in --output.")
    archive.add_argument("--verbose", "-v", action="store_true", help="Debug logging (never logs prompt text).")

    validate = sub.add_parser("validate-archive", help="Verify all checksums and counts of an archive.")
    validate.add_argument("--archive", required=True, type=Path, help="Archive directory.")
    validate.add_argument("--verbose", "-v", action="store_true", help="Debug logging.")

    prepare = sub.add_parser("prepare-migration", help="Verify one archived agent and run the converter on it.")
    prepare.add_argument("--archive", required=True, type=Path, help="Archive directory.")
    prepare.add_argument("--agent-id", required=True, help="Agent ID (or noid-... archive key).")
    prepare.add_argument("--output", required=True, type=Path, help="Converted output directory (outside the archive).")
    prepare.add_argument("--usage-file", type=Path, help="CSV export of AgentMigratieTabel (usage/priority).")
    prepare.add_argument("--dry-run", action="store_true", help="Convert and report, but write nothing.")
    prepare.add_argument("--force", action="store_true", help="Overwrite existing output for this agent.")
    prepare.add_argument("--verbose", "-v", action="store_true", help="Debug logging.")

    upload = sub.add_parser("sharepoint-upload", help="Show where archive files would go in SharePoint (dry-run).")
    upload.add_argument("--archive", required=True, type=Path, help="Archive directory.")
    upload.add_argument("--dry-run", action="store_true", help="Required: only a dry-run is implemented.")
    upload.add_argument("--verbose", "-v", action="store_true", help="Debug logging.")
    return parser


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )


def _print_convert_result(result: RunResult, dry_run: bool) -> None:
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


def cmd_convert(args: argparse.Namespace, settings: Settings) -> ExitCode:
    criteria = SelectionCriteria(
        agent_ids=frozenset(args.agent_id),
        priorities=frozenset(args.priority),
        complexities=frozenset(Complexity(c) for c in args.complexity),
        active_only=args.active_only,
    )
    options = RunOptions(
        input_path=args.input,
        output_dir=args.output,
        input_format=args.format,
        dry_run=args.dry_run,
        force=args.force,
        strict=args.strict,
        criteria=criteria,
        usage_file=args.usage_file,
    )
    result = run(options, settings)
    _print_convert_result(result, args.dry_run)
    return result.exit_code


def _make_adapter(args: argparse.Namespace, settings: Settings) -> DeploymentAdapter:
    name = args.adapter or settings.deploy_adapter
    if name == "noop":
        return NoOpAdapter()
    if name == "file":
        if args.target is None:
            raise DeploymentError("The 'file' adapter requires --target")
        return FileBundleAdapter(args.target, force=args.force)
    raise DeploymentError(f"Unknown deployment adapter {name!r}; available: {', '.join(ADAPTERS)}")


def cmd_deploy(args: argparse.Namespace, settings: Settings) -> ExitCode:
    adapter = _make_adapter(args, settings)
    allowed = {Readiness.READY} | ({Readiness.NEEDS_MANUAL_REVIEW} if args.include_manual_review else set())
    codes: list[ExitCode] = []
    for bundle in load_bundles(args.input):
        if bundle.readiness not in allowed:
            code = (
                ExitCode.DEPLOYMENT_BLOCKED
                if bundle.readiness is Readiness.BLOCKED
                else ExitCode.PARTIAL_MANUAL_ACTIONS
            )
            codes.append(code)
            print(f"skipped              {bundle.slug} ({bundle.readiness})")
            continue
        result = adapter.deploy(bundle, args.dry_run)
        print(f"{result.status:<20} {result.slug}: {result.message}")
    if isinstance(adapter, FileBundleAdapter):
        adapter.finish(args.dry_run)
    return most_severe(codes)


def cmd_archive(args: argparse.Namespace, settings: Settings) -> ExitCode:
    result = archive_agents(args.input, args.output, settings, usage_file=args.usage_file, force=args.force)
    report = result.report
    for failure in report["failures"]:
        print(f"failed               {failure['kind']} {failure['name']}: {failure['reason']}")
    print(
        f"Records: {report['total_records']}, unique agents: {report['unique_agents']}, "
        f"variants: {report['variants']}, identical duplicates: {report['identical_duplicate_records']}, "
        f"missing ids: {len(report['missing_ids'])}."
    )
    for problem in result.validation_problems:
        print(f"problem              {problem}")
    if result.promoted:
        print(f"Archive written to {result.location}.")
    else:
        print(f"New archive NOT promoted; the previous archive is unchanged. New archive left in {result.location}.")
    if result.backup is not None:
        print(f"Previous archive kept as {result.backup} (not deleted automatically).")
    print(
        f"Archived {report['archived_agents']} of {report['expected_agents']} expected agent(s); "
        f"failed: {report['failed']}. Exit code {int(result.exit_code)} ({result.exit_code.name})."
    )
    return result.exit_code


def cmd_validate_archive(args: argparse.Namespace, settings: Settings) -> ExitCode:
    check = validate_archive(args.archive)
    for problem in check.problems:
        print(f"problem              {problem}")
    status = "OK" if check.ok else f"{len(check.problems)} problem(s)"
    print(f"Checked {check.agents_checked} agent(s): {status}.")
    return ExitCode.SUCCESS if check.ok else ExitCode.ARCHIVE_INCOMPLETE


def cmd_prepare_migration(args: argparse.Namespace, settings: Settings) -> ExitCode:
    if args.output.resolve().is_relative_to(args.archive.resolve()):
        raise OutputError("Output directory must not be inside the archive")
    row = find_agent(load_manifest(args.archive), args.agent_id)
    problems = verify_agent(args.archive, row)
    if problems:
        for problem in problems:
            print(f"problem              {problem}")
        print("Archive verification failed; nothing was converted.")
        return ExitCode.ARCHIVE_INCOMPLETE
    record = load_original_record(args.archive, row)
    options = RunOptions(
        input_path=args.archive,
        output_dir=args.output,
        dry_run=args.dry_run,
        force=args.force,
        usage_file=args.usage_file,
    )
    result = run_records([record], [], options, settings, conversion_timestamp())
    _print_convert_result(result, args.dry_run)
    return result.exit_code


def cmd_sharepoint_upload(args: argparse.Namespace, settings: Settings) -> ExitCode:
    if not args.dry_run:
        raise DeploymentError("A real SharePoint upload is not implemented; use --dry-run (see docs/SHAREPOINT.md)")
    plan = plan_upload(args.archive, settings)
    print("DRY RUN - nothing is uploaded.")
    print(f"Site:     {plan.site_url or '<SHAREPOINT_SITE_URL not set>'}")
    print(f"Library:  {plan.library}")
    print(f"Folder:   {plan.folder}")
    for item in plan.items:
        print(f"{item.local} -> {item.remote} ({item.size} bytes)")
    for issue in plan.issues:
        print(f"problem              {issue}")
    print(f"Total: {len(plan.items)} file(s), {plan.total_bytes} bytes. Run validate-archive before uploading.")
    codes: list[ExitCode] = [] if plan.archive_complete else [ExitCode.ARCHIVE_INCOMPLETE]
    if not plan.archive_complete:
        print("The archive run was not successful (see archive-run-report.json); do not upload it.")
    if plan.issues:
        codes.append(ExitCode.INVALID_INPUT)
    return most_severe(codes)


COMMANDS = {
    "convert": cmd_convert,
    "deploy": cmd_deploy,
    "archive": cmd_archive,
    "validate-archive": cmd_validate_archive,
    "prepare-migration": cmd_prepare_migration,
    "sharepoint-upload": cmd_sharepoint_upload,
}


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; returns the process exit code."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse exits with 2 on usage errors, 0 on --help/--version
        return int(exc.code or 0)
    _configure_logging(args.verbose)
    try:
        settings = Settings.from_env()
        return int(COMMANDS[args.command](args, settings))
    except (InputError, ConfigError) as exc:
        logger.error("%s", exc)
        return int(ExitCode.INVALID_INPUT)
    except (OutputError, DeploymentError) as exc:
        logger.error("%s", exc)
        return int(ExitCode.GENERAL_ERROR)
    except OSError as exc:
        logger.error("File system error: %s", exc.strerror or exc)
        return int(ExitCode.GENERAL_ERROR)
    except Exception:  # last resort: report and use the general error code
        logger.exception("Unexpected error")
        return int(ExitCode.GENERAL_ERROR)
