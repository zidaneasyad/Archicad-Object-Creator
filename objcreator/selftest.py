"""--selftest [file]: load a 3D file (default: a procedural chair generated on the fly, no asset files needed),
fit, bake plan, build into a temp dir, open the UI offscreen. Exit 0 = OK."""
from __future__ import annotations
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

def _log_path() -> Path:
    d = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
    return d / "selftest.log"


def run(argv: list[str]) -> int:
    log = _log_path()
    fh = None
    try:
        fh = open(log, "w", encoding="utf-8", buffering=1)
    except OSError:
        pass
    if sys.stdout is None:      # windowed exe: no console
        sys.stdout = fh or open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = fh or open(os.devnull, "w")

    def say(msg: str):
        line = f"[selftest {time.strftime('%H:%M:%S')}] {msg}"
        if fh:
            fh.write(line + "\n")
        try:
            print(line)
        except Exception:  # noqa: BLE001
            pass

    try:
        out = tempfile.mkdtemp(prefix="oc_selftest_")
        if argv:
            path = Path(argv[0])
        else:
            from objcreator.testobject import make_chair_glb
            path = Path(make_chair_glb(out))
        say(f"asset: {path}")
        if not path.is_file():
            raise FileNotFoundError(path)
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import pyvista as pv
        pv.OFF_SCREEN = True
        from objcreator import loaders
        from objcreator.model import Settings
        from objcreator.simplify import fit_lods
        from objcreator.plan2d import bake_plan
        from objcreator import build as B
        from objcreator.gdl import library_xml

        s = Settings(title="SelfTest", out_dir=out)
        asset = loaders.load(str(path), s)
        nf = sum(len(p.mesh.faces) for p in asset.parts)
        say(f"loaded: {len(asset.parts)} parts, {nf} faces")
        assert asset.parts and nf > 0, "empty asset"
        lods = fit_lods(asset, s)
        say(f"fit: LOD faces {[sum(len(f.mesh.faces) for f in lods.level(n)) for n in (1, 2, 3)]}, "
            f"tol {lods.tol_medium_mm:.1f} / {lods.tol_simple_mm:.1f} mm")
        assert lods.medium and lods.simple and lods.detailed, "no fits"
        plan = bake_plan(asset, s)
        xml = library_xml(asset, lods, plan, s, [])
        assert "<" in xml and len(xml) > 1000, "bad xml"
        say(f"xml: {len(xml)} chars")
        try:
            B.find_converter()
            have_conv = True
        except FileNotFoundError as e:
            have_conv = False
            say(f"converter not found, compile step skipped ({e})")
        if have_conv:
            res = B.build(asset, s)
            assert Path(res.gsm_path).is_file() and res.gsm_bytes > 0, "no gsm"
            say(f"gsm: {res.gsm_path} {res.gsm_bytes} bytes")

        # UI + VTK offscreen: open window, load, fit, check camera
        from PySide6.QtWidgets import QApplication
        from objcreator.ui.window import MainWindow
        app = QApplication.instance() or QApplication([sys.argv[0]])
        win = MainWindow(connect_archicad=False, out_dir=out)
        win.show()
        win.open_file(str(path))
        assert win.wait_idle(240), "UI jobs did not finish"
        assert win.asset is not None and win.fits, "UI load/fit failed"
        say(f"ui: {len(win.fits)} fits in window")
        win.close()
        say("OK")
        return 0
    except BaseException:  # noqa: BLE001
        say("FAILED\n" + traceback.format_exc())
        return 1
    finally:
        if fh:
            fh.flush()
