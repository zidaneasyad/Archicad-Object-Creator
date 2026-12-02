"""Faithful textured object for AC30 via texture RE-BAKE.
Archicad's per-polygon planar mapping (PGON{2}, wrap 6) only allows a RIGID frame (origin + direction vectors,
normalised) and a texture size in metres. Source UVs are affine (stretch/shear) per triangle, so: flatten each
triangle isometrically, pack into a new atlas, copy its pixels from the source texture, map it rigidly."""
import os, sys, uuid, subprocess, tempfile, shutil, math
import numpy as np, trimesh
from PIL import Image

C = r"C:\Program Files\GRAPHISOFT\Archicad 30\LP_XMLConverter.exe"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "test_assets", "lounge_chair", "chair.gltf")
TEX = os.path.join(ROOT, "test_assets", "lounge_chair", "textures", "mid_century_lounge_chair_diff_1k.jpg")
OUT = os.path.join(ROOT, "out", "texture_test"); os.makedirs(OUT, exist_ok=True)
TITLE = sys.argv[1] if len(sys.argv) > 1 else "OC_TexBake_v1"
MAX_PX = int(sys.argv[2]) if len(sys.argv) > 2 else 2048
PAD = 2
f = lambda v: f"{v:.5f}".rstrip("0").rstrip(".") if abs(v) > 5e-6 else "0"

m = trimesh.load(SRC, force="mesh")
m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
m.apply_translation(-m.bounds[0])
m.update_faces(m.nondegenerate_faces()); m.remove_unreferenced_vertices()
V, F, UVs = m.vertices, m.faces, m.visual.uv
src = np.asarray(Image.open(TEX).convert("RGB")); Hs, Ws = src.shape[:2]

# --- 1. isometric flattening per triangle
T = V[F]; X = T[:, 1] - T[:, 0]; X /= np.linalg.norm(X, axis=1, keepdims=True) + 1e-15
N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]); N /= np.linalg.norm(N, axis=1, keepdims=True) + 1e-15
Y = np.cross(N, X)
Q = np.stack([np.einsum("tij,tj->ti", T - T[:, :1], X), np.einsum("tij,tj->ti", T - T[:, :1], Y)], -1)  # (t,3,2) metres
qmin = Q.min(1); size = Q.max(1) - qmin

# --- 2. density so the shelf-packed atlas fits MAX_PX
area = (size[:, 0] * size[:, 1]).sum()
d = MAX_PX / math.sqrt(area * 1.6)            # px per metre (first guess)
def pack(d):
    wpx = np.ceil(size * d).astype(int) + 2 * PAD
    W = MAX_PX; order = np.argsort(-wpx[:, 1]); pos = np.zeros((len(F), 2), int)
    x = y = rowh = 0
    for i in order:
        w, h = wpx[i]
        if x + w > W: x, y, rowh = 0, y + rowh, 0
        pos[i] = (x, y); x += w; rowh = max(rowh, h)
    return pos, wpx, y + rowh
while True:
    pos, wpx, H = pack(d)
    if H <= MAX_PX: break
    d *= 0.95
H = MAX_PX; W = MAX_PX
print(f"density {d:.0f} px/m ({1000/d:.1f} mm/px), atlas {W}x{H}")

# --- 3. bake: every pixel of each island samples the source texture via barycentrics (extrapolated into padding)
atlas = np.zeros((H, W, 3), np.uint8)
for t in range(len(F)):
    (x0, y0), (w, h) = pos[t], wpx[t]
    px = np.arange(w) + 0.5; py = np.arange(h) + 0.5
    PX, PY = np.meshgrid(px, py)
    # island pixel -> flattened metres (island origin = qmin - PAD px); y measured from island bottom
    mx = (PX - PAD) / d + qmin[t, 0]; my = (h - PY - PAD) / d + qmin[t, 1]
    a, b, c = Q[t]
    M = np.array([[b[0] - a[0], c[0] - a[0]], [b[1] - a[1], c[1] - a[1]]])
    if abs(np.linalg.det(M)) < 1e-14: continue
    l1, l2 = np.linalg.solve(M, np.stack([mx.ravel() - a[0], my.ravel() - a[1]]))
    uv = UVs[F[t, 0]] + np.outer(l1, UVs[F[t, 1]] - UVs[F[t, 0]]) + np.outer(l2, UVs[F[t, 2]] - UVs[F[t, 0]])
    sx = np.clip((uv[:, 0] % 1) * Ws, 0, Ws - 1).astype(int); sy = np.clip((uv[:, 1] % 1) * Hs, 0, Hs - 1).astype(int)  # glTF v down
    atlas[y0:y0 + h, x0:x0 + w] = src[sy, sx].reshape(h, w, 3)

# --- 4. rigid frame per triangle. Image row 0 is the TOP; Archicad v=0 is the image BOTTOM.
texW, texH = W / d, H / d
# island bottom-left in atlas metres (v from image bottom):
ox = pos[:, 0] / d + PAD / d; oy = (H - (pos[:, 1] + wpx[:, 1])) / d + PAD / d
O = T[:, 0] + (-(qmin[:, 0]) + 0)[:, None] * X  # placeholder, replaced below
# point P maps to atlas metres (u,v) = ((P-T0).X - qmin_x + ox, (P-T0).Y - qmin_y + oy); origin O where (u,v)=(0,0):
O = T[:, 0] - (ox - qmin[:, 0])[:, None] * X - (oy - qmin[:, 1])[:, None] * Y

img_dir = os.path.join(tempfile.mkdtemp(), "img"); os.makedirs(img_dir)
Image.fromarray(atlas).save(os.path.join(img_dir, "ocAtlas.jpg"), quality=85)
Image.fromarray(atlas).save(os.path.join(OUT, TITLE + "_atlas.jpg"), quality=85)

# --- 5. GDL
smooth = set()
for ang, e in zip(m.face_adjacency_angles, m.face_adjacency_edges):
    if ang < np.radians(30): smooth.add(tuple(sorted(e)))
g = lambda p: ", ".join(f(c) for c in p)
s3 = [f'DEFINE TEXTURE "ocAtlas" 1, {f(texW)}, {f(texH)}, 0, 0',
      'DEFINE MATERIAL "ocMat" 20, 1, 1, 1, 0.6, 0.9, 0.2, 0, 10, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, IND(TEXTURE, "ocAtlas")',
      'IF bUseTex THEN', '  MATERIAL "ocMat"', 'ELSE', '  MATERIAL matBody', 'ENDIF', 'PEN gs_cont_pen', 'BASE']
s3 += [f"VERT {f(x)}, {f(y)}, {f(z)}" for x, y, z in V]
eid = {}
for t in F:
    for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
        k = tuple(sorted((a, b)))
        if k not in eid:
            eid[k] = len(eid) + 1; s3.append(f"EDGE {k[0]+1}, {k[1]+1}, -1, -1, {2 if k in smooth else 0}")
for i, t in enumerate(F):
    es = [(eid[tuple(sorted((a, b)))] * (1 if a < b else -1)) for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0]))]
    # origin point, then X, Y, Z as DIRECTION VECTORS (calibration v3 finding)
    s3.append(f"PGON{{2}} 3, 0, 0, 6, {g(O[i])}, {g(X[i])}, {g(Y[i])}, {g(N[i])}, {es[0]}, {es[1]}, {es[2]}")
s3.append("BODY -1")
e = m.extents
s3 += [f"HOTSPOT {f(x)}, {f(y)}, {f(z)}" for x in (0, e[0]) for y in (0, e[1]) for z in (0, e[2])]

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
{par("PenColor","gs_cont_pen","Contour Pen","1")}{par("Boolean","bUseTex","Use embedded texture","1")}
{par("Material","matBody","Fallback surface","1")}
</Parameters>
</ParamSection>
{sect("Script_1D","")}{sect("Script_2D","PROJECT2 3, 270, 2")}
{sect("Script_3D",chr(10).join(s3))}
{sect("Script_PR","")}{sect("Script_UI","")}{sect("Script_VL","")}
<GDLPict MIME="image/jpeg" SectVersion="19" SectionFlags="0" SubIdent="1" path="ocAtlas.jpg"/>
<Comment SectVersion="20" SectionFlags="0" SubIdent="0">{cd("Object Creator: faithful, re-baked texture atlas")}</Comment>
<Keywords SectVersion="20" SectionFlags="0" SubIdent="0">{cd("Object Creator")}</Keywords>
</Symbol>'''
xp = os.path.join(OUT, TITLE + ".xml"); open(xp, "w", encoding="utf-8").write(xml)
gp = os.path.join(OUT, TITLE + ".gsm")
r = subprocess.run([C, "xml2libpart", "-l", "UTF8", "-img", img_dir, xp, gp], capture_output=True, text=True)
print(r.stdout[-600:], "GSM bytes", os.path.getsize(gp) if os.path.exists(gp) else "FAILED")
