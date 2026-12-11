"""Where a run writes: ``<output_root>/<folder_name>/`` with a unique, sortable folder name."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from mooregpt_converter.exporters.files import slugify

RUN_REPORT = "run.json"
RUN_REPORT_MD = "REPORT.md"
CONFIG_SNAPSHOT = "config.json"
VALIDATION_DIR = "validation"
RUNS_INDEX = "runs.csv"
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def run_moment(env: Mapping[str, str] | None = None) -> datetime:
    """Local time of this run; honours ``SOURCE_DATE_EPOCH`` like the conversion timestamp."""
    source = os.environ if env is None else env
    epoch = source.get("SOURCE_DATE_EPOCH", "").strip()
    moment = datetime.fromtimestamp(int(epoch)) if epoch.isdigit() else datetime.now()
    return moment.astimezone().replace(microsecond=0)


def run_folder_name(template: str, moment: datetime, name: str, output_type: str) -> str:
    """Render ``template`` (e.g. ``{timestamp}_{name}``) into a filesystem-safe folder name."""
    rendered = template.format(
        timestamp=moment.strftime("%Y%m%d-%H%M%S"),
        date=moment.strftime("%Y-%m-%d"),
        time=moment.strftime("%H%M%S"),
        name=slugify(name) or "run",
        output_type=output_type,
    )
    safe = _UNSAFE.sub("-", rendered).strip(".-_")
    return safe or moment.strftime("%Y%m%d-%H%M%S")


def unique_run_dir(root: Path, folder_name: str) -> Path:
    """``root/folder_name``, with ``-2``, ``-3``… appended when that folder already exists."""
    candidate = root / folder_name
    counter = 2
    while candidate.exists():
        candidate = root / f"{folder_name}-{counter}"
        counter += 1
    return candidate
