"""Microphone capture: warm WASAPI stream, 16 kHz mono buffer, levels, VAD, chunk cuts and FLAC encoding.

All per-block work runs in the PortAudio callback (a few tens of microseconds per 10 ms block);
the Qt main thread only reads counters and drains the chunk queue.
"""
from __future__ import annotations

import collections
import io
import logging
import math
import os
import queue
import threading
import time
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger("myna.audio")

SR = 16000
FRAME_MS = 30
FRAME = SR * FRAME_MS // 1000


class Resampler:
    """Streaming low-pass plus linear interpolation from the device rate to 16 kHz."""

    def __init__(self, src_rate: int):
        self.src = int(src_rate)
        self.ratio = self.src / SR
        self.taps = None
        if self.src != SR:
            cutoff = min(7600.0, self.src * 0.45) / self.src
            n = 63
            t = np.arange(n) - (n - 1) / 2
            h = np.sinc(2 * cutoff * t) * np.hamming(n)
            self.taps = (h / h.sum()).astype(np.float32)
            self.hist = np.zeros(n - 1, np.float32)
        self.yprev = np.float32(0.0)
        self.pos = 1.0

    def process(self, x: np.ndarray) -> np.ndarray:
        if self.taps is None:
            return x.astype(np.float32, copy=False)
        buf = np.concatenate([self.hist, x.astype(np.float32, copy=False)])
        ynew = np.convolve(buf, self.taps, mode="valid")
        self.hist = buf[-(len(self.taps) - 1):]
        y = np.concatenate(([self.yprev], ynew))
        idx = np.arange(self.pos, len(y) - 1, self.ratio)
        self.yprev = y[-1]
        if len(idx) == 0:
            self.pos -= len(y) - 1
            return np.zeros(0, np.float32)
        i0 = idx.astype(np.int64)
        frac = (idx - i0).astype(np.float32)
        out = y[i0] * (1 - frac) + y[i0 + 1] * frac
        self.pos = idx[-1] + self.ratio - (len(y) - 1)
        return out.astype(np.float32)


class Vad:
    """webrtcvad when installed; an adaptive energy gate otherwise."""

    def __init__(self, mode: int = 2):
        self.noise_db = -60.0
        try:
            import webrtcvad
            self._v = webrtcvad.Vad(mode)
        except Exception:
            self._v = None

    def frame(self, pcm16: np.ndarray) -> bool:
        if self._v is not None:
            try:
                return self._v.is_speech(pcm16.tobytes(), SR)
            except Exception:
                pass
        rms = math.sqrt(float(np.mean(pcm16.astype(np.float32) ** 2)) + 1e-9)
        db = 20 * math.log10(rms / 32768.0 + 1e-12)
        self.noise_db = min(db, self.noise_db + 0.05) if db > self.noise_db else db
        return db > max(-50.0, self.noise_db + 12.0)


def to_db(rms: float) -> float:
    return 20 * math.log10(rms + 1e-12)


def level_from_db(db: float) -> float:
    return max(0.0, min(1.0, (db + 55.0) / 45.0))


@dataclass
class Capture:
    sid: str
    started: float
    blocks: list = field(default_factory=list)       # int16 arrays at 16 kHz
    samples: int = 0
    vad: list = field(default_factory=list)          # one bool per 30 ms frame
    speech_frames: int = 0
    silence_run_ms: int = 0
    zero_run_ms: int = 0
    last_speech_ms: int = 0
    cut_at: int = 0                                  # sample index of the last chunk cut
    remainder: np.ndarray = field(default_factory=lambda: np.zeros(0, np.int16))
    first_frame_at: float = 0.0
    flushed_blocks: int = 0                          # blocks already written to the pending file

    @property
    def seconds(self) -> float:
        return self.samples / SR

    @property
    def speech_ms(self) -> int:
        return self.speech_frames * FRAME_MS

    def pcm(self, start: int = 0, end: int | None = None) -> np.ndarray:
        """Only after the capture is detached from the recorder (or via Recorder.read while live)."""
        if not self.blocks:
            return np.zeros(0, np.int16)
        return np.concatenate(self.blocks)[start:end]


class Recorder:
    def __init__(self, settings):
        self.s = settings
        self.stream = None
        self.stream_rate = SR
        self.resampler: Resampler | None = None
        self.vad = Vad()
        self.cap: Capture | None = None
        self.lock = threading.Lock()
        self.open_lock = threading.Lock()
        self.level = 0.0
        self.peak_db = -120.0
        self.last_cb = 0.0
        self.chunks: queue.SimpleQueue = queue.SimpleQueue()   # (sid, start, end)
        self.devices_dirty = False
        self.preroll: collections.deque = collections.deque()
        self.preroll_samples = 0
        self.device_name = ""
        self.open_error = ""

    # --- devices ----------------------------------------------------------------------
    @staticmethod
    def input_devices() -> list[str]:
        import sounddevice as sd
        try:
            apis = sd.query_hostapis()
            wasapi = next((i for i, a in enumerate(apis) if "WASAPI" in a["name"]), None)
            names = []
            for d in sd.query_devices():
                if d["max_input_channels"] > 0 and (wasapi is None or d["hostapi"] == wasapi):
                    names.append(d["name"])
            return names
        except Exception:
            return []

    def _pick(self, sd):
        want = (self.s.get("recording.device") or "").strip()
        apis = sd.query_hostapis()
        wasapi = next((i for i, a in enumerate(apis) if "WASAPI" in a["name"]), None)
        if wasapi is None:
            return None, None
        devs = sd.query_devices()
        if want:
            for i, d in enumerate(devs):
                if d["hostapi"] == wasapi and d["max_input_channels"] > 0 and d["name"] == want:
                    return i, d
        i = apis[wasapi]["default_input_device"]
        if i is None or i < 0:
            return None, None
        return i, devs[i]

    def refresh_devices(self) -> None:
        self.devices_dirty = True

    # --- stream lifecycle -------------------------------------------------------------
    @property
    def is_open(self) -> bool:
        st = self.stream
        return bool(st is not None and st.active)

    def ensure_open(self) -> bool:
        """Open the mic if it is closed. Safe to call from a worker thread."""
        import sounddevice as sd
        with self.open_lock:
            if self.is_open:
                return True
            self._close_stream()
            if self.devices_dirty:
                self._reinit(sd)
            for attempt in range(2):
                try:
                    self.stream = self._open(sd)
                    self.open_error = ""
                    return True
                except Exception as e:
                    self.open_error = str(e)
                    log.warning("mic open failed (attempt %d): %s", attempt + 1, e)
                    self._reinit(sd)
            return False

    def _reinit(self, sd) -> None:
        try:
            sd._terminate()
            sd._initialize()
        except Exception as e:
            log.warning("PortAudio re-init failed: %s", e)
        self.devices_dirty = False

    def _open(self, sd):
        fake = os.environ.get("MYNA_FAKE_MIC")
        if fake:  # test harness: a WAV file plays as the mic, from its start each time a recording begins
            self.device_name, self.stream_rate, self.resampler = "fake mic", SR, Resampler(SR)
            return FakeStream(fake, self)
        idx, dev = self._pick(sd)
        if idx is None:
            raise RuntimeError("Mic not found")
        self.device_name = dev["name"]
        tries = []
        try:
            tries.append(dict(samplerate=SR, extra_settings=sd.WasapiSettings(auto_convert=True)))
        except TypeError:
            pass
        tries.append(dict(samplerate=int(dev["default_samplerate"])))
        last = None
        for kw in tries:
            try:
                st = sd.InputStream(device=idx, channels=1, dtype="int16", latency="low", callback=self._cb, **kw)
                self.stream_rate = int(kw["samplerate"])
                self.resampler = Resampler(self.stream_rate)
                st.start()
                log.info("mic open: %s at %d Hz", self.device_name, self.stream_rate)
                return st
            except Exception as e:
                last = e
        raise last or RuntimeError("could not open mic")

    def close(self) -> None:
        with self.open_lock:
            if self.cap is None:
                self._close_stream()

    def _close_stream(self) -> None:
        st, self.stream = self.stream, None
        if st is not None:
            try:
                st.stop()
                st.close()
            except Exception:
                pass
        self.preroll.clear()
        self.preroll_samples = 0
        self.level = 0.0

    # --- capture -------------------------------------------------------------------------
    def start(self, sid: str) -> Capture:
        cap = Capture(sid=sid, started=time.perf_counter())
        self.last_cb = time.perf_counter()
        with self.lock:
            pre_ms = int(self.s.get("recording.preroll_ms", 200) or 0)
            if self.preroll and pre_ms:
                pre = np.concatenate(list(self.preroll))[-SR * pre_ms // 1000:]
                self._append(cap, pre)
            self.preroll.clear()
            self.preroll_samples = 0
            self.cap = cap
        return cap

    def stop(self) -> Capture | None:
        with self.lock:
            cap, self.cap = self.cap, None
        return cap

    def read(self, cap: Capture, start: int = 0, end: int | None = None) -> np.ndarray:
        with self.lock:
            blocks = list(cap.blocks)
        if not blocks:
            return np.zeros(0, np.int16)
        return np.concatenate(blocks)[start:end]

    def take_new(self, cap: Capture) -> np.ndarray:
        """Blocks recorded since the last call, for the crash-safe pending file."""
        with self.lock:
            new = cap.blocks[cap.flushed_blocks:]
            cap.flushed_blocks = len(cap.blocks)
        return np.concatenate(new) if new else np.zeros(0, np.int16)

    def stalled(self, seconds: float = 1.5) -> bool:
        return self.cap is not None and self.last_cb and time.perf_counter() - self.last_cb > seconds

    def _cb(self, indata, frames, time_info, status) -> None:
        try:
            x = indata[:, 0]
            xf = x.astype(np.float32)
            rms = math.sqrt(float(np.mean(xf * xf)) + 1e-9) / 32768.0
            db = to_db(rms)
            self.peak_db = db
            lv = level_from_db(db)
            self.level = lv if lv > self.level else self.level * 0.85 + lv * 0.15
            self.last_cb = time.perf_counter()
            y = self.resampler.process(xf / 32768.0) if self.resampler else xf / 32768.0
            pcm = np.clip(y * 32768.0, -32768, 32767).astype(np.int16)
            with self.lock:
                cap = self.cap
                if cap is None:
                    self.preroll.append(pcm)
                    self.preroll_samples += len(pcm)
                    while self.preroll and self.preroll_samples - len(self.preroll[0]) > SR // 2:
                        self.preroll_samples -= len(self.preroll.popleft())
                    return
                if not cap.first_frame_at:
                    cap.first_frame_at = time.perf_counter()
                self._append(cap, pcm, zero=bool(np.max(np.abs(x)) <= 1))
        except Exception:
            log.exception("audio callback")

    def _append(self, cap: Capture, pcm: np.ndarray, zero: bool = False) -> None:
        cap.blocks.append(pcm)
        cap.samples += len(pcm)
        cap.zero_run_ms = cap.zero_run_ms + len(pcm) * 1000 // SR if zero else 0
        buf = np.concatenate([cap.remainder, pcm]) if len(cap.remainder) else pcm
        n = len(buf) // FRAME
        for i in range(n):
            fr = buf[i * FRAME:(i + 1) * FRAME]
            sp = self.vad.frame(fr)
            cap.vad.append(sp)
            if sp:
                cap.speech_frames += 1
                cap.silence_run_ms = 0
                cap.last_speech_ms = len(cap.vad) * FRAME_MS
            else:
                cap.silence_run_ms += FRAME_MS
                self._maybe_cut(cap)
        cap.remainder = buf[n * FRAME:].copy()

    def _maybe_cut(self, cap: Capture) -> None:
        after = float(self.s.get("recording.chunk_after_s", 25)) * SR
        pause = int(self.s.get("recording.chunk_pause_ms", 400))
        end_sample = len(cap.vad) * FRAME
        if cap.silence_run_ms >= pause and end_sample - cap.cut_at >= after and cap.speech_frames:
            cut = end_sample - (cap.silence_run_ms * SR // 1000) // 2
            if cut > cap.cut_at + SR:
                self.chunks.put((cap.sid, cap.cut_at, cut))
                cap.cut_at = cut


class FakeStream:
    """Feeds a WAV file through the real callback in 10 ms blocks at real-time pace (tests and demos)."""

    def __init__(self, path: str, rec: Recorder):
        self.rec = rec
        self.data = load_audio_file(path)
        self.pos = 0
        self.sid = None
        self.active = True
        self._t = threading.Thread(target=self._run, name="myna-fake-mic", daemon=True)
        self._t.start()

    def _run(self) -> None:
        block = SR // 100
        rng = np.random.default_rng()
        nxt = time.perf_counter()
        while self.active:
            cap = self.rec.cap
            sid = cap.sid if cap is not None else None
            if sid != self.sid:
                self.sid, self.pos = sid, 0
            if sid and self.pos < len(self.data):
                x = self.data[self.pos:self.pos + block]
                self.pos += block
                if len(x) < block:
                    x = np.concatenate([x, np.zeros(block - len(x), np.int16)])
            else:
                x = rng.integers(-3, 4, block).astype(np.int16)
            self.rec._cb(x.reshape(-1, 1), block, None, None)
            nxt += 0.01
            time.sleep(max(0.0, nxt - time.perf_counter()))

    def stop(self) -> None:
        self.active = False

    def close(self) -> None:
        self.active = False


# --- whole-clip helpers ------------------------------------------------------------------
def speech_bounds(cap_vad: list, pad_ms: int = 200) -> tuple[int, int] | None:
    if not any(cap_vad):
        return None
    first = cap_vad.index(True)
    last = len(cap_vad) - 1 - cap_vad[::-1].index(True)
    pad = pad_ms // FRAME_MS
    return max(0, first - pad) * FRAME, (min(len(cap_vad), last + 1 + pad)) * FRAME


def is_silent(pcm: np.ndarray, floor: float = 40.0) -> bool:
    """True when no 100 ms window reaches `floor` RMS (int16 scale): a muted or dead mic, where Whisper writes
    something anyway. Measured 7 Dec 2026: a dead-mic clip peaked at 13, the quietest real speech of 73 kept
    clips at 576."""
    win = SR // 10
    x = pcm.astype(np.float32)
    if len(x) < win:
        return not len(x) or float(np.sqrt(np.mean(x ** 2))) < floor
    n = len(x) // win
    return float(np.sqrt((x[:n * win].reshape(n, win) ** 2).mean(axis=1)).max()) < floor


def vad_frames(pcm: np.ndarray) -> list[bool]:
    v = Vad()
    return [v.frame(pcm[i:i + FRAME]) for i in range(0, len(pcm) - FRAME + 1, FRAME)]


def encode_flac(pcm: np.ndarray) -> bytes:
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, pcm.astype(np.int16), SR, format="FLAC", subtype="PCM_16")
    return buf.getvalue()


def decode_audio(data: bytes) -> np.ndarray:
    import soundfile as sf
    x, rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    return _to16k(x[:, 0], rate)


def load_audio_file(path) -> np.ndarray:
    import soundfile as sf
    x, rate = sf.read(str(path), dtype="float32", always_2d=True)
    return _to16k(x.mean(axis=1), rate)


def _to16k(x: np.ndarray, rate: int) -> np.ndarray:
    if rate != SR:
        x = Resampler(rate).process(x)
    return np.clip(x * 32768.0, -32768, 32767).astype(np.int16)
