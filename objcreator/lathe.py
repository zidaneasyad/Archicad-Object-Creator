"""Lathe fitting: parts that are surfaces of revolution (rods, legs, knobs, round tops, pipes, cones) become native GDL
bodies - CYLIND, CONE or REVOLVE - instead of triangle meshes (tens of bytes instead of KBs). Used by
simplify._fit_hybrid; every candidate is validated there with the same symmetric error as boxes / prisms / meshes.

Method
  analyse(m, samples)  (tolerance independent, cached per part)
    * candidate axis directions: x, y, z, area-weighted PCA of the face centres, eigenvectors of the normal tensor;
    * axis point: every normal of a surface of revolution meets the axis -> least-squares point of the projected
      side-face normal lines;
    * refinement: least squares on n . (d x (p - c)) = 0 (face normal lines meet the axis line), 4 dof;
    * kept when the relative residual is small and the surface covers the full 360 deg (no partial revolutions);
    * faceted meshes (all vertices on N equally spaced meridians, N >= MIN_SEGS) -> N and the meridian phase;
      N < MIN_SEGS (boxes, hexagonal bars) is a polygonal prism, not a round part: rejected.
  candidates(m, axes, samples, tol)  (per tolerance)
    * profile = meridian half-plane section of the mesh -> 2D chains (x along the axis, r), Douglas-Peucker at
      PROFILE_K x tol; chains ending on the axis are closed by it (caps), others are open rims (open tube);
    * segment count: the mesh's own facet count N with its phase (exact) when N <= the count the tolerance needs,
      else the smallest multiple of 4 with chord error <= CHORD_K x tol (MEDIUM_MIN_SEGS, Simple MIN_SEGS, ..
      MAX_SEGS): the Simple level gets fewer segments than Medium; radii then scaled so
      the polygon straddles the true circle;
    * kind: one chain (axis, R1) .. (h, R2) with flat caps -> "cylinder" (R1 = R2) / "cone"; else "revolve".
    * the candidate mesh is built from the rounded numbers the GDL writer emits, at the same segment count and phase.

Fit.data (all three kinds): origin (3,) point on the axis at x = 0, axis (3,) unit, ref (3,) unit radial direction of
the first segment vertex, segs (RESOL), chains [array (k, 2) of (x, r)], closed [bool], status [[int]] (REVOLVE point
status: 0 visible crease / rim, 1 smooth); cylinder adds h, r; cone adds h, r1, r2 (r1 >= r2, r1 at the origin).
"""
from __future__ import annotations

import numpy as np
import trimesh
from scipy.optimize import least_squares
import shapely
from shapely.geometry import LineString, MultiLineString

from . import gdl

KINDS = ("cylinder", "cone", "revolve")
MIN_SEGS = 8                # fewest circle segments (Simple level) and smallest facet count accepted as "round"
MEDIUM_MIN_SEGS = 12        # fewest circle segments on the other levels (silhouette stays round)
MAX_SEGS = 64
CHORD_K = 0.5               # chord error (before radius compensation) <= CHORD_K x tol
PROFILE_K = 0.5             # Douglas-Peucker tolerance of the profile = PROFILE_K x tol
REL_MAX = 0.12              # max relative residual of the axis fit (normal lines vs axis)
MAX_FACES = 4000            # axis fit on at most this many faces (area-weighted sample)
MAX_CHAINS = 6
CORNER_DEG = 30.0           # profile turn above this -> visible crease (REVOLVE status 0), else smooth (1)
ISO_MAX = 0.25              # pre-filter: perpendicular normal moment anisotropy (l1 - l0) / (l1 + l0) at most this
COVER_BINS = 24             # angular coverage test: every 15 deg sector must hold surface samples


def _basis(d):
    a = np.array([1.0, 0.0, 0.0]) if abs(d[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = np.cross(d, a)
    e1 /= np.linalg.norm(e1)
    return e1, np.cross(d, e1)


def _unit(v):
    v = np.asarray(v, dtype=np.float64)
    return v / np.linalg.norm(v)


def _face_sample(m: trimesh.Trimesh, k: int, seed: int = 0) -> np.ndarray:
    n = len(m.faces)
    if n <= k:
        return np.arange(n)
    A = np.asarray(m.area_faces, dtype=np.float64)
    p = A / max(A.sum(), 1e-300)
    rng = np.random.default_rng(seed)
    key = np.log(rng.random(n)) / np.maximum(p, 1e-300)        # weighted sampling without replacement
    return np.argsort(-key)[:k]


def _directions(P, N, A):
    w = A / max(A.sum(), 1e-300)
    dirs = [np.eye(3)[k] for k in range(3)]
    mu = (w[:, None] * P).sum(0)
    X = P - mu
    dirs += list(np.linalg.eigh((X * w[:, None]).T @ X)[1].T)
    dirs += list(np.linalg.eigh((N * w[:, None]).T @ N)[1].T)
    out = []
    for d in dirs:
        if not np.all(np.isfinite(d)) or np.linalg.norm(d) < 1e-9:
            continue
        d = _unit(d)
        if all(abs(float(d @ e)) < 0.9995 for e in out):
            out.append(d)
    return out


def _isotropic(d, N, A):
    """Cheap necessary test for a surface of revolution about d: the area-weighted normals, projected on the plane
    normal to d, have the same second moment in every direction (anisotropy (l1 - l0) / (l1 + l0) <= ISO_MAX)."""
    e1, e2 = _basis(d)
    a, b = N @ e1, N @ e2
    w = A / max(A.sum(), 1e-300)
    sxx, syy, sxy = (w * a * a).sum(), (w * b * b).sum(), (w * a * b).sum()
    tot = sxx + syy
    if tot < 1e-9:                                        # all normals along d: flat disc / degenerate, let it pass
        return True
    return float(np.hypot(sxx - syy, 2.0 * sxy) / tot) <= ISO_MAX


def _centre(d, P, N, A):
    """Point of the axis with direction d (in the plane through the world origin normal to d)."""
    e1, e2 = _basis(d)
    m2 = np.c_[N @ e1, N @ e2]
    ln = np.linalg.norm(m2, axis=1)
    q = np.c_[P @ e1, P @ e2]
    side = ln > 0.3
    c2 = None
    if side.sum() >= 3:
        mh = m2[side] / ln[side, None]
        w = A[side] * ln[side] ** 2
        M = np.eye(2)[None] - mh[:, :, None] * mh[:, None, :]
        S = (w[:, None, None] * M).sum(0)
        b = (w[:, None, None] * M @ q[side][:, :, None]).sum(0)[:, 0]
        ev = np.linalg.eigvalsh(S)
        if ev[0] > 1e-3 * ev[1]:
            c2 = np.linalg.solve(S, b)
    if c2 is None:                                        # flat disk / degenerate: area-weighted centroid
        c2 = (A[:, None] * q).sum(0) / max(A.sum(), 1e-300)
    return c2[0] * e1 + c2[1] * e2


def _refine(d0, c0, P, N, A, L):
    e1, e2 = _basis(d0)
    sw = np.sqrt(A / max(A.sum(), 1e-300))

    def frame(x):
        return _unit(d0 + x[0] * e1 + x[1] * e2), c0 + x[2] * e1 + x[3] * e2

    def res(x):
        d, c = frame(x)
        return sw * np.einsum("ij,ij->i", N, np.cross(d, P - c))

    try:
        r = least_squares(res, np.zeros(4), method="lm", x_scale=np.array([1.0, 1.0, L, L]), max_nfev=200)
        x = r.x
    except Exception:                                     # noqa: BLE001
        x = np.zeros(4)
    d, c = frame(x)
    c = c - (c @ d) * d
    X = P - c
    rho = np.linalg.norm(X - (X @ d)[:, None] * d, axis=1)
    rr = np.einsum("ij,ij->i", N, np.cross(d, X))
    w = A / max(A.sum(), 1e-300)
    rel = float(np.sqrt((w * rr ** 2).sum()) / max(np.sqrt((w * rho ** 2).sum()), 1e-12))
    return d, c, rel


def _polar(V, c, d, e1, e2):
    X = np.asarray(V, dtype=np.float64) - c
    t = X @ d
    a, b = X @ e1, X @ e2
    return t, np.hypot(a, b), np.arctan2(b, a)


def _facets(m, c, d, e1, e2):
    """-> (N, phase angle in the (e1, e2) basis): vertices on N equally spaced meridians; (0, 0) if none."""
    _, r, th = _polar(m.vertices, c, d, e1, e2)
    keep = r > 0.05 * max(float(r.max()), 1e-12)
    th = th[keep]
    if len(th) < 3:
        return 0, 0.0
    if len(th) > 3000:
        th = th[np.linspace(0, len(th) - 1, 3000).astype(np.int64)]
    Ns = np.arange(3, MAX_SEGS * 4 + 1)
    z = np.exp(1j * np.outer(Ns, th)).mean(1)
    ok = np.abs(z) > 0.999
    if not ok.any():
        return 0, 0.0
    i = int(np.argmax(ok))
    N = int(Ns[i])
    return N, float(np.angle(z[i]) / N)


def analyse(m: trimesh.Trimesh, samples: np.ndarray) -> list[dict]:
    """Candidate revolution axes of a part (tolerance independent). -> [dict(c, d, N, phase_ref, rel)], best first."""
    if len(m.faces) < 8:
        return []
    fi = _face_sample(m, MAX_FACES)
    P = np.asarray(m.triangles_center)[fi]
    N = np.asarray(m.face_normals)[fi]
    A = np.asarray(m.area_faces)[fi]
    ok = np.isfinite(N).all(1) & (A > 0)
    P, N, A = P[ok], N[ok], A[ok]
    if len(P) < 8:
        return []
    L = float(np.linalg.norm(m.extents)) or 1.0
    found = []
    for d0 in _directions(P, N, A):
        if not _isotropic(d0, N, A):                      # not rotation symmetric about d0: skip the costly fit
            continue
        c0 = _centre(d0, P, N, A)
        d, c, rel = _refine(d0, c0, P, N, A, L)
        if not np.isfinite(rel) or rel > REL_MAX:
            continue
        if any(abs(float(d @ g["d"])) > 0.999 and
               np.linalg.norm(np.cross(c - g["c"], d)) < 0.002 * L for g in found):
            continue
        e1, e2 = _basis(d)
        t, r, th = _polar(samples, c, d, e1, e2)
        far = r > 0.1 * max(float(r.max()), 1e-12)
        if far.sum() < COVER_BINS:
            continue
        bins = np.floor((th[far] + np.pi) / (2 * np.pi) * COVER_BINS).astype(np.int64) % COVER_BINS
        if len(np.unique(bins)) < COVER_BINS:                # partial revolution: not supported
            continue
        Nf, ph = _facets(m, c, d, e1, e2)
        if 0 < Nf < MIN_SEGS:                                # square / hexagonal bar: a prism, not a round part
            continue
        found.append(dict(c=c, d=d, N=Nf, ref=np.cos(ph) * e1 + np.sin(ph) * e2, rel=rel))
    return sorted(found, key=lambda g: g["rel"])[:3]


# ------------------------------------------------------------------------------------------------- profile
def _section(m, c, d, u):
    """Half-plane meridian section {c + x d + s u, s >= 0} -> list of (k, 2) chains of (x, s), closed flags."""
    w = np.cross(d, u)
    try:
        seg = trimesh.intersections.mesh_plane(m, w, c)
    except Exception:                                     # noqa: BLE001
        return [], []
    if seg is None or not len(seg):
        return [], []
    seg = np.asarray(seg, dtype=np.float64)
    X = seg - c
    S = np.stack([X @ d, X @ u], -1)                       # (k, 2, 2)
    s0, s1 = S[:, 0, 1], S[:, 1, 1]
    keep = (s0 >= 0) | (s1 >= 0)
    S, s0, s1 = S[keep], s0[keep], s1[keep]
    cross = (s0 < 0) ^ (s1 < 0)
    if cross.any():                                       # clip at the axis (s = 0)
        a, b = S[cross, 0], S[cross, 1]
        sa, sb = a[:, 1], b[:, 1]
        k = sa / (sa - sb)
        p = a + (b - a) * k[:, None]
        p[:, 1] = 0.0
        neg0 = sa < 0
        a[neg0] = p[neg0]
        b[~neg0] = p[~neg0]
        S[cross, 0], S[cross, 1] = a, b
    S[:, :, 1] = np.maximum(S[:, :, 1], 0.0)
    ln = np.linalg.norm(S[:, 1] - S[:, 0], axis=1)
    S = S[(ln > 1e-9) & ~((S[:, 0, 1] < 1e-7) & (S[:, 1, 1] < 1e-7))]   # drop points and segments on the axis
    if not len(S):
        return [], []
    key = np.round(S.reshape(-1, 2) / 1e-7).astype(np.int64)
    _, inv = np.unique(key, axis=0, return_inverse=True)
    inv = inv.reshape(-1, 2)
    pts = np.zeros((inv.max() + 1, 2))
    pts[inv.ravel()] = S.reshape(-1, 2)
    inv = inv[inv[:, 0] != inv[:, 1]]
    inv = np.unique(np.sort(inv, 1), axis=0)
    adj: dict = {}
    for e, (a, b) in enumerate(inv):
        adj.setdefault(int(a), []).append(e)
        adj.setdefault(int(b), []).append(e)
    used = np.zeros(len(inv), bool)

    def walk(start):
        path, cur = [start], start
        while True:
            nxt = [e for e in adj[cur] if not used[e]]
            if not nxt:
                return path
            e = nxt[0]
            used[e] = True
            a, b = inv[e]
            cur = int(b) if int(a) == cur else int(a)
            path.append(cur)
            if cur == start:
                return path

    chains, closed = [], []
    ends = [n for n, es in adj.items() if len(es) == 1]
    for n in ends + list(adj.keys()):
        if any(not used[e] for e in adj[n]):
            p = walk(n)
            if len(p) < 2:
                continue
            cl = p[0] == p[-1] and len(p) > 3
            chains.append(pts[p[:-1]] if cl else pts[p])
            closed.append(bool(cl))
    return chains, closed


def _prune(p, closed, eps):
    """Drop nodes within eps of the chord of their neighbours (Douglas-Peucker keeps such a node when two candidates
    are almost equally far from the first chord, e.g. a cut just before a cylinder's rim)."""
    p = [np.asarray(q, dtype=np.float64) for q in p]
    changed = True
    while changed and len(p) > (3 if closed else 2):
        changed = False
        n = len(p)
        for i in (range(n) if closed else range(1, n - 1)):
            a, b, q = p[i - 1], p[(i + 1) % n], p[i]
            ab = b - a
            L2 = float(ab @ ab)
            k = float((q - a) @ ab / L2) if L2 > 0 else 0.0
            if 0.0 <= k <= 1.0 and np.linalg.norm(a + k * ab - q) <= eps:
                del p[i]
                changed = True
                break
    return np.array(p)


def _simplify(chain, closed, tol):
    if closed:
        ring = np.vstack([chain, chain[:1]])
        sp = np.asarray(LineString(ring).simplify(tol, preserve_topology=False).coords)[:-1]
        if len(sp) < 3:
            return None
        sp = _prune(sp, True, 0.1 * tol)
        return sp if len(sp) >= 3 else None
    return _prune(np.asarray(LineString(chain).simplify(tol, preserve_topology=False).coords), False, 0.1 * tol)


def _tidy(chain, closed):
    """Rounded to the emitted precision (0.1 mm); no repeated points, no two consecutive axis points."""
    p = np.round(np.asarray(chain, dtype=np.float64), 4)
    p[:, 1] = np.maximum(p[:, 1], 0.0)
    out = []
    for q in p:
        if out and np.all(q == out[-1]):
            continue
        if out and q[1] == 0 and out[-1][1] == 0:
            continue
        out.append(q)
    if closed:
        while len(out) > 1 and (np.all(out[0] == out[-1]) or (out[0][1] == 0 and out[-1][1] == 0)):
            out.pop()
        if len(out) < 3:
            return None
    elif len(out) < 2:
        return None
    return np.array(out)


def _status(chain, closed):
    n, st = len(chain), []
    for i in range(n):
        if not closed and (i == 0 or i == n - 1):
            st.append(0)
            continue
        a = chain[i] - chain[i - 1]
        b = chain[(i + 1) % n] - chain[i]
        cosang = float(a @ b / max(np.linalg.norm(a) * np.linalg.norm(b), 1e-300))
        st.append(0 if cosang < np.cos(np.radians(CORNER_DEG)) else 1)
    return st


def _segs_for(rmax, tol, min_segs=MIN_SEGS):
    x = CHORD_K * tol / max(rmax, 1e-12)
    if x >= 1.0:
        return int(min_segs)
    n = int(np.ceil(np.pi / np.arccos(1.0 - x)))
    n = int(np.ceil(n / 4.0) * 4)
    return int(np.clip(n, min_segs, MAX_SEGS))


def lathe_mesh(data: dict) -> trimesh.Trimesh:
    """Triangle mesh of a lathe fit exactly as GDL draws it with RESOL segs (first vertex at data['ref'])."""
    o, a, u, n = (np.asarray(data["origin"], dtype=np.float64), np.asarray(data["axis"], dtype=np.float64),
                  np.asarray(data["ref"], dtype=np.float64), int(data["segs"]))
    w = np.cross(a, u)
    ang = 2 * np.pi * np.arange(n) / n
    D = np.cos(ang)[:, None] * u + np.sin(ang)[:, None] * w
    V, F, nv = [], [], 0
    k0 = np.arange(n)
    k1 = np.roll(k0, -1)
    for pts, closed in zip(data["chains"], data["closed"]):
        idx = []
        for x, r in pts:
            if r <= 0:
                V.append((o + x * a)[None])
                idx.append(np.full(n, nv))
                nv += 1
            else:
                V.append(o + x * a + r * D)
                idx.append(nv + k0)
                nv += n
        if closed:
            idx.append(idx[0])
        for i0, i1 in zip(idx[:-1], idx[1:]):
            F.append(np.c_[i0[k0], i0[k1], i1[k1]])
            F.append(np.c_[i0[k0], i1[k1], i1[k0]])
    V = np.vstack(V)
    F = np.vstack(F)
    F = F[(F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 2] != F[:, 0])]
    m = trimesh.Trimesh(V, F, process=False)
    try:
        m.fix_normals()
    except Exception:                                     # noqa: BLE001
        pass
    return m


def _profile_dev(samples, c, d, e1, e2, chains, closed, k_r):
    """98th percentile distance of the surface samples' (x, r) from the profile chains (radii / k_r)."""
    t, r, _ = _polar(samples, c, d, e1, e2)
    lines = []
    for ch, cl in zip(chains, closed):
        q = np.c_[ch[:, 0], ch[:, 1] / k_r]
        lines.append(np.vstack([q, q[:1]]) if cl else q)
    g = MultiLineString([LineString(q) for q in lines])
    dist = shapely.distance(shapely.points(np.c_[t, r]), g)
    return float(np.percentile(dist, 98))


def candidates(m: trimesh.Trimesh, axes: list[dict], samples: np.ndarray, tol: float,
               min_segs: int = MEDIUM_MIN_SEGS) -> list[dict]:
    """Lathe candidates (dict(kind, mesh, bytes, data)) for one tolerance (m). min_segs: fewest circle segments
    (Simple level: MIN_SEGS)."""
    out = []
    for g in axes:
        c, d, Nf = g["c"], g["d"], g["N"]
        e1, e2 = _basis(d)
        ref = g["ref"]
        rot = 1e-3 if Nf else 0.1234                     # faceted: just off a vertex meridian (circumradius)
        w0 = np.cross(d, ref)
        u_sec = np.cos(rot) * ref + np.sin(rot) * w0
        chains, closed = _section(m, c, d, u_sec)
        if not chains or len(chains) > MAX_CHAINS:
            continue
        simp, cls = [], []
        for ch, cl in zip(chains, closed):
            sp = _simplify(ch, cl, PROFILE_K * tol)
            if sp is not None and len(sp) >= 2:
                simp.append(sp)
                cls.append(cl)
        if not simp:
            continue
        rmax = max(float(ch[:, 1].max()) for ch in simp)
        if rmax <= 1e-6:
            continue
        n_tol = _segs_for(rmax, tol, min_segs)
        if Nf >= MIN_SEGS and Nf <= MAX_SEGS and Nf <= n_tol:
            n, k_r, u = Nf, 1.0, ref                     # the mesh's own facets, same phase: exact
        else:
            n = n_tol
            k_true = (1 + np.cos(np.pi / Nf)) / 2 if Nf else 1.0
            k_r = k_true * 2.0 / (1.0 + np.cos(np.pi / n))
            u = None
        scaled = [np.c_[ch[:, 0], ch[:, 1] * k_r] for ch in simp]
        try:
            if _profile_dev(samples, c, d, e1, e2, scaled, cls, k_r) > tol:
                continue
        except Exception:                                 # noqa: BLE001
            continue
        cand = _build(c, d, u, n, scaled, cls, tol)
        if cand is not None:
            out.append(cand)
    return sorted(out, key=lambda x: x["bytes"])


def _build(c, d, u, n, chains, closed, tol):
    """Classify + build one candidate. u None -> the writer's natural reference direction (no extra rotation)."""
    kind = "revolve"
    eps = 0.25 * tol
    h = r1 = r2 = None
    if len(chains) == 1 and not closed[0]:
        p = chains[0]
        if p[0][0] > p[-1][0]:
            p = p[::-1]
        if p[0][1] < 1e-9 and p[-1][1] < 1e-9:
            if len(p) == 4 and abs(p[1][0] - p[0][0]) <= eps and abs(p[3][0] - p[2][0]) <= eps:
                h, r1, r2 = p[3][0] - p[0][0], p[1][1], p[2][1]
                kind = "cylinder" if abs(r1 - r2) <= max(0.1 * tol, 0.01 * max(r1, r2)) else "cone"
            elif len(p) == 3 and abs(p[1][0] - p[0][0]) <= eps:
                h, r1, r2, kind = p[2][0] - p[0][0], p[1][1], 0.0, "cone"
            elif len(p) == 3 and abs(p[2][0] - p[1][0]) <= eps:
                h, r1, r2, kind = p[2][0] - p[0][0], 0.0, p[1][1], "cone"
    if kind != "revolve":
        x0 = p[0][0]
        if kind == "cylinder":
            r1 = r2 = round((r1 + r2) / 2, 4)
        if r2 > r1:                                       # CONE: the wide end at the origin
            d = -d
            x0 = p[-1][0]
            r1, r2 = r2, r1
            x0 = -x0
        h, r1, r2 = round(float(h), 4), round(float(r1), 4), round(float(r2), 4)
        if h <= 0 or r1 <= 0:
            return None
        chains = [np.array([[0, 0], [0, r1], [h, r2], [h, 0]]) if r2 > 0 else np.array([[0, 0], [0, r1], [h, 0]])]
        closed = [False]
        x_min = x0
    else:
        x_min = min(float(ch[:, 0].min()) for ch in chains)
    revolve = kind == "revolve"
    origin = np.round(c + x_min * d, 4)
    if u is None:
        u = gdl.lathe_natural_ref(d, revolve)
    else:
        u = _unit(u - (u @ d) * d)
    data = dict(origin=origin, axis=d, ref=u, segs=int(n))
    if revolve:
        cs, cl = [], []
        for ch, c_ in zip(chains, closed):
            t = _tidy(np.c_[ch[:, 0] - x_min, ch[:, 1]], c_)
            if t is not None:
                cs.append(t)
                cl.append(c_)
        if not cs:
            return None
        data.update(chains=cs, closed=cl, status=[_status(ch, c_) for ch, c_ in zip(cs, cl)])
    else:
        data.update(chains=chains, closed=closed, status=[[0] * len(chains[0])], h=h, r1=r1, r2=r2)
        if kind == "cylinder":
            data["r"] = r1
    try:
        mesh = lathe_mesh(data)
    except Exception:                                     # noqa: BLE001
        return None
    if not len(mesh.faces):
        return None
    lines = [f"RESOL {n}"] + gdl.gdl_lathe(kind, data)
    return dict(kind=kind, mesh=mesh, bytes=len("\n".join(lines)) + 1, data=data)


def translate(data: dict, delta) -> dict:
    out = dict(data)
    out["origin"] = np.asarray(data["origin"], dtype=np.float64) + np.asarray(delta, dtype=np.float64)
    return out
