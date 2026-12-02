"""Loader acceptance tests (objcreator/loaders.py). Writes tests/out/loaders.txt."""
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from objcreator.colour import describe  # noqa: E402
from objcreator.loaders import load  # noqa: E402
from objcreator.model import Settings  # noqa: E402

ASSETS = {
    "chair": ROOT / "test_assets" / "chair" / "Series+7+dining+chair.3dm",
    "bathroom": ROOT / "test_assets" / "bathroom" / "bathroom.3dm",
    "lounge": ROOT / "test_assets" / "lounge_chair" / "chair.gltf",
}


@pytest.fixture(scope="module")
def loaded():
    out = {}
    for k, p in ASSETS.items():
        if not p.is_file():          # test_assets/ is not in the public repo
            continue
        t = time.perf_counter()
        out[k] = (load(str(p), Settings()), time.perf_counter() - t)
    if not out:
        pytest.skip("test_assets/ not present")
    return out


def test_assets_load_and_report(loaded):
    lines = ["# objcreator.loaders on test_assets (metres, Z-up, bottom-centre origin)", ""]
    for k, (a, dt) in loaded.items():
        lo = np.min([p.mesh.bounds[0] for p in a.parts], 0)
        hi = np.max([p.mesh.bounds[1] for p in a.parts], 0)
        assert len(a.parts) > 0 and abs(lo[2]) < 1e-9          # base on z = 0 (no vertical centring)
        real = [p for p in a.parts if max(p.mesh.extents) * 1000 >= 4.0 and p.mesh.area > 1e-8] or a.parts
        rlo = np.min([p.mesh.bounds[0] for p in real], 0); rhi = np.max([p.mesh.bounds[1] for p in real], 0)
        assert np.allclose((rlo[:2] + rhi[:2]) / 2, 0, atol=1e-6)  # footprint centred on X/Y
        lines += [f"## {k}: {Path(a.source).name}",
                  f"parts={len(a.parts)} faces={sum(len(p.mesh.faces) for p in a.parts)} "
                  f"parts_with_uv={sum(p.uv is not None for p in a.parts)} materials={len(a.materials)} "
                  f"unit_guess={a.unit_guess} up_guess={a.up_guess} load_s={dt:.1f}",
                  "bbox_m size=" + " ".join(f"{v:.4f}" for v in hi - lo)]
        for i, m in enumerate(a.materials):
            tex = f" tex={m.texture.name}" if m.texture else ""
            lines.append(f"  mat[{i}] parts={sum(p.material == i for p in a.parts)} {describe(m)}{tex}")
        lines.append("")
    out = ROOT / "tests" / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "loaders.txt").write_text("\n".join(lines), encoding="utf-8")


def test_series7_chair_colours(loaded):
    if "chair" not in loaded:
        pytest.skip("Series 7 chair not present")
    a, _ = loaded["chair"]
    by = {m.name: m for m in a.materials}
    shell, legs = by["/series7_wood"], by["/series7_chrome"]
    assert shell.source_of_colour in ("display", "layer")
    assert all(abs(c - t) <= 10 for c, t in zip(shell.srgb255, (125, 37, 40)))
    assert legs.source_of_colour == "hint" and min(legs.srgb255) >= 190


# Renderpeople sample (not redistributable): set OC_FABIENNE to the path of rp_fabienne_percy_posed_001_60k.3dm
FABIENNE = Path(os.environ.get("OC_FABIENNE", "__unset__"))


@pytest.mark.skipif(not FABIENNE.is_file(), reason="OC_FABIENNE not set / file missing")
def test_fabienne_embedded_texture(tmp_path):
    """Rhino 5 file, texture only embedded (RDK <embedded-files>, zlib+base64): must be extracted, averaged
    and kept with the UVs so faithful mode can write DEFINE TEXTURE + TEVE."""
    from objcreator.gdl import textured_materials
    from objcreator.model import Fit

    s = Settings(mode="faithful", out_dir=str(tmp_path))
    a = load(str(FABIENNE), s)
    m = a.materials[0]
    assert m.source_of_colour == "texture" and m.texture is not None
    tp = Path(m.texture.path)
    assert tp.is_file() and tp.parent.parent == tmp_path / "_src_textures"
    assert m.texture.name == "rp_fabienne_percy_posed_001_dif_8k.jpg"
    assert max(m.srgb255) < 200                       # not the white placeholder diffuse
    p = a.parts[0]
    assert p.uv is not None and p.uv.shape == (len(p.mesh.vertices), 2)
    fit = Fit(part=p.name, kind="faithful", mesh=p.mesh, err_mm=0.0, est_bytes=0, material=p.material,
              data={"uv": p.uv})
    assert textured_materials(a, [fit], s) == {p.material: m.texture}


def test_series7_chair_height(loaded):
    if "chair" not in loaded:
        pytest.skip("Series 7 chair not present")
    a, _ = loaded["chair"]
    lo = np.min([p.mesh.bounds[0] for p in a.parts], 0)
    hi = np.max([p.mesh.bounds[1] for p in a.parts], 0)
    assert abs((hi - lo)[2] - 0.81) < 0.01
    assert "unit_note" not in a.__dict__


@pytest.mark.skipif(not FABIENNE.is_file(), reason="OC_FABIENNE not set / file missing")
def test_fabienne_unit_sanity_height():
    """Declared mm but geometry implies cm: unit auto must correct it to a ~1.71 m person."""
    a = load(str(FABIENNE), Settings(unit="auto"))
    lo = np.min([p.mesh.bounds[0] for p in a.parts], 0)
    hi = np.max([p.mesh.bounds[1] for p in a.parts], 0)
    assert abs((hi - lo)[2] - 1.71) < 0.05
    assert a.unit_guess == "cm" and "corrected" in a.__dict__.get("unit_note", "")
