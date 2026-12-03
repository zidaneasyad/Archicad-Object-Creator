# Archicad Object Creator

**Step-by-step guides for architects: [macOS guide](docs/GUIDE_MAC.md) | [Windows guide](docs/GUIDE_WINDOWS.md)** (v1 stays downloadable: tags `v1.0.1` / `v1.1.0`, branch `v1`)

*Developed by Zidane Asyad as part of R&D on AI in architecture workflows at
[ENZYME APD](https://github.com/ENZYME-APD), Graphisoft/Archicad partner and maker of the Tapir add-on.*

Archicad Object Creator turns almost any 3D file (OBJ, FBX, glTF/GLB, 3DM, IFC, ...) into a native Archicad 30
library object (`.gsm`) and adds it to the library of your open project. It fits the mesh to Archicad's 2 MB
library-part budget with three levels of detail, bakes a faithful 2D plan symbol (hidden-line) from the original
geometry, keeps textures, exposes the same settings as Archicad's own 3D import, and embeds the result through the
Tapir add-on. It is standalone: no Rhino, SketchUp or Blender needed.

![Object Creator: original vs optimised, 51,653 → 2,071 faces](docs/img/ui_3d.png)

| Source model in Rhino (textured, deliberately messy) | Full hidden-line 2D plan, as baked into the .gsm |
|---|---|
| ![source](docs/img/sample_source_rhino.png) | ![plan](docs/img/ui_plan.png) |

*Sample: "Rockingchair 01" from [Poly Haven](https://polyhaven.com/a/Rockingchair_01) (CC0), saved as a deliberately
messy Rhino 8 file (4× over-tessellated, hidden duplicate seat, mirrored blocks, junk fragments, embedded texture).
Object Creator drops the junk, builds 3 LODs with a textured Detailed level and a full 2D plan in 1.8 MB.*

## Features

- **Formats:** `.obj .fbx .glb .gltf .stl .dae .3ds .ply .3dm .ifc .off` (Rhino 3DM is read without Rhino, incl. embedded textures).
- **Three levels of detail in one object:** Detailed (faithful), Medium (hybrid fit at your tolerance), Simple
  (coarser). Archicad picks one through the object's *Detail Level 3D* setting (Auto / Detailed / Medium / Simple / Block).
- **Faithful 2D and sections:** the floor plan symbol and sections/elevations always use the Detailed geometry; plan
  lines are a hidden-line bake of the ORIGINAL mesh (silhouette, creases, part borders), not of the simplified one.
- **Textures and colours:** image textures are kept with exact UV mapping; flat colours are read from materials,
  layers or display colours; optional Archicad surface per material.
- **Native-like settings:** 2D representation (fill, pens), floor plan display (Projected / Symbolic, projection
  range, overhead line style, cut height), 3D representation (smooth edges, face edges), grouped like Archicad's own objects.
- **Budget aware:** hard 2 MB `.gsm` limit; hybrid fitting picks the cheapest of prism / box / decimated mesh per part.
- **Send to Archicad:** embeds the `.gsm` (and textures) into the library of the open project via
  [Tapir](https://github.com/ENZYME-APD/tapir-archicad-automation), with versioned names so nothing is overwritten.
- Live side-by-side preview (original vs optimised), Top/Front/Side/Iso views, deviation heatmap.

## Requirements

- Windows 10/11 x64, or macOS 14+ (Apple Silicon or Intel), and a web browser.
- **Archicad 30** (its `LP_XMLConverter` compiles the `.gsm`; found automatically, or set `OC_LPXML`).
- The **Tapir add-on for Archicad 30** for *Send to Archicad*: <https://github.com/ENZYME-APD/tapir-archicad-automation>.
- No Rhino needed.

## Installation

Object Creator v2 runs as a small local server and opens in your web browser. No Qt window, no admin rights.

| | macOS 14+ (Apple Silicon / Intel) | Windows 10/11 x64 |
|---|---|---|
| **A. One-click installer (recommended)** | [`install/ObjectCreator-Mac.command`](install/ObjectCreator-Mac.command), right-click > Open. Installs uv + Python 3.12 + the app, adds `~/Applications/Object Creator.app` | [`install/ObjectCreator-Windows.bat`](install/ObjectCreator-Windows.bat), double-click. Installs uv + Python 3.12 + the app, adds Start-menu and desktop shortcuts |
| **B. Prebuilt download** | macOS zip from [Releases](../../releases) (unsigned: right-click > Open) | `ObjectCreator-windows-x64.zip` from [Releases](../../releases) (SmartScreen: More info > Run anyway) |
| **C. Archicad Tapir palette** | `tapir/ObjectCreator_Tapir.py` (needs Python 3.12) | `tapir/ObjectCreator_Tapir.py` (needs Python 3.12) |
| **Step-by-step guide** | [docs/GUIDE_MAC.md](docs/GUIDE_MAC.md) | [docs/GUIDE_WINDOWS.md](docs/GUIDE_WINDOWS.md) |

Re-running the installer updates the app. Install another version with `ObjectCreator-Mac.command <branch-or-tag>`
or `ObjectCreator-Windows.bat <branch-or-tag>` (default `main`).

**v1 (Qt desktop app) is still available:** download the `v1.0.1` or `v1.1.0` release, or use the
[`v1` branch](../../tree/v1).

### From source (developers)
```
python -m venv .venv             # Python 3.12 (or: uv venv --python 3.12)
.venv\Scripts\activate           # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt  # or: uv pip install -r requirements.txt
python -m objcreator             # optional: python -m objcreator path/to/file.glb
```

## Usage

1. **Open...** a 3D file. The window shows the original and the optimised result side by side.
2. Check **Unit / Up axis / Rotate Z** in the import settings. *Detected* shows what was guessed (a wrong unit is the
   usual cause of a huge or tiny object).
3. Choose the default **Detail level** and the Medium tolerance. Optional: *Faithful 2D && sections*, Simple tolerance factor.
4. *More options*: plan quality (Full / Compressed), plan display, projection, fills and pens, edge options.
5. Check the **Materials** list (colour or texture per material).
6. Set the **Archicad name** (library part name; default = file name).
7. **Build GSM** writes the `.gsm` to the output folder (default `~/ObjectCreator_out`). Read the NOTES box for budget warnings.
8. **Send to Archicad** embeds it into the open project's library (it does not place it). Then pick it in Archicad's
   **Object tool** library list and click to place.

The chip in the header shows the Archicad connection; click it to rescan.

## Settings reference

| Setting | Meaning |
|---|---|
| Unit / Up axis / Rotate Z | Interpretation of the source file (auto-detected by default). |
| Tolerance (Medium) | Max surface error of the Medium level, default 8 mm. |
| Simple tolerance factor | Simple tolerance = Medium x factor (default 4). |
| Detail level (default) | Value of *Detail Level 3D* the object opens with (default Medium). |
| Faithful 2D && sections | Plan symbol and sections/elevations use Detailed geometry (default on). |
| Plan quality | *Full*: <= 0.7 mm vector hidden-line of the original; *Compressed*: 1.5 mm raster trace. |
| Plan display | Symbolic (baked) or Projected (live Archicad projection). |
| Projection | Entire Element, or To Floor Plan Range (overhead lines dashed above cut height). |
| Show face edges (2D/3D), Smooth edges (3D), Hotspots on bounding box | Object parameters like Archicad's own 3D-import object. |
| Archicad name | Library part name; versioned (`_v2`) on re-send. |

Environment variables: `OC_LPXML` (path to `LP_XMLConverter`), `OC_AC_PORT` (preferred Tapir port),
`OC_FABIENNE` (tests only).

## Known limits

- The macOS build is untested on real hardware (CI-built only); the Tapir-palette route is the recommended Mac path.
- Archicad 30 only.
- The 2 MB library budget squeezes the Detailed level of very dense models (it is decimated just enough, with a warning).
- Verification of `GLOB_CONTEXT`-driven detail switching and fill rendering inside Archicad is still pending.
- `.skp` (SketchUp) is not supported; export to OBJ/glTF/FBX first.
- Unit auto-correction is a heuristic (e.g. a file declared mm whose size implies cm); always verify the size.
- Use Python 3.12: `assimp-py 1.2.0` has no Python 3.11 wheel.

## Building the app

```
powershell -ExecutionPolicy Bypass -File packaging\build_win.ps1   # dist\ObjectCreator\ObjectCreator.exe
bash packaging/build_mac.sh                                        # dist/ObjectCreator.app (ad-hoc signed)
dist\ObjectCreator\ObjectCreator.exe --selftest                    # exit 0 = OK, selftest.log next to the exe
```
`--selftest` generates a procedural chair, so no asset files are needed. Pushing a `v*` tag makes CI build both
platforms and attach the zips to a GitHub Release.

## Project layout

```
objcreator/              loaders, colour, simplify (fitting/LOD), plan2d, gdl (XML), build, archicad (Tapir), ui/
objcreator/testobject.py procedural test chair (used by --selftest and tests)
tapir/                   ObjectCreator_Tapir.py launcher for the Tapir palette
packaging/               PyInstaller spec, build scripts, icons
prototype/               early research scripts (reference only)
tests/                   pytest suite
docs/                    OS guides + screenshots
CONTRACT.md              module contract and GDL rules
```

## Contributing / testing

```
pip install -r requirements-dev.txt
QT_QPA_PLATFORM=offscreen python -m pytest -q
```
Tests that need local sample files (`test_assets/`, not in the repo) or Archicad skip automatically; the procedural
pipeline test always runs. Live Archicad tests: set `OC_LIVE_AC=1`. See `CONTRACT.md` for module APIs.

## Author

**Zidane Asyad**, R&D, AI in architecture workflows, [ENZYME APD](https://github.com/ENZYME-APD)
(Graphisoft/Archicad partner). Master's student in Architecture, Universitas Pendidikan Indonesia (UPI).

## License

[MIT](LICENSE), (c) 2026 Zidane Asyad
