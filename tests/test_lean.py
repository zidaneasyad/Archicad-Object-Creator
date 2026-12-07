"""Lossless clean (objcreator/lean.py), compact GDL text and the size estimator. Procedural data only, no assets."""
import io

import numpy as np
import trimesh
from PIL import Image

from objcreator import gdl, lean
from objcreator.model import Asset, MaterialSpec, Part, Settings
from objcreator.simplify import mesh_bytes


def test_clean_arrays_counts_and_keeps_shape():
    box = trimesh.creation.box(extents=[1, 1, 1])
    V = np.vstack([box.vertices, box.vertices[:2], [[9, 9, 9]]])          # 2 duplicate verts + 1 unreferenced
    F = np.vstack([box.faces, box.faces[:2],                             # 2 same-winding duplicates
                   box.faces[:1, ::-1],                                  # back face: kept
                   [[0, 0, 1]], [[8, 9, 0]]])                            # repeated vertex; welds to a degenerate face
    V2, F2, _, st = lean.clean_arrays(V, F)
    assert st["unreferenced_vertices"] == 1 and st["duplicate_vertices"] == 2
    assert st["duplicate_faces"] == 2 and st["degenerate_faces"] == 2
    assert len(F2) == 13 and len(V2) == 8
    assert np.isclose(trimesh.Trimesh(V2, F2[:12], process=False).volume, 1.0)


def test_enclosed_only_inside_opaque_closed_container():
    outer = trimesh.creation.box(extents=[1, 1, 1])
    inner = trimesh.creation.box(extents=[0.2, 0.2, 0.2])
    mats = [MaterialSpec("a"), MaterialSpec("glass", transparency=0.5)]
    a = Asset("x", [Part("outer", outer, 0), Part("inner", inner, 0)], mats)
    assert lean.analyse(a, Settings()).counts["enclosed_parts"] == 1
    a.parts[0].material = 1                                               # transparent container: keep
    assert lean.analyse(a, Settings()).counts["enclosed_parts"] == 0


def test_compact_gdl_line():
    ln = 'DEFINE TEXTURE "a, b.jpg" "x", 0.5, 1  ! comment, here'
    assert gdl._compact_line(ln) == 'DEFINE TEXTURE "a, b.jpg" "x",0.5,1'
    assert gdl._compact_line("  ! only a comment") == ""


def test_jpeg_strip_keeps_pixels():
    im = Image.new("RGB", (32, 16), (200, 100, 50))
    buf = io.BytesIO()
    exif = Image.Exif()
    exif[0x010E] = "description" * 20
    im.save(buf, format="JPEG", quality=90, exif=exif.tobytes())
    data = buf.getvalue()
    out, acts = lean.jpeg_strip(data)
    assert "exif" in acts and len(out) < len(data)
    a = np.asarray(Image.open(io.BytesIO(data)))
    b = np.asarray(Image.open(io.BytesIO(out)))
    assert np.array_equal(a, b)


def test_mesh_bytes_matches_gdl_text():
    m = trimesh.creation.icosphere(subdivisions=5, radius=0.8)
    real = len("\n".join(gdl.gdl_mesh(m))) + 1
    assert abs(mesh_bytes(m) / real - 1) < 0.05
    V, F = m.vertices, m.faces
    uv = np.c_[(np.arctan2(V[:, 1], V[:, 0]) / np.pi + 1) / 2, V[:, 2] / 2]
    real_uv = len("\n".join(gdl.gdl_mesh(m, uv, gdl.texture_size([(V, F, uv)])))) + 1
    assert 0.97 < mesh_bytes(m, True) / real_uv < 1.08


def test_no_budget_setting():
    assert not Settings(budget_bytes=0).has_budget and not Settings(budget_bytes=None).has_budget
    assert Settings().has_budget and Settings(budget_bytes=None).budget_mb == 0
