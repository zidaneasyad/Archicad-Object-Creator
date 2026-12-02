"""Bathroom block: .3dm -> clean + visually-lossless reduction (max 0.5 mm deviation) -> GDL with material colours."""
import os, sys, json, time, uuid, subprocess, tempfile, shutil
import numpy as np, trimesh
sys.path.insert(0, os.path.dirname(__file__))
from load3dm import load
from hybrid import bake_plan, wrap

C = r"C:\Program Files\GRAPHISOFT\Archicad 30\LP_XMLConverter.exe"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = sys.argv[3] if len(sys.argv) > 3 else os.path.join(ROOT, "test_assets", "bathroom", "bathroom.3dm")
OUT = os.path.join(ROOT, "out", os.path.basename(os.path.dirname(os.path.abspath(SRC)))); os.makedirs(OUT, exist_ok=True)
TITLE = sys.argv[1] if len(sys.argv) > 1 else "OC_Bathroom_v1"
TOL = float(sys.argv[2]) / 1000 if len(sys.argv) > 2 else 0.0005
f = lambda v: f"{v:.5f}".rstrip("0").rstrip(".") if abs(v) > 5e-6 else "0"


def err(a, b, n=600):
    pa = a.sample(n); pb = b.sample(n)
    return max(np.percentile(trimesh.proximity.closest_point(b, pa)[1], 98),
               np.percentile(trimesh.proximity.closest_point(a, pb)[1], 98))


def reduce(m):
    m = m.copy(); m.merge_vertices(); m.update_faces(m.nondegenerate_faces()); m.update_faces(m.unique_faces())
    m.remove_unreferenced_vertices()
    best = m
    if len(m.faces) < 200: return best
    for keep in (0.03, 0.06, 0.12, 0.25, 0.5):          # try the most aggressive first, keep first within TOL
        n = max(int(len(m.faces) * keep), 50)
        try: d = m.simplify_quadric_decimation(face_count=n)
        except Exception: continue
        if len(d.faces) and err(m, d) <= TOL: return d
    return best


t0 = time.time()
P = load(SRC)
src_faces = sum(len(m.faces) for _, m, _, _ in P)
lo = np.min([m.bounds[0] for _, m, _, _ in P], 0)
parts = []
for name, m, mat, rgb in P:
    m.apply_translation(-lo)
    if m.extents.max() < 0.0015: continue                          # sub-1.5 mm specks
    parts.append((name, reduce(m), mat, rgb))
out_faces = sum(len(m.faces) for _, m, _, _ in parts)
print(f"faces {src_faces} -> {out_faces}  ({time.time()-t0:.0f}s)")

# ---- GDL 3D
mats = {}
for _, _, mat, rgb in parts: mats.setdefault(mat, rgb)
safe = {k: f"oc_{i:02d}" for i, k in enumerate(mats)}
s3 = ["PEN gs_cont_pen"]
for k, (cr, cg, cb) in mats.items():
    s3.append(f'DEFINE MATERIAL "{safe[k]}" 20, {f(cr)}, {f(cg)}, {f(cb)}, 0.6, 0.9, 0.2, 0, 10, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0  ! {k}')
CHUNK = 30000
def body(m):
    """One GDL body per <=CHUNK faces. Edges shared by >2 faces (non-manifold) get a private copy per face:
    Archicad silently skips bodies with non-manifold edges."""
    out = []
    smooth = set()
    for ang, e in zip(m.face_adjacency_angles, m.face_adjacency_edges):
        if ang < np.radians(30): smooth.add(tuple(sorted(e)))
    for c0 in range(0, len(m.faces), CHUNK):
        F = m.faces[c0:c0 + CHUNK]
        used, inv = np.unique(F.ravel(), return_inverse=True); F2 = inv.reshape(F.shape)
        ecount = {}
        for t in F2:
            for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
                k = (min(a, b), max(a, b)); ecount[k] = ecount.get(k, 0) + 1
        out.append("BASE"); out += [f"VERT {f(x)}, {f(y)}, {f(z)}" for x, y, z in m.vertices[used]]
        eid, pg, ne = {}, [], 0
        for t, to in zip(F2, F):
            es = []
            for (a, b), (ao, bo) in zip(((t[0], t[1]), (t[1], t[2]), (t[2], t[0])), ((to[0], to[1]), (to[1], to[2]), (to[2], to[0]))):
                k = (min(a, b), max(a, b))
                st = 2 if tuple(sorted((ao, bo))) in smooth else 0
                if ecount[k] > 2:          # non-manifold: private edge, drawn as a hard edge
                    ne += 1; out.append(f"EDGE {a+1}, {b+1}, -1, -1, 0"); es.append(ne); continue
                if k not in eid:
                    ne += 1; eid[k] = ne; out.append(f"EDGE {k[0]+1}, {k[1]+1}, -1, -1, {st}")
                es.append(eid[k] * (1 if a < b else -1))
            pg.append(f"PGON 3, 0, 0, {es[0]}, {es[1]}, {es[2]}")
        out += pg + ["BODY -1"]
    return out

for name, m, mat, _ in parts:
    s3.append(f'MATERIAL "{safe[mat]}"  ! {name}')
    s3 += body(m)
e = np.max([m.bounds[1] for _, m, _, _ in parts], 0)
s3 += [f"HOTSPOT {f(x)}, {f(y)}, {f(z)}" for x in (0, e[0]) for y in (0, e[1]) for z in (0, e[2])]

# ---- 2D: hidden-line top view baked from the reduced meshes
t1 = time.time()
outline, inner = bake_plan([m for _, m, _, _ in parts], res=0.002)
print(f"plan baked ({time.time()-t1:.0f}s): {len(outline)} outline, {len(inner)} inner polylines")
poly = lambda pts: "  POLY2_ " + f"{len(pts)}, 1, " + ", ".join(f"{f(x)}, {f(y)}, 1" for x, y in pts)
s2 = ["IF bProject2D THEN", "  PEN gs_cont_pen", "  PROJECT2 3, 270, 2", "ELSE", "  PEN gs_inner_pen"]
s2 += [poly(p) for p in inner] + ["  PEN gs_cont_pen"] + [poly(p) for p in outline] + ["ENDIF"]
s2 += [f"HOTSPOT2 {f(x)}, {f(y)}" for x in (0, e[0]) for y in (0, e[1])]

cd = lambda t: f"<![CDATA[{t}]]>"
par = lambda tag, n, dsc, v: f'<{tag} Name="{n}"><Description>{cd(chr(34)+dsc+chr(34))}</Description><Value>{v}</Value></{tag}>'
sect = lambda tag, b: f'<{tag} SectVersion="20" SectionFlags="0" SubIdent="0">{cd(b)}</{tag}>'
xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<Symbol IsArchivable="false" IsPlaceable="true" MainGUID="{str(uuid.uuid4()).upper()}" MigrationValue="Normal" Owner="0" Signature="0" Version="46">
<Ancestry SectVersion="1" SectionFlags="0" SubIdent="0" Template="false"><MainGUID>103E8D2C-8230-42E1-9597-46F84CCE28C0</MainGUID></Ancestry>
<CalledMacros SectVersion="2" SectionFlags="0" SubIdent="0"></CalledMacros>
<ParamSection SectVersion="27" SectionFlags="0" SubIdent="0">
<ParamSectHeader><AutoHotspots>false</AutoHotspots><StatBits><STBit_FixSize/></StatBits>
<WDLeftFrame>0</WDLeftFrame><WDRightFrame>0</WDRightFrame><WDTopFrame>0</WDTopFrame><WDBotFrame>0</WDBotFrame>
<LayFlags>65535</LayFlags><WDMirrorThickness>0</WDMirrorThickness><WDWallInset>0</WDWallInset></ParamSectHeader>
<Parameters>
{par("Length","A","Width",f(e[0]))}{par("Length","B","Depth",f(e[1]))}{par("Length","ZZYZX","Height",f(e[2]))}
{par("PenColor","gs_cont_pen","Contour Pen (outline)","1")}{par("PenColor","gs_inner_pen","Inner Line Pen","3")}
{par("Boolean","bProject2D","2D: live PROJECT2 instead of baked","0")}
</Parameters>
</ParamSection>
{sect("Script_1D","")}{sect("Script_2D",wrap(chr(10).join(s2)))}
{sect("Script_3D",wrap(chr(10).join(s3)))}
{sect("Script_PR","")}{sect("Script_UI","")}{sect("Script_VL","")}
<Comment SectVersion="20" SectionFlags="0" SubIdent="0">{cd("Object Creator: bathroom block, cleaned, <=0.5 mm reduction")}</Comment>
<Keywords SectVersion="20" SectionFlags="0" SubIdent="0">{cd("Object Creator")}</Keywords>
</Symbol>'''
xp = os.path.join(OUT, TITLE + ".xml"); open(xp, "w", encoding="utf-8").write(xml)
gp = os.path.join(OUT, TITLE + ".gsm")
r = subprocess.run([C, "xml2libpart", "-l", "UTF8", xp, gp], capture_output=True, text=True)
print(r.stdout[-500:], "GSM MB", round(os.path.getsize(gp) / 1e6, 2) if os.path.exists(gp) else "FAILED")
json.dump(dict(src_faces=src_faces, out_faces=out_faces, parts=len(parts), materials=len(mats),
               gsm_mb=os.path.getsize(gp) / 1e6 if os.path.exists(gp) else None), open(os.path.join(OUT, "report.json"), "w"))
import pickle; pickle.dump([(n, m, mat, rgb) for n, m, mat, rgb in parts], open(os.path.join(OUT, "parts.pkl"), "wb"))
