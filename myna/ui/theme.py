"""Myna's look: colour tokens (light and dark), the bundled Fredoka display face, and the shared stylesheet."""
from __future__ import annotations

import winreg
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QFontDatabase

ASSETS = Path(__file__).resolve().parent.parent / "assets"

# Brand colours that never change with the theme.
YELLOW = QColor("#FFC93C")       # the beak
YELLOW_DEEP = QColor("#F2AE00")
INK = QColor("#1D1B21")          # the head
BROWN = QColor("#6A4A39")        # the body
CORAL = QColor("#FF6159")
MINT = QColor("#2DBE8C")
SKY = QColor("#7CC4FF")          # command mode


def system_light() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return bool(winreg.QueryValueEx(k, "AppsUseLightTheme")[0])
    except OSError:
        return True


def taskbar_light() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return bool(winreg.QueryValueEx(k, "SystemUsesLightTheme")[0])
    except OSError:
        return False


_PREF = "system"


def set_theme_pref(pref: str) -> None:
    global _PREF
    _PREF = pref if pref in ("system", "light", "dark") else "system"


def is_light() -> bool:
    if _PREF == "light":
        return True
    if _PREF == "dark":
        return False
    return system_light()


@dataclass(frozen=True)
class Tokens:
    light: bool
    # pill (always a dark capsule, both themes)
    surface: QColor
    hairline: QColor
    shadow: QColor
    text: QColor
    text2: QColor
    dictate: QColor
    command: QColor
    error: QColor
    track: QColor
    button: QColor
    button_hover: QColor
    # hub
    bg: QColor
    card: QColor
    border: QColor
    side: QColor
    side_text: QColor
    ink: QColor
    ink2: QColor
    ink3: QColor
    field: QColor


def tokens(light: bool | None = None) -> Tokens:
    light = is_light() if light is None else light
    pill = dict(surface=QColor(29, 27, 33, 246), hairline=QColor(255, 255, 255, 30), shadow=QColor(0, 0, 0, 255),
                text=QColor("#F6F3EE"), text2=QColor(246, 243, 238, 150), dictate=QColor(YELLOW), command=QColor(SKY),
                error=QColor(CORAL), track=QColor(255, 255, 255, 46), button=QColor(255, 255, 255, 26),
                button_hover=QColor(255, 255, 255, 48))
    if light:
        return Tokens(True, **pill, bg=QColor("#F5F4F1"), card=QColor("#FFFFFF"), border=QColor("#E7E4DE"),
                      side=QColor("#1D1B21"), side_text=QColor("#C9C5CF"), ink=QColor("#1D1B21"), ink2=QColor("#66626C"),
                      ink3=QColor("#9B97A1"), field=QColor("#F3F1EC"))
    return Tokens(False, **pill, bg=QColor("#16151A"), card=QColor("#201E25"), border=QColor("#2E2C35"),
                  side=QColor("#0E0D11"), side_text=QColor("#B9B4C2"), ink=QColor("#F4F1F7"), ink2=QColor("#ABA6B5"),
                  ink3=QColor("#77727F"), field=QColor("#2A2830"))


# --- fonts --------------------------------------------------------------------------------------
_FAMILY = None
_DISPLAY = None


def ui_family() -> str:
    global _FAMILY
    if _FAMILY is None:
        fams = set(QFontDatabase.families())
        _FAMILY = next((f for f in ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI") if f in fams), "Segoe UI")
    return _FAMILY


def display_family() -> str:
    """Fredoka (OFL, bundled): rounded and friendly, for headings and numbers."""
    global _DISPLAY
    if _DISPLAY is None:
        _DISPLAY = ui_family()
        p = ASSETS / "fonts" / "Fredoka-Variable.ttf"
        if p.exists():
            fid = QFontDatabase.addApplicationFont(str(p))
            fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            if fams:
                _DISPLAY = fams[0]
    return _DISPLAY


def ui_font(px: int = 13, weight: QFont.Weight = QFont.Weight.DemiBold, tabular: bool = False) -> QFont:
    f = QFont(ui_family())
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    if tabular:
        try:
            f.setFeature(QFont.Tag("tnum"), 1)
        except Exception:
            pass
    return f


def display_font(px: int = 28, weight: QFont.Weight = QFont.Weight.DemiBold) -> QFont:
    f = QFont(display_family())
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def rgba(c: QColor, a: float | None = None) -> str:
    return "rgba(%d,%d,%d,%.3f)" % (c.red(), c.green(), c.blue(), c.alphaF() if a is None else a)


def stylesheet(t: Tokens) -> str:
    ink, ink2, ink3 = t.ink.name(), t.ink2.name(), t.ink3.name()
    bg, card, border, field = t.bg.name(), t.card.name(), t.border.name(), t.field.name()
    disp, body = display_family(), ui_family()
    sel = rgba(YELLOW, 0.45)
    hover = rgba(t.ink, 0.06)
    chevron = (ASSETS / f"chevron_{'light' if t.light else 'dark'}.svg").as_posix()
    primary, primary_text, primary_hover = (("#1D1B21", "#FFFFFF", "#34313B") if t.light
                                            else (YELLOW.name(), "#1D1B21", YELLOW_DEEP.name()))
    return f"""
    QWidget {{ color: {ink}; }}
    QWidget#hub, QWidget#page, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {bg}; }}
    QLabel {{ background: transparent; }}
    QLabel#h1 {{ font-family: "{disp}"; font-size: 30px; font-weight: 600; color: {ink}; }}
    QLabel#h2 {{ font-family: "{disp}"; font-size: 19px; font-weight: 600; color: {ink}; }}
    QLabel#h3 {{ font-size: 14px; font-weight: 600; color: {ink}; }}
    QLabel#sub {{ color: {ink2}; font-size: 14px; }}
    QLabel#small {{ color: {ink2}; font-size: 12.5px; }}
    QLabel#tiny {{ color: {ink3}; font-size: 11.5px; font-weight: 600; letter-spacing: 0.6px; }}
    QLabel#day {{ color: {ink3}; font-size: 12px; font-weight: 700; letter-spacing: 0.8px; padding: 10px 2px 2px 2px; }}
    QLabel#ok {{ color: {MINT.name()}; font-weight: 600; }}
    QLabel#bad {{ color: {CORAL.name()}; font-weight: 600; }}
    QLabel#link {{ color: {ink}; }}
    QFrame#card {{ background: {card}; border: 1px solid {border}; border-radius: 18px; }}
    QFrame#hero {{ background: {YELLOW.name()}; border: none; border-radius: 22px; }}
    QFrame#hero QLabel {{ color: #1D1B21; }}
    QFrame#rule {{ background: {border}; max-height: 1px; min-height: 1px; border: none; }}
    QFrame#row:hover {{ background: {hover}; border-radius: 14px; }}
    QPushButton {{ background: {field}; border: 1px solid {border}; border-radius: 12px; padding: 7px 14px;
                  font-weight: 600; color: {ink}; }}
    QPushButton:hover {{ background: {card}; border-color: {ink3}; }}
    QPushButton:pressed {{ background: {border}; }}
    QPushButton:disabled {{ color: {ink3}; }}
    QPushButton#primary {{ background: {primary}; color: {primary_text}; border: none; border-radius: 16px; padding: 8px 20px;
                          min-height: 20px; }}
    QPushButton#primary:hover {{ background: {primary_hover}; }}
    QPushButton#yellow {{ background: {YELLOW.name()}; color: #1D1B21; border: none; border-radius: 16px; padding: 8px 20px;
                         min-height: 20px; }}
    QPushButton#yellow:hover {{ background: {YELLOW_DEEP.name()}; }}
    QPushButton#ghost {{ background: transparent; border: none; padding: 6px 10px; color: {ink2}; }}
    QPushButton#ghost:hover {{ background: {hover}; color: {ink}; }}
    QPushButton#danger {{ background: transparent; color: {CORAL.name()}; border: 1px solid {rgba(CORAL, 0.5)}; }}
    QPushButton#danger:hover {{ background: {rgba(CORAL, 0.1)}; }}
    QPushButton#keycap {{ background: transparent; border: none; padding: 0; }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{
        background: {field}; border: 1px solid transparent; border-radius: 12px; padding: 8px 12px; color: {ink};
        selection-background-color: {sel}; selection-color: {ink}; }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {{ border: 1px solid {ink3}; background: {card}; }}
    QComboBox::drop-down {{ border: none; width: 30px; }}
    QComboBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}
    QComboBox QAbstractItemView {{ background: {card}; border: 1px solid {border}; border-radius: 10px; padding: 4px;
        selection-background-color: {sel}; selection-color: {ink}; outline: 0; }}
    QScrollArea {{ border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px 2px; }}
    QScrollBar::handle:vertical {{ background: {rgba(t.ink, 0.18)}; border-radius: 3px; min-height: 30px; }}
    QScrollBar::handle:vertical:hover {{ background: {rgba(t.ink, 0.32)}; }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}
    QToolTip {{ background: #1D1B21; color: #FFFFFF; border: none; border-radius: 8px; padding: 6px 9px; }}
    QMenu {{ background: {card}; border: 1px solid {border}; border-radius: 12px; padding: 6px; }}
    QMenu::item {{ padding: 7px 18px; border-radius: 8px; }}
    QMenu::item:selected {{ background: {sel}; color: {ink}; }}
    QDialog {{ background: {bg}; }}
    """
