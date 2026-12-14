"""Optimiser acceptance tests (objcreator/simplify.py). Writes tests/out/simplify.txt."""
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import trimesh  # noqa: E402

from objcreator.loaders import load  # noqa: E402
from objcreator.model import Asset, MaterialSpec, Part, Settings  # noqa: E402
from objcreator.simplify import (  # noqa: E402
    Cancelled,
    _boundary_vertices,
    _decimate,
    border_lock_available,
    fit_lods,
    fit_parts,
    fit_parts_ex,
    open_edges,
)

A = ROOT / "test_assets"
LOG = []


def _load(*rel):
    p = A.joinpath(*rel)
    if not p.is_file():
        pytest.skip("test_assets/ not present")
    return load(str(p), Settings())


def _faces(fits):
    return sum(len(f.mesh.faces) for f in fits)


def _log(line):
    LOG.append(line)
    out = ROOT / "tests" / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "simplify.txt").write_text("\n".join(LOG), encoding="utf-8")


def test_chair_hybrid_half_mm():
    a = _load("chair", "Series+7+dining+chair.3dm")
    src = sum(len(p.mesh.faces) for p in a.parts)
    s = Settings(tolerance_mm=0.5)
    calls = []
    fits, warns, tol = fit_parts_ex(a, s, progress=lambda f, m: calls.append(f))
    n = _faces(fits)
    _log(f"chair faces {src} -> {n} tol={tol} warnings={warns} kinds={sorted({f.kind for f in fits})}")
    assert src == 30404 and n <= 16000
    assert calls and calls[-1] == 1.0 and all(0 <= c <= 1 for c in calls)
    for f in fits:
        assert len(f.data["deviation_mm"]) == len(f.mesh.vertices)
        assert f.err_mm <= tol + 1e-6 and f.est_bytes > 0


def test_faithful_keeps_uv_and_warns():
    a = _load("lounge_chair", "chair.gltf")
    fits, warns, _ = fit_parts_ex(a, Settings(mode="faithful"))
    assert fits and all(f.kind == "faithful" for f in fits)
    uvd = [f for f in fits if f.data["uv"] is not None]
    assert uvd and all(len(f.data["uv"]) == len(f.mesh.vertices) for f in uvd)
    _, w2, _ = fit_parts_ex(a, Settings(mode="faithful", budget_bytes=1000))
    assert any(w.startswith("over") and "switch to hybrid" in w for w in w2)


def test_cancel():
    a = _load("lounge_chair", "chair.gltf")
    ev = threading.Event()
    ev.set()
    with pytest.raises(Cancelled):
        fit_parts(a, Settings(), cancel=ev)


def test_lounge_hybrid_fits():
    a = _load("lounge_chair", "chair.gltf")
    fits, warns, tol = fit_parts_ex(a, Settings())
    _log(f"lounge parts {len(a.parts)} -> {len(fits)} faces -> {_faces(fits)} tol={tol} warnings={warns}")
    assert fits and all(len(f.data["deviation_mm"]) == len(f.mesh.vertices) for f in fits)


def _split_sphere(materials=(0, 0)):
    """Icosphere (r 0.3 m, Z-up, min z = 0) cut into two halves by face-centroid x; one Part per half."""
    s = trimesh.creation.icosphere(subdivisions=4, radius=0.3)
    s.apply_translation([0, 0, -s.bounds[0][2]])
    cent = s.triangles_center
    parts = []
    for k, mask in enumerate([cent[:, 0] < 0, cent[:, 0] >= 0]):
        m = trimesh.Trimesh(s.vertices.copy(), s.faces[mask], process=False)
        m.remove_unreferenced_vertices()
        parts.append(Part(name=f"half{k}", mesh=m, material=materials[k]))
    return parts


def test_rejoin_closes_split_surface():
    parts = _split_sphere((0, 0))
    a = Asset(source="split_sphere", parts=parts, materials=[MaterialSpec(name="a")])
    lods = fit_lods(a, Settings())
    med = trimesh.util.concatenate([f.mesh for f in lods.medium])
    sim = trimesh.util.concatenate([f.mesh for f in lods.simple])
    assert open_edges(med) == 0
    assert open_edges(sim) == 0


def test_two_material_seam_stays_closed():
    if not border_lock_available():
        pytest.skip("border lock unavailable")
    parts = _split_sphere((0, 1))
    a = Asset(source="split_sphere_2mat", parts=parts,
              materials=[MaterialSpec(name="a"), MaterialSpec(name="b")])
    lods = fit_lods(a, Settings())
    med = trimesh.util.concatenate([f.mesh for f in lods.medium])
    sim = trimesh.util.concatenate([f.mesh for f in lods.simple])
    assert open_edges(med) == 0
    assert open_edges(sim) == 0


def test_decimate_keeps_border():
    if not border_lock_available():
        pytest.skip("border lock unavailable")
    rng = np.random.default_rng(0)
    n = 30
    xs, ys = np.meshgrid(np.linspace(0, 1, n + 1), np.linspace(0, 1, n + 1))
    V = np.column_stack([xs.ravel(), ys.ravel(), rng.normal(0, 0.002, xs.size)])
    F = []
    for j in range(n):
        for i in range(n):
            a0 = j * (n + 1) + i
            b0 = a0 + 1
            c0 = a0 + (n + 1)
            d0 = c0 + 1
            F.append([a0, b0, d0])
            F.append([a0, d0, c0])
    m = trimesh.Trimesh(V, np.array(F), process=False)
    before = {tuple(p) for p in np.round(V[_boundary_vertices(m)] / 1e-6).astype(np.int64)}
    d = _decimate(m, len(m.faces) // 4)
    assert d is not None and len(d.faces) < len(m.faces)
    Vd = np.asarray(d.vertices)
    after = {tuple(p) for p in np.round(Vd[_boundary_vertices(d)] / 1e-6).astype(np.int64)}
    assert before == after


def test_lounge_chair_lods_closed():
    a = _load("lounge_chair", "chair.gltf")
    assert open_edges(trimesh.util.concatenate([p.mesh for p in a.parts])) == 0
    lods = fit_lods(a, Settings())
    for level in ("detailed", "medium", "simple"):
        fits = getattr(lods, level)
        assert fits, f"{level} level empty"
        assert open_edges(trimesh.util.concatenate([f.mesh for f in fits])) == 0, level


# --------------------------------------------------------------------------- lathe fits (CYLIND / CONE / REVOLVE)
LATHE = ("cylinder", "cone", "revolve")
TOL = 0.001


def _placed(m, axis=(1.0, 2.0, 0.5), deg=37.0, t=(0.3, -0.2, 0.5)):
    m = m.copy()
    M = trimesh.transformations.rotation_matrix(np.radians(deg), axis)
    M[:3, 3] = t
    m.apply_transform(M)
    return trimesh.Trimesh(m.vertices, m.faces, process=True)


def _lathe_fit(m, tol=TOL, simple=False):
    from objcreator.simplify import _fit_hybrid
    return _fit_hybrid(Part(name="p", mesh=m, material=0), m, tol, simple=simple)


def _gdl_vertices(lines, segs):
    """Mini GDL interpreter for gdl.gdl_lathe output: ADD / ROTz / ROTy frame, CYLIND / CONE / REVOLVE vertices with
    RESOL segs (first circle vertex on local x for CYLIND / CONE, on local y for REVOLVE about local x)."""
    T = np.eye(4)
    pts = []
    a = 2 * np.pi * np.arange(segs) / segs
    for ln in lines:
        cmd, _, rest = ln.partition(" ")
        v = [float(x) for x in rest.split(",")] if rest else []
        if cmd == "ADD":
            M = np.eye(4)
            M[:3, 3] = v
            T = T @ M
        elif cmd in ("ROTz", "ROTy"):
            T = T @ trimesh.transformations.rotation_matrix(np.radians(v[0]), [0, 0, 1] if cmd == "ROTz" else [0, 1, 0])
        elif cmd in ("CYLIND", "CONE"):
            h, r1 = v[0], v[1]
            r2 = r1 if cmd == "CYLIND" else v[2]
            pts += [[[0, 0, 0]], [[0, 0, h]]]                      # cap centres (solid ends)
            for z, r in ((0.0, r1), (h, r2)):
                pts += [np.c_[r * np.cos(a), r * np.sin(a), np.full(segs, z)]] if r > 0 else [[[0, 0, z]]]
        elif cmd == "REVOLVE":
            n = int(v[0])
            assert v[1] == 360 and v[2] == 0
            for x, y, _s in np.array(v[3:3 + 3 * n]).reshape(n, 3):
                pts += [np.c_[np.full(segs, x), y * np.cos(a), y * np.sin(a)]] if y > 0 else [[[x, 0, 0]]]
    P = np.vstack([np.asarray(p, dtype=float) for p in pts])
    return (T @ np.c_[P, np.ones(len(P))].T).T[:, :3]


def _check_gdl_matches(f):
    """The GDL text of a lathe fit draws the fit's own mesh (frame, phase, radii): vertex sets coincide."""
    from scipy.spatial import cKDTree
    from objcreator.gdl import gdl_lathe
    V = _gdl_vertices(gdl_lathe(f.kind, f.data), f.data["segs"])
    W = np.unique(np.round(np.asarray(f.mesh.vertices), 6), axis=0)
    assert cKDTree(W).query(V)[0].max() < 3e-4
    assert cKDTree(V).query(W)[0].max() < 3e-4


@pytest.mark.parametrize("placed", [False, True])
def test_lathe_cylinder(placed):
    m = trimesh.creation.cylinder(0.05, 0.6, sections=32)
    m = _placed(m) if placed else trimesh.Trimesh(m.vertices, m.faces, process=True)
    f = _lathe_fit(m)
    _log(f"lathe cylinder placed={placed}: {f.kind} err={f.err_mm:.3f} mm {f.est_bytes} B segs={f.data.get('segs')}")
    assert f.kind == "cylinder" and f.err_mm <= TOL * 1000 and f.est_bytes < 120
    assert abs(f.data["h"] - 0.6) < 1e-3 and abs(f.data["r"] - 0.05) < 1e-3
    _check_gdl_matches(f)


def test_lathe_cone_and_frustum():
    f = _lathe_fit(_placed(trimesh.creation.cone(0.08, 0.3, sections=24), [1, 0, 0], 20))
    assert f.kind == "cone" and f.err_mm <= TOL * 1000 and f.est_bytes < 120 and f.data["r2"] == 0
    assert f.data["segs"] == 24 and f.err_mm < 0.01                # the mesh's own 24 facets, same phase: exact
    _check_gdl_matches(f)
    fr = _lathe_fit(_placed(trimesh.creation.revolve([[0, 0], [0.08, 0], [0.04, 0.3], [0, 0.3]], sections=40),
                            [0, 1, 1], 50))
    _log(f"lathe cone {f.err_mm:.3f} mm {f.est_bytes} B; frustum {fr.kind} {fr.err_mm:.3f} mm {fr.est_bytes} B")
    assert fr.kind == "cone" and fr.err_mm <= TOL * 1000 and fr.data["r1"] > fr.data["r2"] > 0
    _check_gdl_matches(fr)


def test_lathe_revolve_profile():
    from objcreator.simplify import mesh_bytes
    z = np.linspace(0, 0.4, 40)
    prof = np.vstack([[0, 0], np.c_[0.03 + 0.012 * np.sin(z * 30), z], [0, 0.4]])
    m = _placed(trimesh.creation.revolve(prof, sections=32), [1, 1, 0], 30)
    f = _lathe_fit(m)
    _log(f"lathe revolve: {f.err_mm:.3f} mm {f.est_bytes} B (original mesh {mesh_bytes(m)} B)")
    assert f.kind == "revolve" and f.err_mm <= TOL * 1000 and f.est_bytes < mesh_bytes(m) / 10
    _check_gdl_matches(f)
    fs = _lathe_fit(m, tol=4 * TOL, simple=True)                  # Simple: coarser profile, fewer segments
    assert fs.kind in LATHE and fs.data["segs"] <= f.data["segs"]


def test_lathe_open_tube_and_pipe():
    m = _placed(trimesh.creation.revolve([[0.04, 0], [0.04, 0.5]], sections=32), [0, 1, 0], 70)
    assert open_edges(m) > 0
    f = _lathe_fit(m)
    assert f.kind == "revolve" and f.err_mm <= TOL * 1000 and f.data["closed"] == [False]
    ch = f.data["chains"][0]
    assert len(ch) == 2 and ch[0][1] > 0 and ch[-1][1] > 0           # open ends: no discs
    assert open_edges(f.mesh) > 0
    _check_gdl_matches(f)
    p = _lathe_fit(_placed(trimesh.creation.annulus(0.03, 0.04, 0.5, sections=32)))
    _log(f"lathe open tube {f.est_bytes} B, thick pipe {p.kind} {p.est_bytes} B closed={p.data.get('closed')}")
    assert p.kind == "revolve" and p.err_mm <= TOL * 1000 and p.data["closed"] == [True]
    _check_gdl_matches(p)


def test_box_is_not_lathe():
    for m in (trimesh.creation.box([0.1, 0.1, 0.6]), _placed(trimesh.creation.box([0.1, 0.1, 0.6]), [1, 1, 0], 30),
              _placed(trimesh.creation.cylinder(0.05, 0.6, sections=6))):      # hexagonal bar: a prism, not round
        for tol, simple in ((TOL, False), (0.02, True)):
            f = _lathe_fit(m, tol, simple)
            assert f.kind not in LATHE, (f.kind, tol)


def test_coarsen_textured_keeps_seams_and_uv():
    """Two uv islands in ONE textured part (scan-like): border-locked decimation keeps the seam exactly and the
    least-squares uv fit reproduces the original (planar, affine) uv map."""
    from objcreator.model import Fit
    from objcreator.simplify import coarsen_detailed
    n = 40
    x, y = np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n))
    z = 0.01 * np.sin(6 * x)
    V = np.c_[x.ravel(), y.ravel(), z.ravel()]
    F = []
    for i in range(n - 1):
        for j in range(n - 1):
            a = i * n + j
            F += [[a, a + 1, a + n], [a + 1, a + n + 1, a + n]]
    F = np.array(F)
    left = V[F].mean(1)[:, 0] < 0.5                    # split into two islands along x = 0.5 (duplicate seam verts)
    Vs, Fs, UVs, off = [], [], [], 0
    for mask, shift in ((left, 0.0), (~left, 0.3)):
        used, inv = np.unique(F[mask], return_inverse=True)
        Vs.append(V[used]); Fs.append(inv.reshape(-1, 3) + off); off += len(used)
        UVs.append(V[used][:, :2] * 0.5 + [shift, 0.0])  # each island its own affine map
    m = trimesh.Trimesh(np.vstack(Vs), np.vstack(Fs), process=False)
    uv = np.vstack(UVs)
    f0 = Fit(part="p", kind="faithful", mesh=m, err_mm=0, est_bytes=0, material=0, data=dict(uv=uv))
    (f1,) = coarsen_detailed([f0], 0.3, min_faces=4)
    assert len(f1.mesh.faces) < 0.6 * len(m.faces)
    key = lambda M: {tuple(k) for k in np.round(np.asarray(M.vertices)[_boundary_vertices(M)] / 1e-6).astype(int)}
    assert key(f1.mesh) == key(m)                     # seam and outer border unmoved
    assert f1.data["uv_resid"] is not None and f1.data["uv_resid"] < 1e-3
