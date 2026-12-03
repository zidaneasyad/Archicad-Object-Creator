// SVG plan viewer: pan/zoom via viewBox, UI-drawn adaptive grid and scale bar (the file contains neither).
const NS = "http://www.w3.org/2000/svg";

export class PlanView {
  constructor(layer, overlay, note) {
    this.layer = layer; this.ov = overlay; this.note = note;
    this.svg = null; this.vb0 = null; this.v = null;
    this.opt = { grid: true, scale: true };
    layer.addEventListener("wheel", (e) => this._wheel(e), { passive: false });
    layer.addEventListener("pointerdown", (e) => this._down(e));
    layer.addEventListener("pointermove", (e) => this._move(e));
    layer.addEventListener("pointerup", (e) => this._up(e));
    new ResizeObserver(() => { this.svg && this._apply(); }).observe(layer);
  }

  load(text) {
    this.layer.textContent = ""; this.svg = null;
    if (!text) { this._overlay(); return; }
    const doc = new DOMParser().parseFromString(text, "image/svg+xml");
    const svg = document.importNode(doc.documentElement, true);
    svg.removeAttribute("width"); svg.removeAttribute("height");
    svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
    this.layer.append(svg); this.svg = svg;
    const vb = (svg.getAttribute("viewBox") || "0 0 100 100").split(/[\s,]+/).map(Number);
    this.vb0 = { x: vb[0], y: vb[1], w: vb[2], h: vb[3] };
    this.fit();
  }

  fit() {
    if (!this.svg) return;
    const W = this.layer.clientWidth || 1, H = this.layer.clientHeight || 1, b = this.vb0;
    const w = Math.max(b.w * 1.25, b.h * 1.25 * W / H);
    this.v = { cx: b.x + b.w / 2, cy: b.y + b.h / 2, w };
    this._apply();
  }
  setOpt(k, on) { this.opt[k] = on; this._overlay(); }

  _rect() { const W = this.layer.clientWidth || 1, H = this.layer.clientHeight || 1, h = this.v.w * H / W; return { x: this.v.cx - this.v.w / 2, y: this.v.cy - h / 2, w: this.v.w, h, W, H }; }
  _apply() {
    if (!this.svg || !this.v) return;
    const r = this._rect(); this.svg.setAttribute("viewBox", `${r.x} ${r.y} ${r.w} ${r.h}`);
    this.layer.style.setProperty("--dimfs", (12 * r.w / r.W) + "px");     // keep dimension text ~12 screen px
    this._overlay();
  }
  _wheel(e) {
    if (!this.svg) return; e.preventDefault();
    const r = this._rect(), box = this.layer.getBoundingClientRect();
    const px = (e.clientX - box.left) / r.W, py = (e.clientY - box.top) / r.H;
    const mx = r.x + px * r.w, my = r.y + py * r.h, k = Math.exp(e.deltaY * 0.0015);
    const nw = Math.min(Math.max(r.w * k, this.vb0.w * 0.005), this.vb0.w * 40);
    const kk = nw / r.w, nh = r.h * kk;
    this.v = { cx: mx - (px - .5) * nw + 0, cy: my - (py - .5) * nh, w: nw };
    this._apply();
  }
  _down(e) { if (!this.svg) return; this.drag = { x: e.clientX, y: e.clientY, v: { ...this.v } }; this.layer.setPointerCapture(e.pointerId); this.layer.classList.add("drag"); }
  _move(e) {
    if (!this.drag) return; const r = this._rect(), s = r.w / r.W;
    this.v = { ...this.drag.v, cx: this.drag.v.cx - (e.clientX - this.drag.x) * s, cy: this.drag.v.cy - (e.clientY - this.drag.y) * s };
    this._apply();
  }
  _up() { this.drag = null; this.layer.classList.remove("drag"); }

  _overlay() {
    const ov = this.ov, W = this.layer.clientWidth, H = this.layer.clientHeight;
    ov.setAttribute("viewBox", `0 0 ${W} ${H}`); ov.textContent = "";
    if (!this.svg || !this.v || !W) return;
    const r = this._rect(), s = W / r.w;                 // px per mm
    const css = getComputedStyle(document.documentElement);
    const line = css.getPropertyValue("--grid").trim(), faint = css.getPropertyValue("--grid2").trim(), ink = css.getPropertyValue("--muted").trim(), strong = css.getPropertyValue("--ink").trim();
    const add = (tag, attrs, txt) => { const e = document.createElementNS(NS, tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (txt !== undefined) e.textContent = txt; ov.append(e); return e; };
    if (this.opt.grid) {
      const step = niceMm(60 / s), minor = step / 5, big = step;
      const lines = (st, col, label) => {
        for (let X = Math.ceil(r.x / st) * st; X <= r.x + r.w; X += st) { const x = (X - r.x) * s; add("line", { x1: x, y1: 0, x2: x, y2: H, stroke: col, "stroke-width": label ? 1 : .6 }); if (label) add("text", { x: x + 3, y: H - 6, fill: ink, "font-size": 10.5 }, fmt(X)); }
        for (let Y = Math.ceil(r.y / st) * st; Y <= r.y + r.h; Y += st) { const y = (Y - r.y) * s; add("line", { x1: 0, y1: y, x2: W, y2: y, stroke: col, "stroke-width": label ? 1 : .6 }); if (label) add("text", { x: 4, y: y - 3, fill: ink, "font-size": 10.5 }, fmt(-Y)); }
      };
      if (minor * s > 9) lines(minor, faint, false);
      lines(big, line, true);
    }
    if (this.opt.scale) {
      const L = niceMm(110 / s), x0 = 18, y0 = H - 34, w = L * s;
      add("rect", { x: x0 - 8, y: y0 - 16, width: w + 16, height: 38, rx: 5, fill: css.getPropertyValue("--panel").trim(), "fill-opacity": .85 });
      add("path", { d: `M${x0} ${y0}h${w}M${x0} ${y0 - 5}v10M${x0 + w / 2} ${y0 - 3}v6M${x0 + w} ${y0 - 5}v10`, stroke: strong, "stroke-width": 1.5, fill: "none" });
      add("text", { x: x0, y: y0 + 16, fill: strong, "font-size": 11 }, L >= 1000 ? `${L / 1000} m` : `${L} mm`);
    }
  }
}

function niceMm(x) {
  const p = Math.pow(10, Math.floor(Math.log10(Math.max(x, 1e-6)))), f = x / p;
  return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * p;
}
const fmt = (v) => (Math.abs(v) < 1e-9 ? "0" : String(Math.round(v * 100) / 100));
