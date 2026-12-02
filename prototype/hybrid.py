"""Hybrid simplifier test: per source part, try profile-prism (x/y/z), box and decimated mesh;
keep the cheapest (GDL bytes) whose surface error is within tolerance. Writes GDL XML, compiles .gsm (AC30),
enforces a 2 MB budget, renders a comparison preview."""
import os, sys, uuid, json, subprocess, tempfile, shutil
import numpy as np, trimesh
from scipy.spatial import cKDTree
from shapely.geometry import Polygon
from shapely.ops import unary_union

CONVERTER = r"C:\Program Files\GRAPHISOFT\Archicad 30\LP_XMLConverter.exe"
ANCESTOR = "103E8D2C-8230-42E1-9597-46F84CCE28C0"  # General GDL Object
BUDGET = 2 * 1024 * 1024
AX = "xyz"


def f(v): return f"{v:.4f}".rstrip("0").rstrip(".") if abs(v) > 5e-5 else "0"


# ---------- error metric ----------
def err(a, b, n=1500):
    """90th-percentile symmetric surface distance (m) between meshes a and b."""
    if a is b: return 0.0
    pa = a.sample(n); pb = b.sample(n)
    d1 = trimesh.proximity.closest_point(b, pa)[1]; d2 = trimesh.proximity.closest_point(a, pb)[1]
    return max(np.percentile(d1, 90), np.percentile(d2, 90))


# ---------- candidates ----------
def prism_candidates(m, tol):
    out = []
    for k in range(3):
        u, v = [i for i in range(3) if i != k]
        tris = [Polygon(t) for t in m.vertices[m.faces][:, :, [u, v]] if Polygon(t).area > 1e-10]
        if not tris: continue
        sil = unary_union(tris).buffer(0)
        polys = [sil] if sil.geom_type == "Polygon" else list(sil.geoms)
        lo, hi = m.bounds[0][k], m.bounds[1][k]
        if hi - lo < 0.002: hi = lo + 0.002   # flat caps: give a 2 mm plate
        pr, meshes = [], []
        for p in polys:
            if p.area < 1e-7: continue
            s = Polygon(p.exterior).simplify(tol * 0.6, preserve_topology=True)
            if s.is_empty or s.area < 1e-7: continue
            pts = np.array(s.exterior.coords)[:-1]
            ex = trimesh.creation.extrude_polygon(s, hi - lo)
            V = np.zeros_like(ex.vertices); V[:, u], V[:, v], V[:, k] = ex.vertices[:, 0], ex.vertices[:, 1], ex.vertices[:, 2] + lo
            meshes.append(trimesh.Trimesh(V, ex.faces if k != 1 else ex.faces[:, ::-1]))
            pr.append(pts)
        if pr:
            cm = trimesh.util.concatenate(meshes)
            out.append(dict(kind="prism", axis=k, lo=lo, hi=hi, polys=pr, mesh=cm,
                            bytes=sum(60 + 22 * len(p) for p in pr)))
    return out


def box_candidate(m):
    b = trimesh.creation.box(bounds=m.bounds)
    return dict(kind="box", bounds=m.bounds.copy(), mesh=b, bytes=60)


def mesh_candidates(m):
    out, n0 = [], len(m.faces)
    for n in (16, 32, 64, 128, 256, 512, n0):
        if n > n0: continue
        try:
            d = m if n == n0 else m.simplify_quadric_decimation(face_count=n)
        except Exception:
            continue
        if len(d.faces) == 0: continue
        out.append(dict(kind="mesh", mesh=d, bytes=mesh_bytes(d)))
    return out


def mesh_bytes(d): return len(d.vertices) * 24 + len(d.faces) * 1.5 * 22 + len(d.faces) * 24


def best_fit(m, tol):
    cands = prism_candidates(m, tol) + [box_candidate(m)] + mesh_candidates(m)
    for c in cands: c["err"] = err(m, c["mesh"])
    ok = [c for c in cands if c["err"] <= tol]
    if ok: return min(ok, key=lambda c: c["bytes"])
    return min(cands, key=lambda c: c["err"])          # nothing within tol: most accurate


# ---------- GDL writers ----------
def gdl_prism(c):
    k, L, out = c["axis"], c["hi"] - c["lo"], []
    for pts in c["polys"]:
        if k == 2: pre, loc, nd = [f"ADDz {f(c['lo'])}"], pts, 1
        elif k == 0: pre, loc, nd = [f"ADDx {f(c['lo'])}", "ROTy 90"], np.c_[-pts[:, 1], pts[:, 0]], 2
        else: pre, loc, nd = [f"ADDy {f(c['lo'])}", "ROTx -90"], np.c_[pts[:, 0], -pts[:, 1]], 2
        n = len(loc); st = []
        for i in range(n):  # smooth vertex -> hide vertical edge
            a, b = loc[i] - loc[i - 1], loc[(i + 1) % n] - loc[i]
            ang = np.degrees(np.arccos(np.clip(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12), -1, 1)))
            st.append(11 if ang < 25 else 15)
        body = ", ".join(f"{f(x)}, {f(y)}, {s}" for (x, y), s in zip(loc, st))
        out += pre + [f"PRISM_ {n}, {f(L)}, {body}", f"DEL {nd}"]
    return out


def gdl_box(c):
    (x0, y0, z0), (x1, y1, z1) = c["bounds"]
    return [f"ADD {f(x0)}, {f(y0)}, {f(z0)}", f"BLOCK {f(x1-x0)}, {f(y1-y0)}, {f(z1-z0)}", "DEL 1"]


def gdl_mesh(d):
    d = d.copy(); d.merge_vertices()
    V, F = d.vertices, d.faces
    smooth = set()
    if len(F) > 1:
        for (fa, fb), ang, e in zip(d.face_adjacency, d.face_adjacency_angles, d.face_adjacency_edges):
            if ang < np.radians(30): smooth.add(tuple(sorted(e)))
    s = ["BASE"] + [f"VERT {f(x)}, {f(y)}, {f(z)}" for x, y, z in V]
    eid = {}
    for tri in F:
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            key = tuple(sorted((a, b)))
            if key not in eid:
                eid[key] = len(eid) + 1
                s.append(f"EDGE {key[0]+1}, {key[1]+1}, -1, -1, {2 if key in smooth else 0}")
    for tri in F:
        es = []
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            i = eid[tuple(sorted((a, b)))]; es.append(i if a < b else -i)
        s.append(f"PGON 3, 0, 0, {es[0]}, {es[1]}, {es[2]}")
    return s + ["BODY -1"]


def wrap(script, limit=200):
    out = []
    for line in script.split("\n"):
        while len(line) > limit:
            cut = line.rfind(",", 0, limit)
            if cut <= 0: break
            out.append(line[:cut + 1]); line = "    " + line[cut + 1:].lstrip()
        out.append(line)
    return "\n".join(out)


def _cd(t): return f"<![CDATA[{t}]]>"
def _param(tag, name, desc, val): return f'<{tag} Name="{name}"><Description>{_cd(chr(34)+desc+chr(34))}</Description><Value>{val}</Value></{tag}>'
def _sect(tag, body): return f'<{tag} SectVersion="20" SectionFlags="0" SubIdent="0">{_cd(body)}</{tag}>'


def bake_plan(parts, res=0.0015, min_area=6e-4, smooth=0.002):
    """Hidden-line top view from the ORIGINAL parts: z-buffer from above with a part-id per pixel,
    then trace each part's VISIBLE region and the overall silhouette. Returns (outline, inner) polylines (m)."""
    import contourpy
    lo = np.min([p.bounds[0] for p in parts], 0); hi = np.max([p.bounds[1] for p in parts], 0)
    W, H = int(np.ceil((hi[0] - lo[0]) / res)) + 3, int(np.ceil((hi[1] - lo[1]) / res)) + 3
    zb = np.full((H, W), -np.inf); pid = np.full((H, W), -1)
    for i, p in enumerate(parts):
        T = p.vertices[p.faces]
        for t in T:
            xy = (t[:, :2] - lo[:2]) / res + 1; z = t[:, 2]
            x0, y0 = np.maximum(np.floor(xy.min(0)).astype(int), 0); x1, y1 = np.minimum(np.ceil(xy.max(0)).astype(int), [W - 1, H - 1])
            if x1 < x0 or y1 < y0: continue
            X, Y = np.meshgrid(np.arange(x0, x1 + 1) + .5, np.arange(y0, y1 + 1) + .5)
            (ax, ay), (bx, by), (cx, cy) = xy; den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(den) < 1e-12: continue
            w0 = ((by - cy) * (X - cx) + (cx - bx) * (Y - cy)) / den; w1 = ((cy - ay) * (X - cx) + (ax - cx) * (Y - cy)) / den
            m = (w0 >= -1e-6) & (w1 >= -1e-6) & (1 - w0 - w1 >= -1e-6)
            zz = w0 * z[0] + w1 * z[1] + (1 - w0 - w1) * z[2]
            sub = zb[y0:y1 + 1, x0:x1 + 1]; up = m & (zz > sub); sub[up] = zz[up]; pid[y0:y1 + 1, x0:x1 + 1][up] = i

    def trace(mask):
        polys = []
        for ln in contourpy.contour_generator(z=mask.astype(float)).lines(0.5):
            if len(ln) < 4: continue
            pts = ln * res + lo[:2] - res          # pixel -> model (m)
            pg = Polygon(pts).buffer(0)
            if pg.is_empty or pg.area < min_area: continue
            pg = pg.buffer(smooth, join_style=1).buffer(-smooth, join_style=1).simplify(res * 1.2)   # round off pixel steps
            for g in ([pg] if pg.geom_type == "Polygon" else pg.geoms):
                if g.area >= min_area: polys.append(np.array(g.exterior.coords)[:-1])
        return polys

    outline = trace(pid >= 0)
    inner = [pl for i in np.unique(pid[pid >= 0]) for pl in trace(pid == i)]
    return outline, inner


def library_xml(title, ext, fits, tol, plan2d):
    s3 = [f"! {title} - hybrid prism/box/mesh, generated offline", "PEN gs_cont_pen", "RESOL 16",
          "IF iDetLevel3D = 2 THEN", "  MATERIAL matBody", f"  BLOCK {f(ext[0])}, {f(ext[1])}, {f(ext[2])}",
          "  END", "ENDIF", "ADD -A/2 + A/2, 0, 0", "DEL 1"]
    for c in fits:
        s3.append(f"MATERIAL {c['mat']}  ! {c['name']} -> {c['kind']}")
        s3 += gdl_prism(c) if c["kind"] == "prism" else gdl_box(c) if c["kind"] == "box" else gdl_mesh(c["mesh"])
    s3 += [f"HOTSPOT {f(x)}, {f(y)}, {f(z)}" for x in (0, ext[0]) for y in (0, ext[1]) for z in (0, ext[2])]
    outline, inner = plan2d
    poly = lambda pts: "  POLY2_ " + f"{len(pts)}, 1, " + ", ".join(f"{f(x)}, {f(y)}, 1" for x, y in pts)
    s2 = ["IF bProject2D THEN", "  PEN gs_cont_pen", "  PROJECT2 3, 270, 2", "ELSE",
          "  PEN gs_inner_pen"] + [poly(p) for p in inner] + ["  PEN gs_cont_pen"] + [poly(p) for p in outline]
    s2 += ["ENDIF"] + [f"HOTSPOT2 {f(x)}, {f(y)}" for x in (0, ext[0]) for y in (0, ext[1])]
    params = "\n".join([
        _param("Length", "A", "Width", f(ext[0])), _param("Length", "B", "Depth", f(ext[1])),
        _param("Length", "ZZYZX", "Height", f(ext[2])),
        _param("PenColor", "gs_cont_pen", "Contour Pen (outline)", "1"),
        _param("PenColor", "gs_inner_pen", "Inner Line Pen", "3"),
        _param("Integer", "iDetLevel3D", "3D Detail (1 Detailed, 2 Block)", "1"),
        _param("Boolean", "bProject2D", "2D: live PROJECT2 instead of baked outline", "0"),
        _param("Material", "matBody", "Leather / cushions", "1"),
        _param("Material", "matWood", "Plywood shells", "1"),
        _param("Material", "matMetal", "Base / metal", "1")])
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<Symbol IsArchivable="false" IsPlaceable="true" MainGUID="{str(uuid.uuid4()).upper()}" MigrationValue="Normal" Owner="0" Signature="0" Version="46">
<Ancestry SectVersion="1" SectionFlags="0" SubIdent="0" Template="false"><MainGUID>{ANCESTOR}</MainGUID></Ancestry>
<CalledMacros SectVersion="2" SectionFlags="0" SubIdent="0"></CalledMacros>
<ParamSection SectVersion="27" SectionFlags="0" SubIdent="0">
<ParamSectHeader><AutoHotspots>false</AutoHotspots><StatBits><STBit_FixSize/></StatBits>
<WDLeftFrame>0</WDLeftFrame><WDRightFrame>0</WDRightFrame><WDTopFrame>0</WDTopFrame><WDBotFrame>0</WDBotFrame>
<LayFlags>65535</LayFlags><WDMirrorThickness>0</WDMirrorThickness><WDWallInset>0</WDWallInset></ParamSectHeader>
<Parameters>
{params}
</Parameters>
</ParamSection>
{_sect("Script_1D", "")}
{_sect("Script_2D", wrap(chr(10).join(s2)))}
{_sect("Script_3D", wrap(chr(10).join(s3)))}
{_sect("Script_PR", "")}
{_sect("Script_UI", "")}
{_sect("Script_VL", "VALUES \"iDetLevel3D\" 1, 2")}
<Comment SectVersion="20" SectionFlags="0" SubIdent="0">{_cd("Hybrid simplifier test")}</Comment>
<Keywords SectVersion="20" SectionFlags="0" SubIdent="0">{_cd("AI object creator")}</Keywords>
</Symbol>
'''


# ---------- pipeline ----------
def load_parts(path):
    m = trimesh.load(path, force="mesh")
    m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))  # glTF Y-up -> Z-up
    m.apply_translation(-m.bounds[0])                                                # min corner at origin
    return m, [p for p in m.split(only_watertight=False) if len(p.faces) > 0]


def role(p):
    if p.bounds[1][2] < 0.265: return "matMetal"
    return "matBody" if len(p.faces) >= 300 else "matWood"


def simplify(parts, tol):
    fits = []
    for i, p in enumerate(parts):
        if p.extents.max() < 0.004: continue      # sub-4 mm specks
        c = best_fit(p, tol); c["name"] = f"part{i:02d}"; c["mat"] = role(p); c["src_faces"] = len(p.faces)
        fits.append(c)
    return fits


def compile_gsm(title, xml, outdir):
    tmp = tempfile.mkdtemp(); xd = os.path.join(tmp, "xml"); gd = os.path.join(tmp, "gsm"); os.makedirs(xd)
    open(os.path.join(xd, title + ".xml"), "w", encoding="utf-8").write(xml)
    r = subprocess.run([CONVERTER, "convertlibrary", "-l", "UTF8", "-reportlevel", "2", "-interpret", xd, gd],
                       capture_output=True, text=True)
    g = os.path.join(gd, title + ".gsm")
    if not os.path.exists(g): raise RuntimeError(r.stdout[-3000:] + r.stderr[-2000:])
    os.makedirs(outdir, exist_ok=True); shutil.copy(g, outdir); shutil.copy(os.path.join(xd, title + ".xml"), outdir)
    return os.path.join(outdir, title + ".gsm"), r.stdout


if __name__ == "__main__":
    src, out, title = sys.argv[1], sys.argv[2], sys.argv[3]
    tol = float(sys.argv[4]) if len(sys.argv) > 4 else 0.008
    m, parts = load_parts(src)
    plan2d = bake_plan(parts)
    while True:
        fits = simplify(parts, tol)
        gsm, log = compile_gsm(title, library_xml(title, m.extents, fits, tol, plan2d), out)
        size = os.path.getsize(gsm)
        if size <= BUDGET: break
        tol *= 1.5; print("over budget", size, "-> tol", tol)
    rep = dict(tol_mm=tol * 1000, gsm_bytes=size, src_faces=len(m.faces),
               out_faces=int(sum(len(c["mesh"].faces) for c in fits)),
               modes={k: sum(c["kind"] == k for c in fits) for k in ("prism", "box", "mesh")},
               parts=[dict(name=c["name"], kind=c["kind"], axis=AX[c["axis"]] if "axis" in c else None,
                           err_mm=round(c["err"] * 1000, 1), src=c["src_faces"], out=len(c["mesh"].faces),
                           mat=c["mat"]) for c in fits],
               warnings=[l for l in log.splitlines() if "rror" in l or "arning" in l][:20])
    json.dump(rep, open(os.path.join(out, "report.json"), "w"), indent=1)
    import pickle; pickle.dump(dict(orig=m, plan2d=plan2d, fits=[(c["kind"], c["mesh"]) for c in fits]), open(os.path.join(out, "fits.pkl"), "wb"))
    print(json.dumps({k: v for k, v in rep.items() if k != "parts"}, indent=1))
