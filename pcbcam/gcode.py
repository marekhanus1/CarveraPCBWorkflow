"""Post-processing of pcb2gcode output into a single Carvera program.

- the per-operation .ngc files are merged in machining order,
- tool numbers are the stable numbers of the tool library (one library tool = one number in
  every job; tools outside the library get unused numbers from 99 down),
- pcb2gcode tool-change sequences (T<n> / M5 / MSG / M6 / M0) become one `M6 T<n>`,
  emitted only when the tool really changes,
- a tool table header is written at the very top of the file.

Tool table header
-----------------
Carvera Community Controller >= 2.3.0 reads CAM tool tables from the leading comment
block of a file (carveracontroller/addons/cam/, scanning stops at the first non-comment
line). We use the FreeCAD Makera post-processor format::

    (@FC|TOOL|number=1|name=V-bit 0.2 mm|type=VBit|diameter=0.2)

The controller then shows the tool name in the tool-change popup
(main.py `_format_target_tool_text` -> `format_tool_tooltip`). The old human readable
`( T1: ... )` lines follow for older controllers and for people reading the file.

M118 tool messages
------------------
`M118 <text>` prints <text> to the controller console (firmware 2.1.0c and 2.3.1c,
GcodeDispatch.cpp `case 118`). The firmware cuts the line at the first `;` or `(`
(comment), the serial console treats `?`, `!` and `~` as realtime commands, and the
controller logs lines containing "error"/"alarm" as errors and parses lines starting
with `<`, `{`, `[`, `#`, `^` specially. Controller 2.1.0 also parses the M118 text in
its 3D preview as G-code words (spaces removed, a new word starts at each letter that
follows a non-letter), so such words must not start with an axis/motion letter.
`m118_text()` only produces text that passes all of these rules.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from dataclasses import dataclass, field

from .excellon import format_diameter

log = logging.getLogger(__name__)

PREAMBLE = """
G17
G90
G21
G94
G54
"""

# G28: park the machine so the finished board can be removed
POSTAMBLE = """
M5
G28
"""

# Auto Ext. Out (Community firmware >= 2.2.0c; handler in SimpleShell.cpp in 2.2.x, moved to
# SpindleAccessories.cpp in 2.3.x, which also reports it in status field 8): M331.3 turns on the
# "extendout" mode - the Ext output (dust extractor relay on the Carvera Air / CA1) is switched
# on and off together with the spindle; M332.3 turns the mode off. M331 without subcode is the
# chip-clearing mode; on CA1 it also drives the Ext output, but only if config.txt contains
# `accessory.chip_clear_switch extendout` (old config files do not), so M331.3 is the robust
# choice. Firmware 2.1.0c only knows M331/M332 as C1 "vacuum mode" (SimpleShell.cpp, ignores
# the subcode and does nothing on CARVERA_AIR), so the line is harmless but has no effect there.
AUTO_EXT_OUT = "M331.3 ( Auto Ext. Out: Ext output follows the spindle )"
# M331.3 stays active after the program (also after E-stop / Unlock) until M332.3.
AUTO_EXT_OUT_OFF = "M332.3 ( Auto Ext. Out off )"

# Which pcb2gcode output files go into the merged program, in machining order.
# Each entry: (file name, tool category). Tools of the same category and
# diameter share one tool number (e.g. outline cutter and milldrill end mill).
SINGLE_SIDED_ORDER = [
    ("drill.ngc", "drill"),
    ("front.ngc", "vbit"),
    ("milldrill.ngc", "endmill"),
    ("outline.ngc", "endmill"),
]
DOUBLE_SIDED_ORDER = [
    ("milldrill.ngc", "endmill"),
    ("drill.ngc", "drill"),
    ("front.ngc", "vbit"),
    ("outline.ngc", "endmill"),
    ("back.ngc", "vbit"),
]
# Order in which the files are scanned for tools (numbers come from the library, see ToolTable).
TOOL_ASSIGN_ORDER = ["front.ngc", "back.ngc", "outline.ngc", "drill.ngc", "milldrill.ngc"]
# Job role (tool library) of the tool(s) in each pcb2gcode output file.
FILE_ROLES = {"front.ngc": "isolation", "back.ngc": "isolation", "outline.ngc": "outline",
              "milldrill.ngc": "milldrill", "drill.ngc": "drill"}
# Tools that are not in the library are numbered from here downwards (skipping library numbers).
FALLBACK_NUMBER_START = 99

CATEGORY_NAMES = {"vbit": "V-bit", "endmill": "End mill", "drill": "Drill"}
# FreeCAD ShapeType names understood by the controller's FreeCAD parser
FC_TYPES = {"vbit": "VBit", "endmill": "Endmill", "drill": "Drill"}
OPERATION_NAMES = {
    "drill.ngc": "Drilling",
    "milldrill.ngc": "Milled holes",
    "front.ngc": "Isolation (front)",
    "back.ngc": "Isolation (back)",
    "outline.ngc": "Outline",
}

MSG_RE = re.compile(r"^\(MSG,\s*(.*?)\s*\)$")
DIAMETER_RE = re.compile(r"(\d+(?:\.\d+)?)\s*mm")
SPEED_RE = re.compile(r"^(?:G0?0\s+)?S(\d+(?:\.\d+)?)$")
TOOL_SELECT_RE = re.compile(r"^T\d+$")
DRILL_FEED_RE = re.compile(r"^G0?1\s*F(\d+(?:\.\d+)?)$")
DRILL_Z_RE = re.compile(r"^G0?1\s*Z(-\d+(?:\.\d+)?)$")


@dataclass
class ToolInfo:
    """What the program needs in the spindle for one tool number.

    spindle_rpm / feed_mm_min / depth_mm are the parameters the program actually uses with this
    tool (None = unknown, e.g. in unit tests without a parameter source).
    """

    number: int
    category: str  # vbit / endmill / drill (pcb2gcode output category)
    diameter: float
    name: str
    library_id: str | None = None
    angle_deg: float | None = None
    operations: list[str] = field(default_factory=list)
    spindle_rpm: float | None = None
    feed_mm_min: float | None = None
    depth_mm: float | None = None

    @property
    def type(self) -> str:
        return CATEGORY_NAMES.get(self.category, self.category)

    @property
    def in_library(self) -> bool:
        return self.library_id is not None

    def to_dict(self) -> dict:
        return {
            "number": self.number,
            "name": self.name,
            "type": self.type,
            "category": self.category,
            "diameter": self.diameter,
            "library_id": self.library_id,
            "in_library": self.in_library,
            "operations": list(self.operations),
            "spindle_rpm": self.spindle_rpm,
            "feed_mm_min": self.feed_mm_min,
            "depth_mm": self.depth_mm,
        }


def default_tool_name(category: str, diameter: float) -> str:
    return f"{CATEGORY_NAMES.get(category, category)} {format_diameter(diameter)} mm"


class ToolTable:
    """Assigns tool numbers to the tools of one program.

    Library tools use their stable library `number` (one number = one physical tool across all
    jobs, see tool_library.py) and are keyed by library id: sections using the same library tool
    share a T number, different library tools never do. Tools that are not in the library (e.g.
    a drill size without a library drill) get a number that no library tool uses, counting down
    from FALLBACK_NUMBER_START.

    `resolver(category, diameter, role)` returns the library Tool for a pcb2gcode tool (or None);
    `params(role, lib_tool, category, diameter)` returns {"spindle_rpm", "feed_mm_min", "depth_mm"}
    actually used by that section (or None).
    """

    def __init__(self, resolver=None, reserved_numbers=None, params=None):
        self.resolver = resolver
        self.params = params
        if reserved_numbers is None:
            reserved_numbers = getattr(resolver, "reserved_numbers", ())
        self.reserved = set(reserved_numbers)
        self.numbers = {}  # key -> tool number; key = ("lib", id) or ("fallback", category, diameter)
        self.tools: dict[int, ToolInfo] = {}
        self.loaded = None  # tool currently in the spindle while patching

    def register_file(self, path, category, role=None):
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if m := MSG_RE.match(line.strip()):
                    self.number(category, m.group(1), role)

    def _fallback_number(self) -> int:
        used = self.reserved | set(self.tools)
        for n in range(FALLBACK_NUMBER_START, 0, -1):
            if n not in used:
                return n
        raise ValueError("No free tool number left for a tool that is not in the library")

    def _resolve(self, category, diameter, role):
        if not self.resolver:
            return None
        return self.resolver(category, diameter, role)

    def number(self, category, message, role=None):
        m = DIAMETER_RE.search(message)
        if not m:
            raise ValueError(f"Cannot read tool diameter from '{message}'")
        diameter = round(float(m.group(1)), 3)
        lib_tool = self._resolve(category, diameter, role)
        key = ("lib", lib_tool.id) if lib_tool else ("fallback", category, diameter)
        if key in self.numbers:
            return self.numbers[key]
        if lib_tool:
            tool = getattr(lib_tool, "number", None)
            if tool is None:
                raise ValueError(f"Library tool {lib_tool.id!r} has no tool number")
            if tool in self.tools:
                raise ValueError(f"Tool number T{tool} of {lib_tool.id!r} is already used by "
                                 f"{self.tools[tool].name!r}")
        else:
            tool = self._fallback_number()
        self.numbers[key] = tool
        params = self.params(role, lib_tool, category, diameter) if self.params else None
        params = params or {}
        self.tools[tool] = ToolInfo(
            number=tool,
            category=category,
            # a library tool keeps its own diameter (pcb2gcode may print it rounded)
            diameter=round(lib_tool.diameter_mm, 3) if lib_tool else diameter,
            name=lib_tool.name if lib_tool else default_tool_name(category, diameter),
            library_id=lib_tool.id if lib_tool else None,
            angle_deg=getattr(lib_tool, "angle_deg", None) if lib_tool else None,
            spindle_rpm=params.get("spindle_rpm"),
            feed_mm_min=params.get("feed_mm_min"),
            depth_mm=params.get("depth_mm"),
        )
        return tool

    def mark_used(self, tool, operation):
        ops = self.tools[tool].operations
        if operation not in ops:
            ops.append(operation)

    def to_list(self):
        return [self.tools[n].to_dict() for n in sorted(self.tools)]

    def header(self) -> str:
        """Tool table comment block: controller-readable @FC lines + human readable lines."""
        lines = ["( Carvera PCB Workflow tool table )"]
        for n in sorted(self.tools):
            t = self.tools[n]
            fc = (f"(@FC|TOOL|number={n}|name={_comment_safe(t.name)}"
                  f"|type={FC_TYPES.get(t.category, t.category)}|diameter={format_diameter(t.diameter)}")
            if t.angle_deg:
                fc += f"|cuttingedgeangle={t.angle_deg:g}"
            lines.append(fc + ")")
        lines.append("( Tools: )")
        for n in sorted(self.tools):
            t = self.tools[n]
            lines.append(f"( T{n}: {_comment_safe(t.name)} - {t.category} {t.diameter:g}mm )")
        return "\n".join(lines) + "\n"


def _comment_safe(text: str) -> str:
    return re.sub(r"[()|;\r\n]", " ", text).strip()


# ---- M118 -------------------------------------------------------------------------------

# Characters allowed in M118 text (see module docstring).
_M118_ALLOWED = re.compile(r"[^A-Za-z0-9 .,:=/+_-]")
# Controller 2.1.0 preview (CNC.motionStart): G-code words that change its state - axes, feed,
# speed, G modes, tool, arc/cycle parameters. B C D E H M N O U V W are ignored or unused there.
_VIEWER_ACTIVE_LETTERS = set("XYZAFSGIJKLPQRT")
_M118_FORBIDDEN_WORDS = ("error", "alarm")
M118_MAX_LEN = 80


def _ascii(text: str) -> str:
    return (text.replace("°", "deg").replace("Ø", "D").replace("⌀", "D")
            .replace("µ", "u"))


def m118_text_is_safe(text: str) -> bool:
    if _M118_ALLOWED.search(text) or len(text) > M118_MAX_LEN:
        return False
    if any(w in text.lower() for w in _M118_FORBIDDEN_WORDS):
        return False
    if text[:1] in "<{[#^ ":
        return False
    # controller 2.1.0 viewer: the first word is "M118"; each following word starts at a
    # letter preceded by a non-letter once spaces are removed
    compact = text.replace(" ", "")
    for i, ch in enumerate(compact):
        if ch.isalpha() and (i == 0 or not compact[i - 1].isalpha()):
            if ch.upper() in _VIEWER_ACTIVE_LETTERS:
                return False
    return True


def m118_text(tool: ToolInfo) -> str:
    """Text for `M118 <text>` announcing a tool change; never contains unsafe characters."""
    dia = format_diameter(tool.diameter)
    name = _M118_ALLOWED.sub(" ", _ascii(tool.name))
    name = re.sub(r"\s+", " ", name).strip()
    candidates = [f"Change tool T{tool.number}: {name}, dia {dia} mm",
                  f"Change tool T{tool.number}, dia {dia} mm"]
    for text in candidates:
        if m118_text_is_safe(text):
            return text
    return f"Change tool T{tool.number}"


# ---- patching / merging ----------------------------------------------------------------

def atomic_write_text(path, text: str) -> None:
    """Write UTF-8 text via a temp file in the same directory + os.replace (no partial files)."""
    path = os.fspath(path)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp",
                               dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _fmt(value: float) -> str:
    return f"{value:.5f}".rstrip("0").rstrip(".") if value != int(value) else str(int(value))


def _same(a, b) -> bool:
    return abs(float(a) - float(b)) < 1e-6


def patch_gcode(path, category, tools: ToolTable, m118=True, write_patched=True, role=None,
                drill_z=None):
    """Rewrite one pcb2gcode file into a section of the merged Carvera program.

    - T<n> / M6 / M0 sequences become a single `M6 T<number>`
      (optionally preceded by an `M118` message naming the tool)
    - M3 gets the spindle speed (pcb2gcode puts it on a separate S line)
    - program-end codes (M2, M9) and no-op dwells are dropped
    - drilling (role "drill"): pcb2gcode drills every size with one feed/speed/depth; each tool
      block is rewritten to the parameters of its own library drill (ToolInfo.spindle_rpm /
      feed_mm_min / depth_mm). `drill_z` is the zdrill value pcb2gcode used.
    """
    name = os.path.basename(path)
    role = role or FILE_ROLES.get(name)
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()

    out = []
    speed = None
    tool = None
    operation = OPERATION_NAMES.get(name, name)
    rewrite_drill = role == "drill"
    for raw in lines:
        line = raw.strip()
        code = line.split("(", 1)[0].strip().upper()
        info = tools.tools.get(tool) if tool is not None else None

        if m := SPEED_RE.match(code):
            speed = m.group(1)
            continue
        if m := MSG_RE.match(line):
            tool = tools.number(category, m.group(1), role)
            out.append(f"( {m.group(1)} )")
            continue
        if TOOL_SELECT_RE.match(code) or code in ("M0", "M2", "M9", "G04 P0"):
            continue
        if code == "M6":
            if tool is None:
                raise ValueError(f"{path}: tool change without tool description")
            # skip a change to the tool that is already in the spindle (e.g. milldrill -> outline)
            if tool != tools.loaded:
                if m118:
                    out.append(f"M118 {m118_text(tools.tools[tool])}")
                out.append(f"M6 T{tool}")
                tools.loaded = tool
            tools.mark_used(tool, operation)
            continue
        if code == "M3":
            rpm = speed
            if rewrite_drill and info is not None and info.spindle_rpm is not None and (
                    speed is None or not _same(speed, info.spindle_rpm)):
                rpm = _fmt(info.spindle_rpm)
            out.append(f"M3 S{rpm}" if rpm else "M3")
            continue
        if rewrite_drill and info is not None:
            if re.match(r"^G8[1-9]\b", code) and (
                    (info.depth_mm is not None and drill_z is not None and not _same(info.depth_mm, drill_z))
                    or (info.spindle_rpm is not None and speed is not None and not _same(info.spindle_rpm, speed))):
                # canned cycles are disabled (nog81=1); per-drill parameters could not be applied
                raise ValueError(f"{path}: canned drilling cycle {line!r}: per-drill parameters cannot be applied")
            if (m := DRILL_FEED_RE.match(code)) and info.feed_mm_min is not None \
                    and not _same(m.group(1), info.feed_mm_min):
                out.append(f"G1 F{_fmt(info.feed_mm_min)}")
                continue
            if (m := DRILL_Z_RE.match(code)) and drill_z is not None and info.depth_mm is not None \
                    and _same(m.group(1), drill_z) and not _same(drill_z, info.depth_mm):
                out.append(f"G1 Z{_fmt(info.depth_mm)}")
                continue
        out.append(raw.rstrip())

    content = "\n".join(out).strip() + "\n"
    if write_patched:
        atomic_write_text(f"{path}_patched.nc", content)
    return content


@dataclass
class Section:
    file: str
    operation: str
    category: str
    tool_numbers: list[int]
    start_line: int  # 1-based, first line of the section in the merged file
    end_line: int  # 1-based, last line (inclusive)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class MergeResult:
    path: str
    tools: ToolTable
    sections: list[Section]


def merge_gcode(work_dir, order, merged_path, resolver=None, m118=True, auto_ext_out=False,
                category_overrides=None, reserved_numbers=None, params=None,
                drill_z=None) -> MergeResult:
    """Patch all existing pcb2gcode outputs in work_dir and write them as one Carvera program.

    reserved_numbers  tool numbers of the library (tools outside the library never get them);
                      default: resolver.reserved_numbers if the resolver has that attribute
    params            see ToolTable
    drill_z           zdrill used by pcb2gcode (needed to apply per-drill depths)
    """
    categories = dict(order)
    if category_overrides:
        categories.update(category_overrides)
    present = [name for name, _ in order if os.path.exists(os.path.join(work_dir, name))]

    tools = ToolTable(resolver, reserved_numbers=reserved_numbers, params=params)
    for name in TOOL_ASSIGN_ORDER:
        if name in present:
            tools.register_file(os.path.join(work_dir, name), categories[name], FILE_ROLES.get(name))

    # The tool table must come first: the controller stops scanning at the first G-code line.
    chunks = [tools.header() + "\n", PREAMBLE.strip() + "\n"]
    if auto_ext_out:
        chunks.append(AUTO_EXT_OUT + "\n")
    chunks.append("\n")

    sections = []
    line_no = sum(c.count("\n") for c in chunks)
    for name in present:
        category = categories[name]
        before = set(tools.numbers.values())
        body = patch_gcode(os.path.join(work_dir, name), category, tools, m118=m118,
                           role=FILE_ROLES.get(name), drill_z=drill_z)
        text = f"( {name} )\n{body}\n( {name} end )\n\n"
        used = [n for n in sorted(tools.tools) if OPERATION_NAMES.get(name, name) in tools.tools[n].operations]
        if set(tools.numbers.values()) != before:
            log.warning("%s introduced tools not seen while numbering", name)
        start = line_no + 1
        line_no += text.count("\n")
        sections.append(Section(file=name, operation=OPERATION_NAMES.get(name, name), category=category,
                                tool_numbers=used, start_line=start, end_line=line_no - 1))
        chunks.append(text)
    chunks.append(POSTAMBLE.strip() + "\n")
    if auto_ext_out:
        # M331.3 is sticky in the firmware (survives the end of the program): switch it off again
        # after the spindle has stopped
        chunks[-1] = chunks[-1].replace("M5\n", "M5\n" + AUTO_EXT_OUT_OFF + "\n", 1)

    atomic_write_text(merged_path, "".join(chunks))
    return MergeResult(path=str(merged_path), tools=tools, sections=sections)
