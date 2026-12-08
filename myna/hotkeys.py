"""Low-level keyboard hook thread and the chord state machine.

The machine is pure logic (unit-tested with synthetic events). The hook thread owns it, runs the
WH_KEYBOARD_LL message loop, injects the mask key, swallows Esc and the paste-last key when they
belong to Myna, and posts high-level actions to the Qt main thread. A raw-input sink on a hidden
window in the same thread is the watchdog: when raw input keeps seeing keys the hook no longer
sees, Windows has silently dropped the hook and it is reinstalled.
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import byref, sizeof
from dataclasses import dataclass, field
import ctypes.wintypes as wt

from . import win32 as w

log = logging.getLogger("myna.hotkeys")

MODS = frozenset({w.VK_LCONTROL, w.VK_RCONTROL, w.VK_LSHIFT, w.VK_RSHIFT, w.VK_LMENU, w.VK_RMENU, w.VK_LWIN, w.VK_RWIN})
FAKE_LCTRL_SCAN = 0x21D  # AltGr sends a fake left Ctrl with this scan code

NAMES = {
    "lctrl": w.VK_LCONTROL, "rctrl": w.VK_RCONTROL, "lshift": w.VK_LSHIFT, "rshift": w.VK_RSHIFT,
    "lalt": w.VK_LMENU, "ralt": w.VK_RMENU, "lwin": w.VK_LWIN, "rwin": w.VK_RWIN,
    "esc": w.VK_ESCAPE, "space": 0x20, "enter": w.VK_RETURN, "tab": w.VK_TAB,
    "backtick": 0xC0,  # VK_OEM_3: the ` ~ key left of 1 on a US layout
}
for _c in "abcdefghijklmnopqrstuvwxyz0123456789":
    NAMES[_c] = ord(_c.upper())
for _i in range(1, 25):
    NAMES[f"f{_i}"] = 0x6F + _i
VK_NAMES = {v: k for k, v in NAMES.items()}
PRETTY = {"lctrl": "Ctrl", "rctrl": "Right Ctrl", "lshift": "Shift", "rshift": "Right Shift", "lalt": "Alt",
          "ralt": "Right Alt", "lwin": "Win", "rwin": "Right Win"}
ORDER = ["lctrl", "rctrl", "lshift", "rshift", "lalt", "ralt", "lwin", "rwin"]
KEY_LABELS = {"backtick": "` ~", "esc": "Esc", "space": "Space", "enter": "Enter", "tab": "Tab"}


def parse_keys(names) -> frozenset[int]:
    out = set()
    for n in names or []:
        n = str(n).strip().lower()
        if n not in NAMES:
            raise ValueError(f"unknown key name: {n}")
        out.add(NAMES[n])
    return frozenset(out)


def pretty_keys(vks) -> str:
    names = [VK_NAMES.get(v, hex(v)) for v in vks]
    names.sort(key=lambda n: ORDER.index(n) if n in ORDER else 99)
    return "+".join(PRETTY.get(n) or KEY_LABELS.get(n) or n.upper() for n in names)


def talk_keys(settings) -> str:
    """The keys to show for dictation: the one-key shortcut when one is set, since that is what gets pressed."""
    solo = str(settings.get("chords.solo_dictate") or "").strip()
    if solo:
        try:
            return pretty_keys(parse_keys([solo]))
        except ValueError:
            pass
    try:
        return pretty_keys(parse_keys(settings.get("chords.dictate")))
    except ValueError:
        return "Ctrl+Win"


def keys_to_names(vks) -> list[str]:
    names = [VK_NAMES.get(v, hex(v)) for v in vks]
    names.sort(key=lambda n: ORDER.index(n) if n in ORDER else 99)
    return names


@dataclass
class Action:
    kind: str                 # start mode handsfree stop abort cancel paste_last interrupt captured devices_changed
    mode: str | None = None   # dictate | command
    t: int = 0                # event tick (ms, GetTickCount clock)
    seq: int = 0              # recording session number
    payload: object = None
    perf: float = 0.0         # perf_counter() when the hook saw it
    lag_ms: int = 0           # event time to callback time


@dataclass
class Decision:
    swallow: bool = False
    mask: bool = False
    actions: list = field(default_factory=list)


class ChordMachine:
    def __init__(self, dictate, alias, command, paste_last, alias_enabled=True, tap_ms=300, async_state=None,
                 solo=None, ignore_fg=None):
        self.solo = solo      # one plain key (no modifiers) that dictates like the chord; None = off
        self.ignore_fg = ignore_fg  # callable: True when the foreground app is on chords.ignore_apps (e.g. a game)
        self.via_solo = False
        self.dictate = frozenset(dictate)
        self.alias = frozenset(alias)
        self.command = frozenset(command)
        self.alias_enabled = alias_enabled
        paste_last = frozenset(paste_last or ())
        self.paste_mods = frozenset(v for v in paste_last if v in MODS)
        rest = [v for v in paste_last if v not in MODS]
        self.paste_key = rest[0] if rest else None
        self.tap_ms = tap_ms
        self.async_state = async_state
        chords = [self.dictate, self.command] + ([self.alias] if alias_enabled else [])
        self.core = frozenset.intersection(*chords) if chords else frozenset()
        self.down: set[int] = set()
        self.swallowed: set[int] = set()
        self.state = "idle"   # idle armed free stopping wait_up dead
        self.mode: str | None = None
        self.t0 = 0
        self.seq = 0
        self.paused = False
        self.capture: set[int] | None = None

    # --- control from the main thread -------------------------------------------
    @property
    def recording(self) -> bool:
        return self.state in ("armed", "free")

    def begin_capture(self) -> None:
        self.capture = set()

    def cancel_capture(self) -> None:
        self.capture = None

    def start_free(self, t: int, mode: str = "dictate") -> Action | None:
        """Start a hands-free session without a key press (a click on the Myna bar). The chord or Esc
        then ends it as usual."""
        if self.state != "idle" or self.paused:
            return None
        self.seq += 1
        self.state, self.mode, self.t0, self.via_solo = "free", mode, t, False
        return Action("start", mode, t, self.seq)

    def stop_free(self, t: int, cancel: bool = False) -> Action | None:
        """End a hands-free session from the UI (a click on the pill)."""
        if self.state != "free":
            return None
        self.state = "idle" if not self._mods() else "stopping"
        return Action("cancel" if cancel else "stop", self.mode, t, self.seq)

    def reset(self, t: int = 0) -> list[Action]:
        acts = []
        if self.recording:
            acts.append(Action("interrupt", self.mode, t, self.seq))
        self.down.clear()
        self.swallowed.clear()
        self.state = "idle"
        self.mode = None
        self.via_solo = False
        return acts

    # --- events -----------------------------------------------------------------
    def _mods(self) -> frozenset[int]:
        return frozenset(self.down & MODS)

    def _match(self, mods) -> str | None:
        if mods == self.dictate:
            return "dictate"
        if self.alias_enabled and mods == self.alias:
            return "dictate"
        if mods == self.command:
            return "command"
        return None

    def _holding(self, mods) -> bool:
        if self.core:
            return self.core <= mods
        return self._match(mods) is not None

    def _nonmods_down(self) -> bool:
        return any(v not in MODS for v in self.down)

    def _stale_check(self, current: int) -> None:
        if self.async_state is None:
            return
        for vk in list(self.down):
            if vk != current and not self.async_state(vk):
                self.down.discard(vk)

    def feed(self, vk: int, scan: int, up: bool, t: int, flags: int = 0) -> Decision:
        d = Decision()
        if vk == w.VK_LCONTROL and scan == FAKE_LCTRL_SCAN:
            return d  # AltGr's fake Ctrl never counts
        if vk in (w.VK_SHIFT, w.VK_CONTROL, w.VK_MENU):  # generic codes: resolve the side
            ext = bool(flags & w.LLKHF_EXTENDED)
            vk = {w.VK_SHIFT: w.VK_RSHIFT if scan == 0x36 else w.VK_LSHIFT,
                  w.VK_CONTROL: w.VK_RCONTROL if ext else w.VK_LCONTROL,
                  w.VK_MENU: w.VK_RMENU if ext else w.VK_LMENU}[vk]
        if not up and self._ignored(vk):
            return d  # an ignored app (a game) is in front: the key is not tracked and passes through untouched
        if up:
            self._up(vk, t, d)
        else:
            self._down(vk, t, d)
        return d

    def _ignored(self, vk: int) -> bool:
        """Only a new chord, solo or paste key while idle is gated, so a dictation started in another app
        still stops normally after switching into the ignored one. Key-ups always go through (harmless when idle)."""
        if self.ignore_fg is None or self.state != "idle" or self.capture is not None or vk in self.down:
            return False
        if not (vk in MODS or vk == self.solo or vk == self.paste_key):
            return False
        try:
            return bool(self.ignore_fg())
        except Exception:
            return False

    def _down(self, vk: int, t: int, d: Decision) -> None:
        if vk in self.down:  # auto-repeat
            if vk in self.swallowed:
                d.swallow = True
            return
        if self.capture is not None:
            self._stale_check(vk)
            self.down.add(vk)
            self.capture.add(vk)
            d.swallow = vk not in MODS
            if vk in MODS:
                d.mask = True
            if d.swallow:
                self.swallowed.add(vk)
            return
        if self.state in ("idle", "dead", "wait_up", "stopping"):
            # A key-up can miss the hook (elevated window in front, sleep, lock), leaving a "held"
            # modifier that blocks the solo key and keeps a finished session from going idle.
            self._stale_check(vk)
            if self.state != "idle" and not self.down:
                self.state = "idle"
        self.down.add(vk)
        if vk in MODS:
            if self.state == "idle":
                if self.paused:
                    return
                self._stale_check(vk)
                mods = self._mods()
                m = self._match(mods)
                if m and not self._nonmods_down():
                    self.state, self.mode, self.t0, self.via_solo = "armed", m, t, False
                    self.seq += 1
                    d.mask = True
                    d.actions.append(Action("start", m, t, self.seq))
            elif self.state == "armed":
                m = self._match(self._mods())
                if m == "command" and self.mode == "dictate":
                    self.mode = "command"
                    d.mask = True
                    d.actions.append(Action("mode", "command", t, self.seq))
                elif m is None:
                    self.state = "dead"
                    d.actions.append(Action("abort", self.mode, t, self.seq))
            elif self.state == "free":
                if self._match(self._mods()):
                    self.state = "stopping"
                    d.mask = True
                    d.actions.append(Action("stop", self.mode, t, self.seq))
            return
        # a non-modifier key
        if self.solo is not None and vk == self.solo and not self._mods():
            if self.state == "idle" and not self.paused:
                self._stale_check(vk)
                if not self._mods() and not any(v != vk for v in self.down if v not in MODS):
                    d.swallow = True
                    self.swallowed.add(vk)
                    self.state, self.mode, self.t0, self.via_solo = "armed", "dictate", t, True
                    self.seq += 1
                    d.actions.append(Action("start", "dictate", t, self.seq))
                    return
            elif self.state == "free":
                d.swallow = True
                self.swallowed.add(vk)
                self.state = "stopping"
                d.actions.append(Action("stop", self.mode, t, self.seq))
                return
        if vk == w.VK_ESCAPE and self.state in ("armed", "free"):
            d.swallow = True
            self.swallowed.add(vk)
            d.actions.append(Action("cancel", self.mode, t, self.seq))
            self.state = "dead" if self._mods() else "idle"
            return
        if self.state == "armed":
            self.state = "dead"
            d.actions.append(Action("abort", self.mode, t, self.seq))
            return
        if (self.state == "idle" and not self.paused and self.paste_key is not None
                and vk == self.paste_key and self._mods() == self.paste_mods):
            d.swallow = True
            d.mask = True
            self.swallowed.add(vk)
            d.actions.append(Action("paste_last", None, t))

    def _up(self, vk: int, t: int, d: Decision) -> None:
        self.down.discard(vk)
        if vk in self.swallowed:
            self.swallowed.discard(vk)
            d.swallow = True
        if self.capture is not None:
            if not self.down:
                got = frozenset(self.capture)
                self.capture = None
                d.actions.append(Action("captured", None, t, payload=got))
            return
        if self.solo is not None and vk == self.solo:
            if self.state == "armed" and self.via_solo:
                if w.tick_diff(t, self.t0) < self.tap_ms:
                    self.state = "free"
                    d.actions.append(Action("handsfree", self.mode, t, self.seq))
                else:
                    self.state = "wait_up"
                    d.actions.append(Action("stop", self.mode, t, self.seq))
            if not self._mods() and self.state in ("dead", "wait_up", "stopping"):
                self.state = "idle"
            return
        if vk not in MODS:
            return
        mods = self._mods()
        if self.state == "armed" and not self._holding(mods):
            if w.tick_diff(t, self.t0) < self.tap_ms:
                self.state = "free"
                d.actions.append(Action("handsfree", self.mode, t, self.seq))
            else:
                self.state = "wait_up"
                d.actions.append(Action("stop", self.mode, t, self.seq))
        if not mods and self.state in ("dead", "wait_up", "stopping"):
            self.state = "idle"


class HookThread(threading.Thread):
    WM_REINSTALL = w.WM_APP + 1

    def __init__(self, machine: ChordMachine, on_action, mask_vk: int = 0xE8):
        super().__init__(name="myna-hook", daemon=True)
        self.machine = machine
        self.on_action = on_action
        self.mask_vk = mask_vk
        self.tid = 0
        self.hhook = None
        self.hwnd = None
        self.ready = threading.Event()
        self.error: str | None = None
        self.last_hook_tick = w.tick()
        self.last_raw_tick = 0
        self.events_seen = 0
        self.reinstalls = 0
        self.accept_injected = False  # tests only: treat injected chords from other tools as physical
        self._proc = w.HOOKPROC(self._callback)
        self._wndproc = w.WNDPROC(self._wnd)

    # --- lifecycle --------------------------------------------------------------
    def run(self) -> None:
        self.tid = w.kernel32.GetCurrentThreadId()
        try:
            self._create_window()
        except Exception as e:  # the hook still works without the watchdog window
            log.warning("hook window failed: %s", e)
        if not self._install():
            self.error = f"SetWindowsHookEx failed ({w.last_error()})"
            log.error(self.error)
            self.ready.set()
            return
        self.ready.set()
        msg = wt.MSG()
        while True:
            r = w.user32.GetMessageW(byref(msg), None, 0, 0)
            if r == 0 or r == -1:
                break
            try:
                if not msg.hWnd and msg.message == self.WM_REINSTALL:
                    self._reinstall("requested")
                    continue
                w.user32.TranslateMessage(byref(msg))
                w.user32.DispatchMessageW(byref(msg))
            except Exception:
                log.exception("hook message loop")
        if self.hhook:
            w.user32.UnhookWindowsHookEx(self.hhook)
            self.hhook = None
        if self.hwnd:
            w.wtsapi32.WTSUnRegisterSessionNotification(self.hwnd)
            w.user32.DestroyWindow(self.hwnd)

    def stop(self) -> None:
        if self.tid:
            w.user32.PostThreadMessageW(self.tid, w.WM_QUIT, 0, 0)

    def request_reinstall(self) -> None:
        if self.tid:
            w.user32.PostThreadMessageW(self.tid, self.WM_REINSTALL, 0, 0)

    def _install(self) -> bool:
        h = w.user32.SetWindowsHookExW(w.WH_KEYBOARD_LL, self._proc, w.kernel32.GetModuleHandleW(None), 0)
        if not h:
            return False
        self.hhook = h
        self.last_hook_tick = w.tick()
        return True

    def _reinstall(self, why: str) -> None:
        old = self.hhook
        h = w.user32.SetWindowsHookExW(w.WH_KEYBOARD_LL, self._proc, w.kernel32.GetModuleHandleW(None), 0)
        if not h:
            log.error("hook reinstall failed (%s): %s", why, w.last_error())
            return
        self.hhook = h
        if old:
            w.user32.UnhookWindowsHookEx(old)
        self.reinstalls += 1
        self.last_hook_tick = w.tick()
        log.info("keyboard hook reinstalled (%s), count %d", why, self.reinstalls)

    def _create_window(self) -> None:
        hinst = w.kernel32.GetModuleHandleW(None)
        wc = w.WNDCLASSEXW()
        wc.cbSize = sizeof(w.WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = "MynaHookWindow"
        w.user32.RegisterClassExW(byref(wc))
        self.hwnd = w.user32.CreateWindowExW(0, "MynaHookWindow", "Myna hook", w.WS_OVERLAPPED, 0, 0, 0, 0,
                                             None, None, hinst, None)
        if not self.hwnd:
            raise OSError(w.last_error(), "CreateWindowEx")
        rid = w.RAWINPUTDEVICE(1, 6, w.RIDEV_INPUTSINK, self.hwnd)
        if not w.user32.RegisterRawInputDevices(byref(rid), 1, sizeof(w.RAWINPUTDEVICE)):
            log.warning("raw input watchdog unavailable: %s", w.last_error())
        w.wtsapi32.WTSRegisterSessionNotification(self.hwnd, 0)
        w.user32.SetTimer(self.hwnd, 1, 2000, None)

    # --- callbacks (hook thread) ----------------------------------------------------
    def _emit(self, a: Action, now_tick: int, perf: float) -> None:
        a.perf = perf
        a.lag_ms = w.tick_diff(now_tick, a.t) if a.t else 0
        try:
            self.on_action(a)
        except Exception:
            log.exception("on_action failed")

    def _callback(self, ncode, wparam, lparam):
        try:
            if ncode == w.HC_ACTION:
                kb = w.KBDLLHOOKSTRUCT.from_address(lparam)
                self.last_hook_tick = kb.time
                self.events_seen += 1
                if not kb.flags & w.LLKHF_INJECTED or (self.accept_injected and kb.dwExtraInfo != w.MYNA_EXTRA):
                    perf = time.perf_counter()
                    d = self.machine.feed(kb.vkCode, kb.scanCode, bool(kb.flags & w.LLKHF_UP), kb.time, kb.flags)
                    if d.mask:
                        w.send_mask_key(self.mask_vk)
                    if d.actions:
                        now = w.tick()
                        for a in d.actions:
                            self._emit(a, now, perf)
                    if d.swallow:
                        return 1
        except Exception:
            log.exception("hook callback")
        return w.user32.CallNextHookEx(None, ncode, wparam, lparam)

    def _wnd(self, hwnd, msg, wparam, lparam):
        try:
            if msg == w.WM_INPUT:
                self.last_raw_tick = w.tick()
            elif msg == w.WM_TIMER:
                self._watchdog()
                return 0
            elif msg == w.WM_POWERBROADCAST:
                if wparam in (w.PBT_APMRESUMEAUTOMATIC, w.PBT_APMRESUMESUSPEND):
                    self._interrupted("resume", reinstall=True)
                elif wparam == w.PBT_APMSUSPEND:
                    self._interrupted("suspend", reinstall=False)
                return 1
            elif msg == w.WM_WTSSESSION_CHANGE:
                if wparam == w.WTS_SESSION_LOCK:
                    self._interrupted("lock", reinstall=False)
                elif wparam == w.WTS_SESSION_UNLOCK:
                    self._interrupted("unlock", reinstall=True)
            elif msg == w.WM_DEVICECHANGE:
                self._emit(Action("devices_changed"), w.tick(), time.perf_counter())
        except Exception:
            log.exception("hook window proc")
        return w.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _watchdog(self) -> None:
        raw, hk = self.last_raw_tick, self.last_hook_tick
        if not raw:
            return
        gap = w.tick_diff(raw, hk)
        if 1500 < gap < 0x7FFFFFFF and w.tick_diff(w.tick(), raw) < 15000:
            self._reinstall("watchdog")

    def _interrupted(self, why: str, reinstall: bool) -> None:
        for a in self.machine.reset(w.tick()):
            a.payload = why
            self._emit(a, w.tick(), time.perf_counter())
        if reinstall:
            self._reinstall(why)
