"""Myna's building blocks: the bird, line icons, toggle switches, keycaps, cards, rows, segmented pickers."""
from __future__ import annotations

import math
import random

from PySide6.QtCore import (Property, QEasingCurve, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QTimer,
                            Signal)
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)

from . import theme
from .theme import BROWN, CORAL, INK, MINT, YELLOW, YELLOW_DEEP, display_font, ui_font


# --- the bird ---------------------------------------------------------------------------------------
def draw_bird(p: QPainter, r: QRectF, beak: float = 0.0, blink: float = 0.0, look: float = 0.0,
              head_only: bool = False, rim: QColor | None = None, wing: float = 0.0) -> None:
    """A round little myna in a square r. beak 0..1 opens the bill, blink 0..1 closes the eye,
    look -1..1 shifts the pupil, wing 0..1 lifts the white wing patch (a tiny wave)."""
    s = min(r.width(), r.height()) / 100.0
    ox = r.x() + (r.width() - 100 * s) / 2
    oy = r.y() + (r.height() - 100 * s) / 2

    def P(x, y):
        return QPointF(ox + x * s, oy + y * s)

    def R(x, y, w, h):
        return QRectF(ox + x * s, oy + y * s, w * s, h * s)

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    if head_only:
        head = QPainterPath()
        head.addEllipse(R(8, 8, 76, 76))
        if rim is not None:
            p.setBrush(rim)
            p.drawEllipse(R(5, 5, 82, 82))
        p.setBrush(INK)
        p.drawPath(head)
        eye_c, beak_x, beak_y = (54, 40), 80, 48
    else:
        # tail
        tail = QPainterPath(P(18, 60))
        tail.lineTo(P(2, 70))
        tail.quadTo(P(6, 76), P(20, 74))
        tail.closeSubpath()
        p.setBrush(INK)
        p.drawPath(tail)
        # legs
        pen = QPen(YELLOW_DEEP, 3.2 * s, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        for x in (42, 58):
            p.drawLine(P(x, 84), P(x, 95))
            p.drawLine(P(x, 95), P(x + 5, 96))
        p.setPen(Qt.PenStyle.NoPen)
        # body, with the black hood clipped into its top
        body = QPainterPath()
        body.addEllipse(R(14, 16, 72, 72))
        p.setBrush(BROWN)
        p.drawPath(body)
        p.save()
        p.setClipPath(body)
        p.setBrush(INK)
        p.drawEllipse(R(4, -18, 98, 76))
        p.restore()
        # belly shine
        p.setBrush(QColor(255, 255, 255, 22))
        p.drawEllipse(R(36, 60, 34, 22))
        # white wing patch
        p.save()
        p.translate(P(34, 66))
        p.rotate(-24 - 30 * wing)
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(QRectF(-10 * s, -5 * s, 20 * s, 10 * s), 5 * s, 5 * s)
        p.restore()
        eye_c, beak_x, beak_y = (64, 38), 84, 47
    ex, ey = eye_c
    # yellow skin patch behind the eye
    p.setBrush(YELLOW)
    patch = QPainterPath()
    patch.addEllipse(R(ex - 10, ey - 9, 21, 18))
    patch.addEllipse(R(ex + 2, ey - 2, 14, 12))
    p.drawPath(patch.simplified())
    # eye
    if blink < 0.9:
        h = 11 * (1 - blink)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(R(ex - 5.5, ey - h / 2, 11, h))
        p.setBrush(INK)
        ph = min(7, h * 0.7)
        p.drawEllipse(R(ex - 3 + 1.8 * look + 1.0, ey - ph / 2 + 0.3, 6.4, ph))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(R(ex + 1.6 + 1.8 * look, ey - 2.6, 2.2, 2.2))
    else:
        pen = QPen(INK, 2.4 * s, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(P(ex - 5, ey + 0.5), P(ex + 5, ey + 0.5))
        p.setPen(Qt.PenStyle.NoPen)
    # beak: upper and lower bill, the lower one swings open
    o = max(0.0, min(1.0, beak))
    up = QPainterPath(P(beak_x - 8, beak_y - 7))
    up.quadTo(P(beak_x + 8, beak_y - 7), P(beak_x + 16, beak_y + 0.5 - 2 * o))
    up.lineTo(P(beak_x - 8, beak_y + 1))
    up.closeSubpath()
    lo = QPainterPath(P(beak_x - 8, beak_y + 1))
    lo.lineTo(P(beak_x + 12, beak_y + 2 + 9 * o))
    lo.quadTo(P(beak_x + 2, beak_y + 7 + 9 * o), P(beak_x - 8, beak_y + 6))
    lo.closeSubpath()
    if o > 0.05:
        p.setBrush(QColor("#7A1F2B"))
        mouth = QPainterPath(P(beak_x - 7, beak_y + 1))
        mouth.lineTo(P(beak_x + 13, beak_y + 0.5 - 2 * o))
        mouth.lineTo(P(beak_x + 11, beak_y + 2 + 9 * o))
        mouth.closeSubpath()
        p.drawPath(mouth)
    p.setBrush(YELLOW_DEEP)
    p.drawPath(lo)
    p.setBrush(YELLOW)
    p.drawPath(up)
    p.restore()


def bird_pixmap(size: int, **kw) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    draw_bird(p, QRectF(0, 0, size, size), **kw)
    p.end()
    return pm


def app_icon() -> QIcon:
    icon = QIcon()
    for sz in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        pm = QPixmap(sz, sz)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(YELLOW)
        p.drawRoundedRect(QRectF(0, 0, sz, sz), sz * 0.28, sz * 0.28)
        draw_bird(p, QRectF(sz * 0.08, sz * 0.1, sz * 0.84, sz * 0.84))
        p.end()
        icon.addPixmap(pm)
    return icon


class Bird(QWidget):
    """The mascot: blinks now and then, bobs a little, and waves when clicked."""

    def __init__(self, size: int = 96, parent=None, alive: bool = True):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.blink = 0.0
        self.wing = 0.0
        self.beak = 0.0
        self.phase = random.random() * 6
        self._blink_t = -1.0
        self._wave_t = -1.0
        self.timer = QTimer(self, interval=33)
        self.timer.timeout.connect(self._tick)
        if alive:
            self.timer.start()
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, _e) -> None:
        self._wave_t = 0.0

    def hideEvent(self, e) -> None:
        self.timer.stop()
        super().hideEvent(e)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.timer.start()

    def _tick(self) -> None:
        dt = 0.033
        self.phase += dt
        if self._blink_t < 0 and random.random() < 0.012:
            self._blink_t = 0.0
        if self._blink_t >= 0:
            self._blink_t += dt
            self.blink = math.sin(min(1.0, self._blink_t / 0.16) * math.pi)
            if self._blink_t > 0.16:
                self._blink_t, self.blink = -1.0, 0.0
        if self._wave_t >= 0:
            self._wave_t += dt
            k = self._wave_t / 0.9
            self.wing = abs(math.sin(k * math.pi * 3)) * (1 - k)
            self.beak = 0.7 * math.sin(min(1.0, k * 2) * math.pi)
            if k >= 1:
                self._wave_t, self.wing, self.beak = -1.0, 0.0, 0.0
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        bob = math.sin(self.phase * 2.1) * self.height() * 0.015
        r = QRectF(0, bob, self.width(), self.height())
        draw_bird(p, r, beak=self.beak, blink=self.blink, wing=self.wing)
        p.end()


# --- line icons ---------------------------------------------------------------------------------------
def draw_icon(p: QPainter, name: str, r: QRectF, color: QColor, width: float = 1.7) -> None:
    """Simple line icons on a 24-unit grid, painted in code so they follow the theme colour."""
    s = r.width() / 24.0
    p.save()
    p.translate(r.x(), r.y())
    p.scale(s, s)
    pen = QPen(color, width / s if s else width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    if name == "home":
        path.moveTo(4, 11); path.lineTo(12, 4); path.lineTo(20, 11)
        path.moveTo(6, 9.5); path.lineTo(6, 20); path.lineTo(18, 20); path.lineTo(18, 9.5)
        path.moveTo(10, 20); path.lineTo(10, 14.5); path.lineTo(14, 14.5); path.lineTo(14, 20)
    elif name == "book":
        path.moveTo(5, 5); path.quadTo(5, 3.5, 6.5, 3.5); path.lineTo(19, 3.5); path.lineTo(19, 17)
        path.lineTo(6.5, 17); path.quadTo(5, 17, 5, 18.75); path.quadTo(5, 20.5, 6.5, 20.5); path.lineTo(19, 20.5)
        path.moveTo(5, 5); path.lineTo(5, 18.75)
        path.moveTo(9, 8); path.lineTo(15, 8)
    elif name == "style":
        path.addEllipse(QRectF(3.5, 3.5, 17, 17))
        p.drawPath(path)
        path = QPainterPath()
        p.setBrush(color)
        for cx, cy in ((8.5, 10), (12, 7.5), (15.5, 10)):
            p.drawEllipse(QPointF(cx, cy), 1.3, 1.3)
        p.setBrush(Qt.BrushStyle.NoBrush)
        path.moveTo(12, 20.5); path.quadTo(10, 16.5, 13.5, 15.5); path.quadTo(16, 15, 16.5, 17)
    elif name == "gear":
        for i in range(8):
            a = i * math.pi / 4
            path.moveTo(12 + 7 * math.cos(a), 12 + 7 * math.sin(a))
            path.lineTo(12 + 9.3 * math.cos(a), 12 + 9.3 * math.sin(a))
        path.addEllipse(QRectF(5, 5, 14, 14))
        path.addEllipse(QRectF(9.2, 9.2, 5.6, 5.6))
    elif name == "mic":
        path.addRoundedRect(QRectF(9, 3, 6, 11), 3, 3)
        path.moveTo(5.5, 11); path.quadTo(5.5, 17.5, 12, 17.5); path.quadTo(18.5, 17.5, 18.5, 11)
        path.moveTo(12, 17.5); path.lineTo(12, 21)
    elif name == "key":
        path.addEllipse(QRectF(3, 8, 8, 8))
        path.moveTo(11, 12); path.lineTo(21, 12); path.moveTo(17, 12); path.lineTo(17, 15.5)
        path.moveTo(20, 12); path.lineTo(20, 14.5)
    elif name == "shield":
        path.moveTo(12, 3); path.lineTo(19.5, 6); path.lineTo(19.5, 11.5)
        path.quadTo(19.5, 18, 12, 21); path.quadTo(4.5, 18, 4.5, 11.5); path.lineTo(4.5, 6); path.closeSubpath()
        path.moveTo(9, 12); path.lineTo(11.2, 14.2); path.lineTo(15.2, 10)
    elif name == "keyboard":
        path.addRoundedRect(QRectF(2.5, 6, 19, 12), 2.5, 2.5)
        for x in (6, 9.5, 13, 16.5):
            path.moveTo(x, 9.8); path.lineTo(x + 0.4, 9.8)
        path.moveTo(8, 14.3); path.lineTo(16, 14.3)
    elif name == "sliders":
        for y, x in ((7, 15), (12, 8), (17, 13)):
            path.moveTo(4, y); path.lineTo(20, y)
            path.addEllipse(QRectF(x - 2, y - 2, 4, 4))
    elif name == "copy":
        path.addRoundedRect(QRectF(8.5, 8.5, 11.5, 11.5), 2.5, 2.5)
        path.moveTo(15.5, 8.5); path.lineTo(15.5, 6); path.quadTo(15.5, 4, 13.5, 4); path.lineTo(6, 4)
        path.quadTo(4, 4, 4, 6); path.lineTo(4, 13.5); path.quadTo(4, 15.5, 6, 15.5); path.lineTo(8.5, 15.5)
    elif name == "redo":
        path.moveTo(19, 12); path.arcTo(QRectF(5, 5, 14, 14), 0, 280)
        path.moveTo(19, 6.5); path.lineTo(19, 12); path.lineTo(13.5, 12)
    elif name == "trash":
        path.moveTo(4.5, 7); path.lineTo(19.5, 7); path.moveTo(9.5, 7); path.lineTo(9.5, 4.5); path.lineTo(14.5, 4.5)
        path.lineTo(14.5, 7); path.moveTo(6.5, 7); path.lineTo(7.5, 20); path.lineTo(16.5, 20); path.lineTo(17.5, 7)
    elif name == "plus":
        path.moveTo(12, 5); path.lineTo(12, 19); path.moveTo(5, 12); path.lineTo(19, 12)
    elif name == "search":
        path.addEllipse(QRectF(4, 4, 12, 12)); path.moveTo(14.5, 14.5); path.lineTo(20, 20)
    elif name == "sparkle":
        path.moveTo(12, 3); path.quadTo(13, 11, 21, 12); path.quadTo(13, 13, 12, 21); path.quadTo(11, 13, 3, 12)
        path.quadTo(11, 11, 12, 3)
    elif name == "flame":
        path.moveTo(12, 21); path.quadTo(5, 20, 5.5, 13.5); path.quadTo(6, 9, 10, 6.5); path.quadTo(10, 10, 12.5, 11)
        path.quadTo(12, 6, 15, 3); path.quadTo(15.5, 8, 18, 11); path.quadTo(19.5, 20, 12, 21)
    elif name == "clock":
        path.addEllipse(QRectF(3.5, 3.5, 17, 17)); path.moveTo(12, 7.5); path.lineTo(12, 12); path.lineTo(15, 14)
    elif name == "bolt":
        path.moveTo(13, 2.5); path.lineTo(5.5, 13.5); path.lineTo(11.5, 13.5); path.lineTo(10.5, 21.5)
        path.lineTo(18.5, 10.5); path.lineTo(12.5, 10.5); path.closeSubpath()
    elif name == "words":
        path.moveTo(4, 7); path.lineTo(20, 7); path.moveTo(4, 12); path.lineTo(16, 12); path.moveTo(4, 17); path.lineTo(12, 17)
    elif name == "check":
        path.moveTo(5, 12.5); path.lineTo(10, 17.5); path.lineTo(19, 7)
    elif name == "chevron":
        path.moveTo(9, 5); path.lineTo(16, 12); path.lineTo(9, 19)
    elif name == "edit":
        path.moveTo(4, 20); path.lineTo(5, 15.5); path.lineTo(15.5, 5); path.lineTo(19, 8.5); path.lineTo(8.5, 19)
        path.closeSubpath()
    elif name == "close":
        path.moveTo(6, 6); path.lineTo(18, 18); path.moveTo(18, 6); path.lineTo(6, 18)
    p.drawPath(path)
    p.restore()


def icon_pixmap(name: str, size: int, color: QColor, width: float = 1.7, dpr: float = 2.0) -> QPixmap:
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    draw_icon(p, name, QRectF(0, 0, size, size), color, width)
    p.end()
    return pm


def make_icon(name: str, color: QColor, size: int = 18) -> QIcon:
    return QIcon(icon_pixmap(name, size, color))


# --- toggle -----------------------------------------------------------------------------------------
class Toggle(QAbstractButton):
    """A round switch: ink track with a sunny knob when on."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(46, 26)
        self._pos = 0.0
        self.anim = QPropertyAnimation(self, b"knob", self)
        self.anim.setDuration(170)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def _animate(self, on: bool) -> None:
        self.anim.stop()
        self.anim.setStartValue(self._pos)
        self.anim.setEndValue(1.0 if on else 0.0)
        self.anim.start()

    def setChecked(self, on: bool) -> None:  # noqa: N802 (Qt name)
        super().setChecked(on)
        self.anim.stop()
        self._pos = 1.0 if on else 0.0
        self.update()

    def get_knob(self) -> float:
        return self._pos

    def set_knob(self, v: float) -> None:
        self._pos = v
        self.update()

    knob = Property(float, get_knob, set_knob)  # never "pos": that's QWidget's own position property

    def sizeHint(self) -> QSize:
        return QSize(46, 26)

    def paintEvent(self, _e) -> None:
        t = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1, 1, self.width() - 2, self.height() - 2)
        off = QColor("#DCD8D1") if t.light else QColor("#3A3742")
        on = QColor("#1D1B21") if t.light else QColor(YELLOW)
        k = self._pos
        track = QColor(int(off.red() + (on.red() - off.red()) * k), int(off.green() + (on.green() - off.green()) * k),
                       int(off.blue() + (on.blue() - off.blue()) * k))
        if not self.isEnabled():
            track.setAlphaF(0.4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = r.height() - 6
        x = r.left() + 3 + (r.width() - d - 6) * k
        p.setBrush(QColor(0, 0, 0, 40))
        p.drawEllipse(QRectF(x, r.top() + 4, d, d))
        knob = QColor(YELLOW) if (t.light and k > 0.5) else (QColor("#1D1B21") if (not t.light and k > 0.5) else QColor("#FFFFFF"))
        p.setBrush(knob)
        p.drawEllipse(QRectF(x, r.top() + 3, d, d))
        p.end()


# --- keycaps ------------------------------------------------------------------------------------------
class KeyCaps(QAbstractButton):
    """Draws a chord as little keyboard keys. Clickable when used as a shortcut recorder."""

    def __init__(self, keys: str = "", parent=None, small: bool = False, on_dark: bool = False):
        super().__init__(parent)
        self.small = small
        self.on_dark = on_dark
        self.waiting = False
        self.set_keys(keys)

    def set_keys(self, text: str) -> None:
        self.keys = [k for k in (text or "").split("+") if k]
        self.waiting = False
        self.updateGeometry()
        self.update()

    def set_waiting(self) -> None:
        self.waiting = True
        self.updateGeometry()
        self.update()

    def _font(self) -> QFont:
        return ui_font(11 if self.small else 13, QFont.Weight.DemiBold)

    def _caps(self) -> list[str]:
        return ["Press your keys..."] if self.waiting else (self.keys or ["Not set"])

    def sizeHint(self) -> QSize:
        fm = QFontMetricsF(self._font())
        pad, gap, h = (7, 4, 24) if self.small else (11, 6, 32)
        w = sum(max(h, fm.horizontalAdvance(k) + 2 * pad) for k in self._caps()) + gap * (len(self._caps()) - 1)
        return QSize(int(w) + 2, h + 3)

    def paintEvent(self, _e) -> None:
        t = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        f = self._font()
        p.setFont(f)
        fm = QFontMetricsF(f)
        pad, gap, h = (7, 4, 24) if self.small else (11, 6, 32)
        x = 1.0
        hover = self.underMouse() and self.isCheckable() is False and self.receivers(b"2clicked()") > 0
        for k in self._caps():
            w = max(h, fm.horizontalAdvance(k) + 2 * pad)
            r = QRectF(x, 0.5, w, h)
            if self.on_dark:
                face, edge, txt = QColor("#2C2933"), QColor("#121116"), QColor("#F6F3EE")
            elif self.waiting:
                face, edge, txt = QColor(YELLOW), QColor(YELLOW_DEEP), QColor("#1D1B21")
            else:
                face = QColor("#FFFFFF") if t.light else QColor("#2C2A33")
                edge = QColor("#D9D5CD") if t.light else QColor("#121116")
                txt = t.ink
            if hover and not self.waiting:
                face = face.darker(104)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(edge)
            p.drawRoundedRect(r.adjusted(0, 2.5, 0, 2.5), 8, 8)
            p.setBrush(face)
            p.setPen(QPen(edge, 1))
            p.drawRoundedRect(r, 8, 8)
            p.setPen(txt)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, k)
            x += w + gap
        p.end()

    def enterEvent(self, e) -> None:
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self.update()
        super().leaveEvent(e)


# --- layout helpers -----------------------------------------------------------------------------------
def label(text: str, obj: str = "", wrap: bool = False) -> QLabel:
    lb = QLabel(text)
    if obj:
        lb.setObjectName(obj)
    lb.setWordWrap(wrap)
    if wrap:
        lb.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return lb


def rule() -> QFrame:
    f = QFrame()
    f.setObjectName("rule")
    return f


class Card(QFrame):
    """A white rounded card that stacks rows with hairlines between them."""

    def __init__(self, parent=None, pad: int = 6):
        super().__init__(parent)
        self.setObjectName("card")
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(20, pad, 20, pad)
        self.v.setSpacing(0)
        self._rows = 0

    def add(self, w: QWidget) -> QWidget:
        if self._rows:
            self.v.addWidget(rule())
        self.v.addWidget(w)
        self._rows += 1
        return w


class SettingRow(QWidget):
    """Title and helper text on the left, the control on the right."""

    def __init__(self, title: str, desc: str = "", control: QWidget | None = None, icon: str = "", parent=None):
        super().__init__(parent)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 14, 0, 14)
        h.setSpacing(14)
        if icon:
            ic = QLabel()
            ic.setPixmap(icon_pixmap(icon, 20, theme.tokens().ink2))
            ic.setFixedWidth(22)
            ic.setAlignment(Qt.AlignmentFlag.AlignTop)
            h.addWidget(ic)
        txt = QVBoxLayout()
        txt.setSpacing(3)
        self.title = label(title, "h3")
        txt.addWidget(self.title)
        self.desc = label(desc, "small", wrap=True)
        if desc:
            txt.addWidget(self.desc)
        h.addLayout(txt, 1)
        if control is not None:
            h.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self.control = control


class Segmented(QWidget):
    """A row of options in a soft track; the chosen one is a white pill."""
    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], parent=None, small: bool = False):
        super().__init__(parent)
        self.options = options
        self.value = options[0][0] if options else ""
        self.small = small
        self.hover = -1
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rects: list[QRectF] = []

    def _font(self) -> QFont:
        return ui_font(12 if self.small else 13, QFont.Weight.DemiBold)

    def sizeHint(self) -> QSize:
        fm = QFontMetricsF(self._font())
        pad = 12 if self.small else 16
        w = sum(fm.horizontalAdvance(lbl) + 2 * pad for _, lbl in self.options) + 8
        return QSize(int(w), 32 if self.small else 38)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def set_value(self, v: str) -> None:
        self.value = v
        self.update()

    def paintEvent(self, _e) -> None:
        t = theme.tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        f = self._font()
        p.setFont(f)
        fm = QFontMetricsF(f)
        pad = 12 if self.small else 16
        r = QRectF(0, 0, self.sizeHint().width(), self.height())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(t.field)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        x = 4.0
        self._rects = []
        for i, (val, lbl) in enumerate(self.options):
            w = fm.horizontalAdvance(lbl) + 2 * pad
            rr = QRectF(x, 4, w, r.height() - 8)
            self._rects.append(rr)
            if val == self.value:
                p.setBrush(QColor(0, 0, 0, 22))
                p.drawRoundedRect(rr.adjusted(0, 1.5, 0, 1.5), rr.height() / 2, rr.height() / 2)
                p.setBrush(t.card if t.light else QColor("#3A3742"))
                p.drawRoundedRect(rr, rr.height() / 2, rr.height() / 2)
                p.setPen(t.ink)
            else:
                p.setPen(t.ink if i == self.hover else t.ink2)
            p.drawText(rr, Qt.AlignmentFlag.AlignCenter, lbl)
            p.setPen(Qt.PenStyle.NoPen)
            x += w
        p.end()

    def mouseMoveEvent(self, e) -> None:
        hit = next((i for i, rr in enumerate(self._rects) if rr.contains(e.position())), -1)
        if hit != self.hover:
            self.hover = hit
            self.update()

    def leaveEvent(self, _e) -> None:
        self.hover = -1
        self.update()

    def mousePressEvent(self, e) -> None:
        hit = next((i for i, rr in enumerate(self._rects) if rr.contains(e.position())), -1)
        if hit >= 0 and self.options[hit][0] != self.value:
            self.value = self.options[hit][0]
            self.update()
            self.changed.emit(self.value)


class StatTile(QFrame):
    """A big friendly number with an icon and a caption."""

    def __init__(self, icon: str, caption: str, tint: QColor, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.tint = tint
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(2)
        top = QHBoxLayout()
        badge = QLabel()
        badge.setFixedSize(34, 34)
        pm = QPixmap(68, 68)
        pm.setDevicePixelRatio(2.0)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = QColor(tint)
        bg.setAlphaF(0.22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(0, 0, 34, 34), 11, 11)
        draw_icon(p, icon, QRectF(7, 7, 20, 20), tint.darker(135) if theme.is_light() else tint, 1.9)
        p.end()
        badge.setPixmap(pm)
        top.addWidget(badge)
        top.addStretch(1)
        v.addLayout(top)
        v.addSpacing(8)
        self.value = QLabel("0")
        self.value.setFont(display_font(30))
        v.addWidget(self.value)
        self.caption = label(caption, "small")
        v.addWidget(self.caption)

    def set(self, value: str, caption: str | None = None) -> None:
        self.value.setText(value)
        if caption is not None:
            self.caption.setText(caption)


def icon_button(name: str, tip: str, size: int = 32) -> QPushButton:
    b = QPushButton()
    b.setObjectName("ghost")
    b.setToolTip(tip)
    b.setIcon(make_icon(name, theme.tokens().ink2, 18))
    b.setIconSize(QSize(18, 18))
    b.setFixedSize(size, size)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


def chip(text: str, color: QColor | None = None) -> QLabel:
    lb = QLabel()
    lb.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    set_chip(lb, text, color)
    return lb


def set_chip(lb: QLabel, text: str, color: QColor | None = None) -> None:
    """Restyle a chip in place (swapping widgets in a live layout leaves ghosts until Qt deletes them)."""
    t = theme.tokens()
    c = color or t.ink2
    bg = QColor(c)
    bg.setAlphaF(0.14)
    fg = c.darker(140) if t.light and color is not None else c
    lb.setText(text)
    lb.setStyleSheet(f"background: {theme.rgba(bg)}; color: {fg.name()}; border-radius: 9px; padding: 2px 9px;"
                     f" font-size: 11.5px; font-weight: 600;")
    lb.adjustSize()


__all__ = ["Bird", "Card", "KeyCaps", "Segmented", "SettingRow", "StatTile", "Toggle", "app_icon", "bird_pixmap",
           "chip", "set_chip", "draw_bird", "draw_icon", "icon_button", "icon_pixmap", "label", "make_icon", "rule",
           "CORAL", "MINT", "YELLOW", "INK"]
