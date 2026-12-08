"""The pill: a dark capsule with Myna's head that talks along with you. It never takes focus, never shows in
Alt+Tab, and stays out of screen shares. Between dictations it can shrink to a tiny idle bar you can click."""
from __future__ import annotations

import logging
import math
import random
import time
from collections import deque

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from .. import win32 as w
from .theme import MINT, YELLOW, tokens, ui_font
from .widgets import draw_bird

log = logging.getLogger("myna.pill")

H, R, M = 46.0, 23.0, 18.0           # capsule height, radius, shadow margin
HEAD = 38.0                          # the bird, at the left end of the capsule
BARS, BAR_W, BAR_GAP = 9, 3.5, 3.0
BARS_W = BARS * BAR_W + (BARS - 1) * BAR_GAP
DOTS_W = 3 * 7 + 2 * 5
PAD = 16.0
IDLE_W, IDLE_H = 54.0, 10.0
HOLD = {"done": 1.4, "copied": 3.0, "error": 4.5, "cancelled": 0.9, "info": 3.0}
LIVE = ("warming", "listening", "handsfree", "working")


def screen_for_origin(screens, monitor: str, primary):
    """The screen whose top-left is the monitor's "left,top" (context.capture_foreground), else the nearest one."""
    try:
        x, y = (int(v) for v in str(monitor).split(","))
    except ValueError:
        return primary
    best = min(screens or [], key=lambda sc: abs(sc.geometry().x() - x) + abs(sc.geometry().y() - y), default=None)
    return best or primary


class Pill(QWidget):
    clicked = Signal(str)
    painted = Signal(float)

    def __init__(self, settings):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
        super().__init__(None, flags)
        self.s = settings
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setWindowTitle("Myna")
        self.t = tokens()
        self.f_label = ui_font(14, QFont.Weight.DemiBold)
        self.f_soft = ui_font(13, QFont.Weight.Normal)
        self.f_small = ui_font(12, QFont.Weight.DemiBold, tabular=True)
        self.f_key = ui_font(11, QFont.Weight.Bold)
        self.state = "hidden"
        self.leaving = False
        self.mode = "dictate"
        self.badge = ""
        self.label = ""
        self.hint = ""
        self.keys_text = "Ctrl+Win"
        self.elapsed = -1
        self.buttons: list[tuple[str, str]] = []
        self.btn_rects: dict[str, QRectF] = {}
        self.hover = ""
        self.hovered = False
        self.from_bar = False
        self.levels = deque([0.0] * BARS, maxlen=BARS)
        self.smooth = 0.0
        self.level_fn = None
        self.cap_w = IDLE_W
        self.target_w = IDLE_W
        self.cap_h = H
        self.target_h = H
        self.opacity = 0.0
        self.target_opacity = 0.0
        self.scale = 0.96
        self.phase = 0.0
        self.collapse = 0.0           # 0 = live bars, 1 = thinking dots
        self.check = 0.0              # check-mark draw progress
        self.blink = 0.0
        self._blink_t = -1.0
        self.hold_until = 0.0
        self.idle_on = bool(self.s.get("ui.show_bar", True))
        self.snooze_until = 0.0
        self._last = time.perf_counter()
        self._last_push = 0.0
        self._paint_pending = False
        self._interactive = False
        self.capture_hidden = None
        self.anim = w.animations_enabled()
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.idle_timer = QTimer(self, interval=1500)
        self.idle_timer.timeout.connect(self._idle_check)
        self.resize(int(IDLE_W + 2 * M), int(H + 2 * M))
        self.winId()  # create the native window now so the first show is instant
        self._native_setup()
        self.idle_timer.start()
        QTimer.singleShot(800, self._idle_check)

    # --- native window --------------------------------------------------------------------
    def _native_setup(self) -> None:
        hwnd = int(self.winId())
        w.set_exstyle(hwnd, add=w.WS_EX_NOACTIVATE | w.WS_EX_TOOLWINDOW | w.WS_EX_TOPMOST | w.WS_EX_TRANSPARENT)
        if self.s.get("ui.hide_from_capture", True):
            self.capture_hidden = w.exclude_from_capture(hwnd, True)
            if not self.capture_hidden:
                log.warning("pill could not be excluded from screen capture")

    def set_hide_from_capture(self, on: bool) -> None:
        self.capture_hidden = w.exclude_from_capture(int(self.winId()), on)

    def _set_interactive(self, on: bool) -> None:
        if on == self._interactive:
            return
        self._interactive = on
        hwnd = int(self.winId())
        if on:
            w.set_exstyle(hwnd, remove=w.WS_EX_TRANSPARENT)
        else:
            w.set_exstyle(hwnd, add=w.WS_EX_TRANSPARENT)
            self.hovered = False
            self.hover = ""
            self.unsetCursor()

    # --- the idle bar -----------------------------------------------------------------------
    def set_idle_bar(self, on: bool) -> None:
        self.idle_on = bool(on)
        self._idle_check()

    def set_keys(self, text: str) -> None:
        self.keys_text = text or "Ctrl+Win"

    def snooze(self, seconds: float = 3600) -> None:
        self.snooze_until = time.time() + seconds
        self._idle_check()

    def _idle_wanted(self) -> bool:
        if not self.idle_on or time.time() < self.snooze_until:
            return False
        try:
            return not w.foreground_fullscreen()
        except Exception:
            return True

    def _idle_check(self) -> None:
        wanted = self._idle_wanted()
        if self.state == "idle" and not wanted and not self.hovered:
            self.target_opacity = 0.0
            self.leaving = True
            self._set_interactive(False)
            if not self.timer.isActive():
                self.timer.start()
        elif self.state == "hidden" and wanted:
            self._go_idle()
        elif self.state == "idle" and wanted and not self.hovered and self.isVisible():
            self._follow_focus()

    def _go_idle(self) -> None:
        self.t = tokens()
        was_hidden = self.state == "hidden" or not self.isVisible()
        self.state = "idle"
        self.leaving = False
        self.label, self.buttons, self.hint, self.elapsed, self.badge = "", [], "", -1, ""
        self.mode = "dictate"
        self.from_bar = False
        self.hovered = self.underMouse()
        self.target_w, self.target_h = self._idle_size()
        if was_hidden:
            self.cap_w, self.cap_h = self.target_w, self.target_h
            self.opacity = 0.0 if self.anim else 1.0
            self.scale = 1.0
            self._place(self._focus_monitor())
            self.show()
            w.keep_topmost(int(self.winId()))
        self.target_opacity = 1.0
        self._set_interactive(True)
        self._last = time.perf_counter()
        if not self.timer.isActive():
            self.timer.start()

    def _idle_size(self) -> tuple[float, float]:
        if not self.hovered:
            return IDLE_W, IDLE_H
        return 8 + HEAD + 12 + self._idle_text_w() + PAD, H

    def _idle_text_w(self) -> float:
        fm_l, fm_s, fm_k = (QFontMetricsF(f) for f in (self.f_label, self.f_soft, self.f_key))
        keys = [k for k in self.keys_text.split("+") if k]
        return (fm_l.horizontalAdvance("Click to talk") + fm_s.horizontalAdvance("  or hold  ")
                + sum(fm_k.horizontalAdvance(k) + 14 for k in keys) + 4 * (len(keys) - 1))

    # --- public state API -----------------------------------------------------------------
    def warming(self, mode: str, monitor: str, badge: str = "", from_bar: bool = False) -> None:
        self.mode, self.badge, self.label, self.hint, self.elapsed, self.buttons = mode, badge, "", "", -1, []
        self.from_bar = from_bar
        self.collapse, self.check = 0.0, 0.0
        self.levels = deque([0.0] * BARS, maxlen=BARS)
        self._enter("warming", "" if from_bar else monitor)  # a click on the bar keeps the pill where you clicked

    def listening(self) -> None:
        if self.state in ("warming", "listening", "handsfree"):
            self.state = "handsfree" if self.state == "handsfree" else "listening"
            self._retarget()

    def handsfree(self, hint: str = "") -> None:
        if self.state in ("warming", "listening"):
            self.state = "handsfree"
            self.hint = "Click to finish" if self.from_bar else hint
            self.buttons = [("stop", "")]
            self._set_interactive(True)
            self._retarget()

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.update()

    def set_elapsed(self, seconds: int) -> None:
        if seconds != self.elapsed and self.state in ("listening", "handsfree"):
            self.elapsed = seconds
            self._retarget()

    def working(self, label: str = "Writing") -> None:
        if self.state == "hidden":
            return
        self.label, self.hint, self.elapsed, self.buttons = label + "…", "", -1, []
        if self.state == "idle":
            self._enter("working", "")
            return
        self._set_interactive(False)
        self.state = "working"
        self._retarget()

    def done(self, text: str) -> None:
        self._flash("done", self._snippet(text))

    def copied(self, msg: str = "Copied, press Ctrl+V") -> None:
        self._flash("copied", msg)

    def error(self, msg: str, fix: tuple[str, str] | None = None) -> None:
        self._flash("error", msg, [fix] if fix else None, hold=8.0 if fix else None)

    def info(self, msg: str) -> None:
        self._flash("info", msg)

    def cancelled(self) -> None:
        self._flash("cancelled", "Cancelled")

    def offer(self, msg: str, buttons: list[tuple[str, str]], monitor: str = "") -> None:
        self.mode, self.badge = "dictate", ""
        self.label, self.buttons = msg, buttons
        self.hold_until = 0.0
        self._enter("offer", monitor)
        self._set_interactive(True)

    def hide_now(self) -> None:
        if self.state in ("hidden", "idle"):
            return
        if self._idle_wanted():
            self._go_idle()
            return
        self.target_opacity = 0.0
        self._set_interactive(False)
        self.leaving = True
        if not self.anim or not self.isVisible():
            self._finish_hide()

    def fade(self) -> None:
        self.hide_now()

    @property
    def busy(self) -> bool:
        return not self.leaving and (self.state in LIVE or self.state == "offer")

    @property
    def active(self) -> bool:
        """On screen for a reason other than the idle bar."""
        return self.isVisible() and self.state not in ("hidden", "idle")

    # --- internals ---------------------------------------------------------------------------
    @staticmethod
    def _snippet(text: str) -> str:
        one = " ".join((text or "").split())
        return one if len(one) <= 44 else one[:42].rstrip() + "…"

    def _flash(self, state: str, msg: str, buttons=None, hold: float | None = None) -> None:
        was_hidden = self.state in ("hidden", "idle")
        self.label, self.buttons, self.hint, self.elapsed = msg, buttons or [], "", -1
        self.check = 0.0
        self.hold_until = time.perf_counter() + (hold or HOLD.get(state, 2.0))
        if was_hidden:
            self._enter(state, "")
        else:
            self.state = state
            self.leaving = False
            self.target_opacity = 1.0
            if not self.timer.isActive():
                self.timer.start()
            self._retarget()
        self._set_interactive(bool(self.buttons))

    def _enter(self, state: str, monitor: str) -> None:
        self.t = tokens()
        from_idle = self.state == "idle" and self.isVisible() and self.opacity > 0.01
        self.state = state
        self.leaving = False
        self.target_w, self.target_h = self._width_for(), H
        if from_idle:
            sc = self._screen_for(monitor) if monitor else None
            if sc is not None and sc is not self.screen():
                self.cap_w, self.cap_h = self.target_w, self.target_h
                self._place(monitor)
        elif not self.isVisible() or self.opacity <= 0.01:
            self.cap_w, self.cap_h = self.target_w, self.target_h
            self.opacity = 0.0 if self.anim else 1.0
            self.scale = 0.96 if self.anim else 1.0
            self._place(monitor)
            self.show()
            w.keep_topmost(int(self.winId()))
        if not self.buttons:
            self._set_interactive(False)
        self._paint_pending = True
        self.target_opacity = 1.0
        self._last = time.perf_counter()
        if not self.timer.isActive():
            self.timer.start()
        self.update()

    def _retarget(self) -> None:
        if self.state == "idle":
            self.target_w, self.target_h = self._idle_size()
        else:
            self.target_w, self.target_h = self._width_for(), H
        if not self.anim:
            self.cap_w, self.cap_h = self.target_w, self.target_h
        if not self.timer.isActive():
            self.timer.start()
        self._fit()
        self.update()

    def _screen_for(self, monitor: str):
        return screen_for_origin(QGuiApplication.screens(), monitor, QGuiApplication.primaryScreen())

    def _focus_monitor(self) -> str:
        """The monitor of the window you're working in, or "" when that is this pill itself."""
        try:
            hwnd = w.user32.GetForegroundWindow()
            if not hwnd or int(hwnd) == int(self.winId()):
                return ""
            return w.monitor_origin(hwnd)
        except Exception:
            return ""

    def _follow_focus(self) -> None:
        """Between dictations the idle bar moves to the monitor you're working on."""
        key = self._focus_monitor()
        if key and self._screen_for(key) is not self.screen():
            self._place(key)

    def _place(self, monitor: str) -> None:
        sc = self._screen_for(monitor) if monitor else (self.screen() or QGuiApplication.primaryScreen())
        if sc is not None and sc is not self.screen():
            self.setScreen(sc)
        self._fit(sc)

    def _top(self) -> bool:
        return self.s.get("ui.position", "bottom") == "top"

    def _fit(self, sc=None) -> None:
        sc = sc or self.screen() or QGuiApplication.primaryScreen()
        ww = int(math.ceil(max(self.cap_w, self.target_w) + 2 * M))
        hh = int(H + 2 * M)
        ag = sc.availableGeometry()
        margin = float(self.s.get("ui.margin_px", 24)) * (0.5 if self.state == "idle" else 1.0)
        x = ag.x() + (ag.width() - ww) / 2
        y = ag.y() + margin - M if self._top() else ag.y() + ag.height() - margin - H - M
        if self.width() != ww or self.height() != hh:
            self.resize(ww, hh)
        if self.x() != int(x) or self.y() != int(y):
            self.move(int(x), int(y))

    def _text_w(self, text: str, font) -> float:
        return QFontMetricsF(font).horizontalAdvance(text)

    def _btn_w(self, bid: str, txt: str) -> float:
        return 30.0 if bid == "stop" else self._text_w(txt, self.f_small) + 24

    def _width_for(self) -> float:
        st = self.state
        lead = 8 + HEAD + 12
        if st in ("warming", "listening", "handsfree"):
            wdt = lead + BARS_W + PAD
            if self.badge:
                wdt += 10 + self._text_w(self.badge, self.f_small) + 14 - 6
            if st == "handsfree":
                if self.elapsed >= 10:
                    wdt += 10 + self._text_w(self._clock(), self.f_small)
                if self.hint:
                    wdt += 12 + self._text_w(self.hint, self.f_soft)
                wdt += 12 + 30 - 8
            return max(lead + BARS_W + PAD, wdt)
        if st == "working":
            return lead + DOTS_W + 12 + self._text_w(self.label, self.f_label) + PAD + 4
        btns = sum(10 + self._btn_w(b, t) for b, t in self.buttons)
        return min(660.0, lead + min(440.0, self._text_w(self.label, self.f_label)) + btns + PAD + 6)

    def _clock(self) -> str:
        s = max(0, self.elapsed)
        return f"{s // 60}:{s % 60:02d}"

    def _finish_hide(self) -> None:
        self.timer.stop()
        self.hide()
        self.state = "hidden"
        self.leaving = False
        self.opacity = 0.0
        self.hovered = False
        self._set_interactive(False)

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(0.05, now - self._last)
        self._last = now
        self.phase += dt
        if self.anim:
            k = 1 - math.exp(-dt / 0.045)
            self.cap_w += (self.target_w - self.cap_w) * k
            self.cap_h += (self.target_h - self.cap_h) * k
            if abs(self.target_w - self.cap_w) < 0.3:
                self.cap_w = self.target_w
            if abs(self.target_h - self.cap_h) < 0.3:
                self.cap_h = self.target_h
            if self.target_opacity > self.opacity:
                self.opacity = min(1.0, self.opacity + dt / 0.12)
                self.scale = 0.96 + 0.04 * self.opacity
            elif self.target_opacity < self.opacity:
                self.opacity = max(0.0, self.opacity - dt / 0.18)
        else:
            self.cap_w, self.cap_h, self.opacity, self.scale = self.target_w, self.target_h, self.target_opacity, 1.0
        if self.state in ("warming", "listening", "handsfree") and self.level_fn is not None:
            lv = float(self.level_fn() or 0.0)
            self.smooth = lv if lv > self.smooth else self.smooth * 0.88 + lv * 0.12
            if now - self._last_push > 0.05:
                self.levels.append(self.smooth)
                self._last_push = now
        else:
            self.smooth *= 0.8
        # an occasional blink keeps the bird alive
        if self._blink_t < 0 and random.random() < dt * 0.35:
            self._blink_t = 0.0
        if self._blink_t >= 0:
            self._blink_t += dt
            self.blink = math.sin(min(1.0, self._blink_t / 0.16) * math.pi)
            if self._blink_t > 0.16:
                self._blink_t, self.blink = -1.0, 0.0
        target_collapse = 1.0 if self.state == "working" else 0.0
        self.collapse += (target_collapse - self.collapse) * (1 - math.exp(-dt / 0.06))
        if self.state == "done":
            self.check = min(1.0, self.check + dt / 0.25)
        if self.hold_until and now > self.hold_until and self.state in HOLD and not self.leaving and not self.hovered:
            self.hold_until = 0.0
            self.hide_now()
        if self.leaving and self.opacity <= 0.0:
            self._finish_hide()
            return
        if abs(self.target_w - self.cap_w) > 0.3 or self.width() < self.cap_w + 2 * M - 1:
            self._fit()
        elif self.width() > math.ceil(self.cap_w + 2 * M) + 1 and abs(self.target_w - self.cap_w) < 0.3:
            self._fit()
        self.update()
        # the resting idle bar needs no frames
        if (self.state == "idle" and not self.hovered and self.cap_w == self.target_w and self.cap_h == self.target_h
                and self.opacity == self.target_opacity and self._blink_t < 0):
            self.timer.stop()

    # --- painting ---------------------------------------------------------------------------
    def _capsule(self) -> QRectF:
        cx = self.width() / 2
        y = M if self._top() else M + H - self.cap_h
        return QRectF(cx - self.cap_w / 2, y, self.cap_w, self.cap_h)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        t = self.t
        if self.state == "idle" and self._interactive:
            # an almost invisible hit area, so the little bar is easy to find with the mouse
            p.fillRect(QRectF(0, M + (0 if self._top() else H - 30), self.width(), 30), QColor(0, 0, 0, 1))
        rect = self._capsule()
        cx, cy = rect.center().x(), rect.center().y()
        p.setOpacity(self.opacity)
        p.translate(cx, cy)
        p.scale(self.scale, self.scale)
        p.translate(-cx, -cy)
        rad = rect.height() / 2
        p.setPen(Qt.PenStyle.NoPen)
        steps = 7 if rect.height() > 24 else 3
        for i in range(steps, 0, -1):
            g = i * 1.9
            a = int(18 * (1 - i / (steps + 1.0)) ** 1.6)
            p.setBrush(QColor(0, 0, 0, a))
            p.drawRoundedRect(rect.adjusted(-g, -g + 3.5, g, g + 3.5), rad + g, rad + g)
        p.setBrush(t.surface)
        p.drawRoundedRect(rect, rad, rad)
        dpr = self.devicePixelRatioF() or 1.0
        pen = QPen(t.hairline)
        pen.setWidthF(1.0 / dpr)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        inset = 0.5 / dpr
        p.drawRoundedRect(rect.adjusted(inset, inset, -inset, -inset), rad - inset, rad - inset)
        p.setClipRect(rect)
        if self.state == "idle":
            self._idle(p, rect)
        else:
            self._content(p, rect)
        p.end()
        if self._paint_pending:
            self._paint_pending = False
            self.painted.emit(time.perf_counter())

    def _accent(self) -> QColor:
        return QColor(self.t.command if self.mode == "command" else self.t.dictate)

    def _head(self, p: QPainter, r: QRectF, beak: float = 0.0, look: float = 0.0, blink: float | None = None,
              wing: float = 0.0) -> None:
        size = min(HEAD + 4, r.height() - 2)
        hr = QRectF(r.left() + 6, r.center().y() - size / 2 - 1, size, size)
        draw_bird(p, hr, beak=beak, blink=self.blink if blink is None else blink, look=look, wing=wing)

    def _idle(self, p: QPainter, r: QRectF) -> None:
        k = max(0.0, min(1.0, (r.height() - IDLE_H) / (H - IDLE_H)))
        if k < 0.35:
            p.setPen(Qt.PenStyle.NoPen)
            c = QColor(255, 255, 255, int(110 * (1 - k / 0.35)))
            p.setBrush(c)
            n = 5
            for i in range(n):
                x = r.center().x() + (i - (n - 1) / 2) * 7
                p.drawEllipse(QPointF(x, r.center().y()), 1.4, 1.4)
            return
        p.setOpacity(self.opacity * min(1.0, (k - 0.35) / 0.5))
        self._head(p, r, look=0.4)
        x = r.left() + 8 + HEAD + 12
        cy = r.center().y()
        p.setPen(self.t.text)
        p.setFont(self.f_label)
        p.drawText(QRectF(x, r.top(), 200, r.height()), Qt.AlignmentFlag.AlignVCenter, "Click to talk")
        x += self._text_w("Click to talk", self.f_label)
        p.setPen(self.t.text2)
        p.setFont(self.f_soft)
        p.drawText(QRectF(x, r.top(), 200, r.height()), Qt.AlignmentFlag.AlignVCenter, "  or hold  ")
        x += self._text_w("  or hold  ", self.f_soft)
        self._keys(p, x, cy, self.keys_text)

    def _keys(self, p: QPainter, x: float, cy: float, text: str) -> float:
        p.setFont(self.f_key)
        for k in [k for k in text.split("+") if k]:
            kw = self._text_w(k, self.f_key) + 14
            kr = QRectF(x, cy - 11, kw, 21)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 30))
            p.drawRoundedRect(kr.adjusted(0, 1.5, 0, 1.5), 6, 6)
            p.setBrush(QColor(255, 255, 255, 22))
            p.drawRoundedRect(kr, 6, 6)
            p.setPen(self.t.text)
            p.drawText(kr, Qt.AlignmentFlag.AlignCenter, k)
            x += kw + 4
        return x

    def _content(self, p: QPainter, r: QRectF) -> None:
        st, t = self.state, self.t
        cy = r.center().y()
        x = r.left() + 8 + HEAD + 12
        self.btn_rects = {}
        if st in ("warming", "listening", "handsfree", "working"):
            if st == "working":
                self._head(p, r, look=math.sin(self.phase * 1.7) * 0.8,
                           wing=max(0.0, math.sin(self.phase * 11)) * 0.6)
                self._dots(p, x, cy)
                x += DOTS_W + 12
                p.setPen(t.text2)
                p.setFont(self.f_label)
                p.drawText(QRectF(x, r.top(), r.right() - x - PAD + 4, r.height()), Qt.AlignmentFlag.AlignVCenter,
                           self.label)
                return
            beak = 0.0 if st == "warming" else min(1.0, math.sqrt(max(0.0, self.smooth)) * 1.5)
            self._head(p, r, beak=beak)
            self._bars(p, x, cy)
            x += BARS_W
            if self.badge:
                x += 10
                bw = self._text_w(self.badge, self.f_small) + 14
                br = QRectF(x, cy - 10, bw, 20)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(t.button)
                p.drawRoundedRect(br, 10, 10)
                p.setPen(t.text)
                p.setFont(self.f_small)
                p.drawText(br, Qt.AlignmentFlag.AlignCenter, self.badge)
                x += bw
            if st == "handsfree":
                if self.elapsed >= 10:
                    x += 10
                    clock = self._clock()
                    p.setPen(t.text2)
                    p.setFont(self.f_small)
                    p.drawText(QRectF(x, r.top(), 60, r.height()), Qt.AlignmentFlag.AlignVCenter, clock)
                    x += self._text_w(clock, self.f_small)
                if self.hint:
                    x += 12
                    p.setPen(t.text2)
                    p.setFont(self.f_soft)
                    p.drawText(QRectF(x, r.top(), 220, r.height()), Qt.AlignmentFlag.AlignVCenter, self.hint)
                br = QRectF(r.right() - 8 - 30, cy - 15, 30, 30)
                self.btn_rects["stop"] = br
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(t.button_hover if self.hover == "stop" else t.button)
                p.drawEllipse(br)
                p.setBrush(self._accent())
                p.drawRoundedRect(QRectF(br.center().x() - 5, br.center().y() - 5, 10, 10), 2.5, 2.5)
            return
        # message states: done copied error info cancelled offer
        hc = QRectF(r.left() + 6 + 3, cy - (HEAD - 6) / 2, HEAD - 6, HEAD - 6)
        if st == "done":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(MINT))
            p.drawEllipse(hc)
            self._check(p, hc)
        elif st == "error":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(t.error)
            p.drawEllipse(hc)
            p.setPen(QPen(QColor("#FFFFFF"), 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(hc.center().x(), hc.top() + 7), QPointF(hc.center().x(), hc.center().y() + 2))
            p.drawPoint(QPointF(hc.center().x(), hc.bottom() - 7.5))
        else:
            self._head(p, r, blink=1.0 if st == "cancelled" else None, look=0.3)
        btn_total = sum(10 + self._btn_w(b, txt) for b, txt in self.buttons)
        avail = r.right() - PAD - btn_total - x
        p.setFont(self.f_label)
        p.setPen(t.text if st != "cancelled" else t.text2)
        fm = QFontMetricsF(self.f_label)
        label = fm.elidedText(self.label, Qt.TextElideMode.ElideRight, max(20.0, avail))
        p.drawText(QRectF(x, r.top(), avail + 2, r.height()), Qt.AlignmentFlag.AlignVCenter, label)
        bx = r.right() - PAD - btn_total + 10
        for i, (bid, txt) in enumerate(self.buttons):
            bw = self._btn_w(bid, txt)
            br = QRectF(bx, cy - 13, bw, 26)
            self.btn_rects[bid] = br
            p.setPen(Qt.PenStyle.NoPen)
            primary = i == 0
            if primary:
                c = QColor(YELLOW)
                if self.hover == bid:
                    c = c.lighter(108)
                p.setBrush(c)
            else:
                p.setBrush(t.button_hover if self.hover == bid else t.button)
            p.drawRoundedRect(br, 13, 13)
            p.setPen(QColor("#1D1B21") if primary else t.text)
            p.setFont(self.f_small)
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, txt)
            bx += bw + 10

    def _bars(self, p: QPainter, x: float, cy: float) -> None:
        col = self._accent()
        p.setPen(Qt.PenStyle.NoPen)
        live = self.state in ("listening", "handsfree")
        levels = list(self.levels)
        n = len(levels)
        for i in range(n):
            # the newest level sits in the middle and older ones ripple outwards
            j = abs(i - (n - 1) / 2)
            lv = levels[max(0, n - 1 - int(round(j)))] if live else 0.0
            h = 4.0 + 20.0 * math.sqrt(max(0.0, min(1.0, lv))) * (1 - j / n * 0.7) if live else 4.0
            c = QColor(col)
            if self.state == "warming":
                c.setAlphaF(0.3 + 0.25 * (0.5 + 0.5 * math.sin(self.phase * 6 - i * 0.6)))
            bx = x + i * (BAR_W + BAR_GAP)
            p.setBrush(c)
            p.drawRoundedRect(QRectF(bx, cy - h / 2, BAR_W, h), BAR_W / 2, BAR_W / 2)

    def _dots(self, p: QPainter, x: float, cy: float) -> None:
        col = self._accent()
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(3):
            k = max(0.0, math.sin(self.phase * 7.0 - i * 0.9))
            c = QColor(col)
            c.setAlphaF(0.45 + 0.55 * k)
            p.setBrush(c)
            p.drawEllipse(QPointF(x + 3.5 + i * 12, cy - 4 * k), 3.5, 3.5)

    def _check(self, p: QPainter, hc: QRectF) -> None:
        cx, cy = hc.center().x(), hc.center().y()
        a, b, c = QPointF(cx - 6, cy + 0.5), QPointF(cx - 1.8, cy + 4.6), QPointF(cx + 6.5, cy - 4.5)
        l1 = math.dist((a.x(), a.y()), (b.x(), b.y()))
        l2 = math.dist((b.x(), b.y()), (c.x(), c.y()))
        d = self.check * (l1 + l2)
        path = QPainterPath(a)
        if d <= l1:
            k = d / l1
            path.lineTo(QPointF(a.x() + (b.x() - a.x()) * k, a.y() + (b.y() - a.y()) * k))
        else:
            path.lineTo(b)
            k = (d - l1) / l2
            path.lineTo(QPointF(b.x() + (c.x() - b.x()) * k, b.y() + (c.y() - b.y()) * k))
        pen = QPen(QColor("#FFFFFF"))
        pen.setWidthF(2.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

    # --- mouse (only while interactive) -------------------------------------------------------
    def mouseMoveEvent(self, e) -> None:
        hit = next((bid for bid, rr in self.btn_rects.items() if rr.contains(e.position())), "")
        if self.state == "idle":
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif hit != self.hover:
            self.hover = hit
            if hit:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.unsetCursor()
            self.update()

    def mousePressEvent(self, e) -> None:
        if self.state == "idle":
            self.clicked.emit("menu" if e.button() == Qt.MouseButton.RightButton else "talk")
            e.accept()
            return
        hit = next((bid for bid, rr in self.btn_rects.items() if rr.contains(e.position())), "")
        if hit:
            self.clicked.emit(hit)
            if self.state in ("offer", "error"):
                self.buttons = []
                self._set_interactive(False)
                if self.state == "error":
                    self.hide_now()
        e.accept()

    def enterEvent(self, e) -> None:
        self.hovered = True
        if self.state == "idle":
            self._retarget()
        elif self.state in ("copied", "done", "error") and self.hold_until:
            self.hold_until = max(self.hold_until, time.perf_counter() + 1.5)

    def leaveEvent(self, e) -> None:
        self.hovered = False
        if self.state == "idle":
            QTimer.singleShot(250, self._unhover)
        if self.hover:
            self.hover = ""
            self.update()

    def _unhover(self) -> None:
        if not self.underMouse() and self.state == "idle":
            self.hovered = False
            self._retarget()
