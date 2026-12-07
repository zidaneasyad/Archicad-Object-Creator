// Thin client for docs/V2_API.md. The token cookie is sent by the browser; this code never sees it.
export class ApiError extends Error {
  constructor(status, body) {
    const e = (body && body.error) || {};
    super(e.message || `HTTP ${status}`);
    this.status = status; this.code = e.code || "http_" + status; this.detail = e.detail || {};
  }
}

export async function api(method, path, body) {
  const init = { method, headers: {} };
  if (body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body); }
  const r = await fetch("/api/v1" + path, init);
  if (r.status === 204) return null;
  let data = null;
  try { data = await r.json(); } catch { /* empty body */ }
  if (!r.ok) throw new ApiError(r.status, data);
  return data;
}
export const get = (p) => api("GET", p);
export const post = (p, b) => api("POST", p, b === undefined ? {} : b);
export const put = (p, b) => api("PUT", p, b);
export const patch = (p, b) => api("PATCH", p, b);

export async function fetchBuffer(url) {
  const r = await fetch(url);
  if (!r.ok) { let d = null; try { d = await r.json(); } catch { /* */ } throw new ApiError(r.status, d); }
  return r.arrayBuffer();
}
export async function fetchText(url) {
  const r = await fetch(url);
  if (!r.ok) throw new ApiError(r.status, null);
  return r.text();
}

// PUT one file as a raw body, with byte progress.
export function putFile(uploadId, relpath, file, onBytes) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    const url = `/api/v1/uploads/${uploadId}/files/` + relpath.split("/").map(encodeURIComponent).join("/");
    x.open("PUT", url);
    x.upload.onprogress = (e) => onBytes && onBytes(e.loaded);
    x.onload = () => {
      let d = null; try { d = JSON.parse(x.responseText); } catch { /* */ }
      x.status < 300 ? resolve(d) : reject(new ApiError(x.status, d));
    };
    x.onerror = () => reject(new Error("upload failed: network error"));
    x.send(file);
  });
}

// One SSE stream. EventSource reconnects by itself and replays via Last-Event-ID.
export function openEvents(h) {
  const es = new EventSource("/api/v1/events");
  for (const k of ["hello", "job", "archicad", "asset", "resync"]) {
    es.addEventListener(k, (ev) => { let d = {}; try { d = JSON.parse(ev.data); } catch { /* */ } h[k] && h[k](d); });
  }
  es.onerror = () => h.down && h.down();
  es.onopen = () => h.up && h.up();
  return es;
}
