"use strict";
// Carvera Hub – PCB job UI: numbered step cards (1 podklady, 2 vrtáky a nástroje, 3 rozmístění,
// 4 možnosti, 5 generovat, 6 odeslat), upload (files / ZIP / folder) of boards, per-board checklist of
// the layer files (with per-role replace), layout editor host, double-sided options, outputs (toolpath
// previews, stats, download / send per output). Loaded before app.js; uses app.js helpers (el, icon,
// api, jobUrl, messageItems, apiUploadForm, showBanner, …) only at call time.

const JB_ROLES = [
  ["front", "Přední měď"], ["back", "Zadní měď"], ["outline", "Obrys"],
  ["drill:pth", "Vrtání PTH"], ["drill:npth", "Vrtání NPTH"], ["ignore", "Ignorovat"],
];
const JB_SIDE = { top: "Horní strana", front: "Horní strana", a: "Horní strana", bottom: "Spodní strana", back: "Spodní strana", b: "Spodní strana" };
const JB_ACCEPT = ".gbr,.ger,.gtl,.gbl,.gko,.gm1,.gml,.gm,.gbo,.gto,.gbs,.gts,.gbp,.gtp,.pho,.art,.drl,.xln,.exc,.txt,.zip,.gbrjob";

// ---------------------------------------------------------------- files from inputs / drag & drop
// -> [{file, path}] (path = folder-relative name for folder uploads)
function jbFilesFromInput(inp) {
  return [...(inp.files || [])].map((f) => ({ file: f, path: f.webkitRelativePath || f.name }));
}
async function jbFilesFromDrop(dt) {
  const items = dt.items ? [...dt.items] : [];
  const entries = items.map((it) => (it.kind === "file" && it.webkitGetAsEntry ? it.webkitGetAsEntry() : null));
  if (!entries.length || entries.some((e) => !e)) return [...(dt.files || [])].map((f) => ({ file: f, path: f.name }));
  const out = [];
  const readAll = (reader) => new Promise((resolve) => {
    const acc = [];
    const next = () => reader.readEntries((batch) => { if (!batch.length) resolve(acc); else { acc.push(...batch); next(); } }, () => resolve(acc));
    next();
  });
  async function walk(entry, prefix) {
    if (out.length > 500) return;
    if (entry.isFile) {
      const f = await new Promise((res) => entry.file(res, () => res(null)));
      if (f) out.push({ file: f, path: prefix + f.name });
    } else if (entry.isDirectory) {
      const kids = await readAll(entry.createReader());
      for (const k of kids) await walk(k, prefix + entry.name + "/");
    }
  }
  for (const e of entries) await walk(e, "");
  return out;
}
// Extensions that are never CAM input, grouped for the "vynecháno" summary. A copy of
// pcbcam/importer.py NON_CAM_SUFFIXES (keep in sync; .zip is not here: a ZIP is sent whole).
const JB_NON_CAM_GROUPS = {
  "3D modely": ".3mf .f3d .f3z .fcstd .glb .gltf .iges .igs .obj .step .stl .stp .u3d .vrml .wrl .x_t",
  "projekt KiCadu": ".brd .dcm .dsn .kicad_dru .kicad_jobset .kicad_mod .kicad_pcb .kicad_prl .kicad_pro .kicad_sch .kicad_sym .kicad_wks .lib .pro .sch .ses",
  "dokumenty": ".bmp .doc .docx .dxf .eps .gif .htm .html .jpeg .jpg .log .md .odt .pdf .png .ps .rst .rtf .svg .tif .tiff .webp",
  "soupisky": ".csv .ods .pos .xls .xlsx .xml",
  "archivy": ".7z .bz2 .gz .rar .tar .tgz .xz",
  "zálohy": ".bak .lck .orig .tmp",
  "ostatní": ".d356 .gbrjob .gcode .ipc .json .net .ngc .rpt",
};
const JB_NON_CAM = new Map(Object.entries(JB_NON_CAM_GROUPS).flatMap(([g, exts]) => exts.split(" ").map((e) => [e, g])));
const JB_KICAD_NAMES = new Set(["fp-info-cache", "fp-lib-table", "sym-lib-table", "design-block-lib-table"]);
// group of a file that is not CAM input by its name (pcbcam.importer.non_cam_reason), else ""
function jbNonCamGroup(path) {
  const base = String(path || "").split("/").pop().toLowerCase();
  const dot = base.lastIndexOf(".");
  const ext = dot > 0 ? base.slice(dot) : "";
  if (JB_NON_CAM.has(ext)) return JB_NON_CAM.get(ext);
  if (JB_KICAD_NAMES.has(base)) return "projekt KiCadu";
  if (base.endsWith("-bak") || base.endsWith("~") || base.startsWith("_autosave-") || base.startsWith("~")) return "zálohy";
  return "";
}
// hidden files, OS junk; with `skipped` (folder / drag & drop) also files that are not CAM input
// by name (3D models, project files, PDFs …): pushed there as {path, size, group}, not uploaded
function jbCleanFiles(list, skipped) {
  return list.filter((x) => {
    if (!x.file || /(^|\/)(\.|__MACOSX\/|Thumbs\.db$|desktop\.ini$)/i.test(x.path)) return false;
    const g = skipped && !/\.zip$/i.test(x.path) ? jbNonCamGroup(x.path) : "";
    if (g) skipped.push({ path: x.path, size: x.file.size || 0, group: g });
    return !g;
  });
}
// "37 (3D modely, zálohy, dokumenty)" – most frequent groups first
function jbSkippedText(skipped) {
  const cnt = new Map();
  for (const x of skipped) cnt.set(x.group, (cnt.get(x.group) || 0) + 1);
  const groups = [...cnt.entries()].sort((a, b) => b[1] - a[1]).map(([g]) => g);
  return `${skipped.length} (${groups.slice(0, 4).join(", ")}${groups.length > 4 ? " …" : ""})`;
}
function jbFormData(list, extra = {}) {
  const fd = new FormData();
  for (const [k, v] of Object.entries(extra)) if (v !== undefined && v !== null) fd.append(k, String(v));
  for (const x of list) fd.append("files", x.file, x.path);
  return fd;
}
function jbTotalSize(list) { return list.reduce((a, x) => a + (x.file.size || 0), 0); }

// drop zone behaviour on any element; onFiles([{file, path}])
function jbDropZone(zone, onFiles) {
  let depth = 0;
  zone.addEventListener("dragenter", (e) => { if (!jbHasFiles(e)) return; e.preventDefault(); depth++; zone.classList.add("over"); });
  zone.addEventListener("dragover", (e) => { if (!jbHasFiles(e)) return; e.preventDefault(); e.dataTransfer.dropEffect = "copy"; });
  zone.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) zone.classList.remove("over"); });
  zone.addEventListener("drop", async (e) => {
    if (!jbHasFiles(e)) return;
    e.preventDefault(); e.stopPropagation();
    depth = 0; zone.classList.remove("over");
    const skipped = [];
    const files = jbCleanFiles(await jbFilesFromDrop(e.dataTransfer), skipped);
    onFiles(files, skipped);
  });
}
function jbHasFiles(e) { return !!(e.dataTransfer && [...(e.dataTransfer.types || [])].includes("Files")); }
// dropping a file next to a zone must not navigate away from the page
window.addEventListener("dragover", (e) => { if (jbHasFiles(e)) e.preventDefault(); });
window.addEventListener("drop", (e) => { if (jbHasFiles(e)) e.preventDefault(); });

// ---------------------------------------------------------------- uploads
// Upload errors in plain Czech. A hub process started before the multi-file upload existed answers
// 415 "Očekávám Content-Type: application/json." (or 404/405 for the new endpoints).
function jbUploadError(e) {
  const code = e && e.code;
  if (code === "bad_content_type" || (e && e.status === 415)) return "Server běží ve starší verzi a nahrávání souborů nezná – restartuj hub (deploy/carvera-web-restart.sh).";
  if (e && (e.status === 405 || (e.status === 404 && !code))) return "Server běží ve starší verzi (chybí tato funkce) – restartuj hub.";
  return (e && e.message) || "Nahrání selhalo.";
}
// one file for one role of one board: role = front | back | outline | pth | npth
async function jbUploadBoardFile(jobId, boardId, role, file, onProgress) {
  const r = await apiUploadForm(jobUrl(jobId, `/boards/${encodeURIComponent(boardId)}/files/${encodeURIComponent(role)}`),
    () => { const fd = new FormData(); fd.append("file", file, file.name); return fd; }, onProgress);
  return jbUnwrap(r);
}
// extra (JQ-05): {mode: "ask" | "fill" | "replace" | "new", target: board id}; mode=ask answers {choice} when
// the files belong to a board already in the job (nothing changed yet)
async function jbAddBoard(jobId, files, setStatus, extra) {
  // the server limit of one upload (/api/info.limits.import_bytes) – say it before sending everything
  const max = typeof limitBytes === "function" ? limitBytes("import") : 0;
  if (max && jbTotalSize(files) > max) {
    const e = new Error(`Nahrávané soubory mají dohromady ${fmtSize(jbTotalSize(files))} – najednou jde nahrát nejvýš ${fmtLimit(max)}.`);
    e.code = "too_large"; e.status = 413;
    throw e;
  }
  setStatus && setStatus(`Nahrávám ${files.length} soubor${files.length === 1 ? "" : files.length < 5 ? "y" : "ů"}…`);
  const r = await apiUploadForm(jobUrl(jobId, "/boards"), () => jbFormData(files, extra || {}), (p) => setStatus && setStatus(`Nahrávám… ${Math.round(p * 100)} %`));
  return r && r.job && r.job.id ? r.job : r;
}

// ---------------------------------------------------------------- numbers (KA-01)
// app.js window.cwNum (cs-CZ: decimal comma, true minus, non-breaking space before the unit); a plain
// fallback only for a page where app.js did not load
const JB_NUM_FALLBACK = {
  parse: (v) => { const n = Number(String(v ?? "").trim().replace(",", ".")); return String(v ?? "").trim() && Number.isFinite(n) ? n : NaN; },
  format: (v, o = {}) => (typeof v === "number" && Number.isFinite(v) ? String(+v.toFixed(o.max ?? 3)) + (o.unit ? "\u00a0" + o.unit : "") : "–"),
  input: (v) => (typeof v === "number" && Number.isFinite(v) ? String(v) : ""),
};
function jbNum() { return window.cwNum || JB_NUM_FALLBACK; }
// "12,5" / "−0,1 mm" (max fraction digits, optional unit)
function jbN(v, max = 3, unit = "") { return jbNum().format(+v, { max, unit }); }
// stock "100 × 70 mm"
function jbStockText(st) { return st && st.w > 0 && st.h > 0 ? `${jbN(+st.w, 2)} × ${jbN(+st.h, 2, "mm")}` : ""; }

// ---------------------------------------------------------------- board helpers
function jbBoards(j) { return j && Array.isArray(j.boards) ? j.boards : null; }
function jbFiles(b) { return (b && b.files) || {}; }
function jbHasInputs(j) {
  const bs = jbBoards(j);
  if (!bs) return Object.keys((j && j.inputs) || {}).length > 0;
  return bs.some((b) => { const f = jbFiles(b); return f.front || f.back || f.outline || (f.drills || []).length; });
}
function jbHasBack(b) { return !!jbFiles(b).back; }
function jbSizeText(b) {
  const s = b && b.size;
  if (!s || !(s.w > 0) || !(s.h > 0)) return "";
  return `${jbN(+s.w, 1)} × ${jbN(+s.h, 1, "mm")}`;
}
function jbBoardSig(b) { return JSON.stringify([b.name, b.size, b.files, b.copies]); }
function jbHash(s) { let h = 0; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return (h >>> 0).toString(36); }
// a copy looks exactly like its design: the same preview URL (one image in the browser cache)
function jbPreviewUrl(jobId, b, layers, mirror) {
  const q = new URLSearchParams();
  if (layers) q.set("layers", layers.join(","));
  q.set("mirror_back", mirror ? "1" : "0");
  q.set("v", jbHash(JSON.stringify([b.size, b.files])));
  return jobUrl(jobId, `/boards/${encodeURIComponent(b.copy_of || b.id)}/preview.svg?${q}`);
}
// copies of a design ({copy_of, copy_index}) have no files of their own: step 1 lists designs only
function jbDesigns(j) { return (jbBoards(j) || []).filter((b) => !b.copy_of); }
function jbPieces(b) { return Math.max(1, Math.round(+b.copies || 1)); }
// "3 desky (1 návrh × 3)", "5 desek (2 návrhy)", "2 desky"
function jbCountText(j) {
  const all = (jbBoards(j) || []).length, d = jbDesigns(j);
  const n = `${all} ${jbPlural(all, "deska", "desky", "desek")}`;
  if (all === d.length) return n;
  if (d.length === 1) return `${n} (1 návrh × ${all})`;
  return `${n} (${d.length} ${jbPlural(d.length, "návrh", "návrhy", "návrhů")})`;
}
function jbUnwrap(r) { return r && r.job && typeof r.job === "object" && r.job.id ? r.job : r; }

// ---------------------------------------------------------------- per-job UI state
// open: step key -> true/false chosen by the user in this job (otherwise the step decides itself)
// adding: the "add another board" chooser is open
const JB = { jobId: null, cards: new Map(), layout: null, outPrev: null, outSel: 0, outSig: "", open: {}, adding: false, busy: false,
  selSaving: false, selTimer: null, selSeq: 0, sumSig: "", detailsFor: null };
function jbReset(jobId) {
  JB.jobId = jobId;
  JB.cards.clear();
  JB.layout = null;
  JB.outPrev = null; JB.outSel = 0; JB.outSig = "";
  JB.open = {}; JB.adding = false; JB.importStale = false; JB.srcSkipped = [];
  JB.stockPick = false; JB.stockErr = ""; JB.stockBusy = false; JB_STOCK.sig = "";
  JB.selSaving = false; JB.sumSig = ""; // a pending save of the previous job still goes out (its own values)
  $("boards").replaceChildren();
  delete $("import-report").dataset.sig;
  $("import-report").replaceChildren();
  $("layout-host").replaceChildren();
  $("outputs-box").replaceChildren();
  $("outprev-box").replaceChildren();
  jbSrcStatus("");
  $("src-choice").replaceChildren(); $("src-choice").classList.add("hidden");
}
// job JSON from a mutation -> the app shows it (no extra GET)
function jbApply(job) {
  if (!job || !job.id || job.id !== selectedJobId) return;
  currentJob = job;
  renderJob(false);
  refreshJobList();
}
async function jbPost(path, body) {
  const id = JB.jobId;
  return api("POST", jobUrl(id, path), body);
}

// ---------------------------------------------------------------- step 1: add boards (files / ZIP / folder / drop)
// small "? Nápověda …" link to a Nápověda sub-page (#napoveda/kicad …), built as DOM (CSP: no innerHTML)
function jbHelpLink(page, text) { return el("a", { class: "linkbtn jb-helplink", href: `#napoveda/${page}`, text }); }
const JB_KICAD_EXPORT = "V KiCadu: Soubor → Výrobní výstupy → Gerbery + Vrtací soubory.";
function jbSrcStatus(text, kind) {
  const s = $("src-status");
  s.textContent = text || "";
  // the KiCad export hint gets the illustrated guide next to it
  if (text && text.includes(JB_KICAD_EXPORT)) s.append(" ", jbHelpLink("kicad", "? Nápověda – nastavení oken Plot a vrtání s obrázky"));
  s.classList.toggle("hidden", !text);
  s.classList.toggle("err", kind === "err");
  s.classList.toggle("ok", kind === "ok");
  if (!text) jbSrcSkipped(null);
  else if (currentJob && currentJob.id === JB.jobId && jbBoards(currentJob)) jbRenderImport(currentJob);
}
// files left out of a folder / drag & drop upload (not CAM input by name, never uploaded): shown in the
// one "Nepoužito (N)" list of step 1 together with the files the server did not keep (N-04)
function jbSrcSkipped(skipped) {
  JB.srcSkipped = Array.isArray(skipped) ? skipped : [];
  if (currentJob && currentJob.id === JB.jobId && jbBoards(currentJob)) jbRenderImport(currentJob);
}
// per-file reason of a file left out by the folder pre-filter (wording of pcbcam.importer.IGNORE_REASONS)
const JB_GROUP_REASON = { "3D modely": "3D model – k frézování není potřeba", "projekt KiCadu": "projekt KiCadu – k frézování stačí Gerbery a vrtání",
  "dokumenty": "dokumentace / obrázek – k frézování není potřeba", "soupisky": "soupiska / osazovací soubor – k frézování není potřeba",
  "archivy": "vnořený archiv – nerozbaluje se (Gerbery z něj nahraj zvlášť)", "zálohy": "záloha / zámek editoru – k frézování není potřeba",
  "ostatní": "k frézování není potřeba" };
// category of a reason for the summary line: "dokumentace / obrázek – …" -> "dokumentace / obrázek"
function jbReasonHead(reason) { return String(reason || "").split(/ – | \(/)[0].trim() || "nerozpoznaný soubor"; }
// one list of files that are not in the job: [{name, reason, cat}] -> <details> "Nepoužito (N) · cat, cat …"
// kept: [[li, cat]] files kept in the job without a role (role select) – listed first in the same list
function jbUnusedDetails(items, open, kept) {
  kept = kept || [];
  const cnt = new Map();
  for (const c of [...kept.map((k) => k[1]), ...items.map((x) => x.cat)]) cnt.set(c, (cnt.get(c) || 0) + 1);
  const cats = [...cnt.entries()].sort((a, b) => b[1] - a[1]).map(([c]) => c);
  const shown = items.slice(0, 300);
  const why = kept.length && items.length ? "Tyhle soubory se k frézování nepoužijí. U uložených můžeš vybrat, k čemu patří; ostatní se do jobu neuložily (důvod je u každého)."
    : kept.length ? "Soubory, které nejsou měď, obrys ani vrtání (maska, potisk …). Když se některý rozpoznal špatně, vyber, k čemu patří."
      : "Tyhle soubory se do jobu neuložily – důvod je u každého z nich. Kdyby byl některý potřeba, oprav ho v KiCadu nebo ho nahraj přes „Vybrat soubory“.";
  const d = el("details", { class: "jb-ignored" },
    el("summary", { text: `Nepoužito (${kept.length + items.length})${cats.length ? " · " + cats.slice(0, 4).join(", ") + (cats.length > 4 ? " …" : "") : ""}` }),
    el("p", { class: "hint", text: why }),
    el("ul", { class: "jb-unused-list" }, ...kept.map((k) => k[0]), ...shown.map((x) => el("li", { class: "jb-unused" },
      el("div", { class: "jb-unused-t" }, el("span", { class: "mono", title: x.name, text: x.name }), el("span", { class: "hint", text: x.reason })))),
      ...(items.length > shown.length ? [el("li", { class: "hint", text: `… a ${items.length - shown.length} dalších` })] : [])));
  if (open) d.open = true;
  return d;
}
function jbSkippedItems(list) {
  return (list || []).map((x) => ({ name: String(x.path || x.name || ""), reason: JB_GROUP_REASON[x.group] || "k frézování není potřeba", cat: String(x.group || "ostatní") }));
}
// "Žádná deska – …" after an upload that brought no board, from the job's import report
function jbNoBoardText(job) {
  const rep = (job && job.import_report) || {};
  const ign = Array.isArray(rep.ignored) ? rep.ignored : [];
  const kept = new Set((Array.isArray(job && job.unassigned) ? job.unassigned : []).map((u) => String(u.name || "")));
  const keptNow = ign.filter((x) => kept.has(String(x.name || "")));
  if (keptNow.length) return `Žádná nová deska – v nahraných souborech není přední měď, obrys ani vrtání. ${keptNow.length} ${jbPlural(keptNow.length, "soubor je", "soubory jsou", "souborů je")} v seznamu „Nepoužito“ níže – když se rozpoznal špatně, přiřaď mu roli.`;
  // N-04: the reason of each file is in the "Nepoužito" list below (V3-03: said once, not here again);
  // an empty Gerber is "prázdný soubor", not "není Gerber ani vrtání"
  const empty = ign.filter((x) => /^prázdný/.test(String(x.reason || "")));
  return `Žádná deska – v nahraných souborech není přední měď, obrys ani vrtání${ign.length ? " (důvod u každého souboru v seznamu „Nepoužito“ níže)" : ""}.`
    + (empty.length ? " Prázdný soubor: v KiCadu zkontroluj, že je vrstva při vykreslení zaškrtnutá, a exportuj znovu."
      : " " + JB_KICAD_EXPORT);
}
// JQ-05: where the files of an upload go when they belong to a board already in the job
const JB_ROLE_NAMES = { front: "přední měď", back: "zadní měď", outline: "obrys", drills: "vrtání" };
function jbRoleList(roles) { return (roles || []).map((r) => JB_ROLE_NAMES[r] || r).join(", "); }
function jbShowChoice(choice, files, skipped) {
  const box = $("src-choice");
  const m = choice && Array.isArray(choice.matches) ? choice.matches[0] : null;
  if (!m) { box.replaceChildren(); box.classList.add("hidden"); return; }
  const why = m.fills.length && m.reasons.includes("missing_roles") && !m.reasons.includes("same_files")
    ? `deska ${m.board_name} nemá ${jbRoleList(m.fills)}`
    : m.reasons.includes("same_files") ? `deska ${m.board_name} už má soubory se stejnými názvy` : `stejný projekt jako deska ${m.board_name}`;
  const go = (mode) => { box.replaceChildren(); box.classList.add("hidden"); jbAddFiles(files, skipped, { mode, target: m.board_id }); };
  const btn = (mode, text) => el("button", { type: "button", class: "btn sm" + (m.suggested === mode ? " primary" : ""), onclick: () => go(mode) }, text);
  box.replaceChildren(
    el("div", { class: "jb-choice-t", text: `Soubory patří k desce, která už v jobu je (${why}). Kam je dát?` }),
    el("div", { class: "btnrow" },
      ...(m.fills.length ? [btn("fill", `Doplnit do desky ${m.board_name}`)] : []),
      ...(m.overlap.length || !m.fills.length ? [btn("replace", `Nahradit soubory desky ${m.board_name}`)] : []),
      el("button", { type: "button", class: "btn sm ghost", onclick: () => go("new") }, "Přidat jako novou desku"),
      el("button", { type: "button", class: "btn sm ghost", onclick: () => { box.replaceChildren(); box.classList.add("hidden"); jbSrcStatus(""); } }, "Zrušit")));
  box.classList.remove("hidden");
  jbSrcStatus("Nic se zatím nezměnilo – vyber, kam soubory patří.");
}
async function jbAddFiles(files, skipped, target) {
  const j = currentJob;
  const id = j && j.id;
  skipped = Array.isArray(skipped) ? skipped : [];
  if (!id || JB.busy) return;
  if (!files.length) {
    // a folder with nothing but 3D models / project files / documents
    if (skipped.length) {
      JB.importStale = true; // the import report shown is from an earlier upload
      jbSrcStatus(`✗ Žádný Gerber ani vrtací soubor – nepoužito ${jbSkippedText(skipped)}. ${JB_KICAD_EXPORT}`, "err");
      jbSrcSkipped(skipped);
    }
    return;
  }
  if (j.status === "generating") { jbSrcStatus("✗ Job se právě generuje – počkej na dokončení.", "err"); return; }
  JB.busy = true;
  $("ps-src").classList.add("busy");
  // a new import: the error / report of the previous one is not current any more
  jbSrcSkipped(null);
  JB.importStale = true;
  if (currentJob) jbRenderImport(currentJob);
  const skipTxt = skipped.length ? ` Nahráno ${files.length} ${jbPlural(files.length, "soubor", "soubory", "souborů")}, nepoužito ${jbSkippedText(skipped)}.` : "";
  try {
    // JQ-05: a job with boards asks first whether the files belong to one of them
    const extra = target || (jbDesigns(j).length ? { mode: "ask" } : null);
    const job = jbUnwrap(await jbAddBoard(id, files, (t) => { if (JB.jobId === id) jbSrcStatus(t); }, extra));
    if (JB.jobId !== id) return;
    if (job && job.choice) { JB.importStale = false; jbShowChoice(job.choice, files, skipped); return; }
    if (job && job.into_board) {
      const ib = job.into_board, roles = jbRoleList(ib.roles);
      JB.importStale = false;
      jbSrcStatus(!ib.roles.length ? `! Deska ${ib.name} už tyhle vrstvy má – nic se nedoplnilo (soubory jsou mezi nepoužitými).`
        : ib.mode === "replace" ? `✓ Deska ${ib.name}: nahrazeno – ${roles}. Staré soubory jsou mezi nepoužitými.`
          : `✓ Doplněno do desky ${ib.name}: ${roles}.`, ib.roles.length ? "ok" : "err");
      jbSrcSkipped(skipped);
      JB.adding = false;
      if (job.id) jbApply(job); else loadJob(id);
      return;
    }
    const n = (job && Array.isArray(job.added_boards)) ? job.added_boards.length : 0;
    // "Přidána 1 deska – chybí přední měď": the board was added but cannot be machined yet
    const added = n && Array.isArray(job.boards) ? job.boards.filter((b) => job.added_boards.includes(b.id)) : [];
    const bad = added.map((b) => [b, jbBoardState(job, b)]).filter(([, st]) => st === "miss" || st === "fix");
    const txt = n ? `Přidán${n === 1 ? "a 1 deska" : n < 5 ? `y ${n} desky` : `o ${n} desek`}` : "";
    JB.importStale = false;
    jbSrcStatus((!n ? "✗ " + jbNoBoardText(job)
      : bad.length ? `! ${txt} – ${n > 1 ? `deska ${bad[0][0].name} má` : "má"} chybu v podkladech, podrobnosti níže.` : `✓ ${txt}.`) + skipTxt, n && !bad.length ? "ok" : "err");
    jbSrcSkipped(skipped);
    JB.adding = false;
    if (job && job.id) jbApply(job); else loadJob(id);
    if (job && job.name_auto) setTimeout(() => maybeSuggestName(id), 400);
  } catch (e) {
    if (JB.jobId === id) {
      jbSrcStatus("✗ " + jbUploadError(e) + skipTxt, "err");
      jbSrcSkipped(skipped);
      if (currentJob && currentJob.id === id) jbRenderImport(currentJob); // the old report: "z předchozího nahrání"
    }
  } finally { JB.busy = false; $("ps-src").classList.remove("busy"); }
}

// FT-02: the sample board (fixed files on the server) into the empty job shown
async function jbLoadSample() {
  const j = currentJob, id = j && j.id;
  if (!id || JB.busy || jbDesigns(j).length) return;
  JB.busy = true;
  $("btn-sample").disabled = true;
  jbSrcStatus("Nahrávám ukázkovou desku…");
  try {
    const job = jbUnwrap(await api("POST", "/api/jobs/sample", { job_id: id }));
    if (JB.jobId !== id) return;
    const b = job && Array.isArray(job.boards) ? job.boards[0] : null;
    jbSrcStatus(`✓ Nahrána ukázková deska${b ? " " + b.name : ""} – pokračuj krokem 2.`, "ok");
    if (job && job.id) jbApply(job); else loadJob(id);
  } catch (e) {
    if (JB.jobId === id) jbSrcStatus("✗ " + jbUploadError(e), "err");
  } finally { JB.busy = false; $("btn-sample").disabled = false; }
}

// ---------------------------------------------------------------- render (called from renderJob)
function jbRender(j, reset) {
  const boards = jbBoards(j);
  const v2 = !!boards;
  if (reset || JB.jobId !== j.id) jbReset(j.id);
  $("legacy-files").classList.toggle("hidden", v2);
  const has = v2 && boards.length > 0;
  // chooser: always for a job without boards, on demand ("Přidat další desku") otherwise
  const pick = v2 && (!has || JB.adding);
  $("src-pick").classList.toggle("hidden", !pick);
  $("src-pick").classList.toggle("compact", has);
  $("src-title").textContent = has ? "Další deska – jak přidáš její podklady?" : "Jak přidáš podklady z KiCadu?";
  $("src-cancel-row").classList.toggle("hidden", !has);
  $("btn-sample").classList.toggle("hidden", has); // FT-02: the sample board only into an empty job
  $("src-more").classList.toggle("hidden", !has || JB.adding);
  if (!v2) return;
  jbRenderBoards(j);
  jbRenderImport(j);
  if (has) {
    if (!JB.layout) {
      JB.layout = cwLayoutEditor({
        jobId: j.id,
        previewUrl: (b) => jbPreviewUrl(j.id, b, ["outline", jbFiles(b).front || !jbFiles(b).back ? "front" : "back", "drills"], false),
        post: (path, body) => jbPost(path, body),
        onJob: (job) => jbApply(job),
        onRemoveBoard: (b) => jbRemoveBoard(b),
        onState: () => jbOnLayoutDirty(), // ER-05: unsaved / failed save -> step 3 header, step 5 blocked
      });
      $("layout-host").append(JB.layout.el);
    }
    JB.layout.update(j);
  }
  jbRenderStock(j);
  jbRenderDouble(j);
  jbSdNames(j);
  jbHeadTip(j);
}
// JQ-04: phones hide the kicker and the id line of the job header (extra.css) – the name's tooltip keeps them
function jbHeadTip(j) {
  const n = $("job-name"), idl = $("job-id"), k = $("job-kicker");
  if (n) n.title = [k && k.textContent, idl && idl.textContent].filter(Boolean).join(" · ") || String(j.id || "");
  const who = $("job-who");
  if (who) who.title = [...who.children].map((x) => x.textContent.trim()).filter(Boolean).join(" · "); // the phone line ends in …
}
// V5-08: a double-sided job sends two files – "Soubor na SD" (job header, set by app.js from sd_stem) and
// the send hint show the real per-side names (<name>_A_top_… / <name>_B_bottom_…, `sd_pattern` of the outputs)
function jbSdNames(j) {
  const plan = Array.isArray(j.sd_patterns) ? j.sd_patterns : [];
  let outs = jbOutputs(j) || [];
  if (plan.length && outs.length !== plan.length) outs = plan.map((p) => ({ sd_pattern: p })); // V8a-04
  // V7-06: a side already sent (current program) shows its real SD file, else the pattern
  const pats = outs.map((o) => String((o.sd_name ? String(o.sd_name).split("/").pop() : o.sd_pattern) || "")).filter(Boolean);
  if (pats.length < 2) return;
  const full = pats.join(" · ");
  // header: short ("Blink_A_top_… · Blink_B_bottom_…"), the full pattern in the tooltip
  const short = pats.map((p) => p.replace(/_RRRRMMDD-HHMMSS\.nc$/, "_…")).join(" · ");
  const h = $("job-sd-name"), sh = $("send-sd-name");
  if (h) { h.textContent = short; h.title = full; }
  if (sh) { sh.textContent = full; sh.title = full; }
}

// import messages that the checklist shows live (they would go stale after a fix)
const JB_LIVE_CODES = new Set(["import_front_missing", "import_outline_missing", "import_no_drill", "import_npth_missing",
  "import_double_sided", "import_multiple_boards"]);
function jbRenderImport(j) {
  const rep = j.import_report || {};
  // files kept in the job without a role (can still be assigned); older backends: the import report
  const ignored = Array.isArray(j.unassigned) ? j.unassigned : (Array.isArray(rep.ignored) ? rep.ignored : []);
  // files of the last import that were not kept (pictures, PDFs, 3D models …): read-only, with the reason
  const inJob = new Set(ignored.map((x) => String(x.name || "")));
  for (const b of j.boards || []) for (const [n] of jbFileRows(b)) inJob.add(String(n));
  const dropped = Array.isArray(j.unassigned) && Array.isArray(rep.ignored)
    ? rep.ignored.filter((x) => x && x.name && !inJob.has(String(x.name))) : [];
  // N-03: "no board" is already said by the step 1 status line (with the file names) while it is shown
  const srcSaid = !$("src-status").classList.contains("hidden");
  const msgs = (Array.isArray(rep.messages) ? rep.messages : [])
    .filter((m) => !(m && (JB_LIVE_CODES.has(m.code) || (srcSaid && m.code === "import_no_board"))));
  const box = $("import-report");
  const stale = !!JB.importStale;
  const skippedNow = jbSkippedItems(JB.srcSkipped);
  const sig = JSON.stringify([ignored, dropped, msgs, stale, skippedNow, (j.boards || []).map((b) => [b.id, b.name])]);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  const kids = [];
  const droppedItems = dropped.map((x) => ({ name: String(x.name), reason: String(x.reason || "nerozpoznaný soubor"), cat: jbReasonHead(x.reason) }));
  // files of this upload left out before sending + files the server did not keep: one list (N-04);
  // after a failed / empty upload the job's report is older -> the new files are listed on their own
  const unusedNow = stale ? skippedNow : [...skippedNow, ...droppedItems];
  const unusedOld = stale ? droppedItems : [];
  if (stale && skippedNow.length) kids.push(jbUnusedDetails(skippedNow, false));
  if (stale && (msgs.length || ignored.length || dropped.length)) kids.push(el("p", { class: "hint", text: "Z předchozího nahrání:" }));
  if (msgs.length) kids.push(el("ul", { class: "warnings" }, ...noteItems(msgs)));
  const keptRows = [];
  if (ignored.length) {
    const boards = j.boards || [];
    const rows = ignored.map((x) => {
      const name = String(x.name || "");
      const roleSel = el("select", { "aria-label": `Použít soubor ${name} jako` });
      roleSel.append(new Option("nepoužívat", ""));
      for (const [v, t] of JB_ROLES) if (v !== "ignore") roleSel.append(new Option(t, v));
      let boardSel = null;
      if (boards.length > 1) {
        boardSel = el("select", { "aria-label": `Deska pro soubor ${name}` });
        boards.forEach((b, i) => boardSel.append(new Option(`${i + 1}. ${b.name}`, b.id)));
      }
      roleSel.onchange = async () => {
        if (!roleSel.value || !boards.length) return;
        const bid = boardSel ? boardSel.value : boards[0].id;
        roleSel.disabled = true;
        try { jbApply(jbUnwrap(await jbPost(`/boards/${encodeURIComponent(bid)}/roles`, { assignments: [jbAssignment(name, roleSel.value)] }))); }
        catch (e) { roleSel.value = ""; roleSel.disabled = false; showBanner("Přiřazení souboru: " + e.message, "alarm", "roles"); }
      };
      return el("li", { class: "jb-unused" },
        el("div", { class: "jb-unused-t" }, el("span", { class: "mono", title: name, text: name }), el("span", { class: "hint", text: String(x.reason || "") })),
        el("div", { class: "jb-assign" }, roleSel, ...(boardSel ? [boardSel] : [])));
    });
    keptRows.push(...rows.map((li, i) => [li, jbReasonHead(ignored[i].reason)]));
  }
  // N-04: one list "Nepoužito (N)" – files kept in the job (with the role select) and files that were
  // not kept (read-only, with the reason)
  const unused = stale ? unusedOld : unusedNow;
  if (unused.length || keptRows.length) kids.push(jbUnusedDetails(unused, !jbDesigns(j).length, keptRows)); // nothing else in step 1 -> open
  box.replaceChildren(...kids);
}

function jbAssignment(name, value) {
  if (value.startsWith("drill:")) return { name, role: "drill", kind: value.slice(6) };
  return { name, role: value };
}
function jbFileRows(b) {
  const f = jbFiles(b), rows = [];
  if (f.front) rows.push([f.front.name, "front"]);
  if (f.back) rows.push([f.back.name, "back"]);
  if (f.outline) rows.push([f.outline.name, "outline"]);
  for (const d of f.drills || []) rows.push([d.name, jbDrillKind(d) === "npth" ? "drill:npth" : "drill:pth"]);
  return rows;
}
function jbDrillKind(d) { const k = String(d.kind || "").toLowerCase(); return k === "npth" ? "npth" : k === "pth" ? "pth" : "mixed"; }

// checklist rows of a board: [{key, label, files: [{name, role}], state: ok|miss|warn|opt, note, upload}]
function jbChecklist(j, b) {
  const f = jbFiles(b), dbl = !!j.double_sided;
  const drills = f.drills || [];
  const pth = drills.filter((d) => jbDrillKind(d) !== "npth"), npth = drills.filter((d) => jbDrillKind(d) === "npth");
  const rows = [];
  const fr = (rec, role) => (rec ? [{ name: rec.name, role }] : []);
  // JQ-11: why a file named like the other side got this role (X2 attribute of its content, from the server)
  const why = (rec) => (rec && rec.role_note ? String(rec.role_note) : "");
  rows.push({ key: "front", label: "Přední měď", files: fr(f.front, "front"), upload: "front",
    state: f.front ? "ok" : "miss",
    note: f.front ? why(f.front) : (f.back && !dbl ? "chybí – jednostranná deska frézuje jen přední měď" : "chybí – bez mědi nejde frézovat izolaci") });
  if (dbl || f.back) {
    // single-sided job: the back copper of a KiCad export is not used (the server leaves it out);
    // a board whose only copper is the back one cannot be machined single-sided
    rows.push({ key: "back", label: "Zadní měď", files: fr(f.back, "back"), upload: "back",
      state: f.back ? (dbl ? "ok" : (f.front ? "info" : "fix")) : "miss",
      note: f.back ? [why(f.back), dbl ? "" : f.front ? "nepoužije se – deska se frézuje jen z přední strany"
        : "Jediná měď desky je zadní (spoje na spodní straně). Zapni „Frézovat obě strany“ – strana A desku vyvrtá, "
          + "strana B po otočení vyfrézuje spoje; nebo v KiCadu kresli spoje na F.Cu a exportuj znovu."].filter(Boolean).join(" · ")
        : "chybí – potřebná pro oboustrannou desku",
      both: !!f.back && !dbl });
  }
  rows.push({ key: "outline", label: "Obrys", files: fr(f.outline, "outline"), upload: "outline",
    state: f.outline ? "ok" : "warn", note: f.outline ? "" : "chybí – deska se nevyřízne a neznáme její rozměr" });
  rows.push({ key: "pth", label: "Vrtání PTH", files: pth.map((d) => ({ name: d.name, role: jbDrillKind(d) === "mixed" ? "drill:mixed" : "drill:pth", mixed: jbDrillKind(d) === "mixed" })),
    upload: "pth", state: pth.length ? "ok" : "opt", note: pth.length ? "" : "chybí (volitelné) – deska nemá pokovené díry?" });
  // JQ-10: only a PTH file uploaded (finding npth_missing, info) -> the row says it and offers "nahrát NPTH"
  const pthOnly = !npth.length && (Array.isArray(b && b.checks) ? b.checks : []).some((c) => c && c.code === "npth_missing");
  rows.push({ key: "npth", label: "Vrtání NPTH", files: npth.map((d) => ({ name: d.name, role: "drill:npth" })),
    upload: "npth", state: npth.length ? "ok" : "opt", upLabel: pthOnly ? "nahrát NPTH" : "",
    note: npth.length ? "" : (pth.some((d) => jbDrillKind(d) === "mixed") ? "v jednom souboru s PTH"
      : pthOnly ? "nahrán jen PTH – montážní díry se nevyvrtají; má-li je deska, nahraj *-NPTH.drl" : "chybí (volitelné) – jen pro montážní díry") });
  if (!dbl && !f.back) rows.push({ key: "back", label: "Zadní měď", files: [], upload: "back", state: "opt", note: "jen pro oboustranné desky", minor: true });
  // V4-03: a file that is there but unusable (empty / unreadable / wrong layer …) is not a green ✓
  const errs = jbChecks(b).filter((c) => c.level === "error");
  for (const r of rows) {
    if (r.state !== "ok" || !r.files.length) continue;
    const pre = r.key === "pth" || r.key === "npth" ? "drill_" : r.key + "_";
    const e = errs.find((c) => String(c.code || "").startsWith(pre));
    if (e && (pre !== "drill_" || r.key === "pth" || !rows.some((x) => x.key === "pth" && x.files.length))) {
      r.state = "fix";
      r.note = /_empty$/.test(e.code) ? "soubor je prázdný – v KiCadu zkontroluj, že je vrstva při exportu zaškrtnutá" : "soubor má chybu – podrobnosti níže";
    }
  }
  return rows;
}
// findings of the input check run after import (pcbcam.validate.check_inputs); the checklist rows
// already say what is missing – also the "PTH only" information (JQ-10: the NPTH row offers the upload)
const JB_CHECK_SKIP = new Set(["outline_missing", "board_size", "origin_shifted", "npth_missing"]);
const JB_CHECK_INFO = new Set(["npth_missing"]);
function jbChecks(b) {
  return (Array.isArray(b && b.checks) ? b.checks : []).filter((c) => c && c.message && !JB_CHECK_SKIP.has(c.code))
    .map((c) => (JB_CHECK_INFO.has(c.code) && c.level === "warning" ? Object.assign({}, c, { level: "info" }) : c));
}
// miss (a file is missing) > fix (a file / finding must be fixed) > warn (check it) > ok
function jbBoardState(j, b) {
  const rows = jbChecklist(j, b), checks = jbChecks(b);
  if (rows.some((r) => r.state === "miss")) return "miss";
  if (rows.some((r) => r.state === "fix") || checks.some((c) => c.level === "error")) return "fix";
  if (rows.some((r) => r.state === "warn") || checks.some((c) => c.level === "warning")) return "warn";
  return "ok";
}
// first thing to fix on a board, in words ("chybí přední měď", "Obrys desky není uzavřený …")
function jbBoardIssue(j, b) {
  const rows = jbChecklist(j, b);
  const miss = rows.find((r) => r.state === "miss");
  if (miss) return `chybí ${miss.label.toLowerCase()}`;
  const fix = rows.find((r) => r.state === "fix");
  if (fix) return fix.note || fix.label;
  const err = jbChecks(b).find((c) => c.level === "error");
  if (err) return err.message;
  const warn = rows.find((r) => r.state === "warn");
  if (warn) return `${warn.label.toLowerCase()} ${warn.note || ""}`.trim();
  const w = jbChecks(b).find((c) => c.level === "warning");
  return w ? w.message : "";
}

function jbRenderBoards(j) {
  const boards = jbDesigns(j);
  const host = $("boards");
  for (const [id, c] of JB.cards) if (!boards.some((b) => b.id === id)) { c.card.remove(); JB.cards.delete(id); }
  boards.forEach((b, i) => {
    let c = JB.cards.get(b.id);
    if (!c) { c = jbBuildCard(j, b); JB.cards.set(b.id, c); }
    c.num.textContent = String(i + 1);
    c.num.classList.toggle("hidden", boards.length < 2);
    jbFillCount(c, j, b);
    const sig = JSON.stringify([jbBoardSig(b), b.problems, b.checks, !!j.double_sided, j.status === "generating"]);
    if (c.sig !== sig) {
      c.sig = sig;
      c.board = b;
      c.name.textContent = b.name || `Deska ${i + 1}`;
      c.size.textContent = jbSizeText(b) || "rozměr neznámý";
      c.size.className = "chip plain " + (jbSizeText(b) ? "info" : "off");
      c.prev.setSize(jbSizeText(b));
      c.prev.setUrlBuilder((layers, o) => jbPreviewUrl(j.id, b, layers, !!o.mirror_back));
      jbFillChecklist(c, j, b);
      const probs = (b.problems || []).map((p) => (typeof p === "string" ? { level: "warning", message: p } : p));
      const allProbs = probs.concat(jbChecks(b));
      c.problems.replaceChildren(...noteItems(allProbs));
      // V8a-06: a validation error is fixed with a new KiCad export – offer it right at the error (JQ-06)
      if (allProbs.some((p) => p && p.level === "error") && j.status !== "generating")
        c.problems.append(el("li", { class: "jb-fixexport" }, el("button", { type: "button", class: "btn sm", onclick: () => jbReplaceExport(b.id) }, icon("upload"), "Nahrát opravený export")));
    }
    c.del.disabled = boards.length <= 1;
    c.repl.classList.toggle("hidden", j.status === "generating");
    c.del.title = boards.length <= 1 ? "Poslední desku nejde odebrat – smaž celý job."
      : jbPieces(b) > 1 ? "Odebrat desku i všechny její kopie z jobu" : "Odebrat desku z jobu";
    host.append(c.card);
  });
}
function jbBuildCard(j, b) {
  const c = { board: b };
  c.num = el("span", { class: "le-num-badge" });
  c.name = el("b", { class: "jb-name" });
  c.size = el("span", { class: "chip plain info" });
  const ren = el("button", { type: "button", class: "btn ghost icon-btn sm", title: "Přejmenovat desku", "aria-label": "Přejmenovat desku" }, icon("edit"));
  c.del = el("button", { type: "button", class: "btn ghost sm danger" }, icon("trash"), el("span", { class: "jb-del-t", text: "Odebrat" }));
  ren.onclick = () => jbRename(c);
  c.repl = jbReplaceMenu(c);
  c.del.onclick = () => jbRemoveBoard(c.board);
  // number of pieces of this design: [−] N [+]
  const minus = el("button", { type: "button", class: "btn sm jb-cnt-b", "aria-label": "O kus méně", title: "O kus méně" }, "−");
  const plus = el("button", { type: "button", class: "btn sm jb-cnt-b", "aria-label": "O kus víc", title: "O kus víc" }, "+");
  // KA-01: type=text (type=number rejects "2," / spaces in some browsers and its spinner duplicates [−] [+])
  c.cntIn = el("input", { type: "text", class: "jb-cnt-in", inputmode: "numeric", autocomplete: "off", maxlength: "4",
    "aria-label": `Počet kusů desky ${b.name}` });
  c.cntNote = el("span", { class: "hint jb-cnt-note" });
  c.cntMsg = el("div", { class: "hint jb-cnt-msg hidden" });
  minus.onclick = () => jbSetCount(c, jbPieces(c.board) - 1);
  plus.onclick = () => jbSetCount(c, jbPieces(c.board) + 1);
  c.cntIn.addEventListener("change", () => {
    const n = jbCountOf(c.cntIn.value);
    // V6-03: "abc" / "2,5" / "60" stay in the field with a message (no silent jump back)
    if (!Number.isFinite(n) || n < 1 || n > 50) { jbCountInvalid(c, "Počet kusů: celé číslo 1–50."); return; }
    jbCountInvalid(c, "");
    jbSetCount(c, n);
  });
  c.cntIn.addEventListener("blur", () => {
    if (c.cntIn.getAttribute("aria-invalid") !== "true") return;
    const bad = c.cntIn.value.trim(), n = jbPieces(c.board);
    c.cntIn.value = String(n);
    jbCountInvalid(c, `„${bad}“ není platný počet – vráceno na ${n}.`, false);
  });
  c.cntIn.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); c.cntIn.blur(); } });
  c.cntIn.addEventListener("input", () => { if (c.cntNoteMsg && c.cntIn.getAttribute("aria-invalid") !== "true") jbCountInvalid(c, ""); });
  c.cntMinus = minus; c.cntPlus = plus;
  c.count = el("div", { class: "jb-count", title: "Kolik stejných desek se vyfrézuje z jednoho cuprextitu" },
    el("span", { class: "jb-cnt-l", text: "Počet kusů" }), minus, c.cntIn, plus, c.cntNote);
  const hasBack = jbHasBack(b);
  c.prev = cwPreview({
    url: (layers, o) => jbPreviewUrl(j.id, c.board, layers, !!o.mirror_back),
    layers: [
      { key: "outline", label: "Obrys", on: true, cls: "l-outline" },
      { key: "front", label: "Přední měď", on: true, cls: "l-front" },
      { key: "back", label: "Zadní měď", on: !jbFiles(b).front && hasBack, cls: "l-back" },
      { key: "drills", label: "Díry", on: true, cls: "l-drill" },
    ],
    toggles: [{ key: "mirror_back", label: "Pohled zespodu", on: false }],
    size: jbSizeText(b), alt: `Náhled desky ${b.name}`, height: "300px",
  });
  c.list = el("ul", { class: "jb-check", "aria-label": "Soubory desky" });
  c.problems = el("ul", { class: "warnings jb-missing" });
  c.card = el("div", { class: "jb-card" },
    el("div", { class: "jb-head" }, c.num, c.name, c.size, el("span", { class: "spacer" }), c.count, c.repl, ren, c.del),
    c.cntMsg,
    el("div", { class: "jb-body" },
      el("div", { class: "jb-roles" }, c.list, c.problems),
      el("div", { class: "jb-prev" }, c.prev.el)));
  return c;
}
// JQ-06: "Nahradit novým exportem…" – a new KiCad export (ZIP / folder / files) replaces the files of this
// board (POST /boards mode=replace, JQ-05); count of pieces, placement and settings stay
function jbReplaceMenu(c) {
  const pick = (text, attrs) => {
    const inp = el("input", Object.assign({ type: "file", class: "vh" }, attrs));
    inp.addEventListener("change", () => {
      const skipped = attrs.webkitdirectory !== undefined ? [] : null;
      const files = jbCleanFiles(jbFilesFromInput(inp), skipped);
      inp.value = "";
      menu.open = false;
      if (!files.length && !(skipped && skipped.length)) return;
      JB.open.src = true;
      jbAddFiles(files, skipped || [], { mode: "replace", target: c.board.id });
    });
    return el("label", { class: "btn ghost sm" }, text, inp);
  };
  const menu = el("details", { class: "jb-dlmenu jb-replmenu" },
    // the full label in the tooltip / aria-label: the card header has little room (count, rename, remove)
    el("summary", { class: "btn ghost sm", "aria-label": "Nahradit novým exportem…",
      title: "Nahradit novým exportem… – soubory desky z nového exportu KiCadu; počet kusů, umístění a nastavení zůstanou" },
      icon("upload"), el("span", { class: "jb-del-t", text: "Nahradit…" })),
    el("div", { class: "jb-dlmenu-list" },
      pick("ZIP", { accept: ".zip,application/zip" }),
      pick("Složka", { multiple: "", webkitdirectory: "", directory: "" }),
      pick("Soubory", { multiple: "", accept: "" + $("src-files").accept })));
  return menu;
}
// JQ-06 (app.js renderJobError: "Nahrát opravený export"): open step 1 and the replace menu of the board
// (boardId, else the first board with a problem / the first one)
function jbReplaceExport(boardId) {
  const j = currentJob;
  if (!j || j.type !== "pcb") return;
  const boards = jbDesigns(j);
  const b = boards.find((x) => x.id === boardId) || boards.find((x) => ["miss", "fix"].includes(jbBoardState(j, x))) || boards[0];
  const c = b && JB.cards.get(b.id);
  jbGoStep("src");
  if (c && c.repl) { c.repl.open = true; c.card.scrollIntoView({ block: "nearest" }); c.repl.querySelector("summary").focus({ preventScroll: true }); }
}
const JB_CK_ICON = { ok: "✓", miss: "!", fix: "!", warn: "!", opt: "–", info: "i" };
const JB_UPLOAD_ACCEPT = { front: ".gbr,.ger,.gtl,.gbl,.pho,.art", back: ".gbr,.ger,.gbl,.gtl,.pho,.art", outline: ".gbr,.ger,.gko,.gm1,.gml,.gm",
  pth: ".drl,.xln,.exc,.txt", npth: ".drl,.xln,.exc,.txt" };
function jbFillChecklist(c, j, b) {
  const busy = j.status === "generating";
  c.list.replaceChildren(...jbChecklist(j, b).map((r) => {
    const st = el("span", { class: "ck-ic", "aria-hidden": "true", text: JB_CK_ICON[r.state] });
    const files = r.files.map((x) => {
      const sel = el("select", { class: "ck-role", "aria-label": `Role souboru ${x.name}`, title: "Soubor se rozpoznal špatně? Změň jeho roli." });
      for (const [v, t] of JB_ROLES) sel.append(new Option(t, v));
      if (x.mixed) sel.append(new Option("Vrtání PTH + NPTH", "drill:mixed"));
      sel.value = x.role;
      sel.disabled = busy;
      sel.onchange = async () => {
        const v = sel.value;
        sel.disabled = true;
        try { jbApply(jbUnwrap(await jbPost(`/boards/${encodeURIComponent(b.id)}/roles`, { assignments: [jbAssignment(x.name, v)] }))); }
        catch (e) { sel.value = x.role; sel.disabled = false; showBanner("Změna role: " + e.message, "alarm", "roles"); }
      };
      return el("div", { class: "ck-file" }, el("span", { class: "mono ck-fn", title: x.name, text: x.name.split("/").pop() + (x.mixed ? " (PTH + NPTH)" : "") }), sel);
    });
    const note = el("span", { class: "ck-note", text: r.note || "" });
    // replace / add just this file
    const inp = el("input", { type: "file", class: "vh", accept: JB_UPLOAD_ACCEPT[r.upload] });
    const upLab = el("label", { class: "btn ghost sm ck-up" + (busy ? " disabled" : "") }, r.files.length ? "změnit" : (r.upLabel || "nahrát"), inp);
    inp.disabled = busy;
    inp.addEventListener("change", async () => {
      const file = inp.files && inp.files[0];
      inp.value = ""; // the same file can be picked again
      if (!file) return;
      note.textContent = `nahrávám ${file.name}…`;
      row.classList.add("busy");
      try {
        const job = await jbUploadBoardFile(j.id, b.id, r.upload, file, (p) => { note.textContent = `nahrávám ${file.name}… ${Math.round(p * 100)} %`; });
        if (job && job.id) jbApply(job); else loadJob(j.id);
      } catch (e) {
        row.classList.remove("busy");
        row.classList.add("err");
        note.textContent = "✗ " + jbUploadError(e);
      }
    });
    const acts = [upLab];
    if (r.both) {
      // one click to the double-sided mode (step 4); the stock size (step 3) places the pins
      const both = el("button", { type: "button", class: "btn sm ck-both", title: "Zapne oboustrannou desku (krok 4): dva programy, horní a spodní strana" }, "Frézovat obě strany");
      both.disabled = busy;
      both.onclick = () => { both.disabled = true; jbEnableDouble(); };
      acts.unshift(both);
    }
    const row = el("li", { class: `ck ck-${r.state}` + (r.minor ? " ck-minor" : "") }, st,
      el("div", { class: "ck-main" }, el("b", { class: "ck-label", text: r.label }), ...files, note),
      el("div", { class: "ck-act" }, ...acts));
    return row;
  }));
}
function jbFillCount(c, j, b) {
  const n = jbPieces(b);
  c.board = b;
  const busy = j.status === "generating" || c.cntBusy;
  if (document.activeElement !== c.cntIn && c.cntIn.getAttribute("aria-invalid") !== "true") c.cntIn.value = String(n);
  c.cntIn.disabled = busy;
  c.cntMinus.disabled = busy || n <= 1;
  c.cntPlus.disabled = busy || n >= 50;
  c.cntNote.textContent = n > 1 ? `+ ${n - 1} ${jbPlural(n - 1, "kopie", "kopie", "kopií")}` : "";
  const stock = j.stock && j.stock.w > 0 && j.stock.h > 0;
  const stockSig = JSON.stringify(j.stock || null);
  if (c.cntErr && c.cntErrStock !== undefined && c.cntErrStock !== stockSig) c.cntErr = ""; // stale after a stock change
  const msg = c.cntErr || c.cntNoteMsg || c.cntInfo || (n > 1 && !stock ? "Vyber rozměr cuprextitu v kroku 3 – kopie se pak rozmístí automaticky." : "");
  c.cntMsg.textContent = msg;
  c.cntMsg.classList.toggle("hidden", !msg);
  c.cntMsg.classList.toggle("bad", !!(c.cntErr || c.cntNoteMsg));
}
// V6-03: message under the count ({text, invalid}); jbFillCount shows it (an error from the server wins)
function jbCountInvalid(c, text, invalid = !!text) {
  if (invalid) c.cntIn.setAttribute("aria-invalid", "true"); else c.cntIn.removeAttribute("aria-invalid");
  c.cntNoteMsg = text || "";
  // V7-03: the "vráceno na N" note goes away by itself
  clearTimeout(c.cntNoteT);
  if (text && !invalid) c.cntNoteT = setTimeout(() => { if (c.cntNoteMsg === text) jbCountInvalid(c, ""); }, 8000);
  if (currentJob) jbFillCount(c, currentJob, c.board);
}
// "3" -> 3; "2,5" / "abc" / "" -> NaN
function jbCountOf(v) { const n = jbNum().parse(v); return Number.isInteger(n) ? n : NaN; }
async function jbSetCount(c, n) {
  const b = c.board;
  if (!b || !Number.isFinite(n)) { if (currentJob) jbFillCount(c, currentJob, b); return; }
  n = Math.min(50, Math.max(1, n));
  if (n === jbPieces(b) || c.cntBusy) { if (currentJob) jbFillCount(c, currentJob, b); return; }
  c.cntBusy = true; c.cntErr = ""; c.cntInfo = "";
  // V7-03: a new count (−/+ or a valid number) ends the "není platný počet" message
  c.cntNoteMsg = ""; c.cntIn.removeAttribute("aria-invalid");
  if (currentJob) jbFillCount(c, currentJob, b);
  try {
    const r = await jbPost(`/boards/${encodeURIComponent(b.id)}/copies`, { count: n });
    if (r && r.fits === false) {
      const st = (jbUnwrap(r) || {}).stock;
      const ov = (r.overflow || []).length;
      c.cntErr = `Všechny kusy se na cuprextit${jbStockText(st) ? " " + jbStockText(st) : ""} nevejdou${ov ? ` (${ov} ${ov === 1 ? "deska leží" : ov < 5 ? "desky leží" : "desek leží"} vpravo mimo něj)` : ""} – v kroku 3 zvětši rozměr nebo kusy uber.`;
      c.cntErrStock = JSON.stringify((jbUnwrap(r) || {}).stock || null);
    }
    // V6-07: new copies go into free space; only when they do not fit there everything is re-arranged
    if (r && r.rearranged && r.fits !== false) c.cntInfo = "Nové kopie se vedle rozmístěných desek nevešly – všechny desky se rozmístily znovu (krok 3).";
    if (n > 1) JB.open.layout = true; // show where the copies went
    c.cntBusy = false;
    jbApply(jbUnwrap(r));
  } catch (e) {
    c.cntBusy = false;
    c.cntErr = "Počet kusů: " + e.message;
    if (currentJob) jbFillCount(c, currentJob, b);
  }
}
async function jbRename(c) {
  const b = c.board;
  const name = prompt("Nový název desky:", b.name || "");
  if (name === null) return;
  const n = name.trim();
  if (!n || n === b.name) return;
  try { jbApply(jbUnwrap(await jbPost(`/boards/${encodeURIComponent(b.id)}/rename`, { name: n }))); }
  catch (e) { showBanner("Přejmenování desky: " + e.message, "alarm", "roles"); }
}
async function jbRemoveBoard(b) {
  if (!b) return;
  const n = jbPieces(b) - 1;
  const q = b.copy_of ? `Odebrat kopii „${b.name}“? (Ubere jeden kus, soubory zůstanou u původní desky.)`
    : n > 0 ? `Odebrat desku „${b.name}“ z jobu včetně jejích souborů a ${n} ${jbPlural(n, "kopie", "kopií", "kopií")}?`
    : `Odebrat desku „${b.name}“ z jobu (včetně jejích souborů)?`;
  if (!confirm(q)) return;
  try {
    const r = await api("DELETE", jobUrl(JB.jobId, `/boards/${encodeURIComponent(b.id)}`), {});
    const job = jbUnwrap(r);
    if (job && job.id) jbApply(job); else loadJob(JB.jobId);
  } catch (e) { showBanner("Odebrání desky: " + e.message, "alarm", "roles"); }
}

// ---------------------------------------------------------------- steps: status, summary, open / closed
const JB_STEP_KEYS = ["src", "tools", "layout", "opts", "gen", "send"];
const JB_ST = { stale: ["! na SD starší verze", "tool"], chg: ["! změněno", "tool"], dirty: ["! neuloženo", "tool"], wait: ["čeká na opravu", "off"], ok: ["✓ hotovo", "idle"], miss: ["! chybí", "alarm"], fix: ["! oprav", "alarm"], err: ["! chyba", "alarm"], warn: ["! zkontroluj", "tool"], lock: ["zamčené", "off"], run: ["generuje se…", "run"], opt: ["volitelné", "off"] };
function jbPlural(n, one, few, many) { return n === 1 ? one : n >= 2 && n <= 4 ? few : many; }
function jbToolName(role) {
  const s = document.querySelector(`[data-tool-role="${role}"]`);
  const t = s && s.value && library && library.tools.find((x) => x.id === s.value);
  return t ? (Number.isInteger(t.number) ? `T${t.number} ${t.name}` : t.name) : "";
}
// why "Vygenerovat" cannot run now: {step, text} or null (the button is disabled and says why)
function jbGenBlock(j, st, ctx) {
  if (j.stock_problem) return { step: "layout", text: String(j.stock_problem) };
  if (st.src === "miss" || st.src === "fix") {
    const b = ctx.boards.find((x) => { const s = jbBoardState(j, x); return s === "miss" || s === "fix"; });
    const issue = b ? jbBoardIssue(j, b) : "";
    return { step: "src", text: `Nejdřív oprav krok 1 (Podklady)${b && ctx.boards.length > 1 ? ` – deska ${b.name}` : ""}${issue ? `: ${issue}` : "."}` };
  }
  if (st.tools === "miss") return { step: "tools", text: "Nejdřív v kroku 2 zaškrtni aspoň jeden vrták, který máš." };
  if (ctx.layoutDirty) return { step: "layout", text: "Rozmístění není uložené – oprav ho v kroku 3." };
  if (j.double_sided && !ctx.stock) return { step: "opts", text: "Oboustranná deska: nejdřív vyber rozměr cuprextitu (krok 4 nebo 3) – podle něj se umístí zarovnávací kolíky." };
  if (st.opts === "miss") return { step: "opts", text: "Nejdřív dokonči krok 4 (Možnosti) – oboustranná deska potřebuje zadní měď u každé desky." };
  // JA-08: the concrete finding ("Deska blink přečnívá cuprextit vpravo o 8 mm.") + "Přejít na krok 3"
  if (ctx.layoutErr) return { step: "layout", text: `Oprav rozmístění (krok 3): ${ctx.layoutIssue || "desky se překrývají nebo leží mimo cuprextit."}` };
  return null;
}
// steps where the findings of the last failed generation are fixed (app.js fixPlace / fixPlaceOfText): Set
function jbGenFailPlaces(j) {
  const out = new Set();
  const err = j && j.status === "error" ? j.error : null;
  if (!err || typeof err !== "object") return out;
  if (err.code === "validation" && Array.isArray(err.messages)) {
    for (const it of err.messages) {
      if (it && typeof it === "object" && it.level === "error" && typeof fixPlace === "function") out.add(fixPlace(it.code));
    }
  } else if (err.code === "pcbcam" && typeof fixPlaceOfText === "function") {
    const p = fixPlaceOfText(String(err.message || "").split("\n")[0]);
    if (p) out.add(p);
  }
  return out;
}
function jbGoStep(k) {
  JB.open[k] = true;
  if (currentJob) jbSteps(currentJob);
  const card = $("ps-" + k);
  if (card) {
    const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    card.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
    $(`ps-${k}-head`).focus({ preventScroll: true });
  }
}
function jbSteps(j) {
  const all = jbBoards(j) || [];
  const boards = jbDesigns(j);
  const has = jbHasInputs(j);
  const bStates = boards.map((b) => jbBoardState(j, b));
  const srcState = !boards.length ? (has ? "ok" : "miss")
    : ["miss", "fix", "warn"].find((x) => bStates.includes(x)) || "ok";
  const gen = j.status === "generating";
  const stock = j.stock && j.stock.w > 0 && j.stock.h > 0;
  // JA-08: layout errors in words – the editor's live check (local placement), else the server's messages
  const leIssues = JB.layout && typeof JB.layout.issues === "function" && JB.jobId === j.id ? JB.layout.issues() : [];
  const srvErr = (j.layout_messages || []).filter((m) => m && m.level === "error");
  const layoutErr = leIssues.length > 0 || srvErr.length > 0;
  const layoutIssue = leIssues[0] || (srvErr[0] && String(srvErr[0].message || "")) || "";
  const sent = (j.uploads || []).some((u) => u.status === "done");
  // the G-code was generated with other tools / drills / options (or a change is being saved)
  const outdated = !!(j.ready && j.outdated);
  const changed = new Set(outdated && Array.isArray(j.outdated_by) ? j.outdated_by : []);
  // the layout editor has a change that is not saved (failed / pending save; ER-05 hook of layout-editor.js)
  const layoutDirty = !!(JB.layout && typeof JB.layout.isDirty === "function" && JB.layout.isDirty());
  const st = {}, sum = {};
  // 1 sources
  if (!boards.length && !has) { st.src = ""; sum.src = "Nahraj Gerbery a vrtání z KiCadu (ZIP, složka nebo soubory)."; }
  else {
    st.src = srcState;
    const nFiles = boards.reduce((a, b) => a + jbFileRows(b).length, 0);
    const names = boards.map((b) => b.name).join(", ");
    sum.src = boards.length === 1
      ? [names, jbSizeText(boards[0]), `${nFiles} ${jbPlural(nFiles, "soubor", "soubory", "souborů")}`,
        all.length > 1 ? `${all.length} ${jbPlural(all.length, "kus", "kusy", "kusů")}` : ""].filter(Boolean).join(" · ")
      : `${jbCountText(j)}: ${names}`;
    const bi = bStates.findIndex((x) => x === srcState);
    const issue = srcState !== "ok" && bi >= 0 ? jbBoardIssue(j, boards[bi]) : "";
    const short = issue.length > 90 ? issue.slice(0, 88) + "…" : issue;
    if (srcState === "miss" || srcState === "fix") sum.src = (short ? short[0].toUpperCase() + short.slice(1) : "Oprav soubory") + " – " + sum.src;
    else if (srcState === "warn") sum.src = "Zkontroluj: " + short + " – " + sum.src;
  }
  const unlocked = has;
  // 2 drills & tools
  const sizes = j.drill_sizes || [];
  if (!unlocked) { st.tools = "lock"; sum.tools = "Nejdřív nahraj podklady (krok 1)."; }
  else {
    const chosen = [...document.querySelectorAll("#drill-avail input:checked")].map((c) => jbN(+c.value, 3, "mm"));
    const iso = jbToolName("isolation");
    st.tools = sizes.length && !chosen.length ? "miss" : (changed.has("tools") || changed.has("drills_available")) ? "chg" : "ok";
    sum.tools = [sizes.length ? `${sizes.length} ${jbPlural(sizes.length, "průměr", "průměry", "průměrů")} děr` + (chosen.length ? `, vrtáky ${chosen.join(", ")}` : " – vyber vrtáky") : "bez děr",
      iso ? `izolace ${iso}` : ""].filter(Boolean).join(" · ");
    if (st.tools === "chg") sum.tools = "Změněno od posledního generování – " + sum.tools;
  }
  // 3 layout
  const multi = all.length > 1;
  if (!unlocked || !boards.length) { st.layout = "lock"; sum.layout = "Nejdřív nahraj podklady (krok 1)."; }
  else if (multi || j.double_sided) {
    st.layout = layoutErr ? "fix" : !stock ? "warn" : "ok";
    sum.layout = stock ? (layoutErr ? `${layoutIssue || "Desky se překrývají nebo leží mimo cuprextit."} · ` : "") + `${jbCountText(j)} na ${jbStockLabel(j)}`
      : `Nastav rozměr cuprextitu a rozmísti ${multi ? "desky" : "desku"}.`;
  } else {
    st.layout = layoutErr ? "fix" : "ok";
    const sz = jbSizeText(boards[0]);
    sum.layout = (layoutErr && layoutIssue ? `${layoutIssue} · ` : "") + `1 deska${sz ? ", " + sz : ""}` + (stock ? ` · na ${jbStockLabel(j)} · work origin v rohu cuprextitu` : " · work origin v levém dolním rohu desky");
  }
  if (j.stock_problem && st.layout !== "lock") { st.layout = "fix"; sum.layout = `${j.stock_problem} · ${sum.layout}`; }
  if (layoutDirty && st.layout !== "lock") {
    const le = typeof JB.layout.lastError === "function" ? JB.layout.lastError() : "";
    st.layout = "dirty";
    sum.layout = "Rozmístění není uložené" + (le ? ` – ✗ ${le}` : "") + " · " + sum.layout;
  }
  // N-08: the last generation failed with a finding fixed in step 2 / 3 / 4 -> "! oprav" there
  const failAt = jbGenFailPlaces(j);
  const FAIL_SUM = { tools: "Generování selhalo – oprav nástroje", layout: "Generování selhalo – oprav rozmístění", opts: "Generování selhalo – oprav možnosti" };
  // V3-04: also step 1 (KiCad export) when the failed generation points there ("Otevřít krok 1")
  if (failAt.has("src") && st.src && st.src !== "miss" && st.src !== "fix") { st.src = "fix"; sum.src = "Generování selhalo – oprav podklady · " + sum.src; }
  for (const k of ["tools", "layout"]) if (failAt.has(k) && st[k] !== "lock" && st[k] !== "dirty") { st[k] = "fix"; sum[k] = FAIL_SUM[k] + " · " + sum[k]; }
  // 4 options
  if (!unlocked) { st.opts = "lock"; sum.opts = "Nejdřív nahraj podklady (krok 1)."; }
  else {
    const dblBlocked = j.double_sided && (!boards.every(jbHasBack) || !stock);
    st.opts = dblBlocked ? "miss" : changed.has("options") ? "chg" : "ok";
    sum.opts = [j.double_sided ? `Oboustranná (překlopit ${j.flip_axis === "y" ? "odspodu nahoru" : "zleva doprava"})` : "Jednostranná",
      $("opt-m118").checked ? "M118 zprávy" : "", $("opt-autoext").checked ? "Auto Ext. Out" : ""].filter(Boolean).join(" · ");
    if (st.opts === "chg") sum.opts = "Změněno od posledního generování – " + sum.opts;
    if (failAt.has("opts") && st.opts !== "miss") { st.opts = "fix"; sum.opts = FAIL_SUM.opts + " · " + sum.opts; }
  }
  // 5 generate: blocked while an earlier step is not finished (it would only fail after a while)
  const block = unlocked && !gen ? jbGenBlock(j, st, { boards, stock, layoutErr, layoutIssue, layoutDirty }) : null;
  if (!unlocked) { st.gen = "lock"; sum.gen = "Nejdřív nahraj podklady (krok 1)."; }
  else if (gen) { st.gen = "run"; sum.gen = +j.generate_duration_s > 0 ? `Generuji G-code… (minule ${jbRunDur(j.generate_duration_s)})` : "Generuji G-code… (obvykle 10–30 s)"; }
  else if (j.ready && outdated) {
    st.gen = "warn";
    const where = [st.tools === "chg" ? "2" : "", st.opts === "chg" ? "4" : ""].filter(Boolean);
    sum.gen = `Nastavení${where.length ? ` v kroku ${where.join(" a ")}` : ""} se změnilo – vygeneruj znovu.`;
  }
  else if (j.ready) {
    st.gen = "ok";
    const outs = jbOutputs(j) || [];
    const t = j.stats && j.stats.est_time_s > 0 ? ` · odhad ${jbFmtDur(j.stats.est_time_s)}` : "";
    sum.gen = (outs.length > 1 ? `${outs.length} soubory G-code` : "G-code vygenerován") + (multi ? ` · ${jbCountText(j)}` : "") + t;
  } else if (j.status === "error") { st.gen = block ? "lock" : "err"; sum.gen = block ? block.text : "Generování selhalo – podrobnosti uvnitř."; }
  else if (block) { st.gen = "wait"; sum.gen = block.text; }
  else { st.gen = ""; sum.gen = j.error ? "Vstupy se změnily – vygeneruj znovu." : "Připraveno ke generování."; }
  if (st.gen === "lock" && unlocked) st.gen = "wait"; // still open: the error and the reason stay visible
  // 6 send
  if (!j.ready) { st.send = "lock"; sum.send = "Nejdřív vygeneruj G-code (krok 5)."; }
  else if (outdated) { st.send = "warn"; sum.send = "G-code neodpovídá nastavení – nejdřív ho vygeneruj znovu (krok 5)."; }
  else {
    // V6-01: "hotovo" only when the CURRENT program (all sides) is on the SD – an upload of an older
    // version (generated again since) is not it: the Controller still has the old program selected
    const outs6 = jbOutputs(j) || [];
    const cur = "upload_current" in j ? !!j.upload_current : sent;
    const a = jbLastSend(j, 0);
    const last = outs6.length > 1 ? null : a;
    if (cur) {
      st.send = "ok";
      const l = outs6.length > 1 ? jbLastSend(j, outs6.length - 1) : a;
      sum.send = l ? `Naposledy ${fmtDate(l.ts)} – ${l.remote || l.file}` : "Odesláno.";
    } else if (outs6.length > 1 && a && a.status === "done") {
      st.send = "";
      sum.send = "Strana A odeslána, zbývá B (po otočení desky).";
    } else if (last && last.status !== "done") {
      st.send = "";
      sum.send = last.status === "uploading" ? "Nahrává se…" : `Přenos ${last.remote || last.file} nepotvrzen – zkontroluj v Controlleru.`;
    } else if (j.upload_stale) {
      st.send = "stale";
      sum.send = `Na SD je starší verze (${jbWhen(j.upload_stale.ts)}) – odešli znovu.`;
    } else { st.send = ""; sum.send = "Zatím neodesláno."; }
    jbClearStaleSendMsg(j);
  }
  // which steps are open by default: the first unfinished one + what needs attention
  const auto = {
    src: (st.src !== "ok" && st.src !== "warn") || JB.adding || (!j.ready && !gen),
    tools: st.tools === "chg" || st.tools === "fix" || (unlocked && !j.ready && !gen && st.tools !== "ok" ? true : unlocked && !j.ready && !j.error && j.status === "draft"),
    layout: st.layout === "dirty" || st.layout === "fix" || (unlocked && (multi || !!j.double_sided) && !j.ready)
      || (unlocked && !j.ready && !j.stock_mode && (JB_STOCK.list || []).some((s) => s.status === "active")),
    opts: st.opts === "miss" || st.opts === "chg" || st.opts === "fix",
    gen: unlocked,
    send: !!j.ready && !outdated,
  };
  for (const k of JB_STEP_KEYS) {
    const card = $("ps-" + k), head = $(`ps-${k}-head`);
    const s = st[k] || "";
    const locked = s === "lock";
    const open = !locked && (k in JB.open ? JB.open[k] : auto[k]);
    card.classList.toggle("open", open);
    card.classList.toggle("locked", locked);
    card.dataset.state = s;
    head.setAttribute("aria-expanded", open ? "true" : "false");
    head.setAttribute("aria-disabled", locked ? "true" : "false");
    $(`ps-${k}-sum`).textContent = sum[k] || "";
    $(`ps-${k}-sum`).title = sum[k] || ""; // the summary is clamped to 1–2 lines (size audit C5)
    const badge = JB_ST[s];
    $(`ps-${k}-st`).replaceChildren(...(badge ? [el("span", { class: "chip " + badge[1], text: badge[0] })] : []));
  }
  // generate button: primary until there is a current G-code, then secondary ("Odeslat" is the main action)
  const gb = $("btn-generate"), gt = gb.lastChild;
  if (gt && gt.nodeType === Node.TEXT_NODE) gt.textContent = j.ready || j.error ? "Vygenerovat znovu" : "Vygenerovat G-code";
  gb.disabled = gen || !has || !!block;
  gb.title = block ? block.text : "";
  gb.classList.toggle("primary", !(j.ready && !outdated));
  if (gen) $("gen-state").replaceChildren(el("span", { class: "chip run", text: "Generuji G-code…" }));
  else if (j.ready && outdated) $("gen-state").replaceChildren(el("span", { class: "chip tool", text: "G-code je zastaralý" }));
  else if (j.ready) $("gen-state").replaceChildren(); // the summary above says it
  const gbx = $("gen-block");
  const showBlock = !!block && !j.error;
  if (showBlock) {
    const go = el("button", { type: "button", class: "btn sm" }, `Přejít na krok ${JB_STEP_KEYS.indexOf(block.step) + 1}`);
    go.onclick = () => jbGoStep(block.step);
    gbx.replaceChildren(el("span", { text: block.text }), go);
  } else gbx.replaceChildren();
  gbx.classList.toggle("hidden", !showBlock);
  jbRenderSummary(j, outdated);
  jbLocalizeResult();
  // JA-09: the work-origin sentence follows the state (board / stock), the same one as in step 6
  $("layout-lead").textContent = [multi ? "Rozmísti desky na cuprextit: táhni je myší, nebo zvol „Rozmístit automaticky“." : "",
    jbOriginText(j),
    j.double_sided ? (stock ? "" : "Oboustranná deska: rozměr cuprextitu je nutný – podle něj se umístí zarovnávací kolíky.")
      : !multi && !stock ? "Rozměr cuprextitu je nepovinný – pomůže zkontrolovat, že se deska vejde." : ""].filter(Boolean).join(" ");
  $("layout-lead").append(" ", jbHelpLink("pocatek", JB_ORIGIN_HELP));
  jbGenProgress(j);
  // the "Kopie jobu … vytvořena – G-code se generuje" banner is done once the copy has its G-code
  if (j.cloned_from && j.ready && !gen && j.id === selectedJobId && typeof hideBanner === "function") hideBanner("clone");
}
// ---------------------------------------------------------------- generation progress + end notice (ER-09)
// Step 5 while the job generates: "Generuji G-code… 12 s (minule 18 s)" ticking every second (from the
// server's generate_elapsed_s, so a phone with a wrong clock still counts right) + "Můžeš odejít". A job
// this tab saw generating is watched; when it finishes and the user is elsewhere (another job / page,
// another browser tab) a banner (tag "gen-done": stays until closed or the job is opened, V6-02) with a link to the job says so (+ sound / browser notification
// when the user has switched them on). The end comes from the SSE hook jbOnJobGenerated (app.js) or,
// as a fallback, from polling the watched job every few seconds.
const JB_GEN_WATCH_KEY = "cw-gen-watch";
const JB_GEN = { base: null, timer: null, watch: new Map(), poll: null, banner: "" };
try {
  const w = JSON.parse(sessionStorage.getItem(JB_GEN_WATCH_KEY) || "[]");
  if (Array.isArray(w)) for (const x of w) if (x && typeof x.id === "string") JB_GEN.watch.set(x.id, { name: String(x.name || ""), since: +x.since || Date.now() });
} catch (e) { /* no sessionStorage */ }
function jbGenSaveWatch() {
  try { sessionStorage.setItem(JB_GEN_WATCH_KEY, JSON.stringify([...JB_GEN.watch].map(([id, w]) => ({ id, name: w.name, since: w.since })))); } catch (e) { /* not kept */ }
}
// seconds since "Vygenerovat" of the shown job
function jbGenElapsed() {
  const b = JB_GEN.base;
  return b ? Math.max(0, b.elapsed + (Date.now() - b.at) / 1000) : 0;
}
function jbGenProgress(j) {
  const gen = !!(j && j.status === "generating");
  let box = $("gen-progress");
  if (gen && !box) {
    const row = $("btn-generate") && $("btn-generate").closest(".genrow");
    if (!row) return;
    box = el("div", { id: "gen-progress", class: "jb-genprog" },
      el("div", {}, el("b", { class: "jb-gp-t" }), el("span", { class: "hint jb-gp-prev" })),
      el("div", { class: "hint", text: "Můžeš odejít – až to bude hotové, dám vědět." }));
    row.after(box);
  }
  if (gen) {
    // a new job object (poll / SSE) -> re-base the counter on the server's elapsed time
    if (!JB_GEN.base || JB_GEN.base.obj !== j) {
      const srv = typeof j.generate_elapsed_s === "number" && isFinite(j.generate_elapsed_s) ? j.generate_elapsed_s
        : +j.generate_started > 0 ? Date.now() / 1000 - j.generate_started : null; // older hub: the client clock
      const same = JB_GEN.base && JB_GEN.base.id === j.id;
      JB_GEN.base = { obj: j, id: j.id, at: Date.now(), elapsed: srv !== null ? Math.max(0, srv) : same ? jbGenElapsed() : 0 };
    }
    if (!JB_GEN.watch.has(j.id)) { JB_GEN.watch.set(j.id, { name: j.name || "", since: Date.now() }); jbGenSaveWatch(); }
    jbGenPollArm();
    box.querySelector(".jb-gp-prev").textContent = +j.generate_duration_s > 0 ? ` · minule ${jbRunDur(j.generate_duration_s)}` : " · obvykle 10–30 s";
    jbGenTick();
    if (!JB_GEN.timer) JB_GEN.timer = setInterval(jbGenTick, 1000);
  } else {
    JB_GEN.base = null;
    clearInterval(JB_GEN.timer); JB_GEN.timer = null;
    if (box) box.remove();
    // the user sees the finished job right here: no notice (unless the browser tab is in the background)
    if (j && JB_GEN.watch.has(j.id)) jbGenDone(j.id, j.status, j.name);
  }
  // the notice is done once the user looks at that job (a re-render in the background is not looking)
  if (j && JB_GEN.banner === j.id && jbGenViewing(j.id) && typeof hideBanner === "function") { hideBanner("gen-done"); JB_GEN.banner = ""; }
}
function jbGenTick() {
  const box = $("gen-progress"), j = currentJob;
  if (!box || !j || !JB_GEN.base || j.id !== JB_GEN.base.id || j.status !== "generating") {
    clearInterval(JB_GEN.timer); JB_GEN.timer = null;
    return;
  }
  box.querySelector(".jb-gp-t").textContent = `Generuji G-code… ${jbRunDur(jbGenElapsed())}`;
}
// the job detail of `id` is on screen (Joby page, that job, browser tab visible)
function jbGenViewing(id) {
  const v = $("view-jobs");
  return !document.hidden && !!v && !v.classList.contains("hidden") && typeof selectedJobId !== "undefined" && selectedJobId === id;
}
// a watched generation ended (status ready | error | draft …): notice when the user is elsewhere
function jbGenDone(id, status, name) {
  const w = JB_GEN.watch.get(id);
  if (!w) return;
  JB_GEN.watch.delete(id);
  jbGenSaveWatch();
  if (jbGenViewing(id)) return;
  const label = `„${name || w.name || "job"}“`;
  const ok = status === "ready";
  const text = ok ? `${label}: G-code je hotový.` : `${label}: generování selhalo.`;
  const link = ok ? "Otevřít" : "Zobrazit chybu";
  const href = "#jobs/" + encodeURIComponent(id);
  if (typeof showBanner === "function") {
    showBanner(text, ok ? "done" : "warn", "gen-done");
    const t = $("banner-text");
    if (t) t.append(" ", el("a", { href, class: "jb-gen-link", text: link, onclick: () => { if (typeof hideBanner === "function") hideBanner("gen-done"); } }));
    JB_GEN.banner = id;
  }
  // sound only once the user has switched it on (Zapnout upozornění) – never creates the audio context here
  try { if (typeof audioCtx !== "undefined" && audioCtx && audioCtx.state === "running" && typeof beep === "function") beep(SOUNDS[ok ? "done" : "warn"]); } catch (e) { /* no sound */ }
  if (document.hidden && "Notification" in window && Notification.permission === "granted") {
    try {
      const n = new Notification(ok ? "G-code je hotový" : "Generování selhalo", { body: `${name || w.name || "Job"} – ${link.toLowerCase()} v hubu`, tag: "carvera-gen-" + id });
      n.onclick = () => { window.focus(); location.hash = href; n.close(); };
    } catch (e) { /* some browsers need a service worker; the banner is there */ }
  }
}
// SSE "job_generated" {job_id, name, status} (app.js hook)
function jbOnJobGenerated(ev) {
  if (!ev || !ev.job_id || !JB_GEN.watch.has(ev.job_id)) return;
  if (jbGenViewing(ev.job_id)) return; // the detail reloads and jbGenProgress ends the watch
  jbGenDone(ev.job_id, ev.status, ev.name);
}
// fallback without the SSE hook / after a missed event: ask for the watched jobs that are not on screen
function jbGenPollArm() {
  if (JB_GEN.poll || !JB_GEN.watch.size) return;
  JB_GEN.poll = setInterval(jbGenPoll, 3000);
}
async function jbGenPoll() {
  if (!JB_GEN.watch.size) { clearInterval(JB_GEN.poll); JB_GEN.poll = null; return; }
  if (JB_GEN.polling || typeof api !== "function") return;
  JB_GEN.polling = true;
  try {
    for (const [id, w] of [...JB_GEN.watch]) {
      if (jbGenViewing(id)) continue; // loadJob polls the shown job
      if (Date.now() - w.since > 15 * 60 * 1000) { JB_GEN.watch.delete(id); jbGenSaveWatch(); continue; } // > pcb2gcode limit
      try {
        const j = await api("GET", jobUrl(id));
        if (j && j.status !== "generating") jbGenDone(id, j.status, j.name);
      } catch (e) {
        if (e && (e.status === 404 || e.status === 400)) { JB_GEN.watch.delete(id); jbGenSaveWatch(); }
      }
    }
  } finally { JB_GEN.polling = false; }
}
if (JB_GEN.watch.size) setTimeout(jbGenPollArm, 0); // watched before a reload of the page

// called by the layout editor when its unsaved state changes (window.jbOnLayoutDirty?.())
function jbOnLayoutDirty() {
  if (currentJob && currentJob.id === JB.jobId && currentJob.type === "pcb") jbSteps(currentJob);
}
function jbToggleStep(k) {
  const card = $("ps-" + k);
  if (card.classList.contains("locked")) return;
  JB.open[k] = !card.classList.contains("open");
  if (currentJob) jbSteps(currentJob);
}

// ---------------------------------------------------------------- double-sided
function jbRenderDouble(j) {
  const boards = jbDesigns(j);
  const anyBack = boards.some(jbHasBack);
  const allBack = boards.length && boards.every(jbHasBack);
  const stock = j.stock && j.stock.w > 0 && j.stock.h > 0;
  const cb = $("opt-double"), sel = $("opt-flip");
  const on = !!j.double_sided;
  if (document.activeElement !== cb) cb.checked = on;
  if (document.activeElement !== sel) sel.value = j.flip_axis === "y" ? "y" : "x";
  const noBack = boards.filter((b) => !jbHasBack(b)).map((b) => b.name);
  // missing back copper: the option cannot be switched on; the stock size is needed only when it is on
  const blocked = !anyBack ? "Žádná deska nemá zadní měď (B_Cu) – nahraj ji, nebo souboru přiřaď roli Zadní měď."
    : !allBack ? `Oboustranná deska potřebuje zadní měď (B_Cu) u každé desky – chybí u: ${noBack.join(", ")}.` : "";
  // JA-07: the option stays clickable – what is missing is said right here (the stock size can be picked here)
  const needStock = on && !blocked && !stock
    ? "Oboustranná deska potřebuje rozměr cuprextitu – podle něj se umístí zarovnávací kolíky. Vyber ho tady:" : "";
  cb.disabled = j.status === "generating";
  sel.disabled = !on;
  const hint = $("double-hint");
  hint.textContent = blocked || needStock;
  hint.classList.toggle("bad", !!(blocked || needStock) && on);
  $("double-how").classList.toggle("hidden", !on);
  $("double-help").classList.toggle("hidden", !on);
  // "Jak desku překlopíš" + its picture only once the option is on
  $("flip-lab").classList.toggle("hidden", !on);
  $("flip-fig").classList.toggle("hidden", !on);
  const ds = $("double-stock");
  const showStock = !!needStock;
  if (showStock && ds.classList.contains("hidden")) jbDStockReset();
  ds.classList.toggle("hidden", !showStock);
  jbFlipFigure(sel.value);
}
// JA-07: stock size picked in step 4 (same presets as the step 3 editor) -> POST /layout {stock}
function jbDStockReset() {
  const p = $("dstock-preset");
  if (!p.options.length) {
    p.append(new Option("– vyber –", ""));
    for (const [w, h] of (typeof LE_PRESETS !== "undefined" ? LE_PRESETS : [])) p.append(new Option(typeof lePresetLabel === "function" ? lePresetLabel(w, h) : `${w} × ${h}\u00a0mm`, `${w}x${h}`));
    p.append(new Option("Vlastní…", "custom"));
  }
  p.value = "";
  for (const id of ["dstock-wl", "dstock-hl", "dstock-apply"]) $(id).classList.add("hidden");
  jbDStockErr("");
}
function jbDStockErr(t) { const e = $("dstock-err"); e.textContent = t || ""; e.classList.toggle("hidden", !t); }
async function jbDStockSet(w, h) {
  const lo = typeof LE_STOCK_MIN !== "undefined" ? LE_STOCK_MIN : 1, hi = typeof LE_STOCK_MAX !== "undefined" ? LE_STOCK_MAX : 1000;
  if (!(w >= lo && w <= hi && h >= lo && h <= hi)) { jbDStockErr(`Šířka i výška cuprextitu: ${lo} až ${jbN(hi, 0, "mm")} (desetinná čárka i tečka).`); return; }
  jbDStockErr("");
  const p = $("dstock-preset");
  p.disabled = true;
  try { jbApply(jbUnwrap(await jbPost("/layout", { stock: { w, h } }))); }
  catch (e) { jbDStockErr("Rozměr cuprextitu: " + e.message); }
  finally { p.disabled = false; }
}
function jbDStockInit() {
  const p = $("dstock-preset");
  p.addEventListener("change", () => {
    const v = p.value, custom = v === "custom";
    for (const id of ["dstock-wl", "dstock-hl", "dstock-apply"]) $(id).classList.toggle("hidden", !custom);
    if (custom) {
      // prefilled with the default size (160 × 100 mm, landscape) – applied only by "Použít"
      const d = jbDefStock(), fw = $("dstock-w"), fh = $("dstock-h");
      if (!String(fw.value).trim() && !String(fh.value).trim()) { fw.value = String(d.w); fh.value = String(d.h); }
      fw.focus(); return;
    }
    if (v) jbDStockSet(+v.split("x")[0], +v.split("x")[1]);
  });
  const apply = () => jbDStockSet(jbNum().parse($("dstock-w").value), jbNum().parse($("dstock-h").value));
  $("dstock-apply").addEventListener("click", apply);
  for (const id of ["dstock-w", "dstock-h"]) $(id).addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); apply(); } });
}
// JA-01: the small picture next to "Jak desku otočíš" follows the selected way of flipping
function jbFlipFigure(axis) {
  const fig = $("flip-fig");
  if (!fig) return;
  fig.dataset.axis = axis === "y" ? "y" : "x";
  fig.querySelector("title").textContent = axis === "y"
    ? "Strana A: roh ● vlevo dole. Po překlopení odspodu nahoru je roh ● vlevo nahoře."
    : "Strana A: roh ● vlevo dole. Po překlopení zleva doprava je roh ● vpravo dole.";
}
async function jbSetOptions(body) {
  const id = JB.jobId;
  try { jbApply(jbUnwrap(await api("POST", jobUrl(id, "/options"), body))); hideBanner("options"); }
  catch (e) { showBanner("Oboustranná deska: " + e.message, "alarm", "options"); if (id === selectedJobId) loadJob(id); }
}
// called once from app.js (this file loads before app.js, so no DOM / helper access at load time)
function jbInit() {
  for (const k of JB_STEP_KEYS) $(`ps-${k}-head`).addEventListener("click", () => jbToggleStep(k));
  for (const id of ["src-zip", "src-dir", "src-files"]) {
    const inp = $(id);
    inp.addEventListener("change", () => {
      // a folder is pre-filtered (3D models, project files … stay home); picked files go as they are
      const skipped = id === "src-dir" ? [] : null;
      const files = jbCleanFiles(jbFilesFromInput(inp), skipped);
      const picked = (inp.files || []).length;
      inp.value = ""; // picking the same file / folder again must fire "change" again
      if (!files.length && !(skipped && skipped.length)) { jbSrcStatus(picked ? "✗ Ve výběru nejsou žádné použitelné soubory (jen skryté / systémové)." : "", "err"); return; }
      jbAddFiles(files, skipped || []);
    });
  }
  jbDropZone($("ps-src"), (files, skipped) => {
    if ($("ps-src").classList.contains("locked")) return;
    if (files.length || skipped.length) jbAddFiles(files, skipped);
  });
  $("btn-add-board").addEventListener("click", () => { JB.adding = true; JB.open.src = true; jbSrcStatus(""); if (currentJob) renderJob(false); $("src-pick").scrollIntoView({ block: "nearest" }); });
  $("btn-sample").addEventListener("click", jbLoadSample);
  $("src-cancel").addEventListener("click", () => { JB.adding = false; jbSrcStatus(""); if (currentJob) renderJob(false); });
  for (const id of ["opt-m118", "opt-autoext"]) $(id).addEventListener("change", jbSaveSelection);
  $("drill-avail").addEventListener("change", jbSaveSelection);
  document.querySelectorAll("[data-tool-role]").forEach((s) => s.addEventListener("change", jbSaveSelection));
  $("opt-double").addEventListener("change", () => jbSetOptions({ double_sided: $("opt-double").checked, flip_axis: $("opt-flip").value }));
  $("opt-flip").addEventListener("change", () => { jbFlipFigure($("opt-flip").value); jbSetOptions({ flip_axis: $("opt-flip").value }); });
  jbDStockInit();
  // VAL-07: follow the send message of app.js (setMsg("send-msg", …))
  if (window.MutationObserver && $("send-msg")) new MutationObserver(() => jbSendMsgMirror(true)).observe($("send-msg"), { childList: true, characterData: true, subtree: true });
}

// ---------------------------------------------------------------- generation parameters saved on change
// tools / drills / options are saved as soon as they change (POST /selection); the server marks a
// generated G-code that used other values as `outdated` (cannot be sent until generated again)
function jbSelectionBody() {
  const tools = {};
  document.querySelectorAll("[data-tool-role]").forEach((s) => { if (s.value) tools[s.dataset.toolRole] = s.value; });
  const body = { tools, options: { m118_tool_messages: $("opt-m118").checked, auto_ext_out: $("opt-autoext").checked } };
  const j = currentJob;
  if (j && j.drill_sizes && j.drill_sizes.length) {
    const drills = [...document.querySelectorAll("#drill-avail input:checked")].map((c) => Number(c.value));
    if (drills.length) body.drills_available = drills; // none ticked: step 2 says so, nothing to save
  }
  return body;
}
function jbSaveSelection() {
  const j = currentJob;
  if (!j || j.type !== "pcb" || j.id !== selectedJobId) return;
  const id = j.id, body = jbSelectionBody(); // values of this job now (another job may be open when it is sent)
  JB.selSaving = true;
  jbSteps(j);
  jbUpdateSendButtons(); // no send of the old G-code while the change is being saved
  clearTimeout(JB.selTimer);
  JB.selTimer = setTimeout(async () => {
    const seq = (JB.selSeq = (JB.selSeq || 0) + 1);
    try {
      const job = jbUnwrap(await api("POST", jobUrl(id, "/selection"), body));
      if (seq !== JB.selSeq) return;
      if (id === JB.jobId) JB.selSaving = false;
      hideBanner("selection");
      if (job && job.id === selectedJobId) jbApply(job);
    } catch (e) {
      if (seq !== JB.selSeq) return;
      JB.selSaving = false;
      // an older hub without /selection: the values still go with "Vygenerovat" (no outdated check)
      if (!(e && (e.status === 404 || e.status === 405))) showBanner("Uložení nastavení: " + e.message, "alarm", "selection");
      if (currentJob && currentJob.id === id) jbSteps(currentJob);
    }
  }, 350);
}
// "Frézovat obě strany": double-sided on, show the stock size (step 3) and the options (step 4)
async function jbEnableDouble() {
  JB.open.layout = true; JB.open.opts = true;
  await jbSetOptions({ double_sided: true, flip_axis: $("opt-flip").value || "x" });
  const j = currentJob;
  if (j && !(j.stock && j.stock.w > 0 && j.stock.h > 0)) jbGoStep("opts"); // JA-07: the size is picked in step 4
}

// ---------------------------------------------------------------- result summary (step 5)
const JB_OPS = { "Drilling": "Vrtání", "Milled holes": "Frézované díry", "Isolation (front)": "Izolace – přední měď",
  "Isolation (back)": "Izolace – zadní měď", "Outline": "Obrys", "Alignment pin holes": "Díry pro kolíky" };
const JB_TYPES = { "End mill": "Fréza", "Endmill": "Fréza", "endmill": "Fréza", "Drill": "Vrták", "drill": "Vrták", "VBit": "V-bit", "vbit": "V-bit" };
function jbOpName(s) { return String(s || "").split(/\s*,\s*/).map((x) => JB_OPS[x] || x).join(", "); }
// result tables are filled by app.js with the names pcbcam writes into the G-code (English): show Czech
function jbLocalizeResult() {
  for (const tr of document.querySelectorAll("#tools-table tr")) {
    const td = tr.children;
    if (td.length < 5) continue;
    if (JB_TYPES[td[2].textContent]) td[2].textContent = JB_TYPES[td[2].textContent];
    td[4].textContent = jbOpName(td[4].textContent);
  }
  for (const tr of document.querySelectorAll("#sections-table tr")) if (tr.firstChild) tr.firstChild.textContent = jbOpName(tr.firstChild.textContent);
}
// tools in the order they are used: from the statistics (program order), else the result's tool table
function jbToolsInOrder(j, o) {
  const st = (o && o.stats) || j.stats;
  const list = st && Array.isArray(st.tools) && st.tools.length ? st.tools : (o && Array.isArray(o.tools) ? o.tools : ((j.result && j.result.tools) || []));
  return list.map((t) => (Number.isInteger(t.number) ? `T${t.number} ${t.name || ""}` : String(t.name || ""))).filter((x) => x.trim());
}
// short Czech operation names for the tool-change order
const JB_OPS_SHORT = { "Drilling": "vrtání", "Milled holes": "díry", "Isolation (front)": "izolace", "Isolation (back)": "izolace",
  "Outline": "obrys", "Alignment pin holes": "kolíky" };
// "T3 Drill 0.8 mm (vrtání) → T1 V-bit 0.2 mm (izolace) → T2 End mill 0.8 mm (díry, obrys)" or ""
function jbToolOrderText(o) {
  const list = o && Array.isArray(o.tool_order) ? o.tool_order : [];
  return list.filter((t) => t && Number.isInteger(t.number)).map((t) => {
    const ops = [...new Set((t.operations || []).map((x) => JB_OPS_SHORT[x] || String(x)))];
    return `T${t.number}${t.name ? " " + t.name : ""}${ops.length ? ` (${ops.join(", ")})` : ""}`;
  }).join(" → ");
}
function jbRenderSummary(j, outdated) {
  const box = $("gen-summary");
  const outs = jbOutputs(j) || [];
  const show = !!(j.ready && outs.length) && j.status !== "generating";
  // JQ-04: a current G-code -> the summary (with the primary "Odeslat") moves under the job header, so it is
  // on the first screen of a phone; outdated -> back in step 5 next to "Vygenerovat znovu". Moved, never copied.
  const top = show && !outdated;
  const home = top ? $("gen-top") : $("ps-gen-body");
  if (box.parentElement !== home) { if (top) home.append(box); else home.insertBefore(box, $("gen-block")); }
  $("gen-top").classList.toggle("hidden", !top);
  box.classList.toggle("hidden", !show);
  if (!show) { box.replaceChildren(); JB.sumSig = ""; return; }
  const last = jbLastSend(j, 0); // V6-01: only an upload of the current program counts
  const sig = JSON.stringify([j.id, outs, j.stats, outdated, last, j.generate_finished, j.double_sided, j.upload_stale, j.stock, j.stock_mode, (j.uploads || []).slice(-1)[0]]);
  if (sig === JB.sumSig) { jbUpdateSendButtons(); return; }
  JB.sumSig = sig;
  const parts = [];
  if (j.stats && j.stats.est_time_s > 0) parts.push(`odhad ${jbFmtDur(j.stats.est_time_s)}`);
  const tools = jbToolsInOrder(j, outs.length === 1 ? outs[0] : null);
  if (tools.length) parts.push(`${tools.length} ${jbPlural(tools.length, "nástroj", "nástroje", "nástrojů")}`);
  if ((jbBoards(j) || []).length > 1) parts.push(jbCountText(j));
  // size audit C2: one inline line "✓ G-code hotový · odhad 5 min · 4 nástroje   [Odeslat] [Stáhnout]", no box;
  // the tool-change order is in the tooltip of "N nástrojů" (and in Podrobnosti)
  let toolsTip = "";
  if (tools.length) {
    // real order of the tool changes (M6 order of the program, one line per side); older results: a plain list
    const ordered = outs.map((o, i) => [o, i, jbToolOrderText(o)]).filter((x) => x[2]);
    toolsTip = !ordered.length ? "Nástroje: " + tools.join(", ")
      : ordered.map(([o, i, txt]) => (outs.length > 1 ? `Pořadí výměn – ${i + 1}. ${jbSideLabel(o, i) || jbOutputTitle(o, i)}: ` : "Pořadí výměn: ") + txt).join("\n");
  }
  const tparts = parts.map((t) => (toolsTip && /nástroj/.test(t) ? el("span", { class: "jb-gsum-tools", title: toolsTip, tabindex: "0", text: t })
    : el("span", { class: "jb-nowrap", text: t })));
  const kids = [];
  if (outdated) kids.push(el("div", { class: "warn lvl-warning", "data-level": "warning" }, icon("alert"),
    el("span", { text: "Nastavení se změnilo – G-code neodpovídá nástrojům, vrtákům nebo volbám. Vygeneruj ho znovu." })));
  const head = el("div", { class: "jb-gsum-h" }, el("b", { class: outdated ? "old" : "", text: outdated ? "G-code (zastaralý)" : (outs.length > 1 ? `✓ ${outs.length} programy G-code hotové` : "✓ G-code hotový") }),
    ...tparts.flatMap((t) => [" · ", t]));
  if (j.double_sided && outs.length === 2 && !outdated) {
    // double-sided: sequential flow – one primary at a time (side A, then side B), A becomes a quiet line
    box.replaceChildren(...jbDoubleSummary(j, outs, el("div", { class: "jb-gsum-h" },
      el("b", { text: "✓ G-code pro strany A a B vygenerován" }), ...tparts.flatMap((t) => [" · ", t]))));
    jbUpdateSendButtons();
    return;
  }
  const btns = outs.map((o, i) => {
    const b = el("button", { type: "button", class: "btn primary js-send-output", "data-n": String(i) },
      icon("send"), outs.length > 1 ? `Odeslat ${i + 1}. ${jbSideLabel(o, i) || jbOutputTitle(o, i)}` : "Odeslat do Carvery");
    b.onclick = () => sendJob(i);
    return b;
  });
  const dls = outs.map((o, i) => el("a", { class: "btn ghost sm", href: jbOutputDownload(j, i), download: "" }, icon("download"),
    outs.length > 1 ? `Stáhnout ${i + 1}.` : "Stáhnout"));
  kids.push(el("div", { class: "jb-gsum-row" }, head, el("div", { class: "jb-gsum-act" + (outs.length === 1 ? " one" : "") }, ...btns, ...dls)));
  kids.push(el("div", { class: "hint jb-gsum-why", id: "gen-send-why" }));
  if (!outdated) kids.push(jbOriginLine(j)); // JA-09: right under the send button
  if (last && !outdated) {
    // V3-01: one short line "Odesláno 18:59 · Eva · nahráno ✓", the full record in the tooltip
    const UPT = { uploading: "nahrává se…", done: "nahráno ✓ – spusť úlohu v Controlleru", unknown: "nepotvrzeno – zkontroluj v Controlleru" };
    const UPS = { uploading: "nahrává se…", done: "nahráno ✓", unknown: "nepotvrzeno" };
    const who = j.uploaded_by && typeof personLabel === "function" ? personLabel(j.uploaded_by) : "";
    const when = typeof fmtWhen === "function" ? fmtWhen(last.ts).replace(/^dnes /, "") : fmtDate(last.ts);
    kids.push(el("div", { class: "hint jb-gsum-last", title: `Naposledy odesláno ${fmtDate(last.ts)}: ${last.remote || ""} – ${UPT[last.status] || last.status}${who ? ` (${who})` : ""}`,
      text: ["Odesláno " + when, who, UPS[last.status] || String(last.status || "")].filter(Boolean).join(" · ") }));
  }
  else if (!outdated && j.upload_stale) kids.push(jbStaleLine(j));
  if (outs.length > 1 && j.double_sided) kids.push(el("div", { class: "hint", text: "Pořadí stran a postup otočení desky najdeš v kroku 6." }));
  box.replaceChildren(...kids);
  jbUpdateSendButtons();
}

// JA-09: "Work origin = levý dolní roh desky / cuprextitu (značka 0,0 v náhledu) …" (cwOriginText, layout-editor.js)
function jbOriginText(j) {
  const stock = !!(j && j.stock && j.stock.w > 0 && j.stock.h > 0);
  return typeof cwOriginText === "function" ? cwOriginText(stock, !!(stock && j.stock_mode === "used")) : "";
}
// "cuprextitu 160 × 100 mm" / "cuprextitu Cuprextit 2 (160 × 100 mm, rozpracovaný)" – step 3 summary
function jbStockLabel(j) {
  const info = j.stock_mode === "used" && j.stock_info && !j.stock_info.missing ? j.stock_info : null;
  return info ? `rozpracovaném cuprextitu ${info.name} (${jbStockText(j.stock)})` : `cuprextitu ${jbStockText(j.stock)}`;
}
const JB_ORIGIN_HELP = "? Jak nastavit počátek laserem";
function jbOriginLine(j) {
  const t = jbOriginText(j);
  return el("div", { class: "hint jb-origin" }, ...(t ? [t, " "] : []), jbHelpLink("pocatek", JB_ORIGIN_HELP));
}
// V7-01: SD file of THIS program (sd_name = sent current revision, else the name pattern); a file of an
// older program version (sd_name_old) only greyed "(starší verze)" – never as the name of the current side
// V8a-07: on its own line (never glued to the sentence before it), the name in <code> that may break only
// after "_" / "-" (<wbr>), not in the middle of a word
function jbFileCode(name) {
  const parts = String(name || "").replace(/([_-])/g, "$1\u0000").split("\u0000").filter(Boolean);
  return el("code", { class: "jb-fname" }, ...parts.flatMap((p, i) => (i ? [document.createElement("wbr"), p] : [p])));
}
function jbSdLine(o, cls, fallback) {
  const t = String(o.sd_name || o.sd_pattern || fallback || "");
  if (!t) return "";
  const old = !o.sd_name && o.sd_name_old ? String(o.sd_name_old) : "";
  return el("div", { class: "hint jb-sdline" + (cls ? " " + cls : ""), title: old ? `${t}\nNa SD je starší verze: ${old}` : t }, jbFileCode(t),
    ...(old ? [el("span", { class: "jb-sdold" }, " · na SD starší verze: ", jbFileCode(old))] : []));
}
// "07:10" today, else "17. 12. 18:29"
function jbWhen(ts) { return typeof fmtWhen === "function" ? fmtWhen(ts).replace(/^dnes /, "") : fmtDate(ts); }
// V6-01: the "✓ Soubor <file> je na SD." message under the send button (app.js) must not
// outlive its program: clear it when that file is not a current upload of this job any more
function jbClearStaleSendMsg(j) {
  const m = $("send-msg");
  if (!m || !/je na SD\./.test(m.textContent || "")) return;
  const files = (jbOutputs(j) || []).map((o, i) => { const u = jbLastSend(j, i); return u && u.file; }).filter(Boolean);
  if (!files.some((f) => m.textContent.includes(f)) && typeof setMsg === "function") setMsg("send-msg", "");
}
// last send of output n of the CURRENT program: from the API (`last_send`, V6-01: same program version),
// older hubs: uploads after the last generation
function jbLastSend(j, n) {
  const o = (jbOutputs(j) || [])[n];
  if (o && "last_send" in o) return o.last_send ? Object.assign({ output: n }, o.last_send) : null;
  const since = +j.generate_finished || 0;
  const ups = (j.uploads || []).filter((u) => u && (+u.output || 0) === n && (+u.ts || 0) >= since && ["uploading", "done", "unknown"].includes(u.status));
  return ups.slice(-1)[0] || null;
}
function jbSendBtn(n, cls, ...label) {
  const b = el("button", { type: "button", class: cls + " js-send-output", "data-n": String(n) }, ...label);
  b.onclick = async () => {
    // JA-12 (d): side B before side A – only a question (the web just uploads to the SD, the machine is not touched)
    const j = currentJob;
    if (n === 1 && j && j.double_sided && (jbOutputs(j) || []).length === 2 && !jbLastSend(j, 0)
      && !(await jbConfirm("Nejdřív strana B?", "Strana A ještě není na SD – opravdu poslat nejdřív B? Spodní strana se frézuje až po horní a po překlopení desky.", "Poslat stranu B"))) return;
    sendJob(n);
  };
  return b;
}
// in-page confirmation (dialog #jb-confirm, the pattern of the name / user dialogs) -> Promise<bool>
function jbConfirm(title, text, okLabel) {
  const d = $("jb-confirm");
  if (!d || typeof d.showModal !== "function") return Promise.resolve(window.confirm(text));
  if (d.open) d.close("cancel");
  $("jb-confirm-title").textContent = title;
  $("jb-confirm-desc").textContent = text;
  $("jb-confirm-ok").textContent = okLabel || "Pokračovat";
  d.returnValue = "";
  return new Promise((resolve) => {
    d.addEventListener("close", () => resolve(d.returnValue === "ok"), { once: true });
    d.showModal();
    $("jb-confirm-no").focus();
  });
}
// "Stáhnout ▾" – side A, side B and the whole job as ZIP in one small menu (<details>, no script)
function jbDownloadMenu(j, outs) {
  const item = (href, text) => el("a", { class: "btn ghost sm", href, download: "" }, icon("download"), text);
  return el("details", { class: "jb-dlmenu" },
    el("summary", { class: "btn ghost sm", title: "Stáhnout G-code" }, icon("download"), el("span", { class: "jb-dl-t", text: "Stáhnout" }), " ▾"),
    el("div", { class: "jb-dlmenu-list" },
      ...outs.map((o, i) => item(jbOutputDownload(j, i), `Strana ${"AB"[i]}` + ({ "Horní strana": " (horní)", "Spodní strana": " (spodní)" }[jbSideLabel(o, i)] || ""))),
      item(jobUrl(j.id, "/zip"), "Vše jako ZIP")));
}
// V6-01: an older program version is on the SD (and selected in the Controller)
function jbStaleLine(j) {
  const s = j.upload_stale || {};
  return el("div", { class: "hint bad jb-gsum-stale", title: s.file ? `Na SD: ${s.file}` : "",
    text: `! Na SD je starší verze (${jbWhen(s.ts)}) – odešli znovu.` });
}
// JA-01: "x" in pcbcam = left <-> right (x -> W - x), i.e. around the vertical axis; "y" = bottom <-> top
function jbFlipText(axis) { return axis === "y" ? "odspodu nahoru (kolem vodorovné osy)" : "zleva doprava (kolem svislé osy)"; }
function jbSentText(u) {
  const when = typeof fmtWhen === "function" ? fmtWhen(u.ts).replace(/^dnes /, "") : fmtDate(u.ts);
  return u.status === "uploading" ? "nahrává se…" : `odeslána ${when}${u.status === "unknown" ? " (nepotvrzeno)" : ""}`;
}
// summary rows of a double-sided job: [head + primary + Stáhnout ▾], quiet "Strana A odeslána 05:54 · znovu", flip note
function jbDoubleSummary(j, outs, head) {
  const a = jbLastSend(j, 0), b = jbLastSend(j, 1);
  const again = (n) => jbSendBtn(n, "linkbtn jb-again", "znovu");
  const quiet = (n, u) => el("span", { class: "jb-sent", title: `${fmtDate(u.ts)}: ${u.remote || ""}` },
    `Strana ${"AB"[n]} ${jbSentText(u)} · `, again(n));
  // V4-01: phones get the short label "Odeslat stranu B", the full one stays in the tooltip / aria-label
  const primary = !a ? jbSendBtn(0, "btn primary", icon("send"), "Odeslat stranu A")
    : !b ? jbSendBtn(1, "btn primary", icon("send"), el("span", { class: "jb-lbl-full", text: "Odeslat stranu B (po otočení desky)" }),
      el("span", { class: "jb-lbl-short", text: "Odeslat stranu B" })) : null;
  if (primary && a && !b) { primary.setAttribute("aria-label", "Odeslat stranu B (po otočení desky)"); primary.dataset.tip = "Odeslat stranu B (po otočení desky)"; }
  const kids = [el("div", { class: "jb-gsum-row" }, head,
    el("div", { class: "jb-gsum-act one" + (primary ? "" : " nopri") }, ...(primary ? [primary] : []), jbDownloadMenu(j, outs)))];
  const sent = [a && quiet(0, a), b && quiet(1, b)].filter(Boolean);
  // V5-07: the reminder only until the first side is sent – then the "Strana A odeslána" line takes its place
  // (the reminder stays in its tooltip)
  const note = "Web jen nahraje soubor na SD – desku otáčíš a úlohu spouštíš ty v Controlleru.";
  if (sent.length) kids.push(el("div", { class: "hint jb-gsum-last jb-sentrow", title: note }, ...sent.flatMap((x, i) => (i ? [" · ", x] : [x]))));
  kids.push(el("div", { class: "hint jb-gsum-why", id: "gen-send-why" }));
  if (!sent.length) kids.push(jbOriginLine(j)); // JA-09 (side B: "Work origin neměň" in step 6)
  if (!sent.length && j.upload_stale) kids.push(jbStaleLine(j));
  else if (!sent.length) kids.push(el("div", { class: "hint jb-gsum-note", text: note }));
  return kids;
}

// ---------------------------------------------------------------- outputs (after generation)
function jbOutputs(j) { return j && Array.isArray(j.outputs) ? j.outputs.filter((o) => o && typeof o === "object") : null; }
function jbSideLabel(o, i) { return JB_SIDE[String(o.side || "").toLowerCase()] || (o.side ? String(o.side) : ""); }
function jbOutputTitle(o, i) { return String(o.title || jbSideLabel(o, i) || o.file || `Výstup ${i + 1}`); }
function jbOutputDownload(j, i) { return jobUrl(j.id, `/outputs/${i}/gcode`); }
function jbFmtDur(s) {
  s = Math.max(0, Math.round(+s || 0));
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return h ? `${h} h ${m} min` : `${Math.max(1, m)} min`;
}
function jbFmtLen(mm) {
  if (!(mm >= 0)) return "–";
  return mm >= 1000 ? jbN(mm / 1000, 2, "m") : jbN(Math.round(mm), 0, "mm");
}
function jbStatsNode(stats) {
  if (!stats || typeof stats !== "object") return null;
  const tools = Array.isArray(stats.tools) ? stats.tools : [];
  const kids = [];
  const kv = [];
  if (stats.est_time_s > 0) kv.push(["Odhad času", jbFmtDur(stats.est_time_s)]);
  const total = tools.reduce((a, t) => a + (+t.cut_length_mm || 0), 0);
  if (total > 0) kv.push(["Délka řezu celkem", jbFmtLen(total)]);
  if (tools.length) kv.push(["Nástrojů", jbN(tools.length, 0)]);
  if (stats.tool_changes > 0) kv.push(["Výměn nástroje", jbN(+stats.tool_changes, 0)]);
  if (kv.length) kids.push(el("div", { class: "jb-stats" }, ...kv.map(([k, v]) => el("div", { class: "stat" }, el("div", { class: "k", text: k }), el("div", { class: "v", text: v })))));
  if (tools.length) {
    kids.push(el("div", { class: "tbl-wrap" }, el("table", { class: "tbl" },
      el("thead", {}, el("tr", {}, el("th", { text: "Tool" }), el("th", { text: "Název" }), el("th", { class: "num", text: "Délka řezu" }),
        el("th", { class: "num", text: "Zanoření" }), el("th", { class: "num", text: "Čas" }))),
      el("tbody", {}, ...tools.map((t) => el("tr", {},
        el("td", {}, Number.isInteger(t.number) ? el("span", { class: "tno", text: `T${t.number}` }) : "–"),
        el("td", {}, el("b", { text: String(t.name || "–") })),
        el("td", { class: "num", text: +t.cut_length_mm > 0 ? jbFmtLen(+t.cut_length_mm) : "–" }),
        el("td", { class: "num", text: t.plunges != null ? jbN(+t.plunges, 0) : "–" }),
        el("td", { class: "num", text: (t.cut_time_s || t.est_time_s) > 0 ? jbFmtDur(t.cut_time_s || t.est_time_s) : "–" })))))));
  }
  return kids.length ? el("div", { class: "jb-statsbox" }, ...kids) : null;
}
// returns true when the outputs UI is used (the old single download / send button is hidden).
// outputs-box (step 6): order + one row per output with download / send;
// outprev-box (step 5): toolpath preview (tab per output) + statistics.
function jbRenderOutputs(j) {
  const outs = jbOutputs(j);
  const box = $("outputs-box"), pbox = $("outprev-box");
  const use = !!(j.ready && outs && outs.length);
  box.classList.toggle("hidden", !use);
  pbox.classList.toggle("hidden", !use);
  if (!use) { box.replaceChildren(); pbox.replaceChildren(); $("outstats-box").replaceChildren(); JB.outSig = ""; JB.outPrev = null; return false; }
  const sig = JSON.stringify([j.id, outs, j.stats, j.double_sided, j.flip_axis, j.stock, j.result && j.result.finished, j.generate_finished,
    (j.uploads || []).slice(-2)]);
  if (sig === JB.outSig) { jbUpdateSendButtons(); return true; }
  JB.outSig = sig;
  if (JB.outSel >= outs.length) JB.outSel = 0;
  const kids = [jbOriginLine(j)]; // JA-09: the same sentence as in step 3, above the send buttons
  if (j.double_sided && outs.length === 2) {
    // the same sequential flow as the summary: side A, flip, side B; one "Stáhnout ▾" for both programs
    const st = (n) => { const u = jbLastSend(j, n); return u ? el("span", { class: "hint", text: ` · ${jbSentText(u)}` }) : ""; };
    // V5-08: the SD file of each side (last send, else the name pattern)
    // V6-01: the send buttons here too (the next side to send is primary, the other one plain)
    const a0 = jbLastSend(j, 0), b0 = jbLastSend(j, 1);
    const nextSide = !a0 ? 0 : !b0 ? 1 : -1;
    const sideBtn = (n) => el("div", { class: "btnrow jb-sidesend" }, jbSendBtn(n, n === nextSide ? "btn primary sm" : "btn sm", icon("send"),
      n === 0 ? "Odeslat stranu A" : "Odeslat stranu B"));
    const sendA = sideBtn(0), sendB = sideBtn(1);
    const sdLine = (n) => jbSdLine(outs[n] || {}, "jb-sdname");
    kids.push(el("ol", { class: "jb-order" },
      el("li", {}, el("b", { text: "1. Strana A – horní" }), " – vyvrtají se díry, vyfrézuje se horní měď a nakonec frézou díry pro zarovnávací kolíky.", st(0), sdLine(0), sendA),
      el("li", {}, el("b", { text: "2. Strana B – spodní" }), ` – desku překlop ${jbFlipText(j.flip_axis)}, nasaď na kolíky a spusť druhý soubor. Work origin neměň.`, st(1), sdLine(1), sendB)));
    kids.push(el("div", { class: "btnrow" }, jbDownloadMenu(j, outs)));
  } else kids.push(el("ul", { class: "jb-outputs" }, ...outs.map((o, i) => {
    // V8a-02: step 6 says "odešli (znovu)" – so its own "Odeslat" next to the file, like the sides of a
    // double-sided job (plain, small: the primary one is in the summary under the job header, JQ-04)
    const side = jbSideLabel(o, i);
    const sent = jbLastSend(j, i);
    return el("li", { class: "jb-out" },
      el("span", { class: "le-num-badge", text: String(i + 1) }),
      el("div", { class: "jb-out-body" },
        el("div", {}, el("b", { text: jbOutputTitle(o, i) }), ...(side && side !== jbOutputTitle(o, i) ? [el("span", { class: "chip plain info jb-side", text: side })] : []),
          ...(sent ? [el("span", { class: "hint", text: ` · ${jbSentText(sent)}` })] : [])),
        jbSdLine(o, "", o.file)),
      el("div", { class: "btnrow jb-sidesend" },
        jbSendBtn(i, "btn sm", icon("send"), sent ? "Odeslat znovu" : "Odeslat"),
        el("a", { class: "btn ghost sm", href: jbOutputDownload(j, i), download: "" }, icon("download"), "Stáhnout")));
  })));
  box.replaceChildren(...kids);
  // toolpath preview with one tab per output
  const tabs = outs.length > 1 ? el("div", { class: "seg jb-outtabs", role: "tablist", "aria-label": "Náhled dráhy nástroje" },
    ...outs.map((o, i) => el("button", { type: "button", role: "tab", class: i === JB.outSel ? "on" : "", "aria-selected": i === JB.outSel ? "true" : "false",
      text: `${i + 1}. ${jbSideLabel(o, i) || jbOutputTitle(o, i)}`, title: jbOutputTitle(o, i), onclick: () => { JB.outSel = i; JB.outSig = ""; jbRenderOutputs(currentJob); } }))) : null;
  const v = jbHash(sig);
  JB.outPrev = cwPreview({ url: () => jobUrl(j.id, `/outputs/${JB.outSel}/preview.svg?v=${v}`), alt: "Náhled dráhy nástroje", height: "360px" });
  const nb = (jbBoards(j) || []).length;
  const pk = [el("h4", { text: "Náhled dráhy nástroje" }), ...(nb > 1 ? [el("p", { class: "hint jb-outcount", text: `Na cuprextitu: ${jbCountText(j)} – výměn nástroje je stejně jako u jedné desky.` })] : []),
    ...(tabs ? [tabs] : []), JB.outPrev.el];
  const o = outs[JB.outSel] || {};
  const st = jbStatsNode(o.stats || (outs.length === 1 || !o.stats ? j.stats : null));
  pbox.replaceChildren(...pk);
  // statistics table: in "Podrobnosti" (the summary above already says the time and the tools)
  $("outstats-box").replaceChildren(...(st ? [el("h4", { text: outs.length > 1 && o.stats ? `Statistika – ${jbOutputTitle(o, JB.outSel)}` : "Statistika" }), st] : []));
  jbUpdateSendButtons();
  return true;
}
// JQ-18: a plain G-code job (from another CAM) gets the same toolpath preview + statistics as a PCB job,
// plus the range of its moves and a warning when it leaves the Carvera Air work area (302 × 212 mm from
// the work origin). Only reads the uploaded file (GET …/outputs/0/preview.svg, stats from the upload).
const JB_AREA = { w: 302, h: 212 };
function jbGcodeRangeNode(stats) {
  const b = stats && stats.bounds;
  if (!b || ![b.min_x, b.max_x, b.min_y, b.max_y].every((v) => typeof v === "number" && isFinite(v))) return null;
  const r = (a, z) => `${jbN(a, 1)}…${jbN(z, 1)}`;
  const z = typeof b.min_z === "number" && typeof b.max_z === "number" ? `, Z ${r(b.min_z, b.max_z)}` : "";
  const kids = [el("p", { class: "hint jb-grange", text: `Rozsah drah: X ${r(b.min_x, b.max_x)}, Y ${r(b.min_y, b.max_y)}${z} mm (od work originu).` })];
  // the span decides whether it fits at all; where (relative to the work origin) only needs a matching origin
  // (an end mill of the outline goes a radius below 0 – up to 1 mm is normal)
  const spanW = b.max_x - b.min_x, spanH = b.max_y - b.min_y, eps = 0.05, tol = 1;
  const big = [spanW > JB_AREA.w + eps ? `šířka ${jbN(spanW, 1, "mm")}` : "", spanH > JB_AREA.h + eps ? `výška ${jbN(spanH, 1, "mm")}` : ""].filter(Boolean);
  const out = [];
  if (b.max_x > JB_AREA.w + eps) out.push(`vpravo o ${jbN(b.max_x - JB_AREA.w, 1, "mm")}`);
  if (b.max_y > JB_AREA.h + eps) out.push(`nahoře o ${jbN(b.max_y - JB_AREA.h, 1, "mm")}`);
  if (b.min_x < -tol) out.push(`vlevo o ${jbN(-b.min_x, 1, "mm")}`);
  if (b.min_y < -tol) out.push(`dole o ${jbN(-b.min_y, 1, "mm")}`);
  if (big.length) kids.push(el("div", { class: "warn lvl-warning", "data-level": "warning" }, icon("alert"),
    el("span", { text: `Program je větší než pracovní plocha Carvery ${JB_AREA.w} × ${JB_AREA.h} mm (${big.join(", ")}) – celý se nevyfrézuje.` })));
  else if (out.length) kids.push(el("p", { class: "hint jb-grange-out",
    text: `Od work originu sahá dráha mimo ${JB_AREA.w} × ${JB_AREA.h} mm (${out.join(", ")}) – work origin v Controlleru nastav tak, aby kolem byl prostor.` }));
  return el("div", {}, ...kids);
}
function jbRenderGcodePreview(j) {
  const pbox = $("outprev-box");
  const outs = jbOutputs(j) || [];
  const use = !!(j && j.type === "gcode" && j.ready && outs.length);
  pbox.classList.toggle("hidden", !use);
  if (!use) { if (JB.gSig) { pbox.replaceChildren(); JB.gSig = ""; } return; }
  const o = outs[0];
  const sig = JSON.stringify([j.id, o.file, o.size, o.stats && o.stats.est_time_s, j.updated]);
  if (sig === JB.gSig) return;
  JB.gSig = sig;
  const prev = cwPreview({ url: () => jobUrl(j.id, `/outputs/0/preview.svg?v=${jbHash(sig)}`), alt: "Náhled dráhy nástroje", height: "360px" });
  const st = jbStatsNode(o.stats || j.stats);
  const range = jbGcodeRangeNode(o.stats || j.stats);
  pbox.replaceChildren(el("h4", { text: "Náhled dráhy nástroje" }), ...(range ? [range] : []), prev.el,
    ...(st ? [el("h4", { text: "Statistika" }), st] : [el("p", { class: "hint", text: "Statistiku (odhad času, délky řezu) se z tohoto souboru nepodařilo spočítat." })]));
}
function jbUpdateSendButtons() {
  const j = currentJob;
  const stale = !!(j && j.ready && (j.outdated || JB.selSaving));
  const reason = stale ? "G-code neodpovídá aktuálnímu nastavení – vygeneruj ho znovu (krok 5)." : sendBlockReason();
  const ok = !!(j && j.ready && j.id === selectedJobId);
  document.querySelectorAll(".js-send-output").forEach((b) => { b.disabled = !!reason || !ok; b.title = reason || b.dataset.tip || ""; });
  // JQ-17: an upload in progress is not an error – neutral, with the "running" dot, not red / orange
  const up = typeof snap !== "undefined" && snap && snap.upload && snap.upload.state === "uploading" && !stale;
  const why = $("gen-send-why");
  if (why) {
    const t = ok && reason ? reason : "";
    if (t && up) why.replaceChildren(el("span", { class: "chip run", text: "nahrává se" }), " ", t);
    else why.textContent = t;
    why.classList.toggle("up", !!(t && up));
  }
  const sr = $("send-reason");
  if (sr) sr.classList.toggle("up", !!up);
  jbSendMsgMirror(false);
  jbSyncResultLayout(j);
}
// VAL-07: the send confirmation (app.js #send-msg in step 6) is also shown right under the clicked
// "Odeslat" of the summary under the job header and scrolled into view (nearest) – no jump to step 6.
// V8a-01: an "Odeslat" clicked in step 6 gets the message right under itself (the copy at the end of step 6
// is hidden then) and only that one is scrolled to – never a jump up to the summary under the header.
const JB_SEND_BTNS = ".js-send-output, #btn-send";
document.addEventListener("click", (e) => {
  const b = e.target && e.target.closest ? e.target.closest(JB_SEND_BTNS) : null;
  if (!b) return;
  JB.sendAt = { job: selectedJobId, step6: !!b.closest("#send-box"), n: b.dataset.n || "" };
}, true);
function jbSendMsgAnchor() {
  const at = JB.sendAt;
  if (!at || at.job !== selectedJobId || !at.step6) return null;
  const sb = $("send-box");
  if (!sb || sb.classList.contains("hidden")) return null;
  const b = at.n !== "" ? sb.querySelector(`.js-send-output[data-n="${at.n}"]`) : $("btn-send");
  if (!b || !b.offsetParent) return null;
  return b.closest(".jb-sidesend, .sendbox") || b;
}
function jbSendMsgMirror(scroll) {
  const src = $("send-msg"), box = $("gen-summary");
  if (!src || !box) return;
  let m = $("gen-send-msg");
  const t = (src.textContent || "").trim();
  const anchor = t ? jbSendMsgAnchor() : null;
  const inSum = !box.classList.contains("hidden") && box.parentElement === $("gen-top");
  src.classList.toggle("jb-mirrored", !!anchor);
  if (!anchor && (!inSum || !t)) { if (m) m.remove(); if (scroll && t && src.offsetParent) src.scrollIntoView({ block: "nearest" }); return; }
  if (!m) m = el("div", { id: "gen-send-msg", class: "msg", role: "status" });
  if (anchor) { if (m.previousElementSibling !== anchor || m.parentElement !== anchor.parentElement) anchor.after(m); }
  else if (m.parentElement !== box) {
    const why = $("gen-send-why");
    if (why && why.parentElement === box) why.after(m); else box.append(m);
  }
  if (m.textContent !== t) m.textContent = t;
  m.className = "msg" + (src.classList.contains("ok") ? " ok" : "") + (src.classList.contains("err") ? " err" : "");
  if (scroll) m.scrollIntoView({ block: "nearest" });
}
// the result tables are folded under "Podrobnosti" for a PCB job; a G-code job has only them -> open
function jbSyncResultLayout(j) {
  jbRenderRuns(j);
  const d = $("result-details");
  if (!d || !j) return;
  if (j.type !== "pcb" && $("outstats-box").firstChild) $("outstats-box").replaceChildren(); // left from a PCB job
  if (JB.detailsFor === j.id) return;
  JB.detailsFor = j.id;
  d.open = j.type !== "pcb";
}

// ---------------------------------------------------------------- runs of the job on the machine (HS-06)
// GET /api/history?job_id=…&limit=5 when another job is shown, then at most every 15 s while the detail
// re-renders (state updates); the section is hidden while the job has no run.
const JB_RUN_RESULT = {
  completed: ["idle", () => "Dokončeno"],
  aborted: ["tool", (p) => (p != null ? `Zastaveno ve ${p} %` : "Zastaveno")],
  alarm: ["alarm", (p) => (p != null ? `Alarm ve ${p} %` : "Alarm")],
  disconnected: ["off", () => "Spojení ztraceno"],
  running: ["run", (p) => (p != null ? `Běží ${p} %` : "Běží")],
};
// 42 s · 3 min 05 s · 1 h 12 min (truncated)
function jbRunDur(sec) {
  const s = Math.max(0, Math.floor(+sec || 0));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
  return `${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")} min`;
}
function jbRunLine(r) {
  const [dot, txt] = JB_RUN_RESULT[r.result] || ["off", () => String(r.result || "")];
  const pct = typeof r.progress_pct === "number" && isFinite(r.progress_pct) ? Math.floor(r.progress_pct) : null;
  const meta = [txt(pct), r.duration_s != null ? jbRunDur(r.duration_s) : "", r.operator ? personLabel(r.operator) : ""].filter(Boolean).join(" · ");
  const ms = Date.parse(String(r.started_at || ""));
  const when = Number.isFinite(ms) ? new Date(ms).toLocaleString(LOCALE, { day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" }) : "–";
  return el("li", { title: r.alarm_message ? String(r.alarm_message) : "" },
    el("span", { class: "t", text: when }), el("span", { class: "d " + dot }), el("span", { class: "m", text: meta }));
}
function jbRenderRuns(j) {
  const box = $("job-runs");
  if (!box) return;
  const id = j && j.status !== "corrupt" && typeof isJobId === "function" && isJobId(j.id) ? j.id : "";
  if (id !== JB.runsFor) { box.classList.add("hidden"); JB.runsAt = 0; } // never the runs of the previous job
  JB.runsFor = id;
  if (!id || Date.now() - (JB.runsAt || 0) < 15000) return;
  JB.runsAt = Date.now();
  const seq = (JB.runsSeq = (JB.runsSeq || 0) + 1);
  api("GET", `/api/history?job_id=${encodeURIComponent(id)}&limit=5`).then((r) => {
    if (seq !== JB.runsSeq || JB.runsFor !== id) return;
    const items = r && Array.isArray(r.items) ? r.items : [];
    const total = r && Number.isInteger(r.total) ? r.total : items.length;
    box.classList.toggle("hidden", !total);
    if (!total) return;
    $("job-runs-h").textContent = total > items.length ? `Běhy na stroji (posledních ${items.length} z ${total})` : `Běhy na stroji (${total})`;
    $("job-runs-list").replaceChildren(...items.map(jbRunLine));
  }).catch(() => { if (seq === JB.runsSeq) box.classList.add("hidden"); }); // an older hub without /api/history
}
// SSE "history_run_ended" (app.js): a run record was closed -> reload the runs of the shown job now
function jbRunsChanged() {
  JB.runsAt = 0;
  if (currentJob && currentJob.id === selectedJobId) jbRenderRuns(currentJob);
}

// ---------------------------------------------------------------- step 3: reused stock (cuprextit evidence)
// A stock piece stays glued on the bed between jobs; the server remembers where earlier jobs cut (GET
// /api/stocks). First choice: continue on an active piece (its free part, origin unchanged), second: a new
// piece (recorded after its first run). Job: POST /layout {stock_mode: null|"new"|"used", stock_id}.
// "Možná vyfrézováno" areas (a stopped run) are confirmed / removed here; "Vyřadit" = a new piece glued on.
const JB_STOCK = { list: null, ts: 0, loading: null, err: "", sig: "" };
// default stock size (= pcbcam.stock.DEFAULT_STOCK_SIZE, landscape 160 × 100 mm) until /api/stocks answers
function jbDefStock() { return typeof LE_DEFAULT_STOCK !== "undefined" ? { w: LE_DEFAULT_STOCK.w, h: LE_DEFAULT_STOCK.h } : { w: 160, h: 100 }; }
function jbStocksLoad(force) {
  if (JB_STOCK.loading) return JB_STOCK.loading;
  if (!force && JB_STOCK.list && Date.now() - JB_STOCK.ts < 15000) return Promise.resolve(JB_STOCK.list);
  JB_STOCK.loading = api("GET", "/api/stocks").then((r) => {
    JB_STOCK.list = Array.isArray(r && r.stocks) ? r.stocks : [];
    JB_STOCK.def = (r && r.default_size) || jbDefStock();
    JB_STOCK.ts = Date.now(); JB_STOCK.err = "";
    return JB_STOCK.list;
  }).catch((e) => { JB_STOCK.err = (e && e.message) || "evidence se nenačetla"; JB_STOCK.ts = Date.now(); return JB_STOCK.list || []; })
    .finally(() => {
      JB_STOCK.loading = null;
      // the step 3 header / auto-open depends on whether an active piece exists
      if (currentJob && currentJob.id === JB.jobId && currentJob.type === "pcb") { jbRenderStock(currentJob); jbSteps(currentJob); }
    });
  return JB_STOCK.loading;
}
function jbStockFree(s) { return `volné ~${jbN(Math.round(+s.free_pct || 0), 0)} %`; }
function jbStockSize(s) { return jbStockText({ w: s.w, h: s.h }); }
// mini map of a stock piece: outline + used areas (hatched; dashed = "možná")
function jbStockMap(s, cls, size = 40) {
  const NS = "http://www.w3.org/2000/svg";
  const W = +s.w || 1, H = +s.h || 1, k = size / Math.max(W, H);
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "jb-stock-map" + (cls ? " " + cls : ""));
  svg.setAttribute("viewBox", `-1 -1 ${W * k + 2} ${H * k + 2}`);
  svg.setAttribute("width", String(Math.round(W * k + 2))); svg.setAttribute("height", String(Math.round(H * k + 2)));
  svg.setAttribute("aria-hidden", "true");
  const r = (x, y, w, h, c) => { const e = document.createElementNS(NS, "rect"); e.setAttribute("x", x); e.setAttribute("y", y); e.setAttribute("width", Math.max(w, 0.5)); e.setAttribute("height", Math.max(h, 0.5)); e.setAttribute("class", c); svg.append(e); };
  r(0, 0, W * k, H * k, "st");
  for (const a of s.areas || []) r(a.x0 * k, (H - a.y1) * k, (a.x1 - a.x0) * k, (a.y1 - a.y0) * k, a.status === "maybe" ? "ar maybe" : "ar");
  return svg;
}
function jbStockHost() {
  let h = $("stock-choice");
  if (!h) {
    h = el("div", { id: "stock-choice", class: "jb-stock" });
    const host = $("layout-host");
    host.parentElement.insertBefore(h, host);
  }
  return h;
}
async function jbStockSet(body, note) {
  const j = currentJob;
  if (!j || JB.busy) return;
  JB.stockBusy = true;
  jbRenderStock(j);
  try {
    if (JB.layout && typeof JB.layout.flush === "function") await JB.layout.flush();
    let job = jbUnwrap(await jbPost("/layout", body));
    // continuing on a used piece: the board usually sits on an old hole at 0,0 – arrange it into the free part
    if (body.stock_mode === "used" && (job.layout_messages || []).some((m) => m && m.code === "board_on_used_area")) {
      try { job = jbUnwrap(await jbPost("/layout/auto", { allow_rotate: true })); } catch (e) { /* the layout check says what is wrong */ }
    }
    JB.stockPick = false; JB.stockErr = "";
    jbApply(job);
  } catch (e) { JB.stockErr = (note || "Cuprextit") + ": " + e.message; }
  finally { JB.stockBusy = false; if (currentJob) jbRenderStock(currentJob); }
}
async function jbStockAction(method, path, body, msg) {
  try { await api(method, path, body); JB.stockErr = ""; }
  catch (e) { JB.stockErr = (msg || "Evidence cuprextitů") + ": " + e.message; }
  await jbStocksLoad(true);
  // the job's obstacles / layout check come with the job
  if (currentJob && currentJob.id === JB.jobId) {
    try { jbApply(await api("GET", jobUrl(currentJob.id))); } catch (e) { /* next refresh */ }
  }
}
function jbStockMaybeRows(s) {
  const maybe = (s.areas || []).filter((a) => a.status === "maybe");
  const byJob = new Map();
  for (const a of maybe) { const k = a.job_id || a.job_name || "?"; if (!byJob.has(k)) byJob.set(k, []); byJob.get(k).push(a); }
  const RES = { aborted: "byl zastaven", alarm: "skončil alarmem", disconnected: "se přerušil (odpojení)" };
  return [...byJob.values()].map((areas) => {
    const a = areas[0];
    const yes = el("button", { type: "button", class: "btn sm" }, "Ano, vyfrézováno");
    yes.onclick = () => Promise.all(areas.map((x) => api("POST", `/api/stocks/${encodeURIComponent(s.id)}/areas/${x.id}`, { status: "used" })))
      .catch((e) => { JB.stockErr = "Potvrzení: " + e.message; }).then(() => jbStockAction("GET", "/api/stocks"));
    const no = el("button", { type: "button", class: "btn sm ghost" }, "Ne, je volná");
    no.onclick = () => Promise.all(areas.map((x) => api("DELETE", `/api/stocks/${encodeURIComponent(s.id)}/areas/${x.id}`)))
      .catch((e) => { JB.stockErr = "Odebrání: " + e.message; }).then(() => jbStockAction("GET", "/api/stocks"));
    return el("div", { class: "jb-stock-maybe" },
      el("span", { text: `Job „${a.job_name || "?"}“ ${RES[a.result] || "se nedokončil"} – je jeho plocha vyfrézovaná?` }), yes, no);
  });
}
function jbRenderStock(j) {
  const host = jbStockHost();
  const boards = jbBoards(j) || [];
  if (!boards.length || j.type !== "pcb") { host.replaceChildren(); host.classList.add("hidden"); return; }
  host.classList.remove("hidden");
  if (!JB_STOCK.list && !JB_STOCK.loading) { jbStocksLoad(); }
  else if (Date.now() - JB_STOCK.ts > 15000 && !JB_STOCK.loading) jbStocksLoad();
  const list = JB_STOCK.list || [];
  const active = list.filter((s) => s.status === "active");
  const mode = j.stock_mode || null;
  const info = j.stock_info || null;
  const sig = JSON.stringify([j.id, mode, j.stock_id, j.stock, j.double_sided, j.stock_problem, info && [info.free_pct, info.status, info.areas && info.areas.length, info.maybe, info.name],
    list.map((s) => [s.id, s.name, s.status, s.free_pct, s.maybe, s.areas.length]), JB.stockPick, JB.stockBusy, JB.stockErr, JB_STOCK.err, !!JB_STOCK.list]);
  if (sig === JB_STOCK.sig && host.childNodes.length) return;
  JB_STOCK.sig = sig;
  const kids = [];
  const dbl = !!j.double_sided;
  const pick = JB.stockPick || !mode;
  if (!pick) {
    // the chosen piece in one line + "Změnit"
    const change = el("button", { type: "button", class: "btn sm ghost" }, "Změnit");
    change.onclick = () => { JB.stockPick = true; jbRenderStock(currentJob); };
    if (mode === "used" && info && !info.missing) {
      kids.push(el("div", { class: "jb-stock-line" }, jbStockMap(info, "", 28), el("span", { class: "jb-stock-k", text: "Cuprextit" }),
        el("b", { text: info.name }), el("span", { class: "hint", text: `${jbStockSize(info)} · ${jbStockFree(info)}` + (info.jobs ? ` · ${info.jobs} ${jbPlural(info.jobs, "předchozí job", "předchozí joby", "předchozích jobů")}` : "") }), change));
      kids.push(...jbStockMaybeRows(info));
    } else if (mode === "used") {
      kids.push(el("div", { class: "jb-stock-line" }, el("span", { class: "jb-stock-k", text: "Cuprextit" }), el("span", { class: "hint bad", text: "už není v evidenci" }), change));
    } else {
      kids.push(el("div", { class: "jb-stock-line" }, el("span", { class: "jb-stock-k", text: "Cuprextit" }), el("b", { text: "nový" }),
        el("span", { class: "hint", text: `${j.stock ? jbStockText(j.stock) + " · " : ""}po doběhnutí úlohy se zapíše do evidence – další job může použít zbytek` }), change));
    }
  } else {
    // choice: continue on an active piece first, then a new one
    const opts = [];
    for (const s of active.slice(0, 4)) {
      const b = el("button", { type: "button", class: "jb-stock-opt" + (mode === "used" && j.stock_id === s.id ? " on" : ""), "aria-pressed": String(mode === "used" && j.stock_id === s.id) },
        jbStockMap(s, "", 48), el("span", { class: "jb-stock-opt-t" }, el("b", { text: `Pokračovat na ${s.name}` }), el("span", { class: "hint", text: `${jbStockSize(s)} · ${jbStockFree(s)}` + (s.maybe ? " · čeká na potvrzení" : "") })));
      b.disabled = !!JB.stockBusy || dbl;
      if (dbl) b.title = "Oboustrannou desku zatím jen na nový cuprextit (při otáčení se cuprextit odlepí).";
      b.onclick = () => jbStockSet({ stock_mode: "used", stock_id: s.id }, "Pokračovat na cuprextitu");
      opts.push(b);
    }
    const nb = el("button", { type: "button", class: "jb-stock-opt" + (mode === "new" ? " on" : ""), "aria-pressed": String(mode === "new") },
      el("span", { class: "jb-stock-new", "aria-hidden": "true", text: "+" }),
      el("span", { class: "jb-stock-opt-t" }, el("b", { text: active.length ? "Nový cuprextit" : "Nový cuprextit do evidence" }),
        el("span", { class: "hint", text: `${jbStockText(j.stock && mode !== "used" ? j.stock : (JB_STOCK.def || jbDefStock()))} – rozměr změníš níž` })));
    nb.disabled = !!JB.stockBusy;
    nb.onclick = () => jbStockSet(mode === "used" || !j.stock ? { stock_mode: "new", stock: { w: +(JB_STOCK.def || {}).w || jbDefStock().w, h: +(JB_STOCK.def || {}).h || jbDefStock().h } } : { stock_mode: "new" }, "Nový cuprextit");
    opts.push(nb);
    kids.push(el("div", { class: "jb-stock-k2", text: active.length ? "Na čem budeš frézovat?" : "Cuprextit" }));
    kids.push(el("div", { class: "jb-stock-opts" }, ...opts));
    const notes = [];
    if (active.length) notes.push("Rozpracovaný cuprextit zůstává nalepený – nové desky se rozmístí do volné části, díry po předchozích jobech jsou šrafované.");
    else notes.push("Web si po doběhnutí úlohy zapamatuje, kde jsou díry, a další job pak může dofrézovat zbytek cuprextitu.");
    if (dbl && active.length) notes.push("Oboustrannou desku zatím jen na nový cuprextit.");
    kids.push(el("p", { class: "hint", text: notes.join(" ") }));
    const row = el("div", { class: "btnrow" });
    if (mode) {
      const cancel = el("button", { type: "button", class: "btn sm ghost" }, JB.stockPick ? "Zpět" : "Bez evidence");
      cancel.onclick = () => { JB.stockPick = false; jbRenderStock(currentJob); };
      row.append(cancel);
      if (JB.stockPick) {
        const off = el("button", { type: "button", class: "btn sm ghost" }, "Bez evidence");
        off.title = "Jako dřív – plocha se nikam nezapisuje.";
        off.onclick = () => jbStockSet({ stock_mode: null }, "Bez evidence");
        row.append(off);
      }
    }
    if (row.childNodes.length) kids.push(row);
  }
  // the evidence itself: retire a piece ("vzal jsem nový"), pending decisions of other pieces
  if (list.length) {
    const det = el("details", { class: "jb-stock-ev" });
    det.open = !!JB.stockEvOpen;
    det.addEventListener("toggle", () => { JB.stockEvOpen = det.open; });
    const retired = list.length - active.length;
    det.append(el("summary", { text: `Evidence cuprextitů · ${active.length} ${jbPlural(active.length, "rozpracovaný", "rozpracované", "rozpracovaných")}` + (retired ? `, ${retired} ${jbPlural(retired, "vyřazený", "vyřazené", "vyřazených")}` : "") }));
    const ul = el("ul", { class: "jb-stock-list" });
    for (const s of active) {
      const ret = el("button", { type: "button", class: "btn sm ghost" }, "Vyřadit");
      ret.title = "Cuprextit je spotřebovaný nebo jsi nalepil nový – další joby ho už nenabídnou.";
      ret.onclick = async () => {
        if (!await jbConfirm("Vyřadit cuprextit?", `${s.name} (${jbStockSize(s)}, ${jbStockFree(s)}) se už nebude nabízet. Joby, které na něm čekají, bude potřeba přepnout na jiný cuprextit.`, "Vyřadit")) return;
        jbStockAction("POST", `/api/stocks/${encodeURIComponent(s.id)}`, { status: "retired" }, "Vyřazení");
      };
      const li = el("li", { class: "jb-stock-item" }, jbStockMap(s),
        el("div", { class: "jb-stock-item-t" }, el("b", { text: s.name }),
          el("div", { class: "hint", text: `${jbStockSize(s)} · ${jbStockFree(s)} · ${s.jobs} ${jbPlural(s.jobs, "job", "joby", "jobů")}` + (s.created_at ? ` · od ${fmtDate(Date.parse(s.created_at) / 1000)}` : "") }),
          ...(s.id !== j.stock_id ? jbStockMaybeRows(s) : [])), ret);
      ul.append(li);
    }
    for (const s of list.filter((x) => x.status !== "active").slice(0, 5)) {
      const back = el("button", { type: "button", class: "btn sm ghost" }, "Vrátit");
      back.title = "Cuprextit je pořád na stroji – zase ho nabízet.";
      back.onclick = () => jbStockAction("POST", `/api/stocks/${encodeURIComponent(s.id)}`, { status: "active" }, "Vrácení");
      ul.append(el("li", { class: "jb-stock-item off" }, jbStockMap(s),
        el("div", { class: "jb-stock-item-t" }, el("span", { text: s.name }), el("div", { class: "hint", text: `${jbStockSize(s)} · vyřazený` })), back));
    }
    det.append(ul);
    kids.push(det);
  }
  if (JB.stockErr || JB_STOCK.err) kids.push(el("p", { class: "hint bad", role: "status", text: JB.stockErr || ("Evidence cuprextitů: " + JB_STOCK.err) }));
  host.replaceChildren(...kids);
}
