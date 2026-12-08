"""The Myna window: an ink sidebar and four pages (Home, Dictionary, Style, Settings)."""
from __future__ import annotations

import ctypes
import os
import re
import time
import webbrowser
from datetime import date, datetime, timedelta

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (QAbstractButton, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
                               QVBoxLayout, QWidget)

from .. import hotkeys
from ..config import DATA_DIR, LOG_DIR, delete_key, has_key, set_key
from . import theme
from .theme import CORAL, MINT, SKY, YELLOW, display_font, stylesheet, tokens, ui_font
from .widgets import (Bird, Card, KeyCaps, Segmented, SettingRow, StatTile, Toggle, app_icon, chip, draw_icon,
                      icon_button, icon_pixmap, label, make_icon, set_chip)

APP_NAMES = {"outlook": "Outlook", "olk": "Outlook", "ms-teams": "Teams", "teams": "Teams", "slack": "Slack",
             "chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox", "code": "VS Code", "cursor": "Cursor",
             "claude": "Claude", "notion": "Notion", "winword": "Word", "powerpnt": "PowerPoint", "excel": "Excel",
             "whatsapp": "WhatsApp", "whatsapp.root": "WhatsApp", "telegram": "Telegram", "discord": "Discord",
             "windowsterminal": "Terminal", "notepad": "Notepad", "obsidian": "Obsidian"}
CONTEXTS = [("personal_chat", "Personal messages"), ("work_chat", "Work chat"), ("email", "Email"),
            ("prompt", "AI prompts"), ("general", "Everything else")]
TONES = [("as_spoken", "Just like I said it", "Yeah sounds good, see you at 7. I'll bring snacks!"),
         ("polished", "Polished", "Sounds good. I'll see you at 7 and bring snacks."),
         ("casual", "Casual", "Sounds good! See you at 7, I'll bring snacks"),
         ("very_casual", "very casual", "sounds good see u at 7, bringing snacks"),
         ("formal", "Formal.", "That works for me. I will see you at 7 and bring snacks.")]
KEY_INFO = {
    "groq": ("Groq", "Turns your voice into text and tidies it up. Free, no card needed. Required.",
             "https://console.groq.com/keys"),
    "anthropic": ("Anthropic (optional)", "Use Claude for cleanup and Command mode instead of the free engine. "
                  "A little smarter with names and tone; heavy use costs about US$1-2 a month.",
                  "https://console.anthropic.com/settings/keys"),
    "openai": ("OpenAI (optional)", "A backup for speech to text if Groq is down.", "https://platform.openai.com/api-keys"),
}


def nice_app(process: str) -> str:
    base = (process or "").lower().removesuffix(".exe")
    return APP_NAMES.get(base, base.replace("_", " ").title() if base else "")


def word_count(text: str) -> int:
    from ..cleanup import han_count
    han = han_count(text or "")
    return len((text or "").split()) + int(han / 1.6)


def dark_titlebar(widget: QWidget, dark: bool) -> None:
    try:
        hwnd = int(widget.winId())
        val = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


def scroll_page(inner: QWidget) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.Shape.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    sa.setWidget(inner)
    return sa


def column(max_w: int = 880) -> tuple[QWidget, QVBoxLayout]:
    """A centred column with a readable maximum width."""
    outer = QWidget()
    outer.setObjectName("page")
    h = QHBoxLayout(outer)
    h.setContentsMargins(36, 28, 36, 36)
    inner = QWidget()
    inner.setObjectName("page")
    inner.setMaximumWidth(max_w)
    v = QVBoxLayout(inner)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(14)
    h.addStretch(1)
    h.addWidget(inner, 100)
    h.addStretch(1)
    return outer, v


def clear(layout) -> None:
    while layout.count():
        w = layout.takeAt(0).widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()


def header(title: str, sub: str = "", right: QWidget | None = None) -> QWidget:
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 6)
    v = QVBoxLayout()
    v.setSpacing(4)
    v.addWidget(label(title, "h1"))
    if sub:
        v.addWidget(label(sub, "sub", wrap=True))
    h.addLayout(v, 1)
    if right is not None:
        h.addWidget(right, 0, Qt.AlignmentFlag.AlignBottom)
    return w


# --- sidebar ------------------------------------------------------------------------------------------
class NavButton(QAbstractButton):
    def __init__(self, icon: str, text: str, parent=None):
        super().__init__(parent)
        self.icon_name = icon
        self.setText(text)
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(42)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(180, 42)

    def enterEvent(self, e) -> None:
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0, 0, self.width(), self.height())
        on = self.isChecked()
        if on:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(YELLOW)
            p.drawRoundedRect(r, 14, 14)
        elif self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 18))
            p.drawRoundedRect(r, 14, 14)
        fg = QColor("#1D1B21") if on else QColor("#D6D2DC")
        draw_icon(p, self.icon_name, QRectF(14, 11, 20, 20), fg, 1.8)
        p.setPen(fg)
        p.setFont(ui_font(14, QFont.Weight.DemiBold if on else QFont.Weight.Medium))
        p.drawText(QRectF(46, 0, r.width() - 50, r.height()), Qt.AlignmentFlag.AlignVCenter, self.text())
        p.end()


class Sidebar(QFrame):
    def __init__(self, ctl, parent=None):
        super().__init__(parent)
        self.ctl = ctl
        self.setFixedWidth(232)
        self.setAutoFillBackground(False)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 20, 16, 18)
        v.setSpacing(4)
        brand = QHBoxLayout()
        brand.setSpacing(10)
        self.bird = Bird(46)
        brand.addWidget(self.bird)
        name = QLabel("myna")
        name.setFont(display_font(28))
        name.setStyleSheet("color: #FFFFFF; background: transparent;")
        brand.addWidget(name)
        brand.addStretch(1)
        v.addLayout(brand)
        v.addSpacing(22)
        self.buttons: list[NavButton] = []
        for icon, text in (("home", "Home"), ("book", "Dictionary"), ("style", "Style"), ("gear", "Settings")):
            b = NavButton(icon, text)
            self.buttons.append(b)
            v.addWidget(b)
        v.addStretch(1)
        # a little card that reminds you of the shortcut, and says whether Myna is listening
        self.card = QFrame()
        self.card.setStyleSheet("QFrame { background: #2A2731; border-radius: 16px; }")
        cv = QVBoxLayout(self.card)
        cv.setContentsMargins(14, 12, 14, 14)
        cv.setSpacing(8)
        self.status = QLabel()
        self.status.setStyleSheet("color: #B9B4C2; font-size: 12px; font-weight: 600; background: transparent;")
        cv.addWidget(self.status)
        self.keys = KeyCaps("", small=True, on_dark=True)
        cv.addWidget(self.keys)
        hint = QLabel("Hold to talk, or tap once to go hands-free")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8F8A99; font-size: 11.5px; background: transparent;")
        cv.addWidget(hint)
        v.addWidget(self.card)
        self.refresh()

    def refresh(self) -> None:
        try:
            chord = hotkeys.talk_keys(self.ctl.s)
        except Exception:
            chord = "Ctrl+Win"
        self.keys.set_keys(chord)
        if self.ctl.paused:
            self.status.setText("●  Paused")
        elif not has_key("groq"):
            self.status.setText("●  Needs a Groq key")
        else:
            self.status.setText("●  Ready when you are")

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), tokens().side)
        p.end()


# --- Home ---------------------------------------------------------------------------------------------
class HistoryRow(QFrame):
    """One dictation. Hover shows quick actions; a click opens what you actually said."""

    def __init__(self, page: "HomePage", it):
        super().__init__()
        self.page = page
        self.it = it
        self.setObjectName("row")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 10, 12)
        v.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(12)
        meta = QVBoxLayout()
        meta.setSpacing(4)
        when = label(datetime.fromtimestamp(it.ts).strftime("%H:%M"), "small")
        when.setFixedWidth(56)
        meta.addWidget(when)
        meta.addStretch(1)
        top.addLayout(meta)
        body = QVBoxLayout()
        body.setSpacing(6)
        tags = QHBoxLayout()
        tags.setSpacing(6)
        app = nice_app(it.app)
        if app:
            tags.addWidget(chip(app))
        if it.mode == "command":
            tags.addWidget(chip("Command", SKY))
        status = {"copied": ("Copied", None), "raw": ("As heard", None), "queued": ("Saved offline", CORAL),
                  "failed": ("Failed", CORAL)}.get(it.status)
        if status:
            tags.addWidget(chip(status[0], status[1]))
        tags.addStretch(1)
        body.addLayout(tags)
        txt = (it.text or it.instruction or "(no text)").strip()
        self.text = QLabel(txt if len(txt) < 420 else txt[:400].rstrip() + "…")
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.text.setStyleSheet("font-size: 14.5px; line-height: 140%;")
        body.addWidget(self.text)
        top.addLayout(body, 1)
        self.actions = QWidget()
        ah = QHBoxLayout(self.actions)
        ah.setContentsMargins(0, 0, 0, 0)
        ah.setSpacing(2)
        for name, tip, fn in (("copy", "Copy", self._copy), ("redo", "Clean it up again", self._rerun),
                              ("trash", "Delete", self._delete)):
            b = icon_button(name, tip)
            b.clicked.connect(fn)
            ah.addWidget(b)
        self.actions.setVisible(False)
        sp = self.actions.sizePolicy()
        sp.setRetainSizeWhenHidden(True)
        self.actions.setSizePolicy(sp)
        top.addWidget(self.actions, 0, Qt.AlignmentFlag.AlignTop)
        v.addLayout(top)
        self.detail = None

    def enterEvent(self, e) -> None:
        self.actions.setVisible(True)
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self.actions.setVisible(False)
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self.detail is None:
            self.detail = QFrame()
            self.detail.setStyleSheet(f"QFrame {{ background: {tokens().field.name()}; border-radius: 12px; }}")
            dv = QVBoxLayout(self.detail)
            dv.setContentsMargins(14, 10, 14, 12)
            dv.setSpacing(6)
            dv.addWidget(label("WHAT YOU SAID", "tiny"))
            raw = label(self.it.raw or "(nothing kept)", "small", wrap=True)
            raw.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            dv.addWidget(raw)
            row = QHBoxLayout()
            row.setSpacing(8)
            for text, fn in (("Use what I said", self._use_raw), ("Teach Myna a word", self._add_word)):
                b = QPushButton(text)
                b.clicked.connect(fn)
                row.addWidget(b)
            row.addStretch(1)
            took = (self.it.timings or {}).get("release_to_text")
            if took:
                row.addWidget(label(f"Typed in {took / 1000:.1f} s", "small"))
            dv.addLayout(row)
            self.layout().addWidget(self.detail)
        else:
            self.detail.setVisible(not self.detail.isVisible())

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.it.text or "")
        self.page.ctl.pill.copied("Copied")

    def _rerun(self) -> None:
        self.text.setText("Cleaning up again…")
        self.page.ctl.rerun_cleanup(self.it.id)

    def _delete(self) -> None:
        self.page.ctl.history.delete(self.it.id)
        self.page.refresh()

    def _use_raw(self) -> None:
        self.page.ctl.history.update(self.it.id, edited=self.it.raw)
        QGuiApplication.clipboard().setText(self.it.raw or "")
        self.page.ctl.pill.copied("Copied what you said")
        self.page.refresh()

    def _add_word(self) -> None:
        dlg = WordDialog(self.window(), self.page.ctl, None)
        if dlg.exec():
            self.page.ctl.pill.info(f"Myna learned {dlg.saved}")


class HomePage(QWidget):
    PAGE = 60

    def __init__(self, ctl, hub):
        super().__init__()
        self.ctl = ctl
        self.hub = hub
        self.setObjectName("page")
        self.limit = self.PAGE
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body, v = column()
        outer.addWidget(scroll_page(body))
        # greeting
        top = QHBoxLayout()
        g = QVBoxLayout()
        g.setSpacing(6)
        self.greet = label("", "h1")
        g.addWidget(self.greet)
        line = QHBoxLayout()
        line.setSpacing(8)
        line.addWidget(label("Hold", "sub"))
        self.keys = KeyCaps("Ctrl+Win", small=True)
        line.addWidget(self.keys)
        line.addWidget(label("and talk. Myna types it wherever your cursor is.", "sub"))
        line.addStretch(1)
        g.addLayout(line)
        top.addLayout(g, 1)
        self.bird = Bird(92)
        top.addWidget(self.bird)
        v.addLayout(top)
        # first-run card
        self.hero = QFrame()
        self.hero.setObjectName("hero")
        hv = QHBoxLayout(self.hero)
        hv.setContentsMargins(26, 22, 26, 22)
        hv.setSpacing(20)
        htext = QVBoxLayout()
        htext.setSpacing(8)
        t = QLabel("Let's get Myna talking")
        t.setFont(display_font(22))
        htext.addWidget(t)
        htext.addWidget(label("1.  Grab a free Groq key. It takes about a minute and needs no card.", wrap=True))
        htext.addWidget(label("2.  Paste it here, then hold Ctrl + Win and say hi.", wrap=True))
        btns = QHBoxLayout()
        b1 = QPushButton("Get a free key")
        b1.setObjectName("primary")
        b1.clicked.connect(lambda: webbrowser.open(KEY_INFO["groq"][2]))
        b2 = QPushButton("Paste my key")
        b2.clicked.connect(lambda: self.hub.settings.ask_key("groq"))
        btns.addWidget(b1)
        btns.addWidget(b2)
        btns.addStretch(1)
        htext.addSpacing(4)
        htext.addLayout(btns)
        hv.addLayout(htext, 1)
        v.addWidget(self.hero)
        # stats
        grid = QHBoxLayout()
        grid.setSpacing(14)
        self.t_words = StatTile("words", "words this week", YELLOW)
        self.t_wpm = StatTile("bolt", "words per minute", SKY)
        self.t_streak = StatTile("flame", "day streak", CORAL)
        self.t_saved = StatTile("clock", "saved vs typing", MINT)
        for tile in (self.t_words, self.t_wpm, self.t_streak, self.t_saved):
            grid.addWidget(tile, 1)
        v.addLayout(grid)
        # feed
        fh = QHBoxLayout()
        fh.addWidget(label("Recent", "h2"))
        fh.addStretch(1)
        self.search = QLineEdit(placeholderText="Search what you've said")
        self.search.addAction(make_icon("search", tokens().ink3), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(280)
        fh.addWidget(self.search)
        v.addSpacing(8)
        v.addLayout(fh)
        self.feed = QVBoxLayout()
        self.feed.setSpacing(2)
        self.feed_card = QFrame()
        self.feed_card.setObjectName("card")
        fcv = QVBoxLayout(self.feed_card)
        fcv.setContentsMargins(8, 6, 8, 8)
        fcv.addLayout(self.feed)
        v.addWidget(self.feed_card)
        self.more = QPushButton("Show more")
        self.more.setObjectName("ghost")
        self.more.clicked.connect(self._more)
        v.addWidget(self.more, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty = QWidget()
        ev = QVBoxLayout(self.empty)
        ev.setContentsMargins(0, 30, 0, 30)
        eb = Bird(110)
        ev.addWidget(eb, 0, Qt.AlignmentFlag.AlignHCenter)
        et = QLabel("Nothing here yet")
        et.setFont(display_font(20))
        ev.addWidget(et, 0, Qt.AlignmentFlag.AlignHCenter)
        ev.addWidget(label("Hold Ctrl + Win, say something nice, and let go.", "sub"), 0, Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(self.empty)
        v.addStretch(1)
        self._filter = QTimer(self, singleShot=True, interval=150)
        self._filter.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda _=None: self._filter.start())

    def _more(self) -> None:
        self.limit += self.PAGE
        self.refresh()

    def refresh(self) -> None:
        ctl = self.ctl
        hour = datetime.now().hour
        part = "Good morning" if hour < 12 else ("Good afternoon" if hour < 18 else "Good evening")
        name = str(ctl.s.get("user.name") or "").strip().split(" ")[0]
        self.greet.setText(f"{part}, {name}" if name else part)
        try:
            self.keys.set_keys(hotkeys.talk_keys(ctl.s))
        except Exception:
            pass
        self.hero.setVisible(not has_key("groq"))
        days = int(ctl.s.get("history.days", 30))
        items = ctl.history.recent(limit=3000, since=time.time() - days * 86400)
        self._stats(items)
        fresh = not items and not self.ctl.stats().get("words")
        for tile in (self.t_words, self.t_wpm, self.t_streak, self.t_saved):
            tile.setVisible(not fresh)
        q = self.search.text().strip().lower()
        shown = [it for it in items if not q or q in f"{it.text}\n{it.raw}\n{it.app}\n{it.instruction}".lower()]
        clear(self.feed)
        last_day = None
        for it in shown[: self.limit]:
            d = datetime.fromtimestamp(it.ts).date()
            if d != last_day:
                txt = "TODAY" if d == date.today() else ("YESTERDAY" if d == date.today() - timedelta(days=1)
                                                         else d.strftime("%A %d %B").upper())
                self.feed.addWidget(label(txt, "day"))
                last_day = d
            self.feed.addWidget(HistoryRow(self, it))
        self.more.setVisible(len(shown) > self.limit)
        self.feed_card.setVisible(bool(shown))
        self.empty.setVisible(not shown)

    def _stats(self, items) -> None:
        now = time.time()
        week = [it for it in items if it.ts > now - 7 * 86400 and it.mode == "dictate"]
        words_week = sum(word_count(it.text) for it in week)
        audio = sum(float((it.timings or {}).get("audio_s") or 0) for it in items if it.mode == "dictate")
        words_all = sum(word_count(it.text) for it in items if it.mode == "dictate")
        wpm = int(round(words_all / (audio / 60))) if audio > 20 else 0
        st = self.ctl.stats()
        self.t_words.set(f"{words_week:,}")
        self.t_wpm.set(str(wpm) if wpm else "–")
        streak = st.get("streak", 0)
        self.t_streak.set(str(streak), "day streak" if streak != 1 else "day streak, keep it going")
        saved_min = max(0.0, st.get("words", 0) / 40.0 - st.get("audio_s", 0) / 60.0)
        self.t_saved.set(f"{saved_min / 60:.1f} h" if saved_min >= 90 else f"{int(saved_min)} min")


# --- Dictionary ---------------------------------------------------------------------------------------
KINDS = [("person", "Person"), ("company", "Company"), ("product", "Product"), ("place", "Place"), ("term", "Other")]
SCOPES = [("all", "Everywhere"), ("work", "Work"), ("personal", "Personal"), ("prompt", "AI prompts")]


class WordDialog(QDialog):
    def __init__(self, parent, ctl, term=None, heard: str = ""):
        super().__init__(parent)
        self.ctl = ctl
        self.term = term
        self.saved = ""
        self.setWindowTitle("Teach Myna a word")
        self.setFont(ui_font(14, QFont.Weight.Normal))
        self.setStyleSheet(stylesheet(tokens()))
        self.setMinimumWidth(520)
        v = QVBoxLayout(self)
        v.setContentsMargins(26, 24, 26, 22)
        v.setSpacing(10)
        top = QHBoxLayout()
        tt = QVBoxLayout()
        tt.addWidget(label("Edit word" if term else "Teach Myna a word", "h2"))
        tt.addWidget(label("Myna will spell it like this every time.", "small"))
        top.addLayout(tt, 1)
        top.addWidget(Bird(56))
        v.addLayout(top)
        v.addSpacing(4)
        v.addWidget(label("The right spelling", "h3"))
        self.word = QLineEdit(term.term if term else "", placeholderText="e.g. Siobhan, Kubernetes, Xero")
        v.addWidget(self.word)
        v.addWidget(label("It sometimes comes out as", "h3"))
        self.spoken = QLineEdit(", ".join(term.spoken) if term else heard,
                                placeholderText="e.g. Shivon, Shevaun (comma separated, optional)")
        v.addWidget(self.spoken)
        fr = QHBoxLayout()
        fr.addWidget(label("Always swap those for the right spelling", "small"), 1)
        self.force = Toggle()
        self.force.setChecked(bool(term and term.force))
        fr.addWidget(self.force)
        v.addLayout(fr)
        v.addWidget(label("It's a", "h3"))
        self.kind = Segmented(KINDS, small=True)
        self.kind.set_value(term.kind if term and term.kind in dict(KINDS) else "term")
        v.addWidget(self.kind)
        v.addWidget(label("Use it in", "h3"))
        self.scope = Segmented(SCOPES, small=True)
        self.scope.set_value(term.scope if term and term.scope in dict(SCOPES) else "all")
        v.addWidget(self.scope)
        v.addSpacing(10)
        bb = QHBoxLayout()
        bb.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("ghost")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save word")
        save.setObjectName("primary")
        save.setDefault(True)
        save.clicked.connect(self._save)
        bb.addWidget(cancel)
        bb.addWidget(save)
        v.addLayout(bb)
        dark_titlebar(self, not tokens().light)

    def _save(self) -> None:
        word = self.word.text().strip()
        if not word:
            self.word.setFocus()
            return
        from ..vocab import Term
        spoken = [x.strip() for x in self.spoken.text().split(",") if x.strip() and x.strip().lower() != word.lower()]
        force = list(spoken) if self.force.isChecked() else []
        terms = self.ctl.vocab.terms
        new = Term(term=word, kind=self.kind.value, scope=self.scope.value, spoken=spoken, force=force,
                   note=self.term.note if self.term else "", source="manual")
        if self.term is not None and self.term in terms:
            terms[terms.index(self.term)] = new
        else:
            old = self.ctl.vocab.find(word)
            if old is not None:
                terms.remove(old)
            terms.append(new)
        self.ctl.vocab.save()
        self.ctl.vocab.load()
        self.saved = word
        self.accept()


class WordRow(QFrame):
    def __init__(self, page: "DictionaryPage", t):
        super().__init__()
        self.page = page
        self.t = t
        self.setObjectName("row")
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 10, 8, 10)
        h.setSpacing(12)
        v = QVBoxLayout()
        v.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(8)
        name = QLabel(t.display())
        name.setFont(display_font(17, QFont.Weight.Medium))
        top.addWidget(name)
        top.addWidget(chip(dict(KINDS).get(t.kind, t.kind.replace("_", " ").title())))
        if t.scope not in ("all", ""):
            top.addWidget(chip(dict(SCOPES).get(t.scope, t.scope)))
        top.addStretch(1)
        v.addLayout(top)
        if t.spoken:
            fixed = f"Always fixes {', '.join(t.force)}" if t.force else ""
            hint = "Sometimes heard as " + ", ".join(x for x in t.spoken if x not in t.force) if set(t.spoken) - set(t.force) else ""
            v.addWidget(label("   ".join(x for x in (fixed, hint) if x), "small", wrap=True))
        h.addLayout(v, 1)
        self.actions = QWidget()
        ah = QHBoxLayout(self.actions)
        ah.setContentsMargins(0, 0, 0, 0)
        e = icon_button("edit", "Edit")
        e.clicked.connect(lambda: self.page.edit(self.t))
        d = icon_button("trash", "Delete")
        d.clicked.connect(lambda: self.page.delete(self.t))
        ah.addWidget(e)
        ah.addWidget(d)
        sp = self.actions.sizePolicy()
        sp.setRetainSizeWhenHidden(True)
        self.actions.setSizePolicy(sp)
        self.actions.setVisible(False)
        h.addWidget(self.actions)

    def enterEvent(self, e) -> None:
        self.actions.setVisible(True)
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self.actions.setVisible(False)
        super().leaveEvent(e)

    def mouseDoubleClickEvent(self, _e) -> None:
        self.page.edit(self.t)


class DictionaryPage(QWidget):
    def __init__(self, ctl, hub):
        super().__init__()
        self.ctl = ctl
        self.setObjectName("page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body, v = column()
        outer.addWidget(scroll_page(body))
        add = QPushButton("  Add a word")
        add.setObjectName("yellow")
        add.setIcon(make_icon("plus", QColor("#1D1B21")))
        add.clicked.connect(lambda: self.edit(None))
        v.addWidget(header("Dictionary", "Names, brands and jargon Myna should always spell right. "
                                         "It also learns the words you dictate often.", add))
        self.search = QLineEdit(placeholderText="Search your words")
        self.search.addAction(make_icon("search", tokens().ink3), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _=None: self.refresh())
        v.addWidget(self.search)
        self.card = QFrame()
        self.card.setObjectName("card")
        self.list = QVBoxLayout(self.card)
        self.list.setContentsMargins(8, 6, 8, 6)
        self.list.setSpacing(0)
        v.addWidget(self.card)
        self.count = label("", "small")
        v.addWidget(self.count)
        v.addStretch(1)

    def refresh(self) -> None:
        q = self.search.text().strip().lower()
        terms = [t for t in self.ctl.vocab.terms
                 if not q or q in f"{t.term} {' '.join(t.spoken)} {t.note} {t.kind}".lower()]
        terms.sort(key=lambda t: t.term.lower())
        clear(self.list)
        for t in terms[:400]:
            self.list.addWidget(WordRow(self, t))
        self.card.setVisible(bool(terms))
        n = len(self.ctl.vocab.terms)
        self.count.setText(f"{n} word{'s' if n != 1 else ''} in your dictionary" if not q else f"{len(terms)} of {n}")

    def edit(self, t) -> None:
        dlg = WordDialog(self.window(), self.ctl, t)
        if dlg.exec():
            self.refresh()

    def delete(self, t) -> None:
        if t in self.ctl.vocab.terms:
            self.ctl.vocab.terms.remove(t)
            self.ctl.vocab.save()
            self.ctl.vocab.load()
            self.refresh()


# --- Style --------------------------------------------------------------------------------------------
class ToneCard(QAbstractButton):
    def __init__(self, key: str, name: str, sample: str, parent=None):
        super().__init__(parent)
        self.key = key
        self.name = name
        self.sample = sample
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(132)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(260, 132)

    def enterEvent(self, e) -> None:
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _e) -> None:
        t = tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1.5, 1.5, self.width() - 3, self.height() - 3)
        on = self.isChecked()
        p.setPen(QColor(t.ink) if on else (t.ink3 if self.underMouse() else t.border))
        if on:
            pen = p.pen()
            pen.setWidthF(2.2)
            p.setPen(pen)
        p.setBrush(t.card)
        p.drawRoundedRect(r, 18, 18)
        p.setPen(t.ink)
        p.setFont(display_font(18, QFont.Weight.DemiBold))
        p.drawText(QRectF(20, 16, r.width() - 70, 28), Qt.AlignmentFlag.AlignVCenter, self.name)
        if on:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(YELLOW)
            p.drawEllipse(QRectF(r.right() - 40, 16, 26, 26))
            draw_icon(p, "check", QRectF(r.right() - 36, 20, 18, 18), QColor("#1D1B21"), 2.4)
        bubble = QRectF(18, 54, r.width() - 36, r.height() - 70)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(t.field)
        p.drawRoundedRect(bubble, 14, 14)
        p.setPen(t.ink2)
        p.setFont(ui_font(13.5 if False else 13, QFont.Weight.Normal))
        p.drawText(bubble.adjusted(14, 8, -14, -8), Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap, self.sample)
        p.end()


class StylePage(QWidget):
    def __init__(self, ctl, hub):
        super().__init__()
        self.ctl = ctl
        self.setObjectName("page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body, v = column()
        outer.addWidget(scroll_page(body))
        v.addWidget(header("Style", "Pick how Myna sounds in each kind of app. It knows which app you're in, "
                                    "and changes apply to your next dictation."))
        self.ctx = Segmented(CONTEXTS)
        self.ctx.changed.connect(lambda _v: self.refresh())
        v.addWidget(self.ctx, 0, Qt.AlignmentFlag.AlignLeft)
        grid = QGridLayout()
        grid.setSpacing(14)
        self.cards: list[ToneCard] = []
        for i, (key, name, sample) in enumerate(TONES):
            c = ToneCard(key, name, sample)
            c.clicked.connect(lambda _=False, k=key: self._pick(k))
            grid.addWidget(c, i // 3, i % 3)
            self.cards.append(c)
        v.addLayout(grid)
        v.addSpacing(12)
        v.addWidget(label("Cleanup", "h2"))
        card = Card()
        self.engine = Segmented([("auto", "Automatic"), ("groq", "Free (Groq)"), ("claude", "Claude"), ("off", "Off")], small=True)
        self.engine.changed.connect(self._engine)
        self.engine_row = card.add(SettingRow("Who tidies up your words", "", self.engine, "sparkle"))
        self.spelling = Segmented([("as_heard", "As heard"), ("uk", "UK English")], small=True)
        self.spelling.changed.connect(lambda val: self.ctl.s.set("language.spelling", val))
        card.add(SettingRow("Spelling", "Keep the spelling you'd get by default, or switch to colour, organise and travelled.",
                            self.spelling, "book"))
        self.lang = Segmented([("auto", "Per app"), ("en", "English"), ("zh", "中文")], small=True)
        self.lang.changed.connect(lambda val: self.ctl.set_language(val))
        card.add(SettingRow("Language", "Per app lets your chat apps keep whatever language you speak.", self.lang, "words"))
        v.addWidget(card)
        v.addStretch(1)

    def _pick(self, tone: str) -> None:
        self.ctl.s.set(f"style.{self.ctx.value}", tone)
        self.refresh()

    def _engine(self, val: str) -> None:
        if val == "off":
            self.ctl.s.set("cleanup.enabled", False)
        else:
            self.ctl.s.set("cleanup.enabled", True)
            self.ctl.s.set("cleanup.engine", val)
        self.refresh()

    def refresh(self) -> None:
        cur = self.ctl.cleaner.tone_for({"name": self.ctx.value})
        for c in self.cards:
            c.setChecked(c.key == cur)
        enabled = bool(self.ctl.s.get("cleanup.enabled", True))
        eng = str(self.ctl.s.get("cleanup.engine", "auto")) if enabled else "off"
        self.engine.set_value(eng)
        live = self.ctl.cleaner.engine()
        desc = {"groq": "Groq's free tier (gpt-oss-120b). Fast, and free for about 100-150 tidy-ups a day; "
                        "past that Myna pastes exactly what it heard.",
                "claude": "Claude Haiku with your Anthropic key. The best at names and tone; costs about a cent a day.",
                "off": "Myna pastes exactly what it heard, with spoken punctuation applied.",
                "none": "Add a Groq key in Settings to start."}.get(live, "")
        self.engine_row.desc.setText(("Automatic picks Claude when you've added an Anthropic key, otherwise the free engine. "
                                      if eng == "auto" else "") + "Now using: " + desc)
        self.engine_row.desc.setVisible(True)
        self.spelling.set_value("uk" if self.ctl.s.get("language.spelling") == "uk" else "as_heard")
        self.lang.set_value(self.ctl.language)


# --- Settings -----------------------------------------------------------------------------------------
class LevelMeter(QWidget):
    def __init__(self, level_fn, parent=None):
        super().__init__(parent)
        self.level_fn = level_fn
        self.level = 0.0
        self.setFixedHeight(28)
        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        lv = float(self.level_fn() or 0.0)
        self.level = lv if lv > self.level else self.level * 0.85 + lv * 0.15
        self.update()

    def paintEvent(self, _e) -> None:
        t = tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        gap, w = 4.0, 6.0
        n = max(8, int((self.width() + gap) / (w + gap)))
        lit = int(round(min(1.0, self.level ** 0.5) * n))
        for i in range(n):
            r = QRectF(i * (w + gap), 4, w, self.height() - 8)
            if i < lit:
                c = QColor(YELLOW) if i < n * 0.75 else QColor(CORAL)
            else:
                c = t.field
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(r, w / 2, w / 2)
        p.end()


class SettingsPage(QWidget):
    TABS = [("general", "General"), ("shortcuts", "Shortcuts"), ("mic", "Microphone"), ("keys", "API keys"),
            ("privacy", "Privacy"), ("advanced", "Advanced")]

    def __init__(self, ctl, hub):
        super().__init__()
        self.ctl = ctl
        self.hub = hub
        self.s = ctl.s
        self._loading = False
        self.setObjectName("page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body, v = column()
        outer.addWidget(scroll_page(body))
        v.addWidget(header("Settings"))
        self.tabs = Segmented(self.TABS)
        self.tabs.changed.connect(self._tab)
        v.addWidget(self.tabs, 0, Qt.AlignmentFlag.AlignLeft)
        self.stack = QStackedWidget()
        self.stack.setObjectName("page")
        v.addWidget(self.stack)
        v.addStretch(1)
        self.key_rows: dict[str, SettingRow] = {}
        self.key_chips: dict[str, QLabel] = {}
        for key, _ in self.TABS:
            page = QWidget()
            page.setObjectName("page")
            pv = QVBoxLayout(page)
            pv.setContentsMargins(0, 6, 0, 0)
            pv.setSpacing(14)
            getattr(self, f"_build_{key}")(pv)
            pv.addStretch(1)
            self.stack.addWidget(page)
        self.meter.timer.stop()

    def _tab(self, key: str) -> None:
        keys = [k for k, _ in self.TABS]
        self.stack.setCurrentIndex(keys.index(key))
        if key == "mic":
            self._mic_start()
        else:
            self._mic_stop()
        if key == "advanced":
            self._refresh_advanced()
        if key == "keys":
            self.test_all_keys()

    def show_tab(self, key: str) -> None:
        self.tabs.set_value(key)
        self._tab(key)

    def _set(self, key: str, value) -> None:
        if not self._loading:
            self.s.set(key, value)

    # --- General
    def _build_general(self, v) -> None:
        you = Card()
        self.name = QLineEdit(placeholderText="Your first name")
        self.name.setFixedWidth(240)
        self.name.editingFinished.connect(lambda: self._set("user.name", self.name.text().strip()))
        you.add(SettingRow("Your name", "Myna spells it right and writes as you, in the first person.", self.name, "edit"))
        v.addWidget(label("You", "h2"))
        v.addWidget(you)
        v.addWidget(label("Everyday", "h2"))
        card = Card()
        self.startup = Toggle()
        self.startup.toggled.connect(lambda on: None if self._loading else self.ctl.set_start_at_login(on))
        card.add(SettingRow("Start Myna when I sign in", "So it's ready the moment you need it.", self.startup, "bolt"))
        self.show_bar = Toggle()
        self.show_bar.toggled.connect(self._show_bar)
        card.add(SettingRow("Show the Myna bar", "A tiny bar at the bottom of your screen. Click it to start talking, "
                                                 "right-click to hide it for an hour.", self.show_bar, "sliders"))
        self.sounds = Toggle()
        self.sounds.toggled.connect(lambda on: self._set("ui.sounds", on))
        card.add(SettingRow("Sound effects", "A soft chirp when Myna starts and stops listening.", self.sounds, "sparkle"))
        self.pause_music = Toggle()
        self.pause_music.toggled.connect(lambda on: self._set("media.pause_music", on))
        card.add(SettingRow("Pause music while I talk", "Spotify, YouTube and friends pause, then pick up where they were.",
                            self.pause_music, "mic"))
        self.capture = Toggle()
        self.capture.toggled.connect(self._capture)
        card.add(SettingRow("Hide Myna from screen shares", "The bar stays off Zoom, Teams and recordings.", self.capture, "shield"))
        self.position = Segmented([("bottom", "Bottom"), ("top", "Top")], small=True)
        self.position.changed.connect(lambda val: self._set("ui.position", val))
        card.add(SettingRow("Bar position", "", self.position, "sliders"))
        self.theme = Segmented([("system", "System"), ("light", "Light"), ("dark", "Dark")], small=True)
        self.theme.changed.connect(self._theme)
        card.add(SettingRow("Theme", "", self.theme, "style"))
        v.addWidget(card)

    def _show_bar(self, on: bool) -> None:
        if self._loading:
            return
        self.s.set("ui.show_bar", on)
        self.ctl.pill.set_idle_bar(on)

    def _capture(self, on: bool) -> None:
        if self._loading:
            return
        self.s.set("ui.hide_from_capture", on)
        self.ctl.pill.set_hide_from_capture(on)

    def _theme(self, val: str) -> None:
        if self._loading:
            return
        self.s.set("ui.theme", val)
        theme.set_theme_pref(val)
        QTimer.singleShot(0, lambda: self.hub.rebuild("settings"))

    # --- Shortcuts
    def _build_shortcuts(self, v) -> None:
        how = QFrame()
        how.setObjectName("card")
        hh = QHBoxLayout(how)
        hh.setContentsMargins(22, 18, 22, 18)
        hh.setSpacing(22)
        for icon, title, text in (("mic", "Hold", "Push to talk. Let go and the text appears."),
                                  ("bolt", "Tap", "Hands-free. Tap again when you're done."),
                                  ("close", "Esc", "Changed your mind? Esc cancels.")):
            col = QVBoxLayout()
            col.setSpacing(4)
            ic = QLabel()
            ic.setPixmap(icon_pixmap(icon, 22, tokens().ink))
            col.addWidget(ic)
            t = QLabel(title)
            t.setFont(display_font(18))
            col.addWidget(t)
            col.addWidget(label(text, "small", wrap=True))
            hh.addLayout(col, 1)
        v.addWidget(how)
        card = Card()
        self.chords: dict[str, KeyCaps] = {}
        for key, title, desc, icon in (
                ("dictate", "Dictate", "Talk, and Myna types it where your cursor is.", "mic"),
                ("command", "Command", "Select text, then say what to do: \"make this friendlier\", \"translate to "
                                       "Spanish\", \"reply saying yes\".", "sparkle"),
                ("paste_last", "Paste the last one again", "", "copy")):
            kc = KeyCaps("")
            kc.setCursor(Qt.CursorShape.PointingHandCursor)
            kc.setToolTip("Click, then press the new keys")
            kc.clicked.connect(lambda _=False, k=key: self._capture_chord(k))
            self.chords[key] = kc
            card.add(SettingRow(title, desc, kc, icon))
        alias_box = QWidget()
        ab = QHBoxLayout(alias_box)
        ab.setContentsMargins(0, 0, 0, 0)
        ab.setSpacing(12)
        self.chords["alias"] = KeyCaps("")
        self.chords["alias"].clicked.connect(lambda _=False: self._capture_chord("alias"))
        self.alias_on = Toggle()
        self.alias_on.toggled.connect(lambda on: None if self._loading else (self.s.set("chords.alias_enabled", on),
                                                                             self.ctl.apply_chords()))
        ab.addWidget(self.chords["alias"])
        ab.addWidget(self.alias_on)
        card.add(SettingRow("A second dictate shortcut", "Handy if your old app trained your fingers.", alias_box, "keyboard"))
        solo_box = QWidget()
        sb = QHBoxLayout(solo_box)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(12)
        self.solo_caps = KeyCaps("")
        self.solo_caps.setCursor(Qt.CursorShape.PointingHandCursor)
        self.solo_caps.setToolTip("Click, then press the key")
        self.solo_caps.clicked.connect(lambda _=False: self._capture_solo())
        self.solo_on = Toggle()
        self.solo_on.toggled.connect(self._solo_toggled)
        sb.addWidget(self.solo_caps)
        sb.addWidget(self.solo_on)
        card.add(SettingRow("One-key dictate", "A single key that also dictates: tap to start and tap again to stop, "
                            "or hold it and talk. With Shift held it still types its symbol.", solo_box, "keyboard"))
        v.addWidget(card)
        v.addWidget(label("Chord shortcuts use two or more of Ctrl, Shift, Alt and Win, so they never type a letter by mistake.",
                          "small", wrap=True))

    def _capture_chord(self, key: str) -> None:
        if self.ctl.hook is None:
            QMessageBox.information(self, "Myna", "Shortcuts can't be changed while the keyboard hook is off.")
            return
        self.chords[key].set_waiting()
        self.ctl.begin_chord_capture(lambda vks, k=key: self._captured(k, vks))

    _solo_last = "backtick"

    def _solo_toggled(self, on: bool) -> None:
        if self._loading:
            return
        self.s.set("chords.solo_dictate", self._solo_last if on else "")
        self.ctl.apply_chords()
        self.hub.sidebar.refresh()
        self.load_values()

    def _capture_solo(self) -> None:
        if self.ctl.hook is None:
            QMessageBox.information(self, "Myna", "Shortcuts can't be changed while the keyboard hook is off.")
            return
        self.solo_caps.set_waiting()
        self.ctl.begin_chord_capture(self._captured_solo)

    def _captured_solo(self, vks) -> None:
        names = hotkeys.keys_to_names(vks)
        if len(names) == 1 and re.fullmatch(r"backtick|f\d{1,2}", names[0]):
            self.s.set("chords.solo_dictate", names[0])
            self.ctl.apply_chords()
            self.hub.sidebar.refresh()
        else:
            QMessageBox.warning(self, "Myna", "Pick the ` key or a function key (F1 to F24), on its own.")
        self.load_values()

    def _captured(self, key: str, vks) -> None:
        names = hotkeys.keys_to_names(vks)
        mods = [n for n in names if n in hotkeys.PRETTY]
        bad = ""
        if len(mods) < 2 and key != "paste_last":
            bad = "Use at least two of Ctrl, Shift, Alt and Win."
        elif "l" in names:
            bad = "Win+L locks the PC, so L can't be in a shortcut."
        elif {"lctrl", "lshift", "lalt", "lwin"} <= set(names):
            bad = "Ctrl+Shift+Alt+Win opens Office, so pick something else."
        elif len(names) != len(mods) and key != "paste_last":
            bad = "Dictation shortcuts use modifier keys only."
        if bad:
            QMessageBox.warning(self, "Myna", bad)
        else:
            self.s.set(f"chords.{key}", names)
            self.ctl.apply_chords()
            self.hub.sidebar.refresh()
        self.load_values()

    # --- Microphone
    def _build_mic(self, v) -> None:
        card = Card()
        self.device = QComboBox()
        self.device.setMinimumWidth(300)
        self.device.currentTextChanged.connect(self._device)
        card.add(SettingRow("Microphone", "", self.device, "mic"))
        meter_box = QWidget()
        mb = QVBoxLayout(meter_box)
        mb.setContentsMargins(0, 14, 0, 14)
        mb.setSpacing(8)
        mb.addWidget(label("Say something to test it", "h3"))
        self.meter = LevelMeter(lambda: self.ctl.recorder.level)
        mb.addWidget(self.meter)
        self.mic_status = label("", "small")
        mb.addWidget(self.mic_status)
        card.add(meter_box)
        self.keep_open = QComboBox()
        for secs, text in ((0, "Close right away"), (10, "10 seconds"), (30, "30 seconds"), (60, "1 minute"), (300, "5 minutes")):
            self.keep_open.addItem(text, secs)
        self.keep_open.currentIndexChanged.connect(lambda _i: self._set("recording.mic_keep_open_s", self.keep_open.currentData()))
        card.add(SettingRow("Keep the mic warm", "Starts the next dictation instantly. Bluetooth headsets sound muffled "
                                                 "while the mic is open, so keep this short with AirPods.", self.keep_open, "clock"))
        self.tail = Segmented([("0", "Off"), ("500", "0.5 s"), ("1000", "1 s"), ("2000", "2 s")], small=True)
        self.tail.changed.connect(lambda val: self._set("recording.stop_tail_ms", int(val)))
        card.add(SettingRow("Catch the last word", "Keeps listening a moment after you stop, so a word said as you let go "
                                                   "isn't cut off.", self.tail, "words"))
        v.addWidget(card)

    def _device(self, text: str) -> None:
        if self._loading or not text:
            return
        self.s.set("recording.device", "" if text.startswith("Windows default") else text, scope="machine")
        self.ctl.recorder.close()
        self._mic_start()

    def _mic_start(self) -> None:
        if not self.isVisible():
            return
        ok = self.ctl.recorder.ensure_open()
        self.mic_status.setText(f"Listening on {self.ctl.recorder.device_name}" if ok
                                else f"Can't open the mic: {self.ctl.recorder.open_error}")
        self.meter.timer.start()

    def _mic_stop(self) -> None:
        if self.meter.timer.isActive():
            self.meter.timer.stop()
            self.ctl.schedule_mic_close()

    @property
    def mic_active(self) -> bool:
        return self.meter.timer.isActive()

    # --- Keys
    def _build_keys(self, v) -> None:
        card = Card()
        for k, (name, desc, url) in KEY_INFO.items():
            box = QWidget()
            bh = QHBoxLayout(box)
            bh.setContentsMargins(0, 0, 0, 0)
            bh.setSpacing(6)
            st = chip("…")
            self.key_chips[k] = st
            bh.addWidget(st)
            get = QPushButton("Get one")
            get.setObjectName("ghost")
            get.clicked.connect(lambda _=False, u=url: webbrowser.open(u))
            paste = QPushButton("Paste key")
            paste.clicked.connect(lambda _=False, kk=k: self.ask_key(kk))
            rm = icon_button("trash", "Remove this key")
            rm.clicked.connect(lambda _=False, kk=k: self._key_del(kk))
            for b in (get, paste, rm):
                bh.addWidget(b)
            row = SettingRow(name, desc, box, "key")
            self.key_rows[k] = row
            card.add(row)
        v.addWidget(card)
        v.addWidget(label("Keys are kept in Windows Credential Manager, never in a file or a log, and each one only goes "
                          "to the company that issued it.", "small", wrap=True))

    def ask_key(self, k: str) -> None:
        name = KEY_INFO[k][0].replace(" (optional)", "")
        val, ok = QInputDialog.getText(self.window(), "Myna", f"Paste your {name} key", QLineEdit.EchoMode.Password)
        if ok and val.strip():
            set_key(k, val.strip())
            self.ctl.keys_changed(k)
            self._key_test(k)
            self.hub.refresh_all()

    def _key_del(self, k: str) -> None:
        if QMessageBox.question(self, "Myna", f"Remove the {KEY_INFO[k][0]} key?") == QMessageBox.StandardButton.Yes:
            delete_key(k)
            self.ctl.keys_changed(k)
            self._key_status(k, False, "Not set")
            self.hub.refresh_all()

    def _key_test(self, k: str) -> None:
        if not has_key(k):
            self._key_status(k, False, "Not set")
            return
        self._key_status(k, None, "Testing…")
        self.ctl.run_async(lambda: self.ctl.test_key(k), lambda res, kk=k: self._key_status(kk, *res))

    def test_all_keys(self) -> None:
        for k in KEY_INFO:
            self._key_test(k)

    def _key_status(self, k: str, ok, msg: str) -> None:
        lb = self.key_chips.get(k)
        if lb is None:
            return
        color = MINT if ok else (None if ok is None or msg == "Not set" else CORAL)
        set_chip(lb, ("✓ " if ok else "") + msg, color)

    # --- Privacy
    def _build_privacy(self, v) -> None:
        card = Card()
        self.private = Toggle()
        self.private.toggled.connect(lambda on: None if self._loading else self.ctl.set_private(on))
        card.add(SettingRow("Private mode", "Nothing is saved to History while this is on.", self.private, "shield"))
        self.days = QComboBox()
        for d, text in ((1, "1 day"), (7, "1 week"), (30, "30 days"), (90, "90 days"), (365, "1 year")):
            self.days.addItem(text, d)
        self.days.currentIndexChanged.connect(lambda _i: self._set("history.days", self.days.currentData()))
        card.add(SettingRow("Keep History for", "Older dictations are deleted for good.", self.days, "clock"))
        self.audio = QComboBox()
        for h, text in ((1, "1 hour"), (24, "1 day"), (168, "1 week")):
            self.audio.addItem(text, h)
        self.audio.currentIndexChanged.connect(lambda _i: self._set("history.audio_keep_hours", self.audio.currentData()))
        card.add(SettingRow("Keep unsent recordings for", "If you're offline, Myna holds the audio and finishes the job "
                                                          "when you're back. Sent recordings are deleted at once.", self.audio, "mic"))
        delete = QPushButton("Delete all History")
        delete.setObjectName("danger")
        delete.clicked.connect(self._delete_all)
        card.add(SettingRow("Start fresh", "Removes every saved dictation on this PC.", delete, "trash"))
        v.addWidget(card)
        v.addWidget(label("History is encrypted for your Windows account and never leaves this PC. Your audio goes to "
                          "Groq to be transcribed, and the text goes to Groq (or Anthropic, if you added a key) to be "
                          "tidied. Myna has no servers and no account.", "small", wrap=True))

    def _delete_all(self) -> None:
        if QMessageBox.question(self, "Myna", "Delete every dictation saved on this PC? This can't be undone.") \
                == QMessageBox.StandardButton.Yes:
            self.ctl.history.delete_all()
            self.ctl.pending.purge_kept(0)
            self.hub.refresh_all()

    # --- Advanced
    def _build_advanced(self, v) -> None:
        card = Card()
        self.lat = label("", "small", wrap=True)
        self.lat.setTextFormat(Qt.TextFormat.RichText)
        card.add(SettingRow("Speed", "", None, "bolt"))
        card.v.addWidget(self.lat)
        self.spend = label("", "small")
        card.add(SettingRow("Spend this month", "Estimated from your usage. The free engine costs nothing.", self.spend, "words"))
        self.m_groq = QLineEdit()
        self.m_groq.setFixedWidth(240)
        self.m_groq.editingFinished.connect(lambda: self._set("cleanup.groq_model", self.m_groq.text().strip()))
        card.add(SettingRow("Free engine model", "Any Groq chat model id.", self.m_groq, "sparkle"))
        self.m_claude = QLineEdit()
        self.m_claude.setFixedWidth(240)
        self.m_claude.editingFinished.connect(lambda: self._set("cleanup.model", self.m_claude.text().strip()))
        card.add(SettingRow("Claude model", "Used when cleanup runs on Claude.", self.m_claude, "sparkle"))
        tools = QWidget()
        th = QHBoxLayout(tools)
        th.setContentsMargins(0, 0, 0, 0)
        for text, path in (("Open logs", LOG_DIR), ("Open data folder", DATA_DIR)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, p=path: os.startfile(str(p)))
            th.addWidget(b)
        card.add(SettingRow("Files", "Settings live in settings.yaml in the data folder; edit it while Myna runs.", tools, "gear"))
        v.addWidget(card)
        self.diag = label("", "small", wrap=True)
        v.addWidget(self.diag)

    def _refresh_advanced(self) -> None:
        stats = self.ctl.latency_stats()
        names = {"press_to_pill": "Key press to bar", "stt": "Speech to text", "cleanup": "Cleanup",
                 "command": "Command", "insert": "Typing it in", "release_to_text": "Let go to text"}
        if stats:
            rows = "".join(f"<tr><td>{names.get(k, k)}</td><td align='right'>&nbsp;&nbsp;{p50} ms</td>"
                           f"<td align='right'>&nbsp;&nbsp;{p90} ms</td></tr>" for k, (p50, p90, _n) in stats.items())
            self.lat.setText(f"<table cellspacing='4'><tr><td></td><td align='right'>typical</td>"
                             f"<td align='right'>slow</td></tr>{rows}</table>")
        else:
            self.lat.setText("Dictate a few times and your speeds show up here.")
        total, _by = self.ctl.month_spend()
        self.spend.setText(f"About US${total:.2f}")
        self.diag.setText(self.ctl.diagnostics())

    # --- values
    def load_values(self) -> None:
        self._loading = True
        try:
            s = self.s
            self.name.setText(str(s.get("user.name") or ""))
            self.startup.setChecked(self.ctl.start_at_login())
            self.show_bar.setChecked(bool(s.get("ui.show_bar", True)))
            self.sounds.setChecked(bool(s.get("ui.sounds", True)))
            self.pause_music.setChecked(bool(s.get("media.pause_music", True)))
            self.capture.setChecked(bool(s.get("ui.hide_from_capture", True)))
            self.position.set_value(str(s.get("ui.position", "bottom")))
            self.theme.set_value(str(s.get("ui.theme", "system")))
            for key, kc in self.chords.items():
                try:
                    kc.set_keys(hotkeys.pretty_keys(hotkeys.parse_keys(s.get(f"chords.{key}"))))
                except Exception:
                    kc.set_keys("")
            self.alias_on.setChecked(bool(s.get("chords.alias_enabled", False)))
            solo = str(s.get("chords.solo_dictate") or "").strip()
            if solo:
                self._solo_last = solo
            self.solo_on.setChecked(bool(solo))
            try:
                self.solo_caps.set_keys(hotkeys.pretty_keys(hotkeys.parse_keys([self._solo_last])))
            except ValueError:
                self.solo_caps.set_keys("")
            self.device.clear()
            self.device.addItem("Windows default input")
            try:
                self.device.addItems(self.ctl.recorder.input_devices())
            except Exception:
                pass
            cur = s.get("recording.device") or ""
            if cur:
                self.device.setCurrentText(cur)
            keep = int(s.get("recording.mic_keep_open_s", 30))
            self.keep_open.setCurrentIndex(max(0, self.keep_open.findData(keep)))
            tail = int(s.get("recording.stop_tail_ms", 1000) or 0)
            self.tail.set_value(str(min((0, 500, 1000, 2000), key=lambda x: abs(x - tail))))
            self.private.setChecked(bool(self.ctl.private))
            days = int(s.get("history.days", 30))
            self.days.setCurrentIndex(max(0, self.days.findData(days)))
            hours = int(s.get("history.audio_keep_hours", 24))
            self.audio.setCurrentIndex(max(0, self.audio.findData(hours)))
            self.m_groq.setText(str(s.get("cleanup.groq_model", "")))
            self.m_claude.setText(str(s.get("cleanup.model", "")))
        finally:
            self._loading = False


# --- the window ---------------------------------------------------------------------------------------
class Hub(QWidget):
    PAGES = ["home", "dictionary", "style", "settings"]

    def __init__(self, ctl):
        super().__init__(None, Qt.WindowType.Window)
        self.ctl = ctl
        self.setObjectName("hub")
        self.setWindowTitle("Myna")
        self.setWindowIcon(app_icon())
        self.resize(1180, 780)
        self.setMinimumSize(940, 620)
        self.setFont(ui_font(14, QFont.Weight.Normal))
        self.setStyleSheet(stylesheet(tokens()))
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.sidebar = Sidebar(ctl)
        root.addWidget(self.sidebar)
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.home = HomePage(ctl, self)
        self.dictionary = DictionaryPage(ctl, self)
        self.style_page = StylePage(ctl, self)
        self.settings = SettingsPage(ctl, self)
        for w in (self.home, self.dictionary, self.style_page, self.settings):
            self.stack.addWidget(w)
        for i, b in enumerate(self.sidebar.buttons):
            b.clicked.connect(lambda _=False, i=i: self.go(self.PAGES[i]))
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self.hide)
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self._find)
        self.go("home")
        dark_titlebar(self, not tokens().light)

    def _find(self) -> None:
        page = self.stack.currentWidget()
        if hasattr(page, "search"):
            page.search.setFocus()
            page.search.selectAll()

    def go(self, page: str, tab: str = "") -> None:
        i = self.PAGES.index(page) if page in self.PAGES else 0
        self.sidebar.buttons[i].setChecked(True)
        self.stack.setCurrentIndex(i)
        if page != "settings":
            self.settings._mic_stop()
        w = self.stack.currentWidget()
        if page == "settings":
            self.settings.load_values()
            self.settings.show_tab(tab or self.settings.tabs.value)
        elif hasattr(w, "refresh"):
            w.refresh()

    def refresh_all(self) -> None:
        self.sidebar.refresh()
        w = self.stack.currentWidget()
        if w is not self.settings and hasattr(w, "refresh"):
            w.refresh()
        elif w is self.settings:
            self.home.hero.setVisible(not has_key("groq"))

    def refresh_history(self) -> None:
        if self.isVisible() and self.stack.currentWidget() is self.home:
            self.home.refresh()

    def rebuild(self, page: str) -> None:
        self.ctl.rebuild_hub(page)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.refresh_all()

    def closeEvent(self, e) -> None:
        self.settings._mic_stop()
        e.ignore()
        self.hide()
