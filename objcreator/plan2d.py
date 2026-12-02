"""Hidden-line top-view bake from the ORIGINAL parts.

Pipeline (both qualities):
  1. weld all parts by position -> global faces + edge table
  2. z-buffer from above with a triangle id per pixel
  3. OUTLINE = closed loops traced from the coverage mask (outer silhouettes and holes), plus even-odd FILL regions
  4. INNER lines = vector hidden-line: boundary edges, silhouette edges (top / bottom facing), crease edges
     (dihedral > crease_deg), part boundaries; each edge sampled against the z-buffer, visible pieces merged into
     polylines (shapely linemerge), those on the outline removed, then simplified.
`full` = fine raster (<= ~0.7 mm), crease 30 deg, simplification 0.2 mm (like Archicad's native Rhino import);
`compressed` = plan_res_mm raster, crease 40 deg, simplification ~1.2 px, short bits dropped."""
from __future__ import annotations

import numpy as np
import shapely
from shapely.geometry import LineString, Polygon
from shapely.ops import linemerge

from .model import Asset, Plan2D, Settings

SIGMA_PX = 1.0          # mask blur before contouring (pixels)
FULL_MAX_PX = 2500      # full: longest plan side in pixels
FULL_MIN_RES = 0.0005   # m
FULL_SIMPLIFY = 0.0002  # m
FULL_CREASE = 30.0
COMP_CREASE = 40.0
POINT_CAP = {"full": 40000, "compressed": 6000}
Z_BAND = 0.05           # m, inner lines are kept per height band (overhead-line switch in GDL)


def _check(cancel):
    if cancel is not None and cancel():
        from .simplify import Cancelled
        raise Cancelled()


def _weld_all(parts):
    from .gdl import weld
    Vs, Fs, pid, off = [], [], [], 0
    for i, p in enumerate(parts):
        Vs.append(np.asarray(p.vertices, float))
        Fs.append(np.asarray(p.faces, np.int64) + off)
        pid.append(np.full(len(p.faces), i))
        off += len(p.vertices)
    V, F, keep = weld(np.vstack(Vs), np.vstack(Fs))
    return V, F, np.concatenate(pid)[keep]


def _zbuffer(V, F, lo, res, W, H, progress, cancel):
    zb = np.full((H, W), -np.inf)
    ib = np.full((H, W), -1, np.int32)
    T = V[F]
    xy_all = (T[:, :, :2] - lo[:2]) / res + 1
    n = len(F)
    for k in range(n):
        if k % 2000 == 0:
            _check(cancel)
            if progress:
                progress(k / n, "plan")
        xy, z = xy_all[k], T[k, :, 2]
        x0, y0 = np.maximum(np.floor(xy.min(0)).astype(int), 0)
        x1, y1 = np.minimum(np.ceil(xy.max(0)).astype(int), [W - 1, H - 1])
        if x1 < x0 or y1 < y0:
            continue
        X, Y = np.meshgrid(np.arange(x0, x1 + 1) + .5, np.arange(y0, y1 + 1) + .5)
        (ax, ay), (bx, by), (cx, cy) = xy
        den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        if abs(den) < 1e-12:
            continue
        w0 = ((by - cy) * (X - cx) + (cx - bx) * (Y - cy)) / den
        w1 = ((cy - ay) * (X - cx) + (ax - cx) * (Y - cy)) / den
        m = (w0 >= -1e-6) & (w1 >= -1e-6) & (1 - w0 - w1 >= -1e-6)
        zz = w0 * z[0] + w1 * z[1] + (1 - w0 - w1) * z[2]
        sub = zb[y0:y1 + 1, x0:x1 + 1]
        up = m & (zz > sub)
        sub[up] = zz[up]
        ib[y0:y1 + 1, x0:x1 + 1][up] = k
    return zb, ib


def _outline(mask, lo, res, smooth, simp, min_area):
    """Closed loops of the coverage mask (outer + holes) -> (rings, fills). Metres."""
    import contourpy
    from scipy.ndimage import gaussian_filter
    H, W = mask.shape
    ys, xs = np.nonzero(mask)
    if not len(xs):
        return [], []
    pad = 4
    y0, y1 = max(ys.min() - pad, 0), min(ys.max() + pad + 1, H)
    x0, x1 = max(xs.min() - pad, 0), min(xs.max() + pad + 1, W)
    z = gaussian_filter(mask[y0:y1, x0:x1].astype(float), SIGMA_PX)
    region = None
    for ln in contourpy.contour_generator(z=z).lines(0.5):
        if len(ln) < 4:
            continue
        pts = (ln + [x0, y0]) * res + lo[:2] - res            # pixel -> model (m)
        pg = Polygon(pts).buffer(0)
        if pg.is_empty or pg.area < min_area * 0.2:
            continue
        region = pg if region is None else region.symmetric_difference(pg)   # even-odd: holes fall out
    if region is None or region.is_empty:
        return [], []
    if smooth > 0:
        region = region.buffer(smooth, join_style=1).buffer(-smooth, join_style=1)
    region = region.simplify(simp)
    rings, fills = [], []
    for g in ([region] if region.geom_type == "Polygon" else getattr(region, "geoms", [])):
        if g.geom_type != "Polygon" or g.area < min_area:
            continue
        ext = np.array(g.exterior.coords)[:-1]
        holes = [np.array(h.coords)[:-1] for h in g.interiors if Polygon(h).area >= min_area * 0.5]
        rings.append(ext)
        rings.extend(holes)
        fills.append([ext] + holes)
    return rings, fills


def _edge_table(V, F, part, crease_deg):
    """Candidate hidden-line edges: (a, b, fa, fb) vertex ids + the two adjacent faces (fb = -1 for boundary)."""
    n = len(F)
    T = V[F]
    nr = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    nl = np.linalg.norm(nr, axis=1)
    nr = nr / np.maximum(nl, 1e-300)[:, None]
    E = np.stack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]], 1).reshape(-1, 2)
    Es = np.sort(E, 1)
    uq, inv, cnt = np.unique(Es, axis=0, return_inverse=True, return_counts=True)
    inv = inv.reshape(-1)
    face_of = np.repeat(np.arange(n), 3)
    order = np.argsort(inv, kind="stable")
    starts = np.r_[0, np.cumsum(cnt)[:-1]]
    ea, eb = [], []
    # boundary / non-manifold
    c1 = np.flatnonzero(cnt == 1)
    ea.append(uq[c1]); eb.append(np.c_[face_of[order[starts[c1]]], np.full(len(c1), -1)])
    cm = np.flatnonzero(cnt > 2)
    ea.append(uq[cm]); eb.append(np.c_[face_of[order[starts[cm]]], np.full(len(cm), -1)])
    c2 = np.flatnonzero(cnt == 2)
    f1, f2 = face_of[order[starts[c2]]], face_of[order[starts[c2] + 1]]
    cosang = np.einsum("ij,ij->i", nr[f1], nr[f2])
    crease = cosang < np.cos(np.radians(crease_deg))
    nz1, nz2 = nr[f1, 2], nr[f2, 2]
    sil = (nz1 * nz2) < -1e-12                                    # one face up, one down: top-view silhouette
    pb = part[f1] != part[f2]                                     # part boundary: only where it is a real edge
    sel = crease | sil | (pb & (cosang < 0.999))
    ea.append(uq[c2[sel]]); eb.append(np.c_[f1[sel], f2[sel]])
    return np.vstack(ea), np.vstack(eb)


def _visible_segments(V, E, FF, zb, ib, lo, res, tol_z):
    """Sample every candidate edge against the z-buffer; return visible sub-segments (P0, P1) (n,3)."""
    H, W = zb.shape
    A, B = V[E[:, 0]], V[E[:, 1]]
    L = np.linalg.norm((B - A)[:, :2], axis=1)
    k = np.clip(np.ceil(L / res).astype(int), 1, 48)
    ei = np.repeat(np.arange(len(E)), k)
    j = np.arange(k.sum()) - np.repeat(np.cumsum(k) - k, k)
    t0 = j / k[ei]
    t1 = (j + 1) / k[ei]
    tm = (t0 + t1) / 2
    M = A[ei] + (B - A)[ei] * tm[:, None]
    px = np.clip(np.floor((M[:, 0] - lo[0]) / res).astype(int) + 1, 1, W - 2)
    py = np.clip(np.floor((M[:, 1] - lo[1]) / res).astype(int) + 1, 1, H - 2)
    fa, fb = FF[ei, 0], FF[ei, 1]
    vis = np.zeros(len(ei), bool)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            idn = ib[py + dy, px + dx]
            zn = zb[py + dy, px + dx]
            vis |= (idn == fa) | ((idn == fb) & (fb >= 0)) | (np.abs(zn - M[:, 2]) <= tol_z)
    # drop samples that fall on empty pixels
    vis &= ib[py, px] >= 0
    ei, t0, t1 = ei[vis], t0[vis], t1[vis]
    P0 = A[ei] + (B - A)[ei] * t0[:, None]
    P1 = A[ei] + (B - A)[ei] * t1[:, None]
    return P0, P1


def _merge_lines(P0, P1):
    """Segments -> merged polylines (list of (n,2) arrays). Collinear sub-segments of one edge become one piece."""
    if not len(P0):
        return []
    # round so shared endpoints coincide exactly
    a, b = np.round(P0[:, :2], 7), np.round(P1[:, :2], 7)
    ok = np.any(a != b, axis=1)
    a, b = a[ok], b[ok]
    lines = shapely.linestrings(np.stack([a, b], 1))
    merged = linemerge(shapely.multilinestrings(lines)) if len(lines) > 1 else lines[0]
    return [merged] if merged.geom_type == "LineString" else list(merged.geoms)


def _finish(lines, outline_rings, res, simp, min_len, zb, lo, cap, W, H):
    """Remove lines lying on the outline, simplify, drop short; returns (polylines, closed, z)."""
    if outline_rings and lines:
        ring_union = shapely.multilinestrings([shapely.linearrings(r) for r in outline_rings if len(r) > 2])
        buf = ring_union.buffer(1.3 * res)
        mls = shapely.multilinestrings(lines)
        diff = mls.difference(buf)
        lines = [] if diff.is_empty else ([diff] if diff.geom_type == "LineString" else list(diff.geoms))
        if len(lines) > 1:
            m2 = linemerge(shapely.multilinestrings(lines))
            lines = [m2] if m2.geom_type == "LineString" else list(m2.geoms)
    tol = simp
    for _ in range(8):
        out = []
        for ln in lines:
            if ln.length < min_len:
                continue
            s = ln.simplify(tol) if tol > 0 else ln
            c = np.array(s.coords)
            if len(c) >= 2:
                out.append(c)
        if sum(len(c) for c in out) <= cap or tol <= 0:
            break
        tol = max(tol, res) * 1.5
        min_len = max(min_len, tol * 4)
    polys, closed, zs = [], [], []
    for c in out:
        is_c = len(c) >= 4 and np.allclose(c[0], c[-1])
        pts = c[:-1] if is_c else c
        if len(pts) < 2 or (is_c and len(pts) < 3):
            continue
        mid = pts[len(pts) // 2]
        px = int(np.clip(np.floor((mid[0] - lo[0]) / res) + 1, 0, W - 1))
        py = int(np.clip(np.floor((mid[1] - lo[1]) / res) + 1, 0, H - 1))
        z = zb[py, px]
        polys.append(pts)
        closed.append(bool(is_c))
        zs.append(float(z) if np.isfinite(z) else 0.0)
    return polys, closed, zs


def bake_plan(asset: Asset, s: Settings, progress=None, cancel=None) -> Plan2D:
    # same junk rule as the optimiser: tiny (< min_part_mm) or zero-area parts never reach the plan
    parts = [p.mesh for p in asset.parts if len(p.mesh.faces) and float(p.mesh.area) > 1e-8
             and float(max(p.mesh.extents)) * 1000.0 >= s.min_part_mm] \
        or [p.mesh for p in asset.parts if len(p.mesh.faces)]
    if not parts:
        return Plan2D(outline=[], inner=[])
    full = getattr(s, "plan_quality", "full") == "full"
    V, F, part = _weld_all(parts)
    if not len(F):
        return Plan2D(outline=[], inner=[])
    lo, hi = V.min(0), V.max(0)
    span = float(max(hi[0] - lo[0], hi[1] - lo[1], 1e-3))
    if full:
        res = max(FULL_MIN_RES, span / FULL_MAX_PX)
        simp, smooth, crease, min_len, min_out = FULL_SIMPLIFY, 0.0, FULL_CREASE, 0.0015, 2e-6
    else:
        res = max(float(s.plan_res_mm), 0.2) / 1000.0
        simp, smooth, crease, min_len, min_out = res * 1.2, 0.001, COMP_CREASE, 0.008, 4e-5
    W, H = int(np.ceil((hi[0] - lo[0]) / res)) + 3, int(np.ceil((hi[1] - lo[1]) / res)) + 3
    zb, ib = _zbuffer(V, F, lo, res, W, H, lambda f, m: progress and progress(0.75 * f, m), cancel)
    _check(cancel)
    rings, fills = _outline(ib >= 0, lo, res, smooth, simp, min_out)
    if progress:
        progress(0.8, "plan")
    polys, closed, zs = [], [], []
    if True:
        E, FF = _edge_table(V, F, part, crease)
        _check(cancel)
        if len(E):
            P0, P1 = _visible_segments(V, E, FF, zb, ib, lo, res, 2.0 * res)
            _check(cancel)
            lines = _merge_lines(P0, P1)
            polys, closed, zs = _finish(lines, rings, res, simp, min_len, zb, lo, POINT_CAP[
                "full" if full else "compressed"], W, H)
    if progress:
        progress(1.0, "plan")
    npts = sum(len(r) for r in rings) + sum(len(p) for p in polys)
    return Plan2D(outline=rings, inner=polys, inner_closed=closed, inner_z=zs, fills=fills,
                  res_mm=res * 1000, quality="full" if full else "compressed", n_points=int(npts))
