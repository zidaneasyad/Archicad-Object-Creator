"""UV calibration object: 4 floor squares (0.5 m) side by side, each with a per-polygon planar texture frame.
Texture quadrants (as an image): top-left C blue, top-right D yellow, bottom-left A red, bottom-right B green.
Correct mapping seen from above: A bottom-left, B bottom-right, C top-left, D top-right, one full copy.
  1: frame axes length = 0.5 (unnormalised), v flipped (1-v)   tex size 1
  2: frame axes length = 0.5,                v not flipped     tex size 1
  3: unit axes,                              v flipped         tex size 0.5
  4: unit axes,                              v not flipped     tex size 0.5"""
import os, uuid, subprocess, tempfile
from PIL import Image, ImageDraw, ImageFont

C = r"C:\Program Files\GRAPHISOFT\Archicad 30\LP_XMLConverter.exe"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "out", "texture_test"); TITLE = "OC_UVCalib_v3"

img_dir = os.path.join(tempfile.mkdtemp(), "img"); os.makedirs(img_dir)
im = Image.new("RGB", (512, 512)); d = ImageDraw.Draw(im)
try: font = ImageFont.truetype("arialbd.ttf", 150)
except OSError: font = ImageFont.load_default()
for (x, y, col, t) in ((0, 0, (40, 90, 220), "C"), (256, 0, (240, 210, 30), "D"),
                       (0, 256, (220, 40, 40), "A"), (256, 256, (40, 170, 60), "B")):
    d.rectangle([x, y, x + 255, y + 255], fill=col); d.text((x + 80, y + 40), t, fill="white", font=font)
d.rectangle([0, 0, 511, 511], outline="black", width=6)
im.save(os.path.join(img_dir, "calib.jpg"), quality=92)

f = lambda v: f"{v:.4f}".rstrip("0").rstrip(".") if abs(v) > 5e-5 else "0"
S = 0.5
s3 = ['DEFINE TEXTURE "tx1" 1, 1, 1, 0, 0', 'DEFINE TEXTURE "tx05" 1, 0.5, 0.5, 0, 0',
      'DEFINE MATERIAL "m1" 20, 1, 1, 1, 0.6, 0.9, 0.2, 0, 10, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, IND(TEXTURE, "tx1")',
      'DEFINE MATERIAL "m05" 20, 1, 1, 1, 0.6, 0.9, 0.2, 0, 10, 0, 1, 1, 1, 0, 0, 0, 0, 0, 0, IND(TEXTURE, "tx05")']
import math
c30, s30 = math.cos(math.radians(30)), math.sin(math.radians(30))
CASES = [  # (ex, ey, ez, material)  -- origin always at the square's bottom-left corner
    ((.5, 0, 0), (0, .5, 0), (0, 0, .01), "m1"),                       # 1 baseline (= old square 1)
    ((.25, 0, 0), (0, .25, 0), (0, 0, .01), "m1"),                     # 2 X/Y half length
    ((1, 0, 0), (0, 1, 0), (0, 0, .01), "m1"),                         # 3 X/Y double length
    ((.5, 0, 0), (0, .5, 0), (0, 0, .01), "m05"),                      # 4 texture size 0.5
    ((.5*c30, .5*s30, 0), (-.5*s30, .5*c30, 0), (0, 0, .01), "m1"),    # 5 frame rotated 30 deg
    ((.5, 0, 0), (.25, .5, 0), (0, 0, .01), "m1"),                     # 6 sheared Y axis
    ((.5, 0, 0), (0, .5, 0), (0, 0, .5), "m1"),                        # 7 Z length 0.5
    ((1, 0, 0), (0, 1, 0), (0, 0, 1), "m1"),                           # 8 all axes length 1
]
for i, (ex, ey, ez, mat) in enumerate(CASES):
    x0 = i * (S + 0.1)
    corners = [(x0, 0), (x0 + S, 0), (x0 + S, S), (x0, S)]
    O = (x0, 0, 0)
    pt = lambda a: ", ".join(f(O[j] + a[j]) for j in range(3))
    s3 += [f'MATERIAL "{mat}"', "BASE"] + [f"VERT {f(x)}, {f(y)}, 0" for x, y in corners]
    s3 += ["EDGE 1, 2, -1, -1, 0", "EDGE 2, 3, -1, -1, 0", "EDGE 3, 4, -1, -1, 0", "EDGE 4, 1, -1, -1, 0"]
    s3.append(f"PGON{{2}} 4, 0, 0, 6, {pt((0,0,0))}, {pt(ex)}, {pt(ey)}, {pt(ez)}, 1, 2, 3, 4")
    s3.append("BODY -1")
    s3.append(f'ADD {f(x0 + S/2 - 0.03)}, -0.12, 0'); s3.append(f'TEXT 0.002, 0, "{i+1}"'); s3.append("DEL 1")
s3 = [s for s in s3 if not s.startswith("TEXT")] + []
s2 = [f'TEXT2 {f(i*(S+0.1)+S/2)}, -0.1, "{i+1}"' for i in range(8)] + ["PROJECT2 3, 270, 2"]

cd = lambda t: f"<![CDATA[{t}]]>"
sect = lambda tag, b: f'<{tag} SectVersion="20" SectionFlags="0" SubIdent="0">{cd(b)}</{tag}>'
par = lambda tag, n, dsc, v: f'<{tag} Name="{n}"><Description>{cd(chr(34)+dsc+chr(34))}</Description><Value>{v}</Value></{tag}>'
xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<Symbol IsArchivable="false" IsPlaceable="true" MainGUID="{str(uuid.uuid4()).upper()}" MigrationValue="Normal" Owner="0" Signature="0" Version="46">
<Ancestry SectVersion="1" SectionFlags="0" SubIdent="0" Template="false"><MainGUID>103E8D2C-8230-42E1-9597-46F84CCE28C0</MainGUID></Ancestry>
<CalledMacros SectVersion="2" SectionFlags="0" SubIdent="0"></CalledMacros>
<ParamSection SectVersion="27" SectionFlags="0" SubIdent="0">
<ParamSectHeader><AutoHotspots>false</AutoHotspots><StatBits><STBit_FixSize/></StatBits>
<WDLeftFrame>0</WDLeftFrame><WDRightFrame>0</WDRightFrame><WDTopFrame>0</WDTopFrame><WDBotFrame>0</WDBotFrame>
<LayFlags>65535</LayFlags><WDMirrorThickness>0</WDMirrorThickness><WDWallInset>0</WDWallInset></ParamSectHeader>
<Parameters>{par("Length","A","Width","4.7")}{par("Length","B","Depth","0.5")}{par("Length","ZZYZX","Height","0.01")}</Parameters>
</ParamSection>
{sect("Script_1D","")}{sect("Script_2D",chr(10).join(s2))}{sect("Script_3D",chr(10).join(s3))}
{sect("Script_PR","")}{sect("Script_UI","")}{sect("Script_VL","")}
<GDLPict MIME="image/jpeg" SectVersion="19" SectionFlags="0" SubIdent="1" path="calib.jpg"/>
<Comment SectVersion="20" SectionFlags="0" SubIdent="0">{cd("UV calibration")}</Comment>
<Keywords SectVersion="20" SectionFlags="0" SubIdent="0">{cd("Object Creator")}</Keywords>
</Symbol>'''
xp = os.path.join(OUT, TITLE + ".xml"); open(xp, "w", encoding="utf-8").write(xml)
gp = os.path.join(OUT, TITLE + ".gsm")
r = subprocess.run([C, "xml2libpart", "-l", "UTF8", "-img", img_dir, xp, gp], capture_output=True, text=True)
print(r.stdout[-800:], os.path.exists(gp))
im.save(os.path.join(OUT, "calib_texture.png"))
