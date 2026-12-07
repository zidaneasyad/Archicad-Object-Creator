// Builds the settings form from /settings/schema, so the UI mirrors the server and needs no hand-kept field list.
const GROUPS = [
  ["output", "Library part", true], ["import", "Import", true], ["simplify", "Simplify", true],
  ["plan", "2D plan", false], ["object", "Object parameters", false], ["attributes", "Archicad attributes", false],
];
const LABELS = {
  lod_default: { 0: "Auto", 1: "Detailed", 2: "Medium", 3: "Simple" },
  plan_display: { 1: "Projected (live)", 2: "Symbolic (baked)" },
  show_projection: { 1: "To floor plan range", 2: "Entire element" },
  origin: { bottom_center: "Bottom centre", min_corner: "Min corner", bottom_back_left: "Bottom back left" },
  up_axis: { auto: "Auto" }, unit: { auto: "Auto" },
  plan_quality: { full: "Full", compressed: "Compressed" },
};
const lab = (f, v) => (LABELS[f.name] && LABELS[f.name][v] !== undefined) ? LABELS[f.name][v] : (f.name === "rotate_z_deg" ? v + "°" : String(v));

export class SettingsForm {
  constructor(host, schema, onChange) {
    this.host = host; this.fields = schema.fields; this.onChange = onChange; this.ctl = {}; this.placeholder = "";
    this.open = new Set(GROUPS.filter((g) => g[2]).map((g) => g[0]));
  }
  render(settings, mode) {
    this.ctl = {};
    for (const d of this.host.querySelectorAll("details")) { d.open ? this.open.add(d.dataset.id) : this.open.delete(d.dataset.id); }
    this.host.textContent = "";
    for (const [gid, title] of GROUPS) {
      const fs = this.fields.filter((f) => f.group === gid && f.modes.includes(mode));
      if (!fs.length) continue;
      const d = document.createElement("details");
      d.className = "grp"; d.dataset.id = gid; d.open = this.open.has(gid);
      const s = document.createElement("summary"); s.textContent = title; d.append(s);
      for (const f of fs) d.append(this._field(f, settings[f.name]));
      this.host.append(d);
    }
  }
  setPlaceholder(p) { this.placeholder = p; const c = this.ctl.archicad_name; if (c) c.el.placeholder = p; }
  set(name, v) {
    const c = this.ctl[name]; if (!c) return;
    if (c.kind === "bool") c.el.checked = !!v; else if (c.kind === "list") c.el.value = (v || []).join("\n");
    else { c.el.value = v; if (c.rng) c.rng.value = v; }
  }
  _field(f, val) {
    const w = document.createElement("div"); w.className = "fld";
    const id = "f_" + f.name;
    const l = document.createElement("label"); l.htmlFor = id; l.textContent = f.name === "budget_mb" ? "Size limit (MB)" : f.label; w.append(l);
    const emit = (v) => this.onChange(f.name, v);
    let el;
    if (f.type === "bool") {
      el = Object.assign(document.createElement("input"), { type: "checkbox", id, checked: !!val });
      el.onchange = () => emit(el.checked); this.ctl[f.name] = { kind: "bool", el }; w.append(el);
    } else if (f.type === "enum") {
      el = Object.assign(document.createElement("select"), { id });
      for (const o of f.enum) el.add(new Option(lab(f, o), String(o)));
      el.value = String(val);
      el.onchange = () => emit(typeof f.enum[0] === "number" ? Number(el.value) : el.value);
      this.ctl[f.name] = { kind: "enum", el }; w.append(el);
    } else if (f.type === "string") {
      w.classList.add("wide");
      el = Object.assign(document.createElement("input"), { type: "text", id, value: val || "", placeholder: this.placeholder });
      el.onchange = () => emit(el.value); this.ctl[f.name] = { kind: "text", el }; w.append(el);
    } else if (f.type === "list") {
      w.classList.add("wide");
      el = Object.assign(document.createElement("textarea"), { id, rows: 2, value: (val || []).join("\n"), placeholder: "One folder per line" });
      el.onchange = () => emit(el.value.split("\n").map((s) => s.trim()).filter(Boolean));
      this.ctl[f.name] = { kind: "list", el }; w.append(el);
    } else {
      el = Object.assign(document.createElement("input"), { type: "number", id, value: val, min: f.min, max: f.max, step: f.step || (f.type === "int" ? 1 : "any") });
      const send = () => { const n = Number(el.value); if (el.value !== "" && !isNaN(n)) emit(f.type === "int" ? Math.round(n) : n); };
      el.onchange = send; this.ctl[f.name] = { kind: "num", el };
      const right = document.createElement("span");
      right.append(el);
      if (f.unit && f.name !== "budget_mb") { const u = document.createElement("span"); u.className = "unit"; u.textContent = f.unit; right.append(u); }
      w.append(right);
      if (f.min !== undefined && f.max !== undefined && f.step) {
        const r = Object.assign(document.createElement("input"), { type: "range", min: f.min, max: f.max, step: f.step, value: val });
        r.setAttribute("aria-label", f.label);
        r.oninput = () => { el.value = r.value; send(); };
        el.addEventListener("input", () => { r.value = el.value; });
        this.ctl[f.name].rng = r;
        const rw = document.createElement("div"); rw.className = "rng"; rw.append(r); w.append(rw);
      }
    }
    if (f.name === "budget_mb") this._budgetExtras(f, w, val, emit);
    else if (f.help) { const h = document.createElement("div"); h.className = "help"; h.textContent = f.help; w.append(h); }
    return w;
  }
  // Size limit: "No limit" checkbox (sends 0) and a hint when the limit is above 2 MB (or off).
  _budgetExtras(f, w, val, emit) {
    const c = this.ctl[f.name]; let last = val > 0 ? val : 2;
    const row = document.createElement("label"); row.className = "nolimit";
    const cb = Object.assign(document.createElement("input"), { type: "checkbox", id: "f_budget_nolimit", checked: !(val > 0) });
    row.append(cb, " No limit");
    const hint = document.createElement("div"); hint.className = "help warnish"; hint.textContent = "Large library parts slow Archicad down.";
    const sync = (v) => {
      const off = !(Number(v) > 0); if (Number(v) > 0) last = Number(v);
      cb.checked = off; c.el.disabled = off; if (c.rng) c.rng.disabled = off;
      hint.hidden = !(off || Number(v) > 2);
    };
    c.sync = sync;
    cb.onchange = () => {
      if (cb.checked) { emit(0); sync(0); } else { c.el.value = last; if (c.rng) c.rng.value = last; emit(last); sync(last); }
    };
    c.el.addEventListener("input", () => { const n = Number(c.el.value); if (c.el.value !== "" && !isNaN(n)) sync(n); });
    if (c.rng) c.rng.addEventListener("input", () => sync(Number(c.rng.value)));
    sync(val);
    w.append(row, hint);
    const h = document.createElement("div"); h.className = "help"; h.textContent = f.help || ""; if (f.help) w.append(h);
  }
}
