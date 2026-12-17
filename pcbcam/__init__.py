"""Qt-free core of Carvera PCB Workflow: Gerber/Excellon -> one Carvera G-code program.

Main entry point: generate_job(). See README.md.
"""

from .excellon import format_diameter, parse_drill_sizes
from .gcode import ToolInfo, m118_text
from .job import JobResult, Pcb2GcodeError, PcbCamError, ValidationError, generate_job
from .panel import auto_arrange, check_layout
from .settings import DEFAULT_OPTIONS, DEFAULT_SETTINGS, ToolSelection, build_config, render_config
from .validate import CARVERA_AIR_TRAVEL_MM, Messages, check_inputs, legacy_messages
from .tool_library import DEFAULT_LIBRARY_PATH, Tool, ToolLibrary, ToolLibraryError

__all__ = [
    "CARVERA_AIR_TRAVEL_MM",
    "Messages",
    "check_inputs",
    "legacy_messages",
    "DEFAULT_LIBRARY_PATH",
    "DEFAULT_OPTIONS",
    "DEFAULT_SETTINGS",
    "JobResult",
    "Pcb2GcodeError",
    "PcbCamError",
    "Tool",
    "ToolInfo",
    "ToolLibrary",
    "ToolLibraryError",
    "ToolSelection",
    "ValidationError",
    "auto_arrange",
    "build_config",
    "check_layout",
    "format_diameter",
    "generate_job",
    "m118_text",
    "parse_drill_sizes",
    "render_config",
]
