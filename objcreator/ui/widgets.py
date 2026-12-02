"""Small custom widgets: material cards, stats bar, drop zone, plan preview, budget bar."""
from __future__ import annotations
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF, QPainterPath
from PySide6.QtWidgets import (QColorDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from . import theme


def tabular(w: QWidget):
    """Switch on tabular figures where the font supports it."""
    try:
        f = w.font()
        f.setFeature(QFont.Tag("tnum"), 1)
        w.setFont(f)
    except Exception:  # noqa: BLE001
        pass


def section(text: str) -> QLabel:
    lb = QLabel(text.upper())
    lb.setObjectName("section")
    return lb


def hexof(rgb255) -> str:
    return "#%02x%02x%02x" % tuple(rgb255)


class MaterialCard(QFrame):
    colorChanged = Signal(int, tuple)       # material index, rgb 0..1

    def __init__(self, idx: int, spec, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.idx = idx
        self.spec = spec
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(10)
        self.swatch = QPushButton()
        self.swatch.setObjectName("swatch")
        self.swatch.setCursor(Qt.PointingHandCursor)
        self.swatch.setToolTip("Pick colour")
        self.swatch.clicked.connect(self._pick)
        lay.addWidget(self.swatch)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.name = QLabel(spec.name or f"material {idx}")
        self.name.setObjectName("value")
        self.name.setToolTip(spec.name)
        self.hex = QLabel()
        self.hex.setObjectName("muted")
        tabular(self.hex)
        col.addWidget(self.name)
        col.addWidget(self.hex)
        lay.addLayout(col, 1)
        self.badge = QLabel(spec.source_of_colour.upper())
        self.badge.setObjectName("badge")
        fg, bg = theme.BADGE.get(spec.source_of_colour, theme.BADGE["hint"])
        self.badge.setStyleSheet(f"QLabel#badge {{ color: {fg}; background: {bg}; }}")
        lay.addWidget(self.badge, 0, Qt.AlignVCenter)
        self.refresh()

    def refresh(self):
        h = hexof(self.spec.srgb255)
        self.swatch.setStyleSheet(f"QPushButton#swatch {{ background: {h}; }}")
        self.hex.setText(h.upper())
        fm = self.name.fontMetrics()
        self.name.setText(fm.elidedText(self.spec.name or f"material {self.idx}", Qt.ElideRight, 150))

    def _pick(self):
        c = QColorDialog.getColor(QColor(*self.spec.srgb255), self, "Material colour")
        if c.isValid():
            rgb = (c.red() / 255.0, c.green() / 255.0, c.blue() / 255.0)
            self.colorChanged.emit(self.idx, rgb)


class BudgetBar(QWidget):
    """Thin progress-style bar: amber near budget, red over."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(6)
        self.frac = 0.0
        self.dark = True

    def set_frac(self, f: float):
        self.frac = max(0.0, f)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = theme.tokens(self.dark)
        r = QRectF(0, 0, self.width(), self.height())
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(t["LINE2"]))
        p.drawRoundedRect(r, 3, 3)
        col = QColor("#5cc08a") if self.frac < 0.7 else QColor(t["ACCENT"]) if self.frac <= 1.0 else QColor("#e5534b")
        p.setBrush(col)
        w = min(1.0, self.frac) * r.width()
        if w > 0:
            p.drawRoundedRect(QRectF(0, 0, max(w, 6), r.height()), 3, 3)


class Stat(QWidget):
    """Caption + big tabular number row."""

    def __init__(self, caption: str, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        cap = QLabel(caption.upper())
        cap.setObjectName("statCap")
        lay.addWidget(cap)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.setContentsMargins(0, 0, 0, 0)
        self.a = QLabel("-")
        self.a.setObjectName("bigNumMuted")
        self.arrow = QLabel("")
        self.arrow.setObjectName("statUnit")
        self.b = QLabel("")
        self.b.setObjectName("bigNum")
        self.unit = QLabel("")
        self.unit.setObjectName("statUnit")
        for w in (self.a, self.arrow, self.b, self.unit):
            tabular(w)
        row.addWidget(self.a)
        row.addWidget(self.arrow)
        row.addWidget(self.b)
        row.addWidget(self.unit, 0, Qt.AlignBottom)
        row.addStretch(1)
        lay.addLayout(row)
        self.extra = None

    def set(self, a: str, arrow: str = "", b: str = "", unit: str = ""):
        for lb, t in ((self.a, a), (self.arrow, arrow), (self.b, b), (self.unit, unit)):
            lb.setText(t)
            lb.setVisible(bool(t))
        self.a.setObjectName("bigNumMuted" if b else "bigNum")
        self.a.style().unpolish(self.a)
        self.a.style().polish(self.a)


class DropZone(QFrame):
    openRequested = Signal()
    fileDropped = Signal(str)

    def __init__(self, formats, parent=None):
        super().__init__(parent)
        self.setObjectName("dropzone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        lay.setSpacing(10)
        icon = QLabel("⭳")
        icon.setObjectName("dropIcon")
        icon.setAlignment(Qt.AlignCenter)
        title = QLabel("Drop a 3D file or click Open")
        title.setObjectName("dropTitle")
        title.setAlignment(Qt.AlignCenter)
        sub = QLabel("  ".join(f.lstrip(".").upper() for f in formats))
        sub.setObjectName("muted")
        sub.setAlignment(Qt.AlignCenter)
        sub.setWordWrap(True)
        sub.setMaximumWidth(420)
        hint = QLabel("One object per file works best.")
        hint.setObjectName("muted")
        hint.setAlignment(Qt.AlignCenter)
        for w in (icon, title, sub, hint):
            lay.addWidget(w)

    def _hover(self, on: bool):
        self.setProperty("hover", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, e):
        self.openRequested.emit()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._hover(True)

    def dragLeaveEvent(self, e):
        self._hover(False)

    def dropEvent(self, e):
        self._hover(False)
        for u in e.mimeData().urls():
            if u.isLocalFile():
                self.fileDropped.emit(u.toLocalFile())
                break


class PlanView(QWidget):
    """2D plan like an Archicad floor plan: paper (white in light theme, dark in dark theme), crisp contour pen
    (heavy) vs inner pen (light), optional fill tint, adaptive grid + scale bar, bounding-box dimensions, fit to view,
    wheel zoom, drag pan, double-click = fit. Draws the same Plan2D data that goes into the gsm."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.plan = None
        self.dark = True
        self.show_fill = True
        self.show_inner = True
        self.show_grid = True
        self.zoom = 1.0                 # 1 = fit
        self.pan = QPointF(0, 0)        # screen px offset from the centred fit
        self._drag = None
        self._paths = None
        self.setMinimumSize(200, 200)
        self._btns = []
        for text, attr in (("Fill", "show_fill"), ("Inner lines", "show_inner"), ("Grid", "show_grid")):
            b = QPushButton(text, self)
            b.setObjectName("toggle")
            b.setCheckable(True)
            b.setChecked(getattr(self, attr))
            b.setCursor(Qt.PointingHandCursor)
            b.toggled.connect(lambda on, a=attr: (setattr(self, a, on), self.update()))
            self._btns.append(b)
        fb = QPushButton("Fit", self)
        fb.setObjectName("toggle")
        fb.setCursor(Qt.PointingHandCursor)
        fb.clicked.connect(self.fit)
        self._btns.append(fb)
        self._place_buttons()

    # -- data
    def set_plan(self, plan):
        self.plan = plan
        self._paths = None
        if plan is not None:
            self._status = ""
        self.fit()

    def set_status(self, text: str):
        """Message shown while there is no plan (baking / waiting / error)."""
        self._status = text
        self.update()

    def fit(self):
        self.zoom, self.pan = 1.0, QPointF(0, 0)
        self.update()

    def _build(self):
        """World-space (metre) painter paths, built once per plan."""
        import numpy as np
        pl = self.plan
        fill, inner, outline = QPainterPath(), QPainterPath(), QPainterPath()
        fill.setFillRule(Qt.OddEvenFill)

        def ring(path, pts, close=True):
            if len(pts) < 2:
                return
            path.moveTo(float(pts[0][0]), float(pts[0][1]))
            for q in pts[1:]:
                path.lineTo(float(q[0]), float(q[1]))
            if close:
                path.closeSubpath()
        for rg in pl.fills:
            for r in rg:
                ring(fill, r)
        for i, ln in enumerate(pl.inner):
            ring(inner, ln, pl.is_closed(i))
        for r in pl.outline:
            ring(outline, r)
        pts = [np.asarray(x)[:, :2] for x in list(pl.outline) + list(pl.inner) if len(x)]
        allp = np.vstack(pts)
        self._paths = (fill, inner, outline, allp.min(0), allp.max(0))

    def _xf(self, lo, hi):
        from PySide6.QtGui import QTransform
        size = [max(hi[0] - lo[0], 1e-6), max(hi[1] - lo[1], 1e-6)]
        m = 64
        sc0 = max(min((self.width() - 2 * m) / size[0], (self.height() - 2 * m) / size[1]), 1e-3)
        sc = sc0 * self.zoom
        cx, cy = (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2
        tx = self.width() / 2 + self.pan.x() - cx * sc
        ty = self.height() / 2 + self.pan.y() + cy * sc
        return QTransform(sc, 0, 0, -sc, tx, ty), sc

    def _place_buttons(self):
        x = self.width() - 12
        for b in reversed(self._btns):
            b.adjustSize()
            x -= b.width()
            b.move(x, 12)
            x -= 6

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_buttons()

    # -- interaction
    def wheelEvent(self, e):
        if self._paths is None:
            return
        k = 1.15 if e.angleDelta().y() > 0 else 1 / 1.15
        nz = min(max(self.zoom * k, 0.2), 400.0)
        k = nz / self.zoom
        c = QPointF(self.width() / 2, self.height() / 2)
        d = e.position() - c
        self.pan = d - (d - self.pan) * k          # keep the point under the cursor fixed
        self.zoom = nz
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = (e.position(), QPointF(self.pan))

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self.pan = self._drag[1] + (e.position() - self._drag[0])
            self.update()

    def mouseReleaseEvent(self, e):
        self._drag = None

    def mouseDoubleClickEvent(self, e):
        self.fit()

    def save_png(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.grab().save(str(path))

    # -- paint
    def paintEvent(self, _):
        import math
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = theme.tokens(self.dark)
        paper = QColor("#1a1c20") if self.dark else QColor("#ffffff")
        ink = QColor("#f0f0f0") if self.dark else QColor("#0c0c0c")
        ink2 = QColor("#a9b0bb") if self.dark else QColor("#3c4046")
        grid = QColor("#2a2e35") if self.dark else QColor("#e6e8ec")
        grid2 = QColor("#363b44") if self.dark else QColor("#cfd3da")
        p.fillRect(self.rect(), paper)
        if not self.plan or not (self.plan.outline or self.plan.inner):
            p.setPen(QColor(t["MUTED"]))
            msg = getattr(self, "_status", "") or ("Plan is empty for this object" if self.plan else "No plan yet")
            p.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap, msg)
            return
        if self._paths is None:
            self._build()
        fill, inner, outline, lo, hi = self._paths
        xf, sc = self._xf(lo, hi)
        # adaptive grid: step = 1/2/5 x 10^n m so that cells are 40..100 px
        raw = 40.0 / sc
        mag = 10 ** math.floor(math.log10(raw))
        step = next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw)
        if self.show_grid:
            inv = xf.inverted()[0]
            tl, br = inv.map(QPointF(0, 0)), inv.map(QPointF(self.width(), self.height()))
            x0, x1 = math.floor(min(tl.x(), br.x()) / step) * step, max(tl.x(), br.x())
            y0, y1 = math.floor(min(tl.y(), br.y()) / step) * step, max(tl.y(), br.y())
            k = 0
            x = x0
            while x <= x1 and k < 400:
                p.setPen(QPen(grid2 if round(x / step) % 5 == 0 else grid, 1))
                a = xf.map(QPointF(x, y0))
                p.drawLine(QPointF(a.x(), 0), QPointF(a.x(), self.height()))
                x += step
                k += 1
            y = y0
            while y <= y1 and k < 800:
                p.setPen(QPen(grid2 if round(y / step) % 5 == 0 else grid, 1))
                a = xf.map(QPointF(x0, y))
                p.drawLine(QPointF(0, a.y()), QPointF(self.width(), a.y()))
                y += step
                k += 1
        p.save()
        p.setTransform(xf)
        if self.show_fill and not fill.isEmpty():
            tint = QColor(t["ACCENT"])
            tint.setAlpha(46 if self.dark else 54)
            p.setPen(Qt.NoPen)
            p.setBrush(tint)
            p.drawPath(fill)
            p.setBrush(Qt.NoBrush)
        if self.show_inner and not inner.isEmpty():
            pen = QPen(ink2, 0.9)
            pen.setCosmetic(True)
            pen.setJoinStyle(Qt.RoundJoin)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawPath(inner)
        pen = QPen(ink, 2.2)
        pen.setCosmetic(True)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.drawPath(outline)
        p.restore()
        # bounding-box dimensions (extension lines + text)
        p.setPen(QPen(QColor(t["ACCENT"]), 1))
        f = QFont(p.font())
        f.setPixelSize(11)
        p.setFont(f)
        tl_, br_ = xf.map(QPointF(lo[0], hi[1])), xf.map(QPointF(hi[0], lo[1]))
        off = 18
        yy = tl_.y() - off
        p.drawLine(QPointF(tl_.x(), yy), QPointF(br_.x(), yy))
        for xx in (tl_.x(), br_.x()):
            p.drawLine(QPointF(xx, yy - 4), QPointF(xx, tl_.y() - 3))
        p.drawText(QRectF(tl_.x(), yy - 18, br_.x() - tl_.x(), 16), Qt.AlignCenter, f"{(hi[0] - lo[0]) * 1000:.0f} mm")
        xx = br_.x() + off
        p.drawLine(QPointF(xx, tl_.y()), QPointF(xx, br_.y()))
        for yv in (tl_.y(), br_.y()):
            p.drawLine(QPointF(xx - 4, yv), QPointF(br_.x() + 3, yv))
        p.save()
        p.translate(xx + 14, (tl_.y() + br_.y()) / 2)
        p.rotate(-90)
        p.drawText(QRectF(-60, -8, 120, 16), Qt.AlignCenter, f"{(hi[1] - lo[1]) * 1000:.0f} mm")
        p.restore()
        # scale bar
        L = step * 2
        while L * sc > 160:
            L /= 2
        bx, by = 16, self.height() - 22
        p.setPen(QPen(ink, 1.5))
        p.drawLine(QPointF(bx, by), QPointF(bx + L * sc, by))
        p.drawLine(QPointF(bx, by - 4), QPointF(bx, by + 4))
        p.drawLine(QPointF(bx + L * sc, by - 4), QPointF(bx + L * sc, by + 4))
        p.setPen(QColor(t["MUTED"]))
        lab = f"{L * 1000:.0f} mm" if L < 1 else f"{L:g} m"
        p.drawText(QPointF(bx + L * sc + 8, by + 4), lab)
        pl = self.plan
        info = (f"{pl.quality} · {pl.res_mm:.2f} mm · {len(pl.outline)} loops · {len(pl.inner)} lines · "
                f"{pl.n_points:,} pts") if getattr(pl, "quality", "") else ""
        p.drawText(QRectF(0, self.height() - 24, self.width() - 12, 18), Qt.AlignRight | Qt.AlignVCenter, info)
