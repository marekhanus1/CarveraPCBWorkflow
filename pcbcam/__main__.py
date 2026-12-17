"""Command line: python -m pcbcam --front F_Cu.gbr --outline Edge_Cuts.gbr --drill PTH.drl --job-dir out"""

import argparse
import json
import logging
import math
import sys

from . import PcbCamError, ToolLibraryError, generate_job


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m pcbcam", description=__doc__)
    p.add_argument("--job-dir", required=True)
    p.add_argument("--front")
    p.add_argument("--back")
    p.add_argument("--outline")
    p.add_argument("--drill")
    p.add_argument("--library", help="tool library JSON (default: tool_library.json)")
    p.add_argument("--tool", action="append", default=[], metavar="ROLE=ID",
                   help="isolation/outline/milldrill/drill tool id from the library")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="pcb2gcode option override")
    p.add_argument("--drills", help="available drill diameters, comma separated (mm)")
    p.add_argument("--drill-tolerance", type=float, default=None, metavar="MM",
                   help="snap a hole to an available drill only within +-MM (default 0.15)")
    p.add_argument("--no-m118", action="store_true", help="no M118 tool-change messages")
    p.add_argument("--auto-ext-out", action="store_true", help="emit M331.3 (Community firmware >= 2.2.0c)")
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
    if a.drill_tolerance is not None:
        if not (math.isfinite(a.drill_tolerance) and 0 <= a.drill_tolerance <= 1):
            p.error("--drill-tolerance must be between 0 and 1 mm")
        extra["drill_tolerance"] = a.drill_tolerance
    try:
        result = generate_job(a.job_dir, front=a.front, back=a.back, outline=a.outline, drill=a.drill,
                              tools=pairs(a.tool), settings=pairs(a.set), drills_available=drills,
                              options={"m118_tool_messages": not a.no_m118, "auto_ext_out": a.auto_ext_out},
                              library_path=a.library, **extra)
    except (PcbCamError, ToolLibraryError, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps({"gcode": str(result.gcode_path), "tools": [t.to_dict() for t in result.tools],
                      "warnings": result.warnings}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
