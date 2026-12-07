"""Registry of selectable conversion output handlers."""

from mooregpt_converter.outputs.base import OutputHandler
from mooregpt_converter.outputs.copilot_studio.handler import CopilotStudioOutputHandler
from mooregpt_converter.outputs.m365_declarative_agent import M365DeclarativeAgentOutputHandler

OUTPUT_HANDLERS: dict[str, OutputHandler] = {
    CopilotStudioOutputHandler.output_type: CopilotStudioOutputHandler(),
    M365DeclarativeAgentOutputHandler.output_type: M365DeclarativeAgentOutputHandler(),
}
OUTPUT_TYPES = tuple(OUTPUT_HANDLERS)
