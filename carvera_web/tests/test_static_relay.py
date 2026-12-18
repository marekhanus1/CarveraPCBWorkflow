"""Frontend for the remote access through the relay: no team anywhere, identity from /api/info.user, chunked
uploads (static/upload.js run in node with a fake transport), relay-aware texts, CSP (no inline scripts)."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
NODE = shutil.which("node")


def _read(name):
    return (STATIC / name).read_text(encoding="utf-8")


def test_no_team_in_the_ui():
    for name in ("app.js", "jobs-board.js", "stats.js", "layout-editor.js", "index.html", "upload.js"):
        t = _read(name)
        assert "/api/teams" not in t, name
        assert "user-team" not in t and "team-list" not in t, name
        assert not re.search(r"\.team\b", t), name
        assert "Tým" not in t and "týmu" not in t, name


def test_identity_header_carries_only_the_name():
    t = _read("app.js")
    assert 'JSON.stringify({ name: localUser.name })' in t
    # through the relay the identity is fixed: no dialog, no header
    assert "setRelayUser(info.user)" in t
    assert "if (relayUser) return Promise.resolve(!force);" in t


def test_upload_js_loaded_before_app_and_no_inline_scripts():
    html = _read("index.html")
    srcs = re.findall(r'<script src="/static/([^"]+)"', html)
    assert srcs.index("upload.js") < srcs.index("app.js")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "inline script breaks the CSP"
    assert not re.search(r'\sstyle="', html) and not re.search(r'\son[a-z]+="', html)


def test_relay_texts():
    t = _read("app.js")
    assert "Úlohu spustíš v Controlleru u stroje." in t
    assert "Notebook u stroje je offline" in t
    for code in ("uplink_offline", "relay_busy", "timeout"):
        assert code + ":" in t
    assert "localhost" not in t


NODE_TEST = r"""
const vm = require("vm"), fs = require("fs");
const ctx = { console, setTimeout, clearTimeout, Promise, FormData, Blob, File, Error, Number, Math, Map, Set, Object, String, JSON,
  encodeURIComponent };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8") + "\n;globalThis.cwUpload = cwUpload;", ctx);
const U = ctx.cwUpload;
const assert = (c, m) => { if (!c) throw new Error("assert: " + m); };
const MB = (n, ch = "a") => new File([ch.repeat(n)], `f${n}.nc`);
(async () => {
  // 1) no limits from the server (older hub): the original form goes out as it is
  let posted = null;
  const r0 = await U.sendForm(() => { const fd = new FormData(); fd.append("file", MB(50)); return fd; },
    { limits: { gcode_mb: 200 }, req: async () => { throw new Error("no chunk API call expected"); },
      post: async (build) => { posted = build(); return { ok: true, n: 0 }; } });
  assert(r0.n === 0 && posted.get("file").size === 50, "plain upload");

  // 2) one big file through the chunk API, a small one stays in the form, one chunk fails once (retried)
  const calls = []; let failOnce = true;
  const req = async (method, url, body, o) => {
    calls.push([method, url, body instanceof Blob ? body.size : body]);
    if (method === "POST") return { id: "u1", chunk_bytes: 4 };
    if (method === "PUT") {
      if (failOnce && /offset=4$/.test(url)) { failOnce = false; const e = new Error("net"); e.code = "network"; throw e; }
      const off = Number(/offset=(\d+)/.exec(url)[1]);
      if (o && o.onProgress) o.onProgress(body.size);
      return { received: off + body.size };
    }
    return { ok: true };
  };
  const prog = [];
  let form = null;
  const big = new File(["0123456789"], "dir/big.nc");
  const res = await U.sendForm(() => { const fd = new FormData(); fd.append("mode", "fill"); fd.append("files", big, "dir/big.nc");
      fd.append("files", MB(2), "small.gbr"); return fd; },
    { limits: { chunk_threshold: 5, chunk_bytes: 8 }, req, onProgress: (p) => prog.push(p),
      post: async (build, p) => { form = build(); p(0.5); p(1); return { ok: true, job: 1 }; } });
  assert(res.job === 1, "result of the final request");
  const init = calls[0];
  assert(init[0] === "POST" && init[1] === "/api/uploads" && init[2].filename === "dir/big.nc" && init[2].size === 10 && init[2].field === "files", "session " + JSON.stringify(init));
  const puts = calls.filter((c) => c[0] === "PUT").map((c) => c[1].replace("/api/uploads/u1?offset=", "") + ":" + c[2]);
  assert(JSON.stringify(puts) === JSON.stringify(["0:4", "4:4", "4:4", "8:2"]), "chunks " + JSON.stringify(puts));
  const entries = [...form.entries()].map(([k, v]) => k + "=" + (typeof v === "string" ? v : v.name));
  assert(JSON.stringify(entries) === JSON.stringify(["mode=fill", "upload_ref=u1", "files=small.gbr"]), "final form " + JSON.stringify(entries));
  assert(!calls.some((c) => c[0] === "DELETE"), "no cleanup after success");
  for (let i = 1; i < prog.length; i++) assert(prog[i] >= prog[i - 1] - 1e-9, "progress goes back " + prog);
  assert(Math.abs(prog[prog.length - 1] - 1) < 1e-9 && prog[0] < 0.9, "progress " + prog);

  // 3) a chunk that keeps failing: 1 try + 3 retries, then the session is deleted and the error comes back
  const c3 = [];
  const bad = async (method, url, body) => { c3.push(method); if (method === "POST") return { id: "u2", chunk_bytes: 4 };
    if (method === "PUT") { const e = new Error("busy"); e.status = 503; e.code = "relay_busy"; throw e; } return { ok: true }; };
  let err = null;
  try { await U.sendForm(() => { const fd = new FormData(); fd.append("file", MB(10)); return fd; },
    { limits: { chunk_threshold: 5 }, req: bad, post: async () => ({ ok: true }) }); } catch (e) { err = e; }
  assert(err && err.code === "relay_busy", "error passed on");
  assert(c3.filter((m) => m === "PUT").length === 4 && c3[c3.length - 1] === "DELETE", "retries " + c3);

  // 4) a refusal (4xx) is not retried
  const c4 = [];
  const refuse = async (method) => { c4.push(method); if (method === "POST") return { id: "u3" };
    if (method === "PUT") { const e = new Error("x"); e.status = 400; throw e; } return {}; };
  try { await U.sendForm(() => { const fd = new FormData(); fd.append("file", MB(10)); return fd; },
    { limits: { chunk_threshold: 5 }, req: refuse, post: async () => ({}) }); } catch (e) { /* expected */ }
  assert(c4.filter((m) => m === "PUT").length === 1, "4xx retried " + c4);

  // 5) files under the threshold that together do not fit into one request: the largest go through the chunk API
  const set = U.pickChunked([["a", MB(40)], ["b", MB(30)], ["c", MB(20)], ["t", "x"]], { chunk_threshold: 64, max_request_bytes: 60 });
  assert(set.has(0) && !set.has(2) && !set.has(3), "pickChunked " + [...set]);
  assert(U.pickChunked([["a", MB(400)]], {}).size === 0, "no threshold -> no chunks");
  console.log("OK");
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_chunked_upload_helper(tmp_path):
    script = tmp_path / "upload_test.js"
    script.write_text(NODE_TEST)
    r = subprocess.run([NODE, str(script), str(STATIC / "upload.js")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, (r.stdout + r.stderr)[-3000:]


def test_uplink_offline_note_local_page_only():
    """Local page: a quiet note when the uplink is enabled but not connected; never on relayed pages."""
    html, js, css = _read("index.html"), _read("app.js"), _read("style.css")
    m = re.search(r'<p id="uplink-note" class="([^"]+)"[^>]*>(.*?)</p>', html)
    assert m and "hidden" in m.group(1).split() and "uplink-note" in m.group(1).split()
    assert "Vzdálený přístup (relay) je offline – hub běží lokálně" in m.group(2)
    assert ".uplink-note {" in css
    assert ("infoKnown && !relayMode && !!uplinkState && uplinkState.enabled === true "
            "&& uplinkState.connected === false") in js
    assert "setUplinkNote(info.uplink);" in js and "else refreshUplink();" in js
    assert "if (uplinkState) refreshUplink();" in js  # periodic re-check (30 s timer)
