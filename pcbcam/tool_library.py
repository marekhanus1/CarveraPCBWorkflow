"""Tool library: named cutting tools stored in a JSON file.

File format (``tool_library.json``)::

    {
      "version": 1,
      "tools": [
        {"id": "vbit-0.2", "name": "V-bit 0.2 mm", "type": "vbit", "diameter_mm": 0.2,
         "spindle_rpm": 16000, "feed_mm_min": 600, "depth_mm": -0.1},
        ...
      ],
      "defaults": {"isolation": "vbit-0.2", "outline": "endmill-0.8",
                   "milldrill": "endmill-0.8", "drill": "drill-0.8"}
    }

Per tool:
  id            unique key, [a-z0-9._-]
  name          human readable, shown in the G-code header, M118 messages and GUI
  type          vbit | endmill | drill
  diameter_mm   > 0
  spindle_rpm   > 0
  feed_mm_min   > 0 (horizontal feed; vertical feed for drills)
  plunge_mm_min optional, vertical feed (pcb2gcode mill-vertfeed / cut-vertfeed)
  stepdown_mm   optional, max depth per pass (pcb2gcode mill-infeed / cut-infeed)
  depth_mm      cutting depth (zwork / zcut / zdrill), required for the role that uses it
  angle_deg     optional, included angle of a V-bit (only written to the CAM header)
  notes         optional free text

``defaults`` says which tool is used for each job role when the job does not pick one.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

TOOL_TYPES = ("vbit", "endmill", "drill")
TYPE_LABELS = {"vbit": "V-bit", "endmill": "End mill", "drill": "Drill"}

# Which tool types may be used for which job role.
ROLES = {
    "isolation": ("vbit", "endmill"),
    "outline": ("endmill",),
    "milldrill": ("endmill",),
    "drill": ("drill",),
}

ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
# Names end up inside G-code comments "( ... )", FreeCAD-style "|" separated
# header fields and M118 messages; keep them free of characters that would break those.
FORBIDDEN_NAME_CHARS = set("()|;\r\n\t")

DEFAULT_LIBRARY_PATH = Path(__file__).resolve().parent.parent / "tool_library.json"


class ToolLibraryError(ValueError):
    """Invalid tool definition or library file."""


@dataclass
class Tool:
    id: str
    name: str
    type: str
    diameter_mm: float
    spindle_rpm: float
    feed_mm_min: float
    plunge_mm_min: float | None = None
    stepdown_mm: float | None = None
    depth_mm: float | None = None
    angle_deg: float | None = None
    notes: str = ""

    @property
    def type_label(self) -> str:
        return TYPE_LABELS.get(self.type, self.type)

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None and v != ""}

    @classmethod
    def from_dict(cls, data: dict) -> Tool:
        if not isinstance(data, dict):
            raise ToolLibraryError(f"Tool must be an object, got {type(data).__name__}")
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ToolLibraryError(f"Tool {data.get('id', '?')!r}: unknown field(s) {sorted(unknown)}")
        missing = [k for k in ("id", "name", "type", "diameter_mm", "spindle_rpm", "feed_mm_min") if k not in data]
        if missing:
            raise ToolLibraryError(f"Tool {data.get('id', '?')!r}: missing field(s) {missing}")
        tool = cls(**data)
        validate_tool(tool)
        return tool


def _number(tool_id, name, value, *, positive=False, optional=False):
    if value is None:
        if optional:
            return None
        raise ToolLibraryError(f"Tool {tool_id!r}: {name} is required")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ToolLibraryError(f"Tool {tool_id!r}: {name} must be a number, got {value!r}")
    if positive and value <= 0:
        raise ToolLibraryError(f"Tool {tool_id!r}: {name} must be > 0, got {value!r}")
    return float(value)


def validate_tool(tool: Tool) -> None:
    """Raise ToolLibraryError when the tool definition is invalid."""
    if not isinstance(tool.id, str) or not ID_RE.match(tool.id):
        raise ToolLibraryError(f"Invalid tool id {tool.id!r} (use lowercase letters, digits, '.', '_', '-')")
    if not isinstance(tool.name, str) or not tool.name.strip():
        raise ToolLibraryError(f"Tool {tool.id!r}: name must be a non-empty string")
    bad = FORBIDDEN_NAME_CHARS & set(tool.name)
    if bad:
        raise ToolLibraryError(f"Tool {tool.id!r}: name contains forbidden character(s) {sorted(bad)}")
    if tool.type not in TOOL_TYPES:
        raise ToolLibraryError(f"Tool {tool.id!r}: type must be one of {TOOL_TYPES}, got {tool.type!r}")
    _number(tool.id, "diameter_mm", tool.diameter_mm, positive=True)
    _number(tool.id, "spindle_rpm", tool.spindle_rpm, positive=True)
    _number(tool.id, "feed_mm_min", tool.feed_mm_min, positive=True)
    _number(tool.id, "plunge_mm_min", tool.plunge_mm_min, positive=True, optional=True)
    _number(tool.id, "stepdown_mm", tool.stepdown_mm, positive=True, optional=True)
    depth = _number(tool.id, "depth_mm", tool.depth_mm, optional=True)
    if depth is not None and depth >= 0:
        raise ToolLibraryError(f"Tool {tool.id!r}: depth_mm must be negative (below the surface), got {depth!r}")
    angle = _number(tool.id, "angle_deg", tool.angle_deg, positive=True, optional=True)
    if angle is not None and angle >= 180:
        raise ToolLibraryError(f"Tool {tool.id!r}: angle_deg must be < 180")
    if not isinstance(tool.notes, str):
        raise ToolLibraryError(f"Tool {tool.id!r}: notes must be a string")


# Seed library: reproduces the values of the former config.cfg exactly.
DEFAULT_TOOLS = [
    Tool(id="vbit-0.2", name="V-bit 0.2 mm", type="vbit", diameter_mm=0.2,
         spindle_rpm=16000, feed_mm_min=600, depth_mm=-0.1,
         notes="Isolation milling; diameter = effective cutting width at depth_mm"),
    Tool(id="endmill-0.8", name="End mill 0.8 mm", type="endmill", diameter_mm=0.8,
         spindle_rpm=16000, feed_mm_min=150, stepdown_mm=150, depth_mm=-1.7,
         notes="Outline and milled holes; stepdown 150 mm = whole depth in one pass"),
    Tool(id="drill-0.8", name="Drill 0.8 mm", type="drill", diameter_mm=0.8,
         spindle_rpm=16000, feed_mm_min=100, depth_mm=-2),
    Tool(id="drill-1.0", name="Drill 1.0 mm", type="drill", diameter_mm=1.0,
         spindle_rpm=16000, feed_mm_min=100, depth_mm=-2),
]
DEFAULT_ROLES = {"isolation": "vbit-0.2", "outline": "endmill-0.8", "milldrill": "endmill-0.8", "drill": "drill-0.8"}


@dataclass
class ToolLibrary:
    tools: list[Tool] = field(default_factory=list)
    defaults: dict[str, str] = field(default_factory=dict)
    path: Path | None = None

    # ---- construction / persistence -------------------------------------------------
    @classmethod
    def default(cls, path=None) -> ToolLibrary:
        return cls(tools=copy.deepcopy(DEFAULT_TOOLS), defaults=dict(DEFAULT_ROLES),
                   path=Path(path) if path else None)

    @classmethod
    def from_dict(cls, data: dict, path=None) -> ToolLibrary:
        if not isinstance(data, dict):
            raise ToolLibraryError("Tool library must be a JSON object")
        version = data.get("version", 1)
        if version != 1:
            raise ToolLibraryError(f"Unsupported tool library version {version!r}")
        raw_tools = data.get("tools", [])
        if not isinstance(raw_tools, list):
            raise ToolLibraryError("'tools' must be a list")
        lib = cls(tools=[Tool.from_dict(t) for t in raw_tools],
                  defaults=dict(data.get("defaults") or {}),
                  path=Path(path) if path else None)
        lib.validate()
        return lib

    @classmethod
    def load(cls, path=None, create=False) -> ToolLibrary:
        """Load a library file. With create=True a missing file is seeded with the defaults."""
        path = Path(path) if path else DEFAULT_LIBRARY_PATH
        if not path.exists():
            if not create:
                raise ToolLibraryError(f"Tool library {path} does not exist")
            lib = cls.default(path)
            lib.save()
            return lib
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ToolLibraryError(f"{path}: invalid JSON: {e}") from e
        return cls.from_dict(data, path)

    def to_dict(self) -> dict:
        return {"version": 1, "tools": [t.to_dict() for t in self.tools], "defaults": dict(self.defaults)}

    def save(self, path=None) -> Path:
        """Validate and write atomically (temp file + rename)."""
        self.validate()
        path = Path(path) if path else self.path
        if path is None:
            raise ToolLibraryError("No path to save the tool library to")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tool_library.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.to_dict(), f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        self.path = path
        return path

    # ---- validation --------------------------------------------------------------
    def validate(self) -> None:
        seen = set()
        for tool in self.tools:
            validate_tool(tool)
            if tool.id in seen:
                raise ToolLibraryError(f"Duplicate tool id {tool.id!r}")
            seen.add(tool.id)
        for role, tool_id in self.defaults.items():
            if role not in ROLES:
                raise ToolLibraryError(f"Unknown role {role!r} in defaults (known: {sorted(ROLES)})")
            if tool_id is None:
                continue
            self.check_role(role, self.get(tool_id))

    @staticmethod
    def check_role(role: str, tool: Tool) -> None:
        if role not in ROLES:
            raise ToolLibraryError(f"Unknown role {role!r}")
        if tool.type not in ROLES[role]:
            raise ToolLibraryError(
                f"Tool {tool.id!r} ({tool.type}) cannot be used for {role}; allowed types: {ROLES[role]}")

    # ---- queries -------------------------------------------------------------------
    def get(self, tool_id: str) -> Tool:
        for tool in self.tools:
            if tool.id == tool_id:
                return tool
        raise ToolLibraryError(f"Unknown tool id {tool_id!r}")

    def by_type(self, tool_type: str) -> list[Tool]:
        return [t for t in self.tools if t.type == tool_type]

    def find(self, tool_type: str, diameter_mm: float, tol: float = 5e-4) -> Tool | None:
        """First tool of the given type with (nearly) this diameter."""
        for tool in self.tools:
            if tool.type == tool_type and abs(tool.diameter_mm - diameter_mm) <= tol:
                return tool
        return None

    # ---- editing ---------------------------------------------------------------------
    def add(self, tool: Tool | dict) -> Tool:
        tool = Tool.from_dict(tool) if isinstance(tool, dict) else tool
        validate_tool(tool)
        if any(t.id == tool.id for t in self.tools):
            raise ToolLibraryError(f"Tool id {tool.id!r} already exists")
        self.tools.append(tool)
        return tool

    def update(self, tool_id: str, **changes) -> Tool:
        """Change fields of a tool; the id itself cannot be changed."""
        current = self.get(tool_id)
        if "id" in changes and changes["id"] != tool_id:
            raise ToolLibraryError("Tool id cannot be changed; remove and add instead")
        data = current.to_dict()
        data.update(changes)
        data = {k: v for k, v in data.items() if v is not None}
        new = Tool.from_dict(data)
        for role, rid in self.defaults.items():
            if rid == tool_id:
                self.check_role(role, new)
        self.tools[self.tools.index(current)] = new
        return new

    def remove(self, tool_id: str) -> Tool:
        tool = self.get(tool_id)
        used = [role for role, rid in self.defaults.items() if rid == tool_id]
        if used:
            raise ToolLibraryError(f"Tool {tool_id!r} is the default for {used}; change the defaults first")
        self.tools.remove(tool)
        return tool

    def set_default(self, role: str, tool_id: str | None) -> None:
        if tool_id is not None:
            self.check_role(role, self.get(tool_id))
        elif role not in ROLES:
            raise ToolLibraryError(f"Unknown role {role!r}")
        self.defaults[role] = tool_id
