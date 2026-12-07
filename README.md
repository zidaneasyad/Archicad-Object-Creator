# Archicad Object Creator

**Step-by-step guides: [macOS](docs/GUIDE_MAC.md) | [Windows](docs/GUIDE_WINDOWS.md)** · Latest release: [Releases](https://github.com/zidaneasyad/Archicad-Object-Creator/releases/latest)

*Developed by Zidane Asyad as part of R&D on AI in architecture workflows at
[ENZYME APD](https://github.com/ENZYME-APD), Graphisoft/Archicad partner and maker of the Tapir add-on.*

Archicad Object Creator turns almost any 3D file (OBJ, FBX, glTF/GLB, 3DM, IFC, ...) into a native Archicad 30
library object (`.gsm`) and adds it to the library of your open project. It runs on your computer and opens in your
web browser. Keep the model exactly as it is (**Convert as-is**), or make it light for a library with three levels of
detail (**Optimise**). It bakes a 2D plan symbol from the original geometry, keeps textures, and sends the result to
Archicad through the Tapir add-on. No Rhino, SketchUp or Blender needed.

![Object Creator: Convert as-is, original and result side by side](docs/img/v2/spinner-asis-3d.png)

| 2D plan symbol, baked from the original | In Archicad: as-is (textures kept), resizable, plan without fill |
|---|---|
| ![plan](docs/img/v2/spinner-plan.png) | ![archicad](docs/img/v2/spinner-archicad-asis.png) |

*Test object: ["K's Blade Runner Spinner"](https://sketchfab.com/3d-models/ks-blade-runner-spinner-d5f947e6e7304c62a1b9bab9ced9f68d)
by [Lor.Hang.Chuan](https://sketchfab.com/Lor.Hang.Chuan), [CC BY 4.0](http://creativecommons.org/licenses/by/4.0/).
667 parts, 33,556 faces, textured GLB. The model itself is not part of this repository.*

## Features

- **Two modes.**
  - **Convert as-is:** the 3D mesh is never simplified and textures keep their full resolution. Best when the model must look exactly like the source.
  - **Optimise (LOD):** three levels of detail (Detailed, Medium, Simple) within a **size limit you set** (default 2 MB, or no limit). Colours are averaged per material, which makes the object much lighter. Best for objects you place many times.
- **Lossless clean:** removes duplicate faces, hidden inner parts, duplicate materials and file metadata without changing what you see. The app offers it after loading when it saves 10 % or more.
- **Resizable in Archicad:** change Width/Depth/Height in the settings or drag the stretch hotspots; 3D, plan and textures scale per axis.
- **Faithful 2D and sections:** the plan symbol is a hidden-line bake of the ORIGINAL mesh. Fill is off by default (switch on **Show Fill** in Archicad).
- **Send to Archicad** via [Tapir](https://github.com/ENZYME-APD/tapir-archicad-automation). If the name already exists, you choose **Overwrite** or **Rename**. Save `.gsm` or download a zip always works, even without Archicad.
- **Large files:** 200 MB+ scans load in under a minute. A model too big for one Archicad object is caught with a clear warning.
- **Formats:** `.obj .fbx .glb .gltf .stl .dae .3ds .ply .3dm .ifc .off` (Rhino 3DM is read without Rhino, incl. embedded textures).

| Optimise (LOD) in the app | In Archicad: Optimise (left, averaged colours) vs as-is (right, textures) |
|---|---|
| ![optimise](docs/img/v2/spinner-optimise-3d.png) | ![compare](docs/img/v2/spinner-archicad-compare.png) |

## Requirements

- Windows 10/11 x64, or macOS 14+ (Apple Silicon or Intel), and a web browser.
- **Archicad 30** (its `LP_XMLConverter` compiles the `.gsm`; found automatically, or set `OC_LPXML`).
- The **Tapir add-on for Archicad 30** for *Send to Archicad*: <https://github.com/ENZYME-APD/tapir-archicad-automation>.

## Installation

| | macOS 14+ (Apple Silicon / Intel) | Windows 10/11 x64 |
|---|---|---|
| **A. Tapir palette script (recommended)** | [`tapir/ObjectCreator_Tapir.py`](tapir/ObjectCreator_Tapir.py) into Tapir's scripts folder, click it in the Tapir palette. Needs Python 3.12. Installs itself on first run, updates itself after | same file, same steps. Needs Python 3.12 |
| **B. Downloadable app (no Python)** | `ObjectCreator-macos-arm64.zip` from [Releases](https://github.com/zidaneasyad/Archicad-Object-Creator/releases/latest): unzip, right-click > Open the first time | `ObjectCreator-windows-x64.zip` from [Releases](https://github.com/zidaneasyad/Archicad-Object-Creator/releases/latest): unzip, run `ObjectCreator.exe` (keep `_internal` next to it; SmartScreen: More info > Run anyway) |
| **C. One-click installer** | [`install/ObjectCreator-Mac.command`](install/ObjectCreator-Mac.command), right-click > Open. Adds `~/Applications/Object Creator.app` | [`install/ObjectCreator-Windows.bat`](install/ObjectCreator-Windows.bat), double-click. Adds Start-menu and desktop shortcuts |
| **Step-by-step guide** | [docs/GUIDE_MAC.md](docs/GUIDE_MAC.md) | [docs/GUIDE_WINDOWS.md](docs/GUIDE_WINDOWS.md) |

The Tapir script and the installers install branch `main`; set `OC_REF` to install another branch or tag.

**Looking for v1 (the older Qt desktop app)?** It stays downloadable: releases [`v1.1.0`](https://github.com/zidaneasyad/Archicad-Object-Creator/releases/tag/v1.1.0) /
[`v1.0.1`](https://github.com/zidaneasyad/Archicad-Object-Creator/releases/tag/v1.0.1) and branch [`v1`](https://github.com/zidaneasyad/Archicad-Object-Creator/tree/v1). It is no longer developed.

### From source (developers)
```
python -m venv .venv             # Python 3.12 (or: uv venv --python 3.12)
.venv\Scripts\activate           # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt  # or: uv pip install -r requirements.txt
python -m objcreator             # opens the browser; optional: python -m objcreator path/to/file.glb
```

## The app

| Start: drag and drop a file (light mode) | Dark mode (moon button, top right) |
|---|---|
| ![empty window, light](docs/img/v2/app-empty-light.png) | ![empty window, dark](docs/img/v2/app-empty-dark.png) |

![Dark mode with a model loading: original on the left, progress at the bottom](docs/img/v2/app-dark-loaded.png)

*Dark mode, CC0 "Rockingchair 01" from [Poly Haven](https://polyhaven.com/a/Rockingchair_01) loading: the original shows at once, the result fills in when fitting is done (progress and Cancel at the bottom left).*

## Usage

1. Start **Object Creator**. It opens in your browser; the chip at the top shows whether Archicad is connected (click it to rescan).
2. **Open...** (or drag in) a 3D file. Check **Unit / Up axis** if the object looks huge or tiny. **Clear** empties the window for the next file.
3. Pick a mode: **Convert as-is** or **Optimise (LOD)**. Accept the lossless clean if the app offers it.
4. Check the 3D view (side by side with the original), the **Plan** and the **Materials** list.
5. Set the **Library part name**, then **Save .gsm...** (default `~/ObjectCreator_out`) or **Send to Archicad**
   (embeds it in the open project's library; it does not place it). Place it with Archicad's **Object tool**.

![Object settings in Archicad: size, Show Fill, plan display](docs/img/v2/spinner-archicad-settings.png)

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
| Library part name | Name in the Archicad library. If it already exists on Send, you choose Overwrite or Rename (`_v2`). |

Environment variables: `OC_LPXML` (path to `LP_XMLConverter`), `OC_AC_PORT` (preferred Tapir port),
`OC_FABIENNE` (tests only).

## Known limits

- The 2D fill is off by default; switch on **Show Fill** in the object's settings in Archicad (no switch in the app).
- The macOS builds are CI-built and untested on real hardware; on Mac prefer the Tapir palette script or the one-click installer.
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
objcreator/server/       local HTTP + SSE server (127.0.0.1, token)
objcreator/web/          browser UI (three.js viewport, SVG plan), bundled offline
install/                 one-click installers (Mac .command, Windows .bat)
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
python -m pytest -q
```
Tests that need local sample files (`test_assets/`, not in the repo) or Archicad skip automatically; the procedural
pipeline test always runs. Live Archicad tests: set `OC_LIVE_AC=1`. See `CONTRACT.md` for module APIs.

## Author

**Zidane Asyad**, R&D, AI in architecture workflows, [ENZYME APD](https://github.com/ENZYME-APD)
(Graphisoft/Archicad partner). Master's student in Architecture, Universitas Pendidikan Indonesia (UPI).

## License

[MIT](LICENSE), (c) 2026 Zidane Asyad
