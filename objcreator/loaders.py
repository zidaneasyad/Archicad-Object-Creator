"""Load any supported 3D file into an Asset (metres, Z-up, footprint centred on X/Y, base at z = 0 (bottom-centre origin)).

Readers
  .3dm                       rhino3dm  (block walk with xforms, MaterialFromParent, mirrored instances flip winding,
                                        Brep/Extrusion/SubD via cached render meshes, coarse fallback otherwise;
                                        images embedded in the file (V7/8 EmbeddedFiles, V5/6 RDK <embedded-files>)
                                        are extracted to <out_dir|temp>/_src_textures; mesh vertex colours kept)
  .ifc                       ifcopenshell geometry iterator (one part per product + material)
  .obj .stl .ply .glb .gltf .dae .off   trimesh (per-material groups, UVs, texture refs); assimp fallback
  .fbx .3ds                  assimp (assimp-py binding: static wheels for win_amd64/win_arm64/macOS universal2)

Mesh formats (trimesh/assimp) are split into connected components by vertex-index connectivity, like
prototype/hybrid.py (textured meshes -> UV islands, lounge chair = 66 parts); if that shatters a mesh
(< 8 faces per piece) position-welded components are used instead. 3dm objects and IFC
product+material groups stay whole.

Colours: objcreator.colour.resolve() per material (texture > material > display/layer/vertex > hint).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import struct
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np
import trimesh

from .colour import ColourInput, resolve
from .model import Asset, MaterialSpec, Part, Settings

log = logging.getLogger(__name__)

SUPPORTED = [".obj", ".fbx", ".glb", ".gltf", ".stl", ".dae", ".3ds", ".ply", ".3dm", ".ifc", ".off"]

UNIT_SCALE = {"mm": 0.001, "cm": 0.01, "m": 1.0, "in": 0.0254, "ft": 0.3048}
# source up axis when Settings.up_axis == "auto" (dae reads <up_axis> from the file)
DEFAULT_UP = {".gltf": "Y", ".glb": "Y", ".fbx": "Y", ".obj": "Y", ".dae": "Y",
              ".3ds": "Z", ".stl": "Z", ".ply": "Z", ".off": "Z", ".3dm": "Z", ".ifc": "Z"}
# unit prior for unit-less formats when Settings.unit == "auto"
UNIT_PRIOR = {".fbx": "cm", ".stl": "mm", ".obj": "m", ".ply": "m", ".off": "m", ".3ds": "m", ".dae": "m"}
LINEAR_COLOUR_EXT = {".gltf", ".glb", ".fbx"}   # base colours stored linear (glTF spec; FBX via assimp)
MAX_COMPONENTS = 2000                            # (kept for callers) old one-part threshold
MAX_PARTS = 500                                  # hard cap; smaller pieces beyond it join a remainder part
TINY_ISLAND_FACES = 8                            # median island below this = shattered (scan / triangle soup)
MAX_INPUT_FACES = 6_000_000                      # after pre-decimation, above this: friendly "too big" message
PREDECIMATE_FACES = 500_000                      # more triangles than this in a file -> pre-decimate (scans) ...
WORK_FACES = 250_000                             # ... to about this many (split over the meshes by face count).
# 250k: fitting stays ~1-2 min, and a 2 MB budget still gets a real Detailed level (fit_detailed_to gives up below 1 %
# of the working faces: a 1M-face working mesh -> Detailed = Medium, 255 faces for a 1.6 m statue)
BIG_FILE_BYTES = 64 * 2**20                      # bigger files: streaming OBJ reader, trimesh without process()
SLAB_FACES = 1_500_000                           # pre-decimation works in slabs of about this many faces (RAM)


@dataclass
class _Raw:
    parts: list = field(default_factory=list)      # (name, trimesh in source units/axes, ci_key)
    cis: dict = field(default_factory=dict)        # ci_key -> ColourInput
    unit: Optional[str] = None                     # declared unit label, None = unknown
    unit_scale: Optional[float] = None             # declared unit -> metres
    up: Optional[str] = None                       # declared up axis
    split: bool = True                             # split into connected components


# ======================================================================= public
def load(path: str, s: Optional[Settings] = None, keep_full: Optional[bool] = None) -> Asset:
    """Read `path` and return an Asset normalised to metres, Z-up, footprint centred on X/Y, base at z = 0 (Settings.origin).
    Huge files (> PREDECIMATE_FACES) are pre-decimated to a ~WORK_FACES working copy (`asset.parts`: preview, plan
    bake, Optimise fits). keep_full (default: as-is settings, i.e. mode "faithful" and not multi_lod) also keeps the
    full-resolution meshes in `asset.full_parts` for the as-is 3D; otherwise full_asset() re-reads them on demand."""
    s = s or Settings()
    if keep_full is None:
        keep_full = s.mode == "faithful" and not s.multi_lod
    p = Path(path)
    raw = _read(p, s)
    _check_geometry(p, raw)
    nf0 = int(sum(len(m.faces) for _, m, _ in raw.parts if m is not None))
    try:
        note, full = _predecimate(raw, keep_full=keep_full)
    except MemoryError:
        raise ValueError(f"{p.name} needs more memory than this computer has free. "
                         "Close other programs, or decimate the model first.") from None
    if note:
        log.info("%s: %s", p.name, note)
    nf = sum(len(m.faces) for _, m, _ in raw.parts if m is not None)
    if nf > MAX_INPUT_FACES:
        raise ValueError(f"{p.name} has {nf:,} triangles, more than Object Creator can handle "
                         f"({MAX_INPUT_FACES:,}). Decimate it first (e.g. Blender Decimate or Rhino ReduceMesh).")
    try:
        asset = _finalise(p, raw, s, full=full)
        if note:
            asset.__dict__["load_note"] = note
            asset.__dict__["full_faces"] = nf0           # triangles in the file (before pre-decimation)
        return asset
    except MemoryError:
        raise ValueError(f"{p.name} ({nf:,} triangles) needs more memory than this computer has free. "
                         "Close other programs, or decimate the model first.") from None


def _uses_draco(p: Path) -> bool:
    """glTF / GLB declaring KHR_draco_mesh_compression (the JSON sits at the start of a GLB, or is the .gltf itself)."""
    if p.suffix.lower() not in (".glb", ".gltf"):
        return False
    try:
        with open(p, "rb") as fh:
            return b"KHR_draco_mesh_compression" in fh.read(4 * 1024 * 1024)
    except OSError:
        return False


def _check_geometry(p: Path, raw: "_Raw") -> None:
    """Refuse a file whose meshes came out with no size (all vertices on one point). trimesh does this for a
    Draco-compressed glTF when DracoPy is missing: it warns and fills the vertices with placeholder zeros, and every
    later step (plan bake, preview, fits) would fail on the empty object with an unhelpful numpy error."""
    vs = [np.asarray(m.vertices) for _, m, _ in raw.parts if m is not None and len(m.vertices)]
    if vs:
        V = np.vstack(vs)
        if np.all(np.isfinite(V)) and float(np.ptp(V, axis=0).max()) > 1e-9:
            return
    if _uses_draco(p):
        try:
            import DracoPy  # noqa: F401
        except ImportError:
            raise ValueError(f"{p.name} uses Draco mesh compression, and the Draco decoder (Python package "
                             "DracoPy) is not installed. Install it (pip install DracoPy) and load the file again, "
                             "or export the model without Draco compression.") from None
        raise ValueError(f"{p.name} uses Draco mesh compression that could not be decoded. "
                         "Export the model without Draco compression.")
    raise ValueError(f"{p.name} has no usable geometry: all of its vertices are at one point.")


def _read(p: Path, s: Settings) -> "_Raw":
    """Reader dispatch by extension -> _Raw (source units / axes, not split)."""
    ext = p.suffix.lower()
    if ext not in SUPPORTED:
        raise ValueError(f"unsupported file type {ext!r}; supported: {' '.join(SUPPORTED)}")
    if not p.is_file():
        raise FileNotFoundError(str(p))
    if ext == ".3dm":
        return _load_3dm(p, s)
    if ext == ".ifc":
        return _load_ifc(p, s)
    if ext in (".fbx", ".3ds"):
        return _load_assimp(p, s)
    try:
        raw = _load_trimesh(p, s)
        if not raw.parts:
            raise ValueError("trimesh found no triangle meshes")
        return raw
    except Exception as e:                    # noqa: BLE001 - any reader failure -> assimp
        log.warning("trimesh failed on %s (%s); trying assimp", p.name, e)
        return _load_assimp(p, s)


def is_reduced(asset: Asset) -> bool:
    """True when the loader pre-decimated some source meshes (asset.parts is a reduced working copy)."""
    return bool(asset.__dict__.get("_decimated"))


def ensure_full(asset: Asset, s: Optional[Settings] = None) -> None:
    """Make sure asset.full_parts holds the full-resolution meshes of every pre-decimated source mesh: re-reads the
    source file (same reader, same transform as the first load) when the load did not keep them. No-op otherwise."""
    dec = asset.__dict__.get("_decimated")
    if not dec or asset.full_parts is not None:
        return
    raw = _read(Path(asset.source), s or Settings())
    if len(raw.parts) <= max(dec):
        raise ValueError(f"{Path(asset.source).name} changed since it was loaded; load it again")
    asset.full_parts = _full_parts(asset, {i: raw.parts[i] for i in dec})
    del raw


def full_asset(asset: Asset, s: Optional[Settings] = None, merge: bool = True) -> Asset:
    """Full-resolution view for the as-is 3D: the full mesh of every pre-decimated source + the working parts of all
    other sources (shared objects). Same materials list object. Returns `asset` itself when nothing was reduced.
    merge: merge duplicate materials on the real asset first (fit_parts_ex merges on the view, which could not remap
    the working parts of pre-decimated sources)."""
    if not is_reduced(asset):
        return asset
    ensure_full(asset, s)
    if merge:
        from .simplify import merge_duplicate_materials
        merge_duplicate_materials(asset)             # remaps working AND full parts
    dec = set(asset.__dict__["_decimated"])
    parts = list(asset.full_parts or []) + [p for p in asset.parts if p.src not in dec]
    view = Asset(source=asset.source, parts=parts, materials=asset.materials, unit_guess=asset.unit_guess,
                 up_guess=asset.up_guess)
    for k in ("unit_note", "load_note"):
        if k in asset.__dict__:
            view.__dict__[k] = asset.__dict__[k]
    view.__dict__["full_view_of"] = asset
    return view


def _full_parts(asset: Asset, meshes: dict, transform: bool = True) -> list:
    """Full-resolution Parts (one per pre-decimated source mesh, not split) in the asset's final coordinates.
    transform=False: the meshes are already in final coordinates (first load)."""
    out = []
    for i, (name, m, key) in sorted(meshes.items()):
        if m is None or len(m.faces) == 0:
            continue
        if transform:
            m.apply_transform(asset.__dict__["_load_xform"])     # positive det: no winding change
        _strip_heavy_visual(m)
        mat = next((q.material for q in asset.parts if q.src == i), asset.__dict__.get("_src_material", {}).get(i, 0))
        out.append(Part(name=name, mesh=m, material=mat, uv=_uv_of(m), src=i))
    return out


# ======================================================================= normalisation
def _guess_unit(size: float, prior: str) -> str:
    """Pick the unit that makes the largest dimension plausible for a library object (~0.1..10 m)."""
    if size <= 0:
        return prior
    if 0.1 <= size * UNIT_SCALE[prior] <= 10:
        return prior
    return min(("m", "cm", "mm"), key=lambda u: abs(math.log10(size * UNIT_SCALE[u])))


_UNIT_LABEL = {**{round(v, 12): k for k, v in UNIT_SCALE.items()}, 0.1: "dm", 1000.0: "km"}


def _unit_sanity(size: float, unit: str, scale: float) -> tuple:
    """Declared unit gave an implausible single-object size (< 0.25 m or > 30 m): try x10/x100/x1000 and
    /10/ /100 /1000, keep the one whose max extent is closest to 1 m within 0.3..5 m.
    Returns (unit, scale, note); note is "" when nothing changed."""
    ext_m = size * scale
    if 0.25 <= ext_m <= 30.0 or size <= 0:
        return unit, scale, ""
    best = None
    for f in (10.0, 100.0, 1000.0, 0.1, 0.01, 0.001):
        m = ext_m * f
        if 0.3 <= m <= 5.0:
            d = abs(math.log10(m))
            if best is None or d < best[0]:
                best = (d, f)
    if best is None:
        return unit, scale, ""
    new_scale = scale * best[1]
    new_unit = _UNIT_LABEL.get(round(new_scale, 12), f"{new_scale:g} m")
    return new_unit, new_scale, f"declared {unit}, looks like {new_unit} -> corrected"


def _rot_x90() -> np.ndarray:
    """Y-up -> Z-up: (x, y, z) -> (x, -z, y). Proper rotation, keeps winding."""
    return trimesh.transformations.rotation_matrix(math.pi / 2, [1, 0, 0])


def _components(m: trimesh.Trimesh) -> list:
    """Face-index arrays of the parts to make from one mesh.

    First choice = the mesh's own vertex-index connectivity (after trimesh's UV-aware vertex merge this
    splits textured meshes into UV islands, e.g. lounge chair -> 66 parts). The decision is made on the
    face counts alone, before any submesh is built. If the islands are shattered (median < 8 faces, avg
    < 8, or more than MAX_PARTS: photogrammetry scans, flat-shaded soup) use connectivity by vertex
    POSITION instead (physical pieces; per-face UVs stay valid because the split runs on the original
    vertices). If still more than MAX_PARTS pieces, the largest MAX_PARTS - 1 are kept and the rest are
    merged into one remainder group."""
    nf = len(m.faces)
    if nf == 0:
        return []

    def groups(adj):
        labels = trimesh.graph.connected_component_labels(adj, node_count=nf)
        return labels, (int(labels.max()) + 1 if len(labels) else 0)

    labels, n = groups(m.face_adjacency)
    if n > 1:
        counts = np.bincount(labels, minlength=n)
        if n > MAX_PARTS or n > max(1, nf // 8) or float(np.median(counts)) < TINY_ISLAND_FACES:
            welded = trimesh.Trimesh(m.vertices.copy(), m.faces.copy(), process=False)
            welded.merge_vertices(merge_tex=True, merge_norm=True)
            labels, n = groups(welded.face_adjacency)
            del welded
    if n <= 1:
        return [np.arange(nf)]
    if n > MAX_PARTS:                              # keep the biggest pieces, merge the crumbs
        counts = np.bincount(labels, minlength=n)
        keep = np.argsort(-counts, kind="stable")[:MAX_PARTS - 1]
        remap = np.full(n, MAX_PARTS - 1, dtype=np.int64)
        remap[keep] = np.arange(len(keep))
        labels, n = remap[labels], MAX_PARTS
    order = np.argsort(labels, kind="stable")
    cuts = np.flatnonzero(np.diff(labels[order])) + 1
    return [np.sort(g) for g in np.split(order, cuts)]


def _predecimate(raw: _Raw, progress=None, keep_full: bool = False) -> tuple:
    """Huge inputs (photogrammetry scans, millions of triangles): decimate every big mesh to its share of
    WORK_FACES before splitting / fitting. The working copy drives every later step (components, cleanup, error metric,
    uv transfer, preview, plan, Optimise LODs) fast and in RAM. Textured meshes keep their uv (chart-aware transfer,
    _decimate_textured). -> (note for the UI, "" = untouched; {raw index: full (name, mesh, key)}). The dict always
    lists every decimated index; the full mesh is kept (value) only with keep_full (as-is 3D), else value None."""
    sizes = [len(m.faces) if m is not None else 0 for _, m, _ in raw.parts]
    total = int(sum(sizes))
    if total <= PREDECIMATE_FACES:
        return "", {}
    full: dict = {}
    for i, (name, m, key) in enumerate(raw.parts):
        tgt = max(int(WORK_FACES * sizes[i] / total), 1000)
        if m is None or sizes[i] <= tgt * 1.05:
            continue
        if progress:
            progress(f"decimating {name} ({sizes[i]:,} -> {tgt:,} triangles)")
        d = _decimate_textured(m, tgt)
        raw.parts[i] = (name, d, key)
        full[i] = (name, m, key) if keep_full else None
        del m, d
    after = sum(len(m.faces) for _, m, _ in raw.parts if m is not None)
    return f"decimated {total:,} -> {after:,} triangles" + (" (full resolution kept for as-is)" if keep_full else ""), full


def _drop_decimation_crumbs(d: trimesh.Trimesh, small: int = 32) -> None:
    """Quadric decimation of a dense scan leaves fold-over face pairs (same 3 vertices twice, zero volume) and a few
    triangles hanging on non-manifold edges; by edge connectivity each is a separate 2..6-face piece (6M-face scan ->
    ~8000 'parts'). Remove every face whose vertex triple occurs more than once, then pieces of < `small` faces that
    share a vertex with a bigger piece. Isolated small pieces (real separate bits) are kept."""
    f = np.asarray(d.faces)
    if len(f) == 0:
        return
    srt = np.sort(f, 1)
    _, inv, cnt = np.unique(srt, axis=0, return_inverse=True, return_counts=True)
    keep = cnt[inv.reshape(-1)] == 1
    del srt, inv, cnt
    if not keep.all():
        d.update_faces(keep)
    f = np.asarray(d.faces)
    if len(f) < 2:
        d.remove_unreferenced_vertices()
        return
    lab = trimesh.graph.connected_component_labels(d.face_adjacency, node_count=len(f))
    cnt = np.bincount(lab)
    tiny = cnt[lab] < small
    if tiny.any() and not tiny.all():
        used = np.zeros(len(d.vertices), bool)
        used[f[~tiny].ravel()] = True
        touch = np.bincount(lab, weights=(tiny & used[f].any(1)).astype(np.float64), minlength=len(cnt)) > 0
        crumb = tiny & touch[lab]
        if crumb.any():
            d.update_faces(~crumb)
    d.remove_unreferenced_vertices()


def _quadric_slabs(V: np.ndarray, F: np.ndarray, target: int) -> tuple:
    """fast_simplification on a welded mesh -> (vertices, faces). It needs ~280 B per face (6M faces: +1.7 GB), so
    big meshes go in slabs along their longest axis: each slab is decimated with its border frozen (slabs still
    meet exactly), the slabs are re-welded, and a last pass on the much smaller mesh reaches `target`."""
    import fast_simplification as fs
    n = len(F)
    if n <= SLAB_FACES * 1.2:
        return fs.simplify(V, F, target_count=target)
    k = int(math.ceil(n / SLAB_FACES))
    ax = int(np.argmax(V.max(0) - V.min(0)))
    c = V[F[:, 0], ax]
    slab = np.searchsorted(np.quantile(c, np.linspace(0, 1, k + 1)[1:-1]), c)
    del c
    Vs, Fs, off = [], [], 0
    for i in range(k):
        Fi = F[slab == i]
        used, inv = np.unique(Fi, return_inverse=True)
        del Fi
        ti = max(int(2.0 * target * (inv.size // 3) / n), 1000)   # 2x: the last pass does the rest
        v2, f2 = fs.simplify(V[used], inv.reshape(-1, 3), target_count=ti, preserve_border=True)
        del used, inv
        Vs.append(v2)
        Fs.append(np.asarray(f2, dtype=np.int64) + off)
        off += len(v2)
    del slab
    w = trimesh.Trimesh(np.concatenate(Vs), np.concatenate(Fs), process=False)
    del Vs, Fs
    w.merge_vertices()                                          # frozen slab borders: identical positions
    return fs.simplify(np.asarray(w.vertices), np.asarray(w.faces), target_count=target)


def _decimate_textured(m: trimesh.Trimesh, target: int) -> trimesh.Trimesh:
    """Quadric-decimate `m` to ~target faces. The mesh is welded by position first (uv seams would otherwise open
    into cracks). With uv: each new face takes the uv chart of the original face nearest its centre; each corner's
    uv is the (unclamped) barycentric uv of the nearest original face of THAT chart, and vertices are split per
    (vertex, chart) so the result is a uv-split mesh like the input. KD-trees only (no per-island meshes / rtree),
    so it runs on 6M faces in seconds and a few hundred MB."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    uv = _uv_of(m)
    V, F = np.asarray(m.vertices), np.asarray(m.faces)
    w = trimesh.Trimesh(V, F, process=False)
    w.merge_vertices(merge_tex=True, merge_norm=True)
    dv, df = _quadric_slabs(np.asarray(w.vertices), np.asarray(w.faces), int(target))
    del w
    d = trimesh.Trimesh(dv, df, process=False)
    del dv, df
    d.update_faces(d.nondegenerate_faces())
    _drop_decimation_crumbs(d)
    if uv is None or len(d.faces) == 0:
        return d
    # uv charts of the original (index connectivity of the uv-split mesh)
    nv = len(V)
    e = np.concatenate([F[:, [0, 1]], F[:, [1, 2]]])
    g = coo_matrix((np.ones(len(e), bool), (e[:, 0], e[:, 1])), shape=(nv, nv))
    del e
    _, vlab = connected_components(g, directed=False)
    del g
    flab = vlab[F[:, 0]]
    del vlab
    V32 = V.astype(np.float32)
    cen = V32[F[:, 0]]
    cen += V32[F[:, 1]]
    cen += V32[F[:, 2]]
    cen /= 3.0
    del V32
    from scipy.spatial import cKDTree
    tree = cKDTree(cen)
    del cen
    dF, dV = np.asarray(d.faces), np.asarray(d.vertices)
    _, sf = tree.query(dV[dF].mean(1), workers=-1)                  # nearest original face per new face
    fis = flab[sf]
    nch = int(flab.max()) + 1
    pair = dF.astype(np.int64) * nch + np.repeat(fis, 3).reshape(-1, 3)
    up, first, inv = np.unique(pair.ravel(), return_index=True, return_inverse=True)
    del pair
    vi, ch = up // nch, up % nch
    pts = dV[vi]
    kq = 8
    _, cand = tree.query(pts, k=kq, workers=-1)
    del tree
    ok = flab[cand] == ch[:, None]
    face = np.where(ok.any(1), cand[np.arange(len(cand)), ok.argmax(1)], sf[first // 3])
    del cand, ok
    tri = V[F[face]]
    bary = trimesh.triangles.points_to_barycentric(tri, pts)
    bary = np.nan_to_num(bary, nan=1.0 / 3, posinf=1.0 / 3, neginf=1.0 / 3)
    wild = np.abs(bary).max(1) > 3.0                                # sliver triangle: clamp instead of extrapolate
    if wild.any():
        b = np.clip(bary[wild], 0.0, 1.0)
        bary[wild] = b / np.maximum(b.sum(1, keepdims=True), 1e-12)
    uvn = np.einsum("ij,ijk->ik", bary, uv[F[face]])
    out = trimesh.Trimesh(pts, inv.reshape(-1, 3), process=False)
    out.visual = trimesh.visual.TextureVisuals(uv=uvn)
    return out


def _strip_heavy_visual(m: trimesh.Trimesh) -> None:
    """Drop the decoded texture image (material) from a mesh before it is split. trimesh's submesh()
    deep-copies the material per piece, e.g. a 4096 px jpg = 48 MB x 900 pieces -> out of memory. The
    texture is already tracked as a file path on the MaterialSpec; parts only need the UVs."""
    vis = m.visual
    if isinstance(vis, trimesh.visual.TextureVisuals) and getattr(vis, "material", None) is not None:
        uv = getattr(vis, "uv", None)
        m.visual = trimesh.visual.TextureVisuals(uv=None if uv is None else np.asarray(uv).copy())


def _uv_of(m: trimesh.Trimesh) -> Optional[np.ndarray]:
    uv = getattr(m.visual, "uv", None) if m.visual is not None and m.visual.kind == "texture" else None
    if uv is None or len(uv) != len(m.vertices):
        return None
    return np.asarray(uv, dtype=np.float64)


def _finalise(p: Path, raw: _Raw, s: Settings, full: Optional[dict] = None) -> Asset:
    """full: {raw index: (name, full mesh, key) | None} from _predecimate (pre-decimated sources)."""
    ext = p.suffix.lower()
    full = full or {}
    meshes = [(i, n, m, k) for i, (n, m, k) in enumerate(raw.parts) if m is not None and len(m.faces) > 0]
    if not meshes:
        raise ValueError(f"{p.name}: no mesh geometry found")

    # ---- unit
    unit_note = ""
    lo = np.min([m.bounds[0] for _, _, m, _ in meshes], 0)
    hi = np.max([m.bounds[1] for _, _, m, _ in meshes], 0)
    size = float((hi - lo).max())
    if s.unit != "auto" and ext != ".ifc":           # IFC geometry is already in metres (file units applied)
        unit, scale = s.unit, UNIT_SCALE[s.unit]
    elif raw.unit_scale is not None:
        unit, scale = raw.unit or "m", raw.unit_scale
        if ext != ".ifc":
            unit, scale, unit_note = _unit_sanity(size, unit, scale)
    else:
        unit = _guess_unit(size, UNIT_PRIOR.get(ext, "m"))
        scale = UNIT_SCALE[unit]

    # ---- up axis + user rotation
    up = s.up_axis if s.up_axis != "auto" else (raw.up or DEFAULT_UP.get(ext, "Z"))
    M = np.diag([scale, scale, scale, 1.0])
    if up == "Y":
        M = _rot_x90() @ M
    if s.rotate_z_deg % 360:
        M = trimesh.transformations.rotation_matrix(math.radians(s.rotate_z_deg), [0, 0, 1]) @ M

    # ---- materials: resolve once per ColourInput, dedupe identical results
    specs: list[MaterialSpec] = []
    key_to_idx: dict = {}
    seen: dict = {}
    names: dict = {}
    for key, ci in raw.cis.items():
        ms = resolve(ci, s)
        sig = (ms.name, ms.srgb255, round(ms.transparency, 4), ms.texture.path if ms.texture else None,
               ms.source_of_colour)
        if sig in seen:
            key_to_idx[key] = seen[sig]
            continue
        n = names.get(ms.name, 0)
        names[ms.name] = n + 1
        if n:                                        # same source name, different colour -> keep both
            ms.name = f"{ms.name} ({n + 1})"
        seen[sig] = key_to_idx[key] = len(specs)
        specs.append(ms)
    if not specs:
        specs.append(MaterialSpec(name="default", color=(0.8, 0.8, 0.8), source_of_colour="hint"))

    # ---- parts
    parts: list[Part] = []
    used: dict = {}
    for src, name, m, key in meshes:
        m.apply_transform(M)                         # positive det: no winding change
        groups = _components(m) if raw.split else [np.arange(len(m.faces))]
        if len(groups) > 1:
            _strip_heavy_visual(m)
        for gi, faces in enumerate(groups):
            sub = m if len(groups) == 1 else m.submesh([faces], append=True, only_watertight=False)
            if len(sub.faces) == 0:
                continue
            base = name if len(groups) == 1 else f"{name}_{gi:03d}"
            k = used.get(base, 0)
            used[base] = k + 1
            pname = base if k == 0 else f"{base}_{k}"
            parts.append(Part(name=pname, mesh=sub, material=key_to_idx.get(key, 0), uv=_uv_of(sub), src=src))
    kept = {i: v for i, v in full.items() if v is not None}
    for i, (name, fm, key) in kept.items():          # full-resolution copies: same transform as their working copy
        fm.apply_transform(M)

    lo = np.min([pt.mesh.bounds[0] for pt in parts] + [fm.bounds[0] for _, fm, _ in kept.values()], 0)
    shift = -lo                                    # min_corner / bottom_back_left: min corner at 0,0,0
    if s.origin == "bottom_center":                # default: footprint centred on X/Y, base stays on z = 0
        # (no vertical centring: a chair's anchor stays at the floor). Centre on the parts that survive
        # cleanup, so stray junk fragments (< min_part_mm) don't pull the anchor off the real object.
        real = [pt for pt in parts if float(np.max(pt.mesh.extents)) * 1000.0 >= s.min_part_mm
                and float(pt.mesh.area) > 1e-8] or parts          # also skip zero-area / degenerate meshes
        clo = np.min([pt.mesh.bounds[0] for pt in real], 0)
        chi = np.max([pt.mesh.bounds[1] for pt in real], 0)
        shift[:2] = -(clo[:2] + chi[:2]) / 2.0
    for pt in parts:
        pt.mesh.apply_translation(shift)
    src_up = up if up in ("Y", "Z") else "Z"
    asset = Asset(source=str(p.resolve()), parts=parts, materials=specs, unit_guess=unit, up_guess=src_up)
    if unit_note:
        asset.__dict__["unit_note"] = unit_note
    if full:                                         # pre-decimated: remember how to rebuild the full meshes
        asset.__dict__["_decimated"] = sorted(full)
        asset.__dict__["_load_xform"] = trimesh.transformations.translation_matrix(shift) @ M
        asset.__dict__["_src_material"] = {i: key_to_idx.get(raw.parts[i][2], 0) for i in full}
        if kept:
            for i, (name, fm, key) in kept.items():
                fm.apply_translation(shift)
            asset.full_parts = _full_parts(asset, kept, transform=False)
    return asset


def _cache_dir(p: Path, s: Settings) -> Path:
    """Where images embedded in a source file are written (needed as files for TextureRef/embedding)."""
    h = hashlib.sha1(str(p.resolve()).encode("utf-8")).hexdigest()[:10]
    root = Path(s.out_dir) / "_src_textures" if s.out_dir else Path(tempfile.gettempdir()) / "objcreator_textures"
    d = root / f"{p.stem}_{h}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save_image(img, d: Path, stem: str) -> Optional[str]:
    try:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem) or "tex"
        # a still-encoded JPEG/PNG (glb buffer view) is written byte for byte: no decode, no slow re-encode
        fmt = getattr(img, "format", None)
        fp = getattr(img, "fp", None)
        if fmt in ("JPEG", "PNG") and hasattr(fp, "getvalue"):
            out = d / f"{safe}.{'jpg' if fmt == 'JPEG' else 'png'}"
            if not out.exists():
                out.write_bytes(fp.getvalue())
            return str(out)
        out = d / f"{safe}.png"
        if not out.exists():
            img.save(out)
        return str(out)
    except Exception:  # noqa: BLE001
        return None


# ======================================================================= trimesh (obj stl ply glb gltf dae off)
def _gltf_json(p: Path) -> dict:
    if p.suffix.lower() == ".glb":
        with open(p, "rb") as fh:
            magic, _ver, _len = struct.unpack("<4sII", fh.read(12))
            if magic != b"glTF":
                return {}
            clen, ctype = struct.unpack("<II", fh.read(8))
            return json.loads(fh.read(clen).decode("utf-8")) if ctype == 0x4E4F534A else {}
    with open(p, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _gltf_materials(p: Path) -> dict:
    """material name -> ColourInput fields from the glTF JSON (exact float factors, image URIs)."""
    try:
        js = _gltf_json(p)
    except Exception:  # noqa: BLE001
        return {}
    images, textures = js.get("images", []), js.get("textures", [])

    def uri_of(texinfo):
        if not texinfo or "index" not in texinfo:
            return None
        try:
            src = textures[texinfo["index"]].get("source")
            uri = images[src].get("uri") if src is not None else None
        except (IndexError, KeyError, TypeError):
            return None
        if uri and not uri.startswith("data:"):
            from urllib.parse import unquote
            return unquote(uri)
        return "<embedded>"                                 # bufferView / data URI: image comes from trimesh

    out = {}
    for i, m in enumerate(js.get("materials", [])):
        name = m.get("name") or f"material_{i}"
        pbr = m.get("pbrMetallicRoughness", {}) or {}
        ext = m.get("extensions", {}) or {}
        sg = ext.get("KHR_materials_pbrSpecularGlossiness")
        factor = pbr.get("baseColorFactor", (sg or {}).get("diffuseFactor", [1, 1, 1, 1]))
        tex = uri_of(pbr.get("baseColorTexture") or (sg or {}).get("diffuseTexture"))
        tr = 0.0
        if m.get("alphaMode") == "BLEND":
            tr = 1.0 - float(factor[3] if len(factor) > 3 else 1.0)
        trans = ext.get("KHR_materials_transmission")
        if trans:
            tr = max(tr, float(trans.get("transmissionFactor", 0.0)))
        # glTF default metallicFactor is 1.0, but with a metallicRoughness texture the real value is per-pixel
        metallic = pbr.get("metallicFactor", 0.0 if pbr.get("metallicRoughnessTexture") else 1.0)
        out[name] = dict(base=tuple(float(v) for v in factor[:3]), tex=tex, metallic=float(metallic), tr=tr)
    return out


def _mtl_materials(p: Path) -> dict:
    """OBJ: parse every mtllib -> {name: dict(Kd, map_Kd, tr, Pm, illum)}. Kd is sRGB."""
    libs = []
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("mtllib"):
                    libs.append(line[6:].strip())
    except OSError:
        return {}
    out: dict = {}
    for lib in libs:
        mp = (p.parent / lib.replace("\\", "/"))
        if not mp.is_file():
            continue
        cur = None
        for line in mp.read_text(encoding="utf-8", errors="replace").splitlines():
            t = line.strip().split()
            if not t:
                continue
            key = t[0].lower()
            if key == "newmtl":
                cur = line.strip()[6:].strip()
                out[cur] = {}
            elif cur is None:
                continue
            elif key == "kd" and len(t) >= 4:
                out[cur]["kd"] = tuple(float(v) for v in t[1:4])
            elif key == "map_kd":
                out[cur]["map"] = _mtl_filename(t[1:])
            elif key == "d" and len(t) >= 2:
                out[cur]["tr"] = 1.0 - float(t[1])
            elif key == "tr" and len(t) >= 2:
                out[cur]["tr"] = float(t[1])
            elif key == "pm" and len(t) >= 2:
                out[cur]["pm"] = float(t[1])
            elif key == "illum" and len(t) >= 2:
                out[cur]["illum"] = int(float(t[1]))
    return out


def _mtl_filename(tokens: list) -> str:
    """Strip map options (-s 1 1 1 -o 0 0 0 -bm 1 ...) and return the file name (may contain spaces)."""
    i, n = 0, len(tokens)
    while i < n and tokens[i].startswith("-"):
        i += 1
        while i < n and re.fullmatch(r"[-+]?\d*\.?\d+(e[-+]?\d+)?|on|off", tokens[i], re.I):
            i += 1
    return " ".join(tokens[i:])


def _dae_header(p: Path) -> tuple:
    """(unit metres or None, up axis 'Y'/'Z'/None) from a COLLADA file header."""
    try:
        head = p.read_bytes()[:20000].decode("utf-8", errors="replace")
    except OSError:
        return None, None
    m = re.search(r'<unit[^>]*meter\s*=\s*"([0-9.eE+-]+)"', head)
    u = re.search(r"<up_axis>\s*([XYZ])_UP\s*</up_axis>", head)
    return (float(m.group(1)) if m else None), (u.group(1) if u else None)


_OBJ_CHUNK = 32 * 2**20
_OBJ_OTHER_OK = frozenset(b"#ogsml\r\n")           # line starts the fast OBJ reader may skip (comment, o, g, s, mtllib, l)


_TR_V, _TR_VT, _TR_F = bytes.maketrans(b"v", b" "), bytes.maketrans(b"vt", b"  "), bytes.maketrans(b"f/", b"  ")


class _ObjLayout(Exception):
    """The fast OBJ reader met a layout it does not handle (relative indices, odd lines): use trimesh."""


def _line_tokens(seg: np.ndarray, starts: np.ndarray, raw: Optional[np.ndarray] = None) -> tuple:
    """Per line of a byte segment (every line ends with b'\\n'): number of whitespace-separated tokens, and of
    slashes in `raw` (the untranslated segment, same length) when given."""
    ws = (seg == 32) | (seg == 9) | (seg == 13) | (seg == 10)
    tok = ~ws
    tok[1:] &= ws[:-1]
    cnt = np.add.reduceat(tok, starts)
    return cnt, (None if raw is None else np.add.reduceat(raw == 47, starts))


def _rows(buf: bytes, n: int, dtype) -> Optional[np.ndarray]:
    """`n` whitespace-separated rows -> (n, cols) array via numpy's C reader (~5x np.fromstring), None when the rows
    differ in length or do not parse."""
    import io
    try:
        a = np.loadtxt(io.BytesIO(buf), dtype=dtype, ndmin=2, comments=None)
    except ValueError:
        return None
    return a if a.shape[0] == n else None


def _read_obj_fast(p: Path):
    """Streaming numpy OBJ reader for big files (photogrammetry scans). trimesh's reader holds several copies of the
    whole text plus one Python string per face line: ~8x the file size in RAM and minutes for 200 MB.
    Reads 32 MB blocks; each run of v / vt / f lines is parsed in one np.loadtxt call (np.fromstring for runs
    of mixed triangles / quads).
    -> (v, vc|None, vt|None, {material: [(fv, ft|None), ...]}, material order, leading `o` name|None).
    Raises _ObjLayout for anything unusual (relative/zero indices, indented or unknown lines, mixed per-vertex
    face formats); the caller then uses trimesh."""
    vs, vcs, vts, groups, order = [], [], [], {}, []
    state = {"mtl": None, "nv": 0, "nvt": 0, "obj": None, "started": False}

    def run(data: bytes, t: int, a: int, b: int, ls: np.ndarray, le: np.ndarray):
        n = b - a
        seg = data[ls[a]:le[b - 1] + 1]
        if t == 1:                                              # v x y z [r g b]
            arr = _rows(seg.translate(_TR_V), n, np.float64)
            if arr is None or arr.shape[1] < 3:
                raise _ObjLayout("vertex rows")
            cols = arr.shape[1]
            vs.append(arr[:, :3].copy())
            vcs.append(arr[:, 3:6].copy() if cols >= 6 else None)
            state["nv"] += n
        elif t == 2:                                            # vt u v [w]
            arr = _rows(seg.translate(_TR_VT), n, np.float64)
            if arr is None or arr.shape[1] < 2:
                raise _ObjLayout("uv rows")
            vts.append(arr[:, :2].copy())
            state["nvt"] += n
        elif t == 3:                                            # vn: not used (no normal-split vertices)
            pass
        elif t == 4:                                            # f a[/b[/c]] ...
            first = data[ls[a]:le[a]].split()[1:]
            if len(first) < 3:
                raise _ObjLayout("face with < 3 vertices")
            slash = first[0].count(b"/")
            dbl = b"//" in first[0]
            k = 2 if dbl else slash + 1                         # numbers per corner (v, v/vt, v/vt/vn, v//vn)
            body = seg.translate(_TR_F)                         # same length: line offsets stay valid
            arr = _rows(body, n, np.int64)
            if arr is not None:                                 # every line has the same number of corners
                if arr.shape[1] % k or seg.count(b"/") != n * (arr.shape[1] // k) * slash:
                    raise _ObjLayout("mixed face formats")
                nvert = np.full(n, arr.shape[1] // k)
            else:                                               # tris + quads / n-gons mixed in one run
                cnt, sl = _line_tokens(np.frombuffer(body, np.uint8), ls[a:b] - ls[a], np.frombuffer(seg, np.uint8))
                if np.any(cnt % k) or np.any(sl != (cnt // k) * slash):
                    raise _ObjLayout("mixed face formats")
                nvert = cnt // k
                arr = np.fromstring(body, sep=" ", dtype=np.int64)
                if len(arr) != int(cnt.sum()):
                    raise _ObjLayout("face rows")
            if np.any(nvert < 3):
                raise _ObjLayout("degenerate face line")
            if arr.size and arr.min() < 1:
                raise _ObjLayout("relative or zero face indices")
            arr = arr.reshape(-1, k)
            fv = arr[:, 0]
            ft = None if (dbl or k == 1) else arr[:, 1]
            if np.all(nvert == 3):
                fv, ft = fv.reshape(-1, 3), (None if ft is None else ft.reshape(-1, 3))
            else:                                               # n-gons: fan triangulation (0, i, i+1)
                ntri = nvert - 2
                off = np.concatenate([[0], np.cumsum(nvert)[:-1]])
                line = np.repeat(np.arange(n), ntri)
                i = np.arange(int(ntri.sum())) - np.repeat(np.cumsum(ntri) - ntri, ntri) + 1
                idx = np.stack([off[line], off[line] + i, off[line] + i + 1], 1)
                q2 = (nvert[line] == 4) & (i == 2)              # quads as trimesh splits them: (0,1,2) (2,3,0)
                idx[q2] = idx[q2][:, [1, 2, 0]]
                fv, ft = fv[idx], (None if ft is None else ft[idx])
            mtl = state["mtl"]
            if mtl not in groups:
                groups[mtl] = []
                order.append(mtl)
            groups[mtl].append((fv.astype(np.int64) - 1, None if ft is None else ft.astype(np.int64) - 1))
        elif t == 5:                                            # usemtl NAME (last one in the run counts)
            line = data[ls[b - 1]:le[b - 1]].decode("utf-8", "replace")
            if not line.startswith("usemtl"):
                raise _ObjLayout("usemap or unknown u-line")
            state["mtl"] = line[6:].strip()

    def block(data: bytes):
        u8 = np.frombuffer(data, np.uint8)
        le = np.flatnonzero(u8 == 10)                           # line ends (data always ends with b"\n")
        ls = np.concatenate([[0], le[:-1] + 1])
        c0 = u8[ls]
        c1 = u8[np.minimum(ls + 1, len(u8) - 1)]
        sp = (c1 == 32) | (c1 == 9)
        t = np.zeros(len(ls), np.int8)
        t[(c0 == 118) & sp] = 1
        t[(c0 == 118) & (c1 == 116)] = 2
        t[(c0 == 118) & (c1 == 110)] = 3
        t[(c0 == 102) & sp] = 4
        t[(c0 == 117) & (c1 == 115)] = 5
        if not state["started"]:                                # trimesh names the mesh after an `o` line that
            st = np.flatnonzero((t >= 4) | (((c0 == 111) | (c0 == 103) | (c0 == 115)) & sp))   # precedes usemtl/f/g/s
            if len(st):
                state["started"] = True
                if c0[st[0]] == 111:
                    state["obj"] = data[ls[st[0]]:le[st[0]]].decode("utf-8", "replace")[2:].strip() or None
        other = c0[t == 0]
        if len(other) and not np.isin(other, np.frombuffer(bytes(_OBJ_OTHER_OK), np.uint8)).all():
            raise _ObjLayout("unsupported line")
        cuts = np.concatenate([[0], np.flatnonzero(np.diff(t)) + 1, [len(t)]])
        for a, b in zip(cuts[:-1], cuts[1:]):
            if t[a]:
                run(data, int(t[a]), int(a), int(b), ls, le)

    try:
        with open(p, "rb") as fh:
            tail = b""
            while True:
                blk = fh.read(_OBJ_CHUNK)
                if not blk:
                    if tail.strip():
                        block(tail + b"\n")
                    break
                data = tail + blk
                cut = data.rfind(b"\n") + 1
                data, tail = data[:cut], data[cut:]
                if data:
                    block(data)
    except ValueError as e:                                     # np.fromstring: text it could not parse
        raise _ObjLayout(str(e)) from None
    if not vs or not groups:
        raise _ObjLayout("no vertices or faces")
    v = np.concatenate(vs)
    vc = None if any(c is None for c in vcs) else np.concatenate(vcs)
    vt = np.concatenate(vts) if vts else None
    return v, vc, vt, groups, order[::-1], state["obj"]      # trimesh builds the last material first


def _load_obj_fast(p: Path, s: Settings) -> _Raw:
    """Big OBJ -> _Raw with the same parts / ColourInputs as the trimesh path (one mesh per material, vertices split
    per (v, vt) pair, colours from the .mtl). Texture images are not decoded here (resolve() reads them from disk)."""
    v, vc, vt, groups, order, oname = _read_obj_fast(p)
    nv = len(v)
    mtl = _mtl_materials(p)
    raw = _Raw()
    names: dict = {}
    for mname in order:
        fvs = [g[0] for g in groups[mname]]
        fts = [g[1] for g in groups[mname]]
        fv = np.concatenate(fvs)
        del fvs
        if fv.max() >= nv:
            raise _ObjLayout("face index out of range")
        uv = None
        if vt is not None and all(t is not None for t in fts):
            ft = np.concatenate(fts)
            if ft.max() >= len(vt):
                raise _ObjLayout("uv index out of range")
            key = fv.ravel() * len(vt) + ft.ravel()
            del ft
            uniq, inv = np.unique(key, return_inverse=True)
            del key
            vi, ti = uniq // len(vt), uniq % len(vt)
            faces = inv.reshape(-1, 3)
            verts, uv = v[vi], vt[ti]
            vcol = None if vc is None else vc[vi]
            del uniq, inv, vi, ti
        else:
            used, inv = np.unique(fv.ravel(), return_inverse=True)
            faces = inv.reshape(-1, 3)
            verts = v[used]
            vcol = None if vc is None else vc[used]
            del used, inv
        del fv, fts
        groups[mname] = None
        m = trimesh.Trimesh(verts, faces, process=False)
        keep = np.isfinite(m.vertices).all(1)
        if not keep.all():                                      # what trimesh's process() would drop
            m.update_vertices(keep)
            m.update_faces(np.isfinite(m.vertices[m.faces]).all((1, 2)) if len(m.faces) else np.ones(0, bool))
        nm = mname if (mname is not None and len(mtl) > 1) else (oname or p.name)
        d = mtl.get(mname) if mname is not None else None
        ci = ColourInput(name=mname if d is not None else nm, base_dir=str(p.parent), base_space="srgb")
        if uv is not None:
            m.visual = trimesh.visual.TextureVisuals(uv=uv)
        if d is not None:
            ci.base_color = d.get("kd", (0.4, 0.4, 0.4))       # trimesh SimpleMaterial default diffuse 102/255
            ci.texture = d.get("map")
            ci.transparency = float(np.clip(d.get("tr", 0.0), 0, 1))
            ci.metallic = d.get("pm", 0.0)
            if d.get("illum") in (3, 5, 7):
                ci.reflectivity = 1.0
        elif vcol is not None:
            ci.vertex_colors = np.clip(vcol, 0.0, 1.0)
            ci.name = "vertex_colour"
        key = ("tm", ci.name, ci.base_color, ci.texture, ci.transparency,
               None if ci.vertex_colors is None else id(ci))
        raw.cis.setdefault(key, ci)
        k = names.get(nm, 0)
        names[nm] = k + 1
        raw.parts.append((nm if k == 0 else f"{nm}_{k}", m, key))
    return raw


def _load_trimesh(p: Path, s: Settings) -> _Raw:
    ext = p.suffix.lower()
    big = p.stat().st_size > BIG_FILE_BYTES
    if ext == ".obj" and big:
        try:
            return _load_obj_fast(p, s)
        except (_ObjLayout, ValueError, IndexError) as e:
            log.info("fast OBJ reader skipped %s (%s); using trimesh", p.name, e)
    raw = _Raw()
    # big files (scans): no process() - its vertex merge costs ~1 GB and 10 s on a 6M-face glb, and _predecimate
    # welds by position anyway
    loaded = trimesh.load(str(p), force="scene", process=not big)
    if ext in (".gltf", ".glb"):
        raw.unit, raw.unit_scale, raw.up = "m", 1.0, "Y"        # glTF: metres, Y-up by spec
    elif ext == ".dae":
        meter, up = _dae_header(p)
        if meter:
            raw.unit, raw.unit_scale = ("m" if abs(meter - 1) < 1e-9 else f"{meter:g} m"), meter
        raw.up = up if up in ("Y", "Z") else "Y"

    gl = _gltf_materials(p) if ext in (".gltf", ".glb") else {}
    mtl = _mtl_materials(p) if ext == ".obj" else {}
    linear = ext in LINEAR_COLOUR_EXT
    cache = None

    uses: dict = {}
    for node in loaded.graph.nodes_geometry:
        gname = loaded.graph[node][1]
        uses[gname] = uses.get(gname, 0) + 1
    for node in loaded.graph.nodes_geometry:
        T, gname = loaded.graph[node]
        g = loaded.geometry.get(gname)
        if not isinstance(g, trimesh.Trimesh) or len(g.faces) == 0:
            continue
        # the scene is thrown away: a geometry used by one node is taken as is. copy() deep-copies the material,
        # which decodes the texture (8K = 200 MB) and keeps a second copy of the mesh
        m = g.copy() if uses[gname] > 1 else g
        m.apply_transform(T)                                    # trimesh flips winding when det(T) < 0
        vis = m.visual
        mat = getattr(vis, "material", None) if isinstance(vis, trimesh.visual.TextureVisuals) else None
        mname = getattr(mat, "name", None) if mat is not None else None
        ci = ColourInput(name=mname or (node if isinstance(node, str) else str(gname)), base_dir=str(p.parent),
                         base_space="linear" if linear else "srgb")
        if mat is not None:
            img = getattr(mat, "baseColorTexture", None) if hasattr(mat, "baseColorTexture") else None
            if img is None:
                img = getattr(mat, "image", None)
            bcf = getattr(mat, "baseColorFactor", None)
            dif = getattr(mat, "diffuse", None)
            if bcf is not None:
                ci.base_color = tuple(np.asarray(bcf, dtype=np.float64)[:3] / (255.0 if np.asarray(bcf).dtype == np.uint8 or np.max(bcf) > 1 else 1.0))
            elif dif is not None:
                ci.base_color = tuple(np.asarray(dif, dtype=np.float64)[:3] / 255.0)
            ci.metallic = float(getattr(mat, "metallicFactor", 0.0) or 0.0)
            if mname in gl:                                     # exact values from the glTF JSON
                d = gl[mname]
                ci.base_color, ci.metallic, ci.transparency = d["base"], d["metallic"], d["tr"]
                ci.texture = d["tex"]
                ci.texture_factor = d["base"] if d["tex"] else None
                ci.white_is_placeholder = True
            if ext in (".gltf", ".glb"):
                ci.white_is_placeholder = True
            if mname in mtl:                                    # exact values from the .mtl
                d = mtl[mname]
                if "kd" in d:
                    ci.base_color = d["kd"]
                ci.texture = d.get("map") or ci.texture
                ci.transparency = float(np.clip(d.get("tr", 0.0), 0, 1))
                ci.metallic = d.get("pm", 0.0)
                if d.get("illum") in (3, 5, 7):                 # ray-traced reflection models
                    ci.reflectivity = 1.0
            # pixels trimesh already decoded but no usable file on disk (glb / data URI / odd path):
            # write them to the cache so the texture can be averaged and embedded later
            if img is not None and (ci.texture in (None, "<embedded>") or not _texture_exists(ci, s)):
                cache = cache or _cache_dir(p, s)
                saved = _save_image(img, cache, f"{mname or 'tex'}_base")
                if saved:
                    ci.texture = saved
            if ci.texture == "<embedded>":
                ci.texture = None
        elif vis is not None and vis.kind in ("vertex", "face"):
            vc = vis.vertex_colors if vis.kind == "vertex" else vis.face_colors
            ci.vertex_colors = np.asarray(vc, dtype=np.float64) / 255.0
            ci.vertex_space = "linear" if ext in (".gltf", ".glb") else "srgb"
            ci.name = mname or "vertex_colour"
        key = ("tm", ci.name, ci.base_color, ci.texture, ci.transparency,
               None if ci.vertex_colors is None else id(vis))
        raw.cis.setdefault(key, ci)
        nm = node if isinstance(node, str) else str(node)
        raw.parts.append((nm, m, key))
    return raw


def _texture_exists(ci: ColourInput, s: Settings) -> bool:
    from .colour import find_texture
    return find_texture(ci.texture, ci.base_dir, s.texture_search_dirs, ci.extra_dirs) is not None


# ======================================================================= assimp (fbx 3ds + fallback)
def _load_assimp(p: Path, s: Settings) -> _Raw:
    try:
        import assimp_py as ai
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("assimp-py is not installed (pip install assimp-py)") from e
    ext = p.suffix.lower()
    flags = ai.Process_Triangulate | ai.Process_JoinIdenticalVertices | ai.Process_SortByPType
    scene = ai.import_file(str(p), flags)
    if scene is None:
        raise ValueError(f"assimp could not read {p.name}")
    raw = _Raw()
    if ext in (".gltf", ".glb"):
        raw.unit, raw.unit_scale, raw.up = "m", 1.0, "Y"
    linear = ext in LINEAR_COLOUR_EXT

    keys = []
    for i, md in enumerate(scene.materials):
        name = str(md.get("NAME") or f"material_{i}")
        col = md.get("COLOR_BASE") or md.get("COLOR_DIFFUSE")
        texs = md.get("TEXTURES") or {}
        tex = None
        for t in (12, 1):                                       # BASE_COLOR, DIFFUSE
            if texs.get(t):
                tex = str(texs[t][0])
                break
        opacity = md.get("OPACITY")
        tr = 0.0
        if isinstance(opacity, (int, float)) and 0.0 <= opacity < 1.0:
            tr = 1.0 - float(opacity)
        ci = ColourInput(name=name, base_color=tuple(col[:3]) if col else None,
                         base_space="linear" if linear else "srgb", texture=tex,
                         metallic=float(md.get("METALLIC_FACTOR") or 0.0) if isinstance(md.get("METALLIC_FACTOR"), (int, float)) else 0.0,
                         reflectivity=float(md.get("REFLECTIVITY") or 0.0) if isinstance(md.get("REFLECTIVITY"), (int, float)) else 0.0,
                         transparency=tr, base_dir=str(p.parent))
        if ext in (".gltf", ".glb"):
            ci.white_is_placeholder = True
        key = ("ai", i)
        raw.cis[key] = ci
        keys.append(key)

    def walk(node, X):
        T = np.asarray(node.transformation, dtype=np.float64) if node.transformation is not None else np.eye(4)
        Xn = X @ T
        for mi in node.mesh_indices:
            mesh = scene.meshes[mi]
            if mesh.num_faces == 0 or mesh.num_indices != 3 * mesh.num_faces:
                continue                                        # points / lines after SortByPType
            v = np.asarray(mesh.vertices, dtype=np.float64).reshape(-1, 3)
            f = np.asarray(mesh.indices, dtype=np.int64).reshape(-1, 3)
            visual = None
            if mesh.texcoords and mesh.texcoords[0] is not None:
                nc = mesh.num_uv_components[0] if mesh.num_uv_components else 2
                uv = np.asarray(mesh.texcoords[0], dtype=np.float64).reshape(-1, nc)[:, :2]
                if len(uv) == len(v):
                    visual = trimesh.visual.TextureVisuals(uv=uv)
            tm = trimesh.Trimesh(v, f, visual=visual, process=False)
            tm.apply_transform(Xn)                              # flips winding when det < 0
            k = keys[mesh.material_index] if 0 <= mesh.material_index < len(keys) else None
            if k is None:
                k = ("ai", "default")
                raw.cis.setdefault(k, ColourInput(name="default", base_dir=str(p.parent)))
            if mesh.colors and mesh.colors[0] is not None and raw.cis[k].vertex_colors is None:
                raw.cis[k].vertex_colors = np.asarray(mesh.colors[0], dtype=np.float64).reshape(-1, 4)
                raw.cis[k].vertex_space = "linear" if linear else "srgb"
            raw.parts.append((mesh.name or node.name or f"mesh{mi}", tm, k))
        for c in node.children:
            walk(c, Xn)

    walk(scene.root_node, np.eye(4))
    return raw


# ======================================================================= rhino3dm
def _load_3dm(p: Path, s: Settings) -> _Raw:
    import rhino3dm as r

    unit_map = {r.UnitSystem.Millimeters: ("mm", 0.001), r.UnitSystem.Centimeters: ("cm", 0.01),
                r.UnitSystem.Meters: ("m", 1.0), r.UnitSystem.Inches: ("in", 0.0254),
                r.UnitSystem.Feet: ("ft", 0.3048)}
    extra = {getattr(r.UnitSystem, "Decimeters", None): ("dm", 0.1),
             getattr(r.UnitSystem, "Kilometers", None): ("km", 1000.0)}
    unit_map.update({k: v for k, v in extra.items() if k is not None})

    f = r.File3dm.Read(str(p))
    if f is None:
        raise ValueError(f"rhino3dm could not read {p.name}")
    raw = _Raw(split=False, up="Z")
    raw.unit, raw.unit_scale = unit_map.get(f.Settings.ModelUnitSystem, ("m", 1.0))

    layers = {l.Index: l for l in f.Layers}
    mats = list(f.Materials)
    objs = {o.Attributes.Id: o for o in f.Objects}
    idefs = {d.Id: d for d in f.InstanceDefinitions}
    MS, CS = r.ObjectMaterialSource, r.ObjectColorSource
    mesh_cache: dict = {}

    def rgb01(c):
        return (c[0] / 255.0, c[1] / 255.0, c[2] / 255.0)

    def layer_visible(li):
        l = layers.get(li)
        return l is None or bool(getattr(l, "Visible", True))

    def material_index(a, parent):
        """Rhino material table index for an object, honouring MaterialFromParent (block instances)."""
        src = a.MaterialSource
        if src == MS.MaterialFromParent and parent is not None:
            return parent["mat"]
        if src == MS.MaterialFromObject and 0 <= a.MaterialIndex < len(mats):
            return a.MaterialIndex
        l = layers.get(a.LayerIndex)
        return l.RenderMaterialIndex if l is not None else -1

    def display(a, parent):
        """(display colour or None, layer colour) as sRGB 0..1, honouring ColorFromParent."""
        l = layers.get(a.LayerIndex)
        lay = rgb01(l.Color) if l is not None else None
        cs = a.ColorSource
        if cs == CS.ColorFromObject:
            return rgb01(a.ObjectColor), lay
        if cs == CS.ColorFromParent and parent is not None:
            return parent["disp"], parent["layer"] or lay
        return None, lay

    emb_dirs: list = []                                     # folder of images embedded in the .3dm (lazy)

    def embedded_dirs():
        if not emb_dirs:
            d = _3dm_extract_embedded(f, p, s)
            emb_dirs.append(str(d) if d else "")
        return [d for d in emb_dirs if d]

    def ci_for(mi, disp, lay, layer_name, vc=None, oid=None):
        if 0 <= mi < len(mats):
            m = mats[mi]
            tex = None
            try:
                bt = m.GetBitmapTexture()
                if bt is not None and bt.Enabled and bt.FileName:
                    tex = bt.FileName
            except Exception:  # noqa: BLE001
                pass
            base = rgb01(m.DiffuseColor)
            metallic = 0.0
            try:
                # NB: rhino3dm 8.35 segfaults on PhysicallyBased.BaseColor/.Metallic/.Opacity when
                # .Supported is False (legacy V5 materials) -> never touch them without this check.
                pb = m.PhysicallyBased
                if pb is not None and pb.Supported:
                    metallic = float(pb.Metallic)
                    bc = pb.BaseColor
                    base = (float(bc.R), float(bc.G), float(bc.B))       # Color4f, sRGB 0..1
                    if tex is None:
                        t = m.GetTexture(r.TextureType.PBR_BaseColor)
                        if t is not None and t.FileName:
                            tex = t.FileName
            except Exception:  # noqa: BLE001
                pass
            name = m.Name or layer_name
            ci = ColourInput(name=name, base_color=base, base_space="srgb", texture=tex,
                             metallic=metallic, reflectivity=float(m.Reflectivity),
                             transparency=float(m.Transparency), display_color=disp, layer_color=lay,
                             base_dir=str(p.parent))
            if tex and not _texture_exists(ci, s):                # not on disk -> images embedded in the file
                ci.extra_dirs = embedded_dirs()
        else:
            ci = ColourInput(name=layer_name, display_color=disp, layer_color=lay, base_dir=str(p.parent))
        if vc is not None and not (ci.texture and _texture_exists(ci, s)):
            # mesh vertex colours: Rhino shows them instead of the material/object colour -> they win
            # over material/display/layer (a found texture still wins)
            ci.vertex_colors, ci.vertex_space = vc, "srgb"
            ci.base_color = ci.display_color = ci.layer_color = None
            ci.texture = None
            key = ("3dm-vc", oid)
        else:
            key = ("3dm", mi, disp, lay, layer_name if mi < 0 else None)
        raw.cis.setdefault(key, ci)
        return key

    def walk(o, X, parent, depth):
        a = o.Attributes
        if not getattr(a, "Visible", True) or not layer_visible(a.LayerIndex):
            return
        g = o.Geometry
        mi = material_index(a, parent)
        disp, lay = display(a, parent)
        if type(g).__name__ == "InstanceReference":
            d = idefs.get(g.ParentIdefId)
            if d is None or depth > 16:
                return
            Xn = X @ _xf(g.Xform)
            me = {"mat": mi, "disp": disp, "layer": lay}
            for oid in d.GetObjectIds():
                if oid in objs:
                    walk(objs[oid], Xn, me, depth + 1)
            return
        oid = a.Id
        if oid not in mesh_cache:                               # block members are meshed once, xformed per use
            mesh_cache[oid] = _rhino_mesh(g, r)
        got = mesh_cache[oid]
        if got is None:
            return
        V, F, UV, VC = got
        V = V @ X[:3, :3].T + X[:3, 3]
        if np.linalg.det(X[:3, :3]) < 0:                        # mirrored instance -> flip winding
            F = F[:, ::-1]
        visual = trimesh.visual.TextureVisuals(uv=UV.copy()) if UV is not None else None
        tm = trimesh.Trimesh(V, F, visual=visual, process=False)
        lname = layers[a.LayerIndex].Name if a.LayerIndex in layers else "layer"
        key = ci_for(mi, disp, lay, lname, VC, oid)
        raw.parts.append((a.Name or lname, tm, key))

    _FALLBACK_COUNT["faces"] = 0
    for o in f.Objects:
        if not o.Attributes.IsInstanceDefinitionObject:
            walk(o, np.eye(4), None, 0)
    if _FALLBACK_COUNT["faces"]:
        log.warning("%s: %d Brep faces had no render mesh; tessellated from NURBS + trims (approximate)",
                    p.name, _FALLBACK_COUNT["faces"])
    return raw


_RDK_FILE_RE = re.compile(rb"<file\s+([^>]*?)>([^<]*)</file>")
_ATTR_RE = re.compile(rb'([\w-]+)\s*=\s*"([^"]*)"')


def _rdk_embedded(xml: bytes) -> list:
    """RDK document XML (Rhino 5/6 'embed support files') -> [(original path, file bytes)].
    <embedded-files><file name=".." original-size=".." compression="zlib" encoding="base64">...</file>"""
    import base64
    import zlib
    out = []
    start = xml.find(b"<embedded-files")
    if start < 0:
        return out
    for m in _RDK_FILE_RE.finditer(xml, start):
        at = {k.decode().lower(): v.decode("utf-8", "replace") for k, v in _ATTR_RE.findall(m.group(1))}
        name = at.get("name")
        if not name:
            continue
        try:
            data = m.group(2)
            if at.get("encoding", "base64").lower() == "base64":
                data = base64.b64decode(re.sub(rb"\s+", b"", data))
            if at.get("compression", "").lower() == "zlib":
                data = zlib.decompress(data)
        except Exception as e:  # noqa: BLE001
            log.warning("embedded file %s could not be decoded (%s)", name, e)
            continue
        want = at.get("original-size")
        if want and want.isdigit() and int(want) != len(data):
            log.warning("embedded file %s: %d bytes, header says %s", name, len(data), want)
        out.append((name, data))
    return out


def _3dm_extract_embedded(f, p: Path, s: Settings) -> Optional[Path]:
    """Write every image embedded in a .3dm to the texture cache dir (original basename, original bytes).

    Sources, in order: rhino3dm File3dm.EmbeddedFiles (Rhino 7/8 embedded-file table), the RDK document
    XML from File3dm.RdkXml() (Rhino 5/6: <embedded-files>, zlib + base64), and as last resort the same
    XML block scanned straight from the file bytes. (rhino3dm's Bitmaps table exposes no pixel data.)
    Returns the folder, or None when nothing was embedded."""
    files: list = []
    try:                                                     # Rhino 7/8
        for e in f.EmbeddedFiles:
            fn = getattr(e, "Filename", None)
            if not fn:
                continue
            try:
                import base64
                b64 = f.GetEmbeddedFileAsBase64(fn)
                if b64:
                    files.append((fn, base64.b64decode(b64)))
            except Exception as ex:  # noqa: BLE001
                log.warning("embedded file %s not readable via rhino3dm (%s)", fn, ex)
    except Exception:  # noqa: BLE001
        pass
    if not files:                                            # Rhino 5/6 RDK embedded support files
        try:
            xml = f.RdkXml() if callable(getattr(f, "RdkXml", None)) else getattr(f, "RdkXml", "")
            files = _rdk_embedded(xml.encode("utf-8") if isinstance(xml, str) else bytes(xml or b""))
        except Exception as ex:  # noqa: BLE001
            log.warning("%s: RdkXml unavailable (%s); scanning file bytes", p.name, ex)
    if not files:                                            # last resort: raw bytes (XML is stored as UTF-8)
        try:
            files = _rdk_embedded(p.read_bytes())
        except Exception:  # noqa: BLE001
            files = []
    if not files:
        return None
    d = _cache_dir(p, s)
    seen = set()
    for name, data in files:
        base = re.sub(r'[<>:"/\\|?*]+', "_", name.replace("\\", "/").rsplit("/", 1)[-1]) or "embedded"
        if base.lower() in seen:
            continue
        seen.add(base.lower())
        out = d / base
        try:
            if not (out.is_file() and out.stat().st_size == len(data)):
                out.write_bytes(data)
        except OSError as e:
            log.warning("could not write embedded file %s (%s)", out, e)
    log.info("%s: %d embedded file(s) extracted to %s", p.name, len(seen), d)
    return d


def _xf(t) -> np.ndarray:
    return np.array([[getattr(t, f"M{i}{j}") for j in range(4)] for i in range(4)], dtype=np.float64)


def _rhino_mesh(g, r):
    """(vertices, triangle faces, UVs|None, vertex colours (n,4) 0..1|None) of a rhino3dm geometry
    (source units, object space)."""
    t = type(g).__name__
    pieces = []
    if t == "Mesh":
        pieces = [g]
    elif t == "Brep":
        for i in range(len(g.Faces)):
            fm = g.Faces[i].GetMesh(r.MeshType.Any)
            pieces.append(fm if fm is not None and len(fm.Faces) else _tess_face(g, i))
    elif t == "Extrusion":
        m = g.GetMesh(r.MeshType.Any)
        if m is not None and len(m.Faces):
            pieces = [m]
        else:
            b = g.ToBrep(False) if hasattr(g, "ToBrep") else None
            if b is not None:
                return _rhino_mesh(b, r)
    elif t == "SubD":
        try:
            pieces = [r.Mesh.CreateFromSubDControlNet(g, True)]
            log.warning("SubD meshed from its control net (coarse)")
        except Exception:  # noqa: BLE001
            pieces = []
    else:
        return None
    V, F, UV, VC, off, uv_ok, vc_ok = [], [], [], [], 0, True, True
    for m in pieces:
        if m is None:
            continue
        if isinstance(m, tuple):                                # own tessellation (V, F): weld, drop unused
            w = trimesh.Trimesh(m[0], m[1], process=True)
            v, fc = np.asarray(w.vertices), np.asarray(w.faces)
            V.append(v); F.append(fc + off); off += len(v); uv_ok = vc_ok = False
            continue
        if len(m.Faces) == 0:
            continue
        m.Faces.ConvertQuadsToTriangles()
        v = np.array([(q.X, q.Y, q.Z) for q in m.Vertices.ToPoint3dArray()], dtype=np.float64)
        fc = np.array([m.Faces[i][:3] for i in range(len(m.Faces))], dtype=np.int64)
        tc = m.TextureCoordinates
        if uv_ok and len(tc) == len(v):
            UV.append(np.array([[tc[i].X, tc[i].Y] for i in range(len(tc))], dtype=np.float64))
        else:
            uv_ok = False
        vc = _mesh_vertex_colours(m, len(v)) if vc_ok else None
        if vc is not None:
            VC.append(vc)
        else:
            vc_ok = False
        V.append(v); F.append(fc + off); off += len(v)
    if not V:
        return None
    return (np.vstack(V), np.vstack(F), (np.vstack(UV) if uv_ok and UV else None),
            (np.vstack(VC) if vc_ok and VC else None))


def _mesh_vertex_colours(m, n: int) -> Optional[np.ndarray]:
    """rhino3dm Mesh.VertexColors -> (n,4) floats 0..1 (sRGB), None when absent or count mismatch."""
    try:
        vcs = m.VertexColors
        if len(vcs) != n or n == 0:
            return None
        return np.array([tuple(vcs[i])[:4] for i in range(n)], dtype=np.float64).reshape(n, -1) / 255.0
    except Exception:  # noqa: BLE001
        return None


_FALLBACK_COUNT = {"faces": 0}


def _pt(face, u, v):
    q = face.PointAt(u, v)
    return (q.X, q.Y, q.Z)


def _tess_face(brep, fi: int, n: int = 24):
    """No cached render mesh: tessellate one Brep face ourselves (rhino3dm has no mesher).

    Sample the surface on an n x n parameter grid, map the 3D trim loops (edge curves) back to (u, v)
    by nearest grid sample + Gauss-Newton, clip the grid cells with the trimmed region (shapely) and
    triangulate partial cells with constrained Delaunay. Seam faces (an edge used twice in one loop,
    e.g. full cylinders) use the untrimmed grid. Returns (V, F) or None."""
    import shapely
    from scipy.spatial import cKDTree

    face = brep.Faces[fi]
    try:
        du, dv = face.Domain(0), face.Domain(1)
    except Exception:  # noqa: BLE001
        return None
    u0, u1, v0, v1 = du.T0, du.T1, dv.T0, dv.T1
    if not (u1 > u0 and v1 > v0):
        return None
    _FALLBACK_COUNT["faces"] += 1
    s_ = np.linspace(0.0, 1.0, n + 1)
    G = np.array([_pt(face, u0 + a * (u1 - u0), v0 + b * (v1 - v0)) for a in s_ for b in s_])  # idx = i*(n+1)+j
    idx = np.arange((n + 1) * (n + 1)).reshape(n + 1, n + 1)
    flip = bool(getattr(face, "OrientationIsReversed", False))

    def full_grid():
        a, b, c, d = idx[:-1, :-1].ravel(), idx[1:, :-1].ravel(), idx[1:, 1:].ravel(), idx[:-1, 1:].ravel()
        F = np.r_[np.c_[a, b, c], np.c_[a, c, d]]
        return G, (F[:, ::-1] if flip else F)

    # ---- trim loops as 3D polylines
    loops, seam = [], False
    try:
        for li in range(len(face.Loops)):
            lp = face.Loops[li]
            pts, used = [], set()
            for ti in range(lp.TrimCount):
                t = lp.Trims[ti]
                ei = t.EdgeIndex
                if ei < 0:
                    continue                                      # singular trim (pole)
                if ei in used:
                    seam = True
                used.add(ei)
                e = brep.Edges[ei]
                d = e.Domain
                k = 1 if e.IsLinear() else 24
                ts = np.linspace(d.T0, d.T1, k + 1)
                P = [(q.X, q.Y, q.Z) for q in (e.PointAt(x) for x in ts)]
                if t.IsReversed:
                    P = P[::-1]
                pts.extend(P[:-1])
            if len(pts) >= 3:
                loops.append((str(lp.LoopType).endswith("Outer"), np.array(pts)))
    except Exception:  # noqa: BLE001
        return full_grid()
    if seam or not loops or not any(o for o, _ in loops):
        return full_grid()

    # ---- 3D -> normalised (s, t) by nearest grid sample + Gauss-Newton on the surface
    tree = cKDTree(G)
    st_grid = np.array([(a, b) for a in s_ for b in s_])
    h = 1e-4

    def to_st(P3):
        out = st_grid[tree.query(P3)[1]].copy()
        for k, X in enumerate(P3):
            s0, t0 = out[k]
            for _ in range(4):
                S = np.array(_pt(face, u0 + s0 * (u1 - u0), v0 + t0 * (v1 - v0)))
                Su = (np.array(_pt(face, u0 + (s0 + h) * (u1 - u0), v0 + t0 * (v1 - v0))) - S) / h
                Sv = (np.array(_pt(face, u0 + s0 * (u1 - u0), v0 + (t0 + h) * (v1 - v0))) - S) / h
                J = np.c_[Su, Sv]
                try:
                    step = np.linalg.lstsq(J, X - S, rcond=None)[0]
                except np.linalg.LinAlgError:
                    break
                s0, t0 = float(np.clip(s0 + step[0], 0, 1)), float(np.clip(t0 + step[1], 0, 1))
                if np.abs(step).max() < 1e-7:
                    break
            out[k] = (s0, t0)
        return out

    outer = [to_st(P) for o, P in loops if o]
    holes = [to_st(P) for o, P in loops if not o]
    try:
        region = shapely.make_valid(shapely.Polygon(outer[0], [hh for hh in holes if len(hh) >= 3]))
    except Exception:  # noqa: BLE001
        return full_grid()
    if region.is_empty or region.area < 1e-9:
        return full_grid()
    if region.area > 0.9995 and not holes:
        return full_grid()

    # ---- clip grid cells
    i, j = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
    i, j = i.ravel(), j.ravel()
    boxes = shapely.box(i / n, j / n, (i + 1) / n, (j + 1) / n)
    shapely.prepare(region)
    inside = shapely.contains(region, boxes)
    partial = shapely.intersects(region, boxes) & ~inside
    a, b, c, d = idx[i, j], idx[i + 1, j], idx[i + 1, j + 1], idx[i, j + 1]
    F = [np.c_[a, b, c][inside], np.c_[a, c, d][inside]]
    V = [G]
    extra_st = []
    for g in shapely.intersection(boxes[partial], region):
        if g.is_empty or g.area <= 1e-12:
            continue
        tris = shapely.constrained_delaunay_triangles(g)
        for tri in getattr(tris, "geoms", []):
            xy = np.asarray(tri.exterior.coords)[:3]
            e1, e2 = xy[1] - xy[0], xy[2] - xy[0]
            z = e1[0] * e2[1] - e1[1] * e2[0]                  # 2D cross: signed double area
            if abs(z) < 1e-14:
                continue
            if z < 0:
                xy = xy[::-1]
            extra_st.append(xy)
    if extra_st:
        st = np.vstack(extra_st)
        P = np.array([_pt(face, u0 + x * (u1 - u0), v0 + y * (v1 - v0)) for x, y in st])
        base = len(G)
        V.append(P)
        F.append(base + np.arange(len(P)).reshape(-1, 3))
    Fa = np.vstack([f for f in F if len(f)]) if any(len(f) for f in F) else None
    if Fa is None:
        return None
    return np.vstack(V), (Fa[:, ::-1] if flip else Fa)


# ======================================================================= ifcopenshell
IFC_PIP_SPEC = "ifcopenshell==0.9.0.post1"


def _import_ifcopenshell():
    """Import ifcopenshell; if missing, pip-install it into the running env (source installs only)."""
    try:
        import ifcopenshell
        import ifcopenshell.geom
        return ifcopenshell
    except ImportError:
        pass
    if getattr(sys, "frozen", False):
        raise RuntimeError("IFC import is not available in this build. Run from source (python -m objcreator) "
                           "or install it there with: pip install " + IFC_PIP_SPEC)
    import importlib
    import subprocess
    log.warning("IFC support missing: installing %s into %s (one-time, may take a few minutes) ...",
                IFC_PIP_SPEC, sys.executable)
    r = subprocess.run([sys.executable, "-m", "pip", "install", IFC_PIP_SPEC], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("pip install " + IFC_PIP_SPEC + " failed:\n" + (r.stderr or r.stdout)[-800:])
    importlib.invalidate_caches()
    import ifcopenshell
    import ifcopenshell.geom
    log.warning("ifcopenshell installed; loading IFC")
    return ifcopenshell


def _load_ifc(p: Path, s: Settings) -> _Raw:
    ifcopenshell = _import_ifcopenshell()

    f = ifcopenshell.open(str(p))
    st = ifcopenshell.geom.settings()
    st.set("use-world-coords", True)
    it = ifcopenshell.geom.iterator(st, f)
    raw = _Raw(split=False, up="Z", unit="m", unit_scale=1.0)     # iterator output is SI metres
    skip = ("IfcOpeningElement", "IfcSpace", "IfcVirtualElement", "IfcAnnotation")
    if not it.initialize():
        return raw
    names_cache: dict = {}
    while True:
        sh = it.get()
        prod = f.by_id(sh.id)
        if not any(prod.is_a(t) for t in skip):
            g = sh.geometry
            V = np.asarray(g.verts, dtype=np.float64).reshape(-1, 3)
            Fc = np.asarray(g.faces, dtype=np.int64).reshape(-1, 3)
            mids = np.asarray(g.material_ids, dtype=np.int64)
            if len(mids) != len(Fc):
                mids = np.full(len(Fc), -1)
            pname = prod.Name or f"{prod.is_a()}_{prod.GlobalId}"
            for mid in np.unique(mids):
                sel = Fc[mids == mid]
                if not len(sel):
                    continue
                if 0 <= mid < len(g.materials):
                    m = g.materials[mid]
                    mname = _ifc_style_name(f, m.name, names_cache)
                    col = tuple(float(c) for c in m.diffuse.components)
                    tr = float(m.transparency) if m.transparency == m.transparency else 0.0
                    key = ("ifc", mname, col, round(tr, 4))
                    raw.cis.setdefault(key, ColourInput(name=mname, base_color=col, base_space="srgb",
                                                        transparency=tr, base_dir=str(p.parent)))
                else:
                    key = ("ifc", prod.is_a(), None, 0.0)
                    raw.cis.setdefault(key, ColourInput(name=prod.is_a(), base_dir=str(p.parent)))
                used = np.unique(sel)
                remap = np.full(len(V), -1)
                remap[used] = np.arange(len(used))
                tm = trimesh.Trimesh(V[used], remap[sel], process=False)
                raw.parts.append((pname, tm, key))
        if not it.next():
            break
    return raw


def _ifc_style_name(f, raw_name: str, cache: dict) -> str:
    """'IfcSurfaceStyleShading-28' -> the owning IfcSurfaceStyle's Name (or the material's Name)."""
    if raw_name in cache:
        return cache[raw_name]
    name = raw_name
    m = re.search(r"-(\d+)$", raw_name or "")
    if m:
        try:
            ent = f.by_id(int(m.group(1)))
            if getattr(ent, "Name", None):
                name = ent.Name
            else:
                for inv in f.get_inverse(ent):
                    if inv.is_a("IfcSurfaceStyle") and inv.Name:
                        name = inv.Name
                        break
        except Exception:  # noqa: BLE001
            pass
    cache[raw_name] = name
    return name
