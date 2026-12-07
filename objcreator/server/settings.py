"""API settings <-> engine model.Settings (docs/V2_API.md section 4). Full snapshot per job, no hidden state."""
from __future__ import annotations
import hashlib
import json

from objcreator import archicad
from objcreator.model import Settings
from .errors import ApiError

_B, _I, _F, _S, _E, _L = "bool", "int", "float", "string", "enum", "list"
_BOTH = ["asis", "optimise"]


def _f(name, type_, default, label, group, modes=_BOTH, inv=("build",), **kw):
    return dict(name=name, type=type_, default=default, label=label, group=group, modes=list(modes),
                invalidates=list(inv), **kw)


_FIELDS: list[dict] = [
    _f("mode", _E, "optimise", "Mode", "mode", [], ("fit", "build"), enum=["asis", "optimise"],
       help="As-is: faithful single-level build. Optimise: 3 LODs under a size budget."),
    _f("archicad_name", _S, "", "Library part name", "output", help="Empty = cleaned source file name."),
    _f("unit", _E, "auto", "Unit", "import", inv=("load",), enum=["auto", "mm", "cm", "m", "in", "ft"]),
    _f("up_axis", _E, "auto", "Up axis", "import", inv=("load",), enum=["auto", "Y", "Z"]),
    _f("rotate_z_deg", _E, 0, "Rotate", "import", inv=("load",), enum=[0, 90, 180, 270], unit="deg"),
    _f("origin", _E, "bottom_center", "Origin", "import", inv=("load",),
       enum=["bottom_center", "min_corner", "bottom_back_left"]),
    _f("texture_search_dirs", _L, [], "Texture search folders", "import", inv=("load",)),
    _f("tolerance_mm", _F, 8.0, "Tolerance", "simplify", ["optimise"], ("fit",), min=0.5, max=60.0, step=0.5, unit="mm"),
    _f("simple_tol_factor", _F, 4.0, "Simple level factor", "simplify", ["optimise"], ("fit",), min=1.5, max=20.0, step=0.5),
    _f("budget_mb", _F, 2.0, "Size budget", "simplify", inv=("fit",), min=0.0, max=1024.0, step=0.5, unit="MB",
       help="0 = no limit. Optimise: hard target. As-is: warning threshold only."),
    _f("lean", _B, False, "Lossless clean", "simplify", inv=("fit",),
       help="Weld exact duplicates, drop degenerate / duplicate faces, hidden inner shells, unused materials and "
            "texture metadata; compact GDL text. Never changes visible geometry or textures."),
    _f("min_part_mm", _F, 4.0, "Min part size", "simplify", inv=("fit", "plan"), min=0.0, max=200.0, step=0.5, unit="mm"),
    _f("keep_floor_parts", _B, True, "Keep floor parts", "simplify", inv=("fit",)),
    _f("keep_textures", _B, True, "Keep textures", "simplify", ["optimise"], ("fit",), help="As-is always keeps textures."),
    _f("full_textures", _B, False, "Keep full-resolution textures", "simplify",
       help="Do not shrink textures larger than 2048 px (bigger .gsm folder, sharper surfaces). UI default: on in as-is, off in Optimise."),
    _f("plan_quality", _E, "full", "Plan quality", "plan", inv=("plan",), enum=["full", "compressed"]),
    _f("plan_res_mm", _F, 1.5, "Plan resolution", "plan", inv=("plan",), min=0.2, max=10.0, step=0.1, unit="mm",
       help="Compressed plan only."),
    _f("lod_default", _E, 2, "Default LOD", "object", ["optimise"], enum=[0, 1, 2, 3],
       help="0 Auto, 1 Detailed, 2 Medium, 3 Simple"),
    _f("faithful_2d_sections", _B, True, "Faithful 2D + sections", "object", ["optimise"]),
    _f("plan_display", _E, 2, "Plan display", "object", enum=[1, 2], help="1 Projected (live), 2 Symbolic (baked)"),
    _f("show_projection", _E, 2, "Show projection", "object", enum=[1, 2],
       help="1 To Floor Plan Range, 2 Entire Element"),
    _f("show_edges_2d", _B, True, "Edges in plan", "object"),
    _f("hotspot_bbox", _B, True, "Bounding-box hotspots", "object"),
    _f("smooth_edges_3d", _B, True, "Smooth edges 3D", "object"),
    _f("show_edges_3d", _B, False, "Show edges 3D", "object"),
    _f("fill_type", _I, 1, "Fill type", "attributes", min=0),
    _f("fill_pen", _I, 1, "Fill pen", "attributes", min=0),
    _f("fill_bg_pen", _I, 0, "Fill background pen", "attributes", min=0),
    _f("overhead_ltype", _I, 2, "Overhead line type", "attributes", min=1),
    _f("overhead_pen", _I, 1, "Overhead pen", "attributes", min=1),
    _f("cut_height_m", _F, 1.0, "Cut height", "attributes", min=0.0, max=10.0, step=0.1, unit="m"),
]
FIELDS = {f["name"]: f for f in _FIELDS}
_LOAD = [n for n, f in FIELDS.items() if "load" in f["invalidates"]]
_FIT = [n for n, f in FIELDS.items() if "fit" in f["invalidates"]]
_PLAN = [n for n, f in FIELDS.items() if "plan" in f["invalidates"]]


def schema() -> dict:
    return {"fields": _FIELDS, "modes": ["asis", "optimise"]}


def defaults() -> dict:
    return {f["name"]: (list(f["default"]) if isinstance(f["default"], list) else f["default"]) for f in _FIELDS}


def _bad(field: str, reason: str) -> ApiError:
    return ApiError(400, "bad_settings", f"{field}: {reason}", {"field": field, "reason": reason})


def _coerce(f: dict, v):
    n, t = f["name"], f["type"]
    if t == _B:
        if isinstance(v, bool):
            return v
        raise _bad(n, "expected true/false")
    if t == _S:
        return archicad.sanitize_name(v) if str(v).strip() else ""
    if t == _L:
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise _bad(n, "expected list of strings")
        return list(v)
    if t == _E:
        for opt in f["enum"]:
            if v == opt or (isinstance(opt, int) and not isinstance(v, bool) and str(v) == str(opt)):
                return opt
        raise _bad(n, f"must be one of {f['enum']}")
    if isinstance(v, bool):
        raise _bad(n, "expected a number")
    if v is None and n == "budget_mb":                 # null = no limit
        return 0.0
    try:
        x = int(v) if t == _I else float(v)
    except (TypeError, ValueError):
        raise _bad(n, "expected a number") from None
    lo, hi = f.get("min"), f.get("max")
    if (lo is not None and x < lo) or (hi is not None and x > hi):
        raise _bad(n, f"out of range {lo}..{hi}")
    return x


def normalise(raw: dict | None) -> tuple[dict, list[str]]:
    """Fill defaults, validate. -> (settings, fields whose value was altered by normalisation)."""
    raw = dict(raw or {})
    out, changed = defaults(), []
    for k, f in FIELDS.items():
        if k in raw:
            out[k] = _coerce(f, raw[k])
            if out[k] != raw[k]:
                changed.append(k)
    if out["mode"] == "asis" and not out["keep_textures"]:
        out["keep_textures"] = True
        changed.append("keep_textures")
    return out, changed          # unknown fields are ignored (forward compatibility)


def invalidates(old: dict, new: dict) -> list[str]:
    st: set = set()
    for k, f in FIELDS.items():
        if old.get(k) != new.get(k):
            st.update(f["invalidates"])
    return [s for s in ("load", "fit", "plan", "build") if s in st]


def to_engine(d: dict, out_dir: str = "", default_name: str = "Object") -> Settings:
    """Normalised API settings -> engine Settings. asis = faithful single-level, optimise = hybrid 3-LOD."""
    asis = d["mode"] == "asis"
    name = d["archicad_name"] or archicad.sanitize_name(default_name)
    return Settings(
        unit=d["unit"], up_axis=d["up_axis"], rotate_z_deg=int(d["rotate_z_deg"]), origin=d["origin"],
        mode="faithful" if asis else "hybrid", multi_lod=not asis,
        tolerance_mm=float(d["tolerance_mm"]), min_part_mm=float(d["min_part_mm"]),
        keep_floor_parts=d["keep_floor_parts"], budget_bytes=int(round(float(d["budget_mb"] or 0) * 1048576)),
        lean=bool(d["lean"]), full_textures=bool(d["full_textures"]),
        texture_search_dirs=list(d["texture_search_dirs"]),
        plan_res_mm=float(d["plan_res_mm"]), plan_quality=d["plan_quality"],
        fill_type=int(d["fill_type"]), fill_pen=int(d["fill_pen"]), fill_bg_pen=int(d["fill_bg_pen"]),
        show_edges_2d=d["show_edges_2d"], hotspot_bbox=d["hotspot_bbox"], plan_display=int(d["plan_display"]),
        show_projection=int(d["show_projection"]), overhead_ltype=int(d["overhead_ltype"]),
        overhead_pen=int(d["overhead_pen"]), cut_height_m=float(d["cut_height_m"]),
        smooth_edges_3d=d["smooth_edges_3d"], show_edges_3d=d["show_edges_3d"], archicad_name=name, title=name,
        keep_textures=True if asis else d["keep_textures"], lod_default=int(d["lod_default"]),
        simple_tol_factor=float(d["simple_tol_factor"]), faithful_2d_sections=d["faithful_2d_sections"],
        out_dir=out_dir)


def _h(d: dict, names: list[str], extra=()) -> str:
    return hashlib.sha1(json.dumps([d.get(n) for n in names] + list(extra), sort_keys=True, default=str)
                        .encode()).hexdigest()[:16]


def keys(d: dict, source: str = "", load_key: str | None = None) -> tuple[str, str, str]:
    """(load_key, fit_key, plan_key). fit/plan keys include the load key (section 4.3). Pass the asset's own
    `load_key` so a fit/plan is tied to the geometry actually loaded."""
    lk = load_key or _h(d, _LOAD, [source])
    return lk, _h(d, _FIT, [lk, d["mode"]]), _h(d, _PLAN, [lk])
