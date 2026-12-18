"use strict";
// Carvera Hub – "Rozmístění na desce": several boards on one piece of stock (cuprextit).
// Coordinates are millimetres with the origin in the stock's lower-left corner, Y up (machine
// convention). placement {x, y, rot}: x/y = lower-left corner of the board's bounding box after the
// rotation (rot = 0/90/180/270°, counter-clockwise). The screen flips Y.
// Changes are saved (debounced) with POST /api/jobs/{id}/layout; the server answers with the job and
// layout_messages. The client-side overlap/outside check is only a live hint – the server decides.
//
// cwLayoutEditor({
//   jobId, previewUrl(board) -> string, post(path, body) -> Promise, onJob(job),
//   onAddBoard(files) -> Promise, onRemoveBoard(board) -> Promise,
// }) -> { el, update(job), flush() -> Promise<bool>, isDirty(), lastError(), retry() }
// ER-05: whenever the save state changes the root element fires a bubbling "cw-layout-state" event
// (detail {dirty, error}) and opts.onState(detail) is called, so the step header can say "! neuloženo".

const LE_PRESETS = [[100, 70], [100, 100], [100, 160], [150, 100], [160, 100], [200, 150]];
const LE_STOCK_MIN = 1, LE_STOCK_MAX = 1000; // = server limit for stock w / h [mm]
// default stock size = pcbcam.stock.DEFAULT_STOCK_SIZE: 100 × 160 Eurocard laid landscape (X 160, Y 100)
const LE_DEFAULT_STOCK = Object.freeze({ w: 160, h: 100 });
function lePresetLabel(w, h) {
  return `${w} × ${h}\u00a0mm` + (w === LE_DEFAULT_STOCK.w && h === LE_DEFAULT_STOCK.h ? " (výchozí)" : "");
}
const LE_AREA = { w: 302, h: 212 };          // Carvera Air work area [mm]
const LE_SNAP = 0.5;
const LE_SAVE_MS = 600;
// JA-09: the one work-origin sentence of step 3 (lead) and step 6 (above the send buttons) – jobs-board.js
// uses it too, so the two places never contradict. With a stock size the boards are placed on the stock
// and X0 Y0 of the G-code is its lower-left corner (the "0,0" mark of the canvas), else the board's.
// reused = the job continues on a stock piece used by earlier jobs (it must not move between the jobs).
function cwOriginText(hasStock, reused) {
  if (reused) return "Cuprextit neodlepuj ani neposouvej; work origin nastav na levý dolní roh cuprextitu (stejně jako minule).";
  return hasStock ? "Work origin = levý dolní roh cuprextitu (značka 0,0 v náhledu) – nastav ho v Controlleru."
    : "Work origin = levý dolní roh desky – nastav ho v Controlleru.";
}
// reused stock: the areas earlier jobs cut away (job.stock_info.areas of other jobs) – drawn hatched, kept free
function cwUsedAreas(job) {
  const info = job && job.stock_mode === "used" && job.stock_info;
  if (!info || !Array.isArray(info.areas)) return [];
  return info.areas.filter((a) => a && !a.own && [a.x0, a.y0, a.x1, a.y1].every((v) => Number.isFinite(+v)))
    .map((a) => ({ x0: +a.x0, y0: +a.y0, x1: +a.x1, y1: +a.y1, kind: a.kind, label: a.label || "", job: a.job_name || "", status: a.status }));
}

function cwLayoutEditor(opts) {
  const mk = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
  // KA-01: numbers via app.js window.cwNum (looked up at call time – app.js loads after this file):
  // fmt = text ("−2,5", unit with a non-breaking space), inVal = value of an <input> ("-2,5"),
  // parseNum accepts "2,5" / "2.5" / "−2,5" / "1 000"; anything else -> NaN
  const r2 = (v) => Math.round(v * 100) / 100;
  const num = () => window.cwNum;
  const fmt = (v, unit) => (num() ? num().format(r2(v), { max: 2, unit }) : r2(v).toLocaleString("cs-CZ", { maximumFractionDigits: 2 }) + (unit ? "\u00a0" + unit : ""));
  const inVal = (v) => (num() ? num().input(r2(v), 2) : String(r2(v)).replace(".", ","));
  const parseNum = (v) => {
    if (num()) return num().parse(v);
    const t = String(v ?? "").trim();
    const n = Number(t.replace(",", "."));
    return t && Number.isFinite(n) ? n : NaN;
  };
  // numeric fields: type=text + decimal keyboard (type=number refuses the decimal comma in some browsers)
  const numInput = () => { const e = mk("input"); e.type = "text"; e.inputMode = "decimal"; e.autocomplete = "off"; e.spellcheck = false; return e; };
  const snap = (v, step) => Math.round(v / step) * step;

  const S = {
    job: null, boards: [], stock: null, spacing: 2, place: {}, selected: null, areas: [], fixed: false,
    snapBoards: false, custom: false, rev: 0, savedRev: 0, saveTimer: null, saving: false, dragging: null, k: 1, msgs: [], busy: false,
    error: "",      // last failed save (server / network message), "" after a successful save
    inputError: "", // stock size typed but invalid -> not applied, not saved
  };
  let lastState = "";
  function notifyState() {
    const detail = { dirty: S.rev !== S.savedRev || !!S.inputError, error: S.inputError || S.error };
    const key = JSON.stringify(detail);
    if (key === lastState) return;
    lastState = key;
    try { root.dispatchEvent(new CustomEvent("cw-layout-state", { bubbles: true, detail })); } catch (e) { /* old browser */ }
    if (typeof opts.onState === "function") { try { opts.onState(detail); } catch (e) { /* host bug must not break the editor */ } }
  }

  // ---------------------------------------------------------------- DOM
  const root = mk("div", "le");
  const tools = mk("div", "le-tools");
  const presetLab = mk("label", "f le-preset");
  presetLab.append("Rozměr cuprextitu");
  const preset = mk("select");
  preset.append(new Option("– vyber –", ""));
  for (const [w, h] of LE_PRESETS) preset.append(new Option(lePresetLabel(w, h), `${w}x${h}`));
  preset.append(new Option("Vlastní…", "custom"));
  presetLab.append(preset);
  const wLab = mk("label", "f le-num"); wLab.append("Šířka [mm]");
  const wIn = numInput(); wLab.append(wIn);
  const hLab = mk("label", "f le-num"); hLab.append("Výška [mm]");
  const hIn = numInput(); hLab.append(hIn);
  wIn.title = hIn.title = "1 až 1000 mm (pracovní plocha Carvery je 302 × 212 mm); desetinná čárka i tečka";
  const spLab = mk("label", "f le-num"); spLab.append("Mezera [mm]");
  const spIn = numInput(); spLab.append(spIn);
  spIn.title = "0 až 50 mm";
  // reused stock: the size is the stock's, not editable here (step 3 chooser "Změnit" picks another one)
  const fixedLab = mk("div", "f le-fixed hidden");
  tools.append(presetLab, wLab, hLab, fixedLab, spLab);
  // V6-03: what is wrong with a typed number (the text stays in the field until fixed; leaving the field
  // with a wrong value puts the last good value back and says so here)
  const spErr = mk("div", "hint bad le-inerr hidden"); spErr.setAttribute("aria-live", "polite");

  const actions = mk("div", "btnrow le-actions");
  const bAuto = mk("button", "btn sm", "Rozmístit automaticky"); bAuto.type = "button";
  const addLab = mk("label", "btn sm le-add");
  addLab.append("+ Přidat desku");
  const addIn = mk("input"); addIn.type = "file"; addIn.multiple = true; addIn.className = "vh";
  addIn.accept = ".gbr,.ger,.gtl,.gbl,.gko,.gm1,.gml,.gm,.drl,.xln,.exc,.txt,.zip";
  addLab.append(addIn);
  const addDirLab = mk("label", "btn sm ghost le-add");
  addDirLab.append("+ Složka");
  const addDirIn = mk("input"); addDirIn.type = "file"; addDirIn.multiple = true; addDirIn.className = "vh";
  addDirIn.setAttribute("webkitdirectory", ""); addDirIn.setAttribute("directory", "");
  addDirLab.append(addDirIn);
  const bSnap = mk("button", "btn sm ghost le-snap", "Přichytávat k deskám"); bSnap.type = "button";
  bSnap.title = "Při tažení zarovná hrany desky k okrajům ostatních desek a cuprextitu (stejně jako tažení se Shiftem).";
  bSnap.setAttribute("aria-pressed", "false");
  bSnap.onclick = () => {
    S.snapBoards = !S.snapBoards;
    bSnap.setAttribute("aria-pressed", String(S.snapBoards));
    bSnap.classList.toggle("primary", S.snapBoards);
    bSnap.classList.toggle("ghost", !S.snapBoards);
  };
  const saveState = mk("span", "hint le-save");
  // V7-03: the "Mezera" message sits in this row next to the save state (it used to push the canvas and the
  // X/Y rows down)
  actions.append(bAuto, bSnap, addLab, addDirLab, mk("span", "spacer"), spErr, saveState);

  // JA-08: layout errors (boards outside the stock, overlapping boards) summed up ABOVE the canvas, in words,
  // with the fix right in the message; the per-board "⚠" lines in the list stay as they are
  const sumBox = mk("div", "warn lvl-error le-sum hidden");
  sumBox.dataset.level = "error";
  sumBox.setAttribute("role", "status");
  const sumList = mk("div", "le-sum-l");
  const bSumAuto = mk("button", "btn sm w-act", "Rozmístit automaticky"); bSumAuto.type = "button";
  bSumAuto.title = "Rozmístí desky tak, aby se vešly na cuprextit (může je otočit)";
  sumBox.append(sumList, bSumAuto);
  const wrap = mk("div", "le-wrap");
  const stageBox = mk("div", "le-stagebox");
  const stage = mk("div", "le-stage");
  const empty = mk("div", "le-empty hint", "Vyber rozměr cuprextitu – pak uvidíš, kam se desky vejdou.");
  // alignment guides shown while a dragged board is snapped to an edge
  const guideStyle = "position:absolute;pointer-events:none;z-index:5;background:#4fc3f7;box-shadow:0 0 3px #4fc3f7;display:none;";
  const guideV = mk("div", "le-guide le-guide-v"); guideV.style.cssText = guideStyle + "width:1px;";
  const guideH = mk("div", "le-guide le-guide-h"); guideH.style.cssText = guideStyle + "height:1px;";
  stage.append(guideV, guideH);
  const usedLayer = mk("div", "le-usedlayer");
  usedLayer.setAttribute("aria-hidden", "true");
  stage.append(usedLayer);
  stageBox.append(stage, empty);
  const side = mk("div", "le-side");
  const list = mk("ul", "le-list");
  side.append(list);
  wrap.append(stageBox, side);
  const msgBox = mk("ul", "warnings le-msgs");
  const help = mk("p", "hint le-help",
    "Desku přesuneš tažením (přichytává se po 0,5 mm); tažení se Shiftem (nebo s tlačítkem „Přichytávat k deskám“) "
    + "zarovná její hrany k okrajům ostatních desek a cuprextitu, případně na mezeru od nich. "
    + "Šipky posunou o 1 mm, Shift+šipky o 0,1 mm, R otočí o 90°."); // work origin: the step 3 lead (JA-09)
  root.append(tools, actions, sumBox, wrap, msgBox, help);

  // V7-03: a "vráceno na …" note (invalid = false) goes away by itself and with the next typing
  function setFieldErr(inp, box, text, invalid = !!text) {
    if (invalid) inp.setAttribute("aria-invalid", "true"); else inp.removeAttribute("aria-invalid");
    box.textContent = text || "";
    box.classList.toggle("hidden", !text);
    clearTimeout(box._t);
    if (text && !invalid) box._t = setTimeout(() => { if (inp.getAttribute("aria-invalid") !== "true") setFieldErr(inp, box, ""); }, 8000);
    if (!box._wired) {
      box._wired = true;
      inp.addEventListener("input", () => { if (inp.getAttribute("aria-invalid") !== "true" && box.textContent) setFieldErr(inp, box, ""); });
    }
  }

  // ---------------------------------------------------------------- geometry
  function boardSize(b) {
    const s = b && b.size;
    return s && s.w > 0 && s.h > 0 ? { w: +s.w, h: +s.h, known: true } : { w: 20, h: 20, known: false };
  }
  function rotSize(b, rot) {
    const s = boardSize(b);
    return (rot % 180) ? { w: s.h, h: s.w, known: s.known } : s;
  }
  function rectOf(b) {
    const p = S.place[b.id] || { x: 0, y: 0, rot: 0 };
    const s = rotSize(b, p.rot || 0);
    return { x: p.x, y: p.y, w: s.w, h: s.h };
  }
  // a board rectangle overlaps a used area of the stock (touching is fine – the area has its own margin)
  function hitArea(r, a) {
    const e = 1e-3;
    return Math.min(r.x + r.w, a.x1) - Math.max(r.x, a.x0) > e && Math.min(r.y + r.h, a.y1) - Math.max(r.y, a.y0) > e;
  }
  // live hint: outside the stock / overlap incl. spacing
  function problems() {
    const out = {};
    const eps = 1e-6;
    const rs = S.boards.map((b) => [b, rectOf(b)]);
    for (const [b, r] of rs) {
      const p = [];
      if (S.stock && (r.x < -eps || r.y < -eps || r.x + r.w > S.stock.w + eps || r.y + r.h > S.stock.h + eps)) p.push("mimo cuprextit");
      if (S.areas.some((a) => hitArea(r, a))) p.push("na vyfrézované ploše");
      out[b.id] = p;
    }
    const sp = Math.max(0, S.spacing || 0);
    for (let i = 0; i < rs.length; i++) {
      for (let j = i + 1; j < rs.length; j++) {
        const [a, ra] = rs[i], [b, rb] = rs[j];
        const sep = ra.x + ra.w + sp <= rb.x + eps || rb.x + rb.w + sp <= ra.x + eps
          || ra.y + ra.h + sp <= rb.y + eps || rb.y + rb.h + sp <= ra.y + eps;
        if (!sep) {
          const touch = ra.x + ra.w <= rb.x + eps || rb.x + rb.w <= ra.x + eps || ra.y + ra.h <= rb.y + eps || rb.y + rb.h <= ra.y + eps;
          const t = touch ? `blíž než ${fmt(sp)} mm k „${b.name}“` : `překrývá „${b.name}“`;
          const t2 = touch ? `blíž než ${fmt(sp)} mm k „${a.name}“` : `překrývá „${a.name}“`;
          out[a.id].push(t); out[b.id].push(t2);
        }
      }
    }
    return out;
  }

  // JA-08: concrete layout errors of the current (local) placement, as sentences:
  // "Deska blink přečnívá cuprextit vpravo o 8 mm.", "Desky A a B se překrývají o 3 × 5 mm."
  // Only boards with a known size (= what the server checks); without a stock: left of / below 0,0.
  function issues() {
    const out = [];
    const eps = 0.005;
    const rs = S.boards.filter((b) => boardSize(b).known).map((b) => [b, rectOf(b)]);
    for (const [b, r] of rs) {
      const W = S.stock ? S.stock.w : Infinity, H = S.stock ? S.stock.h : Infinity;
      const side = [[-r.x, "vlevo"], [r.x + r.w - W, "vpravo"], [r.y + r.h - H, "nahoře"], [-r.y, "dole"]]
        .filter(([d]) => d > eps).map(([d, w]) => `${w} o ${fmt(d, "mm")}`);
      if (!side.length) continue;
      const away = S.stock && (r.x >= W || r.y >= H || r.x + r.w <= 0 || r.y + r.h <= 0);
      out.push({ code: "outside", text: S.stock
        ? (away ? `Deska ${b.name} leží celá mimo cuprextit (${side.join(", ")}).` : `Deska ${b.name} přečnívá cuprextit ${side.join(" a ")}.`)
        : `Deska ${b.name} leží mimo počátek 0,0 (${side.join(" a ")}).` });
    }
    for (let i = 0; i < rs.length; i++) {
      for (let j = i + 1; j < rs.length; j++) {
        const [a, ra] = rs[i], [b, rb] = rs[j];
        const ox = Math.min(ra.x + ra.w, rb.x + rb.w) - Math.max(ra.x, rb.x);
        const oy = Math.min(ra.y + ra.h, rb.y + rb.h) - Math.max(ra.y, rb.y);
        if (ox > eps && oy > eps) out.push({ code: "overlap", text: `Desky ${a.name} a ${b.name} se překrývají o ${fmt(ox)} × ${fmt(oy, "mm")}.` });
      }
    }
    for (const [b, r] of rs) {
      const hit = S.areas.filter((a) => hitArea(r, a));
      if (!hit.length) continue;
      const jobs = [...new Set(hit.map((a) => a.job).filter(Boolean))];
      out.push({ code: "used", text: `Deska ${b.name} zasahuje do vyfrézované části cuprextitu${jobs.length ? ` (job ${jobs.map((x) => `„${x}“`).join(", ")})` : ""} – posuň ji do volného místa.` });
    }
    return out;
  }
  // server codes that issues() says in words (the server message stays the source of truth for the rest)
  const LE_SUM_CODES = new Set(["board_outside_stock", "board_negative", "boards_overlap", "board_on_used_area"]);
  const LE_SUM_MAX = 4;
  let sumSig = "";
  function renderSum() {
    const list = issues().map((x) => x.text);
    // other errors of the server check (outside the work area, invalid size …) go up here too
    for (const m of S.msgs) if (m && m.level === "error" && !LE_SUM_CODES.has(m.code) && m.message && !list.includes(m.message)) list.push(String(m.message));
    const sig = JSON.stringify([list, !!S.stock, S.busy]);
    if (sig === sumSig) return;
    sumSig = sig;
    sumBox.classList.toggle("hidden", !list.length);
    const shown = list.length > LE_SUM_MAX + 1 ? list.slice(0, LE_SUM_MAX) : list;
    const more = list.length - shown.length;
    sumList.replaceChildren(...shown.map((t) => mk("div", "", t)),
      ...(more ? [mk("div", "hint", `… a ${more} ${more < 5 ? "další" : "dalších"} – viz desky v seznamu.`)] : []));
    bSumAuto.classList.toggle("hidden", !S.stock);
    bSumAuto.disabled = S.busy;
  }

  // ---------------------------------------------------------------- render
  const boardEls = new Map(); // id -> {box, img, label, row, xIn, yIn, rotLab, probs}
  // boards lying outside the stock stay visible: the view grows by their overhang (capped)
  function overhang() {
    const o = { l: 0, r: 0, t: 0, b: 0 };
    if (!S.stock) return o;
    for (const b of S.boards) {
      if (!S.place[b.id]) continue;
      const r = rectOf(b);
      o.l = Math.max(o.l, -r.x); o.b = Math.max(o.b, -r.y);
      o.r = Math.max(o.r, r.x + r.w - S.stock.w); o.t = Math.max(o.t, r.y + r.h - S.stock.h);
    }
    const cx = S.stock.w * 1.5, cy = S.stock.h * 1.5;
    return { l: Math.min(o.l, cx), r: Math.min(o.r, cx), t: Math.min(o.t, cy), b: Math.min(o.b, cy) };
  }
  function scale(o) {
    if (!S.stock) return 1;
    const cs = getComputedStyle(stageBox);
    const avail = Math.max(200, stageBox.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0) - 2);
    const maxH = Math.max(220, Math.min(520, window.innerHeight * 0.6));
    return Math.max(0.5, Math.min(avail / (S.stock.w + o.l + o.r), maxH / (S.stock.h + o.t + o.b)));
  }
  function renderStage() {
    const has = !!S.stock;
    empty.classList.toggle("hidden", has);
    stage.classList.toggle("hidden", !has);
    if (!has) { renderSum(); return; }
    if (!S.dragging || !S.over) { // keep the scale while dragging (no jumps under the pointer)
      S.over = overhang();
      S.k = scale(S.over);
    }
    const k = S.k, o = S.over;
    stage.style.margin = `${o.t * k}px ${o.r * k}px ${o.b * k}px ${o.l * k}px`;
    stage.style.width = S.stock.w * k + "px";
    stage.style.height = S.stock.h * k + "px";
    // 10 mm grid
    stage.style.backgroundSize = `${10 * k}px ${10 * k}px`;
    stage.style.backgroundPosition = `0 ${S.stock.h * k}px`;
    renderAreas(k);
    const probs = problems();
    for (const b of S.boards) {
      const e = boardEls.get(b.id);
      if (!e) continue;
      const p = S.place[b.id] || { x: 0, y: 0, rot: 0 };
      const r = rectOf(b), s = boardSize(b);
      e.box.style.left = r.x * k + "px";
      e.box.style.top = (S.stock.h - r.y - r.h) * k + "px";
      e.box.style.width = r.w * k + "px";
      e.box.style.height = r.h * k + "px";
      // the preview SVG is sized in mm and has a small margin around the board: use its real size
      const iw = e.mmW || s.w, ih = e.mmH || s.h;
      e.img.style.width = iw * k + "px";
      e.img.style.height = ih * k + "px";
      e.img.style.left = (r.w - iw) * k / 2 + "px";
      e.img.style.top = (r.h - ih) * k / 2 + "px";
      e.img.style.transform = `rotate(${-(p.rot || 0)}deg)`;
      const bad = (probs[b.id] || []).length > 0;
      e.box.classList.toggle("bad", bad);
      e.box.classList.toggle("sel", S.selected === b.id);
      e.box.classList.toggle("unknown", !s.known);
      e.row.classList.toggle("sel", S.selected === b.id);
      e.row.classList.toggle("bad", bad);
      e.probs.textContent = bad ? "⚠ " + probs[b.id].join(", ") : "";
      if (document.activeElement !== e.xIn) e.xIn.value = inVal(p.x);
      if (document.activeElement !== e.yIn) e.yIn.value = inVal(p.y);
      e.rotLab.textContent = `${p.rot || 0}°`;
      e.size.textContent = s.known ? `${fmt(r.w)} × ${fmt(r.h, "mm")}` : "rozměr neznámý (chybí obrys?)";
      e.box.title = `${b.name}: X ${fmt(p.x, "mm")}, Y ${fmt(p.y, "mm")}, ${p.rot || 0}°` + (bad ? ` – ${probs[b.id].join(", ")}` : "");
    }
    renderSum();
  }
  let areaSig = "";
  function renderAreas(k) {
    const sig = JSON.stringify([S.areas, S.stock, k]);
    if (sig === areaSig) return;
    areaSig = sig;
    usedLayer.replaceChildren(...S.areas.map((a) => {
      const d = mk("div", "le-used" + (a.status === "maybe" ? " maybe" : "") + (a.kind === "pins" ? " pin" : ""));
      d.style.left = a.x0 * k + "px";
      d.style.top = (S.stock.h - a.y1) * k + "px";
      d.style.width = (a.x1 - a.x0) * k + "px";
      d.style.height = (a.y1 - a.y0) * k + "px";
      d.title = (a.status === "maybe" ? "Možná vyfrézováno: " : "Vyfrézováno: ") + (a.kind === "pins" ? "zarovnávací kolík" : `deska ${a.label}`) + (a.job ? ` (job „${a.job}“)` : "");
      return d;
    }));
  }
  function buildBoards() {
    // drop elements of removed boards
    for (const [id, e] of boardEls) if (!S.boards.some((b) => b.id === id)) { e.box.remove(); e.row.remove(); boardEls.delete(id); }
    S.boards.forEach((b, i) => {
      let e = boardEls.get(b.id);
      const sig = JSON.stringify([b.name, b.size, b.files]);
      if (!e) {
        e = {};
        e.box = mk("div", "le-board");
        e.box.tabIndex = 0;
        e.box.setAttribute("role", "button");
        e.img = mk("img"); e.img.alt = ""; e.img.draggable = false;
        const ee = e;
        e.img.addEventListener("error", () => {
          const src = e.img.getAttribute("src") || "";
          if (src && !src.includes("retry=1")) setTimeout(() => { if (e.img.getAttribute("src") === src) e.img.src = src + "&retry=1"; }, 600);
          else e.img.style.visibility = "hidden"; // V4-03: the board box stays, no broken-image icon
        });
        e.img.addEventListener("load", () => {
          e.img.style.visibility = "";
          const PX_PER_MM = 96 / 25.4;
          ee.mmW = e.img.naturalWidth ? e.img.naturalWidth / PX_PER_MM : 0;
          ee.mmH = e.img.naturalHeight ? e.img.naturalHeight / PX_PER_MM : 0;
          renderStage();
        });
        e.label = mk("span", "le-blabel");
        e.box.append(e.img, e.label);
        stage.append(e.box);
        bindDrag(e.box, b.id);
        e.row = mk("li", "le-row");
        const head = mk("div", "le-row-h");
        e.num = mk("span", "le-num-badge");
        e.name = mk("b", "le-row-name");
        e.size = mk("span", "hint le-row-size");
        head.append(e.num, e.name, e.size);
        const ctr = mk("div", "le-row-ctr");
        const xl = mk("label", "le-xy"); xl.append("X");
        e.xIn = numInput(); e.xIn.setAttribute("aria-label", `X desky ${b.name} [mm]`); xl.append(e.xIn);
        const yl = mk("label", "le-xy"); yl.append("Y");
        e.yIn = numInput(); e.yIn.setAttribute("aria-label", `Y desky ${b.name} [mm]`); yl.append(e.yIn);
        e.rotLab = mk("span", "le-rot", "0°");
        const rb = mk("button", "btn sm", "↻ 90°"); rb.type = "button"; rb.title = "Otočit o 90°";
        rb.setAttribute("aria-label", `Otočit desku ${b.name} o 90°`);
        rb.onclick = () => rotate(b.id);
        const del = mk("button", "btn sm ghost danger", "Odebrat"); del.type = "button";
        del.onclick = () => removeBoard(b.id);
        e.del = del;
        ctr.append(xl, yl, e.rotLab, rb, del);
        e.probs = mk("div", "le-probs");
        e.inErr = mk("div", "hint bad le-inerr hidden"); e.inErr.setAttribute("aria-live", "polite");
        e.row.append(head, ctr, e.inErr, e.probs);
        e.row.addEventListener("click", (ev) => { if (ev.target === e.row || ev.target.closest(".le-row-h")) select(b.id, true); });
        const onNum = (axis, inp) => {
          const AX = axis.toUpperCase();
          const commit = () => {
            const v = parseNum(inp.value);
            // V6-03: a wrong value is not swallowed – the field says what is expected
            if (!Number.isFinite(v)) { setFieldErr(inp, e.inErr, `${AX}: zadej číslo v mm, např. 12,5.`); return; }
            setFieldErr(inp, e.inErr, "");
            const p = S.place[b.id] || (S.place[b.id] = { x: 0, y: 0, rot: 0 });
            p[axis] = Math.round(v * 100) / 100;
            changed();
          };
          inp.addEventListener("change", commit);
          inp.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); commit(); } });
          inp.addEventListener("focus", () => select(b.id, false));
          inp.addEventListener("blur", () => {
            if (inp.getAttribute("aria-invalid") === "true") {
              const bad = inp.value.trim();
              const p = S.place[b.id] || { x: 0, y: 0 };
              setFieldErr(inp, e.inErr, `„${bad}“ není číslo – ${AX} vráceno na ${fmt(p[axis] || 0, "mm")}.`, false);
            }
            renderStage(); // KA-01: "12.5" typed -> "12,5" once left
          });
        };
        onNum("x", e.xIn); onNum("y", e.yIn);
        boardEls.set(b.id, e);
      }
      e.box.dataset.id = b.id;
      e.label.textContent = `${i + 1}. ${b.name}`;
      e.num.textContent = String(i + 1);
      e.name.textContent = b.name;
      e.box.setAttribute("aria-label", `Deska ${b.name} – šipkami posun, R otočení`);
      // a copy can always go (one piece less); a design only while another design is left
      const lastDesign = !b.copy_of && S.boards.filter((x) => !x.copy_of).length <= 1;
      e.del.setAttribute("aria-label", b.copy_of ? `Odebrat kopii ${b.name}` : `Odebrat desku ${b.name} z jobu`);
      e.del.disabled = lastDesign;
      e.del.title = lastDesign ? (S.boards.length > 1 ? "Původní desku nejde odebrat – uber kopie, nebo smaž celý job." : "Poslední desku nejde odebrat – smaž celý job.")
        : b.copy_of ? "Odebrat tuto kopii (o kus méně)" : (+b.copies > 1 ? "Odebrat desku i všechny její kopie z jobu" : "Odebrat desku z jobu");
      e.row.classList.toggle("copy", !!b.copy_of);
      if (e.sig !== sig) { e.sig = sig; e.img.src = opts.previewUrl(b); }
      list.append(e.row); // keeps order
    });
  }
  function renderMsgs() {
    // JA-08: errors are in the summary above the canvas; here the warnings / info only
    const msgs = S.msgs.filter((m) => !(m && m.level === "error" && (LE_SUM_CODES.has(m.code) || m.message)));
    // ER-05: stock larger than the work area – warn right away (unless the server already said so)
    const st = S.stock;
    if (st && (st.w > LE_AREA.w + 1e-9 || st.h > LE_AREA.h + 1e-9) && !msgs.some((m) => m && m.code === "stock_large")) {
      msgs.push({ level: "warning", code: "stock_large",
        message: `Cuprextit ${fmt(st.w)} × ${fmt(st.h, "mm")} je větší než pracovní plocha Carvery (${LE_AREA.w} × ${LE_AREA.h}\u00a0mm) – frézovat se bude jen část.` });
    }
    const items = (typeof messageItems === "function") ? messageItems(msgs) : [];
    msgBox.replaceChildren(...items);
    renderSum();
  }
  function renderTools() {
    const st = S.stock;
    // copies without a stock size: nothing to arrange them on – point at the stock picker
    const need = !st && S.boards.some((b) => b.copy_of);
    presetLab.classList.toggle("attn", need);
    empty.textContent = need
      ? "Máš víc kusů stejné desky – vyber rozměr cuprextitu a kopie se rozmístí automaticky."
      : "Vyber rozměr cuprextitu – pak uvidíš, kam se desky vejdou.";
    const key = st ? `${st.w}x${st.h}` : "";
    const isPreset = st && LE_PRESETS.some(([w, h]) => `${w}x${h}` === key);
    if (st && !isPreset) S.custom = true;
    preset.value = S.custom ? "custom" : (st ? key : "");
    const custom = S.custom && !S.fixed;
    presetLab.classList.toggle("hidden", S.fixed);
    fixedLab.classList.toggle("hidden", !S.fixed);
    if (S.fixed && st) {
      const name = (S.job && S.job.stock_info && S.job.stock_info.name) || "Cuprextit";
      fixedLab.replaceChildren(mk("span", "le-fixed-k", "Rozměr cuprextitu"), mk("span", "le-fixed-v", `${name} · ${fmt(st.w)} × ${fmt(st.h, "mm")}`));
    }
    wLab.classList.toggle("hidden", !custom); hLab.classList.toggle("hidden", !custom);
    // an invalid size stays in the fields (with the error) until fixed – not overwritten by the saved one
    if (document.activeElement !== wIn && !S.inputError) wIn.value = st ? inVal(st.w) : "";
    if (document.activeElement !== hIn && !S.inputError) hIn.value = st ? inVal(st.h) : "";
    if (document.activeElement !== spIn) spIn.value = inVal(S.spacing);
    bAuto.disabled = !st || S.busy;
    bAuto.title = st ? "Rozmístí desky tak, aby se vešly (může je otočit)" : "Nejdřív vyber rozměr cuprextitu";
  }
  function render() { renderTools(); buildBoards(); renderStage(); renderMsgs(); }

  // ---------------------------------------------------------------- interaction
  function select(id, focus) {
    S.selected = id;
    renderStage();
    const e = boardEls.get(id);
    if (focus && e) e.box.focus({ preventScroll: true });
  }
  // Shift-drag: snap the board's edges / centre to edges of the other boards and of the stock,
  // or exactly `spacing` mm next to a neighbour. Returns {x, y, gx, gy} (guides in mm or null).
  function snapEdges(id, x, y) {
    const b = S.boards.find((q) => q.id === id);
    const me = rotSize(b, (S.place[id] || {}).rot || 0);
    const sp = Math.max(0, S.spacing || 0);
    const thr = 10 / (S.k || 1); // ~10 screen px
    const xs = [], ys = []; // [candidate position, guide line]
    const addX = (edge, w) => { xs.push([edge, edge], [edge - w, edge]); };
    const addY = (edge, h) => { ys.push([edge, edge], [edge - h, edge]); };
    if (S.stock) {
      addX(0, me.w); addX(S.stock.w, me.w); addY(0, me.h); addY(S.stock.h, me.h);
      xs.push([S.stock.w / 2 - me.w / 2, S.stock.w / 2]); ys.push([S.stock.h / 2 - me.h / 2, S.stock.h / 2]);
    }
    for (const a of S.areas) { // next to a used area of the stock (its edge already has a margin)
      addX(a.x0, me.w); addX(a.x1, me.w); addY(a.y0, me.h); addY(a.y1, me.h);
    }
    for (const o of S.boards) {
      if (o.id === id || !S.place[o.id]) continue;
      const r = rectOf(o);
      addX(r.x, me.w); addX(r.x + r.w, me.w); addY(r.y, me.h); addY(r.y + r.h, me.h);
      xs.push([r.x + r.w / 2 - me.w / 2, r.x + r.w / 2]); ys.push([r.y + r.h / 2 - me.h / 2, r.y + r.h / 2]);
      if (sp > 0) { // next to the neighbour with the spacing gap
        xs.push([r.x + r.w + sp, r.x + r.w + sp], [r.x - sp - me.w, r.x - sp]);
        ys.push([r.y + r.h + sp, r.y + r.h + sp], [r.y - sp - me.h, r.y - sp]);
      }
    }
    const pick = (v, cs) => {
      let best = null;
      for (const c of cs) { const d = Math.abs(c[0] - v); if (d <= thr && (!best || d < best.d)) best = { d, v: c[0], g: c[1] }; }
      return best;
    };
    const bx = pick(x, xs), by = pick(y, ys);
    const r2 = (v) => Math.round(v * 1000) / 1000;
    return { x: bx ? r2(bx.v) : snap(x, LE_SNAP), y: by ? r2(by.v) : snap(y, LE_SNAP),
             gx: bx ? bx.g : null, gy: by ? by.g : null };
  }
  function showGuides(gx, gy) {
    const k = S.k, o = S.over || { l: 0, r: 0, t: 0, b: 0 };
    if (gx === null || gx === undefined || !S.stock) guideV.style.display = "none";
    else Object.assign(guideV.style, { display: "block", left: gx * k + "px", top: -o.t * k + "px", height: (S.stock.h + o.t + o.b) * k + "px" });
    if (gy === null || gy === undefined || !S.stock) guideH.style.display = "none";
    else Object.assign(guideH.style, { display: "block", top: (S.stock.h - gy) * k + "px", left: -o.l * k + "px", width: (S.stock.w + o.l + o.r) * k + "px" });
  }
  function bindDrag(box, id) {
    box.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0 && ev.pointerType === "mouse") return;
      ev.preventDefault();
      box.setPointerCapture(ev.pointerId);
      const p = S.place[id] || (S.place[id] = { x: 0, y: 0, rot: 0 });
      S.dragging = { id, pid: ev.pointerId, sx: ev.clientX, sy: ev.clientY, x0: p.x, y0: p.y, moved: false };
      S.selected = id;
      box.classList.add("drag");
      box.focus({ preventScroll: true });
      renderStage();
    });
    box.addEventListener("pointermove", (ev) => {
      const d = S.dragging;
      if (!d || d.pid !== ev.pointerId) return;
      const dx = (ev.clientX - d.sx) / S.k, dy = -(ev.clientY - d.sy) / S.k;
      if (!d.moved && Math.hypot(ev.clientX - d.sx, ev.clientY - d.sy) < 3) return;
      d.moved = true;
      const p = S.place[id];
      if (ev.shiftKey || S.snapBoards) {
        const r = snapEdges(id, d.x0 + dx, d.y0 + dy);
        p.x = r.x; p.y = r.y;
        renderStage();
        showGuides(r.gx, r.gy);
      } else {
        p.x = snap(d.x0 + dx, LE_SNAP);
        p.y = snap(d.y0 + dy, LE_SNAP);
        renderStage();
        showGuides(null, null);
      }
    });
    const end = (ev) => {
      const d = S.dragging;
      if (!d || d.pid !== ev.pointerId) return;
      S.dragging = null;
      showGuides(null, null);
      box.classList.remove("drag");
      if (d.moved) changed();
    };
    box.addEventListener("pointerup", end);
    box.addEventListener("pointercancel", end);
    box.addEventListener("keydown", (ev) => {
      const p = S.place[id] || (S.place[id] = { x: 0, y: 0, rot: 0 });
      const step = ev.shiftKey ? 0.1 : 1;
      const r2 = (v) => Math.round(v * 100) / 100;
      if (ev.key === "ArrowLeft") p.x = r2(p.x - step);
      else if (ev.key === "ArrowRight") p.x = r2(p.x + step);
      else if (ev.key === "ArrowUp") p.y = r2(p.y + step);
      else if (ev.key === "ArrowDown") p.y = r2(p.y - step);
      else if (ev.key === "r" || ev.key === "R") { rotate(id); ev.preventDefault(); return; }
      else return;
      ev.preventDefault();
      S.selected = id;
      changed();
    });
    box.addEventListener("focus", () => { if (S.selected !== id) { S.selected = id; renderStage(); } });
  }
  function rotate(id) {
    const p = S.place[id] || (S.place[id] = { x: 0, y: 0, rot: 0 });
    p.rot = ((p.rot || 0) + 90) % 360;
    S.selected = id;
    changed();
  }
  async function removeBoard(id) {
    const b = S.boards.find((x) => x.id === id);
    if (!b || !opts.onRemoveBoard) return; // onRemoveBoard asks for confirmation itself
    try { await opts.onRemoveBoard(b); } catch (e) { S.msgs = [{ level: "error", message: "Odebrání desky: " + e.message }]; renderMsgs(); }
  }
  function changed() {
    S.rev++;
    // V8a-03: "Všechny desky se vejdou." was said of the arrangement before this change – drop it at once
    // (an unsaved move must not show it next to the red overhang / overlap summary)
    if (S.msgs.some((m) => m && m.code === "le_fits")) { S.msgs = S.msgs.filter((m) => !(m && m.code === "le_fits")); renderMsgs(); }
    renderStage();
    setSave("Neuloženo…");
    clearTimeout(S.saveTimer);
    S.saveTimer = setTimeout(save, LE_SAVE_MS);
    notifyState();
  }
  function setSave(t, cls) { saveState.textContent = t || ""; saveState.className = "hint le-save" + (cls ? " " + cls : ""); }
  function placementsBody() {
    const pl = {};
    for (const b of S.boards) {
      const p = S.place[b.id] || { x: 0, y: 0, rot: 0 };
      pl[b.id] = { x: p.x, y: p.y, rot: p.rot || 0 };
    }
    return pl;
  }
  function unpack(r) {
    const job = r && r.job && typeof r.job === "object" ? r.job : r;
    const msgs = (r && (r.layout_messages || r.messages)) || (job && job.layout_messages) || [];
    return { job, msgs: Array.isArray(msgs) ? msgs : [] };
  }
  // returns true when this call saved the layout (false: failed / postponed)
  async function save() {
    clearTimeout(S.saveTimer);
    if (S.saving) { S.saveTimer = setTimeout(save, 250); return false; }
    if (S.dragging) { S.saveTimer = setTimeout(save, 250); return false; }
    const rev = S.rev;
    S.saving = true;
    setSave("Ukládám…");
    let ok = false;
    try {
      const body = { stock: S.stock, placements: placementsBody(), spacing: S.spacing };
      const r = await opts.post(`/layout`, body);
      const { job, msgs } = unpack(r);
      S.savedRev = rev;
      S.error = "";
      S.msgs = msgs;
      ok = true;
      setSave(rev === S.rev ? "Uloženo ✓" : "Neuloženo…", rev === S.rev ? "ok" : "");
      if (job && job.id) {
        if (rev === S.rev) sync(job, true);
        opts.onJob && opts.onJob(job);
      }
      renderMsgs();
    } catch (e) {
      S.error = String((e && e.message) || e || "uložení selhalo");
      setSave("✗ " + S.error, "err");
    } finally { S.saving = false; notifyState(); }
    return ok;
  }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  // ER-05: save now (no debounce) and tell whether the layout on the server matches the editor
  async function flush() {
    if (S.inputError) return false;
    for (let i = 0; i < 300 && (S.saving || S.busy || S.dragging); i++) await sleep(50); // ≤ 15 s
    if (S.saving || S.busy || S.dragging) return false;
    if (S.rev !== S.savedRev) await save();
    return S.rev === S.savedRev && !S.inputError;
  }
  function stockFromInputs() {
    const w = parseNum(wIn.value), h = parseNum(hIn.value);
    if (!(w > 0 && h > 0)) return null;
    return { w, h };
  }
  preset.addEventListener("change", () => {
    const v = preset.value;
    if (v !== "custom") clearStockError();
    S.custom = v === "custom";
    if (v === "custom") {
      if (!S.stock) {
        // no size yet: start from the default (160 × 100 mm, landscape) – the user edits it from there
        wIn.value = inVal(LE_DEFAULT_STOCK.w); hIn.value = inVal(LE_DEFAULT_STOCK.h);
        onStockInput(); // applies + saves it like a typed size
      }
      renderTools();
      wIn.focus();
      return;
    }
    const first = !S.stock;
    S.stock = v ? { w: +v.split("x")[0], h: +v.split("x")[1] } : null;
    render();
    if (first && S.stock && S.boards.some((b) => b.copy_of)) { autoArrange(); return; } // copies: place them right away
    changed();
  });
  // ER-05 / KA-10: check the size here (the server would reject it and the canvas would show a size
  // that is not saved); an invalid value stays in the field, marked aria-invalid, and is not applied
  function markStock(inp, bad) {
    if (bad) inp.setAttribute("aria-invalid", "true"); else inp.removeAttribute("aria-invalid");
  }
  const okSize = (v) => Number.isFinite(v) && v >= LE_STOCK_MIN && v <= LE_STOCK_MAX;
  const onStockInput = () => {
    const w = parseNum(wIn.value), h = parseNum(hIn.value);
    const wEmpty = !String(wIn.value).trim(), hEmpty = !String(hIn.value).trim();
    markStock(wIn, !wEmpty && !okSize(w));
    markStock(hIn, !hEmpty && !okSize(h));
    if (!okSize(w) || !okSize(h)) {
      S.inputError = wEmpty || hEmpty
        ? `Zadej šířku i výšku cuprextitu (${LE_STOCK_MIN} až ${fmt(LE_STOCK_MAX, "mm")}).`
        : `Šířka i výška cuprextitu musí být ${LE_STOCK_MIN} až ${fmt(LE_STOCK_MAX, "mm")} (desetinná čárka i tečka).`;
      setSave("✗ " + S.inputError, "err");
      notifyState();
      return;
    }
    const st = { w, h };
    const wasBad = !!S.inputError;
    S.inputError = "";
    if (S.stock && S.stock.w === st.w && S.stock.h === st.h) {
      if (wasBad) { setSave(S.rev === S.savedRev ? "" : "Neuloženo…"); notifyState(); }
      return;
    }
    S.stock = st;
    render();
    changed();
  };
  function clearStockError() {
    if (!S.inputError) return;
    S.inputError = "";
    markStock(wIn, false); markStock(hIn, false);
    setSave("");
    notifyState();
  }
  wIn.addEventListener("change", onStockInput);
  hIn.addEventListener("change", onStockInput);
  // KA-01: a value typed with a dot is shown with the decimal comma once the field is left
  for (const inp of [wIn, hIn, spIn]) inp.addEventListener("blur", () => setTimeout(renderTools, 0));
  spIn.addEventListener("change", () => {
    const v = parseNum(spIn.value);
    // V6-03: keep the typed text and say what is wrong (it used to jump back silently)
    if (!(v >= 0) || v > 50) { setFieldErr(spIn, spErr, "Mezera: zadej číslo 0 až 50 mm, např. 3,5."); return; }
    setFieldErr(spIn, spErr, "");
    S.spacing = v;
    changed();
  });
  spIn.addEventListener("blur", () => {
    if (spIn.getAttribute("aria-invalid") !== "true") return;
    const bad = spIn.value.trim();
    spIn.value = inVal(S.spacing);
    setFieldErr(spIn, spErr, `„${bad}“ není platná mezera – vráceno na ${fmt(S.spacing, "mm")}.`, false);
  });
  bAuto.onclick = () => autoArrange();
  bSumAuto.onclick = () => autoArrange();
  async function autoArrange() {
    if (!S.stock) return;
    clearTimeout(S.saveTimer);
    S.busy = true; renderTools();
    setSave("Rozmísťuji…");
    try {
      const r = await opts.post(`/layout/auto`, { stock: S.stock, spacing: S.spacing, allow_rotate: true });
      const { job, msgs } = unpack(r);
      const fits = r && (r.fits !== undefined ? r.fits : (job && job.fits));
      S.msgs = msgs.slice();
      if (fits === false) S.msgs.unshift({ level: "error", message: S.areas.length
        ? "Desky se na volnou část cuprextitu nevejdou – uber kusy, nebo zvol nový cuprextit. Rozmístění zůstalo beze změny."
        : `Desky se na cuprextit ${fmt(S.stock.w)} × ${fmt(S.stock.h, "mm")} nevejdou – zvětši rozměr nebo uber kusy. Rozmístění zůstalo beze změny.` });
      else if (fits === true && !msgs.length) S.msgs.unshift({ level: "info", code: "le_fits", message: "Všechny desky se vejdou." });
      S.rev++; S.savedRev = S.rev; S.error = "";
      if (job && job.id) { sync(job, true); opts.onJob && opts.onJob(job); }
      setSave("Uloženo ✓", "ok");
      renderMsgs();
    } catch (e) {
      setSave("✗ " + e.message, "err");
    } finally { S.busy = false; renderTools(); renderSum(); notifyState(); }
  }
  const onAdd = async (inp) => {
    const files = [...inp.files];
    inp.value = "";
    if (!files.length || !opts.onAddBoard) return;
    setSave("Nahrávám desku…");
    try { await opts.onAddBoard(files); setSave(""); } catch (e) { setSave("✗ " + e.message, "err"); }
  };
  addIn.addEventListener("change", () => onAdd(addIn));
  addDirIn.addEventListener("change", () => onAdd(addDirIn));
  if (window.ResizeObserver) {
    let lastW = 0;
    // re-render in the next frame: resizing the stage inside the callback made the browser report
    // "ResizeObserver loop completed with undelivered notifications" (a JS error in bug reports)
    let raf = 0;
    new ResizeObserver(() => {
      if (raf) return;
      raf = requestAnimationFrame(() => { raf = 0; const w = stageBox.clientWidth; if (Math.abs(w - lastW) > 2) { lastW = w; renderStage(); } });
    }).observe(stageBox);
  }

  // ---------------------------------------------------------------- sync from server
  // force: accept the server's placements (after our own save / auto layout)
  function sync(job, force) {
    S.job = job;
    S.boards = Array.isArray(job.boards) ? job.boards : [];
    S.areas = cwUsedAreas(job);
    S.fixed = job.stock_mode === "used" && !!(job.stock && job.stock.w > 0);
    const local = S.rev !== S.savedRev || S.dragging || S.saving;
    if (force || !local) {
      const st = job.stock;
      S.stock = st && st.w > 0 && st.h > 0 ? { w: +st.w, h: +st.h } : null;
      const sp = job.spacing !== undefined ? job.spacing : (job.layout && job.layout.spacing);
      if (typeof sp === "number" && sp >= 0) S.spacing = sp;
      const pl = {};
      for (const b of S.boards) {
        const p = b.placement || {};
        pl[b.id] = { x: +p.x || 0, y: +p.y || 0, rot: [0, 90, 180, 270].includes(+p.rot) ? +p.rot : 0 };
      }
      S.place = pl;
      // messages come from our own save / auto-layout answers; from a plain job only on the first load
      if (!S.loaded && Array.isArray(job.layout_messages)) S.msgs = job.layout_messages;
      S.loaded = true;
    } else {
      for (const b of S.boards) if (!S.place[b.id]) {
        const p = b.placement || {};
        S.place[b.id] = { x: +p.x || 0, y: +p.y || 0, rot: +p.rot || 0 };
      }
    }
    if (S.selected && !S.boards.some((b) => b.id === S.selected)) S.selected = null;
    render();
  }
  return {
    el: root,
    update(job) { sync(job, false); },
    flush,
    isDirty() { return S.rev !== S.savedRev || !!S.inputError; },
    // JA-08: layout errors in words (local placement) – step 3 summary / step 5 block in jobs-board.js
    issues() { return issues().map((x) => x.text); },
    lastError() { return S.inputError || S.error; },
    // after a reconnect: repeat a save that did not go through (no-op when saved / still saving)
    retry() { if (S.rev !== S.savedRev && !S.saving && !S.inputError) { clearTimeout(S.saveTimer); S.saveTimer = setTimeout(save, 300); } },
  };
}
