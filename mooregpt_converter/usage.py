"""Optional usage metadata and agent selection.

Usage data is not part of the MooreGPT export. It can be supplied as a CSV export of the
``AgentMigratieTabel`` table (sheet "Migratie Master") of the migration master workbook. The
converter never opens or modifies the workbook itself.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from mooregpt_converter.models import Complexity, ConvertedAgent, UsageFilterStatus, UsageInfo
from mooregpt_converter.parsing import InputError

COL_AGENT_ID = "Agent ID"
COL_LAST_USED = "Laatst gebruikt"
COL_RUNS_30D = "Runs 30d"
COL_UNIQUE_USERS_30D = "Unieke gebruikers 30d"
COL_DAYS_SINCE = "Dagen sinds gebruik"
COL_ACTIVE_30D = "Actief laatste 30d?"
COL_PRIORITY = "Prioriteit"

PRIORITIES: tuple[str, ...] = ("P1", "P2", "P3")
_TRUE = frozenset({"ja", "yes", "true", "waar", "1", "x", "y", "j"})
_FALSE = frozenset({"nee", "no", "false", "onwaar", "0", "n"})
_HEADER_SEARCH_ROWS = 10


@dataclass(frozen=True)
class SelectionCriteria:
    """Agent selection options from the CLI. Empty collections mean "no filter"."""

    agent_ids: frozenset[str] = frozenset()
    priorities: frozenset[str] = frozenset()
    complexities: frozenset[Complexity] = frozenset()
    active_only: bool = False

    @property
    def uses_usage_data(self) -> bool:
        return self.active_only or bool(self.priorities)


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise InputError("usage file: unsupported text encoding (use UTF-8)")


def _parse_int(value: str) -> int | None:
    cleaned = value.strip().replace(".", "").replace(" ", "")
    return int(cleaned) if re.fullmatch(r"-?\d+", cleaned) else None


def _parse_bool(value: str) -> bool | None:
    lowered = value.strip().lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    return None


def _parse_priority(value: str) -> str | None:
    match = re.search(r"\bP\s*([1-3])\b", value.upper())
    return f"P{match.group(1)}" if match else None


def _usage_from_row(row: dict[str, str]) -> UsageInfo:
    days = _parse_int(row.get(COL_DAYS_SINCE, ""))
    runs = _parse_int(row.get(COL_RUNS_30D, ""))
    active = _parse_bool(row.get(COL_ACTIVE_30D, ""))
    if active is None and days is not None:
        active = days <= 30
    if active is None and runs is not None:
        active = runs > 0
    return UsageInfo(
        agent_id=row[COL_AGENT_ID].strip(),
        active_30d=active,
        priority=_parse_priority(row.get(COL_PRIORITY, "")),
        runs_30d=runs,
        days_since_use=days,
        last_used=row.get(COL_LAST_USED, "").strip() or None,
        unique_users_30d=_parse_int(row.get(COL_UNIQUE_USERS_30D, "")),
    )


def load_usage_csv(path: Path, max_bytes: int) -> dict[str, UsageInfo]:
    """Load usage metadata keyed by agent ID from a CSV export of the migration master table."""
    if not path.is_file():
        raise InputError(f"usage file not found: {path}")
    if path.stat().st_size > max_bytes:
        raise InputError(f"usage file {path.name} exceeds {max_bytes} bytes")
    text = _decode(path.read_bytes())
    lines = text.splitlines()
    header_index = next((i for i, line in enumerate(lines[:_HEADER_SEARCH_ROWS]) if COL_AGENT_ID in line), None)
    if header_index is None:
        raise InputError(f"usage file {path.name}: no header row with column '{COL_AGENT_ID}'")
    body = "\n".join(lines[header_index:])
    try:
        dialect = csv.Sniffer().sniff(lines[header_index], delimiters=";,\t")
    except csv.Error as exc:
        raise InputError(f"usage file {path.name}: cannot detect the delimiter") from exc
    reader = csv.DictReader(io.StringIO(body), dialect=dialect)
    usage: dict[str, UsageInfo] = {}
    for row in reader:
        clean = {(k or "").strip(): (v or "") for k, v in row.items() if isinstance(v, str)}
        if clean.get(COL_AGENT_ID, "").strip():
            info = _usage_from_row(clean)
            usage[info.agent_id] = info
    return usage


def apply_selection(
    agents: Iterable[ConvertedAgent],
    criteria: SelectionCriteria,
    usage: dict[str, UsageInfo] | None,
) -> tuple[list[ConvertedAgent], list[tuple[str, str]]]:
    """Filter agents. Returns (selected, excluded as (agent_id, reason)).

    Agents without usage information are *kept* when a usage filter is active, with
    ``usage_filter_status = unknown``, so that no configuration is silently skipped.
    """
    selected: list[ConvertedAgent] = []
    excluded: list[tuple[str, str]] = []
    for agent in agents:
        agent.usage = (usage or {}).get(agent.source_agent_id)
        reason = _exclusion_reason(agent, criteria)
        if reason is not None:
            excluded.append((agent.source_agent_id, reason))
            continue
        selected.append(agent)
    return selected, excluded


def _exclusion_reason(agent: ConvertedAgent, criteria: SelectionCriteria) -> str | None:
    if criteria.agent_ids and agent.source_agent_id not in criteria.agent_ids:
        return "agent_id not selected"
    if criteria.complexities and agent.complexity not in criteria.complexities:
        return f"complexity {agent.complexity} not selected"
    if not criteria.uses_usage_data:
        agent.usage_filter_status = UsageFilterStatus.NOT_APPLIED
        return None
    info = agent.usage
    unknown = info is None
    if info is not None and criteria.active_only:
        if info.active_30d is None:
            unknown = True
        elif not info.active_30d:
            return "not used in the last 30 days"
    if info is not None and criteria.priorities:
        if info.priority is None:
            unknown = True
        elif info.priority not in criteria.priorities:
            return f"priority {info.priority} not selected"
    agent.usage_filter_status = UsageFilterStatus.UNKNOWN if unknown else UsageFilterStatus.MATCHED
    if unknown:
        agent.warn("usage_unknown", "Usage metadata is missing; agent converted without usage filtering.")
    return None
