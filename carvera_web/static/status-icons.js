// Status indicators of the header (variant A "piktogram stroje", design/stav-ikony/):
// Carvera = outline of the machine (cabinet, gantry, spindle, table) + a word, Web = hub box – line – monitor.
// The shape carries the meaning, colour only helps: dashed outline = disconnected, spindle down with a
// turning bit = running, two bars = paused, spindle without a bit and the bit beside it = tool change,
// "!" = alarm, "?" = unknown / starting. Web: solid line = connected, marching = reconnecting, broken = offline.
// Built as DOM (createElementNS), no innerHTML / inline style attributes (CSP). Information only.
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const R = (x, y, w, h, rx, cls) => ["rect", { x, y, width: w, height: h, rx }, cls];
  const P = (d, cls) => ["path", { d }, cls];
  const SPINDLE_UP = R(9.5, 6, 5, 4.5, 0.6);
  const SPINDLE_DOWN = R(9.5, 6, 5, 7, 0.6);
  // inner part of the machine per shape key
  const CAR_INNER = {
    idle: [SPINDLE_UP, P("M12 10.5v4.5")],
    off: [SPINDLE_UP, P("M12 10.5v4.5")],
    run: [SPINDLE_DOWN, P("M12 13v5", "flute")],
    move: [SPINDLE_DOWN, P("M12 13v5")],
    hold: [SPINDLE_DOWN, P("M12 13v5"), P("M17 9.5v4M19.3 9.5v4", "thick")],
    tool: [SPINDLE_UP, P("M11 10.5h2"), ["g", {}, "loose", [P("M16.8 11.6l1.5 4.4", "thick"), P("M16.6 9.6l.9-1.6.9 1.6")]]],
    alarm: [P("M12 8.5v5.5", "thick"), P("M12 16.4v.01", "thick")],
    unknown: [P("M9.8 10a2.2 2.2 0 1 1 3.3 1.9c-.7.4-1.1.9-1.1 1.7"), P("M12 16.2v.01", "thick")],
  };
  const WEB_LINK = {
    ok: [P("M7 11h11")],
    retry: [P("M7 11h11", "march")],
    lost: [P("M7 11h3.2M14.8 11H18"), P("M11.4 8.6l-1 4.8M14.6 8.6l-1 4.8")],
  };
  function build(parent, items) {
    for (const [tag, attrs, cls, kids] of items) {
      const n = document.createElementNS(NS, tag);
      for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
      if (cls) n.setAttribute("class", cls);
      if (kids) build(n, kids);
      parent.appendChild(n);
    }
  }
  function svg(cls, viewBox, items) {
    const s = document.createElementNS(NS, "svg");
    s.setAttribute("class", cls);
    s.setAttribute("viewBox", viewBox);
    s.setAttribute("aria-hidden", "true");
    s.setAttribute("focusable", "false");
    build(s, items);
    return s;
  }
  // shape key -> <svg class="pic car">
  function carSvg(k) {
    const dashed = k === "off" || k === "unknown" ? "dash" : null;
    const frame = [R(2, 1.5, 20, 21, 1.5, dashed), P("M2 6h20", dashed), P("M5 18.5h14")];
    return svg("pic car", "0 0 24 24", frame.concat(CAR_INNER[k] || CAR_INNER.unknown));
  }
  // web key (ok | retry | lost) -> <svg class="pic web">
  function webSvg(k) {
    const nodes = [R(1, 6, 6, 10, 1), P("M3 9h2"), R(18, 5.5, 7, 8, 1), P("M21.5 13.5v2.5M19.5 16h4")];
    return svg("pic web", "0 0 26 22", nodes.concat(WEB_LINK[k] || WEB_LINK.lost));
  }

  // Carvera view from the machine state model of app.js (machineState) + snapshot:
  // {k: shape, c: colour class, t: word, s: muted addition, short: phone text, aria, prog: % | null}
  function carView(ms, s, opt) {
    s = s || {};
    opt = opt || {};
    const p = s.progress || {};
    const pct = Math.round(Math.max(0, Math.min(100, p.percent || 0)));
    const eta = opt.eta || "";
    const raw = ms.raw;
    const V = (k, c, t, sub, short, aria, prog) => ({ k, c, t, s: sub || "", short: short || t, aria, prog: prog === undefined ? null : prog });
    if (opt.offline) return V("unknown", "off", "Stav neznámý", "", "Neznámý", "Stav Carvery neznámý – web odpojen, zobrazené hodnoty jsou poslední známé");
    if (s.ready === false) return V("unknown", "off", "Controller startuje…", "", "Startuje…", "Controller startuje – stav Carvery zatím neznámý");
    if (!s.connected) return V("off", "off", "Odpojena", "", "Odpojena", "Carvera odpojena od Controlleru");
    switch (ms.key === "run" && s.playing ? "Run" : raw) {
      case "Run": {
        if (!s.playing) return V("run", "run", "Běží", "", "Běží", "Carvera běží");
        const dwell = s.state === "Idle";
        const sub = dwell ? "prodleva" : eta ? `≈ ${eta}` : "";
        return V("run", "run", `Běží ${pct} %`, sub, `${pct} %`,
          `Carvera běží, ${pct} %${dwell ? ", prodleva" : ""}${eta ? `, konec asi ${eta}` : ""}`, pct);
      }
      case "Idle": return V("idle", "idle", "Připojena", "nečinná", "Připojena", "Carvera připojena, nečinná");
      case "Tool": {
        const tn = s.target_tool >= 0 ? `T${s.target_tool}` : "";
        return V("tool", "tool", "Výměna nástroje", tn, tn || "Výměna", `Carvera čeká na výměnu nástroje${tn ? " " + tn : ""} – proveď v Controlleru`);
      }
      case "Hold": case "Pause":
        return V("hold", "tool", "Pozastavena", s.playing ? `${pct} %` : "", "Pauza", `Carvera pozastavena${s.playing ? `, ${pct} %` : ""}`);
      case "Alarm": return V("alarm", "alarm", "Alarm", "", "Alarm", "Carvera v alarmu – řeš v Controlleru");
      case "Home": case "Homing": return V("move", "run", "Homing", "", "Homing", "Carvera najíždí do výchozí polohy (homing)");
      case "Jog": return V("move", "run", "Jog", "", "Jog", "Carvera se posouvá (jog)");
      case "Wait": return V("unknown", "tool", "Čeká", "", "Čeká", "Carvera čeká (stav Wait)");
      case "Sleep": return V("idle", "off", "Spánek", "", "Spánek", "Carvera ve spánku");
      default: return V("unknown", "off", raw && raw !== "N/A" ? raw : "Stav neznámý", "", raw && raw !== "N/A" ? raw : "Neznámý", `Stav Carvery: ${raw || "neznámý"}`);
    }
  }
  const WEB_VIEW = {
    ok: { c: "muted", t: "Web", s: "připojen", aria: "Web připojen" },
    retry: { c: "tool", t: "Připojuji…", s: "", aria: "Spojení s web serverem ztraceno – web se znovu připojuje, zobrazené hodnoty jsou poslední známé" },
    lost: { c: "alarm", t: "Web odpojen", s: "", aria: "Web odpojen – zobrazené hodnoty jsou poslední známé, zkus obnovit stránku" },
  };
  function webView(k) { return Object.assign({ k }, WEB_VIEW[k] || WEB_VIEW.lost); }

  const COLORS = ["s-idle", "s-run", "s-tool", "s-alarm", "s-off", "s-muted"];
  // fill a .si host (<span class="si car|web"> with .t / .s / .prog children made here) – rebuilds the
  // drawing only when the shape changes (keeps the animation running between snapshots)
  function ensure(host) {
    if (host._si) return host._si;
    const tx = document.createElement("span"); tx.className = "tx";
    const t = document.createElement("b"); t.className = "t";
    const sub = document.createElement("span"); sub.className = "s";
    const short = document.createElement("b"); short.className = "t short";
    tx.append(t, sub, short);
    const prog = document.createElement("span"); prog.className = "prog hidden";
    prog.setAttribute("aria-hidden", "true");
    host.replaceChildren(tx, prog);
    if (!host.hasAttribute("role")) host.setAttribute("role", "img"); // the header one is a link (opens Stav)
    host._si = { tx, t, sub, short, prog, k: null };
    return host._si;
  }
  function apply(host, kind, v, ariaSuffix) { // ariaSuffix: " – otevřít Stav" on the header link
    const h = ensure(host);
    if (h.k !== v.k) {
      const old = host.querySelector("svg.pic");
      const pic = kind === "car" ? carSvg(v.k) : webSvg(v.k);
      if (old) old.replaceWith(pic); else host.insertBefore(pic, h.tx);
      h.k = v.k;
    }
    host.classList.remove(...COLORS);
    for (const c of String(host.className || "").split(/\s+/)) if (c.startsWith("k-")) host.classList.remove(c);
    host.classList.add("si", kind, "s-" + v.c, "k-" + v.k);
    if (h.t.textContent !== v.t) h.t.textContent = v.t;
    if (h.sub.textContent !== (v.s || "")) h.sub.textContent = v.s || "";
    h.sub.classList.toggle("hidden", !v.s);
    const sh = v.short || v.t;
    if (h.short.textContent !== sh) h.short.textContent = sh;
    const hasProg = typeof v.prog === "number";
    h.prog.classList.toggle("hidden", !hasProg);
    if (hasProg && h.prog.style && typeof h.prog.style.setProperty === "function") h.prog.style.setProperty("--p", `${v.prog}%`);
    const label = v.aria + (ariaSuffix || "");
    host.setAttribute("aria-label", label);
    host.title = v.aria;
  }
  window.cwStatusIcons = { carSvg, webSvg, carView, webView, apply };
})();
