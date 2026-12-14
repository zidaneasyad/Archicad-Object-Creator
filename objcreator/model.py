"""Shared data contract for Object Creator. Every module imports from here; nobody redefines these.
Units: metres internally, Z-up, object footprint centred on X/Y, base at z = 0 after loading (Settings.origin)."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional, Literal
import numpy as np
import trimesh


@dataclass
class TextureRef:
    path: str                      # absolute path of image file on disk (jpg/png)
    name: str                      # library file name to embed, e.g. "LoungeChair_v3_diff.jpg" (unique per object+version)


@dataclass
class MaterialSpec:
    name: str                                  # source material name
    color: tuple = (0.8, 0.8, 0.8)             # rgb 0..1 base colour
    texture: Optional[TextureRef] = None       # base-colour texture, if any
    ac_surface: Optional[str] = None           # Archicad surface name chosen by user (overrides colour/texture)
    transparency: float = 0.0                  # 0..1
    source_of_colour: str = "material"         # texture|material|display|layer|vertex|hint (UI badge)

    @property
    def srgb255(self) -> tuple:
        return tuple(int(round(max(0.0, min(1.0, c)) * 255)) for c in self.color[:3])


@dataclass
class Part:
    name: str
    mesh: trimesh.Trimesh                      # metres, Z-up; keeps visual.uv if source had UVs
    material: int = 0                          # index into Asset.materials
    uv: Optional[np.ndarray] = None            # (n_vertices, 2) or None
    src: int = -1                              # index of the source mesh in the file (loader), -1 = unknown


@dataclass
class Asset:
    source: str
    parts: list[Part]
    materials: list[MaterialSpec]
    unit_guess: str = "m"                      # what the loader decided: "mm","cm","m","in","ft"
    up_guess: str = "Z"                        # "Y" or "Z" (source up axis)
    # full-resolution meshes when the loader pre-decimated `parts` (huge scans). `parts` is then the reduced working
    # copy (preview, plan bake, Optimise fits); as-is 3D uses loaders.full_asset(). None = parts ARE full resolution.
    full_parts: Optional[list] = field(default=None, repr=False)

    @property
    def extents(self) -> np.ndarray:
        lo = np.min([p.mesh.bounds[0] for p in self.parts], 0); hi = np.max([p.mesh.bounds[1] for p in self.parts], 0)
        return hi - lo


@dataclass
class Settings:
    # import
    unit: Literal["auto", "mm", "cm", "m", "in", "ft"] = "auto"
    up_axis: Literal["auto", "Y", "Z"] = "auto"
    rotate_z_deg: int = 0                      # 0/90/180/270
    origin: Literal["bottom_center", "min_corner", "bottom_back_left"] = "bottom_center"   # X/Y centred, base on z=0
    # simplification
    mode: Literal["hybrid", "faithful"] = "hybrid"
    tolerance_mm: float = 8.0                  # hybrid: max 90th-pct surface error per part
    min_part_mm: float = 4.0                   # parts smaller than this are dropped (both modes)
    keep_floor_parts: bool = True              # never drop parts touching z<=2 mm
    budget_bytes: Optional[int] = 2 * 1024 * 1024   # .gsm size limit; 0 / None = no limit (no budget loop)
    texture_search_dirs: list = field(default_factory=list)   # extra dirs to look for missing texture images
    # 2D
    plan_mode: Literal["baked", "project2"] = "baked"   # default value of bProject2D param
    plan_res_mm: float = 1.5                   # compressed plan: raster resolution (full picks its own, <= 0.7 mm)
    plan_quality: Literal["compressed", "full"] = "full"   # full = high-res vector hidden-line of the ORIGINAL mesh
    # object settings (GDL params, grouped under Title params like Archicad's own 3D-import object)
    use_fill: bool = False                     # gs_use_fill: False = no FILL/POLY2_B (outline + inner lines only)
    fill_type: int = 1                         # gs_fill_type (attribute index; 1 = first fill = "Empty Fill")
    fill_pen: int = 1
    fill_bg_pen: int = 0
    show_edges_2d: bool = True                 # bShowEdges2D: draw inner hidden-line detail in plan
    hotspot_bbox: bool = True                  # bHotspotBBox
    plan_display: int = 2                      # iPlanDisplay: 1 Projected (live PROJECT2), 2 Symbolic (baked)
    show_projection: int = 2                   # iShowProj: 1 To Floor Plan Range, 2 Entire Element
    overhead_ltype: int = 2                    # gs_ovh_ltype (line type index; 2 = first dashed type)
    overhead_pen: int = 1                      # gs_ovh_pen
    cut_height_m: float = 1.0                  # gs_cut_h: lines above it are "overhead" when iShowProj = 1
    smooth_edges_3d: bool = True               # bSmoothEdges
    show_edges_3d: bool = False                # bShowEdges3D
    archicad_name: str = ""                    # library part name (default = cleaned source file name)
    # materials
    keep_textures: bool = True                 # faithful mode: write DEFINE TEXTURE/MATERIAL + TEVE uv
    full_textures: bool = False                # True: never downscale textures > 2048 px (build._prepare_textures)
    lean: bool = False                         # lossless clean (objcreator/lean.py) + compact GDL text
    # levels of detail (one .gsm holds all three; iDetLevel3D picks one)
    multi_lod: bool = True                     # False: legacy single-level gsm per `mode`
    lod_default: int = 2                       # default iDetLevel3D: 1 Detailed, 2 Medium, 3 Simple (0 Auto by scale)
    simple_tol_factor: float = 4.0             # Simple level tolerance = tolerance_mm * this
    faithful_2d_sections: bool = True          # plan symbol + sections/elevations always use Detailed geometry
    # output
    title: str = "Object"
    subtype_guid: str = "103E8D2C-8230-42E1-9597-46F84CCE28C0"   # General GDL Object
    out_dir: str = ""

    @property
    def budget_mb(self) -> float:
        return (self.budget_bytes or 0) / (1024 * 1024)

    @property
    def has_budget(self) -> bool:
        return bool(self.budget_bytes) and self.budget_bytes > 0


@dataclass
class Fit:
    part: str
    kind: Literal["prism", "box", "mesh", "faithful", "cylinder", "cone", "revolve"]
    mesh: trimesh.Trimesh                      # what will be drawn (for preview)
    err_mm: float
    est_bytes: int
    material: int
    data: dict = field(default_factory=dict)   # kind-specific: prism{axis,lo,hi,polys} box{bounds} mesh/faithful{uv} cylinder|cone|revolve: lathe.py


@dataclass
class LodFits:
    """Three levels of detail. detailed = faithful (cleanup only, may be decimated to fit the budget),
    medium = hybrid at tolerance_mm, simple = coarse hybrid (tolerance_mm * simple_tol_factor, tiny parts -> box)."""
    detailed: list[Fit]
    medium: list[Fit]
    simple: list[Fit]
    tol_medium_mm: float
    tol_simple_mm: float
    detailed_ratio: float = 1.0                # face fraction kept in Detailed after budget coarsening
    warnings: list[str] = field(default_factory=list)
    detailed_full: list = field(default_factory=list, repr=False)   # uncoarsened faithful fits (budget re-tries)

    def level(self, n: int) -> list[Fit]:
        return {1: self.detailed, 2: self.medium, 3: self.simple}.get(int(n), self.medium)

    def est_bytes(self, n: int | None = None) -> int:
        if n is None:
            return sum(self.est_bytes(k) for k in (1, 2, 3))
        return int(sum(f.est_bytes for f in self.level(n)))


@dataclass
class Plan2D:
    outline: list[np.ndarray]                  # closed loops (m, first point not repeated), drawn with gs_cont_pen
    inner: list[np.ndarray]                    # polylines (m), drawn with gs_inner_pen
    inner_closed: list = field(default_factory=list)   # per inner polyline: True = closed loop (empty = all closed)
    inner_z: list = field(default_factory=list)        # per inner polyline: height (m) of its visible surface
    fills: list = field(default_factory=list)          # [[exterior, hole, ...]] arrays: fill region (even-odd)
    res_mm: float = 0.0
    quality: str = "compressed"
    n_points: int = 0

    def is_closed(self, i: int) -> bool:
        return self.inner_closed[i] if i < len(self.inner_closed) else True


@dataclass
class BuildResult:
    gsm_path: str
    xml_path: str
    textures: list[TextureRef]                 # image files that must be embedded next to the .gsm
    gsm_bytes: int
    fits: list[Fit]
    plan: Plan2D
    src_faces: int
    out_faces: int
    warnings: list[str]
    tolerance_used_mm: float
    lods: Optional["LodFits"] = None           # multi-LOD build: all three levels (fits = the default level)
    lod_bytes: dict = field(default_factory=dict)   # {1,2,3: estimated GDL bytes per level}
