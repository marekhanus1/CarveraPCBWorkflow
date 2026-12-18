"use strict";
// Carvera Hub – zoomable / pannable SVG preview (board layers, toolpaths).
// The SVG comes from the server as a file and is shown via <img src> (never inlined).
// Zoom changes the image's layout size (crisp re-rasterisation), pan is a CSS translate.
// Ctrl/⌘ + wheel (or wheel after a click into the preview) = zoom at the cursor; a plain wheel scrolls
// the page (a hint says how to zoom). Drag = pan, two fingers = pinch, double click / "Celá" = fit.
// The image is fitted when it loads and again whenever the preview gets its size (a folded step
// opened, a layout change) until the user zooms / pans.
//
// cwPreview({
//   url(layersOn: string[], opts) -> string     // image URL for the current toggles
//   layers: [{key, label, on, cls}]              // optional layer toggles
//   toggles: [{key, label, on}]                  // optional extra boolean toggles (opts[key])
//   size: "W × H mm" | ""                        // size label
//   alt: string, height: css size (default 340px)
// }) -> { el, refresh(), setSize(text), fit(), setUrlBuilder(fn) }

function cwPreview(opts) {
  const mk = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
  const st = { s: 1, x: 0, y: 0, nw: 0, nh: 0, userMoved: false, loaded: false, needFit: true };
  const layers = (opts.layers || []).map((l) => Object.assign({}, l));
  const toggles = (opts.toggles || []).map((t) => Object.assign({}, t));
  let urlFn = opts.url;

  const root = mk("div", "pv");
  const bar = mk("div", "pv-bar");
  const lay = mk("div", "pv-layers");
  lay.setAttribute("role", "group");
  lay.setAttribute("aria-label", "Vrstvy náhledu");
  function toggleBtn(item) {
    const b = mk("button", "pv-tog" + (item.cls ? " " + item.cls : ""), item.label);
    b.type = "button";
    const sync = () => { b.setAttribute("aria-pressed", item.on ? "true" : "false"); b.classList.toggle("on", !!item.on); };
    sync();
    b.onclick = () => { item.on = !item.on; sync(); load(); };
    return b;
  }
  layers.forEach((l) => lay.append(toggleBtn(l)));
  toggles.forEach((t) => lay.append(toggleBtn(t)));
  const size = mk("span", "pv-size", opts.size || "");
  const zoomBox = mk("div", "pv-zoom");
  const bMinus = mk("button", "btn sm ghost icon-btn", "−"); bMinus.type = "button"; bMinus.title = "Oddálit"; bMinus.setAttribute("aria-label", "Oddálit");
  const bPlus = mk("button", "btn sm ghost icon-btn", "+"); bPlus.type = "button"; bPlus.title = "Přiblížit"; bPlus.setAttribute("aria-label", "Přiblížit");
  const bFit = mk("button", "btn sm ghost pv-fit", "Celá"); bFit.type = "button"; bFit.title = "Zobrazit celou desku";
  zoomBox.append(bMinus, bPlus, bFit);
  bar.append(lay, mk("span", "spacer"), size, zoomBox);

  const vp = mk("div", "pv-vp");
  vp.tabIndex = 0;
  vp.setAttribute("role", "img");
  vp.setAttribute("aria-label", opts.alt || "Náhled");
  if (opts.height) vp.style.height = opts.height;
  const stage = mk("div", "pv-stage");
  const img = mk("img");
  img.alt = opts.alt || "Náhled";
  img.draggable = false;
  img.decoding = "async";
  stage.append(img);
  const status = mk("div", "pv-status", "Načítám náhled…");
  const wheelHint = mk("div", "pv-hint hidden", "Pro přiblížení drž Ctrl (⌘) a toč kolečkem, nebo klikni do náhledu.");
  wheelHint.setAttribute("aria-hidden", "true");
  vp.append(stage, status, wheelHint);
  root.append(bar, vp);
  if (!layers.length && !toggles.length) lay.classList.add("hidden");

  function apply() {
    img.style.width = (st.nw * st.s) + "px";
    img.style.height = (st.nh * st.s) + "px";
    stage.style.transform = `translate(${st.x}px, ${st.y}px)`;
  }
  function fit() {
    const w = vp.clientWidth, h = vp.clientHeight;
    // not laid out yet (folded step, hidden tab): fit as soon as the preview gets a size
    if (!st.nw || !st.nh || !w || !h) { st.needFit = true; return; }
    st.needFit = false;
    st.s = Math.min(w / st.nw, h / st.nh) * 0.94;
    st.x = (w - st.nw * st.s) / 2;
    st.y = (h - st.nh * st.s) / 2;
    st.userMoved = false;
    apply();
  }
  function zoomAt(factor, cx, cy) {
    if (!st.nw) return;
    const ns = Math.max(0.02, Math.min(st.s * factor, 400));
    const f = ns / st.s;
    st.x = cx - (cx - st.x) * f;
    st.y = cy - (cy - st.y) * f;
    st.s = ns;
    st.userMoved = true;
    apply();
  }
  const center = () => [vp.clientWidth / 2, vp.clientHeight / 2];
  bPlus.onclick = () => zoomAt(1.4, ...center());
  bMinus.onclick = () => zoomAt(1 / 1.4, ...center());
  bFit.onclick = fit;
  vp.addEventListener("dblclick", fit);
  let hintTimer = null;
  vp.addEventListener("wheel", (e) => {
    // a plain wheel over the preview scrolls the page; zoom with Ctrl/⌘ (trackpad pinch sends ctrlKey)
    // or once the preview is active (clicked / focused)
    if (!(e.ctrlKey || e.metaKey) && document.activeElement !== vp) {
      wheelHint.classList.remove("hidden");
      clearTimeout(hintTimer);
      hintTimer = setTimeout(() => wheelHint.classList.add("hidden"), 1500);
      return;
    }
    e.preventDefault();
    wheelHint.classList.add("hidden");
    const r = vp.getBoundingClientRect();
    zoomAt(Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0015)), e.clientX - r.left, e.clientY - r.top);
  }, { passive: false });
  vp.addEventListener("keydown", (e) => {
    const k = e.key;
    if (k === "+" || k === "=") zoomAt(1.25, ...center());
    else if (k === "-") zoomAt(0.8, ...center());
    else if (k === "0") fit();
    else if (k.startsWith("Arrow")) {
      const d = 40;
      if (k === "ArrowLeft") st.x += d; if (k === "ArrowRight") st.x -= d;
      if (k === "ArrowUp") st.y += d; if (k === "ArrowDown") st.y -= d;
      st.userMoved = true; apply();
    } else return;
    e.preventDefault();
  });
  // pointer pan + pinch
  const ptrs = new Map();
  let pinch = null;
  vp.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    vp.setPointerCapture(e.pointerId);
    ptrs.set(e.pointerId, { x: e.clientX, y: e.clientY });
    vp.classList.add("grabbing");
    if (ptrs.size === 2) {
      const [a, b] = [...ptrs.values()];
      pinch = { d: Math.hypot(a.x - b.x, a.y - b.y) || 1 };
    }
  });
  vp.addEventListener("pointermove", (e) => {
    const p = ptrs.get(e.pointerId);
    if (!p) return;
    if (ptrs.size === 1) {
      st.x += e.clientX - p.x; st.y += e.clientY - p.y; st.userMoved = true;
      p.x = e.clientX; p.y = e.clientY;
      apply();
      return;
    }
    p.x = e.clientX; p.y = e.clientY;
    if (ptrs.size === 2 && pinch) {
      const [a, b] = [...ptrs.values()];
      const d = Math.hypot(a.x - b.x, a.y - b.y) || 1;
      const r = vp.getBoundingClientRect();
      zoomAt(d / pinch.d, (a.x + b.x) / 2 - r.left, (a.y + b.y) / 2 - r.top);
      pinch.d = d;
    }
  });
  const up = (e) => {
    ptrs.delete(e.pointerId);
    if (ptrs.size < 2) pinch = null;
    if (!ptrs.size) vp.classList.remove("grabbing");
  };
  vp.addEventListener("pointerup", up);
  vp.addEventListener("pointercancel", up);

  img.addEventListener("load", () => {
    const first = !st.loaded;
    let nw = img.naturalWidth, nh = img.naturalHeight;
    if (!nw || !nh) { nw = 800; nh = 600; } // SVG without intrinsic size
    const changed = nw !== st.nw || nh !== st.nh;
    st.nw = nw; st.nh = nh; st.loaded = true;
    img.style.visibility = "";
    status.classList.add("hidden");
    vp.classList.remove("err");
    if (first || changed || !st.userMoved || st.needFit) fit(); else apply();
  });
  img.addEventListener("error", () => {
    // one retry (the server may be rendering the same preview for another request right now)
    const src = img.getAttribute("src") || "";
    if (src && !src.includes("retry=1")) {
      setTimeout(() => { if (img.getAttribute("src") === src) img.src = src + (src.includes("?") ? "&" : "?") + "retry=1"; }, 600);
      return;
    }
    status.textContent = "Náhled nejde načíst.";
    status.classList.remove("hidden");
    vp.classList.add("err");
    img.style.visibility = "hidden"; // V4-03: no broken-image icon under the message
  });
  if (window.ResizeObserver) new ResizeObserver(() => { if (st.loaded && (!st.userMoved || st.needFit)) fit(); }).observe(vp);
  // pointerdown focuses the viewport (tabindex) = "active": the wheel zooms until focus leaves

  function load() {
    const on = layers.filter((l) => l.on).map((l) => l.key);
    const o = {};
    toggles.forEach((t) => { o[t.key] = !!t.on; });
    const url = urlFn(on, o);
    if (!url) { status.textContent = "Náhled není k dispozici."; status.classList.remove("hidden"); img.removeAttribute("src"); return; }
    if (!st.loaded) { status.textContent = "Načítám náhled…"; status.classList.remove("hidden"); }
    if (img.getAttribute("src") !== url) img.src = url;
  }
  load();
  return {
    el: root,
    refresh: load,
    fit,
    setSize(text) { size.textContent = text || ""; },
    setUrlBuilder(fn) { urlFn = fn; load(); },
  };
}
