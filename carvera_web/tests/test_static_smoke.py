"""Smoke test of the frontend modules in node with a tiny DOM shim: load preview.js, layout-editor.js and
jobs-board.js in one context and build the layout editor (cwLayoutEditor + update(job)) and a preview.
`node --check` only parses – a use before `const` (TDZ ReferenceError) shows only when the code runs
(c53849f: the layout editor threw on init and every PCB job detail stayed empty)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
NODE = shutil.which("node")

SHIM = r"""
const vm = require("vm"), fs = require("fs");
class ClassList { constructor() { this.s = new Set(); } add(...c) { c.forEach((x) => this.s.add(x)); }
  remove(...c) { c.forEach((x) => this.s.delete(x)); } contains(c) { return this.s.has(c); }
  toggle(c, on) { if (on === undefined) on = !this.s.has(c); if (on) this.s.add(c); else this.s.delete(c); return on; } }
class El {
  constructor(tag) { this.tagName = String(tag).toUpperCase(); this.children = []; this.parentElement = null; this.classList = new ClassList();
    this.style = {}; this.dataset = {}; this.attrs = {}; this.listeners = {}; this.textContent = ""; this.value = ""; this.title = "";
    this.clientWidth = 800; this.clientHeight = 600; this.naturalWidth = 0; this.naturalHeight = 0; this.options = []; }
  set className(v) { this.classList = new ClassList(); String(v || "").split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c)); }
  get className() { return [...this.classList.s].join(" "); }
  append(...k) { for (const c of k) { if (c && typeof c === "object") { if (c.parentElement) c.remove(); c.parentElement = this; this.children.push(c);
    if (c.tagName === "OPTION") this.options.push(c); } } }
  appendChild(c) { this.append(c); return c; } prepend(...k) { this.append(...k); }
  replaceChildren(...k) { this.children.forEach((c) => { c.parentElement = null; }); this.children = []; this.options = []; this.append(...k); }
  remove() { const p = this.parentElement; if (p) { p.children = p.children.filter((x) => x !== this); this.parentElement = null; } }
  insertBefore(c) { this.append(c); return c; } before(...k) { if (this.parentElement) this.parentElement.append(...k); }
  after(...k) { if (this.parentElement) this.parentElement.append(...k); }
  setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; } hasAttribute(k) { return k in this.attrs; }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); } removeEventListener() {}
  dispatchEvent(e) { (this.listeners[e.type] || []).forEach((f) => f(e)); return true; }
  focus() {} blur() {} click() {} scrollIntoView() {} setPointerCapture() {} releasePointerCapture() {}
  querySelector() { return null; } querySelectorAll() { return []; } closest() { return null; } contains() { return false; }
  getBoundingClientRect() { return { left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600 }; }
}
class Option extends El { constructor(text, value) { super("option"); this.textContent = text; this.value = value; } }
const document = { createElement: (t) => new El(t), createElementNS: (ns, t) => new El(t), createTextNode: (t) => ({ textContent: t }),
  getElementById: () => null, querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, activeElement: null,
  hidden: false, body: new El("body"), documentElement: new El("html") };
const store = () => { const m = new Map(); return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) }; };
const ctx = { document, Option, console, setTimeout, clearTimeout, setInterval, clearInterval, Promise, JSON, Math, Date, Map, Set,
  Number, String, Array, Object, Error, URLSearchParams, CustomEvent: class { constructor(type, o) { this.type = type; this.detail = o && o.detail; } },
  Event: class { constructor(type) { this.type = type; } }, getComputedStyle: () => ({ paddingLeft: "0", paddingRight: "0" }),
  sessionStorage: store(), localStorage: store(), matchMedia: () => ({ matches: false, addEventListener() {} }),
  requestAnimationFrame: (f) => setTimeout(f, 0), location: { hash: "" }, navigator: { userAgent: "node" }, Node: { TEXT_NODE: 3 } };
ctx.window = ctx; ctx.window.addEventListener = () => {};
vm.createContext(ctx);
const files = JSON.parse(process.argv[2]);
for (const f of files) vm.runInContext(fs.readFileSync(f, "utf8"), ctx, { filename: f });
vm.runInContext(`
  const job = { id: "20260101-000000-abcdef", name: "Blink", type: "pcb", status: "draft",
    stock: { w: 100.5, h: 70 }, spacing: 2.5,
    boards: [{ id: "b1", name: "blink", size: { w: 20, h: 15 }, files: {}, placement: { x: -2.5, y: 0, rot: 90 } },
             { id: "b2", name: "blink", copy_of: "b1", size: { w: 20, h: 15 }, files: {}, placement: { x: 30, y: 0, rot: 0 } }] };
  const ed = cwLayoutEditor({ jobId: job.id, previewUrl: () => "/x.svg", post: async () => ({ job }), onJob() {}, onState() {} });
  ed.update(job);
  // JA-08: layout errors in words (b1 rotated 90° at x = -2,5 sticks out of the stock on the left)
  const iss = ed.issues();
  if (iss.length !== 1 || !/^Deska blink přečnívá cuprextit vlevo o 2,5/.test(iss[0])) throw new Error("issues: " + JSON.stringify(iss));
  ed.update(Object.assign({}, job, { boards: job.boards.map((b) => Object.assign({}, b, { placement: { x: 5, y: 5, rot: 0 } })) }));
  const ov = ed.issues();
  if (ov.length !== 1 || !/^Desky blink a blink se překrývají o 20 × 15/.test(ov[0])) throw new Error("overlap: " + JSON.stringify(ov));
  ed.update(Object.assign({}, job, { stock: null }));
  if (!ed.el || ed.isDirty()) throw new Error("layout editor: no element / dirty after load");
  if (typeof cwPreview === "function") cwPreview({ url: () => "/p.svg", layers: [], toggles: [], size: "20 × 15 mm", alt: "x" });
  if (typeof jbSizeText === "function" && jbSizeText(job.boards[0]) === "") throw new Error("jbSizeText empty");
  if (typeof jbReplaceExport !== "function") throw new Error("jbReplaceExport (JQ-06 hook for app.js)");
  // JA-09: one work-origin sentence per state (step 3 lead + step 6)
  if (!/roh cuprextitu/.test(cwOriginText(true)) || !/roh desky/.test(cwOriginText(false))) throw new Error("cwOriginText");
  if (jbOriginText({ stock: { w: 100, h: 70 } }) !== cwOriginText(true) || jbOriginText({ stock: null }) !== cwOriginText(false)) throw new Error("jbOriginText");
`, ctx);
console.log("OK");
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_frontend_modules_load_and_layout_editor_builds(tmp_path):
    shim = tmp_path / "smoke.js"
    shim.write_text(SHIM)
    files = [str(STATIC / n) for n in ("preview.js", "layout-editor.js", "jobs-board.js")]
    r = subprocess.run([NODE, str(shim), json.dumps(files)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-3000:]


def test_work_origin_text_is_not_contradicted():
    """JA-09: the origin is described only by cwOriginText (layout-editor.js) – no fixed sentence that says
    "cuprextit" for a job without a stock (or "deska" with one)."""
    for n in ("index.html", "jobs-board.js", "layout-editor.js"):
        t = (STATIC / n).read_text(encoding="utf-8")
        assert "Počátek (0, 0) je levý dolní roh cuprextitu" not in t
        assert "G-code má počátek v levém dolním rohu desky" not in t
