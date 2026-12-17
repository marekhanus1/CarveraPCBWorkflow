"use strict";
// Carvera Hub – vanilla JS frontend.
// Status: SSE (/api/events), read-only. Jobs + tool library via JSON API.
// The web never controls the machine; the only machine-affecting action is "Odeslat do Carvery".

const $ = (id) => document.getElementById(id);
const LOCALE = "cs-CZ";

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

let csrfToken = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
let snap = {};
let audioCtx = null;
let toolBeepTimer = null;   // repeating beep while the machine waits in state Tool
let alarmBeepTimer = null;  // repeating beep while the machine is in Alarm
const seenEvents = new Set();
const SEEN_MAX = 500;
let library = null;     // /api/library
let currentJob = null;  // job meta shown in the detail (always the one in selectedJobId, or null)
let selectedJobId = null; // job requested by the user / URL
let loadSeq = 0;        // sequence number of the latest job detail request (stale responses are ignored)
let pollTimer = null;
let infoFake = false;   // /api/info says fake server
let limits = { gerber_mb: 20, gcode_mb: 200 }; // upload limits (overridden by /api/info)
let sdTranslit = {};    // /api/info.sd_translit: core._TRANSLIT for the SD name preview
let jobsCache = [];     // last /api/jobs (for search + filter)
let jobFilter = "all";
let toolSince = null;   // client ms since the machine waits for a tool change
let alarmSince = null;  // client ms since the machine is in Alarm
let offline = false;    // SSE stream to the web server is down -> everything shown is stale
let everOnline = false;
let bootId = null;      // web server process id (changes on restart -> new CSRF token)
let clockSkew = 0;      // seconds: client clock - server clock (from snapshot ts)
let es = null;
let reconnectTimer = null;
let sendPending = false; // "Odeslat do Carvery" message waits for upload_done / upload_unknown

// ---------------------------------------------------------------- helpers
function fmtTime(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}
function fmtShort(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(sec / 60), s = sec % 60;
  return m >= 60 ? fmtTime(sec) : `${m}:${String(s).padStart(2, "0")}`;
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
  return t ? `T${n} – ${t}` : `T${n}`;
}
function fmtSize(b) { return b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(1)} kB` : `${(b / 1048576).toFixed(1)} MB`; }
function sameDay(a, b) { return a.toDateString() === b.toDateString(); }
function fmtDate(ts) { return ts ? new Date(ts * 1000).toLocaleString(LOCALE) : "–"; }
function fmtClock(ms) {
  // time of day; prepend the date when it is not today
  const d = new Date(ms);
  return sameDay(d, new Date()) ? d.toLocaleTimeString(LOCALE)
    : d.toLocaleString(LOCALE, { day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
function fmtEta(remainingSec) {
  const d = new Date(Date.now() + remainingSec * 1000);
  return sameDay(d, new Date()) ? d.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleString(LOCALE, { weekday: "short", day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" });
}
function serverToClientMs(ts) { return (ts + clockSkew) * 1000; }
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
const SVGNS = "http://www.w3.org/2000/svg";
function icon(name, cls = "i sm") {
  const s = document.createElementNS(SVGNS, "svg");
  s.setAttribute("class", cls);
  s.setAttribute("aria-hidden", "true");
  const u = document.createElementNS(SVGNS, "use");
  u.setAttribute("href", "#i-" + name);
  s.append(u);
  return s;
}
function setMsg(id, text, kind) {
  const m = $(id);
  m.textContent = text || "";
  m.classList.toggle("ok", kind === "ok");
  m.classList.toggle("err", kind === "err");
}
function logLine(text, err = false, kind = "", atMs = null) {
  const ts = atMs || Date.now();
  const li = el("li", { class: err ? "err" : "", "data-ts": String(ts) },
    el("span", { class: "t", text: fmtClock(ts) }),
    el("span", { class: "d " + (kind || (err ? "alarm" : "")) }),
    el("span", { class: "m", text }));
  const ul = $("log");
  // newest first; replayed events (catch-up after an SSE gap) are put where their time belongs
  let before = null;
  for (const c of ul.children) { if (Number(c.dataset.ts || 0) <= ts) { before = c; break; } }
  ul.insertBefore(li, before);
  while (ul.children.length > 200) ul.lastChild.remove();
}
function isJobId(id) { return typeof id === "string" && /^\d{8}-\d{6}-[0-9a-f]{6}$/.test(id); }
function jobUrl(id, suffix = "") { return `/api/jobs/${encodeURIComponent(id)}${suffix}`; }

// ---------------------------------------------------------------- API + CSRF
function apiError(j, status) {
  const err = new Error((j && j.message) || `HTTP ${status}`);
  err.code = j && j.error; err.status = status;
  return err;
}
let csrfRefreshing = null;
// New token after a web server restart. Returns true when a fresh token was obtained.
function refreshCsrf() {
  if (!csrfRefreshing) {
    csrfRefreshing = (async () => {
      try {
        const r = await fetch("/api/csrf", { cache: "no-store", headers: { Accept: "application/json" } });
        if (r.ok) {
          const j = await r.json();
          if (j && typeof j.token === "string" && j.token) {
            csrfToken = j.token;
            $("reload-banner").classList.add("hidden");
            return true;
          }
        }
      } catch (e) { /* fall through to the reload banner */ }
      $("reload-banner").classList.remove("hidden");
      return false;
    })().finally(() => { csrfRefreshing = null; });
  }
  return csrfRefreshing;
}
async function api(method, url, body, retried = false) {
  const opts = { method, headers: { "X-CSRF-Token": csrfToken } };
  if (body instanceof FormData) opts.body = body;
  else if (method !== "GET") { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body || {}); }
  let r, j;
  try {
    r = await fetch(url, opts);
    j = await r.json();
  } catch (e) {
    throw new Error(r ? `HTTP ${r.status}` : "Web server nedostupný");
  }
  if (r.status === 403 && j && j.error === "bad_csrf" && !retried && await refreshCsrf()) {
    return api(method, url, body, true);
  }
  if (!r.ok || (j && j.ok === false)) throw apiError(j, r.status);
  return j;
}
// File upload with progress (XHR: fetch has no upload progress).
function apiUpload(url, file, onProgress, retried = false) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("X-CSRF-Token", csrfToken);
    if (onProgress && xhr.upload) xhr.upload.onprogress = (e) => { if (e.lengthComputable && e.total) onProgress(e.loaded / e.total); };
    xhr.onload = () => {
      let j = null;
      try { j = JSON.parse(xhr.responseText); } catch (e) { /* not JSON */ }
      if (xhr.status === 403 && j && j.error === "bad_csrf" && !retried) {
        refreshCsrf().then((ok) => (ok ? apiUpload(url, file, onProgress, true).then(resolve, reject) : reject(apiError(j, xhr.status))));
        return;
      }
      if (xhr.status >= 200 && xhr.status < 300 && j && j.ok !== false) resolve(j);
      else reject(apiError(j, xhr.status));
    };
    xhr.onerror = () => reject(new Error("Spojení s web serverem selhalo"));
    const fd = new FormData();
    fd.append("file", file, file.name);
    xhr.send(fd);
  });
}

// ---------------------------------------------------------------- theme (system / light / dark)
const THEME_KEY = "carvera-hub-theme";
const darkMq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
const THEME_NEXT = { "": "light", light: "dark", dark: "" };
const THEME_NAMES = { "": "podle systému", light: "světlý", dark: "tmavý" };
function themePref() { const t = document.documentElement.dataset.theme; return t === "light" || t === "dark" ? t : ""; }
function updateThemeUi() {
  const pref = themePref(), next = THEME_NEXT[pref];
  const ic = pref === "dark" ? "#i-moon" : pref === "light" ? "#i-sun" : "#i-auto";
  document.querySelectorAll(".theme-ic").forEach((u) => u.setAttribute("href", ic));
  document.querySelectorAll(".theme-lbl").forEach((s) => { s.textContent = `Vzhled: ${THEME_NAMES[pref]}`; });
  const lbl = `Vzhled: ${THEME_NAMES[pref]} – přepnout na ${THEME_NAMES[next]}`;
  document.querySelectorAll(".js-theme").forEach((b) => { b.setAttribute("aria-label", lbl); b.title = lbl; });
}
function toggleTheme() {
  const next = THEME_NEXT[themePref()];
  if (next) document.documentElement.dataset.theme = next;
  else delete document.documentElement.dataset.theme;
  try { if (next) localStorage.setItem(THEME_KEY, next); else localStorage.removeItem(THEME_KEY); } catch (e) { /* not persisted */ }
  updateThemeUi();
}
document.querySelectorAll(".js-theme").forEach((b) => { b.onclick = toggleTheme; });
if (darkMq && darkMq.addEventListener) darkMq.addEventListener("change", updateThemeUi);
updateThemeUi();

// ---------------------------------------------------------------- sound + notifications
function updateSoundChip() {
  const on = !!(audioCtx && audioCtx.state === "running");
  $("sound-chip").textContent = on ? "odemčen" : "zamčen";
  $("sound-chip").className = "chip " + (on ? "idle" : "off");
}
function ensureAudio() {
  if (!audioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) { audioCtx = new AC(); audioCtx.onstatechange = updateSoundChip; }
  }
  if (audioCtx && audioCtx.state === "suspended") audioCtx.resume();
  updateSoundChip();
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
  warn: [[880, 0.2], [0, 0.1], [660, 0.3]],
  done: [[523, 0.15], [659, 0.15], [784, 0.3]],
  alarm: [[1200, 0.25], [0, 0.1], [600, 0.25], [0, 0.1], [1200, 0.25], [0, 0.1], [600, 0.25]],
};

// kind: alarm | warn | tool | done | info. opts.tag: banner tag (cleared by state), opts.silent: no sound / re-notify
function notify(title, body, kind, opts = {}) {
  showBanner(body ? `${title}: ${body}` : title, kind, opts.tag || kind);
  if (!opts.silent) beep(SOUNDS[kind] || SOUNDS.done);
  if ("Notification" in window && Notification.permission === "granted") {
    try {
      const n = new Notification(title, { body, tag: "carvera-" + (kind === "warn" ? "alarm" : kind), renotify: !opts.silent,
        silent: !!opts.silent, requireInteraction: kind !== "done" && kind !== "info" });
      n.onclick = () => { window.focus(); n.close(); };
    } catch (e) { /* some browsers need a service worker; banner + sound already shown */ }
  }
}
const BANNER_KIND = { alarm: ["alarm", "alert"], warn: ["tool", "alert"], done: ["ok", "check"], tool: ["tool", "swap"], info: ["", "info"] };
let bannerState = null; // {tag, ts, sawState}: what the banner shows, so state changes can clear it
function showBanner(text, kind, tag = "") {
  const b = $("banner");
  const [cls, ic] = BANNER_KIND[kind] || ["", "info"];
  b.className = "banner" + (cls ? " " + cls : "");
  $("banner-ic").setAttribute("href", "#i-" + ic);
  $("banner-text").textContent = text;
  bannerState = { tag, ts: Date.now(), sawState: false };
}
// Hide the banner; with tags only if it currently shows one of them.
function hideBanner(...tags) {
  if (tags.length && !(bannerState && tags.includes(bannerState.tag))) return;
  $("banner").classList.add("hidden");
  bannerState = null;
}
$("banner-close").onclick = () => hideBanner();

function updateNotifyButton() {
  let text, disabled = false, chip, chipCls;
  if (!("Notification" in window)) { text = "Notifikace nepodporované"; disabled = true; chip = "nepodporováno"; chipCls = "off"; }
  else if (!window.isSecureContext) { text = "Notifikace jen na localhost/HTTPS (zvuk + banner fungují)"; chip = "jen localhost/HTTPS"; chipCls = "tool"; }
  else {
    const p = Notification.permission;
    text = p === "granted" ? "Notifikace povoleny ✓" : "Povolit notifikace";
    chip = p === "granted" ? "povoleno" : p === "denied" ? "zablokováno" : "nepovoleno";
    chipCls = p === "granted" ? "idle" : p === "denied" ? "alarm" : "off";
  }
  document.querySelectorAll(".js-notify").forEach((btn) => {
    btn.querySelector(".lbl").textContent = text;
    btn.setAttribute("aria-label", text);
    btn.title = text;
    btn.disabled = disabled;
  });
  $("notify-chip").textContent = chip;
  $("notify-chip").className = "chip " + chipCls;
}
async function onNotifyClick() {
  ensureAudio(); // user gesture unlocks audio as well
  if ("Notification" in window && window.isSecureContext && Notification.permission !== "granted") {
    try { await Notification.requestPermission(); } catch (e) {}
  }
  updateNotifyButton();
  logLine("Zvuk odemčen" + (("Notification" in window) ? `, notifikace: ${Notification.permission}` : ""), false, "info");
}
document.querySelectorAll(".js-notify").forEach((b) => { b.onclick = onNotifyClick; });
document.querySelectorAll(".js-sound").forEach((b) => { b.onclick = () => { ensureAudio(); beep(SOUNDS.tool); }; });
document.addEventListener("click", ensureAudio, { once: true });

// ---------------------------------------------------------------- events
// job_aborted + alarm arrive within milliseconds of each other: one banner, one sound.
const ALARM_MERGE_MS = 2000;
let lastAlarmNote = null; // {ts, type, file, message}
function alarmNotify(type, ev) {
  const now = Date.now();
  const prev = lastAlarmNote;
  const merged = !!(prev && now - prev.ts < ALARM_MERGE_MS && prev.type !== type);
  const file = ev.file || (merged ? prev.file : "") || "";
  const message = (type === "alarm" ? ev.message : (merged ? prev.message : "")) || "";
  lastAlarmNote = { ts: now, type, file, message };
  if (merged) {
    notify("ALARM – úloha přerušena", [file, message].filter(Boolean).join(" – ") || "zkontroluj stroj", "alarm", { tag: "alarm", silent: true });
  } else if (type === "alarm") {
    notify("ALARM", message || "Stroj je v alarmu", "alarm", { tag: "alarm" });
  } else {
    notify("Úloha přerušena", `${file}${ev.line ? " (" + ev.line + ")" : ""}`, "alarm", { tag: "aborted" });
  }
}
function markSeen(key) {
  seenEvents.add(key);
  while (seenEvents.size > SEEN_MAX) seenEvents.delete(seenEvents.values().next().value);
}
function noteBoot(boot) {
  if (!boot) return;
  if (bootId && boot !== bootId) { bootId = boot; onServerRestart(); }
  bootId = boot;
}
function onServerRestart() {
  logLine("Web server byl restartován", false, "info");
  refreshCsrf().then((ok) => { if (ok) logLine("Bezpečnostní token obnoven", false, "info"); });
  refreshJobList();
  loadLibrary();
  if (selectedJobId) loadJob(selectedJobId);
}

// Stop in the Controller: the detector's "stopped" source, or the firmware line "Aborted playing or
// paused file." (sent on Stop) - unless the machine is / just was in Alarm (E-stop, limit, …).
function isUserStop(ev) {
  if (ev.source === "stopped") return true;
  if (ev.source !== "firmware" || !/^Aborted playing or paused file/.test(ev.line || "")) return false;
  const recentAlarm = lastAlarmNote && lastAlarmNote.type === "alarm" && Date.now() - lastAlarmNote.ts < ALARM_MERGE_MS;
  return snap.state !== "Alarm" && !recentAlarm;
}

// opts.quiet: replayed old event -> only the log (no banner, sound, notification)
function handleEvent(ev, opts = {}) {
  // ids restart with every server process -> dedupe by (boot, id)
  const key = ev.id ? `${ev.boot || ""}:${ev.id}` : null;
  if (key && seenEvents.has(key)) return;
  if (key) markSeen(key);
  noteBoot(ev.boot);
  const q = !!opts.quiet;
  const at = typeof ev.ts === "number" ? serverToClientMs(ev.ts) : null;
  const log = (text, err, kind) => logLine(text, err, kind, at);
  const file = ev.file || "";
  const fc = file ? `: ${file}` : "";   // ": name" or nothing (a restarted Controller may not know the file)
  const fs = file ? ` ${file}` : "";    // " name" or nothing
  switch (ev.type) {
    case "tool_change":
      log(`Výměna nástroje: ${toolLabel(ev.tool, ev.name)}`, true, "tool");
      if (!q) notify("Výměna nástroje", `Je potřeba vyměnit tool ${toolLabel(ev.tool, ev.name)} (proveď v Controlleru)`, "tool", { tag: "tool" });
      break;
    case "tool_change_done":
      hideBanner("tool");
      log(`Výměna nástroje hotová${ev.tool >= 0 ? ` (T${ev.tool})` : ""}`, false, "run"); break;
    case "tool_change_cancelled":
      hideBanner("tool");
      log(`Výměna nástroje zrušena${ev.tool >= 0 ? ` (T${ev.tool})` : ""}`, true, "tool"); break;
    case "job_started":
      hideBanner("aborted", "stopped", "conn", "conn-lost", "alarm-cleared", "done", "upload");
      log(`Úloha spuštěna${fc}`, false, "run"); break;
    case "job_finished":
      log(`Úloha dokončena${fc}`, false, "idle");
      if (!q) notify("Úloha dokončena", file || "Úloha doběhla do konce", "done", { tag: "done" });
      break;
    case "job_aborted":
      if (isUserStop(ev)) {
        log(`Úloha zastavena${fc}`, false, "off");
        if (!q) showBanner(`Úloha zastavena${fc}`, "info", "stopped");
      } else {
        log(`Úloha přerušena${fc}${ev.line ? " (" + ev.line + ")" : ""}`, true);
        if (!q) alarmNotify("job_aborted", ev);
      }
      break;
    case "alarm":
      log(`ALARM: ${ev.message || "stroj je v alarmu"}`, true);
      if (!q) alarmNotify("alarm", ev);
      break;
    case "alarm_cleared":
      log("Alarm zrušen", false, "idle");
      hideBanner("alarm", "aborted");
      if (!q) showBanner("Alarm zrušen – stroj už není v alarmu.", "info", "alarm-cleared");
      break;
    case "job_connection_lost":
      log(`Spojení s Carverou přerušeno během úlohy${fs}`, true, "tool");
      if (!q) notify("Spojení s Carverou přerušeno", `úloha${fs} možná pořád běží – zkontroluj stroj`, "warn", { tag: "conn-lost" });
      break;
    case "job_resumed":
      log(`Spojení obnoveno, úloha${fs} pořád běží`, false, "run");
      hideBanner("conn-lost");
      if (!q) showBanner(`Spojení s Carverou obnoveno – úloha${fs} pořád běží.`, "info", "conn");
      break;
    case "job_ended_unknown":
      log(`Úloha${fs} během výpadku skončila – výsledek neznámý`, true, "tool");
      if (!q) notify("Úloha během výpadku skončila", `${file ? file + " – " : ""}výsledek neznámý, zkontroluj obrobek`, "warn", { tag: "conn" });
      break;
    case "connected":
      hideBanner("aborted");
      log("Carvera připojena", false, "idle"); break;
    case "disconnected": log("Carvera odpojena", true, "off"); break;
    case "upload_started": log(`Odesílám do Carvery: ${ev.remote || file}`, false, "info"); break;
    case "upload_done":
      log(`Nahráno a vybráno v Controlleru: ${ev.remote || file}`, false, "info");
      if (!q) showBanner(`Soubor ${ev.remote || file} je v Carveře a vybraný v Controlleru — spusť úlohu tam.`, "done", "upload");
      if (sendPending) { sendPending = false; setMsg("send-msg", `✓ ${ev.remote || file} je v Carveře a vybraný v Controlleru – spusť úlohu tam.`, "ok"); }
      if (selectedJobId) loadJob(selectedJobId);
      break;
    case "upload_unknown":
      log(`Přenos ${file}: nepotvrzeno – ${ev.message || "zkontroluj Controller"}`, true, "tool");
      if (!q && ev.reason === "watchdog") showBanner(`Přenos ${file}: ${ev.message || "nepotvrzeno – zkontroluj Controller"}`, "alarm", "upload");
      if (sendPending) { sendPending = false; setMsg("send-msg", `⚠ Přenos ${file} nepotvrzen – ${ev.message || "zkontroluj v Controlleru, jestli soubor dorazil"}.`, "err"); }
      if (selectedJobId) loadJob(selectedJobId);
      break;
    case "job_generated":
      log(`Job „${ev.name}“: ${ev.status === "ready" ? "G-code vygenerován" : "chyba generování"}`, ev.status !== "ready", ev.status === "ready" ? "idle" : "alarm");
      if (selectedJobId && selectedJobId === ev.job_id) loadJob(ev.job_id);
      refreshJobList();
      break;
    default: log(`${ev.type}`);
  }
}

// Events emitted while the SSE stream was down. The first load only fills the log.
const CATCHUP_NOTIFY_S = 300;
async function catchUpEvents(initial) {
  let list;
  try { list = await api("GET", "/api/events/recent"); } catch (e) { return; }
  if (!Array.isArray(list)) return;
  const nowSrv = Date.now() / 1000 - clockSkew;
  for (const ev of list) {
    if (!ev || typeof ev !== "object") continue;
    const fresh = typeof ev.ts === "number" && nowSrv - ev.ts <= CATCHUP_NOTIFY_S;
    handleEvent(ev, { quiet: initial || !fresh });
  }
}

// ---------------------------------------------------------------- status rendering
const RING_C = 552.92;  // 2 * pi * r (r = 88)
const MODEL_NAMES = { CA1: "Carvera AIR", C1: "Carvera" };

function machineName(s) {
  return MODEL_NAMES[s.model] || (s.model ? `Carvera ${s.model}` : "Carvera");
}
// One state model for every indicator: key -> color class, label -> Czech text, raw -> firmware state
function machineState(s) {
  if (offline) return { key: "off", label: "Spojení s webem ztraceno", raw: "neznámý" };
  if (s.ready === false) return { key: "off", label: "Controller startuje…", raw: "–" };
  if (!s.connected) return { key: "off", label: "Odpojeno", raw: s.state || "N/A" };
  const st = s.state || "N/A";
  // firmware reports Idle during G04 dwells / spindle spin-down inside a running job
  if (st === "Idle" && s.playing) return { key: "run", label: "Běží (prodleva)", raw: "Run (prodleva)" };
  const M = {
    Idle: ["idle", "Připraveno"], Run: ["run", "Běží"], Tool: ["tool", "Čeká na výměnu toolu"],
    Alarm: ["alarm", "Alarm"], Hold: ["tool", "Pozastaveno"], Pause: ["tool", "Pozastaveno"],
    Home: ["run", "Homing"], Homing: ["run", "Homing"], Jog: ["run", "Jog"], Wait: ["tool", "Čeká"],
    Sleep: ["off", "Spánek"],
  };
  const [key, label] = M[st] || ["off", st];
  return { key, label, raw: st };
}
const ST_KEYS = ["st-idle", "st-run", "st-tool", "st-alarm", "st-off"];
function setStClass(node, key) { node.classList.remove(...ST_KEYS); node.classList.add("st-" + key); }

function libraryTool(name) {
  if (!library || !name) return null;
  return library.tools.find((x) => x.name === name) || null;
}
function libraryToolDesc(name) {
  const t = libraryTool(name);
  if (!t) return "";
  return `${TYPE_LABELS[t.type] || t.type}${t.angle_deg ? ` ${t.angle_deg}°` : ""}, Ø ${t.diameter_mm} mm`;
}
function renderRingCenter(s, ms, pct) {
  const c = $("ring-center");
  let kids, aria;
  if (offline) {
    kids = [icon("plug", "i"), el("div", { class: "lab", text: "Stav neznámý" })];
    aria = "Stav neznámý – spojení s webem ztraceno";
  } else if (s.playing) {
    const lab = ms.key === "alarm" ? "přerušeno" : (ms.key === "tool" || ms.raw === "Hold" || ms.raw === "Pause") ? "pozastaveno" : "hotovo";
    kids = [el("div", { class: "pct" }, String(pct), el("small", { text: "%" })), el("div", { class: "lab", text: lab })];
    aria = `Průběh ${pct} %, ${lab}`;
  } else {
    const ic = { idle: "check", off: "plug", alarm: "alert", tool: "swap" }[ms.key] || "clock";
    const lab = s.connected ? ms.label : (s.ready === false ? "Startuje" : "Odpojeno");
    kids = [icon(ic, "i"), el("div", { class: "lab", text: lab })];
    aria = lab;
  }
  c.replaceChildren(...kids);
  c.setAttribute("aria-label", aria);
}
function stopBeeps() {
  if (toolBeepTimer) { clearInterval(toolBeepTimer); toolBeepTimer = null; }
  if (alarmBeepTimer) { clearInterval(alarmBeepTimer); alarmBeepTimer = null; }
}

function render(s) {
  snap = s || {};
  s = snap;
  if (typeof s.ts === "number" && s.ts > 1e9) clockSkew = Date.now() / 1000 - s.ts;
  noteBoot(s.boot);
  const live = !offline;
  const connected = !!s.connected;
  const ms = machineState(s);
  const p = s.progress || {};
  const pct = Math.max(0, Math.min(100, p.percent || 0));
  document.body.classList.toggle("offline", offline);

  // header + sidebar + tile chips: one state model everywhere
  if (offline) {
    $("conn").textContent = "Web nedostupný";
    $("conn").className = "chip alarm";
  } else {
    $("conn").textContent = s.ready === false ? "Controller startuje…" : (connected ? "Připojeno" : "Odpojeno");
    $("conn").className = "chip " + (connected ? "idle" : "off");
  }
  $("conn").title = offline ? "Spojení s web serverem ztraceno – zobrazené hodnoty jsou poslední známé" : "Spojení Controlleru s Carverou";
  for (const id of ["state", "dev-pill"]) {
    $(id).textContent = ms.label;
    $(id).className = "chip " + (offline ? "alarm" : ms.key);
    $(id).title = offline ? "Stav stroje není známý" : `Stav firmware: ${ms.raw}`;
  }
  $("state").classList.toggle("hidden", !connected && !offline);
  $("side-state").textContent = ms.label;
  setStClass($("nav-dot"), offline ? "alarm" : ms.key);
  setStClass($("device"), ms.key);
  $("fake").classList.toggle("hidden", !(s.fake || infoFake));
  $("fake-card").classList.toggle("hidden", !(s.fake || infoFake));

  const name = machineName(s);
  $("dev-name").textContent = name;
  $("side-name").textContent = name;
  if ($("view-status") && !$("view-status").classList.contains("hidden")) $("crumb").textContent = `${name} · přehled`;
  const ctl = s.controller_version || "";
  $("dev-sub").textContent = offline ? "Spojení s web serverem ztraceno – hodnoty níže jsou poslední známé" : [
    connected && s.model ? s.model : null,
    connected && s.firmware_version ? `firmware ${s.firmware_version}` : null,
    ctl ? `Controller ${ctl}` : null,
    connected ? `stav ${ms.raw}` : (s.ready === false ? "Controller startuje" : "Carvera není připojená v Controlleru"),
  ].filter(Boolean).join(" · ");

  // progress ring + remaining time
  $("ring").setAttribute("stroke-dashoffset", String(RING_C * (1 - (s.playing ? pct : 0) / 100)));
  renderRingCenter(s, ms, pct);
  const rem = $("remaining"), lab = $("remain-lab");
  rem.classList.remove("text");
  if (offline) {
    lab.textContent = "Spojení s webem ztraceno";
    rem.textContent = "Stav neznámý"; rem.classList.add("text");
  } else if (!connected) {
    lab.textContent = s.ready === false ? "Controller" : "Carvera není připojená";
    rem.textContent = s.ready === false ? "Startuje…" : "Čekám na připojení…"; rem.classList.add("text");
  } else if (ms.key === "alarm") {
    lab.textContent = s.playing ? `Alarm ve ${pct} %` : "Alarm";
    rem.textContent = s.playing ? "Úloha přerušena" : "Stroj je v alarmu"; rem.classList.add("text");
  } else if (s.playing) {
    lab.textContent = "Zbývá (odhad)";
    if (p.remaining) {
      const eta = ms.key === "tool" ? "pozastaveno" : `hotovo ≈ ${fmtEta(p.remaining)}`;
      rem.replaceChildren(fmtTime(p.remaining), el("span", { class: "eta", text: eta }));
    } else rem.textContent = "–";
  } else if (ms.key === "idle") {
    lab.textContent = s.file ? "Vybraný soubor" : "Úloha";
    rem.textContent = s.file ? "Připraveno ke spuštění" : "Žádný soubor nevybrán"; rem.classList.add("text");
  } else {
    lab.textContent = "Stav";
    rem.textContent = ms.label; rem.classList.add("text");
  }
  $("file").textContent = s.file || "–";
  $("elapsed").textContent = fmtTime(p.seconds);
  $("lines").textContent = (p.lines === null || p.lines === undefined || p.lines < 0) ? "–" : p.lines;
  $("rpm").textContent = Math.round(s.spindle_rpm || 0).toLocaleString(LOCALE);
  $("feed").textContent = Math.round(s.feed || 0).toLocaleString(LOCALE);

  const w = s.wpos || {}, m = s.mpos || {};
  $("wx").textContent = num(w.x); $("wy").textContent = num(w.y); $("wz").textContent = num(w.z);
  $("mx").textContent = num(m.x); $("my").textContent = num(m.y); $("mz").textContent = num(m.z);

  // tool slots
  const hasTool = connected && typeof s.tool === "number" && s.tool >= 0;
  $("slot-cur").classList.toggle("muted", !hasTool);
  $("cur-tn").textContent = hasTool ? `T${s.tool}` : "–";
  const curName = hasTool ? toolName(s.tool, s.tool_name) : "";
  $("tool").textContent = connected ? (hasTool ? (curName || "bez názvu") : "–") : "–";
  $("tool").title = connected ? toolLabel(s.tool, s.tool_name) : "";
  $("cur-ds").textContent = connected ? libraryToolDesc(curName) : "stroj odpojen";
  // target tool is only meaningful while the machine waits for the change (state Tool)
  const inTool = connected && s.state === "Tool";
  $("slot-target").classList.toggle("target", inTool);
  $("slot-target").classList.toggle("muted", !inTool);
  $("tgt-tn").textContent = inTool && s.target_tool >= 0 ? `T${s.target_tool}` : "–";
  const tgtName = inTool ? toolName(s.target_tool, s.target_tool_name) : "";
  $("target-tool").textContent = inTool ? (tgtName || toolLabel(s.target_tool, s.target_tool_name)) : "–";
  $("tgt-ds").textContent = inTool ? (libraryToolDesc(tgtName) || "vyměň v Controlleru u stroje") : "jen při čekání na výměnu";
  $("auto-ext").textContent = connected ? (s.auto_ext_out ? "zapnuto (odsávání jede s frézou)" : "vypnuto") : "–";
  $("autoext-chip").className = "chip plain " + (connected && s.auto_ext_out ? "idle" : "off");
  $("autoext-chip").title = connected ? (s.auto_ext_out ? "Auto Ext. Out zapnuto" : "Auto Ext. Out vypnuto") : "";
  $("fw-version").textContent = connected && (s.model || s.firmware_version)
    ? [s.model, s.firmware_version].filter(Boolean).join(" / ") : "–";
  $("ctl-version").textContent = s.controller_version || "–";

  // attention cards (stay visible but greyed out while offline; timers and beeps suspended)
  $("tool-card").classList.toggle("hidden", !inTool);
  if (inTool) {
    if (typeof s.tool_wait_since === "number") toolSince = serverToClientMs(s.tool_wait_since);
    else if (toolSince === null) toolSince = Date.now();
    $("tool-card-text").textContent = toolLabel(s.target_tool, s.target_tool_name);
    $("tool-card-current").textContent = toolLabel(s.tool, s.tool_name);
    if (live && !toolBeepTimer) toolBeepTimer = setInterval(() => beep(SOUNDS.tool), 30000);
  } else toolSince = null;
  if ((!inTool || !live) && toolBeepTimer) { clearInterval(toolBeepTimer); toolBeepTimer = null; }

  const inAlarm = connected && s.state === "Alarm";
  $("alarm-card").classList.toggle("hidden", !inAlarm);
  if (inAlarm) {
    if (typeof s.alarm_since === "number") alarmSince = serverToClientMs(s.alarm_since);
    else if (alarmSince === null) alarmSince = Date.now();
    $("alarm-text").textContent = s.alarm_message || "";
    $("alarm-sep").classList.toggle("hidden", !s.alarm_message);
    $("alarm-file").textContent = s.file || "–";
    $("alarm-since").textContent = fmtClock(alarmSince);
    if (live && !alarmBeepTimer) alarmBeepTimer = setInterval(() => beep(SOUNDS.alarm), 30000);
  } else alarmSince = null;
  if ((!inAlarm || !live) && alarmBeepTimer) { clearInterval(alarmBeepTimer); alarmBeepTimer = null; }

  // tab title
  if (offline) document.title = "⚠ Web nedostupný – Carvera";
  else if (inAlarm) document.title = "⚠ ALARM – Carvera";
  else if (inTool) document.title = `⚠ Vyměň T${s.target_tool} – Carvera`;
  else document.title = s.playing ? `${p.percent || 0} % – Carvera` : "Carvera Hub";

  // banners that describe a machine state disappear once the state is gone
  // (guard: the event can arrive a moment before the matching state)
  if (live && bannerState) {
    const b = bannerState, age = Date.now() - b.ts;
    if (b.tag === "tool") {
      if (inTool) b.sawState = true; else if (b.sawState || age > 10000) hideBanner("tool");
    } else if (b.tag === "alarm" || b.tag === "aborted") {
      if (inAlarm) b.sawState = true;
      else if (b.sawState || (b.tag === "alarm" && age > 10000)) hideBanner("alarm", "aborted");
    } else if (b.tag === "conn-lost" && connected && age > 15000 && !s.playing && ms.key === "idle") {
      // reconnected and idle without job_resumed / job_ended_unknown (older backend)
      hideBanner("conn-lost");
    }
  }
  tickTimers();

  // upload
  const up = s.upload || {};
  const UP = { uploading: "nahrává se…", done: "hotovo ✓", unknown: "nepotvrzeno ⚠", error: "chyba" };
  $("upload-state").textContent = up.state && up.state !== "idle"
    ? `${UP[up.state] || up.state} ${up.file || ""} ${up.message || ""}`
    : (s.controller_loading ? "Controller načítá soubor" : s.busy ? "Controller zaneprázdněn" : "–");
  const reason = sendBlockReason();
  const UPCHIP = { uploading: ["run", "nahrává se"], done: ["idle", "hotovo"], unknown: ["tool", "nepotvrzeno"], error: ["alarm", "chyba"] };
  const [uc, ut] = (live && up.state && UPCHIP[up.state] && !(up.state === "done" && reason)) ? UPCHIP[up.state]
    : (reason ? (live && connected ? ["tool", "blokováno"] : ["off", "nedostupné"]) : ["idle", "volno"]);
  $("up-chip").className = "chip " + uc;
  $("up-chip").textContent = ut;
  $("up-chip").title = reason;
  // a stale "nahrává se…" under the send button once the upload is over (missed event)
  if (sendPending && live && up.state && up.state !== "uploading" && up.state !== "idle") {
    sendPending = false;
    if (up.state === "done") setMsg("send-msg", `✓ ${up.file || "Soubor"} je v Carveře a vybraný v Controlleru – spusť úlohu tam.`, "ok");
    else setMsg("send-msg", `⚠ Přenos ${up.file || ""}: ${UP[up.state] || up.state} ${up.message || ""}`, "err");
  }
  updateSendButton();
}
function tickTimers() {
  if (offline) return; // frozen while the state is unknown
  if (toolSince !== null) $("tool-wait").textContent = fmtShort((Date.now() - toolSince) / 1000);
}
setInterval(tickTimers, 1000);

function sendBlockReason() {
  const s = snap;
  if (offline) return "Spojení s web serverem ztraceno – počkej na obnovení.";
  if (!s.connected) return "Carvera není připojená v Controlleru.";
  if (s.controller_loading) return "Controller načítá soubor – počkej, až dokončí.";
  const up = s.upload || {};
  if (up.state === "uploading") return `Probíhá nahrávání ${up.file || "souboru"} do Carvery – počkej na dokončení.`;
  if (s.playing) return "Na stroji běží úloha – odeslat lze až po jejím konci.";
  if (s.state !== "Idle") return `Stroj není připravený (${machineState(s).label}) – odeslat lze jen ve stavu Připraveno.`;
  if (s.upload_in_progress || s.busy) return "Controller právě přenáší soubor – zkus to za chvíli.";
  if (s.popup_open) return "V Controlleru je otevřený dialog – zavři ho.";
  return "";
}
function updateSendButton() {
  const btn = $("btn-send");
  if (!btn) return;
  const reason = sendBlockReason();
  btn.disabled = !!reason || !(currentJob && currentJob.ready && currentJob.id === selectedJobId);
  btn.title = reason;
  $("send-reason").textContent = reason;
  $("send-reason").classList.toggle("hidden", !reason);
  $("sendbox").classList.toggle("blocked", !!reason);
}

function setOffline(on) {
  if (offline === on) return;
  offline = on;
  $("offline-banner").classList.toggle("hidden", !on);
  if (on) { logLine("Spojení s web serverem ztraceno – zkouším znovu…", true, "off"); stopBeeps(); }
  render(snap);
}

// ---------------------------------------------------------------- navigation
const TITLES = { status: ["Stav", null], jobs: ["Joby", "PCB a G-code úlohy"], library: ["Nástroje", "knihovna a výchozí role"] };
function showView(name) {
  const changed = $("view-" + name).classList.contains("hidden");
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("hidden", v.id !== "view-" + name));
  document.querySelectorAll(".tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.view === name);
    if (t.dataset.view === name) t.setAttribute("aria-current", "page"); else t.removeAttribute("aria-current");
  });
  $("page-title").textContent = TITLES[name][0];
  $("crumb").textContent = TITLES[name][1] || `${machineName(snap)} · přehled`;
  if (changed) window.scrollTo(0, 0);
  if (name === "jobs") { refreshJobList(); loadLibrary(); }
  if (name === "library") loadLibrary();
  if (location.hash !== "#" + name && !(name === "jobs" && location.hash.startsWith("#jobs/"))) history.replaceState(null, "", "#" + name);
}
document.querySelectorAll(".tab").forEach((t) => { t.onclick = () => showView(t.dataset.view); });
window.addEventListener("scroll", () => $("topbar").classList.toggle("scrolled", window.scrollY > 4), { passive: true });

// ---------------------------------------------------------------- jobs list
const STATUS_LABELS = { draft: "rozpracováno", generating: "generuje se…", ready: "připraveno", error: "chyba", corrupt: "poškozený" };
const STATUS_CHIP = { draft: "off", generating: "run", ready: "idle", error: "alarm", corrupt: "alarm" };
// Drill sizes equal to a library drill within this tolerance [mm] (= pcbcam.job.DIAMETER_TOL_MM).
const DIAMETER_TOL_MM = 0.01;
const sameDiameter = (a, b) => Math.abs(a - b) <= DIAMETER_TOL_MM + 1e-9;

async function refreshJobList() {
  let jobs;
  try { jobs = await api("GET", "/api/jobs"); } catch (e) { logLine("Joby: " + e.message, true); return; }
  if (!Array.isArray(jobs)) return;
  jobsCache = jobs.slice().sort((a, b) => (b.created || 0) - (a.created || 0) || String(b.id).localeCompare(String(a.id)));
  $("nav-jobs-count").textContent = String(jobs.length);
  $("nav-jobs-count").classList.toggle("hidden", !jobs.length);
  renderJobList();
}
function renderJobList() {
  const ul = $("job-list");
  const q = $("job-search").value.trim().toLocaleLowerCase(LOCALE);
  const list = jobsCache.filter((j) => (jobFilter === "all" || j.type === jobFilter)
    && (!q || `${j.name} ${j.id}`.toLocaleLowerCase(LOCALE).includes(q)));
  ul.replaceChildren();
  if (!jobsCache.length) ul.append(el("li", { class: "empty", text: "Zatím žádné joby." }));
  else if (!list.length) ul.append(el("li", { class: "empty", text: "Žádný job neodpovídá filtru." }));
  for (const j of list) {
    const pcb = j.type === "pcb";
    const li = el("li", { class: "job-item" + (selectedJobId === j.id ? " active" : ""), tabindex: "0",
      role: "button", "data-id": j.id, onclick: () => openJob(j.id, { scroll: true }),
      onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openJob(j.id, { scroll: true }); } } },
      el("div", { class: "ji" }, icon(j.status === "corrupt" ? "alert" : (pcb ? "pcb" : "code"), "i")),
      el("div", { class: "job-item-body" },
        el("div", { class: "job-item-name", text: j.name }),
        el("div", { class: "job-item-meta", text: j.status === "corrupt" ? `poškozený job · ${fmtDate(j.created)}`
          : `${pcb ? "PCB" : "G-code"} · ${fmtDate(j.created)}${j.uploads ? ` · odesláno ${j.uploads}×` : ""}` }),
        el("div", { class: "job-item-chips" },
          el("span", { class: "chip " + (STATUS_CHIP[j.status] || "off"), text: STATUS_LABELS[j.status] || j.status }))));
    ul.append(li);
  }
}
function markActiveJob() {
  document.querySelectorAll(".job-item").forEach((li) => li.classList.toggle("active", !!selectedJobId && li.dataset.id === selectedJobId));
}
$("job-search").addEventListener("input", renderJobList);
document.querySelectorAll("[data-filter]").forEach((b) => {
  b.onclick = () => {
    jobFilter = b.dataset.filter;
    document.querySelectorAll("[data-filter]").forEach((x) => {
      x.classList.toggle("on", x === b);
      x.setAttribute("aria-pressed", x === b ? "true" : "false");
    });
    renderJobList();
  };
});

async function createJob(type) {
  const typed = $("new-job-name").value.trim();
  const name = typed || (type === "pcb" ? "Deska" : "G-code");
  try {
    // auto_name: placeholder name -> the first uploaded file renames the job (KiCad project name)
    const j = await api("POST", "/api/jobs", { name, type, auto_name: !typed });
    $("new-job-name").value = "";
    hideBanner("create");
    await refreshJobList();
    openJob(j.id, { scroll: true });
  } catch (e) { showBanner("Vytvoření jobu: " + e.message, "alarm", "create"); }
}
$("btn-new-pcb").onclick = () => createJob("pcb");
$("btn-new-gcode").onclick = () => createJob("gcode");

function scrollToDetail() {
  // single-column layout (phone / narrow window): the detail is below the list
  if (window.matchMedia && window.matchMedia("(max-width: 1100px)").matches) {
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    $("job-detail").scrollIntoView({ behavior: reduce || document.hidden ? "auto" : "smooth", block: "start" });
  }
}
function openJob(id, opts = {}) {
  if (!isJobId(id)) { selectedJobId = null; currentJob = null; renderJob(); history.replaceState(null, "", "#jobs"); return; }
  clearTimeout(pollTimer); pollTimer = null;
  if (selectedJobId !== id) {
    selectedJobId = id;
    sendPending = false;
    setMsg("send-msg", "");
    if (currentJob && currentJob.id !== id) { currentJob = null; renderJob(); }
  }
  history.replaceState(null, "", "#jobs/" + id);
  markActiveJob();
  // scroll once the detail is rendered (a layout change would cancel a smooth scroll in progress)
  loadJob(id).then(() => { if (opts.scroll && selectedJobId === id) scrollToDetail(); });
}

// ---------------------------------------------------------------- job detail
async function loadJob(id) {
  if (!id || id !== selectedJobId) return;
  const seq = ++loadSeq;
  let j;
  try { j = await api("GET", jobUrl(id)); } catch (e) {
    if (seq !== loadSeq || id !== selectedJobId) return;
    if (e.code === "job_corrupt") {
      // meta.json missing / unreadable: only deleting makes sense
      const listed = jobsCache.find((x) => x.id === id);
      currentJob = { id, name: (listed && listed.name) || id, type: null, status: "corrupt", corrupt: true,
        created: listed ? listed.created : null, error: { code: "job_corrupt", message: e.message } };
      renderJob(true); markActiveJob(); return;
    }
    if (e.status === 404 || e.status === 400) {
      selectedJobId = null; currentJob = null; renderJob(); history.replaceState(null, "", "#jobs");
      showBanner(e.status === 404 ? "Job neexistuje (mezitím smazán?)." : "Neplatný job.", "info", "job");
    }
    logLine("Job: " + e.message, true); return;
  }
  // a newer request (or another job) won -> drop this response
  if (seq !== loadSeq || id !== selectedJobId || !j || j.id !== id) return;
  const changedJob = !currentJob || currentJob.id !== j.id;
  const prevStatus = changedJob ? null : currentJob.status;
  currentJob = j;
  hideBanner("job");
  // keep the job list badge in sync even if the job_generated SSE event was missed
  // (page open across a server restart, SSE reconnect) - otherwise it stays "rozpracováno"
  if (prevStatus !== null && prevStatus !== j.status) refreshJobList();
  if (!library) await loadLibrary();
  if (seq !== loadSeq || id !== selectedJobId) return;
  renderJob(changedJob);
  markActiveJob();
  clearTimeout(pollTimer);
  pollTimer = j.status === "generating" ? setTimeout(() => loadJob(id), 1500) : null;
}

function toolOptionText(t) {
  return Number.isInteger(t.number) ? `T${t.number} – ${t.name} (${t.id})` : `${t.name} (${t.id})`;
}
function fillToolSelect(sel, role, value) {
  sel.replaceChildren();
  if (!library) return;
  const types = (library.roles || {})[role] || [];
  const opts = library.tools.filter((t) => types.includes(t.type));
  for (const t of opts) sel.append(el("option", { value: t.id, text: toolOptionText(t) }));
  const want = value && opts.some((t) => t.id === value) ? value : ((library.defaults || {})[role] || "");
  sel.value = want;
}

function setStep(n, done, cur) {
  const s = $("step-" + n);
  s.classList.toggle("done", done);
  s.classList.toggle("cur", cur);
  if (cur) s.setAttribute("aria-current", "step"); else s.removeAttribute("aria-current");
}

function renderJobError(j) {
  const err = j.error;
  const box = $("job-error");
  box.classList.toggle("hidden", !err);
  if (!err) return;
  // inputs changed since the failed run -> the error belongs to the previous run
  const stale = j.status === "draft";
  box.classList.toggle("stale", stale);
  if (j.status === "corrupt") {
    box.classList.remove("stale");
    box.replaceChildren(el("div", {}, el("b", { text: "Job je poškozený. " }), String(err.message || "")),
      el("div", { class: "hint", text: "Job nejde otevřít ani vygenerovat – můžeš ho jen smazat (tlačítko Smazat nahoře)." }));
    return;
  }
  const ERR_TITLES = { pcbcam: "Chyba přípravy G-code: ", pcb2gcode: "Chyba pcb2gcode: ",
    interrupted: "Generování přerušeno: ", stale_inputs: "Výsledek zahozen: " };
  const msg = String(err.message || "");
  const nl = msg.indexOf("\n");
  const short = nl >= 0 ? msg.slice(0, nl).trim() : msg;
  let detail = String(err.stderr || "").trim();
  if (!detail && nl >= 0) detail = msg.slice(nl + 1).trim(); // pcb2gcode puts stderr into the message too
  const title = stale && err.code !== "stale_inputs" ? "Chyba z předchozího běhu: " : (ERR_TITLES[err.code] || "Chyba generování: ");
  box.replaceChildren(el("div", {}, el("b", { text: title }), short || "neznámá chyba"));
  if (stale) box.append(el("div", { class: "hint", text: "Vstupy se od té doby změnily – vygeneruj znovu." }));
  if (detail) box.append(el("pre", { text: detail }));
}

function renderJob(resetForm = false) {
  const j = currentJob;
  $("job-empty").classList.toggle("hidden", !!j);
  $("job-body").classList.toggle("hidden", !j);
  $("job-empty-text").textContent = selectedJobId && !j ? "Načítám job…" : "Vyber job vlevo nebo vytvoř nový.";
  if (!j) { markActiveJob(); updateSendButton(); return; }
  $("job-name").textContent = j.name;
  $("job-kicker").textContent = j.type === "pcb" ? "Deska" : (j.type === "gcode" ? "G-code job" : "Job");
  const sdName = j.sd_stem ? `${j.sd_stem}_RRRRMMDD-HHMMSS.nc` : "";
  $("job-sd").classList.toggle("hidden", !sdName);
  $("job-sd-name").textContent = sdName;
  $("send-sd-name").textContent = sdName || "název_RRRRMMDD-HHMMSS.nc";
  $("job-id").textContent = j.created ? `${j.id} · vytvořeno ${fmtDate(j.created)}` : j.id;
  const corrupt = j.status === "corrupt";
  $("btn-rename").classList.toggle("hidden", corrupt);
  $("job-status").textContent = STATUS_LABELS[j.status] || j.status;
  $("job-status").className = "chip " + (STATUS_CHIP[j.status] || "off");
  const pcb = j.type === "pcb";
  $("job-type-ic").setAttribute("href", corrupt ? "#i-alert" : (pcb ? "#i-pcb" : "#i-code"));
  $("pcb-inputs").classList.toggle("hidden", !pcb || corrupt);
  $("gcode-inputs").classList.toggle("hidden", pcb || corrupt);
  if (corrupt) {
    renderJobError(j);
    for (const id of ["job-result", "send-box"]) $(id).classList.add("hidden");
    updateSendButton();
    return;
  }

  for (const span of document.querySelectorAll(".in-state")) {
    const inp = (j.inputs || {})[span.dataset.state];
    span.textContent = inp ? `✓ ${inp.original} (${fmtSize(inp.size)})` : "nevybráno";
    const slot = span.closest(".fileslot");
    slot.classList.toggle("ok", !!inp);
    slot.classList.remove("bad");
    slot.querySelector(".fs-pick").textContent = inp ? "Změnit" : "Vybrat";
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
    const GS = { generating: ["run", "pcb2gcode běží…"], ready: ["idle", "G-code vygenerován"], error: ["alarm", "Chyba generování"] };
    const gs = GS[j.status];
    $("gen-state").replaceChildren(...(gs ? [el("span", { class: "chip " + gs[0], text: gs[1] })] : []));

    // 4-step progress: inputs -> holes -> tools/generate -> result & send
    const inputs = j.inputs || {};
    const s1 = Object.keys(inputs).length > 0;
    const s2 = s1 && (!!(j.drill_sizes && j.drill_sizes.length) || !inputs.drill);
    const s3 = !!j.ready;
    const s4 = s3 && (j.uploads || []).some((u) => u.status === "done");
    const done = [s1, s2, s3, s4];
    const cur = done.indexOf(false);
    done.forEach((d, i) => setStep(i + 1, d, i === cur));
  }

  renderJobError(j);

  // result
  const res = j.result;
  const tools = pcb ? (res ? res.tools : null) : j.gcode_tools;
  $("job-result").classList.toggle("hidden", !j.ready && !(tools && tools.length));
  $("result-n").classList.toggle("hidden", !pcb);
  $("warnings").replaceChildren(...((res && res.warnings) || []).map((w) => el("li", { class: "warn" }, icon("alert"), el("span", { text: w }))));
  $("tools-table").replaceChildren(...(tools || []).map((t) => el("tr", {},
    el("td", {}, el("span", { class: "tno", text: `T${t.number}` })), el("td", {}, el("b", { text: t.name || "–" })),
    el("td", { text: TYPE_LABELS[t.type] || t.type || t.category || "" }),
    el("td", { class: "num", text: t.diameter != null ? `${t.diameter} mm` : "" }), el("td", { text: (t.operations || []).join(", ") }))));
  if (!(tools && tools.length)) $("tools-table").append(el("tr", {}, el("td", { colspan: "5", class: "empty", text: pcb ? "–" : "Hlavička souboru neobsahuje tabulku nástrojů." })));
  const secs = (res && res.sections) || [];
  $("sections-box").classList.toggle("hidden", !secs.length);
  $("sections-table").replaceChildren(...secs.map((s) => el("tr", {},
    el("td", { text: s.operation }), el("td", {}, ...(s.tool_numbers || []).map((n) => el("span", { class: "tno", text: "T" + n }))),
    el("td", { class: "num mono", text: `${s.start_line}–${s.end_line}` }))));
  $("svgs").replaceChildren(...((res && res.svgs) || []).map((name) => el("figure", { class: "prev" },
    el("div", { class: "img" }, el("img", { src: jobUrl(j.id, `/svg/${encodeURIComponent(name)}`), alt: `Náhled ${name}`, loading: "lazy" })),
    el("figcaption", { text: name }))));
  $("stderr-box").classList.toggle("hidden", !(res && res.stderr));
  $("stderr").textContent = (res && res.stderr) || "";
  $("dl-gcode").href = jobUrl(j.id, "/gcode");
  $("dl-tools").href = jobUrl(j.id, "/tools.json");
  $("dl-tools").classList.toggle("hidden", !pcb || !res);
  $("dl-gcode").classList.toggle("hidden", !j.ready);
  $("dl-zip").href = jobUrl(j.id, "/zip");

  // send
  $("send-box").classList.toggle("hidden", !j.ready);
  const ups = (j.uploads || []).slice().reverse();
  const UPD = { uploading: "info", done: "idle", unknown: "alarm" };
  $("upload-history").replaceChildren(...(ups.length ? ups.map((u) => el("li", { class: u.status === "unknown" ? "err" : "" },
    el("span", { class: "t", text: fmtDate(u.ts) }), el("span", { class: "d " + (UPD[u.status] || "") }),
    el("span", { class: "m" }, el("span", { class: "mono", text: u.remote }), ` – ${({ uploading: "nahrává se…", done: "nahráno ✓", unknown: "nepotvrzeno" })[u.status] || u.status}`)))
    : [el("li", { class: "empty", text: "Zatím neodesláno." })]));
  // pending send message: the newest upload of this job already finished (event missed)
  if (sendPending && ups.length && ups[0].status !== "uploading") {
    sendPending = false;
    if (ups[0].status === "done") setMsg("send-msg", `✓ ${ups[0].remote} je v Carveře a vybraný v Controlleru – spusť úlohu tam.`, "ok");
    else setMsg("send-msg", `⚠ Přenos ${ups[0].remote} nepotvrzen – zkontroluj v Controlleru.`, "err");
  }
  updateSendButton();
}

// keep: drill diameters to keep checked (re-render after a library change), else selection / defaults
function renderDrills(j, reset, keep = null) {
  const sizes = j.drill_sizes || [];
  const hasDrillFile = !!(j.inputs || {}).drill;
  $("drill-box").classList.toggle("hidden", !sizes.length);
  $("drill-none").classList.toggle("hidden", !!sizes.length);
  if (!sizes.length) {
    $("drill-none").textContent = hasDrillFile
      ? "Soubor vrtání neobsahuje žádné díry nebo ho nelze přečíst – zkontroluj export vrtání (Excellon) z KiCadu."
      : "Po nahrání souboru vrtání se zde ukážou průměry děr.";
    $("drill-none").classList.toggle("bad", hasDrillFile);
    return;
  }
  $("drill-sizes").replaceChildren(...sizes.map((s) => el("tr", {}, el("td", { text: `${s.label} mm` }), el("td", { class: "num", text: s.count }))));
  const box = $("drill-avail");
  if (!reset && !keep && box.dataset.job === j.id && box.children.length) return;
  box.dataset.job = j.id;
  const libDrills = ((library && library.tools) || []).filter((t) => t.type === "drill");
  const cands = new Map();
  for (const t of libDrills) cands.set(+Number(t.diameter_mm).toFixed(3), t);
  for (const s of sizes) if (!cands.has(+s.diameter.toFixed(3))) cands.set(+s.diameter.toFixed(3), null);
  const chosen = keep || (j.selection && j.selection.drills_available) || null;
  const matching = libDrills.map((t) => t.diameter_mm).filter((d) => sizes.some((s) => sameDiameter(s.diameter, d)));
  const def = chosen || (matching.length ? matching : libDrills.map((t) => t.diameter_mm));
  box.replaceChildren(...[...cands.entries()].sort((a, b) => a[0] - b[0]).map(([d, t]) => {
    const cb = el("input", { type: "checkbox", value: String(d) });
    cb.checked = def.some((x) => sameDiameter(x, d));
    // read-only: the drilling parameters come from the drill's library card
    const params = t ? [t.spindle_rpm != null ? `${t.spindle_rpm} ot/min` : "", t.feed_mm_min != null ? `posuv ${t.feed_mm_min} mm/min` : "",
      t.depth_mm != null ? `hloubka ${t.depth_mm} mm` : ""].filter(Boolean).join(" · ") : "";
    return el("label", params ? { title: params } : {}, cb, ` ${d} mm – `,
      el("span", { class: t ? "" : "miss", text: t ? t.name : "není v knihovně" }));
  }));
}

// library changed while a PCB job is open: refresh tool selects + drill list, keep the user's picks
function refreshJobFormFromLibrary() {
  const j = currentJob;
  if (!j || j.type !== "pcb" || !library) return;
  document.querySelectorAll("[data-tool-role]").forEach((s) => fillToolSelect(s, s.dataset.toolRole, s.value));
  const box = $("drill-avail");
  const keep = box.children.length ? [...box.querySelectorAll("input:checked")].map((c) => Number(c.value)) : null;
  renderDrills(j, false, keep && keep.length ? keep : null);
}

document.querySelectorAll("#job-body input[type=file]").forEach((inp) => {
  inp.onchange = async () => {
    const f = inp.files[0];
    const id = currentJob && currentJob.id;
    if (!f || !id) return;
    const role = inp.dataset.role;
    const span = document.querySelector(`.in-state[data-state="${role}"]`);
    const slot = span.closest(".fileslot");
    const maxMb = role === "gcode" ? limits.gcode_mb : limits.gerber_mb;
    if (maxMb && f.size > maxMb * 1048576) {
      span.textContent = `✗ ${f.name} má ${fmtSize(f.size)} – limit je ${maxMb} MB.`;
      slot.classList.add("bad"); inp.value = "";
      return;
    }
    slot.classList.remove("bad");
    span.textContent = `nahrávám ${f.name}…`;
    try {
      await apiUpload(jobUrl(id, `/files/${encodeURIComponent(role)}`), f, (p) => {
        span.textContent = `nahrávám ${f.name}… ${Math.round(p * 100)} %`;
      });
      if (role === "drill") $("drill-avail").dataset.job = "";
      if (id === selectedJobId) await loadJob(id);
      refreshJobList();
      maybeSuggestName(id);
    } catch (e) {
      if (id !== selectedJobId) return;
      span.textContent = "✗ " + e.message; inp.value = "";
      slot.classList.add("bad");
    }
  };
});

$("btn-generate").onclick = async () => {
  const j = currentJob;
  if (!j || j.id !== selectedJobId) return;
  const tools = {};
  document.querySelectorAll("[data-tool-role]").forEach((s) => { if (s.value) tools[s.dataset.toolRole] = s.value; });
  let drills = null;
  if (j.drill_sizes && j.drill_sizes.length) {
    drills = [...document.querySelectorAll("#drill-avail input:checked")].map((c) => Number(c.value));
    if (!drills.length) { showBanner("Vyber aspoň jeden dostupný vrták.", "alarm", "generate"); return; }
  }
  const options = { m118_tool_messages: $("opt-m118").checked, auto_ext_out: $("opt-autoext").checked };
  try {
    await api("POST", jobUrl(j.id, "/generate"), { tools, drills_available: drills, options });
    hideBanner("generate");
    loadJob(j.id);
  } catch (e) { showBanner("Generování: " + e.message, "alarm", "generate"); }
};

$("btn-send").onclick = async () => {
  const j = currentJob;
  if (!j || j.id !== selectedJobId) return;
  const id = j.id;
  $("btn-send").disabled = true;
  try {
    const r = await api("POST", jobUrl(id, "/send"), {});
    if (id === selectedJobId) {
      sendPending = true;
      setMsg("send-msg", `${r.remote}: nahrává se… Po dokončení bude soubor vybraný v Controlleru — spusť úlohu tam.`, "ok");
    }
    hideBanner("send");
  } catch (e) {
    if (id === selectedJobId) setMsg("send-msg", "✗ " + e.message, "err");
    showBanner("Odeslání: " + e.message, "alarm", "send");
  }
  if (id === selectedJobId) loadJob(id);
  refreshJobList();
};

// ---------------------------------------------------------------- job name dialog
// Same rules as core.sd_stem(): the SD file is <stem>_<YYYYMMDD-HHMMSS>.nc
function sdStem(name, fallback) {
  let out = "";
  for (const ch of String(name || "").normalize("NFKD")) {
    if (ch.codePointAt(0) < 128) { out += ch; continue; }
    const low = ch.toLowerCase();
    if (!Object.prototype.hasOwnProperty.call(sdTranslit, low)) continue; // combining marks etc. are dropped
    const t = String(sdTranslit[low]);
    out += ch !== low && t ? t[0].toUpperCase() + t.slice(1).toLowerCase() : t;
  }
  const clean = (x) => x.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^[._-]+|[._-]+$/g, "");
  return (clean(out) || clean(String(fallback || "job")) || "job").slice(0, 40);
}
const namePrompted = new Set(); // jobs whose suggested name was already offered in this page
let nameDlg = null;             // { id, mode: "suggest" | "rename" }
function updateNamePreview() {
  const id = nameDlg ? nameDlg.id : "job";
  $("name-sd").textContent = `${sdStem($("name-input").value.trim(), id)}_RRRRMMDD-HHMMSS.nc`;
}
function openNameDialog(j, mode) {
  if (!j || !j.id || $("name-dialog").open) return;
  nameDlg = { id: j.id, mode };
  const pcb = j.type === "pcb";
  $("name-title").textContent = pcb ? "Název desky" : "Název jobu";
  $("name-ic").setAttribute("href", pcb ? "#i-pcb" : "#i-code");
  $("name-desc").textContent = (mode === "suggest"
    ? (pcb ? "Navrženo podle názvu souborů z KiCadu. " : "Navrženo podle nahraného souboru. ") : "")
    + "Název uvidíš v seznamu jobů a podle něj se pojmenuje soubor na SD kartě.";
  $("name-keep").textContent = mode === "suggest" ? "Ponechat" : "Zrušit";
  $("name-input").value = j.name || "";
  $("name-save").disabled = false;
  setMsg("name-msg", "");
  updateNamePreview();
  $("name-dialog").showModal();
  $("name-input").focus();
  $("name-input").select();
}
// save=false: "Ponechat" / Esc / close – a suggested name is kept (and confirmed so it is not offered again)
async function finishNameDialog(save) {
  if (!nameDlg) { $("name-dialog").close(); return; }
  const { id, mode } = nameDlg;
  const j = currentJob && currentJob.id === id ? currentJob : null;
  let name = $("name-input").value.trim();
  if (!save) {
    if (!(mode === "suggest" && j && j.name_auto)) { nameDlg = null; $("name-dialog").close(); return; }
    name = j.name;
  }
  if (!name) { setMsg("name-msg", "Název nesmí být prázdný.", "err"); $("name-input").focus(); return; }
  if (j && name === j.name && !j.name_auto) { nameDlg = null; $("name-dialog").close(); return; }
  $("name-save").disabled = true;
  try {
    await api("POST", jobUrl(id, "/rename"), { name });
    nameDlg = null;
    $("name-dialog").close();
    hideBanner("rename");
    if (id === selectedJobId) loadJob(id);
    refreshJobList();
  } catch (e) {
    $("name-save").disabled = false;
    if (save) { setMsg("name-msg", "✗ " + e.message, "err"); return; }
    nameDlg = null;
    $("name-dialog").close();
    showBanner("Přejmenování: " + e.message, "alarm", "rename");
  }
}
// after an upload into a job with a placeholder name: offer the name derived from the file once
function maybeSuggestName(id) {
  const j = currentJob;
  if (!j || j.id !== id || id !== selectedJobId || !j.name_auto || namePrompted.has(id)) return;
  if (document.querySelector("dialog[open]")) return;
  namePrompted.add(id);
  openNameDialog(j, "suggest");
}
$("name-input").addEventListener("input", () => { updateNamePreview(); setMsg("name-msg", ""); });
$("name-form").onsubmit = (e) => { e.preventDefault(); finishNameDialog(true); };
$("name-keep").onclick = () => finishNameDialog(false);
$("name-close").onclick = () => finishNameDialog(false);
$("name-dialog").addEventListener("cancel", (e) => { e.preventDefault(); finishNameDialog(false); }); // Esc
$("btn-rename").onclick = () => {
  const j = currentJob;
  if (!j || j.id !== selectedJobId || j.status === "corrupt") return;
  openNameDialog(j, "rename");
};
$("btn-delete").onclick = async () => {
  const j = currentJob;
  if (!j || j.id !== selectedJobId) return;
  if (!confirm(`Smazat job „${j.name}“ včetně všech jeho souborů? (Soubory už nahrané v Carveře zůstanou.)`)) return;
  try {
    await api("DELETE", jobUrl(j.id), {});
    hideBanner("delete");
    if (selectedJobId === j.id) { selectedJobId = null; currentJob = null; renderJob(); history.replaceState(null, "", "#jobs"); }
    refreshJobList();
  } catch (e) { showBanner("Smazání: " + e.message, "alarm", "delete"); }
};

// ---------------------------------------------------------------- tool library
const TYPE_LABELS = { vbit: "V-bit", endmill: "End mill", drill: "Drill" };
const ROLE_LABELS = { isolation: "izolace", outline: "obrys", milldrill: "frézované díry", drill: "vrtání" };
const FIELD_LABELS = {
  id: "ID", name: "Název", type: "Typ", number: "Číslo T", diameter_mm: "Průměr", spindle_rpm: "Otáčky",
  feed_mm_min: "Posuv", plunge_mm_min: "Zanoření", stepdown_mm: "Krok do hloubky", depth_mm: "Hloubka",
  angle_deg: "Úhel V-bitu", notes: "Poznámka",
};
const NUM_FIELDS = ["diameter_mm", "spindle_rpm", "feed_mm_min", "plunge_mm_min", "stepdown_mm", "depth_mm", "angle_deg"];
let editingTool = null;
let libHasNumber = false; // backend sends tools[].number (T number used in the G-code)

// Server messages may still be English with internal field names -> Czech.
function translateLibError(msg) {
  let m = String(msg || "");
  const RULES = [
    [/^Tool ('[^']*'|"[^"]*"|\?): /, "Nástroj $1: "],
    [/Invalid tool id (\S+) \(use lowercase letters, digits, '\.', '_', '-'\)/, "Neplatné ID $1 (jen malá písmena, číslice, '.', '_', '-')"],
    [/Tool id (\S+) already exists/, "Nástroj s ID $1 už existuje"],
    [/Unknown tool id (\S+)/, "Neznámý nástroj $1"],
    [/Duplicate tool id (\S+)/, "Duplicitní ID nástroje $1"],
    [/is the default for (.+); change the defaults first/, "je výchozí pro $1 – nejdřív změň výchozí nástroje"],
    [/Tool id cannot be changed; remove and add instead/, "ID nástroje nejde změnit – smaž ho a přidej nový"],
    [/must be > 0, got/, "musí být > 0, zadáno"],
    [/must be a number, got/, "musí být číslo, zadáno"],
    [/must be negative \(below the surface\), got/, "musí být záporná (pod povrchem), zadáno"],
    [/must be < 180/, "musí být < 180"],
    [/ is required/, " je povinné"],
    [/name must be a non-empty string/, "název nesmí být prázdný"],
    [/name contains forbidden character\(s\)/, "název obsahuje zakázané znaky"],
    [/type must be one of/, "typ musí být jeden z"],
    [/unknown field\(s\)/, "neznámé pole"],
    [/missing field\(s\)/, "chybí pole"],
    [/notes must be a string/, "poznámka musí být text"],
  ];
  for (const [re, to] of RULES) m = m.replace(re, to);
  // Czech server message with the internal name in parentheses: "hloubka (depth_mm)" -> "hloubka"
  m = m.replace(new RegExp(` \\((?:${Object.keys(FIELD_LABELS).join("|")})\\)`, "g"), "");
  for (const [k, v] of Object.entries(FIELD_LABELS)) {
    if (k === "id" || k === "name" || k === "type") continue; // too generic as plain words
    m = m.replace(new RegExp(`\\b${k}\\b`, "g"), v);
  }
  return m;
}

async function loadLibrary() {
  try { library = await api("GET", "/api/library"); } catch (e) { showBanner("Knihovna nástrojů: " + e.message, "alarm", "library"); return; }
  hideBanner("library");
  renderLibrary();
}
function cell(v, cls = "num") {
  return (v === null || v === undefined || v === "") ? el("td", { class: cls }, el("span", { class: "muted-dash", text: "–" })) : el("td", { class: cls, text: v });
}
function renderLibrary() {
  if (!library || !Array.isArray(library.tools)) return;
  libHasNumber = library.tools.some((t) => Number.isInteger(t.number));
  $("lib-path").textContent = library.path || "";
  $("nav-lib-count").textContent = String(library.tools.length);
  $("nav-lib-count").classList.toggle("hidden", !library.tools.length);
  $("th-tnum").classList.toggle("hidden", !libHasNumber);
  $("f-number").classList.toggle("hidden", !libHasNumber);
  $("tool-form").elements.number.disabled = !libHasNumber;
  const defaults = library.defaults || {};
  $("lib-table").replaceChildren(...library.tools.map((t) => {
    const roles = Object.entries(defaults).filter(([, id]) => id === t.id).map(([r]) => r);
    return el("tr", { class: editingTool === t.id ? "editing" : "", "data-id": t.id },
      ...(libHasNumber ? [el("td", {}, Number.isInteger(t.number) ? el("span", { class: "tno", text: `T${t.number}` }) : el("span", { class: "muted-dash", text: "–" }))] : []),
      el("td", { class: "mono id", text: t.id }),
      el("td", { class: "nm" }, el("b", { text: t.name }),
        ...(roles.length ? [el("div", { class: "rolechips", title: "výchozí pro role" },
          ...roles.map((r) => el("span", { class: "chip plain info", text: ROLE_LABELS[r] || r })))] : [])),
      el("td", {}, el("span", { class: "typeic " + t.type }, el("i"), `${TYPE_LABELS[t.type] || t.type}${t.angle_deg ? ` ${t.angle_deg}°` : ""}`)),
      cell(t.diameter_mm), cell(t.spindle_rpm, "num hide-sm"), cell(t.feed_mm_min, "num hide-sm"),
      cell(t.plunge_mm_min, "num hide-sm hide-md"), cell(t.stepdown_mm, "num hide-sm hide-md"), cell(t.depth_mm, "num hide-sm"),
      el("td", {}, el("div", { class: "rowact" },
        el("button", { type: "button", class: "btn sm ghost icon-btn", title: "Upravit", "aria-label": `Upravit nástroj ${t.name}`, onclick: () => editTool(t) }, icon("edit")),
        el("button", { type: "button", class: "btn sm ghost icon-btn danger", title: "Smazat", "aria-label": `Smazat nástroj ${t.name}`, onclick: () => removeTool(t) }, icon("trash")))));
  }));
  document.querySelectorAll("[data-default-role]").forEach((s) => fillToolSelect(s, s.dataset.defaultRole, defaults[s.dataset.defaultRole]));
  refreshJobFormFromLibrary();
}
function markEditingRow() {
  document.querySelectorAll("#lib-table tr").forEach((tr) => tr.classList.toggle("editing", tr.dataset.id === editingTool));
}
function editTool(t) {
  editingTool = t.id;
  const f = $("tool-form");
  for (const inp of f.elements) if (inp.name) inp.value = t[inp.name] ?? "";
  f.elements.id.disabled = true;
  $("tool-form-title").textContent = `Upravit nástroj ${t.id}`;
  setMsg("tool-form-msg", "");
  markEditingRow();
  f.scrollIntoView({ behavior: "smooth", block: "nearest" });
  f.elements.name.focus({ preventScroll: true });
}
function resetToolForm() {
  editingTool = null;
  const f = $("tool-form");
  f.reset(); f.elements.id.disabled = false;
  $("tool-form-title").textContent = "Přidat nástroj";
  markEditingRow();
}
$("tool-cancel").onclick = () => { resetToolForm(); setMsg("tool-form-msg", ""); };
$("btn-add-tool").onclick = () => {
  resetToolForm(); setMsg("tool-form-msg", "");
  const f = $("tool-form");
  if (libHasNumber && library) {
    // suggest the first free T number
    const used = new Set(library.tools.map((t) => t.number));
    for (let n = 1; n <= 99; n++) if (!used.has(n)) { f.elements.number.value = String(n); break; }
  }
  f.scrollIntoView({ behavior: "smooth", block: "nearest" });
  f.elements.id.focus({ preventScroll: true });
};
$("tool-form").onsubmit = async (e) => {
  e.preventDefault();
  const f = $("tool-form");
  const data = {};
  for (const inp of f.elements) {
    if (!inp.name || inp.disabled) continue;
    const v = inp.value.trim();
    if (inp.name === "number") {
      if (v === "") continue; // the server decides (assigns / reports "required")
      if (!/^\d{1,2}$/.test(v) || +v < 1 || +v > 99) { setMsg("tool-form-msg", "✗ Číslo T musí být celé číslo 1–99.", "err"); inp.focus(); return; }
      const clash = library && library.tools.find((t) => t.number === +v && t.id !== editingTool);
      if (clash) { setMsg("tool-form-msg", `✗ T${v} už má nástroj ${clash.name} (${clash.id}).`, "err"); inp.focus(); return; }
      data.number = +v;
    } else if (NUM_FIELDS.includes(inp.name)) {
      if (v === "") { if (editingTool) data[inp.name] = null; continue; }
      const n = Number(v.replace(",", "."));
      data[inp.name] = Number.isFinite(n) ? n : v;
    } else data[inp.name] = v;
  }
  try {
    library = editingTool ? await api("PUT", `/api/library/tools/${encodeURIComponent(editingTool)}`, data)
      : await api("POST", "/api/library/tools", data);
    setMsg("tool-form-msg", "✓ Uloženo", "ok");
    resetToolForm(); renderLibrary();
  } catch (err) {
    setMsg("tool-form-msg", "✗ " + translateLibError(err.message), "err");
    loadLibrary(); // the table must show what is really stored
  }
};
async function removeTool(t) {
  if (!confirm(`Smazat nástroj ${t.name} (${t.id}) z knihovny?`)) return;
  try { library = await api("DELETE", `/api/library/tools/${encodeURIComponent(t.id)}`, {}); hideBanner("library"); renderLibrary(); }
  catch (e) { showBanner("Smazání nástroje: " + translateLibError(e.message), "alarm", "library"); loadLibrary(); }
}
$("btn-save-defaults").onclick = async () => {
  const d = {};
  document.querySelectorAll("[data-default-role]").forEach((s) => { d[s.dataset.defaultRole] = s.value || null; });
  try { library = await api("PUT", "/api/library/defaults", d); renderLibrary(); setMsg("defaults-msg", "✓ Uloženo", "ok"); }
  catch (e) { setMsg("defaults-msg", "✗ " + translateLibError(e.message), "err"); loadLibrary(); }
};

// ---------------------------------------------------------------- bug reports
function clientInfo() {
  return {
    url: location.href, view: (document.querySelector(".tab.active") || {}).dataset?.view || "",
    viewport: `${window.innerWidth}x${window.innerHeight} @${window.devicePixelRatio}`,
    language: navigator.language, time: new Date().toString(), secure_context: window.isSecureContext,
    notification: ("Notification" in window) ? Notification.permission : "unsupported",
    job_open: selectedJobId, web_offline: offline,
    js_errors: jsErrors.slice(),
    ui_log: [...$("log").children].slice(0, 50).map((li) => li.textContent),
  };
}
function resetBugForm() {
  $("bug-desc").value = "";
  $("bug-job").value = selectedJobId && [...$("bug-job").options].some((o) => o.value === selectedJobId) ? selectedJobId : "";
  $("bug-attach").checked = false;
  updateBugAttach();
  $("bug-submit").disabled = false;
}
async function openBugDialog() {
  setMsg("bug-msg", "");
  $("bug-submit").disabled = false;
  const sel = $("bug-job");
  sel.replaceChildren(el("option", { value: "", text: "— žádný —" }));
  try {
    const jobs = await api("GET", "/api/jobs");
    for (const j of jobs) sel.append(el("option", { value: j.id, text: `${j.name} (${j.id})` }));
  } catch (e) { /* the report still works without the job list */ }
  if (selectedJobId) sel.value = selectedJobId;
  $("bug-attach").checked = false;
  updateBugAttach();
  $("bug-dialog").showModal();
  $("bug-desc").focus();
}
function updateBugAttach() { $("bug-attach").disabled = !$("bug-job").value; if (!$("bug-job").value) $("bug-attach").checked = false; }
$("bug-job").onchange = updateBugAttach;
$("btn-bug").onclick = openBugDialog;
$("bug-cancel").onclick = () => $("bug-dialog").close();
$("bug-close").onclick = () => $("bug-dialog").close();
$("bug-form").onsubmit = async (e) => {
  e.preventDefault();
  const description = $("bug-desc").value.trim();
  if (!description) { setMsg("bug-msg", "Popiš prosím problém.", "err"); return; }
  $("bug-submit").disabled = true;
  setMsg("bug-msg", "Ukládám…");
  try {
    const r = await api("POST", "/api/bugreport", {
      description, job_id: $("bug-job").value || null, attach_job: $("bug-attach").checked, client: clientInfo() });
    setMsg("bug-msg", r.message, "ok");
    resetBugForm(); // ready for another report
    logLine(r.message, false, "info");
    refreshBugList();
  } catch (err) {
    setMsg("bug-msg", "✗ " + err.message, "err");
    $("bug-submit").disabled = false;
  }
};
async function refreshBugList() {
  let list;
  try { list = await api("GET", "/api/bugreports"); } catch (e) { return; }
  $("bug-count").textContent = String(list.length);
  $("bug-count").classList.toggle("hidden", !list.length);
  $("bug-list").replaceChildren(...(list.length ? list.map((b) => el("li", {}, icon("bug"),
    el("div", { class: "bug-body" }, el("div", { class: "n", text: b.name }),
      b.summary ? el("div", { class: "d", text: b.summary }) : "",
      el("div", { class: "t", text: fmtDate(b.created) }))))
    : [el("li", { class: "hint", text: "Zatím žádná hlášení." })]));
}

// ---------------------------------------------------------------- fake scenarios (dev only)
const SCENARIO_LABELS = {
  start: "Spustit vybraný soubor (výměna toolu ve 40 %)",
  job: "Spustit úlohu",
  tool_done: "Potvrdit výměnu toolu",
  alarm: "Úloha s alarmem ve 30 %",
  clear_alarm: "Zrušit alarm",
  stop: "Zastavit úlohu (Stop)",
  disconnect: "Odpojit",
  connect: "Připojit",
  disconnect_mid_job: "Výpadek USB uprostřed úlohy",
  disconnect_end: "Úloha skončí během výpadku USB",
};
function renderScenarioButtons(names) {
  $("fake-btns").replaceChildren(...names.map((n) => el("button", { type: "button", class: "btn sm", "data-scenario": n,
    text: SCENARIO_LABELS[n] || n, onclick: () => runScenario(n) })));
}
async function runScenario(name) {
  try { await api("POST", "/api/fake/scenario", { name }); logLine(`Fake scénář: ${name}`, false, "info"); }
  catch (e) { logLine(`Fake scénář ${name}: ${e.message}`, true); }
}
document.querySelectorAll("[data-scenario]").forEach((b) => { b.onclick = () => runScenario(b.dataset.scenario); });
// /api/info.scenarios (if the fake server sends it) replaces the static buttons from index.html.
// No probing with an invalid name: that would put a 400 into the console on every load.
function loadScenarios(info) {
  const names = Array.isArray(info.scenarios) ? info.scenarios.filter((n) => typeof n === "string" && /^[a-z_]+$/.test(n)) : null;
  if (names && names.length) renderScenarioButtons(names.filter((n) => n !== "job" || !names.includes("start")));
}
async function loadInfo() {
  try {
    const info = await api("GET", "/api/info");
    infoFake = !!info.fake;
    if (info.sd_translit && typeof info.sd_translit === "object") sdTranslit = info.sd_translit;
    if (info.limits) {
      if (info.limits.gerber_mb > 0) limits.gerber_mb = info.limits.gerber_mb;
      if (info.limits.gcode_mb > 0) limits.gcode_mb = info.limits.gcode_mb;
    }
    if (infoFake) loadScenarios(info);
    render(snap);
  } catch (e) { /* state stream still decides via snapshot.fake */ }
}

// ---------------------------------------------------------------- stream
let unloading = false;
window.addEventListener("pagehide", () => { unloading = true; });
window.addEventListener("pageshow", (e) => { if (e.persisted) { unloading = false; connect(); } });
function connect() {
  clearTimeout(reconnectTimer);
  if (es) es.close();
  es = new EventSource("/api/events");
  es.addEventListener("state", (e) => {
    let d;
    try { d = JSON.parse(e.data); } catch (err) { return; }
    if (offline) setOffline(false);
    render(d);
  });
  es.addEventListener("event", (e) => {
    let d;
    try { d = JSON.parse(e.data); } catch (err) { return; }
    handleEvent(d);
  });
  es.onopen = () => {
    const initial = !everOnline;
    everOnline = true;
    logLine(initial ? "Spojení s web serverem OK" : "Spojení s web serverem obnoveno", false, "info");
    catchUpEvents(initial);
  };
  es.onerror = () => {
    if (unloading) return; // navigation / reload aborts the stream – not an outage
    setOffline(true);
    // the browser retries by itself unless the stream is closed for good (HTTP error)
    if (es.readyState === EventSource.CLOSED) reconnectTimer = setTimeout(connect, 3000);
  };
}

$("reload-btn").onclick = () => location.reload();
updateNotifyButton();
updateSoundChip();
render({});
connect();
refreshBugList();
loadInfo();
function route() {
  const h = location.hash.slice(1);
  if (h.startsWith("jobs/")) {
    showView("jobs");
    let id = h.slice(5);
    try { id = decodeURIComponent(id); } catch (e) { id = ""; }
    if (!isJobId(id)) { openJob(""); return; }
    if (selectedJobId !== id) openJob(id);
  } else if (["jobs", "library", "status"].includes(h)) showView(h);
}
window.addEventListener("hashchange", route);
route();
// counts in the sidebar (cheap GETs; the views refresh them again when opened)
if (!jobsCache.length) refreshJobList();
if (!library) loadLibrary();
