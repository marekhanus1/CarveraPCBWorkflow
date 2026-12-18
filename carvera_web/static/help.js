"use strict";
// Carvera Hub – Nápověda (page module, hosted by app.js via window.CW_PAGES).
// Static guides with interactive drawings: KiCad export, preparing the blank, laser + work origin in
// the Controller, double-sided boards. No API calls except GET /static/help/img/fotky.json (which photos
// exist in static/help/img/ – only listed photos are loaded, so a missing photo never logs a 404).
// Sub-pages: #napoveda, #napoveda/kicad, #napoveda/priprava, #napoveda/pocatek, #napoveda/oboustranna.
// Facts come from pcbcam (origin, machining order, pins, flip) and pcbcam/importer.py + validate.py.
// The web never controls the machine – every machine step here says "v Controlleru".
// Styles: help.css (CSP style-src 'self': no style attributes, dynamic values through CSSOM).
(function () {
  const LS_MODE = "cw.help.mode", LS_AXIS = "cw.help.axis", LS_CHECK = "cw.help.check";
  const PHOTO_DIR = "/static/help/img/";
  const TOPICS = [
    { id: "", n: "", title: "Přehled", head: "Od návrhu k vyfrézované desce" },
    { id: "kicad", n: "1", title: "Gerbery z KiCadu", head: "Jak správně vygenerovat Gerbery a vrtání v KiCadu" },
    { id: "priprava", n: "2", title: "Příprava desky", head: "Nalepení cuprextitu na dřevěnou podložku" },
    { id: "pocatek", n: "3", title: "Laser a počátek", head: "Zaměřovací laser a nastavení počátku v Controlleru" },
    { id: "oboustranna", n: "4", title: "Oboustranná deska", head: "Oboustranná deska: kolíky, překlopení, prokovy" },
  ];

  let root = null, ctx = null, toc = null, main = null, side = null;
  let visible = false, current = null, photos = null;
  let mode = load(LS_MODE, "single") === "double" ? "double" : "single";
  let axis = load(LS_AXIS, "x") === "y" ? "y" : "x";
  let anims = [];

  function load(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch (e) { return d; } }
  function save(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } }
  function el(tag, attrs, ...children) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") e.className = v;
      else if (k === "text") e.textContent = v;
      else if (k === "html") e.innerHTML = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children) if (c !== null && c !== undefined && c !== false) e.append(typeof c === "object" ? c : document.createTextNode(String(c)));
    return e;
  }
  const qa = (r, s) => (r && typeof r.querySelectorAll === "function" ? Array.from(r.querySelectorAll(s)) : []);
  const q1 = (r, s) => (r && typeof r.querySelector === "function" ? r.querySelector(s) : null);
  const reduced = () => !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const ic = (name, cls) => `<svg class="i ${cls || "sm"}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const chev = '<svg class="ps-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>';
  const verify = (what) => `<span class="hp-verify" title="${what || "Název převzatý z Controlleru 2.3.0 (anglické rozhraní) – ověř na stroji"}">ověřit</span>`;
  const ui = (t) => `<span class="hp-ui">${t}</span>`;
  const later = (fn, ms) => { const t = setTimeout(fn, ms); anims.push({ stop() { clearTimeout(t); } }); return t; };
  function stopAnims() { for (const a of anims) { try { a.stop(); } catch (e) { /* ignore */ } } anims = []; }

  // ---------------------------------------------------------------- routing
  function topicFromHash() {
    const h = String(location.hash || "").replace(/^#/, "");
    if (!/^napoveda(\/|$)/.test(h)) return null;
    const sub = h.slice("napoveda".length + 1);
    return TOPICS.find((t) => t.id === sub) || (sub ? undefined : TOPICS[0]);
  }
  function onHash() {
    if (!visible) return;
    const t = topicFromHash();
    if (t === null) return; // another page – app.js hides us
    render(t, true);
  }

  // ---------------------------------------------------------------- shell
  function buildShell() {
    toc = el("nav", { class: "hp-toc", "aria-label": "Témata nápovědy" });
    const modeBtns = [["single", "Jednostranná"], ["double", "Oboustranná"]].map(([m, t]) =>
      el("button", { type: "button", "data-mode": m, text: t, onclick: () => setMode(m) }));
    const seg = el("div", { class: "hp-seg", role: "group", "aria-label": "Typ desky" }, ...modeBtns);
    side = el("aside", { class: "hp-side" }, toc,
      el("div", { class: "hp-mode" }, el("span", { class: "hp-mode-l", text: "Návod pro desku:" }), seg));
    main = el("div", { class: "hp-main" });
    root.replaceChildren(el("div", { class: "hp" }, side, main));
    syncMode();
  }
  function renderToc(t) {
    const links = TOPICS.map((x) => {
      const a = el("a", { href: "#napoveda" + (x.id ? "/" + x.id : ""), "aria-current": x === t ? "page" : null },
        x.n ? el("span", { class: "hp-tn", "aria-hidden": "true", text: x.n }) : el("span", { class: "hp-tn", "aria-hidden": "true", html: ic("info") }),
        el("span", { text: x.title }));
      return a;
    });
    toc.replaceChildren(...links);
    // sub-sections of the open topic (desktop only, CSS hides them on narrow screens)
    const secs = qa(main, "[data-sec]");
    if (secs.length) {
      const sub = el("div", { class: "hp-sub" });
      for (const s of secs) {
        sub.append(el("button", { type: "button", text: s.getAttribute("data-sec"), onclick: () => { s.scrollIntoView({ block: "start", behavior: reduced() ? "auto" : "smooth" }); } }));
      }
      const idx = TOPICS.indexOf(t);
      if (links[idx]) links[idx].after(sub);
    }
  }
  function setMode(m) {
    if (m !== "single" && m !== "double") return;
    if (m === mode) return;
    mode = m; save(LS_MODE, m); syncMode();
    // the drawings depend on the mode – rebuild the interactive parts of the open page
    if (current) render(current, false, true);
  }
  function syncMode() {
    if (root && root.dataset) root.dataset.mode = mode;
    if (root && typeof root.setAttribute === "function") root.setAttribute("data-mode", mode);
    for (const b of qa(side, ".hp-seg button")) b.setAttribute("aria-pressed", String(b.getAttribute("data-mode") === mode));
  }

  function render(t, userNav, keepScroll) {
    if (t === undefined) { // unknown sub-page -> overview, address normalised in place
      try { history.replaceState(null, "", "#napoveda"); } catch (e) { /* ignore */ }
      t = TOPICS[0];
    }
    if (t === current && !keepScroll) return;
    const changed = t !== current;
    stopAnims();
    current = t;
    main.innerHTML = `<header class="hp-head"><h2 tabindex="-1">${t.head}</h2>${INTRO[t.id] || ""}</header>` + (PAGES[t.id] || PAGES[""])();
    renderToc(t);
    wire(main);
    if (changed && userNav) {
      window.scrollTo(0, 0);
      const h = q1(main, "h2");
      if (h && typeof h.focus === "function") { try { h.focus({ preventScroll: true }); } catch (e) { h.focus(); } }
    }
  }

  // ---------------------------------------------------------------- shared pieces
  function steps(list, opts) {
    const o = opts || {};
    return `<div class="hp-steps"${o.sec ? ` data-sec="${o.sec}"` : ""}>${o.bar === false ? "" : `<div class="hp-stepbar"><span class="hp-small">${o.lead || "Klikni na krok pro podrobnosti."}</span><button type="button" class="btn ghost sm" data-act="expand">Rozbalit vše</button></div>`}`
      + list.map((s, i) => `<details class="hp-step${s.only ? " hp-only-" + s.only : ""}"${(o.open || []).includes(i) ? " open" : ""}><summary><span class="hp-sn">${s.n || i + 1}</span><span class="hp-st">${s.t}${s.s ? `<small>${s.s}</small>` : ""}</span>${chev}</summary><div class="hp-sb">${s.b}</div></details>`).join("")
      + "</div>";
  }
  function errors(list, title) {
    return `<h3 class="hp-errs-h" data-sec="Časté chyby">${ic("alert")}${title || "Časté chyby"}</h3><div class="hp-errs">`
      + list.map((e) => `<details class="hp-err${e.only ? " hp-only-" + e.only : ""}"><summary>${ic("alert")}<span>${e.t}</span>${chev}</summary><div>${e.b}</div></details>`).join("") + "</div>";
  }
  // photo slot: the photo when it exists (fotky.json), else the drawing (fallback) or a dashed frame
  // saying what the photo should show
  function photo(name, what, opts) {
    const o = opts || {};
    return `<figure class="hp-fig hp-photoslot" data-photo="${name}" data-alt="${o.alt || what}"${o.wide ? ' data-wide="1"' : ""}>`
      + `<div class="hp-ph${o.wide ? " wide" : ""}">${ic("file", "")}<b>Sem patří fotka</b><span>${what}</span><code>help/img/${name}.jpg</code></div>`
      + (o.cap ? `<figcaption>${o.cap}</figcaption>` : "") + "</figure>";
  }
  function note(kind, html) {
    const icon = kind === "warn" ? "alert" : kind === "ctrl" ? "cnc" : "info";
    return `<div class="hp-note ${kind || ""}">${ic(icon)}<div>${html}</div></div>`;
  }
  const CTRL_NOTE = note("ctrl", "<p><b>Dělá se v Controlleru u stroje.</b> Web stroj neovládá – jen ukazuje stav, hlídá výměny nástrojů a nahrává programy na SD kartu.</p>");

  // ---------------------------------------------------------------- drawings: helpers
  function cb(x, y, label, on, cls) {
    return `<g class="${cls || ""}"><rect class="s-cb" x="${x}" y="${y - 9}" width="10" height="10" rx="1.5"/>`
      + (on ? `<path class="s-tick${on === "double" ? " hp-only-double" : ""}" d="M${x + 2} ${y - 4} l2.5 2.6 l4 -5"/>` : "")
      + `<text class="s-t" x="${x + 16}" y="${y}">${label}</text></g>`;
  }
  function radio(x, y, label, on) {
    return `<g><circle class="s-cb" cx="${x + 5}" cy="${y - 4}" r="5"/>${on ? `<circle class="s-mark" cx="${x + 5}" cy="${y - 4}" r="2.4"/>` : ""}<text class="s-t" x="${x + 16}" y="${y}">${label}</text></g>`;
  }
  function frame(x, y, w, h, title) {
    return `<text class="s-tb" x="${x}" y="${y - 6}">${title}</text><rect class="s-line" x="${x}" y="${y}" width="${w}" height="${h}" rx="3"/>`;
  }
  function field(x, y, w, text, drop) {
    return `<rect class="s-field" x="${x}" y="${y}" width="${w}" height="18" rx="2"/><text class="s-t" x="${x + 6}" y="${y + 13}">${text}</text>`
      + (drop ? `<path class="s-muted" d="M${x + w - 13} ${y + 7} l4 4 l4 -4"/>` : "");
  }
  function button(x, y, w, text, primary) {
    return primary ? `<rect class="s-btnp" x="${x}" y="${y}" width="${w}" height="24" rx="3"/><text class="s-btnp-t" x="${x + w / 2}" y="${y + 16}" text-anchor="middle">${text}</text>`
      : `<rect class="s-btn" x="${x}" y="${y}" width="${w}" height="24" rx="3"/><text class="s-t" x="${x + w / 2}" y="${y + 16}" text-anchor="middle">${text}</text>`;
  }
  function hl(n, x, y, w, h, cx, cy, dash) {
    return `<g class="s-hlg" data-n="${n}"><rect class="s-hl${dash ? " dash" : ""}" x="${x}" y="${y}" width="${w}" height="${h}"/>`
      + `<g class="s-co" data-n="${n}" role="button" tabindex="0" aria-label="Volba ${n}"><circle cx="${cx}" cy="${cy}" r="9"/><text x="${cx}" y="${cy + 3.5}" text-anchor="middle">${n}</text></g></g>`;
  }

  // KiCad 8 "Plot" dialog with the right options highlighted (numbers = rows of the table)
  function plotSvg() {
    const layers = [["F.Cu", true], ["B.Cu", "double"], ["F.Paste"], ["B.Paste"], ["F.Silkscreen"], ["B.Silkscreen"], ["F.Mask"], ["B.Mask"],
      ["User.Drawings"], ["User.Comments"], ["Edge.Cuts", true], ["Margin"], ["F.Courtyard"]];
    let s = `<svg viewBox="0 0 640 412" role="img" aria-labelledby="hp-plot-t"><title id="hp-plot-t">Ilustrace okna Plot v KiCadu: formát Gerber, vrstvy F.Cu, Edge.Cuts (a B.Cu u oboustranné desky), vypnutý pomocný počátek a zrcadlení, značky vrtání None, souřadnice 4.6 mm, X2 zapnuto.</title>`
      + `<rect class="s-win" x="2" y="2" width="636" height="408" rx="4"/><rect class="s-bar" x="2" y="2" width="636" height="24" rx="4"/><text class="s-tb" x="14" y="19">Plot</text>`
      + `<text class="s-t" x="16" y="52">Plot format:</text>` + field(88, 39, 110, "Gerber", true)
      + `<text class="s-t" x="228" y="52">Output directory:</text>` + field(322, 39, 260, "gerber/") + button(588, 36, 36, "…")
      + frame(16, 92, 150, 262, "Include Layers");
    layers.forEach(([name, on], i) => { s += cb(26, 112 + i * 19, name, on, on ? "" : "s-dim"); });
    s += frame(176, 92, 218, 182, "General Options")
      + cb(184, 112, "Plot drawing sheet", false, "s-dim") + cb(184, 132, "Plot footprint values", false, "s-dim")
      + cb(184, 152, "Plot reference designators", true, "s-dim") + cb(184, 172, "Check zone fills before plotting", true)
      + cb(184, 192, "Use drill/place file origin", false) + cb(184, 212, "Mirrored plot", false) + cb(184, 232, "Negative plot", false, "s-dim")
      + `<text class="s-t" x="184" y="258">Drill marks:</text>` + field(256, 245, 100, "None", true)
      + frame(404, 92, 222, 182, "Gerber Options")
      + cb(412, 112, "Use Protel filename extensions", false) + cb(412, 132, "Generate Gerber job file", true, "s-dim")
      + `<text class="s-t" x="412" y="156">Coordinate format:</text>` + field(412, 162, 140, "4.6, unit mm", true)
      + cb(412, 202, "Use extended X2 format", true) + cb(412, 222, "Include netlist attributes", true, "s-dim") + cb(412, 242, "Disable aperture macros", false, "s-dim")
      + `<rect class="s-line" x="176" y="286" width="450" height="68" rx="3"/><text class="s-ts" x="184" y="302">Output Messages</text>`
      + `<path class="s-line" d="M184 314h300M184 326h240M184 338h270"/>`
      + button(16, 374, 82, "Run DRC…") + button(106, 374, 150, "Generate Drill Files…") + button(462, 374, 76, "Close") + button(546, 374, 78, "Plot", true)
      + hl(1, 84, 35, 118, 26, 210, 48)
      + hl(2, 20, 100, 142, 42, 170, 100) + `<g class="s-hlg" data-n="2"><rect class="s-hl" x="20" y="290" width="142" height="22"/></g>`
      + hl(3, 180, 181, 170, 18, 360, 190)
      + hl(4, 180, 201, 100, 18, 290, 210)
      + hl(5, 180, 242, 182, 24, 372, 254)
      + hl(6, 408, 101, 206, 18, 617, 92)
      + hl(7, 408, 158, 150, 26, 568, 171)
      + hl(8, 408, 191, 160, 18, 578, 200)
      + hl(9, 180, 161, 210, 18, 398, 152)
      + hl(10, 102, 370, 158, 32, 268, 386)
      + "</svg>";
    return s;
  }
  // KiCad 8 "Generate Drill Files" dialog
  function drillSvg() {
    return `<svg viewBox="0 0 640 404" role="img" aria-labelledby="hp-drill-t"><title id="hp-drill-t">Ilustrace okna Generate Drill Files v KiCadu: Excellon, bez zrcadlení, počátek Absolute, jednotky milimetry, desítkový formát.</title>`
      + `<rect class="s-win" x="2" y="2" width="636" height="400" rx="4"/><rect class="s-bar" x="2" y="2" width="636" height="24" rx="4"/><text class="s-tb" x="14" y="19">Generate Drill Files</text>`
      + `<text class="s-t" x="16" y="52">Output folder:</text>` + field(96, 39, 486, "gerber/") + button(588, 36, 36, "…")
      + frame(16, 86, 290, 116, "Drill File Format")
      + radio(26, 108, "Excellon", true) + cb(46, 128, "Mirror Y axis", false) + cb(46, 148, "Minimal header", false, "s-dim")
      + cb(46, 168, "PTH and NPTH in single file", false) + radio(26, 192, "Gerber X2", false)
      + frame(16, 226, 290, 58, "Oval Holes Drill Mode")
      + radio(26, 248, "Use route command (recommended)", true) + radio(26, 270, "Use alternate drill mode", false)
      + frame(16, 308, 290, 44, "Map File Format")
      + `<g class="s-dim">${radio(26, 334, "PostScript", true)}${radio(110, 334, "Gerber", false)}${radio(180, 334, "DXF", false)}${radio(236, 334, "SVG", false)}</g>`
      + frame(326, 86, 298, 58, "Drill Origin")
      + radio(336, 108, "Absolute", true) + radio(336, 130, "Drill/place file origin", false)
      + frame(326, 168, 298, 58, "Drill Units")
      + radio(336, 190, "Millimeters", true) + radio(336, 212, "Inches", false)
      + frame(326, 250, 298, 102, "Zeros Format")
      + radio(336, 272, "Decimal format (recommended)", true) + `<g class="s-dim">${radio(336, 292, "Suppress leading zeros", false)}${radio(336, 312, "Suppress trailing zeros", false)}${radio(336, 332, "Keep zeros", false)}</g>`
      + button(16, 368, 126, "Generate Map File") + button(150, 368, 140, "Generate Report File") + button(424, 368, 70, "Close") + button(502, 368, 122, "Generate Drill File", true)
      + hl(1, 22, 96, 90, 18, 120, 105)
      + hl(2, 42, 117, 110, 18, 160, 126)
      + hl(3, 42, 157, 190, 18, 240, 166, true)
      + hl(4, 332, 96, 100, 18, 440, 105)
      + hl(5, 332, 178, 110, 18, 450, 187)
      + hl(6, 332, 260, 200, 18, 540, 269)
      + hl(7, 12, 364, 134, 32, 154, 362, true)
      + hl(8, 498, 364, 130, 32, 620, 360)
      + "</svg>";
  }

  // machining order: one small board, parts appear in the order of the program(s)
  const OB = { x: 100, y: 40, w: 160, h: 140 }; // board in the drawing; stock 30..330 × 10..210
  const MX = (x) => 360 - x; // mirror around the flip axis x = 180 (stock centre)
  function orderSvg(dbl) {
    const pads = [[130, 75], [130, 110], [130, 145], [230, 75], [230, 145]];
    const via = [180, 110];
    const front = [[[130, 75], [230, 75]], [[130, 145], [230, 145]], dbl ? [[130, 110], via] : [[130, 110], [200, 110]]];
    const frontPads = dbl ? pads.concat([via]) : pads.concat([[200, 110]]);
    const back = [[via, [230, 110], [230, 145]].map(([x, y]) => [MX(x), y])]; // drawn as seen after the flip
    const backPads = [via, [230, 145], [130, 110], [130, 145]].map(([x, y]) => [MX(x), y]).filter((p, i) => i < 2);
    const holes = frontPads.map(([x, y]) => `<circle class="op s-hole" data-op="drill" cx="${x}" cy="${y}" r="2.3"/>`).join("");
    const d = (pts) => "M" + pts.map((p) => p.join(" ")).join(" L");
    const isoPaths = (list, side) => list.map((pts) => `<path class="op-path iso-${side}" data-op="${side === "f" ? "iso" : "isob"}" d="${d(pts)}" stroke-width="11" stroke-linejoin="round" stroke-linecap="round"/>`).join("");
    const isoRings = (list, side) => list.map(([x, y]) => `<circle class="op ring-${side}" data-op="${side === "f" ? "iso" : "isob"}" cx="${x}" cy="${y}" r="8.5"/>`).join("");
    const ovPaths = (list, side) => list.map((pts) => `<path class="ov-${side}" d="${d(pts)}" stroke-width="7" stroke-linejoin="round" stroke-linecap="round"/>`).join("");
    const ovPads = (list, side) => list.map(([x, y]) => `<circle class="ovp-${side}" cx="${x}" cy="${y}" r="5.8"/>`).join("");
    const ox = dbl ? 30 : OB.x, oy = dbl ? 210 : OB.y + OB.h;
    return `<svg class="op-svg-el" viewBox="0 0 360 228" role="img" aria-labelledby="hp-ord-t"><title id="hp-ord-t">${dbl ? "Oboustranná deska: program A vrtání, izolace přední mědi, frézované díry a díry pro kolíky; překlopení; program B izolace zadní mědi a obrys." : "Jednostranná deska: vrtání, izolace, frézované díry, obrys."}</title>`
      + `<rect class="op-stock" x="30" y="10" width="300" height="200" rx="2"/>`
      + `<g class="flipg">${isoPaths(front, "f")}${isoRings(frontPads, "f")}${ovPaths(front, "f")}${ovPads(frontPads, "f")}</g>`
      + (dbl ? `${isoPaths(back, "b")}${isoRings(backPads, "b")}${ovPaths(back, "b")}${ovPads(backPads, "b")}` : "")
      + `<g class="flipg">${holes}`
      + `<circle class="op s-hole" data-op="mill" cx="112" cy="52" r="6"/><circle class="op s-hole" data-op="mill" cx="248" cy="168" r="6"/>`
      + (dbl ? `<circle class="op s-hole" data-op="pins" cx="180" cy="24" r="5"/><circle class="op s-hole" data-op="pins" cx="180" cy="196" r="5"/>` : "")
      + "</g>"
      + (dbl ? `<line class="s-axis op" data-op="flip" x1="180" y1="2" x2="180" y2="218"/>` : "")
      + `<path class="op-path op-outline" data-op="outline" d="M${OB.x} ${OB.y} H${OB.x + OB.w} V${OB.y + OB.h} H${OB.x} Z" stroke-width="3.2"/>`
      + `<g><path class="s-origin" d="M${ox - 7} ${oy}h14M${ox} ${oy - 7}v14"/><text class="s-origin-t" x="${ox + 5}" y="${oy + 14}">X0 Y0</text></g>`
      + "</svg>";
  }
  const ORDER_SINGLE = [
    { op: "drill", t: "Vrtání", tool: "vrtáky", d: "Díry součástek se vyvrtají vrtáky z knihovny – každý průměr svým vrtákem." },
    { op: "iso", t: "Izolace", tool: "V-bit", d: "V-bit obfrézuje spoje a plošky, měď kolem nich se odebere." },
    { op: "mill", t: "Frézované díry", tool: "fréza", d: "Díry větší, než jsou vrtáky (např. montážní), vyfrézuje stopková fréza." },
    { op: "outline", t: "Obrys", tool: "fréza", d: "Nakonec fréza desku vyřízne podle Edge.Cuts." },
  ];
  const ORDER_DOUBLE = [
    { op: "drill", t: "Vrtání", tool: "vrtáky", p: "A", d: "Program A: vyvrtají se všechny díry včetně průchodů (vias)." },
    { op: "iso", t: "Izolace – přední měď", tool: "V-bit", p: "A", d: "V-bit obfrézuje spoje horní strany (F.Cu)." },
    { op: "mill", t: "Frézované díry", tool: "fréza", p: "A", d: "Díry větší než vrtáky vyfrézuje stopková fréza." },
    { op: "pins", t: "Díry pro kolíky", tool: "fréza", p: "A", d: "Nakonec fréza šroubovicí vyfrézuje dvě díry ⌀3 mm skrz desku a 2 mm do podložky. Desku zatím neodlepuj." },
    { op: "flip", t: "Překlopit", tool: "ty", p: "", d: "Kolíky zasuň do děr v podložce, desku sundej, překlop kolem osy a nasaď na kolíky. Počátek XY v Controlleru neměň." },
    { op: "isob", t: "Izolace – zadní měď", tool: "V-bit", p: "B", d: "Program B: V-bit obfrézuje spoje spodní strany (B.Cu, zrcadlené hubem)." },
    { op: "outline", t: "Obrys", tool: "fréza", p: "B", d: "Až po obou stranách fréza desku vyřízne." },
  ];

  // where the pin holes go (pcbcam.double.place_pins, 160 × 100 mm stock, board 70 × 50 mm in the middle)
  const PS = { w: 160, h: 100, k: 2.4, ox: 22, oy: 18 };
  const px = (x) => PS.ox + x * PS.k, py = (y) => PS.oy + (PS.h - y) * PS.k;
  function pinsFor(a) { return a === "x" ? [[80, 12.3], [80, 87.7]] : [[22.3, 50], [137.7, 50]]; }
  function pinsSvg(a) {
    const pins = pinsFor(a);
    const ax = a === "x" ? `<line class="s-axis" x1="${px(80)}" y1="${py(100) - 10}" x2="${px(80)}" y2="${py(0) + 10}"/><text class="s-ts" x="${px(80) + 6}" y="${py(100) - 2}">osa překlopení</text>`
      : `<line class="s-axis" x1="${px(0) - 10}" y1="${py(50)}" x2="${px(160) + 10}" y2="${py(50)}"/><text class="s-ts" x="${px(160) - 70}" y="${py(50) - 6}">osa překlopení</text>`;
    const pinG = pins.map(([x, y]) => `<circle class="s-hole" cx="${px(x)}" cy="${py(y)}" r="5.5"/><circle class="s-pin" cx="${px(x)}" cy="${py(y)}" r="3"/>`).join("");
    const lab = pins.map(([x, y], i) => `<text class="s-t s-oncu" x="${px(x) + (a === "x" ? 10 : -14)}" y="${py(y) + (a === "x" ? 4 : -12)}">kolík ${i + 1}</text>`).join("");
    return `<svg viewBox="0 0 430 290" role="img" aria-labelledby="hp-pins-t"><title id="hp-pins-t">Cuprextit 160 × 100 mm s deskou uprostřed. Díry pro kolíky ⌀3 mm leží na ose překlopení ${a === "x" ? "(svislá osa) nad a pod deskou" : "(vodorovná osa) vlevo a vpravo od desky"}.</title>`
      + `<rect class="s-stock" x="${px(0)}" y="${py(100)}" width="${PS.w * PS.k}" height="${PS.h * PS.k}" rx="2"/>`
      + `<rect class="s-board" x="${px(45)}" y="${py(75)}" width="${70 * PS.k}" height="${50 * PS.k}"/><text class="s-t s-oncu" x="${px(80)}" y="${py(50) + 4}" text-anchor="middle">deska</text>`
      + ax + pinG + lab
      + `<path class="s-origin" d="M${px(0) - 7} ${py(0)}h14M${px(0)} ${py(0) - 7}v14"/><text class="s-origin-t" x="${px(0) + 4}" y="${py(0) + 16}">X0 Y0 = roh cuprextitu</text>`
      + `<text class="s-ts" x="${px(160)}" y="${py(0) + 16}" text-anchor="end">160 × 100 mm (příklad)</text></svg>`;
  }

  // flip card: face A (top, as machined first) and face B (as seen after the flip)
  function faceSvg(side, a) {
    const W = 460, H = 300, sx = (x) => x * W / 160, sy = (y) => (100 - y) * H / 100;
    const pins = pinsFor(a).map(([x, y]) => `<circle class="s-hole" cx="${sx(x)}" cy="${sy(y)}" r="8"/>`).join("");
    const board = `<rect class="s-board" x="${sx(45)}" y="${sy(75)}" width="${sx(70)}" height="${sy(50) - sy(100)}"/>`;
    const mark = side === "a" ? [14, H - 14] : a === "x" ? [W - 14, H - 14] : [14, 14];
    const tr = side === "a"
      ? `<path class="s-trace" d="M${sx(55)} ${sy(60)}H${sx(80)}V${sy(40)}H${sx(105)}"/>`
      : `<path class="s-trace" d="M${sx(55)} ${sy(40)}H${sx(70)}V${sy(62)}H${sx(105)}"/>`;
    return `<svg viewBox="0 0 ${W} ${H}" aria-hidden="true"><rect class="${side === "a" ? "s-cu" : "s-cub"}" x="1" y="1" width="${W - 2}" height="${H - 2}" rx="4"/>`
      + board + tr + pins
      + `<circle class="s-oncu-f" cx="${mark[0]}" cy="${mark[1]}" r="7"/>`
      + `<text class="s-tb s-oncu" x="${W / 2}" y="${sy(75) - 12}" text-anchor="middle">${side === "a" ? "Strana A – horní (F.Cu)" : "Strana B – spodní (B.Cu)"}</text></svg>`;
  }

  // origin: where X0 Y0 is and the laser moving to it
  function originSvg(stockMode) {
    const S = { x: 70, y: 56, w: 270, h: 168 }; // stock
    const o = stockMode ? [S.x, S.y + S.h] : [S.x + 22, S.y + S.h - 22];
    const bot = S.y + S.h;
    const boards = stockMode
      ? `<rect class="s-board" x="${S.x + 12}" y="${S.y + 70}" width="110" height="86"/><rect class="s-board" x="${S.x + 136}" y="${S.y + 70}" width="110" height="86"/><text class="s-ts s-oncu" x="${S.x + 67}" y="${S.y + 118}" text-anchor="middle">deska 1</text><text class="s-ts s-oncu" x="${S.x + 191}" y="${S.y + 118}" text-anchor="middle">deska 2</text>`
      : `<rect class="s-board" x="${o[0]}" y="${o[1] - 100}" width="140" height="100"/><text class="s-ts s-oncu" x="${o[0] + 70}" y="${o[1] - 46}" text-anchor="middle">budoucí deska</text>`
        + `<path class="s-muted" d="M${S.x} ${bot + 9}H${o[0]}M${S.x} ${bot + 5}v8M${o[0]} ${bot + 5}v8M${S.x - 9} ${bot}V${o[1]}M${S.x - 13} ${bot}h8M${S.x - 13} ${o[1]}h8"/>`
        + `<text class="s-ts" x="${o[0] + 6}" y="${bot + 13}">okraj pár mm</text>`;
    return `<svg viewBox="0 0 420 270" role="img" aria-labelledby="hp-or-t"><title id="hp-or-t">${stockMode ? "Počátek X0 Y0 je levý dolní roh cuprextitu." : "Počátek X0 Y0 je levý dolní roh desky – bod na cuprextitu s okrajem od hran."} Laserový bod najede na počátek.</title>`
      + `<rect class="s-wood" x="14" y="14" width="392" height="242" rx="3"/>`
      + `<path class="s-line" d="M24 40h372M24 92h372M24 150h372M24 210h372" stroke-width=".6"/>`
      + `<rect class="s-stock" x="${S.x}" y="${S.y}" width="${S.w}" height="${S.h}" rx="1.5"/>` + boards
      + `<g><path class="s-origin" d="M${o[0] - 12} ${o[1]}h24M${o[0]} ${o[1] - 12}v24"/>`
      + `<text class="s-origin-t" x="${o[0] + 6}" y="${o[1] - 6}">X0 Y0</text></g>`
      + `<path class="s-arrow" d="M26 246h28m-5 -4l5 4l-5 4M26 246v-28m-4 5l4 -5l4 5"/><text class="s-ts" x="58" y="249">X</text><text class="s-ts" x="22" y="212">Y</text>`
      + `<g class="g-move laser" data-tx="${o[0]}" data-ty="${o[1]}"><circle class="s-laser-glow pulse" cx="0" cy="0" r="9"/><circle class="s-laser" cx="0" cy="0" r="3"/></g>`
      + "</svg>";
  }

  // laser on: a finger taps twice on the bottom of the probe in the spindle, the laser dot on the copper
  function probeTapSvg() {
    return `<svg viewBox="0 0 260 170" role="img" aria-labelledby="hp-tap-t"><title id="hp-tap-t">Probe ve vřetenu: dvakrát jemně klepnout prstem na spodek probe, laser pak ukáže bod na mědi.</title>`
      + `<rect class="s-line" x="96" y="8" width="48" height="44" rx="4"/><text class="s-ts" x="120" y="34" text-anchor="middle">vřeteno</text>`
      + `<rect class="s-line" x="108" y="52" width="24" height="58" rx="3"/><text class="s-ts" x="140" y="84">probe</text>`
      + `<path class="s-line" d="M112 110h16l-3 8h-10z"/>`
      + `<path class="s-arrow" d="M60 128c14-2 34-8 50-14"/><path class="s-muted" d="M40 132c8-4 16-6 22-4M38 142c10-2 18-2 24 0"/>`
      + `<path class="s-muted" d="M98 122l-6 6M102 128l-8 3M120 124v8"/><text class="s-tb" x="20" y="120">2× klepnout</text>`
      + `<rect class="s-stock" x="20" y="150" width="220" height="10" rx="1"/>`
      + `<path class="s-laser-glow" d="M133 92L168 152h-6z"/><circle class="s-laser-glow pulse" cx="165" cy="152" r="7"/><circle class="s-laser" cx="165" cy="152" r="2.6"/>`
      + "</svg>";
  }

  // tape on the wasteboard (top view), 4 stages
  function tapeSvg() {
    const strips = [0, 1, 2, 3, 4, 5].map((i) => `<rect class="s-tape tape-strip" data-st="1" data-i="${i}" x="70" y="${56 + i * 28}" width="262" height="24" rx="1"/>`).join("");
    return `<svg viewBox="0 0 400 260" role="img" aria-labelledby="hp-tape-t"><title id="hp-tape-t">Dřevěná podložka, na ní rovnoběžné pruhy oboustranné pásky těsně vedle sebe, přes ně přiložený cuprextit, který se přitlačí válečkem.</title>`
      + `<rect class="s-wood" x="10" y="10" width="380" height="240" rx="3"/><path class="s-line" d="M20 34h360M20 80h360M20 128h360M20 176h360M20 224h360" stroke-width=".6"/>`
      + strips
      + `<g class="stg" data-st="2"><rect class="s-stock" x="66" y="50" width="270" height="172" rx="1.5"/><path class="s-origin" d="M59 222h14M66 215v14"/><text class="s-origin-t" x="70" y="240">levý dolní roh</text></g>`
      + `<g class="stg press" data-st="3"><g class="roller"><rect class="s-tool" x="60" y="36" width="20" height="200" rx="6"/><path class="s-arrow" d="M90 136h40m-6 -5l6 5l-6 5"/></g></g>`
      + "</svg>";
  }
  // why flat: same depth = same groove width; a bowed blank = no cut / too wide
  function flatSvg() {
    const vb = (x, y) => `<path class="s-tool" d="M${x - 7} ${y - 26}h14v14l-7 12l-7 -12z"/>`;
    return `<svg viewBox="0 0 420 130" role="img" aria-labelledby="hp-flat-t"><title id="hp-flat-t">Vlevo rovně přilepená deska: V-bit řeže všude stejně hluboko. Vpravo prohnutá deska: uprostřed V-bit měď nepřeřízne, na krajích řeže příliš hluboko a široko.</title>`
      + `<rect class="s-wood" x="10" y="92" width="190" height="24"/><rect class="s-tape" x="10" y="88" width="190" height="4"/><rect class="s-fr4" x="10" y="74" width="190" height="14"/><rect class="s-cu" x="10" y="71" width="190" height="3"/>`
      + `<path class="s-axis" d="M10 74h190"/>` + vb(60, 74) + vb(105, 74) + vb(150, 74)
      + `<text class="s-t" x="105" y="20" text-anchor="middle">rovně: drážka všude stejná</text>`
      + `<rect class="s-wood" x="220" y="92" width="190" height="24"/><path class="s-fr4" d="M220 88 Q315 52 410 88 L410 74 Q315 38 220 74 Z"/><path class="s-cu-s" d="M220 72.5 Q315 36.5 410 72.5" stroke-width="3"/>`
      + `<path class="s-axis" d="M220 64h190"/>` + vb(250, 64) + vb(315, 64) + vb(380, 64)
      + `<text class="s-t" x="315" y="20" text-anchor="middle">prohnutá: jinde moc, jinde vůbec</text></svg>`;
  }
  // unplated via: drilled hole, wire, solder top, solder bottom, trim
  function viaSvg() {
    return `<svg viewBox="0 0 360 170" role="img" aria-labelledby="hp-via-t"><title id="hp-via-t">Řez deskou v místě průchodu: vyvrtaná díra bez pokovení, prostrčený drátek, zapájený nahoře i dole, zastřižený.</title>`
      + `<rect class="s-fr4" x="40" y="70" width="280" height="34"/>`
      + `<rect class="s-cu" x="110" y="64" width="62" height="6"/><rect class="s-cu" x="188" y="64" width="62" height="6"/>`
      + `<rect class="s-cub" x="110" y="104" width="62" height="6"/><rect class="s-cub" x="188" y="104" width="62" height="6"/>`
      + `<rect class="s-hole" x="172" y="62" width="16" height="50"/>`
      + `<text class="s-ts" x="44" y="60">horní měď (F.Cu)</text><text class="s-ts" x="44" y="124">spodní měď (B.Cu)</text>`
      + `<g class="stg" data-st="0"><path class="s-arrow" d="M196 40 L182 66" /><text class="s-ts" x="198" y="38">stěna díry není pokovená</text></g>`
      + `<g class="stg wire-long" data-st="1"><path class="s-wire" d="M180 30 V146"/></g>`
      + `<g class="stg" data-st="2"><path class="s-solder" d="M158 64 Q180 40 202 64 Z"/></g>`
      + `<g class="stg" data-st="3"><path class="s-solder" d="M158 110 Q180 134 202 110 Z"/></g>`
      + `<g class="stg wire-short" data-st="1"><path class="s-wire" d="M180 50 V124"/></g>`
      + "</svg>";
  }

  // ---------------------------------------------------------------- pages
  const INTRO = {
    "": "<p>Krátké návody k celé cestě: export z KiCadu, příprava cuprextitu, počátek v Controlleru a oboustranné desky. Přepínač vlevo (na telefonu nahoře) ukáže návod pro jednostrannou nebo oboustrannou desku.</p>",
    kicad: "<p>Hub potřebuje Gerbery mědi a obrysu a vrtací soubor Excellon – vše se stejným počátkem a v milimetrech. Číslované volby v obrázcích odpovídají řádkům tabulek; klikni na číslo nebo na řádek.</p>",
    priprava: "<p>Izolace V-bitem je citlivá na výšku: šířka drážky závisí na hloubce. Deska proto musí ležet rovně a pevně – celou plochou na pásce.</p>",
    pocatek: "<p>Program počítá s počátkem X0 Y0 v levém dolním rohu. Kde přesně ten roh je, záleží na tom, jestli má job zadaný rozměr cuprextitu.</p>",
    oboustranna: "<p>Hub vytvoří dva programy: A (horní strana) a B (spodní strana po překlopení). Desku drží na místě dva zarovnávací kolíky ⌀3 mm, které program A sám vyfrézuje.</p>",
  };

  const CHECK = [
    { id: "cu", t: "Cuprextit", s: "FR4 1,6 mm; rozměr zadej do jobu, když deska nejde na roh", m: "" },
    { id: "wood", t: "Dřevěná podložka (obětní deska)", s: "rovná MDF / překližka, větší než cuprextit, silnější než 3 mm", m: "" },
    { id: "tape", t: "Oboustranná lepicí páska", s: "tenká, celoplošně lepicí – ne pěnová", m: "" },
    { id: "ipa", t: "Izopropylalkohol a hadřík", s: "odmaštění mědi i podložky", m: "" },
    { id: "vbit", t: "V-bit pro izolaci", s: "ten, který má job v roli Izolace", m: "" },
    { id: "drills", t: "Vrtáky podle děr v desce", s: "krok 2 jobu ukáže potřebné průměry", m: "" },
    { id: "endmill", t: "Stopková fréza", s: "obrys a frézované díry (podle jobu)", m: "" },
    { id: "gcode", t: "Program nahraný na SD kartu stroje", s: "v jobu krok 6 – Odeslat", m: "" },
    { id: "pins", t: "2 zarovnávací kolíky ⌀3 mm", s: "ocelové kolíky nebo hladké stopky vrtáků ⌀3 mm, do díry těsně", m: "double" },
    { id: "wire", t: "Drátek a páječka na průchody", s: "odizolovaný drát ⌀0,5–0,8 mm nebo odstřižené nožičky součástek", m: "double" },
    { id: "safety", t: "Zavřený kryt a odsávání", s: "prach ze sklolaminátu nedýchej", m: "" },
  ];

  const PAGES = {};
  PAGES[""] = () => {
    const flow = [
      ["Návrh v KiCadu", "Spoje, díry podle vrtáků, uzavřený obrys Edge.Cuts.", "kicad", "KiCad"],
      ["Export Gerberů a vrtání", "F.Cu, Edge.Cuts (B.Cu), Excellon v mm, vše jako ZIP.", "kicad", "KiCad"],
      ["Job v hubu", "Joby → Nový PCB job: nahrát ZIP, nástroje, rozmístění, Generovat, Odeslat na SD.", null, "hub"],
      ["Příprava desky", "Cuprextit nalepit oboustrannou páskou na rovnou dřevěnou podložku.", "priprava", "u stroje"],
      ["Počátek a Z", "Laserem najet na levý dolní roh, nastavit počátek, změřit Z / autolevel.", "pocatek", "Controller"],
      ["Spuštění a výměny nástrojů", "Program spouštíš v Controlleru; hub hlásí výměny nástrojů a průběh.", null, "Controller"],
    ];
    return `<section class="hp-box" data-sec="Postup">
        <h3>Celý postup</h3>
        <ol class="hp-flow">${flow.map(([t, d, link, where]) => `<li><span class="hp-where${where === "Controller" ? " ctrl" : ""}">${where}</span><b>${t}</b><span>${d}</span>${link ? `<a href="#napoveda/${link}">Návod ›</a>` : ""}</li>`).join("")}
          <li class="hp-only-double"><span class="hp-where">u stroje</span><b>Překlopení a strana B</b><span>Po programu A desku překlopit na kolíky, spustit program B. Počátek XY neměnit.</span><a href="#napoveda/oboustranna">Návod ›</a></li></ol>
      </section>
      <section class="hp-box" data-sec="Co stroj udělá">
        <h3>Co stroj udělá – pořadí operací</h3>
        <div class="hp-anim" data-anim="order">
          <div class="hp-svgbox op-svg"></div>
          <ol class="op-list" aria-label="Pořadí operací"></ol>
          <div class="hp-ctrls"><button type="button" class="btn sm" data-act="play">${ic("play")}Přehrát</button>
            <button type="button" class="btn ghost sm" data-act="prev" aria-label="Předchozí krok">‹ Zpět</button>
            <button type="button" class="btn ghost sm" data-act="next" aria-label="Další krok">Další ›</button>
            <span class="hp-cap" aria-live="polite"></span></div>
        </div>
        <p class="hp-small">Mezi kroky s jiným nástrojem stroj zastaví ve stavu Tool a hub ukáže kartu „Je potřeba vyměnit tool…“. Výměnu potvrdíš v Controlleru.</p>
      </section>
      <section class="hp-box" data-sec="Co mít připravené">
        <h3>Co mít připravené</h3>
        <div class="hp-checkbar"><span class="hp-small hp-checkcount"></span><span class="hp-meter" aria-hidden="true"><span></span></span><button type="button" class="btn ghost sm" data-act="uncheck">Zrušit odškrtnutí</button></div>
        <ul class="hp-check">${CHECK.map((c) => `<li class="${c.m ? "hp-only-" + c.m : ""}"><label><input type="checkbox" data-check="${c.id}"><span class="hp-ct"><span>${c.t}</span><small>${c.s}</small></span></label></li>`).join("")}</ul>
        <p class="hp-small">Odškrtnutí si pamatuje tento prohlížeč.</p>
      </section>
      ${photo("prehled-hotova-deska", "Hotová vyfrézovaná deska vedle stejné desky v KiCadu (izolace, díry, obrys) – ukázka výsledku.", { cap: "Výsledek: izolační drážky V-bitem, vyvrtané díry, vyříznutý obrys." })}`;
  };

  PAGES.kicad = () => steps([
    { t: "Před exportem: kontrola návrhu", s: "obrys, rozměr, vrstvy, díry", b: `
      <ul>
        <li><b>Obrys</b> nakresli na vrstvu <code>Edge.Cuts</code> jako <b>uzavřený</b> tvar. Podle obrysu hub určí počátek X0 Y0 (levý dolní roh) a desku vyřízne.</li>
        <li><b>Rozměr</b>: pracovní plocha Carvery je 302 × 212 mm. Větší deska je chyba (hub poradí, když stačí otočit o 90°).</li>
        <li class="hp-only-single"><b>Spoje jen na F.Cu</b>. Spoje na B.Cu by se u jednostranné desky nevyfrézovaly.</li>
        <li class="hp-only-double"><b>Spoje na F.Cu i B.Cu</b>; průchody (vias) nebudou prokovené – viz <a href="#napoveda/oboustranna">Oboustranná deska</a>.</li>
        <li><b>Díry</b> navrhuj na průměry vrtáků, které máš v <a href="#library">Nástrojích</a>. Díra se přichytí na vrták v toleranci ±0,15 mm; větší díry se frézují.</li>
        <li><b>Šířky spojů a mezery</b> přizpůsob V-bitu – šířku drážky spočítá <a href="#kalkulacka">Kalkulačka V-bitu</a>.</li>
        <li>Spusť <b>DRC</b> a přepočítej rozlité plochy (zóny).</li>
      </ul>` },
    { t: "Okno Plot (Gerbery)", s: "Soubor → Výrobní výstupy → Gerbery… (File → Fabrication Outputs → Gerbers)", b: `
      <div class="hp-svgbox hp-dialog" data-dialog="plot">${plotSvg()}</div>
      <div class="hp-tblwrap"><table class="hp-tbl" data-for="plot"><thead><tr><th></th><th>Volba</th><th>Nastavení</th><th>Proč</th></tr></thead><tbody>
        <tr data-hl="1"><td><span class="hp-cn">1</span></td><td>Plot format</td><td class="hp-val">Gerber</td><td>Hub čte Gerbery (RS-274X).</td></tr>
        <tr data-hl="2"><td><span class="hp-cn">2</span></td><td>Include Layers</td><td class="hp-val">F.Cu, Edge.Cuts<span class="hp-only-double"> a B.Cu</span></td><td>F.Cu = přední měď, Edge.Cuts = obrys${mode === "double" ? ", B.Cu = zadní měď" : "; B.Cu jen u oboustranné desky"}. Maska, potisk a pasta nevadí – hub je pozná a nepoužije.</td></tr>
        <tr data-hl="3"><td><span class="hp-cn">3</span></td><td>Use drill/place file origin</td><td class="hp-val">vypnuto</td><td>Gerbery a vrtání musí mít <b>stejný počátek</b> (ve vrtání „Drill Origin: Absolute“). Kde počátek v KiCadu leží, je jedno – hub desku sám posune do levého dolního rohu obrysu.</td></tr>
        <tr data-hl="4"><td><span class="hp-cn">4</span></td><td>Mirrored plot</td><td class="hp-val">vypnuto</td><td>Nic nezrcadli – spodní stranu pro program B zrcadlí hub sám.</td></tr>
        <tr data-hl="5"><td><span class="hp-cn">5</span></td><td>Drill marks</td><td class="hp-val">None</td><td>Značky vrtání by v ploškách udělaly kroužky a V-bit by je obfrézoval.</td></tr>
        <tr data-hl="6"><td><span class="hp-cn">6</span></td><td>Use Protel filename extensions</td><td class="hp-val">vypnuto (doporučeno)</td><td>Hub pozná obojí; názvy <code>deska-F_Cu.gbr</code> jsou čitelnější než <code>deska.gtl</code>.</td></tr>
        <tr data-hl="7"><td><span class="hp-cn">7</span></td><td>Coordinate format</td><td class="hp-val">4.6, unit mm</td><td>Milimetry s dostatečnou přesností.</td></tr>
        <tr data-hl="8"><td><span class="hp-cn">8</span></td><td>Use extended X2 format</td><td class="hp-val">zapnuto</td><td>Atribut X2 říká, která vrstva je která – hub vrstvu pozná i u přejmenovaného souboru. (Bez X2 je KiCad zapíše jako komentáře, funguje to taky.)</td></tr>
        <tr data-hl="9"><td><span class="hp-cn">9</span></td><td>Check zone fills before plotting</td><td class="hp-val">zapnuto</td><td>Rozlité plochy (GND) se před exportem přepočítají.</td></tr>
        <tr data-hl="10"><td><span class="hp-cn">10</span></td><td>Plot, pak Generate Drill Files…</td><td class="hp-val">klik</td><td>Nejdřív <b>Plot</b> (vytvoří Gerbery), pak otevři okno vrtání se stejnou výstupní složkou.</td></tr>
      </tbody></table></div>
      <p class="hp-small">Názvy voleb jsou z anglického KiCadu 8; v jiné verzi nebo v češtině se mohou mírně lišit. ${verify("Ověř podle své verze KiCadu")}</p>
      ${photo("kicad-plot", "Snímek obrazovky okna Plot v KiCadu nastaveného podle tabulky (celé okno).", { wide: true, cap: "Skutečné okno Plot." })}` },
    { t: "Okno Generate Drill Files (vrtání)", s: "tlačítko Generate Drill Files… v okně Plot", b: `
      <div class="hp-svgbox hp-dialog" data-dialog="drill">${drillSvg()}</div>
      <div class="hp-tblwrap"><table class="hp-tbl" data-for="drill"><thead><tr><th></th><th>Volba</th><th>Nastavení</th><th>Proč</th></tr></thead><tbody>
        <tr data-hl="1"><td><span class="hp-cn">1</span></td><td>Drill File Format</td><td class="hp-val">Excellon</td><td>Hub čte vrtání ve formátu Excellon (<code>.drl</code>).</td></tr>
        <tr data-hl="2"><td><span class="hp-cn">2</span></td><td>Mirror Y axis</td><td class="hp-val">vypnuto</td><td>Jinak by díry vyšly zrcadlově a neseděly na měď.</td></tr>
        <tr data-hl="3"><td><span class="hp-cn">3</span></td><td>PTH and NPTH in single file</td><td class="hp-val">jak chceš</td><td>Hub PTH i NPTH sloučí. Když jsou zvlášť, nahraj oba (ZIP je obsahuje) – bez <code>-NPTH.drl</code> se montážní díry nevyvrtají.</td></tr>
        <tr data-hl="4"><td><span class="hp-cn">4</span></td><td>Drill Origin</td><td class="hp-val">Absolute</td><td>Stejný počátek jako Gerbery (volba 3 v okně Plot vypnutá). Jinak hub ohlásí „Vrtání nesedí na desku“.</td></tr>
        <tr data-hl="5"><td><span class="hp-cn">5</span></td><td>Drill Units</td><td class="hp-val">Millimeters</td><td>V palcích vyjdou průměry i polohy nesmyslně.</td></tr>
        <tr data-hl="6"><td><span class="hp-cn">6</span></td><td>Zeros Format</td><td class="hp-val">Decimal format</td><td>Čísla s desetinnou tečkou – poloha děr se nedá splést.</td></tr>
        <tr data-hl="7"><td><span class="hp-cn">7</span></td><td>Map / Report File</td><td class="hp-val">není potřeba</td><td>Mapu vrtání hub ignoruje; nevadí, když v ZIPu je.</td></tr>
        <tr data-hl="8"><td><span class="hp-cn">8</span></td><td>Generate Drill File</td><td class="hp-val">klik</td><td>Vytvoří <code>deska-PTH.drl</code> a <code>deska-NPTH.drl</code> (nebo jeden soubor).</td></tr>
      </tbody></table></div>
      <p class="hp-small">${verify("Ověř podle své verze KiCadu")} Popisky tlačítek se mezi verzemi KiCadu liší (např. „Generate“ místo „Generate Drill File“).</p>
      ${photo("kicad-drill", "Snímek obrazovky okna Generate Drill Files nastaveného podle tabulky (celé okno).", { wide: true, cap: "Skutečné okno vrtání." })}` },
    { t: "Zabalit do ZIPu a nahrát do hubu", s: "Joby → Nový PCB job → krok 1", b: `
      <ol>
        <li>Výstupní složku (např. <code>gerber/</code>) zabal do <b>ZIPu</b> – v správci souborů pravým tlačítkem „Komprimovat“ / „Odeslat do → Komprimovaná složka“. Nebo v hubu zvol „Vybrat složku“.</li>
        <li>V hubu: <a href="#jobs">Joby</a> → <b>Nový PCB job</b> → krok 1 <b>Nahrát ZIP</b> (nebo přetáhni soubory do okna).</li>
        <li>Zkontroluj, co hub v souborech poznal:</li>
      </ol>
      <div class="hp-tblwrap"><table class="hp-tbl"><thead><tr><th>Soubor z KiCadu</th><th>Hub pozná jako</th></tr></thead><tbody>
        <tr><td><code>blink-F_Cu.gbr</code></td><td>přední měď (F.Cu)</td></tr>
        <tr><td><code>blink-B_Cu.gbr</code></td><td><span class="hp-only-double">zadní měď (B.Cu) – program B</span><span class="hp-only-single">zadní měď – u jednostranné desky se nepoužije</span></td></tr>
        <tr><td><code>blink-Edge_Cuts.gbr</code></td><td>obrys (Edge.Cuts)</td></tr>
        <tr><td><code>blink-PTH.drl</code>, <code>blink-NPTH.drl</code></td><td>vrtání – sloučí se</td></tr>
        <tr><td><code>blink-F_Mask.gbr</code>, <code>blink-F_Silkscreen.gbr</code></td><td>maska, potisk – nepoužije se</td></tr>
        <tr><td><code>blink-job.gbrjob</code>, <code>blink-all-pos.csv</code></td><td>pomocné soubory – nepoužije se</td></tr>
      </tbody></table></div>
      <p class="hp-small">Hub vrstvu pozná podle atributu X2, podle přípony KiCadu (<code>-F_Cu</code>, <code>-Edge_Cuts</code>, <code>-PTH.drl</code> …) nebo podle obsahu. Projektové soubory KiCadu (<code>.kicad_pcb</code> …) v ZIPu nevadí. Chceš to nejdřív zkusit? V kroku 1 je tlačítko „Vyzkoušet na ukázkové desce“.</p>` },
  ], { open: [1], sec: "Postup exportu" }) + errors([
    { t: "„Vrtání nesedí na desku“ – díry mimo obrys", b: "<p>Gerbery a vrtání mají jiný počátek: v okně Plot je zapnuté „Use drill/place file origin“ a ve vrtání „Absolute“ (nebo naopak). Nastav obojí stejně a exportuj Gerbery i vrtání znovu, najednou.</p>" },
    { t: "Nesmyslné průměry děr nebo obří souřadnice", b: "<p>Vrtání je v palcích nebo bez desetinné tečky. Ve vrtání zvol <b>Millimeters</b> a <b>Decimal format</b>.</p>" },
    { t: "„Obrys desky není uzavřený“", b: "<p>Na Edge.Cuts se čáry nepotkávají. Hub vypíše místa volných konců – v KiCadu je spoj (přichytávání na konce čar) a exportuj znovu.</p>" },
    { t: "Prázdná vrstva / chybí soubor", b: "<p>Vrstva nebyla v okně Plot zaškrtnutá. Zaškrtni F.Cu, Edge.Cuts (a B.Cu) a exportuj znovu.</p>" },
    { t: "Spodní strana vyšla zrcadlově", only: "double", b: "<p>V okně Plot bylo zapnuté „Mirrored plot“. Vypni ho – zrcadlení pro program B dělá hub.</p>" },
    { t: "Kroužky vyfrézované v ploškách", b: "<p>„Drill marks“ nebyly „None“. Nastav None a exportuj Gerbery znovu.</p>" },
    { t: "Spoje na B.Cu u jednostranné desky", only: "single", b: "<p>Hub zadní měď u jednostranné desky nepoužije. Přesuň spoje na F.Cu, nebo v jobu zapni „Oboustranná deska“.</p>" },
  ]);

  PAGES.priprava = () => `<section class="hp-box" data-sec="Postup lepení">
      <h3>Postup lepení</h3>
      <div class="hp-anim" data-anim="tape">
        <div class="hp-svgbox">${tapeSvg()}</div>
        <div class="hp-ctrls"><button type="button" class="btn sm" data-act="play">${ic("play")}Přehrát</button>
          <button type="button" class="btn ghost sm" data-act="prev" aria-label="Předchozí krok">‹ Zpět</button>
          <button type="button" class="btn ghost sm" data-act="next" aria-label="Další krok">Další ›</button>
          <span class="hp-cap" aria-live="polite"></span></div>
      </div>
    </section>` + steps([
    { t: "Podložka", s: "dřevěná obětní deska", b: `<p>Rovná deska z MDF nebo překližky, větší než cuprextit, pevně upnutá ke stolu stroje, aby se nehýbala. Fréza při vyřezávání obrysu a vrtáky projdou kousek do ní – proto „obětní“.</p>
      <p class="hp-only-double">U oboustranné desky jdou díry pro kolíky 2 mm do podložky – podložka musí být silnější a pod místy kolíků nesmí být šrouby.</p>
      ${photo("priprava-podlozka", "Dřevěná podložka upnutá na stole Carvery, pohled shora šikmo – je vidět upnutí a čistý povrch.")}` },
    { t: "Očistit", s: "prach, třísky, mastnota", b: `<p>Z podložky smeť prach a třísky z minulé práce – každé zrnko pod deskou je hrbol. Měď i rubovou stranu cuprextitu otři izopropylalkoholem; měď už pak nechytej prsty.</p>` },
    { t: "Pruhy oboustranné pásky", s: "rovnoběžně, těsně vedle sebe, nepřekrývat", b: `<ul>
        <li>Tenká celoplošně lepicí páska (ne pěnová – pruží a deska by se pod V-bitem prohýbala).</li>
        <li>Pruhy rovnoběžně a těsně vedle sebe, <b>bez překrývání</b> – dvojitá vrstva je hrbol.</li>
        <li>Až k okrajům cuprextitu, aby se rohy a hrany nezvedaly.</li>
        <li>Páska nesmí být zvlněná ani s bublinami.</li>
      </ul>${photo("priprava-paska", "Podložka s nalepenými pruhy oboustranné pásky těsně vedle sebe, ještě s ochrannou fólií částečně sloupnutou; pohled shora.")}` },
    { t: "Přiložit a přitlačit cuprextit", s: "rovnoběžně s osami stroje", b: `<ul>
        <li>Hrany cuprextitu drž rovnoběžně s osami X a Y stroje – hlavně když job počítá s rozměrem cuprextitu a počátkem v jeho rohu.</li>
        <li>Přitlač celou plochu – válečkem nebo přes hadřík dlaní, od středu k okrajům; rohy a hrany zvlášť.</li>
        <li>Zkus prstem rohy: nesmí pružit ani odstávat.</li>
      </ul>${photo("priprava-pritlaceni", "Přitlačování nalepeného cuprextitu válečkem nebo dlaní přes hadřík; vidět celou desku na podložce.")}` },
  ], { lead: "Podrobnosti ke každému kroku:", sec: "Podrobnosti" }) + `<section class="hp-box" data-sec="Proč rovně">
      <h3>Proč tolik záleží na rovině</h3>
      <div class="hp-svgbox narrow">${flatSvg()}</div>
      <p>V-bit má tvar písmene V: čím hlouběji jde, tím širší drážku vyřízne. Když je deska prohnutá nebo na kraji odlepená o pár desetin milimetru, jinde V-bit měď vůbec nepřeřízne a jinde vyřízne drážku tak širokou, že zúží spoje. Kolik je to přesně pro tvůj V-bit, ukáže <a href="#kalkulacka">Kalkulačka V-bitu</a>.</p>
      ${note("", "<p>Autolevel v Controlleru drobné nerovnosti vyrovná, ale odlepenou nebo pružící desku nezachrání – nejdřív pořádně nalepit.</p>")}
    </section>` + errors([
    { t: "Izolace uprostřed nepřeřízla měď", b: "<p>Deska se uprostřed zvedá (bublina, nečistota pod páskou, pěnová páska). Odlep, očisti a nalep znovu; v Controlleru použij autolevel.</p>" },
    { t: "Na kraji jsou drážky moc široké", b: "<p>Kraj je níž nebo výš než střed (prohnutý cuprextit, překrytá páska). Zkontroluj rovinu a změř Z / autolevel znovu.</p>" },
    { t: "Deska se při vyřezávání obrysu utrhla", b: "<p>Málo pásky pod deskou nebo pod jejími okraji. Pruhy veď až k okrajům a pod každou desku panelu.</p>" },
  ]);

  PAGES.pocatek = () => CTRL_NOTE + `<section class="hp-box" data-sec="Kde je počátek">
      <h3>Kde je počátek X0 Y0</h3>
      <div class="hp-anim" data-anim="origin">
        <div class="hp-ctrls"><div class="hp-seg" role="group" aria-label="Typ jobu">
            <button type="button" data-om="board">Jen deska</button><button type="button" data-om="stock">S rozměrem cuprextitu</button></div>
          <button type="button" class="btn ghost sm" data-act="play">${ic("play")}Laser na počátek</button></div>
        <div class="hp-svgbox or-svg"></div>
        <p class="hp-cap or-cap" aria-live="polite"></p>
      </div>
    </section>` + steps([
    { t: "Home", s: "v Controlleru", b: `<p>Po zapnutí stroje se v Controlleru připoj a spusť ${ui("Home")}. Bez toho skončí spuštění programu alarmem „Machine has not been homed“.</p>` },
    { t: "Zapnout zaměřovací laser", s: "probe jako nástroj, dvakrát klepnout na spodek probe", b: `
      <ol>
        <li>V Controlleru měj jako aktuální nástroj vybranou <b>probe</b> – probe je ve vřetenu. ${verify("Přesné pojmenování a místo volby nástroje v Controlleru ověř na stroji.")}</li>
        <li>Laser zapneš tak, že <b>dvakrát jemně klepneš prstem na spodek probe</b>. Laser u probe svítí slabě a ukazuje bod, kam míří.</li>
      </ol>
      <div class="hp-svgbox narrow">${probeTapSvg()}</div>
      ${note("warn", "<p>Do laseru se nedívej. Laser zapínej jen na zaměření a potom ho vypni.</p>")}
      <div class="hp-figrow">${photo("probe-laser", "Probe ve vřetenu zblízka a laserový bod na mědi. Laser se zapíná dvojím klepnutím na spodek probe (probe vybraná jako nástroj).")}${photo("controller-probe", "Snímek obrazovky Controlleru s probe vybranou jako aktuální nástroj.", { wide: true })}</div>` },
    { t: "Najet laserem na levý dolní roh", s: "posuv os v Controlleru", b: `
      <p>Posuvem os v Controlleru najeď laserovým bodem přesně na:</p>
      <ul><li class="hp-only-single"><b>Job jen s deskou</b> (bez rozměru cuprextitu): budoucí levý dolní roh desky – bod na cuprextitu s okrajem pár mm od levé a spodní hrany, aby se celá deska vešla.</li>
        <li><b>Job s rozměrem cuprextitu</b> (panel${mode === "double" ? ", oboustranná deska" : " nebo oboustranná deska"}): levý dolní roh cuprextitu – v náhledu jobu značka 0,0.</li></ul>
      <p>Na konci najížděj pomalým krokem a zkontroluj bod zblízka.</p>
      ${photo("pocatek-laser-roh", "Makro: červený laserový bod přesně na levém dolním rohu cuprextitu.")}` },
    { t: "Nastavit počátek X a Y", s: "Set Origin → Current Pos", b: `
      <p>V Controlleru ${ui("Set Origin")} → záložka ${ui("Auto-Set By Offset")} → ${ui("Current Pos")}, X a Y Offset 0 → ${ui("Ok")}. Počátek se nastaví hned. ${verify()}</p>
      <p>Laserový bod je od osy vřetena posunutý – počátek má být tam, kam svítil laser. ${verify("Ověř na stroji, že Controller posun laseru započítá: po nastavení počátku a vypnutí laseru najeď nástrojem na X0 Y0 a zkontroluj, že stojí nad rohem.")}</p>
      ${photo("controller-origin", "Snímek obrazovky Controlleru: okno Set Origin, záložka Auto-Set By Offset, zvolené Current Pos.", { wide: true })}` },
    { t: "Vypnout laser", s: "před nástrojem a spuštěním", b: `<p>Laser před spuštěním programu vypni – zřejmě stejně, dvojím klepnutím na spodek probe. ${verify("Ověř na stroji, jak se laser vypíná (dvojí klepnutí na spodek probe / výměna nástroje).")}</p>` },
    { t: "Výška Z a autolevel", s: "povrch mědi = Z0", b: `
      <p>Nulová výška je povrch mědi. Změř ji podle zvyklosti – ${ui("ZProbe…")} na cuprextitu – a při spuštění programu zapni ${ui("Auto Leveling")} pro oblast desky. Izolace V-bitem je na výšku citlivá. ${verify()}</p>
      <p class="hp-only-double">U strany B počátek X a Y neměň; Z můžeš změřit znovu.</p>` },
    { t: "Spustit program", s: "v Controlleru", b: `<p>Vyber na SD kartě program, který hub nahrál, a spusť ho v Controlleru. Hub pak ukazuje průběh a kartu „Je potřeba vyměnit tool…“ při každé výměně nástroje – potvrzuješ ji v Controlleru.</p>` },
  ], { open: [1, 3], sec: "Postup v Controlleru" }) + errors([
    { t: "Alarm „Machine has not been homed“", b: "<p>Stroj po zapnutí neudělal Home. V Controlleru Home a spusť znovu.</p>" },
    { t: "Alarm „Soft Endstop … was exceeded“", b: "<p>Počátek není nastavený nebo leží tak, že program vyjede mimo pracovní prostor. Nastav počátek X Y znovu (levý dolní roh).</p>" },
    { t: "Deska vyšla posunutá o okraj", b: "<p>Počátek byl v rohu cuprextitu, ale job neměl rozměr cuprextitu (nebo naopak). Řiď se větou u kroku 6 jobu: „Work origin = levý dolní roh desky / cuprextitu“.</p>" },
    { t: "Nástroj nestojí tam, kde svítil laser", b: "<p>Posun mezi laserovým bodem a osou vřetena se nezapočítal, nebo je špatně zkalibrovaný. Najeď nástrojem na X0 Y0, porovnej s rohem a nastav počátek znovu; kalibraci posunu laseru zkontroluj v Controlleru.</p>" },
    { t: "Laser se nezapne", b: "<p>Jako aktuální nástroj v Controlleru není vybraná probe, nebo klepnutí nebyla dvě rychle po sobě. Vyber probe a dvakrát jemně klepni na její spodek.</p>" },
  ]);

  PAGES.oboustranna = () => (mode === "single" ? note("", "<p>Tahle kapitola je pro <b>oboustrannou desku</b> – přepínač vlevo (na telefonu nahoře) přepne i ostatní návody.</p>") : "")
    + `<section class="hp-box" data-sec="Dva programy">
      <h3>Dva programy: A a B</h3>
      <ol>
        <li><b>Program A – horní strana</b> (<code>…_A_top.nc</code>): vrtání všech děr, izolace přední mědi, frézované díry a nakonec díry pro dva zarovnávací kolíky ⌀3 mm – stopková fréza je frézuje šroubovicí skrz desku 2 mm do podložky.</li>
        <li><b>Překlopení</b>: do děr zasuň kolíky, desku sundej, překlop podle zvolené osy a nasaď na kolíky.</li>
        <li><b>Program B – spodní strana</b> (<code>…_B_bottom.nc</code>): izolace zadní mědi (hub ji zrcadlí) a nakonec obrys.</li>
      </ol>
      ${note("warn", "<p><b>Počátek X Y mezi programy A a B neměň.</b> Cuprextit leží po překlopení na stejném místě, kolíky ho drží. Výšku Z můžeš změřit znovu.</p>")}
      <p class="hp-small">Oboustranná deska potřebuje v jobu rozměr cuprextitu – podle něj hub zrcadlí spodní stranu a umístí kolíky. Počátek je pak levý dolní roh cuprextitu.</p>
    </section>
    <section class="hp-box" data-sec="Osa a kolíky">
      <h3>Osa překlopení a kolíky</h3>
      <div class="hp-ctrls"><div class="hp-seg" role="group" aria-label="Jak desku překlopíš">
        <button type="button" data-axis="x">Zleva doprava</button><button type="button" data-axis="y">Odspodu nahoru</button></div>
        <span class="hp-cap">Stejná volba jako v jobu: krok 4 → „Jak desku překlopíš“.</span></div>
      <div class="hp-figrow">
        <figure class="hp-fig"><div class="hp-svgbox pins-svg"></div><figcaption class="pins-cap"></figcaption></figure>
        <figure class="hp-fig"><div class="hp-anim" data-anim="flip">
          <div class="hp-flipstage" data-axis="x"><div class="hp-flipcard"><div class="hp-face a"></div><div class="hp-face b"></div></div><div class="hp-flipaxis"></div></div>
          <div class="hp-ctrls"><button type="button" class="btn sm" data-act="flip">${ic("repeat")}<span>Překlopit</span></button><span class="hp-cap flip-cap" aria-live="polite"></span></div>
        </div></figure>
      </div>
      <ul>
        <li>Hub dá kolíky na osu překlopení (po překlopení padnou samy na sebe) – jeden před a jeden za deskami. Když se tam nevejdou, dá je jako souměrnou dvojici po stranách osy.</li>
        <li>Od desek a od kraje cuprextitu drží odstup aspoň 1,5 mm – nech kolem desek volné místo.</li>
        <li>Kolíky: ocelové kolíky ⌀3 mm nebo hladké stopky vrtáků ⌀3 mm. Musí jít do díry těsně, bez vůle.</li>
      </ul>
      <div class="hp-figrow">${photo("oboustranna-koliky", "Po programu A: cuprextit ještě nalepený, ve dvou frézovaných dírách zasunuté kolíky ⌀3 mm; pohled šikmo shora.")}${photo("oboustranna-preklopena", "Překlopený cuprextit nasazený na kolících, spodní strana nahoře, znovu přilepený.")}</div>
    </section>` + steps([
    { t: "Program A", s: "horní strana", b: `<p>Nalep cuprextit, nastav počátek (levý dolní roh cuprextitu) a Z, spusť program A v Controlleru. Po dokončení desku <b>neodlepuj</b> – nejdřív zkontroluj, že díry pro kolíky prošly do podložky.</p>` },
    { t: "Kolíky a překlopení", s: "počátek XY neměnit", b: `<ol><li>Zasuň kolíky do děr (projdou deskou do podložky).</li><li>Opatrně odlep desku a vytáhni ji z kolíků; kolíky zůstanou v podložce.</li><li>Na podložku nalep nové pruhy pásky (mimo kolíky).</li><li>Desku překlop podle zvolené osy – roh ● musí skončit tam, kde ho ukazuje animace – a nasaď ji dírami na kolíky. Přitlač.</li></ol>` },
    { t: "Program B", s: "spodní strana a obrys", b: `<p>Počátek X Y nech, jak byl. Z můžeš změřit znovu (povrch spodní mědi). Spusť program B – vyfrézuje spodní měď a nakonec desku vyřízne.</p>` },
    { t: "Průchody (vias) propojit drátkem", s: "díry nejsou prokovené", b: `
      <p>Stroj díry jen vyvrtá – stěny nejsou pokovené, horní a spodní měď spolu nejsou spojené. Každý průchod propoj drátkem zapájeným z obou stran.</p>
      <div class="hp-anim" data-anim="via">
        <div class="hp-svgbox narrow">${viaSvg()}</div>
        <div class="hp-ctrls"><button type="button" class="btn ghost sm" data-act="prev" aria-label="Předchozí krok">‹ Zpět</button><button type="button" class="btn sm" data-act="next" aria-label="Další krok">Další ›</button><span class="hp-cap" aria-live="polite"></span></div>
      </div>
      <p><b>Při návrhu v KiCadu:</b></p>
      <ul>
        <li>Průchodů co nejméně; vrtání průchodu na průměr vrtáku, který máš (např. 0,8 nebo 1,0 mm).</li>
        <li>Větší plošky průchodů (kolem 1,8–2 mm), ať se dají vyvrtat i zapájet.</li>
        <li>Průchody ne pod součástky – musí jít zapájet z obou stran.</li>
        <li>U vývodových součástek pájíš jen ze spodní strany: spoje k nim veď raději po spodní straně, nebo počítej s pájením i shora.</li>
      </ul>
      ${photo("oboustranna-prokov", "Makro průchodu: drátek prostrčený dírou, zapájený a zastřižený, ideálně obě strany vedle sebe.")}` },
  ], { lead: "Postup u stroje:", sec: "Postup u stroje" }) + errors([
    { t: "Spodní strana je posunutá proti horní", b: "<p>Mezi programy se změnil počátek X Y, nebo kolíky mají vůli. Počátek po programu A neměň; použij kolíky, které jdou do díry těsně.</p>" },
    { t: "Spodní strana je zrcadlově obráceně", b: "<p>Deska byla překlopena podle jiné osy, než je v jobu (krok 4 „Jak desku překlopíš“). Roh ● musí po překlopení ležet tam, kde ho ukazuje obrázek.</p>" },
    { t: "Průchody nevedou", b: "<p>Díry nejsou prokovené – každý průchod propoj drátkem a zapájej nahoře i dole. Propojení ověř multimetrem.</p>" },
    { t: "Díry pro kolíky neprošly do podložky", b: "<p>Program je frézuje do hloubky tloušťka cuprextitu + 2 mm. Zkontroluj tloušťku cuprextitu v jobu a upnutí desky.</p>" },
  ]);

  // ---------------------------------------------------------------- wiring
  function wire(box) {
    for (const b of qa(box, '[data-act="expand"]')) {
      b.addEventListener("click", () => {
        const all = qa(b.closest(".hp-steps"), "details.hp-step");
        const open = all.some((d) => !d.open);
        all.forEach((d) => { d.open = open; });
        b.textContent = open ? "Sbalit vše" : "Rozbalit vše";
      });
    }
    wireChecklist(box);
    wireDialogs(box);
    for (const a of qa(box, "[data-anim]")) {
      const kind = a.getAttribute("data-anim");
      if (kind === "order") orderAnim(a);
      else if (kind === "tape") stepAnim(a, TAPE_STEPS, tapeApply);
      else if (kind === "via") stepAnim(a, VIA_STEPS, viaApply, { noPlay: true });
      else if (kind === "origin") originAnim(a);
    }
    wireAxis(box);
    applyPhotos(box);
  }

  function wireChecklist(box) {
    const inputs = qa(box, "input[data-check]");
    if (!inputs.length) return;
    let st = {};
    try { st = JSON.parse(load(LS_CHECK, "{}")) || {}; } catch (e) { st = {}; }
    const count = () => {
      const vis = inputs.filter((i) => { const li = i.closest("li"); return !li || !li.classList.contains("hp-only-" + (mode === "single" ? "double" : "single")); });
      const done = vis.filter((i) => i.checked).length;
      const c = q1(box, ".hp-checkcount"); if (c) c.textContent = `Připraveno ${done} z ${vis.length}`;
      const bar = q1(box, ".hp-meter span"); if (bar && bar.style) bar.style.width = `${vis.length ? Math.round(done / vis.length * 100) : 0}%`;
    };
    for (const i of inputs) {
      i.checked = !!st[i.getAttribute("data-check")];
      i.addEventListener("change", () => { st[i.getAttribute("data-check")] = i.checked; save(LS_CHECK, JSON.stringify(st)); count(); });
    }
    const un = q1(box, '[data-act="uncheck"]');
    if (un) un.addEventListener("click", () => { st = {}; save(LS_CHECK, "{}"); inputs.forEach((i) => { i.checked = false; }); count(); });
    count();
  }

  // table row <-> highlighted option in the dialog drawing
  function wireDialogs(box) {
    for (const tbl of qa(box, "table[data-for]")) {
      const dlg = q1(box, `.hp-dialog[data-dialog="${tbl.getAttribute("data-for")}"]`);
      if (!dlg) continue;
      const set = (n, scrollRow) => {
        qa(dlg, ".s-hl").forEach((r) => r.classList.toggle("on", r.parentNode.getAttribute("data-n") === n));
        qa(dlg, ".s-co").forEach((c) => c.classList.toggle("on", c.getAttribute("data-n") === n));
        qa(tbl, "tr[data-hl]").forEach((r) => r.classList.toggle("on", r.getAttribute("data-hl") === n));
        if (scrollRow) { const r = q1(tbl, `tr[data-hl="${n}"]`); if (r) r.scrollIntoView({ block: "nearest", behavior: reduced() ? "auto" : "smooth" }); }
      };
      for (const r of qa(tbl, "tr[data-hl]")) {
        r.addEventListener("mouseenter", () => set(r.getAttribute("data-hl")));
        r.addEventListener("click", () => { set(r.getAttribute("data-hl")); dlg.scrollIntoView({ block: "nearest", behavior: reduced() ? "auto" : "smooth" }); });
      }
      tbl.addEventListener("mouseleave", () => set(""));
      for (const c of qa(dlg, ".s-co")) {
        const go = () => set(c.getAttribute("data-n"), true);
        c.addEventListener("click", go);
        c.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
      }
    }
  }

  function orderAnim(a) {
    const host = q1(a, ".op-svg"), list = q1(a, ".op-list"), cap = q1(a, ".hp-cap");
    if (!host) return;
    const dbl = mode === "double";
    const stepsList = dbl ? ORDER_DOUBLE : ORDER_SINGLE;
    host.innerHTML = orderSvg(dbl);
    const svgEl = q1(host, "svg");
    for (const p of qa(host, ".op-path")) {
      if (typeof p.getTotalLength === "function" && p.style) p.style.setProperty("--len", String(Math.ceil(p.getTotalLength()) + 2));
    }
    let lastP = null;
    list.innerHTML = stepsList.map((s, i) => {
      let pre = "";
      if (dbl && s.p !== lastP) { pre = s.p ? `<li class="sep">Program ${s.p}</li>` : ""; lastP = s.p; }
      return pre + `<li data-i="${i}"><i>${i + 1}</i>${s.t}</li>`;
    }).join("");
    let i = reduced() ? stepsList.length - 1 : -1, timer = null;
    const apply = () => {
      const shownOps = new Set(stepsList.slice(0, i + 1).map((s) => s.op));
      for (const e of qa(host, "[data-op]")) e.classList.toggle("shown", shownOps.has(e.getAttribute("data-op")));
      if (svgEl) svgEl.classList.toggle("sideB", shownOps.has("flip"));
      for (const li of qa(list, "li[data-i]")) {
        const k = Number(li.getAttribute("data-i"));
        li.classList.toggle("done", k < i); li.classList.toggle("now", k === i);
      }
      if (cap) cap.innerHTML = i < 0 ? "Stiskni <b>Přehrát</b> nebo <b>Další</b>." : `<b>${i + 1}. ${stepsList[i].t}</b> (${stepsList[i].tool}) – ${stepsList[i].d}`;
    };
    const stop = () => { if (timer) { clearInterval(timer); timer = null; } };
    const btn = (act, fn) => { const b = q1(a, `[data-act="${act}"]`); if (b) b.addEventListener("click", fn); };
    btn("play", () => {
      stop(); i = -1; apply();
      if (reduced()) { i = stepsList.length - 1; apply(); return; }
      timer = setInterval(() => { if (i >= stepsList.length - 1) { stop(); return; } i++; apply(); }, 1700);
      later(() => { i = 0; apply(); }, 120);
    });
    btn("next", () => { stop(); if (i < stepsList.length - 1) { i++; apply(); } });
    btn("prev", () => { stop(); if (i > -1) { i--; apply(); } });
    anims.push({ stop });
    apply();
  }

  // generic stepper (tape, via): step k shows every [data-st] <= k
  const TAPE_STEPS = [
    "Čistá, rovná dřevěná podložka pevně upnutá na stole stroje.",
    "Pruhy oboustranné pásky rovnoběžně a těsně vedle sebe, bez překrývání, až k okrajům budoucího cuprextitu.",
    "Odmaštěný cuprextit přiložit hranami rovnoběžně s osami stroje.",
    "Přitlačit celou plochu – válečkem nebo dlaní přes hadřík, od středu k okrajům.",
  ];
  function tapeApply(a, k) {
    for (const e of qa(a, "[data-st]")) {
      const s = Number(e.getAttribute("data-st"));
      e.classList.toggle("shown", s <= k);
    }
    // strips one after another
    const strips = qa(a, ".tape-strip");
    strips.forEach((s, j) => { if (s.style) s.style.transitionDelay = k === 1 && !reduced() ? `${j * 0.18}s` : "0s"; });
    const roller = q1(a, ".roller");
    if (roller && roller.style) {
      roller.style.transition = reduced() ? "none" : "transform 1.8s ease-in-out";
      roller.style.transform = "translateX(0px)";
      if (k >= 3) later(() => { roller.style.transform = "translateX(250px)"; }, 60);
    }
  }
  const VIA_STEPS = [
    "Vyvrtaná díra: stěna není pokovená – horní a spodní měď nejsou spojené.",
    "Prostrč drátek (odizolovaný drát ⌀0,5–0,8 mm nebo odstřiženou nožičku součástky).",
    "Zapájej nahoře.",
    "Otoč desku a zapájej dole.",
    "Zastřihni přečnívající drátek a ověř propojení multimetrem.",
  ];
  function viaApply(a, k) {
    for (const e of qa(a, "[data-st]")) {
      const s = Number(e.getAttribute("data-st"));
      let on = s <= k;
      if (e.classList.contains("wire-long")) on = k >= 1 && k < 4;
      if (e.classList.contains("wire-short")) on = k >= 4;
      if (s === 0) on = k === 0;
      e.classList.toggle("shown", on);
    }
  }
  function stepAnim(a, texts, applyFn, opts) {
    const o = opts || {};
    const cap = q1(a, ".hp-cap");
    let k = 0, timer = null;
    const apply = () => { applyFn(a, k); if (cap) cap.innerHTML = `<b>${k + 1}/${texts.length}</b> ${texts[k]}`; };
    const stop = () => { if (timer) { clearInterval(timer); timer = null; } };
    const btn = (act, fn) => { const b = q1(a, `[data-act="${act}"]`); if (b) b.addEventListener("click", fn); };
    if (!o.noPlay) btn("play", () => {
      stop(); k = 0; apply();
      if (reduced()) { k = texts.length - 1; apply(); return; }
      timer = setInterval(() => { if (k >= texts.length - 1) { stop(); return; } k++; apply(); }, 2200);
    });
    btn("next", () => { stop(); if (k < texts.length - 1) { k++; apply(); } });
    btn("prev", () => { stop(); if (k > 0) { k--; apply(); } });
    anims.push({ stop });
    if (reduced() && !o.noPlay) k = texts.length - 1;
    apply();
  }

  function originAnim(a) {
    const host = q1(a, ".or-svg"), cap = q1(a, ".or-cap");
    let om = mode === "double" ? "stock" : (load("cw.help.origin", "board") === "stock" ? "stock" : "board");
    const segBtns = qa(a, "button[data-om]");
    const draw = (animate) => {
      host.innerHTML = originSvg(om === "stock");
      segBtns.forEach((b) => {
        b.setAttribute("aria-pressed", String(b.getAttribute("data-om") === om));
        b.disabled = mode === "double" && b.getAttribute("data-om") === "board";
        b.title = b.disabled ? "Oboustranná deska má rozměr cuprextitu vždy" : "";
      });
      if (cap) cap.innerHTML = om === "stock"
        ? "<b>Job s rozměrem cuprextitu</b> (panel více desek, oboustranná deska): počátek = <b>levý dolní roh cuprextitu</b>, v náhledu jobu značka 0,0."
        : "<b>Job jen s deskou</b> (bez rozměru cuprextitu): počátek = <b>levý dolní roh desky</b>. Vyber bod na cuprextitu s okrajem od hran, aby se celá deska vešla.";
      laser(animate);
    };
    const laser = (animate) => {
      const g = q1(host, ".laser");
      if (!g || !g.style) return;
      const tx = Number(g.getAttribute("data-tx")), ty = Number(g.getAttribute("data-ty"));
      if (!animate || reduced()) { g.style.transition = "none"; g.style.transform = `translate(${tx}px, ${ty}px)`; return; }
      g.style.transition = "none";
      g.style.transform = "translate(300px, 90px)";
      later(() => { g.style.transition = ""; g.style.transform = `translate(${tx}px, ${ty}px)`; }, 80);
    };
    segBtns.forEach((b) => b.addEventListener("click", () => {
      if (b.disabled) return;
      om = b.getAttribute("data-om"); save("cw.help.origin", om); draw(true);
    }));
    const p = q1(a, '[data-act="play"]');
    if (p) p.addEventListener("click", () => laser(true));
    draw(!reduced());
  }

  function wireAxis(box) {
    const pins = q1(box, ".pins-svg"), stage = q1(box, ".hp-flipstage");
    if (!pins && !stage) return;
    const pinsCap = q1(box, ".pins-cap"), flipCap = q1(box, ".flip-cap"), flipBtn = q1(box, '[data-act="flip"]');
    let flipped = false;
    const capText = () => {
      const how = axis === "x" ? "zleva doprava (kolem svislé osy)" : "odspodu nahoru (kolem vodorovné osy)";
      const where = axis === "x" ? "vpravo dole" : "vlevo nahoře";
      return flipped ? `Překlopeno ${how}: roh ● je teď <b>${where}</b>, díry sedí na kolících. Počátek X Y v Controlleru zůstává.`
        : `Strana A: roh ● vlevo dole. Po překlopení ${how} bude roh ● <b>${where}</b>.`;
    };
    const draw = () => {
      if (pins) pins.innerHTML = pinsSvg(axis);
      if (pinsCap) pinsCap.textContent = axis === "x" ? "Zleva doprava: kolíky na svislé ose uprostřed cuprextitu, nad a pod deskou." : "Odspodu nahoru: kolíky na vodorovné ose uprostřed cuprextitu, vlevo a vpravo od desky.";
      if (stage) {
        flipped = false;
        stage.classList.remove("flipped");
        stage.setAttribute("data-axis", axis);
        const fa = q1(stage, ".hp-face.a"), fb = q1(stage, ".hp-face.b"), ov = q1(stage, ".hp-flipaxis");
        if (fa) fa.innerHTML = faceSvg("a", axis);
        if (fb) fb.innerHTML = faceSvg("b", axis);
        if (ov) ov.innerHTML = axis === "x" ? '<svg viewBox="0 0 460 300" aria-hidden="true"><line class="s-axis" x1="230" y1="2" x2="230" y2="298"/></svg>'
          : '<svg viewBox="0 0 460 300" aria-hidden="true"><line class="s-axis" x1="2" y1="150" x2="458" y2="150"/></svg>';
      }
      if (flipCap) flipCap.innerHTML = capText();
      if (flipBtn) { const s = q1(flipBtn, "span"); if (s) s.textContent = "Překlopit"; }
      for (const b of qa(box, "button[data-axis]")) b.setAttribute("aria-pressed", String(b.getAttribute("data-axis") === axis));
    };
    for (const b of qa(box, "button[data-axis]")) {
      b.addEventListener("click", () => { axis = b.getAttribute("data-axis") === "y" ? "y" : "x"; save(LS_AXIS, axis); draw(); });
    }
    if (flipBtn && stage) flipBtn.addEventListener("click", () => {
      flipped = !flipped;
      stage.classList.toggle("flipped", flipped);
      const s = q1(flipBtn, "span"); if (s) s.textContent = flipped ? "Vrátit" : "Překlopit";
      if (flipCap) flipCap.innerHTML = capText();
    });
    draw();
  }

  // ---------------------------------------------------------------- photos
  function loadPhotos() {
    if (typeof fetch !== "function") { photos = []; return; }
    fetch(PHOTO_DIR + "fotky.json", { cache: "no-store", credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : { fotky: [] }))
      .then((j) => { photos = Array.isArray(j && j.fotky) ? j.fotky.filter((x) => typeof x === "string" && /^[a-z0-9-]+\.(jpe?g|png|webp)$/i.test(x)) : []; if (main) applyPhotos(main); })
      .catch(() => { photos = []; });
  }
  function applyPhotos(box) {
    if (!photos || !photos.length) return;
    for (const slot of qa(box, ".hp-photoslot[data-photo]")) {
      const name = slot.getAttribute("data-photo");
      const file = photos.find((f) => f.replace(/\.[a-z]+$/i, "") === name);
      const ph = q1(slot, ".hp-ph");
      if (!file || !ph || slot.getAttribute("data-loaded")) continue;
      slot.setAttribute("data-loaded", "1");
      const img = el("img", { class: "hp-photo", src: PHOTO_DIR + file, alt: slot.getAttribute("data-alt") || "", loading: "lazy", decoding: "async" });
      img.addEventListener("error", () => { img.replaceWith(ph); });
      ph.replaceWith(img);
    }
  }

  // ---------------------------------------------------------------- module
  window.CW_PAGES = window.CW_PAGES || {};
  window.CW_PAGES.napoveda = {
    title: "Nápověda",
    shortTitle: "Nápověda",
    docTitle() { const t = topicFromHash(); return t && t.id ? `${t.title} – Nápověda` : "Nápověda"; },
    mount(rootEl, c) {
      root = rootEl; ctx = c;
      buildShell();
      loadPhotos();
      window.addEventListener("hashchange", onHash);
    },
    show() {
      visible = true;
      const t = topicFromHash();
      render(t === null ? TOPICS[0] : t, false, true);
    },
    hide() { visible = false; stopAnims(); },
    // for tests / other pages: the sub-page ids
    topics: TOPICS.map((t) => t.id),
  };
})();
