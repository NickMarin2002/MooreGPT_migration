"""Process exit codes used by the CLI."""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """Exit codes, ordered so that a higher ``severity`` wins when combining results."""

    SUCCESS = 0
    GENERAL_ERROR = 1
    INVALID_INPUT = 2
    PARTIAL_MANUAL_ACTIONS = 3
    DEPLOYMENT_BLOCKED = 4
    ARCHIVE_INCOMPLETE = 5  # archive count mismatch, write failure or checksum mismatch


# Most severe first. Used to combine per-agent outcomes into one process exit code.
_SEVERITY_ORDER: tuple[ExitCode, ...] = (
    ExitCode.GENERAL_ERROR,
    ExitCode.ARCHIVE_INCOMPLETE,
    ExitCode.INVALID_INPUT,
    ExitCode.DEPLOYMENT_BLOCKED,
    ExitCode.PARTIAL_MANUAL_ACTIONS,
    ExitCode.SUCCESS,
)


def most_severe(codes: list[ExitCode]) -> ExitCode:
    """Return the most severe exit code of ``codes`` (``SUCCESS`` for an empty list)."""
    for candidate in _SEVERITY_ORDER:
        if candidate in codes:
            return candidate
    return ExitCode.SUCCESS
