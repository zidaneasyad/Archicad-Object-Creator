// three.js viewport (Z-up, metres). Two instances are linked by app.js for original-vs-result comparison.
import * as THREE from "../vendor/three/three.module.js";
import { OrbitControls } from "../vendor/three/addons/controls/OrbitControls.js";
import { GLTFLoader } from "../vendor/three/addons/loaders/GLTFLoader.js";

THREE.Object3D.DEFAULT_UP.set(0, 0, 1);   // engine is Z-up; plan JSON lines up without conversion

export const THREE_REVISION = THREE.REVISION;
const DIRS = {
  top: [0, -0.001, 1], front: [0, -1, 0], side: [1, 0, 0], iso: [1, -1, 0.75], persp: [1, -1, 0.75],
};
const HEAT = ["#3b6fd8", "#e8d76a", "#e5534b"].map((c) => new THREE.Color(c));
export function heatColor(t) {                       // t 0..1 -> sRGB hex string (legend uses the same ramp)
  t = Math.min(1, Math.max(0, t));
  const a = t < .5 ? HEAT[0] : HEAT[1], b = t < .5 ? HEAT[1] : HEAT[2], k = (t < .5 ? t : t - .5) * 2;
  return a.clone().lerp(b, k);
}

const all = new Set();
(function loop() { for (const v of all) v.frame(); requestAnimationFrame(loop); })();

export class Viewport {
  constructor(host, onCamera) {
    this.host = host; this.onCamera = onCamera; this.silent = false; this.dirty = true;
    this.canvas = document.createElement("canvas"); host.prepend(this.canvas);
    this.renderer = new THREE.WebGLRenderer({ canvas: this.canvas, antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.scene = new THREE.Scene();
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x8a949c, 1.05));
    this.key = new THREE.DirectionalLight(0xffffff, 1.6); this.scene.add(this.key, this.key.target);
    this.persp = new THREE.PerspectiveCamera(32, 1, .01, 100);
    this.orthoCam = new THREE.OrthographicCamera(-1, 1, 1, -1, .01, 100);
    this.cam = this.persp; this.ortho = false;
    this.model = null; this.grid = null; this.R = 1; this.center = new THREE.Vector3();
    this.heat = { on: false, max: 8 }; this.wire = false; this.dirName = "iso";
    this.heatMat = new THREE.MeshStandardMaterial({ vertexColors: true, side: THREE.DoubleSide, roughness: .9, metalness: 0 });
    this._controls();
    this.ro = new ResizeObserver(() => this.resize()); this.ro.observe(host);
    all.add(this);
  }

  _controls() {
    if (this.controls) this.controls.dispose();
    this.controls = new OrbitControls(this.cam, this.canvas);
    this.controls.target.copy(this.center);
    this.controls.addEventListener("change", () => { this.dirty = true; if (!this.silent && this.onCamera) this.onCamera(this); });
    this.controls.update();
  }

  resize() {
    const w = this.host.clientWidth, h = this.host.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.persp.aspect = w / h; this.persp.updateProjectionMatrix();
    this._ortho(w / h); this.dirty = true;
  }
  _ortho(aspect) {
    const h = this.R * 1.2;
    Object.assign(this.orthoCam, { left: -h * aspect, right: h * aspect, top: h, bottom: -h, near: .01, far: this.R * 40 });
    this.orthoCam.updateProjectionMatrix();
  }

  frame() {
    if (!this.dirty || !this.host.clientWidth) return;
    this.dirty = false;
    this.key.position.copy(this.cam.position); this.key.target.position.copy(this.controls.target);
    this.renderer.render(this.scene, this.cam);
  }

  theme() {
    if (this.grid) this._grid();
    this.dirty = true;
  }

  clear() {
    if (this.model) {
      this.scene.remove(this.model);
      this.model.traverse((o) => { if (o.isMesh) { o.geometry.dispose(); const m = o.userData.origMat || o.material; (Array.isArray(m) ? m : [m]).forEach((x) => { x.map && x.map.dispose(); x.dispose(); }); } });
    }
    this.model = null; this.dirty = true;
  }

  async load(buffer, matAliases, ref) {      // ref: sibling viewport whose framing (centre, radius) we share for linked cameras
    const gltf = await new Promise((ok, bad) => new GLTFLoader().parse(buffer, "", ok, bad));
    this.clear();
    const root = gltf.scene;
    // The GLB wraps a Z-up -> Y-up rotation in "oc_root". We want engine coordinates, so drop it.
    root.traverse((o) => { if (o.name === "oc_root") { o.position.set(0, 0, 0); o.quaternion.identity(); o.scale.set(1, 1, 1); o.updateMatrix(); } });
    root.updateMatrixWorld(true);
    this.aliases = matAliases || {};
    root.traverse((o) => { if (o.isMesh) { o.userData.origMat = o.material; } });
    this.model = root; this.scene.add(root);
    this._applyMaterialMode();
    const box = new THREE.Box3().setFromObject(root);
    this.box = box; box.getCenter(this.center);
    this.R = Math.max(box.getSize(new THREE.Vector3()).length() / 2, 1e-3);
    if (ref && ref.model) { this.R = ref.R; this.center.copy(ref.center); this.box = ref.box; }
    this._grid(); this.resize();
    return box;
  }

  _grid() {
    if (this.grid) { this.scene.remove(this.grid); this.grid.geometry.dispose(); }
    const cs = getComputedStyle(document.documentElement);
    const sz = this.box.getSize(new THREE.Vector3());
    const step = niceStep(Math.max(sz.x, sz.y) / 6);
    const n = Math.max(6, Math.ceil(Math.max(sz.x, sz.y) * 1.8 / step / 2) * 2);
    this.grid = new THREE.GridHelper(n * step, n, cs.getPropertyValue("--grid").trim() || "#999", cs.getPropertyValue("--grid2").trim() || "#ccc");
    this.grid.rotation.x = Math.PI / 2;
    this.grid.position.set(this.center.x, this.center.y, this.box.min.z - 1e-4);
    this.scene.add(this.grid);
  }

  // ---- camera
  setView(name) {
    if (!this.model) return;
    const ortho = name !== "persp"; const d = new THREE.Vector3(...DIRS[name]).normalize();
    this.dirName = name; this.ortho = ortho;
    this.cam = ortho ? this.orthoCam : this.persp;
    if (ortho) { this.cam.zoom = 1; this.cam.position.copy(this.center).addScaledVector(d, this.R * 4); }
    else {
      const dist = this.R / Math.sin(THREE.MathUtils.degToRad(this.persp.fov / 2)) * 1.05;
      Object.assign(this.persp, { near: this.R * .02, far: this.R * 60 });
      this.persp.position.copy(this.center).addScaledVector(d, dist); this.persp.updateProjectionMatrix();
    }
    this.cam.lookAt(this.center);
    this._controls(); this._ortho(this.host.clientWidth / Math.max(1, this.host.clientHeight));
    this.cam.updateProjectionMatrix(); this.dirty = true;
  }
  getState() { return { p: this.cam.position.toArray(), t: this.controls.target.toArray(), zoom: this.cam.zoom, ortho: this.ortho }; }
  setState(s) {
    if (s.ortho !== this.ortho) return;
    this.silent = true;
    this.cam.position.fromArray(s.p); this.controls.target.fromArray(s.t); this.cam.zoom = s.zoom;
    this.cam.updateProjectionMatrix(); this.controls.update(); this.silent = false; this.dirty = true;
  }

  // ---- display modes
  _applyMaterialMode() {
    if (!this.model) return;
    this.model.traverse((o) => {
      if (!o.isMesh) return;
      const useHeat = this.heat.on && o.geometry.attributes._deviation_mm;
      if (useHeat) { this._heatColours(o.geometry); o.material = this.heatMat; } else o.material = o.userData.origMat;
      const ms = Array.isArray(o.material) ? o.material : [o.material]; ms.forEach((m) => { m.wireframe = this.wire; });
    });
    this.dirty = true;
  }
  _heatColours(geo) {
    if (geo.userData.heatMax === this.heat.max && geo.attributes.color) return;
    const dev = geo.attributes._deviation_mm, a = new Float32Array(dev.count * 3);
    for (let i = 0; i < dev.count; i++) { const c = heatColor(dev.getX(i) / this.heat.max); a[i * 3] = c.r; a[i * 3 + 1] = c.g; a[i * 3 + 2] = c.b; }
    geo.setAttribute("color", new THREE.BufferAttribute(a, 3)); geo.userData.heatMax = this.heat.max;
  }
  hasDeviation() { let n = 0; this.model && this.model.traverse((o) => { if (o.isMesh && o.geometry.attributes._deviation_mm) n++; }); return n > 0; }
  setHeat(on, max) { this.heat = { on, max: max || this.heat.max }; this._applyMaterialMode(); }
  setWire(on) { this.wire = on; this._applyMaterialMode(); }

  recolour(mid, rgb, transparency) {
    if (!this.model) return;
    this.model.traverse((o) => {
      if (!o.isMesh) return;
      const m = o.userData.origMat; if (!m || Array.isArray(m)) return;
      const id = m.userData && m.userData.mid; if (!id) return;
      if ((this.aliases[id] || id) !== mid && id !== mid) return;
      if (rgb && !m.map) m.color.setRGB(rgb[0], rgb[1], rgb[2], THREE.SRGBColorSpace);
      if (transparency !== undefined) { m.opacity = 1 - transparency; m.transparent = transparency > 0; m.needsUpdate = true; }
    });
    this.dirty = true;
  }
}

function niceStep(x) {
  const p = Math.pow(10, Math.floor(Math.log10(Math.max(x, 1e-6)))), f = x / p;
  return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * p;
}
