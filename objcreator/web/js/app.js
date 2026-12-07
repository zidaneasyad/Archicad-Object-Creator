// Object Creator web UI. Talks only to the API in docs/V2_API.md.
import { api, get, post, put, patch, fetchBuffer, fetchText, putFile, openEvents, ApiError } from "./api.js";
import { SettingsForm } from "./settingsui.js";
import { Viewport, heatColor, THREE_REVISION } from "./viewer.js";
import { PlanView } from "./plan.js";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const LOD_NAMES = { 1: "Detailed", 2: "Medium", 3: "Simple" };

// ------------------------------------------------------------------ state
const S = {
  version: null, schema: null, fields: {}, prefs: {}, ac: null, instance: null,
  settings: {}, source: null, upload: null,
  asset: null, fit: null, plan: null, planJson: null, build: null,
  tab: "3d", panel: "settings", layout: "split", lod: 2, view: "persp", heat: false, wire: false,
  jobs: {}, active: {}, dirty: new Set(), loadingOriginal: false,
  ignore: new Set(), analysis: null, leanDismissed: new Set(), bigDismissed: new Set(), buildTooBig: null,
};
const ASIS_WARN_BYTES = 100 * 1048576;      // objcreator/build.py ASIS_WARN_BYTES
const hash = Object.fromEntries(new URLSearchParams(location.hash.slice(1)));
const waiters = {};

// ------------------------------------------------------------------ small helpers
function msg(text, kind = "") { const m = $("#msg"); m.textContent = text; m.className = "msg " + kind; if (kind === "ok") setTimeout(() => { if (m.textContent === text) m.textContent = ""; }, 12000); }
function fail(e) { console.error(e); msg(e instanceof ApiError ? `${e.message}` : String(e.message || e), "err"); }
const mb = (b) => (b / 1048576).toFixed(b < 1048576 ? 2 : 1) + " MB";
const kb = (b) => (b >= 1048576 ? mb(b) : Math.round(b / 1024) + " kB");
const num = (n) => Number(n).toLocaleString("en-US");
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
function el(tag, props = {}, ...kids) { const e = Object.assign(document.createElement(tag), props); e.append(...kids.filter((k) => k !== null && k !== undefined)); return e; }

// ------------------------------------------------------------------ viewports
const vpA = new Viewport($("#vpA"), (v) => link(v));
const vpB = new Viewport($("#vpB"), (v) => link(v));
function link(from) { const to = from === vpA ? vpB : vpA; if (to.model && S.layout === "split") to.setState(from.getState()); }
const plan = new PlanView($("#planLayer"), $("#planOverlay"), $("#planNote"));

// ------------------------------------------------------------------ theme
function applyTheme(t) {
  const root = document.documentElement;
  if (t === "light" || t === "dark") root.dataset.theme = t; else delete root.dataset.theme;
  vpA.theme(); vpB.theme(); plan._overlay();
}
$("#themeBtn").onclick = () => {
  const dark = getComputedStyle(document.documentElement).colorScheme === "dark";
  const t = dark ? "light" : "dark"; applyTheme(t); S.prefs.theme = t; put("/prefs", { theme: t }).catch(() => {});
};

// ------------------------------------------------------------------ settings
let form;
function mode() { return S.settings.mode; }

function onSetting(name, value) {
  S.settings[name] = value; S.dirty.add(name);
  if (name === "archicad_name") {
    post("/settings/normalise", { settings: S.settings }).then((r) => { S.settings = r.settings; form.set("archicad_name", S.settings.archicad_name); updateActions(); }).catch(() => {});
  }
  flush();
}
const flush = debounce(() => {
  const names = [...S.dirty]; S.dirty.clear();
  const inv = new Set(names.flatMap((n) => (S.fields[n] ? S.fields[n].invalidates : [])));
  if (!S.asset) return;
  if (names.includes("lean") && !S.settings.lean) { S.analysis = null; renderNotices(); submitAnalyse(); }
  if (inv.has("load")) return submitLoad();
  if (inv.has("fit")) return submitFit(inv.has("plan"));
  if (inv.has("plan")) return submitPlan();
  updateActions();
}, 400);

function setMode(m) {
  if (S.settings.mode === m) return;
  S.settings.mode = m;
  if (m === "asis") { S.settings.keep_textures = true; S.lod = 1; } else if (S.lod === 1 && S.settings.lod_default) S.lod = S.settings.lod_default;
  S.settings.full_textures = m === "asis";          // default per mode; the user can change it afterwards
  S.analysis = null; S.buildTooBig = null;
  renderModeTabs(); form.render(S.settings, m); form.setPlaceholder(S.asset ? S.asset.default_name : "");
  S.fit = null; renderLod(); renderStats(); vpB.clear();
  renderNotices(); updateActions();
  if (S.asset) { submitFit(false); submitAnalyse(); }
  put("/prefs", { last_mode: m }).catch(() => {});
}
function renderModeTabs() { $$(".modes button").forEach((b) => b.setAttribute("aria-selected", b.dataset.mode === mode())); }
$$(".modes button").forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));

// ------------------------------------------------------------------ upload / load
async function openFiles(entries) {          // entries: [{file, rel}]
  if (!entries.length) return;
  try {
    busy("Uploading…");
    const { upload_id } = await post("/uploads");
    const total = entries.reduce((a, e) => a + e.file.size, 0); let done = 0;
    for (const e of entries) {
      await putFile(upload_id, e.rel, e.file, (n) => { busy(`Uploading ${e.rel} ${Math.round(((done + n) / Math.max(total, 1)) * 100)}%`); });
      done += e.file.size;
    }
    const info = await get(`/uploads/${upload_id}`);
    const main = info.main_candidates[0];
    if (!main) throw new Error("None of these files is a supported 3D format.");
    S.upload = { id: upload_id, candidates: info.main_candidates };
    S.source = { upload_id, main };
    S.fileName = main;
    submitLoad();
  } catch (e) { busy(null); fail(e); }
}
function openPath(p) { S.upload = null; S.source = { path: p }; S.fileName = p.split(/[\\/]/).pop(); submitLoad(); }

async function submitLoad() {
  if (!S.source) return;
  S.asset = null; S.fit = null; S.plan = null; S.planJson = null; S.build = null; S.analysis = null; S.buildTooBig = null; plan.load(""); vpA.clear(); vpB.clear();
  renderAll();
  try {
    const j = await post("/jobs", { kind: "load", source: S.source, settings: S.settings, follow: ["fit", "plan", "analyse"] });
    S.jobs.load = j.job_id;
  } catch (e) { fail(e); }
}
async function submitFit(replan) {
  if (!S.asset) return;
  S.fit = S.fit && { ...S.fit, stale: true };
  try {
    const j = await post("/jobs", { kind: "fit", asset_id: S.asset.asset_id, settings: S.settings });
    S.jobs.fit = j.job_id;
    if (replan || S.planStale || S.jobs.plan) await submitPlan();     // a new fit cancels running/queued plans
  } catch (e) { fail(e); }
  renderStats();
}
async function submitAnalyse() {
  if (!S.asset || S.settings.lean) return;
  try { const j = await post("/jobs", { kind: "analyse", asset_id: S.asset.asset_id, settings: S.settings }); S.jobs.analyse = j.job_id; } catch (e) { console.warn(e); }
}
async function submitPlan() {
  if (!S.asset) return;
  try { const j = await post("/jobs", { kind: "plan", asset_id: S.asset.asset_id, settings: S.settings }); S.jobs.plan = j.job_id; S.planStale = false; } catch (e) { fail(e); }
}

// ------------------------------------------------------------------ events
function waitJob(id) {
  return new Promise((resolve, reject) => {
    waiters[id] = { resolve, reject };
    get(`/jobs/${id}`).then((j) => finishWaiter(j)).catch(() => {});
  });
}
function finishWaiter(j) {
  const w = waiters[j.job_id]; if (!w) return;
  if (j.state === "done") { delete waiters[j.job_id]; w.resolve(j); }
  else if (j.state === "failed" || j.state === "cancelled") { delete waiters[j.job_id]; const e = new ApiError(400, { error: j.error || { message: "Job " + j.state } }); e.code = (j.error && j.error.code) || j.state; w.reject(e); }
}

function onJob(j) {
  finishWaiter(j);
  if (S.ignore.has(j.job_id) || (!S.asset && j.kind !== "load" && j.asset_id)) { delete S.active[j.job_id]; renderJob(); return; }   // cleared
  if (j.state === "queued" || j.state === "running") S.active[j.job_id] = j; else delete S.active[j.job_id];
  renderJob();
  if (j.state === "failed" && !waiters[j.job_id] && ["load", "fit", "plan"].includes(j.kind)) { fail(new ApiError(500, { error: j.error })); }
  if (S.asset && j.asset_id && j.asset_id !== S.asset.asset_id && j.kind !== "load") return;
  if (j.state === "cancelled" || j.state === "failed") { if (S.jobs[j.kind] === j.job_id) S.jobs[j.kind] = null; if (j.kind === "plan" && j.state === "cancelled") S.planStale = !S.plan; busyIf(); return; }
  if (j.state !== "done") { busyIf(); return; }
  if (S.jobs[j.kind] === j.job_id) S.jobs[j.kind] = null;
  if (j.kind === "load") onLoaded(j.result);
  else if (j.kind === "fit") onFitted(j.result);
  else if (j.kind === "plan") onPlanned(j.result);
  else if (j.kind === "analyse") onAnalysed(j.result);
  busyIf();
}

async function onLoaded(a) {
  S.asset = a; S.fit = null; S.plan = null; S.build = null; S.planStale = false; S.analysis = null; S.buildTooBig = null;
  S.fileName = a.source.name || S.fileName;
  form.setPlaceholder(a.default_name);
  renderAll();
  try {
    const buf = await fetchBuffer(a.urls.original_glb);
    if (!S.asset || S.asset.asset_id !== a.asset_id) return;
    const box = await vpA.load(buf, a.aliases, vpB);
    vpA.setView(S.view === "persp" || !S.view ? "persp" : S.view);
    S.bbox = box; renderStats();
    $("#tagA").textContent = `Original · ${num(a.faces)} faces`;
    applyHashAfterLoad();
  } catch (e) { fail(e); }
}

async function onFitted(f) {
  S.fit = f; S.build = null;
  if (f.mode === "asis") S.lod = 1; else if (!f.levels[S.lod]) S.lod = 2;
  if (!S.lodTouched && f.mode === "optimise") S.lod = S.settings.lod_default || 2;
  if (S.lod === 0) S.lod = 2;
  renderLod(); renderStats(); renderNotices(); updateActions(); await showLod();
}
function onAnalysed(r) {
  if (!r || !S.asset || r.asset_id !== S.asset.asset_id || r.mode !== mode()) return;
  S.analysis = r; renderNotices();
}
async function showLod() {
  const f = S.fit; if (!f || !f.levels[S.lod]) return;
  try {
    const buf = await fetchBuffer(`/api/v1/fits/${f.fit_id}/lod/${S.lod}.glb?deviation=1`);
    if (S.fit !== f) return;
    await vpB.load(buf, S.asset && S.asset.aliases, vpA);
    vpB.setView(vpA.model ? vpA.dirName : "persp");
    if (vpA.model) vpB.setState(vpA.getState());
    const L = f.levels[S.lod];
    $("#tagB").textContent = `${f.mode === "asis" ? "As-is" : LOD_NAMES[S.lod]} · ${num(L.faces)} faces`;
    vpB.setWire(S.wire);
    refreshHeat();
    if (S.asset) for (const m of S.asset.materials) vpB.recolour(m.mid, m.color, m.transparency);
  } catch (e) { fail(e); }
}
async function onPlanned(p) {
  S.plan = p;
  try {
    const [svg, js] = await Promise.all([fetchText(p.urls ? p.urls.svg : `/api/v1/plans/${p.plan_id}.svg`), get(`/plans/${p.plan_id}.json`)]);
    if (S.plan !== p) return;
    S.planJson = js; plan.load(svg); renderStats();
    $("#planNote").textContent = `${js.dims.width_mm} × ${js.dims.depth_mm} mm · ${num(js.n_points)} points`;
  } catch (e) { fail(e); }
}

// ------------------------------------------------------------------ render: toolbar, LOD, heat
function renderLod() {
  const s = $("#lodSel"); s.textContent = "";
  const f = S.fit;
  const levels = mode() === "asis" ? [1] : [1, 2, 3];
  for (const n of levels) {
    const L = f && f.levels && f.levels[n];
    let t = mode() === "asis" ? "As-is" : LOD_NAMES[n];
    if (L) t += ` (${num(L.faces)})`;
    if (n === 1 && L && L.ratio !== undefined && L.ratio < 1 && mode() === "optimise") t = L.ratio === 0 ? "Detailed = Medium" : `Detailed ${Math.round(L.ratio * 100)} %`;
    s.add(new Option(t, String(n)));
  }
  s.value = String(S.lod); s.disabled = !f || mode() === "asis";
}
$("#lodSel").onchange = (e) => { S.lod = Number(e.target.value); S.lodTouched = true; showLod(); };

function refreshHeat() {
  const f = S.fit, L = f && f.levels[S.lod];
  const max = L ? L.heat_max_mm || 1 : 1;
  vpB.setHeat(S.heat, max);
  const lg = $("#legend");
  lg.hidden = !(S.heat && S.tab === "3d" && S.layout !== "orig");
  $("#legMax").textContent = (+max.toFixed(2)) + " mm"; $("#legMid").textContent = (+(max / 2).toFixed(2)) + " mm";
  $("#heatBtn").setAttribute("aria-pressed", S.heat);
  if (S.heat && f && vpB.model && !vpB.hasDeviation()) msg("This level carries no deviation data.", "");
}
$("#heatBtn").onclick = () => { S.heat = !S.heat; refreshHeat(); };
$("#wireBtn").onclick = () => { S.wire = !S.wire; vpA.setWire(S.wire); vpB.setWire(S.wire); $("#wireBtn").setAttribute("aria-pressed", S.wire); };

function setView(v) {
  S.view = v; $$("[data-view]").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
  vpA.setView(v); vpB.setView(v);
}
$$("[data-view]").forEach((b) => (b.onclick = () => setView(b.dataset.view)));
function setLayout(l) {
  S.layout = l; $("#stageBody").dataset.layout = l;
  $$("[data-layout]").forEach((b) => b.classList.toggle("on", b.dataset.layout === l));
  requestAnimationFrame(() => { vpA.resize(); vpB.resize(); if (l === "split" && vpA.model && vpB.model) vpB.setState(vpA.getState()); refreshHeat(); });
}
$$("[data-layout]").forEach((b) => (b.onclick = () => setLayout(b.dataset.layout)));
function setTab(t) {
  S.tab = t; $("#stageBody").dataset.tab = t; $(".stage").dataset.tab = t;
  $$("[data-tab]").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === t));
  requestAnimationFrame(() => { vpA.resize(); vpB.resize(); plan.svg && plan._apply(); refreshHeat(); });
}
$$(".seg [data-tab]").forEach((b) => (b.onclick = () => setTab(b.dataset.tab)));
function setPanel(p) {
  S.panel = p; $("#panelSettings").hidden = p !== "settings"; $("#panelMaterials").hidden = p !== "materials";
  $$("[data-panel]").forEach((b) => b.setAttribute("aria-selected", b.dataset.panel === p));
}
$$("[data-panel]").forEach((b) => (b.onclick = () => setPanel(b.dataset.panel)));

$$("[data-plan]").forEach((b) => {
  b.setAttribute("aria-pressed", "true");
  b.onclick = () => {
    const k = b.dataset.plan, on = b.getAttribute("aria-pressed") !== "true"; b.setAttribute("aria-pressed", on);
    if (k === "grid" || k === "scale") plan.setOpt(k, on); else $("#planLayer").classList.toggle("no-" + k, !on);
  };
});
$("[data-plan-act=fit]").onclick = () => plan.fit();

// ------------------------------------------------------------------ render: materials
const toHex = (c) => "#" + c.map((x) => Math.round(Math.min(1, Math.max(0, x)) * 255).toString(16).padStart(2, "0")).join("");
const fromHex = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);
const pushMat = {};
function renderMaterials() {
  const host = $("#panelMaterials"); host.textContent = "";
  const ms = S.asset ? S.asset.materials : [];
  $("#matCount").textContent = ms.length ? `(${ms.length})` : "";
  if (!ms.length) { host.append(el("div", { className: "none", textContent: "Materials appear once a model is loaded." })); return; }
  for (const m of ms) {
    const sw = el("div", { className: "sw" });
    if (m.texture) sw.style.backgroundImage = `url(${m.texture.url})`; else sw.style.background = toHex(m.color);
    const ci = el("input", { type: "color", value: toHex(m.color), title: "Colour" }); ci.setAttribute("aria-label", `Colour of ${m.name}`);
    sw.append(ci);
    const tr = el("input", { type: "range", min: 0, max: 1, step: 0.05, value: m.transparency }); tr.setAttribute("aria-label", `Transparency of ${m.name}`);
    const trv = el("span", { textContent: `${Math.round(m.transparency * 100)} % clear` });
    const send = debounce(async () => {
      try { await patch(`/assets/${S.asset.asset_id}/materials/${m.mid}`, { color: m.color, transparency: m.transparency }); S.build = null; } catch (e) { fail(e); }
    }, 250);
    const apply = () => { vpA.recolour(m.mid, m.color, m.transparency); vpB.recolour(m.mid, m.color, m.transparency); trv.textContent = `${Math.round(m.transparency * 100)} % clear`; send(); };
    ci.oninput = () => { m.color = fromHex(ci.value); if (!m.texture) sw.style.background = ci.value; apply(); };
    tr.oninput = () => { m.transparency = Number(tr.value); apply(); };
    const src = m.source_of_colour ? `colour from ${m.source_of_colour}` : "";
    host.append(el("div", { className: "mat" }, sw,
      el("div", {}, el("div", { className: "nm", textContent: m.name || m.mid, title: m.name }), el("div", { className: "meta", textContent: [m.texture ? m.texture.name : "", src].filter(Boolean).join(" · ") })),
      el("div", { className: "tr" }, tr, trv)));
  }
}

// ------------------------------------------------------------------ render: stats, title, actions
function renderStats() {
  const h = $("#statbar"); h.textContent = "";
  const a = S.asset; if (!a) return;
  const stat = (k, v) => h.append(el("span", { className: "stat" }, el("span", { className: "k", textContent: k }), el("b", { textContent: v })));
  const ext = a.extents_mm ? a.extents_mm.map(Math.round).join(" × ") + " mm" : "";
  stat("Source", `${num(a.parts)} parts, ${num(a.faces)} faces`); if (ext) stat("Size", ext);
  stat("Detected", `${a.detected.unit}, ${a.detected.up}-up`);
  const f = S.fit;
  if (f) {
    const L = f.levels[S.lod] || f.levels[1];
    stat(mode() === "asis" ? "As-is faces" : "Result", num(L.faces) + (f.stale ? " (updating)" : ""));
    if (f.budget_bytes > 0) {
      const over = f.est_total_bytes > f.budget_bytes;
      const b = el("span", { className: "budget" }, el("span", { className: "k", textContent: mode() === "asis" ? "Size warning at" : "Budget" }),
        el("b", { textContent: `${kb(f.est_total_bytes)} of ${mb(f.budget_bytes)}` }), el("span", { className: "bar" + (over ? " over" : "") }, el("i", { style: `width:${Math.min(100, (f.est_total_bytes / f.budget_bytes) * 100)}%` })));
      b.firstChild.style.color = "var(--muted)"; h.append(b);
    } else stat("Size", `${kb(f.est_total_bytes)} (no limit)`);
  }
  const warns = [...(a.scene_warning ? ["This is a large scene (many parts, many faces, or bigger than 3 m). Check the unit before saving."] : []), ...(a.detected.note ? [a.detected.note] : []), ...((f && f.warnings) || [])];
  const wc = a.working_copy;
  if (wc && wc.reduced) {
    const note = mode() === "asis" ? `3D kept at full detail; 2D plan made from a ${Math.round(a.faces / 1000)}k-face copy` : (wc.note || "Reduced working copy");
    h.append(el("div", { className: "note-line", textContent: note }));
  }
  for (const w of warns) h.append(el("div", { className: "warn-line", textContent: w }));
}
function renderTitle() {
  const t = $("#fileTitle"); t.textContent = "";
  if (!S.asset) return;
  t.append(el("b", { textContent: S.fileName || S.asset.source.name }));
  if (S.upload && S.upload.candidates.length > 1) {
    const sel = el("select", { title: "Main file" }); S.upload.candidates.forEach((c) => sel.add(new Option(c, c))); sel.value = S.source.main;
    sel.onchange = () => { S.source = { upload_id: S.upload.id, main: sel.value }; S.fileName = sel.value; submitLoad(); };
    t.append("  ", sel);
  }
}
function renderAll() {
  updateClear();
  $("#empty").hidden = !!(S.asset || Object.keys(S.active).length || S.jobs.load);
  renderTitle(); renderMaterials(); renderLod(); renderStats(); renderModeTabs(); renderNotices(); updateActions();
}

function updateActions() {
  const ac = S.ac, send = $("#sendBtn"), reason = $("#sendReason");
  const can = !!(ac && ac.can_send);
  send.disabled = !can;
  const why = !ac ? "Checking Archicad…" : (ac.reason || "Archicad is not available.");
  send.title = can ? "Copy the part into the Archicad library (does not place it)" : why;
  reason.textContent = can ? "" : why;
  const big = tooBig(), bigWhy = big ? bigReason(big) : "";
  for (const id of ["saveBtn", "zipBtn"]) { const b = $("#" + id); b.disabled = !!big; b.title = big ? bigWhy : ""; }
  if (big) { send.disabled = true; send.title = bigWhy; reason.textContent = bigWhy; }
  const chip = $("#acChip"), txt = $("#acChipText");
  if (!ac) { chip.dataset.state = ""; txt.textContent = "Archicad: checking…"; }
  else if (ac.tapir && ac.tapir.connected) { chip.dataset.state = "ready"; txt.textContent = `Archicad ${ac.archicad && ac.archicad.version ? ac.archicad.version : ""} connected`.replace("  ", " "); }
  else if (ac.converter && !ac.converter.found) { chip.dataset.state = "converter"; txt.textContent = "Archicad 30 not installed"; }
  else { chip.dataset.state = "idle"; txt.textContent = "Archicad not running"; }
  chip.title = (ac && ac.reason) || (ac && ac.converter && ac.converter.path) || "Click to check again";
}
$("#acChip").onclick = () => { $("#acChipText").textContent = "Archicad: checking…"; post("/archicad/probe").catch(fail); };

function busy(t) { const b = $("#busy"); b.hidden = !t; if (t) $("#busyText").textContent = t; }
function busyIf() {
  const j = Object.values(S.active).find((x) => x.kind === "load");
  if (j) busy(`Loading… ${j.message || ""}`.trim()); else busy(null);
  $("#empty").hidden = !!(S.asset || j || S.jobs.load);
}
function renderJob() {
  updateClear();
  const js = Object.values(S.active), box = $("#jobBox");
  box.hidden = !js.length; if (!js.length) return;
  const j = js.find((x) => x.state === "running") || js[0];
  const names = { analyse: "Analysing", load: "Loading", fit: "Fitting", plan: "Baking plan", build: "Building", save: "Saving", send: "Sending" };
  $("#jobText").textContent = `${names[j.kind] || j.kind}${j.message ? " · " + j.message : ""}${js.length > 1 ? ` (+${js.length - 1})` : ""}`;
  $("#jobBar").style.width = Math.round((j.progress || 0) * 100) + "%";
  $("#jobCancel").onclick = () => post(`/jobs/${j.job_id}/cancel`).catch(fail);
  if (j.kind === "load") busy(`Loading… ${j.message || ""}`.trim());
}

// ------------------------------------------------------------------ notices: lossless clean prompt, too big for one object
const COUNT_WORDS = [
  ["duplicate_faces", "duplicate faces"], ["degenerate_faces", "broken zero-area faces"],
  ["enclosed_parts", "parts hidden inside other solid parts"], ["empty_parts", "empty parts"],
  ["duplicate_vertices", "duplicate points"], ["unreferenced_vertices", "unused points"],
  ["duplicate_materials", "duplicate materials"], ["unused_materials", "unused materials"],
  ["duplicate_textures", "duplicate texture files"], ["unused_textures", "unused texture files"],
];
function leanItems(r) {
  const c = r.counts || {}, out = [];
  for (const [k, w] of COUNT_WORDS) if (c[k] > 0) out.push(`${num(c[k])} ${w}`);
  if (c.texture_metadata_bytes > 0) out.push(`texture metadata (${kb(c.texture_metadata_bytes)})`);
  if (r.gdl_compact_bytes > 0) out.push(`extra spaces in the 3D script (${kb(r.gdl_compact_bytes)})`);
  return out;
}
const leanHelps = (r) => !!r && !r.applied && r.gsm_bytes_after < r.gsm_bytes_before;
function tooBig() {
  if (!S.asset || mode() !== "asis") return null;
  if (S.buildTooBig) return S.buildTooBig;
  const f = S.fit;
  if (f && !f.stale && f.mode === "asis" && f.est_total_bytes > ASIS_WARN_BYTES) return { bytes: f.est_total_bytes };
  return null;
}
const bigReason = (b) => `This model is too big for one Archicad object (~${Math.round(b.bytes / 1048576)} MB). Use Lossless clean or Optimise.`;
function acceptLean() {
  S.settings.lean = true; S.buildTooBig = null; form.set("lean", true); S.dirty.add("lean"); renderNotices(); updateActions(); flush();
}
function switchToOptimise() { S.buildTooBig = null; setMode("optimise"); }
function handleBuildError(e) {         // compile_failed on an as-is build = too large for LP_XMLConverter
  if (e && e.code === "compile_failed" && /too large/i.test(e.message) && mode() === "asis") {
    const m = /~\s*(\d+)\s*MB/.exec(e.message);
    S.buildTooBig = { bytes: (m ? Number(m[1]) : Math.max(100, Math.round(((S.fit && S.fit.est_total_bytes) || 0) / 1048576))) * 1048576, failed: true };
    renderNotices(); updateActions(); return true;
  }
  return false;
}
function card(cls, title, ...kids) {
  return el("div", { className: "notice " + cls, role: "alert" }, el("div", { className: "nt", textContent: title }), ...kids);
}
function renderNotices() {
  const host = $("#notices"); host.textContent = "";
  if (!S.asset) return;
  const r = S.analysis, id = S.asset.asset_id;
  const big = tooBig();
  if (big && !S.bigDismissed.has(id + mode())) {
    const acts = el("div", { className: "na" });
    if (leanHelps(r) && !S.settings.lean) acts.append(el("button", { type: "button", textContent: "Lossless clean", onclick: acceptLean }));
    acts.append(el("button", { className: "primary", type: "button", textContent: "Switch to Optimise", onclick: switchToOptimise }));
    acts.append(el("button", { className: "link", type: "button", textContent: "Dismiss", onclick: () => { S.bigDismissed.add(id + mode()); renderNotices(); } }));
    const bits = [el("p", { textContent: `This model is too big for one Archicad object (~${Math.round(big.bytes / 1048576)} MB).` }),
      el("p", { className: "sub", textContent: "Save is off for as-is until it is smaller. Optimise builds three levels of detail under your size limit." + (leanHelps(r) && !S.settings.lean ? ` A lossless clean would bring it to about ${mb(r.gsm_bytes_after)}.` : "") })];
    host.append(card("warn", "Too big", ...bits, acts));
  }
  if (r && !S.settings.lean && !S.leanDismissed.has(id + mode()) && leanHelps(r) && r.gsm_bytes_after <= 0.9 * r.gsm_bytes_before) {
    const items = leanItems(r);
    const acts = el("div", { className: "na" },
      el("button", { className: "primary", type: "button", textContent: "Yes, clean it", onclick: acceptLean }),
      el("button", { type: "button", textContent: "No, keep everything", onclick: () => { S.leanDismissed.add(id + mode()); renderNotices(); } }));
    host.append(card("info", "Lossless clean",
      el("p", { textContent: `You can shrink this object from ${mb(r.gsm_bytes_before)} to ${mb(r.gsm_bytes_after)} without losing any detail. Proceed?` }),
      items.length ? el("ul", {}, ...items.map((x) => el("li", { textContent: x }))) : null, acts));
  }
}

// ------------------------------------------------------------------ build / save / zip / send
const buildKey = () => JSON.stringify([S.asset && S.asset.asset_id, S.settings, S.fit && S.fit.fit_id, S.plan && S.plan.plan_id]);
async function ensureBuild(extra = {}) {
  if (!S.asset) throw new Error("Open a 3D file first.");
  const key = buildKey() + JSON.stringify(extra);
  if (S.build && S.build.key === key) return S.build.result;
  const body = { kind: "build", asset_id: S.asset.asset_id, settings: { ...S.settings, ...extra }, fit_id: S.fit && !S.fit.stale ? S.fit.fit_id : undefined, plan_id: S.plan ? S.plan.plan_id : undefined };
  const j = await post("/jobs", body);
  const done = await waitJob(j.job_id);
  S.build = { key, result: done.result };
  return done.result;
}

const dlg = $("#saveDlg");
$("#saveBtn").onclick = async () => {
  if (!S.asset) { msg("Open a 3D file first, then save.", "err"); return; }
  $("#saveFolder").value = S.prefs.save_folder || ""; $("#saveNote").textContent = ""; $("#saveNote").className = "dlg-note";
  $("#saveAs").hidden = $("#saveOver").hidden = true; $("#saveGo").hidden = false;
  dlg.showModal();
};
$("#saveCancel").onclick = () => dlg.close();
$("#browseBtn").onclick = async () => {
  try { const r = await post("/os/pick-folder", { start: $("#saveFolder").value || undefined }); if (r && r.folder) $("#saveFolder").value = r.folder; }
  catch (e) { $("#saveNote").textContent = e.code === "not_supported" ? "No folder picker on this system. Type the folder path." : e.message; }
};
$("#saveForm").onsubmit = (e) => { e.preventDefault(); doSave(false); };
$("#saveOver").onclick = () => doSave(true);
async function doSave(overwrite, nameOverride) {
  const note = $("#saveNote"); note.className = "dlg-note"; note.textContent = "Building…";
  try {
    const b = await ensureBuild(nameOverride ? { archicad_name: nameOverride } : {});
    note.textContent = "Saving…";
    const folder = $("#saveFolder").value.trim() || undefined;
    const j = await post("/jobs", { kind: "save", build_id: b.build_id, folder, overwrite, include_xml: $("#saveXml").checked });
    const done = await waitJob(j.job_id);
    S.prefs.save_folder = done.result.folder; put("/prefs", { save_folder: done.result.folder }).catch(() => {});
    dlg.close(); msg(`Saved ${done.result.files.join(", ")} to ${done.result.folder}`, "ok");
    // show the saved .gsm in the user's folder (build_id would open the temporary build folder)
    post("/os/reveal", { path: done.result.folder + "/" + done.result.files[0] }).catch(() => {});
  } catch (e) {
    if (e.code === "exists") {
      note.className = "dlg-note err"; note.textContent = "A file with this name is already in that folder.";
      const sug = e.detail && e.detail.suggested_name;
      $("#saveOver").hidden = false; $("#saveGo").hidden = true;
      const as = $("#saveAs"); as.hidden = !sug; if (sug) { as.textContent = `Save as ${sug}`; as.onclick = () => { S.build = null; doSave(false, sug); }; }
    } else if (handleBuildError(e)) { dlg.close(); fail(e); }
    else { note.className = "dlg-note err"; note.textContent = e.message; }
  }
}
$("#zipBtn").onclick = async () => {
  if (!S.asset) { msg("Open a 3D file first.", "err"); return; }
  try {
    msg("Building…"); const b = await ensureBuild();
    const a = el("a", { href: b.urls.zip, download: "" }); document.body.append(a); a.click(); a.remove();
    msg(`Zip ready: ${b.name}.zip (${kb(b.gsm_bytes)} .gsm)`, "ok");
  } catch (e) { handleBuildError(e); fail(e); }
};
const sendDlg = $("#sendDlg");
const cleanName = (t) => String(t).trim().replace(/[^A-Za-z0-9_-]+/g, "_").replace(/_+/g, "_").replace(/^_+|_+$/g, "").slice(0, 60);
function askConflict(name, suggestion) {      // -> Promise<{action: "overwrite"|"rename"|"cancel", name?}>
  return new Promise((resolve) => {
    $("#sendDlgText").textContent = `'${name}' is already in this project's library.`;
    const inp = $("#sendNewName"); inp.value = suggestion;
    let out = { action: "cancel" };
    const done = (r) => { out = r; sendDlg.close(); };
    $("#sendCancelBtn").onclick = () => done({ action: "cancel" });
    $("#sendOverBtn").onclick = () => done({ action: "overwrite" });
    $("#sendForm").onsubmit = (e) => { e.preventDefault(); const n = cleanName(inp.value); if (n) done({ action: "rename", name: n }); };
    sendDlg.onclose = () => resolve(out);
    sendDlg.showModal();
  });
}
$("#sendBtn").onclick = async () => {
  if (!S.asset) return;
  try {
    const name = S.settings.archicad_name ? cleanName(S.settings.archicad_name) : S.asset.default_name;
    let settings = S.settings, on_conflict;
    const info = await get(`/archicad/names?name=${encodeURIComponent(name)}`).catch(() => null);   // check failed: the server bumps _vN itself
    if (info && info.exists) {
      const r = await askConflict(name, info.suggestion);
      if (r.action === "cancel") { msg("Send cancelled.", ""); return; }
      if (r.action === "overwrite") on_conflict = "overwrite"; else { on_conflict = "rename"; settings = { ...S.settings, archicad_name: r.name }; }
    }
    msg(on_conflict === "overwrite" ? "Replacing in Archicad (reloading libraries can take a while)…" : "Sending to Archicad…");
    const j = await post("/jobs", { kind: "send", asset_id: S.asset.asset_id, settings, on_conflict });
    const done = await waitJob(j.job_id);
    const em = done.result.embed;
    msg(em.ok ? (em.replaced ? `Replaced ${em.name} in the library.` : (em.verified === false ? `Sent as ${em.name}. Archicad is reloading its libraries; it appears in the Object tool in a moment.` : `Ready in library as ${em.name}. Place it from the Object tool.`)) : `Embedded as ${em.name}, but Archicad did not confirm it: ${em.reported_error || ""}`, em.ok ? "ok" : "err");
  } catch (e) { handleBuildError(e); fail(e); }
};

// ------------------------------------------------------------------ clear: back to the first-start state
function updateClear() { $("#clearBtn").disabled = !(S.asset || S.jobs.load || Object.values(S.active).some((j) => j.kind === "load")); }
$("#clearBtn").onclick = async () => {
  const aid = S.asset && S.asset.asset_id, up = S.upload && S.upload.id, ids = Object.keys(S.active);
  for (const id of ids) S.ignore.add(id);
  for (const k of Object.values(S.jobs)) if (k) S.ignore.add(k);
  // local reset first: the UI is empty at once, server cleanup follows
  S.asset = null; S.fit = null; S.plan = null; S.planJson = null; S.build = null; S.analysis = null; S.buildTooBig = null;
  S.source = null; S.upload = null; S.fileName = ""; S.bbox = null; S.planStale = false; S.jobs = {}; S.active = {};
  S.leanDismissed = new Set(); S.bigDismissed = new Set(); S.loadingOriginal = false; S.heat = false;
  for (const k of Object.keys(waiters)) delete waiters[k];
  vpA.clear(); vpB.clear(); plan.load(""); busy(null); $("#msg").textContent = ""; $("#legend").hidden = true;
  $("#tagA").textContent = "Original"; $("#tagB").textContent = "Result"; $("#pathInput").value = "";
  S.settings.archicad_name = ""; form.set("archicad_name", ""); form.setPlaceholder("");
  refreshHeat(); renderJob(); renderAll();
  await Promise.all(ids.map((id) => post(`/jobs/${id}/cancel`).catch(() => {})));
  if (aid) await api("DELETE", `/assets/${aid}`).catch(() => {});
  if (up) await api("DELETE", `/uploads/${up}`).catch(() => {});
};

// ------------------------------------------------------------------ file input and drag-drop
$("#pickFiles").onclick = () => $("#fileInput").click();
$("#pickFolder").onclick = () => $("#folderInput").click();
for (const id of ["fileInput", "folderInput"]) {
  $("#" + id).onchange = (e) => { openFiles([...e.target.files].map((f) => ({ file: f, rel: f.webkitRelativePath || f.name }))); e.target.value = ""; };
}
$("#pathForm").onsubmit = (e) => { e.preventDefault(); const p = $("#pathInput").value.trim().replace(/^"|"$/g, ""); if (p) openPath(p); };

async function readEntry(en, prefix = "") {
  if (en.isFile) return new Promise((ok) => en.file((f) => ok([{ file: f, rel: prefix + f.name }]), () => ok([])));
  const out = []; const rd = en.createReader();
  for (;;) {
    const batch = await new Promise((ok) => rd.readEntries(ok, () => ok([])));
    if (!batch.length) break;
    for (const c of batch) out.push(...(await readEntry(c, prefix + en.name + "/")));
  }
  return out;
}
let dragDepth = 0;
addEventListener("dragenter", (e) => { if ([...(e.dataTransfer.types || [])].includes("Files")) { dragDepth++; $("#dropveil").classList.add("on"); } });
addEventListener("dragleave", () => { if (--dragDepth <= 0) { dragDepth = 0; $("#dropveil").classList.remove("on"); } });
addEventListener("dragover", (e) => e.preventDefault());
addEventListener("drop", async (e) => {
  e.preventDefault(); dragDepth = 0; $("#dropveil").classList.remove("on");
  const items = [...(e.dataTransfer.items || [])].map((i) => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
  let entries = [];
  if (items.length) for (const it of items) entries.push(...(await readEntry(it)));
  else entries = [...e.dataTransfer.files].map((f) => ({ file: f, rel: f.name }));
  // a single dropped folder: keep paths relative to inside it
  const top = new Set(entries.map((x) => x.rel.split("/")[0]));
  if (top.size === 1 && entries.every((x) => x.rel.includes("/"))) entries = entries.map((x) => ({ ...x, rel: x.rel.split("/").slice(1).join("/") }));
  openFiles(entries);
});

// ------------------------------------------------------------------ boot
function applyHashAfterLoad() {
  if (S.hashDone) return; S.hashDone = true;
  if (hash.view) setView(hash.view);
  if (hash.layout) setLayout(hash.layout);
  if (hash.heat === "1") { S.heat = true; refreshHeat(); }
  if (hash.wire === "1") $("#wireBtn").click();
}
async function boot() {
  const [version, schema, prefs, ac] = await Promise.all([get("/version"), get("/settings/schema"), get("/prefs"), get("/archicad")]);
  S.version = version; S.schema = schema; S.prefs = prefs; S.ac = ac; S.instance = version.instance_id;
  for (const f of schema.fields) S.fields[f.name] = f;
  S.settings = Object.fromEntries(schema.fields.map((f) => [f.name, Array.isArray(f.default) ? [...f.default] : f.default]));
  const m = hash.mode || prefs.last_mode; if (m === "asis" || m === "optimise") S.settings.mode = m;
  S.lod = mode() === "asis" ? 1 : S.settings.lod_default || 2;
  S.settings.full_textures = mode() === "asis";
  applyTheme(hash.theme || prefs.theme);
  form = new SettingsForm($("#panelSettings"), schema, onSetting);
  form.render(S.settings, mode());
  $("#supportedLine").textContent = `Several files at once are fine: a .gltf with its .bin and textures, or an .obj with its .mtl. Formats: ${version.supported.join(" ")}`;
  $("#fileInput").accept = version.supported.join(",");
  setTab(hash.tab || "3d"); setPanel(hash.panel || "settings"); setLayout("split"); renderAll(); refreshHeat();
  $("#lodSel").disabled = true;
  openEvents({
    hello: (h) => { if (S.instance && h.instance_id !== S.instance) location.reload(); },
    job: onJob, archicad: (a) => { S.ac = a; updateActions(); },
    asset: () => {}, resync: async () => { const r = await get("/jobs?active=1"); S.active = Object.fromEntries(r.jobs.map((j) => [j.job_id, j])); renderJob(); },
  });
  // a file passed on the command line: the server already queued the load
  const act = await get("/jobs?active=1").catch(() => ({ jobs: [] }));
  for (const j of act.jobs) S.active[j.job_id] = j;
  const recent = await get("/jobs").catch(() => null);
  if (recent && recent.jobs) await adoptFinished(recent.jobs);
  renderJob(); renderAll();
  if (S.ac && S.ac.tapir === undefined) post("/archicad/probe").catch(() => {});
}
// Page opened after the server already finished a load (command-line FILE): rebuild state from the job list.
async function adoptFinished(jobs) {
  if (S.asset) return;
  const done = jobs.filter((j) => j.state === "done").sort((a, b) => (a.created < b.created ? -1 : 1));
  const l = [...done].reverse().find((j) => j.kind === "load"); if (!l) return;
  S.fileName = l.result.source.name;
  await onLoaded(l.result);
  const later = done.filter((j) => j.created >= l.created && j.asset_id === l.result.asset_id);
  const f = [...later].reverse().find((j) => j.kind === "fit"), p = [...later].reverse().find((j) => j.kind === "plan");
  if (f && f.result.mode === mode()) await onFitted(f.result); else submitFit(false);
  if (p) await onPlanned(p.result);
}
boot().catch(fail);
window.__oc = { S, THREE_REVISION, onAnalysed, renderNotices };
