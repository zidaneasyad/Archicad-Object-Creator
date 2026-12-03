"""UI smoke test (offscreen): open each test asset, fit, build once, screenshot. No live Archicad calls."""
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

# v2 retired the Qt UI (objcreator/ui). Skip the whole module when PySide6/pyvista are not installed.
pytest.importorskip("PySide6")
pytest.importorskip("pyvista")
pytest.importorskip("pyvistaqt")

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "out"
ASSETS = [("chair_3dm", ROOT / "test_assets" / "chair" / "Series+7+dining+chair.3dm"),
          ("lounge_gltf", ROOT / "test_assets" / "lounge_chair" / "chair.gltf")]


def test_ui_smoke(tmp_path):
    import pyvista as pv
    pv.OFF_SCREEN = True
    from PySide6.QtWidgets import QApplication
    from objcreator.ui.window import MainWindow

    app = QApplication.instance() or QApplication([])
    # the Qt 'offscreen' platform ships no fonts: register a system font so screenshots show real text
    from PySide6.QtGui import QFontDatabase
    for f in ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf", "/System/Library/Fonts/Helvetica.ttc",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(f).is_file() and QFontDatabase.addApplicationFont(f) >= 0:
            break
    win = MainWindow(connect_archicad=False, out_dir=str(tmp_path))
    win.show()
    OUT.mkdir(parents=True, exist_ok=True)
    win.snapshot(str(OUT / "ui_empty.png"))
    from objcreator.testobject import make_chair_glb
    assets = [(n, p) for n, p in ASSETS if p.is_file()]        # test_assets/ is not in the public repo
    assets.append(("proc_chair", Path(make_chair_glb(str(tmp_path / "src")))))
    from objcreator.build import find_converter
    try:
        has_converter = bool(find_converter())
    except Exception:
        has_converter = False
    for name, path in assets:
        win.open_file(str(path))
        assert win.wait_idle(240), f"{name}: jobs did not finish"
        assert win.asset is not None and win.fits, name
        if has_converter:   # Build GSM needs Archicad 30's LP_XMLConverter (absent on CI runners)
            win.build_gsm()
            assert win.wait_idle(240)
            assert win.result is not None and Path(win.result.gsm_path).is_file(), name
            assert win.result.gsm_bytes > 0
        win.snapshot(str(OUT / f"ui_{name}.png"))
        # Optimised preview from the top at each LOD (plan lines off), then with the Faithful-2D plan overlay
        win.set_view("top")
        win.btn_plan.setChecked(False)
        for n in (1, 2, 3):
            win.set_preview_lod(n)
            assert win.fits is win.lods.level(n)
            win.v_opt.save_png(str(OUT / f"top_{name}_lod{n}.png"))
        win.btn_plan.setChecked(True)
        win.set_preview_lod(2)
        assert win.v_opt._overlay is not None
        win.v_opt.save_png(str(OUT / f"top_{name}_plan.png"))
        win.set_view("iso")
        if name == "lounge_gltf":
            win.btn_heat.setChecked(True)
            win.snapshot(str(OUT / "ui_lounge_gltf_heatmap.png"))
            win.btn_heat.setChecked(False)
    # Send to Archicad is only wired, never clicked here
    assert not win.btn_send.isEnabled()
    win.close()
