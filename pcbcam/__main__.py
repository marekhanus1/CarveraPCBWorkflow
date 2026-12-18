"""Command line: python -m pcbcam --front F_Cu.gbr --outline Edge_Cuts.gbr --drill PTH.drl --job-dir out"""

import argparse
import json
import logging
import math
import sys

from . import PcbCamError, ToolLibraryError, ValidationError, generate_job
from .validate import ROTATE_CLI_HINT, ROTATE_HINT, is_rotation_message


def _print_message(m: dict) -> None:
    text = m["message"]
    if is_rotation_message(m):
        # web step reference -> CLI instruction
        text = text.replace(ROTATE_HINT, ROTATE_CLI_HINT) if ROTATE_HINT in text else f"{text} ({ROTATE_CLI_HINT})"
    print(f"{m['level']}: {text}", file=sys.stderr)


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m pcbcam", description=__doc__)
    p.add_argument("--job-dir", required=True)
    p.add_argument("--front")
    p.add_argument("--back")
    p.add_argument("--outline")
    p.add_argument("--drill", action="append", default=None,
                   help="drill file; repeat for several files (PTH + NPTH are merged)")
    p.add_argument("--double-sided", action="store_true",
                   help="two programs (side A top, side B bottom after flipping); needs --back and --stock")
    p.add_argument("--stock", metavar="W,H[,T]", help="stock blank size in mm (width, height, thickness)")
    p.add_argument("--flip-axis", choices=("x", "y"), default="x",
                   help="double-sided: x = flip left<->right, y = top<->bottom")
    p.add_argument("--boards", metavar="JSON", help="panel: JSON file with a list of boards (see generate_job)")
    p.add_argument("--library", help="tool library JSON (default: tool_library.json)")
    p.add_argument("--tool", action="append", default=[], metavar="ROLE=ID",
                   help="isolation/outline/milldrill/drill tool id from the library")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="pcb2gcode option override")
    p.add_argument("--drills", help="available drill diameters, comma separated (mm)")
    p.add_argument("--drill-tolerance", type=float, default=None, metavar="MM",
                   help="snap a hole to an available drill only within +-MM (default 0.15)")
    p.add_argument("--no-m118", action="store_true", help="no M118 tool-change messages")
    p.add_argument("--auto-ext-out", dest="auto_ext_out", action="store_true", default=True,
                   help="emit M331.3/M332.3 = dust extraction on Ext Out follows the spindle "
                        "(Community firmware >= 2.2.0c; default on, flag kept for compatibility)")
    p.add_argument("--no-auto-ext-out", dest="auto_ext_out", action="store_false",
                   help="do not emit M331.3/M332.3 (Auto Ext. Out)")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(levelname)s %(message)s")

    def pairs(items):
        out = {}
        for item in items:
            key, sep, value = item.partition("=")
            if not sep:
                p.error(f"expected KEY=VALUE, got {item!r}")
            out[key] = value
        return out

    drills = None
    if a.drills is not None:
        try:
            drills = [float(d) for d in a.drills.split(",") if d.strip()]
        except ValueError:
            p.error(f"--drills: expected comma separated numbers (mm), got {a.drills!r}")
        if not all(math.isfinite(d) and d > 0 for d in drills):
            p.error(f"--drills: diameters must be finite numbers > 0, got {a.drills!r}")
    extra = {}
    if a.stock:
        try:
            vals = [float(v) for v in a.stock.split(",")]
        except ValueError:
            p.error(f"--stock: expected W,H[,T] in mm, got {a.stock!r}")
        if len(vals) not in (2, 3):
            p.error(f"--stock: expected W,H[,T] in mm, got {a.stock!r}")
        extra["stock"] = dict(zip(("w", "h", "t"), vals))
    if a.boards:
        try:
            with open(a.boards, encoding="utf-8") as f:
                extra["boards"] = json.load(f)
        except (OSError, ValueError) as e:
            p.error(f"--boards: {e}")
    if a.double_sided:
        extra.update(double_sided=True, flip_axis=a.flip_axis)
    if a.drill_tolerance is not None:
        if not (math.isfinite(a.drill_tolerance) and 0 <= a.drill_tolerance <= 1):
            p.error("--drill-tolerance must be between 0 and 1 mm")
        extra["drill_tolerance"] = a.drill_tolerance
    try:
        result = generate_job(a.job_dir, front=a.front, back=a.back, outline=a.outline, drill=a.drill,
                              tools=pairs(a.tool), settings=pairs(a.set), drills_available=drills,
                              options={"m118_tool_messages": not a.no_m118, "auto_ext_out": a.auto_ext_out},
                              library_path=a.library, **extra)
    except ValidationError as e:
        for m in e.messages:
            _print_message(m)
        return 1
    except (PcbCamError, ToolLibraryError, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for m in result.messages:
        _print_message(m)
    print(json.dumps({"gcode": str(result.gcode_path), "tools": [t.to_dict() for t in result.tools],
                      "board": result.board, "messages": result.messages, "warnings": result.warnings,
                      "outputs": [{"file": o["file"], "side": o["side"], "title": o["title"]} for o in result.outputs],
                      "boards": result.boards, "alignment_pins": result.alignment_pins},
                     indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
