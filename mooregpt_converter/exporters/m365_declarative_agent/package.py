"""Build and self-check one Microsoft 365 declarative-agent app package (ZIP)."""

from __future__ import annotations

import json
import struct
import tempfile
import uuid
import zipfile
import zlib
from pathlib import Path

from mooregpt_converter import __version__
from mooregpt_converter.exporters.files import OutputError
from mooregpt_converter.models import ConvertedAgent, JsonDict, SourceComponent

OUTPUT_TYPE = "m365-declarative-agent"
PACKAGE_NAMESPACE = uuid.UUID("638b0d4a-69ae-4d32-8aa4-fc12fd1cb912")
PACKAGE_FILES = frozenset(
    {"manifest.json", "declarativeAgent.json", "color.png", "outline.png", "migration-provenance.json"}
)


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def _icon(size: int, outline: bool) -> bytes:
    pixels = bytearray()
    center = (size - 1) / 2
    radius = size * 0.34
    stroke = max(2, size // 14)
    for y in range(size):
        pixels.append(0)
        for x in range(size):
            distance = ((x - center) ** 2 + (y - center) ** 2) ** 0.5
            on_ring = radius - stroke <= distance <= radius
            if outline:
                color = (255, 255, 255, 255) if on_ring else (0, 0, 0, 0)
            else:
                color = (22, 75, 126, 255) if not on_ring else (255, 255, 255, 255)
            pixels.extend(color)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(pixels)) + _chunk(b"IEND", b"")
    )


def _identity(component: SourceComponent) -> str:
    return str(uuid.uuid5(PACKAGE_NAMESPACE, component.key))


def _manifest(component: SourceComponent, agent: ConvertedAgent, manifest_version: str) -> tuple[JsonDict, JsonDict]:
    title = (agent.name or "").strip()[:100]
    description = (agent.description or f"Migration of OpenWebUI {component.kind.value}: {title}").strip()[:1000]
    identity = _identity(component)
    declarative_agent = {
        "$schema": "https://developer.microsoft.com/json-schemas/copilot/declarative-agent/v1.9/schema.json",
        "version": "v1.9",
        "name": title,
        "description": description,
        "instructions": agent.instructions,
    }
    app_manifest = {
        "$schema": (
            f"https://developer.microsoft.com/json-schemas/teams/v{manifest_version}/MicrosoftTeams.schema.json"
        ),
        "manifestVersion": manifest_version,
        "version": "1.0.0",
        "id": identity,
        "developer": {
            "name": "MooreGPT converter",
            "websiteUrl": "https://example.org",
            "privacyUrl": "https://example.org/privacy",
            "termsOfUseUrl": "https://example.org/terms",
        },
        "name": {"short": title[:30], "full": title},
        "description": {"short": description[:80], "full": description},
        "icons": {"color": "color.png", "outline": "outline.png"},
        "accentColor": "#164B7E",
        "copilotAgents": {"declarativeAgents": [{"id": identity, "file": "declarativeAgent.json"}]},
    }
    return app_manifest, declarative_agent


def validate_package(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        if set(archive.namelist()) != PACKAGE_FILES:
            raise OutputError(f"Generated package has an unexpected file set: {path.name}")
        app = json.loads(archive.read("manifest.json"))
        agent = json.loads(archive.read("declarativeAgent.json"))
        provenance = json.loads(archive.read("migration-provenance.json"))
        if app["copilotAgents"]["declarativeAgents"][0]["file"] != "declarativeAgent.json":
            raise OutputError(f"Generated package manifest does not reference its agent: {path.name}")
        if not isinstance(agent.get("instructions"), str) or not agent["instructions"].strip():
            raise OutputError(f"Generated package has no instructions: {path.name}")
        if provenance.get("output_type") != OUTPUT_TYPE:
            raise OutputError(f"Generated package is missing migration provenance: {path.name}")
        for name, expected_size in (("color.png", 192), ("outline.png", 32)):
            image = archive.read(name)
            if image[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", image[16:24]) != (
                expected_size,
                expected_size,
            ):
                raise OutputError(f"Generated package has an invalid {name}: {path.name}")


def write_package(
    path: Path,
    component: SourceComponent,
    agent: ConvertedAgent,
    warnings: list[str],
    manifest_version: str,
) -> None:
    app_manifest, declarative_agent = _manifest(component, agent, manifest_version)
    provenance = {
        "output_type": OUTPUT_TYPE,
        "converter_version": __version__,
        "source_component_type": component.kind.value,
        "source_component_id": component.source_id,
        "source_file": component.source_record.location,
        "dependencies": list(component.dependencies),
        "warnings": warnings,
    }
    package_content = {
        "manifest.json": app_manifest,
        "declarativeAgent.json": declarative_agent,
        "migration-provenance.json": provenance,
    }
    with tempfile.NamedTemporaryFile(prefix=".m365-", suffix=".zip", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, document in package_content.items():
                archive.writestr(name, json.dumps(document, ensure_ascii=False, indent=2))
            archive.writestr("color.png", _icon(192, outline=False))
            archive.writestr("outline.png", _icon(32, outline=True))
        validate_package(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def is_converter_package(path: Path) -> bool:
    """True when ``path`` is a ZIP this exporter wrote (safe to overwrite with --force)."""
    try:
        with zipfile.ZipFile(path) as archive:
            provenance = json.loads(archive.read("migration-provenance.json"))
        return bool(provenance.get("output_type") == OUTPUT_TYPE)
    except (OSError, KeyError, json.JSONDecodeError, zipfile.BadZipFile):
        return False
