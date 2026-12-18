"""Status indicators, variant A (static/status-icons.js): every machine state maps to a shape + word, the
web link has connected / reconnecting / offline, the DOM is built without style attributes (CSP), the page
loads the module and its stylesheet, and the animations stop with prefers-reduced-motion."""

import json
import re
import subprocess

import pytest

from .test_static_smoke import NODE, SHIM, STATIC

SCRIPT = SHIM.split("vm.runInContext(`")[0] + r"""vm.runInContext(`
  const SI = window.cwStatusIcons;
  if (!SI) throw new Error("cwStatusIcons missing");
  const ms = (key, raw) => ({ key, raw, label: raw });
  const cases = [
    [{ offline: true }, {}, ms("off", "neznámý"), "unknown", "Stav neznámý"],
    [{}, { ready: false }, ms("off", "–"), "unknown", "Controller startuje…"],
    [{}, { connected: false }, ms("off", "N/A"), "off", "Odpojena"],
    [{}, { connected: true, state: "Idle" }, ms("idle", "Idle"), "idle", "Připojena"],
    [{ eta: "18:31" }, { connected: true, state: "Run", playing: true, progress: { percent: 42.4 } }, ms("run", "Run"), "run", "Běží 42 %"],
    [{}, { connected: true, state: "Idle", playing: true, progress: { percent: 50 } }, ms("run", "Run (prodleva)"), "run", "Běží 50 %"],
    [{}, { connected: true, state: "Tool", target_tool: 2 }, ms("tool", "Tool"), "tool", "Výměna nástroje"],
    [{}, { connected: true, state: "Hold", playing: true }, ms("tool", "Hold"), "hold", "Pozastavena"],
    [{}, { connected: true, state: "Pause" }, ms("tool", "Pause"), "hold", "Pozastavena"],
    [{}, { connected: true, state: "Alarm" }, ms("alarm", "Alarm"), "alarm", "Alarm"],
    [{}, { connected: true, state: "Home" }, ms("run", "Home"), "move", "Homing"],
    [{}, { connected: true, state: "Jog" }, ms("run", "Jog"), "move", "Jog"],
    [{}, { connected: true, state: "Wait" }, ms("tool", "Wait"), "unknown", "Čeká"],
    [{}, { connected: true, state: "Sleep" }, ms("off", "Sleep"), "idle", "Spánek"],
  ];
  for (const [opt, s, m, k, t] of cases) {
    const v = SI.carView(m, s, opt);
    if (v.k !== k || v.t !== t || !v.aria) throw new Error("carView " + JSON.stringify(s) + ": " + JSON.stringify(v));
  }
  const run = SI.carView(ms("run", "Run"), { connected: true, state: "Run", playing: true, progress: { percent: 42 } }, { eta: "18:31" });
  if (run.prog !== 42 || run.short !== "42 %" || run.s !== "≈ 18:31") throw new Error("run view: " + JSON.stringify(run));
  const tool = SI.carView(ms("tool", "Tool"), { connected: true, state: "Tool", target_tool: 2 }, {});
  if (tool.short !== "T2" || !/T2/.test(tool.aria)) throw new Error("tool view: " + JSON.stringify(tool));
  for (const k of ["ok", "retry", "lost"]) if (SI.webView(k).k !== k || !SI.webView(k).aria) throw new Error("webView " + k);
  // the drawing: shapes per state, no style attribute anywhere
  const walk = (n, f) => { f(n); for (const c of n.children || []) walk(c, f); };
  const shapes = {};
  for (const k of ["idle", "off", "run", "move", "hold", "tool", "alarm", "unknown"]) {
    const svg = SI.carSvg(k); let cls = [];
    walk(svg, (n) => { if (n.attrs && "style" in n.attrs) throw new Error("style attribute in " + k); if (n.attrs && n.attrs.class) cls.push(n.attrs.class); });
    shapes[k] = cls.join(" ");
  }
  if (!/dash/.test(shapes.off) || !/dash/.test(shapes.unknown) || /dash/.test(shapes.idle)) throw new Error("dashed outline only when disconnected / unknown");
  if (!/flute/.test(shapes.run) || /flute/.test(shapes.move) || !/loose/.test(shapes.tool)) throw new Error("run / tool shapes: " + JSON.stringify(shapes));
  let march = ""; walk(SI.webSvg("retry"), (n) => { if (n.attrs && n.attrs.class) march += n.attrs.class; });
  if (!/march/.test(march)) throw new Error("reconnecting web link marches");
  const host = document.createElement("span");
  host.setAttribute("role", "link");
  SI.apply(host, "car", run, " – otevřít Stav");
  if (host.getAttribute("role") !== "link" || !/42 %.*otevřít Stav/.test(host.getAttribute("aria-label"))) throw new Error("apply aria: " + host.getAttribute("aria-label"));
  if (!host.classList.contains("s-run") || !host.classList.contains("k-run")) throw new Error("apply classes: " + host.className);
  SI.apply(host, "car", SI.carView(ms("alarm", "Alarm"), { connected: true, state: "Alarm" }, {}));
  if (host.classList.contains("s-run") || host.classList.contains("k-run") || !host.classList.contains("k-alarm")) throw new Error("apply reclass: " + host.className);
`, ctx);
console.log("OK");
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_status_icons_map_every_state(tmp_path):
    shim = tmp_path / "si.js"
    shim.write_text(SCRIPT)
    r = subprocess.run([NODE, str(shim), json.dumps([str(STATIC / "status-icons.js")])], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-3000:]


def test_status_icons_wired_and_motion_safe():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    css = (STATIC / "status-icons.css").read_text(encoding="utf-8")
    assert "/static/status-icons.css" in html
    assert html.index("/static/status-icons.js") < html.index("/static/app.js")
    for i in ("state", "conn", "dev-pill"):
        assert re.search(rf'id="{i}"[^>]*class="si |class="si [^"]*"[^>]*id="{i}"', html), i
    assert 'class="chip off">Odpojeno' not in html  # the old pills are gone
    rm = css[css.index("prefers-reduced-motion"):]
    for a in (".flute", ".march", ".loose"):
        assert a in rm
    # dark theme has its own drawing colours (both the explicit choice and the system preference)
    assert css.count("--si-idle: #73dc67") == 2
