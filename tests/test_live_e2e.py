"""End to end on the real desktop: hook, pill, fake mic, mock Groq and Claude, paste, clipboard restore.

Opt-in: MYNA_LIVE=1. Quit Wispr Flow first (it hooks the same chords). Injects Ctrl+Win on this machine.
"""
import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from myna import win32 as w
from myna.insert import Clipboard, uia_focused_text

LIVE = os.environ.get("MYNA_LIVE") == "1"
pytestmark = [pytest.mark.live, pytest.mark.skipif(not LIVE, reason="live desktop test; set MYNA_LIVE=1")]

ROOT = Path(__file__).resolve().parents[1]
RAW = "um so can we move the sync to tuesday no wait wednesday afternoon"
CLEAN = "Can we move the sync to Wednesday afternoon?"
F24 = 0x87


class Mock(BaseHTTPRequestHandler):
    calls: list = []

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        Mock.calls.append(("GET", self.path, None))
        self._json({"data": [], "id": "claude-haiku-5-5", "type": "model", "display_name": "Haiku",
                    "created_at": "2026-01-01T00:00:00Z"})

    def do_POST(self):
        n = int(self.headers.get("content-length", 0))
        body = self.rfile.read(n)
        if self.path.endswith("/audio/transcriptions"):
            Mock.calls.append(("STT", self.path, body))
            return self._json({"text": RAW, "language": "english", "duration": 3.0,
                               "segments": [{"text": RAW, "no_speech_prob": 0.01, "avg_logprob": -0.2}]})
        if self.path.endswith("/v1/messages"):
            req = json.loads(body)
            Mock.calls.append(("MSG", self.path, req))
            empty = req.get("max_tokens") == 0
            return self._json({"id": "msg_1", "type": "message", "role": "assistant", "model": req.get("model"),
                               "content": [] if empty else [{"type": "text", "text": CLEAN}],
                               "stop_reason": "max_tokens" if empty else "end_turn", "stop_sequence": None,
                               "usage": {"input_tokens": 12, "output_tokens": 0 if empty else 9,
                                         "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})
        self._json({}, 404)


def key(vk, up=False):
    inp = w.key_input(vk, up, extended=vk in (w.VK_LWIN, w.VK_RWIN))
    inp.ki.dwExtraInfo = 0  # looks like another tool's injection, which the test hook accepts
    w.send_inputs([inp])


def tts(path: Path, text: str) -> None:
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, "
          "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
          f"$s.SetOutputToWaveFile('{path}', $f); $s.Speak('{text}'); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True)


def wait_for(fn, timeout, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return fn()


def target_text():
    return (uia_focused_text() or "").replace("\r", "")


@pytest.fixture
def rig(tmp_path):
    out = subprocess.run(["tasklist"], capture_output=True, text=True).stdout.lower()
    if "wispr" in out or "flow.exe" in out:
        pytest.skip("Wispr Flow is running; quit it first")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    wav = tmp_path / "speech.wav"
    tts(wav, "Um, so can we move the sync to Tuesday, no wait, Wednesday afternoon.")
    data = tmp_path / "data"
    env = dict(os.environ, MYNA_DATA_DIR=str(data), MYNA_FAKE_MIC=str(wav), MYNA_FAKE_KEYS="1",
               MYNA_GROQ_URL=f"http://127.0.0.1:{port}", ANTHROPIC_BASE_URL=f"http://127.0.0.1:{port}",
               MYNA_ACCEPT_INJECTED="1", PYTHONUTF8="1", MYNA_TRIM_S="2")
    app = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "myna"], cwd=ROOT, env=env)
    logf = data / "logs" / "myna.log"
    assert wait_for(lambda: logf.exists() and "Myna started" in logf.read_text(encoding="utf-8"), 30), "Myna did not start"
    time.sleep(1.0)
    tgt = subprocess.Popen([sys.executable, "-X", "utf8", str(ROOT / "tests" / "live_target.py"), "Myna live target"],
                           stdout=subprocess.PIPE, text=True)
    line = tgt.stdout.readline().strip()
    hwnd = int(line.split()[1])
    assert wait_for(lambda: int(w.user32.GetForegroundWindow() or 0) == hwnd, 5), "target window never got focus"
    yield {"hwnd": hwnd, "log": logf}
    tgt.kill()
    app.terminate()
    try:
        app.wait(5)
    except subprocess.TimeoutExpired:
        app.kill()
    srv.shutdown()


def test_hold_tap_abort_cancel(rig):
    clip = Clipboard()
    clip.set_text("ORIGINAL CLIPBOARD")
    Mock.calls.clear()
    assert wait_for(lambda: "trimmed to" in rig["log"].read_text(encoding="utf-8"), 20), "never went idle"
    time.sleep(1.0)  # the first press lands on a trimmed, idle process

    # 1. hold: push-to-talk
    key(w.VK_LCONTROL)
    key(w.VK_LWIN)
    time.sleep(4.3)
    key(w.VK_LWIN, True)
    key(w.VK_LCONTROL, True)
    got = wait_for(lambda: CLEAN in target_text(), 10)
    assert got, f"hold: text never arrived, target has {target_text()!r}"
    assert int(w.user32.GetForegroundWindow() or 0) == rig["hwnd"], "focus moved (Start menu?)"
    assert wait_for(lambda: clip.get_text() == "ORIGINAL CLIPBOARD", 3), f"clipboard not restored: {clip.get_text()!r}"
    stt = [c for c in Mock.calls if c[0] == "STT"]
    msgs = [c[2] for c in Mock.calls if c[0] == "MSG" and c[2].get("max_tokens") != 0]
    assert stt and b'name="language"' in stt[-1][2] and b'name="prompt"' in stt[-1][2]
    assert msgs and msgs[-1]["thinking"] == {"type": "disabled"} and msgs[-1]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "<transcript>" in msgs[-1]["messages"][0]["content"]

    # 2. tap: hands-free until the next tap
    key(w.VK_LCONTROL)
    key(w.VK_LWIN)
    time.sleep(0.08)
    key(w.VK_LWIN, True)
    key(w.VK_LCONTROL, True)
    time.sleep(4.3)
    key(w.VK_LCONTROL)
    key(w.VK_LWIN)
    time.sleep(0.05)
    key(w.VK_LWIN, True)
    key(w.VK_LCONTROL, True)
    assert wait_for(lambda: target_text().count(CLEAN) >= 2, 10), f"tap: second paste missing: {target_text()!r}"

    # 3. a Windows-style chord aborts silently
    before = target_text()
    key(w.VK_LCONTROL)
    key(w.VK_LWIN)
    key(F24)
    key(F24, True)
    key(w.VK_LWIN, True)
    key(w.VK_LCONTROL, True)
    time.sleep(2.0)
    assert target_text() == before

    # 4. Esc cancels a hands-free recording
    key(w.VK_LCONTROL)
    key(w.VK_LWIN)
    time.sleep(0.05)
    key(w.VK_LWIN, True)
    key(w.VK_LCONTROL, True)
    time.sleep(1.0)
    key(w.VK_ESCAPE)
    key(w.VK_ESCAPE, True)
    time.sleep(2.0)
    assert target_text() == before
    log = rig["log"].read_text(encoding="utf-8")
    assert "abort " in log and "cancel " in log
    pills = [float(x) for x in re.findall(r"pill on screen (\d+) ms", log)]
    done = re.findall(r"done \S+ status=\S+ timings=(\{.*\})", log)
    print("\npress_to_pill ms:", pills)
    print("timings:", done)
