"use strict";
// Carvera Hub – Historie a statistika (page module, hosted by app.js via window.CW_PAGES).
// Read-only: GET /api/history and GET /api/stats.
(function () {
  const PAGE = 10; // "Poslední běhy": first page and "Zobrazit další" step
  const MAX_SHOWN = 500; // = history.MAX_LIMIT
  const LOCALE = "cs-CZ";
  const RESULT = {
    completed: ["dokončeno", "idle"], aborted: ["přerušeno", "tool"], alarm: ["alarm", "alarm"],
    disconnected: ["odpojeno", "off"], running: ["běží", "run"],
  };
  // HS-04: list filter of the "Nedokončeno" tile (server: aborted + alarm + disconnected)
  const UNFINISHED = "unfinished";
  const PERIODS = [["7d", "7 dní"], ["30d", "30 dní"], ["year", "Tento rok"], ["all", "Vše"], ["custom", "Vlastní"]];
  // suffix of the run count under the list ("10 z 14 běhů za 30 dní")
  const PERIOD_SUFFIX = { "7d": " za 7 dní", "30d": " za 30 dní", year: " za tento rok", custom: " za zvolené období", all: "" };
  const LS_KEY = "cw.stats";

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
  const SVGNS = "http://www.w3.org/2000/svg";
  function svg(tag, attrs) {
    const e = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, String(v));
    return e;
  }
  // CSP is style-src 'self': no style attributes, set widths through CSSOM
  function barSpan(pct) { const sp = document.createElement("span"); sp.style.width = `${Math.max(0, Math.min(100, pct))}%`; return sp; }
  const n = (v) => (typeof v === "number" && Number.isFinite(v) ? v : 0);
  const intFmt = (v) => n(v).toLocaleString(LOCALE);
  // whole seconds truncated (not rounded) – the same rule as the status tile's "trvalo"
  function fmtDur(sec) {
    sec = Math.max(0, Math.floor(n(sec)));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (h) return `${h} h ${String(m).padStart(2, "0")} min`;
    if (m) return `${m} min ${String(s).padStart(2, "0")} s`;
    return `${s} s`;
  }
  const hours = (sec) => n(sec) / 3600;
  // Czech plural: 1 díra, 2–4 díry, 5+ děr
  const plural = (v, one, few, many) => { const a = Math.abs(v); return a === 1 ? one : a >= 2 && a <= 4 ? few : many; };
  const holesFmt = (v) => `${intFmt(v)} ${plural(n(v), "díra", "díry", "děr")}`;
  // "ve 40 %", "v 55 %" (ve před dva-, tři-, čtyř-, dvanáct, dvacet–čtyřicet devět, sto–)
  function atPct(p) {
    const r = Math.round(n(p));
    const ve = (r >= 2 && r <= 4) || r === 12 || (r >= 20 && r <= 49) || (r >= 100 && r <= 199);
    return `${ve ? "ve" : "v"} ${r} %`;
  }
  const MONTHS = ["led", "úno", "bře", "dub", "kvě", "čvn", "čvc", "srp", "zář", "říj", "lis", "pro"];
  function monthLabel(ym, withYear) {
    const m = /^(\d{4})-(\d{2})$/.exec(String(ym || ""));
    if (!m) return String(ym || "");
    const name = MONTHS[Number(m[2]) - 1] || m[2];
    return withYear ? `${name} ${m[1].slice(2)}` : name;
  }
  function isoDate(d) { return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; }
  // who started the run: plain name only (no team)
  const personName = (p) => (p && typeof p === "object" ? String(p.name || "").trim() : "");
  function when(v) {
    if (ctx && typeof ctx.fmtWhen === "function") return ctx.fmtWhen(v) || "–";
    return v ? String(v) : "–";
  }
  function errText(e) {
    if (ctx && typeof ctx.apiError === "function") { try { const t = ctx.apiError(e); if (t) return String(t); } catch (x) { /* fall through */ } }
    return (e && e.message) || "Neznámá chyba";
  }
  const notReady = (e) => !!e && (e.status === 404 || e.status === 501 || /HTTP 404|not.?found/i.test(String(e.message || "")));

  // ---------------------------------------------------------------- state
  let root = null, ctx = null, refs = {}, mounted = false, visible = false;
  const st = (() => {
    const d = { period: "30d", from: "", to: "", result: "" };
    try { const s = JSON.parse(localStorage.getItem(LS_KEY) || "null"); if (s && typeof s === "object") for (const k of Object.keys(d)) if (typeof s[k] === "string") d[k] = s[k]; } catch (e) { /* ignore */ }
    return d;
  })();
  let shown = PAGE, statsSeq = 0, histSeq = 0, lastPlaying = null, refreshTimer = null;
  function save() { try { localStorage.setItem(LS_KEY, JSON.stringify(st)); } catch (e) { /* ignore */ } }

  function range() {
    const now = new Date();
    if (st.period === "7d") return { from: isoDate(new Date(now.getTime() - 6 * 864e5)), to: isoDate(now) };
    if (st.period === "30d") return { from: isoDate(new Date(now.getTime() - 29 * 864e5)), to: isoDate(now) };
    if (st.period === "year") return { from: `${now.getFullYear()}-01-01`, to: isoDate(now) };
    if (st.period === "custom") return { from: st.from, to: st.to };
    return { from: "", to: "" };
  }
  function qs(obj) {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(obj)) if (v !== "" && v !== null && v !== undefined) p.set(k, String(v));
    const s = p.toString();
    return s ? "?" + s : "";
  }

  // ---------------------------------------------------------------- layout
  function card(title, sub, ...body) {
    return el("section", { class: "card" },
      el("div", { class: "card-h" }, el("h2", { text: title }), sub ? (sub instanceof Node ? sub : el("span", { class: "sub", text: sub })) : null), ...body);
  }
  function build() {
    refs = {};
    const seg = el("div", { class: "seg hs-period", role: "group", "aria-label": "Období" });
    for (const [v, label] of PERIODS) seg.append(el("button", { type: "button", "data-v": v, "aria-pressed": "false",
      onclick: () => {
        // HS-10: "Vlastní" starts with the range of the period shown so far (and loads it at once)
        if (v === "custom" && st.period !== "custom" && !(st.from && st.to)) { const r = range(); if (r.from && r.to) { st.from = r.from; st.to = r.to; } }
        st.period = v; save(); syncControls(); shown = PAGE; refreshAll();
      } }, label));
    refs.period = seg;
    refs.from = el("input", { type: "date", id: "hs-from", "aria-label": "Od" });
    refs.to = el("input", { type: "date", id: "hs-to", "aria-label": "Do" });
    const onDate = () => { st.from = refs.from.value; st.to = refs.to.value; save(); shown = PAGE; refreshAll(); };
    // KA-10 / HS-10: errors under the fields (the change handler validates, typing must not clear it early)
    refs.from.dataset.errKeep = "1"; refs.to.dataset.errKeep = "1";
    refs.from.addEventListener("change", onDate); refs.to.addEventListener("change", onDate);
    refs.custom = el("div", { class: "hs-custom" }, el("label", { class: "f", for: "hs-from" }, "Od", refs.from), el("label", { class: "f", for: "hs-to" }, "Do", refs.to));

    refs.banner = el("div", { class: "hs-state hidden", role: "status" });
    refs.tiles = el("div", { class: "hs-tiles" });
    refs.chart = el("div", { class: "hs-chart" });
    refs.tools = el("div", { class: "hs-tablewrap" });

    refs.resSel = el("select", { id: "hs-result", "aria-label": "Výsledek" }, el("option", { value: "", text: "Všechny výsledky" }),
      el("option", { value: UNFINISHED, text: "nedokončeno (přerušeno, alarm, odpojeno)" }),
      ...Object.entries(RESULT).map(([k, [label]]) => el("option", { value: k, text: label })));
    refs.resSel.addEventListener("change", () => { st.result = refs.resSel.value; save(); shown = PAGE; loadHistory(); });
    refs.hist = el("div", { class: "hs-list" });
    refs.pager = el("div", { class: "hs-pager" });

    refs.empty = el("section", { class: "card hs-empty hidden", role: "status" });
    refs.grid = el("div", { class: "hs-grid" },
      card("Strojový čas po měsících", "doba běhu", refs.chart),
      card("Opotřebení nástrojů", "délka řezu / počet děr vs. limit", refs.tools));
    refs.histCard = card("Poslední běhy", el("label", { class: "hs-filter", for: "hs-result" }, el("span", { class: "sub", text: "Výsledek" }), refs.resSel),
      refs.hist, refs.pager);
    root.replaceChildren(el("div", { class: "hs-wrap" },
      el("div", { class: "hs-toolbar" }, seg, refs.custom,
        el("button", { type: "button", class: "btn sm ghost", onclick: () => refreshAll(), "aria-label": "Obnovit" }, "Obnovit")),
      refs.banner,
      refs.empty,
      refs.tiles,
      refs.grid,
      refs.histCard));
    syncControls();
  }
  function syncControls() {
    for (const b of refs.period.children) { const on = b.dataset.v === st.period; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); }
    refs.custom.classList.toggle("hidden", st.period !== "custom");
    refs.from.value = st.from; refs.to.value = st.to;
    refs.resSel.value = st.result;
  }
  function setBanner(text, kind) {
    refs.banner.textContent = text || "";
    refs.banner.className = "hs-state" + (text ? "" : " hidden") + (kind ? " " + kind : "");
  }

  // ---------------------------------------------------------------- stats
  // "Vlastní" without both dates: nothing is loaded and nothing stale stays on the page
  const customIncomplete = () => st.period === "custom" && (!(st.from && st.to) || st.from > st.to);
  // HS-10: Od > Do must not silently show zeros – say it at the fields
  function customProblem() {
    if (st.period !== "custom") return "";
    if (!st.from && !st.to) return "Zvol datum Od a Do.";
    if (!st.from) return "Zvol datum Od.";
    if (!st.to) return "Zvol datum Do.";
    if (st.from > st.to) return "Datum Od je po Do – oprav období.";
    return "";
  }
  function markDates() {
    const fe = typeof window.cwFieldError === "function" ? window.cwFieldError : null;
    if (!fe || !refs.from) return;
    const only = st.period === "custom";
    fe(refs.from, only && st.to && !st.from ? "Vyplň datum Od." : only && st.from && st.to && st.from > st.to ? "Datum Od je po Do." : null);
    fe(refs.to, only && st.from && !st.to ? "Vyplň datum Do." : null);
  }
  async function loadStats() {
    if (!ctx || typeof ctx.api !== "function") return;
    const seq = ++statsSeq;
    markDates();
    if (customIncomplete()) { const pr = customProblem(); setBanner(pr, st.from && st.to ? "err" : "info"); renderStats(null); return; }
    let s;
    try { s = await ctx.api("/api/stats" + qs(range())); } catch (e) {
      if (seq !== statsSeq) return;
      if (notReady(e)) setBanner("Historie se zatím načítá / není dostupná – tato verze serveru ji ještě neposkytuje.", "info");
      else setBanner("Statistiku se nepodařilo načíst: " + errText(e), "err");
      renderStats(null);
      return;
    }
    if (seq !== statsSeq) return;
    await loadLibIds();
    if (seq !== statsSeq) return;
    setBanner("");
    renderStats(s && typeof s === "object" ? s : null);
  }
  function tile(k, v, sub, cls, onclick, title) {
    const parts = [el("div", { class: "k", text: k }), el("div", { class: "v", text: v }), sub ? el("div", { class: "s", text: sub }) : null];
    if (!onclick) return el("div", { class: "hs-tile" + (cls ? " " + cls : "") }, ...parts);
    // HS-04: a clickable tile is a real button (keyboard, screen reader) that sets the list filter
    return el("button", { type: "button", class: "hs-tile hs-tile-btn" + (cls ? " " + cls : ""), title, onclick }, ...parts);
  }
  // HS-04: "Nedokončeno" tile -> list filter + scroll to the list
  function showUnfinished() {
    st.result = UNFINISHED; save(); syncControls(); shown = PAGE; loadHistory();
    if (refs.histCard && refs.histCard.scrollIntoView) refs.histCard.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  // LH-10: no runs -> one explanatory card instead of zero tiles and three empty cards
  function renderEmpty(s) {
    const empty = !!s && n((s.totals || {}).runs) === 0 && !st.result;
    refs.empty.classList.toggle("hidden", !empty);
    for (const x of [refs.tiles, refs.grid, refs.histCard]) x.classList.toggle("hidden", empty);
    if (!empty) return;
    const go = (hash) => (ctx && typeof ctx.navigate === "function" ? ctx.navigate(hash) : (location.hash = hash));
    if (st.period === "all") {
      refs.empty.replaceChildren(el("h2", { text: "Zatím tu nic není" }),
        el("p", { text: "Každá úloha spuštěná na Carveře se sem zapíše sama – kdy běžela, jak dlouho, jak skončila a kdo ji poslal." }),
        el("p", { class: "hint", text: "Opotřebení nástrojů se počítá u jobů vytvořených tady v hubu; limit opotřebení nastavíš u nástroje v Nástrojích." }),
        el("div", { class: "btnrow" }, el("button", { type: "button", class: "btn sm", onclick: () => go("#library") }, "Otevřít Nástroje")));
    } else {
      const label = (PERIOD_SUFFIX[st.period] || " za zvolené období").trim();
      refs.empty.replaceChildren(el("p", { text: `${label.charAt(0).toUpperCase() + label.slice(1)} na Carveře nic neběželo.` }),
        el("div", { class: "btnrow" }, el("button", { type: "button", class: "btn sm", onclick: () => { st.period = "all"; save(); syncControls(); shown = PAGE; refreshAll(); } }, "Zobrazit vše")));
    }
  }
  function renderStats(s) {
    renderEmpty(s);
    const t = (s && s.totals) || {};
    const runs = n(t.runs);
    // HS-04: Dokončeno + Nedokončeno = Běhy (a lost connection is an unfinished run too)
    const bad = typeof t.unfinished === "number" ? t.unfinished : n(t.aborted) + n(t.alarm) + n(t.disconnected);
    const breakdown = [[t.aborted, "zastaveno"], [t.alarm, "alarm"], [t.disconnected, plural(n(t.disconnected), "výpadek", "výpadky", "výpadků")]]
      .filter(([v]) => n(v) > 0).map(([v, label]) => `${intFmt(v)} ${label}`).join(" · ");
    // HS-04: pauses and tool changes are part of the machine time – say how much
    const idle = n(t.pause_s) + n(t.tool_wait_s);
    const timeSub = [typeof t.cut_time_s === "number" ? `z toho řez ${fmtDur(t.cut_time_s)}` : "",
      idle >= 1 ? `z toho pauzy a výměny ${fmtDur(idle)}` : ""].filter(Boolean).join(" · ");
    refs.tiles.replaceChildren(
      tile("Běhy", s ? intFmt(runs) : "–"),
      tile("Dokončeno", s ? intFmt(t.completed) : "–", s && runs ? `${Math.round((n(t.completed) / runs) * 100)} %` : null, "t-ok"),
      tile("Nedokončeno", s ? intFmt(bad) : "–", s && runs ? (bad ? breakdown : "vše dokončeno") : null, bad ? "t-bad" : "",
        s && bad ? showUnfinished : null, "Zobrazit nedokončené běhy v seznamu"),
      tile("Strojový čas", s ? fmtDur(t.machine_time_s) : "–", s && timeSub ? timeSub : null));
    // V8b-07: no data (invalid / incomplete period, error, loading) -> just "–", the reason is said once (banner)
    const dash = () => el("p", { class: "hint", text: "–" });
    refs.chart.replaceChildren(s ? chart(Array.isArray(s.by_month) ? s.by_month : []) : dash());
    refs.tools.replaceChildren(s ? toolTable(Array.isArray(s.tools) ? s.tools : []) : dash());
  }
  function chart(months) {
    const data = months.filter((m) => m && m.month).slice(-12);
    if (!data.length) return el("p", { class: "hint", text: "Za zvolené období zatím žádné běhy." });
    const W = 560, H = 200, padL = 36, padB = 26, padT = 18, padR = 6;
    // axis in whole hours, or in whole minutes when every month is under an hour (short PCB runs) –
    // integer ticks only (no "0.5"), numbers formatted for cs-CZ
    const maxH = Math.max(...data.map((m) => hours(m.machine_time_s)));
    const inMin = maxH < 1;
    const unit = inMin ? "min" : "h";
    const val = (sec) => (inMin ? n(sec) / 60 : hours(sec));
    const max = Math.max(...data.map((m) => val(m.machine_time_s)), 1);
    const steps = [1, 2, 5, 10, 15, 20, 30, 50, 100, 200, 500, 1000];
    const step = steps.find((x) => max / x <= 4) || Math.ceil(max / 4);
    const num1 = (v) => v.toLocaleString(LOCALE, { maximumFractionDigits: v >= 10 ? 0 : 1 });
    const top = Math.ceil(max / step) * step;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const bw = plotW / data.length;
    const years = new Set(data.map((m) => String(m.month).slice(0, 4)));
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "hs-svg", role: "img",
      "aria-label": "Strojový čas po měsících: " + data.map((m) => `${monthLabel(m.month, true)} ${fmtDur(m.machine_time_s)}`).join(", ") });
    const ut = svg("text", { x: padL - 6, y: padT - 6, "text-anchor": "end", class: "hs-ax" }); ut.textContent = unit; s.append(ut);
    for (let v = 0; v <= top + 1e-9; v += step) {
      const y = padT + plotH - (v / top) * plotH;
      s.append(svg("line", { x1: padL, x2: W - padR, y1: y, y2: y, class: "hs-grid-l" }));
      const tx = svg("text", { x: padL - 6, y: y + 4, "text-anchor": "end", class: "hs-ax" }); tx.textContent = Math.round(v).toLocaleString(LOCALE); s.append(tx);
    }
    data.forEach((m, i) => {
      const h = val(m.machine_time_s), bh = (h / top) * plotH;
      const x = padL + i * bw + bw * 0.18, w = bw * 0.64;
      const g = svg("g", {});
      const r = svg("rect", { x, y: padT + plotH - bh, width: w, height: Math.max(bh, h > 0 ? 1 : 0), rx: 3, class: "hs-bar" });
      const ti = svg("title", {}); ti.textContent = `${monthLabel(m.month, true)}: ${fmtDur(m.machine_time_s)}, ${intFmt(m.runs)} běhů`;
      r.append(ti); g.append(r);
      if (h > 0) {
        const vt = svg("text", { x: x + w / 2, y: padT + plotH - bh - 4, "text-anchor": "middle", class: "hs-val" });
        vt.textContent = num1(h); g.append(vt);
      }
      const lt = svg("text", { x: x + w / 2, y: H - 8, "text-anchor": "middle", class: "hs-ax" });
      lt.textContent = monthLabel(m.month, years.size > 1); g.append(lt);
      s.append(g);
    });
    return s;
  }
  function toolTable(tools) {
    if (!tools.length) return el("p", { class: "hint", text: "Zatím žádná data o nástrojích." });
    const sorted = tools.slice().sort((a, b) => n(b.wear_pct) - n(a.wear_pct) || n(a.number) - n(b.number));
    return el("table", { class: "tbl hs-table hs-tools" },
      el("thead", {}, el("tr", {}, el("th", { text: "Nástroj" }),
        el("th", { class: "num hs-hide-sm", text: "Použit", title: "Počet běhů, ve kterých nástroj skutečně řezal" }),
        el("th", { class: "num hs-nw", text: "Řez" }), el("th", { text: "Opotřebení" }))),
      el("tbody", {}, ...sorted.map((t) => {
        const pct = typeof t.wear_pct === "number" && Number.isFinite(t.wear_pct) ? t.wear_pct : null;
        const cls = pct === null ? "" : pct >= 100 ? "w-bad" : pct >= 80 ? "w-warn" : "w-ok";
        const wear = pct === null
          ? el("span", { class: "hint" }, "limit nenastaven", limitLink(t))
          : el("div", { class: "hs-wear " + cls },
            el("div", { class: "hs-prog", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(Math.min(pct, 100))),
              "aria-label": `Opotřebení ${Math.round(pct)} %` }, barSpan(Math.min(pct, 100))),
            el("span", { class: "hs-pct", text: `${Math.round(pct)} %` }),
            pct >= 100 ? el("span", { class: "hs-warn-t", text: "zvaž výměnu" }) : pct >= 80 ? el("span", { class: "hs-warn-t", text: "blíží se limit" }) : null);
        const m1 = (v) => `${v.toLocaleString(LOCALE, { maximumFractionDigits: 1 })} m`;
        let len, lim = "";
        if (t.wear_unit === "holes") {
          // drill: wear = holes; limit in holes, or wear_limit_m read as drilled depth (holes × depth)
          len = holesFmt(t.holes);
          if (typeof t.wear_limit_holes === "number") lim = ` / ${intFmt(t.wear_limit_holes)}`;
          else if (typeof t.wear_limit_m === "number" && typeof t.drilled_m === "number") lim = ` (${m1(t.drilled_m)} / ${m1(t.wear_limit_m)} vrtání)`;
        } else {
          len = typeof t.cut_length_m === "number" ? m1(t.cut_length_m) : "–";
          if (typeof t.wear_limit_m === "number") lim = ` / ${m1(t.wear_limit_m)}`;
        }
        return el("tr", {},
          el("td", {}, el("b", { text: t.number !== undefined && t.number !== null ? `T${t.number}` : "T?" }), t.name ? ` ${t.name}` : ""),
          el("td", { class: "num hs-hide-sm", text: `${intFmt(t.runs)}×` }),
          el("td", { class: "num hs-nw", text: len + lim }),
          el("td", {}, wear));
      })));
  }

  // ---------------------------------------------------------------- LH-04: wear where the tools are
  // tool number -> library id (for "Nastavit limit"); refreshed with every stats load
  let libIds = {};
  async function loadLibIds() {
    try {
      const lib = await apiGet("/api/library");
      const map = {};
      for (const t of (lib && Array.isArray(lib.tools) ? lib.tools : [])) if (Number.isInteger(t.number) && t.id) map[t.number] = String(t.id);
      libIds = map;
    } catch (e) { /* the link then just opens Nástroje */ }
  }
  // GET through the page ctx when mounted, else plain same-origin fetch (Nástroje may ask before Historie was opened)
  async function apiGet(url) {
    if (ctx && typeof ctx.api === "function") return ctx.api(url);
    const r = await fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } });
    if (!r.ok) { const e = new Error("HTTP " + r.status); e.status = r.status; throw e; }
    return r.json();
  }
  // LH-04 (b): "limit nenastaven" -> open the tool's edit form at the limit field (nothing saved here)
  function openLimit(number) {
    const id = libIds[number];
    if (id && ctx && typeof ctx.editToolField === "function") { ctx.editToolField(id, "wear_limit_m"); return; }
    if (ctx && typeof ctx.navigate === "function") ctx.navigate("#library"); else location.hash = "#library";
  }
  function limitLink(t) {
    if (!Number.isInteger(t.number)) return null;
    return el("span", {}, " · ", el("button", { type: "button", class: "linkbtn", onclick: () => openLimit(t.number),
      "aria-label": `Nastavit limit opotřebení T${t.number}` }, "Nastavit limit"));
  }
  const wearLen = (t) => (t.wear_unit === "holes" ? holesFmt(t.holes)
    : `${n(t.cut_length_m).toLocaleString(LOCALE, { maximumFractionDigits: 1 })} m`);
  const wearCls = (pct) => (pct >= 100 ? "w-bad" : pct >= 80 ? "w-warn" : "w-ok");
  // all-time wear per tool number for Nástroje (GET /api/stats without a period), cached a few seconds
  let wearCache = null, wearAt = 0;
  async function toolWear(force) {
    if (!force && wearCache && Date.now() - wearAt < 15000) return wearCache;
    const s = await apiGet("/api/stats");
    const map = {};
    for (const t of (s && Array.isArray(s.tools) ? s.tools : [])) if (Number.isInteger(t.number)) map[t.number] = t;
    wearCache = map; wearAt = Date.now();
    return map;
  }
  // Historie with "Vše" and the wear card in view
  function revealWear() {
    st.period = "all"; st.result = ""; save();
    if (mounted) { syncControls(); shown = PAGE; }
    const go = () => { if (refs.grid && refs.grid.scrollIntoView) refs.grid.scrollIntoView({ behavior: "smooth", block: "start" }); };
    if (ctx && typeof ctx.navigate === "function") ctx.navigate("#historie"); else location.hash = "#historie";
    if (mounted && visible) refreshAll();
    setTimeout(go, 400);
  }
  // one table cell for Nástroje: "12,3 m · 62 %" with a mini bar (same colours as Historie), click -> Historie
  function wearCell(t) {
    if (!t) return el("span", { class: "muted-dash", text: "–", title: "Zatím žádný běh s tímto nástrojem v Historii" });
    const pct = typeof t.wear_pct === "number" && Number.isFinite(t.wear_pct) ? t.wear_pct : null;
    const text = pct === null ? wearLen(t) : `${wearLen(t)} · ${Math.round(pct)} %`;
    const label = `Opotřebení T${t.number}: ${text}${pct === null ? ", limit nenastaven" : ""} – otevřít Historii`;
    return el("button", { type: "button", class: "tw-wear" + (pct === null ? " w-none" : " " + wearCls(pct)), title: label, "aria-label": label, onclick: revealWear },
      pct === null ? null : el("span", { class: "tw-bar", "aria-hidden": "true" }, barSpan(Math.min(pct, 100))),
      el("span", { class: "tw-t", text }));
  }

  // ---------------------------------------------------------------- history
  async function loadHistory() {
    if (!ctx || typeof ctx.api !== "function") return;
    const seq = ++histSeq;
    // V8b-07: the reason is in the banner and under the field – not a third time here
    if (customIncomplete()) { refs.hist.replaceChildren(el("p", { class: "hint", text: "–" })); refs.pager.replaceChildren(); return; }
    let h;
    // always refetch from the newest run, so a refresh keeps the list consistent with what is shown;
    // the same period as the tiles / chart / wear (from/to = local start date, like /api/stats)
    try { h = await ctx.api("/api/history" + qs({ limit: Math.min(shown, MAX_SHOWN), offset: 0, result: st.result, ...range() })); } catch (e) {
      if (seq !== histSeq) return;
      refs.hist.replaceChildren(el("p", { class: "hint", text: notReady(e) ? "Historie se zatím načítá / není dostupná." : "Historii se nepodařilo načíst: " + errText(e) }));
      refs.pager.replaceChildren();
      return;
    }
    if (seq !== histSeq) return;
    const items = h && Array.isArray(h.items) ? h.items : [];
    const total = h && typeof h.total === "number" ? h.total : items.length;
    renderHistory(items, total);
  }
  function openRun(it) {
    if (!it.job_id) return;
    const hash = "#jobs/" + encodeURIComponent(it.job_id);
    if (ctx && typeof ctx.navigate === "function") ctx.navigate(hash); else location.hash = hash;
  }
  // how the run ended: "Alarm ve 40 %: limit switch triggered · při čekání na výměnu T2" (HS-02)
  function endText(it) {
    const pct = typeof it.progress_pct === "number" && Number.isFinite(it.progress_pct) ? it.progress_pct : null;
    const wt = Number.isInteger(it.waiting_tool) ? ` · při čekání na výměnu T${it.waiting_tool}` : "";
    const msg = String(it.alarm_message || "").split("\n")[0].replace(/^\s*alarm\s*:\s*/i, "").trim();
    switch (it.result) {
      case "alarm": return `Alarm${pct !== null ? " " + atPct(pct) : ""}${msg ? ": " + msg : ""}${wt}`;
      case "aborted": return `Zastaveno${pct !== null ? " " + atPct(pct) : ""}${wt}`;
      case "disconnected":
        if (pct === null) return `Spojení ztraceno – výsledek neznámý${wt}`;
        return `Spojení ztraceno ${atPct(pct)}${pct >= 99 ? " – pravděpodobně dokončeno" : ""}${wt}`;
      case "completed": return it.connection_lost ? "Během běhu výpadek spojení" : "";
      case "running": return pct !== null ? `Běží, ${Math.round(pct)} %` : "";
      default: return "";
    }
  }
  function runRow(it) {
    const [label, chipCls] = RESULT[it.result] || [String(it.result || "?"), "off"];
    const link = !!it.job_id;
    const tc = n(it.tool_changes);
    const meta = [when(it.started_at),
      it.duration_s !== undefined && it.duration_s !== null ? fmtDur(it.duration_s) : "",
      personName(it.operator),
      tc ? `${intFmt(tc)}× výměna nástroje` : "bez výměny nástroje"].filter(Boolean).join(" · ");
    return el("li", { class: "hs-run" + (link ? " link" : ""), tabindex: link ? "0" : null, role: link ? "link" : null,
      title: link ? "Otevřít job" : null,
      onclick: link ? () => openRun(it) : null,
      onkeydown: link ? (e) => { if (e.key === "Enter") openRun(it); } : null },
    el("div", { class: "hs-run-main" },
      el("div", { class: "hs-run-name", text: it.job_name || it.file || "(bez názvu)" }),
      it.job_name && it.file ? el("div", { class: "hs-run-file mono", text: it.file }) : null,
      el("div", { class: "hs-run-meta", text: meta }),
      endText(it) ? el("div", { class: "hs-run-meta", text: endText(it), title: it.alarm_message || null }) : null),
    el("span", { class: "chip " + chipCls, text: label }));
  }
  function renderHistory(items, total) {
    refs.hist.replaceChildren(items.length
      ? el("ul", { class: "hs-runs" }, ...items.map(runRow))
      : el("p", { class: "hint", text: st.result ? "Filtru neodpovídá žádný běh." : st.period !== "all" ? "Za zvolené období žádné běhy." : "Zatím žádné běhy." }));
    const more = total > items.length && shown < MAX_SHOWN;
    refs.pager.replaceChildren(...(total ? [
      el("span", { class: "hint", text: `${intFmt(items.length)} z ${intFmt(total)} běhů${PERIOD_SUFFIX[st.period] || ""}` }),
      more ? el("button", { type: "button", class: "btn sm", onclick: () => { shown += PAGE; loadHistory(); } }, "Zobrazit další") : null,
    ].filter(Boolean) : []));
  }

  function refreshAll() { loadStats(); loadHistory(); }

  // refresh when a run ends (playing true -> false) or a new one starts
  function onState(s) {
    const playing = !!(s && (s.playing || (s.state === "Run")));
    const changed = lastPlaying !== null && playing !== lastPlaying;
    lastPlaying = playing;
    if (!changed || !visible) return;
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(refreshAll, playing ? 500 : 3000); // the backend closes the run record shortly after the end
  }

  window.CW_PAGES = window.CW_PAGES || {};
  window.CW_PAGES["historie"] = {
    title: "Historie a statistika",
    shortTitle: "Historie",
    mount(rootEl, c) {
      root = rootEl; ctx = c || {};
      build();
      mounted = true;
      renderStats(null);
      if (typeof ctx.onStateChange === "function") ctx.onStateChange(onState);
    },
    show() { visible = true; if (mounted) refreshAll(); },
    hide() { visible = false; clearTimeout(refreshTimer); },
    // V4-04: "Historie běhů ›" on Stav – the stored period (cw.stats) must contain the run started at `startedAt`
    // (ISO); otherwise switch to the shortest preset that does and drop the result filter
    revealRun(startedAt) {
      const d = new Date(startedAt || "");
      if (Number.isNaN(d.getTime())) return;
      const day = isoDate(d);
      const inRange = () => { const r = range(); return !((r.from && day < r.from) || (r.to && day > r.to)); };
      if (!inRange()) {
        for (const p of ["7d", "30d", "year", "all"]) { st.period = p; if (inRange()) break; }
      }
      st.result = "";
      save();
      if (mounted) { syncControls(); shown = PAGE; if (visible) refreshAll(); }
    },
    // LH-04 (a) for Nástroje (app.js): toolWear() -> Promise<{number: stats tool}> (all time),
    // wearCell(tool | undefined) -> cell content (mini bar, click -> Historie "Vše" at the wear card)
    toolWear, wearCell,
    // SSE "history_run_ended" (app.js): the backend closed / updated a run record
    onEvent(ev) {
      if (ev && ev.type === "history_run_ended") wearCache = null;
      if (!mounted || !visible || !ev || ev.type !== "history_run_ended") return;
      clearTimeout(refreshTimer);
      refreshTimer = setTimeout(refreshAll, 300);
    },
  };
})();
