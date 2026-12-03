"""Upload plan for one SharePoint document library (dry-run only).

No upload is implemented: there are no credentials, tenant or site values in this repository.
The plan shows which archive file would go to which library path and flags names or paths that
SharePoint Online would reject. See ``docs/SHAREPOINT.md`` for the proposed (still to be
verified) Microsoft Graph route and the configuration it needs.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from mooregpt_converter.archive import RUN_REPORT_FILE
from mooregpt_converter.config import Settings
from mooregpt_converter.parsing import InputError

LIBRARY_PLACEHOLDER = "<SHAREPOINT_LIBRARY>"
# SharePoint Online limits (to be re-verified against current Microsoft documentation):
MAX_DECODED_PATH = 400
INVALID_CHARACTERS = frozenset('"*:<>?/\\|')
_RESERVED_NAME = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9]|\.lock|desktop\.ini)$", re.IGNORECASE)


@dataclass(frozen=True)
class UploadItem:
    """One file: archive-relative path, target path inside the library and size."""

    local: str
    remote: str
    size: int


@dataclass
class UploadPlan:
    site_url: str | None
    library: str
    folder: str
    archive_complete: bool
    items: list[UploadItem] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.items)


def name_issues(segment: str) -> list[str]:
    """Reasons why SharePoint Online would reject this file or folder name."""
    issues: list[str] = []
    bad = sorted(set(segment) & INVALID_CHARACTERS)
    if bad:
        issues.append(f"invalid character(s) {''.join(bad)!r}")
    if segment != segment.strip() or segment.endswith("."):
        issues.append("leading/trailing space or trailing dot")
    if segment.startswith("~$") or "_vti_" in segment.lower() or _RESERVED_NAME.match(segment):
        issues.append("reserved name")
    return issues


def plan_upload(archive_dir: Path, settings: Settings) -> UploadPlan:
    """Map every file of the archive to ``<library>/<folder>/<relative path>``."""
    report_path = archive_dir / RUN_REPORT_FILE
    if not archive_dir.is_dir() or not report_path.is_file():
        raise InputError(f"Not an archive (no {RUN_REPORT_FILE}): {archive_dir}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    library = settings.sharepoint_library or LIBRARY_PLACEHOLDER
    folder = settings.sharepoint_folder or archive_dir.resolve().name
    plan = UploadPlan(settings.sharepoint_site_url, library, folder, report.get("success") is True)
    site_path = urlparse(settings.sharepoint_site_url).path if settings.sharepoint_site_url else ""
    for path in sorted(p for p in archive_dir.rglob("*") if p.is_file()):
        relative = path.relative_to(archive_dir).as_posix()
        remote = f"{library}/{folder}/{relative}"
        plan.items.append(UploadItem(relative, remote, path.stat().st_size))
        for segment in [*folder.split("/"), *relative.split("/")]:
            plan.issues += [f"{relative}: {issue} in {segment!r}" for issue in name_issues(segment)]
        if len(f"{site_path}/{remote}") > MAX_DECODED_PATH:
            plan.issues.append(f"{relative}: target path longer than {MAX_DECODED_PATH} characters")
    return plan
