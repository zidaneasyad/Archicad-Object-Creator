# Archicad Object Creator

**Two versions:** **v2** (browser app, recommended) and **v1** (Qt desktop app). See [Which version?](#which-version).
Step-by-step guides, v2: [macOS](docs/GUIDE_MAC.md) | [Windows](docs/GUIDE_WINDOWS.md) ·
v1: [macOS](https://github.com/zidaneasyad/Archicad-Object-Creator/blob/v1/docs/GUIDE_MAC.md) | [Windows](https://github.com/zidaneasyad/Archicad-Object-Creator/blob/v1/docs/GUIDE_WINDOWS.md)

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
- **Convert as-is or Optimise:** as-is keeps every face and full-resolution textures; Optimise fits a **size limit you set** (default 2 MB, or no limit), picking the cheapest of prism / box / decimated mesh per part.
- **Lossless clean:** removes duplicate faces, hidden inner parts, duplicate materials and file metadata without changing what you see; the app offers it when it saves 10 % or more.
- **Large scans:** 200 MB+ OBJ/GLB load in under a minute (streaming reader); a too-big-for-Archicad as-is object is caught with a clear warning.
- **Send to Archicad:** embeds the `.gsm` (and textures) into the library of the open project via
  [Tapir](https://github.com/ENZYME-APD/tapir-archicad-automation), with versioned names so nothing is overwritten.
- Live side-by-side preview (original vs optimised), Top/Front/Side/Iso views, deviation heatmap.

## Which version?

Both versions use the same engine (loaders, fitting, 2D plan, GDL, Tapir send) and make the same `.gsm`.
They differ in the window you work in and how you install them.

| | **v2 (recommended)** | **v1** |
|---|---|---|
| Interface | Opens in your **web browser** (three.js 3D view, SVG plan) | Desktop window (Qt + VTK) |
| Modes | **Convert as-is** (faithful, no size limit) and **Optimise** (3 LODs, 2 MB budget) | Optimise only |
| Without Archicad/Tapir | **Save .gsm** to a folder or download a zip, always available | Build GSM to the output folder |
| Install size | Small (no Qt/VTK) | ~650-700 MB (v1.1.0) |
| Install | Tapir palette script, downloadable `.exe`/`.app`, or one-click installer | Tapir palette, or Release zip |
| Where | Branch `main` (this one), release `v2.0.0` when published | Branch [`v1`](https://github.com/zidaneasyad/Archicad-Object-Creator/tree/v1), releases `v1.0.1`, `v1.1.0` |
| Status | New; being tested (see *Known limits*) | Stable |

Both have the 2D plan **without fill** by default; switch on **Show Fill** in the object's settings in Archicad.

## Requirements

- Windows 10/11 x64, or macOS 14+ (Apple Silicon or Intel). v2 also needs a web browser.
- **Archicad 30** (its `LP_XMLConverter` compiles the `.gsm`; found automatically, or set `OC_LPXML`).
- The **Tapir add-on for Archicad 30** for *Send to Archicad*: <https://github.com/ENZYME-APD/tapir-archicad-automation>.
- No Rhino needed.

## Installation: v2 (browser app)

| | macOS 14+ (Apple Silicon / Intel) | Windows 10/11 x64 |
|---|---|---|
| **A. Tapir palette script (recommended)** | [`tapir/ObjectCreator_Tapir.py`](tapir/ObjectCreator_Tapir.py) into Tapir's scripts folder, click it in the Tapir palette. Needs Python 3.12. Installs itself on first run, updates itself after | same file, same steps. Needs Python 3.12 |
| **B. Downloadable app (no Python)** | `ObjectCreator-macos-arm64.zip` from [Releases](https://github.com/zidaneasyad/Archicad-Object-Creator/releases): unzip, right-click > Open the first time | `ObjectCreator-windows-x64.zip` from [Releases](https://github.com/zidaneasyad/Archicad-Object-Creator/releases): unzip, run `ObjectCreator.exe` (keep `_internal` next to it; SmartScreen: More info > Run anyway) |
| **C. One-click installer** | [`install/ObjectCreator-Mac.command`](install/ObjectCreator-Mac.command), right-click > Open. Installs uv + Python 3.12 + the app, adds `~/Applications/Object Creator.app` | [`install/ObjectCreator-Windows.bat`](install/ObjectCreator-Windows.bat), double-click. Adds Start-menu and desktop shortcuts |
| **Step-by-step guide** | [docs/GUIDE_MAC.md](docs/GUIDE_MAC.md) | [docs/GUIDE_WINDOWS.md](docs/GUIDE_WINDOWS.md) |

The Tapir script and the installers install branch `main`. To install another branch or tag, set `OC_REF`
(or pass it to the installer: `ObjectCreator-Windows.bat v1.1.0`).

## Installation: v1 (desktop app)

- **Tapir palette:** install Python 3.12 and Tapir, copy [`tapir/ObjectCreator_Tapir.py` from the v1 branch](https://github.com/zidaneasyad/Archicad-Object-Creator/blob/v1/tapir/ObjectCreator_Tapir.py)
  into Tapir's scripts folder and click it. The first run takes 5-10 min; later runs open in seconds.
- **Release zip:** `v1.1.0` from [Releases](https://github.com/zidaneasyad/Archicad-Object-Creator/releases). Windows: unzip, run `ObjectCreator.exe` (keep `_internal`
  next to it). macOS: unzip, right-click > Open the first time.
- Guides: [macOS](https://github.com/zidaneasyad/Archicad-Object-Creator/blob/v1/docs/GUIDE_MAC.md) | [Windows](https://github.com/zidaneasyad/Archicad-Object-Creator/blob/v1/docs/GUIDE_WINDOWS.md).

### From source (developers, either version)
```
git checkout v2                  # or: git checkout v1
python -m venv .venv             # Python 3.12 (or: uv venv --python 3.12)
.venv\Scripts\activate           # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt  # or: uv pip install -r requirements.txt
python -m objcreator             # v2: opens the browser; v1: opens the window. Optional: path/to/file.glb
```

## Usage: v2

1. Start **Object Creator**. It opens in your browser; the chip at the top shows whether Archicad is connected (click it to rescan).
2. **Open...** (or drag in) a 3D file. Check **Unit / Up axis** if the object looks huge or tiny.
3. Pick a mode: **Convert as-is** (faithful, no size limit) or **Optimise** (three detail levels, 2 MB budget, deviation view).
4. Check the 3D view, the 2D plan symbol and the **Materials** list.
5. Set the **Archicad name**, then **Save .gsm...** (default `~/ObjectCreator_out`, always available) or **Send to Archicad**
   (embeds it in the open project's library; it does not place it). Place it with Archicad's **Object tool**.

## Usage: v1

1. **Open...** a 3D file. The window shows the original and the optimised result side by side.
2. Check **Unit / Up axis / Rotate Z**. *Detected* shows what was guessed (a wrong unit is the usual cause of a huge or tiny object).
3. Choose the default **Detail level** and the Medium tolerance. *More options*: plan quality, plan display, projection,
   **Show fill (2D)**, edge options.
4. Check the **Materials** list, set the **Archicad name**.
5. **Build GSM** writes the `.gsm` to `~/ObjectCreator_out` (read the NOTES box for budget warnings), or
   **Send to Archicad** embeds it in the open project's library. Place it with the **Object tool**.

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

- v2 is new: the full test on real objects and a live Archicad check are still pending. Use v1 if you need the proven path.
- v2 has no *Show fill* switch in the browser yet; set **Show Fill** on the object in Archicad.
- The macOS builds are CI-built and untested on real hardware; on Mac prefer the one-click installer (v2) or the Tapir palette.
- Archicad 30 only.
- One Archicad object can't be arbitrarily large: Archicad's converter fails on very big as-is objects (seen at ~600 MB of GDL; ~50 MB works). Use the lossless clean or Optimise.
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
objcreator/              engine: loaders, colour, simplify (fitting/LOD), plan2d, gdl (XML), build, archicad (Tapir)
objcreator/server/       v2 only: local HTTP + SSE server (127.0.0.1, token)
objcreator/web/          v2 only: browser UI (three.js viewport, SVG plan), bundled offline
objcreator/ui/           v1 only: Qt desktop window
install/                 v2 only: one-click installers (Mac .command, Windows .bat)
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
