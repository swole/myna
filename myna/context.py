"""Foreground window context and app-profile matching."""
from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from . import win32 as w
from .config import CONFIG_DIR, load_yaml

log = logging.getLogger("myna.context")

TERMINALS = {"windowsterminal.exe", "openconsole.exe", "conhost.exe", "cmd.exe", "powershell.exe", "pwsh.exe",
             "wt.exe", "mintty.exe", "alacritty.exe", "wezterm-gui.exe"}
DEFAULT_PROFILE = {"name": "general", "polish": "clean", "lists": "enumerated_only", "trailing_period": "keep",
                   "language": "en", "selection": "uia_then_copy", "insert": "paste", "instructions": "Clean text with light structure."}


@dataclass
class TargetContext:
    hwnd: int = 0
    pid: int = 0
    process: str = ""        # exe basename, lower case
    title: str = ""
    cls: str = ""
    elevated: bool = False
    monitor: str = ""
    at: float = 0.0

    @property
    def is_terminal(self) -> bool:
        return self.process in TERMINALS

    def same_window(self, hwnd: int) -> bool:
        return bool(hwnd) and int(hwnd) == int(self.hwnd)


def foreground_hwnd() -> int:
    h = w.user32.GetForegroundWindow()
    return int(h or 0)


_PID_NAMES: dict[int, tuple[str, float]] = {}


def foreground_process() -> str:
    """Exe basename (lower case) of the foreground window. Cheap enough for the keyboard hook: the name is
    cached per pid for 60 s, so a key press costs two user32 calls."""
    hwnd = w.user32.GetForegroundWindow()
    if not hwnd:
        return ""
    pid = w.window_pid(hwnd)
    now = time.monotonic()
    hit = _PID_NAMES.get(pid)
    if hit and now - hit[1] < 60:
        return hit[0]
    path = w.process_path(pid)
    name = os.path.basename(path).lower() if path else ""
    if len(_PID_NAMES) > 256:
        _PID_NAMES.clear()
    _PID_NAMES[pid] = (name, now)
    return name


def capture_foreground(check_elevation: bool = True) -> TargetContext:
    hwnd = w.user32.GetForegroundWindow()
    ctx = TargetContext(hwnd=int(hwnd or 0), at=time.time())
    if not hwnd:
        return ctx
    ctx.pid = w.window_pid(hwnd)
    ctx.title = w.window_text(hwnd)
    ctx.cls = w.class_name(hwnd)
    path = w.process_path(ctx.pid)
    ctx.process = os.path.basename(path).lower() if path else ""
    ctx.monitor = w.monitor_device(hwnd)
    if check_elevation and ctx.pid and not w.self_elevated():
        try:
            ctx.elevated = w.process_elevated(ctx.pid)
        except Exception:
            ctx.elevated = False
    return ctx


class Profiles:
    def __init__(self, path: Path | None = None):
        self.path = path or CONFIG_DIR / "profiles.yaml"
        self.items: list[dict] = []
        self.load()

    def load(self) -> None:
        data = load_yaml(self.path) or []
        items = []
        for p in data:
            if not isinstance(p, dict) or not p.get("name"):
                continue
            q = dict(DEFAULT_PROFILE)
            q.update(p)
            rules = []
            for r in p.get("match") or []:
                procs = {str(x).lower() for x in (r.get("process") or [])}
                title = re.compile(r["title"], re.I) if r.get("title") else None
                rules.append((procs, title))
            q["_rules"] = rules
            items.append(q)
        if not any(i["name"] == "general" for i in items):
            items.append(dict(DEFAULT_PROFILE, _rules=[]))
        self.items = items

    def names(self) -> list[str]:
        return [p["name"] for p in self.items]

    def get(self, name: str) -> dict:
        return next((p for p in self.items if p["name"] == name), self.items[-1])

    def match(self, ctx: TargetContext) -> dict:
        for p in self.items:
            for procs, title in p["_rules"]:
                if procs and ctx.process not in procs:
                    continue
                if title is not None and not title.search(ctx.title or ""):
                    continue
                if not procs and title is None:
                    continue
                return p
        return self.get("general")
