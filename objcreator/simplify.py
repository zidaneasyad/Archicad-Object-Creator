"""Optimiser: cleanup + per-part fitting (hybrid or faithful). Ported from prototype/bathroom_build.py (reduce)
and prototype/hybrid.py (prism/box/mesh candidates); lathe.py adds cylinder / cone / revolve candidates.

Public API:
    fit_parts(asset, s, progress=None, cancel=None) -> list[Fit]
    fit_parts_ex(asset, s, progress=None, cancel=None) -> (fits, warnings, tolerance_used_mm)
    fit_lods(asset, s, progress=None, cancel=None) -> LodFits   (Detailed / Medium / Simple, budget-aware)
    coarsen_detailed(fits, k) -> list[Fit]                     (decimate faithful fits to ~k of their faces, keeps uv)
    class Cancelled(Exception)

Shading fixes (why the hybrid top view looked bad):
  * layered parts (shell top/bottom skins, cushion layers ~5-10 mm apart) were each decimated up to the full
    tolerance, so neighbouring skins crossed each other -> blotchy patches. Each part's tolerance is now clamped to
    CLEAR_K x its clearance to the neighbouring layer (_clearances / _part_tol).
  * quadric decimation of small thin parts folded triangles back onto themselves (adjacent faces > 150 deg apart,
    e.g. chair "grey rubber_2": 18 % of its area). Mesh candidates whose folded area exceeds the original's by more
    than FOLD_MAX are rejected (a finer level is used instead).

Each Fit.data carries "deviation_mm": np.ndarray, one value per Fit.mesh vertex (distance to the original part).
progress(fraction, message) is called from the calling thread only (safe to run in a worker); cancel needs is_set().
"""
from __future__ import annotations

import logging

import numpy as np
import shapely
import trimesh
from scipy.spatial import cKDTree
from shapely.geometry import Polygon
from shapely.ops import unary_union

from . import lathe as _lathe
from .model import Asset, Fit, LodFits, Part, Settings

log = logging.getLogger(__name__)

MAX_RETRIES = 4
POOL_MIN_FACES = 20000      # below this, fit serially (process start-up costs more than it saves)
SILHOUETTE_FACES = 3000     # prism silhouettes are built from at most this many faces (pre-decimated beyond)
ERR_SAMPLES = 600
VERT_SAMPLES = 1500
FLOOR_Z = 0.002
FOLD_MAX = 0.02             # max extra area fraction of folded faces (dihedral > 150 deg) in a decimated mesh
CLEAR_K = 0.45              # layered parts: tolerance <= CLEAR_K * gap to the neighbouring layer (no crossing)
CLEAR_FLOOR = 0.25          # ... but never below CLEAR_FLOOR * tolerance
CLEAR_RANGE = 0.1           # m, neighbours farther than this are ignored
CLEAR_SPACING = 0.003       # m, sample spacing of neighbour surfaces for the clearance query
PRISM_MIN_BYTES = 126       # cheapest possible prism (triangle): skip prisms when a fit is already cheaper
SIMPLE_TINY_K = 3.0         # Simple level: parts smaller than SIMPLE_TINY_K x tolerance become their bounding box


class Cancelled(Exception):
    """Raised when the cancel flag is set."""


# --------------------------------------------------------------------------- helpers
def merge_duplicate_materials(asset: Asset) -> int:
    """Merge materials with identical colour / texture / transparency / surface (Rhino exports one render material per
    object: 32 identical 'Rockingchair_01'). Re-points part.material, shrinks asset.materials in place. -> number removed."""
    keymap, new_mats, remap = {}, [], {}
    for i, m in enumerate(asset.materials):
        tex = None
        if m.texture is not None:
            tex = (str(m.texture.path).lower(), m.texture.name)
        k = (tuple(round(float(c), 4) for c in m.color[:3]), tex, round(float(m.transparency), 3), m.ac_surface)
        if k not in keymap:
            keymap[k] = len(new_mats)
            new_mats.append(m)
        remap[i] = keymap[k]
    removed = len(asset.materials) - len(new_mats)
    if removed:
        seen: set = set()
        for p in list(asset.parts) + list(asset.full_parts or []):     # full-res parts share the materials list
            if id(p) not in seen:
                seen.add(id(p))
                p.material = remap.get(p.material, p.material)
        asset.materials[:] = new_mats
    return removed


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


UV_FACE_BYTES = 120         # (legacy constant) extra bytes of a PGON{2} texture frame; mesh_bytes now counts exactly
F5_CHARS = 7.5              # mean length of a gdl._f5 frame component ("-0.12345")
EDGES_PER_FACE = 1.53       # unique edges per triangle (1.5 closed, a little more with borders / non-manifold copies)


def _avg_digits(n: float) -> float:
    """Mean number of decimal digits of the integers 1..n."""
    n = max(int(n), 1)
    tot, lo, d = 0, 1, 1
    while lo <= n:
        hi = min(n, lo * 10 - 1)
        tot += (hi - lo + 1) * d
        lo *= 10
        d += 1
    return tot / n


def _coord_chars(V: np.ndarray, k: int = 256) -> float:
    """Mean length of gdl.f(x) over a sample of the vertex coordinates."""
    from .gdl import f as gf
    x = np.asarray(V, dtype=np.float64).reshape(-1)
    if len(x) == 0:
        return 6.0
    x = x[np.linspace(0, len(x) - 1, min(len(x), k)).astype(np.int64)]
    return float(np.mean([len(gf(float(v))) for v in x]))


def mesh_bytes(m: trimesh.Trimesh, uv: bool = False, compact: bool = False) -> int:
    """GDL text size of a mesh body as gdl.gdl_mesh writes it: vertices welded by position, BODY chunks of gdl.CHUNK
    faces, VERT / EDGE (~1.5 per face) / PGON lines with their real number lengths; textured faces are PGON{2} with a
    12-number texture frame. compact = the lean ", " -> "," formatting. Within a few % of the real script (the old
    flat 24 B/line estimate undercounted textured faces by ~15 %)."""
    from .gdl import CHUNK
    V, nf = np.asarray(m.vertices), len(m.faces)
    if nf == 0:
        return 0
    if uv and len(V):                                 # uv-split mesh: gdl welds by position
        nvw = len(np.unique(np.round(V / 1e-6).astype(np.int64), axis=0))
    else:
        nvw = len(V)
    nch = -(-nf // CHUNK)
    ne = EDGES_PER_FACE * nf
    dv, de = _avg_digits(nvw / nch), _avg_digits(ne / nch) + 0.5      # + sign of the edge reference
    lc = _coord_chars(V)
    sep = 1 if compact else 2
    vert = nvw * (6 + 3 * lc + 2 * sep)
    edge = ne * (12 + 2 * dv + 4 * sep)
    if uv:      # PUT <9 x _f5> / GOSUB 9000 / PGON{2} 3, 0, 0, 6, O, <9 frame variables>, e1, e2, e3
        pgon = nf * (56 + 3 * lc + 9 * F5_CHARS + 3 * de + 26 * sep)
    else:
        pgon = nf * (9 + 3 * de + 5 * sep)
    return int(vert + edge + pgon + 13 * nch)


def _clean(m: trimesh.Trimesh, keep_uv: bool) -> trimesh.Trimesh:
    m = m.copy()
    if not keep_uv:
        m.visual = trimesh.visual.ColorVisuals()
    m.merge_vertices()
    m.update_faces(m.nondegenerate_faces())
    m.update_faces(m.unique_faces())
    m.remove_unreferenced_vertices()
    return m


def _uv_of(m: trimesh.Trimesh):
    v = m.visual
    if v is not None and v.kind == "texture" and getattr(v, "uv", None) is not None and len(v.uv) == len(m.vertices):
        return np.asarray(v.uv, dtype=np.float64)
    return None


def _rejoin(parts: list[Part]) -> list[Part]:
    """Untextured levels only: parts of one material that touch (shared vertex positions) become one part again.
    Loaders split textured meshes into UV islands; fitting the islands one by one moves each side of a shared border
    differently and opens cracks, and the tiny / enclosed rules could drop a sliver of a surface. Name = name of the
    largest source part in the piece."""
    if len(parts) < 2:
        return list(parts)
    out: list[Part] = []
    by_mat: dict = {}
    for p in parts:
        by_mat.setdefault(p.material, []).append(p)
    for mat, group in by_mat.items():
        if len(group) == 1:
            out.append(group[0])
            continue
        Vs, Fs, owner, off = [], [], [], 0
        for k, p in enumerate(group):
            V, F = np.asarray(p.mesh.vertices, dtype=np.float64), np.asarray(p.mesh.faces, dtype=np.int64)
            Vs.append(V)
            Fs.append(F + off)
            owner.append(np.full(len(F), k))
            off += len(V)
        V, F, owner = np.vstack(Vs), np.vstack(Fs), np.concatenate(owner)
        _, inv = np.unique(np.round(V / 1e-6).astype(np.int64), axis=0, return_inverse=True)
        Fw = inv.reshape(-1)[F]
        m = trimesh.Trimesh(np.zeros((inv.max() + 1, 3)), Fw, process=False)
        lab = trimesh.graph.connected_component_labels(m.face_adjacency, node_count=len(Fw))
        nlab = int(lab.max()) + 1 if len(lab) else 0
        used: dict = {}
        for c in range(nlab):
            fi = np.flatnonzero(lab == c)
            srcs = np.unique(owner[fi])
            if len(srcs) == 1 and len(fi) == len(group[srcs[0]].mesh.faces):
                out.append(group[srcs[0]])               # untouched part: keep as it is
                continue
            big = group[max(srcs, key=lambda k: len(group[k].mesh.faces))]
            sub = trimesh.Trimesh(V, F[fi], process=False)
            sub.remove_unreferenced_vertices()
            n = used.get(big.name, 0)
            used[big.name] = n + 1
            out.append(Part(name=big.name if n == 0 else f"{big.name}_{n}", mesh=sub, material=mat, uv=None,
                            src=big.src))
    return out


def _border_key(V: np.ndarray) -> np.ndarray:
    return np.round(np.asarray(V, dtype=np.float64) / 1e-6).astype(np.int64)


def _boundary_vertices(m: trimesh.Trimesh) -> np.ndarray:
    """Indices of vertices on open (boundary) edges."""
    F = np.asarray(m.faces)
    if not len(F):
        return np.zeros(0, np.int64)
    E = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), 1)
    u, c = np.unique(E, axis=0, return_counts=True)
    return np.unique(u[c == 1].ravel())


def open_edges(m) -> int:
    """Open (boundary) edge count, vertices welded by position: the hole measure used by the tests."""
    F = np.asarray(m.faces)
    if not len(F):
        return 0
    _, inv = np.unique(_border_key(m.vertices), axis=0, return_inverse=True)
    F = inv.reshape(-1)[F]
    F = F[(F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])]
    E = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), 1)
    _, c = np.unique(E, axis=0, return_counts=True)
    return int((c == 1).sum())


def _shared_borders(items) -> set:
    """Indices of items whose open border meets another item's border (e.g. two materials of one surface). Their
    border must stay exactly where it is: mesh only (no box / prism), border-locked decimation."""
    keys, own = [], []
    for i, (_p, m, _uv) in enumerate(items):
        b = _boundary_vertices(m)
        if len(b):
            keys.append(_border_key(np.asarray(m.vertices)[b]))
            own.append(np.full(len(b), i))
    if len(keys) < 2:
        return set()
    K, own = np.vstack(keys), np.concatenate(own)
    _, inv = np.unique(K, axis=0, return_inverse=True)
    inv = inv.reshape(-1)
    pairs = np.unique(np.stack([inv, own], 1), axis=0)        # (position, item) once each
    cnt = np.bincount(pairs[:, 0])
    return set(pairs[cnt[pairs[:, 0]] > 1, 1].tolist())


def _prep(asset: Asset, s: Settings, keep_uv: bool, cancel, progress, span):
    """Cleanup: merge verts, drop degenerate/duplicate faces, tiny parts, parts enclosed by another part.
    Untextured: touching parts of one material are rejoined first (_rejoin), so the rules act on whole pieces.
    Returns list of (Part, clean mesh, uv|None)."""
    items = []
    parts = asset.parts if keep_uv else _rejoin(asset.parts)
    n = max(len(parts), 1)
    min_m = s.min_part_mm / 1000.0
    for i, p in enumerate(parts):
        _check(cancel)
        m = p.mesh.copy()
        if keep_uv and p.uv is not None and len(p.uv) == len(m.vertices):
            m.visual = trimesh.visual.TextureVisuals(uv=p.uv)
        m = _clean(m, keep_uv)
        if len(m.faces) == 0:
            continue
        floor = s.keep_floor_parts and m.bounds[0][2] <= FLOOR_Z
        if m.extents.max() < min_m and not floor:
            continue
        items.append((p, m, _uv_of(m) if keep_uv else None))
        if progress:
            progress(span[0] + (span[1] - span[0]) * 0.8 * (i + 1) / n, "cleanup")
    items = _drop_enclosed(items, cancel)
    if progress:
        progress(span[1], "cleanup done")
    return items


def _is_shell_copy(m, c, ntest: int = 300) -> bool:
    """m is an (offset / scaled-down) duplicate shell of c: similar size and face count, bounding box inside c's, and
    >= 90 % of m's surface samples within 7 % of m's diagonal of c's surface (concave inner copies fail a 'contains'
    test but pass this)."""
    bm, bc = m.bounds, c.bounds
    em, ec = bm[1] - bm[0], bc[1] - bc[0]
    if np.any(ec < 1e-9):
        return False
    r = em / np.maximum(ec, 1e-12)
    if not (np.all(r > 0.8) and np.all(r < 1.0001)):
        return False
    if not (0.7 <= len(m.faces) / max(len(c.faces), 1) <= 1.4):
        return False
    diag = float(np.linalg.norm(em))
    if np.linalg.norm((bm.mean(0) - bc.mean(0))) > 0.06 * diag:
        return False
    try:
        pts_c = c.sample(int(np.clip(c.area / 0.002 ** 2, 2000, 60000)), seed=5)
        d, _ = cKDTree(np.vstack([pts_c, c.vertices])).query(m.sample(ntest, seed=6))
    except Exception:
        return False
    return float(np.mean(d <= 0.07 * diag)) >= 0.9


def _drop_enclosed(items, cancel):
    """Drop parts fully inside another part (watertight container: all sampled vertices inside; or any container: the
    part is a duplicate / scaled-down shell of it). Containers are tried in descending volume order; dropped parts
    never act as containers."""
    if len(items) < 2:
        return items
    bnd = np.array([it[1].bounds for it in items])           # (n,2,3)
    vol = np.array([np.prod(b[1] - b[0]) for b in bnd])
    order = np.argsort(-vol)
    dead = set()
    slack = 0.0005
    wt = {}
    for i in range(len(items)):
        _check(cancel)
        m = items[i][1]
        cands = [j for j in order if j != i and j not in dead and vol[j] > vol[i] * 1.0000001 - 0 and
                 np.all(bnd[j][0] <= bnd[i][0] + slack) and np.all(bnd[j][1] >= bnd[i][1] - slack)]
        for j in cands:
            c = items[j][1]
            if _is_shell_copy(m, c):
                dead.add(i)
                break
            if j not in wt:
                wt[j] = bool(c.is_watertight) and len(c.faces) <= 60000
            if not wt[j]:
                continue
            idx = np.linspace(0, len(m.vertices) - 1, min(len(m.vertices), 40)).astype(int)
            try:
                if c.contains(m.vertices[idx]).mean() >= 0.95:
                    dead.add(i)
                    break
            except Exception:
                continue
    return [it for k, it in enumerate(items) if k not in dead]


# --------------------------------------------------------------------------- error metric
def _dist(mesh: trimesh.Trimesh, pts: np.ndarray, chunk: int | None = None) -> np.ndarray:
    """Point -> surface distances, chunked (quartering on MemoryError) to bound memory on dense meshes. Default chunk
    scales inversely with face count (per-call overhead dominates on small meshes)."""
    if chunk is None:
        chunk = int(np.clip(200000 // max(len(mesh.faces), 1), 32, 4096))
    out, i = [], 0
    while i < len(pts):
        try:
            out.append(trimesh.proximity.closest_point(mesh, pts[i:i + chunk])[1])
            i += chunk
        except MemoryError:
            if chunk == 1:
                raise
            chunk = max(1, chunk // 4)
        except Exception:                           # trimesh edge case (empty candidate set): per-point fallback
            for q in pts[i:i + chunk]:
                try:
                    out.append(trimesh.proximity.closest_point(mesh, q[None])[1])
                except Exception:
                    out.append(np.array([float(cKDTree(mesh.vertices).query(q)[0])]))
            i += chunk
    return np.concatenate(out)


def _fold_area(m: trimesh.Trimesh) -> float:
    if len(m.faces) < 2 or m.area <= 0:
        return 0.0
    try:
        fa = m.face_adjacency[m.face_adjacency_angles > np.radians(150)]
    except Exception:
        return 0.0
    if not len(fa):
        return 0.0
    return float(m.area_faces[np.unique(fa.ravel())].sum() / m.area)


DENSE_EXACT_FACES = 300  # candidates this small: exact closest_point is cheaper than building a _Dense
DENSE_DIV = 2.0                 # dense-sample spacing ~ tol / DENSE_DIV (exact triangle refinement makes this enough)
DENSE_MAX = 20000               # cap on dense samples of a candidate (per call)
DENSE_MAX_REF = 300000          # cap on dense samples of the original part (built once per part)
DENSE_PER_FACE = 3              # at least this many samples per face (large faces: a sample finds its face)
DENSE_K = 12                    # nearest samples whose faces are tested exactly


class _Dense:
    """Seeded dense surface samples of a mesh + their faces: point -> surface distance that is the exact distance to
    the faces owning the DENSE_K nearest samples (an upper bound, tight when samples are denser than ~tol)."""

    def __init__(self, m: trimesh.Trimesh, tol: float, cap: int):
        area = max(float(m.area), 1e-18)
        sp = tol / DENSE_DIV if np.isfinite(tol) else np.sqrt(area / 20000.0)
        nf = DENSE_PER_FACE * len(m.faces)               # every face gets samples, whatever the cap
        n = int(max(256, nf, min(area / max(sp, 1e-12) ** 2, cap)))
        pts, fid = trimesh.sample.sample_surface(m, n, seed=1)
        self.tri = np.asarray(m.triangles, dtype=np.float64)
        # + every face's centroid: slivers (no random sample) still get found
        pts = np.vstack([pts, self.tri.mean(1)])
        self.fid = np.concatenate([np.asarray(fid), np.arange(len(self.tri))])
        self.tree = cKDTree(pts)
        self.n = n

    def dist(self, pts: np.ndarray) -> np.ndarray:
        k = min(DENSE_K, self.n)
        _, i = self.tree.query(pts, k=k, workers=1)
        i = i.reshape(len(pts), k)
        T = self.tri[self.fid[i]].reshape(-1, 3, 3)
        P = np.repeat(pts, k, axis=0)
        cp = trimesh.triangles.closest_point(T, P)
        return np.linalg.norm(cp - P, axis=1).reshape(len(pts), k).min(1)


class _Ref:
    """Original part + cached surface samples for symmetric error / per-vertex deviation."""

    def __init__(self, m: trimesh.Trimesh):
        self.m = m
        self.samples = trimesh.sample.sample_surface(m, ERR_SAMPLES, seed=0)[0]
        self._dense: list = []                     # [(tol, _Dense of the original)]: a finer cached one is reused
        self.rng = np.random.default_rng(0)
        self._fold0 = None
        self._memo: dict = {}
        self.persist: set = set()                  # ids of long-lived candidates (decimation levels) to memoise

    def folded(self, cand: trimesh.Trimesh) -> float:
        """Extra area fraction of folded faces in `cand` vs the original (decimation fold-overs)."""
        if cand is self.m:
            return 0.0
        if self._fold0 is None:
            self._fold0 = _fold_area(self.m)
        return _fold_area(cand) - self._fold0

    def _dense_ref(self, tol: float) -> _Dense:
        for t, d in self._dense:
            if t <= tol * 1.0001:
                return d
        d = _Dense(self.m, tol, DENSE_MAX_REF)
        self._dense.append((tol, d))
        return d

    def dev(self, cand: trimesh.Trimesh, tol: float = np.inf):
        """-> (err_m, per-vertex deviation m). err = max of both directions' 98th percentile, measured with seeded
        dense samples + exact distance to the nearest samples' faces (_Dense): deterministic, a slight overestimate.
        Cheap pre-check (original -> candidate): if it already exceeds tol, return (err, None)."""
        if cand is self.m:
            return 0.0, np.zeros(len(cand.vertices))
        key = id(cand) if id(cand) in self.persist else None   # decimation levels: re-tested at several tolerances
        e1, e2 = self._memo.get(key, (None, None)) if key is not None else (None, None)
        if e1 is None:
            e1 = float(np.percentile(_dist(cand, self.samples) if len(cand.faces) <= DENSE_EXACT_FACES
                                     else _Dense(cand, tol, DENSE_MAX).dist(self.samples), 98))
        if e1 > tol:
            if key is not None:
                self._memo[key] = (e1, e2)
            return e1, None
        if e2 is None:
            nv = len(cand.vertices)
            vi = np.arange(nv) if nv <= VERT_SAMPLES else np.random.default_rng(2).choice(nv, VERT_SAMPLES, replace=False)
            pts = np.vstack([cand.vertices[vi], trimesh.sample.sample_surface(cand, ERR_SAMPLES, seed=3)[0]])
            e2 = float(np.percentile(self._dense_ref(tol).dist(pts), 98))
        if key is not None:
            self._memo[key] = (e1, e2)
        return max(e1, e2), True

    def dev_exact(self, cand: trimesh.Trimesh, tol: float = np.inf):
        """Exact closest-point version of dev (slow; reference for validating the sampled metric). No memo."""
        if cand is self.m:
            return 0.0, np.zeros(len(cand.vertices))
        e1 = float(np.percentile(_dist(cand, self.samples), 98))
        if e1 > tol:
            return e1, None
        nv = len(cand.vertices)
        vi = np.arange(nv) if nv <= VERT_SAMPLES else np.random.default_rng(2).choice(nv, VERT_SAMPLES, replace=False)
        pts = np.vstack([cand.vertices[vi], trimesh.sample.sample_surface(cand, ERR_SAMPLES, seed=3)[0]])
        return max(e1, float(np.percentile(_dist(self.m, pts), 98))), True

    def vertex_dev(self, cand: trimesh.Trimesh) -> np.ndarray:
        """Per-vertex deviation (m). Exact up to VERT_SAMPLES vertices; beyond that, exact on a random subset and
        nearest-neighbour filled (heatmap use)."""
        if cand is self.m:
            return np.zeros(len(cand.vertices))
        nv = len(cand.vertices)
        if nv <= VERT_SAMPLES:
            return _dist(self.m, cand.vertices)
        vi = self.rng.choice(nv, VERT_SAMPLES, replace=False)
        d = _dist(self.m, cand.vertices[vi])
        _, nn = cKDTree(cand.vertices[vi]).query(cand.vertices)
        return d[nn]


# --------------------------------------------------------------------------- candidates
def _decimate_locked(m: trimesh.Trimesh, n: int):
    """fast-simplification with preserve_border (undocumented keyword of fast_simplification.simplify, verified on
    0.2.0: the open-border vertex set is unchanged): a part keeps meeting its neighbours (UV-island / material
    borders) exactly. None on failure."""
    try:
        import fast_simplification as _fs
        nf = len(m.faces)
        V, F = _fs.simplify(np.asarray(m.vertices, dtype=np.float64), np.asarray(m.faces, dtype=np.int64),
                            target_reduction=float(np.clip(1.0 - n / nf, 0.0, 0.999)), preserve_border=True)[:2]
        return trimesh.Trimesh(np.asarray(V, dtype=np.float64), np.asarray(F, dtype=np.int64), process=False)
    except Exception:                               # noqa: BLE001
        return None


def border_lock_available() -> bool:
    return True


def _decimate(m: trimesh.Trimesh, n: int):
    """Quadric decimation to ~n faces. Meshes with an open border are decimated border-locked (their border
    vertices never move); closed meshes use trimesh's simplify_quadric_decimation."""
    if n >= len(m.faces):
        return m
    d = _decimate_locked(m, n) if len(_boundary_vertices(m)) else None
    try:
        if d is None:
            d = m.simplify_quadric_decimation(face_count=n)
    except Exception:
        return None
    if d is None or len(d.faces) == 0:
        return None
    d = d.copy()
    d.update_faces(d.nondegenerate_faces())
    d.remove_unreferenced_vertices()
    return d if len(d.faces) else None


def _silhouette(base: trimesh.Trimesh, k: int):
    u, v = [i for i in range(3) if i != k]
    t2 = base.vertices[base.faces][:, :, [u, v]]
    e1, e2 = t2[:, 1] - t2[:, 0], t2[:, 2] - t2[:, 0]
    area = 0.5 * np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
    t2 = t2[area > 1e-10]
    if not len(t2):
        return None
    try:
        return shapely.union_all(shapely.polygons(t2)).buffer(0)
    except Exception:
        return None


def _prism_candidates(m: trimesh.Trimesh, tol: float, base: trimesh.Trimesh, sil_cache: dict | None = None):
    out = []
    for k in range(3):
        u, v = [i for i in range(3) if i != k]
        if sil_cache is not None and k in sil_cache:
            sil = sil_cache[k]
        else:
            sil = _silhouette(base, k)
            if sil_cache is not None:
                sil_cache[k] = sil
        if sil is None:
            continue
        polys = [sil] if sil.geom_type == "Polygon" else list(sil.geoms)
        lo, hi = m.bounds[0][k], m.bounds[1][k]
        if hi - lo < 0.002:
            hi = lo + 0.002                       # flat caps: give a 2 mm plate
        pr, meshes = [], []
        for p in polys:
            if p.area < 1e-7:
                continue
            sp = Polygon(p.exterior).simplify(tol * 0.6, preserve_topology=True)
            if sp.is_empty or sp.area < 1e-7 or sp.geom_type != "Polygon":
                continue
            pts = np.array(sp.exterior.coords)[:-1]
            ex = trimesh.creation.extrude_polygon(sp, hi - lo)
            V = np.zeros_like(ex.vertices)
            V[:, u], V[:, v], V[:, k] = ex.vertices[:, 0], ex.vertices[:, 1], ex.vertices[:, 2] + lo
            meshes.append(trimesh.Trimesh(V, ex.faces if k != 1 else ex.faces[:, ::-1], process=False))
            pr.append(pts)
        if pr:
            out.append(dict(kind="prism", mesh=trimesh.util.concatenate(meshes),
                            bytes=sum(60 + 22 * len(p) for p in pr),
                            data=dict(axis=k, lo=float(lo), hi=float(hi), polys=pr)))
    return sorted(out, key=lambda c: c["bytes"])


def _levels(m: trimesh.Trimesh):
    """Decimation chain, ascending by face count. Each level is decimated from the previous (cheaper than from
    the original for 100k+ face parts); errors are always measured against the original."""
    n0 = len(m.faces)
    ns = {16, 32, 64, 128, 256, 512} | {max(int(n0 * k), 50) for k in (0.03, 0.06, 0.12, 0.25, 0.5)}
    out, cur = [], m
    for n in sorted((x for x in ns if x < n0), reverse=True):
        d = _decimate(cur, n)
        if d is None:
            continue
        out.append(d)
        cur = d
    return out[::-1]


def _prepare(m: trimesh.Trimesh):
    """Tolerance-independent work (error reference, decimation chain); reused across budget retries."""
    ref, levels = _Ref(m), (_levels(m) if len(m.faces) >= 200 else [])
    ref.persist = {id(d) for d in levels}
    b = _boundary_vertices(m)
    border = {tuple(k) for k in _border_key(np.asarray(m.vertices)[b])}
    return dict(ref=ref, levels=levels, open=open_edges(m), border=border)


def _opens_holes(d: trimesh.Trimesh, prep: dict, locked: bool) -> bool:
    """A decimated candidate is refused when it has more open edges than the original part (new holes), or, for a
    part whose border meets a neighbour (locked) and with border-locked decimation available, when a border vertex
    moved (that would crack the seam)."""
    if open_edges(d) > prep["open"]:
        return True
    if locked and border_lock_available() and prep["border"]:
        b = _boundary_vertices(d)
        if {tuple(k) for k in _border_key(np.asarray(d.vertices)[b])} != prep["border"]:
            return True
    return False


def _fit_hybrid(p: Part, m: trimesh.Trimesh, tol: float, prep=None, simple=False, locked: bool = False):
    """Cheapest of box / lathe (cylinder, cone, revolve) / prism x,y,z / decimated mesh with err <= tol; else most
    accurate (original).
    simple (Simple level): True or the unclamped Simple tolerance (m); parts smaller than SIMPLE_TINY_K x that are
    their bounding box outright. locked: the part's border meets another part (_shared_borders): mesh candidates
    only, and none that moves the border or opens holes."""
    n0 = len(m.faces)
    if prep is None:
        prep = _prepare(m)
    ref, levels = prep["ref"], prep["levels"]
    best = None                                     # (bytes, kind, mesh, data, err)
    if simple and not locked and \
            float(m.extents.max()) < SIMPLE_TINY_K * (simple if isinstance(simple, float) else tol):
        bm = trimesh.creation.box(bounds=m.bounds)
        err, _ = ref.dev(bm, np.inf)
        dev = ref.vertex_dev(bm)
        return Fit(part=p.name, kind="box", mesh=bm, err_mm=err * 1000.0, est_bytes=60, material=p.material,
                   data=dict(bounds=m.bounds.copy(), deviation_mm=np.asarray(dev, dtype=np.float64) * 1000.0))

    def consider(c):
        nonlocal best
        err, dev = ref.dev(c["mesh"], tol)
        if err <= tol and (best is None or c["bytes"] < best[0]):
            best = (c["bytes"], c["kind"], c["mesh"], c["data"], err)
            return True
        return False

    if not locked:
        box = dict(kind="box", mesh=trimesh.creation.box(bounds=m.bounds), bytes=60, data=dict(bounds=m.bounds.copy()))
        consider(box)
    if best is None and not locked:                 # surfaces of revolution -> CYLIND / CONE / REVOLVE (lathe.py)
        if "lathe" not in prep:
            try:
                prep["lathe"] = _lathe.analyse(m, ref.samples)
            except Exception:                       # noqa: BLE001
                prep["lathe"] = []
        if prep["lathe"]:
            try:
                lc = _lathe.candidates(m, prep["lathe"], ref.samples, tol,
                                     _lathe.MIN_SEGS if simple else _lathe.MEDIUM_MIN_SEGS)
            except Exception:                       # noqa: BLE001
                lc = []
            for c in lc:
                if best is not None and c["bytes"] >= best[0]:
                    continue
                consider(c)
    if not locked and (best is None or best[0] > PRISM_MIN_BYTES):
        small = [d for d in levels if len(d.faces) <= SILHOUETTE_FACES]
        base = m if n0 <= SILHOUETTE_FACES else (small[-1] if small else levels[0] if levels else m)
        for c in _prism_candidates(m, tol, base, prep.setdefault("sil", {})):
            if best is not None and c["bytes"] >= best[0]:
                continue
            if consider(c):
                break
    # mesh levels ascending; bisect assuming error falls as faces rise
    lad = [d for d in levels if best is None or mesh_bytes(d) < best[0]]
    lo_i, hi_i, found = 0, len(lad) - 1, None
    while lo_i <= hi_i:
        mid = (lo_i + hi_i) // 2
        d = lad[mid]
        err, dev = ref.dev(d, tol)
        if err <= tol and ref.folded(d) > FOLD_MAX:   # folded triangles: shading defect, go finer
            err = np.inf
        if err <= tol and _opens_holes(d, prep, locked):   # holes / moved seam: go finer
            err = np.inf
        if err <= tol:
            found = (mesh_bytes(d), "mesh", d, dict(uv=None), err)
            hi_i = mid - 1
        else:
            lo_i = mid + 1
    if found:
        best = found
    if best is None:                                 # nothing within tolerance: keep the original geometry
        best = (mesh_bytes(m), "mesh", m, dict(uv=None), 0.0)
    b, kind, mesh, data, err = best
    dev = ref.vertex_dev(mesh)
    data = dict(data)
    data["deviation_mm"] = np.asarray(dev, dtype=np.float64) * 1000.0
    return Fit(part=p.name, kind=kind, mesh=mesh, err_mm=err * 1000.0, est_bytes=int(b), material=p.material, data=data)


def _instance_key(m: trimesh.Trimesh):
    lo = m.bounds[0]
    q = np.round((m.vertices - lo) * 1e6).astype(np.int64)
    return (len(m.faces), hash(q.tobytes()), hash(m.faces.tobytes()))


def _translate_fit(f: Fit, p: Part, delta: np.ndarray) -> Fit:
    mesh = f.mesh.copy()
    mesh.apply_translation(delta)
    data = dict(f.data)
    if f.kind == "box":
        data["bounds"] = f.data["bounds"] + delta
    elif f.kind in _lathe.KINDS:
        data = _lathe.translate(f.data, delta)
    elif f.kind == "prism":
        k = f.data["axis"]
        data["lo"], data["hi"] = f.data["lo"] + delta[k], f.data["hi"] + delta[k]
        u, v = [i for i in range(3) if i != k]
        data["polys"] = [pts + np.array([delta[u], delta[v]]) for pts in f.data["polys"]]
    return Fit(part=p.name, kind=f.kind, mesh=mesh, err_mm=f.err_mm, est_bytes=f.est_bytes, material=p.material, data=data)


# --------------------------------------------------------------------------- driver
def fit_parts_ex(asset: Asset, s: Settings, progress=None, cancel=None):
    """-> (fits, warnings, tolerance_used_mm)."""
    warnings: list[str] = []
    merge_duplicate_materials(asset)
    faithful = s.mode == "faithful"
    items = _prep(asset, s, faithful and s.keep_textures, cancel, progress, (0.0, 0.1))

    if faithful:
        fits = []
        for i, (p, m, uv) in enumerate(items):
            _check(cancel)
            data = dict(uv=uv, deviation_mm=np.zeros(len(m.vertices)))
            fits.append(Fit(part=p.name, kind="faithful", mesh=m, err_mm=0.0,
                            est_bytes=mesh_bytes(m, uv is not None), material=p.material, data=data))
        if progress:
            progress(1.0, "done")
        if s.has_budget and sum(f.est_bytes for f in fits) > s.budget_bytes:
            warnings.append(f"over {s.budget_mb:g} MB: switch to hybrid or raise tolerance")
        return fits, warnings, float(s.tolerance_mm)

    tols = [float(s.tolerance_mm) * 1.5 ** k for k in range(MAX_RETRIES + 1)]
    # unique geometry (instanced parts share one fit, translated)
    keys = [_instance_key(m) for _, m, _ in items]
    uniq: dict = {}
    for i, k in enumerate(keys):
        uniq.setdefault(k, i)
    ulist = list(uniq.values())
    nfaces = sum(len(items[i][1].faces) for i in ulist)
    gaps = _instance_gaps(items, keys, uniq, cancel)
    locked = _shared_borders(items)

    def run(levels, lo, hi):
        """-> {uniq index: [Fit per level]} for tolerance levels `levels`."""
        per = {u: [_part_tol(tols[l] / 1000.0, gaps[u]) for l in levels] for u in ulist}
        return _run_pool(items, ulist, per, nfaces, cancel,
                         lambda f, msg: progress(lo + (hi - lo) * f, msg) if progress else None, locked)

    def assemble(res, j):
        out = []
        for i, (p, m, _uv) in enumerate(items):
            u = uniq[keys[i]]
            f0 = res[u][j]
            out.append(f0 if u == i else _translate_fit(f0, p, m.bounds[0] - items[u][1].bounds[0]))
        return out

    res = run([0], 0.1, 0.6)
    level, fits = 0, assemble(res, 0)
    if s.has_budget and sum(f.est_bytes for f in fits) > s.budget_bytes:
        res = run(list(range(1, MAX_RETRIES + 1)), 0.6, 0.99)
        for j in range(MAX_RETRIES):
            level, fits = j + 1, assemble(res, j)
            if sum(f.est_bytes for f in fits) <= s.budget_bytes:
                break
        else:
            warnings.append(f"over {s.budget_mb:g} MB even at tolerance {tols[level]:.2f} mm "
                            f"(estimate {sum(f.est_bytes for f in fits) / 1048576:.2f} MB)")
    tol_mm = tols[level]
    if level:
        warnings.append(f"tolerance raised from {s.tolerance_mm:g} mm to {tol_mm:.2f} mm to fit {s.budget_mb:g} MB")
    if progress:
        progress(1.0, "done")
    return fits, warnings, tol_mm


# --------------------------------------------------------------------------- layered-part clearance
def _clearances(meshes, cancel=None, nq: int = 300) -> list[np.ndarray]:
    """Per mesh: distance (m) from `nq` surface samples to the nearest OTHER part (inf beyond CLEAR_RANGE).
    Neighbour surfaces are dense point samples in a KD-tree; for a gap g much larger than the sample spacing the
    point distance is ~sqrt(g^2 + spacing^2/2), i.e. accurate where it matters."""
    n = len(meshes)
    out = [np.full(nq, np.inf) for _ in range(n)]
    if n < 2:
        return out
    B = np.array([m.bounds for m in meshes])
    trees: dict = {}

    def tree(j):
        if j not in trees:
            m = meshes[j]
            cnt = int(np.clip(m.area / CLEAR_SPACING ** 2, 400, 40000))
            pts = m.sample(cnt, seed=2)
            if len(m.vertices) <= 20000:
                pts = np.vstack([pts, m.vertices])
            trees[j] = cKDTree(pts)
        return trees[j]

    for i, m in enumerate(meshes):
        _check(cancel)
        near = [j for j in range(n) if j != i and np.all(B[j][0] <= B[i][1] + CLEAR_RANGE)
                and np.all(B[j][1] >= B[i][0] - CLEAR_RANGE)]
        if not near:
            continue
        q = m.sample(nq, seed=3)
        d = out[i]
        for j in near:
            dj, _ = tree(j).query(q, distance_upper_bound=CLEAR_RANGE)
            np.minimum(d, dj, out=d)
    return out


def _part_tol(tol: float, gaps, floor: float | None = None) -> float:
    """Clamp a part's tolerance (m) so it cannot cross a parallel neighbouring layer: when >= 25 % of its samples
    lie 0.3 mm .. 2.5 x tol from another part, tol <= CLEAR_K x median gap (but >= floor, default CLEAR_FLOOR x tol).
    The Simple level passes the Medium floor: crossing skins look broken, not coarse."""
    if gaps is None or not len(gaps):
        return tol
    near = gaps[(gaps > 0.0003) & (gaps < 2.5 * tol)]
    if len(near) < 0.25 * len(gaps):
        return tol
    g = float(np.median(near))
    fl = CLEAR_FLOOR * tol if floor is None else floor
    return float(min(tol, max(CLEAR_K * g, fl, 0.0003)))


def _instance_gaps(items, keys, uniq, cancel):
    """{uniq index: clearance samples}. Instances of one geometry share a fit: use the tightest instance."""
    cl = _clearances([it[1] for it in items], cancel)
    out: dict = {}
    for i, k in enumerate(keys):
        u = uniq[k]
        if u not in out:
            out[u] = cl[i]
        else:
            a, b = out[u], cl[i]
            out[u] = a if np.median(a) <= np.median(b) else b
    return out


def _fit_levels(args):
    """Worker: one part at several tolerances (m) sharing one tolerance-independent prepare.
    tols: floats or (tol, simple) tuples."""
    p, m, tols = args[:3]
    locked = bool(args[3]) if len(args) > 3 else False
    # a trimesh unpickled in a worker keeps stale cached `nearest` / `ray` helpers -> wrong point-to-surface distances
    # (errors 6x too big: Medium = original mesh). Rebuild a fresh mesh from the raw arrays.
    m = trimesh.Trimesh(np.array(m.vertices), np.array(m.faces), process=False)
    prep = _prepare(m)
    out = []
    for t in tols:
        t, simple = (t if isinstance(t, tuple) else (t, False))
        out.append(_fit_hybrid(p, m, t, prep, simple, locked))
    return out


def _free_ram_bytes() -> int:
    """Available physical memory in bytes (0 if unknown)."""
    import os, sys
    try:
        if sys.platform == "win32":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong)] +                            [(k, ctypes.c_ulonglong) for k in ("tot", "avail", "tpf", "apf", "tv", "av", "aev")]
            st = MS(); st.len = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
            return int(st.avail)
        return int(os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"))
    except Exception:                              # noqa: BLE001
        return 0


def _ram_workers(nfaces: int) -> int:
    """How many fitting processes fit in free RAM: each worker starts a Python (~250 MB) and copies its
    meshes (~2 KB per face while fitting, generous). Unknown RAM -> no limit from here."""
    free = _free_ram_bytes()
    if free <= 0:
        return 99
    per = 250 * 2**20 + int(nfaces) * 2048
    return max(1, int(free * 0.7) // per)


def _run_pool(items, ulist, tols, nfaces, cancel, report, locked: set | None = None):
    """tols: one list for every part, or a dict {uniq index: list} (per-part clamped tolerances).
    locked: item indices whose border meets another part (_shared_borders)."""
    import os
    locked = locked or set()
    jobs = [(items[i][0], items[i][1], tols[i] if isinstance(tols, dict) else tols, i in locked) for i in ulist]
    res, n = {}, len(jobs)
    workers = min(os.cpu_count() or 1, 3, n, _ram_workers(nfaces))
    if workers <= 1 or nfaces < POOL_MIN_FACES:
        for k, (i, job) in enumerate(zip(ulist, jobs)):
            _check(cancel)
            res[i] = _fit_levels(job)
            report((k + 1) / n, f"fitting {k + 1}/{n}")
        return res
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from concurrent.futures.process import BrokenProcessPool
    ex = ProcessPoolExecutor(max_workers=workers)
    try:
        futs = {ex.submit(_fit_levels, job): i for i, job in zip(ulist, jobs)}
        done = 0
        for fut in as_completed(futs):
            _check(cancel)
            res[futs[fut]] = fut.result()
            done += 1
            report(done / n, f"fitting {done}/{n}")
    except BrokenProcessPool:                       # worker killed (e.g. out of memory): finish serially
        ex.shutdown(wait=False, cancel_futures=True)
        for k, (i, job) in enumerate(zip(ulist, jobs)):
            _check(cancel)
            if i not in res:
                res[i] = _fit_levels(job)
            report((k + 1) / n, f"fitting {k + 1}/{n} (serial)")
        return res
    except BaseException:
        ex.shutdown(wait=False, cancel_futures=True)
        raise
    ex.shutdown(wait=True)
    return res


# --------------------------------------------------------------------------- levels of detail
DETAIL_MARGIN = 0.92        # LOD budget planning uses estimates: keep 8 % head-room for the real .gsm
MS_SHARE = 0.6              # Medium + Simple may use at most this share of the budget before Medium is coarsened


def _faithful_fits(items) -> list[Fit]:
    out = []
    for p, m, uv in items:
        out.append(Fit(part=p.name, kind="faithful", mesh=m, err_mm=0.0, est_bytes=mesh_bytes(m, uv is not None),
                       material=p.material, data=dict(uv=uv, deviation_mm=np.zeros(len(m.vertices)))))
    return out


def _allocate_faces(fits: list[Fit], k: float, min_faces: int) -> list[int]:
    """Split a total of k x faces over the parts so the decimation error is roughly equal: quadric error ~ area/faces,
    so faces_i = min(n_i, lam x area_i) with lam chosen (bisection) to hit the total. Over-tessellated small parts
    (rubber caps with 1600 faces) are reduced first; big smooth shells keep their detail."""
    n = np.array([len(f.mesh.faces) for f in fits], dtype=float)
    a = np.array([max(float(f.mesh.area), 1e-12) for f in fits])
    total = k * n.sum()
    lo, hi = 0.0, float((n / a).max()) * 2
    for _ in range(60):
        lam = 0.5 * (lo + hi)
        if np.minimum(n, np.maximum(min_faces, lam * a)).sum() > total:
            hi = lam
        else:
            lo = lam
    return [int(x) for x in np.minimum(n, np.maximum(min_faces, lo * a))]


def _uv_islands(m: trimesh.Trimesh) -> np.ndarray:
    """Face labels of uv islands (index connectivity of the uv-split mesh: seams are open borders)."""
    if len(m.faces) < 2:
        return np.zeros(len(m.faces), np.int64)
    return trimesh.graph.connected_component_labels(m.face_adjacency, node_count=len(m.faces))


def _bary_uv(src: trimesh.Trimesh, uv0: np.ndarray, pts: np.ndarray):
    cp, _, tri = trimesh.proximity.closest_point(src, pts)
    bary = trimesh.triangles.points_to_barycentric(src.triangles[tri], cp)
    bary = np.clip(np.nan_to_num(bary, nan=1.0 / 3), 0.0, 1.0)
    bary /= np.maximum(bary.sum(1, keepdims=True), 1e-12)
    return np.einsum("ij,ijk->ik", bary, uv0[src.faces[tri]]), tri


def transfer_uv(src: trimesh.Trimesh, uv0, d: trimesh.Trimesh):
    """UV for a decimated copy `d` of the uv-split mesh `src` (d may be welded across seams).
    Each face of d takes the uv island of the source face nearest its centre; corners lying on another island get the
    affine uv map of THAT island's nearest triangle extrapolated, so a corner across a seam never pulls uv from the
    other island (that produced triangles spanning the whole atlas = shattered texture). Vertices are split per island ->
    (mesh, per-vertex uv)."""
    uv0 = np.asarray(uv0, dtype=np.float64)
    lab = _uv_islands(src)
    _, _, tri_c = trimesh.proximity.closest_point(src, d.triangles_center)
    fis = lab[tri_c]
    vuv, vtri = _bary_uv(src, uv0, d.vertices)
    cuv = vuv[d.faces].copy()                                    # (nf, 3, 2) corner uv
    bad = lab[vtri][d.faces] != fis[:, None]
    anybad = bad.any(1)
    isls = np.unique(fis[anybad])
    if len(isls):
        # island face lists from one stable sort (ascending face ids, like flatnonzero(lab == isl)), and each island
        # as a triangle soup of the same triangles in the same order: closest_point gives the same answer as on
        # src.submesh(), without submesh's O(all faces) re-hashing per island (photogrammetry atlases: thousands
        # of islands -> minutes)
        order = np.argsort(lab, kind="stable")
        lo_i = np.searchsorted(lab[order], isls, "left")
        hi_i = np.searchsorted(lab[order], isls, "right")
        tris = src.triangles
    for k, isl in enumerate(isls):
        rows = np.flatnonzero((fis == isl) & anybad)
        sel = bad[rows]
        fi, ci = np.nonzero(sel)
        smap = order[lo_i[k]:hi_i[k]]
        sub = trimesh.Trimesh(tris[smap].reshape(-1, 3), np.arange(3 * len(smap)).reshape(-1, 3), process=False)
        pts = d.vertices[d.faces[rows[fi], ci]]
        _, _, tri = trimesh.proximity.closest_point(sub, pts)
        # extrapolate the nearest island triangle's affine uv map (unclamped barycentric): keeps the texture scale
        # across the seam instead of squeezing the island's border texels into a streak
        bary = trimesh.triangles.points_to_barycentric(sub.triangles[tri], pts)
        bary = np.nan_to_num(bary, nan=1.0 / 3)
        cuv[rows[fi], ci] = np.einsum("ij,ijk->ik", bary, uv0[src.faces[smap[tri]]])
    # split vertices per (vertex, island): uv is unique per pair because projection depends only on both
    pair = np.stack([d.faces.ravel(), np.repeat(fis, 3)], 1)
    up, first, inv = np.unique(pair, axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    V = d.vertices[up[:, 0]]
    F = inv.reshape(-1, 3)
    uv = cuv.reshape(-1, 2)[first]
    m = trimesh.Trimesh(V, F, process=False)
    m.visual = trimesh.visual.TextureVisuals(uv=uv)
    return m, uv


UV_SAMPLE_BARY = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1], [1 / 3, 1 / 3, 1 / 3],
                           [2 / 3, 1 / 6, 1 / 6], [1 / 6, 2 / 3, 1 / 6], [1 / 6, 1 / 6, 2 / 3],
                           [1 / 2, 1 / 2, 0], [0, 1 / 2, 1 / 2], [1 / 2, 0, 1 / 2]])
UV_BORDER_W = 10.0          # weight of the exact-uv equations of frozen border vertices


def _island_closest(src: trimesh.Trimesh, lab: np.ndarray, isl_of: np.ndarray, pts: np.ndarray):
    """Closest point of every pts[i] on the faces of src island isl_of[i] -> (closest point, src face index)."""
    cp = np.zeros_like(pts)
    tri = np.zeros(len(pts), np.int64)
    order = np.argsort(lab, kind="stable")
    sl = lab[order]
    tris = src.triangles
    for isl in np.unique(isl_of):
        rows = np.flatnonzero(isl_of == isl)
        smap = order[np.searchsorted(sl, isl, "left"):np.searchsorted(sl, isl, "right")]
        sub = trimesh.Trimesh(tris[smap].reshape(-1, 3), np.arange(3 * len(smap)).reshape(-1, 3), process=False)
        c, _, t = trimesh.proximity.closest_point(sub, pts[rows])
        cp[rows], tri[rows] = c, smap[t]
    return cp, tri


def fit_uv_affine(src: trimesh.Trimesh, uv0, d: trimesh.Trimesh):
    """UV for a border-locked decimation `d` of the uv-split mesh `src` (seams = open borders that never moved, so every
    connected piece of d lies on ONE uv island of src). Per island, the uv of d's vertices is the least-squares fit of
    the original uv over each new triangle's whole footprint (UV_SAMPLE_BARY points per face, closest point on the same
    island), with the frozen border vertices pinned to their exact original uv. Replaces corner-only re-projection
    (transfer_uv), which smeared the texture wherever the original map was not affine over a new triangle.
    -> (mesh, per-vertex uv, residual per face in uv units: mean distance of fitted vs original uv over the samples)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.linalg import lsqr
    uv0 = np.asarray(uv0, dtype=np.float64)
    lab = _uv_islands(src)
    F = np.asarray(d.faces)
    nf, nv = len(F), len(d.vertices)
    # island of every connected piece of d: majority of the src islands under its face centres
    _, _, tc = trimesh.proximity.closest_point(src, d.triangles_center)
    comp = _uv_islands(d)
    isl_face = np.zeros(nf, np.int64)
    for c in np.unique(comp):
        rows = np.flatnonzero(comp == c)
        isl_face[rows] = np.bincount(lab[tc[rows]]).argmax()
    B = UV_SAMPLE_BARY
    s = len(B)
    pts = np.einsum("sk,fkj->fsj", B, d.triangles).reshape(-1, 3)
    cp, tri = _island_closest(src, lab, np.repeat(isl_face, s), pts)
    bary = trimesh.triangles.points_to_barycentric(src.triangles[tri], cp)
    bary = np.clip(np.nan_to_num(bary, nan=1.0 / 3), 0.0, 1.0)
    bary /= np.maximum(bary.sum(1, keepdims=True), 1e-12)
    target = np.einsum("ij,ijk->ik", bary, uv0[src.faces[tri]])             # (nf*s, 2)
    # equations: sum_k B[s,k] * uv[F[f,k]] = target[f,s]
    rows = np.repeat(np.arange(nf * s), 3)
    cols = np.repeat(F, s, axis=0).reshape(-1)
    vals = np.tile(B.reshape(-1), nf)
    # pinned border vertices: exact uv of the coincident src vertex on the same island
    bv = _boundary_vertices(d)
    pin_uv = np.zeros((0, 2))
    if len(bv):
        vis = np.full(nv, -1, np.int64)
        vis[F.ravel()] = np.repeat(isl_face, 3)
        sV, sF = np.asarray(src.vertices), np.asarray(src.faces)
        vlab = np.full(len(sV), -1, np.int64)
        vlab[sF.ravel()] = np.repeat(lab, 3)
        tree = cKDTree(sV)
        dist, idx = tree.query(np.asarray(d.vertices)[bv], k=min(8, len(sV)))
        dist, idx = np.atleast_2d(dist), np.atleast_2d(idx)
        ok_rows, pin = [], []
        for j, v in enumerate(bv):
            for dd, ii in zip(dist[j], idx[j]):
                if dd < 1e-7 and vlab[ii] == vis[v]:
                    ok_rows.append(v)
                    pin.append(uv0[ii])
                    break
        if ok_rows:
            pb = np.asarray(ok_rows)
            base = nf * s
            rows = np.concatenate([rows, base + np.arange(len(pb))])
            cols = np.concatenate([cols, pb])
            vals = np.concatenate([vals, np.full(len(pb), UV_BORDER_W)])
            pin_uv = UV_BORDER_W * np.asarray(pin)
    A = coo_matrix((vals, (rows, cols)), shape=(nf * s + len(pin_uv), nv)).tocsr()
    rhs = np.vstack([target, pin_uv])
    uv = np.zeros((nv, 2))
    x0 = np.zeros((nv, 2))                                              # start: nearest-sample uv
    x0[F.ravel()] = target.reshape(nf, s, 2)[:, :3].reshape(-1, 2)
    for k in range(2):
        uv[:, k] = lsqr(A, rhs[:, k], x0=x0[:, k], atol=1e-12, btol=1e-12, iter_lim=2000)[0]
    fitted = np.einsum("sk,fkj->fsj", B, uv[F])
    resid = np.linalg.norm(fitted - target.reshape(nf, s, 2), axis=2).mean(1)
    m = trimesh.Trimesh(np.asarray(d.vertices), F, process=False)
    m.visual = trimesh.visual.TextureVisuals(uv=uv)
    return m, uv, resid


def _welded(m: trimesh.Trimesh) -> trimesh.Trimesh:
    w = trimesh.Trimesh(np.asarray(m.vertices).copy(), np.asarray(m.faces).copy(), process=False)
    w.merge_vertices(merge_tex=True, merge_norm=True)
    return w


def coarsen_detailed(fits: list[Fit], k: float, min_faces: int = 24, cancel=None, deviation: bool = True) -> list[Fit]:
    """Decimate faithful fits to ~k of their faces (budget fallback for the Detailed level).
    Textured fits: the uv-split mesh itself is decimated border-locked (seams are open borders: they never move, so
    no crack and no new triangle spans two uv islands), then uv is least-squares fitted over each new triangle's
    footprint (fit_uv_affine; data["uv_resid"] = 98th percentile residual in uv units). Seam vertices cannot
    collapse, so many small islands give a face-count floor. deviation=False is the cheap estimating pass: no uv
    fit, bytes still count the uv."""
    if k >= 1.0:
        return list(fits)
    targets = _allocate_faces(fits, k, min_faces)
    out = []
    for f, tgt in zip(fits, targets):
        _check(cancel)
        n = len(f.mesh.faces)
        uv0 = f.data.get("uv")
        has_uv = uv0 is not None and len(uv0) == len(f.mesh.vertices)
        if tgt >= n:
            d = None
        elif has_uv:                                    # never the unlocked fallback: it would move the seams
            d = _decimate_locked(f.mesh, tgt) if len(_boundary_vertices(f.mesh)) else _decimate(f.mesh, tgt)
            if d is not None:
                d.update_faces(d.nondegenerate_faces())
                d.remove_unreferenced_vertices()
                if not len(d.faces) or len(d.faces) >= n:
                    d = None
        else:
            d = _decimate(f.mesh, tgt)
        if d is None:
            out.append(f)
            continue
        uv, resid = None, None
        if has_uv and deviation:
            try:
                d, uv, resid = fit_uv_affine(f.mesh, uv0, d)
            except Exception:
                log.exception("uv fit failed on %s; keeping the original part", f.part)
                out.append(f)
                continue
        if deviation:
            dev = _Ref(f.mesh).vertex_dev(d)
            err = float(np.percentile(dev, 98)) if len(dev) else 0.0
        else:
            dev, err = np.zeros(len(d.vertices)), 0.0
        out.append(Fit(part=f.part, kind="faithful", mesh=d, err_mm=err * 1000.0,
                       est_bytes=mesh_bytes(d, has_uv), material=f.material,
                       data=dict(uv=uv, deviation_mm=np.asarray(dev) * 1000.0, coarsened=True,
                                 uv_resid=float(np.percentile(resid, 98)) if resid is not None and len(resid) else None)))
    return out


def fit_detailed_to(full: list[Fit], room: int, cancel=None):
    """Coarsen the Detailed level until its estimate fits `room` bytes -> (fits, face ratio k).
    room <= 0 or k below 1 % -> (None, 0)."""
    est = sum(f.est_bytes for f in full)
    if est <= room:
        return list(full), 1.0
    if room <= 0:
        return None, 0.0
    k = room / est
    for _ in range(5):
        if k < 0.01:
            return None, 0.0
        d = coarsen_detailed(full, k, cancel=cancel, deviation=False)
        got = sum(f.est_bytes for f in d)
        if got <= room:
            return coarsen_detailed(full, k, cancel=cancel), k
        k *= 0.97 * room / got
    return None, 0.0


def fit_lods(asset: Asset, s: Settings, progress=None, cancel=None) -> LodFits:
    """All three levels. Medium = hybrid at s.tolerance_mm; Simple = hybrid at tolerance x s.simple_tol_factor (tiny
    parts -> box); Detailed = faithful cleanup (uv kept when s.keep_textures). Budget (estimates): Medium + Simple are
    left alone; only Detailed is decimated just enough to fit (warning). Medium is coarsened only when Medium + Simple
    alone would take more than MS_SHARE of the budget."""
    def prog(fr, msg):
        if progress:
            progress(max(0.0, min(1.0, fr)), msg)

    warnings: list[str] = []
    merge_duplicate_materials(asset)
    det_items = _prep(asset, s, bool(s.keep_textures), cancel, lambda f, m: prog(0.05 * f, m), (0.0, 1.0))
    full = _faithful_fits(det_items)
    items = _prep(asset, s, False, cancel, lambda f, m: prog(0.05 + 0.05 * f, m), (0.0, 1.0))
    keys = [_instance_key(m) for _, m, _ in items]
    uniq: dict = {}
    for i, k in enumerate(keys):
        uniq.setdefault(k, i)
    ulist = list(uniq.values())
    nfaces = sum(len(items[i][1].faces) for i in ulist)
    prog(0.1, "clearance")
    gaps = _instance_gaps(items, keys, uniq, cancel)
    locked = _shared_borders(items)
    t_med = float(s.tolerance_mm) / 1000.0
    t_sim = t_med * max(1.0, float(s.simple_tol_factor))

    def assemble(res, j):
        out = []
        for i, (p, m, _uv) in enumerate(items):
            u = uniq[keys[i]]
            f0 = res[u][j]
            out.append(f0 if u == i else _translate_fit(f0, p, m.bounds[0] - items[u][1].bounds[0]))
        return out

    def run(tm, ts, lo, hi):
        fl = CLEAR_FLOOR * tm
        per = {u: [(_part_tol(tm, gaps[u], fl), False), (_part_tol(ts, gaps[u], fl), float(ts))] for u in ulist}
        return _run_pool(items, ulist, per, nfaces, cancel, lambda f, msg: prog(lo + (hi - lo) * f, msg), locked)

    res = run(t_med, t_sim, 0.12, 0.8)
    medium, simple = assemble(res, 0), assemble(res, 1)
    if not s.has_budget:                             # no limit: Detailed = full faithful mesh, tolerance as set
        prog(1.0, "done")
        return LodFits(detailed=list(full), medium=medium, simple=simple, tol_medium_mm=t_med * 1000.0,
                       tol_simple_mm=t_sim * 1000.0, detailed_ratio=1.0, warnings=warnings, detailed_full=full)
    budget = int(s.budget_bytes * DETAIL_MARGIN)
    est = lambda fs: sum(f.est_bytes for f in fs)
    tried = 0
    while est(medium) + est(simple) > MS_SHARE * budget and tried < MAX_RETRIES:
        tried += 1
        t_med *= 1.5
        t_sim = max(t_sim, t_med * 1.5)
        res = run(t_med, t_sim, 0.8, 0.85)
        medium, simple = assemble(res, 0), assemble(res, 1)
    if tried:
        warnings.append(f"Medium tolerance raised from {s.tolerance_mm:g} mm to {t_med * 1000:.2f} mm "
                        f"to fit {s.budget_mb:g} MB")
    prog(0.86, "detailed level")
    room = budget - est(medium) - est(simple)
    detailed, k = fit_detailed_to(full, room, cancel)
    if detailed is None:
        detailed, k = list(medium), 0.0
        warnings.append(f"Detailed level = Medium: faithful mesh cannot fit {s.budget_mb:g} MB")
    elif k < 1.0:
        warnings.append(f"Detailed level decimated to {k * 100:.0f}% of faces to fit {s.budget_mb:g} MB")
    prog(1.0, "done")
    return LodFits(detailed=detailed, medium=medium, simple=simple, tol_medium_mm=t_med * 1000.0,
                   tol_simple_mm=t_sim * 1000.0, detailed_ratio=k, warnings=warnings, detailed_full=full)


def fit_parts(asset: Asset, s: Settings, progress=None, cancel=None) -> list[Fit]:
    return fit_parts_ex(asset, s, progress, cancel)[0]
