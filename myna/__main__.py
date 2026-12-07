"""Entry point: pythonw -X utf8 -m myna  (single instance per Windows session)."""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time


for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")  # numpy's BLAS otherwise commits ~350 MB of per-thread buffers Myna never uses


def main() -> int:
    ap = argparse.ArgumentParser(prog="myna")
    ap.add_argument("--after", type=int, default=0, help="wait for this process to exit first (restart)")
    ap.add_argument("--no-hook", action="store_true", help="run without the keyboard hook (UI testing)")
    args = ap.parse_args()

    from .config import ensure_dirs, setup_logging
    ensure_dirs()
    setup_logging()
    log = logging.getLogger("myna")

    def excepthook(t, v, tb):
        log.critical("unhandled exception", exc_info=(t, v, tb))

    sys.excepthook = excepthook
    threading.excepthook = lambda a: log.critical("thread %s crashed", a.thread.name if a.thread else "?",
                                                  exc_info=(a.exc_type, a.exc_value, a.exc_traceback))

    from . import win32
    mutex = None
    deadline = time.time() + (15 if args.after else 0)
    while True:
        mutex = win32.acquire_mutex("Local\\Myna.SingleInstance")
        if mutex or time.time() >= deadline:
            break
        time.sleep(0.25)
    if not mutex:
        log.info("another Myna is already running; exiting")
        return 0

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Myna")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")  # the most faithful base for Myna's stylesheet
    from .ui.widgets import app_icon
    app.setWindowIcon(app_icon())

    from .app import Myna
    use_hook = not args.no_hook and os.environ.get("MYNA_NO_HOOK") != "1"
    ctl = Myna(app, use_hook=use_hook)
    ctl.start()
    try:
        rc = app.exec()
    finally:
        ctl.shutdown()
        win32.release_mutex(mutex)
        log.info("Myna stopped")
    return rc


if __name__ == "__main__":
    sys.exit(main())
