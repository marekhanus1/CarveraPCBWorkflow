"""Regenerate the hub's sample board "blink": KiCad board + project, DRC, Gerber/Excellon export.

Run with KiCad's own Python (it must import pcbnew), from any directory:

    <kicad>/bin/python3 carvera_web/sample/blink/build.py            # board + DRC + export
    <kicad>/bin/python3 carvera_web/sample/blink/build.py --no-export

kicad-cli is taken from $KICAD_CLI, else from PATH, else next to the Python interpreter.
Outputs (next to this script): blink.kicad_pcb, blink.kicad_pro, blink-F_Cu.gbr,
blink-Edge_Cuts.gbr, blink-PTH.drl, blink-NPTH.drl.

Layout: 20 x 15 mm, single-sided (F.Cu), the same pads and traces as the importer fixture
tests/data/import/kicad/blink-* (which stays hand-written and unchanged), but with a short
90 deg arc and a GND copper pour over the whole board (clearance 0.4 mm, copper-to-edge
0.5 mm, thermal reliefs) so the V-bit isolates only narrow channels around the traces.
Differences to the fixture: the mounting hole H1 has a GND pad (PTH, house style "every
mechanical hole on a GND pad") and the non-plated slot H2 a copper ring, so every hole sits
on copper and the hub's input check shows no warning.
Export = the settings the hub Help recommends: Gerber without X2, KiCad file names, no drill
marks; Excellon mm / decimal / absolute origin, PTH and NPTH in separate files.
"""
import json
import os
import shutil
import subprocess
import sys

import pcbnew

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "blink"
PCB = os.path.join(HERE, NAME + ".kicad_pcb")
H = 15.0          # board height (KiCad y grows downwards; the layout below is written y-up)
CLEARANCE = 0.4   # zone clearance and thermal gap
mm = pcbnew.FromMM


def P(x, y):
    return pcbnew.VECTOR2I(mm(x), mm(H - y))


def build():
    b = pcbnew.BOARD()
    b.SetCopperLayerCount(2)
    nets = {}

    def net(n):
        if n not in nets:
            ni = pcbnew.NETINFO_ITEM(b, n)
            b.Add(ni)
            nets[n] = ni
        return nets[n]

    # outline 20 x 15 mm
    for (x1, y1), (x2, y2) in (((0, 0), (20, 0)), ((20, 0), (20, 15)), ((20, 15), (0, 15)), ((0, 15), (0, 0))):
        s = pcbnew.PCB_SHAPE(b)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetStart(P(x1, y1))
        s.SetEnd(P(x2, y2))
        s.SetWidth(mm(0.1))
        b.Add(s)

    def fp(ref, x, y, pads):
        f = pcbnew.FOOTPRINT(b)
        f.SetReference(ref)
        f.Reference().SetVisible(False)
        f.Value().SetVisible(False)
        f.SetPosition(P(x, y))
        b.Add(f)
        for num, kind, shape, sx, sy, drill, n, dx, dy in pads:
            p = pcbnew.PAD(f)
            p.SetNumber(num)
            if kind == "smd":
                p.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
                p.SetLayerSet(p.SMDMask())
            elif kind == "npth_ring":  # unplated hole, copper on F.Cu around it
                p.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
                ls = p.UnplatedHoleMask()
                ls.AddLayer(pcbnew.F_Cu)
                p.SetLayerSet(ls)
            else:
                p.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
                p.SetLayerSet(p.PTHMask())
            p.SetShape(shape)
            p.SetSize(pcbnew.VECTOR2I(mm(sx), mm(sy)))
            if shape == pcbnew.PAD_SHAPE_ROUNDRECT:
                p.SetRoundRectRadiusRatio(0.25)
            if drill:
                if isinstance(drill, tuple):
                    p.SetDrillShape(pcbnew.PAD_DRILL_SHAPE_OBLONG)
                    p.SetDrillSize(pcbnew.VECTOR2I(mm(drill[0]), mm(drill[1])))
                else:
                    p.SetDrillSize(pcbnew.VECTOR2I(mm(drill), mm(drill)))
            p.SetPosition(P(x + dx, y + dy))
            if n:
                p.SetNet(net(n))
            f.Add(p)
        return f

    RR, CI, RE, OV = pcbnew.PAD_SHAPE_ROUNDRECT, pcbnew.PAD_SHAPE_CIRCLE, pcbnew.PAD_SHAPE_RECTANGLE, pcbnew.PAD_SHAPE_OVAL
    fp("R1", 4.5, 3, [("1", "smd", RR, 0.9, 1.2, None, "VLED", -1.5, 0), ("2", "smd", RR, 0.9, 1.2, None, "N_A", 1.5, 0)])
    fp("D1", 10, 7, [("1", "pth", CI, 1.6, 1.6, 0.8, "N_A", 0, 0)])
    fp("J2", 5, 12, [("1", "pth", CI, 1.6, 1.6, 0.8, "GND", 0, 0)])
    fp("D2", 15, 12, [("1", "pth", CI, 1.6, 1.6, 0.8, "N_A", 0, 0)])
    fp("J1", 16, 5, [("1", "pth", RE, 1.7, 1.7, 1.0, "VLED", -1, 0), ("2", "pth", OV, 1.7, 1.7, 1.0, "GND", 1, 0)])
    # mounting hole 3.2 mm with a 5 mm GND pad -> PTH file
    fp("H1", 3, 9, [("1", "pth", CI, 5.0, 5.0, 3.2, "GND", 0, 0)])
    # non-plated slot 2 x 1 mm with a copper ring (no net) -> NPTH file, G85 slot
    fp("H2", 5.5, 5, [("", "npth_ring", OV, 3.0, 2.0, (2.0, 1.0), None, 0, 0)])

    def track(a, b_, n):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(P(*a))
        t.SetEnd(P(*b_))
        t.SetWidth(mm(0.4))
        t.SetLayer(pcbnew.F_Cu)
        t.SetNet(net(n))
        b.Add(t)

    track((6, 3), (10, 3), "N_A"); track((10, 3), (10, 7), "N_A")                       # R1.2 -> D1
    track((3, 3), (3, 1.5), "VLED"); track((3, 1.5), (15, 1.5), "VLED"); track((15, 1.5), (15, 5), "VLED")  # R1.1 -> J1.1
    track((5, 12), (5, 13), "GND"); track((17, 5), (18.5, 5), "GND")                    # GND also routed
    track((18.5, 5), (18.5, 13.8), "GND"); track((18.5, 13.8), (6, 13.8), "GND")
    # D1 -> D2: short 90 deg arc around (15, 7)
    a = pcbnew.PCB_ARC(b)
    a.SetStart(P(10, 7))
    a.SetMid(P(15 - 5 * 0.70710678, 7 + 5 * 0.70710678))
    a.SetEnd(P(15, 12))
    a.SetWidth(mm(0.4))
    a.SetLayer(pcbnew.F_Cu)
    a.SetNet(net("N_A"))
    b.Add(a)
    # filled copper rectangle on GND (a Gerber region)
    s = pcbnew.PCB_SHAPE(b)
    s.SetShape(pcbnew.SHAPE_T_RECT)
    s.SetLayer(pcbnew.F_Cu)
    s.SetStart(P(4, 14))
    s.SetEnd(P(6, 13))
    s.SetFilled(True)
    s.SetWidth(0)
    s.SetNet(net("GND"))
    b.Add(s)

    b.GetDesignSettings().m_CopperEdgeClearance = mm(0.5)
    # GND pour over the whole board
    z = pcbnew.ZONE(b)
    z.SetLayer(pcbnew.F_Cu)
    z.SetNet(net("GND"))
    ol = z.Outline()
    ol.NewOutline()
    for x, y in ((0, 0), (20, 0), (20, 15), (0, 15)):
        ol.Append(mm(x), mm(H - y))
    z.SetLocalClearance(mm(CLEARANCE))
    z.SetMinThickness(mm(0.25))
    z.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL)
    z.SetThermalReliefGap(mm(CLEARANCE))
    z.SetThermalReliefSpokeWidth(mm(0.5))
    z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
    b.Add(z)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    b.Save(PCB)  # also writes blink.kicad_pro (design rules)
    print("saved", PCB)


def kicad_cli():
    c = os.environ.get("KICAD_CLI") or shutil.which("kicad-cli")
    if c:
        return c
    c = os.path.join(os.path.dirname(sys.executable), "kicad-cli")
    if os.path.exists(c):
        return c
    sys.exit("kicad-cli not found (set KICAD_CLI)")


def drc_and_export():
    cli = kicad_cli()
    rep = os.path.join(HERE, "drc.json")
    subprocess.run([cli, "pcb", "drc", "--format", "json", "--severity-all", "--refill-zones",
                    "-o", rep, PCB], check=True)
    with open(rep) as f:
        d = json.load(f)
    os.remove(rep)
    viol, unc = d.get("violations", []), d.get("unconnected_items", [])
    print("DRC: %d violations, %d unconnected" % (len(viol), len(unc)))
    for v in viol + unc:
        print("  ", v.get("severity"), v.get("type"), v.get("description"))
    if viol or unc:
        sys.exit("DRC is not clean")
    subprocess.run([cli, "pcb", "export", "gerbers", "--layers", "F.Cu,Edge.Cuts", "--no-x2", "--no-netlist",
                    "--no-protel-ext", "--check-zones", "-o", HERE + os.sep, PCB], check=True)
    subprocess.run([cli, "pcb", "export", "drill", "--format", "excellon", "--excellon-units", "mm",
                    "--excellon-zeros-format", "decimal", "--drill-origin", "absolute", "--excellon-separate-th",
                    "-o", HERE + os.sep, PCB], check=True)
    for extra in (NAME + "-job.gbrjob", NAME + ".kicad_prl"):  # not needed by the hub / per-user view state
        if os.path.exists(os.path.join(HERE, extra)):
            os.remove(os.path.join(HERE, extra))


if __name__ == "__main__":
    build()
    if "--no-export" not in sys.argv:
        drc_and_export()
