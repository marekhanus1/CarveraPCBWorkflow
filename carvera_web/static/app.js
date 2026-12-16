"use strict";
// Carvera Hub – vanilla JS frontend.
// Status: SSE (/api/events), read-only. Jobs + tool library via JSON API.
// The web never controls the machine; the only machine-affecting action is "Odeslat do Carvery".

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------- JS error capture (for bug reports)
const jsErrors = [];
function recordJsError(e) {
  jsErrors.push(Object.assign({ ts: new Date().toISOString() }, e));
  while (jsErrors.length > 50) jsErrors.shift();
}
window.addEventListener("error", (ev) => {
  recordJsError({ kind: "error", message: String(ev.message || (ev.error && ev.error.message) || ev.type),
    source: ev.filename || (ev.target && ev.target.src) || "", line: ev.lineno, col: ev.colno,
    stack: ev.error && ev.error.stack ? String(ev.error.stack) : undefined });
}, true);
window.addEventListener("unhandledrejection", (ev) => {
  const r = ev.reason;
  recordJsError({ kind: "unhandledrejection", message: String(r && r.message ? r.message : r),
    stack: r && r.stack ? String(r.stack) : undefined });
});

const CSRF = document.querySelector('meta[name="csrf-token"]').content;
let snap = {};
let audioCtx = null;
let toolBeepTimer = null;
const seenEvents = new Set();
let library = null;     // /api/library
let currentJob = null;  // job meta
let pollTimer = null;

// ---------------------------------------------------------------- helpers
function fmtTime(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}
function num(v, d = 3) { return (typeof v === "number") ? v.toFixed(d) : "–"; }
function toolName(n, name) {
  // The server sends one-line names; be defensive anyway (multi-line Controller tooltip,
  // "T3 · …" prefix duplicating the number).
  let t = String(name || "").split(/\r?\n/).map((x) => x.trim()).filter(Boolean).join(" · ");
  t = t.replace(new RegExp(`^T\\s*${n}\\s*[·:—–-]?\\s*`), "");
  return t;
}
function toolLabel(n, name) {
  if (n === undefined || n === null || n < 0) return "–";
  const t = toolName(n, name);
  return t ? `T${n} — ${t}` : `T${n}`;
}
function fmtSize(b) { return b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(1)} kB` : `${(b / 1048576).toFixed(1)} MB`; }
function fmtDate(ts) { return ts ? new Date(ts * 1000).toLocaleString() : "–"; }
function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const c of children) e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return e;
}
function logLine(text, err = false) {
  const li = el("li", { class: err ? "err" : "" }, el("span", { class: "t", text: new Date().toLocaleTimeString() }), text);
  const ul = $("log");
  ul.prepend(li);
  while (ul.children.length > 200) ul.lastChild.remove();
}

async function api(method, url, body) {
  const opts = { method, headers: { "X-CSRF-Token": CSRF } };
  if (body instanceof FormData) opts.body = body;
  else if (method !== "GET") { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body || {}); }
  let r, j;
  try {
    r = await fetch(url, opts);
    j = await r.json();
  } catch (e) {
    throw new Error(r ? `HTTP ${r.status}` : String(e));
  }
  if (!r.ok || j.ok === false) {
    const err = new Error(j.message || `HTTP ${r.status}`);
    err.code = j.error; err.status = r.status;
    throw err;
  }
  return j;
}

// ---------------------------------------------------------------- sound + notifications
function ensureAudio() {
  if (!audioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) audioCtx = new AC();
  }
  if (audioCtx && audioCtx.state === "suspended") audioCtx.resume();
}
function beep(pattern = [[880, 0.18], [0, 0.08], [880, 0.18]]) {
  ensureAudio();
  if (!audioCtx) return;
  let t = audioCtx.currentTime + 0.02;
  for (const [freq, dur] of pattern) {
    if (freq > 0) {
      const o = audioCtx.createOscillator(), g = audioCtx.createGain();
      o.type = "square"; o.frequency.value = freq;
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(0.25, t + 0.01);
      g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
      o.connect(g).connect(audioCtx.destination);
      o.start(t); o.stop(t + dur + 0.02);
    }
    t += dur;
  }
}
const SOUNDS = {
  tool: [[660, 0.2], [0, 0.08], [880, 0.2], [0, 0.08], [1100, 0.3]],
  done: [[523, 0.15], [659, 0.15], [784, 0.3]],
  alarm: [[1200, 0.25], [0, 0.1], [600, 0.25], [0, 0.1], [1200, 0.25], [0, 0.1], [600, 0.25]],
};

function notify(title, body, kind) {
  showBanner(`${title}: ${body}`, kind);
  beep(SOUNDS[kind] || SOUNDS.done);
  if ("Notification" in window && Notification.permission === "granted") {
    try {
      const n = new Notification(title, { body, tag: "carvera-" + kind, renotify: true, requireInteraction: kind !== "done" });
      n.onclick = () => { window.focus(); n.close(); };
    } catch (e) { /* some browsers need a service worker; banner + sound already shown */ }
  }
}
function showBanner(text, kind) {
  const b = $("banner");
  b.className = "banner" + (kind === "alarm" ? " alarm" : kind === "done" ? " ok" : "");
  $("banner-text").textContent = text;
}
$("banner-close").onclick = () => $("banner").classList.add("hidden");

function updateNotifyButton() {
  const btn = $("btn-notify");
  if (!("Notification" in window)) { btn.textContent = "Notifikace nepodporované"; btn.disabled = true; return; }
  if (!window.isSecureContext) { btn.textContent = "Notifikace jen na localhost/HTTPS (zvuk + banner fungují)"; btn.disabled = false; return; }
  btn.textContent = Notification.permission === "granted" ? "Notifikace povoleny ✓" : "Povolit notifikace";
}
$("btn-notify").onclick = async () => {
  ensureAudio(); // user gesture unlocks audio as well
  if ("Notification" in window && window.isSecureContext && Notification.permission !== "granted") {
    try { await Notification.requestPermission(); } catch (e) {}
  }
  updateNotifyButton();
  logLine("Zvuk odemčen" + (("Notification" in window) ? `, notifikace: ${Notification.permission}` : ""));
};
$("btn-sound").onclick = () => { ensureAudio(); beep(SOUNDS.tool); };
document.addEventListener("click", ensureAudio, { once: true });

// ---------------------------------------------------------------- events
function handleEvent(ev) {
  // ids restart with every server process -> dedupe by (boot, id)
  const key = ev.id ? `${ev.boot || ""}:${ev.id}` : null;
  if (key && seenEvents.has(key)) return;
  if (key) seenEvents.add(key);
  switch (ev.type) {
    case "tool_change":
      logLine(`Výměna nástroje: ${toolLabel(ev.tool, ev.name)}`, true);
      notify("Výměna nástroje", `Je potřeba vyměnit tool ${toolLabel(ev.tool, ev.name)} (proveď v Controlleru)`, "tool"); break;
    case "tool_change_done":
      $("banner").classList.add("hidden");
      logLine(`Výměna nástroje hotová${ev.tool >= 0 ? ` (T${ev.tool})` : ""}`); break;
    case "tool_change_cancelled":
      $("banner").classList.add("hidden");
      logLine(`Výměna nástroje zrušena${ev.tool >= 0 ? ` (T${ev.tool})` : ""}`, true); break;
    case "job_started":
      logLine(`Úloha spuštěna: ${ev.file || ""}`); break;
    case "job_finished":
      logLine(`Úloha dokončena: ${ev.file || ""}`);
      notify("Úloha dokončena", ev.file || "", "done"); break;
    case "job_aborted":
      logLine(`Úloha přerušena: ${ev.file || ""} ${ev.line ? "(" + ev.line + ")" : ""}`, true);
      notify("Úloha přerušena", `${ev.file || ""} ${ev.line ? "(" + ev.line + ")" : ""}`, "alarm"); break;
    case "alarm":
      logLine(`ALARM: ${ev.message || "stroj je v alarmu"}`, true);
      notify("ALARM", ev.message || "Stroj je v alarmu", "alarm"); break;
    case "connected": logLine("Carvera připojena"); break;
    case "disconnected": logLine("Carvera odpojena", true); break;
    case "upload_started": logLine(`Odesílám do Carvery: ${ev.remote}`); break;
    case "upload_done":
      logLine(`Nahráno a vybráno v Controlleru: ${ev.remote}`);
      showBanner(`Soubor ${ev.file} je v Carveře a vybraný v Controlleru — spusť úlohu tam.`, "done");
      if (currentJob) loadJob(currentJob.id);
      break;
    case "upload_unknown":
      logLine(`Přenos ${ev.file}: nepotvrzeno – ${ev.message || "zkontroluj Controller"}`, true);
      if (ev.reason === "watchdog") showBanner(`Přenos ${ev.file}: ${ev.message || "nepotvrzeno – zkontroluj Controller"}`, "alarm");
      if (currentJob) loadJob(currentJob.id);
      break;
    case "job_generated":
      logLine(`Job „${ev.name}“: ${ev.status === "ready" ? "G-code vygenerován" : "chyba generování"}`, ev.status !== "ready");
      if (currentJob && currentJob.id === ev.job_id) loadJob(ev.job_id);
      refreshJobList();
      break;
    default: logLine(`${ev.type}`);
  }
}

// ---------------------------------------------------------------- status rendering
function render(s) {
  snap = s;
  const connected = !!s.connected;
  $("conn").textContent = s.ready === false ? "Controller startuje…" : (connected ? "Připojeno" : "Odpojeno");
  $("conn").className = "badge " + (connected ? "on" : "off");
  // firmware reports Idle during G04 dwells / spindle spin-down inside a running job
  $("state").textContent = (s.state === "Idle" && s.playing) ? "Run (prodleva)" : (s.state || "N/A");
  $("state").className = "badge s-" + (s.state || "NA");
  $("fake").classList.toggle("hidden", !s.fake);
  $("fake-card").classList.toggle("hidden", !s.fake);

  const p = s.progress || {};
  $("file").textContent = s.file || "–";
  const pct = Math.max(0, Math.min(100, p.percent || 0));
  $("progress-bar").style.width = (s.playing ? pct : 0) + "%";
  $("progress-text").textContent = s.playing ? `${pct} %` : (s.file ? "neběží" : "žádný soubor");
  $("elapsed").textContent = fmtTime(p.seconds);
  $("remaining").textContent = (s.playing && p.remaining) ? fmtTime(p.remaining) : "–";
  $("lines").textContent = (p.lines === null || p.lines === undefined || p.lines < 0) ? "–" : p.lines;

  const w = s.wpos || {}, m = s.mpos || {};
  $("wx").textContent = num(w.x); $("wy").textContent = num(w.y); $("wz").textContent = num(w.z);
  $("mx").textContent = num(m.x); $("my").textContent = num(m.y); $("mz").textContent = num(m.z);
  $("rpm").textContent = `${Math.round(s.spindle_rpm || 0)} ot/min`;
  $("feed").textContent = `${Math.round(s.feed || 0)} mm/min`;
  $("tool").textContent = connected ? toolLabel(s.tool, s.tool_name) : "–";
  // target tool is only meaningful while the machine waits for the change (state Tool)
  $("target-tool").textContent = (connected && s.state === "Tool") ? toolLabel(s.target_tool, s.target_tool_name) : "–";
  $("auto-ext").textContent = connected ? (s.auto_ext_out ? "zapnuto (odsávání jede s vřetenem)" : "vypnuto") : "–";
  $("fw-version").textContent = connected && (s.model || s.firmware_version)
    ? [s.model, s.firmware_version].filter(Boolean).join(" / ") : "–";
  $("ctl-version").textContent = s.controller_version || "–";

  const inTool = connected && s.state === "Tool";
  $("tool-card").classList.toggle("hidden", !inTool);
  if (inTool) {
    $("tool-card-text").textContent = toolLabel(s.target_tool, s.target_tool_name);
    $("tool-card-current").textContent = toolLabel(s.tool, s.tool_name);
    document.title = `⚠ Vyměň T${s.target_tool} – Carvera`;
    if (!toolBeepTimer) toolBeepTimer = setInterval(() => beep(SOUNDS.tool), 30000);
  } else {
    document.title = s.playing ? `${p.percent || 0} % – Carvera` : "Carvera Hub";
    if (toolBeepTimer) { clearInterval(toolBeepTimer); toolBeepTimer = null; }
  }
  const inAlarm = connected && s.state === "Alarm";
  $("alarm-card").classList.toggle("hidden", !inAlarm);
  if (inAlarm) $("alarm-text").textContent = s.alarm_message || "";

  const up = s.upload || {};
  const UP = { uploading: "nahrává se…", done: "hotovo ✓", unknown: "nepotvrzeno ⚠", error: "chyba" };
  $("upload-state").textContent = up.state && up.state !== "idle"
    ? `${UP[up.state] || up.state} ${up.file || ""} ${up.message || ""}` : (s.busy ? "Controller zaneprázdněn" : "–");
  updateSendButton();
}

function sendBlockReason() {
  const s = snap;
  if (!s.connected) return "Carvera není připojená v Controlleru.";
  if (s.state !== "Idle" || s.playing) return `Stroj není v Idle (stav ${s.state}).`;
  if (s.upload_in_progress || s.busy) return "Probíhá jiný přenos.";
  if (s.popup_open) return "V Controlleru je otevřený dialog.";
  return "";
}
function updateSendButton() {
  const btn = $("btn-send");
  if (!btn) return;
  const reason = sendBlockReason();
  btn.disabled = !!reason || !(currentJob && currentJob.ready);
  btn.title = reason;
}

// ---------------------------------------------------------------- navigation
function showView(name) {
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("hidden", v.id !== "view-" + name));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === name));
  if (name === "jobs") { refreshJobList(); loadLibrary(); }
  if (name === "library") loadLibrary();
  if (location.hash !== "#" + name && !(name === "jobs" && location.hash.startsWith("#jobs/"))) history.replaceState(null, "", "#" + name);
}
document.querySelectorAll(".tab").forEach((t) => { t.onclick = () => showView(t.dataset.view); });

// ---------------------------------------------------------------- jobs list
const STATUS_LABELS = { draft: "rozpracováno", generating: "generuje se…", ready: "připraveno", error: "chyba" };

async function refreshJobList() {
  let jobs;
  try { jobs = await api("GET", "/api/jobs"); } catch (e) { logLine("Joby: " + e.message, true); return; }
  const ul = $("job-list");
  ul.replaceChildren();
  if (!jobs.length) ul.append(el("li", { class: "hint", text: "Zatím žádné joby." }));
  for (const j of jobs) {
    const li = el("li", { class: "job-item" + (currentJob && currentJob.id === j.id ? " active" : ""), onclick: () => openJob(j.id) },
      el("div", { class: "job-item-name", text: j.name }),
      el("div", { class: "job-item-meta" },
        el("span", { class: "tag", text: j.type === "pcb" ? "PCB" : "G-code" }), " ",
        el("span", { class: "tag st-" + j.status, text: STATUS_LABELS[j.status] || j.status }), " ",
        fmtDate(j.created), j.uploads ? ` · odesláno ${j.uploads}×` : ""));
    ul.append(li);
  }
}

async function createJob(type) {
  const name = $("new-job-name").value.trim() || (type === "pcb" ? "Deska" : "G-code");
  try {
    const j = await api("POST", "/api/jobs", { name, type });
    $("new-job-name").value = "";
    await refreshJobList();
    openJob(j.id);
  } catch (e) { showBanner("Vytvoření jobu: " + e.message, "alarm"); }
}
$("btn-new-pcb").onclick = () => createJob("pcb");
$("btn-new-gcode").onclick = () => createJob("gcode");

function openJob(id) {
  history.replaceState(null, "", "#jobs/" + id);
  $("send-msg").textContent = "";
  loadJob(id);
}

// ---------------------------------------------------------------- job detail
async function loadJob(id) {
  let j;
  try { j = await api("GET", `/api/jobs/${id}`); } catch (e) {
    if (e.status === 404 || e.status === 400) { currentJob = null; renderJob(); history.replaceState(null, "", "#jobs"); }
    logLine("Job: " + e.message, true); return;
  }
  const changedJob = !currentJob || currentJob.id !== j.id;
  const prevStatus = changedJob ? null : currentJob.status;
  currentJob = j;
  // keep the job list badge in sync even if the job_generated SSE event was missed
  // (page open across a server restart, SSE reconnect) - otherwise it stays "rozpracováno"
  if (prevStatus !== null && prevStatus !== j.status) refreshJobList();
  if (!library) await loadLibrary();
  renderJob(changedJob);
  document.querySelectorAll(".job-item").forEach((li) => li.classList.remove("active"));
  clearTimeout(pollTimer);
  if (j.status === "generating") pollTimer = setTimeout(() => loadJob(id), 1500);
}

function fillToolSelect(sel, role, value) {
  sel.replaceChildren();
  const types = (library.roles || {})[role] || [];
  for (const t of library.tools.filter((t) => types.includes(t.type))) {
    sel.append(el("option", { value: t.id, text: `${t.name} (${t.id})` }));
  }
  sel.value = value || library.defaults[role] || "";
}

function renderJob(resetForm = false) {
  const j = currentJob;
  $("job-empty").classList.toggle("hidden", !!j);
  $("job-body").classList.toggle("hidden", !j);
  if (!j) return;
  $("job-name").textContent = j.name;
  $("job-id").textContent = `${j.id} · vytvořeno ${fmtDate(j.created)}`;
  $("job-status").textContent = STATUS_LABELS[j.status] || j.status;
  $("job-status").className = "badge st-" + j.status;
  const pcb = j.type === "pcb";
  $("pcb-inputs").classList.toggle("hidden", !pcb);
  $("gcode-inputs").classList.toggle("hidden", pcb);

  for (const span of document.querySelectorAll(".in-state")) {
    const inp = (j.inputs || {})[span.dataset.state];
    span.textContent = inp ? `✓ ${inp.original} (${fmtSize(inp.size)})` : "–";
  }
  if (resetForm) document.querySelectorAll("#job-body input[type=file]").forEach((f) => { f.value = ""; });

  if (pcb) {
    const sel = j.selection || {};
    if (resetForm || !document.querySelector("[data-tool-role] option")) {
      document.querySelectorAll("[data-tool-role]").forEach((s) => fillToolSelect(s, s.dataset.toolRole, (sel.tools || {})[s.dataset.toolRole]));
      const o = sel.options || {};
      $("opt-m118").checked = o.m118_tool_messages !== undefined ? o.m118_tool_messages : true;
      $("opt-autoext").checked = !!o.auto_ext_out;
    }
    renderDrills(j, resetForm);
    const gen = j.status === "generating";
    $("btn-generate").disabled = gen || !Object.keys(j.inputs || {}).length;
    $("gen-state").textContent = gen ? "⏳ pcb2gcode běží…" : "";
  }

  // error
  const err = j.error;
  $("job-error").classList.toggle("hidden", !err);
  if (err) {
    $("job-error").replaceChildren(el("b", { text: "Chyba generování: " }), err.message || "");
    if (err.stderr) $("job-error").append(el("pre", { text: err.stderr }));
  }

  // result
  const res = j.result;
  const tools = pcb ? (res ? res.tools : null) : j.gcode_tools;
  $("job-result").classList.toggle("hidden", !j.ready && !(tools && tools.length));
  $("warnings").replaceChildren(...((res && res.warnings) || []).map((w) => el("li", { text: w })));
  $("tools-table").replaceChildren(...(tools || []).map((t) => el("tr", {},
    el("td", { text: `T${t.number}` }), el("td", { text: t.name || "–" }), el("td", { text: t.type || t.category || "" }),
    el("td", { text: t.diameter != null ? `${t.diameter} mm` : "" }), el("td", { text: (t.operations || []).join(", ") }))));
  if (!(tools && tools.length)) $("tools-table").append(el("tr", {}, el("td", { colspan: "5", class: "hint", text: pcb ? "–" : "Hlavička souboru neobsahuje tabulku nástrojů." })));
  const secs = (res && res.sections) || [];
  $("sections-box").classList.toggle("hidden", !secs.length);
  $("sections-table").replaceChildren(...secs.map((s) => el("tr", {},
    el("td", { text: s.operation }), el("td", { text: s.tool_numbers.map((n) => "T" + n).join(", ") }),
    el("td", { text: `${s.start_line}–${s.end_line}` }))));
  $("svgs").replaceChildren(...((res && res.svgs) || []).map((name) => el("figure", {},
    el("img", { src: `/api/jobs/${j.id}/svg/${encodeURIComponent(name)}`, alt: name, loading: "lazy" }),
    el("figcaption", { text: name }))));
  $("stderr-box").classList.toggle("hidden", !(res && res.stderr));
  $("stderr").textContent = (res && res.stderr) || "";
  $("dl-gcode").href = `/api/jobs/${j.id}/gcode`;
  $("dl-tools").href = `/api/jobs/${j.id}/tools.json`;
  $("dl-tools").classList.toggle("hidden", !pcb || !res);
  $("dl-gcode").classList.toggle("hidden", !j.ready);
  $("dl-zip").href = `/api/jobs/${j.id}/zip`;

  // send
  $("send-box").classList.toggle("hidden", !j.ready);
  $("upload-history").replaceChildren(...(j.uploads || []).slice().reverse().map((u) => el("li", { class: u.status === "unknown" ? "err" : "" },
    el("span", { class: "t", text: fmtDate(u.ts) }), `${u.remote} – ${({ uploading: "nahrává se…", done: "nahráno ✓", unknown: "nepotvrzeno" })[u.status] || u.status}`)));
  updateSendButton();
}

function renderDrills(j, reset) {
  const sizes = j.drill_sizes || [];
  $("drill-box").classList.toggle("hidden", !sizes.length);
  if (!sizes.length) return;
  $("drill-sizes").replaceChildren(...sizes.map((s) => el("tr", {}, el("td", { text: `${s.label} mm` }), el("td", { text: s.count }))));
  const box = $("drill-avail");
  if (!reset && box.dataset.job === j.id && box.children.length) return;
  box.dataset.job = j.id;
  const libDrills = library.tools.filter((t) => t.type === "drill");
  const cands = new Map();
  for (const t of libDrills) cands.set(+t.diameter_mm.toFixed(3), `${t.name}`);
  for (const s of sizes) if (!cands.has(+s.diameter.toFixed(3))) cands.set(+s.diameter.toFixed(3), "není v knihovně");
  const chosen = (j.selection && j.selection.drills_available) || null;
  const matching = libDrills.map((t) => t.diameter_mm).filter((d) => sizes.some((s) => Math.abs(s.diameter - d) <= 5e-4));
  const def = chosen || (matching.length ? matching : libDrills.map((t) => t.diameter_mm));
  box.replaceChildren(...[...cands.entries()].sort((a, b) => a[0] - b[0]).map(([d, label]) => {
    const cb = el("input", { type: "checkbox", value: String(d) });
    cb.checked = def.some((x) => Math.abs(x - d) <= 5e-4);
    return el("label", { class: "check" }, cb, ` ${d} mm – ${label}`);
  }));
}

document.querySelectorAll("#job-body input[type=file]").forEach((inp) => {
  inp.onchange = async () => {
    const f = inp.files[0];
    if (!f || !currentJob) return;
    const role = inp.dataset.role;
    const span = document.querySelector(`.in-state[data-state="${role}"]`);
    span.textContent = `nahrávám ${f.name}…`;
    const fd = new FormData(); fd.append("file", f, f.name);
    try {
      await api("POST", `/api/jobs/${currentJob.id}/files/${role}`, fd);
      if (role === "drill") $("drill-avail").dataset.job = "";
      await loadJob(currentJob.id);
      refreshJobList();
    } catch (e) { span.textContent = "✗ " + e.message; inp.value = ""; }
  };
});

$("btn-generate").onclick = async () => {
  if (!currentJob) return;
  const tools = {};
  document.querySelectorAll("[data-tool-role]").forEach((s) => { if (s.value) tools[s.dataset.toolRole] = s.value; });
  let drills = null;
  if (currentJob.drill_sizes && currentJob.drill_sizes.length) {
    drills = [...document.querySelectorAll("#drill-avail input:checked")].map((c) => Number(c.value));
    if (!drills.length) { showBanner("Vyber aspoň jeden dostupný vrták.", "alarm"); return; }
  }
  const options = { m118_tool_messages: $("opt-m118").checked, auto_ext_out: $("opt-autoext").checked };
  try {
    await api("POST", `/api/jobs/${currentJob.id}/generate`, { tools, drills_available: drills, options });
    loadJob(currentJob.id);
  } catch (e) { showBanner("Generování: " + e.message, "alarm"); }
};

$("btn-send").onclick = async () => {
  if (!currentJob) return;
  $("btn-send").disabled = true;
  try {
    const r = await api("POST", `/api/jobs/${currentJob.id}/send`, {});
    $("send-msg").textContent = `${r.remote}: nahrává se… Po dokončení bude soubor vybraný v Controlleru — spusť úlohu tam.`;
    showBanner(r.message, "done");
  } catch (e) { $("send-msg").textContent = "✗ " + e.message; showBanner("Odeslání: " + e.message, "alarm"); }
  loadJob(currentJob.id);
  refreshJobList();
};

$("btn-rename").onclick = async () => {
  if (!currentJob) return;
  const name = prompt("Nový název jobu:", currentJob.name);
  if (!name) return;
  try { await api("POST", `/api/jobs/${currentJob.id}/rename`, { name }); loadJob(currentJob.id); refreshJobList(); }
  catch (e) { showBanner("Přejmenování: " + e.message, "alarm"); }
};
$("btn-delete").onclick = async () => {
  if (!currentJob) return;
  if (!confirm(`Smazat job „${currentJob.name}“ včetně všech jeho souborů? (Soubory už nahrané v Carveře zůstanou.)`)) return;
  try {
    await api("DELETE", `/api/jobs/${currentJob.id}`, {});
    currentJob = null; renderJob(); history.replaceState(null, "", "#jobs"); refreshJobList();
  } catch (e) { showBanner("Smazání: " + e.message, "alarm"); }
};

// ---------------------------------------------------------------- tool library
const TYPE_LABELS = { vbit: "V-bit", endmill: "End mill", drill: "Drill" };
let editingTool = null;

async function loadLibrary() {
  try { library = await api("GET", "/api/library"); } catch (e) { showBanner("Knihovna nástrojů: " + e.message, "alarm"); return; }
  renderLibrary();
}
function renderLibrary() {
  $("lib-path").textContent = library.path;
  $("lib-table").replaceChildren(...library.tools.map((t) => {
    const roles = Object.entries(library.defaults).filter(([, id]) => id === t.id).map(([r]) => r);
    return el("tr", {},
      el("td", { class: "mono", text: t.id }), el("td", { text: t.name + (roles.length ? ` [${roles.join(", ")}]` : "") }),
      el("td", { text: TYPE_LABELS[t.type] || t.type }), el("td", { text: t.diameter_mm }), el("td", { text: t.spindle_rpm }),
      el("td", { text: t.feed_mm_min }), el("td", { text: t.plunge_mm_min ?? "" }), el("td", { text: t.stepdown_mm ?? "" }),
      el("td", { text: t.depth_mm ?? "" }),
      el("td", {}, el("button", { class: "small", text: "Upravit", onclick: () => editTool(t) }), " ",
        el("button", { class: "small danger", text: "Smazat", onclick: () => removeTool(t) })));
  }));
  document.querySelectorAll("[data-default-role]").forEach((s) => fillToolSelect(s, s.dataset.defaultRole, library.defaults[s.dataset.defaultRole]));
}
function editTool(t) {
  editingTool = t.id;
  const f = $("tool-form");
  for (const inp of f.elements) if (inp.name) inp.value = t[inp.name] ?? "";
  f.elements.id.disabled = true;
  $("tool-form-title").textContent = `Upravit nástroj ${t.id}`;
  $("tool-form-msg").textContent = "";
  f.scrollIntoView({ behavior: "smooth" });
}
function resetToolForm() {
  editingTool = null;
  const f = $("tool-form");
  f.reset(); f.elements.id.disabled = false;
  $("tool-form-title").textContent = "Přidat nástroj";
}
$("tool-cancel").onclick = () => { resetToolForm(); $("tool-form-msg").textContent = ""; };
$("tool-form").onsubmit = async (e) => {
  e.preventDefault();
  const f = $("tool-form");
  const data = {};
  for (const inp of f.elements) {
    if (!inp.name || inp.disabled) continue;
    let v = inp.value.trim();
    if (["diameter_mm", "spindle_rpm", "feed_mm_min", "plunge_mm_min", "stepdown_mm", "depth_mm", "angle_deg"].includes(inp.name)) {
      if (v === "") { if (editingTool) data[inp.name] = null; continue; }
      const n = Number(v.replace(",", "."));
      data[inp.name] = Number.isFinite(n) ? n : v;
    } else data[inp.name] = v;
  }
  try {
    library = editingTool ? await api("PUT", `/api/library/tools/${encodeURIComponent(editingTool)}`, data)
      : await api("POST", "/api/library/tools", data);
    $("tool-form-msg").textContent = "✓ Uloženo";
    resetToolForm(); renderLibrary();
  } catch (err) { $("tool-form-msg").textContent = "✗ " + err.message; }
};
async function removeTool(t) {
  if (!confirm(`Smazat nástroj ${t.name} (${t.id}) z knihovny?`)) return;
  try { library = await api("DELETE", `/api/library/tools/${encodeURIComponent(t.id)}`, {}); renderLibrary(); }
  catch (e) { showBanner("Smazání nástroje: " + e.message, "alarm"); }
}
$("btn-save-defaults").onclick = async () => {
  const d = {};
  document.querySelectorAll("[data-default-role]").forEach((s) => { d[s.dataset.defaultRole] = s.value || null; });
  try { library = await api("PUT", "/api/library/defaults", d); renderLibrary(); $("defaults-msg").textContent = "✓ Uloženo"; }
  catch (e) { $("defaults-msg").textContent = "✗ " + e.message; }
};

// ---------------------------------------------------------------- bug reports
function clientInfo() {
  return {
    url: location.href, view: (document.querySelector(".tab.active") || {}).dataset?.view || "",
    viewport: `${window.innerWidth}x${window.innerHeight} @${window.devicePixelRatio}`,
    language: navigator.language, time: new Date().toString(), secure_context: window.isSecureContext,
    notification: ("Notification" in window) ? Notification.permission : "unsupported",
    job_open: currentJob ? currentJob.id : null,
    js_errors: jsErrors.slice(),
    ui_log: [...$("log").children].slice(0, 50).map((li) => li.textContent),
  };
}
async function openBugDialog() {
  $("bug-msg").textContent = ""; $("bug-msg").className = "val bug-msg";
  $("bug-submit").disabled = false;
  const sel = $("bug-job");
  sel.replaceChildren(el("option", { value: "", text: "— žádný —" }));
  try {
    const jobs = await api("GET", "/api/jobs");
    for (const j of jobs) sel.append(el("option", { value: j.id, text: `${j.name} (${j.id})` }));
  } catch (e) { /* the report still works without the job list */ }
  if (currentJob) sel.value = currentJob.id;
  $("bug-attach").checked = false;
  updateBugAttach();
  $("bug-dialog").showModal();
  $("bug-desc").focus();
}
function updateBugAttach() { $("bug-attach").disabled = !$("bug-job").value; if (!$("bug-job").value) $("bug-attach").checked = false; }
$("bug-job").onchange = updateBugAttach;
$("btn-bug").onclick = openBugDialog;
$("bug-cancel").onclick = () => $("bug-dialog").close();
$("bug-form").onsubmit = async (e) => {
  e.preventDefault();
  const description = $("bug-desc").value.trim();
  if (!description) { $("bug-msg").textContent = "Popiš prosím problém."; $("bug-msg").className = "val bug-msg err"; return; }
  $("bug-submit").disabled = true;
  $("bug-msg").textContent = "Ukládám…"; $("bug-msg").className = "val bug-msg";
  try {
    const r = await api("POST", "/api/bugreport", {
      description, job_id: $("bug-job").value || null, attach_job: $("bug-attach").checked, client: clientInfo() });
    $("bug-msg").textContent = r.message; $("bug-msg").className = "val bug-msg ok";
    $("bug-desc").value = "";
    logLine(r.message);
    refreshBugList();
  } catch (err) {
    $("bug-msg").textContent = "✗ " + err.message; $("bug-msg").className = "val bug-msg err";
    $("bug-submit").disabled = false;
  }
};
async function refreshBugList() {
  let list;
  try { list = await api("GET", "/api/bugreports"); } catch (e) { return; }
  $("bug-list").replaceChildren(...(list.length ? list.map((b) => el("li", {},
    el("span", { class: "t", text: fmtDate(b.created) }), el("span", { class: "mono", text: b.name }), " – ", b.summary || ""))
    : [el("li", { class: "hint", text: "Zatím žádná hlášení." })]));
}

// ---------------------------------------------------------------- fake scenarios
document.querySelectorAll("[data-scenario]").forEach((b) => {
  b.onclick = async () => {
    try { await api("POST", "/api/fake/scenario", { name: b.dataset.scenario }); logLine(`Fake scénář: ${b.dataset.scenario}`); }
    catch (e) { logLine(`Fake scénář ${b.dataset.scenario}: ${e.message}`, true); }
  };
});

// ---------------------------------------------------------------- stream
function connect() {
  const es = new EventSource("/api/events");
  es.addEventListener("state", (e) => render(JSON.parse(e.data)));
  es.addEventListener("event", (e) => handleEvent(JSON.parse(e.data)));
  es.onopen = () => logLine("Spojení s web serverem OK");
  es.onerror = () => { $("conn").textContent = "Web server nedostupný"; $("conn").className = "badge off"; };
}

updateNotifyButton();
render({});
connect();
refreshBugList();
function route() {
  const h = location.hash.slice(1);
  if (h.startsWith("jobs/")) { showView("jobs"); if (!currentJob || currentJob.id !== h.slice(5)) openJob(h.slice(5)); }
  else if (["jobs", "library", "status"].includes(h)) showView(h);
}
window.addEventListener("hashchange", route);
route();
