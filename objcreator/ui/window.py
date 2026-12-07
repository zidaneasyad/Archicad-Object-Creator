"""Main window: left controls, centre linked 3D views + plan tab, bottom stats bar. All heavy work in Worker threads."""
from __future__ import annotations
import dataclasses
import html
import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QRect, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QMainWindow, QProgressBar, QPushButton, QScrollArea, QSlider, QSplitter,
                               QStackedWidget, QTabWidget, QVBoxLayout, QWidget)

from objcreator import loaders
from objcreator.archicad import ArchicadLink, sanitize_name
from objcreator.build import build as build_asset
from objcreator.model import Settings
from objcreator.plan2d import bake_plan
from objcreator.simplify import fit_lods

from . import theme
from .views import ViewPane
from .widgets import BudgetBar, DropZone, MaterialCard, PlanView, Stat, section, tabular
from .worker import ConnectWorker, Worker

SCENE_MSG = "This looks like a whole scene. Export one object per file for best results."
MB = 1024 * 1024
LOD_ITEMS = [("Detailed", 1), ("Medium", 2), ("Simple", 3), ("Auto (by scale)", 0)]   # default-LOD combo
PREVIEW_LODS = [("Detailed", 1), ("Medium", 2), ("Simple", 3)]


def _sep(vertical=False) -> QFrame:
    f = QFrame()
    f.setObjectName("vsep" if vertical else "sep")
    return f


def _labeled(text: str, widget: QWidget) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    lb = QLabel(text)
    lb.setObjectName("muted")
    lay.addWidget(lb)
    lay.addWidget(widget)
    return w


class MainWindow(QMainWindow):
    def __init__(self, connect_archicad: bool = True, out_dir: str | None = None):
        super().__init__()
        self.setWindowTitle("Object Creator")
        _ic = Path(__file__).parent / "icon_256.png"
        if _ic.is_file():
            self.setWindowIcon(QIcon(str(_ic)))
        self.setMinimumSize(1280, 800)
        self.resize(1440, 900)
        self.setAcceptDrops(True)
        self.dark = True
        self.out_dir = out_dir or str(Path.home() / "ObjectCreator_out")
        self.link = ArchicadLink()
        self.connected = False
        self.path: str | None = None
        self.asset = None
        self.fits = None              # fits of the previewed LOD
        self.lods = None              # LodFits (Detailed / Medium / Simple) of the last fit
        self._fit_settings = None     # Settings the last fit was made with (build reuses lods when unchanged)
        self.fit_warnings: list[str] = []
        self.build_warnings: list[str] = []
        self.tol_used = 8.0
        self.plan = None
        self.plan_stale = True
        self.result = None            # last BuildResult, valid until settings/colours change
        self.worker: Worker | None = None
        self._queued: str | None = None
        self._cards: list[MaterialCard] = []
        self._connector = None

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(400)
        self._debounce.timeout.connect(self.request_fit)

        self._build_ui()
        self.apply_theme(True)
        self._set_idle_state()
        if connect_archicad:
            QTimer.singleShot(300, self.probe_archicad)

    # ================================================================= UI construction
    def _build_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(16, 12, 16, 16)
        outer.setSpacing(8)

        outer.addWidget(self._topbar())
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        outer.addWidget(self.progress)

        self.banner = QLabel(SCENE_MSG)
        self.banner.setObjectName("banner")
        self.banner.setWordWrap(True)
        self.banner.hide()
        outer.addWidget(self.banner)

        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(self._left_panel())
        split.addWidget(self._centre())
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([340, 1060])
        outer.addWidget(split, 1)
        outer.addWidget(self._stats_bar())

    def _topbar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("topbar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        mark = QLabel("■")
        mark.setStyleSheet("color: #e8a33d; font-size: 14px;")
        title = QLabel("OBJECT CREATOR")
        title.setObjectName("appTitle")
        lay.addWidget(mark)
        lay.addWidget(title)
        lay.addSpacing(12)
        self.btn_open = QPushButton("Open…")
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.clicked.connect(self.open_dialog)
        lay.addWidget(self.btn_open)
        self.status = QLabel("Ready")
        self.status.setObjectName("status")
        lay.addWidget(self.status, 1)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("text")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.cancel_job)
        lay.addWidget(self.btn_cancel)
        self.ac_chip = QPushButton("Archicad: not connected")
        self.ac_chip.setObjectName("text")
        self.ac_chip.setToolTip("Click to rescan for Archicad (Tapir)")
        self.ac_chip.clicked.connect(self.probe_archicad)
        lay.addWidget(self.ac_chip)
        self.btn_theme = QPushButton("Light")
        self.btn_theme.setObjectName("toggle")
        self.btn_theme.setToolTip("Light / dark theme")
        self.btn_theme.clicked.connect(lambda: self.apply_theme(not self.dark))
        lay.addWidget(self.btn_theme)
        return bar

    # ---- left
    def _left_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setMinimumWidth(320)
        panel.setMaximumWidth(420)
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(0, 0, 0, 0)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        # FILE
        lay.addWidget(section("File"))
        self.file_name = QLabel("No file loaded")
        self.file_name.setObjectName("value")
        self.file_meta = QLabel("")
        self.file_meta.setObjectName("muted")
        self.file_meta.setWordWrap(True)
        lay.addWidget(self.file_name)
        lay.addWidget(self.file_meta)
        self.ed_name = QLineEdit("Object")
        self.ed_name.setPlaceholderText("Archicad library part name")
        self.ed_name.setToolTip("Name of the library part (and .gsm) in Archicad. Default: the source file name without\n"
                                "version junk (_FINAL_final, (2)); spaces become _. Letters, digits, _ and - only.")
        self.ed_name.editingFinished.connect(self._name_edited)
        lay.addWidget(_labeled("Archicad name", self.ed_name))
        lay.addWidget(_sep())

        # IMPORT
        self.btn_import = QPushButton("+  IMPORT")
        self.btn_import.setObjectName("section")
        self.btn_import.setFlat(True)
        self.btn_import.setCheckable(True)
        self.btn_import.setCursor(Qt.PointingHandCursor)
        self.btn_import.setStyleSheet("text-align: left; padding: 0; border: none; background: transparent;")
        lay.addWidget(self.btn_import)
        self.import_box = QWidget()
        ib = QVBoxLayout(self.import_box)
        ib.setContentsMargins(0, 0, 0, 0)
        ib.setSpacing(12)
        self.import_box.setVisible(False)
        self.btn_import.toggled.connect(self._toggle_import)
        self.cb_unit = QComboBox()
        self.cb_unit.addItems(["auto", "mm", "cm", "m", "in", "ft"])
        self.cb_up = QComboBox()
        self.cb_up.addItems(["auto", "Y", "Z"])
        self.cb_rot = QComboBox()
        self.cb_rot.addItems(["0", "90", "180", "270"])
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_labeled("Unit", self.cb_unit))
        row.addWidget(_labeled("Up axis", self.cb_up))
        row.addWidget(_labeled("Rotate Z°", self.cb_rot))
        ib.addLayout(row)
        self.detect = QLabel("Detected: -")
        self.detect.setObjectName("muted")
        ib.addWidget(self.detect)
        for cb in (self.cb_unit, self.cb_up, self.cb_rot):
            cb.currentIndexChanged.connect(self._import_changed)
        lay.addWidget(self.import_box)
        lay.addWidget(_sep())

        # SIMPLIFY
        lay.addWidget(section("Levels of detail"))
        self.cb_lod = QComboBox()
        for name, _v in LOD_ITEMS:
            self.cb_lod.addItem(name)
        self.cb_lod.setCurrentIndex(1)
        self.cb_lod.setToolTip("iDetLevel3D the object opens with in Archicad. The .gsm always holds all three:\n"
                               "Detailed = faithful mesh (textures), Medium = hybrid at the tolerance,\n"
                               "Simple = coarse hybrid (tiny parts become blocks). Auto picks by drawing scale.")
        self.cb_lod.currentIndexChanged.connect(self._lod_default_changed)
        lay.addWidget(_labeled("Default LOD in Archicad", self.cb_lod))
        self.btn_f2d = QPushButton("Faithful 2D && sections")
        self.btn_f2d.setObjectName("toggle")
        self.btn_f2d.setCheckable(True)
        self.btn_f2d.setChecked(True)
        self.btn_f2d.setCursor(Qt.PointingHandCursor)
        self.btn_f2d.setToolTip("Floor plan (baked hidden-line plan of the original) and sections / elevations use\n"
                                "the Detailed geometry, whatever 3D level is chosen. Off: 2D follows the 3D level.")
        self.btn_f2d.toggled.connect(self._f2d_changed)
        lay.addWidget(self.btn_f2d)

        trow = QHBoxLayout()
        lb = QLabel("Tolerance (Medium)")
        lb.setObjectName("muted")
        self.tol_val = QLabel("8.0 mm")
        self.tol_val.setObjectName("value")
        tabular(self.tol_val)
        trow.addWidget(lb)
        trow.addStretch(1)
        trow.addWidget(self.tol_val)
        lay.addLayout(trow)
        self.sl_tol = QSlider(Qt.Horizontal)
        self.sl_tol.setRange(1, 120)       # units of 0.5 mm -> 0.5 .. 60 mm
        self.sl_tol.setValue(16)
        self.sl_tol.valueChanged.connect(self._tol_changed)
        lay.addWidget(self.sl_tol)

        self.sp_budget = QDoubleSpinBox()
        self.sp_budget.setRange(0.1, 64.0)
        self.sp_budget.setDecimals(1)
        self.sp_budget.setSingleStep(0.5)
        self.sp_budget.setValue(2.0)
        self.sp_budget.setSuffix(" MB")
        self.sp_min = QDoubleSpinBox()
        self.sp_min.setRange(0.0, 200.0)
        self.sp_min.setDecimals(1)
        self.sp_min.setValue(4.0)
        self.sp_min.setSuffix(" mm")
        self.sp_simple = QDoubleSpinBox()
        self.sp_simple.setRange(1.5, 20.0)
        self.sp_simple.setDecimals(1)
        self.sp_simple.setSingleStep(0.5)
        self.sp_simple.setValue(4.0)
        self.sp_simple.setSuffix(" ×")
        self.sp_simple.setToolTip("Simple level tolerance = Medium tolerance × this")
        for sp in (self.sp_budget, self.sp_min, self.sp_simple):
            tabular(sp)
            sp.valueChanged.connect(self._settings_changed)
        self.btn_adv = QPushButton("+  MORE OPTIONS")
        self.btn_adv.setObjectName("section")
        self.btn_adv.setFlat(True)
        self.btn_adv.setCheckable(True)
        self.btn_adv.setCursor(Qt.PointingHandCursor)
        self.btn_adv.setStyleSheet("text-align: left; padding: 0; border: none; background: transparent;")
        lay.addWidget(self.btn_adv)
        self.adv_box = QWidget()
        ab = QVBoxLayout(self.adv_box)
        ab.setContentsMargins(0, 0, 0, 0)
        ab.setSpacing(12)
        self.adv_box.setVisible(False)
        self.btn_adv.toggled.connect(self._toggle_adv)
        r2 = QHBoxLayout()
        r2.setSpacing(8)
        r2.addWidget(_labeled("Budget", self.sp_budget))
        r2.addWidget(_labeled("Min part", self.sp_min))
        r2.addWidget(_labeled("Simple tol.", self.sp_simple))
        ab.addLayout(r2)
        self.cb_quality = QComboBox()
        self.cb_quality.addItems(["Full (original hidden-line)", "Compressed"])
        self.cb_quality.setToolTip("2D plan symbol. Full: high-resolution vector hidden-line baked from the ORIGINAL mesh\n"
                                   "(silhouette, creases, part boundaries), like the native Rhino import.\n"
                                   "Compressed: coarser, fewer lines, smaller .gsm.")
        self.cb_quality.currentIndexChanged.connect(self._plan_quality_changed)
        ab.addWidget(_labeled("2D plan quality", self.cb_quality))
        self.cb_pdisp = QComboBox()
        self.cb_pdisp.addItems(["Symbolic (baked)", "Projected (live)"])
        self.cb_pdisp.setToolTip("Floor Plan Display default: baked original hidden-line, or the live PROJECT2 of Archicad")
        self.cb_pproj = QComboBox()
        self.cb_pproj.addItems(["Entire Element", "To Floor Plan Range"])
        self.cb_pproj.setToolTip("Show Projection default. To Floor Plan Range draws lines above the cut height with the\n"
                                 "overhead line type / pen.")
        r3 = QHBoxLayout()
        r3.setSpacing(8)
        r3.addWidget(_labeled("Plan display", self.cb_pdisp))
        r3.addWidget(_labeled("Show projection", self.cb_pproj))
        ab.addLayout(r3)
        self.chk_e2d = QCheckBox("Show face edges (2D)")
        self.chk_e2d.setChecked(True)
        self.chk_fill = QCheckBox("Show fill (2D)")
        self.chk_fill.setChecked(False)
        self.chk_fill.setToolTip("Off: plan symbol is outline + inner lines only (no FILL). On: uses the fill attribute.")
        self.chk_hot = QCheckBox("Hotspots on bounding box")
        self.chk_hot.setChecked(True)
        self.chk_smooth = QCheckBox("Smooth edges (3D)")
        self.chk_smooth.setChecked(True)
        self.chk_e3d = QCheckBox("Show face edges (3D)")
        for c in (self.chk_e2d, self.chk_fill, self.chk_hot, self.chk_smooth, self.chk_e3d):
            c.toggled.connect(self._object_setting_changed)
            ab.addWidget(c)
        for c in (self.cb_pdisp, self.cb_pproj):
            c.currentIndexChanged.connect(self._object_setting_changed)
        lay.addWidget(self.adv_box)
        lay.addWidget(_sep())

        # MATERIALS
        lay.addWidget(section("Materials"))
        self.mat_box = QVBoxLayout()
        self.mat_box.setSpacing(8)
        lay.addLayout(self.mat_box)
        self.mat_empty = QLabel("Materials appear after loading a file.")
        self.mat_empty.setObjectName("muted")
        self.mat_box.addWidget(self.mat_empty)
        lay.addStretch(1)
        sc.setWidget(inner)
        pl.addWidget(sc)
        return panel

    def _toggle_import(self, on: bool):
        self.import_box.setVisible(on)
        self.btn_import.setText("IMPORT  ▾" if on else "+  IMPORT")

    def _toggle_adv(self, on: bool):
        self.adv_box.setVisible(on)
        self.btn_adv.setText("–  MORE OPTIONS" if on else "+  MORE OPTIONS")

    # ---- centre
    def _centre(self) -> QWidget:
        self.stack = QStackedWidget()
        self.drop = DropZone(loaders.SUPPORTED)
        self.drop.openRequested.connect(self.open_dialog)
        self.drop.fileDropped.connect(self.open_file)
        self.stack.addWidget(self.drop)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        views = QSplitter(Qt.Horizontal)
        views.setChildrenCollapsible(False)
        self.v_orig = ViewPane("Original")
        self.v_opt = ViewPane("Optimised")
        self.v_orig.link(self.v_opt)
        views.addWidget(self.v_orig)
        views.addWidget(self.v_opt)
        views.setSizes([500, 500])
        self.tabs.addTab(views, "3D")
        self.plan_view = PlanView()
        self.tabs.addTab(self.plan_view, "Plan 2D")
        self.tabs.currentChanged.connect(self._tab_changed)

        corner = QWidget()
        cl = QHBoxLayout(corner)
        cl.setContentsMargins(0, 0, 0, 6)
        cl.setSpacing(8)
        self.view_btns = {}
        for kind in ("top", "front", "side", "iso"):
            b = QPushButton(kind.capitalize())
            b.setObjectName("toggle")
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip({"top": "Plan view (orthographic)", "front": "Front elevation (orthographic)",
                          "side": "Side elevation (orthographic)", "iso": "Perspective"}[kind])
            b.clicked.connect(lambda _=False, k=kind: self.set_view(k))
            self.view_btns[kind] = b
            cl.addWidget(b)
        self.view_btns["iso"].setChecked(True)
        cl.addSpacing(8)
        self.cb_prev_lod = QComboBox()
        for name, _v in PREVIEW_LODS:
            self.cb_prev_lod.addItem(f"Optimised: {name}")
        self.cb_prev_lod.setCurrentIndex(1)
        self.cb_prev_lod.setToolTip("Level of detail shown in the Optimised view")
        self.cb_prev_lod.currentIndexChanged.connect(lambda *_: self._show_opt(reset=False))
        cl.addWidget(self.cb_prev_lod)
        self.btn_plan = QPushButton("Plan lines")
        self.btn_plan.setObjectName("toggle")
        self.btn_plan.setCheckable(True)
        self.btn_plan.setChecked(True)
        self.btn_plan.setToolTip("Top view: draw the baked floor-plan lines Archicad shows when Faithful 2D is on")
        self.btn_plan.toggled.connect(lambda *_: self._update_overlay())
        cl.addWidget(self.btn_plan)
        self.btn_heat = QPushButton("Deviation heatmap")
        self.btn_edges = QPushButton("Edges")
        self.btn_reset = QPushButton("Reset view")
        for b in (self.btn_heat, self.btn_edges):
            b.setObjectName("toggle")
            b.setCheckable(True)
        self.btn_reset.setObjectName("toggle")
        self.btn_heat.toggled.connect(self.v_opt.set_heatmap)
        self.btn_edges.toggled.connect(lambda on: (self.v_orig.set_edges(on), self.v_opt.set_edges(on)))
        self.btn_reset.clicked.connect(self._reset_view)
        for b in (self.btn_heat, self.btn_edges, self.btn_reset):
            cl.addWidget(b)
        self.tabs.setCornerWidget(corner, Qt.TopRightCorner)
        self.stack.addWidget(self.tabs)
        return self.stack

    # ---- bottom
    def _stats_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("statsbar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(20, 14, 20, 14)
        lay.setSpacing(24)
        self.st_faces = Stat("Faces")
        self.st_saved = Stat("Saved")
        lay.addWidget(self.st_faces)
        lay.addWidget(_sep(True))
        lay.addWidget(self.st_saved)
        lay.addWidget(_sep(True))
        size = QWidget()
        sl = QVBoxLayout(size)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(6)
        self.st_size = Stat("Size (est.)")
        self.budget = BudgetBar()
        sl.addWidget(self.st_size)
        sl.addWidget(self.budget)
        size.setMinimumWidth(190)
        lay.addWidget(size)
        lay.addWidget(_sep(True))
        mid = QVBoxLayout()
        mid.setSpacing(4)
        cap = QLabel("NOTES")
        cap.setObjectName("statCap")
        self.warn_lbl = QLabel("")
        self.warn_lbl.setObjectName("muted")
        self.warn_lbl.setWordWrap(True)
        self.warn_lbl.setMaximumHeight(54)
        self.result_lbl = QLabel("")
        self.result_lbl.setWordWrap(True)
        self.result_lbl.setTextFormat(Qt.RichText)
        self.result_lbl.setOpenExternalLinks(False)
        self.result_lbl.linkActivated.connect(self._open_out_folder)
        self._out_folder = None
        mid.addWidget(cap)
        mid.addWidget(self.warn_lbl)
        mid.addWidget(self.result_lbl)
        lay.addLayout(mid, 1)
        btns = QVBoxLayout()
        btns.setSpacing(8)
        self.btn_build = QPushButton("Build GSM")
        self.btn_build.setObjectName("primary")
        self.btn_build.setCursor(Qt.PointingHandCursor)
        self.btn_build.clicked.connect(self.build_gsm)
        self.btn_send = QPushButton("Send to Archicad")
        self.btn_send.setCursor(Qt.PointingHandCursor)
        self.btn_send.clicked.connect(self.send_to_archicad)
        btns.addWidget(self.btn_build)
        btns.addWidget(self.btn_send)
        lay.addLayout(btns)
        self._reset_stats()
        return bar

    # ================================================================= theme
    def apply_theme(self, dark: bool):
        self.dark = dark
        QApplication.instance().setStyleSheet(theme.stylesheet(dark))
        self.btn_theme.setText("Light" if dark else "Dark")
        for v in (self.v_orig, self.v_opt):
            v.set_dark(dark)
        self.plan_view.dark = dark
        self.plan_view.update()
        self.budget.dark = dark
        self.budget.update()

    # ================================================================= settings
    def settings(self) -> Settings:
        return Settings(
            unit=self.cb_unit.currentText(), up_axis=self.cb_up.currentText(),
            rotate_z_deg=int(self.cb_rot.currentText()),
            mode="hybrid", tolerance_mm=self.sl_tol.value() / 2.0, min_part_mm=self.sp_min.value(),
            budget_bytes=int(self.sp_budget.value() * MB),
            lod_default=LOD_ITEMS[self.cb_lod.currentIndex()][1],
            faithful_2d_sections=self.btn_f2d.isChecked(), simple_tol_factor=self.sp_simple.value(),
            plan_quality="full" if self.cb_quality.currentIndex() == 0 else "compressed",
            plan_display=2 if self.cb_pdisp.currentIndex() == 0 else 1,
            show_projection=2 if self.cb_pproj.currentIndex() == 0 else 1,
            show_edges_2d=self.chk_e2d.isChecked(), use_fill=self.chk_fill.isChecked(),
            hotspot_bbox=self.chk_hot.isChecked(),
            smooth_edges_3d=self.chk_smooth.isChecked(), show_edges_3d=self.chk_e3d.isChecked(),
            archicad_name=self.archicad_name(),
            title=self.archicad_name(), out_dir=self.out_dir)

    def archicad_name(self) -> str:
        return sanitize_name(self.ed_name.text()) if self.ed_name.text().strip() else "Object"

    def _name_edited(self):
        self.ed_name.setText(self.archicad_name())
        self.result = None

    def _object_setting_changed(self, *_):
        self.result = None                  # only gsm parameter defaults change: no re-fit, no re-bake

    def _plan_quality_changed(self, *_):
        self.result = None
        self.plan, self.plan_stale = None, True
        self.plan_view.set_plan(None)
        self._update_overlay()
        if self.asset is not None and self.fits is not None and not self._busy():
            self._start_plan()

    def preview_lod(self) -> int:
        return PREVIEW_LODS[self.cb_prev_lod.currentIndex()][1]

    def set_preview_lod(self, n: int):
        self.cb_prev_lod.setCurrentIndex([v for _, v in PREVIEW_LODS].index(int(n)))

    def set_view(self, kind: str):
        """Top / Front / Side / Iso on both linked views."""
        if kind in self.view_btns:
            self.view_btns[kind].setChecked(True)
        self.v_orig.set_view(kind)          # peers follow
        self._update_overlay()

    def _lod_default_changed(self, *_):
        self.result = None                  # only the gsm parameter default changes: no re-fit

    def _f2d_changed(self, *_):
        self.result = None                  # 2D / section switch lives in the gsm: no re-fit
        self._update_overlay()

    def _update_overlay(self):
        on = self.btn_plan.isChecked() and self.btn_f2d.isChecked() and self.plan is not None
        self.v_opt.set_overlay(self.plan if on else None)

    def _tol_changed(self, v):
        self.tol_val.setText(f"{v / 2.0:.1f} mm")
        self._settings_changed()

    def _settings_changed(self, *_):
        self.result = None
        if self.asset is not None:
            self._debounce.start()          # re-fit only, never reload

    def _import_changed(self, *_):
        if self.path:
            self._debounce.stop()
            self.start_load()               # unit/up/rotate change the geometry -> reload

    # ================================================================= file open
    def open_dialog(self):
        exts = " ".join("*" + e for e in loaders.SUPPORTED)
        p, _ = QFileDialog.getOpenFileName(self, "Open 3D file", "", f"3D files ({exts});;All files (*)")
        if p:
            self.open_file(p)

    def open_file(self, path: str):
        ext = Path(path).suffix.lower()
        if ext not in loaders.SUPPORTED:
            self._say(f"Unsupported file type {ext or '?'}", warn=True)
            return
        self.path = str(path)
        self.ed_name.setText(sanitize_name(Path(path).name))
        self.file_name.setText(Path(path).name)
        self.file_name.setToolTip(str(path))
        self.start_load()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile():
                self.open_file(u.toLocalFile())
                break

    # ================================================================= job scheduling
    def _busy(self) -> bool:
        return self.worker is not None

    def _dispatch(self, kind: str):
        {"fit": self._start_fit, "plan": self._start_plan, "load": self.start_load}[kind]()

    def _run(self, kind: str, fn, on_result):
        w = Worker(kind, fn, self)
        self.worker = w
        w.progress.connect(self._on_progress)
        w.result.connect(on_result)
        w.failed.connect(lambda m: self._say(f"{kind} failed: {m}", warn=True))
        if kind == "plan":
            w.failed.connect(lambda m: self.plan_view.set_status(f"Plan bake failed: {m}"))
        w.cancelled.connect(lambda: self._say("Cancelled"))
        w.finished.connect(lambda: self._job_end(w))
        self._set_busy_state()
        self.progress.setRange(0, 0)         # indeterminate until first progress tick
        w.start()

    def _job_end(self, w: Worker):
        if self.worker is not w:
            return
        w.deleteLater()
        self.worker = None
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self._set_idle_state()
        if self._queued:
            k, self._queued = self._queued, None
            self._dispatch(k)
        elif self.asset is not None and self.fits is not None and self.plan_stale:
            self._start_plan()

    def cancel_job(self):
        if self.worker:
            self._queued = None
            self.worker.cancel()

    def _on_progress(self, f: float, msg: str):
        if self.progress.maximum() == 0:
            self.progress.setRange(0, 1000)
        self.progress.setValue(int(f * 1000))
        self.status.setText(msg or self.status.text())

    def _say(self, text: str, warn: bool = False):
        self.status.setText(text)
        self.status.setStyleSheet("color: #e5534b;" if warn else "")

    def _set_busy_state(self):
        self.btn_cancel.setVisible(True)
        self.btn_build.setEnabled(False)
        self.btn_send.setEnabled(False)
        self.status.setStyleSheet("")

    def _set_idle_state(self):
        self.btn_cancel.setVisible(False)
        ready = self.asset is not None and self.fits is not None and not self._busy()
        self.btn_build.setEnabled(ready)
        self.btn_send.setEnabled(ready and self.connected)
        if not self.status.styleSheet() and not self._busy() and self.status.text() in ("", "done", "plan"):
            self.status.setText("Ready")

    # ================================================================= load
    def start_load(self):
        if self.worker:                      # a new load supersedes everything
            self.worker.cancel()
            self._queued = "load"
            return
        s, path = self.settings(), self.path
        self.asset, self.fits, self.result, self.plan, self.lods = None, None, None, None, None
        self.plan_stale = True
        self.plan_view.set_plan(None)
        self.v_orig.clear_content()
        self.v_opt.clear_content()
        self._reset_stats()
        self._say("Loading…")

        def job(progress, cancel):
            progress(0.05, "Loading…")
            return loaders.load(path, s)

        self._run("load", job, self._on_loaded)

    def _on_loaded(self, asset):
        self.asset = asset
        self.stack.setCurrentIndex(1)
        faces = sum(len(p.mesh.faces) for p in asset.parts)
        ext = asset.extents
        self.file_meta.setText(f"{len(asset.parts)} parts · {faces:,} faces · "
                               f"{ext[0] * 1000:.0f} × {ext[1] * 1000:.0f} × {ext[2] * 1000:.0f} mm")
        note = asset.__dict__.get("unit_note", "")
        self.detect.setText(f"Detected: unit {asset.unit_guess} · up {asset.up_guess}" + (f" · {note}" if note else ""))
        self.detect.setWordWrap(True)
        self._fill_materials()
        scene = faces > 300_000 or float(max(ext)) > 3.0 or len(asset.parts) > 100
        self.banner.setVisible(scene)
        self.v_orig.set_content([(p.mesh, p.material, None) for p in asset.parts], asset.materials, reset=True)
        self._say("Loaded")
        self._start_fit(first=True)

    def _fill_materials(self):
        for c in self._cards:
            c.setParent(None)
            c.deleteLater()
        self._cards = []
        self.mat_empty.setVisible(not self.asset.materials)
        for i, m in enumerate(self.asset.materials):
            card = MaterialCard(i, m)
            card.colorChanged.connect(self._colour_edited)
            self.mat_box.addWidget(card)
            self._cards.append(card)

    def _colour_edited(self, idx: int, rgb: tuple):
        self.asset.materials[idx].color = rgb
        self._cards[idx].refresh()
        self.result = None
        self.v_orig.render_scene(reset=False)
        self.v_opt.render_scene(reset=False)

    # ================================================================= fit
    def request_fit(self):
        if self.asset is None:
            return
        if self.worker:
            if self.worker.kind in ("fit", "plan"):
                self.worker.cancel()
            self._queued = "fit"
            return
        self._start_fit()

    def _start_fit(self, first: bool = False):
        s, asset = self.settings(), self.asset
        self._fit_first = first
        self._say("Fitting…")

        def job(progress, cancel):
            return s, fit_lods(asset, s, progress=progress, cancel=cancel)

        self._run("fit", job, self._on_fit)

    def _on_fit(self, res):
        self._fit_settings, lods = res
        self.lods = lods
        self.fit_warnings, self.tol_used = list(lods.warnings), lods.tol_medium_mm
        self.build_warnings = []
        self.result = None
        self._show_opt(reset=self._fit_first)
        if self._fit_first:
            self.v_opt.pl.camera_position = self.v_orig.pl.camera_position
            self.v_opt._refresh()
        self._say("Fitted")

    def _show_opt(self, reset: bool = False):
        """Show the previewed LOD in the Optimised pane."""
        if self.lods is None or self.asset is None:
            return
        n = self.preview_lod()
        fits = self.lods.level(n)
        self.fits = fits
        tol = {1: max(self.lods.tol_medium_mm, 1.0), 2: self.lods.tol_medium_mm, 3: self.lods.tol_simple_mm}[n]
        name = dict((v, k) for k, v in PREVIEW_LODS)[n]
        if n == 1 and self.lods.detailed_ratio < 1.0:
            name += f" {self.lods.detailed_ratio * 100:.0f}%" if self.lods.detailed_ratio > 0 else " (= Medium)"
        self.v_opt.set_label(f"Optimised · {name}")
        on = self.btn_plan.isChecked() and self.btn_f2d.isChecked() and self.plan is not None
        self.v_opt._overlay = self.plan if on else None
        self.v_opt.set_content([(f.mesh, f.material, f.data.get("deviation_mm")) for f in fits],
                               self.asset.materials, reset=reset, tol_mm=tol)
        if self.btn_heat.isChecked():
            self.v_opt.set_heatmap(True)
        self._update_stats()

    def _tab_changed(self, idx: int):
        """Opening the Plan 2D tab always ends with a plan: bake now if none is there or coming."""
        if self.tabs.widget(idx) is not self.plan_view:
            return
        if self.asset is None:
            self.plan_view.set_status("Open a 3D file first")
        elif self.plan is None or self.plan_stale:
            if self._busy():
                self.plan_stale = True                 # _job_end bakes it when the current job ends
                self.plan_view.set_status("Plan will bake when the current job finishes…")
            else:
                self._start_plan()

    def _start_plan(self):
        asset, s = self.asset, self.settings()
        self.plan_stale = False
        self.plan_view.set_status("Baking plan… (large meshes take 10–30 s)")
        self._say("Baking plan…")

        def job(progress, cancel):
            return bake_plan(asset, s, progress=progress, cancel=cancel)

        self._run("plan", job, self._on_plan)

    def _on_plan(self, plan):
        self.plan = plan
        self.plan_view.set_plan(plan)
        self._update_overlay()
        self._say("Ready")

    def _reset_view(self):
        for v in (self.v_orig, self.v_opt):
            v.render_scene(reset=True)
        self.v_opt.pl.camera_position = self.v_orig.pl.camera_position
        self.v_opt._refresh()

    # ================================================================= stats
    def _reset_stats(self):
        self.st_faces.set("-")
        self.st_saved.set("-")
        self.st_size.set("-")
        self.budget.set_frac(0)
        self.warn_lbl.setText("")
        self.result_lbl.setText("")

    def _update_stats(self):
        if self.asset is None or self.fits is None:
            return
        before = sum(len(p.mesh.faces) for p in self.asset.parts)
        after = sum(len(f.mesh.faces) for f in self.fits)
        saved = 100.0 * (1 - after / before) if before else 0.0
        self.st_faces.set(f"{before:,}", "→", f"{after:,}")
        self.st_saved.set(f"{saved:.0f}", "", "", "%")
        budget = self.sp_budget.value()
        if self.result is not None:
            mb, cap = self.result.gsm_bytes / MB, "Size (.gsm, 3 LOD)"
        elif self.lods is not None:
            mb, cap = self.lods.est_bytes() / MB, "Size (est., 3 LOD)"
        else:
            mb, cap = sum(f.est_bytes for f in self.fits) / MB, "Size (est.)"
        self.st_size.findChild(QLabel, "statCap").setText(cap.upper())
        self.st_size.set(f"{mb:.2f}", "", "", f"/ {budget:g} MB")
        self.budget.set_frac(mb / budget if budget else 0)
        warns = self.fit_warnings + self.build_warnings
        txt = "  ·  ".join(warns)
        fm = self.warn_lbl.fontMetrics()
        self.warn_lbl.setText(fm.elidedText(txt, Qt.ElideRight, 520) if txt else "No warnings")
        self.warn_lbl.setObjectName("warnTxt" if warns else "muted")
        self.warn_lbl.style().unpolish(self.warn_lbl)
        self.warn_lbl.style().polish(self.warn_lbl)
        self.warn_lbl.setToolTip("\n".join(warns))

    # ================================================================= build / archicad
    def build_gsm(self):
        if not (self.asset and self.fits) or self._busy():
            return
        s, asset = self.settings(), self.asset
        Path(s.out_dir).mkdir(parents=True, exist_ok=True)
        self.result_lbl.setText("")
        self._say("Building GSM…")
        lods, plan = self._reusable(s)

        def job(progress, cancel):
            return build_asset(asset, s, progress=progress, cancel=cancel, lods=lods, plan=plan)

        self._run("build", job, self._on_built)

    def _reusable(self, s):
        """(lods, plan) from the last fit / bake when they were made with the same geometry settings."""
        if self.lods is None or self._fit_settings is None or self._debounce.isActive():
            return None, None
        keys = ("unit", "up_axis", "rotate_z_deg", "tolerance_mm", "min_part_mm", "budget_bytes", "simple_tol_factor",
                "keep_textures", "keep_floor_parts")
        if any(getattr(s, k) != getattr(self._fit_settings, k) for k in keys):
            return None, None
        return self.lods, (self.plan if (self.plan is not None and not self.plan_stale) else None)

    def _on_built(self, res):
        self.result = res
        self.build_warnings = [w for w in res.warnings if w not in self.fit_warnings]
        self._update_stats()
        self.result_lbl.setObjectName("resultOk")
        self.result_lbl.setStyleSheet("")
        self._out_folder = str(Path(res.gsm_path).parent)
        self.result_lbl.setText(f"Wrote <b>{html.escape(Path(res.gsm_path).name)}</b>  ({res.gsm_bytes / 1024:.0f} KB, "
                                f"{res.src_faces:,} → {res.out_faces:,} faces)  "
                                f'<a href="open" style="color:#4ea1ff">Open folder</a>')
        self.result_lbl.style().unpolish(self.result_lbl)
        self.result_lbl.style().polish(self.result_lbl)
        self._say("Build complete")

    def _open_out_folder(self, *_):
        if self._out_folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._out_folder))

    def probe_archicad(self):
        if self._connector and self._connector.isRunning():
            return
        self.ac_chip.setText("Archicad: scanning…")
        c = ConnectWorker(self.link, self)
        c.done.connect(self._on_connected)
        c.finished.connect(c.deleteLater)
        self._connector = c
        c.start()

    def _on_connected(self, ok: bool):
        self.connected = ok
        self.ac_chip.setText(f"Archicad: connected (port {self.link.port})" if ok else "Archicad: not connected")
        self._set_idle_state()

    def send_to_archicad(self):
        """Embed the part into the Archicad library only (no placing): place it from the Object tool."""
        if not (self.asset and self.fits) or self._busy() or not self.connected:
            return
        s, asset, link = self.settings(), self.asset, self.link
        lods, plan = self._reusable(s)
        Path(s.out_dir).mkdir(parents=True, exist_ok=True)
        self.result_lbl.setText("")
        self._say("Sending to Archicad…")

        def job(progress, cancel):
            res = build_asset(asset, s, progress=lambda f, m: progress(0.8 * f, m), cancel=cancel, lods=lods, plan=plan)
            progress(0.85, "Embedding…")
            emb = link.embed(res, s.archicad_name or s.title)
            progress(1.0, "done")
            return res, emb

        self._run("send", job, self._on_sent)

    def _on_sent(self, out):
        res, emb = out
        self.result = res
        self._update_stats()
        if emb.get("ok"):
            msg = f"Ready in library as {emb['name']} — place it from the Object tool"
            self.result_lbl.setStyleSheet("")
            self.result_lbl.setObjectName("resultOk")
        else:
            msg = f"Embedded but not confirmed: {emb.get('reported_error') or 'not found in library'}"
            self.result_lbl.setStyleSheet("color: #e5534b;")
        self.result_lbl.setText(html.escape(msg))
        self._say("Sent" if emb.get("ok") else "Send failed", warn=not emb.get("ok"))

    # ================================================================= misc
    def wait_idle(self, timeout_s: float = 120.0) -> bool:
        """Pump events until no worker is running (used by tests)."""
        import time
        t0 = time.time()
        app = QApplication.instance()
        while time.time() - t0 < timeout_s:
            app.processEvents()
            if self.worker is None and not self._debounce.isActive() and self._queued is None:
                return True
            time.sleep(0.02)
        return False

    def snapshot(self, path: str):
        """Window screenshot including the VTK render surfaces (QWidget.grab does not capture GL)."""
        QApplication.processEvents()
        pm = self.grab()
        p = QPainter(pm)
        for v in (self.v_orig, self.v_opt):
            if v.static or not v.isVisible() or not v._items:
                continue
            try:
                img = v.pl.screenshot(return_img=True)
            except Exception:  # noqa: BLE001
                continue
            from PySide6.QtGui import QImage
            h, w = img.shape[:2]
            qi = QImage(img.tobytes(), w, h, 3 * w, QImage.Format_RGB888)
            iw = v._widget
            tl = iw.mapTo(self, iw.rect().topLeft())
            p.drawImage(QRect(tl.x(), tl.y(), iw.width(), iw.height()), qi)
            # overlays (pills) are child widgets of the GL surface: draw them on top
            for child in (v.pill, v.legend):
                if child.isVisible():
                    cp = child.mapTo(self, child.rect().topLeft())
                    p.drawPixmap(cp, child.grab())
        p.end()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        pm.save(str(path))

    def closeEvent(self, e):
        self._debounce.stop()
        self._queued = None
        if self.worker:
            self.worker.cancel()
            self.worker.wait(5000)
        if self._connector:
            self._connector.wait(3000)
        for v in (self.v_orig, self.v_opt):
            try:
                v.pl.close()
            except Exception:  # noqa: BLE001
                pass
        super().closeEvent(e)


def run(argv=None) -> int:
    argv = list(sys.argv if argv is None else argv)
    app = QApplication.instance() or QApplication(argv)
    f = QFont("Segoe UI Variable")
    f.setStyleHint(QFont.SansSerif)
    f.setPixelSize(13)
    app.setFont(f)
    _ic = Path(__file__).parent / "icon_256.png"
    if _ic.is_file():
        app.setWindowIcon(QIcon(str(_ic)))
    win = MainWindow()
    win.show()
    if len(argv) > 1 and Path(argv[1]).is_file():
        win.open_file(argv[1])
    return app.exec()
