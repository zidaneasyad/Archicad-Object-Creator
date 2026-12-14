# PyInstaller spec, one-folder build. Windows -> ObjectCreator.exe, macOS -> ObjectCreator.app.
# Run from the repo root:  pyinstaller packaging/ObjectCreator.spec --noconfirm --distpath dist --workpath build/pyi
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
IS_MAC = sys.platform == "darwin"

datas, binaries, hiddenimports = [], [], []
for pkg in ("trimesh", "rhino3dm", "assimp_py",
            "fast_simplification", "DracoPy", "rtree", "mapbox_earcut", "contourpy", "shapely", "collada", "lxml",
            "scipy", "networkx", "PIL"):
    try:
        d, b, h = collect_all(pkg)
    except Exception as e:  # noqa: BLE001
        print(f"WARNING: collect_all({pkg}) failed: {e}")
        continue
    datas += d
    binaries += b
    hiddenimports += h

# v2 = stdlib HTTP server + static web UI. objcreator.ui is the retired Qt UI: leave it out.
hiddenimports += [m for m in collect_submodules("objcreator") if not m.startswith("objcreator.ui")]
hiddenimports += ["manifold3d", "lark"]

datas += [(str(ROOT / "objcreator" / "web"), "objcreator/web")]   # served by objcreator.server.app (WEB_DIR)

a = Analysis(
    [str(ROOT / "objcreator" / "__main__.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "IPython", "jupyter", "notebook", "pytest", "matplotlib", "PyQt5", "PyQt6", "PySide2", "PySide6",
              "shiboken6", "vtk", "vtkmodules", "pyvista", "pyvistaqt", "ifcopenshell", "objcreator.ui"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="ObjectCreator",
    console=False,            # no console window: server runs in background, opens the browser. --selftest writes selftest.log next to the exe
    debug=False,
    strip=False,
    upx=False,
    disable_windowed_traceback=False,
    target_arch=None,         # mac: native arch of the runner (arm64 on macos-15)
    codesign_identity=None,   # mac: ad-hoc signing is done by build_mac.sh
    icon=str(ROOT / "packaging" / ("icon.png" if IS_MAC else "icon.ico")),  # exe/app thumbnail
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="ObjectCreator")
if IS_MAC:
    app = BUNDLE(coll, name="ObjectCreator.app", bundle_identifier="com.enzymeapd.objectcreator",
                 icon=str(ROOT / "packaging" / "icon.png"),
                 info_plist={"NSHighResolutionCapable": True, "CFBundleShortVersionString": "2.0.0"})
