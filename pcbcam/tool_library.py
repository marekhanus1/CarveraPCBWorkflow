"""Tool library: named cutting tools stored in a JSON file.

File format (``tool_library.json``)::

    {
      "version": 1,
      "tools": [
        {"id": "vbit-0.2", "number": 1, "name": "V-bit 0.2 mm", "type": "vbit", "diameter_mm": 0.2,
         "spindle_rpm": 13000, "feed_mm_min": 600, "depth_mm": -0.1},
        ...
      ],
      "defaults": {"isolation": "vbit-0.2", "outline": "endmill-0.8",
                   "milldrill": "endmill-0.8", "drill": "drill-0.8"}
    }

Per tool:
  id            unique key, [a-z0-9._-], at most 40 characters
  number        tool number T1..T99 used in the G-code (M6 Tn, header, M118); unique in the
                library and STABLE across jobs. The firmware skips the manual tool change and
                the tool-length probe when Tn equals the tool already in the spindle (the
                active tool survives between jobs), so one number must always mean the same
                physical tool. Tools without a number (older files) get the lowest free number
                when the library is loaded, and the file is re-saved.
  name          human readable (at most 60 characters), shown in the G-code header, M118
                messages and GUI
  type          vbit | endmill | drill
  diameter_mm   (0, 10]
  spindle_rpm   (0, 20000]  (maximum spindle speed of the Carvera Air is 13000 rpm
                (spindle.max_rpm; the firmware silently clamps higher S values);
                generate_job() warns about higher values)
  feed_mm_min   (0, 5000] (horizontal feed; vertical feed for drills)
  plunge_mm_min optional, (0, 5000], vertical feed (pcb2gcode mill-vertfeed / cut-vertfeed)
  stepdown_mm   optional, max depth per pass (pcb2gcode mill-infeed / cut-infeed)
  depth_mm      cutting depth [-5, 0) (zwork / zcut / zdrill), required for the role that uses it
  angle_deg     optional, included angle of a V-bit (only written to the CAM header)
  notes         optional free text
  wear_limit_m  optional, (0, 100000], cut length [m] after which the tool should be replaced
                (only informative: the web hub history shows the wear in % of it)

``defaults`` says which tool is used for each job role when the job does not pick one.
"""

from __future__ import annotations

import copy
import json
import logging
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

log = logging.getLogger(__name__)

ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
ID_MAX_LEN = 40
NAME_MAX_LEN = 60
NUMBER_MIN, NUMBER_MAX = 1, 99
# Plausibility limits (catch typos such as a positive depth or a feed in mm/s vs mm/min).
DIAMETER_MAX_MM = 10.0
DEPTH_MIN_MM = -5.0
FEED_MAX_MM_MIN = 5000.0
SPINDLE_MAX_RPM = 20000.0
WEAR_LIMIT_MAX_M = 100000.0
# Maximum spindle speed of the Carvera Air: spindle.max_rpm, default "13000" in Carvera Controller
# Community config_ca1.json (C1: 15000), confirmed by the user. The firmware silently clamps higher
# S values to it.
AIR_FIRMWARE_MAX_RPM = 13000

FIELD_LABELS = {
    "id": "ID", "number": "číslo nástroje (T)", "name": "název", "type": "typ",
    "diameter_mm": "průměr [mm]", "spindle_rpm": "otáčky [ot/min]", "feed_mm_min": "posuv [mm/min]",
    "plunge_mm_min": "posuv zanoření [mm/min]", "stepdown_mm": "hloubka záběru [mm]",
    "depth_mm": "hloubka [mm]", "angle_deg": "úhel [°]", "notes": "poznámka",
    "wear_limit_m": "limit opotřebení [m]",
}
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
    number: int | None = None
    wear_limit_m: float | None = None

    @property
    def type_label(self) -> str:
        return TYPE_LABELS.get(self.type, self.type)

    def to_dict(self) -> dict:
        data = {k: v for k, v in asdict(self).items() if v is not None and v != ""}
        # "number" right after "id" keeps the JSON file readable
        order = ["id", "number"] + [k for k in data if k not in ("id", "number")]
        return {k: data[k] for k in order if k in data}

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


def _who(tool_id) -> str:
    return f"Nástroj {tool_id!r}" if isinstance(tool_id, str) else "Nástroj"


def _number(tool_id, name, value, *, positive=False, optional=False, minimum=None, maximum=None,
            min_inclusive=True, max_inclusive=True):
    label = f"{FIELD_LABELS.get(name, name)} ({name})"
    if value is None:
        if optional:
            return None
        raise ToolLibraryError(f"{_who(tool_id)}: {label} je povinné pole")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ToolLibraryError(f"{_who(tool_id)}: {label} musí být konečné číslo, zadáno {value!r}")
    if positive and value <= 0:
        raise ToolLibraryError(f"{_who(tool_id)}: {label} musí být > 0, zadáno {value!r}")
    if minimum is not None and (value < minimum or (not min_inclusive and value == minimum)):
        op = ">=" if min_inclusive else ">"
        raise ToolLibraryError(f"{_who(tool_id)}: {label} musí být {op} {minimum:g}, zadáno {value!r}")
    if maximum is not None and (value > maximum or (not max_inclusive and value == maximum)):
        op = "<=" if max_inclusive else "<"
        raise ToolLibraryError(f"{_who(tool_id)}: {label} musí být {op} {maximum:g}, zadáno {value!r}")
    return float(value)


def validate_number(tool_id, number) -> None:
    """Tool number: int 1..99 (None = not assigned yet)."""
    if number is None:
        return
    if isinstance(number, bool) or not isinstance(number, int):
        raise ToolLibraryError(
            f"{_who(tool_id)}: číslo nástroje (number) musí být celé číslo {NUMBER_MIN}–{NUMBER_MAX}, "
            f"zadáno {number!r}")
    if not NUMBER_MIN <= number <= NUMBER_MAX:
        raise ToolLibraryError(
            f"{_who(tool_id)}: číslo nástroje (number) musí být {NUMBER_MIN}–{NUMBER_MAX}, zadáno {number!r}")


def validate_tool(tool: Tool) -> None:
    """Raise ToolLibraryError when the tool definition is invalid (messages in Czech: shown in the web UI)."""
    if not isinstance(tool.id, str) or not ID_RE.match(tool.id) or len(tool.id) > ID_MAX_LEN:
        raise ToolLibraryError(
            f"Neplatné ID nástroje {tool.id!r}: max. {ID_MAX_LEN} znaků, jen malá písmena, číslice, "
            f"'.', '_', '-' (začíná písmenem nebo číslicí)")
    if not isinstance(tool.name, str) or not tool.name.strip():
        raise ToolLibraryError(f"{_who(tool.id)}: název (name) nesmí být prázdný")
    if len(tool.name) > NAME_MAX_LEN:
        raise ToolLibraryError(
            f"{_who(tool.id)}: název (name) může mít nejvýš {NAME_MAX_LEN} znaků, má {len(tool.name)}")
    bad = FORBIDDEN_NAME_CHARS & set(tool.name)
    if bad:
        shown = ", ".join(repr(c) for c in sorted(bad))
        raise ToolLibraryError(f"{_who(tool.id)}: název (name) obsahuje zakázané znaky {shown}")
    if tool.type not in TOOL_TYPES:
        raise ToolLibraryError(
            f"{_who(tool.id)}: typ (type) musí být jeden z {', '.join(TOOL_TYPES)}, zadáno {tool.type!r}")
    validate_number(tool.id, tool.number)
    _number(tool.id, "diameter_mm", tool.diameter_mm, positive=True, maximum=DIAMETER_MAX_MM)
    _number(tool.id, "spindle_rpm", tool.spindle_rpm, positive=True, maximum=SPINDLE_MAX_RPM)
    _number(tool.id, "feed_mm_min", tool.feed_mm_min, positive=True, maximum=FEED_MAX_MM_MIN)
    _number(tool.id, "plunge_mm_min", tool.plunge_mm_min, positive=True, optional=True, maximum=FEED_MAX_MM_MIN)
    _number(tool.id, "stepdown_mm", tool.stepdown_mm, positive=True, optional=True)
    depth = _number(tool.id, "depth_mm", tool.depth_mm, optional=True)
    if depth is not None and not DEPTH_MIN_MM <= depth < 0:
        raise ToolLibraryError(
            f"{_who(tool.id)}: hloubka (depth_mm) musí být záporná (pod povrchem) a nejvýš "
            f"{-DEPTH_MIN_MM:g} mm hluboko, tj. v intervalu [{DEPTH_MIN_MM:g}, 0), zadáno {depth!r}")
    angle = _number(tool.id, "angle_deg", tool.angle_deg, positive=True, optional=True)
    if angle is not None and angle >= 180:
        raise ToolLibraryError(f"{_who(tool.id)}: úhel (angle_deg) musí být < 180, zadáno {angle!r}")
    if not isinstance(tool.notes, str):
        raise ToolLibraryError(f"{_who(tool.id)}: poznámka (notes) musí být text")
    _number(tool.id, "wear_limit_m", tool.wear_limit_m, positive=True, optional=True, maximum=WEAR_LIMIT_MAX_M)


# Seed library: based on the former config.cfg, except the spindle speed, which was lowered from
# 16000 to the Carvera Air maximum of 13000 rpm (the firmware clamped 16000 to 13000 anyway, so
# feeds and depths are unchanged).
DEFAULT_TOOLS = [
    Tool(id="vbit-0.2", number=1, name="V-bit 0.2 mm", type="vbit", diameter_mm=0.2,
         spindle_rpm=13000, feed_mm_min=600, depth_mm=-0.1,
         notes="Isolation milling; diameter = effective cutting width at depth_mm"),
    Tool(id="endmill-0.8", number=2, name="End mill 0.8 mm", type="endmill", diameter_mm=0.8,
         spindle_rpm=13000, feed_mm_min=150, stepdown_mm=150, depth_mm=-1.7,
         notes="Outline and milled holes; stepdown 150 mm = whole depth in one pass"),
    Tool(id="drill-0.8", number=3, name="Drill 0.8 mm", type="drill", diameter_mm=0.8,
         spindle_rpm=13000, feed_mm_min=100, depth_mm=-2),
    Tool(id="drill-1.0", number=4, name="Drill 1.0 mm", type="drill", diameter_mm=1.0,
         spindle_rpm=13000, feed_mm_min=100, depth_mm=-2),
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
        defaults = data.get("defaults") or {}
        if not isinstance(defaults, dict) or not all(
                isinstance(k, str) and (v is None or isinstance(v, str)) for k, v in defaults.items()):
            raise ToolLibraryError("'defaults' must be an object {role: tool id}")
        try:
            lib = cls(tools=[Tool.from_dict(t) for t in raw_tools], defaults=dict(defaults),
                      path=Path(path) if path else None)
        except TypeError as e:  # e.g. wrong argument types reaching the dataclass
            raise ToolLibraryError(f"Invalid tool library: {e}") from e
        lib.assign_missing_numbers()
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
        except UnicodeDecodeError as e:
            raise ToolLibraryError(f"{path}: soubor není v kódování UTF-8: {e}") from e
        except json.JSONDecodeError as e:
            raise ToolLibraryError(f"{path}: invalid JSON: {e}") from e
        except OSError as e:
            raise ToolLibraryError(f"{path}: nelze načíst: {e}") from e
        missing = isinstance(data, dict) and isinstance(data.get("tools"), list) and any(
            isinstance(t, dict) and t.get("number") is None for t in data["tools"])
        lib = cls.from_dict(data, path)
        if missing:
            # migration of libraries written before tool numbers existed: persist the numbers so
            # that every program uses the same T number for the same tool
            try:
                lib.save()
                log.info("%s: tool numbers assigned and saved", path)
            except OSError as e:
                log.warning("%s: cannot save assigned tool numbers: %s", path, e)
        return lib

    def to_dict(self) -> dict:
        return {"version": 1, "tools": [t.to_dict() for t in self.tools], "defaults": dict(self.defaults)}

    def save(self, path=None) -> Path:
        """Validate and write atomically (temp file + rename). Missing tool numbers are assigned."""
        self.assign_missing_numbers()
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
        numbers = {}
        for tool in self.tools:
            validate_tool(tool)
            if tool.id in seen:
                raise ToolLibraryError(f"Duplicate tool id {tool.id!r}")
            seen.add(tool.id)
            if tool.number is not None:
                if tool.number in numbers:
                    raise ToolLibraryError(_duplicate_number_msg(tool, numbers[tool.number]))
                numbers[tool.number] = tool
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

    # ---- tool numbers ---------------------------------------------------------------
    def used_numbers(self) -> set[int]:
        return {t.number for t in self.tools if t.number is not None}

    def free_number(self) -> int:
        """Lowest tool number not used in the library."""
        used = self.used_numbers()
        for n in range(NUMBER_MIN, NUMBER_MAX + 1):
            if n not in used:
                return n
        raise ToolLibraryError(f"Knihovna je plná: všechna čísla nástrojů T{NUMBER_MIN}–T{NUMBER_MAX} jsou obsazená")

    def assign_missing_numbers(self) -> list[Tool]:
        """Give every tool without a number the lowest free number (in library order)."""
        changed = []
        for tool in self.tools:
            if tool.number is None:
                tool.number = self.free_number()
                changed.append(tool)
        return changed

    def by_number(self, number: int) -> Tool | None:
        for tool in self.tools:
            if tool.number == number:
                return tool
        return None

    # ---- queries -------------------------------------------------------------------
    def get(self, tool_id: str) -> Tool:
        for tool in self.tools:
            if tool.id == tool_id:
                return tool
        raise ToolLibraryError(f"Unknown tool id {tool_id!r}")

    def by_type(self, tool_type: str) -> list[Tool]:
        return [t for t in self.tools if t.type == tool_type]

    def find(self, tool_type: str, diameter_mm: float, tol: float = 0.01) -> Tool | None:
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
        if tool.number is None:
            tool.number = self.free_number()
        elif (other := self.by_number(tool.number)) is not None:
            raise ToolLibraryError(_duplicate_number_msg(tool, other))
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
        if data.get("number") is None:
            data["number"] = current.number if current.number is not None else self.free_number()
        new = Tool.from_dict(data)
        other = self.by_number(new.number)
        if other is not None and other is not current:
            raise ToolLibraryError(_duplicate_number_msg(new, other))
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


def _duplicate_number_msg(tool: Tool, other: Tool) -> str:
    return (f"Číslo nástroje T{tool.number} už má nástroj {other.id!r} ({other.name}); "
            f"každý nástroj musí mít jiné číslo – zvol pro {tool.id!r} jiné číslo "
            f"{NUMBER_MIN}–{NUMBER_MAX}")
