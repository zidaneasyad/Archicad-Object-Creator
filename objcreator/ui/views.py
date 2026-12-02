"""3D preview pane: QtInteractor with gradient background, flat colours, overlay pills, synced cameras.
Standard views (Top / Front / Side = orthographic like Archicad's plan and elevations, Iso = perspective) and an
optional baked-plan line overlay in Top view (what Archicad's floor plan draws when Faithful 2D is on)."""
from __future__ import annotations
import numpy as np
import pyvista as pv
import trimesh
from pyvistaqt import QtInteractor
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QSizePolicy, QVBoxLayout

from . import theme


def to_pv(mesh: trimesh.Trimesh) -> pv.PolyData:
    v = np.asarray(mesh.vertices, dtype=float)
    f = np.asarray(mesh.faces, dtype=np.int64)
    return pv.PolyData.from_regular_faces(v, f)


def group_by_material(items):
    """items: [(mesh, material_idx, deviation|None)] -> {mat: (concat mesh, deviation array)}"""
    out: dict = {}
    for m, mi, dev in items:
        if m is None or len(m.faces) == 0:
            continue
        d = np.asarray(dev, float) if dev is not None and len(dev) == len(m.vertices) else np.zeros(len(m.vertices))
        out.setdefault(mi, []).append((m, d))
    res = {}
    for mi, lst in out.items():
        mesh = trimesh.util.concatenate([a for a, _ in lst]) if len(lst) > 1 else lst[0][0]
        res[mi] = (mesh, np.concatenate([b for _, b in lst]))
    return res


class ViewPane(QFrame):
    FIT_ZOOM = 1.35
    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self.setObjectName("panel")
        self.dark = True
        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        # Qt "offscreen" platform has no GL-capable native window: fall back to a static off-screen render
        self.static = QApplication.platformName() == "offscreen"
        if self.static:
            self.pl = pv.Plotter(off_screen=True, window_size=[600, 500])
            self._widget = QLabel()
            self._widget.setAlignment(Qt.AlignCenter)
            self._widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        else:
            self.pl = QtInteractor(self, auto_update=False)
            self._widget = self.pl.interactor
        self._widget.setMinimumSize(200, 200)
        lay.addWidget(self._widget)
        self.pill = QLabel(label.upper(), self._widget)
        self.pill.setObjectName("pill")
        # width from real font metrics (QSS padding + letter-spacing are not in sizeHint before polish)
        from PySide6.QtGui import QFont, QFontMetrics
        _f = QFont(self.pill.font())
        _f.setPixelSize(11)
        _f.setBold(True)
        _f.setLetterSpacing(QFont.AbsoluteSpacing, 1.5)
        self._pill_font = _f
        self.set_label(label)
        self.pill.setAlignment(Qt.AlignCenter)
        self.pill.move(12, 12)
        self.pill.show()
        self.legend = QLabel("0 mm  →  tol", self._widget)
        self.legend.setObjectName("legend")
        self.legend.hide()
        self._items = None
        self._mats = None
        self._edges = False
        self._heat = False
        self._tol = 8.0
        self._peers: list = []
        self._syncing = False
        self._view = "iso"            # iso | top | front | side
        self._overlay = None          # Plan2D drawn as lines in Top view
        self._bounds = None
        self._style_scene()
        if not self.static:
            try:
                self.pl.iren.add_observer("InteractionEvent", self._on_cam)
                self.pl.iren.add_observer("EndInteractionEvent", self._on_cam)
            except Exception:  # noqa: BLE001
                pass

    def set_label(self, label: str):
        """Pill text; width from real font metrics (QSS padding + letter-spacing are not in sizeHint)."""
        from PySide6.QtGui import QFontMetrics
        self.pill.setText(label.upper())
        w = QFontMetrics(self._pill_font).horizontalAdvance(self.pill.text()) + 11 * 2 + 2 + 14
        self.pill.setFixedSize(w, 24)

    # -- standard views
    def set_view(self, kind: str, sync: bool = True):
        """top / front / side (orthographic) or iso (perspective); fits the object; links peers."""
        self._view = kind if kind in ("top", "front", "side", "iso") else "iso"
        if self._items:
            self.render_scene(reset=True)
        if sync:
            for p in self._peers:
                p.set_view(self._view, sync=False)

    def _apply_view(self):
        pl, b = self.pl, self._bounds
        v = self._view
        if v == "top":
            pl.view_xy()
        elif v == "front":
            pl.view_xz()                     # looking along +Y at the front (y = 0) face
        elif v == "side":
            pl.view_yz()
        else:
            pl.view_isometric()
        if v == "iso":
            pl.disable_parallel_projection()
        else:
            pl.enable_parallel_projection()
        if b is not None:
            pl.reset_camera(bounds=b)        # fit object only, not the grid
        pl.camera.zoom(self.FIT_ZOOM if v == "iso" else 1.15)

    def set_overlay(self, plan):
        """Baked Plan2D to draw on top of the geometry in Top view (None = off)."""
        self._overlay = plan
        if self._items:
            self.render_scene(reset=False)

    def save_png(self, path: str):
        """Render this pane alone to a PNG (tests / docs)."""
        from pathlib import Path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.pl.screenshot(str(path))

    def _refresh(self):
        """Interactive: ask VTK to draw. Static: render to an image shown in the label."""
        if not self.static:
            self.pl.render()
            return
        w, h = max(self._widget.width(), 200), max(self._widget.height(), 200)
        try:
            self.pl.window_size = [w, h]
            img = self.pl.screenshot(return_img=True)
        except Exception:  # noqa: BLE001
            return
        ih, iw = img.shape[:2]
        qi = QImage(img.tobytes(), iw, ih, 3 * iw, QImage.Format_RGB888).copy()
        self._widget.setPixmap(QPixmap.fromImage(qi))

    # -- scene look
    def _style_scene(self):
        t = theme.tokens(self.dark)
        self.pl.set_background(t["GRAD_BOT"], top=t["GRAD_TOP"])  # dark top, slightly lighter bottom (dark theme)
        try:
            self.pl.enable_anti_aliasing("fxaa")
        except Exception:  # noqa: BLE001
            pass

    def set_dark(self, dark: bool):
        self.dark = dark
        self._style_scene()
        self.render_scene(reset=False)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.legend.adjustSize()
        self.legend.move(12, self._widget.height() - self.legend.height() - 12)

    # -- camera linking
    def link(self, other: "ViewPane"):
        self._peers.append(other)
        other._peers.append(self)

    def _on_cam(self, *_):
        if self._syncing:
            return
        cam = self.pl.camera
        for p in self._peers:
            p._syncing = True
            try:
                c = p.pl.camera
                c.position = cam.position
                c.focal_point = cam.focal_point
                c.up = cam.up
                c.view_angle = cam.view_angle
                c.parallel_scale = cam.parallel_scale
                p._refresh()
            finally:
                p._syncing = False

    # -- content
    def set_content(self, items, materials, reset: bool = True, tol_mm: float = 8.0):
        """items [(mesh, mat_idx, deviation_mm|None)]; materials: list[MaterialSpec] (read at render)."""
        self._items = items
        self._mats = materials
        self._tol = max(tol_mm, 1e-6)
        self.render_scene(reset=reset)

    def clear_content(self):
        self._items = None
        if self.isVisible():
            self.pl.clear()
            self._refresh()

    def set_edges(self, on: bool):
        self._edges = on
        self.render_scene(reset=False)

    def set_heatmap(self, on: bool):
        self._heat = on
        self.legend.setVisible(on)
        self.legend.setText(f"0 mm  ■■■■■  {self._tol:g} mm+")
        t = theme.tokens(self.dark)
        self.legend.setStyleSheet("QLabel#legend { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, "
                                  "stop:0 #3b6fd8, stop:0.5 #e8d76a, stop:1 #e5534b); color: #101216; "
                                  "border: 1px solid " + t["LINE2"] + "; }")
        self.legend.adjustSize()
        self.render_scene(reset=False)

    def render_scene(self, reset: bool = False):
        pl = self.pl
        cam = None if reset else (pl.camera_position if self._items else None)
        if not self._items:
            return
        pl.clear()
        # Plotter.clear() also deletes every light (pyvista >= 0.4x): without this the preview rendered unlit, flat
        # silhouettes (the "bad top view": no form at all, faceting / layer crossings impossible to judge)
        pl.remove_all_lights()
        pl.enable_lightkit()
        t = theme.tokens(self.dark)
        groups = group_by_material(self._items)
        lo = np.min([m.bounds[0] for m, _ in groups.values()], 0)
        hi = np.max([m.bounds[1] for m, _ in groups.values()], 0)
        for mi, (mesh, dev) in groups.items():
            poly = to_pv(mesh)
            spec = self._mats[mi] if self._mats and 0 <= mi < len(self._mats) else None
            kw = dict(show_edges=self._edges, edge_color=t["LINE2"], line_width=1, lighting=True,
                      ambient=0.28, diffuse=0.75, specular=0.12, specular_power=18)
            if self._heat:
                poly.point_data["dev"] = dev
                pl.add_mesh(poly, scalars="dev", clim=[0.0, self._tol], cmap=["#3b6fd8", "#e8d76a", "#e5534b"],
                            show_scalar_bar=False, smooth_shading=False, **kw)
                continue
            rgb = spec.color[:3] if spec else (0.8, 0.8, 0.8)
            op = 1.0 - (spec.transparency if spec else 0.0)
            try:
                pl.add_mesh(poly, color=rgb, opacity=max(0.05, op), smooth_shading=True, split_sharp_edges=True, **kw)
            except TypeError:
                pl.add_mesh(poly, color=rgb, opacity=max(0.05, op), smooth_shading=True, **kw)
        # faint ground grid at z = min
        size = float(max(hi[0] - lo[0], hi[1] - lo[1], 0.1)) * 2.2
        c = (lo + hi) / 2
        g = pv.Plane(center=(c[0], c[1], lo[2] - 1e-4), direction=(0, 0, 1), i_size=size, j_size=size,
                     i_resolution=20, j_resolution=20)
        pl.add_mesh(g, style="wireframe", color=t["GRID"], opacity=0.45, line_width=1, lighting=False)
        if self._overlay is not None and self._view == "top":
            self._add_overlay(hi[2] + 0.002, t)
        self._bounds = [lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]]
        if cam is not None:
            pl.camera_position = cam
        else:
            self._apply_view()
        self._refresh()

    def _add_overlay(self, z: float, t: dict):
        """Plan polylines (inner thin, outline bold) as closed line loops just above the object."""
        def loops(polys, plan=None):
            pts, cells, n = [], [], 0
            for i, pl_ in enumerate(polys):
                p2 = np.asarray(pl_, float)
                if len(p2) < 2:
                    continue
                k = len(p2)
                closed = plan.is_closed(i) if plan is not None else True
                pts.append(np.c_[p2[:, :2], np.full(k, z)])
                cells.append(np.r_[k + 1, np.arange(n, n + k), n] if closed else np.r_[k, np.arange(n, n + k)])
                n += k
            if not pts:
                return None
            return pv.PolyData(np.vstack(pts), lines=np.concatenate(cells))   # lines only (no vertex dots)
        ink = "#f2f2f2" if self.dark else "#15171b"
        inner, outer = loops(self._overlay.inner, self._overlay), loops(self._overlay.outline)
        if inner is not None:
            self.pl.add_mesh(inner, color=ink, line_width=1, lighting=False, opacity=0.65)
        if outer is not None:
            self.pl.add_mesh(outer, color=ink, line_width=2.5, lighting=False)
