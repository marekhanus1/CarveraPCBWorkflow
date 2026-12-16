"""Post-processing of pcb2gcode output into a single Carvera program.

- the per-operation .ngc files are merged in machining order,
- tool numbers are assigned project wide (same category + diameter = same number),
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
# Order in which tool numbers are assigned: V-bit 1, outline cutter 2, drills 3, 4, 5...
TOOL_ASSIGN_ORDER = ["front.ngc", "back.ngc", "outline.ngc", "drill.ngc", "milldrill.ngc"]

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


@dataclass
class ToolInfo:
    """What the program needs in the spindle for one tool number."""

    number: int
    category: str  # vbit / endmill / drill (pcb2gcode output category)
    diameter: float
    name: str
    library_id: str | None = None
    angle_deg: float | None = None
    operations: list[str] = field(default_factory=list)

    @property
    def type(self) -> str:
        return CATEGORY_NAMES.get(self.category, self.category)

    def to_dict(self) -> dict:
        return {
            "number": self.number,
            "name": self.name,
            "type": self.type,
            "category": self.category,
            "diameter": self.diameter,
            "library_id": self.library_id,
            "operations": list(self.operations),
        }


def default_tool_name(category: str, diameter: float) -> str:
    return f"{CATEGORY_NAMES.get(category, category)} {format_diameter(diameter)} mm"


class ToolTable:
    """Assigns project-wide tool numbers to (category, diameter) pairs.

    `resolver(category, diameter)` may return a library Tool (or None) used to name the tool.
    """

    def __init__(self, resolver=None):
        self.resolver = resolver
        self.numbers = {}  # (category, diameter) -> tool number
        self.tools: dict[int, ToolInfo] = {}
        self.loaded = None  # tool currently in the spindle while patching

    def register_file(self, path, category):
        with open(path) as f:
            for line in f:
                if m := MSG_RE.match(line.strip()):
                    self.number(category, m.group(1))

    def number(self, category, message):
        m = DIAMETER_RE.search(message)
        if not m:
            raise ValueError(f"Cannot read tool diameter from '{message}'")
        key = (category, round(float(m.group(1)), 3))
        if key not in self.numbers:
            tool = len(self.numbers) + 1
            self.numbers[key] = tool
            lib_tool = self.resolver(*key) if self.resolver else None
            self.tools[tool] = ToolInfo(
                number=tool,
                category=category,
                diameter=key[1],
                name=lib_tool.name if lib_tool else default_tool_name(*key),
                library_id=lib_tool.id if lib_tool else None,
                angle_deg=getattr(lib_tool, "angle_deg", None) if lib_tool else None,
            )
        return self.numbers[key]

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

def patch_gcode(path, category, tools: ToolTable, m118=True, write_patched=True):
    """Rewrite one pcb2gcode file into a section of the merged Carvera program.

    - T<n> / M6 / M0 sequences become a single `M6 T<global number>`
      (optionally preceded by an `M118` message naming the tool)
    - M3 gets the spindle speed (pcb2gcode puts it on a separate S line)
    - program-end codes (M2, M9) and no-op dwells are dropped
    """
    with open(path) as f:
        lines = f.read().splitlines()

    out = []
    speed = None
    tool = None
    operation = OPERATION_NAMES.get(os.path.basename(path), os.path.basename(path))
    for raw in lines:
        line = raw.strip()
        code = line.split("(", 1)[0].strip().upper()

        if m := SPEED_RE.match(code):
            speed = m.group(1)
            continue
        if m := MSG_RE.match(line):
            tool = tools.number(category, m.group(1))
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
            out.append(f"M3 S{speed}" if speed else "M3")
            continue
        out.append(raw.rstrip())

    content = "\n".join(out).strip() + "\n"
    if write_patched:
        with open(f"{path}_patched.nc", "w") as f:
            f.write(content)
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
                category_overrides=None) -> MergeResult:
    """Patch all existing pcb2gcode outputs in work_dir and write them as one Carvera program."""
    categories = dict(order)
    if category_overrides:
        categories.update(category_overrides)
    present = [name for name, _ in order if os.path.exists(os.path.join(work_dir, name))]

    tools = ToolTable(resolver)
    for name in TOOL_ASSIGN_ORDER:
        if name in present:
            tools.register_file(os.path.join(work_dir, name), categories[name])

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
        body = patch_gcode(os.path.join(work_dir, name), category, tools, m118=m118)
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

    with open(merged_path, "w") as f:
        f.write("".join(chunks))
    return MergeResult(path=str(merged_path), tools=tools, sections=sections)
