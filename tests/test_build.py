"""Build acceptance tests (plan2d + gdl + build). Writes tests/out/build.txt."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from objcreator.build import build, converter_errors, find_converter  # noqa: E402
from objcreator.loaders import load  # noqa: E402
from objcreator.model import Settings  # noqa: E402

A = ROOT / "test_assets"
LOG = []


def _log(line):
    LOG.append(line)
    out = ROOT / "tests" / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "build.txt").write_text("\n".join(LOG), encoding="utf-8")


@pytest.fixture(scope="module")
def conv():
    try:
        return find_converter()
    except FileNotFoundError:
        pytest.skip("Archicad 30 LP_XMLConverter not found")


def _roundtrip(conv, gsm, tmp):
    r = subprocess.run([conv, "libpart2xml", "-l", "UTF8", gsm, str(Path(tmp) / "rt.xml")],
                       capture_output=True, text=True, errors="replace")
    return (Path(tmp) / "rt.xml").exists(), converter_errors(r.stdout + r.stderr)


@pytest.mark.parametrize("name,path", [("chair", A / "chair" / "Series+7+dining+chair.3dm"),
                                        ("lounge", A / "lounge_chair" / "chair.gltf")])
def test_build_gsm(conv, name, path):
    if not path.is_file():
        pytest.skip("test_assets/ not present")
    a = load(str(path), Settings())
    out = tempfile.mkdtemp(prefix="oc_t_")
    s = Settings(title=f"OC_Test_{name}", out_dir=out)
    calls = []
    r = build(a, s, progress=lambda f, m: calls.append(f))
    xml = Path(r.xml_path).read_text(encoding="utf-8")
    assert os.path.getsize(r.gsm_path) == r.gsm_bytes and 0 < r.gsm_bytes <= s.budget_bytes
    assert r.src_faces == sum(len(p.mesh.faces) for p in a.parts)
    assert r.out_faces == sum(len(f.mesh.faces) for f in r.fits) > 0
    assert r.plan.outline and calls and calls[-1] == 1.0
    assert not [w for w in r.warnings if w.startswith("converter:")], r.warnings
    assert all(len(ln) <= 200 for ln in xml.splitlines())
    import re
    assert len(set(re.findall(r'DEFINE MATERIAL "oc_(\d\d)"', xml))) == xml.count('Name="mat_')
    # three levels of detail in one part, LOD parameter + faithful-2D switch in the settings dialog
    assert r.lods is not None and r.lods.detailed and r.lods.medium and r.lods.simple
    assert all(k in xml for k in ("GOSUB 100", "GOSUB 200", "GOSUB 300", "GLOB_CONTEXT", 'Name="iDetLevel3D"',
                                  'Name="bFaithful2D"', 'VALUES{2} "iDetLevel3D"'))
    assert sum(r.lod_bytes.values()) > 0 and r.lod_bytes[3] <= r.lod_bytes[2]
    ok, errs = _roundtrip(conv, r.gsm_path, out)
    assert ok and not errs, errs
    lf = {n: sum(len(f.mesh.faces) for f in r.lods.level(n)) for n in (1, 2, 3)}
    _log(f"{name}: gsm={r.gsm_bytes / 1024:.0f} KB faces {r.src_faces}->{r.out_faces} tol={r.tolerance_used_mm:.2f} "
         f"LOD faces {lf} est KB {[v // 1024 for v in r.lod_bytes.values()]} detailed_ratio={r.lods.detailed_ratio:.2f} "
         f"warnings={r.warnings} conv={conv}")


def test_texture_frames_reproduce_uv():
    """PGON{2} frames (Archicad rule: normalised directions, P - O = aX + bY + cZ, texel = a/W, b/H) give back the
    source uv of every corner, incl. sheared / mirrored uv; mesh edges are welded across uv seams."""
    import numpy as np
    from objcreator.gdl import gdl_mesh, texture_frames, texture_size
    g = np.linspace(0, 1, 11)
    gx, gy = np.meshgrid(g, g)
    V = np.c_[gx.ravel(), gy.ravel(), 0.1 * np.sin(3 * gx.ravel()) * gy.ravel()]
    q = (np.arange(10)[:, None] * 11 + np.arange(10)[None, :]).ravel()
    F = np.r_[np.c_[q, q + 1, q + 12], np.c_[q, q + 12, q + 11]]
    uv = np.c_[0.7 * V[:, 0] + 0.3 * V[:, 1], 0.2 * V[:, 0] + 0.5 * V[:, 1] ** 1.2]   # sheared, non-linear
    uv[V[:, 0] > 0.5, 0] *= -1                                                     # mirrored half (uv seam)
    P, UV = V[F], uv[F]
    W, H = texture_size([(V, F, uv)])
    O, X, Y, Z = texture_frames(P, UV, W, H)
    ok = 0
    for i in range(len(F)):
        B = np.stack([X[i], Y[i], Z[i]])
        B /= np.linalg.norm(B, axis=1)[:, None]
        abc = np.linalg.solve(B.T, (P[i] - O[i]).T).T
        got = np.c_[abc[:, 0] / W, abc[:, 1] / H]
        d = (got - UV[i]) - np.round(got - UV[i])                 # texture repeats
        ok += np.abs(d).max() < 1e-6
    assert ok >= len(F) - 4                                     # only the folded faces on the mirror line clamp

    class M:                                                     # two triangles, uv seam on the shared edge
        vertices = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0.]])
        faces = np.array([[0, 1, 2], [3, 5, 4]])
    uv = np.array([[0, 0], [1, 0], [0, 1], [.5, .5], [.2, .9], [.9, .9]])
    lines = gdl_mesh(M, uv, (2.0, 2.0))
    assert sum(l.startswith("VERT") for l in lines) == 4 and sum(l.startswith("EDGE") for l in lines) == 5
    assert sum(l.startswith("PGON{2} 3, 0, 0, 6,") for l in lines) == 2 and not any("TEVE" in l for l in lines)
    assert sum(l.endswith("_s") for l in lines if l.startswith("EDGE")) == 1


def test_build_lathe_primitives(conv):
    """Cylinder / cone / revolved profile / open tube / pipe parts compile as CYLIND, CONE and REVOLVE (Medium and
    Simple) without converter errors, and the .gsm round-trips."""
    import re
    import numpy as np
    import trimesh
    from objcreator.model import Asset, MaterialSpec, Part

    def at(m, x, y, axis=None, deg=0.0):
        m = m.copy()
        if axis is not None:
            m.apply_transform(trimesh.transformations.rotation_matrix(np.radians(deg), axis))
        m.apply_translation([x - m.centroid[0], y - m.centroid[1], -m.bounds[0][2]])
        return trimesh.Trimesh(m.vertices, m.faces, process=True)

    z = np.linspace(0, 0.4, 40)
    wavy = np.vstack([[0, 0], np.c_[0.03 + 0.012 * np.sin(z * 30), z], [0, 0.4]])
    meshes = {"leg": at(trimesh.creation.cylinder(0.025, 0.7, sections=32), 0, 0),
              "rod": at(trimesh.creation.cylinder(0.02, 0.6, sections=24), 0.4, 0, [1, 0.3, 0], 70),
              "cone": at(trimesh.creation.cone(0.08, 0.3, sections=24), 0.8, 0),
              "knob": at(trimesh.creation.revolve(wavy, sections=32), 0, 0.4),
              "tube": at(trimesh.creation.revolve([[0.04, 0], [0.04, 0.5]], sections=32), 0.4, 0.4),
              "pipe": at(trimesh.creation.annulus(0.03, 0.04, 0.5, sections=32), 0.8, 0.4, [0, 1, 0], 90)}
    a = Asset(source="lathe", parts=[Part(name=k, mesh=m, material=0) for k, m in meshes.items()],
              materials=[MaterialSpec(name="wood")])
    out = tempfile.mkdtemp(prefix="oc_lathe_")
    r = build(a, Settings(title="OC_Test_Lathe", out_dir=out, tolerance_mm=1.0))
    xml = Path(r.xml_path).read_text(encoding="utf-8")
    kinds = {lv: sorted(f.kind for f in r.lods.level(lv)) for lv in (2, 3)}
    _log(f"lathe: gsm={r.gsm_bytes} B kinds {kinds} est {r.lod_bytes} warnings={r.warnings}")
    assert not [w for w in r.warnings if w.startswith("converter:")], r.warnings
    for cmd in ("CYLIND ", "CONE ", "REVOLVE ", "RESOL "):
        assert cmd in xml, cmd
    assert {"cylinder", "cone", "revolve"} <= set(kinds[2])
    assert all(len(ln) <= 200 for ln in xml.splitlines())
    assert len(re.findall(r"^RESOL ", xml, re.M)) >= 2
    ok, errs = _roundtrip(conv, r.gsm_path, out)
    assert ok and not errs, errs

