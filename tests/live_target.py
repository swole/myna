"""A plain text box in its own process, brought to the foreground: the paste target for live tests."""
import ctypes
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QPlainTextEdit

app = QApplication(sys.argv[:1])
ed = QPlainTextEdit()
ed.setWindowTitle(sys.argv[1] if len(sys.argv) > 1 else "Myna live target")
ed.resize(640, 240)
ed.show()


def grab_foreground():
    u = ctypes.windll.user32
    hwnd = int(ed.winId())
    u.keybd_event(0x12, 0, 0, 0)          # an Alt tap lets this process take the foreground
    u.keybd_event(0x12, 0, 2, 0)
    u.SetForegroundWindow(hwnd)
    ed.activateWindow()
    ed.setFocus()
    print(f"READY {hwnd}", flush=True)


QTimer.singleShot(400, grab_foreground)
sys.exit(app.exec())
