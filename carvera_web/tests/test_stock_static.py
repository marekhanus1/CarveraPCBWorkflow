"""Frontend smoke test of the reused stock UI (node + the DOM shim of test_static_smoke): used areas of a
stock are drawn and checked by the layout editor, the origin sentence of a reused stock."""

import json
import subprocess

import pytest

from .test_static_smoke import NODE, SHIM, STATIC

SCRIPT = SHIM.split("vm.runInContext(`")[0] + r"""vm.runInContext(`
  const job = { id: "20260101-000000-abcdef", name: "Druhý", type: "pcb", status: "draft",
    stock: { w: 100, h: 160 }, spacing: 2, stock_mode: "used", stock_id: "20260101-000000-abcd",
    stock_info: { mode: "used", id: "20260101-000000-abcd", name: "Cuprextit 1", w: 100, h: 160, free_pct: 80, areas: [
      { id: "a1", x0: 0, y0: 0, x1: 30, y1: 30, kind: "board", label: "blink", job_name: "První", status: "used", own: false },
      { id: "a2", x0: 50, y0: 50, x1: 60, y1: 60, kind: "board", label: "x", job_name: "Druhý", status: "maybe", own: true }] },
    boards: [{ id: "b1", name: "blink", size: { w: 20, h: 15 }, files: {}, placement: { x: 5, y: 5, rot: 0 } }] };
  if (cwUsedAreas(job).length !== 1) throw new Error("cwUsedAreas: own areas are not obstacles");
  const ed = cwLayoutEditor({ jobId: job.id, previewUrl: () => "/x.svg", post: async () => ({ job }), onJob() {}, onState() {} });
  ed.update(job);
  const iss = ed.issues();
  if (iss.length !== 1 || !/zasahuje do vyfrézované části cuprextitu [(]job „První“[)]/.test(iss[0])) throw new Error("issues: " + JSON.stringify(iss));
  ed.update(Object.assign({}, job, { boards: [Object.assign({}, job.boards[0], { placement: { x: 30, y: 0, rot: 0 } })] }));
  if (ed.issues().length) throw new Error("touching the used area is fine: " + JSON.stringify(ed.issues()));
  // a job without the evidence: nothing drawn, no new issue
  if (cwUsedAreas({ stock_mode: "new", stock_info: { mode: "new" } }).length) throw new Error("new stock has no areas");
  if (!/neodlepuj ani neposouvej/.test(jbOriginText(job)) || jbOriginText({ stock: { w: 1, h: 1 }, stock_mode: "new" }) !== cwOriginText(true))
    throw new Error("origin text of a reused stock");
  if (!/rozpracovaném cuprextitu Cuprextit 1/.test(jbStockLabel(job))) throw new Error("jbStockLabel");
  const map = jbStockMap(job.stock_info);
  if (!map || map.children.length !== 3) throw new Error("jbStockMap");
`, ctx);
console.log("OK");
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_layout_editor_used_areas(tmp_path):
    f = tmp_path / "stock.js"
    f.write_text(SCRIPT)
    files = [str(STATIC / n) for n in ("preview.js", "layout-editor.js", "jobs-board.js")]
    r = subprocess.run([NODE, str(f), json.dumps(files)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-3000:]
