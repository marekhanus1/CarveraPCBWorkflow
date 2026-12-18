"""Nápověda (static/help.js): the page module loads and renders every sub-page in node with the DOM shim of
test_static_smoke.py; the photo list help/img/fotky.json matches the files in the folder; the page is wired
into index.html / app.js."""

import json
import re
import shutil
import subprocess

import pytest

from carvera_web.tests.test_static_smoke import SHIM, STATIC

NODE = shutil.which("node")

RUN = r"""
vm.runInContext(`
  const m = window.CW_PAGES && window.CW_PAGES.napoveda;
  if (!m || typeof m.mount !== "function" || typeof m.docTitle !== "function") throw new Error("CW_PAGES.napoveda missing");
  const root = document.createElement("main");
  m.mount(root, { navigate() {} });
  const want = { "": "Nápověda", kicad: "Gerbery z KiCadu – Nápověda", priprava: "Příprava desky – Nápověda",
    pocatek: "Laser a počátek – Nápověda", oboustranna: "Oboustranná deska – Nápověda" };
  for (const mode of ["single", "double"]) {
    localStorage.setItem("cw.help.mode", mode);
    for (const id of m.topics) {
      location.hash = "#napoveda" + (id ? "/" + id : "");
      m.show();
      const html = root.children[0].children[1].innerHTML;
      if (!html || html.length < 500) throw new Error("empty page " + id);
      if (/style="/.test(html)) throw new Error("style attribute (CSP style-src 'self') in " + id);
      if (m.docTitle() !== want[id]) throw new Error("docTitle " + id + ": " + m.docTitle());
      m.hide();
    }
  }
  location.hash = "#napoveda/neexistuje"; m.show(); m.hide();
`, ctx);
console.log("OK");
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_help_module_renders_every_page(tmp_path):
    shim = tmp_path / "help.js"
    shim.write_text(SHIM.replace('console.log("OK");', "") .rsplit("vm.runInContext(`", 1)[0] + RUN)
    r = subprocess.run([NODE, str(shim), json.dumps([str(STATIC / "help.js")])], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-3000:]


def test_help_photo_list_matches_folder():
    img = STATIC / "help" / "img"
    listed = json.loads((img / "fotky.json").read_text(encoding="utf-8"))["fotky"]
    present = sorted(p.name for p in img.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"))
    assert sorted(listed) == present, "help/img/fotky.json must list exactly the photos in the folder"
    for name in listed:
        assert re.fullmatch(r"[a-z0-9-]+\.(jpe?g|png|webp)", name, re.I)


def test_help_wired_into_page():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'data-view="napoveda"' in html and 'id="view-napoveda"' in html
    assert html.index("/static/help.js") < html.index("/static/app.js")
    assert "/static/help.css" in html
    assert '"napoveda"' in app and "docTitle" in app
    js = (STATIC / "help.js").read_text(encoding="utf-8")
    # the help never offers machine control – every machine step points to the Controller
    assert "Web stroj neovládá" in js
    assert "/api/" not in js
