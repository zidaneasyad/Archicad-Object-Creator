"""Build pipeline: fit -> plan bake -> GDL xml -> LP_XMLConverter -> budget loop. No Archicad connection."""
from __future__ import annotations

import dataclasses
import glob
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .gdl import library_xml, textured_materials, write_library_xml
from .model import Asset, BuildResult, LodFits, Settings, TextureRef
from .plan2d import bake_plan
from .loaders import full_asset, is_reduced
from .simplify import Cancelled, fit_detailed_to, fit_lods, fit_parts_ex

MAX_BUDGET_RETRIES = 6
ASIS_WARN_BYTES = 100 * 2**20      # as-is 3D script estimate above this: converter failures are reported as "too large"
HARMLESS = ("missing ancestor",)


def find_converter() -> str:
    """Path of Archicad 30's LP_XMLConverter. Env OC_LPXML overrides. Raises FileNotFoundError if none."""
    env = os.environ.get("OC_LPXML")
    if env:
        if Path(env).is_file():
            return env
        raise FileNotFoundError(f"OC_LPXML points to a missing file: {env}")
    cands: list[str] = []
    if sys.platform.startswith("win"):
        roots = {os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"), r"C:\Program Files"}
        for r in filter(None, roots):
            rp = Path(r)
            if not rp.is_dir():
                continue
            for g in rp.iterdir():                                   # case-insensitive GRAPHISOFT
                if g.name.lower() != "graphisoft":
                    continue
                for a in g.iterdir():
                    if a.name.lower() == "archicad 30":
                        for fn in a.iterdir():
                            if fn.name.lower() == "lp_xmlconverter.exe":
                                cands.append(str(fn))
    elif sys.platform == "darwin":
        base = "/Applications/GRAPHISOFT/Archicad 30"
        cands.append(f"{base}/Archicad 30.app/Contents/MacOS/LP_XMLConverter.app/Contents/MacOS/LP_XMLConverter")
        cands += glob.glob(f"{base}/**/LP_XMLConverter", recursive=True)
    for c in cands:
        if Path(c).is_file():
            return c
    raise FileNotFoundError("Archicad 30 LP_XMLConverter not found; set OC_LPXML to its path")


def compile_xml(xml_text, title: str, out_dir: str, texture_files=(), converter: str | None = None):
    """Write xml, run convertlibrary. Returns (gsm_path, xml_path, converter_log). Raises RuntimeError if no gsm.
    xml_text: the xml string, or a callable writer(path) that writes it (streamed, for huge as-is meshes)."""
    conv = converter or find_converter()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="oc_build_") as tmp:
        xd, gd = Path(tmp) / "xml", Path(tmp) / "gsm"
        xd.mkdir()
        if callable(xml_text):
            xml_text(xd / f"{title}.xml")
        else:
            (xd / f"{title}.xml").write_text(xml_text, encoding="utf-8")
        for t in texture_files:                                       # images resolvable next to the xml
            shutil.copy(t.path, xd / t.name)
        r = subprocess.run([conv, "convertlibrary", "-l", "UTF8", "-reportlevel", "2", "-interpret", str(xd), str(gd)],
                           capture_output=True, text=True, errors="replace")
        log = (r.stdout or "") + (r.stderr or "")
        g = gd / f"{title}.gsm"
        if not g.exists():
            raise RuntimeError("LP_XMLConverter produced no .gsm:\n" + log[-3000:])
        gsm = out / f"{title}.gsm"
        xmlp = out / f"{title}.xml"
        shutil.copy(g, gsm)
        shutil.copy(xd / f"{title}.xml", xmlp)
    return str(gsm), str(xmlp), log


def converter_errors(log: str) -> list[str]:
    """Error lines of a converter log, ignoring the harmless 'Missing ancestor'."""
    return [ln.strip() for ln in log.splitlines()
            if "error" in ln.lower() and not any(h in ln.lower() for h in HARMLESS)]


def _unique_textures(asset, fits, s):
    textures, names = [], set()
    for t in textured_materials(asset, fits, s).values():
        if t.name not in names:
            names.add(t.name)
            textures.append(t)
    return textures


def _copy_textures(textures, out_dir):
    for t in textures:                                       # keep images next to the gsm for the embed step
        dst = Path(out_dir) / t.name
        if Path(t.path).resolve() != dst.resolve():
            shutil.copy(t.path, dst)


TEX_MAX_SIDE = 2048
TEX_EXT = {"JPEG": ".jpg", "PNG": ".png", "BMP": ".bmp", "TIFF": ".tif", "GIF": ".gif"}   # Archicad-readable


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve() or (b.exists() and a.samefile(b))
    except OSError:
        return False


def _prepare_textures(asset: Asset, s: Settings, out_dir: str, warn) -> None:
    """Before library_xml: each distinct texture image -> longest side <= TEX_MAX_SIDE (LANCZOS, JPEG q90), renamed
    '<title>_tex<NN>.<ext>' with the extension of the REAL image format (Rhino embeds JPEG data under '.png' names;
    other formats are re-saved as PNG), written next to the gsm. Pixel rows are kept as stored (no EXIF rotation),
    which is what the uv refer to. Sets TextureRef.path/name on asset.materials in place, so textured_materials()
    and the DEFINE TEXTURE line use the new name. `s.full_textures` skips the downscale (originals kept at full size)."""
    from PIL import Image

    done: dict[str, TextureRef] = {}
    for i, spec in enumerate(asset.materials):
        tex = spec.texture
        if tex is None:
            continue
        key = str(Path(tex.path).resolve())
        if key not in done:
            src = Path(tex.path)
            stem = Path(out_dir) / f"{s.title}_tex{len(done):02d}"
            stem.parent.mkdir(parents=True, exist_ok=True)
            try:
                with Image.open(src) as im:
                    fmt, (w, h) = im.format, im.size
                    ext = TEX_EXT.get(fmt, ".png")
                    dst = stem.with_suffix(ext)
                    big = max(w, h) > TEX_MAX_SIDE and not s.full_textures
                    odd = fmt not in TEX_EXT or im.mode not in ("RGB", "RGBA", "L", "LA", "P")
                    if big or odd:
                        im2 = im
                        if im2.mode not in ("RGB", "RGBA", "L"):
                            im2 = im2.convert("RGBA" if "A" in im2.mode or im2.mode == "P" else "RGB")
                        if big:
                            k = TEX_MAX_SIDE / max(w, h)
                            im2 = im2.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)
                            warn(f"texture {src.name} downscaled {w}x{h} -> {im2.size[0]}x{im2.size[1]}")
                        if ext == ".jpg":
                            im2.convert("RGB").save(dst, format="JPEG", quality=90)
                        else:
                            im2.save(dst, format="PNG" if ext == ".png" else fmt)
                    elif not _same_file(src, dst):   # rebuild/send: texture already processed in place
                        shutil.copy(src, dst)
            except Exception as ex:                      # unreadable image: keep the original file under the new name
                dst = stem.with_suffix(src.suffix.lower() or ".png")
                warn(f"texture {src.name} not processed ({ex}); copied as is")
                if not _same_file(src, dst):
                    shutil.copy(src, dst)
            done[key] = TextureRef(path=str(dst), name=dst.name)
        asset.materials[i] = dataclasses.replace(spec, texture=done[key])


def _lean(asset: Asset, s: Settings, out_dir: str, warn) -> None:
    """Settings.lean: lossless clean of the asset (once per target; a no-op when the fit job already did it)."""
    if not getattr(s, "lean", False):
        return
    from . import lean
    lean.ensure(asset, s, work_dir=str(Path(out_dir) / "_lean"))


def build_lods(asset: Asset, s: Settings, progress=None, cancel=None, lods: LodFits | None = None,
               plan=None) -> BuildResult:
    """Three-LOD build: fit_lods -> plan -> xml -> compile. Over budget (real .gsm): Medium and Simple stay, only the
    Detailed level is decimated further (from the uncoarsened faithful fits) and a warning is added.
    `lods` / `plan` may be passed in (UI already computed them for the same settings)."""
    def prog(fr, msg):
        if progress:
            progress(max(0.0, min(1.0, fr)), msg)

    conv = find_converter()
    out_dir = s.out_dir or tempfile.mkdtemp(prefix="oc_out_")
    src_faces = sum(len(p.mesh.faces) for p in asset.parts)
    warnings: list[str] = []

    def warn(w):
        if w not in warnings:
            warnings.append(w)

    _lean(asset, s, out_dir, warn)
    if plan is None:
        prog(0.0, "plan")
        plan = bake_plan(asset, s, progress=lambda fr, m: prog(0.02 + 0.2 * fr, "plan"), cancel=cancel)
    if lods is None:
        lods = fit_lods(asset, s, progress=lambda fr, m: prog(0.22 + 0.5 * fr, m), cancel=cancel)
    else:
        lods = dataclasses.replace(lods)                 # budget loop may swap .detailed: keep the caller's copy
    for w in lods.warnings:
        warn(w)
    _prepare_textures(asset, s, out_dir, warn)
    est_total = lambda: lods.est_bytes()
    for attempt in range(MAX_BUDGET_RETRIES + 1):
        prog(0.75 + 0.2 * attempt / (MAX_BUDGET_RETRIES + 1), "compile")
        textures = _unique_textures(asset, lods, s)
        xml = library_xml(asset, lods, plan, s, textures)
        gsm, xmlp, log = compile_xml(xml, s.title, out_dir, textures, conv)
        for ln in converter_errors(log):
            warn("converter: " + ln)
        size = os.path.getsize(gsm)
        if not s.has_budget or size <= s.budget_bytes or attempt == MAX_BUDGET_RETRIES:
            break
        if lods.detailed_ratio == 0.0:                   # Detailed already = Medium: a recompile can't get smaller
            break
        # real .gsm over budget: shrink only the Detailed estimate room by the overshoot (scaled to estimate units)
        full = lods.detailed_full or lods.detailed
        scale = est_total() / max(size, 1)
        room = int(lods.est_bytes(1) - (size - s.budget_bytes * 0.97) * scale)
        det, k = fit_detailed_to(full, room, cancel)
        if det is None:
            if lods.detailed_ratio == 0.0:               # Detailed already = Medium: nothing left to shrink
                break
            det, k = list(lods.medium), 0.0
            warn(f"gsm {size / 1048576:.2f} MB over budget: Detailed level = Medium")
        else:
            warn(f"gsm {size / 1048576:.2f} MB over budget: Detailed level decimated to {k * 100:.0f}% of faces")
        lods.detailed, lods.detailed_ratio = det, k
    if s.has_budget and size > s.budget_bytes:
        warn(f"over {s.budget_mb:g} MB (final {size / 1048576:.2f} MB)")
    if textures:
        _copy_textures(textures, out_dir)
    fits = lods.level(s.lod_default if s.lod_default in (1, 2, 3) else 2)
    prog(1.0, "done")
    return BuildResult(gsm_path=gsm, xml_path=xmlp, textures=textures, gsm_bytes=size, fits=fits, plan=plan,
                       src_faces=src_faces, out_faces=sum(len(ft.mesh.faces) for ft in fits),
                       warnings=warnings, tolerance_used_mm=float(lods.tol_medium_mm), lods=lods,
                       lod_bytes={n: lods.est_bytes(n) for n in (1, 2, 3)})


def build(asset: Asset, s: Settings, progress=None, cancel=None, lods: LodFits | None = None,
          plan=None) -> BuildResult:
    """s.multi_lod (default): build_lods. Otherwise the legacy single-level build per s.mode."""
    if s.multi_lod:
        return build_lods(asset, s, progress, cancel, lods=lods, plan=plan)

    def prog(fr, msg):
        if progress:
            progress(max(0.0, min(1.0, fr)), msg)

    conv = find_converter()
    out_dir = s.out_dir or tempfile.mkdtemp(prefix="oc_out_")
    src_faces = sum(len(p.mesh.faces) for p in asset.parts)
    warnings: list[str] = []
    seen: set[str] = set()

    def warn(w):
        if w not in seen:
            seen.add(w)
            warnings.append(w)

    _lean(asset, s, out_dir, warn)
    prog(0.0, "plan")
    plan = bake_plan(asset, s, progress=lambda fr, m: prog(0.02 + 0.28 * fr, "plan"), cancel=cancel)

    _prepare_textures(asset, s, out_dir, warn)
    cur = s
    tol_used = float(s.tolerance_mm)
    for attempt in range(MAX_BUDGET_RETRIES + 1):
        base = 0.3 + 0.65 * attempt / (MAX_BUDGET_RETRIES + 1)
        span = 0.65 / (MAX_BUDGET_RETRIES + 1)
        fits, fw, tol_used = fit_parts_ex(asset, cur, progress=lambda fr, m, b=base, sp=span: prog(b + sp * 0.8 * fr, m),
                                          cancel=cancel)
        for w in fw:
            warn(w)
        tex_map = textured_materials(asset, fits, cur)
        textures, names = [], set()
        for t in tex_map.values():
            if t.name not in names:
                names.add(t.name)
                textures.append(t)
        prog(base + span * 0.85, "compile")
        xml = library_xml(asset, fits, plan, cur, textures)
        gsm, xmlp, log = compile_xml(xml, s.title, out_dir, textures, conv)
        for ln in converter_errors(log):
            warn("converter: " + ln)
        size = os.path.getsize(gsm)
        if not s.has_budget or size <= s.budget_bytes:
            break
        if s.mode == "faithful":
            warn(f"over {s.budget_mb:g} MB: switch to hybrid or raise tolerance")
            break
        if attempt == MAX_BUDGET_RETRIES:
            warn(f"over {s.budget_mb:g} MB after {attempt} retries (final {size / 1048576:.2f} MB)")
            break
        cur = dataclasses.replace(cur, tolerance_mm=tol_used * 1.5)
        warn(f"gsm {size / 1048576:.2f} MB over budget: tolerance raised to {cur.tolerance_mm:.2f} mm")
    if textures:
        for t in textures:                                   # keep images next to the gsm for the embed step
            dst = Path(out_dir) / t.name
            if Path(t.path).resolve() != dst.resolve():
                shutil.copy(t.path, dst)
    prog(1.0, "done")
    return BuildResult(gsm_path=gsm, xml_path=xmlp, textures=textures, gsm_bytes=size, fits=fits, plan=plan,
                       src_faces=src_faces, out_faces=sum(len(ft.mesh.faces) for ft in fits),
                       warnings=warnings, tolerance_used_mm=float(tol_used))


def build_asis(asset: Asset, s: Settings, progress=None, cancel=None, fits=None, plan=None) -> BuildResult:
    """Convert as-is: faithful mesh only (cleanup: weld, degenerate faces; no decimation), textures/PGON{2} frames,
    one level, no budget loop. `fits` (list[Fit] from fit_parts_ex) and `plan` (Plan2D) may be passed in; missing ones
    are computed. s.budget_mb is only a warning threshold: the gsm is never shrunk. iDetLevel3D is fixed + hidden.
    Pre-decimated scans: the 3D uses the FULL-resolution meshes (loaders.full_asset), the plan the reduced working
    copy (asset.parts). The xml is streamed to disk (a multi-million-face mesh never exists as one string)."""
    def prog(fr, msg):
        if progress:
            progress(max(0.0, min(1.0, fr)), msg)

    s = dataclasses.replace(s, mode="faithful", multi_lod=False, keep_textures=True)
    conv = find_converter()
    out_dir = s.out_dir or tempfile.mkdtemp(prefix="oc_out_")
    src_faces = sum(len(p.mesh.faces) for p in asset.parts)
    warnings: list[str] = []

    def warn(w):
        if w not in warnings:
            warnings.append(w)

    _lean(asset, s, out_dir, warn)
    if plan is None:
        prog(0.0, "plan")
        plan = bake_plan(asset, s, progress=lambda fr, m: prog(0.02 + 0.28 * fr, "plan"), cancel=cancel)
    if fits is None:
        full = full_asset(asset, s)
        fits, fw, _tol = fit_parts_ex(full, s, progress=lambda fr, m: prog(0.3 + 0.3 * fr, m), cancel=cancel)
        del full
        for w in fw:
            warn(w)
    if is_reduced(asset):
        src_faces = sum(len(p.mesh.faces) for p in full_asset(asset, s, merge=False).parts)
    _prepare_textures(asset, s, out_dir, warn)
    tex_map = textured_materials(asset, fits, s)
    textures, names = [], set()
    for t in tex_map.values():
        if t.name not in names:
            names.add(t.name)
            textures.append(t)
    prog(0.7, "compile")
    writer = lambda path: write_library_xml(path, asset, fits, plan, s, textures, asis=True)      # noqa: E731
    try:
        gsm, xmlp, log = compile_xml(writer, s.title, out_dir, textures, conv)
    except RuntimeError as e:
        est = sum(ft.est_bytes for ft in fits)
        if est > ASIS_WARN_BYTES:                     # 2.87M textured faces (~600 MB script): converter crashes -7003
            raise RuntimeError(f"LP_XMLConverter could not write this as-is library part (3D script ~{est / 2**20:.0f} MB, "
                               f"{sum(len(ft.mesh.faces) for ft in fits):,} faces): too large for one Archicad object. "
                               "Use Optimise (budget 0 = no limit keeps the reduced working mesh) or decimate the "
                               "source.\n" + str(e)[-1500:]) from None
        raise
    for ln in converter_errors(log):
        warn("converter: " + ln)
    size = os.path.getsize(gsm)
    if s.has_budget and size > s.budget_bytes:
        warn(f"as-is file is {size / 1048576:.2f} MB (over {s.budget_mb:g} MB); not reduced")
    if textures:
        _copy_textures(textures, out_dir)
    prog(1.0, "done")
    return BuildResult(gsm_path=gsm, xml_path=xmlp, textures=textures, gsm_bytes=size, fits=fits, plan=plan,
                       src_faces=src_faces, out_faces=sum(len(ft.mesh.faces) for ft in fits),
                       warnings=warnings, tolerance_used_mm=float(s.tolerance_mm))
