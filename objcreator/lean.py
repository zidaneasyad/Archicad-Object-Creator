"""Lossless clean ("lean"): removes only what can never be seen, in both modes.

    analyse(asset, s) -> LeanReport        cheap, mutates nothing (as-is on a pre-decimated scan: loads the full mesh)
    apply(asset, report, work_dir=None)    -> asset (in place)
    ensure(asset, s, work_dir=None)        analyse + apply once per target ("parts" / "full"); None if already done

Mesh (per part): weld vertices whose position AND uv are identical (exact float equality), drop faces that repeat a
vertex or have zero area (|cross| <= ZERO_AREA2), drop exact duplicate faces with the SAME winding (an opposite-winding
twin is a back face and is kept), drop unreferenced vertices / uv. Vertex normals are not part of the key: GDL has no
normals and every consumer recomputes them.
Hidden shells: a part is dropped only when it lies entirely inside a watertight, opaque (transparency 0, no Archicad
surface override) container part: its bounding box at least ENCLOSED_MARGIN inside the container's and every sampled
vertex inside the container. Note: an Archicad section cut through the container would have shown it.
Materials: identical ones merged (simplify.merge_duplicate_materials), unused ones dropped.
Textures: byte-identical files de-duplicated; metadata stripped losslessly (JPEG: APPn/COM segments are removed
without touching the entropy-coded data, EXIF kept when its orientation is not 1, ICC kept unless it is sRGB; PNG:
text / time / EXIF / sRGB-ICC chunks removed, then re-encoded with optimize=True only if the decoded pixels are
identical and the file gets smaller); textures of materials no part maps with uv are dropped (never embedded).
GDL: the build writes compact text when Settings.lean (gdl.library_xml compact: ", " -> ",", no comments).
Sizes: simplify.mesh_bytes per part (the as-is / faithful emission) + fixed overhead; textures counted separately
(they are embedded next to the .gsm, not inside it)."""
from __future__ import annotations

import hashlib
import io
import struct
import tempfile
import zlib
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Optional

import numpy as np
import trimesh

from .model import Asset, Part, Settings, TextureRef

ZERO_AREA2 = 1e-18          # |cross product| at or below this = zero-area face (area < 5e-19 m2)
ENCLOSED_MARGIN = 0.0005    # m, an enclosed part's bbox must sit at least this far inside its container's bbox
ENCLOSED_SAMPLES = 512      # vertices of the inner part tested with container.contains
CONTAINER_MAX_FACES = 200_000
GSM_OVERHEAD = 6000         # bytes: xml header, parameters, 2D script frame (plan lines not included)
MATERIAL_BYTES = 260        # DEFINE MATERIAL + IF line per used material


@dataclass
class LeanReport:
    target: str                                   # "parts" (asset.parts) or "full" (full-resolution as-is parts)
    mode: str                                     # "asis" | "optimise"
    counts: dict = field(default_factory=dict)    # category -> number removed (see COUNT_KEYS)
    parts_before: int = 0
    parts_after: int = 0
    faces_before: int = 0
    faces_after: int = 0
    vertices_before: int = 0
    vertices_after: int = 0
    gsm_bytes_before: int = 0                     # estimated as-is (faithful) 3D .gsm, standard GDL text
    gsm_bytes_after: int = 0                      # ... after the clean, compact GDL text
    gdl_compact_bytes: int = 0                    # part of the saving that comes from the compact GDL text
    texture_bytes_before: int = 0                 # texture files embedded next to the .gsm
    texture_bytes_after: int = 0                  # estimate (metadata strip); apply() writes the real value
    textures: list = field(default_factory=list)  # [{name, bytes, bytes_after, actions:[...]}]
    notes: list = field(default_factory=list)
    applied: bool = False
    _plan: dict = field(default_factory=dict, repr=False)   # internal: what apply() removes

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("_plan", None)
        return d


COUNT_KEYS = ("duplicate_vertices", "unreferenced_vertices", "degenerate_faces", "duplicate_faces",
              "enclosed_parts", "enclosed_faces", "empty_parts", "duplicate_materials", "unused_materials",
              "duplicate_textures", "unused_textures", "texture_metadata_bytes")


# ------------------------------------------------------------------------------------------------ mesh
def _uv_of(p: Part, m) -> Optional[np.ndarray]:
    uv = p.uv
    if uv is None:
        v = getattr(m, "visual", None)
        uv = getattr(v, "uv", None) if v is not None and getattr(v, "kind", None) == "texture" else None
    if uv is None or len(uv) != len(m.vertices):
        return None
    return np.asarray(uv, dtype=np.float64)


def clean_arrays(V, F, uv=None):
    """-> (V, F, uv, stats). Exact weld on position+uv, zero-area / repeated-vertex faces, same-winding duplicate
    faces, unreferenced vertices. Kept faces keep their order."""
    V = np.asarray(V, dtype=np.float64)
    F = np.asarray(F, dtype=np.int64).reshape(-1, 3)
    st = dict(duplicate_vertices=0, unreferenced_vertices=0, degenerate_faces=0, duplicate_faces=0)
    nv = len(V)
    if len(F) == 0:
        st["unreferenced_vertices"] = nv
        return V[:0], F, (None if uv is None else np.asarray(uv)[:0]), st
    used = np.zeros(nv, bool)
    used[F.ravel()] = True
    idx = np.flatnonzero(used)
    st["unreferenced_vertices"] = int(nv - len(idx))
    key = V[idx] + 0.0                                # + 0.0: -0.0 == 0.0
    if uv is not None:
        key = np.hstack([key, np.asarray(uv, dtype=np.float64)[idx] + 0.0])
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    st["duplicate_vertices"] = int(len(idx) - len(first))
    order = np.argsort(first, kind="stable")          # keep the original vertex order
    rank = np.empty_like(order)
    rank[order] = np.arange(len(order))
    newidx = np.full(nv, -1, dtype=np.int64)
    newidx[idx] = rank[inv]
    keepv = idx[first[order]]
    V2 = V[keepv]
    uv2 = None if uv is None else np.asarray(uv, dtype=np.float64)[keepv]
    F2 = newidx[F]
    bad = (F2[:, 0] == F2[:, 1]) | (F2[:, 1] == F2[:, 2]) | (F2[:, 0] == F2[:, 2])
    T = V2[F2]
    c = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    bad |= np.einsum("ij,ij->i", c, c) <= ZERO_AREA2 ** 2
    del T, c
    st["degenerate_faces"] = int(bad.sum())
    F2 = F2[~bad]
    if len(F2):
        r = np.argmin(F2, axis=1)                     # canonical rotation (winding kept)
        Fc = np.stack([F2[np.arange(len(F2)), (r + k) % 3] for k in range(3)], 1)
        _, fi = np.unique(Fc, axis=0, return_index=True)
        st["duplicate_faces"] = int(len(F2) - len(fi))
        F2 = F2[np.sort(fi)]
    used2 = np.zeros(len(V2), bool)
    used2[F2.ravel()] = True
    if not used2.all():
        remap = np.cumsum(used2) - 1
        F2 = remap[F2]
        V2 = V2[used2]
        uv2 = None if uv2 is None else uv2[used2]
    return V2, F2, uv2, st


def _textured(p: Part, materials, keep_textures: bool) -> bool:
    return (keep_textures and p.uv is not None and 0 <= p.material < len(materials)
            and materials[p.material].texture is not None)


def _est(meshes_uv, compact: bool) -> int:
    from .simplify import mesh_bytes
    return int(sum(mesh_bytes(m, uv, compact) for m, uv in meshes_uv))


# ------------------------------------------------------------------------------------------------ enclosed
def _welded(m) -> trimesh.Trimesh:
    w = trimesh.Trimesh(np.asarray(m.vertices).copy(), np.asarray(m.faces).copy(), process=False)
    w.merge_vertices(merge_tex=True, merge_norm=True)
    return w


def _enclosed(parts: list, materials: list) -> list[int]:
    """Indices of parts provably hidden inside an opaque watertight container part (conservative)."""
    n = len(parts)
    if n < 2:
        return []
    bnd = np.array([p.mesh.bounds for p in parts])
    vol = np.prod(bnd[:, 1] - bnd[:, 0], axis=1)
    order = np.argsort(-vol)
    wt: dict = {}
    dead: set = set()
    for i in range(n):
        lo, hi = bnd[i]
        for j in order:
            if j == i or j in dead or vol[j] <= vol[i]:
                continue
            if not (np.all(bnd[j][0] <= lo - ENCLOSED_MARGIN) and np.all(bnd[j][1] >= hi + ENCLOSED_MARGIN)):
                continue
            pj = parts[j]
            mat = materials[pj.material] if 0 <= pj.material < len(materials) else None
            if mat is None or float(mat.transparency) > 0.0 or mat.ac_surface:
                continue
            if j not in wt:
                c = None
                if len(pj.mesh.faces) <= CONTAINER_MAX_FACES:
                    c = _welded(pj.mesh)
                    if not (c.is_watertight and c.is_winding_consistent and c.volume > 0):
                        c = None
                wt[j] = c
            c = wt[j]
            if c is None:
                continue
            V = np.asarray(parts[i].mesh.vertices)
            pts = V[np.linspace(0, len(V) - 1, min(len(V), ENCLOSED_SAMPLES)).astype(np.int64)]
            try:
                if bool(np.all(c.contains(pts))):
                    dead.add(i)
                    break
            except Exception:                          # noqa: BLE001 - ray backend failure = not provable
                continue
    return sorted(dead)


# ------------------------------------------------------------------------------------------------ textures
_JPEG_DROP = {0xE1, 0xE2, 0xED, 0xFE}           # APP1 Exif/XMP, APP2 ICC, APP13 IPTC, COM (decided per segment)


def _exif_orientation(seg: bytes) -> int:
    """Orientation tag of an APP1 Exif payload (after 'Exif\\0\\0'); 1 if absent / unreadable."""
    try:
        t = seg[6:]
        le = t[:2] == b"II"
        e = "<" if le else ">"
        off = struct.unpack(e + "I", t[4:8])[0]
        cnt = struct.unpack(e + "H", t[off:off + 2])[0]
        for k in range(cnt):
            o = off + 2 + 12 * k
            tag, typ = struct.unpack(e + "HH", t[o:o + 4])
            if tag == 0x0112:
                return struct.unpack(e + "H", t[o + 8:o + 10])[0]
    except Exception:                                  # noqa: BLE001
        pass
    return 1


def _icc_is_srgb(icc: bytes) -> bool:
    return b"sRGB" in icc[:4096] or b"s\x00R\x00G\x00B" in icc[:4096]


def jpeg_strip(data: bytes) -> tuple[bytes, list[str]]:
    """Remove metadata segments before the scan; the entropy-coded image data is copied byte for byte."""
    if data[:2] != b"\xff\xd8":
        return data, []
    out, i, acts = bytearray(b"\xff\xd8"), 2, []
    n = len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            return data, []                            # unexpected layout: leave the file alone
        mk = data[i + 1]
        if mk == 0xFF:                                 # fill byte
            i += 1
            continue
        if mk == 0xDA or mk == 0xD9:                   # start of scan / end: copy the rest unchanged
            out += data[i:]
            return bytes(out), acts
        ln = struct.unpack(">H", data[i + 2:i + 4])[0]
        seg = data[i:i + 2 + ln]
        body = data[i + 4:i + 2 + ln]
        drop = False
        if mk in _JPEG_DROP:
            if mk == 0xE1 and body[:6] == b"Exif\x00\x00":
                drop, what = _exif_orientation(body) == 1, "exif"     # rotated image: EXIF kept
            elif mk == 0xE1:
                drop, what = True, "xmp"
            elif mk == 0xE2 and body[:12] == b"ICC_PROFILE\x00":
                drop, what = _icc_is_srgb(body[14:]), "icc(sRGB)"    # other colour spaces: profile kept
            elif mk == 0xED:
                drop, what = True, "iptc"
            else:
                drop, what = True, "comment"
            if drop:
                acts.append(what)
        if not drop:
            out += seg
        i += 2 + ln
    return data, []


_PNG_DROP = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}


def png_strip(data: bytes) -> tuple[bytes, list[str]]:
    """Remove text / time / EXIF chunks and an sRGB iCCP chunk; every other chunk is copied byte for byte."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return data, []
    out, i, acts = bytearray(data[:8]), 8, []
    while i + 12 <= len(data):
        ln = struct.unpack(">I", data[i:i + 4])[0]
        typ = data[i + 4:i + 8]
        chunk = data[i:i + 12 + ln]
        drop = typ in _PNG_DROP
        if typ == b"iCCP":
            try:
                body = data[i + 8:i + 8 + ln]
                name, rest = body.split(b"\x00", 1)
                drop = b"sRGB" in name or _icc_is_srgb(zlib.decompress(rest[1:]))
            except Exception:                          # noqa: BLE001
                drop = False
        if drop:
            acts.append(typ.decode("latin-1"))
        else:
            out += chunk
        i += 12 + ln
        if typ == b"IEND":
            break
    return bytes(out), sorted(set(acts))


def _png_reencode(data: bytes) -> Optional[bytes]:
    """optimize=True re-save, only if the decoded pixels are identical (incl. palette / tRNS) and it is smaller."""
    from PIL import Image
    from .build import TEX_MAX_SIDE
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.mode not in ("RGB", "RGBA", "L", "LA", "P") or max(im.size) > TEX_MAX_SIDE:
                return None                            # bigger ones are resampled by the build anyway (RAM)
            im.load()
            kw = {"optimize": True}
            if "transparency" in im.info:
                kw["transparency"] = im.info["transparency"]
            buf = io.BytesIO()
            im.save(buf, format="PNG", **kw)
            new = buf.getvalue()
            if len(new) >= len(data):
                return None
            with Image.open(io.BytesIO(new)) as im2:
                im2.load()
                a = np.asarray(im.convert("RGBA"))
                b = np.asarray(im2.convert("RGBA"))
                if a.shape != b.shape or not np.array_equal(a, b) or im2.mode != im.mode:
                    return None
            return new
    except Exception:                                  # noqa: BLE001
        return None


def _tex_kind(data: bytes) -> str:
    if data[:2] == b"\xff\xd8":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    return "other"


def _tex_plan(materials: list, parts: list, keep_textures: bool) -> dict:
    """Which texture files are used, unused or duplicates. -> {path: info} + material actions."""
    mapped = {p.material for p in parts if p.uv is not None and keep_textures}
    used_mats = {p.material for p in parts}
    files: dict = {}
    unused_mats: list[int] = []
    for i, m in enumerate(materials):
        if m.texture is None or i not in used_mats:
            continue
        if i not in mapped:
            unused_mats.append(i)
            continue
        files.setdefault(str(Path(m.texture.path)), []).append(i)
    by_hash: dict = {}
    info: dict = {}
    for path, mats in files.items():
        try:
            data = Path(path).read_bytes()
        except OSError:
            continue
        h = hashlib.sha1(data).hexdigest()
        stripped, acts = (jpeg_strip(data) if _tex_kind(data) == "jpeg" else
                          png_strip(data) if _tex_kind(data) == "png" else (data, []))
        info[path] = dict(name=Path(path).name, bytes=len(data), bytes_after=len(stripped), actions=list(acts),
                          mats=mats, dup_of=by_hash.get(h))
        if h in by_hash:
            info[path]["bytes_after"] = 0
            info[path]["actions"] = ["duplicate"]
        else:
            by_hash[h] = path
    return dict(files=info, unused_mats=unused_mats)


# ------------------------------------------------------------------------------------------------ public
def _is_asis(s: Settings) -> bool:
    return s.mode == "faithful" and not s.multi_lod


def _target(asset: Asset, s: Settings) -> tuple[str, list]:
    if _is_asis(s):
        from .loaders import full_asset, is_reduced
        if is_reduced(asset):
            return "full", full_asset(asset, s, merge=False).parts
    return "parts", list(asset.parts)


def analyse(asset: Asset, s: Optional[Settings] = None) -> LeanReport:
    """What a lossless clean would remove, with estimated .gsm bytes before / after. Mutates no geometry."""
    s = s or Settings()
    target, parts = _target(asset, s)
    keep_tex = bool(s.keep_textures) or _is_asis(s)
    mats = asset.materials
    rep = LeanReport(target=target, mode="asis" if _is_asis(s) else "optimise",
                     counts={k: 0 for k in COUNT_KEYS})
    rep.parts_before = len(parts)
    before, after = [], []
    empty: list[int] = []
    cleaned = []
    for k, p in enumerate(parts):
        m = p.mesh
        uv = _uv_of(p, m)
        tex = _textured(p, mats, keep_tex)
        rep.faces_before += len(m.faces)
        rep.vertices_before += len(m.vertices)
        before.append((m, tex))
        V, F, uv2, st = clean_arrays(m.vertices, m.faces, uv)
        for key, v in st.items():
            rep.counts[key] += v
        if len(F) == 0:
            empty.append(k)
            continue
        cm = trimesh.Trimesh(V, F, process=False)
        cleaned.append((k, cm, tex))
    rep.counts["empty_parts"] = len(empty)
    # hidden shells on the cleaned meshes
    live = [Part(name=parts[k].name, mesh=cm, material=parts[k].material) for k, cm, _ in cleaned]
    enc_local = _enclosed(live, mats)
    enc = {cleaned[i][0] for i in enc_local}
    rep.counts["enclosed_parts"] = len(enc)
    rep.counts["enclosed_faces"] = int(sum(len(cleaned[i][1].faces) for i in enc_local))
    for k, cm, tex in cleaned:
        if k in enc:
            continue
        after.append((cm, tex))
        rep.faces_after += len(cm.faces)
        rep.vertices_after += len(cm.vertices)
    rep.parts_after = len(after)
    # materials
    keys: dict = {}                                        # same key as simplify.merge_duplicate_materials
    for i, m in enumerate(mats):
        tx = None if m.texture is None else (str(m.texture.path).lower(), m.texture.name)
        keys.setdefault((tuple(round(float(c), 4) for c in m.color[:3]), tx, round(float(m.transparency), 3),
                         m.ac_surface), []).append(i)
    rep.counts["duplicate_materials"] = int(sum(len(v) - 1 for v in keys.values()))
    every = list(asset.parts) + list(asset.full_parts or [])
    used = {p.material for p in every}
    rep.counts["unused_materials"] = int(sum(1 for i in range(len(mats)) if i not in used))
    # textures
    tp = _tex_plan(mats, [p for k, p in enumerate(parts) if k not in enc and k not in set(empty)], keep_tex)
    rep.counts["unused_textures"] = len(tp["unused_mats"])
    for path, d in tp["files"].items():
        rep.texture_bytes_before += d["bytes"]
        rep.texture_bytes_after += d["bytes_after"]
        if d["dup_of"]:
            rep.counts["duplicate_textures"] += 1
        else:
            rep.counts["texture_metadata_bytes"] += d["bytes"] - d["bytes_after"]
        rep.textures.append({k: d[k] for k in ("name", "bytes", "bytes_after", "actions")})
    # sizes (as-is / faithful emission; plan lines not included)
    nmat_b = len({p.material for p in parts})
    nmat_a = len({parts[k].material for k, _, _ in cleaned if k not in enc})
    rep.gsm_bytes_before = GSM_OVERHEAD + MATERIAL_BYTES * nmat_b + _est(before, False)
    plain_after = _est(after, False)
    compact_after = _est(after, True)
    rep.gsm_bytes_after = GSM_OVERHEAD + MATERIAL_BYTES * nmat_a + compact_after
    rep.gdl_compact_bytes = int(plain_after - compact_after)
    rep.notes.append("sizes: estimated as-is (faithful) 3D script + fixed overhead; plan lines and textures excluded")
    rep.notes.append("the build's own cleanup already drops degenerate / duplicate faces; the extra saving of lean "
                     "is mainly the compact GDL text, hidden shells and texture metadata")
    if enc:
        rep.notes.append(f"{len(enc)} hidden part(s) inside opaque closed parts: invisible in 3D and plan; a section "
                         "cut through their container would have shown them")
    if target == "full":
        rep.notes.append("as-is target: the full-resolution meshes (the plan still uses the reduced working copy)")
    rep._plan = dict(enclosed=[id(parts[k]) for k in sorted(enc)], empty=[id(parts[k]) for k in empty],
                     tex=tp)
    return rep


def apply(asset: Asset, report: LeanReport, work_dir: Optional[str] = None) -> Asset:
    """Apply a report from analyse() to the same asset, in place. Fills report.texture_bytes_after with the real
    sizes and sets report.applied. -> asset."""
    if report.target == "full":
        from .loaders import full_asset
        parts = full_asset(asset).parts
    else:
        parts = list(asset.parts)
    drop = set(report._plan.get("enclosed", [])) | set(report._plan.get("empty", []))
    for p in parts:
        if id(p) in drop:
            continue
        m = p.mesh
        uv = _uv_of(p, m)
        V, F, uv2, st = clean_arrays(m.vertices, m.faces, uv)
        if not any(st.values()):
            continue
        nm = trimesh.Trimesh(V, F, process=False)
        if uv2 is not None:
            nm.visual = trimesh.visual.TextureVisuals(uv=uv2)
        p.mesh = nm
        p.uv = uv2
    if drop:
        asset.parts[:] = [p for p in asset.parts if id(p) not in drop]
        if asset.full_parts is not None:
            asset.full_parts[:] = [p for p in asset.full_parts if id(p) not in drop]
    _apply_textures(asset, report, work_dir)
    from .simplify import merge_duplicate_materials
    merge_duplicate_materials(asset)
    _drop_unused_materials(asset)
    report.applied = True
    asset.__dict__.setdefault("lean_applied", set()).add(report.target)
    return asset


def ensure(asset: Asset, s: Settings, work_dir: Optional[str] = None) -> Optional[LeanReport]:
    """analyse + apply unless this asset's target (parts / full) is already lean. -> report or None."""
    from .loaders import is_reduced
    target = "full" if (_is_asis(s) and is_reduced(asset)) else "parts"
    if target in asset.__dict__.get("lean_applied", set()):
        return None
    rep = analyse(asset, s)
    apply(asset, rep, work_dir)
    return rep


def _drop_unused_materials(asset: Asset) -> int:
    every = {id(p): p for p in list(asset.parts) + list(asset.full_parts or [])}.values()
    used = sorted({p.material for p in every if 0 <= p.material < len(asset.materials)})
    if len(used) == len(asset.materials) or not used:
        return 0
    remap = {old: new for new, old in enumerate(used)}
    for p in every:
        p.material = remap.get(p.material, 0)
    n = len(asset.materials) - len(used)
    asset.materials[:] = [asset.materials[i] for i in used]
    return n


def _apply_textures(asset: Asset, report: LeanReport, work_dir: Optional[str]) -> None:
    tp = report._plan.get("tex") or {}
    files = tp.get("files") or {}
    for i in tp.get("unused_mats", []):               # texture never embedded (no part maps it with uv)
        if 0 <= i < len(asset.materials):
            asset.materials[i] = replace(asset.materials[i], texture=None)
    if not files:
        return
    out = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="oc_lean_"))
    out.mkdir(parents=True, exist_ok=True)
    new_ref: dict = {}
    total = 0
    rows = []
    for path, d in files.items():
        if d["dup_of"]:
            continue
        data = Path(path).read_bytes()
        kind = _tex_kind(data)
        acts = []
        if kind == "jpeg":
            new, acts = jpeg_strip(data)
        elif kind == "png":
            new, acts = png_strip(data)
            opt = _png_reencode(new)
            if opt is not None:
                new, acts = opt, acts + ["optimize"]
        else:
            new = data
        if new is not data and len(new) < len(data):
            h = hashlib.sha1(new).hexdigest()[:8]
            dst = out / f"{h}_{Path(path).name}"
            dst.write_bytes(new)
            new_ref[path] = str(dst)
        total += min(len(new), len(data))
        rows.append(dict(name=d["name"], bytes=len(data), bytes_after=min(len(new), len(data)), actions=acts))
    for path, d in files.items():
        if d["dup_of"]:
            rows.append(dict(name=d["name"], bytes=d["bytes"], bytes_after=0, actions=["duplicate"]))
    for i, m in enumerate(asset.materials):
        if m.texture is None:
            continue
        p = str(Path(m.texture.path))
        d = files.get(p)
        if d is None:
            continue
        src = d["dup_of"] or p
        if src in new_ref or d["dup_of"]:
            asset.materials[i] = replace(m, texture=TextureRef(path=new_ref.get(src, src), name=m.texture.name))
    report.texture_bytes_after = int(total)
    report.textures = rows
