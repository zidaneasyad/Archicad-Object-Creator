# Object Creator v2 — plan (2026-12-03)

Owner: Zidane Asyad (ENZYME APD R&D). Repo: github.com/zidaneasyad/Archicad-Object-Creator.
v1 is frozen on branch `v1` (tag `v1.0.1`) — it works as intended; only problem is install size.
All v2 work happens on branch `v2` until it matches v1 feature-for-feature, then merges to `main`.

## Goals (from the user)
1. **Lighter**: v1 Tapir install ≈ 1.15 GB (PySide6 531 MB, VTK 202, ifcopenshell 125, scipy 113, numpy 47, matplotlib 23).
2. **Web UI**: browser UI + three.js viewport instead of a Qt window.
3. **Works without Archicad/Tapir**: if Tapir/Archicad is not detected, the main action becomes
   **Save .gsm to folder** (+ download as .zip). Save is always available, not only as fallback.
4. **Converter first, optimiser second**: the app is "3D file → Archicad object". Compression is one feature.
   Add a plain **Convert as-is (no compression)** path: faithful mesh (cleanup only: weld, degenerate faces),
   textures, full 2D plan, one LOD, no decimation and no 2 MB budget (warn if large, never shrink).
5. **Mac = Windows, 50/50**: half the team is on Mac. Installation + tutorial must be equally good for both.

## Milestones and routing (agree with user via plan-and-route before dispatch)

| # | Milestone | Tier | Notes |
|---|---|---|---|
| M0 | Slim push on `v1` (+ `main`): `PySide6` → `PySide6-Essentials`; `ifcopenshell` installed on demand when an .ifc is first opened | light | target ≈ 650–700 MB; rebuild exe, tag `v1.1.0` |
| M1 | v2 architecture: engine ↔ browser API spec (`docs/V2_API.md`): local HTTP + WebSocket/SSE progress, job model (load/fit/plan/build/send/save), file upload, mesh transfer as glTF/GLB (with textures) for three.js, plan as SVG/JSON, cancel, single-user localhost security (random token, bind 127.0.0.1) | heavy | engine modules (`loaders, simplify, plan2d, gdl, build, archicad`) stay unchanged |
| M2 | Engine server `objcreator/server/` (stdlib `http.server` + threads, or FastAPI/uvicorn if small) implementing M1; `python -m objcreator` starts server + opens default browser; `--selftest` stays | standard | no Qt, no VTK |
| M3 | Web UI `objcreator/web/` (static, bundled offline — no CDN at runtime): three.js viewport (orbit, Top/Front/Side/Iso ortho, original vs optimised linked, real textures, LOD selector, deviation heatmap via vertex colours), SVG plan view (fill, inner lines, grid, scale bar, dims), settings, materials, status chip | standard (+ frontend-design skill) | modes tab: **Convert (as-is)** / **Optimise (LOD)**; primary buttons **Save .gsm…** and **Send to Archicad** (disabled with reason when not connected) |
| M4 | "Convert as-is" engine path in `build.py` (mode=`asis`): faithful only, no budget loop, `iDetLevel3D` hidden/fixed, full plan; warning only | standard | reuse faithful + texture-frame code |
| M5 | Mac/Windows install parity (see below) + guides 50/50 with screenshots | standard | |
| M6 | Packaging: exe/app without Qt/VTK (PyInstaller of server + static web), CI on windows + macos-15, release `v2.0.0` | light→standard | |
| M7 | Review + test on the CC0 rocking chair + procedural chair; live Archicad check (one writer) | heavy review, light runs | |

Order: M0 → M1 → (M2 ‖ M4) → M3 → M5 → M6 → M7.

## Install on Mac (and Windows) — options to implement in M5
1. **Tapir palette script** (exists: `tapir/ObjectCreator_Tapir.py`) — v2 opens the browser instead of a Qt window.
2. **One-click installer that needs no Python**: `install/ObjectCreator-Mac.command` (double-click) and
   `install/ObjectCreator-Windows.bat`. They install **uv** (standalone, user folder, no admin) which downloads
   its own Python 3.12, creates the env, installs the app, and adds a launcher (Mac: `~/Applications/Object Creator.app`
   tiny AppleScript/shell app; Windows: Start-menu/desktop shortcut). Gatekeeper: `.command` needs right-click → Open once.
3. **Prebuilt download** from GitHub Releases (Windows zip, macOS zip; unsigned → first-open steps documented;
   notarisation = TODO needing an Apple Developer ID).
Guides: `docs/GUIDE_MAC.md` and `docs/GUIDE_WINDOWS.md` mirror each other section by section (same headings,
same screenshots per OS), README shows both side by side.

## Rules carried over
- Minimal testing: acceptance tests only, run once per phase; test on real single objects
  (CC0 rocking chair `test_assets/rocking_chair_messy`, procedural chair). Never the bathroom scene.
- Archicad: one writer to a live model; Send = embed only, never place.
- Bottom-centre origin (X/Y centred, base z=0) stays default.
- No test assets in the public repo. Commit/push only on the user's go.
