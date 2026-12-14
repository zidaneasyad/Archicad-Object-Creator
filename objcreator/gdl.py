"""GDL library-part writer (AC30 XML). Ported from prototype/hybrid.py + prototype/bathroom_build.py.

Levels of detail (library_xml with a LodFits): one 3D script, three subroutines (100 Detailed, 200 Medium,
300 Simple) chosen by iDetLevel3D (0 Auto by GLOB_SCALE, 1 Detailed, 2 Medium, 3 Simple, 4 Block).
bFaithful2D forces Detailed whenever the 3D script is evaluated for a 2D projection:
GLOB_CONTEXT 2 (floor plan / PROJECT2), 4 (section/elevation), 7 (detail), 22 / 24 (plan / section edit feedback).
The 3D window (3) and everything else follow iDetLevel3D. 2D script: bFaithful2D and not bProject2D -> baked
hidden-line plan of the ORIGINAL parts; otherwise PROJECT2 (which, with bFaithful2D, projects Detailed)."""
from __future__ import annotations

import re
import uuid

import numpy as np

from .model import Asset, Fit, LodFits, MaterialSpec, Plan2D, Settings, TextureRef

CHUNK = 30000          # faces per BODY (Archicad drops huge bodies)
MAX_TRANSPARENCY = 0.9  # Rhino legacy transparency can be 1.0 -> fully invisible in GDL
FAITHFUL_CONTEXTS = (2, 4, 7, 22, 24)   # GLOB_CONTEXT values that get Detailed geometry when bFaithful2D
LOD_NAMES = {0: "Auto (by scale)", 1: "Detailed", 2: "Medium", 3: "Simple", 4: "Block"}
LATHE_KINDS = ("cylinder", "cone", "revolve")   # native GDL bodies of surfaces of revolution (lathe.py)


def f(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".") if abs(v) > 5e-5 else "0"


def wrap(script: str, limit: int = 200) -> str:
    """Wrap lines longer than `limit` after a comma."""
    out = []
    for line in script.split("\n"):
        while len(line) > limit:
            cut = line.rfind(",", 0, limit)
            if cut <= 0:
                cut = line.rfind(" ", 0, limit)
                if cut <= 0:
                    break
                out.append(line[:cut]); line = "    " + line[cut + 1:].lstrip()
                continue
            out.append(line[:cut + 1]); line = "    " + line[cut + 1:].lstrip()
        out.append(line)
    return "\n".join(out)


def _cd(t: str) -> str:
    return f"<![CDATA[{t}]]>"


def _param(tag, name, desc, val) -> str:
    return f'<{tag} Name="{name}"><Description>{_cd(chr(34) + desc + chr(34))}</Description><Value>{val}</Value></{tag}>'


def _sect(tag, body) -> str:
    return f'<{tag} SectVersion="20" SectionFlags="0" SubIdent="0">{_cd(body)}</{tag}>'


def _clean(text: str, n: int = 48) -> str:
    """Safe single-line ASCII text for GDL comments / descriptions."""
    t = re.sub(r"[^A-Za-z0-9 _.\-]", "_", str(text).encode("ascii", "replace").decode())
    return t[:n]


def _all_fits(fits) -> list[Fit]:
    if isinstance(fits, LodFits):
        return list(fits.detailed) + list(fits.medium) + list(fits.simple)
    return list(fits)


def textured_materials(asset: Asset, fits, s: Settings) -> dict[int, TextureRef]:
    """Material index -> TextureRef for materials that really get a DEFINE TEXTURE (faithful fit with UV present).
    `fits`: list[Fit] or LodFits (only its Detailed level carries uv)."""
    if not s.keep_textures:
        return {}
    out: dict[int, TextureRef] = {}
    for ft in _all_fits(fits):
        if ft.kind != "faithful":
            continue
        mi = ft.material
        if mi in out or not (0 <= mi < len(asset.materials)):
            continue
        spec = asset.materials[mi]
        if spec.texture is not None and ft.data.get("uv") is not None:
            out[mi] = spec.texture
    return out


# ---------------------------------------------------------------- body writers
def gdl_prism(d: dict) -> list[str]:
    k, L, out = d["axis"], d["hi"] - d["lo"], []
    for pts in d["polys"]:
        pts = np.asarray(pts)
        if k == 2:
            pre, loc, nd = [f"ADDz {f(d['lo'])}"], pts, 1
        elif k == 0:
            pre, loc, nd = [f"ADDx {f(d['lo'])}", "ROTy 90"], np.c_[-pts[:, 1], pts[:, 0]], 2
        else:
            pre, loc, nd = [f"ADDy {f(d['lo'])}", "ROTx -90"], np.c_[pts[:, 0], -pts[:, 1]], 2
        n = len(loc)
        st = []
        for i in range(n):                       # smooth vertex -> hides the vertical edge
            a, b = loc[i] - loc[i - 1], loc[(i + 1) % n] - loc[i]
            ang = np.degrees(np.arccos(np.clip(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12), -1, 1)))
            st.append(11 if ang < 25 else 15)
        body = ", ".join(f"{f(x)}, {f(y)}, {s}" for (x, y), s in zip(loc, st))
        out += pre + [f"PRISM_ {n}, {f(L)}, {body}", f"DEL {nd}"]
    return out


def gdl_box(d: dict) -> list[str]:
    (x0, y0, z0), (x1, y1, z1) = d["bounds"]
    return [f"ADD {f(x0)}, {f(y0)}, {f(z0)}", f"BLOCK {f(x1 - x0)}, {f(y1 - y0)}, {f(z1 - z0)}", "DEL 1"]


# Lathe bodies (simplify / lathe.py kinds "cylinder", "cone", "revolve"). GDL (Graphisoft GDL Reference Guide):
#   CYLIND h, r                       right cylinder on the local z axis, base circle at z = 0, capped
#   CONE h, r1, r2, alpha1, alpha2    frustum on the local z axis, r1 at z = 0, r2 at z = h; alpha = end-plane angle
#                                     to the axis (90 = square ends), 0 < alpha < 180
#   REVOLVE n, alpha, mask, x1, y1, s1, ..., xn, yn, sn
#                                     polyline in the local x-y plane (y >= 0, no two consecutive y = 0) rotated
#                                     alpha deg around the local x axis; mask 0 = no closing discs (the profile itself
#                                     runs to the axis where the part is capped), smooth meridians; s = 0 the
#                                     latitudinal arc of the node is visible, 1 it only shows as contour (smooth)
#   RESOL n                           circles -> regular n-gons (set by _body before each lathe fit)
# Frame: ADD origin, then ROTz phi, ROTy theta, ROTz psi (ZYZ Euler) so local z = axis and local x (CYLIND / CONE) or
# local y (REVOLVE, after an extra ROTy -90 that turns local x onto local z) = data["ref"], the direction of the first
# circle vertex. With data["ref"] = lathe_natural_ref(axis) psi is 0 and not written.
def _rz(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def _ry(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])


def _axis_angles(axis) -> tuple[float, float]:
    d = np.asarray(axis, dtype=np.float64)
    d = d / np.linalg.norm(d)
    th = float(np.arccos(np.clip(d[2], -1.0, 1.0)))
    ph = float(np.arctan2(d[1], d[0])) if np.hypot(d[0], d[1]) > 1e-12 else 0.0
    return ph, th


def lathe_natural_ref(axis, revolve: bool) -> np.ndarray:
    """First-vertex direction of a lathe body written without the third rotation (psi = 0)."""
    ph, th = _axis_angles(axis)
    R = _rz(ph) @ _ry(th)
    return R[:, 1] if revolve else R[:, 0]


def lathe_frame(origin, axis, ref, revolve: bool) -> tuple[list[str], int]:
    """ADD / ROT lines putting local z on `axis` and the first circle vertex on `ref` -> (lines, DEL count)."""
    d = np.asarray(axis, dtype=np.float64)
    d = d / np.linalg.norm(d)
    ph, th = _axis_angles(d)
    R0 = _rz(ph) @ _ry(th)
    u = np.asarray(ref, dtype=np.float64)
    loc = R0.T @ u                                  # in the (ROTz phi, ROTy theta) frame: lies in its x-y plane
    psi = float(np.arctan2(loc[1], loc[0]))
    if revolve:
        psi -= np.pi / 2                            # REVOLVE: first vertex on local y
    psi = (psi + np.pi) % (2 * np.pi) - np.pi
    rots = [("ROTz", np.degrees(ph)), ("ROTy", np.degrees(th)), ("ROTz", np.degrees(psi))]
    if revolve:
        rots.append(("ROTy", -90.0))
    out = [f"ADD {f(origin[0])}, {f(origin[1])}, {f(origin[2])}"]
    keep = []
    for cmd, deg in rots:
        if abs(deg) <= 5e-5 or abs(abs(deg) - 360.0) <= 5e-5:
            continue
        if keep and keep[-1][0] == cmd:             # ROTy theta, ROTy -90 -> one rotation
            deg += keep.pop()[1]
            if abs(deg) <= 5e-5 or abs(abs(deg) - 360.0) <= 5e-5:
                continue
        keep.append((cmd, deg))
    out += [f"{cmd} {f(deg)}" for cmd, deg in keep]
    return out, len(out)


def gdl_lathe(kind: str, d: dict) -> list[str]:
    """CYLIND / CONE / REVOLVE in the fit's frame (RESOL d["segs"] is written by _body)."""
    pre, nd = lathe_frame(d["origin"], d["axis"], d["ref"], kind == "revolve")
    if kind == "cylinder":
        body = [f"CYLIND {f(d['h'])}, {f(d['r'])}"]
    elif kind == "cone":
        body = [f"CONE {f(d['h'])}, {f(d['r1'])}, {f(d['r2'])}, 90, 90"]
    else:
        body = []
        for pts, closed, st in zip(d["chains"], d["closed"], d["status"]):
            pts, st = list(np.asarray(pts)), list(st)
            if closed:                              # closed profile: repeat the first node
                pts.append(pts[0])
                st.append(st[0])
            body.append(f"REVOLVE {len(pts)}, 360, 0, " + ", ".join(f"{f(x)}, {f(y)}, {s}" for (x, y), s in zip(pts, st)))
    return pre + body + [f"DEL {nd}"]


def _f5(v: float) -> str:
    return f"{v:.5f}".rstrip("0").rstrip(".") if abs(v) > 5e-6 else "0"


def weld(V, F, tol: float = 1e-6):
    """Weld vertices by POSITION (UV seams, normal splits, part borders) -> (Vw, Fw, keep). keep = mask of input faces
    that survive (faces whose corners collapse onto each other are dropped)."""
    V, F = np.asarray(V, dtype=np.float64), np.asarray(F, dtype=np.int64)
    if len(V) == 0:
        return V.reshape(0, 3), F.reshape(0, 3), np.zeros(len(F), bool)
    key = np.round(V / tol).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    Fw = inv.reshape(-1)[F]
    keep = (Fw[:, 0] != Fw[:, 1]) & (Fw[:, 1] != Fw[:, 2]) & (Fw[:, 2] != Fw[:, 0])
    return V[first], Fw[keep], keep


def uv_affine(P, UVc):
    """Per triangle: P (n,3,3) corners, UVc (n,3,2) corner uv. Returns (Xp1, Yp1, nrm, ok): in-plane vectors with
    P - P0 = du * Xp1 + dv * Yp1 (surface metres per unit u / v), unit normal, and a validity mask."""
    e1, e2 = P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]
    n = np.cross(e1, e2)
    nl = np.linalg.norm(n, axis=1)
    nrm = n / np.maximum(nl, 1e-300)[:, None]
    d1, d2 = UVc[:, 1] - UVc[:, 0], UVc[:, 2] - UVc[:, 0]
    det = d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1]
    sd = np.where(np.abs(det) > 1e-300, det, 1.0)
    Xp1 = (e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) / sd[:, None]
    Yp1 = (e2 * d1[:, 0:1] - e1 * d2[:, 0:1]) / sd[:, None]
    ok = (nl > 1e-14) & (np.abs(det) > 1e-12) & np.isfinite(Xp1).all(1) & np.isfinite(Yp1).all(1)
    return Xp1, Yp1, nrm, ok


TEX_SIZE_PCT = 99.5     # texture size = this percentile of the per-triangle stretch (rest are clamped) ...
TEX_SIZE_MEDIAN_K = 3.0  # ... but at most this x the median stretch


def texture_size(meshes_uv) -> tuple[float, float]:
    """Texture tile size (W, H) in metres for one textured material: large enough that the in-plane frame axes of
    (almost) every triangle are <= 1 long, so each can be made a UNIT vector by adding a normal component."""
    sx, sy = [], []
    for V, F, uv in meshes_uv:
        V, F, uv = np.asarray(V), np.asarray(F), np.asarray(uv)
        if not len(F):
            continue
        Xp1, Yp1, _, ok = uv_affine(V[F], uv[F])
        sx.append(np.linalg.norm(Xp1[ok], axis=1))
        sy.append(np.linalg.norm(Yp1[ok], axis=1))
    sx = np.concatenate(sx) if sx else np.zeros(0)
    sy = np.concatenate(sy) if sy else np.zeros(0)
    # robust: decimated meshes have a few sliver-uv faces with huge stretch; they would inflate W and leave every
    # other frame almost parallel to the normal (poorly conditioned), so cap at TEX_SIZE_MEDIAN_K x median
    W = float(min(np.percentile(sx, TEX_SIZE_PCT), TEX_SIZE_MEDIAN_K * np.median(sx))) * 1.001 if len(sx) else 1.0
    H = float(min(np.percentile(sy, TEX_SIZE_PCT), TEX_SIZE_MEDIAN_K * np.median(sy))) * 1.001 if len(sy) else 1.0
    return max(W, 1e-3), max(H, 1e-3)


def texture_frames(P, UVc, W: float, H: float):
    """Archicad PGON{2} planar texture frame (wrap 6) per triangle -> (O, X, Y, Z), each (n,3).
    Archicad reads O as a point and X, Y, Z as DIRECTIONS, normalises them, and maps a point by solving
    P - O = a X + b Y + c Z (oblique basis), texel = (a / W, b / H) with v = 0 at the image bottom
    (verified against the OC_UVCalib_v3 screenshot, tests/out/tex_calib_hypotheses.png). With Z = face normal the
    in-plane parts of X, Y alone fix (a, b), so unit X = Xp + alpha n reproduces ANY affine uv map exactly,
    provided |Xp| <= 1 (texture_size picks W, H for that). Degenerate uv -> centroid colour; overlong axes clamped."""
    O, Xp, Yp, Z = frame_parts(P, UVc, W, H)
    ax = np.sqrt(np.clip(1.0 - (Xp * Xp).sum(1), 0, 1))[:, None]
    ay = np.sqrt(np.clip(1.0 - (Yp * Yp).sum(1), 0, 1))[:, None]
    return O, Xp + ax * Z, Yp + ay * Z, Z


def frame_parts(P, UVc, W: float, H: float):
    """Scale-independent parts of the PGON{2} frame -> (O, Xp, Yp, Z): O origin, Xp / Yp in-plane texture axes (already
    divided by W, H, |.| <= 0.999), Z unit face normal signed so (Xp, Yp, Z) is right-handed. The 3D script rebuilds the
    unit X, Y, Z from these at run time (subroutine FRAME_SUB), so the texture follows a per-axis resize (MUL)."""
    Xp1, Yp1, nrm, ok = uv_affine(P, UVc)
    Xp, Yp = Xp1 / W, Yp1 / H
    e1 = P[:, 1] - P[:, 0]
    fx = e1 / np.maximum(np.linalg.norm(e1, axis=1), 1e-300)[:, None]
    fy = np.cross(nrm, fx)
    Xp = np.where(ok[:, None], Xp, fx * 0.999)
    Yp = np.where(ok[:, None], Yp, fy * 0.999)
    for A in (Xp, Yp):                                      # clamp the few overlong axes (texture slightly squeezed)
        ln = np.linalg.norm(A, axis=1)
        big = ln > 0.999
        A[big] *= (0.999 / ln[big])[:, None]
    hand = np.sign(np.einsum("ij,ij->i", np.cross(Xp, Yp), nrm))      # keep X, Y, Z right-handed
    Z = nrm * np.where(hand == 0, 1.0, hand)[:, None]
    c = UVc.mean(1)
    c = c - np.floor(c)                                     # texture repeats: keep the origin near the triangle
    O = P.mean(1) - (c[:, 0] * W)[:, None] * Xp - (c[:, 1] * H)[:, None] * Yp
    return O, Xp, Yp, Z


# Resize-proof texture frames. The mesh sits inside MUL _kx, _ky, _kz; Archicad transforms the PGON{2} frame with it
# (O as a point, X / Y / Z as directions) and then NORMALISES the directions, so constant unit X, Y, Z break on resize
# (tiles stop stretching with the object; per-axis scaling tilts the axes and smears the uv). Each textured triangle
# instead PUTs (Xp, Yp, Z) and calls FRAME_SUB, which builds X = Xp/_km + ax*r, Y = Yp/_km + ay*r, Z = r with
# r = S^-1 n' (n' = unit normal of the SCALED face, S = diag(_kx, _ky, _kz)). After MUL: S X = S Xp/_km + ax n', unit,
# so a point maps to (a*_km, b*_km) -> texel (a/W, b/H) with the tile defined as W*_km, H*_km. At scale 1 this is the
# old constant frame exactly. _km = max scale keeps |S Xp/_km| <= |Xp| <= 0.999.
FRAME_SUB = 9000
SCALE_VARS = ["_kx = A / {a0}", "_ky = B / {b0}", "_kz = ZZYZX / {z0}",
              "_km = MAX(_kx, _ky, _kz)",
              "_ix = 1 / MAX(_kx, 0.000001)", "_iy = 1 / MAX(_ky, 0.000001)", "_iz = 1 / MAX(_kz, 0.000001)"]
FRAME_SUB_LINES = [
    f"{FRAME_SUB}:  ! texture frame of one triangle for the current size (see gdl.FRAME_SUB)",
    "_a1 = GET(1)", "_a2 = GET(1)", "_a3 = GET(1)",
    "_b1 = GET(1)", "_b2 = GET(1)", "_b3 = GET(1)",
    "_n1 = GET(1) * _ix", "_n2 = GET(1) * _iy", "_n3 = GET(1) * _iz",
    "_q = SQR(_n1 * _n1 + _n2 * _n2 + _n3 * _n3)",
    "IF _q < 0.000000001 THEN _q = 1",
    "_fz1 = _n1 / _q * _ix", "_fz2 = _n2 / _q * _iy", "_fz3 = _n3 / _q * _iz",
    "_a1 = _a1 / _km", "_a2 = _a2 / _km", "_a3 = _a3 / _km",
    "_b1 = _b1 / _km", "_b2 = _b2 / _km", "_b3 = _b3 / _km",
    "_q = (_kx * _a1) ^ 2 + (_ky * _a2) ^ 2 + (_kz * _a3) ^ 2",
    "_ax = SQR(MAX(0, 1 - _q))",
    "_q = (_kx * _b1) ^ 2 + (_ky * _b2) ^ 2 + (_kz * _b3) ^ 2",
    "_ay = SQR(MAX(0, 1 - _q))",
    "_fx1 = _a1 + _ax * _fz1", "_fx2 = _a2 + _ax * _fz2", "_fx3 = _a3 + _ax * _fz3",
    "_fy1 = _b1 + _ay * _fz1", "_fy2 = _b2 + _ay * _fz2", "_fy3 = _b3 + _ay * _fz3",
    "RETURN"]
FRAME_VARS = "_fx1, _fx2, _fx3, _fy1, _fy2, _fy3, _fz1, _fz2, _fz3"


SMOOTH_DEG = 45.0       # dihedral below this -> smooth (curved) edge; above -> crease


def gdl_mesh(m, uv=None, tex_wh=None) -> list[str]:
    """Lines of gdl_mesh_chunks (all chunks)."""
    out: list[str] = []
    for lines in gdl_mesh_chunks(m, uv, tex_wh):
        out += lines
    return out


def gdl_mesh_chunks(m, uv=None, tex_wh=None):
    """Generator: one list of lines per BODY (<= CHUNK faces), so huge as-is meshes can be streamed to the xml file.
    One BODY per <=CHUNK faces. Vertices are welded by POSITION, so UV seams / normal splits never show as edges.
    Edge status: smooth (dihedral < SMOOTH_DEG) -> `_s`, crease / border / non-manifold -> `_c` (script variables:
    3D window 3 and 1 = invisible like Archicad's own 3DM import with 'Smooth edges'; other views 2 and 0).
    Edges shared by >2 faces get a private copy per face (Archicad skips bodies with non-manifold edges).
    With uv (per vertex of m) and tex_wh (W, H): every triangle is PGON{2} with its own texture frame (texture_frames);
    TEVE is NOT used: Archicad's 3D window ignores TEVE uv and box-maps the texture instead."""
    V0, F0 = np.asarray(m.vertices), np.asarray(m.faces)
    Vw, F, keep = weld(V0, F0)
    frames = None
    if uv is not None and tex_wh is not None and len(F):
        UVc = np.asarray(uv, dtype=np.float64)[F0[keep]]
        frames = frame_parts(Vw[F], UVc, float(tex_wh[0]), float(tex_wh[1]))
    if not len(F):
        return
    # edge status on the welded topology
    E = np.stack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]], 1).reshape(-1, 2)
    Es = np.sort(E, 1)
    _, einv, ecnt = np.unique(Es, axis=0, return_inverse=True, return_counts=True)
    einv = einv.reshape(-1)
    T = Vw[F]
    nrm = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1), 1e-300)[:, None]
    smooth = np.zeros(len(ecnt), bool)
    two = np.flatnonzero(ecnt[einv] == 2)                       # half-edges of manifold edges
    if len(two):
        o = two[np.argsort(einv[two], kind="stable")]
        a, b = o[0::2] // 3, o[1::2] // 3
        cosang = np.einsum("ij,ij->i", nrm[a], nrm[b])
        smooth[einv[o[0::2]]] = cosang > np.cos(np.radians(SMOOTH_DEG))
    for c0 in range(0, len(F), CHUNK):
        out: list[str] = []
        Fo = F[c0:c0 + CHUNK]
        used, inv = np.unique(Fo.ravel(), return_inverse=True)
        F2 = inv.reshape(Fo.shape)
        out.append("BASE")
        out += [f"VERT {f(x)}, {f(y)}, {f(z)}" for x, y, z in Vw[used]]
        eid, pg, ne = {}, [], 0
        for j, t in enumerate(F2):
            gi = c0 + j
            es = []
            for q, (a, b) in enumerate(((t[0], t[1]), (t[1], t[2]), (t[2], t[0]))):
                ue = einv[3 * gi + q]
                k = (min(a, b), max(a, b))
                if ecnt[ue] > 2:                                # non-manifold: private crease edge
                    ne += 1
                    out.append(f"EDGE {a + 1}, {b + 1}, -1, -1, _c")
                    es.append(ne)
                    continue
                if k not in eid:
                    ne += 1
                    eid[k] = ne
                    out.append(f"EDGE {k[0] + 1}, {k[1] + 1}, -1, -1, {'_s' if smooth[ue] else '_c'}")
                es.append(eid[k] * (1 if a < b else -1))
            if frames is None:
                pg.append(f"PGON 3, 0, 0, {es[0]}, {es[1]}, {es[2]}")
            else:
                O, Xp, Yp, Z = (fr[gi] for fr in frames)           # frame rebuilt for the current size
                pg.append("PUT " + ", ".join(_f5(v) for v in (*Xp, *Yp, *Z)))
                pg.append(f"GOSUB {FRAME_SUB}")
                pg.append(f"PGON{{2}} 3, 0, 0, 6, {', '.join(f(v) for v in O)}, {FRAME_VARS}, "
                          f"{es[0]}, {es[1]}, {es[2]}")
        out += pg
        out.append("BODY -1")
        yield out


# edge-status variables, set once at the top of the 3D script (see gdl_mesh). EDGE status: bit0 = hidden, bit1 = smooth.
# Default: 3D window hides every mesh edge (like Archicad's own 3DM import with Smooth edges), other views show creases.
# bShowEdges3D = Show Face Edges (visible in the 3D window too); bSmoothEdges off = smooth edges lose the smooth bit.
EDGE_VARS = ["_s = 2", "_c = 0", "IF GLOB_VIEW_TYPE = 3 THEN", "  IF NOT(bShowEdges3D) THEN", "    _s = 3",
             "    _c = 1", "  ENDIF", "ENDIF", "IF NOT(bSmoothEdges) THEN _s = _s - 2"]


# ---------------------------------------------------------------- materials
def _mat_define(name: str, spec: MaterialSpec, tex_ind: str | None) -> str:
    r, g, b = (max(0.0, min(1.0, float(c))) for c in spec.color[:3])
    tr = max(0.0, min(MAX_TRANSPARENCY, float(spec.transparency)))
    last = f'IND(TEXTURE, "{tex_ind}")' if tex_ind else "0"
    # neutral coefficients: ambient 0.8, diffuse 0.8, specular 0.05, no emission
    return (f'DEFINE MATERIAL "{name}" 20, {f(r)}, {f(g)}, {f(b)}, 0.8, 0.8, 0.05, {f(tr)}, 10, 0, '
            f"1, 1, 1, 0, 0, 0, 0, 0, 0, {last}")


class _Arrays:
    """Minimal mesh stand-in (vertices / faces) for gdl_mesh."""
    def __init__(self, V, F):
        self.vertices, self.faces = V, F


def _merge_faithful(fits: list[Fit], with_uv: bool):
    """Concatenate faithful fits of one material into one mesh (+ uv) so gdl_mesh can weld across parts: loaders split
    textured meshes into UV islands, and part borders must not become visible seam edges."""
    Vs, Fs, UVs, off = [], [], [], 0
    for ft in fits:
        V, F = np.asarray(ft.mesh.vertices), np.asarray(ft.mesh.faces)
        Vs.append(V)
        Fs.append(F + off)
        off += len(V)
        if with_uv:
            UVs.append(np.asarray(ft.data["uv"], dtype=np.float64))
    if not Vs:
        return None, None
    m = _Arrays(np.vstack(Vs), np.vstack(Fs))
    return m, (np.vstack(UVs) if with_uv else None)


def _body(fits: list[Fit], slot: dict, tex_for: dict, mat_var, tex_wh: dict | None = None) -> list[str]:
    """GDL lines for one level. mat_var(slot n, textured: bool) -> material variable name.
    tex_wh: material index -> texture tile size (W, H) m for textured faithful fits (PGON{2} frames).
    Faithful fits of one material are merged into one welded mesh (textured and untextured separately)."""
    tex_wh = tex_wh or {}
    out, cur, res = [], None, None
    fits = sorted(fits, key=lambda x: x.material)

    def textured(ft):
        return (ft.kind == "faithful" and ft.material in tex_for and ft.material in tex_wh
                and ft.data.get("uv") is not None and len(ft.data["uv"]) == len(ft.mesh.vertices))

    def use(mv):
        nonlocal cur
        if mv != cur:
            out.append(f"MATERIAL {mv}")
            cur = mv

    for mi in sorted({ft.material for ft in fits}):
        group = [ft for ft in fits if ft.material == mi]
        n = slot.get(mi, 0)
        for tx in (True, False):                                 # faithful: one merged body per material
            fg = [ft for ft in group if ft.kind == "faithful" and textured(ft) == tx]
            if not fg:
                continue
            use(mat_var(n, tx))
            out.append(f"! {len(fg)} faithful part(s), material {n}" + (" textured" if tx else ""))
            wh = tex_wh.get(mi) if tx else None        # merged + written lazily (streamed for huge as-is meshes)
            out.append(_Lazy(lambda fg=fg, tx=tx, wh=wh: gdl_mesh_chunks(*_merge_faithful(fg, tx), wh)))
        for ft in group:
            if ft.kind == "faithful":
                continue
            use(mat_var(n, False))
            out.append(f"! {_clean(ft.part, 32)} -> {ft.kind}")
            if ft.kind == "prism":
                out += gdl_prism(ft.data)
            elif ft.kind == "box":
                out += gdl_box(ft.data)
            elif ft.kind in LATHE_KINDS:
                if ft.data["segs"] != res:                 # circle segments of this fit (tolerance / facet count)
                    res = ft.data["segs"]
                    out.append(f"RESOL {int(res)}")
                out += gdl_lathe(ft.kind, ft.data)
            else:
                out.append(_Lazy(lambda m=ft.mesh: gdl_mesh_chunks(m)))
    return out


def texture_sizes(fits, tex_for: dict) -> dict:
    """Material index -> (W, H) texture tile size for every textured material with uv-carrying faithful fits."""
    out = {}
    for mi in tex_for:
        mu = [(ft.mesh.vertices, ft.mesh.faces, ft.data["uv"]) for ft in _all_fits(fits)
              if ft.kind == "faithful" and ft.material == mi and ft.data.get("uv") is not None
              and len(ft.data["uv"]) == len(ft.mesh.vertices)]
        if mu:
            out[mi] = texture_size(mu)
    return out


def library_xml(asset: Asset, fits, plan: Plan2D, s: Settings, textures: list[TextureRef], asis: bool = False,
                compact: bool | None = None) -> str:
    """fits: list[Fit] (single level, legacy) or LodFits (Detailed / Medium / Simple in one part).
    asis (single level only): no Block choice; iDetLevel3D fixed to 1 and hidden (Script_PR HIDEPARAMETER).
    compact (default s.lean): lossless GDL text - "," without space, no comments, no indentation (same geometry)."""
    pre, s3, post, compact = _xml_pieces(asset, fits, plan, s, textures, asis, compact)
    return pre + "\n".join(_script_blocks(s3, compact)) + post


def write_library_xml(path, asset: Asset, fits, plan: Plan2D, s: Settings, textures: list[TextureRef],
                      asis: bool = False, compact: bool | None = None) -> None:
    """library_xml streamed to `path` one BODY chunk at a time (a multi-million-face as-is mesh never exists as one
    string). Same text as library_xml."""
    pre, s3, post, compact = _xml_pieces(asset, fits, plan, s, textures, asis, compact)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(pre)
        for i, blk in enumerate(_script_blocks(s3, compact)):
            if i:
                fh.write("\n")
            fh.write(blk)
        fh.write(post)


class _Lazy:
    """Deferred mesh body in a script list: fn() yields one list of lines per BODY chunk."""
    __slots__ = ("fn",)

    def __init__(self, fn):
        self.fn = fn


_QUOTE_SPLIT = re.compile(r'("[^"]*")')


def _compact_line(line: str) -> str:
    """Lossless GDL line compaction outside string literals: ", " -> ",", drop "!" comments, strip indentation."""
    if '"' not in line:
        k = line.find("!")
        if k >= 0:
            line = line[:k]
        return line.replace(", ", ",").strip()
    out = []
    for seg in _QUOTE_SPLIT.split(line):
        if seg.startswith('"') and seg.endswith('"') and len(seg) > 1:
            out.append(seg)
            continue
        k = seg.find("!")
        if k >= 0:
            out.append(seg[:k].replace(", ", ","))
            break
        out.append(seg.replace(", ", ","))
    return "".join(out).strip()


def _finish(lines: list, compact: bool) -> str:
    if compact:
        lines = [c for c in (_compact_line(ln) for ln in lines) if c]
    return wrap("\n".join(lines))


def _script_blocks(items: list, compact: bool):
    """Script items (lines and _Lazy mesh bodies) -> text blocks of whole lines, wrapped (+ compacted). Joining the
    blocks with newlines gives the same text as wrap("\n".join(all lines))."""
    buf: list = []
    for it in items:
        if isinstance(it, _Lazy):
            if buf:
                txt = _finish(buf, compact)
                if txt or not compact:
                    yield txt
                buf = []
            for lines in it.fn():
                txt = "\n".join(lines)
                yield wrap(txt.replace(", ", ",") if compact else txt)
        else:
            buf.append(it)
    if buf:
        txt = _finish(buf, compact)
        if txt or not compact:
            yield txt


def _xml_pieces(asset: Asset, fits, plan: Plan2D, s: Settings, textures: list[TextureRef], asis: bool,
                compact: bool | None):
    """-> (xml text before the 3D script, 3D script items, xml text after it, compact)."""
    if compact is None:
        compact = bool(getattr(s, "lean", False))
    lods = fits if isinstance(fits, LodFits) else None
    allf = _all_fits(fits)
    ext = asset.extents
    # bbox of what is actually drawn (fits; junk already dropped) -> hotspots/BLOCK match the object, and the
    # origin may be bottom-centre, so the box runs lo..hi, not 0..A
    _ms = [ft.mesh for ft in allf if len(ft.mesh.faces)] or [pt.mesh for pt in asset.parts]
    bb_lo = np.min([m.bounds[0] for m in _ms], 0)
    bb_hi = np.max([m.bounds[1] for m in _ms], 0)
    ext = bb_hi - bb_lo
    # original extents as literals (guarded: a flat axis uses 1) -> script scale = param / original
    a0, b0, z0 = (float(v) if float(v) > 1e-6 else 1.0 for v in ext)
    sc3 = ["MUL _kx, _ky, _kz"]                      # scale factors are set at the top (SCALE_VARS)
    used = sorted({ft.material for ft in allf if 0 <= ft.material < len(asset.materials)})
    if not used:
        used = [0]
    specs = {i: (asset.materials[i] if i < len(asset.materials) else MaterialSpec(name="default")) for i in used}
    tex_for = textured_materials(asset, fits, s)
    tex_names = {t.name for t in textures}

    s3 = [f"! {_clean(s.title)} - generated by Object Creator ({'3 LOD' if lods else s.mode})", "PEN gs_cont_pen",
          "RESOL 16"] + EDGE_VARS + [v.format(a0=f(a0), b0=f(b0), z0=f(z0)) for v in SCALE_VARS]
    tex_wh = texture_sizes(fits, tex_for)
    textured_slots = set()
    for n, i in enumerate(used):
        tex = tex_for.get(i)
        tname = None
        if tex is not None and i in tex_wh and (not tex_names or tex.name in tex_names):
            tname = f"oc_tex_{n:02d}"
            textured_slots.add(n)
            w, h = tex_wh[i]                          # tile size: per-triangle PGON{2} frames are scaled to it
            s3.append(f'DEFINE TEXTURE "{tname}" "{tex.name}", {_f5(w)} * _km, {_f5(h)} * _km, 0, 0')   # FRAME_SUB
        s3.append(_mat_define(f"oc_{n:02d}", specs[i], tname) + f"  ! {_clean(specs[i].name)}")
    for n in range(len(used)):                       # 0 = use the material defined in this part
        s3.append(f'IF mat_{n:02d} > 0 THEN _m{n:02d} = mat_{n:02d} ELSE _m{n:02d} = IND(MATERIAL, "oc_{n:02d}")')
    for n in sorted(textured_slots):                  # bodies without uv (Medium / Simple): colour-only twin
        s3.append(_mat_define(f"oc_{n:02d}c", specs[used[n]], None) + "  ! colour twin")
        s3.append(f'IF mat_{n:02d} > 0 THEN _m{n:02d}c = mat_{n:02d} ELSE _m{n:02d}c = IND(MATERIAL, "oc_{n:02d}c")')
    slot = {i: n for n, i in enumerate(used)}
    tex_slot_for = {i: tex_for[i] for i in tex_for if slot.get(i) in textured_slots}

    def mv(n, textured):                              # textured material only where the body has uv
        return f"_m{n:02d}" if textured or n not in textured_slots else f"_m{n:02d}c"

    # editable stretch hotspots (outside MUL, scaled positions): A along x, B along y, ZZYZX along z
    xl, xh = f(bb_lo[0]) + " * _kx", f(bb_hi[0]) + " * _kx"
    yl, yh = f(bb_lo[1]) + " * _ky", f(bb_hi[1]) + " * _ky"
    zl, zh = f(bb_lo[2]) + " * _kz", f(bb_hi[2]) + " * _kz"
    edit3 = [f"HOTSPOT {xl}, {yl}, {zl}, 1, A, 1 + 128", f"HOTSPOT {xh}, {yl}, {zl}, 2, A, 2",
             f"HOTSPOT {xl} - 1, {yl}, {zl}, 3, A, 3",
             f"HOTSPOT {xl}, {yl}, {zl}, 4, B, 1 + 128", f"HOTSPOT {xl}, {yh}, {zl}, 5, B, 2",
             f"HOTSPOT {xl}, {yl} - 1, {zl}, 6, B, 3",
             f"HOTSPOT {xl}, {yl}, {zl}, 7, ZZYZX, 1 + 128", f"HOTSPOT {xl}, {yl}, {zh}, 8, ZZYZX, 2",
             f"HOTSPOT {xl}, {yl}, {zl} - 1, 9, ZZYZX, 3"]
    hot = [f"HOTSPOT {f(x)}, {f(y)}, {f(z)}" for x in (bb_lo[0], bb_hi[0]) for y in (bb_lo[1], bb_hi[1])
           for z in (bb_lo[2], bb_hi[2])]
    blk = [f"ADD {f(bb_lo[0])}, {f(bb_lo[1])}, {f(bb_lo[2])}", f"BLOCK {f(ext[0])}, {f(ext[1])}, {f(ext[2])}", "DEL 1"]   # inside MUL: original size
    if lods is None and asis:
        s3 += sc3
        s3 += _body(allf, slot, tex_slot_for, mv, tex_wh)
        s3 += hot + ["DEL 1"] + edit3
    elif lods is None:
        s3 += sc3
        s3 += ["IF iDetLevel3D = 2 THEN", "  MATERIAL _m00"] + ["  " + b for b in blk] + ["  DEL 1"] + edit3 + ["  END", "ENDIF"]
        s3 += _body(allf, slot, tex_slot_for, mv, tex_wh)
        s3 += hot + ["DEL 1"] + edit3
    else:
        ctx = " OR ".join(f"GLOB_CONTEXT = {c}" for c in FAITHFUL_CONTEXTS)
        s3 += sc3
        s3 += ["_lod = iDetLevel3D",
               "IF _lod < 1 THEN",                       # Auto: by drawing scale (1:50 and finer Detailed)
               "  _lod = 3",
               "  IF GLOB_SCALE <= 100 THEN _lod = 2",
               "  IF GLOB_SCALE <= 50 THEN _lod = 1",
               "ENDIF",
               "IF bFaithful2D THEN",
               f"  IF {ctx} THEN _lod = 1",
               "ENDIF",
               "IF _lod = 4 THEN",
               f"  MATERIAL {mv(0, False)}",
               *["  " + b for b in blk],
               "ELSE",
               "  IF _lod = 1 THEN GOSUB 100",
               "  IF _lod = 2 THEN GOSUB 200",
               "  IF _lod = 3 THEN GOSUB 300",
               "ENDIF"]
        s3 += hot + ["DEL 1"] + edit3
        s3 += ["END", "", "100:  ! ---- Detailed (faithful mesh)"]
        s3 += _body(lods.detailed, slot, tex_slot_for, mv, tex_wh)
        s3 += ["RETURN", "", f"200:  ! ---- Medium (hybrid {f(lods.tol_medium_mm)} mm)"]
        s3 += _body(lods.medium, slot, tex_slot_for, mv, tex_wh)
        s3 += ["RETURN", "", f"300:  ! ---- Simple (hybrid {f(lods.tol_simple_mm)} mm)"]
        s3 += _body(lods.simple, slot, tex_slot_for, mv, tex_wh)
        s3 += ["RETURN"]
    if textured_slots:                                # textured bodies call FRAME_SUB per triangle
        if lods is None:
            s3 += ["END"]
        s3 += [""] + FRAME_SUB_LINES

    def pts_s(pts):
        return ", ".join(f"{f(x)}, {f(y)}, 1" for x, y in pts)

    def poly(pts):
        return "  POLY2_ " + f"{len(pts)}, 1, " + pts_s(pts)

    def fill_region(rings):
        """POLY2_B fill (even-odd): every contour closed by repeating its first point with status -1."""
        body, n = [], 0
        for r in rings:
            r = np.asarray(r)
            body.append(pts_s(r) + f", {f(r[0][0])}, {f(r[0][1])}, -1")
            n += len(r) + 1
        return f"  POLY2_B {n}, 2, gs_fill_pen, gs_back_pen, " + ", ".join(body)

    cond = "iPlanDisplay = 1 OR NOT(bFaithful2D)" if lods is not None else "iPlanDisplay = 1"
    s2 = [f"IF {cond} THEN", "  PEN gs_cont_pen", "  PROJECT2 3, 270, 2", "ELSE",
          f"  MUL2 A / {f(a0)}, B / {f(b0)}",              # baked plan is at original size; PROJECT2 is already scaled by the 3D script
          "  IF gs_use_fill THEN", "    FILL gs_fill_type"]
    s2 += ["  " + fill_region(rg) for rg in (plan.fills or [])]
    s2 += ["  ENDIF"]
    # inner lines per height band: above gs_cut_h (Show Projection = To Floor Plan Range) they use the overhead style
    inner = list(plan.inner)
    if inner:
        s2.append("  IF bShowEdges2D THEN")
        zs = list(plan.inner_z) if len(plan.inner_z) == len(inner) else [0.0] * len(inner)
        bw = max(0.05, float(ext[2]) / 24.0)
        bands: dict = {}
        for i, p in enumerate(inner):
            bands.setdefault(int(max(zs[i], 0.0) // bw), []).append(i)
        for bk in sorted(bands):
            s2 += [f"    IF iShowProj = 1 AND gs_cut_h <= {f(bk * bw)} THEN", "      PEN gs_ovh_pen",
                   "      LINE_TYPE gs_ovh_ltype", "    ELSE", "      PEN gs_inner_pen", "      LINE_TYPE 1", "    ENDIF"]
            for i in bands[bk]:
                p = np.asarray(inner[i])
                if plan.is_closed(i):
                    s2.append("    " + poly(p).strip())
                else:                                   # open polyline = POLY2_ whose closing edge is hidden
                    st = ", ".join(f"{f(x)}, {f(y)}, {1 if k < len(p) - 1 else 0}" for k, (x, y) in enumerate(p))
                    s2.append(f"    POLY2_ {len(p)}, 1, " + st)
        s2 += ["    LINE_TYPE 1", "  ENDIF"]
    s2 += ["  PEN gs_cont_pen"] + [poly(p) for p in plan.outline]
    s2 += ["  DEL 1", "ENDIF"]
    ka, kb = "A / " + f(a0), "B / " + f(b0)
    s2 += ["IF bHotspotBBox THEN"] + [f"  HOTSPOT2 {f(x)} * {ka}, {f(y)} * {kb}" for x in (bb_lo[0], bb_hi[0])
                                      for y in (bb_lo[1], bb_hi[1])] + ["ENDIF"]
    s2 += [f"HOTSPOT2 {f(bb_lo[0])} * {ka}, {f(bb_lo[1])} * {kb}, 1, A, 1 + 128",
           f"HOTSPOT2 {f(bb_hi[0])} * {ka}, {f(bb_lo[1])} * {kb}, 2, A, 2",
           f"HOTSPOT2 {f(bb_lo[0])} * {ka} - 1, {f(bb_lo[1])} * {kb}, 3, A, 3",
           f"HOTSPOT2 {f(bb_lo[0])} * {ka}, {f(bb_lo[1])} * {kb}, 4, B, 1 + 128",
           f"HOTSPOT2 {f(bb_lo[0])} * {ka}, {f(bb_hi[1])} * {kb}, 5, B, 2",
           f"HOTSPOT2 {f(bb_lo[0])} * {ka}, {f(bb_lo[1])} * {kb} - 1, 6, B, 3"]

    def title(name, desc):
        return f'<Title Name="{name}"><Description>{_cd(chr(34) + desc + chr(34))}</Description></Title>'

    lod0 = int(s.lod_default) if int(s.lod_default) in LOD_NAMES else 2
    plist = [
        _param("Length", "A", "Width", f(a0)), _param("Length", "B", "Depth", f(b0)),
        _param("Length", "ZZYZX", "Height", f(z0)),
        title("gs_t2d", "2D Representation"),
        _param("Boolean", "gs_use_fill", "Show Fill", "1" if s.use_fill else "0"),
        _param("FillPattern", "gs_fill_type", "Fill Type", str(int(s.fill_type))),
        _param("PenColor", "gs_fill_pen", "Fill Pen", str(int(s.fill_pen))),
        _param("PenColor", "gs_back_pen", "Fill Background Pen", str(int(s.fill_bg_pen))),
        _param("PenColor", "gs_cont_pen", "Contour Pen (outline)", "1"),
        _param("PenColor", "gs_inner_pen", "Inner Line Pen", "3"),
        _param("Boolean", "bShowEdges2D", "Show Face Edges", "1" if s.show_edges_2d else "0"),
        _param("Boolean", "bHotspotBBox", "Hotspots on Bounding Box", "1" if s.hotspot_bbox else "0"),
        title("gs_tfp", "Floor Plan Display"),
        _param("Integer", "iPlanDisplay", "Floor Plan Display", str(2 if int(s.plan_display) != 1 else 1)),
        _param("Integer", "iShowProj", "Show Projection", str(1 if int(s.show_projection) == 1 else 2)),
        _param("LineType", "gs_ovh_ltype", "Overhead Line Type", str(int(s.overhead_ltype))),
        _param("PenColor", "gs_ovh_pen", "Overhead Line Pen", str(int(s.overhead_pen))),
        _param("Length", "gs_cut_h", "Cut Height (overhead lines above)", f(float(s.cut_height_m))),
    ]
    if lods is not None:
        plist.append(_param("Boolean", "bFaithful2D", "Faithful 2D and sections (Detailed geometry)",
                            "1" if s.faithful_2d_sections else "0"))
    plist.append(title("gs_t3d", "3D Representation"))
    if lods is None:
        plist.append(_param("Integer", "iDetLevel3D", "3D Detail (as-is: fixed)" if asis else
                            "3D Detail (1 Detailed, 2 Block)", "1"))
        vl = ['VALUES "iDetLevel3D" 1'] if asis else ['VALUES "iDetLevel3D" 1, 2']
    else:
        plist.append(_param("Integer", "iDetLevel3D", "3D Level of Detail", str(lod0)))
        vl = ['VALUES{2} "iDetLevel3D" ' + ", ".join(f'{k}, "{v}"' for k, v in LOD_NAMES.items())]
    plist += [_param("Boolean", "bSmoothEdges", "Smooth Edges", "1" if s.smooth_edges_3d else "0"),
              _param("Boolean", "bShowEdges3D", "Show Face Edges", "1" if s.show_edges_3d else "0")]
    vl.append('VALUES{2} "iPlanDisplay" 1, "Projected", 2, "Symbolic (baked from original)"')
    vl.append('VALUES{2} "iShowProj" 1, "To Floor Plan Range", 2, "Entire Element"')
    plist.append(title("gs_tmat", "Materials"))
    for n, i in enumerate(used):
        plist.append(_param("Material", f"mat_{n:02d}", _clean(specs[i].name, 40) or f"Material {n}", "0"))
    vl = chr(10).join(vl)

    pre = f'''<?xml version="1.0" encoding="UTF-8"?>
<Symbol IsArchivable="false" IsPlaceable="true" MainGUID="{str(uuid.uuid4()).upper()}" MigrationValue="Normal" Owner="0" Signature="0" Version="46">
<Ancestry SectVersion="1" SectionFlags="0" SubIdent="0" Template="false"><MainGUID>{s.subtype_guid}</MainGUID></Ancestry>
<CalledMacros SectVersion="2" SectionFlags="0" SubIdent="0"></CalledMacros>
<ParamSection SectVersion="27" SectionFlags="0" SubIdent="0">
<ParamSectHeader><AutoHotspots>false</AutoHotspots><StatBits></StatBits>
<WDLeftFrame>0</WDLeftFrame><WDRightFrame>0</WDRightFrame><WDTopFrame>0</WDTopFrame><WDBotFrame>0</WDBotFrame>
<LayFlags>65535</LayFlags><WDMirrorThickness>0</WDMirrorThickness><WDWallInset>0</WDWallInset></ParamSectHeader>
<Parameters>
{chr(10).join(plist)}
</Parameters>
</ParamSection>
{_sect("Script_1D", "")}
{_sect("Script_2D", _finish(s2, compact))}
<Script_3D SectVersion="20" SectionFlags="0" SubIdent="0"><![CDATA['''
    post = f''']]></Script_3D>
{_sect("Script_PR", 'HIDEPARAMETER "iDetLevel3D"' if (asis and lods is None) else "")}
{_sect("Script_UI", "")}
{_sect("Script_VL", vl)}
<Comment SectVersion="20" SectionFlags="0" SubIdent="0">{_cd("Object Creator: " + _clean(s.title))}</Comment>
<Keywords SectVersion="20" SectionFlags="0" SubIdent="0">{_cd("Object Creator")}</Keywords>
</Symbol>
'''
    return pre, s3, post, compact
