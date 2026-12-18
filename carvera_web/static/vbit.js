"use strict";
// Carvera Hub – Kalkulačka V-bitu (page module, hosted by app.js via window.CW_PAGES).
// One question: how deep must the V-bit go so that the isolation groove has the right width?
// Pure client-side geometry; the only request is GET /api/library (V-bits, default isolation tool).
// The page never writes settings – "Co změnit" tells the user which field in Nástroje to set.
// Styles: vbit.css (linked once at mount; CSP style-src 'self').
(function () {
  const LS_KEY = "cw.vbit";
  const OTHER = "__other";
  const STEP = 0.01;
  // the ?v= the server put on this script's URL (index.html) – the same version for vbit.css
  const VER = ((document.currentScript && document.currentScript.src) || "").split("?")[1] || "";
  const COPPER = [{ um: 18, label: "18 µm (½ oz)" }, { um: 35, label: "35 µm (1 oz) – běžná" }, { um: 70, label: "70 µm (2 oz)" }];
  // tool: null = not chosen yet (use the default isolation V-bit), OTHER = typed by hand, else library id
  const DEFAULTS = { v: 2, tool: null, angle: 30, tip: 0.1, depth: 0.1, mode: "depth", width: 0.15, copper: 35, gap: null, tips: {} };
  const SVGNS = "http://www.w3.org/2000/svg";

  function el(tag, attrs, ...children) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") e.className = v;
      else if (k === "text") e.textContent = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children) if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : document.createTextNode(String(c)));
    return e;
  }
  function svg(tag, attrs, text) {
    const e = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, String(v));
    if (text !== undefined) e.textContent = text;
    return e;
  }
  // 0.1 -> "0,10", 0.1536 -> "0,154", -0.1 -> "−0,10" (KA-01: shared window.cwNum from app.js, the Nástroje
  // form accepts the true minus too); the fallback only matters if app.js failed to load
  function fmt(v, min = 2, max = 3) {
    if (!Number.isFinite(v)) return "–";
    if (window.cwNum) return window.cwNum.format(v, { min, max, group: false });
    const s = Math.abs(v).toLocaleString("cs-CZ", { minimumFractionDigits: min, maximumFractionDigits: max, useGrouping: false });
    return (v < 0 && /[1-9]/.test(s) ? "\u2212" : "") + s;
  }
  const fmtIn = (v) => fmt(v, 2, 3);                 // value written into an input (all inputs here are ≥ 0)
  // "0,2" and "0.2" both work (KA-01)
  const parseNum = (s) => {
    if (window.cwNum) return window.cwNum.parse(s);
    const t = String(s).trim().replace(",", ".").replace("\u2212", "-"); if (t === "") return NaN; const v = Number(t); return Number.isFinite(v) ? v : NaN;
  };
  const round3 = (v) => Math.round(v * 1000) / 1000;
  const tanHalf = (deg) => Math.tan((deg * Math.PI) / 360);

  // ---------------------------------------------------------------- geometry
  // groove width at the surface of a V-bit (included angle `angle`, flat tip `tip`) cutting `depth` deep
  function widthAt(angle, tip, depth) { return tip + 2 * Math.max(0, depth) * tanHalf(angle); }
  function depthFor(angle, tip, width) { return (width - tip) / (2 * tanHalf(angle)); }

  // ---------------------------------------------------------------- state (localStorage cw.vbit)
  function loadState() {
    const out = JSON.parse(JSON.stringify(DEFAULTS));
    let s = null;
    try { s = JSON.parse(localStorage.getItem(LS_KEY) || "null"); } catch (e) { s = null; }
    if (!s || typeof s !== "object") return out;
    const num = (v, lo, hi) => typeof v === "number" && Number.isFinite(v) && v >= lo && v <= hi;
    if (num(s.angle, 1, 179)) out.angle = s.angle;
    if (num(s.tip, 0, 5)) out.tip = s.tip;
    if (num(s.depth, 0, 5)) out.depth = s.depth;
    if (num(s.width, 0, 10)) out.width = s.width;
    if (s.mode === "depth" || s.mode === "width") out.mode = s.mode;
    if (COPPER.some((c) => c.um === s.copper)) out.copper = s.copper;
    if (s.v === 2) {                       // fields whose meaning changed against the old (v1) page
      if (typeof s.tool === "string" && s.tool) out.tool = s.tool;
      if (num(s.gap, 0.001, 10)) out.gap = s.gap;
      if (s.tips && typeof s.tips === "object") for (const [k, v] of Object.entries(s.tips)) if (num(v, 0, 5)) out.tips[k] = v;
    } else if (typeof s.tool === "string" && s.tool) out.tool = s.tool;   // v1: "" = custom values -> default tool
    return out;
  }

  let st = loadState();
  let root = null, ctx = null, refs = {}, mounted = false;
  let vbits = [], defaultIso = "", libLoaded = false, libError = false;

  function save() { try { localStorage.setItem(LS_KEY, JSON.stringify(st)); } catch (e) { /* quota / private mode */ } }

  function ensureCss() {
    if (document.querySelector('link[data-cw="vbit-css"]')) return;
    document.head.append(el("link", { rel: "stylesheet", href: "/static/vbit.css" + (VER ? "?" + VER : ""), "data-cw": "vbit-css" }));
  }

  // ---------------------------------------------------------------- library
  const findTool = (id) => vbits.find((t) => String(t.id) === id) || null;
  const toolLabel = (t) => `T${t.number ?? "?"} – ${t.name || t.id}`;
  function currentTool() { return st.tool && st.tool !== OTHER ? findTool(st.tool) : null; }

  async function loadLibrary() {
    if (!ctx || typeof ctx.api !== "function") { libError = true; renderTool(); update(); return; }
    let lib;
    try { lib = await ctx.api("/api/library"); libError = false; } catch (e) { libError = true; lib = null; }
    if (lib) {
      const tools = Array.isArray(lib.tools) ? lib.tools : [];
      vbits = tools.filter((t) => t && t.type === "vbit");
      const d = lib.defaults && lib.defaults.isolation;
      defaultIso = d && findTool(String(d)) ? String(d) : "";
    }
    libLoaded = true;
    if (!mounted) return;
    // first visit (or the remembered tool was deleted): take the default isolation V-bit
    if (st.tool !== OTHER && !(st.tool && findTool(st.tool))) {
      const pick = defaultIso || (vbits[0] && String(vbits[0].id)) || "";
      if (pick) applyTool(pick, true); else { st.tool = OTHER; save(); }
    }
    renderTool();
    update();
  }

  // take angle / depth from the library tool; the tip is not stored there -> remembered per tool here
  function applyTool(id, initial) {
    st.tool = id;
    const t = findTool(id);
    if (t) {
      if (typeof t.angle_deg === "number" && t.angle_deg > 0 && t.angle_deg < 180) st.angle = t.angle_deg;
      if (typeof st.tips[id] === "number") st.tip = st.tips[id];
      if (typeof t.depth_mm === "number" && t.depth_mm < 0 && (!initial || st.mode === "depth")) st.depth = round3(Math.abs(t.depth_mm));
    }
    save();
    syncInputs();
  }

  // ---------------------------------------------------------------- UI
  // KA-10: Czech message under the field (shared pattern: app.js fieldError -> window.cwFieldError)
  const FIELD_MSG = {
    angle: "Úhel zadej jako číslo od 1 do 179°, např. 30.",
    tip: "Hrot zadej jako číslo v mm (0 a víc), např. 0,1.",
    depth: "Hloubku zadej jako kladné číslo v mm, např. 0,1.",
    width: "Šířku zadej jako kladné číslo v mm, např. 0,15.",
    gap: "Mezeru zadej jako kladné číslo v mm, např. 0,2 – nebo pole nech prázdné.",
  };
  // V8b-07: fields whose current text is invalid – the result must not show the last valid value as if current
  const badKeys = new Set();
  function showErr(inp, key, bad) {
    if (bad) badKeys.add(key); else badKeys.delete(key);
    inp.classList.toggle("vb-in-bad", bad);
    inp.dataset.errKeep = "1"; // the input handler here validates itself
    if (typeof window.cwFieldError === "function") window.cwFieldError(inp, bad ? FIELD_MSG[key] : null, inp.closest(".vb-stepper") || inp.closest(".vb-unitbox"));
    else if (bad) inp.setAttribute("aria-invalid", "true"); else inp.removeAttribute("aria-invalid");
  }
  function numField(id, key, label, unit, { step, wide } = {}) {
    const inp = el("input", { id, type: "text", inputmode: "decimal", autocomplete: "off", spellcheck: "false", class: wide ? "vb-in-big" : "vb-in-sm" });
    inp.addEventListener("input", () => {
      const v = parseNum(inp.value);
      const ok = Number.isFinite(v) && v >= 0 && (key !== "angle" || (v > 0 && v < 180)) && ((key !== "depth" && key !== "width") || v > 0);
      showErr(inp, key, !ok);
      if (!ok) { update(); return; }
      st[key] = v;
      if (key === "tip" && currentTool()) st.tips[st.tool] = v;
      save(); update();
    });
    inp.addEventListener("blur", () => { if (!inp.classList.contains("vb-in-bad")) inp.value = key === "angle" ? fmt(st[key], 0, 1) : fmtIn(st[key]); });
    refs[key] = inp;
    const lab = el("label", { for: id, class: "vb-lab" }, label);
    const box = el("span", { class: "vb-unitbox" }, inp, el("span", { class: "vb-u", "aria-hidden": "true", text: unit }));
    if (!step) return el("span", { class: "vb-pair" }, lab, box);
    const stepBtn = (dir) => el("button", { type: "button", class: "btn vb-step", "aria-label": `${dir < 0 ? "Ubrat" : "Přidat"} ${fmt(STEP)} mm`,
      onclick: () => { st[key] = Math.max(0, round3((Number.isFinite(st[key]) ? st[key] : 0) + dir * STEP)); syncInputs(); save(); update(); } }, dir < 0 ? "−" : "+");
    return el("div", { class: "vb-mainfield" }, lab, el("div", { class: "vb-stepper" }, stepBtn(-1), box, stepBtn(1)));
  }

  // carry the current result over, so switching modes keeps the same groove
  function switchMode(v) {
    if (v === st.mode) return;
    const ok = st.angle > 0 && st.angle < 180 && st.tip >= 0;
    if (ok && v === "width") st.width = Math.round(widthAt(st.angle, st.tip, st.depth) * 100) / 100;
    else if (ok && v === "depth" && st.width > st.tip) st.depth = Math.round(depthFor(st.angle, st.tip, st.width) * 100) / 100;
    st.mode = v; save(); syncInputs(); update();
  }

  function syncInputs() {
    if (!mounted) return;
    for (const k of ["angle", "tip", "depth", "width"]) {
      const inp = refs[k];
      if (!inp) continue;
      inp.value = k === "angle" ? fmt(st[k], 0, 1) : fmtIn(st[k]);
      showErr(inp, k, false);
    }
    if (refs.gap) refs.gap.value = st.gap ? fmtIn(st.gap) : "";
    if (refs.copper) refs.copper.value = String(st.copper);
  }

  function build() {
    refs = {};
    // 1) Fréza
    const sel = el("select", { id: "vb-tool-sel", "aria-describedby": "vb-tool-note" });
    sel.addEventListener("change", () => {
      if (sel.value === OTHER) { st.tool = OTHER; save(); } else applyTool(sel.value, false);
      renderTool(); update();
    });
    refs.sel = sel;
    refs.toolNote = el("p", { class: "hint vb-note", id: "vb-tool-note" });
    const toolCard = el("section", { class: "card vb-card", "aria-labelledby": "vb-h-tool" },
      el("h2", { class: "vb-h", id: "vb-h-tool" }, el("span", { class: "vb-num", "aria-hidden": "true", text: "1" }), "Fréza"),
      el("label", { for: "vb-tool-sel", class: "vh", text: "Fréza (V-bit)" }), sel,
      el("div", { class: "vb-toolline" },
        numField("vb-angle", "angle", "Úhel", "°"),
        numField("vb-tip", "tip", "Hrot", "mm")),
      refs.toolNote);

    // 2) Hloubka / šířka
    const modeBtn = (v, label) => el("button", { type: "button", "data-v": v, "aria-pressed": "false",
      onclick: () => switchMode(v) }, label);
    refs.modes = el("div", { class: "seg vb-modes", role: "group", "aria-label": "Co zadávám" },
      modeBtn("depth", "Znám hloubku"), modeBtn("width", "Chci šířku"));
    refs.depthBox = numField("vb-depth", "depth", "Hloubka řezu", "mm", { step: true, wide: true });
    refs.widthBox = numField("vb-width", "width", "Požadovaná šířka izolace", "mm", { step: true, wide: true });
    const inCard = el("section", { class: "card vb-card", "aria-labelledby": "vb-h-in" },
      el("h2", { class: "vb-h", id: "vb-h-in" }, el("span", { class: "vb-num", "aria-hidden": "true", text: "2" }), "Zadání"),
      refs.modes, refs.depthBox, refs.widthBox);

    // 3) Výsledek
    refs.resK = el("div", { class: "vb-res-k" });
    refs.resV = el("div", { class: "vb-res-v" });
    refs.say = el("p", { class: "vb-say" });
    refs.cu = el("p", { class: "vb-culine" });
    const resCard = el("section", { class: "card vb-card vb-result", "aria-labelledby": "vb-h-res", "aria-live": "polite" },
      el("h2", { class: "vh", id: "vb-h-res", text: "Výsledek" }),
      refs.resK, refs.resV, refs.say, refs.cu);

    // 4) Co změnit
    refs.fix = el("div", { class: "vb-fixbody" });
    refs.fixBtn = el("button", { type: "button", class: "btn primary vb-fixbtn", onclick: openFix }, "Otevřít Nástroje");
    const fixCard = el("section", { class: "card vb-card", "aria-labelledby": "vb-h-fix" },
      el("h2", { class: "vb-h", id: "vb-h-fix" }, el("span", { class: "vb-num", "aria-hidden": "true", text: "3" }), "Co změnit"),
      refs.fix, refs.fixBtn);

    // 5) Podrobnosti
    const copperSel = el("select", { id: "vb-copper" }, ...COPPER.map((c) => el("option", { value: String(c.um), text: c.label })));
    copperSel.addEventListener("change", () => { st.copper = Number(copperSel.value) || 35; save(); update(); });
    refs.copper = copperSel;
    const gapInp = el("input", { id: "vb-gap", type: "text", inputmode: "decimal", autocomplete: "off", placeholder: "např. 0,2", "aria-describedby": "vb-gap-out" });
    gapInp.addEventListener("input", () => {
      const v = parseNum(gapInp.value);
      const empty = gapInp.value.trim() === "";
      const ok = empty || v > 0;
      showErr(gapInp, "gap", !ok);
      if (!ok) { update(); return; }
      st.gap = empty ? null : v; save(); update();
    });
    refs.gap = gapInp;
    refs.draw = el("div", { class: "vb-drawing" });
    refs.gapOut = el("p", { class: "vb-gapout", id: "vb-gap-out" });
    const details = el("details", { class: "card vb-card vb-more" },
      el("summary", { class: "vb-sum", text: "Podrobnosti" }),
      refs.draw,
      el("div", { class: "vb-moregrid" },
        el("label", { class: "f", for: "vb-copper" }, "Tloušťka mědi", copperSel),
        el("label", { class: "f", for: "vb-gap" }, "Nejmenší mezera mezi spoji [mm] (nepovinné)", gapInp)),
      refs.gapOut);

    root.replaceChildren(el("div", { class: "vb-page" },
      el("p", { class: "vb-intro" }, el("b", { text: "Jak hluboko má jít V-bit, aby izolace měla správnou šířku?" }),
        " Čím hlouběji špičatá fréza zajede, tím širší drážku vyřízne."),
      toolCard, inCard, resCard, fixCard, details));
    syncInputs();
  }

  function renderTool() {
    if (!mounted) return;
    const sel = refs.sel;
    const opts = vbits.map((t) => el("option", { value: String(t.id), text: toolLabel(t) + (String(t.id) === defaultIso ? " (izolace)" : "") }));
    opts.push(el("option", { value: OTHER, text: "Jiná fréza – zadám ručně" }));
    if (!libLoaded) opts.unshift(el("option", { value: "", text: "Načítám knihovnu…" }));
    sel.replaceChildren(...opts);
    sel.value = st.tool === OTHER || !libLoaded ? (libLoaded ? OTHER : "") : (findTool(st.tool) ? st.tool : OTHER);
    const t = currentTool();
    const notes = [];
    if (libError) notes.push("Knihovnu nástrojů se nepodařilo načíst – zadej úhel a hrot ručně.");
    else if (libLoaded && !vbits.length) notes.push("V knihovně není žádný V-bit – zadej úhel a hrot ručně.");
    if (t) {
      if (typeof t.angle_deg !== "number") notes.push("Úhel v knihovně chybí – opiš ho z balení frézy.");
      notes.push("Hrot (šířka špičky) knihovna nezná – opiš ho z balení frézy (např. 30° 0,1 mm).");
    } else if (st.tool === OTHER && libLoaded) notes.push("Úhel a hrot najdeš na balení frézy (např. „30° 0,1 mm“).");
    refs.toolNote.textContent = notes.join(" ");
  }

  // ---------------------------------------------------------------- render
  function update() {
    if (!mounted) return;
    for (const b of refs.modes.children) { const on = b.dataset.v === st.mode; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); }
    refs.depthBox.classList.toggle("hidden", st.mode !== "depth");
    refs.widthBox.classList.toggle("hidden", st.mode !== "width");

    const angle = st.angle, tip = st.tip, cuMm = st.copper / 1000;
    const t = currentTool();
    const toolTxt = `fréza ${fmt(angle, 0, 1)}° s hrotem ${fmt(tip, 1, 3)} mm`;
    // V8b-07: an invalid field of the current input -> no result, no "Upravit … s těmito hodnotami"
    const FIELD_NAME = { angle: "úhel", tip: "hrot", depth: "hloubku", width: "šířku" };
    const badNow = ["angle", "tip", st.mode === "width" ? "width" : "depth"].filter((k) => badKeys.has(k));
    if (badNow.length) {
      const what = badNow.map((k) => FIELD_NAME[k]).join(" a ");
      setResult("Výsledek", "–", `Oprav ${what} – výsledek se spočítá z platné hodnoty.`, null);
      refs.fix.replaceChildren(el("p", { class: "hint", text: `Nejdřív oprav ${what}.` }));
      refs.fixBtn.classList.add("hidden");
      refs.draw.replaceChildren(); refs.gapOut.textContent = "";
      return;
    }
    if (!(angle > 0 && angle < 180) || !(tip >= 0)) {
      setResult("Výsledek", "–", "Zadej úhel frézy (1–179°) a hrot.", null);
      refs.fix.replaceChildren(el("p", { class: "hint", text: "Nejdřív vyplň frézu." }));
      refs.fixBtn.classList.add("hidden");
      refs.draw.replaceChildren(); refs.gapOut.textContent = "";
      return;
    }

    let depth, width;
    if (st.mode === "width") {
      width = st.width;
      if (!(width > tip)) {
        setResult("Potřebná hloubka", "–",
          `Šířka ${fmt(width)} mm není větší než hrot ${fmt(tip, 1, 3)} mm – takhle úzkou drážku tahle fréza neudělá. Zvol užší hrot nebo větší šířku.`, null);
        refs.fix.replaceChildren(el("p", { class: "hint", text: "Nejdřív zadej šířku větší než hrot frézy." }));
        refs.fixBtn.classList.add("hidden");
        refs.draw.replaceChildren(); refs.gapOut.textContent = "";
        return;
      }
      depth = round3(depthFor(angle, tip, width));
      width = widthAt(angle, tip, depth);
      setResult("Potřebná hloubka", `${fmt(depth)} mm`,
        `Aby ${toolTxt} vyřízla drážku širokou ${fmt(st.width)} mm, musí jít do hloubky ${fmt(depth)} mm.`, depth >= cuMm);
    } else {
      depth = st.depth;
      width = widthAt(angle, tip, depth);
      setResult("Šířka izolace", `${fmt(width)} mm`,
        `Při hloubce ${fmt(depth)} mm vyřízne ${toolTxt} drážku širokou ${fmt(width)} mm.`, depth >= cuMm);
    }
    renderFix(t, depth, width, depth >= cuMm);
    refs.draw.replaceChildren(drawSection(angle, tip, depth, cuMm, width));
    renderGap(angle, tip, depth, width, cuMm);
  }

  function setResult(k, v, sentence, through) {
    refs.resK.textContent = k;
    refs.resV.textContent = v;
    refs.say.textContent = sentence;
    refs.cu.className = "vb-culine" + (through === true ? " vb-yes" : through === false ? " vb-no" : "");
    refs.cu.textContent = through === true ? `✓ Projde mědí (${st.copper} µm)`
      : through === false ? `✗ Příliš mělko – neprořízne měď (${st.copper} µm). Jdi aspoň na ${fmt(st.copper / 1000)} mm.` : "";
  }

  function fixRow(label, value, current, ok) {
    return el("li", { class: ok ? "vb-fix-ok" : "" },
      el("span", { class: "vb-fix-k", text: label }),
      el("b", { class: "vb-fix-v", text: value }),
      el("span", { class: "vb-fix-now", text: ok ? "✓ už nastaveno" : current }));
  }

  // Where the numbers live: tool library (Nástroje) -> "Hloubka [mm, záporná]" = zwork,
  // "Průměr [mm]" = mill-diameters (pcb2gcode spaces the isolation paths by it), "Úhel V-bitu [°]".
  // LH-08: "Upravit T1 s těmito hodnotami" opens the tool form pre-filled; saving stays with the user
  let fixTarget = null; // {id: tool id or null (add), values}
  function openFix() {
    if (ctx && typeof ctx.editLibraryTool === "function" && fixTarget) {
      ctx.editLibraryTool(fixTarget.id, fixTarget.values, "Kalkulačky V-bitu");
    } else if (ctx && ctx.navigate) ctx.navigate("library");
  }
  function renderFix(t, depth, width, through) {
    const wantDepth = -round3(depth), wantDia = round3(width);
    const items = [];
    refs.fixBtn.classList.remove("hidden");
    const values = { depth_mm: wantDepth, diameter_mm: wantDia, angle_deg: st.angle };
    if (t) {
      fixTarget = { id: String(t.id), values };
      refs.fixBtn.textContent = `Upravit ${Number.isInteger(t.number) ? "T" + t.number : (t.name || t.id)} s těmito hodnotami`;
    } else {
      const a = String(Math.round(st.angle * 10) / 10);
      fixTarget = { id: null, values: Object.assign({ type: "vbit", suggest_id: `vbit-${a}-${wantDia}`, suggest_name: `V-bit ${fmt(st.angle, 0, 1)}° ${fmt(wantDia, 0, 3)} mm` }, values) };
      refs.fixBtn.textContent = "Přidat V-bit s těmito hodnotami";
    }
    if (!through) refs.fixBtn.classList.add("hidden");
    if (t) {
      const curDepth = typeof t.depth_mm === "number" ? t.depth_mm : null;
      const curDia = typeof t.diameter_mm === "number" ? t.diameter_mm : null;
      const okDepth = curDepth !== null && Math.abs(curDepth - wantDepth) < 0.0005;
      const okDia = curDia !== null && Math.abs(curDia - wantDia) < 0.0015;
      const okAngle = typeof t.angle_deg === "number" && Math.abs(t.angle_deg - st.angle) < 0.05;
      const list = el("ul", { class: "vb-fixlist" },
        fixRow("Hloubka [mm, záporná]", fmt(wantDepth), curDepth === null ? "teď prázdné" : `teď ${fmt(curDepth)}`, okDepth),
        fixRow("Průměr [mm]", fmt(wantDia), curDia === null ? "teď prázdné" : `teď ${fmt(curDia)}`, okDia),
        okAngle ? null : fixRow("Úhel V-bitu [°]", fmt(st.angle, 0, 1), typeof t.angle_deg === "number" ? `teď ${fmt(t.angle_deg, 0, 1)}` : "teď prázdné", false));
      if (okDepth && okDia && okAngle) {
        items.push(el("p", { class: "vb-fix-done", text: `✓ Fréza ${toolLabel(t)} už má v knihovně přesně tyto hodnoty – není co měnit.` }));
        refs.fixBtn.classList.add("hidden");
      } else {
        items.push(el("p", {}, "U frézy ", el("b", { text: toolLabel(t) }), " v Nástrojích nastav (tlačítko níže otevře úpravu s vyplněnými hodnotami, uložíš sám):"), list);
      }
      items.push(el("p", { class: "hint", text: "Průměr = šířka drážky – podle něj pcb2gcode rozmístí dráhy izolace. Hloubka se zadává záporně (pod povrch)." }));
      if (defaultIso && String(t.id) !== defaultIso) {
        const d = findTool(defaultIso);
        items.push(el("p", { class: "hint", text: `Pozor: na izolaci se teď ve výchozím stavu bere ${d ? toolLabel(d) : defaultIso}. Tuhle frézu vyber v jobu (Izolace) nebo v Nástrojích ve „Výchozí nástroje rolí“.` }));
      }
    } else {
      items.push(el("p", {}, "Tuhle frézu v knihovně nemáš. Tlačítkem níže ji přidáš do Nástrojů s těmito hodnotami (ID, název, otáčky a posuv doplníš):"),
        el("ul", { class: "vb-fixlist" },
          fixRow("Typ", "V-bit", "", false),
          fixRow("Průměr [mm]", fmt(wantDia), "", false),
          fixRow("Hloubka [mm, záporná]", fmt(wantDepth), "", false),
          fixRow("Úhel V-bitu [°]", fmt(st.angle, 0, 1), "", false)),
        el("p", { class: "hint", text: "Průměr = šířka drážky – podle něj pcb2gcode rozmístí dráhy izolace." }));
    }
    if (!through) items.unshift(el("p", { class: "vb-no", text: "✗ S touhle hloubkou izolace nevznikne (měď zůstane) – nejdřív zvětši hloubku v kroku 2." }));
    refs.fix.replaceChildren(...items);
  }

  function renderGap(angle, tip, depth, width, cuMm) {
    const out = refs.gapOut;
    out.className = "vb-gapout";
    if (badKeys.has("gap")) { out.textContent = ""; return; } // V8b-07: the message is under the field
    if (!st.gap) { out.textContent = "Vyplň nejmenší mezeru z návrhu (DRC clearance) a uvidíš, jestli se tam drážka vejde."; return; }
    const gap = st.gap;
    if (width <= gap + 1e-9) {
      out.classList.add("vb-yes");
      out.textContent = `✓ Drážka ${fmt(width)} mm se vejde do mezery ${fmt(gap)} mm.`;
      return;
    }
    out.classList.add("vb-no");
    const maxD = depthFor(angle, tip, gap);
    out.textContent = tip >= gap
      ? `✗ Drážka ${fmt(width)} mm je širší než mezera ${fmt(gap)} mm a ani samotný hrot se tam nevejde – potřebuješ užší frézu nebo větší mezeru v návrhu.`
      : maxD >= cuMm
        ? `✗ Drážka ${fmt(width)} mm je širší než mezera ${fmt(gap)} mm – tam spoje zůstanou spojené. Zmenši hloubku na nejvýš ${fmt(maxD)} mm.`
        : `✗ Drážka ${fmt(width)} mm je širší než mezera ${fmt(gap)} mm a mělčí řez už neprořízne měď – zvol ostřejší frézu nebo větší mezeru.`;
  }

  function drawSection(angle, tip, depth, cuMm, wTop) {
    const W = 320, H = 150, padX = 24, top = 34;
    const span = Math.max(wTop * 1.8, 0.4);
    const k = (W - 2 * padX) / span;                                  // px per mm, horizontal
    const vk = Math.min(k, 90 / Math.max(depth, cuMm * 1.5, 0.05));  // vertical (may be compressed)
    const cx = W / 2, cu = Math.max(cuMm * vk, 3), d = depth * vk;
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "vb-x", role: "img",
      "aria-label": `Průřez drážkou: šířka ${fmt(wTop)} mm, hloubka ${fmt(depth)} mm, měď ${st.copper} µm` });
    s.append(svg("rect", { x: 0, y: top, width: W, height: H - top, class: "vb-x-fr4" }));
    s.append(svg("rect", { x: 0, y: top, width: W, height: cu, class: "vb-x-cu" }));
    const ht = (wTop / 2) * k, hb = (tip / 2) * k;
    s.append(svg("polygon", { points: `${cx - ht},${top - 0.5} ${cx + ht},${top - 0.5} ${cx + hb},${top + d} ${cx - hb},${top + d}`, class: "vb-x-cut" }));
    s.append(svg("line", { x1: cx - ht, y1: top - 12, x2: cx + ht, y2: top - 12, class: "vb-x-dim" }));
    for (const x of [cx - ht, cx + ht]) s.append(svg("line", { x1: x, y1: top - 17, x2: x, y2: top - 6, class: "vb-x-dim" }));
    s.append(svg("text", { x: cx, y: top - 20, class: "vb-x-txt", "text-anchor": "middle" }, `šířka ${fmt(wTop)} mm`));
    s.append(svg("text", { x: cx + Math.max(ht, 14) + 6, y: top + Math.max(d, cu) + 14, class: "vb-x-txt vb-x-mut" }, `hloubka ${fmt(depth)} mm`));
    s.append(svg("text", { x: 6, y: top + cu + 12, class: "vb-x-txt vb-x-mut" }, `měď ${st.copper} µm`));
    s.append(svg("text", { x: 6, y: H - 8, class: "vb-x-txt vb-x-mut" }, "FR-4"));
    if (vk < k * 0.98) s.append(svg("text", { x: W - 6, y: H - 8, class: "vb-x-txt vb-x-mut", "text-anchor": "end" }, "svisle zkresleno"));
    return s;
  }

  // ---------------------------------------------------------------- page contract
  window.CW_PAGES = window.CW_PAGES || {};
  window.CW_PAGES["kalkulacka"] = {
    title: "Kalkulačka V-bitu",
    shortTitle: "Kalkulačka",
    mount(rootEl, c) {
      root = rootEl; ctx = c || {};
      ensureCss();
      mounted = true;
      build();
      renderTool();
      update();
      loadLibrary();
    },
    show() { if (mounted) loadLibrary(); },   // library may have changed on Nástroje
    hide() { /* nothing running */ },
  };
})();
