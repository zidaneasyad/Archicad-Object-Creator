"""Asset-free pipeline test: procedural chair -> load -> fit (3 LODs) -> plan -> GDL xml (-> gsm if Archicad's
LP_XMLConverter is installed). Needs no files outside the repo, so it runs on CI."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from objcreator import loaders  # noqa: E402
from objcreator.build import build, find_converter  # noqa: E402
from objcreator.gdl import library_xml  # noqa: E402
from objcreator.model import Settings  # noqa: E402
from objcreator.plan2d import bake_plan  # noqa: E402
from objcreator.simplify import fit_lods  # noqa: E402
from objcreator.testobject import make_chair_glb  # noqa: E402


def test_procedural_pipeline(tmp_path):
    path = make_chair_glb(str(tmp_path))
    s = Settings(title="ProcChair", out_dir=str(tmp_path))
    a = loaders.load(path, s)
    assert len(a.parts) == 6 and sum(len(p.mesh.faces) for p in a.parts) > 100
    assert len(a.materials) == 2 and any(m.texture for m in a.materials)
    lods = fit_lods(a, s)
    assert lods.detailed and lods.medium and lods.simple
    plan = bake_plan(a, s)
    assert plan.outline
    xml = library_xml(a, lods, plan, s, [])
    assert "GOSUB 100" in xml and 'Name="iDetLevel3D"' in xml and len(xml) > 1000
    try:
        find_converter()
    except FileNotFoundError:
        return                      # CI: no Archicad, compile step skipped
    r = build(a, s)
    assert Path(r.gsm_path).is_file() and 0 < r.gsm_bytes <= s.budget_bytes
