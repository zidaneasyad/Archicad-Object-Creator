"""Flat-colour acceptance tests (objcreator/colour.py)."""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from objcreator.colour import ColourInput, resolve  # noqa: E402


def test_gltf_basecolor_half_grey_is_188():
    """glTF baseColorFactor is LINEAR: 0.5 -> sRGB 188, not 128."""
    m = resolve(ColourInput(name="grey", base_color=(0.5, 0.5, 0.5), base_space="linear"))
    assert m.source_of_colour == "material" and m.srgb255 == (188, 188, 188)


def test_white_texture_with_grey_veins_averages_above_230(tmp_path):
    a = np.full((200, 200, 3), 255, np.uint8)
    idx = np.random.default_rng(0).choice(200 * 200, 2000, replace=False)   # 5 % grey veins
    a.reshape(-1, 3)[idx] = 128
    Image.fromarray(a).save(tmp_path / "marble.png")
    m = resolve(ColourInput(name="marble", base_color=(0.5, 0.5, 0.5), texture=str(tmp_path / "marble.png")))
    assert m.source_of_colour == "texture" and min(m.srgb255) > 230
