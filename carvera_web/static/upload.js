"use strict";
// Chunked file uploads (remote access through the relay has a request size limit).
// A multipart request whose file is larger than /api/info.limits.chunk_threshold (or whose files together do
// not fit into limits.max_request_bytes) first sends that file through the chunk API:
//   POST /api/uploads {filename, size, field} -> {id, chunk_bytes}
//   PUT  /api/uploads/{id}?offset=N  (application/octet-stream, one slice of at most chunk_bytes)
// and the original multipart request then carries a text part `upload_ref` = id instead of the file.
// No limits from the server (older hub) -> nothing is chunked.
// The transport (CSRF header, identity header, error objects) comes from app.js as `req`.
const cwUpload = (() => {
  const RETRIES = 3;                 // per chunk, after the first try
  const DEFAULT_CHUNK = 8 * 1048576;
  const FINAL_OVERHEAD = 64 * 1024;  // weight of the final request in the progress bar when it has no files left

  function isFile(v) { return !!v && typeof v === "object" && typeof v.slice === "function" && typeof v.size === "number"; }
  function abortError() { const e = new Error("Nahrávání zrušeno."); e.code = "aborted"; e.name = "AbortError"; return e; }
  function sleep(ms, signal) {
    return new Promise((resolve, reject) => {
      if (signal && signal.aborted) { reject(abortError()); return; }
      const t = setTimeout(resolve, ms);
      if (signal) signal.addEventListener("abort", () => { clearTimeout(t); reject(abortError()); }, { once: true });
    });
  }
  // a chunk is worth sending again after a network error / server-side trouble, not after a refusal
  function retryable(e) {
    if (!e || e.code === "aborted") return false;
    if (e.code === "network" || !e.status) return true;
    return e.status >= 500 || e.status === 408 || e.status === 429;
  }

  // Which entries of the form go through the chunk API: every file above the threshold, then (largest first)
  // more files while the rest would not fit into one request. Returns a Set of entry indexes.
  function pickChunked(entries, limits) {
    const th = Number(limits && limits.chunk_threshold);
    const maxReq = Number(limits && limits.max_request_bytes);
    const out = new Set();
    if (!(th > 0)) return out;
    entries.forEach(([, v], i) => { if (isFile(v) && v.size > th) out.add(i); });
    if (maxReq > 0) {
      const budget = maxReq * 0.95; // multipart headers + text parts
      const rest = entries.map(([, v], i) => [i, isFile(v) ? v.size : 0]).filter(([i, s]) => s > 0 && !out.has(i)).sort((a, b) => b[1] - a[1]);
      let sum = rest.reduce((a, [, s]) => a + s, 0);
      for (const [i, s] of rest) { if (sum <= budget) break; out.add(i); sum -= s; }
    }
    return out;
  }

  // One file through the chunk API; onBytes(sent bytes of this file). Returns the upload id.
  async function sendFile(req, field, file, chunkBytes, onBytes, signal) {
    const s = await req("POST", "/api/uploads", { filename: file.name, size: file.size, field }, { signal });
    const id = s && s.id;
    if (!id) { const e = new Error("Server nevrátil číslo nahrávání."); e.code = "invalid_body"; throw e; }
    const step = Math.max(1, Number(s.chunk_bytes) > 0 ? Number(s.chunk_bytes) : chunkBytes);
    const url = `/api/uploads/${encodeURIComponent(id)}`;
    let off = 0;
    try {
      while (off < file.size) {
        const end = Math.min(file.size, off + step);
        for (let tries = 0; ; tries++) {
          if (signal && signal.aborted) throw abortError();
          try {
            const at = off;
            const r = await req("PUT", `${url}?offset=${at}`, file.slice(at, end),
              { signal, octet: true, onProgress: (loaded) => onBytes(at + Math.min(loaded, end - at)) });
            const got = r && Number.isFinite(r.received) ? r.received : end;
            off = got > off && got <= file.size ? got : end;
            break;
          } catch (e) {
            // the server already has a different part (e.g. a retry after a lost answer): continue from there
            const got = e && e.data && Number.isFinite(e.data.received) ? e.data.received : null;
            if (e && e.status === 409 && got !== null && got >= 0 && got <= file.size && tries < RETRIES) { off = got; break; }
            if (tries >= RETRIES || !retryable(e)) throw e;
            await sleep(700 * (tries + 1), signal);
          }
        }
        onBytes(off);
      }
    } catch (e) {
      req("DELETE", url, undefined, { quiet: true }).catch(() => {});
      throw e;
    }
    return id;
  }

  // Sends the form built by makeFd(): big files first through the chunk API, then post(build, onFraction)
  // with build() = the same form with `upload_ref` parts. onProgress(0…1) covers both.
  // opts: {limits, req, post, onProgress, signal}
  async function sendForm(makeFd, opts) {
    const { limits, req, post, onProgress, signal } = opts;
    const entries = [...makeFd().entries()];
    const chunked = pickChunked(entries, limits);
    if (!chunked.size) return post(makeFd, onProgress);
    const chunkBytes = Number(limits && limits.chunk_bytes) > 0 ? Number(limits.chunk_bytes) : DEFAULT_CHUNK;
    const bigBytes = [...chunked].reduce((a, i) => a + entries[i][1].size, 0);
    const restBytes = entries.reduce((a, [, v], i) => a + (isFile(v) && !chunked.has(i) ? v.size : 0), 0) + FINAL_OVERHEAD;
    const total = bigBytes + restBytes;
    const report = (b) => { if (onProgress) onProgress(Math.max(0, Math.min(1, b / total))); };
    const refs = new Map();
    let base = 0;
    try {
      for (const i of chunked) {
        const [field, file] = entries[i];
        refs.set(i, await sendFile(req, field, file, chunkBytes, (b) => report(base + b), signal));
        base += file.size;
      }
    } catch (e) {
      for (const id of refs.values()) req("DELETE", `/api/uploads/${encodeURIComponent(id)}`, undefined, { quiet: true }).catch(() => {});
      throw e;
    }
    if (signal && signal.aborted) throw abortError();
    const build = () => {
      const fd = new FormData();
      entries.forEach(([k, v], i) => {
        if (refs.has(i)) fd.append("upload_ref", refs.get(i));
        else if (isFile(v)) fd.append(k, v, v.name);
        else fd.append(k, v);
      });
      return fd;
    };
    try {
      return await post(build, (p) => report(bigBytes + p * restBytes));
    } catch (e) {
      // an unused upload would wait on the server for an hour; a used one is gone already (404 is fine)
      for (const id of refs.values()) req("DELETE", `/api/uploads/${encodeURIComponent(id)}`, undefined, { quiet: true }).catch(() => {});
      throw e;
    }
  }

  return Object.freeze({ sendForm, pickChunked, isFile, abortError });
})();
if (typeof window !== "undefined") window.cwUpload = cwUpload;
