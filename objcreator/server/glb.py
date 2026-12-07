"""Engine meshes -> GLB (binary glTF 2.0) for three.js (docs/V2_API.md section 8). Vertex data stays in engine
coordinates (metres, Z-up); node `oc_root` carries the Z-up -> Y-up rotation."""
from __future__ import annotations
import io
import json
import struct
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image
from trimesh.visual import ColorVisuals, TextureVisuals
from trimesh.visual.material import PBRMaterial

from objcreator import colour

TEX_MAX_SIDE = 2048
# Z-up -> Y-up: (x, y, z) -> (x, z, -y)
_ZUP_TO_YUP = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], dtype=float)
_RAMP = np.array([[0x3b, 0x6f, 0xd8], [0xe8, 0xd7, 0x6a], [0xe5, 0x53, 0x4b]], dtype=float)


def heat_colors(dev_mm: np.ndarray, heat_max_mm: float) -> np.ndarray:
    """0 -> heat_max_mm on #3b6fd8 -> #e8d76a -> #e5534b. -> (n,4) uint8 RGBA."""
    t = np.clip(np.asarray(dev_mm, dtype=float) / max(heat_max_mm, 1e-6), 0, 1) * 2.0
    lo = np.clip(np.floor(t).astype(int), 0, 1)
    f = (t - lo)[:, None]
    rgb = _RAMP[lo] * (1 - f) + _RAMP[lo + 1] * f
    return np.concatenate([rgb, np.full((len(rgb), 1), 255.0)], 1).astype(np.uint8)


_img_cache: dict = {}


def _load_image(path: str):
    if path in _img_cache:
        return _img_cache[path]
    img = None
    try:
        im = Image.open(path)
        im.load()
        if max(im.size) > TEX_MAX_SIDE:
            im.thumbnail((TEX_MAX_SIDE, TEX_MAX_SIDE), Image.LANCZOS)
        img = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB")
    except Exception:                                         # noqa: BLE001 - missing/corrupt image: colour only
        img = None
    if len(_img_cache) > 32:
        _img_cache.clear()
    _img_cache[path] = img
    return img


def _material(spec, mid: str, textured_img, transparency: float) -> PBRMaterial:
    alpha = float(max(0.0, min(1.0, 1.0 - transparency)))
    if textured_img is not None:
        base = [1.0, 1.0, 1.0, alpha]
    else:
        lin = colour.srgb_to_linear(np.asarray(spec.color[:3], dtype=float))
        base = [float(lin[0]), float(lin[1]), float(lin[2]), alpha]
    return PBRMaterial(name=f"{mid}", baseColorFactor=base, baseColorTexture=textured_img, metallicFactor=0.0,
                       roughnessFactor=0.8, doubleSided=True, alphaMode="BLEND" if transparency > 0 else "OPAQUE")


def _concat(meshes, uvs, devs):
    vs, fs, us, ds, off = [], [], [], [], 0
    for m, uv, dv in zip(meshes, uvs, devs):
        vs.append(np.asarray(m.vertices, dtype=np.float64))
        fs.append(np.asarray(m.faces, dtype=np.int64) + off)
        if uv is not None:
            us.append(np.asarray(uv, dtype=np.float64))
        if dv is not None:
            ds.append(np.asarray(dv, dtype=np.float32))
        off += len(m.vertices)
    v = np.concatenate(vs) if vs else np.zeros((0, 3))
    f = np.concatenate(fs) if fs else np.zeros((0, 3), dtype=np.int64)
    ok_uv = len(us) == len(meshes) and all(len(u) == len(m.vertices) for u, m in zip(us, meshes))
    ok_dv = len(ds) == len(meshes)
    return v, f, (np.concatenate(us) if ok_uv and us else None), (np.concatenate(ds) if ok_dv and ds else None)


def build_glb(items: list, rec, deviation: bool = False, heat: bool = False, heat_max_mm: float = 8.0,
              per_part: bool = False, with_uv: bool = True) -> bytes:
    """items: [(part name, mesh, uv|None, material index, deviation_mm array|None)]."""
    mids = rec.mids
    groups: dict = {}
    for k, it in enumerate(items):
        groups.setdefault((k if per_part else it[3], it[3]), []).append((k, it))
    scene = trimesh.Scene(base_frame="world")
    scene.graph.update(frame_to="oc_root", frame_from="world", matrix=_ZUP_TO_YUP)
    node_extras: dict = {}
    mat_extras: dict = {}
    for gi, ((_, mi), members) in enumerate(sorted(groups.items(), key=lambda kv: kv[0])):
        spec = rec.asset.materials[mi] if mi < len(rec.asset.materials) else rec.asset.materials[0]
        mid = mids[mi] if mi < len(mids) else f"m{mi}"
        meshes = [m[1][1] for m in members]
        v, f, uv, dv = _concat(meshes, [m[1][2] if with_uv else None for m in members], [m[1][4] for m in members])
        if not len(f):
            continue
        mesh = trimesh.Trimesh(vertices=v, faces=f, process=False)
        img = None
        if spec.texture and uv is not None and not heat:
            img = _load_image(spec.texture.path)
        if heat and dv is not None:
            mesh.visual = ColorVisuals(mesh, vertex_colors=heat_colors(dv, heat_max_mm))
        elif img is not None:
            mesh.visual = TextureVisuals(uv=uv, material=_material(spec, mid, img, float(spec.transparency)))
        else:
            mesh.visual = TextureVisuals(material=_material(spec, mid, None, float(spec.transparency)))
        if deviation and dv is not None:
            mesh.vertex_attributes["_deviation_mm"] = dv.astype(np.float32)
        name = f"{mid}" if not per_part else f"{mid}:{members[0][1][0]}"
        name = f"n{gi}_{name}"
        scene.add_geometry(mesh, node_name=name, geom_name=name, parent_node_name="oc_root")
        node_extras[name] = {"mid": mid, "parts": len(members)} if not per_part else \
            {"mid": mid, "part": members[0][1][0]}
        mat_extras[mid] = {"mid": mid, "name": spec.name}
    raw = scene.export(file_type="glb", include_normals=True)
    return _patch_extras(bytes(raw), node_extras, mat_extras)


def _patch_extras(glb: bytes, node_extras: dict, mat_extras: dict) -> bytes:
    """Add `extras` to nodes (by name) and materials (by name = mid) in the GLB JSON chunk."""
    magic, ver, _total = struct.unpack_from("<4sII", glb, 0)
    if magic != b"glTF":
        return glb
    clen, ctype = struct.unpack_from("<II", glb, 12)
    j = json.loads(glb[20:20 + clen].decode("utf-8"))
    for n in j.get("nodes", []):
        if n.get("name") in node_extras:
            n["extras"] = node_extras[n["name"]]
    for m in j.get("materials", []):
        if m.get("name") in mat_extras:
            m["extras"] = mat_extras[m["name"]]
    body = json.dumps(j, separators=(",", ":")).encode("utf-8")
    body += b" " * (-len(body) % 4)
    rest = glb[20 + clen:]
    total = 12 + 8 + len(body) + len(rest)
    return struct.pack("<4sII", b"glTF", ver, total) + struct.pack("<II", len(body), ctype) + body + rest


# ---- public entry points
def asset_glb(rec, per_part: bool = False) -> bytes:
    items = [(p.name, p.mesh, p.uv, p.material, None) for p in rec.asset.parts if len(p.mesh.faces)]
    return build_glb(items, rec, per_part=per_part)


def fits_glb(rec, fitrec, n: int, deviation: bool = True, heat: bool = False, heat_max_mm: float = 8.0,
             per_part: bool = False) -> bytes:
    fits = fitrec.fits
    lst = fits.level(n) if hasattr(fits, "level") else fits
    items = []
    for f in lst:
        if not len(f.mesh.faces):
            continue
        uv = f.data.get("uv") if isinstance(f.data, dict) else None
        dv = f.data.get("deviation_mm") if isinstance(f.data, dict) else None
        if dv is not None and len(dv) != len(f.mesh.vertices):
            dv = None
        items.append((f.part, f.mesh, uv, f.material, dv))
    return build_glb(items, rec, deviation=deviation, heat=heat, heat_max_mm=heat_max_mm, per_part=per_part)
