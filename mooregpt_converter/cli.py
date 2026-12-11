"""Command-line interface: ``python -m mooregpt_converter convert|validate|deploy``."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from mooregpt_converter import __version__
from mooregpt_converter.config import ConfigError, Settings
from mooregpt_converter.deployment import (
    ADAPTERS,
    DeploymentAdapter,
    DeploymentError,
    FileBundleAdapter,
    NoOpAdapter,
    load_bundles,
)
from mooregpt_converter.exit_codes import ExitCode, most_severe
from mooregpt_converter.exporters.files import OutputError
from mooregpt_converter.exporters.registry import OUTPUT_TYPES
from mooregpt_converter.inputs.parser import SUPPORTED_FORMATS, InputError
from mooregpt_converter.migration.selection.usage import PRIORITIES, SelectionCriteria
from mooregpt_converter.models import Complexity, Readiness
from mooregpt_converter.runs.config import load_run_config
from mooregpt_converter.runs.layout import CONFIG_SNAPSHOT
from mooregpt_converter.runs.runner import ConvertRequest, revalidate, run_convert

logger = logging.getLogger("mooregpt_converter")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mooregpt_converter",
        description="Convert MooreGPT/OpenWebUI exports to a selected Microsoft Copilot output format.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    convert = sub.add_parser(
        "convert",
        help="Convert MooreGPT export file(s) into a new run folder.",
        description=(
            "Each run is written to its own folder <output-root>/<timestamp>_<name>/ with run.json, "
            "REPORT.md and the results of the configured validation steps."
        ),
    )
    convert.add_argument("--config", type=Path, help="Run config file (e.g. config/migration.json).")
    convert.add_argument("--selection-config", dest="config", type=Path, help="Deprecated alias of --config.")
    convert.add_argument("--input", type=Path, help="Export file or directory (default: run.input from --config).")
    convert.add_argument("--run-name", help="Name used in the run folder (default: run.name or the output type).")
    convert.add_argument(
        "--output-root", type=Path, help="Folder that holds the run folders (default: run.output_root or ./output)."
    )
    convert.add_argument("--output", type=Path, help="Write into exactly this folder instead of a new run folder.")
    convert.add_argument("--no-validate", action="store_true", help="Skip the configured validation steps.")
    convert.add_argument("--dry-run", action="store_true", help="Convert and report, but write nothing.")
    convert.add_argument("--force", action="store_true", help="Overwrite existing output for these agents.")
    convert.add_argument("--format", default="auto", choices=SUPPORTED_FORMATS, help="Input format (JSON only).")
    convert.add_argument("--strict", action="store_true", help="Unknown fields and invalid inputs are errors.")
    convert.add_argument("--verbose", "-v", action="store_true", help="Debug logging (never logs prompt text).")
    convert.add_argument("--usage-file", type=Path, help="CSV export of AgentMigratieTabel (usage/priority).")
    convert.add_argument(
        "--output-type",
        choices=OUTPUT_TYPES,
        help="Output format (default: run.output_type from --config, else copilot-studio).",
    )
    convert.add_argument(
        "--m365-manifest-version",
        help="Teams app manifest version for m365 output; overrides the config value.",
    )
    convert.add_argument("--agent-id", action="append", default=[], help="Only this agent ID (repeatable).")
    convert.add_argument("--priority", action="append", default=[], choices=PRIORITIES, help="Only P1/P2/P3.")
    convert.add_argument(
        "--complexity", action="append", default=[], choices=[c.value for c in Complexity], help="Only this class."
    )
    convert.add_argument("--active-only", action="store_true", help="Only agents used in the last 30 days.")

    validate = sub.add_parser("validate", help="Re-run the configured validation steps on an existing run folder.")
    validate.add_argument("--run", required=True, type=Path, help="Run folder (contains run.json).")
    validate.add_argument(
        "--config", type=Path, help="Config with validation steps (default: the run's own config.json snapshot)."
    )
    validate.add_argument("--step", action="append", default=[], help="Only this step name (repeatable).")
    validate.add_argument("--verbose", "-v", action="store_true", help="Debug logging.")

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
    return parser


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )


def cmd_convert(args: argparse.Namespace, settings: Settings) -> ExitCode:
    criteria = SelectionCriteria(
        agent_ids=frozenset(args.agent_id),
        priorities=frozenset(args.priority),
        complexities=frozenset(Complexity(c) for c in args.complexity),
        active_only=args.active_only,
    )
    request = ConvertRequest(
        config=load_run_config(args.config, settings.max_input_bytes, OUTPUT_TYPES),
        input_path=args.input,
        output_dir=args.output,
        output_root=args.output_root,
        run_name=args.run_name,
        output_type=args.output_type,
        validate=not args.no_validate,
        input_format=args.format,
        dry_run=args.dry_run,
        force=args.force,
        strict=args.strict,
        criteria=criteria,
        usage_file=args.usage_file,
        m365_manifest_version=args.m365_manifest_version,
    )
    return run_convert(request, settings)


def cmd_validate(args: argparse.Namespace, settings: Settings) -> ExitCode:
    config_path = args.config or args.run / CONFIG_SNAPSHOT
    config = load_run_config(config_path, settings.max_input_bytes, OUTPUT_TYPES)
    return revalidate(args.run, config, frozenset(args.step))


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
        if args.command == "convert":
            return int(cmd_convert(args, settings))
        if args.command == "validate":
            return int(cmd_validate(args, settings))
        return int(cmd_deploy(args, settings))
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
