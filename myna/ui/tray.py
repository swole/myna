"""Tray icon (Myna's head, with a little status dot) and its menu."""
from __future__ import annotations

from PySide6.QtCore import QObject, QRectF, Qt
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from .theme import CORAL, SKY, YELLOW, stylesheet, tokens, ui_font
from .widgets import draw_bird

SIZES = (16, 20, 24, 32, 40, 48, 64)


def draw_tray(state: str, size: int = 32) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if state == "paused":
        p.setOpacity(0.5)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(YELLOW) if state != "paused" else QColor("#B9B4C2"))
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.28, size * 0.28)
    draw_bird(p, QRectF(size * 0.06, size * 0.08, size * 0.88, size * 0.88),
              beak=0.6 if state == "recording" else 0.0, blink=1.0 if state == "paused" else 0.0)
    p.setOpacity(1.0)
    dot = {"recording": QColor(CORAL), "working": QColor(SKY), "error": QColor(CORAL)}.get(state)
    if dot is not None:
        d = size * 0.42
        r = QRectF(size - d - size * 0.01, size - d - size * 0.01, d, d)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(r.adjusted(-size * 0.05, -size * 0.05, size * 0.05, size * 0.05))
        p.setBrush(dot)
        p.drawEllipse(r)
        if state == "error":
            p.setBrush(QColor("#FFFFFF"))
            cx = r.center().x()
            p.drawRoundedRect(QRectF(cx - d * 0.08, r.top() + d * 0.2, d * 0.16, d * 0.38), d * 0.08, d * 0.08)
            p.drawEllipse(QRectF(cx - d * 0.09, r.top() + d * 0.66, d * 0.18, d * 0.18))
    p.end()
    return pm


def make_icon(state: str) -> QIcon:
    icon = QIcon()
    for sz in SIZES:
        icon.addPixmap(draw_tray(state, sz))
    return icon


class Tray(QObject):
    def __init__(self, ctl):
        super().__init__()
        self.ctl = ctl
        self.icons = {st: make_icon(st) for st in ("idle", "recording", "working", "paused", "error")}
        self.icon = QSystemTrayIcon(self.icons["idle"])
        self.icon.setToolTip("Myna")
        m = QMenu()
        m.setFont(ui_font(13, QFont.Weight.Normal))
        m.setStyleSheet(stylesheet(tokens()))
        self.menu = m
        a_open = m.addAction("Open Myna")
        f = QFont(a_open.font())
        f.setBold(True)
        a_open.setFont(f)
        a_open.triggered.connect(lambda: ctl.show_hub("home"))
        m.addSeparator()
        self.a_paste = m.addAction("Paste the last one")
        self.a_paste.triggered.connect(ctl.paste_last)
        lang = m.addMenu("Language")
        grp = QActionGroup(lang)
        self.lang_actions = {}
        for code, label in (("auto", "Per app"), ("en", "English"), ("zh", "中文")):
            a = QAction(label, lang, checkable=True)
            a.setData(code)
            grp.addAction(a)
            lang.addAction(a)
            a.triggered.connect(lambda _=False, c=code: ctl.set_language(c))
            self.lang_actions[code] = a
        self.a_bar = QAction("Show the Myna bar", m, checkable=True)
        self.a_bar.toggled.connect(ctl.set_show_bar)
        m.addAction(self.a_bar)
        self.a_pause = QAction("Pause Myna", m, checkable=True)
        self.a_pause.toggled.connect(ctl.set_paused)
        m.addAction(self.a_pause)
        self.a_private = QAction("Private mode", m, checkable=True)
        self.a_private.toggled.connect(ctl.set_private)
        m.addAction(self.a_private)
        m.addSeparator()
        m.addAction("Settings").triggered.connect(lambda: ctl.show_hub("settings"))
        self.a_update = m.addAction("Update ready, restart")
        self.a_update.triggered.connect(ctl.restart)
        self.a_update.setVisible(False)
        m.addSeparator()
        m.addAction("Quit Myna").triggered.connect(ctl.quit)
        self.icon.setContextMenu(m)
        self.icon.activated.connect(self._activated)
        self.state = "idle"

    def show(self) -> None:
        self.icon.show()

    def hide(self) -> None:
        self.icon.hide()

    def _activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.ctl.show_hub("home")

    def set_state(self, state: str) -> None:
        if state != self.state and state in self.icons:
            self.state = state
            self.icon.setIcon(self.icons[state])
            tips = {"idle": "Myna", "recording": "Myna is listening", "working": "Myna is writing",
                    "paused": "Myna is paused", "error": "Myna needs a hand"}
            self.icon.setToolTip(tips.get(state, "Myna"))

    def sync(self, language: str, paused: bool, private: bool, show_bar: bool = True) -> None:
        if language in self.lang_actions:
            self.lang_actions[language].setChecked(True)
        for a, on in ((self.a_pause, paused), (self.a_private, private), (self.a_bar, show_bar)):
            a.blockSignals(True)
            a.setChecked(on)
            a.blockSignals(False)

    def update_ready(self, on: bool = True) -> None:
        self.a_update.setVisible(on)
