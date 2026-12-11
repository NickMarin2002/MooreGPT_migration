"""Registry of selectable exporters, keyed by ``--output-type``."""

from mooregpt_converter.exporters.base import Exporter
from mooregpt_converter.exporters.copilot_studio.handler import CopilotStudioExporter
from mooregpt_converter.exporters.m365_declarative_agent.handler import M365DeclarativeAgentExporter

EXPORTERS: dict[str, Exporter] = {
    CopilotStudioExporter.output_type: CopilotStudioExporter(),
    M365DeclarativeAgentExporter.output_type: M365DeclarativeAgentExporter(),
}
OUTPUT_TYPES = tuple(EXPORTERS)
DEFAULT_OUTPUT_TYPE = CopilotStudioExporter.output_type
