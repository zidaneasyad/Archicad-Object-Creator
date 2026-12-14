# Texture-preserving decimation — recon (2026-12-14)

Scope: keep the surface texture correct when Object Creator reduces a textured mesh. Builds on
`docs/COMPRESSION_PLAN.md` (Garland-Heckbert 5D quadric, meshoptimizer attributes, arXiv 2409.15458 already noted there;
not repeated). Read-only recon: nothing installed, no code changed, no experiment run. Facts below marked
"(PyPI 2026-12-14)" were read from the PyPI JSON API; "(local)" = read from the installed package on this machine.

Code state read: `objcreator/simplify.py` (`coarsen_detailed`, `_welded`, `transfer_uv`, `_bary_uv`, `_uv_islands`,
`_decimate`, `_decimate_locked`), `objcreator/loaders.py` (`_predecimate`, `_decimate_textured`),
`objcreator/gdl.py` (`uv_affine`, `texture_frames`, `frame_parts`, `texture_size`, `_merge_faithful`),
`objcreator/build.py` (`_prepare_textures`). Line numbers moved while I read (someone is editing simplify.py), so
this doc names functions, not lines.

## 1. Why the current approach fails (analysis, not yet measured)

Current chain: `coarsen_detailed` -> `_welded(f.mesh)` (merge vertices by position, UV split thrown away) ->
`_decimate` (QEM, position error only) -> `transfer_uv` (per-vertex closest-point barycentric UV, then per-face island
vote + extrapolated affine for corners on another island). `loaders._decimate_textured` (pre-decimation of huge
scans) is the same recipe with KD-trees.

Ranked causes:

1. **QEM does not know the seams exist.** After welding, the seam is an ordinary interior polyline. The quadric
   places the surviving vertex at the position that minimises 3D error, i.e. off the seam curve. The new triangles
   next to the seam therefore cut corners: part of each triangle lies over surface that belongs to the other
   island. No UV assignment can be right for that triangle, because its footprint on the original surface is
   covered by TWO charts that are far apart in the image. The island vote picks one chart and the other part of the
   footprint gets wrong colour (texture "bleeds" across the seam; typical symptom: stripes of the neighbouring
   chart along every seam).
2. **Straddling triangles get a made-up affine map.** For a face with corners on different islands,
   `transfer_uv` extrapolates the nearest triangle's affine map of the voted island to the foreign corners. That is
   an extrapolation of a map fitted on ONE source triangle to a possibly much bigger triangle (decimation 10:1 makes
   triangles ~3x longer). Any curvature or chart distortion between the nearest triangle and the corner is
   amplified. This is the "shattered / smeared" look.
3. **Corner-wise sampling, not footprint-wise.** The new UV of a corner is the UV at ONE point (the closest point of
   the moved vertex). The texture on the new triangle is whatever the straight line between three such samples
   covers in the image, not the average of what the original surface under the triangle showed. If the original UV
   map is not affine over the footprint (curved region, several source triangles with different stretch, chart
   boundary inside the footprint) the three sample points do not describe it. The error grows with the decimation
   ratio, not with any threshold, so there is no knob that bounds it.
4. **Nearest-triangle noise at seams.** The moved vertex sits within a few micrometres of both sides of the seam;
   which side `closest_point` returns is numerically random, so the `bad` mask (corner island != face island) flips
   from face to face and neighbours choose different charts.
5. **Tiled / mirrored UV (u,v outside 0..1, or the same texels used twice).** `_bary_uv` interpolates raw UV, fine
   inside a chart, but a face whose corners land in two different tile cells (u=0.98 and u=1.02 vs u=0.02) gets a
   UV triangle spanning the whole tile. `texture_size` then has to clamp "sliver-uv stretch" (see its comment) — a
   symptom, not a cure.

Common root: the method treats UV as a vertex attribute to be re-derived afterwards, while UV is a *discontinuous*
function (jumps at every seam). Fixing it needs either (A) simplification that never lets a triangle cover two
charts, or (B) a new UV map plus a re-baked image. Everything in section 3 is one of these two, or a hybrid.

What our target format gives us (important, used below): every textured triangle is its own `PGON{2}` with an
independent planar frame (`gdl.uv_affine` / `texture_frames`), so
- any per-triangle affine UV map is representable exactly; UV does NOT have to be continuous across edges;
- vertices never need to be split for UV (split vertices only serve our own bookkeeping);
- the texture image is one file per `DEFINE TEXTURE`, JPG/PNG, tile size W,H (`texture_size`), and a material may
  repeat (wrap) it; a baked atlas replaces the image and all UV of that image together.

## 2. Quick diagnostic to run first (cheap, ~30 lines, not done here)

Before choosing, measure on the failing real object: after `coarsen_detailed`, (a) fraction of new faces whose three
corners fall in different UV islands (`lab[vtri][d.faces]` not constant); (b) per-face "texture residual" =
mean |UV_affine(x) - UV_orig(closest(x))| over ~10 barycentric samples per new face, in texels. If (a) is a few
percent and the residual is concentrated there -> cause 1/2 -> locked decimation (R1) fixes it. If the residual is
large everywhere (curved, many tiny islands, photogrammetry) -> cause 3 -> re-bake (R2).
The same residual is the "texture deviation" of Cohen et al. 1998 and becomes the acceptance metric for every method
below (a sibling of `_Ref.vertex_dev`, in px).

## 3. Methods

Legend. Archicad fit: one image per material, JPG/PNG, per-triangle affine frames. Wheels = PyPI cp313 files for
win_amd64 and macOS (arm64 + x86_64), read 2026-12-14. Effort = integration into this repo.

| # | Method | Archicad fit | Packages / wheels / licence / size | Effort | Expected quality |
|---|---|---|---|---|---|
| A1 | **Island-locked QEM** on the UV-split mesh: seams are open borders, `preserve_border` freezes every border vertex and all edges touching one; each new triangle stays inside one chart; UV of surviving vertices re-fitted per island | exact: texture image untouched, UV per triangle | `fast-simplification` 0.2.0 already pinned: has `preserve_border` (local: `simplify(..., preserve_border=True)`, also in the slab code in `loaders._quadric_slabs`). Or `pyfqmr` 0.5.0 (MIT, 0.11-0.14 MB, cp313 win + mac arm64/x86_64 wheels; already optional import in `simplify.py`). | low, 1-2 days | Seams exact, no bleeding. Colour exact (no resampling). Limit: seams and their one-ring stay at full density, so a face-count FLOOR exists (many small islands = high floor: photogrammetry). Great for CAD / furniture with few big charts. |
| A2 | **Seam-aware attribute QEM** (Garland-Heckbert 1998 5D quadric; Hoppe 1999 "new quadric metric" with attribute gradients; seam half-edge rules: seam vertex may only collapse along/toward the seam) | exact where UV stays inside chart | Own code: no pip package does it. In Python a collapse loop is ~5-20k collapses/s (estimate) -> ok to ~50k faces, too slow beyond. C++ `Simplify.h` inside fast-simplification (local) even contains `uvs[3]` per triangle + `update_uvs` + `TEXCOORD` flag (Sven Forstmann original), but the Python wrapper never sets the flag; a fork exposing it would need own wheels for win/mac. | high (own half-edge QEM) / medium (fork + cibuildwheel) | Best geometric result with seams that DO simplify (no floor). Highest effort. Not needed unless A1's floor bites. |
| A3 | **pymeshlab** `meshing_decimation_quadric_edge_collapse_with_texture` (VCG; wedge tex-coords, `preserveboundary`, `texweight`) | per-wedge UV out, fine | `pymeshlab` 2025.7.post1: cp313 wheels win_amd64 55.2 MB, macOS arm64 65.0 MB, x86_64 54.5 MB; **GPL-3** (PyPI). | low code, high packaging | Good in practice, seam edges do collapse (no floor); UV can still distort slightly, no bound. GPL-3 + 55-65 MB in an MIT app: ship only as an optional separately installed plugin, legal check needed. Matches the "slim install" open question in COMPRESSION_PLAN. |
| A4 | **meshoptimizer** `simplifyWithAttributes` + `vertex_lock` (seams handled by its attribute-discontinuity classification) | good | PyPI `meshoptimizer` 0.2.30a0: sdist only, alpha, no wheels (needs compiler) -> not shippable. PyPI `meshopt` 0.1.1 has abi3 wheels (win/mac, 0.1 MB, MIT) but only encoder/decoder, NO simplify. `pymeshoptimizer` 0.3.0 sdist only. Alternative: ship the `gltfpack` CLI binary (MIT, from github releases, ~MB) and round-trip GLB through it. | medium (subprocess, 2 binaries, mac signing, GLB round trip, flag check `gltfpack -h`) | Good, seams collapse, UV weighted; no deviation bound. Reasonable "Plan B" if A1's floor is a problem and GPL is not acceptable. |
| B1 | **Re-bake**: free position-only QEM (as today, on welded mesh) -> new UV atlas with **xatlas** -> bake original texture into the new atlas by closest-point (or ray) sampling -> new image | exact fit: new JPG/PNG + new per-triangle UV | `xatlas` 0.0.11 (Python bindings, **MIT**): cp313 win_amd64 0.21 MB, macOS x86_64 0.22 MB, arm64 0.20 MB. Needs only numpy/scipy/Pillow/trimesh KD-tree for sampling (no GPU). Python API: `xatlas.parametrize` / `Atlas.add_mesh` / `generate(chart_options, pack_options)`, `vmapping`, `atlas.width/height`, `add_uv_mesh` (repack existing UV). | medium, 3-5 days | Works at ANY ratio, any UV mess, fixes tiny-island scans, can also shrink the image. Cost: one resample (slight blur unless atlas >= source texel density), padding/bleed at chart edges, loses repeat/tiling of tiled materials, xatlas run time (seconds per 100k faces, minutes at ~1M). Standard game pipeline; Blender bake, Simplygon, InstaLOD = same idea. |
| B2 | Blender `bpy` bake / Simplygon / InstaLOD | same as B1 | `bpy` 5.3.1 cp313: win_amd64 356 MB, mac arm64 255 MB, **GPL**; Simplygon + InstaLOD commercial SDKs. | n/a | Use `bpy` only on the dev machine as a quality oracle (bake the same decimated mesh, compare). Not shippable. |
| B3 | Open3D `compute_uvatlas` + `bake_vertex_attr_textures` | needs vertex colours -> first bakes texture to vertices (resolution lost) | `open3d` 0.20.0 cp313: win_amd64 77.5 MB, mac arm64 only 54.6 MB (no x86_64 mac wheel), MIT. | medium, heavy | Worse than B1 (vertex-attribute detour). Skip. |
| C | **Appearance-preserving simplification** (Cohen, Olano, Manocha, SIGGRAPH 1998): edge collapse with a texture-deviation bound in image space: a collapse is legal only if the 2D parameterisation of the one-ring stays valid and the max texture deviation <= eps | exact, bounded | No package. Needs own half-edge mesh in 3D + 2D (UV) per chart. | high | The only method with a guarantee ("no texel moves more than eps px"). Do not implement the loop; DO reuse the deviation measure as the acceptance gate for A1/B1 (see section 2). |
| D1 | arXiv 2409.15458 "Simplifying Textured Triangle Meshes in the Wild" | tracks surface correspondence instead of UV | research code, not on PyPI | pointer only | Handles many islands without floor; same slot as A2/B1. Read the paper when A1/B1 is insufficient. |
| D2 | Hasselgren et al. 2021 "Appearance-Driven Automatic 3D Model Simplification" (nvdiffrast, differentiable rendering) | would need CUDA | `nvdiffrast`: not on PyPI (JSON API returns 404), built from git, NVIDIA GPU + CUDA toolkit | pointer only | Best visual fidelity, unusable for a CPU Win/Mac desktop tool. Same for neural-texture / "nvdiffrec" families. |
| E | **Exploit the per-triangle frame** (our own idea, extends A1/A2) | native | numpy only | low (inside A1) | (i) per-triangle LEAST-SQUARES affine UV: sample ~10 barycentric points in each new triangle, map each to the original surface (same island), solve the 3 corner UVs by 3x3 normal equations -> UV is the best affine fit of the footprint instead of 3 corner samples (kills cause 3); (ii) because maps are independent, no vertex splitting or UV continuity constraint is needed, so the locked decimation can run on the UV-split mesh directly; (iii) per-triangle residual tells which triangles need a patch bake (hybrid H1 below). Per-triangle baking itself is unnecessary, an atlas image is still needed only when the original image cannot be reused (B1). |

Notes on the table
- "Floor" in A1: edges that touch a border vertex never collapse (`Simplify.h`: `if (v0.border || v1.border) continue`),
  so every seam vertex and the faces around it survive. Closed single-chart objects have no border: no floor.
- Planar / box-like CAD parts: seam vertices are mostly collinear in 3D and in UV. A lossless step 0 ("merge seam
  vertices that are collinear in 3D and in both charts") removes most of the floor before QEM, no quality loss.
- A1/A2 never touch the texture file; B1 always does. For tiled materials (UV outside 0..1, wrap) B1 is wrong
  (the baked atlas has no repeat), so only A-methods apply to them.

## 4. Ranked recommendation

**Cheapest path that works: A1 + E (island-locked QEM on the UV-split mesh, least-squares affine UV per new
triangle, residual gate).**
- No new dependency (`fast_simplification.simplify(..., preserve_border=True)` is already installed, 0.2.0); no change
  to the texture, to `gdl.py` frames, or to `_prepare_textures`.
- Directly removes causes 1, 2, 4 (seams frozen, no triangle covers two charts) and 3, 5 (LS fit over the footprint,
  all inside one continuous chart).
- Known limit: the seam floor. When the requested face count is below `floor * ~1.2` report it (UI warning, like the
  existing over-budget warning) and hand the remaining reduction to R2 or accept the floor.

**Best quality / general path: B1 (xatlas + closest-point re-bake), triggered automatically when A1 cannot reach the
budget or the residual gate fails (photogrammetry atlases, thousands of islands, tiny charts).**
- Order for a textured part: try A1; if reached faces <= budget*1.1 and residual 98th percentile <= ~1.5 texels ->
  done (texture untouched, exact colours). Else B1 on that image.
- B1 also gives the only route to shrink the .gsm texture at the same time and to decimate scans coming through
  `loaders._predecimate` (6M faces: lock floor is hopeless there).

Not recommended now: A3 (GPL + 55-65 MB), A4 (no wheels; gltfpack subprocess only as a Plan B), A2/C (own QEM, only if
A1's floor + B1's blur both prove unacceptable), B2, B3, D2.

## 5. Pipeline sketch for the top pick (A1 + E, with B1 as fallback)

`simplify.py`
1. `coarsen_detailed(...)`: for `has_uv` stop calling `_welded(f.mesh)`; call new `_decimate_uv_locked(f.mesh, tgt)`
   on the UV-split mesh itself. (Today it welds, which is what destroys the seams.)
2. `_decimate_locked(m, n)`: switch from the optional `pyfqmr` to `fast_simplification.simplify(V, F, target_count=n,
   preserve_border=True)` (already pinned, same algorithm); keep pyfqmr as the fallback. `_decimate` currently only
   locks when `_boundary_vertices(m)` is non-empty, which a UV-split mesh satisfies, but make the textured path call
   the locked variant explicitly and never fall back to the unlocked one (that would silently reintroduce the bug).
3. New `_seam_floor(m) -> int` (faces touching a border vertex) -> `fit_detailed_to` / `coarsen_detailed` clamp
   `tgt = max(tgt, floor)` and return a flag `floor_hit` (surfaced like the existing over-budget warning); if the user
   requires fewer faces, route that image to step 7.
4. Replace `transfer_uv` by `fit_uv_affine(src, uv0, d)`:
   a. islands of `src` via existing `_uv_islands` (face labels); vertex label = island of any incident face.
   b. every new face of `d` lies in one island (borders frozen): island = label of the nearest `src` face centre
      (cKDTree as in `_decimate_textured`; the nearest-face vote is now unambiguous). Frozen border vertices keep their
      original (vertex, island) UV exactly (position match with `src`, no projection).
   c. for each face: 10 barycentric sample points -> closest point restricted to that island's triangle set (reuse the
      per-island sorted-face trick already in `transfer_uv`) -> `_bary_uv` UV; solve corner UV by batched least
      squares (3x3 normal matrix of the barycentric basis, `np.linalg.solve` over all faces).
   d. emit the usual uv-split mesh + per-corner uv (same return shape as `transfer_uv`: `(mesh, uv)`), so
      `gdl._merge_faithful`, `texture_size`, `frame_parts` stay untouched.
5. Residual gate: new `_uv_residual(src, uv0, d, uv) -> np.ndarray` (texels, per face) next to `_Ref.vertex_dev`;
   `coarsen_detailed` stores `data["uv_resid_px"]` (98th percentile) beside `err_mm`; if above `TEX_RESID_PX` (~1.5, tune)
   mark the fit `needs_bake`.
6. `loaders._decimate_textured` (scan pre-decimation): leave as is for now but do not trust its UV; scans go to step 7.
7. Fallback B1, new module `objcreator/texbake.py` (xatlas + Pillow + scipy only):
   - `rebake_image(parts, src_image_path, out_path, max_side) -> (new_parts)`; group ALL fits that share one source
     image (a material is not the key: `_prepare_textures` keys by image path, several materials can share one image) so
     one `xatlas.Atlas` packs them together (`add_mesh` per part, `generate(pack_options)`; `vmapping` re-splits
     vertices, `uvs` per new vertex).
   - Image size: texel density of the source (sum of source UV area per surface area) x new surface area, capped by
     `build.TEX_MAX_SIDE` (power-of-two not required by Archicad).
   - Raster: ID image with `PIL.ImageDraw.polygon` in mode "I" (face index as fill value, no rasteriser dependency),
     per-texel barycentric from the ID map, 3D point = barycentric of the new face, source UV = closest source point
     (cKDTree over area-weighted dense surface samples carrying (island, UV); restrict by island of the nearest face),
     bilinear sample of the source image with wrap (`np.mod`), write texels. Edge padding 2-4 px by nearest-filled
     texel (`scipy.ndimage.distance_transform_edt` indices) so bilinear filtering in Archicad does not bleed.
   - Save PNG/JPG (JPG q90 if no alpha, like `_prepare_textures`), return a new `TextureRef`; set the new per-vertex UV
     into `Fit.data["uv"]`.
8. `build.py` `_prepare_textures`: call the rebake before it (or pass the baked file through); skip its LANCZOS
   downscale when the baked side is already <= `TEX_MAX_SIDE`; `Fit.data["uv"]` and the material's `TextureRef` must be
   replaced together, otherwise old UV + new image = shattered again.
9. `gdl.py`: no change to `texture_frames` / `PGON{2}`. `texture_size` percentile clamp can stay (harmless) and later
   be tightened because locked/LS-fitted UV has far fewer sliver maps.

Acceptance (one run per item, real objects only, per `feedback-minimal-testing-real-objects`): the object that
currently fails; assert border vertices unmoved (positions equal to the source border), report `floor`, residual p98 in
texels, and view in Archicad 3D window once.

## 6. Open risks

- No measurement yet: causes in section 1 are inferred from code. Run the section 2 diagnostic first; if the residual
  is not concentrated at seams, A1 alone will not suffice.
- Seam floor can dominate: models with hundreds+ islands (photogrammetry, auto-unwrapped OBJ/GLB). Then A1 reaches
  nothing and B1 (or A3/A4) is the real fix. Decide the floor threshold from the diagnostic, not by guess.
- `preserve_border` also freezes REAL open borders and non-manifold edges; and the fast-simplification collapse check
  `flipped()` is geometric only: confirm no UV-space fold-over (new triangle with flipped UV orientation) with an
  assert on the sign of the per-triangle UV determinant before/after.
- Locked borders must stay bit-identical across the two sides of a seam (same positions) so no crack appears; verify
  by position equality after decimation, not by tolerance.
- B1: blur from double resampling; mip/filter behaviour of Archicad 3D window unknown (padding of 2-4 px assumed);
  loss of tiling; xatlas speed on >500k faces; python `xatlas` returns UV normalised (assumed, verify on first use:
  `atlas.width/height`); xatlas is unofficial bindings (version 0.0.11, 2025-07), `add_uv_mesh` exists but unused here.
- Closest-point bake speed: `trimesh.proximity.closest_point` (rtree, Python loops) is too slow for millions of
  texels; use the KD-tree-of-samples approach (accuracy ~ sample spacing, set it to <= half a texel) or `embreex`
  4.4.0.post1 ray casting (cp313 wheels win 13 MB, mac arm64 5 MB / x86_64 13 MB) if exact hits are needed.
- Shared images across materials/parts: rebake per image, otherwise parts that sample the same texels get different
  atlases and `merge_duplicate_materials` / `lean.py` dedupe (keys on `texture.path`) may merge wrongly.
- Tiled materials (UV outside 0..1): B1 breaks them; they must stay on the A path (detect: UV bbox beyond 1 +/- eps).
- GPL: A3 (pymeshlab) and B2 (bpy) must not be bundled in the MIT exe without a licence decision.
- `fast-simplification` is being edited around (someone changed `simplify.py` while I read it); coordinate before
  implementing so `_decimate_locked` is not changed twice.

## 7. Sources (all read 2026-12-14 unless noted)

PyPI JSON API: xatlas 0.0.11, pymeshlab 2025.7.post1, pyfqmr 0.5.0, fast-simplification 0.2.0, meshoptimizer 0.2.30a0,
meshopt 0.1.1, pymeshoptimizer 0.3.0, open3d 0.20.0, bpy 5.3.1, embreex 4.4.0.post1, nvdiffrast (404). Local:
fast_simplification 0.2.0 `simplify.py` / `Simplify.h`. Papers (from knowledge, not re-fetched): Garland & Heckbert,
"Simplifying surfaces with color and texture using quadric error metrics" (IEEE Vis 1998); Hoppe, "New quadric metric
for simplifying meshes with appearance attributes" (IEEE Vis 1999); Cohen, Olano, Manocha, "Appearance-preserving
simplification" (SIGGRAPH 1998); Hasselgren et al., "Appearance-driven automatic 3D model simplification" (EGSR 2021);
arXiv 2409.15458 (see `COMPRESSION_PLAN.md`).
