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
// upload limits (overridden by /api/info.limits: *_bytes, chunk_threshold, chunk_bytes, max_request_bytes;
// older hubs only gcode_mb / gerber_mb). No chunk_threshold -> uploads are never chunked.
let limits = { gerber_mb: 20, gcode_mb: 200 };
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
// duration as in Historie (stats.js fmtDur): "4 s", "2 min 05 s", "1 h 16 min" – whole seconds, truncated (HS-09, VAL-11)
function fmtDur(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  if (h) return `${h} h ${String(m).padStart(2, "0")} min`;
  if (m) return `${m} min ${String(s).padStart(2, "0")} s`;
  return `${s} s`;
}
// KA-01: one number parser / formatter for the whole hub (window.cwNum, also for page modules).
// parse: "0,2", "0.2", " −0,1 ", "13 000" -> number; anything else (incl. "1,2,3", "abc", "") -> NaN.
// format: cs-CZ, decimal comma, true minus "−", non-breaking space before the unit and between thousands
//   ({min, max} fraction digits, unit, group: false = no thousands separator).
// input: value written back into an <input>: decimal comma, ASCII "-", no grouping ("-0,1", "13000").
const cwNum = (() => {
  const NUM_RE = /^[-+]?(\d+(\.\d*)?|\.\d+)$/;
  function parse(v) {
    if (typeof v === "number") return Number.isFinite(v) ? v : NaN;
    const t = String(v ?? "").trim().replace(/[\s\u00a0\u202f]/g, "").replace(/[\u2212\u2013]/g, "-").replace(",", ".");
    return NUM_RE.test(t) ? Number(t) : NaN;
  }
  function fmtCore(v, min, max, group) {
    const s = Math.abs(v).toLocaleString(LOCALE, { minimumFractionDigits: min, maximumFractionDigits: max, useGrouping: group });
    return { s: s.replace(/[\s\u202f]/g, "\u00a0"), neg: v < 0 && /[1-9]/.test(s) };
  }
  function format(v, opts = {}) {
    if (typeof v !== "number" || !Number.isFinite(v)) return "–";
    const { min = 0, max = 3, unit = "", group = true } = opts;
    const r = fmtCore(v, min, max, group);
    return (r.neg ? "\u2212" : "") + r.s + (unit ? "\u00a0" + unit : "");
  }
  function input(v, max = 3) {
    if (typeof v !== "number" || !Number.isFinite(v)) return v === null || v === undefined ? "" : String(v);
    const r = fmtCore(v, 0, max, false);
    return (r.neg ? "-" : "") + r.s;
  }
  return Object.freeze({ parse, format, input });
})();
window.cwNum = cwNum;
function num(v, d = 3) { return cwNum.format(v, { min: d, max: d, group: false }); }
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
function fmtSize(b) { return b < 1024 ? `${b} B` : b < 1048576 ? cwNum.format(b / 1024, { min: 1, max: 1, unit: "kB" }) : cwNum.format(b / 1048576, { min: 1, max: 1, unit: "MB" }); }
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
// KA-10 / ER-11: one inline validation pattern for every form – red text under the field (<p id="<field>-err">),
// aria-invalid + aria-describedby, cleared on input; no native browser bubbles (forms have novalidate).
// window.cwFieldError for the page modules (Historie, Kalkulačka).
function fieldError(inp, msg, anchor = null) {
  if (!inp) return;
  const id = (inp.id || inp.name || "f") + "-err";
  let err = document.getElementById(id);
  const desc = (inp.getAttribute("aria-describedby") || "").split(/\s+/).filter((x) => x && x !== id);
  if (msg) {
    if (!err) {
      err = el("p", { id, class: "f-err", role: "alert" });
      (anchor || inp).after(err);
      if (!inp.dataset.errClear) {
        inp.dataset.errClear = "1";
        inp.addEventListener("input", () => { if (inp.getAttribute("aria-invalid") === "true" && !inp.dataset.errKeep) fieldError(inp, null); });
      }
    }
    err.textContent = msg; err.hidden = false;
    inp.setAttribute("aria-invalid", "true");
    inp.setAttribute("aria-describedby", [id, ...desc].join(" "));
  } else {
    if (err) { err.textContent = ""; err.hidden = true; }
    inp.removeAttribute("aria-invalid");
    if (desc.length) inp.setAttribute("aria-describedby", desc.join(" ")); else inp.removeAttribute("aria-describedby");
  }
}
window.cwFieldError = fieldError;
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
// a finished send to the SD card (the web never starts the job – that stays at the machine)
function sdDoneText(file) { return `Soubor ${file ? file + " " : ""}je na SD. Úlohu spustíš v Controlleru u stroje.`; }

// ---------------------------------------------------------------- identity
// Remote access (relay): the hub knows the signed-in user (/api/info.user = {name, email}) – shown read-only,
// no dialog. Local web (no login): the name is stored only in this browser and every API request carries it
// in X-CW-User ({"name"}) so the server can say who reported a bug, created / uploaded a job and who works on
// the Carvera. Older records may still have a `team` – it is never shown.
const USER_KEY = "cw.user";
const USER_MAX = 40;
const IDENT_MISSING_MSG = "Nejdřív vyplň své jméno.";
// "Později" in the identity dialog: do not ask again on page load for this long (ST-07). Actions that
// need the identity (job, upload, bug report) still ask via requireUser().
const USER_LATER_KEY = "cw.user.later";
const USER_LATER_MS = 7 * 24 * 3600 * 1000;
function userPostponed() {
  try {
    const t = Number(localStorage.getItem(USER_LATER_KEY) || sessionStorage.getItem(USER_LATER_KEY) || 0);
    return Number.isFinite(t) && t > 0 && Date.now() - t < USER_LATER_MS;
  } catch (e) { return false; }
}
function rememberUserPostponed() {
  const v = String(Date.now());
  try { localStorage.setItem(USER_LATER_KEY, v); } catch (e) { try { sessionStorage.setItem(USER_LATER_KEY, v); } catch (e2) { /* this page only */ } }
}
function cleanUser(u) {
  if (!u || typeof u !== "object") return null;
  const name = String(u.name || "").trim();
  if (!name || name.length > USER_MAX) return null;
  return { name };
}
let localUser = (() => { try { return cleanUser(JSON.parse(localStorage.getItem(USER_KEY) || "null")); } catch (e) { return null; } })();
let relayUser = null;    // /api/info.user: {name, email} signed in through the relay (identity is fixed)
let relayMode = false;   // /api/info.relay: this page talks to the hub through the relay
let currentUser = localUser;
// /api/info answered (identity known); the first-visit dialog and ensureUser() wait for it
let infoKnown = false;
let infoReadyResolve;
const infoReady = new Promise((r) => { infoReadyResolve = r; });
function setRelayUser(u) {
  const name = u && typeof u === "object" ? String(u.name || "").trim() : "";
  const email = u && typeof u === "object" && typeof u.email === "string" ? u.email.trim() : "";
  relayUser = name || email ? { name: name || email, email: email || null } : null;
  currentUser = relayUser || localUser;
}
function userHeader() { return !relayUser && localUser ? encodeURIComponent(JSON.stringify({ name: localUser.name })) : ""; }
function personLabel(p) {
  if (!p) return "";
  if (typeof p === "string") return p;
  return String(p.name || "").trim() || String(p.email || "").trim();
}
// person name in bold; the e-mail (signed in through the relay) in the tooltip
function personNode(p) {
  if (!p || typeof p !== "object") return document.createTextNode(personLabel(p) || "–");
  const email = typeof p.email === "string" ? p.email.trim() : "";
  return el("span", Object.assign({ class: "person" }, email ? { title: email } : {}), el("b", { text: personLabel(p) || "?" }));
}

// ---------------------------------------------------------------- API + CSRF
// ER-11: server error codes -> one human Czech sentence (pattern of translateLibError). A function gets
// the server message and may keep its more specific Czech text.
const KICAD_EXT_RE = /\.(zip|gbr|gtl|gbl|gko|gm1|drl|xln|exc|gbrjob)\b/i;
const ERR_CZ = {
  job_not_found: (m) => (/mezitím|smazán/i.test(m) ? m : "Job mezitím někdo smazal."),
  board_not_found: () => "Deska mezitím z jobu zmizela (někdo ji smazal) – obnov stránku.",
  invalid_stock: () => "Rozměr cuprextitu musí být 1–1000 mm.",
  invalid_spacing: () => "Mezera mezi deskami musí být 0–50 mm.",
  invalid_placement: () => "Poloha desky je mimo povolený rozsah (±2000 mm).",
  invalid_extension: (m) => (KICAD_EXT_RE.test(m) ? "Tohle jsou podklady z KiCadu – patří do PCB jobu (tlačítko „Nový PCB job“)." : m),
  invalid_job_id: () => "Odkaz na job je neplatný – vyber job ze seznamu.",
  invalid_json: () => "Požadavek se nepodařilo zpracovat – obnov stránku a zkus to znovu.",
  invalid_body: () => "Požadavek se nepodařilo zpracovat – obnov stránku a zkus to znovu.",
  bad_csrf: () => "Bezpečnostní token vypršel – obnov stránku.",
  bad_origin: () => "Požadavek přišel z cizí stránky a byl odmítnut – otevři hub přímo.",
  missing_origin: () => "Prohlížeč neposlal původ požadavku – obnov stránku, případně zkus jiný prohlížeč.",
  bad_host: () => "Hub je otevřený přes nepovolenou adresu – otevři ho adresou, kterou ti dal správce.",
  bad_content_type: () => "Požadavek se nepodařilo zpracovat – obnov stránku a zkus to znovu.",
  internal: () => "Na serveru se něco pokazilo – zkus to znovu; když to nepomůže, nahlas chybu.",
  client_disconnected: () => "Spojení se přerušilo dřív, než server odpověděl – zkus to znovu.",
  not_found: (m) => (/SVG/.test(m) ? "Náhled zatím není k dispozici." : m),
  too_large: (m) => m || "Soubor je moc velký.",
  // remote access through the relay
  uplink_offline: () => RELAY_TEXT.uplink_offline,
  relay_busy: () => RELAY_TEXT.relay_busy,
  timeout: () => RELAY_TEXT.timeout,
  not_relayed: () => "Tahle část hubu přes vzdálený přístup nejde – použij ji na notebooku u stroje.",
  bad_relay: () => "Vzdálený přístup byl odmítnut – obnov stránku.",
  read_only: () => "Vzdálený přístup je teď jen pro čtení – změny udělej na notebooku u stroje.",
  upload_not_found: () => "Rozpracované nahrávání na serveru vypršelo – nahraj soubor znovu.",
};
// 502/503/504 from the relay: the notebook at the machine is not reachable / busy
const RELAY_TEXT = {
  uplink_offline: "Notebook u stroje je offline – zkus to za chvíli.",
  relay_busy: "Vzdálený přístup je teď vytížený – zkus to za chvíli.",
  timeout: "Notebook u stroje neodpověděl včas – zkus to za chvíli (šlo-li o změnu, nejdřív zkontroluj, jestli se neprovedla).",
};
function relayTrouble(err) {
  if (!err || ![502, 503, 504].includes(err.status) || !RELAY_TEXT[err.code]) return;
  showBanner(RELAY_TEXT[err.code], "warn", "relay");
}
function errText(code, message, status) {
  const f = code && ERR_CZ[code];
  if (f) return f(String(message || ""));
  if (message) return message;
  return status >= 500 ? `Server vrátil chybu (${status}) – zkus to znovu za chvíli.` : `Požadavek se nepovedl (chyba ${status}).`;
}
function apiError(j, status) {
  // {"error": "code", "message": "…"} (older endpoints) or {"error": "Czech message", "code": "code"} (board)
  const errTextRaw = j && typeof j.error === "string" ? j.error : "";
  const isCode = /^[a-z0-9_]+$/.test(errTextRaw);
  const code = (j && typeof j.code === "string" && j.code) || (j && j.error);
  const err = new Error(errText(code, (j && j.message) || (errTextRaw && !isCode ? errTextRaw : ""), status));
  err.code = code; err.status = status;
  if (j && typeof j === "object") err.data = j;
  if (j && j.message) err.serverMessage = j.message;
  return err;
}
// ER-11: the web server did not answer. GET: nothing happened; a change: it may or may not have been done
function netError(method) {
  const e = new Error(method === "GET" ? "Web server neodpovídá – zkus to znovu za chvíli."
    : "Web server neodpovídá – nevím, jestli se akce provedla. Zkontroluj stav a případně to zkus znovu.");
  e.code = "network";
  return e;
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
// mutations that record who did them: ask for the identity first
function needsUser(method, url) { return method !== "GET" && /^\/api\/(jobs|feedback)(\/|$|\?)/.test(url); }
async function ensureUser() {
  if (!infoKnown) await Promise.race([infoReady, new Promise((r) => setTimeout(r, 3000))]);
  if (currentUser) return;
  if (!await requireUser()) throw new Error(IDENT_MISSING_MSG);
}
function isIdentError(e) {
  return !!e && e.status === 400 && (e.code === "user_required" || String(e.message || "").trim() === IDENT_MISSING_MSG);
}
async function api(method, url, body, retry = {}) {
  if (needsUser(method, url) && !retry.user) await ensureUser();
  const opts = { method, headers: { "X-CSRF-Token": csrfToken } };
  const uh = userHeader();
  if (uh) opts.headers["X-CW-User"] = uh;
  if (body instanceof FormData) opts.body = body;
  else if (method !== "GET") { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body || {}); }
  let r, j;
  try {
    r = await fetch(url, opts);
    j = await r.json();
  } catch (e) {
    if (r) throw apiError(null, r.status); // not JSON (proxy / crash page)
    throw netError(method);
  }
  if (r.status === 403 && j && j.error === "bad_csrf" && !retry.csrf && await refreshCsrf()) {
    return api(method, url, body, Object.assign({}, retry, { csrf: true }));
  }
  if (!r.ok || (j && j.ok === false)) {
    const err = apiError(j, r.status);
    relayTrouble(err);
    if (err.code === "job_not_found" && method !== "GET") jobGone(url); // V8b-01
    // the server does not know who we are (identity missing / rejected): ask and retry once
    if (isIdentError(err) && !retry.ident && await requireUser(true)) {
      return api(method, url, body, Object.assign({}, retry, { ident: true, user: true }));
    }
    throw err;
  }
  return j;
}
// One XHR request (fetch has no upload progress). body: FormData | Blob (octet: true) | object (JSON) | undefined.
// opts: {onProgress(loaded, total), signal, octet, quiet}. Resolves the JSON answer, rejects with apiError /
// netError / an "aborted" error. A stale CSRF token is refreshed once.
function xhrReq(method, url, body, opts = {}, retried = false) {
  return new Promise((resolve, reject) => {
    const { onProgress, signal } = opts;
    if (signal && signal.aborted) { reject(cwUpload.abortError()); return; }
    const xhr = new XMLHttpRequest();
    xhr.open(method, url);
    xhr.setRequestHeader("X-CSRF-Token", csrfToken);
    xhr.setRequestHeader("Accept", "application/json");
    const uh = userHeader();
    if (uh) xhr.setRequestHeader("X-CW-User", uh);
    let payload = null;
    if (body instanceof FormData) payload = body;
    else if (opts.octet) { xhr.setRequestHeader("Content-Type", "application/octet-stream"); payload = body; }
    else if (method !== "GET") { xhr.setRequestHeader("Content-Type", "application/json"); payload = JSON.stringify(body || {}); }
    if (onProgress && xhr.upload) xhr.upload.onprogress = (e) => { if (e.lengthComputable && e.total) onProgress(e.loaded, e.total); };
    const onAbort = () => xhr.abort();
    if (signal) signal.addEventListener("abort", onAbort, { once: true });
    const done = () => { if (signal) signal.removeEventListener("abort", onAbort); };
    xhr.onload = () => {
      done();
      let j = null;
      try { j = JSON.parse(xhr.responseText); } catch (e) { /* not JSON */ }
      if (xhr.status === 403 && j && j.error === "bad_csrf" && !retried) {
        refreshCsrf().then((ok) => (ok ? xhrReq(method, url, body, opts, true).then(resolve, reject) : reject(apiError(j, xhr.status))));
        return;
      }
      if (xhr.status >= 200 && xhr.status < 300 && j && j.ok !== false) { resolve(j); return; }
      const err = apiError(j, xhr.status);
      if (!opts.quiet) relayTrouble(err);
      reject(err);
    };
    xhr.onerror = () => { done(); reject(netError(method)); };
    xhr.onabort = () => { done(); reject(cwUpload.abortError()); };
    xhr.send(payload);
  });
}
// Server limits for uploads: /api/info.limits (bytes; older hubs only gcode_mb / gerber_mb)
function limitBytes(kind) {
  const b = Number(limits[kind + "_bytes"]);
  if (b > 0) return b;
  const mb = Number(limits[kind + "_mb"]);
  return mb > 0 ? mb * 1048576 : 0;
}
// "20 MB" for a limit in bytes
function fmtLimit(b) { return `${cwNum.format(b / 1048576, { max: 0 })} MB`; }
// File upload with progress.
async function apiUpload(url, file, onProgress, opts) {
  return apiUploadForm(url, () => { const fd = new FormData(); fd.append("file", file, file.name); return fd; }, onProgress, opts);
}
// Multipart upload of a FormData built by makeFd() (called again on a retry). Files above
// limits.chunk_threshold go through the chunk API first (upload.js); onProgress(0…1) covers everything.
// opts.signal (AbortSignal) cancels the upload.
async function apiUploadForm(url, makeFd, onProgress, opts = {}) {
  await ensureUser();
  const once = () => cwUpload.sendForm(makeFd, {
    limits, signal: opts.signal, onProgress,
    req: (method, u, body, o) => xhrReq(method, u, body, Object.assign({ signal: opts.signal }, o || {})),
    post: (build, prog) => xhrReq("POST", url, build(), { signal: opts.signal, onProgress: prog ? (l, t) => prog(l / t) : null }),
  });
  try { return await once(); } catch (e) {
    if (isIdentError(e) && await requireUser(true)) return once();
    throw e;
  }
}

// ---------------------------------------------------------------- identity dialog
let userWaiters = [];    // resolvers of requireUser() while the dialog is open
let userDlgForced = false; // opened because an action needs the identity
function signedInText(u) { return `Přihlášen: ${u.name}${u.email && u.email !== u.name ? ` (${u.email})` : ""}`; }
function updateUserChip() {
  $("user-chip-text").textContent = currentUser ? currentUser.name : "Kdo jsi?";
  const lbl = relayUser ? `${signedInText(relayUser)} – jméno je z přihlášení`
    : currentUser ? `Jsi: ${personLabel(currentUser)} – klikni pro změnu` : "Kdo jsi? Nastavit jméno";
  $("btn-user").setAttribute("aria-label", lbl);
  $("btn-user").title = lbl;
  $("btn-user").classList.toggle("unset", !currentUser);
  $("btn-user").classList.toggle("signed-in", !!relayUser);
  const as = $("fb-as");
  if (as) as.textContent = currentUser ? `Uloží se pod jménem ${personLabel(currentUser)}.` : "";
}
// Opens the "Kdo jsi?" dialog; resolves true once a valid identity is saved, false when closed.
// force: the server rejected the identity -> always ask (even if one is stored).
// Signed in through the relay: the identity is fixed, never asked for.
function requireUser(force = false) {
  if (relayUser) return Promise.resolve(!force);
  if (currentUser && !force) return Promise.resolve(true);
  return new Promise((resolve) => {
    userWaiters.push(resolve);
    openUserDialog(true);
  });
}
function openUserDialog(forced = false) {
  const ro = !!relayUser; // read-only: who is signed in
  userDlgForced = !ro && (userDlgForced || forced);
  $("user-title").textContent = ro ? "Přihlášený uživatel" : "Kdo jsi?";
  $("user-desc").textContent = ro
    ? `${signedInText(relayUser)}. Jméno je z přihlášení – tady ho změnit nejde. Uvidí ho ostatní u jobů, odeslání na SD a hlášení.`
    : (forced ? "Než budeš pokračovat, řekni ostatním, kdo jsi. " : "")
      + "Nejde o přihlášení – jméno jen ukáže ostatním, kdo nahlásil chybu, vytvořil job nebo právě pracuje na Carveře. Uloží se jen v tomto prohlížeči.";
  $("user-save").classList.toggle("hidden", ro);
  $("user-cancel").textContent = ro ? "Zavřít" : "Později";
  if ($("user-dialog").open) return;
  $("user-name").readOnly = ro;
  $("user-name").value = currentUser ? currentUser.name : "";
  setMsg("user-msg", ""); fieldError($("user-name"), null);
  $("user-dialog").showModal();
  if (ro) $("user-cancel").focus(); else $("user-name").focus();
}
function closeUserDialog(saved) {
  if (!saved && !currentUser) rememberUserPostponed();
  $("user-dialog").close();
  userDlgForced = false;
  const w = userWaiters; userWaiters = [];
  for (const r of w) r(!!saved && !!currentUser);
}
$("user-form").onsubmit = (e) => {
  e.preventDefault();
  if (relayUser) { closeUserDialog(false); return; }
  const name = $("user-name").value.trim();
  fieldError($("user-name"), null);
  if (!name) { fieldError($("user-name"), "Vyplň jméno – stačí křestní."); $("user-name").focus(); return; }
  if (name.length > USER_MAX) { fieldError($("user-name"), `Jméno může mít nejvýš ${USER_MAX} znaků.`); $("user-name").focus(); return; }
  const changed = !currentUser || currentUser.name !== name;
  localUser = currentUser = { name };
  try { localStorage.setItem(USER_KEY, JSON.stringify(localUser)); } catch (err) { /* kept for this page only */ }
  updateUserChip();
  closeUserDialog(true);
  if (changed) onUserChanged();
};
$("user-cancel").onclick = () => closeUserDialog(false);
$("user-close").onclick = () => closeUserDialog(false);
$("user-dialog").addEventListener("cancel", (e) => { e.preventDefault(); closeUserDialog(false); }); // Esc
$("user-name").addEventListener("input", () => setMsg("user-msg", ""));
$("btn-user").onclick = () => openUserDialog(false);
// "voted" flags depend on who asks
function onUserChanged() {
  if (!$("view-chyby").classList.contains("hidden")) { refreshFeedback(); if (fbSelectedId) loadFeedback(fbSelectedId); }
  renderJobList(); // "Moje" in the job filter follows the name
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
  $("sound-chip").textContent = on ? "zapnutý" : "vypnutý";
  $("sound-chip").className = "chip " + (on ? "idle" : "off");
  $("sound-chip").title = on ? "Stránka smí pípat" : "Prohlížeč pustí zvuk až po klepnutí – klikni na Zapnout upozornění";
  updateToolCardBeep();
  if (typeof updateNotifyButton === "function") updateNotifyButton();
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
// opts.bannerText: other text for the banner than "title: body" (the notification keeps title + body)
function notify(title, body, kind, opts = {}) {
  showBanner(opts.bannerText || (body ? `${title}: ${body}` : title), kind, opts.tag || kind);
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
let bannerState = null; // {tag, ts, sawState, critical, transient}: what the banner shows, so state changes can clear it
const MACHINE_BANNER_TAGS = ["alarm", "aborted", "tool", "conn-lost", "conn", "upload"];
// V6-02: notices that stay until closed with × or until the user acts on them (gen-done: G-code of a job
// is ready – jobs-board.js hides it when that job is opened); no auto-hide, they follow the user to other tabs
const STICKY_BANNER_TAGS = ["gen-done"];
const BANNER_AUTOHIDE_MS = 10000;
let bannerTimer = null;
function showBanner(text, kind, tag = "") {
  const b = $("banner");
  // size audit C3.7: the tool-change / alarm card on Stav already says it – no second box
  if ((tag === "tool" && !$("tool-card").classList.contains("hidden")) || (tag === "alarm" && !$("alarm-card").classList.contains("hidden"))) {
    if (bannerState && bannerState.tag === tag) hideBanner(tag);
    return;
  }
  const [cls, ic] = BANNER_KIND[kind] || ["", "info"];
  b.className = "banner" + (cls ? " " + cls : "");
  $("banner-ic").setAttribute("href", "#i-" + ic);
  $("banner-text").textContent = text;
  clearTimeout(bannerTimer); bannerTimer = null;
  // VAL-10 (R7): a machine alarm / tool change / lost connection stays until resolved (or closed with ×);
  // everything else goes away on another tab, ok/info messages also after BANNER_AUTOHIDE_MS
  const critical = MACHINE_BANNER_TAGS.includes(tag) && ["alarm", "warn", "tool"].includes(kind);
  const sticky = STICKY_BANNER_TAGS.includes(tag);
  bannerState = { tag, ts: Date.now(), sawState: false, critical, sticky, transient: !critical && !sticky && (kind === "done" || kind === "info") };
  armBannerTimer();
}
// the countdown runs only while the page is visible – a message that came in a background tab waits for the user
function armBannerTimer() {
  const b = bannerState;
  if (!b || !b.transient || bannerTimer || document.hidden) return;
  bannerTimer = setTimeout(() => { bannerTimer = null; if (bannerState === b) hideBanner(); }, BANNER_AUTOHIDE_MS);
}
document.addEventListener("visibilitychange", armBannerTimer);
// Hide the banner; with tags only if it currently shows one of them.
function hideBanner(...tags) {
  if (tags.length && !(bannerState && tags.includes(bannerState.tag))) return;
  $("banner").classList.add("hidden");
  bannerState = null;
  clearTimeout(bannerTimer); bannerTimer = null;
}
$("banner-close").onclick = () => hideBanner();

// ST-10: one action "Zapnout upozornění" = unlock the sound + ask for browser notifications (if possible here)
function updateNotifyButton() {
  let chip, chipCls, notifPossible = false, granted = false;
  if (!("Notification" in window)) { chip = "tady nejdou"; chipCls = "off"; }
  else if (!window.isSecureContext) { chip = "tady nejdou (prohlížeč je povolí jen na zabezpečené adrese – HTTPS)"; chipCls = "off"; }
  else {
    const p = Notification.permission;
    notifPossible = true; granted = p === "granted";
    chip = granted ? "povolené" : p === "denied" ? "zablokované v prohlížeči" : "nepovolené";
    chipCls = granted ? "idle" : p === "denied" ? "alarm" : "off";
  }
  const soundOn = !!(audioCtx && audioCtx.state === "running");
  const allOn = soundOn && (granted || !notifPossible || Notification.permission === "denied");
  // ST-10: the notification prompt was dismissed (permission still "default") but the sound works
  const soundOnly = !allOn && soundOn && notifPossible && Notification.permission === "default";
  const text = allOn ? "Upozornění zapnutá ✓" : soundOnly ? "Zvuk zapnutý · povolit i notifikace" : "Zapnout upozornění";
  const title = allOn
    ? (granted ? "Zapnuto: zvuk + notifikace prohlížeče" : "Zapnuto: zvuk a banner (notifikace prohlížeče tady nejdou)")
    : soundOnly ? "Pípnutí už funguje. Klikni znovu a v prohlížeči povol i notifikace (uvidíš je i v jiné záložce)."
    : "Pípnutí a notifikace při výměně nástroje, alarmu a konci úlohy";
  document.querySelectorAll(".js-notify").forEach((btn) => {
    btn.querySelector(".lbl").textContent = text;
    btn.setAttribute("aria-label", text);
    btn.title = title;
    btn.disabled = false;
    btn.classList.toggle("primary", !allOn && btn.id === "btn-notify");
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
  logLine("Upozornění: zvuk zapnutý" + (("Notification" in window && window.isSecureContext) ? `, notifikace: ${({ granted: "povolené", denied: "zablokované", default: "nepovolené" })[Notification.permission] || Notification.permission}` : ""), false, "info");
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
  const file = baseName(ev.file || (merged ? prev.file : "") || ""); // like the tile: no /sd/gcodes/ path
  const message = (type === "alarm" ? alarmCz(ev.message).text : (merged ? prev.message : "")) || "";
  lastAlarmNote = { ts: now, type, file, message };
  if (merged) {
    notify("ALARM – úloha přerušena", [file, message].filter(Boolean).join(" – ") || "zkontroluj stroj", "alarm", { tag: "alarm", silent: true });
  } else if (type === "alarm") {
    notify("ALARM", message || "Stroj je v alarmu", "alarm", { tag: "alarm" });
  } else {
    notify("Úloha přerušena", `${file}${ev.line ? " (" + fwLineCz(ev.line) + ")" : ""}`, "alarm", { tag: "aborted" });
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
      if (!q) notify("Výměna nástroje", `Je potřeba vyměnit nástroj ${toolLabel(ev.tool, ev.name)} (proveď v Controlleru)`, "tool", { tag: "tool" });
      break;
    case "tool_change_done":
      hideBanner("tool");
      log(`Výměna nástroje hotová${ev.tool >= 0 ? ` (T${ev.tool})` : ""}`, false, "run"); break;
    case "tool_change_cancelled":
      hideBanner("tool");
      log(`Výměna nástroje zrušena${ev.tool >= 0 ? ` (T${ev.tool})` : ""}`, true, "tool"); break;
    case "job_started":
      titleNote = "";
      hideBanner("aborted", "stopped", "conn", "conn-lost", "alarm-cleared", "done", "upload");
      log(`Úloha spuštěna${fc}`, false, "run"); break;
    case "job_finished":
      log(`Úloha dokončena${fc}`, false, "idle");
      if (!q) notify("Úloha dokončena", file || "Úloha doběhla do konce", "done", { tag: "done" });
      if (!q && document.hidden) titleNote = "✓ Hotovo";
      break;
    case "job_aborted":
      if (isUserStop(ev)) {
        log(`Úloha zastavena${fc}`, false, "off");
        if (!q) showBanner(`Úloha zastavena${fc}`, "info", "stopped");
        if (!q && document.hidden) titleNote = "■ Zastaveno";
      } else {
        log(`Úloha přerušena${fc}${ev.line ? " (" + fwLineCz(ev.line) + ")" : ""}`, true);
        if (!q) alarmNotify("job_aborted", ev);
      }
      break;
    case "alarm":
      log(`ALARM: ${alarmCz(ev.message).text || "stroj je v alarmu"}`, true);
      if (!q) alarmNotify("alarm", ev);
      break;
    case "alarm_cleared":
      log("Alarm zrušen", false, "idle");
      hideBanner("alarm", "aborted");
      if (!q) showBanner("Alarm zrušen – stroj už není v alarmu.", "info", "alarm-cleared");
      break;
    case "job_connection_lost":
      log(`Spojení s Carverou přerušeno během úlohy${fs}`, true, "tool");
      // page loaded during the outage: the tile still shows the job as "možná dál běží" (ST-05)
      if (snap.connected === false && !usbOut) {
        const pr = snap.progress || {};
        usbOut = { since: at || Date.now(), tool: snap.tool, outcome: "", backAt: 0,
          job: lastLive || { pct: Math.round(pr.percent || 0), remaining: pr.remaining || null, lines: pr.lines, at: at || Date.now(), file: file || snap.file || "", tool: snap.tool } };
      } else if (usbOut && !usbOut.job) usbOut.job = lastLive || { pct: 0, remaining: null, at: at || Date.now(), file, tool: snap.tool };
      if (!q) notify("Spojení s Carverou přerušeno", `úloha${fs} možná dál běží ze SD karty – zkontroluj stroj a USB kabel`, "warn", { tag: "conn-lost" });
      if (!q || usbOut) render(snap);
      break;
    case "job_resumed":
      log(`Spojení obnoveno, úloha${fs} pořád běží`, false, "run");
      if (usbOut && q) usbOut = null; // an old outage (replayed log)
      if (usbOut) { usbOut.outcome = "resumed"; if (snap.connected) finishUsbOut(snap); break; } // ST-05: one summary banner
      hideBanner("conn-lost");
      if (!q) showBanner(`Spojení s Carverou obnoveno – úloha${fs} pořád běží.`, "info", "conn");
      break;
    case "job_ended_unknown":
      log(`Úloha${fs} během výpadku skončila – výsledek neznámý`, true, "tool");
      if (usbOut && q) usbOut = null;
      if (usbOut) { usbOut.outcome = "ended"; if (snap.connected) { finishUsbOut(snap); render(snap); } break; }
      if (!q) notify("Úloha během výpadku skončila", `${file ? file + " – " : ""}výsledek neznámý, zkontroluj obrobek`, "warn", { tag: "conn" });
      break;
    case "connected":
      hideBanner("aborted");
      log("Carvera připojena", false, "idle"); break;
    case "disconnected": log("Carvera odpojena", true, "off"); break;
    case "upload_started": log(`Odesílám do Carvery: ${ev.remote || file}`, false, "info"); break;
    case "upload_done":
      log(`Nahráno a vybráno v Controlleru: ${ev.remote || file}`, false, "info");
      if (!q) showBanner(sdDoneText(ev.remote || file), "done", "upload");
      if (sendPending) { sendPending = false; setMsg("send-msg", "✓ " + sdDoneText(ev.remote || file), "ok"); }
      if (selectedJobId) loadJob(selectedJobId);
      refreshJobList(); // V4-02: the "na SD HH:MM" chip in the job list
      break;
    case "upload_unknown":
      log(`Přenos ${file}: nepotvrzeno – ${ev.message || "zkontroluj Controller"}`, true, "tool");
      if (!q && ev.reason === "watchdog") showBanner(`Přenos ${file}: ${ev.message || "nepotvrzeno – zkontroluj Controller"}`, "alarm", "upload");
      if (sendPending) { sendPending = false; setMsg("send-msg", `⚠ Přenos ${file} nepotvrzen – ${ev.message || "zkontroluj v Controlleru, jestli soubor dorazil"}.`, "err"); }
      if (selectedJobId) loadJob(selectedJobId);
      break;
    case "job_generated":
      if (typeof jbOnJobGenerated === "function") jbOnJobGenerated(ev); // instant end-of-generation notice
      log(`Job „${ev.name}“: ${ev.status === "ready" ? "G-code vygenerován" : "chyba generování"}`, ev.status !== "ready", ev.status === "ready" ? "idle" : "alarm");
      if (selectedJobId && selectedJobId === ev.job_id) loadJob(ev.job_id);
      refreshJobList();
      break;
    case "history_run_ended": {
      refreshLastRun();
      refreshJobList();
      if (typeof jbRunsChanged === "function") jbRunsChanged();
      // a run record was closed (or its result changed): the Historie page refreshes itself if it is shown
      const hp = window.CW_PAGES && window.CW_PAGES.historie;
      if (hp && typeof hp.onEvent === "function") hp.onEvent(ev);
      break;
    }
    default:
      if (typeof ev.type === "string" && ev.type.startsWith("feedback")) { onFeedbackEvent(ev); break; }
      log(`${ev.type}`);
  }
}

// Events emitted while the SSE stream was down. The first load only fills the log.
const CATCHUP_NOTIFY_S = 300;
async function catchUpEvents(initial, out = null) {
  let list;
  try { list = await api("GET", "/api/events/recent"); } catch (e) { return; }
  if (!Array.isArray(list)) return;
  const nowSrv = Date.now() / 1000 - clockSkew;
  for (const ev of list) {
    if (!ev || typeof ev !== "object") continue;
    const fresh = typeof ev.ts === "number" && nowSrv - ev.ts <= CATCHUP_NOTIFY_S;
    handleEvent(ev, { quiet: initial || !fresh });
  }
  // ST-05: after a web outage one quiet banner with what happened meanwhile (also events older than 5 min)
  if (!initial && out && out.sinceSrv !== null) {
    const missed = missedSummary(list, out.sinceSrv - 2);
    const text = `Spojení s webem obnoveno po ${fmtAgo(Date.now() - out.since)}${missed.length ? ` · mezitím: ${missed.join(" · ")}` : ""}`;
    logLine(text, false, "info");
    // a machine alarm / tool change banner that is still valid keeps its place
    if (!(bannerState && bannerState.critical) && (missed.length || Date.now() - out.since > 15000)) showBanner(text, "info", "web-back");
  }
}

// ---------------------------------------------------------------- status rendering
const RING_C = 552.92;  // 2 * pi * r (r = 88)
const MODEL_NAMES = { CA1: "Carvera AIR", C1: "Carvera" };

// ---- ST-05: outages. The machine keeps cutting from its SD card when the USB link (Controller ↔ Carvera)
// or the web stream drops; the tile keeps the last known progress greyed out instead of dropping it, and
// a banner after the reconnect says how long it took and what happened meanwhile.
let lastModel = "";      // last known model: the name stays "Carvera AIR" while disconnected
let lastLive = null;     // last connected snapshot of a running job {pct, remaining, lines, at, file, tool}
let prevConnected = false;
let usbOut = null;       // USB link lost {since, job: lastLive | null, tool, outcome: "" | "resumed" | "ended", backAt}
const USB_SETTLE_MS = 8000; // after the reconnect: wait this long for job_resumed / job_ended_unknown
let webOutSince = null;  // client ms: the web stream dropped (offline)
let webOutSinceSrv = null; // the same in server seconds (to pick the events missed meanwhile)
function fmtAgo(ms) { return fmtDur(Math.max(1, Math.round(ms / 1000))); }
function machineName(s) {
  const model = s.model || lastModel;
  return MODEL_NAMES[model] || (model ? `Carvera ${model}` : "Carvera");
}
// the USB link is back and the job outcome is known (or USB_SETTLE_MS passed): one summary banner
function finishUsbOut(s) {
  const o = usbOut;
  if (!o) return;
  usbOut = null;
  const parts = [];
  const file = (o.job && o.job.file) || s.file || "";
  const fs = file ? ` ${baseName(file)}` : "";
  let ended = false;
  if (o.job) {
    if (o.outcome === "resumed" || (o.outcome !== "ended" && s.playing)) {
      const pct = s.progress && typeof s.progress.percent === "number" ? Math.round(s.progress.percent) : null;
      parts.push(`úloha${fs} dál běží${pct !== null ? ` (při návratu ${pct} %)` : ""}`); // V8b-03: the % of that moment
    } else {
      ended = true;
      parts.push(`úloha${fs} skončila – výsledek neznámý, zkontroluj obrobek`);
    }
  }
  if (typeof o.tool === "number" && o.tool >= 0 && typeof s.tool === "number" && s.tool >= 0 && s.tool !== o.tool) {
    parts.push(`výměna nástroje T${o.tool} → T${s.tool}`);
  }
  const text = `Spojení s Carverou obnoveno po ${fmtAgo((o.backAt || Date.now()) - o.since)}${parts.length ? ` · mezitím: ${parts.join(" · ")}` : ""}`;
  logLine(text, ended, ended ? "tool" : "idle");
  hideBanner("conn-lost", "conn-wait");
  if (ended) notify("Úloha během výpadku USB skončila", `${file ? baseName(file) + " – " : ""}výsledek neznámý, zkontroluj obrobek`, "warn", { tag: "conn", bannerText: text });
  else showBanner(text, "info", "conn");
}
// summary of what happened while the web stream was down (events from /api/events/recent)
const MISSED_TEXT = {
  job_started: (e) => `úloha spuštěna ${e.at}`,
  job_finished: (e) => `úloha dokončena ${e.at}`,
  job_aborted: (e) => (e.source === "stopped" ? `úloha zastavena ${e.at}` : `úloha přerušena ${e.at}`),
  job_ended_unknown: (e) => `úloha skončila během výpadku USB ${e.at}`,
  tool_change: (e) => `výměna nástroje T${e.tool}`,
  alarm: (e) => `alarm ${e.at}`,
  job_connection_lost: (e) => `výpadek USB ${e.at}`,
  upload_done: (e) => `soubor ${baseName(e.remote || e.file)} odeslán do Carvery`,
};
function missedSummary(list, sinceSrv) {
  const out = [];
  for (const ev of list) {
    if (!ev || typeof ev.ts !== "number" || ev.ts < sinceSrv || !MISSED_TEXT[ev.type]) continue;
    const at = new Date(serverToClientMs(ev.ts)).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
    const t = MISSED_TEXT[ev.type](Object.assign({}, ev, { at }));
    if (!out.includes(t)) out.push(t);
  }
  return out;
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
    Idle: ["idle", "Připraveno"], Run: ["run", "Běží"], Tool: ["tool", "Čeká na výměnu nástroje"],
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
  return `${TYPE_LABELS[t.type] || t.type}${t.angle_deg ? ` ${cwNum.format(t.angle_deg, { max: 1 })}°` : ""}, Ø ${cwNum.format(t.diameter_mm, { unit: "mm" })}`;
}
// ---------------------------------------------------------------- last run (device tile while idle, ST-01)
// The newest finished run from /api/history stays in the tile after the job ends (and after a reload)
// until another file is selected, a new job starts or LAST_RUN_MAX_AGE_MS passes.
const LAST_RUN_MAX_AGE_MS = 60 * 60 * 1000;
const LAST_RUN_VIEW = {
  completed: { st: "idle", ic: "check", ring: "Hotovo", head: () => "Dokončeno" },
  aborted: { st: "tool", ic: "info", ring: "Zastaveno", head: (pct) => pct !== null ? `Zastaveno ve ${pct} %` : "Zastaveno" },
  alarm: { st: "alarm", ic: "alert", ring: "Přerušeno", head: (pct) => pct !== null ? `Přerušeno alarmem ve ${pct} %` : "Přerušeno alarmem" },
  disconnected: { st: "tool", ic: "plug", ring: "Neznámý", head: () => "Skončilo během výpadku USB – výsledek neznámý" },
};
let lastRun = null;      // newest finished run (public_run shape) or null
let lastRunSeq = 0;
let machineTitle = "";   // KA-13: tab title from the machine state ("" = show the page title)
let titleNote = "";      // "✓ Hotovo" / "■ Zastaveno" in the tab title until the tab is looked at
document.addEventListener("visibilitychange", () => { if (!document.hidden && titleNote) { titleNote = ""; render(snap); } });
let prevPlaying = false; // playing in the previous render (falling edge -> reload the last run)
async function refreshLastRun() {
  const seq = ++lastRunSeq;
  let r;
  try { r = await api("GET", "/api/history?limit=1"); } catch (e) { return; }
  if (seq !== lastRunSeq) return;
  const it = r && Array.isArray(r.items) ? r.items[0] : null;
  lastRun = it && typeof it === "object" && LAST_RUN_VIEW[it.result] ? it : null;
  render(snap);
}
function baseName(f) { return String(f || "").split("/").pop().trim(); }
// what to show for the last run in this snapshot, or null (running job / other file / too old / unknown)
function lastRunInfo(s, ms) {
  const r = lastRun;
  if (!r || offline || !s.connected || s.playing || ms.key !== "idle") return null;
  const view = LAST_RUN_VIEW[r.result];
  if (!view) return null;
  const endMs = Date.parse(r.ended_at || "");
  if (Number.isFinite(endMs) && Date.now() - endMs > LAST_RUN_MAX_AGE_MS) return null;
  if (s.file && r.file && baseName(s.file) !== baseName(r.file)) return null; // the user picked another file
  let pct = typeof r.progress_pct === "number" && Number.isFinite(r.progress_pct) ? Math.max(0, Math.min(100, Math.round(r.progress_pct))) : null;
  if (r.result === "completed") pct = 100;
  const when = r.ended_at ? fmtWhen(r.ended_at) : "";
  // alarm: its first line, as Historie shows it (HS-02)
  const alarmMsg = r.result === "alarm" ? alarmCz(r.alarm_message).text : "";
  // HS-09: link to the job only if the hub still has it (otherwise its name stays plain text)
  const job = r.job_id && isJobId(r.job_id) ? jobsCache.find((j) => j.id === r.job_id) || null : null;
  const sub = [
    alarmMsg,
    typeof r.duration_s === "number" && r.duration_s > 0 ? `trvalo ${fmtDur(r.duration_s)}` : "",
    personLabel(r.operator),
    job ? "" : r.job_name || "",
  ].filter(Boolean).join(" · ");
  return { view, pct, head: view.head(pct) + (when ? ` ${when}` : ""), sub, run: r, job };
}
function renderRingCenter(s, ms, pct) {
  const c = $("ring-center");
  let kids, aria;
  if (offline && s.playing && webOutSince !== null) {
    // ST-05: web outage during a job – the last % stays, greyed, with the time it was last seen
    const at = new Date(webOutSince).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
    kids = [el("div", { class: "pct" }, String(pct), el("small", { text: "%" })), el("div", { class: "lab", text: `naposledy v ${at}` })];
    aria = `Naposledy ${pct} % v ${at} – spojení s webem ztraceno`;
  } else if (offline) {
    kids = [icon("plug", "i"), el("div", { class: "lab", text: "Stav neznámý" })];
    aria = "Stav neznámý – spojení s webem ztraceno";
  } else if (s.usbView) {
    const j = s.usbView.job;
    const lab = s.connected ? "ověřuji…" : "naposledy";
    kids = [el("div", { class: "pct" }, String(j.pct), el("small", { text: "%" })), el("div", { class: "lab", text: lab })];
    aria = `Naposledy ${j.pct} % – spojení se strojem ${s.connected ? "obnoveno, ověřuji stav úlohy" : "ztraceno, úloha možná dál běží"}`;
  } else if (s.alarmPct !== null && s.alarmPct !== undefined) {
    kids = [el("div", { class: "pct" }, String(s.alarmPct), el("small", { text: "%" })), el("div", { class: "lab", text: "přerušeno" })];
    aria = `Úloha přerušena alarmem ve ${s.alarmPct} %`;
  } else if (s.lastRunInfo) {
    const lr = s.lastRunInfo;
    kids = [icon(lr.view.ic, "i"), el("div", { class: "lab", text: lr.view.ring })];
    aria = `Poslední běh: ${lr.head}`;
  } else if (s.playing) {
    const lab = ms.key === "alarm" ? "přerušeno" : (ms.key === "tool" || ms.raw === "Hold" || ms.raw === "Pause") ? "pozastaveno" : "dokončeno";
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
// ---------------------------------------------------------------- tool change card (ST-04: information only)
const TYPE_CZ = { vbit: "V-bit", endmill: "fréza", drill: "vrták" };
// library tool for a machine tool slot: by name (as the G-code header names it), else by T number
function libraryToolFor(n, name) {
  const byName = libraryTool(toolName(n, name));
  if (byName) return byName;
  if (!library || !Array.isArray(library.tools) || !(n >= 0)) return null;
  return library.tools.find((t) => t.number === n) || null;
}
function toolCzDesc(t) {
  if (!t) return "";
  const type = TYPE_CZ[t.type] || t.type || "";
  const cap = type ? type[0].toUpperCase() + type.slice(1) : "";
  return [cap + (t.angle_deg ? ` ${cwNum.format(t.angle_deg, { max: 1 })}°` : ""), typeof t.diameter_mm === "number" ? `Ø ${cwNum.format(t.diameter_mm, { unit: "mm" })}` : ""]
    .filter(Boolean).join(", ");
}
let toolCardKey = "";
function toolCardParts() {
  const card = $("tool-card");
  if (!card.dataset.init) {
    card.dataset.init = "1";
    const h3 = card.querySelector("h3");
    if (h3 && h3.firstChild && h3.firstChild.nodeType === Node.TEXT_NODE) h3.firstChild.textContent = "Vyměň nástroj ";
    if (h3) h3.append(el("span", { class: "tc-desc hidden", id: "tool-card-desc" }));
    const meta = card.querySelector(".meta");
    const spans = meta ? meta.querySelectorAll(":scope > span") : [];
    if (spans.length) spans[spans.length - 1].id = "tool-card-beep";
  }
  return { steps: card.querySelector(".attn-body > p"), desc: $("tool-card-desc"), beep: $("tool-card-beep") };
}
function updateToolCardBeep() {
  const b = $("tool-card-beep");
  if (!b) return;
  const on = !!(audioCtx && audioCtx.state === "running");
  if (on) b.replaceChildren("Pípnutí každých 30 s");
  else b.replaceChildren(el("button", { type: "button", class: "btn sm ghost tc-beep-btn", onclick: () => { ensureAudio(); beep(SOUNDS.tool); } },
    icon("sound"), "Zapnout pípání"));
}
function renderToolCard(s) {
  const parts = toolCardParts();
  const tgt = libraryToolFor(s.target_tool, s.target_tool_name);
  const cur = typeof s.tool === "number" && s.tool >= 0 ? `T${s.tool}` : "";
  const key = JSON.stringify([s.target_tool, s.target_tool_name, s.tool, !!s.has_atc, tgt ? [tgt.type, tgt.diameter_mm, tgt.angle_deg] : null]);
  if (key !== toolCardKey) {
    toolCardKey = key;
    const desc = toolCzDesc(tgt);
    parts.desc.textContent = desc ? ` · ${desc}` : "";
    parts.desc.classList.toggle("hidden", !desc);
    const tn = s.target_tool >= 0 ? `T${s.target_tool}` : "nový nástroj";
    const steps = s.has_atc
      ? [`připrav ${tn} podle Controlleru`, "potvrď výměnu v Controlleru", "stroj nástroj změří a pokračuje"]
      : [cur ? `Vyjmi ${cur}` : "", `vlož ${tn}`, "potvrď v Controlleru u stroje", "stroj změří délku a pokračuje"].filter(Boolean);
    steps[0] = steps[0][0].toUpperCase() + steps[0].slice(1);
    parts.steps.replaceChildren(el("ol", { class: "tc-steps" }, ...steps.map((t) => el("li", { text: t }))));
  }
  updateToolCardBeep();
}
// ---- ST-06: alarm card in Czech (the firmware text stays in the title), where the job stopped, what next
const ALARM_CZ = [
  [/not\s+been\s+homed|not\s+homed|home\s+first/i, "Stroj není zhomovaný", "nejdřív udělej Home, pak úlohu spusť znovu."],
  [/soft\s*-?\s*end\s*-?stop|soft\s*limit/i, "Pohyb by vyjel mimo pracovní rozsah (Soft Endstop)", "Unlock, pak nastav work origin a zkontroluj, že program leží v pracovní ploše."],
  [/limit\s*switch|hard\s*limit|limit\s+triggered/i, "Sepnul koncový spínač", "odjeď od spínače, pak Unlock a Home."],
  [/abort(ed)?\s+during\s+cycle/i, "Úloha přerušena uprostřed pohybu (Abort / E-stop)", ""],
  [/e-?stop|emergency/i, "Nouzové zastavení (E-stop)", ""],
  [/probe/i, "Chyba sondy (probe)", "zkontroluj sondu a kabel, pak Unlock."],
  [/halt/i, "Stroj zastaven (halt)", ""],
];
// firmware lines quoted in the event log ("Aborted by halt" …)
function fwLineCz(line) {
  const l = String(line || "").trim();
  if (/^Aborted by halt/i.test(l)) return "zastaveno alarmem";
  if (/^Aborted playing or paused file/i.test(l)) return "zastaveno v Controlleru";
  return l ? alarmCz(l).text : "";
}
function alarmCz(msg) {
  const raw = String(msg || "").split("\n")[0].replace(/^\s*alarm\s*[:\-–]\s*/i, "").trim();
  for (const [re, text, tip] of ALARM_CZ) if (re.test(raw)) return { text, tip, raw };
  return { text: raw, tip: "", raw };
}
let alarmCtx = null; // {pct, lines, at} of the job the alarm interrupted, {} = no running job seen
function alarmContext(s) {
  if (alarmCtx && alarmCtx.pct !== null && alarmCtx.pct !== undefined) return alarmCtx;
  // page loaded during the alarm: the run record Historie closed for it (result alarm, a moment ago)
  const r = lastRun;
  if (r && r.result === "alarm" && typeof r.progress_pct === "number") {
    const end = Date.parse(r.ended_at || "");
    if (Number.isFinite(end) && alarmSince !== null && Math.abs(end - alarmSince) < 120000) {
      return { pct: Math.max(0, Math.min(100, Math.round(r.progress_pct))), lines: null, at: end };
    }
  }
  return alarmCtx;
}
function renderAlarmCard(s) {
  const card = $("alarm-card");
  const body = card.querySelector(".attn-body");
  const p = body.querySelector(":scope > p");
  let where = $("alarm-where");
  if (!where) { where = el("p", { id: "alarm-where", class: "alarm-where hidden" }); (p || body.firstChild).after(where); }
  const a = alarmCz(s.alarm_message);
  $("alarm-text").textContent = a.text;
  $("alarm-text").title = a.raw && a.raw !== a.text ? `Firmware: ${a.raw}` : "";
  $("alarm-sep").classList.toggle("hidden", !a.text);
  // the web never unlocks / homes – only says where to do it
  if (p) p.textContent = `Řeš v Controlleru u stroje: ${a.tip || "Unlock, pak Home / work origin nastav v Controlleru."} Web stroj neovládá.`;
  const c = alarmContext(s);
  if (c && c.pct !== null && c.pct !== undefined) {
    const line = typeof c.lines === "number" && c.lines > 0 ? ` (řádek ${cwNum.format(c.lines, { group: false })})` : "";
    where.textContent = `Přerušeno ve ${c.pct} %${line} v ${new Date(c.at).toLocaleTimeString(LOCALE)} · obrobek je nedokončený – úlohu nejde navázat, nové spuštění pojede od začátku.`;
    where.classList.remove("hidden");
  } else where.classList.add("hidden");
}
// ST-08: outside Stav the header chip carries the progress of a running job ("Běží 42 % · ≈ 18:31",
// on a phone "42 %"); a click (Enter) opens Stav. Information only.
// Variant A pictogram (status-icons.js): on Stav "Běží 42 %", elsewhere with the end time too.
function updateStateChip() {
  const c = $("state");
  if (!c) return;
  if (!c.dataset.init) {
    c.dataset.init = "1";
    c.setAttribute("role", "link");
    c.tabIndex = 0;
    const go = () => { if (location.hash !== "#status") showView("status", { push: true }); };
    c.addEventListener("click", go);
    c.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
  }
  const s = snap || {};
  const onStatus = !$("view-status").classList.contains("hidden");
  const ms = machineState(s);
  const p = s.progress || {};
  const pct = Math.round(Math.max(0, Math.min(100, p.percent || 0)));
  const eta = !offline && s.connected && s.playing && ms.key === "run" && !onStatus && p.remaining ? fmtEta(p.remaining) : "";
  if (window.cwStatusIcons) cwStatusIcons.apply(c, "car", cwStatusIcons.carView(ms, s, { offline, eta }), " – otevřít Stav");
  else c.textContent = pct ? `${ms.label} ${pct} %` : ms.label;
}
// web link indicator: connected / reconnecting (EventSource retrying) / offline (longer, or the token is gone)
const WEB_LOST_AFTER_MS = 30000;
function webLinkState() {
  if (!offline) return "ok";
  const rb = $("reload-banner");
  if (rb && !rb.classList.contains("hidden")) return "lost";
  return webOutSince !== null && Date.now() - webOutSince > WEB_LOST_AFTER_MS ? "lost" : "retry";
}
// ---- ST-11: the tile names the running job (SD file smaller, without /sd/gcodes/) and its tool order
// "Nástroje: T1 ✓ → T2 → T3" from the job's outputs[].tool_order (when the hub knows the run's job)
const runJobCache = new Map(); // job id -> {at, job | null, pending}
function runJob(id) {
  if (!isJobId(id)) return null;
  if (currentJob && currentJob.id === id) return currentJob;
  const c = runJobCache.get(id);
  if (c && (c.pending || Date.now() - c.at < 60000)) return c.job;
  runJobCache.set(id, { at: Date.now(), job: c ? c.job : null, pending: true });
  api("GET", jobUrl(id)).then((j) => { runJobCache.set(id, { at: Date.now(), job: j, pending: false }); render(snap); },
    () => runJobCache.set(id, { at: Date.now(), job: null, pending: false }));
  return c ? c.job : null;
}
function runOutput(job, file) {
  const outs = (job && Array.isArray(job.outputs)) ? job.outputs : [];
  if (!outs.length) return null;
  const b = baseName(file);
  // V8b-06: only an SD file of the CURRENT program revision (its last send, or any send the API marks
  // `current`); an older revision on the SD (regenerated since) gets no tool sequence – it may differ
  const hit = outs.find((o) => o.sd_name && baseName(o.sd_name) === b);
  if (hit) return hit;
  const up = (Array.isArray(job.uploads) ? job.uploads : []).find((u) => u && u.current === true && baseName(u.remote || u.file) === b);
  return up ? (outs[Number(up.output) || 0] || null) : null;
}
function renderTileFile(s, file, running) {
  const box = $("file");
  const op = pickField(s, "operator");
  const sameFile = op && (!op.file || !file || baseName(op.file) === baseName(file));
  const jobName = running && op && sameFile ? String(op.job_name || "").trim() : "";
  const sd = String(file || "").replace(/^\/sd\/gcodes\//, "");
  let seq = null;
  if (running && op && sameFile && op.job_id) {
    const out = runOutput(runJob(op.job_id), file);
    const order = out && Array.isArray(out.tool_order) ? out.tool_order.filter((t) => t && Number.isInteger(t.number)) : [];
    if (order.length > 1) {
      const now = s.state === "Tool" && s.target_tool >= 0 ? s.target_tool : s.tool;
      const ci = order.findIndex((t) => t.number === now);
      seq = el("div", { class: "tool-seq", title: order.map((t) => `T${t.number} ${t.name || ""}`.trim()).join(" → ") }, "Nástroje: ",
        ...order.flatMap((t, i) => [i ? " → " : "", i === ci ? el("b", { text: `T${t.number}` }) : `T${t.number}${ci > i ? " ✓" : ""}`]));
    }
  }
  const key = JSON.stringify([jobName, sd, seq ? seq.textContent : ""]);
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.title = file || "";
  if (jobName) box.replaceChildren(el("span", { class: "file-job", text: jobName }), el("span", { class: "file-sd", text: sd || "–" }));
  else box.replaceChildren(sd || "–");
  let ts = $("tool-seq");
  if (seq) { seq.id = "tool-seq"; if (ts) ts.replaceWith(seq); else box.closest(".file").after(seq); }
  else if (ts) ts.remove();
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

  // ST-05: remember the last live job state; detect the USB link dropping / coming back
  if (!offline && s.ready !== false && typeof s.connected === "boolean") {
    if (connected) {
      if (s.model) lastModel = s.model;
      if (s.playing) lastLive = { pct: Math.round(pct), remaining: p.remaining || null, lines: p.lines, at: Date.now(), file: s.file || "", tool: s.tool };
    }
    // V8b-02: a new outage – the "Spojení s Carverou obnoveno …" summary of the previous one is not true any more
    if (!connected && prevConnected) hideBanner("conn", "conn-wait");
    if (!connected && prevConnected && !usbOut) {
      usbOut = { since: Date.now(), job: prevPlaying ? lastLive : null, tool: prevPlaying && lastLive ? lastLive.tool : null, outcome: "", backAt: 0 };
    }
    if (connected && usbOut) {
      if (!usbOut.backAt) {
        usbOut.backAt = Date.now();
        // V8b-03: the link is back – the "přerušeno … možná dál běží" banner must not stay until the summary
        if (usbOut.job && !usbOut.outcome && bannerState && bannerState.tag === "conn-lost") showBanner("Spojení s Carverou obnoveno – ověřuji stav úlohy…", "info", "conn-wait");
      }
      if (!usbOut.job || usbOut.outcome || Date.now() - usbOut.backAt > USB_SETTLE_MS) finishUsbOut(s);
    }
    prevConnected = connected;
  }
  // the job the USB outage interrupted: shown greyed (last %, remaining time) until its outcome is known
  const usbView = usbOut && usbOut.job && !offline && (!connected || !s.playing) ? usbOut : null;
  $("device").classList.toggle("usb-lost", !!usbView);
  document.body.classList.toggle("usb-lost", !!usbView && !connected);
  // ST-06: the job an alarm interrupted (last live % / line just before the Alarm state)
  if (!offline && connected && s.state === "Alarm") {
    if (!alarmCtx) {
      const recent = lastLive && (prevPlaying || Date.now() - lastLive.at < 5000);
      alarmCtx = recent ? { pct: s.playing ? Math.round(pct) : lastLive.pct, lines: s.playing ? p.lines : lastLive.lines, at: Date.now() } : { pct: null };
    }
  } else if (!offline && connected) alarmCtx = null;

  // header + sidebar + tile: one state model everywhere (variant A pictograms, status-icons.js)
  if (window.cwStatusIcons) {
    cwStatusIcons.apply($("conn"), "web", cwStatusIcons.webView(webLinkState()));
    const tv = cwStatusIcons.carView(ms, s, { offline });
    if (!offline && connected) tv.aria += ` (firmware: ${ms.raw})`;
    cwStatusIcons.apply($("dev-pill"), "car", tv);
  }
  updateStateChip();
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
  $("dev-sub").textContent = offline ? "Spojení s web serverem ztraceno – hodnoty níže jsou poslední známé"
    : usbView && !connected ? "Controller ztratil spojení se strojem (USB) – hodnoty níže jsou poslední známé" : [
    connected && s.model ? s.model : null,
    connected && s.firmware_version ? `firmware ${s.firmware_version}` : null,
    ctl ? `Controller ${ctl}` : null,
    connected ? `stav ${ms.raw}` : (s.ready === false ? "Controller startuje" : "Carvera není připojená v Controlleru"),
  ].filter(Boolean).join(" · ");

  renderOperator(s);

  // progress ring + remaining time (while idle: the last finished run, ST-01)
  const lr = usbView ? null : lastRunInfo(s, ms);
  if (prevPlaying && !s.playing && !offline) setTimeout(refreshLastRun, 1500); // job just ended
  if (s.playing) lastRun = null; // a new job: the old result is history
  prevPlaying = !!s.playing && !offline;
  const offPlaying = offline && !!s.playing; // web outage during a job: the last % stays (greyed)
  const alarmC = !offline && connected && s.state === "Alarm" ? alarmContext(s) : null;
  const alarmPct = alarmC && typeof alarmC.pct === "number" ? alarmC.pct : null;
  const ringPct = usbView ? usbView.job.pct : s.playing ? pct : alarmPct !== null ? alarmPct : (lr && lr.pct !== null ? lr.pct : 0);
  $("ring").setAttribute("stroke-dashoffset", String(RING_C * (1 - ringPct / 100)));
  const ringbox = $("ring").closest(".ringbox");
  if (ringbox) {
    ringbox.classList.remove(...ST_KEYS);
    if (lr) ringbox.classList.add("st-" + lr.view.st);
    else if (usbView || offPlaying) ringbox.classList.add("st-off");
  }
  $("device").classList.toggle("lastrun", !!lr);
  renderRingCenter(Object.assign({}, s, { lastRunInfo: lr, usbView, alarmPct: s.playing ? null : alarmPct }), ms, pct);
  const rem = $("remaining"), lab = $("remain-lab");
  rem.classList.remove("text");
  if (!lr) delete rem.dataset.lr;
  if (offline) {
    lab.textContent = "Spojení s webem ztraceno";
    rem.textContent = "Stav neznámý"; rem.classList.add("text");
  } else if (usbView) {
    const j = usbView.job;
    const at = new Date(j.at).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
    lab.textContent = connected ? "Spojení obnoveno" : `Naposledy ${j.pct} % v ${at}`;
    const left = j.remaining ? j.remaining - (Date.now() - j.at) / 1000 : null;
    rem.replaceChildren(
      ...(j.remaining ? [el("span", { class: "usb-last", text: fmtTime(j.remaining) }), el("span", { class: "eta", text: `konec ≈ ${fmtEta(Math.max(0, left))}` })] : []),
      el("span", { class: "lr-sub", text: connected ? "Ověřuji, jestli úloha během výpadku doběhla…"
        : "Úloha možná dál běží – Controller ztratil spojení se strojem. Zkontroluj stroj a USB kabel." }));
    if (!j.remaining) rem.classList.add("text");
  } else if (!connected) {
    lab.textContent = s.ready === false ? "Controller" : "Carvera není připojená";
    rem.textContent = s.ready === false ? "Startuje…" : "Čekám na připojení…"; rem.classList.add("text");
  } else if (ms.key === "alarm") {
    const ap = s.playing ? pct : alarmPct;
    lab.textContent = ap !== null ? `Alarm ve ${ap} %` : "Alarm";
    rem.textContent = ap !== null ? "Úloha přerušena" : "Stroj je v alarmu"; rem.classList.add("text");
  } else if (s.playing) {
    lab.textContent = "Zbývá (odhad)";
    if (p.remaining) {
      const eta = ms.key === "tool" ? "pozastaveno" : `konec ≈ ${fmtEta(p.remaining)}`;
      rem.replaceChildren(fmtTime(p.remaining), el("span", { class: "eta", text: eta }));
    } else rem.textContent = "–";
  } else if (lr) {
    lab.textContent = "Poslední běh";
    const jobName = lr.job ? (lr.job.name || lr.run.job_name || lr.job.id) : "";
    // rebuilt only when the content changes – keeps keyboard focus on the links between snapshots
    const key = JSON.stringify([lr.head, lr.view.st, lr.sub, lr.job ? lr.job.id : "", jobName]);
    if (rem.dataset.lr !== key) {
      rem.replaceChildren(el("span", { class: "lr-head lr-" + lr.view.st, text: lr.head }),
        ...(lr.sub ? [el("span", { class: "lr-sub", text: lr.sub })] : []),
        el("span", { class: "lr-links" },
          el("a", { href: "#historie", text: "Historie běhů ›", onclick: () => {
            // V4-04: Historie opens with a period that contains this run
            const hp = window.CW_PAGES && window.CW_PAGES.historie;
            if (hp && typeof hp.revealRun === "function") hp.revealRun(lr.run.started_at || lr.run.ended_at);
          } }),
          ...(lr.job ? [el("a", { href: "#jobs/" + encodeURIComponent(lr.job.id), text: `Job ${jobName} ›` })] : [])));
      rem.dataset.lr = key;
    }
    rem.classList.add("text");
  } else if (ms.key === "idle") {
    lab.textContent = s.file ? "Vybraný soubor" : "Úloha";
    rem.textContent = s.file ? "Připraveno ke spuštění" : "Žádný soubor nevybrán"; rem.classList.add("text");
  } else {
    lab.textContent = "Stav";
    rem.textContent = ms.label; rem.classList.add("text");
  }
  renderTileFile(s, s.file || (usbView && usbView.job.file) || (lr && lr.run.file) || "", connected && !offline && (s.playing || !!usbView));
  $("elapsed").textContent = fmtTime(p.seconds);
  // V8b-04: in Alarm the tile shows the line of the alarm card (the moment of the alarm), not a later sample
  const actx = connected && !offline && s.state === "Alarm" ? alarmContext(s) : null;
  const lines = actx && typeof actx.lines === "number" && actx.lines > 0 ? actx.lines : p.lines;
  $("lines").textContent = (lines === null || lines === undefined || lines < 0) ? "–" : lines;
  $("rpm").textContent = cwNum.format(Math.round(s.spindle_rpm || 0));
  $("feed").textContent = cwNum.format(Math.round(s.feed || 0));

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
  if (inTool) hideBanner("tool");
  if (inTool) {
    if (typeof s.tool_wait_since === "number") toolSince = serverToClientMs(s.tool_wait_since);
    else if (toolSince === null) toolSince = Date.now();
    $("tool-card-text").textContent = toolLabel(s.target_tool, s.target_tool_name);
    $("tool-card-current").textContent = toolLabel(s.tool, s.tool_name);
    renderToolCard(s);
    if (live && !toolBeepTimer) toolBeepTimer = setInterval(() => beep(SOUNDS.tool), 30000);
  } else toolSince = null;
  if ((!inTool || !live) && toolBeepTimer) { clearInterval(toolBeepTimer); toolBeepTimer = null; }

  const inAlarm = connected && s.state === "Alarm";
  $("alarm-card").classList.toggle("hidden", !inAlarm);
  if (inAlarm) hideBanner("alarm");
  if (inAlarm) {
    if (typeof s.alarm_since === "number") alarmSince = serverToClientMs(s.alarm_since);
    else if (alarmSince === null) alarmSince = Date.now();
    renderAlarmCard(s);
    $("alarm-file").textContent = s.file || "–";
    $("alarm-since").textContent = fmtClock(alarmSince);
    if (live && !alarmBeepTimer) alarmBeepTimer = setInterval(() => beep(SOUNDS.alarm), 30000);
  } else alarmSince = null;
  if ((!inAlarm || !live) && alarmBeepTimer) { clearInterval(alarmBeepTimer); alarmBeepTimer = null; }

  // tab title: the machine state (offline, alarm, tool change, %, done note) wins over the page title (KA-13)
  if (offline) machineTitle = "⚠ Web nedostupný – Carvera";
  else if (usbOut && !connected && s.ready !== false) machineTitle = "⚠ USB odpojeno – Carvera";
  else if (inAlarm) machineTitle = "⚠ ALARM – Carvera";
  else if (inTool) machineTitle = `⚠ Vyměň T${s.target_tool} – Carvera`;
  else machineTitle = s.playing ? `${p.percent || 0} % – Carvera` : (titleNote ? `${titleNote} – Carvera` : "");
  updateTitle();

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
  if (up.state && up.state !== "idle") {
    // line 1: status (bold) + file name; line 2: the Controller's message (muted)
    const file = String(up.file || "").trim(), msg = String(up.message || "").trim();
    $("upload-state").replaceChildren(
      el("div", { class: "up-line" }, el("b", { text: UP[up.state] || up.state }),
        ...(file ? [" ", el("span", { class: "up-file", text: file })] : [])),
      ...(msg ? [el("div", { class: "up-msg", text: msg })] : []));
  } else {
    $("upload-state").textContent = s.controller_loading ? "Controller načítá soubor" : s.busy ? "Controller zaneprázdněn" : "–";
  }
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
    if (up.state === "done") setMsg("send-msg", "✓ " + sdDoneText(up.file), "ok");
    else setMsg("send-msg", `⚠ Přenos ${up.file || ""}: ${UP[up.state] || up.state} ${up.message || ""}`, "err");
  }
  updateSendButton();
  notifyStateSubscribers(snap);
}
// who works on the Carvera (operator) / who uploaded last; fields may be missing on older backends
function fmtWhen(v) {
  if (v === null || v === undefined || v === "") return "";
  let ms;
  if (typeof v === "number") ms = v > 1e12 ? v : v * 1000;
  else ms = Date.parse(String(v));
  if (!Number.isFinite(ms)) return String(v);
  const d = new Date(ms), now = new Date();
  if (sameDay(d, now)) return "dnes " + d.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
  return d.toLocaleString(LOCALE, { day: "numeric", month: "numeric", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric",
    hour: "2-digit", minute: "2-digit" });
}
function pickField(s, key) {
  if (s && s[key] && typeof s[key] === "object") return s[key];
  for (const k of ["hub", "web", "jobs"]) if (s && s[k] && typeof s[k] === "object" && s[k][key] && typeof s[k][key] === "object") return s[k][key];
  return null;
}
function renderOperator(s) {
  const box = $("operator");
  const op = pickField(s, "operator");
  const lu = op ? null : pickField(s, "last_upload");
  box.classList.toggle("hidden", !op && !lu);
  box.classList.toggle("active", !!op);
  if (op) {
    const job = op.job_name || op.file || "";
    box.replaceChildren(icon("user"), el("span", { class: "op-text" }, "Na Carveře pracuje: ", personNode(op),
      ...(job ? [" — job ", el("b", { class: "op-job", text: job })] : [])));
    if (op.job_id && isJobId(op.job_id)) box.append(el("a", { class: "op-link", href: "#jobs/" + encodeURIComponent(op.job_id), text: "Otevřít job" }));
  } else if (lu) {
    const parts = [fmtWhen(lu.at), lu.file || lu.job_name || ""].filter(Boolean);
    box.replaceChildren(icon("upload"), el("span", { class: "op-text" }, "Naposledy nahrál na SD: ", personNode(lu),
      ...(parts.length ? [" · " + parts.join(" · ")] : [])));
  } else box.replaceChildren();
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
  jbUpdateSendButtons();
}

// Through the relay the stream fails also when the notebook at the machine is offline (the relay answers
// 503 uplink_offline) – the offline banner then says so. Probed at most every 10 s while the stream is down.
const OFFLINE_DEFAULT_TEXT = $("offline-text").textContent;
const OFFLINE_TEXT = {
  uplink_offline: "Notebook u stroje je offline – stav stroje není známý, zobrazené hodnoty jsou poslední známé. Zkouším se znovu připojit…",
  relay_busy: "Vzdálený přístup je teď vytížený – stav stroje není známý, zobrazené hodnoty jsou poslední známé. Zkouším se znovu připojit…",
  timeout: "Notebook u stroje neodpovídá – stav stroje není známý, zobrazené hodnoty jsou poslední známé. Zkouším se znovu připojit…",
};
let offlineProbeAt = 0;
async function probeOffline() {
  if (Date.now() - offlineProbeAt < 10000) return;
  offlineProbeAt = Date.now();
  let code = "";
  try {
    const r = await fetch("/api/health", { cache: "no-store", headers: { Accept: "application/json" } });
    if (!r.ok) { const j = await r.json().catch(() => null); code = j && typeof j.error === "string" ? j.error : ""; }
  } catch (e) { /* the web server (or the relay) itself is not reachable */ }
  if (offline) $("offline-text").textContent = OFFLINE_TEXT[code] || OFFLINE_DEFAULT_TEXT;
}
// Local page only (/api/info.relay false): the relay uplink is enabled but not connected -> a quiet note
// under the header (the hub works locally as always). Hidden without an uplink, once it connects and on
// relayed pages. Refreshed from /api/info, on every stream (re)connect and every 30 s (/api/health, cheap).
let uplinkState = null;
function setUplinkNote(st) {
  uplinkState = st && typeof st === "object" ? st : null;
  const show = infoKnown && !relayMode && !!uplinkState && uplinkState.enabled === true && uplinkState.connected === false;
  $("uplink-note").classList.toggle("hidden", !show);
}
async function refreshUplink() {
  if (!infoKnown || relayMode) return;
  try {
    const r = await fetch("/api/health", { cache: "no-store", headers: { Accept: "application/json" } });
    if (r.ok) { const j = await r.json(); setUplinkNote(j && j.uplink); }
  } catch (e) { /* web server away: the offline banner says so */ }
}
function setOffline(on) {
  if (offline === on) return;
  offline = on;
  if (on && webOutSince === null) { webOutSince = Date.now(); webOutSinceSrv = Date.now() / 1000 - clockSkew; }
  $("offline-banner").classList.toggle("hidden", !on);
  if (on) {
    logLine("Spojení s web serverem ztraceno – zkouším znovu…", true, "off"); stopBeeps();
    // "Připojuji…" turns into "Web odpojen" after a while without the server
    setTimeout(() => { if (offline) render(snap); }, WEB_LOST_AFTER_MS + 200);
  }
  else { $("offline-text").textContent = OFFLINE_DEFAULT_TEXT; offlineProbeAt = 0; hideBanner("relay"); }
  // ER-05: a layout save that failed while the server was away is repeated once it is back
  if (!on && typeof JB !== "undefined" && JB.layout && typeof JB.layout.retry === "function") JB.layout.retry();
  render(snap);
}

// ---------------------------------------------------------------- navigation
const TITLES = { status: ["Stav", null], jobs: ["Joby", "PCB a G-code úlohy"], library: ["Nástroje", "knihovna a výchozí role"],
  chyby: ["Chyby a nápady", "hlášení a návrhy od všech uživatelů", "Chyby"],
  kalkulacka: ["Kalkulačka V-bitu", "šířka řezu podle hloubky a úhlu", "V-bit"],
  historie: ["Historie a statistika", "joby, odeslání a čas na stroji", "Historie"],
  napoveda: ["Nápověda", "export z KiCadu, příprava desky, počátek v Controlleru", "Nápověda"] }; // [title, crumb, short title for phones]

// ---------------------------------------------------------------- hosted pages (window.CW_PAGES modules)
// A module registers CW_PAGES[route] = {title, shortTitle, mount(rootEl, ctx), show(), hide()}.
const PAGE_ROUTES = ["kalkulacka", "historie", "napoveda"];
const pageState = {};          // route -> {mounted, visible, failed}
const stateSubscribers = new Set();
function pageCtx() {
  return {
    // api(method, url, body) like app.js, or the short form api(url) = GET / api(url, body) = POST
    api(a, b, c) {
      if (typeof a === "string" && a.startsWith("/")) return b === undefined ? api("GET", a) : api("POST", a, b);
      return api(a, b, c);
    },
    // apiError(error) -> Czech message text; apiError(json, status) -> message of the API error body
    apiError(x, status) {
      if (x instanceof Error) return x.message;
      if (typeof x === "string") return x;
      return apiError(x, status).message;
    },
    fmtWhen, personLabel,
    get currentUser() { return currentUser; },
    onStateChange(fn) {
      if (typeof fn !== "function") return () => {};
      stateSubscribers.add(fn);
      try { fn(snap); } catch (e) { recordJsError({ kind: "page", message: String(e && e.message || e) }); }
      return () => stateSubscribers.delete(fn);
    },
    navigate(hash) { location.hash = String(hash || "").replace(/^#?/, "#"); },
    // open Nástroje with the edit form of tool `id` (or "add" when id is null) pre-filled with `values`
    // ({diameter_mm, depth_mm, angle_deg, type …}); nothing is saved – "Uložit" stays with the user (LH-08)
    editLibraryTool(id, values, source) { return openToolEditor(id, values, source); },
    // LH-04: Nástroje with the edit form of tool `id` and the cursor in `field` (e.g. "wear_limit_m"); not saved
    editToolField(id, field) { return openToolField(id, field); },
  };
}
function notifyStateSubscribers(s) {
  for (const fn of stateSubscribers) {
    try { fn(s); } catch (e) { recordJsError({ kind: "page", message: String(e && e.message || e) }); }
  }
}
function pageModule(route) {
  const m = window.CW_PAGES && window.CW_PAGES[route];
  return m && typeof m.mount === "function" ? m : null;
}
function showPage(route) {
  const root = $("view-" + route);
  const st = pageState[route] || (pageState[route] = {});
  const mod = pageModule(route);
  if (!mod) {
    if (!root.children.length) root.append(el("section", { class: "card empty page-missing" }, icon("info", "i"),
      el("span", { text: "Tahle stránka se nenačetla (chybí modul). Zkus obnovit stránku." })));
    return;
  }
  if (!st.mounted && !st.failed) {
    try { root.replaceChildren(); mod.mount(root, pageCtx()); st.mounted = true; } catch (e) {
      st.failed = true;
      recordJsError({ kind: "page", message: `${route}.mount: ${e && e.message || e}`, stack: e && e.stack ? String(e.stack) : undefined });
      root.replaceChildren(el("section", { class: "card empty page-missing" }, icon("alert", "i"), el("span", { text: "Stránku nejde zobrazit: " + (e && e.message || e) })));
      return;
    }
  }
  if (st.mounted && !st.visible) { st.visible = true; try { if (typeof mod.show === "function") mod.show(); } catch (e) { recordJsError({ kind: "page", message: `${route}.show: ${e && e.message || e}` }); } }
}
function hidePages(except) {
  for (const route of PAGE_ROUTES) {
    const st = pageState[route];
    if (route === except || !st || !st.visible) continue;
    st.visible = false;
    const mod = pageModule(route);
    try { if (mod && typeof mod.hide === "function") mod.hide(); } catch (e) { recordJsError({ kind: "page", message: `${route}.hide: ${e && e.message || e}` }); }
  }
}

// KA-13 / FT-08 (b): page title per view ("Joby – Carvera", "Job blink – Carvera"); the machine
// state in machineTitle (render) takes precedence
function pageTitle() {
  const v = document.querySelector(".view:not(.hidden)");
  const name = v ? v.id.replace(/^view-/, "") : "status";
  if (name === "jobs" && selectedJobId) {
    const j = currentJob && currentJob.id === selectedJobId ? currentJob : jobsCache.find((x) => x.id === selectedJobId);
    return `Job ${(j && j.name) || selectedJobId} – Carvera`;
  }
  // V6-06: open Chyby a nápady item -> "<název> – Chyby a nápady – Carvera"
  if (name === "chyby" && fbSelectedId) {
    const it = fbCurrent && fbCurrent.id === fbSelectedId ? fbCurrent : fbItems.find((x) => x.id === fbSelectedId);
    if (it) return `${String(it.title || "").trim() || "(bez názvu)"} – ${TITLES.chyby[0]} – Carvera`;
  }
  const mod = PAGE_ROUTES.includes(name) ? pageModule(name) : null;
  // a module with sub-pages (Nápověda: #napoveda/kicad …) names the open one: docTitle() -> "Gerbery z KiCadu – Nápověda"
  const t = (mod && typeof mod.docTitle === "function" && mod.docTitle()) || (mod && mod.title) || (TITLES[name] || [])[0];
  return t ? `${t} – Carvera` : "Carvera Hub";
}
function updateTitle() {
  const t = machineTitle || pageTitle();
  if (document.title !== t) document.title = t;
}

// FT-03: user navigation (tab, job, feedback item) adds a history entry so Back stays in the hub;
// replace=true only normalises the address (invalid id, deleted job, unknown hash). pushState /
// replaceState fire no hashchange -> no second render; Back / Forward fire hashchange -> route().
function setHash(hash, replace) {
  if (location.hash === hash) return;
  if (replace) history.replaceState(null, "", hash); else history.pushState(null, "", hash);
}
// opts.push: user navigation (new history entry); default = normalise the address in place
function showView(name, opts = {}) {
  const changed = $("view-" + name).classList.contains("hidden");
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("hidden", v.id !== "view-" + name));
  document.querySelectorAll(".tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.view === name);
    if (t.dataset.view === name) t.setAttribute("aria-current", "page"); else t.removeAttribute("aria-current");
  });
  const mod = PAGE_ROUTES.includes(name) ? pageModule(name) : null;
  const [title, , short] = mod ? [mod.title || TITLES[name][0], , mod.shortTitle || TITLES[name][2]] : TITLES[name];
  $("page-title").replaceChildren(...(short ? [el("span", { class: "t-full", text: title }), el("span", { class: "t-short", text: short })] : [title]));
  $("crumb").textContent = TITLES[name][1] || `${machineName(snap)} · přehled`;
  if (changed) window.scrollTo(0, 0);
  if (name === "jobs") { refreshJobList(); loadLibrary(); if (!selectedJobId && !currentJob && !/^#jobs\//.test(location.hash)) renderJobHowTo(true); }
  if (name === "library") loadLibrary().then(() => loadLibWear()); // LH-04: wear column
  if (name === "chyby") { refreshFeedback(); if (fbSelectedId) loadFeedback(fbSelectedId); }
  if (name === "status") { refreshFbMini(); loadWearSoon(); }
  hidePages(name);
  if (PAGE_ROUTES.includes(name)) showPage(name);
  updateTitle();
  updateStateChip();
  if (name !== "library") hideBanner("library-del"); // LH-02: a delete error belongs to Nástroje only
  // VAL-10: a message of another page / an ok-info notice does not follow the user to other tabs
  if (changed && bannerState && !bannerState.critical && !bannerState.sticky) hideBanner();
  if (location.hash !== "#" + name && !location.hash.startsWith("#" + name + "/")) {
    // returning to Joby / Chyby keeps the open detail in the address (Back / Forward restore it)
    const sub = name === "jobs" && isJobId(selectedJobId) ? "/" + selectedJobId
      : name === "chyby" && isFbId(fbSelectedId) ? "/" + encodeURIComponent(fbSelectedId) : "";
    setHash("#" + name + sub, !opts.push);
  }
}
document.querySelectorAll(".tab").forEach((t) => { t.onclick = () => showView(t.dataset.view, { push: true }); });
// KA-13: "Přeskočit na obsah" focuses the visible page (no hash change: the hash is the router)
$("skip-link").addEventListener("click", (e) => {
  e.preventDefault();
  const v = document.querySelector("main.view:not(.hidden)");
  if (!v) return;
  if (!v.hasAttribute("tabindex")) v.setAttribute("tabindex", "-1");
  v.focus();
});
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
  jobsCache = jobs.slice(); // sorted by renderJobList (JQ-12 / FT-07 sort option)
  $("nav-jobs-count").textContent = String(jobs.length);
  $("nav-jobs-count").classList.toggle("hidden", !jobs.length);
  renderJobList();
  if (lastRun && lastRun.job_id && snap) render(snap); // HS-09: the last-run job link needs the job list
}
// ---- JQ-12 / FT-07: filter by status + author, sort, search in author / files; kept in localStorage
const JOB_LIST_KEY = "cw.jobs.list";
const JOB_SORTS = ["updated", "used", "name"];
const JOB_STATUS_F = {
  wip: (j) => j.status === "draft" || j.status === "generating",
  ready: (j) => j.status === "ready" && !j.sent,
  sent: (j) => !!j.sent,
  error: (j) => j.status === "error" || j.status === "corrupt",
};
const jobView = (() => {
  const v = { type: "all", status: "", author: "", sort: "updated" };
  try {
    const o = JSON.parse(localStorage.getItem(JOB_LIST_KEY) || "null");
    if (o && typeof o === "object") {
      if (["all", "pcb", "gcode"].includes(o.type)) v.type = o.type;
      if (o.status in JOB_STATUS_F) v.status = o.status;
      if (typeof o.author === "string" && o.author.length <= 100) v.author = o.author;
      if (JOB_SORTS.includes(o.sort)) v.sort = o.sort;
    }
  } catch (e) { /* defaults */ }
  return v;
})();
jobFilter = jobView.type;
function saveJobView() {
  jobView.type = jobFilter;
  try { localStorage.setItem(JOB_LIST_KEY, JSON.stringify(jobView)); } catch (e) { /* this page only */ }
}
const sameName = (a, b) => String(a || "").trim().toLocaleLowerCase(LOCALE) === String(b || "").trim().toLocaleLowerCase(LOCALE);
const jobPeople = (j) => [j.created_by, j.uploaded_by].filter((p) => p && typeof p === "object" && p.name);
function jobIsMine(j) { return !!currentUser && jobPeople(j).some((p) => sameName(p.name, currentUser.name)); }
function jobMatchesAuthor(j) {
  if (!jobView.author) return true;
  if (jobView.author === "@me") return jobIsMine(j);
  return jobPeople(j).some((p) => personLabel(p) === jobView.author);
}
// epoch seconds of a number (s or ms) or an ISO string; 0 = unknown
function epochS(v) {
  if (typeof v === "number" && isFinite(v)) return v > 1e12 ? v / 1000 : v;
  if (typeof v === "string" && v) { const t = Date.parse(v); return isNaN(t) ? 0 : t / 1000; }
  return 0;
}
// "naposledy použité": last send to SD or last machine run
const jobUsedAt = (j) => Math.max(epochS(j.last_upload_at), epochS(j.uploaded_at), epochS(j.last_run && j.last_run.started_at));
const jobUpdatedAt = (j) => epochS(j.updated) || epochS(j.created);
function jobFileNames(j) {
  // FT-07: input file names, if the list API provides them (input_files: ["blink-F_Cu.gbr", …] or [{name}])
  const f = Array.isArray(j.input_files) ? j.input_files : [];
  return f.map((x) => (x && typeof x === "object" ? x.name || x.file || "" : String(x || ""))).join(" ");
}
function jobHaystack(j) {
  return foldText([j.name, j.id, ...jobPeople(j).map(personLabel), j.last_upload || "", jobFileNames(j)].join(" "));
}
function sortJobs(list) {
  const byCreated = (a, b) => (b.created || 0) - (a.created || 0) || String(b.id).localeCompare(String(a.id));
  if (jobView.sort === "name") return list.sort((a, b) => String(a.name || "").localeCompare(String(b.name || ""), LOCALE, { numeric: true, sensitivity: "base" }) || byCreated(a, b));
  if (jobView.sort === "used") return list.sort((a, b) => jobUsedAt(b) - jobUsedAt(a) || jobUpdatedAt(b) - jobUpdatedAt(a) || byCreated(a, b));
  return list.sort((a, b) => jobUpdatedAt(b) - jobUpdatedAt(a) || byCreated(a, b));
}
function renderJobFilterControls() {
  const sel = $("job-f-author");
  const labels = new Set();
  for (const j of jobsCache) for (const p of jobPeople(j)) labels.add(personLabel(p));
  if (jobView.author && jobView.author !== "@me") labels.add(jobView.author); // keep the remembered choice visible
  const opts = [el("option", { value: "", text: "Všichni" })];
  if (currentUser || jobView.author === "@me") opts.push(el("option", { value: "@me", text: currentUser ? `Moje (${currentUser.name})` : "Moje" }));
  for (const l of [...labels].sort((a, b) => a.localeCompare(b, LOCALE))) opts.push(el("option", { value: l, text: l }));
  sel.replaceChildren(...opts);
  sel.value = jobView.author;
  $("job-f-status").value = jobView.status;
  $("job-f-sort").value = jobView.sort;
  document.querySelectorAll("[data-filter]").forEach((x) => {
    x.classList.toggle("on", x.dataset.filter === jobFilter);
    x.setAttribute("aria-pressed", x.dataset.filter === jobFilter ? "true" : "false");
  });
  // what is active, shown on the collapsed "Filtr a řazení"
  const on = [];
  if (jobView.status) on.push($("job-f-status").selectedOptions[0].textContent);
  if (jobView.author) on.push(jobView.author === "@me" ? "Moje" : jobView.author);
  if (jobView.sort !== "updated") on.push($("job-f-sort").selectedOptions[0].textContent.toLocaleLowerCase(LOCALE));
  $("job-filter-on").textContent = on.length ? " · " + on.join(" · ") : "";
}
function resetJobFilter() {
  jobFilter = "all"; jobView.status = ""; jobView.author = "";
  $("job-search").value = "";
  saveJobView();
  renderJobList();
}
// V6-05: search ignores case and diacritics ("novacek" finds "Nováček")
function foldText(s) { return String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase(LOCALE); }
function renderJobList() {
  const ul = $("job-list");
  renderJobFilterControls();
  const q = foldText($("job-search").value.trim());
  const sf = JOB_STATUS_F[jobView.status];
  const list = sortJobs(jobsCache.filter((j) => (jobFilter === "all" || j.type === jobFilter)
    && (!sf || sf(j)) && jobMatchesAuthor(j) && (!q || jobHaystack(j).includes(q))));
  // KA-13: keep keyboard focus on the same job across re-renders (polling refreshes the list)
  const focusedId = ul.contains(document.activeElement) && document.activeElement.dataset ? document.activeElement.dataset.id : null;
  ul.replaceChildren();
  if (list.length) ul.setAttribute("role", "listbox"); else ul.removeAttribute("role");
  if (!jobsCache.length) ul.append(el("li", { class: "empty", text: "Zatím žádné joby." }));
  else if (!list.length) {
    ul.append(el("li", { class: "empty" }, el("span", { text: "Žádný job neodpovídá filtru." }),
      el("button", { type: "button", class: "btn sm", text: "Zrušit filtr", onclick: resetJobFilter })));
  }
  for (const j of list) {
    const pcb = j.type === "pcb";
    const li = el("li", { class: "job-item" + (selectedJobId === j.id ? " active" : ""), tabindex: "-1",
      role: "option", "aria-selected": selectedJobId === j.id ? "true" : "false",
      "data-id": j.id, onclick: () => { jobListRove(li); openJob(j.id, { scroll: true }); } },
      el("div", { class: "ji" }, icon(j.status === "corrupt" ? "alert" : (pcb ? "pcb" : "code"), "i")),
      el("div", { class: "job-item-body" },
        el("div", { class: "job-item-name", text: j.name }),
        el("div", { class: "job-item-meta", text: j.status === "corrupt" ? `poškozený job · ${fmtDate(j.created)}`
          : `${pcb ? "PCB" : "G-code"} · ${fmtDate(j.created)}${jobListExtra(j)}` }),
        ...jobWhoLine(j),
        el("div", { class: "job-item-chips" },
          el("span", { class: "chip " + (STATUS_CHIP[j.status] || "off"), text: STATUS_LABELS[j.status] || j.status }),
          ...(j.runs > 0 ? [el("span", { class: "chip plain", title: j.last_run ? `naposledy ${fmtWhen(j.last_run.started_at)}` : "",
            text: `proběhlo ${j.runs}×` })] : []),
          ...jobSdChip(j))));
    ul.append(li);
  }
  const items = [...ul.querySelectorAll(".job-item")];
  const keep = items.find((x) => x.dataset.id === focusedId) || items.find((x) => x.dataset.id === jobListFocusId)
    || items.find((x) => x.classList.contains("active")) || items[0];
  if (keep) jobListRove(keep, focusedId && keep.dataset.id === focusedId);
}
// KA-13: the job list is one Tab stop (roving tabindex); arrows / Home / End move, Enter / Space opens
let jobListFocusId = null;
function jobListRove(li, focus) {
  $("job-list").querySelectorAll(".job-item").forEach((x) => x.setAttribute("tabindex", x === li ? "0" : "-1"));
  jobListFocusId = li.dataset.id;
  if (focus) li.focus();
}
$("job-list").addEventListener("keydown", (e) => {
  const cur = e.target.closest && e.target.closest(".job-item");
  if (!cur || e.altKey || e.ctrlKey || e.metaKey) return;
  const items = [...$("job-list").querySelectorAll(".job-item")];
  const i = items.indexOf(cur);
  let next = null;
  if (e.key === "ArrowDown") next = items[Math.min(i + 1, items.length - 1)];
  else if (e.key === "ArrowUp") next = items[Math.max(i - 1, 0)];
  else if (e.key === "Home") next = items[0];
  else if (e.key === "End") next = items[items.length - 1];
  else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openJob(cur.dataset.id, { scroll: true }); return; }
  else return;
  e.preventDefault();
  if (next) { jobListRove(next, true); next.scrollIntoView({ block: "nearest" }); }
});
function jobListExtra(j) {
  const n = Array.isArray(j.boards) ? j.boards.length : (typeof j.boards === "number" ? j.boards : (j.board_count || 0));
  return (n > 1 ? ` · ${n} ${n >= 5 ? "desek" : "desky"}` : "") + (j.double_sided ? " · oboustranná" : "");
}
// V6-01: "na SD HH:MM" only when the current program is on the SD (sent_current; older backends: sent)
function jobSentNow(j) { return !!(("sent_current" in j ? j.sent_current : j.sent) && j.last_upload_at); }
function jobHasSdChip(j) { return jobSentNow(j) || !!(j.upload_stale && !j.sent_current) || jobSentSides(j).length > 0; }
// V3-07: SD upload info lives only in the chip ("na SD 18:59"); the uploader goes to its title
// V7-02: double-sided job with only one side on the SD (current program) -> "na SD: strana A".
// Per-output flags from /api/jobs (outputs_sent: [bool, …]) when the backend sends them; otherwise
// derived from the last send's file name (<name>_A_top_… / <name>_B_bottom_…).
function jobSentSides(j) {
  if (!j.double_sided || j.sent_current) return [];
  if (Array.isArray(j.outputs_sent)) return j.outputs_sent.map((v, i) => (v ? "AB"[i] || String(i + 1) : "")).filter(Boolean);
  if (j.upload_stale || j.last_upload_status !== "done") return [];
  const m = /_([AB])_(top|bottom)_/i.exec(baseName(j.last_upload));
  return m ? [m[1].toUpperCase()] : [];
}
function jobSdChip(j) {
  const sides = jobSentSides(j);
  if (sides.length) {
    return [el("span", { class: "chip info", title: `Na SD je jen strana ${sides.join(", ")} – druhou stranu odešli, až bude potřeba.`,
      text: `na SD: strana ${sides.join(", ")}` })];
  }
  if (!jobHasSdChip(j)) return [];
  const who = j.uploaded_by && typeof j.uploaded_by === "object" ? personLabel(j.uploaded_by) : "";
  const title = [j.uploads ? `odesláno ${j.uploads}×` : "", who ? `naposledy ${who}` : ""].filter(Boolean).join(" · ");
  if (!jobSentNow(j)) {
    const st = j.upload_stale || {};
    const when = st.ts ? new Date(st.ts * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" }) : "";
    return [el("span", { class: "chip tool", title: [`na SD je starší verze${st.file ? ` (${st.file}${when ? `, ${when}` : ""})` : ""} – job se od odeslání změnil, odešli ho znovu`, title].filter(Boolean).join(" · "),
      text: "na SD starší verze" })];
  }
  return [el("span", { class: "chip info", title,
    text: `na SD ${new Date(j.last_upload_at * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" })}` })];
}
function jobWhoLine(j) {
  const parts = [];
  if (j.created_by && typeof j.created_by === "object") parts.push(`vytvořil ${personLabel(j.created_by)}`);
  if (!jobHasSdChip(j) && j.uploaded_by && typeof j.uploaded_by === "object") parts.push(`na SD ${personLabel(j.uploaded_by)}`);
  return parts.length ? [el("div", { class: "job-item-who", text: parts.join(" · ") })] : [];
}
function renderJobWho(j) {
  const box = $("job-who");
  const lines = [];
  if (j.created_by && typeof j.created_by === "object") lines.push(el("div", {}, "Vytvořil: ", personNode(j.created_by)));
  if (j.uploaded_by && typeof j.uploaded_by === "object") {
    const when = fmtWhen(j.uploaded_at);
    lines.push(el("div", {}, "Na SD nahrál: ", personNode(j.uploaded_by), when ? ` · ${when}` : ""));
  }
  box.replaceChildren(...lines);
  box.classList.toggle("hidden", !lines.length);
}
function markActiveJob() {
  document.querySelectorAll(".job-item").forEach((li) => {
    const on = !!selectedJobId && li.dataset.id === selectedJobId;
    li.classList.toggle("active", on);
    li.setAttribute("aria-selected", on ? "true" : "false");
  });
}
$("job-search").addEventListener("input", renderJobList);
document.querySelectorAll("[data-filter]").forEach((b) => {
  b.onclick = () => { jobFilter = b.dataset.filter; saveJobView(); renderJobList(); };
});
$("job-f-status").onchange = (e) => { jobView.status = e.target.value; saveJobView(); renderJobList(); };
$("job-f-author").onchange = (e) => { jobView.author = e.target.value; saveJobView(); renderJobList(); };
$("job-f-sort").onchange = (e) => { jobView.sort = e.target.value; saveJobView(); renderJobList(); };
// a remembered status / author filter is not hidden behind the collapsed disclosure
if (jobView.status || jobView.author) $("job-filter").open = true;
renderJobFilterControls();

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
jbInit();

// "Kopie jobu": clone (+ generate) and open the copy
async function cloneJob(generate) {
  const j = currentJob;
  if (!j || j.id !== selectedJobId) return;
  const btns = [$("btn-repeat"), $("btn-repeat-edit")];
  btns.forEach((b) => { b.disabled = true; });
  try {
    const r = await api("POST", jobUrl(j.id, "/clone"), { generate: !!generate });
    const nj = jbUnwrap(r);
    hideBanner("clone");
    await refreshJobList();
    if (nj && nj.id) {
      openJob(nj.id, { scroll: true });
      showBanner(generate ? `Kopie jobu „${j.name}“ vytvořena – G-code se generuje.` : `Kopie jobu „${j.name}“ vytvořena – uprav nastavení a vygeneruj.`, "info", "clone");
    }
  } catch (e) { showBanner("Kopie jobu: " + e.message, "alarm", "clone"); }
  finally { btns.forEach((b) => { b.disabled = false; }); }
}
$("btn-repeat").onclick = () => cloneJob(true);
$("btn-repeat-edit").onclick = () => cloneJob(false);
function renderCloneInfo(j) {
  const box = $("job-clone");
  const cf = j.cloned_from;
  const id = cf && typeof cf === "object" ? cf.id : cf;
  if (!id || typeof id !== "string") { box.classList.add("hidden"); box.replaceChildren(); return; }
  const listed = jobsCache.find((x) => x.id === id);
  const name = (cf && typeof cf === "object" && cf.name) || (listed && listed.name) || id;
  box.replaceChildren("Kopie jobu ", isJobId(id) ? el("a", { href: "#jobs/" + encodeURIComponent(id), text: name }) : el("span", { text: name }));
  box.classList.remove("hidden");
}

// N2: single-column layout (phone / tablet / narrow window, the grid has one column up to 1100 px):
// the detail is below the list -> scroll its top just under the sticky top bar
function scrollToDetail(smooth = true) {
  if (!(window.matchMedia && window.matchMedia("(max-width: 1100px)").matches)) return;
  const d = $("job-detail");
  if (!d) return;
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const bar = $("topbar");
  const top = d.getBoundingClientRect().top + window.scrollY - ((bar && bar.offsetHeight) || 0) - 8;
  window.scrollTo({ top: Math.max(0, top), behavior: smooth && !reduce && !document.hidden ? "smooth" : "auto" });
  return Math.max(0, top);
}
// V7-04: after the detail rendered (next frames), and again while the content above it (job list, step
// cards) is still growing – only as long as the user has not scrolled away himself
function scrollToDetailSettled(id) {
  let target = null;
  const again = () => {
    if (selectedJobId !== id) return;
    if (target !== null && Math.abs(window.scrollY - target) > 4) return; // the user scrolled meanwhile
    scrollToDetail(false);
    target = window.scrollY;
  };
  requestAnimationFrame(() => requestAnimationFrame(() => {
    again();
    for (const ms of [250, 700, 1500]) setTimeout(again, ms);
  }));
}
// V8b-01: a change of a job somebody deleted meanwhile (another tab / person) – the job leaves the list and
// the detail at once; one neutral line instead of a red "<akce>: Job mezitím někdo smazal." that stayed on
// the next job. (Runs after the caller's own catch, so its banner is replaced.)
const JOB_BOUND_BANNERS = ["delete", "rename", "options", "selection", "send", "clone", "job"];
function jobGone(url) {
  const m = /\/api\/jobs\/([^/?#]+)/.exec(String(url || ""));
  const id = m ? decodeURIComponent(m[1]) : "";
  if (!id) return;
  setTimeout(() => {
    jobsCache = jobsCache.filter((x) => x.id !== id);
    renderJobList();
    if (nameDlg && nameDlg.id === id) { nameDlg = null; $("name-dialog").close(); }
    if (selectedJobId === id) {
      selectedJobId = null; currentJob = null; renderJob(); setHash("#jobs", true);
      showBanner("Job už mezitím někdo smazal – seznam jobů je aktuální.", "info", "job");
    } else hideBanner(...JOB_BOUND_BANNERS);
    refreshJobList();
  }, 0);
}
// N-02: #jobs/<id> of a deleted job (old link, bookmark) – say why the list shows instead of the detail
function missingJobText(id) {
  const t = String(id || "").trim();
  return t ? `Job ${t.length > 40 ? t.slice(0, 40) + "…" : t} neexistuje (možná byl smazán).` : "Job neexistuje (možná byl smazán).";
}
// opts.replace: only normalise the address (no new history entry); opts.scroll: bring the detail into view
function openJob(id, opts = {}) {
  if (!isJobId(id)) { selectedJobId = null; currentJob = null; renderJob(); setHash("#jobs", true); return; }
  clearTimeout(pollTimer); pollTimer = null;
  if (selectedJobId !== id) {
    if (selectedJobId) hideBanner(...JOB_BOUND_BANNERS.filter((t) => t !== "job")); // V8b-01: messages of the previous job
    selectedJobId = id;
    sendPending = false;
    setMsg("send-msg", "");
    genMsg("");
    if (currentJob && currentJob.id !== id) { currentJob = null; renderJob(); }
  }
  setHash("#jobs/" + id, !!opts.replace);
  markActiveJob();
  // right away (the user sees the click did something), then again once the detail is rendered –
  // its height changed and a layout change cancels a smooth scroll in progress
  if (opts.scroll) scrollToDetail(false);
  loadJob(id).then(() => { if (opts.scroll && selectedJobId === id) scrollToDetailSettled(id); });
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
      selectedJobId = null; currentJob = null; renderJob(); setHash("#jobs", true);
      showBanner(missingJobText(id), "info", "job");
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


// Generation findings {level: "error"|"warning"|"info", code, message}; older results only have
// plain string warnings. One entry per text (the most severe level wins), errors first.
const MSG_LEVELS = ["error", "warning", "info"];
const MSG_LABELS = { error: "Chyba: ", warning: "Varování: ", info: "Info: " };
function jobMessages(items) {
  const byText = new Map();
  for (const it of items || []) {
    const m = typeof it === "string"
      ? { level: /^info:/i.test(it) ? "info" : "warning", message: it }
      : { level: MSG_LEVELS.includes(it && it.level) ? it.level : "warning", message: String((it && it.message) || "") };
    if (!m.message) continue;
    const prev = byText.get(m.message);
    if (!prev || MSG_LEVELS.indexOf(m.level) < MSG_LEVELS.indexOf(prev.level)) byText.set(m.message, m);
  }
  return [...byText.values()].sort((a, b) => MSG_LEVELS.indexOf(a.level) - MSG_LEVELS.indexOf(b.level));
}
function messageItems(items) {
  return jobMessages(items).map((m) => el("li", { class: "warn lvl-" + m.level, "data-level": m.level },
    icon(m.level === "info" ? "info" : "alert"), el("span", {}, el("span", { class: "vh", text: MSG_LABELS[m.level] }), m.message)));
}
// "1 chyba · 2 varování · 1 informace" for a list of findings
function messageCounts(list) {
  const n = { error: 0, warning: 0, info: 0 };
  for (const m of list) n[m.level]++;
  return [n.error ? czCount(n.error, "chyba", "chyby", "chyb") : "", n.warning ? `${n.warning} varování` : "",
    n.info ? `${n.info} informace` : ""].filter(Boolean).join(" · ");
}
// size audit C1: findings for a <ul class="warnings">. One finding = one compact row; more of them =
// one collapsible <details class="notes lvl-<worst>"> ("1 varování · 2 informace ▸"), open when there
// is an error (or opts.open). opts.seen: messages already shown elsewhere (step 1) -> left out and
// replaced by one "N nálezů je v kroku 1" row with a button (opts.seenStep, opts.seenLabel).
function noteItems(items, opts = {}) {
  const all = jobMessages(items);
  const seen = opts.seen instanceof Set ? opts.seen : null;
  const list = seen ? all.filter((m) => !seen.has(m.message)) : all;
  const hidden = all.length - list.length;
  const where = opts.seenLabel || "v kroku 1";
  const seeRow = () => {
    const row = el("li", { class: "warn see-step" }, icon("info"),
      el("span", { text: `${czCount(hidden, "nález je", "nálezy jsou", "nálezů je")} ${where}` }));
    if (opts.seenStep && typeof jbGoStep === "function") {
      row.append(el("button", { type: "button", class: "btn sm w-act", onclick: () => jbGoStep(opts.seenStep) }, "Zobrazit"));
    }
    return row;
  };
  if (!list.length) return hidden ? [seeRow()] : [];
  if (list.length === 1 && !hidden) return messageItems(list);
  // one line: "1 varování · 2 informace (+ 1 v kroku 1) ▸"
  // V3-02: the summary colour also counts findings shown in another step
  const lv = [list[0].level, ...(seen ? all.filter((m) => seen.has(m.message)).map((m) => m.level) : [])];
  const worst = MSG_LEVELS.find((l) => lv.includes(l));
  const d = el("details", { class: "notes lvl-" + worst },
    el("summary", {}, icon(worst === "info" ? "info" : "alert"),
      el("span", { text: messageCounts(list) + (hidden ? ` (+ ${hidden} ${where})` : "") }),
      el("span", { class: "n-more", text: "podrobnosti" })),
    el("ul", { class: "warnings" }, ...messageItems(list), ...(hidden ? [seeRow()] : [])));
  d.open = worst === "error" || !!opts.open;
  return [el("li", { class: "notes-li" }, d)];
}
// messages step 1 of a PCB job already shows (import report, board problems and input checks)
function step1Messages(j) {
  const texts = new Set();
  const add = (arr) => { for (const m of jobMessages(arr)) texts.add(m.message); };
  const rep = (j && j.import_report) || {};
  const live = typeof JB_LIVE_CODES !== "undefined" ? JB_LIVE_CODES : new Set();
  add((Array.isArray(rep.messages) ? rep.messages : []).filter((m) => !(m && live.has(m.code))));
  for (const b of (j && j.boards) || []) {
    add(b.problems);
    add(typeof jbChecks === "function" ? jbChecks(b) : b.checks);
  }
  return texts;
}

// ER-06: where a generation finding is fixed: JB step key + text. Unknown codes = the KiCad export.
const FIX_LAYOUT_CODES = new Set(["board_outside_stock", "boards_overlap", "board_overlap", "boards_too_close", "board_too_large",
  "board_outside_machine", "board_needs_rotation", "board_negative", "layout_invalid", "stock_invalid", "stock_required",
  "stock_large", "gcode_outside_stock", "gcode_out_of_area", "pins_no_room"]);
const FIX_TOOL_CODES = new Set(["pins_tool", "tool_not_in_library", "drill_snap", "drill_no_tool", "no_drill_tool"]);
const FIX_OPTS_CODES = new Set(["flip_axis", "pins_invalid", "double_sided"]);
const FIX_PLACES = {
  src: { order: 1, text: "Oprav v KiCadu a nahraj opravený export", btn: "Otevřít krok 1" },
  tools: { order: 2, text: "Vyber vrtáky a nástroje v kroku 2", btn: "Otevřít krok 2" },
  layout: { order: 3, text: "Oprav rozmístění v kroku 3", btn: "Otevřít krok 3" },
  opts: { order: 4, text: "Zkontroluj oboustrannou desku v kroku 4", btn: "Otevřít krok 4" },
};
function fixPlace(code) {
  const c = String(code || "");
  if (FIX_LAYOUT_CODES.has(c)) return "layout";
  if (FIX_TOOL_CODES.has(c)) return "tools";
  if (c.startsWith("back_") || FIX_OPTS_CODES.has(c)) return "opts";
  return "src";
}
// errors without a finding code (pcbcam exceptions): guess the place from the text
function fixPlaceOfText(msg) {
  const m = String(msg || "");
  if (/vrták|není vybrán nástroj|Fréza pro díry|nástroj pro frézované díry/i.test(m)) return "tools";
  if (/oboustrann|B\.Cu|zadní měď/i.test(m)) return "opts";
  if (/polotovar|cuprextit|pracovní (prostor|plocha)|rozmístění/i.test(m)) return "layout";
  return "";
}
function czCount(n, one, few, many) { return `${n} ${n === 1 ? one : n >= 2 && n <= 4 ? few : many}`; }
function fixStepRow(place, text) {
  const p = FIX_PLACES[place];
  const row = el("div", { class: "fix-step" }, el("b", { text: text || p.text }));
  if (typeof jbGoStep === "function") row.append(el("button", { type: "button", class: "btn sm w-act", onclick: () => jbGoStep(place) }, p.btn));
  return row;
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
    box.dataset.sig = "";
    box.replaceChildren(el("div", {}, el("b", { text: "Job je poškozený. " }), String(err.message || "")),
      el("div", { class: "hint", text: "Job nejde otevřít ani vygenerovat – můžeš ho jen smazat (tlačítko Smazat nahoře)." }));
    return;
  }
  const sig = JSON.stringify([j.id, err, stale]);
  if (box.dataset.sig === sig) return; // keeps an opened "N varování" block open
  box.dataset.sig = sig;
  if (err.code === "validation" && Array.isArray(err.messages)) {
    // group the findings by the place where they are fixed (step 1 = KiCad export, 2, 3, 4)
    const groups = new Map();
    const rest = [];
    let nErr = 0;
    const seen = new Set();
    for (const it of err.messages) {
      const lvl = typeof it === "string" ? (/^info:/i.test(it) ? "info" : "warning") : (it && it.level) || "warning";
      const text = typeof it === "string" ? it : String((it && it.message) || "");
      if (!text || seen.has(lvl + "\n" + text)) continue;
      seen.add(lvl + "\n" + text);
      if (lvl !== "error") { rest.push(it); continue; }
      nErr++;
      const place = fixPlace(typeof it === "string" ? "" : it.code);
      if (!groups.has(place)) groups.set(place, []);
      groups.get(place).push(it);
    }
    const counts = messageCounts(jobMessages(err.messages));
    const head = nErr ? `G-code nevznikl – ${counts}` : "G-code nevznikl – vstupy neprošly kontrolou";
    const places = [...groups.keys()].sort((a, b) => FIX_PLACES[a].order - FIX_PLACES[b].order);
    const top = el("div", { class: "err-head" }, icon("alert"), el("b", { text: stale ? `Chyba z předchozího běhu: ${head.replace(/^G-code nevznikl – /, "")}` : head }));
    // one place to fix: its button goes into the heading line (size audit C1.2), else one row per place
    const one = places.length === 1 && typeof jbGoStep === "function";
    if (one) {
      const p = FIX_PLACES[places[0]];
      top.append(el("button", { type: "button", class: "btn sm w-act", title: p.text, onclick: () => jbGoStep(places[0]) }, p.btn));
    }
    box.replaceChildren(top);
    if (stale) box.append(el("div", { class: "hint", text: "Vstupy se od té doby změnily – vygeneruj znovu." }));
    // JQ-06: a finding in the KiCad export -> upload the fixed export right here (pieces / placement stay)
    if (places.includes("src") && typeof jbReplaceExport === "function")
      box.append(el("div", { class: "btnrow" }, el("button", { type: "button", class: "btn sm", onclick: () => jbReplaceExport() }, "Nahrát opravený export")));
    for (const place of places) {
      if (!one) box.append(fixStepRow(place));
      box.append(el("ul", { class: "warnings" }, ...messageItems(groups.get(place))));
    }
    // warnings / info next to the errors: folded, the errors are what blocks the G-code
    if (rest.length) {
      const list = jobMessages(rest);
      box.append(list.length > 1 || nErr
        ? el("details", { class: "notes-plain" }, el("summary", { text: messageCounts(list) }), el("ul", { class: "warnings" }, ...messageItems(list)))
        : el("ul", { class: "warnings" }, ...messageItems(list)));
    }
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
  const place = err.code === "pcbcam" ? fixPlaceOfText(short) : "";
  if (place && !stale) box.append(fixStepRow(place, place === "tools" ? "Vyber vrtáky a nástroje v kroku 2" : null));
  if (place === "src" && !stale && typeof jbReplaceExport === "function")
    box.append(el("button", { type: "button", class: "btn sm", onclick: () => jbReplaceExport() }, "Nahrát opravený export"));
  if (detail) box.append(el("pre", { text: detail }));
}

// FT-01: nothing selected -> how a board gets milled, in 3 steps, with the primary "Nový PCB job"
function renderJobHowTo(show) {
  let box = $("job-howto");
  if (!box && show) {
    const step = (n, title, text) => el("li", {}, el("span", { class: "ht-n", "aria-hidden": "true", text: String(n) }),
      el("span", { class: "ht-t" }, el("b", { text: title }), el("span", { class: "hint", text })));
    box = el("div", { id: "job-howto", class: "job-howto" },
      el("h2", { text: "Jak se frézuje deska ve 3 krocích" }),
      el("ol", { class: "ht-steps" },
        step(1, "Nahraj export z KiCadu", "Gerbery (F.Cu, Edge.Cuts) a vrtání – nejlépe jako ZIP. Hub sám pozná, co je co."),
        step(2, "Zkontroluj a vygeneruj", "Nástroje a vrtáky, rozmístění na cuprextitu, pak „Vygenerovat G-code“."),
        step(3, "Odešli na SD a spusť v Controlleru", "„Odeslat do Carvery“ – v Controlleru nastav počátek (levý dolní roh desky), spusť a měň nástroje.")),
      el("div", { class: "btnrow" },
        el("button", { type: "button", class: "btn primary", onclick: () => createJob("pcb") }, icon("plus"), "Nový PCB job"),
        el("span", { class: "hint", text: "nebo vyber job vlevo" })));
    $("job-empty").after(box);
  }
  if (box) box.classList.toggle("hidden", !show);
  $("job-empty").classList.toggle("hidden", show || !!currentJob);
}
function renderJob(resetForm = false) {
  const j = currentJob;
  $("job-empty").classList.toggle("hidden", !!j);
  $("job-body").classList.toggle("hidden", !j);
  $("job-empty-text").textContent = selectedJobId && !j ? "Načítám job…" : "Vyber job vlevo nebo vytvoř nový.";
  renderJobHowTo(!j && !selectedJobId);
  updateTitle();
  if (!j) { markActiveJob(); updateSendButton(); return; }
  $("job-name").textContent = j.name;
  $("job-kicker").textContent = j.type === "pcb" ? "Deska" : (j.type === "gcode" ? "G-code job" : "Job");
  // V5-08: SD file name(s); a double-sided job sends one file per side (outputs[i].sd_pattern:
  // <name>_A_top_… / <name>_B_bottom_…) – header short, full names in the title and the send hint
  // V7-06: once sent, the header shows the real SD name of the current revision (outputs[i].sd_name);
  // the send hint keeps the pattern (the next send gets a new time stamp)
  // V8a-04: outputs of an older generation (other number of sides than the double_sided option now says)
  // do not name the files – then the planned names of the next generation (sd_patterns, from the option)
  const plan = Array.isArray(j.sd_patterns) ? j.sd_patterns.map(String).filter(Boolean) : [];
  const outs = plan.length && (j.outputs || []).length !== plan.length ? plan.map((p) => ({ sd_pattern: p })) : (j.outputs || []);
  const sdPats = outs.map((o) => String((o && o.sd_pattern) || "")).filter(Boolean);
  const sdName = sdPats.length > 1 ? sdPats.join(" · ") : (sdPats[0] || (j.sd_stem ? `${j.sd_stem}_RRRRMMDD-HHMMSS.nc` : ""));
  const sdReal = outs.map((o) => String((o && (o.sd_name ? baseName(o.sd_name) : o.sd_pattern)) || "")).filter(Boolean);
  const headName = sdReal.length > 1 ? sdReal.join(" · ") : (sdReal[0] || sdName);
  $("job-sd").classList.toggle("hidden", !headName);
  $("job-sd-name").textContent = sdReal.length > 1 ? sdReal.map((p) => p.replace(/_RRRRMMDD-HHMMSS\.nc$/, "_…")).join(" · ") : headName;
  $("job-sd-name").title = headName;
  // V7-06: sd_name only for the current revision; an older program on the SD only greyed, never as the name
  const sdOld = outs.filter((o) => o && !o.sd_name && o.sd_name_old).map((o) => baseName(String(o.sd_name_old)));
  let oldSpan = $("job-sd-old");
  if (!oldSpan && sdOld.length) { oldSpan = el("span", { id: "job-sd-old", class: "up-old" }); $("job-sd").append(oldSpan); }
  if (oldSpan) {
    oldSpan.textContent = sdOld.length ? ` · na SD starší verze: ${sdOld.join(" · ")}` : "";
    oldSpan.classList.toggle("hidden", !sdOld.length);
  }
  $("send-sd-name").textContent = sdName || "název_RRRRMMDD-HHMMSS.nc";
  $("send-sd-name").title = sdName;
  $("job-id").textContent = j.created ? `${j.id} · vytvořeno ${fmtDate(j.created)}` : j.id;
  renderJobWho(j);
  const corrupt = j.status === "corrupt";
  $("btn-rename").classList.toggle("hidden", corrupt);
  renderJobNameAuto(j);
  renderCloneInfo(j);
  for (const id of ["btn-repeat", "btn-repeat-edit"]) {
    $(id).classList.toggle("hidden", corrupt);
    $(id).disabled = j.status === "generating" || !jbHasInputs(j) && j.type === "pcb";
  }
  $("job-status").textContent = STATUS_LABELS[j.status] || j.status;
  $("job-status").className = "chip " + (STATUS_CHIP[j.status] || "off");
  const pcb = j.type === "pcb";
  $("job-type-ic").setAttribute("href", corrupt ? "#i-alert" : (pcb ? "#i-pcb" : "#i-code"));
  $("pcb-inputs").classList.toggle("hidden", !pcb || corrupt);
  $("gcode-inputs").classList.toggle("hidden", pcb || corrupt);
  // error / result / send: inside steps 5 and 6 of a PCB job, below the file for a G-code job
  const homes = pcb && !corrupt ? [["job-error", "ps-gen-slot"], ["job-result", "ps-gen-slot"], ["send-box", "ps-send-slot"]]
    : [["job-error", "job-tail"], ["job-result", "job-tail"], ["send-box", "job-tail"]];
  for (const [id, home] of homes) if ($(id).parentElement !== $(home)) $(home).append($(id));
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
  if (resetForm) document.querySelectorAll("#job-body input[type=file][data-role]").forEach((f) => { f.value = ""; });

  if (pcb) {
    const sel = j.selection || {};
    if (resetForm || !document.querySelector("[data-tool-role] option")) {
      document.querySelectorAll("[data-tool-role]").forEach((s) => fillToolSelect(s, s.dataset.toolRole, (sel.tools || {})[s.dataset.toolRole]));
      const o = sel.options || {};
      $("opt-m118").checked = o.m118_tool_messages !== undefined ? o.m118_tool_messages : true;
      $("opt-autoext").checked = !!o.auto_ext_out;
    }
    renderDrills(j, resetForm);
    jbRender(j, resetForm);
    const gen = j.status === "generating";
    $("btn-generate").disabled = gen || !jbHasInputs(j);
    // generating: step 5 shows "Generuji G-code… N s" (jobs-board.js); error: #job-error says it -> no chip
    const GS = { ready: ["idle", "G-code vygenerován"] };
    const gs = GS[j.status];
    $("gen-state").replaceChildren(...(gs ? [el("span", { class: "chip " + gs[0], text: gs[1] })] : []));
  }

  renderJobError(j);

  // result
  const res = j.result;
  const tools = pcb ? (res ? res.tools : null) : j.gcode_tools;
  $("job-result").classList.toggle("hidden", !j.ready && !(tools && tools.length));
  $("result-h").classList.toggle("hidden", pcb);
  {
    // rebuilt only when the findings change: an opened "N varování ▸" block stays open across SSE refreshes
    const msgs = res ? (Array.isArray(res.messages) ? res.messages : res.warnings) : [];
    const seen = pcb ? step1Messages(j) : null;
    const sig = JSON.stringify([j.id, msgs, seen ? [...seen] : null]);
    if ($("warnings").dataset.sig !== sig) {
      $("warnings").dataset.sig = sig;
      $("warnings").replaceChildren(...noteItems(msgs, seen ? { seen, seenStep: "src" } : {}));
    }
  }
  $("tools-table").replaceChildren(...(tools || []).map((t) => el("tr", {},
    el("td", {}, el("span", { class: "tno", text: `T${t.number}` })), el("td", {}, el("b", { text: t.name || "–" })),
    el("td", { text: typeLabel(t.type || t.category) }),
    el("td", { class: "num", text: t.diameter != null ? (typeof t.diameter === "number" ? cwNum.format(t.diameter, { unit: "mm" }) : `${t.diameter} mm`) : "" }), el("td", { text: (t.operations || []).join(", ") || "–" }))));
  if (!(tools && tools.length)) $("tools-table").append(el("tr", {}, el("td", { colspan: "5", class: "empty", text: pcb ? "–" : "Hlavička souboru neobsahuje tabulku nástrojů." })));
  const secs = (res && res.sections) || [];
  $("sections-box").classList.toggle("hidden", !secs.length);
  $("sections-table").replaceChildren(...secs.map((s) => el("tr", {},
    el("td", { text: s.operation }), el("td", {}, ...(s.tool_numbers || []).map((n) => el("span", { class: "tno", text: "T" + n }))),
    el("td", { class: "num mono", text: `${s.start_line}–${s.end_line}` }))));
  $("svgs").replaceChildren(...((res && res.svgs) || []).map((name) => el("figure", { class: "prev" },
    el("div", { class: "img" }, el("img", { src: jobUrl(j.id, `/svg/${encodeURIComponent(name)}`), alt: `Náhled ${name}`, loading: "lazy" })),
    el("figcaption", { text: name.split("__").filter((x) => x !== "_pcbcam_boards").join(" / ") }))));
  $("stderr-box").classList.toggle("hidden", !(res && res.stderr));
  $("stderr").textContent = (res && res.stderr) || "";
  const multi = pcb ? jbRenderOutputs(j) : false;
  if (!pcb) {
    $("outputs-box").classList.add("hidden"); $("outputs-box").replaceChildren(); JB.outSig = "";
    if (typeof jbRenderGcodePreview === "function") jbRenderGcodePreview(j); // JQ-18
    else { $("outprev-box").classList.add("hidden"); $("outprev-box").replaceChildren(); }
  } else if (JB.gSig) JB.gSig = ""; // the box belongs to the PCB outputs again
  if (multi) $("svgs").replaceChildren();
  $("dl-gcode").href = jobUrl(j.id, "/gcode");
  $("dl-tools").href = jobUrl(j.id, "/tools.json");
  $("dl-tools").classList.toggle("hidden", !pcb || !res);
  $("dl-gcode").classList.toggle("hidden", !j.ready || multi);
  $("btn-send").classList.toggle("hidden", multi);
  $("dl-zip").href = jobUrl(j.id, "/zip");

  // send
  $("send-box").classList.toggle("hidden", !j.ready);
  const sendHint = $("send-box").querySelector(".hint");
  if (sendHint) sendHint.classList.toggle("hidden", !!(j.double_sided && (j.outputs || []).length > 1));
  const ups = (j.uploads || []).slice().reverse();
  const UPD = { uploading: "info", done: "idle", unknown: "alarm" };
  $("upload-history").replaceChildren(...(ups.length ? ups.map((u) => el("li", { class: [u.status === "unknown" ? "err" : "", u.current === false ? "up-old" : ""].filter(Boolean).join(" ") },
    el("span", { class: "t", text: fmtDate(u.ts) }), el("span", { class: "d " + (UPD[u.status] || "") }),
    el("span", { class: "m" }, el("span", { class: "mono", text: u.remote }), ` – ${({ uploading: "nahrává se…", done: "nahráno ✓", unknown: "nepotvrzeno" })[u.status] || u.status}`,
      ...(personLabel(u.by || u.uploaded_by || u.user) ? [` · ${personLabel(u.by || u.uploaded_by || u.user)}`] : []),
      ...(u.current === false ? [" · starší verze"] : []))))
    : [el("li", { class: "empty", text: "Zatím neodesláno." })]));
  // pending send message: the newest upload of this job already finished (event missed)
  if (sendPending && ups.length && ups[0].status !== "uploading") {
    sendPending = false;
    // V6-01: "je na SD" only when that upload is the job's current program
    const o = (j.outputs || [])[Number(ups[0].output) || 0];
    const current = j.upload_current || !!(o && o.sent_current && o.last_send && o.last_send.status === "done");
    if (ups[0].status === "done" && current) setMsg("send-msg", "✓ " + sdDoneText(ups[0].remote), "ok");
    else if (ups[0].status === "done") setMsg("send-msg", `⚠ ${ups[0].remote} je nahraný, ale není to aktuální verze jobu – odešli job znovu.`, "err");
    else setMsg("send-msg", `⚠ Přenos ${ups[0].remote} nepotvrzen – zkontroluj v Controlleru.`, "err");
  }
  updateSendButton();
  if (pcb) jbSteps(j);
}

// ---- JQ-08 / VAL-05: holes -> how each size is made. Mirrors pcbcam (job._plan_holes, settings):
// holes from the milling threshold up are milled with the "frézované díry" tool; smaller ones are drilled
// with the nearest ticked drill, but only within ±DRILL_SNAP_MM (an exact match = within DIAMETER_TOL_MM),
// otherwise the generation stops with an error.
const DRILL_SNAP_MM = 0.15;      // = pcbcam.settings.DRILL_TOLERANCE_MM
const MILLDRILL_MIN_MM = 1.7;    // = pcbcam DEFAULT_SETTINGS["min-milldrill-hole-diameter"]
const MILLDRILL_MARGIN_MM = 0.1; // = pcbcam.settings.MILLDRILL_MARGIN_MM (end mill + margin <= smallest milled hole)
function mmText(d) { return cwNum.format(Number(d), { unit: "mm" }); }
function drillPlanCtx() {
  const lib = (library && Array.isArray(library.tools)) ? library.tools : [];
  const sel = document.querySelector('[data-tool-role="milldrill"]');
  const mid = (sel && sel.value) || ((library && library.defaults) || {}).milldrill || "";
  const md = lib.find((t) => t.id === mid) || null;
  const threshold = md ? Math.max(MILLDRILL_MIN_MM, +(md.diameter_mm + MILLDRILL_MARGIN_MM).toFixed(3)) : MILLDRILL_MIN_MM;
  const avail = [...document.querySelectorAll("#drill-avail input:checked")].map((c) => Number(c.value)).filter((x) => x > 0);
  return { lib, md, threshold, avail };
}
function tnoText(t) { return t && Number.isInteger(t.number) ? `T${t.number} ` : ""; }
// {kind: "drill" | "mill" | "none", text, title}
function drillPlan(d, ctx) {
  if (d >= ctx.threshold - 1e-9) {
    if (!ctx.md) return { kind: "none", text: "⚠ frézuje se – vyber nástroj pro frézované díry" };
    return { kind: "mill", text: `frézuje ${tnoText(ctx.md)}(fréza ${mmText(ctx.md.diameter_mm)})`, title: ctx.md.name || ctx.md.id };
  }
  if (!ctx.avail.length) return { kind: "none", text: "⚠ není vybraný žádný vrták" };
  const best = ctx.avail.reduce((a, b) => (Math.abs(b - d) < Math.abs(a - d) ? b : a));
  if (Math.abs(best - d) > DRILL_SNAP_MM + 1e-6) {
    const off = ctx.lib.find((x) => x.type === "drill" && Math.abs(x.diameter_mm - d) <= DRILL_SNAP_MM + 1e-6);
    if (off) return { kind: "none", off, text: `⚠ vrták ${tnoText(off)}${mmText(off.diameter_mm)} je odškrtnutý` };
    return { kind: "none", text: `⚠ bez vrtáku v ±${cwNum.format(DRILL_SNAP_MM, { max: 2 })} mm`,
      title: `Nejbližší vybraný vrták ${mmText(best)}; díry pod ${mmText(ctx.threshold)} se jen vrtají.` };
  }
  const t = ctx.lib.find((x) => x.type === "drill" && sameDiameter(x.diameter_mm, best)) || null;
  const snap = !sameDiameter(best, d) ? ` (přichytí se z ${mmText(d)})` : "";
  return { kind: "drill", text: `vrták ${tnoText(t)}${mmText(best)}${t ? "" : " – není v knihovně"}${snap}`, title: t ? t.name : "" };
}
// holes of one size on all boards of the job incl. copies (j.drill_sizes counts each design once)
// what: "count" (all), "slots" (only the slots), "holes" (round holes only)
function drillTotal(j, d, what = "count") {
  const boards = Array.isArray(j.boards) ? j.boards : [];
  let n = 0, any = false;
  for (const b of boards) for (const x of b.drill_sizes || []) {
    if (x && typeof x.diameter === "number" && sameDiameter(x.diameter, d)) {
      const c = Number(x.count) || 0, sl = Math.min(c, Number(x.slots) || 0);
      n += what === "slots" ? sl : what === "holes" ? c - sl : c;
      any = true;
    }
  }
  return any ? n : null;
}
// V8a-05: a slot is never "(z toho 1 drážka)" in a hole row – slots of a size get their own row
// "drážka 1 × 2,5 mm → frézuje vrták T4 1 mm" (pcbcam/pcb2gcode handle them with the tool of their width:
// the drill below the milling threshold – it moves along the slot –, else the end mill for milled holes)
function drillSizeCell(s, slotRow) {
  const d = Number(s.diameter);
  const len = Number(s.slot_len_mm || s.slot_length) || 0;
  const measured = (Array.isArray(s.measured) ? s.measured : []).filter((m) => !sameDiameter(m, d) || Math.abs(m - d) > 1e-6);
  const kids = [];
  if (slotRow) kids.push(`drážka ${cwNum.format(d)} × ${len ? mmText(len) : "…"}`.replace(" × …", " mm"));
  else kids.push(typeof s.diameter === "number" ? mmText(d) : `${s.label} mm`);
  if (slotRow && len) kids.push(el("small", { class: "muted", text: Number(s.slots) > 1 ? " (nejdelší)" : "" }));
  if (measured.length) kids.push(el("small", { class: "muted", text: ` (v souboru ${measured.map((m) => cwNum.format(m, { max: 3 })).join(", ")})` }));
  return el("td", {}, ...kids);
}
function drillSlotPlanText(plan) {
  if (plan.kind === "drill") return "frézuje " + plan.text.replace(/ \(přichytí se z [^)]*\)$/, ""); // "frézuje vrták T4 1 mm"
  return plan.text;
}
function renderDrillPlan(j) {
  const sizes = (j && j.drill_sizes) || [];
  const ctx = drillPlanCtx();
  const cntCell = (count, total) => (total !== null && total !== count
    ? el("td", { class: "num", title: `${count} na jedné desce, ${total} na všech deskách včetně kopií` }, `${count} `, el("small", { class: "muted", text: `(celkem ${total} vč. kopií)` }))
    : el("td", { class: "num", text: String(count) }));
  $("drill-sizes").replaceChildren(...sizes.flatMap((s) => {
    const d = Number(s.diameter);
    const plan = drillPlan(d, ctx);
    const count = Number(s.count) || 0;
    const slots = Math.min(count, Number(s.slots) || 0); // VAL-05: G85 / routed slots (backend field, optional)
    const rows = [];
    if (count > slots) {
      const how = el("td", { class: "dp-" + plan.kind }, el("span", plan.title ? { title: plan.title, text: plan.text } : { text: plan.text }));
      if (plan.off) {
        how.append(" ", el("button", { type: "button", class: "linkbtn", text: "Upravit vrtáky",
          onclick: () => { $("drill-adv").open = true; $("drill-adv").querySelector("summary").focus(); } }));
      } else if (plan.kind === "none" && d < ctx.threshold) {
        how.append(" ", el("button", { type: "button", class: "linkbtn", text: "Přidat vrták do knihovny",
          onclick: () => openToolEditor(null, { type: "drill", diameter_mm: +d.toFixed(3) }, "jobu") }));
      }
      rows.push(el("tr", {}, drillSizeCell(s, false), cntCell(count - slots, drillTotal(j, d, slots ? "holes" : "count")), how));
    }
    if (slots) {
      const txt = drillSlotPlanText(plan);
      rows.push(el("tr", { class: "dp-slot" }, drillSizeCell(s, true), cntCell(slots, drillTotal(j, d, "slots")),
        el("td", { class: "dp-" + plan.kind }, el("span", { text: txt, title: plan.kind === "drill" ? "Drážku projede nástroj její šířky." : (plan.title || "") }))));
    }
    return rows;
  }));
  const hint = $("drill-rule");
  if (hint) {
    hint.textContent = `Díra se vyvrtá vrtákem z knihovny, který se od ní liší nejvýš o ±${cwNum.format(DRILL_SNAP_MM, { max: 2 })} mm `
      + `(přesná shoda do ±${cwNum.format(DIAMETER_TOL_MM, { max: 2 })} mm). Díry od ${mmText(ctx.threshold)} se frézují nástrojem `
      + "pro frézované díry. Jinak generování skončí chybou. Otáčky, posuv a hloubku bere každý vrták ze své karty v knihovně.";
  }
}
// one-time markup: 3rd column "Čím se udělá", the drill checkboxes under a collapsed "pokročilé" block
function drillBoxInit() {
  const box = $("drill-box");
  if (!box || box.dataset.init) return;
  box.dataset.init = "1";
  const table = $("drill-sizes").closest("table");
  if (table && table.tHead) {
    table.tHead.replaceChildren(el("tr", {}, el("th", { text: "Díra" }), el("th", { class: "num", text: "Počet" }), el("th", { text: "Čím se udělá" })));
    table.classList.add("drill-plan");
  }
  const avail = $("drill-avail");
  const adv = el("details", { class: "drill-adv", id: "drill-adv" },
    el("summary", { text: "Upravit dostupné vrtáky (pokročilé)" }),
    el("p", { class: "hint", text: "Odškrtni vrták, který zrovna nemáš – díry se pak přichytí k jinému vrtáku v toleranci, nebo generování ohlásí chybu." }));
  avail.before(adv);
  adv.append(avail);
  const oldHint = box.querySelector(":scope > p.hint");
  const rule = el("p", { class: "hint", id: "drill-rule" });
  if (oldHint) oldHint.replaceWith(rule); else box.append(rule);
  avail.addEventListener("change", () => { if (currentJob) renderDrillPlan(currentJob); });
  const md = document.querySelector('[data-tool-role="milldrill"]');
  if (md) md.addEventListener("change", () => { if (currentJob) renderDrillPlan(currentJob); });
}

// keep: drill diameters to keep checked (re-render after a library change), else selection / defaults
function renderDrills(j, reset, keep = null) {
  const sizes = j.drill_sizes || [];
  const hasDrillFile = jbBoards(j) ? jbBoards(j).some((b) => (jbFiles(b).drills || []).length) : !!(j.inputs || {}).drill;
  $("drill-box").classList.toggle("hidden", !sizes.length);
  $("drill-none").classList.toggle("hidden", !!sizes.length);
  if (!sizes.length) {
    $("drill-none").textContent = hasDrillFile
      ? "Soubor vrtání neobsahuje žádné díry nebo ho nelze přečíst – zkontroluj export vrtání (Excellon) z KiCadu."
      : "Po nahrání souboru vrtání se zde ukážou průměry děr.";
    $("drill-none").classList.toggle("bad", hasDrillFile);
    return;
  }
  drillBoxInit();
  const box = $("drill-avail");
  const sizeSig = sizes.map((x) => x.diameter).join(",");
  if (!reset && !keep && box.dataset.job === j.id && box.children.length) {
    if (box.dataset.sizes === sizeSig) { renderDrillPlan(j); return; }
    // hole sizes changed (another drill file / board): rebuild, keep what the user ticked
    const ticked = [...box.querySelectorAll("input:checked")].map((c) => Number(c.value));
    if (ticked.length) keep = ticked;
  }
  box.dataset.job = j.id;
  box.dataset.sizes = sizeSig;
  const libDrills = ((library && library.tools) || []).filter((t) => t.type === "drill");
  const cands = new Map();
  for (const t of libDrills) cands.set(+Number(t.diameter_mm).toFixed(3), t);
  const chosen = keep || (j.selection && j.selection.drills_available) || null;
  // sizes without a library drill (pcbcam then drills them with the role drill's parameters); milled
  // sizes only when already picked – ticking one changes nothing, they are milled anyway
  const millFrom = drillPlanCtx().threshold;
  for (const s of sizes) {
    const d = +s.diameter.toFixed(3);
    if (!cands.has(d) && (d < millFrom - 1e-9 || (chosen || []).some((x) => sameDiameter(x, d)))) cands.set(d, null);
  }
  const matching = libDrills.map((t) => t.diameter_mm).filter((d) => sizes.some((s) => sameDiameter(s.diameter, d)));
  const def = chosen || (matching.length ? matching : libDrills.map((t) => t.diameter_mm));
  box.replaceChildren(...[...cands.entries()].sort((a, b) => a[0] - b[0]).map(([d, t]) => {
    const cb = el("input", { type: "checkbox", value: String(d) });
    cb.checked = def.some((x) => sameDiameter(x, d));
    // read-only: the drilling parameters come from the drill's library card
    const params = t ? [t.spindle_rpm != null ? cwNum.format(t.spindle_rpm, { max: 0, unit: "ot/min" }) : "", t.feed_mm_min != null ? `posuv ${cwNum.format(t.feed_mm_min, { max: 1, unit: "mm/min" })}` : "",
      t.depth_mm != null ? `hloubka ${cwNum.format(t.depth_mm, { unit: "mm" })}` : ""].filter(Boolean).join(" · ") : "";
    return el("label", params ? { title: params } : {}, cb, ` ${tnoText(t)}${cwNum.format(Number(d), { unit: "mm" })} – `,
      el("span", { class: t ? "" : "miss", text: t ? t.name : "není v knihovně" }));
  }));
  // the advanced block opens by itself when the pick differs from the default (a library drill for a hole
  // size is unticked, or a size without a library drill is ticked) – the user sees why the plan says so
  const ticked = [...box.querySelectorAll("input:checked")].map((c) => Number(c.value));
  const custom = matching.some((d) => !ticked.some((x) => sameDiameter(x, d))) || ticked.some((x) => !libDrills.some((t) => sameDiameter(t.diameter_mm, x)));
  if (reset || keep === null) $("drill-adv").open = custom;
  renderDrillPlan(j);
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

document.querySelectorAll("#job-body input[type=file][data-role]").forEach((inp) => {
  inp.onchange = async () => {
    const f = inp.files[0];
    inp.value = ""; // picking the same file again (after an error / a change) must fire "change" again
    const id = currentJob && currentJob.id;
    if (!f || !id) return;
    const role = inp.dataset.role;
    const span = document.querySelector(`.in-state[data-state="${role}"]`);
    const slot = span.closest(".fileslot");
    const max = limitBytes(role === "gcode" ? "gcode" : "gerber");
    if (max && f.size > max) {
      span.textContent = `✗ ${f.name} má ${fmtSize(f.size)} – limit je ${fmtLimit(max)}.`;
      slot.classList.add("bad");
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
      span.textContent = "✗ " + jbUploadError(e);
      slot.classList.add("bad");
    }
  };
});

// ER-01: the result of "Vygenerovat G-code" right under the button (the banner is far above it).
// The container is created here so index.html needs no change; step = JB step key for a "Přejít" button.
function genMsg(text, kind, step) {
  let m = $("gen-msg");
  if (!m) {
    const btn = $("btn-generate");
    if (!btn) return;
    m = el("div", { id: "gen-msg", class: "msg", role: "alert" });
    (btn.closest(".genrow") || btn).after(m);
  }
  setMsg("gen-msg", text, kind);
  if (text && step && typeof jbGoStep === "function") {
    const n = typeof JB_STEP_KEYS !== "undefined" ? JB_STEP_KEYS.indexOf(step) + 1 : 0;
    m.append(" ", el("button", { type: "button", class: "btn sm", onclick: () => jbGoStep(step) }, n ? `Přejít na krok ${n}` : "Přejít"));
  }
}
let generateBusy = false;
$("btn-generate").onclick = async () => {
  const j = currentJob;
  if (!j || j.id !== selectedJobId || generateBusy) return;
  genMsg("");
  hideBanner("generate");
  const tools = {};
  document.querySelectorAll("[data-tool-role]").forEach((s) => { if (s.value) tools[s.dataset.toolRole] = s.value; });
  let drills = null;
  if (j.drill_sizes && j.drill_sizes.length) {
    drills = [...document.querySelectorAll("#drill-avail input:checked")].map((c) => Number(c.value));
    if (!drills.length) { genMsg("✗ Vyber aspoň jeden dostupný vrták.", "err", "tools"); return; }
  }
  const options = { m118_tool_messages: $("opt-m118").checked, auto_ext_out: $("opt-autoext").checked };
  generateBusy = true;
  try {
    // ER-05: a pending / failed layout save must not be ignored – generate only with the saved layout
    const le = typeof JB !== "undefined" && JB.layout && JB.jobId === j.id ? JB.layout : null;
    if (le && typeof le.flush === "function") {
      let ok, why = "";
      try { ok = await le.flush(); } catch (e) { ok = false; why = e.message; }
      if (j.id !== selectedJobId) return;
      if (ok === false) {
        why = why || (typeof le.lastError === "function" && le.lastError()) || "změny se nepodařilo uložit";
        genMsg(`Rozmístění není uložené (✗ ${why}) – oprav ho v kroku 3.`, "err", "layout");
        return;
      }
    }
    await api("POST", jobUrl(j.id, "/generate"), { tools, drills_available: drills, options });
    if (j.id === selectedJobId) genMsg("");
    loadJob(j.id);
  } catch (e) {
    if (j.id !== selectedJobId) return;
    genMsg(e.status ? `✗ Generování se nespustilo: ${e.message}`
      : "✗ Generování se nespustilo: web server neodpovídá. Nic se neuložilo – zkus to znovu za chvíli.", "err");
  } finally { generateBusy = false; }
};

$("btn-send").onclick = () => sendJob(null);
// output: index into job.outputs (multi-output / double-sided jobs) or null (single G-code)
async function sendJob(output) {
  const j = currentJob;
  if (!j || j.id !== selectedJobId) return;
  const id = j.id;
  $("btn-send").disabled = true;
  document.querySelectorAll(".js-send-output").forEach((b) => { b.disabled = true; });
  try {
    const r = await api("POST", jobUrl(id, "/send"), Number.isInteger(output) ? { output } : {});
    if (id === selectedJobId) {
      sendPending = true;
      setMsg("send-msg", `${r.remote}: nahrává se na SD… Po dokončení bude vybraný v Controlleru – úlohu spustíš tam, u stroje.`, "ok");
    }
    hideBanner("send");
  } catch (e) {
    if (id === selectedJobId) setMsg("send-msg", "✗ " + e.message, "err");
    showBanner("Odeslání: " + e.message, "alarm", "send");
  }
  if (id === selectedJobId) loadJob(id);
  refreshJobList();
}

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
// after an upload into a job with a placeholder name (JQ-07): no modal any more – the name derived from
// the files is used as is and the job header says so next to the rename pencil (renderJobNameAuto).
function maybeSuggestName(id) {
  if (currentJob && currentJob.id === id) renderJobNameAuto(currentJob);
}
function renderJobNameAuto(j) {
  const title = $("btn-rename") && $("btn-rename").parentElement;
  if (!title) return;
  let hint = $("job-name-auto");
  if (!hint) {
    hint = el("div", { class: "hint dh-name-auto hidden", id: "job-name-auto" });
    title.after(hint);
  }
  // name_auto is true from creation ("Deska") – the hint only makes sense once files gave the name
  const show = !!(j && j.name_auto && j.status !== "corrupt" && jbHasInputs(j));
  hint.classList.toggle("hidden", !show);
  if (show) {
    hint.replaceChildren(j.type === "pcb" ? "Pojmenováno podle souborů z KiCadu · " : "Pojmenováno podle nahraného souboru · ",
      el("button", { type: "button", class: "linkbtn", onclick: () => openNameDialog(j, "rename") }, "Přejmenovat"));
  }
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
    if (selectedJobId === j.id) { selectedJobId = null; currentJob = null; renderJob(); setHash("#jobs", true); }
    refreshJobList();
  } catch (e) {
    if (e.code === "job_not_found") return; // V8b-01: the job is gone – what the user wanted (jobGone tidies up)
    showBanner("Smazání: " + e.message, "alarm", "delete");
  }
};

// ---------------------------------------------------------------- tool library
const TYPE_LABELS = { vbit: "V-bit", endmill: "Fréza", drill: "Vrták" };
// tool type from the library ("endmill") or a G-code header ("Endmill", "End mill", "VBit", "Drill") -> Czech
function typeLabel(type) {
  const k = String(type || "").toLowerCase().replace(/[\s_-]+/g, "");
  return TYPE_LABELS[k] || String(type || "");
}
const ROLE_LABELS = { isolation: "izolace", outline: "obrys", milldrill: "frézované díry", drill: "vrtání" };
// "je výchozí pro …" (4th case): izolaci, obrys, frézované díry, vrtání (LH-02)
const ROLE_FOR = { isolation: "izolaci", outline: "obrys", milldrill: "frézované díry", drill: "vrtání" };
function rolesFor(list) {
  const roles = String(list || "").replace(/^\[|\]$/g, "").split(",").map((r) => r.trim().replace(/^['"]|['"]$/g, "")).filter(Boolean);
  const cz = roles.map((r) => ROLE_FOR[r] || ROLE_LABELS[r] || r);
  return cz.length > 1 ? cz.slice(0, -1).join(", ") + " a " + cz[cz.length - 1] : cz[0] || "";
}
const FIELD_LABELS = {
  id: "ID", name: "Název", type: "Typ", number: "Číslo T", diameter_mm: "Průměr", spindle_rpm: "Otáčky",
  feed_mm_min: "Posuv", plunge_mm_min: "Zanoření", stepdown_mm: "Krok do hloubky", depth_mm: "Hloubka",
  angle_deg: "Úhel V-bitu", notes: "Poznámka", wear_limit_m: "Limit opotřebení",
};
const NUM_FIELDS = ["diameter_mm", "spindle_rpm", "feed_mm_min", "plunge_mm_min", "stepdown_mm", "depth_mm", "angle_deg", "wear_limit_m"];
let editingTool = null;
let libHasNumber = false; // backend sends tools[].number (T number used in the G-code)

// Server messages may still be English with internal field names -> Czech.
function translateLibError(msg) {
  let m = String(msg || "");
  // "Tool 'vbit-0.2' is the default for ['isolation']; change the defaults first" (pcbcam ToolLibrary.remove)
  const dm = /^Tool ['"]?([^'"\s]+)['"]? is the default for \[([^\]]*)\]; change the defaults first\.?$/.exec(m.trim());
  if (dm) {
    return `${toolLibLabel(dm[1])} je výchozí pro ${rolesFor(dm[2]) || "některou roli"} – nejdřív nastav jiný výchozí nástroj (tlačítko ✓ u jeho řádku nebo karta „Výchozí nástroje rolí“).`;
  }
  const RULES = [
    [/^Tool ('[^']*'|"[^"]*"|\?): /, "Nástroj $1: "],
    [/Invalid tool id (\S+) \(use lowercase letters, digits, '\.', '_', '-'\)/, "Neplatné ID $1 (jen malá písmena, číslice, '.', '_', '-')"],
    [/Tool id (\S+) already exists/, "Nástroj s ID $1 už existuje"],
    [/Unknown tool id (\S+)/, "Neznámý nástroj $1"],
    [/Duplicate tool id (\S+)/, "Duplicitní ID nástroje $1"],
    [/is the default for (.+); change the defaults first/, (_, r) => `je výchozí pro ${rolesFor(r) || r} – nejdřív změň výchozí nástroje`],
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

// "T1 V-bit 0.2 mm" for a tool id (falls back to the id)
function toolLibLabel(id) {
  const t = library && Array.isArray(library.tools) ? library.tools.find((x) => x.id === id) : null;
  if (!t) return `Nástroj ${id}`;
  return `${Number.isInteger(t.number) ? `T${t.number} ` : ""}${t.name || id}`;
}
async function loadLibrary() {
  try { library = await api("GET", "/api/library"); } catch (e) { showBanner("Knihovna nástrojů: " + e.message, "alarm", "library"); return; }
  hideBanner("library");
  renderLibrary();
}
// unit: shown only in the card layout (≤ 960 px, N-05) – real text, so it is also in the page text / for screen readers
// KA-01: numbers in cs-CZ (decimal comma, "13 000", "−0,1"); max = fraction digits
function cell(v, cls = "num", unit = "", max = 3) {
  if (v === null || v === undefined || v === "") return el("td", { class: cls }, el("span", { class: "muted-dash", text: "–" }));
  const txt = typeof v === "number" ? cwNum.format(v, { max }) : String(v);
  return unit ? el("td", { class: cls }, txt, el("span", { class: "u", text: "\u00a0" + unit })) : el("td", { class: cls, text: txt });
}
// LH-06: "Výchozí pro …" right on the tool row – saved at once (PUT /api/library/defaults {role: id}),
// "✓ …" / "✗ …" appears under the tool name. Only roles the tool type may take (library.roles = pcbcam ROLES).
let rowFlash = null; // {id, text, kind}
let rowFlashTimer = null;
function rolesForType(type) {
  return Object.entries((library && library.roles) || {}).filter(([, types]) => types.includes(type)).map(([r]) => r);
}
function closeRoleMenus(except) {
  document.querySelectorAll("details.rowmenu[open]").forEach((d) => { if (d !== except) d.open = false; });
}
function roleMenu(t, current) {
  const allowed = rolesForType(t.type);
  if (!allowed.length) return [];
  const label = `${Number.isInteger(t.number) ? `T${t.number} ` : ""}${t.name}`;
  const menu = el("details", { class: "rowmenu" },
    el("summary", { class: "btn sm ghost icon-btn", title: "Nastavit jako výchozí pro …", "aria-label": `Nastavit ${label} jako výchozí pro …` }, icon("check")),
    el("div", { class: "rowmenu-pop", role: "group", "aria-label": `Výchozí pro – ${label}` },
      el("div", { class: "rowmenu-h", text: "Výchozí pro" }),
      ...allowed.map((r) => {
        const on = current.includes(r);
        return el("button", { type: "button", class: "btn sm ghost" + (on ? " on" : ""), "aria-pressed": String(on),
          title: on ? `Už je výchozí pro ${ROLE_FOR[r] || r} – jiný nástroj nastavíš u jeho řádku` : `Předvybírat ${label} pro ${ROLE_FOR[r] || r} v nových jobech`,
          onclick: (e) => { e.currentTarget.closest("details").open = false; if (!on) setRoleDefault(r, t.id); } },
        on ? `✓ ${ROLE_LABELS[r] || r}` : (ROLE_LABELS[r] || r));
      })));
  menu.addEventListener("toggle", () => {
    if (!menu.open) return;
    closeRoleMenus(menu);
    // fixed position: the table wrapper scrolls (overflow) and would clip the menu of the last rows
    const pop = menu.querySelector(".rowmenu-pop"), r = menu.querySelector("summary").getBoundingClientRect();
    const below = r.bottom + 4 + pop.offsetHeight <= window.innerHeight;
    pop.style.top = `${below ? r.bottom + 4 : Math.max(8, r.top - 4 - pop.offsetHeight)}px`;
    pop.style.left = `${Math.max(8, r.right - pop.offsetWidth)}px`;
  });
  return [menu];
}
document.addEventListener("click", (e) => { if (!e.target.closest || !e.target.closest("details.rowmenu")) closeRoleMenus(null); });
window.addEventListener("scroll", () => closeRoleMenus(null), { capture: true, passive: true });
window.addEventListener("resize", () => closeRoleMenus(null));
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  const open = document.querySelector("details.rowmenu[open]");
  if (open) { open.open = false; open.querySelector("summary").focus(); }
});
function flashRow(id, text, kind) {
  rowFlash = { id, text, kind };
  clearTimeout(rowFlashTimer);
  rowFlashTimer = setTimeout(() => { rowFlash = null; document.querySelectorAll("#lib-table .rowmsg").forEach((n) => n.remove()); }, kind === "err" ? 8000 : 4000);
}
// save one role default at once; the message goes to the row ("row") or to the defaults card ("card")
async function setRoleDefault(role, id, where = "row") {
  const roleTxt = ROLE_FOR[role] || role;
  try {
    library = await api("PUT", "/api/library/defaults", { [role]: id || null });
    hideBanner("library-del");
    const txt = id ? `✓ Uloženo: ${toolLibLabel(id)} je výchozí pro ${roleTxt}` : `✓ Uloženo: pro ${roleTxt} není výchozí nástroj`;
    if (where === "row" && id) { flashRow(id, `✓ Uloženo – výchozí pro ${roleTxt}`, "ok"); setMsg("defaults-msg", ""); }
    else setMsg("defaults-msg", txt, "ok");
    renderLibrary();
    return true;
  } catch (e) {
    const txt = "✗ Neuloženo: " + translateLibError(e.message);
    if (where === "row" && id) flashRow(id, txt, "err"); else setMsg("defaults-msg", txt, "err");
    loadLibrary();
    return false;
  }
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
      ...(libHasNumber ? [el("td", { class: "c-tno" }, Number.isInteger(t.number) ? el("span", { class: "tno", text: `T${t.number}` }) : el("span", { class: "muted-dash", text: "–" }))] : []),
      el("td", { class: "mono id", text: t.id }),
      el("td", { class: "nm" }, el("b", { text: t.name }),
        ...(roles.length ? [el("div", { class: "rolechips", title: "výchozí pro role" },
          ...roles.map((r) => el("span", { class: "chip plain info", text: ROLE_LABELS[r] || r })))] : []),
        ...(rowFlash && rowFlash.id === t.id ? [el("div", { class: `msg rowmsg ${rowFlash.kind}`, role: "status", text: rowFlash.text })] : [])),
      el("td", { class: "c-type" }, el("span", { class: "typeic " + t.type }, el("i"), `${TYPE_LABELS[t.type] || t.type}${t.angle_deg ? ` ${cwNum.format(t.angle_deg, { max: 1 })}°` : ""}`)),
      cell(t.diameter_mm, "num c-meta c-dia", "mm"), cell(t.spindle_rpm, "num hide-sm c-meta c-rpm", "ot/min", 0), cell(t.feed_mm_min, "num hide-sm c-meta c-feed", "mm/min", 1),
      cell(t.plunge_mm_min, "num hide-sm hide-md", "", 1), cell(t.stepdown_mm, "num hide-sm hide-md c-meta c-step", "mm"), cell(t.depth_mm, "num hide-sm c-meta c-depth", "mm"),
      el("td", { class: "c-wear" }, libWearNode(t)), // LH-04
      el("td", { class: "c-act" }, el("div", { class: "rowact" },
        ...roleMenu(t, roles),
        el("button", { type: "button", class: "btn sm ghost icon-btn", title: "Upravit", "aria-label": `Upravit nástroj ${t.name}`, onclick: () => editTool(t) }, icon("edit")),
        el("button", { type: "button", class: "btn sm ghost icon-btn danger", title: "Smazat", "aria-label": `Smazat nástroj ${t.name}`, onclick: () => removeTool(t) }, icon("trash")))));
  }));
  document.querySelectorAll("[data-default-role]").forEach((s) => fillToolSelect(s, s.dataset.defaultRole, defaults[s.dataset.defaultRole]));
  if (!editingTool) toolAutoFill(); // LH-05: next free T number / similar tool may have changed
  refreshJobFormFromLibrary();
}
// ---------------------------------------------------------------- tool form
// LH-05: adding = type + diameter; ID, name, T number and the cutting parameters are generated / taken over from
// the most similar tool of the same type and stay editable under "Pokročilé". Editing shows every field.
// KA-10: no native validation bubbles (novalidate) – Czech message under the field (aria-invalid,
// aria-describedby), same limits as pcbcam/tool_library.py (validate_tool).
const TOOL_ID_RE = /^[a-z0-9][a-z0-9._-]*$/;          // = pcbcam ID_RE
const TOOL_ID_MAX = 40, TOOL_NAME_MAX = 60;
const TOOL_FORBIDDEN = ["(", ")", "|", ";", "\t", "\r", "\n"];
const TOOL_REQUIRED = new Set(["id", "name", "diameter_mm", "spindle_rpm", "feed_mm_min"]);
const TOOL_PARAMS = ["spindle_rpm", "feed_mm_min", "plunge_mm_min", "stepdown_mm", "depth_mm", "angle_deg", "wear_limit_m"];
const TOOL_AUTO = ["id", "name", "number", ...TOOL_PARAMS];
const TOOL_ORDER = ["type", "diameter_mm", "id", "name", "number", ...TOOL_PARAMS, "notes"];
// pcbcam DEFAULT_TOOLS – used when the library has no tool of the chosen type yet
const TOOL_SEED = {
  vbit: { spindle_rpm: 13000, feed_mm_min: 600, depth_mm: -0.1, angle_deg: 30 },
  endmill: { spindle_rpm: 13000, feed_mm_min: 150, stepdown_mm: 150, depth_mm: -1.7 },
  drill: { spindle_rpm: 13000, feed_mm_min: 100, depth_mm: -2 },
};
const TF = {};           // field name -> {wrap, inp, err}
let toolFormAdv = null;  // <details> "Pokročilé"
let savedRowId = null;   // row highlighted for a moment after saving
let savedRowTimer = null;

function initToolForm() {
  const f = $("tool-form");
  f.noValidate = true;
  f.setAttribute("autocomplete", "off"); // no stale values restored by the browser after a reload
  f.querySelectorAll("label.f").forEach((lab) => {
    const inp = lab.querySelector("input, select");
    if (!inp || !inp.name) return;
    const name = inp.name;
    const text = [...lab.childNodes].filter((n) => n.nodeType === Node.TEXT_NODE).map((n) => n.textContent).join(" ").trim();
    const wrap = el("div", { class: lab.className + " fld" });
    if (lab.id) { const id = lab.id; lab.removeAttribute("id"); wrap.id = id; }
    inp.id = "tf-" + name;
    inp.removeAttribute("required"); inp.removeAttribute("pattern");
    if (TOOL_REQUIRED.has(name)) inp.setAttribute("aria-required", "true");
    const err = el("p", { class: "f-err", id: `tf-${name}-err` });
    err.hidden = true;
    lab.replaceWith(wrap);
    wrap.append(el("label", { for: inp.id, text }), inp, err);
    TF[name] = { wrap, inp, err };
  });
  const grid = el("div", { class: "form-grid" });
  for (const n of ["id", "name", "number", ...TOOL_PARAMS, "notes"]) if (TF[n]) grid.append(TF[n].wrap);
  toolFormAdv = el("details", { class: "full tf-adv" },
    el("summary", {}, "Pokročilé", el("span", { class: "tf-adv-what", text: " – ID, název, číslo T, otáčky, posuv, hloubka …" })), grid);
  f.prepend(TF.type.wrap, TF.diameter_mm.wrap, el("p", { class: "full hint tf-src", id: "tf-src", "aria-live": "polite" }), toolFormAdv);
  f.addEventListener("input", (e) => {
    const inp = e.target;
    if (!inp || !TF[inp.name]) return;
    if (inp.name !== "type" && inp.name !== "diameter_mm" && e.isTrusted) delete inp.dataset.auto; // the user's own value is never overwritten
    toolAutoFill(); // add mode only: the other auto fields and the "Uloží se jako …" line
    if (inp.getAttribute("aria-invalid") === "true") checkToolField(inp.name);
    toolFixMsgUpdate();
  });
  f.addEventListener("change", (e) => { if (e.target && e.target.name === "type") toolAutoFill(); toolFixMsgUpdate(); });
  // V5-04: leaving a red field re-checks it (the input handler already re-checks while typing)
  f.addEventListener("focusout", (e) => {
    const inp = e.target;
    if (!inp || !TF[inp.name] || inp.getAttribute("aria-invalid") !== "true") return;
    checkToolField(inp.name);
    toolFixMsgUpdate();
  });
}
// the form-level "✗ Oprav …" message disappears once every red field is fixed, otherwise shows the current count
function toolFixMsgUpdate() {
  if (!$("tool-form-msg").textContent.startsWith(TOOL_FIX_MSG)) return;
  const n = Object.keys(TF).filter((k) => TF[k].inp.getAttribute("aria-invalid") === "true").length;
  if (!n) { setMsg("tool-form-msg", ""); return; }
  setMsg("tool-form-msg", toolFixMsgText(n), "err");
}
const TOOL_FIX_MSG = "✗ Oprav červeně označen";
function toolFixMsgText(n) { return n === 1 ? `${TOOL_FIX_MSG}é pole.` : `${TOOL_FIX_MSG}á pole (${n}).`; }

function toolFieldError(name, v) {
  const f = $("tool-form");
  if (name === "id") {
    if (!v) return "Vyplň ID (např. drill-0.9).";
    if (v.length > TOOL_ID_MAX) return `Nejvýš ${TOOL_ID_MAX} znaků (teď ${v.length}).`;
    if (!TOOL_ID_RE.test(v)) return "Jen malá písmena bez diakritiky, číslice a znaky . _ - (začíná písmenem nebo číslicí), např. drill-0.9.";
    if (!editingTool && library && library.tools.some((t) => t.id === v)) return `Toto ID už má ${toolLibLabel(v)}.`;
    return null;
  }
  if (name === "name") {
    if (!v) return "Vyplň název (např. Vrták 0,9 mm).";
    if (v.length > TOOL_NAME_MAX) return `Nejvýš ${TOOL_NAME_MAX} znaků (teď ${v.length}).`;
    const bad = TOOL_FORBIDDEN.filter((c) => v.includes(c)).map((c) => c === "\t" ? "tabulátor" : c);
    if (bad.length) return `Název nesmí obsahovat ${bad.join(" ")} – rozbilo by to komentáře v G-code.`;
    return null;
  }
  if (name === "number") {
    if (!v) return null; // the server assigns the first free number
    if (!/^\d{1,2}$/.test(v) || +v < 1 || +v > 99) return "Číslo T musí být celé číslo 1–99.";
    const clash = library && library.tools.find((t) => t.number === +v && t.id !== editingTool);
    return clash ? `T${v} už má ${clash.name} (${clash.id}).` : null;
  }
  if (!NUM_FIELDS.includes(name)) return null;
  if (v === "") return TOOL_REQUIRED.has(name) ? "Povinné pole." : null;
  const n = cwNum.parse(v);
  if (!Number.isFinite(n)) return "Zadej číslo, např. 0,6 (čárka i tečka platí).";
  switch (name) {
    case "diameter_mm": return n > 0 && n <= 10 ? null : "Průměr musí být větší než 0 a nejvýš 10 mm.";
    case "spindle_rpm": return n > 0 && n <= 20000 ? null : "Otáčky musí být větší než 0 a nejvýš 20 000 ot/min (Carvera Air má max. 13 000).";
    case "feed_mm_min": return n > 0 && n <= 5000 ? null : "Posuv musí být větší než 0 a nejvýš 5 000 mm/min.";
    case "plunge_mm_min": return n > 0 && n <= 5000 ? null : "Zanoření musí být větší než 0 a nejvýš 5 000 mm/min.";
    case "stepdown_mm": return n > 0 ? null : "Krok do hloubky musí být větší než 0 mm.";
    case "depth_mm":
      if (n >= -5 && n < 0) return null;
      return n > 0 && n <= 5 ? `Hloubka se zadává záporně (pod povrch): ${cwNum.format(-n)} místo ${cwNum.format(n)}.`
        : "Hloubka musí být záporná (pod povrch) a nejvýš 5 mm hluboko, tj. −5 až −0,001.";
    case "angle_deg": return n > 0 && n < 180 ? null : "Úhel musí být větší než 0 a menší než 180°.";
    case "wear_limit_m": return n > 0 && n <= 100000 ? null : "Limit musí být větší než 0 a nejvýš 100 000 m.";
  }
  return null;
}
function setToolFieldError(name, msg) {
  const r = TF[name];
  if (!r) return;
  if (msg) {
    r.inp.setAttribute("aria-invalid", "true");
    r.inp.setAttribute("aria-describedby", r.err.id);
    r.err.textContent = msg; r.err.hidden = false;
  } else {
    r.inp.removeAttribute("aria-invalid");
    r.inp.removeAttribute("aria-describedby");
    r.err.textContent = ""; r.err.hidden = true;
  }
}
function toolFieldActive(name) {
  const r = TF[name];
  return r && !r.inp.disabled && !r.wrap.classList.contains("hidden");
}
function checkToolField(name) {
  const msg = toolFieldActive(name) ? toolFieldError(name, TF[name].inp.value.trim()) : null;
  setToolFieldError(name, msg);
  return msg;
}
function clearToolErrors() { for (const n of Object.keys(TF)) setToolFieldError(n, null); }

// the most similar tool of the same type: closest diameter, then a role default, then the lower T number
function similarTool(type, dia) {
  if (!library || !Array.isArray(library.tools)) return null;
  const defs = new Set(Object.values(library.defaults || {}));
  const same = library.tools.filter((t) => t.type === type && typeof t.diameter_mm === "number");
  const key = (t) => [Number.isFinite(dia) ? Math.abs(t.diameter_mm - dia) : 0, defs.has(t.id) ? 0 : 1, Number.isInteger(t.number) ? t.number : 999];
  same.sort((a, b) => { const ka = key(a), kb = key(b); for (let i = 0; i < 3; i++) if (ka[i] !== kb[i]) return ka[i] - kb[i]; return 0; });
  return same[0] || null;
}
function freeToolNumber() {
  const used = new Set(((library && library.tools) || []).map((t) => t.number));
  for (let n = 1; n <= 99; n++) if (!used.has(n)) return n;
  return null;
}
function uniqueToolId(base) {
  const ids = new Set(((library && library.tools) || []).map((t) => t.id));
  base = base.slice(0, TOOL_ID_MAX);
  if (!ids.has(base)) return base;
  for (let i = 2; i < 100; i++) {
    const s = `-${i}`, id = base.slice(0, TOOL_ID_MAX - s.length) + s;
    if (!ids.has(id)) return id;
  }
  return "";
}
// add mode: fill every field the user has not typed into (data-auto) from type + diameter
function toolAutoFill() {
  const f = $("tool-form");
  if (editingTool || !TF.type) return;
  const type = f.elements.type.value;
  const dia = cwNum.parse(f.elements.diameter_mm.value);
  const okDia = Number.isFinite(dia) && dia > 0 && dia <= 10;
  const ref = similarTool(type, okDia ? dia : NaN);
  const seed = TOOL_SEED[type] || {};
  const put = (name, v) => {
    const inp = f.elements[name];
    if (!inp || inp.disabled || inp.dataset.auto !== "1") return false;
    inp.value = v;
    if (inp.getAttribute("aria-invalid") === "true") checkToolField(name);
    return true;
  };
  TF.angle_deg.wrap.classList.toggle("hidden", type !== "vbit" && TF.angle_deg.inp.dataset.auto === "1");
  let fromRef = false;
  for (const k of TOOL_PARAMS) {
    let v = ref ? ref[k] : seed[k];
    if (k === "angle_deg" && type !== "vbit") v = null;
    if (put(k, cwNum.input(v ?? null)) && ref && v !== null && v !== undefined) fromRef = true;
  }
  const angle = type === "vbit" ? cwNum.parse(f.elements.angle_deg.value) : NaN;
  const diaTxt = okDia ? String(+dia.toFixed(3)) : "";
  put("id", okDia ? uniqueToolId(`${type}-${diaTxt}`) : "");
  put("name", okDia ? `${TYPE_LABELS[type] || type}${Number.isFinite(angle) ? ` ${cwNum.format(angle, { max: 1 })}°` : ""} ${cwNum.format(dia)} mm` : "");
  if (libHasNumber) put("number", String(freeToolNumber() ?? ""));
  // what will be saved, so "Pokročilé" can stay closed
  const src = $("tf-src");
  if (!okDia) { src.textContent = "Zadej průměr – ID, název, číslo T a parametry se doplní samy."; return; }
  const num = f.elements.number.value.trim(), id = f.elements.id.value.trim(), name = f.elements.name.value.trim();
  const who = `${num && libHasNumber ? `T${num} · ` : ""}${name || "?"} (${id || "?"})`;
  src.textContent = `Uloží se jako ${who}, ${fromRef ? `parametry podle ${toolLibLabel(ref.id)}` : "výchozí parametry pro tento typ"}. Změnit jde v Pokročilé.`;
}
function markEditingRow() {
  document.querySelectorAll("#lib-table tr").forEach((tr) => tr.classList.toggle("editing", tr.dataset.id === editingTool || tr.dataset.id === savedRowId));
}
function flashSavedRow(id) {
  savedRowId = id;
  clearTimeout(savedRowTimer);
  markEditingRow();
  const tr = [...document.querySelectorAll("#lib-table tr")].find((x) => x.dataset.id === id);
  if (tr) tr.scrollIntoView({ behavior: "smooth", block: "nearest" });
  savedRowTimer = setTimeout(() => { savedRowId = null; markEditingRow(); }, 3000);
}
function setToolFormMode(edit) {
  const f = $("tool-form");
  f.classList.toggle("tf-edit", edit);
  toolFormAdv.open = edit;
  $("tool-save").textContent = edit ? "Uložit" : "Přidat";
  $("tool-cancel").textContent = edit ? "Zrušit úpravu" : "Vymazat";
  if (edit) { $("tf-src").textContent = ""; TF.angle_deg.wrap.classList.remove("hidden"); }
}
function editTool(t) {
  editingTool = t.id;
  clearPrefill(); clearToolErrors();
  const f = $("tool-form");
  for (const inp of f.elements) {
    if (!inp.name) continue;
    inp.value = NUM_FIELDS.includes(inp.name) ? cwNum.input(t[inp.name]) : (t[inp.name] ?? "");
    delete inp.dataset.auto;
  }
  f.elements.id.disabled = true;
  setToolFormMode(true);
  $("tool-form-title").textContent = `Upravit nástroj ${t.id}`;
  setMsg("tool-form-msg", "");
  markEditingRow();
  f.scrollIntoView({ behavior: "smooth", block: "nearest" });
  f.elements.name.focus({ preventScroll: true });
}
function clearPrefill() {
  document.querySelectorAll("#tool-form .prefill").forEach((n) => n.classList.remove("prefill"));
}
// LH-04: Nástroje -> edit form of tool `id`, focus on one field (Historie "Nastavit limit"). Not saved.
async function openToolField(id, field) {
  showView("library", { push: true });
  await loadLibrary();
  const t = library && Array.isArray(library.tools) ? library.tools.find((x) => x.id === id) : null;
  if (!t) return;
  editTool(t);
  const inp = $("tool-form").elements[field];
  if (!inp) return;
  if (toolFormAdv && toolFormAdv.contains(inp)) toolFormAdv.open = true;
  inp.focus({ preventScroll: true });
  (inp.closest(".fld") || inp).scrollIntoView({ behavior: "smooth", block: "center" });
}
// LH-04: wear of each tool number over all time (Historie, stats.js) – column "Opotřebení" in Nástroje and
// the "Blíží se výměna" line on Stav. Only information; nothing here changes a tool or the machine.
let libWear = null; // {T number: stats tool}
function wearPage() { const hp = window.CW_PAGES && window.CW_PAGES.historie; return hp && typeof hp.toolWear === "function" ? hp : null; }
function libWearNode(t) {
  const hp = wearPage();
  if (!hp || typeof hp.wearCell !== "function" || !libWear) return el("span", { class: "muted-dash", text: "–" });
  return hp.wearCell(Number.isInteger(t.number) ? libWear[t.number] : undefined);
}
async function loadLibWear() {
  const hp = wearPage();
  if (!hp) return;
  try { libWear = await hp.toolWear(); renderLibrary(); } catch (e) { /* the column stays "–" */ }
}
async function loadWearSoon() {
  const box = $("wear-soon"), hp = wearPage();
  if (!box || !hp) return;
  let wear;
  try { wear = await hp.toolWear(); } catch (e) { box.classList.add("hidden"); return; }
  if (!library) { try { library = await api("GET", "/api/library"); } catch (e) { /* names only */ } }
  const byNo = new Map(((library && library.tools) || []).filter((t) => Number.isInteger(t.number)).map((t) => [t.number, t]));
  const soon = Object.values(wear || {}).filter((t) => t && Number.isInteger(t.number) && typeof t.wear_pct === "number" && t.wear_pct >= 80)
    .sort((a, b) => b.wear_pct - a.wear_pct);
  box.classList.toggle("hidden", !soon.length);
  if (!soon.length) { box.replaceChildren(); return; }
  box.replaceChildren(el("b", { text: "Blíží se výměna: " }),
    ...soon.flatMap((t, i) => {
      const lt = byNo.get(t.number);
      const pct = Math.round(t.wear_pct);
      return [i ? ", " : "", `T${t.number}${lt ? " " + lt.name : ""} (${pct} %${pct >= 100 ? " – za limitem" : ""})`];
    }),
    " · ", el("a", { href: "#historie", text: "Historie ›" }));
}
// Nástroje -> edit (or add) form filled with values from another page (Kalkulačka V-bitu). Not saved.
async function openToolEditor(id, values, source = "Kalkulačky V-bitu") {
  showView("library", { push: true });
  await loadLibrary();
  const f = $("tool-form");
  const t = id && library && Array.isArray(library.tools) ? library.tools.find((x) => x.id === id) : null;
  if (t) editTool(t);
  else {
    $("btn-add-tool").onclick();
    if (values && values.type) { f.elements.type.value = values.type; toolAutoFill(); }
  }
  clearPrefill();
  const changed = [];
  let inAdv = false;
  for (const [k, v] of Object.entries(values || {})) {
    const inp = f.elements[k];
    if (!inp || inp.disabled || v === null || v === undefined || k === "id" || k === "number") continue;
    const isNum = NUM_FIELDS.includes(k) && typeof v === "number";
    const same = isNum ? cwNum.parse(inp.value) === v : String(inp.value) === String(v);
    delete inp.dataset.auto;
    if (!same) {
      inp.value = isNum ? cwNum.input(v) : String(v);
      const wrap = inp.closest(".fld");
      (wrap || inp).classList.add("prefill");
      if (wrap) wrap.classList.remove("hidden");
      if (toolFormAdv.contains(inp)) inAdv = true;
      changed.push(FIELD_LABELS[k] || k);
    }
  }
  if (!t) {
    // new tool: suggest an id / name the user can still change
    if (values && values.suggest_id && !(library.tools || []).some((x) => x.id === values.suggest_id)) { f.elements.id.value = values.suggest_id; delete f.elements.id.dataset.auto; }
    if (values && values.suggest_name) { f.elements.name.value = values.suggest_name; delete f.elements.name.dataset.auto; }
    toolAutoFill();
    if (inAdv) toolFormAdv.open = true;
  }
  setMsg("tool-form-msg", changed.length
    ? `Předvyplněno z ${source}: ${changed.join(", ")}. Zkontroluj a klikni na ${t ? "Uložit" : "Přidat"} – zatím nic není uložené.`
    : `Hodnoty z ${source} už ve formuláři jsou – není co měnit.`);
  f.scrollIntoView({ behavior: "smooth", block: "start" });
  $("tool-save").focus({ preventScroll: true });
}
function resetToolForm() {
  editingTool = null;
  clearPrefill(); clearToolErrors();
  const f = $("tool-form");
  f.reset(); f.elements.id.disabled = false;
  for (const n of TOOL_AUTO) if (f.elements[n]) f.elements[n].dataset.auto = "1";
  setToolFormMode(false);
  $("tool-form-title").textContent = "Přidat nástroj";
  markEditingRow();
  toolAutoFill();
}
initToolForm();
resetToolForm();
$("tool-cancel").onclick = () => { resetToolForm(); setMsg("tool-form-msg", ""); };
$("btn-add-tool").onclick = () => {
  resetToolForm(); setMsg("tool-form-msg", "");
  const f = $("tool-form");
  f.scrollIntoView({ behavior: "smooth", block: "nearest" });
  f.elements.type.focus({ preventScroll: true });
};
// KA-01: number fields accept "0,2" and "0.2"; after leaving the field the value is shown the Czech way
$("tool-form").addEventListener("focusout", (e) => {
  const inp = e.target;
  if (!inp || !NUM_FIELDS.includes(inp.name)) return;
  const n = cwNum.parse(inp.value);
  if (Number.isFinite(n)) inp.value = cwNum.input(n);
});
// LH-06 (b): right after adding – "Použít jako výchozí pro izolaci" (roles the type may take, not set yet to it)
function offerRoleDefaults(id) {
  const t = library && library.tools.find((x) => x.id === id);
  if (!t) return;
  const defs = library.defaults || {};
  const roles = rolesForType(t.type).filter((r) => defs[r] !== id);
  if (!roles.length) return;
  $("tool-form-msg").append(el("span", { class: "btnrow tf-offer" }, el("span", { class: "hint", text: "Použít jako výchozí pro:" }),
    ...roles.map((r) => el("button", { type: "button", class: "btn sm", onclick: async (e) => {
      const b = e.currentTarget;
      b.disabled = true;
      if (await setRoleDefault(r, id)) b.replaceWith(el("span", { class: "hint", text: `✓ ${ROLE_LABELS[r] || r}` }));
      else b.disabled = false;
    } }, ROLE_FOR[r] || r))));
}
// server message -> the field it is about ("hloubka (depth_mm) …", "Neplatné ID …", "Číslo nástroje T5 už má …")
function toolErrorField(raw) {
  const m = /\((\w+)\)/.exec(raw);
  if (m && TF[m[1]]) return m[1];
  if (/^Neplatné ID|Tool id .* already exists|Duplicate tool id/.test(raw)) return "id";
  if (/^Číslo nástroje T\d+ už má/.test(raw)) return "number";
  return null;
}
$("tool-form").onsubmit = async (e) => {
  e.preventDefault();
  const f = $("tool-form");
  const data = {};
  const bad = [];
  // V5-03: add mode – auto fields (data-auto, not typed by the user) are recomputed first; while the
  // diameter is invalid they are empty only because of it, so they are not user errors (not red, not counted)
  if (!editingTool) toolAutoFill();
  const diaBad = !editingTool && toolFieldActive("diameter_mm") && toolFieldError("diameter_mm", TF.diameter_mm.inp.value.trim());
  for (const name of TOOL_ORDER) {
    if (!toolFieldActive(name)) continue;
    const v = TF[name].inp.value.trim();
    if (diaBad && name !== "diameter_mm" && TF[name].inp.dataset.auto === "1") { setToolFieldError(name, null); continue; }
    if (checkToolField(name)) { bad.push(name); continue; }
    if (name === "number") { if (v !== "") data.number = +v; }
    else if (NUM_FIELDS.includes(name)) {
      if (v === "") { if (editingTool) data[name] = null; continue; }
      data[name] = cwNum.parse(v);
    } else data[name] = v;
  }
  if (bad.length) {
    const first = TF[bad[0]].inp;
    // the count must match what the user sees: an error inside the collapsed "Pokročilé" opens it
    if (bad.some((n) => toolFormAdv.contains(TF[n].inp))) toolFormAdv.open = true;
    setMsg("tool-form-msg", toolFixMsgText(bad.length), "err");
    first.focus();
    return;
  }
  const wasEdit = editingTool;
  const savedId = editingTool || data.id;
  try {
    library = wasEdit ? await api("PUT", `/api/library/tools/${encodeURIComponent(wasEdit)}`, data)
      : await api("POST", "/api/library/tools", data);
    resetToolForm(); renderLibrary();
    setMsg("tool-form-msg", wasEdit ? `✓ Uloženo: ${toolLibLabel(savedId)}` : `✓ Přidáno: ${toolLibLabel(savedId)}`, "ok");
    if (!wasEdit) offerRoleDefaults(savedId);
    flashSavedRow(savedId);
  } catch (err) {
    const raw = String(err.message || "");
    const field = toolErrorField(raw);
    const msg = translateLibError(raw);
    if (field && toolFieldActive(field)) {
      setToolFieldError(field, msg);
      if (toolFormAdv.contains(TF[field].inp)) toolFormAdv.open = true;
      TF[field].inp.focus();
    }
    setMsg("tool-form-msg", "✗ " + msg, "err");
    loadLibrary(); // the table must show what is really stored
  }
};
async function removeTool(t) {
  // N-10: a default tool cannot be deleted – say why right away instead of after the confirm dialog
  const defRoles = Object.entries((library && library.defaults) || {}).filter(([, id]) => id === t.id).map(([r]) => r);
  if (defRoles.length) {
    showBanner(`Nástroj nejde smazat: ${toolLibLabel(t.id)} je výchozí pro ${rolesFor(defRoles.join(","))} – nejdřív nastav jiný výchozí nástroj (tlačítko ✓ u jeho řádku nebo karta „Výchozí nástroje rolí“).`, "alarm", "library-del");
    $("banner").scrollIntoView({ behavior: "smooth", block: "nearest" });
    return;
  }
  if (!confirm(`Smazat nástroj ${t.name} (${t.id}) z knihovny?`)) return;
  try { library = await api("DELETE", `/api/library/tools/${encodeURIComponent(t.id)}`, {}); hideBanner("library", "library-del"); renderLibrary(); }
  catch (e) {
    // own tag: the reload below hides only "library" (load errors), this message must stay visible
    showBanner("Nástroj nejde smazat: " + translateLibError(e.message), "alarm", "library-del");
    $("banner").scrollIntoView({ behavior: "smooth", block: "nearest" });
    loadLibrary();
  }
}
// LH-06: the overview card saves each select right away (no separate "Uložit výchozí")
$("btn-save-defaults").closest(".btnrow").remove();
$("lib-defaults").before(el("p", { class: "hint lib-defaults-hint",
  text: "Co se předvybere v každém novém jobu (v jobu jde vždy změnit). Ukládá se hned – totéž jde u nástroje tlačítkem ✓ v řádku." }));
document.querySelectorAll("[data-default-role]").forEach((s) => {
  s.addEventListener("change", () => { setRoleDefault(s.dataset.defaultRole, s.value || null, "card"); });
});

// ---------------------------------------------------------------- client diagnostics (sent with bug reports)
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
// ---------------------------------------------------------------- bugs & ideas (feedback)
const FB_STATUS = { new: ["nové", "info"], in_progress: ["rozpracováno", "run"], done: ["vyřešeno", "idle"], rejected: ["zamítnuto", "off"] };
const FB_KIND = { bug: ["Chyba", "alarm", "bug"], idea: ["Nápad", "tool", "idea"] };
const FB_PLACEHOLDER = {
  bug: "Co jsi dělal, co se stalo, co jsi čekal…\nPřípadně název jobu nebo souboru.",
  idea: "Co by se ti hodilo a proč? Jak by to mělo fungovat?",
};
let fbKind = "all";
let fbItems = [];
let fbSelectedId = null;
let fbCurrent = null;
let fbLoadSeq = 0;
let fbListSeq = 0;
let fbNewKind = "bug";
// mutations in flight; each action guards only itself (its button is disabled + "Ukládám…")
const fbVoting = new Set(); // item ids with a +1 request in flight
let fbStatusBusy = false;
let fbCommentBusy = false;
function fbAnyBusy() { return fbVoting.size > 0 || fbStatusBusy || fbCommentBusy; }
function fbNarrow() { return !!(window.matchMedia && window.matchMedia("(max-width: 1100px)").matches); }
let fbScrollPending = null; // {id, until}: re-scroll to the detail while the list above it is still loading
// instant jump: a smooth scroll gets cancelled by the list/detail re-rendering right after opening
function fbScrollTo(node) { node.scrollIntoView({ behavior: "auto", block: "start" }); }
function isFbId(id) { return typeof id === "string" && /^[A-Za-z0-9._-]{1,100}$/.test(id); }
function fbUrl(id, suffix = "") { return `/api/feedback/${encodeURIComponent(id)}${suffix}`; }
function fbStatusChip(st) {
  const [t, c] = FB_STATUS[st] || [st || "?", "off"];
  return el("span", { class: "chip " + c, text: t });
}
function fbKindBadge(kind) {
  const [t, c, ic] = FB_KIND[kind] || [kind || "?", "off", "info"];
  return el("span", { class: "chip plain fb-kind-badge " + c }, icon(ic), t);
}
function fbVoteCount(it) { return Array.isArray(it.votes) ? it.votes.length : (Number(it.votes) || 0); }
function fbCommentCount(it) { return Array.isArray(it.comments) ? it.comments.length : (Number(it.comments) || 0); }
function fbMeta(it) {
  return el("div", { class: "fb-meta" }, personNode(it.author), ` · ${fmtWhen(it.created_at)}`,
    ` · +1: ${fbVoteCount(it)} · komentářů: ${fbCommentCount(it)}`);
}
function fbVoteButton(it, small = true) {
  const voted = !!it.voted;
  const b = el("button", { type: "button", class: "btn fb-vote" + (small ? " sm" : "") + (voted ? " on" : ""),
    "aria-pressed": voted ? "true" : "false",
    title: voted ? "Zrušit +1" : "+1 – taky se mě to týká",
    "aria-label": `${voted ? "Zrušit +1" : "Přidat +1"} k „${it.title || ""}“ (teď ${fbVoteCount(it)})` },
    icon("thumb"), el("span", { text: "+1" }), el("b", { text: String(fbVoteCount(it)) }));
  if (fbVoting.has(it.id)) { b.disabled = true; b.title = "Ukládám…"; b.setAttribute("aria-busy", "true"); }
  b.addEventListener("click", (e) => { e.stopPropagation(); voteFeedback(it.id); });
  return b;
}

async function refreshFeedback() {
  const qs = new URLSearchParams();
  if (fbKind !== "all") qs.set("kind", fbKind);
  const st = $("fb-status").value;
  if (st) qs.set("status", st);
  const seq = ++fbListSeq;
  let r;
  try { r = await api("GET", "/api/feedback" + (qs.toString() ? "?" + qs : "")); } catch (e) {
    if (seq !== fbListSeq) return;
    $("fb-list").replaceChildren(el("li", { class: "empty err", text: "Seznam nejde načíst: " + e.message }));
    return;
  }
  if (seq !== fbListSeq) return;
  fbItems = r && Array.isArray(r.items) ? r.items : [];
  const counts = (r && r.counts) || {};
  for (const k of ["all", "bug", "idea"]) {
    const n = counts[k];
    $("fb-count-" + k).textContent = typeof n === "number" ? String(n) : "";
  }
  renderFeedbackList();
}
function renderFeedbackList() {
  const ul = $("fb-list");
  ul.replaceChildren();
  if (!fbItems.length) {
    const filtered = fbKind !== "all" || $("fb-status").value;
    ul.append(el("li", { class: "empty" }, icon("chat", "i"),
      el("span", { text: filtered ? "Žádná položka neodpovídá filtru." : "Zatím tu nic není. Narazil jsi na chybu, nebo máš nápad? Přidej ho." })));
    return;
  }
  for (const it of fbItems) {
    const open = () => openFeedback(it.id, { scroll: true });
    const li = el("li", { class: "fb-item" + (fbSelectedId === it.id ? " active" : ""), "data-id": it.id, tabindex: "0", role: "button",
      onclick: open, onkeydown: (e) => { if ((e.key === "Enter" || e.key === " ") && e.target === li) { e.preventDefault(); open(); } } },
      el("div", { class: "fb-item-main" },
        el("div", { class: "fb-badges" }, fbKindBadge(it.kind), fbStatusChip(it.status),
          ...(it.bugreport ? [el("span", { class: "chip plain off fb-diag-chip", title: "Přiložená diagnostická data", text: "diagnostika" })] : [])),
        el("div", { class: "fb-item-title", text: it.title || "(bez názvu)" }),
        ...(it.description_excerpt ? [el("div", { class: "fb-excerpt", text: it.description_excerpt })] : []),
        fbMeta(it)),
      fbVoteButton(it));
    ul.append(li);
  }
  // the list above the detail grew/shrank right after opening an item -> keep the detail in view
  const p = fbScrollPending;
  if (p && p.id === fbSelectedId && Date.now() < p.until && fbNarrow() && !$("view-chyby").classList.contains("hidden")) {
    fbScrollTo($("fb-detail"));
  }
}
for (const ev of ["wheel", "touchstart"]) window.addEventListener(ev, () => { fbScrollPending = null; }, { passive: true });
$("fb-back").onclick = () => {
  fbScrollPending = null;
  fbScrollTo($("fb-listcard"));
  const li = fbSelectedId && document.querySelector(`.fb-item[data-id="${CSS.escape(fbSelectedId)}"]`);
  if (li) li.focus({ preventScroll: true });
};
function markActiveFeedback() {
  document.querySelectorAll(".fb-item").forEach((li) => li.classList.toggle("active", !!fbSelectedId && li.dataset.id === fbSelectedId));
}
// opts.scroll (default true): on narrow layouts bring the detail into view (card click, new item, #chyby/<id>)
function openFeedback(id, opts = {}) {
  if (!isFbId(id)) {
    fbSelectedId = null; fbCurrent = null; renderFeedbackDetail(true);
    if (location.hash.startsWith("#chyby/")) setHash("#chyby", true);
    markActiveFeedback();
    return;
  }
  const changed = fbSelectedId !== id;
  fbSelectedId = id;
  if (changed) { fbCurrent = null; renderFeedbackDetail(true); }
  setHash("#chyby/" + encodeURIComponent(id), !!opts.replace);
  markActiveFeedback();
  const scroll = opts.scroll !== false && fbNarrow();
  fbScrollPending = scroll ? { id, until: Date.now() + 2000 } : null;
  if (scroll) fbScrollTo($("fb-detail"));
  loadFeedback(id).then(() => {
    // again once the content is in (its height changed) – unless the user went elsewhere meanwhile
    if (scroll && fbSelectedId === id && !$("view-chyby").classList.contains("hidden")) fbScrollTo($("fb-detail"));
  });
}
async function loadFeedback(id, opts = {}) {
  if (!id || id !== fbSelectedId) return;
  if (opts.quiet && fbAnyBusy()) return;
  const seq = ++fbLoadSeq;
  let it;
  try { it = await api("GET", fbUrl(id)); } catch (e) {
    if (seq !== fbLoadSeq || id !== fbSelectedId) return;
    if (e.status === 404) {
      fbSelectedId = null; fbCurrent = null; renderFeedbackDetail(true);
      setHash("#chyby", true);
      $("fb-empty-text").textContent = "Položka neexistuje.";
    } else if (!opts.quiet) setMsg("fb-d-msg", "✗ " + e.message, "err");
    return;
  }
  if (seq !== fbLoadSeq || id !== fbSelectedId || !it) return;
  showFeedbackItem(it);
}
// full item from GET / POST responses -> detail + the matching card in the list
function showFeedbackItem(it) {
  if (!it || !it.id) return;
  const changed = !fbCurrent || fbCurrent.id !== it.id;
  fbCurrent = it;
  if (it.id === fbSelectedId) renderFeedbackDetail(changed);
  const i = fbItems.findIndex((x) => x.id === it.id);
  if (i >= 0) {
    const old = fbItems[i];
    fbItems[i] = Object.assign({}, old, { title: it.title, status: it.status, voted: !!it.voted,
      votes: fbVoteCount(it), comments: fbCommentCount(it) });
    renderFeedbackList();
  }
}
function renderFeedbackDetail(reset = false) {
  const it = fbCurrent;
  $("fb-empty").classList.toggle("hidden", !!it);
  $("fb-body").classList.toggle("hidden", !it);
  if (!it) { $("fb-empty-text").textContent = fbSelectedId ? "Načítám…" : "Vyber položku ze seznamu."; updateTitle(); return; }
  $("fb-d-badges").replaceChildren(fbKindBadge(it.kind), fbStatusChip(it.status));
  $("fb-d-title").textContent = it.title || "(bez názvu)";
  updateTitle();
  $("fb-d-meta").replaceChildren("Přidal(a) ", personNode(it.author), ` · ${fmtWhen(it.created_at)}`);
  const desc = String(it.description || "").trim();
  $("fb-d-desc").textContent = desc || "Bez popisu.";
  $("fb-d-desc").classList.toggle("muted", !desc);
  $("fb-d-diag").classList.toggle("hidden", !it.bugreport);
  if (it.bugreport) $("fb-d-diag").title = typeof it.bugreport === "string" ? `bugreports/${it.bugreport}` : "";
  // votes
  const voters = Array.isArray(it.votes) ? it.votes : [];
  const vb = $("fb-d-vote");
  vb.classList.toggle("on", !!it.voted);
  vb.setAttribute("aria-pressed", it.voted ? "true" : "false");
  const voting = fbVoting.has(it.id);
  vb.disabled = voting;
  vb.setAttribute("aria-busy", voting ? "true" : "false");
  vb.title = voting ? "Ukládám…" : it.voted ? "Zrušit +1" : "+1 – taky se mě to týká";
  $("fb-d-votes").textContent = String(fbVoteCount(it));
  $("fb-d-voters").textContent = voters.length ? "+1 od: " + voters.map(personLabel).join(", ") : "Zatím bez +1.";
  // status history
  const hist = Array.isArray(it.status_history) ? it.status_history : [];
  $("fb-d-history").replaceChildren(...(hist.length ? hist.slice().reverse().map((h) => {
    const [t, c] = FB_STATUS[h.status] || [h.status, "off"];
    return el("li", {}, el("span", { class: "t", text: fmtWhen(h.at) }), el("span", { class: "d " + c }),
      el("span", { class: "m" }, el("b", { text: t }), ...(h.by ? [" · ", personNode(h.by)] : []),
        ...(h.note ? [el("div", { class: "fb-hnote", text: h.note })] : [])));
  }) : [el("li", { class: "empty", text: "Zatím beze změn." })]));
  if (reset) {
    $("fb-d-status").value = FB_STATUS[it.status] ? it.status : "new";
    $("fb-d-note").value = "";
    $("fb-d-comment").value = "";
    setMsg("fb-d-msg", fbVoting.has(it.id) ? "Ukládám…" : "");
    setMsg("fb-status-msg", fbStatusBusy ? "Ukládám…" : "");
    setMsg("fb-comment-msg", fbCommentBusy ? "Ukládám…" : "");
  }
  // comments
  const cs = Array.isArray(it.comments) ? it.comments : [];
  $("fb-d-ccount").textContent = cs.length ? `(${cs.length})` : "";
  $("fb-d-comments").replaceChildren(...(cs.length ? cs.map((c) => el("li", { class: "fb-comment" },
    el("div", { class: "fb-c-head" }, personNode(c.author), el("span", { class: "hint", text: fmtWhen(c.at) })),
    el("div", { class: "fb-c-text", text: c.text || "" })))
    : [el("li", { class: "empty hint", text: "Zatím žádné komentáře." })]));
}

function fbVoteBusyUi(id) {
  const busy = fbVoting.has(id);
  document.querySelectorAll(".fb-item").forEach((li) => {
    if (li.dataset.id !== id) return;
    const b = li.querySelector(".fb-vote");
    if (b) { b.disabled = busy; b.setAttribute("aria-busy", busy ? "true" : "false"); if (busy) b.title = "Ukládám…"; }
  });
  if (fbCurrent && fbCurrent.id === id) {
    $("fb-d-vote").disabled = busy;
    $("fb-d-vote").setAttribute("aria-busy", busy ? "true" : "false");
    if (busy) { $("fb-d-vote").title = "Ukládám…"; setMsg("fb-d-msg", "Ukládám…"); }
  }
}
async function voteFeedback(id) {
  if (fbVoting.has(id)) return; // its buttons are disabled meanwhile
  fbVoting.add(id);
  fbVoteBusyUi(id);
  let ok = false;
  try {
    const it = await api("POST", fbUrl(id, "/vote"), {});
    if (it && it.id) {
      // card in the list even if this item is not open
      const i = fbItems.findIndex((x) => x.id === it.id);
      if (i >= 0) { fbItems[i] = Object.assign({}, fbItems[i], { voted: !!it.voted, votes: fbVoteCount(it) }); renderFeedbackList(); }
      fbVoting.delete(id);
      if (it.id === fbSelectedId) { fbCurrent = it; renderFeedbackDetail(false); }
      refreshFbMini();
    }
    ok = true;
  } catch (e) {
    if (id === fbSelectedId) setMsg("fb-d-msg", "✗ " + e.message, "err");
    else showBanner("+1: " + e.message, "alarm", "feedback");
  } finally {
    fbVoting.delete(id);
    if (ok && id === fbSelectedId) setMsg("fb-d-msg", "");
    fbVoteBusyUi(id);
    if (fbCurrent && fbCurrent.id === id) renderFeedbackDetail(false);
  }
}
$("fb-d-vote").onclick = () => { if (fbCurrent) voteFeedback(fbCurrent.id); };
$("fb-status-form").onsubmit = async (e) => {
  e.preventDefault();
  const it = fbCurrent;
  if (!it || fbStatusBusy) return; // the button is disabled and shows "Ukládám…" meanwhile
  const status = $("fb-d-status").value, note = $("fb-d-note").value.trim();
  if (status === it.status && !note) { setMsg("fb-status-msg", "Stav je stejný – vyber jiný, nebo napiš poznámku.", "err"); return; }
  fbStatusBusy = true;
  $("fb-status-save").disabled = true;
  setMsg("fb-status-msg", "Ukládám…");
  try {
    const r = await api("POST", fbUrl(it.id, "/status"), note ? { status, note } : { status });
    $("fb-d-note").value = "";
    setMsg("fb-status-msg", "✓ Stav uložen", "ok");
    if (r && r.id) showFeedbackItem(r);
    refreshFeedback(); refreshFbMini(); // the item may leave the current status filter
  } catch (err) {
    setMsg("fb-status-msg", "✗ " + err.message, "err");
  } finally { fbStatusBusy = false; $("fb-status-save").disabled = false; }
};
$("fb-d-status").addEventListener("change", () => setMsg("fb-status-msg", ""));
$("fb-comment-form").onsubmit = async (e) => {
  e.preventDefault();
  const it = fbCurrent;
  if (!it || fbCommentBusy) return; // the button is disabled and shows "Ukládám…" meanwhile
  const text = $("fb-d-comment").value.trim();
  fieldError($("fb-d-comment"), null);
  if (!text) { fieldError($("fb-d-comment"), "Komentář je prázdný – napiš aspoň pár slov."); $("fb-d-comment").focus(); return; }
  if (text.length > 2000) { fieldError($("fb-d-comment"), `Komentář může mít nejvýš 2000 znaků (teď ${text.length}).`); $("fb-d-comment").focus(); return; }
  fbCommentBusy = true;
  $("fb-comment-save").disabled = true;
  setMsg("fb-comment-msg", "Ukládám…");
  try {
    const r = await api("POST", fbUrl(it.id, "/comments"), { text });
    $("fb-d-comment").value = "";
    setMsg("fb-comment-msg", "");
    if (r && r.id) showFeedbackItem(r);
  } catch (err) {
    setMsg("fb-comment-msg", "✗ " + err.message, "err");
  } finally { fbCommentBusy = false; $("fb-comment-save").disabled = false; }
};
$("fb-d-comment").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); $("fb-comment-form").requestSubmit(); }
});
document.querySelectorAll("[data-fbkind]").forEach((b) => {
  b.onclick = () => {
    fbKind = b.dataset.fbkind;
    document.querySelectorAll("[data-fbkind]").forEach((x) => {
      x.classList.toggle("on", x === b);
      x.setAttribute("aria-pressed", x === b ? "true" : "false");
    });
    refreshFeedback();
  };
});
$("fb-status").addEventListener("change", refreshFeedback);

// "+ Přidat" / "Nahlásit problém" dialog
function setNewKind(kind) {
  fbNewKind = kind === "idea" ? "idea" : "bug";
  document.querySelectorAll("[data-newkind]").forEach((b) => {
    const on = b.dataset.newkind === fbNewKind;
    b.classList.toggle("on", on);
    b.setAttribute("aria-checked", on ? "true" : "false");
    b.tabIndex = on ? 0 : -1;
  });
  const bug = fbNewKind === "bug";
  $("fb-title").textContent = bug ? "Nahlásit chybu" : "Přidat nápad";
  $("fb-ic").setAttribute("href", bug ? "#i-bug" : "#i-idea");
  $("fb-desc").placeholder = FB_PLACEHOLDER[fbNewKind];
  $("fb-diag").classList.toggle("hidden", !bug);
  $("fb-name").placeholder = bug ? "např. Odeslání do Carvery visí na „nahrává se“" : "např. Zobrazit odhad času u jobu";
}
document.querySelectorAll("[data-newkind]").forEach((b) => {
  b.onclick = () => setNewKind(b.dataset.newkind);
  b.onkeydown = (e) => {
    if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) {
      e.preventDefault();
      setNewKind(fbNewKind === "bug" ? "idea" : "bug");
      document.querySelector(`[data-newkind="${fbNewKind}"]`).focus();
    }
  };
});
async function openFeedbackDialog(kind) {
  if (!currentUser && !await requireUser()) return;
  if ($("fb-dialog").open) { setNewKind(kind); return; }
  // keep an unsent draft when the dialog is reopened
  if (!$("fb-name").value && !$("fb-desc").value) setNewKind(kind); else if (kind) setNewKind(kind);
  setMsg("fb-msg", ""); fieldError($("fb-name"), null); fieldError($("fb-desc"), null);
  $("fb-submit").disabled = false;
  updateUserChip();
  $("fb-dialog").showModal();
  $("fb-name").focus();
}
$("btn-bug").onclick = () => openFeedbackDialog("bug");
$("btn-fb-add").onclick = () => openFeedbackDialog(fbKind === "idea" ? "idea" : "bug");
$("btn-fb-mini-add").onclick = () => openFeedbackDialog("bug");
$("fb-cancel").onclick = () => $("fb-dialog").close();
$("fb-close").onclick = () => $("fb-dialog").close();
// the report dialog belongs to the page it was opened on – another page (hash) closes it (text is kept)
window.addEventListener("hashchange", () => { if ($("fb-dialog").open) $("fb-dialog").close(); });
$("fb-name").addEventListener("input", () => setMsg("fb-msg", ""));
$("fb-form").onsubmit = async (e) => {
  e.preventDefault();
  const title = $("fb-name").value.trim(), description = $("fb-desc").value.trim();
  fieldError($("fb-name"), null); fieldError($("fb-desc"), null);
  if (!title) { fieldError($("fb-name"), "Vyplň název – jednou větou, co se stalo nebo co chceš."); $("fb-name").focus(); return; }
  if (title.length > 120) { fieldError($("fb-name"), `Název může mít nejvýš 120 znaků (teď ${title.length}).`); $("fb-name").focus(); return; }
  if (description.length > 5000) { fieldError($("fb-desc"), `Popis může mít nejvýš 5000 znaků (teď ${description.length}).`); $("fb-desc").focus(); return; }
  const kind = fbNewKind;
  $("fb-submit").disabled = true;
  setMsg("fb-msg", kind === "bug" ? "Ukládám a přikládám diagnostiku…" : "Ukládám…");
  try {
    const body = { kind, title, description };
    if (kind === "bug") body.client = clientInfo();
    const it = await api("POST", "/api/feedback", body);
    $("fb-name").value = ""; $("fb-desc").value = "";
    setMsg("fb-msg", "");
    $("fb-dialog").close();
    logLine(`${kind === "bug" ? "Chyba nahlášena" : "Nápad přidán"}: ${title}`, false, "info");
    // show the new item: switch filters so it is visible
    fbKind = "all";
    document.querySelectorAll("[data-fbkind]").forEach((x) => { const on = x.dataset.fbkind === "all"; x.classList.toggle("on", on); x.setAttribute("aria-pressed", on ? "true" : "false"); });
    $("fb-status").value = "";
    showView("chyby", { push: true });
    await refreshFeedback();
    refreshFbMini();
    if (it && it.id) openFeedback(it.id, { scroll: true, replace: true });
  } catch (err) {
    setMsg("fb-msg", "✗ " + err.message, "err");
    $("fb-submit").disabled = false;
  }
};

// summary card on the Stav page + sidebar count of open items
async function refreshFbMini() {
  let r;
  try { r = await api("GET", "/api/feedback"); } catch (e) {
    $("fb-mini").replaceChildren(el("li", { class: "hint", text: "Seznam teď nejde načíst." }));
    return;
  }
  const items = r && Array.isArray(r.items) ? r.items.slice() : [];
  items.sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")));
  const open = items.filter((x) => x.status === "new" || x.status === "in_progress");
  $("fb-mini-count").textContent = open.length ? `otevřené: ${open.length}` : "";
  $("fb-mini-count").classList.toggle("hidden", !open.length);
  $("nav-fb-count").textContent = String(open.length);
  $("nav-fb-count").classList.toggle("hidden", !open.length);
  const show = (open.length ? open : items).slice(0, 5);
  $("fb-mini").replaceChildren(...(show.length ? show.map((it) => el("li", { class: "fb-mini-item", tabindex: "0", role: "link",
    onclick: () => { location.hash = "#chyby/" + encodeURIComponent(it.id); },
    onkeydown: (e) => { if (e.key === "Enter") location.hash = "#chyby/" + encodeURIComponent(it.id); } },
    icon(it.kind === "idea" ? "idea" : "bug"),
    el("div", { class: "bug-body" }, el("div", { class: "n2", text: it.title || "(bez názvu)" }),
      el("div", { class: "t" }, fbStatusChip(it.status), ` ${personLabel(it.author)} · ${fmtWhen(it.created_at)}`))))
    : [el("li", { class: "hint", text: "Zatím žádné chyby ani nápady." })]));
}
// another user changed something (if the server announces it over SSE)
function onFeedbackEvent(ev) {
  if (!$("view-chyby").classList.contains("hidden")) {
    refreshFeedback();
    const fid = ev.feedback_id || ev.item_id || null;
    if (fbSelectedId && (!fid || fid === fbSelectedId)) loadFeedback(fbSelectedId, { quiet: true });
  }
  refreshFbMini();
}

// ---------------------------------------------------------------- fake scenarios (dev only)
const SCENARIO_LABELS = {
  start: "Spustit vybraný soubor (výměna nástroje ve 40 %)",
  job: "Spustit úlohu",
  tool_done: "Potvrdit výměnu nástroje",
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
    if (info.limits && typeof info.limits === "object") {
      for (const [k, v] of Object.entries(info.limits)) if (typeof v === "number" && v > 0) limits[k] = v;
    }
    relayMode = !!info.relay;
    const was = currentUser;
    setRelayUser(info.user);
    infoKnown = true; infoReadyResolve();
    setUplinkNote(info.uplink);
    if (relayUser && $("user-dialog").open && !$("user-name").readOnly) closeUserDialog(false); // asked before /api/info came
    updateUserChip();
    if (currentUser !== was && (!was || !currentUser || was.name !== currentUser.name)) onUserChanged();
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
    if (!infoKnown) loadInfo(); // /api/info failed while the notebook / web server was away
    else refreshUplink(); // the hub may have restarted with / without the uplink
    logLine(initial ? "Spojení s web serverem OK" : "Spojení s web serverem obnoveno", false, "info");
    const out = webOutSince !== null ? { since: webOutSince, sinceSrv: webOutSinceSrv } : null;
    webOutSince = webOutSinceSrv = null;
    catchUpEvents(initial, out);
  };
  es.onerror = () => {
    if (unloading) return; // navigation / reload aborts the stream – not an outage
    setOffline(true);
    if (relayMode || !everOnline) probeOffline();
    // the browser retries by itself unless the stream is closed for good (HTTP error)
    if (es.readyState === EventSource.CLOSED) reconnectTimer = setTimeout(connect, 3000);
  };
}

$("reload-btn").onclick = () => location.reload();
updateNotifyButton();
updateSoundChip();
render({});
connect();
updateUserChip();
refreshFbMini();
loadInfo();
refreshLastRun();
function route() {
  const h = location.hash.slice(1);
  if (h.startsWith("jobs/")) {
    showView("jobs");
    let id = h.slice(5);
    try { id = decodeURIComponent(id); } catch (e) { id = ""; }
    if (!isJobId(id)) { openJob(""); showBanner(missingJobText(id), "info", "job"); return; }
    // JQ-04: direct load of #jobs/<id> on a phone – the list sits above the detail, bring the detail into view
    if (selectedJobId !== id) openJob(id, { scroll: !!(window.matchMedia && window.matchMedia("(max-width: 720px)").matches) });
  } else if (h.startsWith("chyby/")) {
    let id = h.slice(6);
    try { id = decodeURIComponent(id); } catch (e) { id = ""; }
    showView("chyby");
    openFeedback(isFbId(id) ? id : "");
  } else if (h === "chyby") {
    showView("chyby");
    if (fbSelectedId) openFeedback("");
  } else if (h === "jobs") {
    showView("jobs");
    // Back from a job detail (#jobs/<id> -> #jobs): back to the plain list
    if (selectedJobId) { clearTimeout(pollTimer); pollTimer = null; selectedJobId = null; currentJob = null; renderJob(); markActiveJob(); }
  } else if (["library", "status"].includes(h)) showView(h);
  else if (PAGE_ROUTES.some((r) => h === r || h.startsWith(r + "/"))) showView(PAGE_ROUTES.find((r) => h === r || h.startsWith(r + "/")));
  else showView("status"); // unknown / empty hash (#foo) -> normalised to #status
}
window.addEventListener("hashchange", route);
route();
// counts in the sidebar (cheap GETs; the views refresh them again when opened)
if (!jobsCache.length) refreshJobList();
if (!library) loadLibrary();
// first visit: ask who this is (not a login; can be postponed)
// – not after "Později" (ST-07) and not over a tool change / alarm the visitor came to look at
// – only once /api/info said this is the local web (through the relay the name comes from the login)
infoReady.then(() => {
  if (currentUser || relayUser || userPostponed()) return;
  setTimeout(() => {
    if (currentUser || relayUser || userPostponed() || document.querySelector("dialog[open]")) return;
    if (snap && (snap.state === "Tool" || snap.state === "Alarm")) return;
    openUserDialog(false);
  }, 300);
});
setInterval(() => {
  if (document.hidden || offline) return;
  if (uplinkState) refreshUplink();
  if (!$("view-chyby").classList.contains("hidden")) { refreshFeedback(); if (fbSelectedId) loadFeedback(fbSelectedId, { quiet: true }); }
  else if (!$("view-status").classList.contains("hidden")) refreshFbMini();
}, 30000);
