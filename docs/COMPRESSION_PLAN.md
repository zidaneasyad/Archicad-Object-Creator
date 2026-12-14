# Compression methods — recon + plan (2026-12-04)

Scope: ways to make a model smaller for Object Creator, grouped by goal. Target is **GDL text inside a .gsm**
(cost model: `simplify.mesh_bytes`: VERT ~24 B, EDGE ~36 B/face, PGON ~24 B, textured face +120 B via PGON{2}).
So binary-format codecs (Draco, meshopt) help only the v2 web viewer's GLB, **not** the .gsm.

## What we already have (v1.1.0)
- Quadric decimation (`fast-simplification` via trimesh) with per-part face allocation, fold check, prism candidates.
- Weld/degenerate cleanup (`_clean`), duplicate-material merge, enclosed-shell drop, instance detection.
- UV transfer after decimation (`transfer_uv`, barycentric), texture copy into the .gsm.
- Gap: no quad output, no texture resize/recompress, no metadata strip, everything emitted as triangles.

## Methods by goal

### A. Keep geometric detail (smaller, looks the same)
| Method | Tool | Fit for us |
|---|---|---|
| Lossless cleanup: weld by tolerance, drop degenerate/duplicate faces, unused verts | trimesh (have) | yes, extend tolerance by unit |
| **Coplanar face merge** — flat regions become one N-gon PGON | trimesh `facets` + shapely union per facet | **biggest win for architecture objects** (furniture, boxes): a 2-tri rect → 1 PGON, a 200-tri flat panel → 1 PGON |
| Edge-collapse QEM with attribute preservation (UV seams, normals, borders locked) | `pymeshlab` `meshing_decimation_quadric_edge_collapse_with_texture`, `meshoptimizer` `simplify` with lock-border + attribute weights (`pymeshoptimizer`/`meshoptimizer` py) | better than current: keeps UV seams instead of re-projecting |
| Error-bounded decimation (Hausdorff target, not face count) | have `_dist`; meshoptimizer returns error | switch the budget loop to "max deviation ≤ tol" |
| Instancing (same part → one GDL subroutine, many CALLs/`ADDx`) | have `_instance_key` | extend to emit GDL `GOSUB` once per unique shape |
| Smooth-group / hard edges → EDGE status bits instead of extra geometry | GDL EDGE status (hidden/smooth) | reduces visible tessellation lines, not bytes |

### B. Keep the texture source
| Method | Tool | Notes |
|---|---|---|
| Keep original UVs, lock UV seams during decimation | pymeshlab / meshoptimizer (seam-aware) | replaces lossy re-projection |
| Resize textures to a max px (e.g. 1024/2048) by object size | Pillow (have) | huge .gsm win; textures are often > mesh |
| Re-encode: PNG→JPG when no alpha; optimise PNG (palette/quantise) | Pillow; optional `oxipng` | Archicad reads JPG/PNG only (no KTX2/WebP in library) |
| Dedupe identical textures by hash | hashlib | Rhino exports often duplicate |
| Texture atlas (many small maps → one) | `xatlas` (python `xatlas`) | optional; fewer materials but needs re-UV |
| Bake detail into a normal/albedo map then decimate harder | Blender bake / `xatlas` + raster | out of scope: GDL ignores normal maps |
| KTX2/Basis, WebP | `gltf-transform` | **web viewer GLB only** |

### C. Delete unnecessary metadata
- Drop: vertex colours when a material colour covers them, unused UV sets, custom normals (GDL computes), tangents,
  per-vertex skin/animation, empty nodes, cameras/lights, unused materials, layer/user strings from 3dm/IFC/FBX.
- Images: strip EXIF/ICC/text chunks on save (Pillow `save` without `exif`/`pnginfo`).
- GDL text: shortest float formatting (`%.4g` in metres → 0.1 mm), no comments, no redundant `MATERIAL` switches
  (sort PGONs by material), relative indices already used.
- Tools: own code (trimesh scene → only geometry+material+uv); `gltf-transform prune/dedup` for the GLB path.

### D. Convert to quads where possible
| Method | Tool | Notes |
|---|---|---|
| **Tri-pair merge** (join two tris sharing an edge when coplanar & convex & quad not too skewed) | own numpy (~80 lines), same logic as Blender `tris_convert_to_quads` | cheap, deterministic, keeps UVs; ~40–50 % fewer PGONs on CAD meshes |
| Coplanar N-gon (see A) | own | supersedes quads on flat areas |
| Full remesh to quads | Instant Meshes, QuadriFlow, QuadWild (CLI), `pymeshlab` `meshing_tri_to_quad_by_smart_triangle_pairing` | changes topology + loses UVs; use only for scanned/organic meshes, as an opt-in |
| Blender headless (`bpy` / `blender -b`) | `tris_convert_to_quads`, Decimate planar | heavy dependency; reference only |
GDL needs: PGON with 4+ edges must be planar (else Archicad splits/warns) → planarity tolerance check is mandatory.

## Recommended for the next push (cheap path, no new heavy deps)
1. **`compress.py`** module, pipeline after `_clean`, before/after decimation:
   `strip_metadata → dedupe_textures → resize/recode_textures → coplanar_merge → tri_pair_quads → emit`.
2. Coplanar merge + tri-pair quads in numpy/shapely (already deps). Planarity tol = min(0.1 mm, tol/10).
3. Texture: hash dedupe, max-px setting (default 2048, "Optimise" mode 1024), PNG→JPG q=90 if no alpha, strip EXIF.
4. GDL emitter: accept N-gon PGONs (+PGON{2} texture frame per face already exists), sort by material, `%.4g` floats.
5. Update `mesh_bytes` to count real edges per polygon so the budget loop sees the quad savings.
6. Settings / UI: `Compression` group — [x] Merge coplanar faces, [x] Quads where possible, Texture max px, [x] Strip metadata.
   "Convert as-is" (V2 M4) still runs lossless steps (A-cleanup, C, D tri-pair) — they never change shape.
7. Optional, later: `pymeshlab` seam-aware decimation (~60 MB wheel, check Mac universal2) behind an extra;
   `meshoptimizer` (small, has py binding) as alternative decimator; quad remesh as opt-in for scans.
8. Web viewer GLB (v2): `meshopt` / KTX2 via gltf-transform is optional, only for transfer speed.

## Acceptance (one run per item, real objects — see feedback-minimal-testing-real-objects)
- Poly Haven sample + one Rhino furniture file: .gsm bytes before/after, max deviation ≤ tol, textures still mapped in
  AC 3D window, no non-planar PGON warnings from LP_XMLConverter.

## Web recon addendum (2026-12-04)
- **meshoptimizer (PyPI `meshoptimizer`)**: has `simplify_with_attributes` (per-attribute weights, e.g. UV) + `vertex_lock`
  array; C API has a lock-border option (gltfpack `-slb`). Weight 0 = attribute ignored. PyPI version seen was 0.2.30a0
  (alpha) — pin + check Mac universal2 wheel before adopting. Candidate seam-aware decimator, much lighter than pymeshlab.
- **Texture-aware QEM theory**: Garland & Heckbert 1998 — 5D quadric (XYZ+UV). Seam rule: if one edge vertex is on a
  seam, only half-edge collapse *toward* the seam; never collapse an edge joining two seam vertices unless it is the seam.
  Implementable as a post-filter on our own collapse list if we stay on fast-simplification.
- Newer: "Simplifying Textured Triangle Meshes in the Wild" (arXiv 2409.15458) tracks surface correspondence instead of
  UVs → less texture bleeding. Research reference only.
- **Tri→quad**: PyMeshLab `meshing_tri_to_quad_dominant` (level 2 = better quad shape), backed by VCG `MakeDominant`.
  Optimal pairing = Blossom-Quad / max-weight matching on the dual graph; `networkx.max_weight_matching` (already a dep)
  can do this — weight = quad quality (planarity, angle near 90°). Greedy pairing is the cheap fallback.
- **Coplanar → N-gon**: same idea as Blender Decimate *Planar* / Limited Dissolve: dissolve edges whose dihedral angle is
  under a limit, with delimit on Material / UV seam / sharp. Use as our rules: never merge across material or UV island.
- **Quad remesh** (opt-in, scans only): `pyQuadriFlow` 0.0.4 on PyPI (QuadriFlow wrapper, Blender's remesher);
  QuadWild (Pietroni et al.) CLI; `quadrs` (Rust, Instant Meshes-based); `pyacvd` for uniform remesh. No pip
  Instant Meshes found.
- **GLB path (v2 viewer)**: `gltf-transform optimize` order = dedup → instance → palette → flatten → join → weld →
  simplify → resample → prune → texture compress → geometry compress (`--compress meshopt|draco|quantize`,
  `--texture-compress webp|ktx2`; KTX2 needs KTX-Software ≥ 4.4). Weld before simplify. Copy this order for `compress.py`.

### Revised recommendation
- Quads: `networkx.max_weight_matching` on the dual graph (no new dep) instead of a greedy pass.
- Seam-aware decimation: try `meshoptimizer` (small) before `pymeshlab` (~60 MB).
- Pipeline order borrowed from gltf-transform: dedup → weld → decimate → coplanar merge → quads → prune → textures.

Sources: pypi.org/project/meshoptimizer · github.com/zeux/meshoptimizer · arxiv.org/abs/2409.15458 ·
pymeshlab filter list · pypi.org/project/pyquadriflow · github.com/nicopietroni/quadwild · gltf-transform.dev/cli ·
docs.blender.org (Decimate modifier, Mesh Clean Up)

## Open questions
- Default texture max px (1024 vs 2048)?
- Is pymeshlab size acceptable after the slim install effort (v1.1.0)?
- Ship in v1.x (`main`) or only on `v2`?

## Recon addendum 2 (2026-12-14)
- **ReMatching Remesh** (Maggioli et al., arXiv 2305.09274; MIT): github.com/filthynobleman/rematching (C++17 CLI
  `Remesh input num_samples`, OBJ/OFF/PLY, lib + headers) and github.com/filthynobleman/rematching-blender-plugin
  (plain C API `rematching.h`, ctypes, NumPy fallback; README says AI-assisted, not fully reviewed). Exact vertex
  count, geodesic (uniform) or isophotic (curvature-weighted). UVs only approximate (copied from source face corners),
  sharp edges not handled, isotropic triangles. Verdict: **opt-in for scans / organic meshes only** (same slot as
  quad remesh); wrong for CAD furniture (rounds creases, more faces on flat panels than QEM or coplanar merge).
- **GDL primitive fitting** (not in the lists above, biggest GDL-only win): fit cylinders / cones / revolved and swept
  profiles and emit `CYLIND`, `REVOLVE`, `EXTRUDE`, `TUBE`, `PRISM_` instead of meshes. Tens of bytes per part,
  curvature follows `RESOL`, so one body serves every LOD. Extends today's box/prism candidates in `_fit_hybrid`.
- **Border-locked decimation** (needed for the LOD-holes fix): meshoptimizer `SimplifyLockBorder` / `vertex_lock`
  (MIT) but PyPI `meshoptimizer` 0.2.30a0 is sdist-only (no Win/Mac wheels, needs a compiler) -> not shippable;
  pyfqmr `preserve_border` has wheels -> preferred.
- Draco / meshopt / KTX2: input decoding (DracoPy) and web-viewer GLB only; no effect on .gsm size.
