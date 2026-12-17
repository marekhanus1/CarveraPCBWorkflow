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
  const PERIODS = [["7d", "7 dní"], ["30d", "30 dní"], ["year", "Tento rok"], ["all", "Vše"], ["custom", "Vlastní"]];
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
  function fmtDur(sec) {
    sec = Math.max(0, Math.round(n(sec)));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (h) return `${h} h ${String(m).padStart(2, "0")} min`;
    if (m) return `${m} min ${String(s).padStart(2, "0")} s`;
    return `${s} s`;
  }
  const hours = (sec) => n(sec) / 3600;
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
      onclick: () => { st.period = v; save(); syncControls(); if (v !== "custom" || (st.from && st.to)) loadStats(); } }, label));
    refs.period = seg;
    refs.from = el("input", { type: "date", id: "hs-from", "aria-label": "Od" });
    refs.to = el("input", { type: "date", id: "hs-to", "aria-label": "Do" });
    const onDate = () => { st.from = refs.from.value; st.to = refs.to.value; save(); if (st.from && st.to) loadStats(); };
    refs.from.addEventListener("change", onDate); refs.to.addEventListener("change", onDate);
    refs.custom = el("div", { class: "hs-custom" }, el("label", { class: "f", for: "hs-from" }, "Od", refs.from), el("label", { class: "f", for: "hs-to" }, "Do", refs.to));

    refs.banner = el("div", { class: "hs-state hidden", role: "status" });
    refs.tiles = el("div", { class: "hs-tiles" });
    refs.chart = el("div", { class: "hs-chart" });
    refs.tools = el("div", { class: "hs-tablewrap" });

    refs.resSel = el("select", { id: "hs-result", "aria-label": "Výsledek" }, el("option", { value: "", text: "Všechny výsledky" }),
      ...Object.entries(RESULT).map(([k, [label]]) => el("option", { value: k, text: label })));
    refs.resSel.addEventListener("change", () => { st.result = refs.resSel.value; save(); shown = PAGE; loadHistory(); });
    refs.hist = el("div", { class: "hs-list" });
    refs.pager = el("div", { class: "hs-pager" });

    root.replaceChildren(el("div", { class: "hs-wrap" },
      el("div", { class: "hs-toolbar" }, seg, refs.custom,
        el("button", { type: "button", class: "btn sm ghost", onclick: () => refreshAll(), "aria-label": "Obnovit" }, "Obnovit")),
      refs.banner,
      refs.tiles,
      el("div", { class: "hs-grid" },
        card("Strojový čas po měsících", "hodiny běhu", refs.chart),
        card("Opotřebení nástrojů", "délka řezu vs. limit", refs.tools)),
      card("Poslední běhy", el("label", { class: "hs-filter", for: "hs-result" }, el("span", { class: "sub", text: "Výsledek" }), refs.resSel),
        refs.hist, refs.pager)));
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
  async function loadStats() {
    if (!ctx || typeof ctx.api !== "function") return;
    const seq = ++statsSeq;
    let s;
    try { s = await ctx.api("/api/stats" + qs(range())); } catch (e) {
      if (seq !== statsSeq) return;
      if (notReady(e)) setBanner("Historie se zatím načítá / není dostupná – tato verze serveru ji ještě neposkytuje.", "info");
      else setBanner("Statistiku se nepodařilo načíst: " + errText(e), "err");
      renderStats(null);
      return;
    }
    if (seq !== statsSeq) return;
    setBanner("");
    renderStats(s && typeof s === "object" ? s : null);
  }
  function tile(k, v, sub, cls) {
    return el("div", { class: "hs-tile" + (cls ? " " + cls : "") }, el("div", { class: "k", text: k }), el("div", { class: "v", text: v }),
      sub ? el("div", { class: "s", text: sub }) : null);
  }
  function renderStats(s) {
    const t = (s && s.totals) || {};
    const runs = n(t.runs), bad = n(t.aborted) + n(t.alarm);
    refs.tiles.replaceChildren(
      tile("Běhy", s ? intFmt(runs) : "–"),
      tile("Dokončeno", s ? intFmt(t.completed) : "–", s && runs ? `${Math.round((n(t.completed) / runs) * 100)} %` : null, "t-ok"),
      tile("Přerušeno / alarm", s ? `${intFmt(t.aborted)} / ${intFmt(t.alarm)}` : "–", s && runs ? `${Math.round((bad / runs) * 100)} % běhů` : null, bad ? "t-bad" : ""),
      tile("Strojový čas", s ? fmtDur(t.machine_time_s) : "–", s && typeof t.cut_time_s === "number" ? `z toho řez ${fmtDur(t.cut_time_s)}` : null));
    refs.chart.replaceChildren(chart(s && Array.isArray(s.by_month) ? s.by_month : []));
    refs.tools.replaceChildren(toolTable(s && Array.isArray(s.tools) ? s.tools : []));
  }
  function chart(months) {
    const data = months.filter((m) => m && m.month).slice(-12);
    if (!data.length) return el("p", { class: "hint", text: "Za zvolené období zatím žádné běhy." });
    const W = 560, H = 200, padL = 36, padB = 26, padT = 18, padR = 6;
    const max = Math.max(...data.map((m) => hours(m.machine_time_s)), 0.1);
    // nice axis maximum
    const steps = [0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500];
    const step = steps.find((x) => max / x <= 4) || Math.ceil(max / 4);
    const top = Math.ceil(max / step) * step;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const bw = plotW / data.length;
    const years = new Set(data.map((m) => String(m.month).slice(0, 4)));
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "hs-svg", role: "img",
      "aria-label": "Strojový čas po měsících: " + data.map((m) => `${monthLabel(m.month, true)} ${hours(m.machine_time_s).toFixed(1)} h`).join(", ") });
    for (let v = 0; v <= top + 1e-9; v += step) {
      const y = padT + plotH - (v / top) * plotH;
      s.append(svg("line", { x1: padL, x2: W - padR, y1: y, y2: y, class: "hs-grid-l" }));
      const tx = svg("text", { x: padL - 6, y: y + 4, "text-anchor": "end", class: "hs-ax" }); tx.textContent = String(Math.round(v * 10) / 10); s.append(tx);
    }
    data.forEach((m, i) => {
      const h = hours(m.machine_time_s), bh = (h / top) * plotH;
      const x = padL + i * bw + bw * 0.18, w = bw * 0.64;
      const g = svg("g", {});
      const r = svg("rect", { x, y: padT + plotH - bh, width: w, height: Math.max(bh, h > 0 ? 1 : 0), rx: 3, class: "hs-bar" });
      const ti = svg("title", {}); ti.textContent = `${monthLabel(m.month, true)}: ${fmtDur(m.machine_time_s)}, ${intFmt(m.runs)} běhů`;
      r.append(ti); g.append(r);
      if (h > 0) {
        const vt = svg("text", { x: x + w / 2, y: padT + plotH - bh - 4, "text-anchor": "middle", class: "hs-val" });
        vt.textContent = h >= 10 ? String(Math.round(h)) : h.toFixed(1); g.append(vt);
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
      el("thead", {}, el("tr", {}, el("th", { text: "Nástroj" }), el("th", { class: "num hs-hide-sm", text: "Běhy" }), el("th", { class: "num hs-nw", text: "Řez" }), el("th", { text: "Opotřebení" }))),
      el("tbody", {}, ...sorted.map((t) => {
        const pct = typeof t.wear_pct === "number" && Number.isFinite(t.wear_pct) ? t.wear_pct : null;
        const cls = pct === null ? "" : pct >= 100 ? "w-bad" : pct >= 80 ? "w-warn" : "w-ok";
        const wear = pct === null
          ? el("span", { class: "hint", text: "limit nenastaven" })
          : el("div", { class: "hs-wear " + cls },
            el("div", { class: "hs-prog", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(Math.min(pct, 100))),
              "aria-label": `Opotřebení ${Math.round(pct)} %` }, barSpan(Math.min(pct, 100))),
            el("span", { class: "hs-pct", text: `${Math.round(pct)} %` }),
            pct >= 100 ? el("span", { class: "hs-warn-t", text: "zvaž výměnu" }) : pct >= 80 ? el("span", { class: "hs-warn-t", text: "blíží se limit" }) : null);
        const len = typeof t.cut_length_m === "number" ? `${t.cut_length_m.toLocaleString(LOCALE, { maximumFractionDigits: 1 })} m` : "–";
        const lim = typeof t.wear_limit_m === "number" ? ` / ${t.wear_limit_m.toLocaleString(LOCALE, { maximumFractionDigits: 1 })} m` : "";
        return el("tr", {},
          el("td", {}, el("b", { text: t.number !== undefined && t.number !== null ? `T${t.number}` : "T?" }), t.name ? ` ${t.name}` : ""),
          el("td", { class: "num hs-hide-sm", text: intFmt(t.runs) }),
          el("td", { class: "num hs-nw", text: len + lim }),
          el("td", {}, wear));
      })));
  }

  // ---------------------------------------------------------------- history
  async function loadHistory() {
    if (!ctx || typeof ctx.api !== "function") return;
    const seq = ++histSeq;
    let h;
    // always refetch from the newest run, so a refresh keeps the list consistent with what is shown
    try { h = await ctx.api("/api/history" + qs({ limit: Math.min(shown, MAX_SHOWN), offset: 0, result: st.result })); } catch (e) {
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
      el("div", { class: "hs-run-meta", text: meta })),
    el("span", { class: "chip " + chipCls, text: label }));
  }
  function renderHistory(items, total) {
    refs.hist.replaceChildren(items.length
      ? el("ul", { class: "hs-runs" }, ...items.map(runRow))
      : el("p", { class: "hint", text: st.result ? "Filtru neodpovídá žádný běh." : "Zatím žádné běhy." }));
    const more = total > items.length && shown < MAX_SHOWN;
    refs.pager.replaceChildren(...(total ? [
      el("span", { class: "hint", text: `${intFmt(items.length)} z ${intFmt(total)} běhů` }),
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
    // SSE "history_run_ended" (app.js): the backend closed / updated a run record
    onEvent(ev) {
      if (!mounted || !visible || !ev || ev.type !== "history_run_ended") return;
      clearTimeout(refreshTimer);
      refreshTimer = setTimeout(refreshAll, 300);
    },
  };
})();
