"""Interactive 10-Band EQ curve canvas and 7.1 Spatial Radar visual widgets."""

from __future__ import annotations

import math
from typing import List

from PyQt5.QtCore import QPointF, QRect, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..spectrum import SILENCE_DB
from ..state import EQ_LABELS


class EQCurveCanvas(QWidget):
    """Smooth frequency-response visualizer painted with QPainter, over the live spectrum of the music."""

    FRAME_MS = 33  # 30 frames per second
    RANGE_DB = 45.0  # from the bottom of the graph to the loudest recent band
    QUIETEST_TOP_DB = -65.0  # never zoom in further than this: silence must look like silence
    FALL_DB = 1.3  # per frame: bars jump up at once and come down smoothly (about 40 dB/s)
    CAP_FALL_DB = 0.6
    ZOOM_FALL_DB = 0.08  # the vertical scale follows the volume slowly, so quiet passages still look quiet

    on_screen = pyqtSignal(bool)  # so that nobody listens to the sound while the graph is out of sight

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._gains: List[float] = [0.0] * 10
        self._enabled: bool = True
        self.setMinimumHeight(115)
        self.setMaximumHeight(420)

        self._incoming: List[float] = []  # loudest reading of each band since the last frame
        self._bars: List[float] = []
        self._caps: List[float] = []
        self._top = self.QUIETEST_TOP_DB
        self._frames = QTimer(self)
        self._frames.setInterval(self.FRAME_MS)
        self._frames.timeout.connect(self._next_frame)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.on_screen.emit(True)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.on_screen.emit(False)

    # ---- live spectrum ----
    def add_levels(self, levels: List[float]) -> None:
        if not self._bars and max(levels) <= self.QUIETEST_TOP_DB - self.RANGE_DB:
            return  # still silent: nothing to draw
        self._incoming = [max(a, b) for a, b in zip(self._incoming, levels)] if self._incoming else levels
        if not self._frames.isActive():
            self._frames.start()

    def clear_levels(self) -> None:
        self._frames.stop()
        self._incoming, self._bars, self._caps = [], [], []
        self._top = self.QUIETEST_TOP_DB
        self.update()

    def _next_frame(self) -> None:
        levels, self._incoming = self._incoming, []
        if not self._bars:
            self._bars = [SILENCE_DB] * len(levels)
            self._caps = list(self._bars)
        levels = levels or [SILENCE_DB] * len(self._bars)  # nothing playing: let the bars fall
        self._bars = [max(new, old - self.FALL_DB) for new, old in zip(levels, self._bars)]
        self._caps = [max(bar, cap - self.CAP_FALL_DB) for bar, cap in zip(self._bars, self._caps)]
        self._top = max(max(self._bars), self._top - self.ZOOM_FALL_DB, self.QUIETEST_TOP_DB)
        if max(self._caps) <= self._top - self.RANGE_DB:
            self.clear_levels()  # everything is down: stop redrawing until sound comes back
        self.update()

    def _paint_spectrum(self, p: QPainter, area: QRect) -> None:
        if not self._bars:
            return
        step = area.width() / len(self._bars)
        width = max(1, int(step * 0.68))
        top = self._top + 3.0  # a little air above the loudest bar

        def height(db: float) -> int:
            return round(area.height() * min(1.0, max(0.0, 1.0 + (db - top) / self.RANGE_DB)))

        # Whole pixels without smoothing: several times lighter than drawing the bars as smooth shapes
        p.save()
        p.setRenderHint(QPainter.Antialiasing, False)
        grad = QLinearGradient(0, area.top(), 0, area.bottom())
        grad.setColorAt(0.0, QColor("#955FC4"))
        grad.setColorAt(1.0, QColor("#232653"))
        brush = QBrush(grad)
        cap_color = QColor("#7C6C97")
        floor = area.top() + area.height()
        for i, (bar, cap) in enumerate(zip(self._bars, self._caps)):
            x = area.left() + round(i * step + (step - width) / 2.0)
            bar_h, cap_h = height(bar), height(cap)
            if bar_h > 0:
                p.fillRect(x, floor - bar_h, width, bar_h, brush)
            if cap_h > 1:
                p.fillRect(x, floor - cap_h - 2, width, 2, cap_color)
        p.restore()

    def set_curve(self, gains: List[float], enabled: bool = True) -> None:
        self._gains = list(gains)
        self._enabled = enabled
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        rect = self.rect().adjusted(6, 6, -6, -6)
        p.setPen(QPen(QColor("#232D3F"), 1))
        p.setBrush(QColor("#0B0F17"))
        p.drawRoundedRect(rect, 10, 10)

        inner = rect.adjusted(30, 14, -14, -20)
        w = inner.width()
        h = inner.height()
        if w <= 10 or h <= 10:
            return

        self._paint_spectrum(p, inner)

        # Horizontal dB gridlines (-12, -6, 0, +6, +12)
        font = QFont("Noto Sans", 8)
        p.setFont(font)
        for db in (-12, -6, 0, 6, 12):
            y = inner.top() + h * (1.0 - (db + 12.0) / 24.0)
            col = QColor("#334155") if db == 0 else QColor("#1A2233")
            p.setPen(QPen(col, 1, Qt.SolidLine if db == 0 else Qt.DashLine))
            p.drawLine(QPointF(inner.left(), y), QPointF(inner.right(), y))
            p.setPen(QColor("#64748B"))
            lbl = f"+{db}" if db > 0 else str(db)
            p.drawText(rect.left() + 4, int(y + 4), lbl)

        # Band points
        pts: List[QPointF] = []
        for i, g in enumerate(self._gains):
            x = inner.left() + (i / 9.0) * w
            val = g if self._enabled else 0.0
            clamped = max(-12.0, min(12.0, val))
            y = inner.top() + h * (1.0 - (clamped + 12.0) / 24.0)
            pts.append(QPointF(x, y))
            p.setPen(QColor("#475569"))
            p.drawText(int(x - 10), rect.bottom() - 4, EQ_LABELS[i])

        if not pts:
            return

        # Smooth cubic spline path
        path = QPainterPath()
        path.moveTo(pts[0])
        for i in range(len(pts) - 1):
            p0 = pts[i]
            p1 = pts[i + 1]
            cx = (p0.x() + p1.x()) * 0.5
            path.cubicTo(QPointF(cx, p0.y()), QPointF(cx, p1.y()), p1)

        # Gradient fill down to 0 dB center line
        zero_y = inner.top() + h * 0.5
        fill_path = QPainterPath(path)
        fill_path.lineTo(QPointF(pts[-1].x(), zero_y))
        fill_path.lineTo(QPointF(pts[0].x(), zero_y))
        fill_path.closeSubpath()

        grad = QLinearGradient(0, inner.top(), 0, inner.bottom())
        if self._enabled:
            grad.setColorAt(0.0, QColor(56, 189, 248, 100))
            grad.setColorAt(0.5, QColor(129, 140, 248, 25))
            grad.setColorAt(1.0, QColor(56, 189, 248, 70))
        else:
            grad.setColorAt(0.0, QColor(100, 116, 139, 40))
            grad.setColorAt(1.0, QColor(100, 116, 139, 15))
        p.fillPath(fill_path, QBrush(grad))

        # Curve stroke
        line_col = QColor("#38BDF8") if self._enabled else QColor("#64748B")
        p.setPen(QPen(line_col, 2.5))
        p.setBrush(Qt.NoBrush)  # otherwise the area under the curve is painted over
        p.drawPath(path)

        # Glowing control dots
        for pt in pts:
            p.setPen(QPen(QColor("#0F172A"), 1.5))
            p.setBrush(line_col)
            p.drawEllipse(pt, 4.0, 4.0)


class Equalizer10BandWidget(QWidget):
    """Complete 10-band vertical EQ slider rack with live response curve."""

    gains_changed = pyqtSignal(list)

    def __init__(self, initial_gains: List[float], parent=None) -> None:
        super().__init__(parent)
        self._gains = list(initial_gains)
        self._enabled = True
        self._sliders: List[QSlider] = []
        self._val_labels: List[QLabel] = []
        self._block = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self.canvas = EQCurveCanvas()
        layout.addWidget(self.canvas, 1)

        sliders_row = QHBoxLayout()
        sliders_row.setSpacing(6)
        for i, freq_lbl in enumerate(EQ_LABELS):
            col = QVBoxLayout()
            col.setAlignment(Qt.AlignHCenter)
            col.setSpacing(4)

            val_lbl = QLabel(self._fmt_db(self._gains[i]))
            val_lbl.setAlignment(Qt.AlignCenter)
            val_lbl.setStyleSheet("color: #38BDF8; font-size: 11px; font-weight: 600; background: transparent;")
            val_lbl.setFixedWidth(44)

            sl = QSlider(Qt.Vertical)
            sl.setRange(-120, 120)  # -12.0 .. +12.0 dB in 0.1 dB steps
            sl.setValue(int(round(self._gains[i] * 10)))
            sl.setFixedHeight(125)
            sl.valueChanged.connect(lambda val, idx=i: self._on_slider(idx, val))

            f_lbl = QLabel(f"{freq_lbl}\nHz")
            f_lbl.setAlignment(Qt.AlignCenter)
            f_lbl.setFixedHeight(28)
            f_lbl.setStyleSheet("color: #94A3B8; font-size: 10px; background: transparent;")

            col.addWidget(val_lbl, 0, Qt.AlignHCenter)
            col.addWidget(sl, 1, Qt.AlignHCenter)
            col.addWidget(f_lbl, 0, Qt.AlignHCenter)
            sliders_row.addLayout(col)
            self._sliders.append(sl)
            self._val_labels.append(val_lbl)

        layout.addLayout(sliders_row)
        self.canvas.set_curve(self._gains, self._enabled)

    @staticmethod
    def _fmt_db(v: float) -> str:
        return f"+{v:.1f}" if v > 0.05 else f"{v:.1f}"

    def _on_slider(self, idx: int, raw: int) -> None:
        if self._block:
            return
        db = round(raw / 10.0, 1)
        self._gains[idx] = db
        self._val_labels[idx].setText(self._fmt_db(db))
        self.canvas.set_curve(self._gains, self._enabled)
        self.gains_changed.emit(list(self._gains))

    def set_gains(self, gains: List[float], emit: bool = False) -> None:
        self._block = True
        self._gains = [round(float(g), 1) for g in gains[:10]]
        for i, g in enumerate(self._gains):
            self._sliders[i].setValue(int(round(g * 10)))
            self._val_labels[i].setText(self._fmt_db(g))
        self._block = False
        self.canvas.set_curve(self._gains, self._enabled)
        if emit:
            self.gains_changed.emit(list(self._gains))

    def set_eq_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self.canvas.set_curve(self._gains, self._enabled)


class SpatialRadarWidget(QWidget):
    """Visual 7.1 Virtual Surround speaker stage indicator."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._enabled = False
        self._mode_71 = False
        self._width = 100.0
        self._wet = 18.0
        self.setMinimumSize(210, 210)
        self.setMaximumSize(240, 240)

    def update_state(self, enabled: bool, mode_71: bool, width: float, wet: float) -> None:
        self._enabled = enabled
        self._mode_71 = mode_71
        self._width = width
        self._wet = wet
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        rect = self.rect().adjusted(6, 6, -6, -6)
        cx, cy = rect.center().x(), rect.center().y()
        rad = min(rect.width(), rect.height()) * 0.42

        # Outer concentric radar rings
        p.setPen(QPen(QColor("#1E293B"), 1.5))
        p.setBrush(QColor("#0B0F17"))
        p.drawEllipse(QPointF(cx, cy), rad + 10, rad + 10)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#1F2A3E"), 1, Qt.DashLine))
        p.drawEllipse(QPointF(cx, cy), rad * 0.65, rad * 0.65)
        p.drawEllipse(QPointF(cx, cy), rad * 0.32, rad * 0.32)

        # Acoustic aura halo when enabled
        if self._enabled:
            aura_r = rad * (0.45 + 0.50 * min(1.0, self._width / 150.0))
            alpha = int(35 + min(90, self._wet * 1.8))
            grad = QLinearGradient(cx - aura_r, cy - aura_r, cx + aura_r, cy + aura_r)
            grad.setColorAt(0.0, QColor(56, 189, 248, alpha))
            grad.setColorAt(1.0, QColor(129, 140, 248, alpha))
            p.setPen(QPen(QColor("#38BDF8"), 1.5))
            p.setBrush(QBrush(grad))
            p.drawEllipse(QPointF(cx, cy), aura_r, aura_r)

        # Listener head icon at center
        p.setPen(QPen(QColor("#94A3B8"), 2))
        p.setBrush(QColor("#1E293B"))
        p.drawEllipse(QPointF(cx, cy), 17, 17)
        p.setPen(QColor("#E2E8F0"))
        p.setFont(QFont("Noto Sans", 8, QFont.Bold))
        p.drawText(int(cx - 14), int(cy + 4), "VOCÊ")

        # 7.1 Virtual Speakers (angles: 0 = top/front, + = right)
        speakers = [
            ("FL", -32, True),
            ("FR", 32, True),
            ("FC", 0, self._mode_71),
            ("SL", -90, self._enabled),
            ("SR", 90, self._enabled),
            ("RL", -138, self._enabled),
            ("RR", 138, self._enabled),
        ]
        p.setFont(QFont("Noto Sans", 8, QFont.Bold))
        for label, deg, active in speakers:
            a = math.radians(deg - 90.0)
            sx = cx + math.cos(a) * rad
            sy = cy + math.sin(a) * rad
            if active and self._enabled:
                p.setPen(QPen(QColor("#38BDF8"), 1.5))
                p.setBrush(QColor("#0284C7"))
                txt_col = QColor("#FFFFFF")
            elif active:
                p.setPen(QPen(QColor("#64748B"), 1))
                p.setBrush(QColor("#1E293B"))
                txt_col = QColor("#CBD5E1")
            else:
                p.setPen(QPen(QColor("#334155"), 1))
                p.setBrush(QColor("#0F172A"))
                txt_col = QColor("#475569")
            p.drawEllipse(QPointF(sx, sy), 13, 13)
            p.setPen(txt_col)
            p.drawText(int(sx - 9), int(sy + 4), label)
