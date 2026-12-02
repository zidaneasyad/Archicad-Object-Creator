# PyInstaller spec, one-folder build. Windows -> ObjectCreator.exe, macOS -> ObjectCreator.app.
# Run from the repo root:  pyinstaller packaging/ObjectCreator.spec --noconfirm --distpath dist --workpath build/pyi
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
IS_MAC = sys.platform == "darwin"

datas, binaries, hiddenimports = [], [], []
for pkg in ("vtkmodules", "pyvista", "pyvistaqt", "trimesh", "rhino3dm", "ifcopenshell", "assimp_py",
            "fast_simplification", "rtree", "mapbox_earcut", "contourpy", "shapely", "collada", "lxml",
            "scipy", "networkx", "PIL"):
    try:
        d, b, h = collect_all(pkg)
    except Exception as e:  # noqa: BLE001
        print(f"WARNING: collect_all({pkg}) failed: {e}")
        continue
    datas += d
    binaries += b
    hiddenimports += h

hiddenimports += collect_submodules("objcreator")
hiddenimports += ["vtkmodules.all", "vtkmodules.util.numpy_support", "vtkmodules.qt.QVTKRenderWindowInteractor",
                  "PySide6.QtOpenGLWidgets", "PySide6.QtOpenGL", "PySide6.QtSvg", "matplotlib", "manifold3d", "lark"]

datas += [
    (str(ROOT / "objcreator" / "ui" / "theme.qss"), "objcreator/ui"),
    (str(ROOT / "packaging" / "icon_256.png"), "objcreator/ui"),   # window/taskbar icon
]

a = Analysis(
    [str(ROOT / "objcreator" / "__main__.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "IPython", "jupyter", "notebook", "pytest", "PyQt5", "PyQt6", "PySide2",
              "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQuick", "PySide6.QtQml",
              "PySide6.Qt3DCore", "PySide6.QtMultimedia", "PySide6.QtPdf", "PySide6.QtCharts",
              "PySide6.QtDataVisualization", "PySide6.QtBluetooth", "PySide6.QtSql", "PySide6.QtTest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="ObjectCreator",
    console=False,            # windowed: no console window. --selftest writes selftest.log next to the exe
    debug=False,
    strip=False,
    upx=False,
    disable_windowed_traceback=False,
    target_arch=None,         # mac: native arch of the runner (arm64 on macos-14)
    codesign_identity=None,   # mac: ad-hoc signing is done by build_mac.sh
    icon=str(ROOT / "packaging" / ("icon.png" if IS_MAC else "icon.ico")),  # exe/app thumbnail
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="ObjectCreator")
if IS_MAC:
    app = BUNDLE(coll, name="ObjectCreator.app", bundle_identifier="com.enzymeapd.objectcreator",
                 icon=str(ROOT / "packaging" / "icon.png"),
                 info_plist={"NSHighResolutionCapable": True, "CFBundleShortVersionString": "1.0.0"})
