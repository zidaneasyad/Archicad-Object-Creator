"""Procedural test object (no asset files needed): a small dining chair with two materials, one of them
carrying an image texture generated on the fly with Pillow. Used by --selftest and the asset-free tests."""
from __future__ import annotations
from pathlib import Path

import numpy as np
import trimesh


def make_chair_glb(out_dir: str, name: str = "proc_chair") -> str:
    """Write <out_dir>/<name>.glb (Y-up glTF, metres, ~0.9 m tall) and return its path."""
    from PIL import Image, ImageDraw
    from trimesh.visual.material import PBRMaterial
    from trimesh.visual import TextureVisuals

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    # wood-ish striped texture, built with Pillow
    img = Image.new("RGB", (128, 128), (176, 124, 78))
    d = ImageDraw.Draw(img)
    for y in range(0, 128, 8):
        d.rectangle([0, y, 127, y + 3], fill=(150, 98, 58))
    d.line([0, 0, 127, 127], fill=(120, 76, 44), width=2)
    wood = PBRMaterial(name="wood", baseColorTexture=img, baseColorFactor=[255, 255, 255, 255])
    metal = PBRMaterial(name="steel", baseColorFactor=[190, 192, 196, 255], metallicFactor=0.8, roughnessFactor=0.4)

    def box(ext, pos, mat, tex=False):
        m = trimesh.creation.box(extents=ext)
        m.apply_translation(pos)
        if tex:   # planar uv from x/z so the texture is used
            v = m.vertices
            uv = np.c_[(v[:, 0] - v[:, 0].min()) / max(np.ptp(v[:, 0]), 1e-6),
                       (v[:, 2] - v[:, 2].min()) / max(np.ptp(v[:, 2]), 1e-6)]
            m.visual = TextureVisuals(uv=uv, material=mat)
        else:
            m.visual = TextureVisuals(material=mat)
        return m

    def leg(x, z):
        m = trimesh.creation.cylinder(radius=0.015, height=0.45, sections=16)
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))   # axis -> Y (up)
        m.apply_translation([x, 0.225, z])
        m.visual = TextureVisuals(material=metal)
        return m

    sc = trimesh.Scene()
    sc.add_geometry(box([0.44, 0.04, 0.44], [0, 0.47, 0], wood, tex=True), geom_name="seat", node_name="seat")
    sc.add_geometry(box([0.44, 0.40, 0.03], [0, 0.69, -0.205], wood, tex=True), geom_name="back", node_name="back")
    for i, (x, z) in enumerate([(-0.19, -0.19), (0.19, -0.19), (-0.19, 0.19), (0.19, 0.19)]):
        sc.add_geometry(leg(x, z), geom_name=f"leg{i}", node_name=f"leg{i}")
    path = out / f"{name}.glb"
    path.write_bytes(sc.export(file_type="glb"))
    return str(path)
