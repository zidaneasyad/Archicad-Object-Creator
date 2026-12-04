"""Flat colour per material (Prompt 1).

One flat sRGB colour per source material, chosen in this priority order:
  1. texture   - base-colour image found on disk: mean in LINEAR light (sRGB->linear per px, mean, ->sRGB),
                 alpha=0 pixels ignored. Search: direct path, same folder (+ textures/, maps/, <stem>.fbm/),
                 extra dirs (e.g. images extracted from the file), Settings.texture_search_dirs.
  2. material  - render-material base/diffuse colour, unless it is a placeholder:
                 flat grey 120..136 with a texture slot, white factor on a glTF texture slot,
                 or near-black (<30) on a metal/reflective material.
  3. display   - object display colour, then layer colour (3dm); then vertex-colour average.
  4. hint      - name hints: chrome/steel/nickel/alu/metal, glass (+ transparency 0.6), black/rubber.
                 Nothing at all -> neutral grey (204), still tagged "hint".

All colours handed to `resolve` are floats 0..1 tagged with their space ("srgb" or "linear").
The result is a MaterialSpec with .color in sRGB floats 0..1 (exact /255 of the 0..255 ints),
.transparency, .source_of_colour and .texture (TextureRef) when a texture was used.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PureWindowsPath, PurePosixPath
from typing import Optional, Sequence

import numpy as np

from .model import MaterialSpec, Settings, TextureRef

# ---------------------------------------------------------------- constants
METAL_RGB = (200, 200, 205)
GLASS_RGB = (215, 230, 235)
GLASS_TRANSPARENCY = 0.6
DARK_RGB = (35, 35, 35)
DEFAULT_RGB = (204, 204, 204)

PLACEHOLDER_GREY = (120, 136)      # sRGB 0..255, inclusive, all channels, flat
NEAR_BLACK = 30                    # sRGB 0..255: every channel below this
MAX_TEXTURE_SIDE = 1024           # textures are downscaled to this before averaging
MAX_TEXTURE_SAMPLES = 1_000_000    # pixels sampled per texture (strided, unbiased)
SUBFOLDERS = ("textures", "Textures", "texture", "tex", "maps", "Maps", "images")
SOURCES = ("texture", "material", "display", "layer", "vertex", "hint")

_METAL_WORDS = ("chrome", "chromium", "steel", "stainless", "inox", "nickel", "metal", "silver", "mirror")


# ---------------------------------------------------------------- transfer functions
def srgb_to_linear(c):
    """sRGB 0..1 -> linear 0..1 (IEC 61966-2-1). Works on scalars and arrays."""
    c = np.clip(np.asarray(c, dtype=np.float64), 0.0, 1.0)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c):
    """linear 0..1 -> sRGB 0..1."""
    c = np.clip(np.asarray(c, dtype=np.float64), 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1.0 / 2.4) - 0.055)


def to255(rgb01) -> tuple:
    return tuple(int(round(float(max(0.0, min(1.0, v))) * 255)) for v in list(rgb01)[:3])


def _srgb01(rgb, space: str) -> np.ndarray:
    rgb = np.asarray(list(rgb)[:3], dtype=np.float64)
    return linear_to_srgb(rgb) if space == "linear" else np.clip(rgb, 0, 1)


# ---------------------------------------------------------------- texture lookup + average
def _basename(ref: str) -> str:
    """File name of a texture reference written on any OS (C:\\a\\b.jpg, /a/b.jpg, b.jpg, file:///...)."""
    ref = ref.strip().strip('"')
    if ref.lower().startswith("file://"):
        ref = ref[7:]
    return PureWindowsPath(ref).name if "\\" in ref else PurePosixPath(ref).name


@lru_cache(maxsize=64)
def _dir_index(root: str, depth: int = 4) -> dict:
    """lower-case file name -> path, for one search dir (walked once per process, bounded depth)."""
    idx: dict = {}
    root_p = Path(root)
    if not root_p.is_dir():
        return idx
    base_depth = len(root_p.parts)
    for dirpath, dirnames, filenames in os.walk(root_p):
        if len(Path(dirpath).parts) - base_depth >= depth:
            dirnames[:] = []
        for fn in filenames:
            idx.setdefault(fn.lower(), str(Path(dirpath) / fn))
    return idx


def find_texture(ref: Optional[str], base_dir: Optional[str] = None,
                 search_dirs: Sequence[str] = (), extra_dirs: Sequence[str] = ()) -> Optional[Path]:
    """Locate a referenced image: direct path -> model folder (+ usual sub-folders) -> extra dirs -> search dirs."""
    if not ref:
        return None
    ref = ref.strip().strip('"')
    if ref.startswith("*"):                       # FBX/assimp embedded-texture index, not a file
        return None
    name = _basename(ref)
    if not name:
        return None
    direct = Path(ref)
    if not direct.is_absolute() and base_dir:
        direct = Path(base_dir) / ref.replace("\\", "/")
    if direct.is_file():
        return direct
    cands = []
    if base_dir:
        b = Path(base_dir)
        cands += [b] + [b / s for s in SUBFOLDERS] + sorted(b.glob("*.fbm"))
    cands += [Path(d) for d in extra_dirs if d]
    for d in cands:
        p = d / name
        if p.is_file():
            return p
        if d.is_dir():                              # case-insensitive match (macOS/Linux)
            for q in d.iterdir():
                if q.name.lower() == name.lower() and q.is_file():
                    return q
    for d in search_dirs:
        if not d:
            continue
        hit = _dir_index(str(Path(d).expanduser().resolve())).get(name.lower())
        if hit:
            return Path(hit)
    return None


def texture_average(img) -> Optional[np.ndarray]:
    """Mean colour of an image (path or PIL image) in LINEAR light, returned as sRGB floats 0..1.
    Pixels with alpha == 0 are ignored. None when unreadable or fully transparent."""
    from PIL import Image
    try:
        im = img if isinstance(img, Image.Image) else Image.open(img)
        if getattr(im, "format", None) == "JPEG" and max(im.size) > MAX_TEXTURE_SIDE:
            im.draft("RGB", (MAX_TEXTURE_SIDE, MAX_TEXTURE_SIDE))   # decode at reduced size (cheap)
        im.load()
        if max(im.size) > MAX_TEXTURE_SIDE:          # averaging needs no detail: shrink big textures first
            im = im.copy() if isinstance(img, Image.Image) else im
            im.thumbnail((MAX_TEXTURE_SIDE, MAX_TEXTURE_SIDE))
    except Exception:
        return None
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA" if ("A" in im.getbands() or im.mode == "P") else "RGB")
    a = np.asarray(im)
    if a.dtype != np.uint8:                        # 16-bit PNG etc.
        a = (a.astype(np.float64) / (65535.0 if a.max() > 255 else 255.0) * 255).astype(np.uint8)
    h, w = a.shape[:2]
    step = max(1, int(np.ceil(np.sqrt(h * w / MAX_TEXTURE_SAMPLES))))
    a = a[::step, ::step].reshape(-1, a.shape[-1])
    if a.shape[1] == 4:
        a = a[a[:, 3] > 0]
    if len(a) == 0:
        return None
    lut = srgb_to_linear(np.arange(256) / 255.0)    # exact per-pixel sRGB->linear via LUT
    lin = lut[a[:, :3]].mean(axis=0)
    return linear_to_srgb(lin)


# ---------------------------------------------------------------- hints / placeholder tests
def _tokens(name: str) -> list:
    return [t for t in re.split(r"[^a-z]+", (name or "").lower()) if t]


def name_hint(name: str) -> Optional[str]:
    """'metal' | 'glass' | 'dark' | None from a material/layer name."""
    low = (name or "").lower()
    toks = _tokens(name)
    if any(w in low for w in _METAL_WORDS) or any(t.startswith("alu") for t in toks):
        return "metal"                       # 'mirrored glass' is a mirror -> metal grey
    if "glass" in low or "glazing" in low:
        return "glass"
    if "black" in low or "rubber" in low:
        return "dark"
    return None


def is_metal(name: str = "", metallic: float = 0.0, reflectivity: float = 0.0) -> bool:
    return (metallic or 0) > 0.5 or (reflectivity or 0) > 0.5 or name_hint(name) == "metal"


def is_placeholder(rgb255: Sequence[int], *, has_texture_slot: bool = False, metal: bool = False,
                   white_factor_slot: bool = False) -> bool:
    r, g, b = (int(v) for v in list(rgb255)[:3])
    lo, hi = PLACEHOLDER_GREY
    if has_texture_slot and max(r, g, b) - min(r, g, b) <= 3 and lo <= min(r, g, b) and max(r, g, b) <= hi:
        return True
    if white_factor_slot and has_texture_slot and min(r, g, b) >= 250:
        return True                          # glTF: factor 1.0 just means "use the texture"
    if metal and max(r, g, b) < NEAR_BLACK:
        return True
    return False


# ---------------------------------------------------------------- input record + resolver
@dataclass
class ColourInput:
    """Everything a loader knows about one material, before choosing a colour.
    Colours are floats 0..1; *_space says how to read them."""
    name: str
    base_color: Optional[tuple] = None          # render-material base/diffuse colour
    base_space: str = "srgb"                    # glTF / FBX / assimp: "linear"; 3dm, OBJ, IFC, DAE: "srgb"
    texture: Optional[str] = None               # base-colour texture reference as written in the file
    texture_factor: Optional[tuple] = None      # glTF baseColorFactor (linear multiplier on the texture)
    white_is_placeholder: bool = False          # glTF: white factor + texture slot = placeholder
    metallic: float = 0.0
    reflectivity: float = 0.0
    transparency: float = 0.0
    display_color: Optional[tuple] = None       # sRGB 0..1 (3dm object colour)
    layer_color: Optional[tuple] = None         # sRGB 0..1 (3dm layer colour)
    vertex_colors: Optional[np.ndarray] = None  # (n,3|4) 0..1
    vertex_space: str = "srgb"
    base_dir: Optional[str] = None              # folder of the model file
    extra_dirs: list = field(default_factory=list)   # e.g. folder of textures extracted from a .glb


def resolve(ci: ColourInput, s: Optional[Settings] = None) -> MaterialSpec:
    """Pick one flat colour for `ci` following the priority rules. Returns a MaterialSpec."""
    s = s or Settings()
    search = list(getattr(s, "texture_search_dirs", []) or [])
    transparency = float(np.clip(ci.transparency or 0.0, 0.0, 1.0))
    metal = is_metal(ci.name, ci.metallic, ci.reflectivity)
    has_slot = bool(ci.texture)

    def spec(rgb01, source, tex: Optional[Path] = None, tr: float = transparency):
        rgb = to255(rgb01)
        return MaterialSpec(name=ci.name, color=tuple(v / 255.0 for v in rgb),
                            texture=TextureRef(path=str(tex.resolve()), name=tex.name) if tex else None,
                            transparency=tr, source_of_colour=source)

    # 1. texture
    tex = find_texture(ci.texture, ci.base_dir, search, ci.extra_dirs) if has_slot else None
    if tex is not None:
        avg = texture_average(tex)
        if avg is not None:
            if ci.texture_factor is not None:       # glTF: colour = texture * factor, in linear light
                f = np.asarray(list(ci.texture_factor)[:3], dtype=np.float64)
                avg = linear_to_srgb(srgb_to_linear(avg) * np.clip(f, 0, 1))
            return spec(avg, "texture", tex)

    # 2. render-material colour
    if ci.base_color is not None:
        rgb = _srgb01(ci.base_color, ci.base_space)
        if not is_placeholder(to255(rgb), has_texture_slot=has_slot, metal=metal,
                              white_factor_slot=ci.white_is_placeholder):
            return spec(rgb, "material")

    # 3. display colour, layer colour, vertex colours
    for col, src in ((ci.display_color, "display"), (ci.layer_color, "layer")):
        if col is not None:
            rgb = np.clip(np.asarray(list(col)[:3], dtype=np.float64), 0, 1)
            if not is_placeholder(to255(rgb), metal=metal):
                return spec(rgb, src)
    if ci.vertex_colors is not None and len(ci.vertex_colors):
        vc = np.asarray(ci.vertex_colors, dtype=np.float64)
        if vc.max() > 1.0:
            vc = vc / 255.0
        if vc.shape[1] >= 4:
            vc = vc[vc[:, 3] > 0] if np.any(vc[:, 3] > 0) else vc
        lin = vc[:, :3] if ci.vertex_space == "linear" else srgb_to_linear(vc[:, :3])
        rgb = linear_to_srgb(lin.mean(axis=0))
        if not is_placeholder(to255(rgb), metal=metal):
            return spec(rgb, "vertex")

    # 4. name hints (material name first)
    hint = name_hint(ci.name)
    if hint == "metal" or (hint is None and (ci.metallic or 0) > 0.5):   # reflectivity alone != metal colour
        return spec(np.array(METAL_RGB) / 255.0, "hint")
    if hint == "glass":
        return spec(np.array(GLASS_RGB) / 255.0, "hint", tr=max(transparency, GLASS_TRANSPARENCY))
    if hint == "dark":
        return spec(np.array(DARK_RGB) / 255.0, "hint")
    # still nothing usable: keep a placeholder colour if one exists, else neutral grey
    if ci.base_color is not None:
        return spec(_srgb01(ci.base_color, ci.base_space), "material")
    return spec(np.array(DEFAULT_RGB) / 255.0, "hint")


def describe(m: MaterialSpec) -> str:
    """One line for logs/UI: name, sRGB 0..255, transparency, source."""
    return f"{m.name!r} srgb={m.srgb255} tr={m.transparency:.2f} src={m.source_of_colour}"
