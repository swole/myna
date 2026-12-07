"""Clipboard save and restore, paste, typing, selection grab. Everything here runs on the single insert thread."""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from dataclasses import dataclass

from . import win32 as w

log = logging.getLogger("myna.insert")

SKIP_FORMATS = {w.CF_TEXT, w.CF_OEMTEXT, w.CF_BITMAP, w.CF_METAFILEPICT, w.CF_PALETTE, w.CF_ENHMETAFILE,
                w.CF_OWNERDISPLAY, w.CF_DSPTEXT, w.CF_DSPBITMAP, w.CF_DSPMETAFILEPICT, w.CF_DSPENHMETAFILE}
NO_CTRL_C = {"windowsterminal.exe", "openconsole.exe", "conhost.exe", "cmd.exe", "powershell.exe", "pwsh.exe",
             "wt.exe", "code.exe", "cursor.exe", "mintty.exe"}


class ClipboardBusy(Exception):
    pass


class Clipboard:
    def __init__(self):
        self.f_exclude = w.user32.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
        self.f_history = w.user32.RegisterClipboardFormatW("CanIncludeInClipboardHistory")
        self.f_cloud = w.user32.RegisterClipboardFormatW("CanUploadToCloudClipboard")

    @staticmethod
    def seq() -> int:
        return int(w.user32.GetClipboardSequenceNumber())

    @staticmethod
    def _open(tries: int = 25) -> bool:
        for i in range(tries):
            if w.user32.OpenClipboard(None):
                return True
            time.sleep(0.008 + 0.004 * i)
        return False

    @staticmethod
    def _put(fmt: int, data: bytes) -> bool:
        h = w.kernel32.GlobalAlloc(w.GMEM_MOVEABLE, max(1, len(data)))
        if not h:
            return False
        p = w.kernel32.GlobalLock(h)
        if not p:
            w.kernel32.GlobalFree(h)
            return False
        ctypes.memmove(p, data, len(data))
        w.kernel32.GlobalUnlock(h)
        if not w.user32.SetClipboardData(fmt, h):
            w.kernel32.GlobalFree(h)
            return False
        return True

    def _mark_private(self, present: set[int]) -> None:
        if self.f_exclude not in present:
            self._put(self.f_exclude, b"\0\0\0\0")
        if self.f_history not in present:
            self._put(self.f_history, (0).to_bytes(4, "little"))
        if self.f_cloud not in present:
            self._put(self.f_cloud, (0).to_bytes(4, "little"))

    def snapshot(self, budget_ms: int = 300, max_bytes: int = 64 * 1024 * 1024):
        """Every restorable format, within a time and size budget. None means the clipboard was busy."""
        if not self._open():
            return None
        try:
            fmts, f = [], 0
            while True:
                f = w.user32.EnumClipboardFormats(f)
                if not f:
                    break
                fmts.append(f)
            has_v5 = w.CF_DIBV5 in fmts
            out, total, t0 = [], 0, time.perf_counter()
            for f in fmts:
                if f in SKIP_FORMATS or (f == w.CF_DIB and has_v5):
                    continue
                if (time.perf_counter() - t0) * 1000 > budget_ms:
                    log.info("clipboard snapshot hit its time budget after %d formats", len(out))
                    break
                h = w.user32.GetClipboardData(f)
                if not h:
                    continue
                size = w.kernel32.GlobalSize(h)
                if not size or total + size > max_bytes:
                    continue
                p = w.kernel32.GlobalLock(h)
                if not p:
                    continue
                try:
                    out.append((f, ctypes.string_at(p, size)))
                    total += size
                finally:
                    w.kernel32.GlobalUnlock(h)
            return out
        finally:
            w.user32.CloseClipboard()

    def set_text(self, text: str) -> int:
        data = (text.replace("\r\n", "\n").replace("\n", "\r\n") + "\0").encode("utf-16-le")
        if not self._open():
            raise ClipboardBusy()
        try:
            w.user32.EmptyClipboard()
            if not self._put(w.CF_UNICODETEXT, data):
                raise ClipboardBusy()
            self._mark_private(set())
        finally:
            w.user32.CloseClipboard()
        return self.seq()

    def restore(self, snap) -> bool:
        if snap is None:
            return False
        if not self._open():
            return False
        try:
            w.user32.EmptyClipboard()
            present = set()
            for f, data in snap:
                if self._put(f, data):
                    present.add(f)
            self._mark_private(present)
            return True
        finally:
            w.user32.CloseClipboard()

    def get_text(self) -> str | None:
        if not self._open():
            return None
        try:
            h = w.user32.GetClipboardData(w.CF_UNICODETEXT)
            if not h:
                return None
            p = w.kernel32.GlobalLock(h)
            if not p:
                return None
            try:
                return ctypes.wstring_at(p)
            finally:
                w.kernel32.GlobalUnlock(h)
        finally:
            w.user32.CloseClipboard()


@dataclass
class InsertResult:
    status: str          # pasted typed copied
    reason: str = ""     # changed admin keys_held busy failed
    ms: int = 0
    at: float = 0.0      # perf_counter() when the paste or the copy happened


@dataclass
class Selection:
    text: str = ""
    method: str = "none"     # uia copy none
    readonly: bool = False


def wait_modifiers_released(timeout: float) -> bool:
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        if not w.any_modifier_down():
            return True
        time.sleep(0.012)
    return not w.any_modifier_down()


def _run_with_timeout(fn, timeout: float):
    box = {}

    def runner():
        try:
            import comtypes
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except Exception:
            pass
        try:
            box["v"] = fn()
        except Exception as e:
            box["e"] = e

    t = threading.Thread(target=runner, daemon=True, name="myna-uia")
    t.start()
    t.join(timeout)
    if t.is_alive():
        log.warning("UI Automation call timed out")
        return None
    if "e" in box:
        log.info("UI Automation call failed: %s", box["e"])
        return None
    return box.get("v")


def _uia_focused():
    import uiautomation as auto
    return auto.GetFocusedControl()


def uia_selection(timeout: float = 0.8) -> tuple[str, bool] | None:
    def go():
        import uiautomation as auto
        el = auto.GetFocusedControl()
        if el is None:
            return None
        readonly = False
        try:
            vp = el.GetPattern(auto.PatternId.ValuePattern)
            if vp is not None:
                readonly = bool(vp.IsReadOnly)
        except Exception:
            pass
        try:
            tp = el.GetPattern(auto.PatternId.TextPattern)
            if tp is not None:
                text = "".join(r.GetText(-1) for r in (tp.GetSelection() or []))
                return text, readonly
        except Exception:
            pass
        return "", readonly
    return _run_with_timeout(go, timeout)


def uia_focused_text(timeout: float = 1.5) -> str | None:
    def go():
        import uiautomation as auto
        el = auto.GetFocusedControl()
        if el is None:
            return None
        try:
            tp = el.GetPattern(auto.PatternId.TextPattern)
            if tp is not None:
                return tp.DocumentRange.GetText(-1)
        except Exception:
            pass
        try:
            vp = el.GetPattern(auto.PatternId.ValuePattern)
            if vp is not None:
                return vp.Value
        except Exception:
            pass
        return None
    return _run_with_timeout(go, timeout)


class Inserter:
    def __init__(self, settings):
        self.s = settings
        self.clip = Clipboard()

    def _restore_delay(self, process: str) -> float:
        over = self.s.get("insert.restore_delay_overrides") or {}
        ms = over.get(process, self.s.get("insert.restore_delay_ms", 350))
        return float(ms) / 1000.0

    def copy_only(self, text: str) -> InsertResult:
        try:
            self.clip.set_text(text)
            return InsertResult("copied", at=time.perf_counter())
        except ClipboardBusy:
            return InsertResult("copied", "busy", at=time.perf_counter())

    def insert(self, text: str, ctx, profile: dict, collapse_selection: bool = False) -> InsertResult:
        t0 = time.perf_counter()
        text = text.rstrip("\r\n")
        if not wait_modifiers_released(float(self.s.get("insert.modifier_wait_s", 2.0))):
            r = self.copy_only(text)
            r.reason = "keys_held"
            return r
        fg = w.user32.GetForegroundWindow()
        if ctx is None or not ctx.same_window(int(fg or 0)):
            r = self.copy_only(text)
            r.reason = "changed"
            return r
        if getattr(ctx, "elevated", False):
            r = self.copy_only(text)
            r.reason = "admin"
            return r
        if profile.get("insert") == "type":
            if collapse_selection:
                w.send_inputs([w.key_input(w.VK_RIGHT, extended=True), w.key_input(w.VK_RIGHT, True, extended=True)])
            self.type_text(text)
            return InsertResult("typed", "", int((time.perf_counter() - t0) * 1000), time.perf_counter())
        snap = self.clip.snapshot()
        try:
            seq = self.clip.set_text(text)
        except ClipboardBusy:
            return InsertResult("copied", "busy")
        if collapse_selection:
            w.send_inputs([w.key_input(w.VK_RIGHT, extended=True), w.key_input(w.VK_RIGHT, True, extended=True)])
        sent = w.send_chord(w.VK_CONTROL, w.VK_V)
        at = time.perf_counter()
        ms = int((at - t0) * 1000)
        if sent != 4:
            log.warning("SendInput sent %d of 4 events", sent)
            return InsertResult("copied", "failed", ms, at)
        time.sleep(self._restore_delay(ctx.process))
        if self.clip.seq() == seq:
            self.clip.restore(snap)
        else:
            log.info("clipboard changed after paste; left as is")
        return InsertResult("pasted", "", ms, at)

    @staticmethod
    def type_text(text: str) -> None:
        batch: list = []
        for ch in text.replace("\r\n", "\n"):
            if ch == "\n":
                batch += [w.key_input(w.VK_SHIFT), w.key_input(w.VK_RETURN), w.key_input(w.VK_RETURN, True),
                          w.key_input(w.VK_SHIFT, True)]
                continue
            data = ch.encode("utf-16-le")
            for i in range(0, len(data), 2):
                unit = int.from_bytes(data[i:i + 2], "little")
                batch += [w.unicode_input(unit), w.unicode_input(unit, True)]
            if len(batch) >= 200:
                w.send_inputs(batch)
                batch = []
        if batch:
            w.send_inputs(batch)

    def grab_selection(self, ctx, profile: dict) -> Selection:
        wait_modifiers_released(float(self.s.get("insert.modifier_wait_s", 2.0)))
        got = uia_selection()
        if got is not None and got[0].strip():
            return Selection(got[0], "uia", got[1])
        readonly = bool(got[1]) if got else False
        if profile.get("selection") == "uia_only" or (ctx and ctx.process in NO_CTRL_C):
            return Selection("", "none", readonly)
        if ctx is None or not ctx.same_window(int(w.user32.GetForegroundWindow() or 0)) or ctx.elevated:
            return Selection("", "none", readonly)
        snap = self.clip.snapshot()
        before = self.clip.seq()
        w.send_chord(w.VK_CONTROL, w.VK_C)
        end = time.perf_counter() + 0.45
        while time.perf_counter() < end and self.clip.seq() == before:
            time.sleep(0.015)
        if self.clip.seq() == before:
            return Selection("", "none", readonly)
        time.sleep(0.03)
        text = self.clip.get_text() or ""
        after = self.clip.seq()
        time.sleep(0.02)
        if self.clip.seq() == after:
            self.clip.restore(snap)
        return Selection(text, "copy", readonly)

    def clipboard_text(self) -> str:
        return self.clip.get_text() or ""
