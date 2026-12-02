"""Test: faithful-mode chair with its diffuse texture stored INSIDE the .gsm (GDLPict) and per-vertex UVs (TEVE)."""
import os, uuid, shutil, subprocess, tempfile, sys
import numpy as np, trimesh
from PIL import Image

C = r"C:\Program Files\GRAPHISOFT\Archicad 30\LP_XMLConverter.exe"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "test_assets", "lounge_chair", "chair.gltf")
TEX = os.path.join(ROOT, "test_assets", "lounge_chair", "textures", "mid_century_lounge_chair_diff_1k.jpg")
OUT = os.path.join(ROOT, "out", "texture_test"); os.makedirs(OUT, exist_ok=True)
TITLE = sys.argv[1] if len(sys.argv) > 1 else "OC_TexTest_v1"
TEX_PX = int(sys.argv[2]) if len(sys.argv) > 2 else 512

f = lambda v: f"{v:.4f}".rstrip("0").rstrip(".") if abs(v) > 5e-5 else "0"

m = trimesh.load(SRC, force="mesh")
m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
m.apply_translation(-m.bounds[0])
uv = m.visual.uv.copy()
# --- faithful cleanup only (no decimation): degenerate faces, unused verts. Duplicate verts kept: they carry UV seams.
m.update_faces(m.nondegenerate_faces()); m.remove_unreferenced_vertices()
uv = m.visual.uv
V, F = m.vertices, m.faces
print("faces", len(F), "verts", len(V))

# smooth-edge flags from dihedral angles (welded topology for adjacency, seams stay visible otherwise)
smooth = set()
for (a, b), ang, e in zip(m.face_adjacency, m.face_adjacency_angles, m.face_adjacency_edges):
    if ang < np.radians(30): smooth.add(tuple(sorted(e)))

s3 = [f"! {TITLE}: faithful mesh, texture stored in library part (picture index 1), TEVE uv",
      f'DEFINE TEXTURE "ocTex" 1, 1, 1, 0, 0',
      'DEFINE MATERIAL "ocMat" 20, 1, 1, 1, 0.6, 0.9, 0.2, 0, 10, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, IND(TEXTURE, "ocTex")',
      "IF bUseTex THEN", '  MATERIAL "ocMat"', "ELSE", "  MATERIAL matBody", "ENDIF",
      "PEN gs_cont_pen", "BASE"]
MODE = sys.argv[3] if len(sys.argv) > 3 else "teve"     # teve | pgonuv | frame
UV = np.c_[uv[:, 0], 1 - uv[:, 1]]
for (x, y, z), (u, v) in zip(V, UV):
    s3.append(f"TEVE {f(x)}, {f(y)}, {f(z)}, {f(u)}, {f(v)}" if MODE == "teve" else f"VERT {f(x)}, {f(y)}, {f(z)}")
eid = {}
for t in F:
    for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
        k = tuple(sorted((a, b)))
        if k not in eid:
            eid[k] = len(eid) + 1; s3.append(f"EDGE {k[0]+1}, {k[1]+1}, -1, -1, {2 if k in smooth else 0}")
g = lambda p: ", ".join(f(c) for c in p)
for t in F:
    es = [(eid[tuple(sorted((a, b)))] * (1 if a < b else -1)) for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0]))]
    if MODE == "teve":
        s3.append(f"PGON 3, 0, 0, {es[0]}, {es[1]}, {es[2]}")
    elif MODE == "pgonuv":   # wrap 0 + projection type 1024 -> edge, u, v triplets (uv of each edge's start vertex)
        s3.append("PGON{2} 3, 0, 0, 1024, " + ", ".join(f"{e}, {f(UV[t[i]][0])}, {f(UV[t[i]][1])}" for i, e in enumerate(es)))
    else:                    # per-triangle texture frame: P = O + u*ex + v*ey, planar mapping (6) in that frame
        P0, P1, P2 = V[t]; (u0, v0), (u1, v1), (u2, v2) = UV[t]
        M = np.array([[u1 - u0, v1 - v0], [u2 - u0, v2 - v0]])
        n = np.cross(P1 - P0, P2 - P0); n = n / (np.linalg.norm(n) + 1e-12)
        if abs(np.linalg.det(M)) < 1e-10:
            ex, ey, O = np.array([1, 0, 0.]), np.array([0, 1, 0.]), P0
        else:
            ex, ey = np.linalg.solve(M, np.array([P1 - P0, P2 - P0])); O = P0 - u0 * ex - v0 * ey
        s3.append(f"PGON{{2}} 3, 0, 0, 6, {g(O)}, {g(O + ex)}, {g(O + ey)}, {g(O + n * 0.01)}, {es[0]}, {es[1]}, {es[2]}")
# TEVE uv only count when the body's wrap method is 0 with a projection flag (else AC box-maps)
s3 += ["IF iUVproj = 2 THEN", "  COOR{3} 0, 16, 0,0,0, 1,0,0, 0,1,0, 0,0,1",
       "ELSE", "  COOR{3} 0, 4, 0,0,0, 1,0,0, 0,1,0, 0,0,1", "ENDIF", "BODY -1"]
e = m.extents
s3 += [f"HOTSPOT {f(x)}, {f(y)}, {f(z)}" for x in (0, e[0]) for y in (0, e[1]) for z in (0, e[2])]
s2 = ["PROJECT2 3, 270, 2"]

# texture -> picture stored in the part
img_dir = os.path.join(tempfile.mkdtemp(), "img"); os.makedirs(img_dir)
Image.open(TEX).convert("RGB").resize((TEX_PX, TEX_PX), Image.LANCZOS).save(os.path.join(img_dir, "ocTex.jpg"), quality=85)

cd = lambda t: f"<![CDATA[{t}]]>"
par = lambda tag, n, d, v: f'<{tag} Name="{n}"><Description>{cd(chr(34)+d+chr(34))}</Description><Value>{v}</Value></{tag}>'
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
{par("PenColor","gs_cont_pen","Contour Pen","1")}
{par("Boolean","bUseTex","Use embedded texture","1")}
{par("Integer","iUVproj","UV projection: 1 quadratic, 2 linear (normal triangulation)","1")}
{par("Material","matBody","Fallback surface","1")}
</Parameters>
</ParamSection>
{sect("Script_1D","")}
{sect("Script_2D",chr(10).join(s2))}
{sect("Script_3D",chr(10).join(s3))}
{sect("Script_PR","")}
{sect("Script_UI","")}
{sect("Script_VL","")}
<GDLPict MIME="image/jpeg" SectVersion="19" SectionFlags="0" SubIdent="1" path="ocTex.jpg"/>
<Comment SectVersion="20" SectionFlags="0" SubIdent="0">{cd("Object Creator texture test")}</Comment>
<Keywords SectVersion="20" SectionFlags="0" SubIdent="0">{cd("Object Creator")}</Keywords>
</Symbol>
'''
xp = os.path.join(OUT, TITLE + ".xml"); open(xp, "w", encoding="utf-8").write(xml)
gp = os.path.join(OUT, TITLE + ".gsm")
r = subprocess.run([C, "xml2libpart", "-l", "UTF8", "-img", img_dir, xp, gp], capture_output=True, text=True)
print(r.stdout[-1500:], r.stderr[-800:])
if os.path.exists(gp):
    print("GSM bytes", os.path.getsize(gp))
    # round-trip back to XML to prove the picture is really inside
    back = os.path.join(OUT, "roundtrip"); shutil.rmtree(back, ignore_errors=True); os.makedirs(back)
    r2 = subprocess.run([C, "libpart2xml", "-l", "UTF8", "-img", back, gp, os.path.join(back, TITLE + ".xml")], capture_output=True, text=True)
    print("roundtrip files:", os.listdir(back))
