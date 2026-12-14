# Object Creator — module contract

Standalone Windows app: pick any 3D file → settings + live preview → AC30 `.gsm` → embed in the open Archicad project.
No Rhino/SketchUp/Blender. Only external dependency: Archicad 30 (its `LP_XMLConverter.exe`) and the Tapir add-on.

Data types: `objcreator/model.py` (do not redefine). Metres, Z-up, footprint centred on X/Y, base at z = 0 (bottom-centre origin).

| Module | Owner step | Public API |
|---|---|---|
| `objcreator/loaders.py` | 2 | `load(path: str, s: Settings) -> Asset`; `SUPPORTED = [".obj",".fbx",".glb",".gltf",".stl",".dae",".3ds",".ply",".3dm",".ifc",".off"]`
| `objcreator/colour.py` | P1 | flat sRGB colour per material; fills `MaterialSpec.color` (sRGB 0..1), `.transparency`, `.source_of_colour` | |
| `objcreator/simplify.py` | 1 | `fit_parts(asset, s, progress=None) -> list[Fit]` (hybrid or faithful per `s.mode`); `fit_lods(asset, s, progress=None, cancel=None) -> LodFits` (Detailed/Medium/Simple); `coarsen_detailed(fits, k)` |
| `objcreator/plan2d.py` | 1 | `bake_plan(asset, s) -> Plan2D` (hidden-line top view from the ORIGINAL parts) |
| `objcreator/gdl.py` | 1 | `library_xml(asset, fits \| LodFits, plan, s, textures) -> str` |
| `objcreator/build.py` | 1 | `find_converter() -> str`; `build(asset, s, progress=None, cancel=None, lods=None, plan=None) -> BuildResult` (fit → plan → xml → compile → budget loop; `s.multi_lod` → 3 LODs) |
| `objcreator/archicad.py` | 3 | `class ArchicadLink`: `connect() -> bool`, `info() -> dict`, `list_surfaces() -> list[str]`, `embed(result: BuildResult) -> dict`, `place(gsm_name, x=0,y=0) -> dict` |
| `objcreator/ui/` | 4 | `python -m objcreator` opens the window |

Progress callbacks: `progress(fraction: float, message: str)`; must be safe to call from a worker thread.

## Modes
- **hybrid**: per part, cheapest (GDL bytes) of box, lathe body (cylinder / cone / revolve), prism x/y/z, decimated mesh within `tolerance_mm`. Over budget → tolerance ×1.5, retry.
- **faithful**: no decimation. Only cleanup: merge duplicate verts, drop degenerate/zero-area faces, drop parts < `min_part_mm` (except floor parts), drop parts fully enclosed by another part. Keeps UVs + textures (`DEFINE TEXTURE`, `DEFINE MATERIAL`, per-triangle `PGON{2}` texture frames). Over budget → do NOT compress; return warning "over 2 MB: switch to hybrid or raise tolerance".

## Levels of detail (default build, `Settings.multi_lod=True`)
One .gsm holds three levels; `iDetLevel3D` picks one (Integer, `VALUES{2}`: 0 Auto (by scale), 1 Detailed, 2 Medium, 3 Simple, 4 Block). Default = `Settings.lod_default` (2).
- **Detailed** = faithful (cleanup only; UV + textures when `keep_textures`). **Medium** = hybrid at `tolerance_mm`. **Simple** = hybrid at `tolerance_mm × simple_tol_factor` (4), parts smaller than 3 × that tolerance → bounding box.
- Hybrid fixes (all levels): layered parts (skins / cushion layers a few mm apart) get tolerance ≤ 0.45 × gap to the neighbouring layer (floor 0.25 × Medium tolerance) so decimated skins never cross; decimations with folded triangles (dihedral > 150°, > 2 % extra area) are rejected.
- Auto (0): `GLOB_SCALE` ≤ 50 Detailed, ≤ 100 Medium, else Simple. 4 = `BLOCK A, B, ZZYZX`.
- **Faithful 2D & sections** (`Settings.faithful_2d_sections` → param `bFaithful2D`, default on): 3D script forces Detailed when `GLOB_CONTEXT` is 2 (plan / PROJECT2), 4 (section/elevation), 7 (detail), 22/24 (plan/section edit feedback); the 3D window (3) follows `iDetLevel3D`. 2D script: `bFaithful2D AND NOT bProject2D` → baked hidden-line plan of the ORIGINAL parts (`plan2d`, blurred-mask contours, 1.5 mm px); otherwise `PROJECT2 3, 270, 2`.
- 3D script layout: materials (textured slots also get a colour-only twin `oc_NNc` for bodies without uv) → LOD switch → hotspots → `END` → `100:` Detailed / `200:` Medium / `300:` Simple subroutines (`RETURN`).
- Budget: if the three levels exceed `budget_bytes`, Medium and Simple stay; only Detailed is decimated (area-weighted face allocation; textured fits: the uv-split mesh is decimated border-locked so seams never move, then `fit_uv_affine` least-squares fits the uv over each new triangle's footprint, residual in `data["uv_resid"]`; seam vertices cannot collapse, so many small islands give a face-count floor) just enough to fit, with a warning. Medium is coarsened only if Medium + Simple alone exceed 60 % of the budget. `BuildResult.lods` / `.lod_bytes` carry the levels; `.fits` = the default level.
- UI: Optimised view LOD selector, Top / Front / Side (orthographic) / Iso views on both linked panes, "Plan lines" overlay (baked plan over the Top view when Faithful 2D is on).

## GDL rules (AC30)
- Mesh body: `BASE / VERT / EDGE / PGON|PGON{2} / BODY -1`, vertices welded by position (uv seams and part borders of one material never become edges). Edge status via script variables `_s` (smooth, dihedral < 45°) and `_c` (crease, border, non-manifold): 3D window `_s = 3`, `_c = 1` (all mesh edges invisible, like Archicad's own 3DM import with Smooth edges); other views `_s = 2`, `_c = 0`.
- Textures: Archicad's 3D window IGNORES `TEVE` uv (box-maps instead). Every textured triangle is `PGON{2} 3, 0, 0, 6, O, X, Y, Z, e1, e2, e3`: O a point, X/Y/Z directions that Archicad normalises; a point maps by solving `P - O = aX + bY + cZ`, texel = (a / W, b / H), v = 0 at the image bottom, W/H = `DEFINE TEXTURE` size (calibrated on OC_UVCalib_v3). Z = face normal and unit X = Xp + alpha*n give any affine uv exactly (W, H chosen so |Xp|, |Yp| <= 1). Resize-proof: Archicad applies the object's `MUL _kx, _ky, _kz` to the frame and then normalises it, so constant frames break on resize. Each textured face is therefore `PUT Xp, Yp, Z` + `GOSUB 9000` + `PGON{2} ..., O, _fx1.._fz3, e1, e2, e3`; subroutine 9000 (`gdl.FRAME_SUB_LINES`, after `END`) rebuilds X = Xp/_km + ax*r, Y = Yp/_km + ay*r, Z = r with r = S^-1 n' for the current scale, and `DEFINE TEXTURE` uses W*_km, H*_km (_km = max scale). At scale 1 it equals the constant frame. ~160 extra bytes per textured face.
- Prism: `PRISM_` with ADDx/ROTy 90 (x axis) or ADDy/ROTx -90 (y axis); vertex status 11 smooth, 15 corner.
- Lathe bodies (`objcreator/lathe.py`, fit kinds `cylinder` / `cone` / `revolve`; never for parts whose border meets another part): surfaces of revolution (legs, rods, knobs, round tops, pipes, open tubes) as `CYLIND h, r` / `CONE h, r1, r2, 90, 90` / `REVOLVE n, 360, 0, x1, y1, s1, ...` (profile in local x-y rotated about local x; profile runs to the axis where the part is capped, mask 0 = no discs, smooth meridians; node status 0 = visible crease / rim, 1 = smooth contour-only; closed profiles (thick pipe, torus) repeat the first node). Frame: `ADD origin`, `ROTz phi`, `ROTy theta`, `ROTz psi` (ZYZ; zero angles omitted; REVOLVE adds `ROTy -90`, merged with ROTy theta), `DEL k`, written in object coordinates inside `MUL _kx, _ky, _kz`. Each lathe fit is preceded by `RESOL n` (only when n changes): n = the mesh's own facet count with its phase when that is <= what the tolerance needs, else the smallest multiple of 4 with chord error <= 0.5 x tol, min 12 (Medium / Detailed) or 8 (Simple), max 64; radii scaled so the n-gon straddles the true circle. Axis: least squares on face normal lines meeting the axis (start directions x / y / z / PCA / normal tensor), full 360 deg coverage required, polygonal bars (N < 8 facets: boxes, hexagons) rejected; profile = meridian half-plane section, Douglas-Peucker 0.5 x tol. The candidate mesh (`Fit.mesh`, preview + error) is the exact polygon GDL draws (first vertex at local x for CYLIND / CONE, local y for REVOLVE), validated with the same symmetric error as all fits. `Fit.data`: origin, axis, ref, segs, chains [(x, r)], closed, status (+ h, r / h, r1, r2). `est_bytes` = length of the written text.
- Params: A, B, ZZYZX (free per-axis resize: no `STBit_FixSize`; 3D script `MUL A/A0, B/B0, ZZYZX/Z0` with literal originals, 2D baked plan `MUL2 A/A0, B/B0`, PROJECT2 unscaled (3D already scaled); stretch HOTSPOT/HOTSPOT2 for A, B, ZZYZX), gs_cont_pen, gs_inner_pen, iDetLevel3D (multi-LOD: 0..4 above; legacy single level: 1 Detailed, 2 Block), bFaithful2D (multi-LOD), bProject2D, one Material param per MaterialSpec.
- Lines ≤ 200 chars (wrap after commas). Converter: `LP_XMLConverter.exe convertlibrary -l UTF8 -reportlevel 2 -interpret <xmldir> <gsmdir>`. The "Missing ancestor" message is harmless.

## Archicad embed rules (known Tapir gaps)
- `AddFilesToEmbeddedLibrary` misreports errors and cannot overwrite → always version-suffix names (`Title_v2.gsm`, textures likewise) and verify by listing library parts afterwards.
- One writer to a live model at a time.

## Reference
- Working prototype: `prototype/hybrid.py` (hybrid fit, hidden-line plan bake, GDL, compile), `prototype/preview.py`.
- Test asset: `test_assets/lounge_chair/chair.gltf` (Y-up glTF, 1 mesh, 66 parts, textured). Prototype result: 6148→2053 tris, 185 KB.

## Round 3 additions
- `plan2d.bake_plan` -> `Plan2D(outline closed loops incl. holes, inner polylines + inner_closed + inner_z, fills even-odd, res_mm, quality, n_points)`. `Settings.plan_quality` "full" (default: <=0.7 mm raster, vector hidden-line from the ORIGINAL mesh: silhouette / crease > 30 deg / part-boundary edges sampled against the z-buffer, merged, simplified 0.2 mm) or "compressed".
- GDL params grouped by Title params: `2D Representation` (gs_fill_type, gs_fill_pen, gs_back_pen, gs_cont_pen, gs_inner_pen, bShowEdges2D, bHotspotBBox), `Floor Plan Display` (iPlanDisplay 1 Projected / 2 Symbolic baked [replaces bProject2D], iShowProj 1 To Floor Plan Range / 2 Entire, gs_ovh_ltype, gs_ovh_pen, gs_cut_h, bFaithful2D), `3D Representation` (iDetLevel3D, bSmoothEdges, bShowEdges3D), `Materials`. Fill = POLY2_B under the baked outline; inner lines banded by height, above gs_cut_h with overhead style when iShowProj = 1.
- UI: "Archicad name" field = library part name; Send to Archicad only embeds (no place).
- simplify: `_drop_enclosed` also drops duplicate/scaled shell copies; `merge_duplicate_materials`; process-pool workers rebuild the mesh from raw arrays (unpickled trimesh gave 6x wrong distances -> Medium = original mesh).

## Round 4 additions (2026-12-07): as-is never reduced, lean, user budget
- `loaders.load(path, s, keep_full=None)`: > 500 k faces -> `asset.parts` is a ~250 k working copy (preview, plan bake, Optimise). `keep_full` (default: as-is settings) keeps the full meshes in `Asset.full_parts`; `loaders.full_asset(asset, s)` = full-resolution view for as-is 3D (re-reads the file when not kept), `is_reduced`, `ensure_full`. `Part.src` = source mesh index.
- `build.build_asis`: 3D from `full_asset` (never decimated), plan from the working copy, xml streamed (`gdl.write_library_xml`).
- `objcreator/lean.py`: `analyse(asset, s) -> LeanReport` (no mutation), `apply(asset, report, work_dir)`, `ensure(asset, s)`; lossless only. `Settings.lean` also makes `gdl.library_xml(compact=True)` (", " -> ",", no comments).
- `Settings.budget_bytes` 0 / None = no limit (`Settings.has_budget`): no budget loop anywhere, no size warnings.
- `simplify.mesh_bytes(m, uv, compact)` counts real GDL text (number lengths, welded vertices, PGON{2} frames).
