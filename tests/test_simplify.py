"""Optimiser acceptance tests (objcreator/simplify.py). Writes tests/out/simplify.txt."""
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from objcreator.loaders import load  # noqa: E402
from objcreator.model import Settings  # noqa: E402
from objcreator.simplify import Cancelled, fit_parts, fit_parts_ex  # noqa: E402

A = ROOT / "test_assets"
LOG = []


def _load(*rel):
    p = A.joinpath(*rel)
    if not p.is_file():
        pytest.skip("test_assets/ not present")
    return load(str(p), Settings())


def _faces(fits):
    return sum(len(f.mesh.faces) for f in fits)


def _log(line):
    LOG.append(line)
    out = ROOT / "tests" / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "simplify.txt").write_text("\n".join(LOG), encoding="utf-8")


def test_chair_hybrid_half_mm():
    a = _load("chair", "Series+7+dining+chair.3dm")
    src = sum(len(p.mesh.faces) for p in a.parts)
    s = Settings(tolerance_mm=0.5)
    calls = []
    fits, warns, tol = fit_parts_ex(a, s, progress=lambda f, m: calls.append(f))
    n = _faces(fits)
    _log(f"chair faces {src} -> {n} tol={tol} warnings={warns} kinds={sorted({f.kind for f in fits})}")
    assert src == 30404 and n <= 16000
    assert calls and calls[-1] == 1.0 and all(0 <= c <= 1 for c in calls)
    for f in fits:
        assert len(f.data["deviation_mm"]) == len(f.mesh.vertices)
        assert f.err_mm <= tol + 1e-6 and f.est_bytes > 0


def test_faithful_keeps_uv_and_warns():
    a = _load("lounge_chair", "chair.gltf")
    fits, warns, _ = fit_parts_ex(a, Settings(mode="faithful"))
    assert fits and all(f.kind == "faithful" for f in fits)
    uvd = [f for f in fits if f.data["uv"] is not None]
    assert uvd and all(len(f.data["uv"]) == len(f.mesh.vertices) for f in uvd)
    _, w2, _ = fit_parts_ex(a, Settings(mode="faithful", budget_bytes=1000))
    assert any(w.startswith("over") and "switch to hybrid" in w for w in w2)


def test_cancel():
    a = _load("lounge_chair", "chair.gltf")
    ev = threading.Event()
    ev.set()
    with pytest.raises(Cancelled):
        fit_parts(a, Settings(), cancel=ev)


def test_lounge_hybrid_fits():
    a = _load("lounge_chair", "chair.gltf")
    fits, warns, tol = fit_parts_ex(a, Settings())
    _log(f"lounge parts {len(a.parts)} -> {len(fits)} faces -> {_faces(fits)} tol={tol} warnings={warns}")
    assert fits and all(len(f.data["deviation_mm"]) == len(f.mesh.vertices) for f in fits)
