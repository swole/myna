"""Orchestration: chords in, audio, transcription, cleanup or command, ordered insertion, History, recovery."""
from __future__ import annotations

import json
import logging
import math
import os
import struct
import sys
import threading
import time
import wave
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QProcess, QTimer, Signal
from PySide6.QtWidgets import QApplication

from . import gate, net
from . import win32 as w
from .audio import FRAME, SR, Capture, Recorder, decode_audio, encode_flac, is_silent, speech_bounds
from .cleanup import Cleaner, deterministic_fixes, han_count, post_fixes, shortcut_ok, spoken_punctuation
from .command import Commander, references_clipboard
from .config import (CONFIG_DIR, DATA_DIR, LATENCY_FILE, PKG_DIR, PROJECT_DIR, PROMPTS_DIR, Settings, State,
                     get_key, has_key)
from .context import Profiles, TargetContext, capture_foreground, foreground_process
from .history import History, Item, PendingStore, new_id
from .hotkeys import ChordMachine, HookThread, parse_keys
from .insert import InsertResult, Inserter, Selection
from .media import Media
from .stt import STT, STTError
from .vocab import Vocabulary

log = logging.getLogger("myna.app")

REASON_TEXT = {"changed": "Copied, press Ctrl+V", "admin": "Admin window, press Ctrl+V",
               "keys_held": "Copied, press Ctrl+V", "busy": "Copied, press Ctrl+V", "failed": "Copied, press Ctrl+V",
               "readonly": "Copied, press Ctrl+V", "interrupted": "Copied, press Ctrl+V"}


@dataclass
class Session:
    sid: str
    seq: int
    mode: str
    ctx: TargetContext
    profile: dict
    language: str
    t_tick: int
    t_perf: float
    lag_ms: int = 0
    handsfree: bool = False
    cap: Capture | None = None
    chunk_futs: list = field(default_factory=list)   # (start, end, Future[STTResult])
    pill_shown: bool = False
    media_paused: bool = False
    stop_perf: float = 0.0
    force_copy: str = ""
    selection: Selection | None = None
    sel_future: Future | None = None
    clip_text: str = ""
    timings: dict = field(default_factory=dict)
    began_pending: bool = False
    warned: bool = False
    seq_hook: int = 0
    last_flush: float = 0.0
    tailing: bool = False      # stopped by the user, still recording the stop tail
    from_bar: bool = False     # started by a click on the Myna bar


@dataclass
class Result:
    status: str                 # ok shortcut raw queued failed empty error
    text: str = ""
    raw: str = ""
    reason: str = ""
    action: str = "insert"      # insert replace copy
    language: str = ""
    instruction: str = ""
    gate: list = field(default_factory=list)
    timings: dict = field(default_factory=dict)


class Bridge(QObject):
    action = Signal(object)
    done = Signal(object)


class Myna(QObject):
    def __init__(self, qapp: QApplication, use_hook: bool = True):
        super().__init__()
        self.qapp = qapp
        self.started = time.time()
        self.s = Settings()
        self.state = State()
        self.vocab = Vocabulary()
        self.profiles = Profiles()
        self.history = History()
        self.pending = PendingStore()
        self.recorder = Recorder(self.s)
        self.stt = STT(self.s)
        self.cleaner = Cleaner(self.s, self.vocab)
        self.commander = Commander(self.s, self.cleaner)
        self.inserter = Inserter(self.s)
        self.media = Media()
        self.pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="myna-work")
        self.insert_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="myna-insert", initializer=_com_init)
        self.media_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="myna-media")
        self.bridge = Bridge()
        self.bridge.action.connect(self.on_action)
        self.bridge.done.connect(self._on_done)
        from .ui.pill import Pill
        from .ui.tray import Tray
        self.pill = Pill(self.s)
        self.pill.level_fn = lambda: self.recorder.level
        self.pill.clicked.connect(self.on_pill_click)
        self.pill.painted.connect(self._pill_painted)
        self.tray = Tray(self)
        self.hub = None
        self.private = bool(self.s.get("history.private_mode", False))
        self.paused = False
        self.language = self.s.get("language.override", "auto") or "auto"
        self.session: Session | None = None
        self.processing: dict[str, Session] = {}
        self.seq_next = 1
        self.insert_next = 1
        self.ready: dict[int, tuple] = {}
        self.last_text = ""
        self.deferred_flash = None
        self.offers: list[str] = []
        self.capture_cb = None
        self.queue_backoff = 30
        self._pill_wait: Session | None = None
        self.tick = QTimer(self, interval=100)
        self.tick.timeout.connect(self._on_tick)
        self.mic_timer = QTimer(self, singleShot=True)
        self.mic_timer.timeout.connect(self._close_mic)
        self.retry_timer = QTimer(self, singleShot=True)
        self.retry_timer.timeout.connect(self.retry_queue)
        self.reload_timer = QTimer(self, singleShot=True, interval=700)
        self.reload_timer.timeout.connect(self._reload_config)
        trim_s = float(os.environ.get("MYNA_TRIM_S") or self.s.get("ui.trim_idle_s", 20) or 0)
        self.trim_timer = QTimer(self, singleShot=True, interval=int(trim_s * 1000))
        self.trim_timer.timeout.connect(self._trim)
        self.trim_on = trim_s > 0
        self.hook = None
        if use_hook:
            self.hook = HookThread(self._make_machine(), self.bridge.action.emit, int(self.s.get("chords.mask_vk", 0xE8)))
            self.hook.accept_injected = os.environ.get("MYNA_ACCEPT_INJECTED") == "1"
        self._sounds = self._make_sounds()
        self._watch()
        self._net_watch()

    # --- lifecycle ------------------------------------------------------------------------------
    def start(self) -> None:
        self._sync_tray()
        self._pill_keys()
        self.tray.show()
        if self.hook:
            self.hook.start()
            self.hook.ready.wait(3.0)
            if self.hook.error:
                self.tray.set_state("error")
                self.pill.error("Keyboard hook blocked: see the log")
        self.pool.submit(self._warm_imports)
        if self.s.get("history.days"):
            try:
                self.history.purge(int(self.s.get("history.days", 30)))
            except Exception as e:
                log.warning("history purge failed: %s", e)
        self.pending.purge(float(self.s.get("history.audio_keep_hours", 24)))
        self.pending.purge_kept(float(self.s.get("history.keep_audio_hours", 0) or 0))
        QTimer.singleShot(1500, self._startup_checks)
        if not has_key("groq") or not self.state.get("welcomed"):
            self.state.set("welcomed", True)
            QTimer.singleShot(300, lambda: self.show_hub("home"))
        log.info("Myna started (python %s, hook=%s)", sys.version.split()[0], bool(self.hook))

    def _warm_imports(self) -> None:
        t0 = time.perf_counter()
        try:
            import anthropic  # noqa: F401  (3 s cold; do it before the first dictation needs it)
            import httpx2  # noqa: F401
            import soundfile  # noqa: F401
        except Exception as e:
            log.warning("warm import failed: %s", e)
        if self.language == "zh":
            from .cleanup import preload_opencc
            preload_opencc()
        log.info("imports warm in %.1f s", time.perf_counter() - t0)
        if self.trim_on:
            self.bridge.done.emit((lambda _r: self.trim_timer.start(), None, _done_future()))

    def _startup_checks(self) -> None:
        if not has_key("groq"):
            self.pill.error("Add your free Groq key to start", ("open_keys", "Add key"))
            self.tray.set_state("error")
        queued = {it.id for it in self.history.recent(limit=200) if it.status == "queued"}
        offers = [sid for sid, _ in self.pending.list() if sid not in queued]
        self.offers = offers
        self._next_offer()
        if queued and has_key("groq"):
            self.retry_timer.start(3000)

    def shutdown(self) -> None:
        if self.session is not None:
            self._stop(self.session, w.tick(), time.perf_counter(), force_copy="interrupted")
        if self.hook:
            self.hook.stop()
        self.tray.hide()
        self.recorder.close()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.insert_pool.shutdown(wait=False, cancel_futures=True)
        try:
            self.media.resume()
        except Exception:
            pass

    def quit(self) -> None:
        # exit(), because Qt 6's quit() first asks every window to close, and History and Settings
        # refuse (they hide instead), which silently cancels the quit
        self.qapp.exit(0)

    def restart(self) -> None:
        exe = sys.executable
        args = ["-X", "utf8", "-m", "myna", "--after", str(os.getpid())]
        QProcess.startDetached(exe, args, str(PROJECT_DIR))
        self.qapp.exit(0)

    # --- helpers ---------------------------------------------------------------------------------
    def _make_machine(self) -> ChordMachine:
        c = self.s.get("chords") or {}
        ignore = frozenset(str(x).strip().lower() for x in (c.get("ignore_apps") or []) if str(x).strip())
        m = ChordMachine(parse_keys(c.get("dictate")), parse_keys(c.get("alias")), parse_keys(c.get("command")),
                         parse_keys(c.get("paste_last")), alias_enabled=bool(c.get("alias_enabled", True)),
                         tap_ms=int(c.get("tap_ms", 300)), async_state=w.async_down,
                         solo=next(iter(parse_keys([c["solo_dictate"]])), None) if c.get("solo_dictate") else None,
                         ignore_fg=(lambda: foreground_process() in ignore) if ignore else None)
        m.paused = self.paused
        return m

    def apply_chords(self) -> None:
        if self.hook:
            try:
                self.hook.machine = self._make_machine()
            except ValueError as e:
                log.error("bad chord config: %s", e)
        self._pill_keys()

    def _pill_keys(self) -> None:
        from .hotkeys import pretty_keys
        try:
            self.pill.set_keys(pretty_keys(parse_keys(self.s.get("chords.dictate"))))
        except Exception:
            pass

    def _sync_tray(self) -> None:
        self.tray.sync(self.language, self.paused, self.private, bool(self.s.get("ui.show_bar", True)))

    def run_async(self, fn, cb=None, err=None) -> Future:
        fut = self.pool.submit(fn)
        fut.add_done_callback(lambda f: self.bridge.done.emit((cb, err, f)))
        return fut

    def _on_done(self, payload) -> None:
        cb, err, fut = payload
        try:
            res = fut.result()
        except Exception as e:
            log.exception("background job failed")
            if err:
                err(e)
            return
        if cb:
            try:
                cb(res)
            except Exception:
                log.exception("callback failed")

    def _language_for(self, profile: dict, ctx: TargetContext) -> str:
        if self.language in ("en", "zh"):
            return self.language
        lang = profile.get("language", "en")
        pats = self.s.get("language.auto_titles") or ["中文", "Chinese"]
        if any(p.lower() in (ctx.title or "").lower() for p in pats):
            lang = "auto"
        return lang

    @staticmethod
    def _badge(lang: str) -> str:
        return {"zh": "中文", "auto": "Auto"}.get(lang, "")

    def _flash_ok(self) -> bool:
        return self.session is None

    def _trim(self) -> None:
        busy = self.session is not None or self.processing or self.pill.active
        busy = busy or (self.hub is not None and self.hub.isVisible())
        if busy:
            self.trim_timer.start()
            return
        before = w.memory_mb()
        w.trim_working_set()
        log.info("idle: working set %.0f MB trimmed to %.0f MB (private %.0f MB)", before[0], w.memory_mb()[0], before[1])

    def _set_tray(self) -> None:
        if self.trim_on:
            self.trim_timer.start()
        if self.session is None and not self.processing and self.deferred_flash:
            kind, msg, fix = self.deferred_flash
            self.deferred_flash = None
            self._flash(kind, msg, fix)
        if self.session is not None:
            self.tray.set_state("recording")
        elif self.processing:
            self.tray.set_state("working")
        elif self.paused:
            self.tray.set_state("paused")
        elif not has_key("groq"):
            self.tray.set_state("error")
        else:
            self.tray.set_state("idle")

    def _make_sounds(self) -> dict:
        out = {}
        for name, (f0, f1) in {"start": (660.0, 880.0), "stop": (880.0, 620.0)}.items():
            p = DATA_DIR / f"{name}.wav"
            if not p.exists():
                try:
                    n = int(0.07 * 44100)
                    frames = bytearray()
                    for i in range(n):
                        t = i / 44100
                        f = f0 + (f1 - f0) * i / n
                        env = math.sin(math.pi * i / n) ** 2
                        frames += struct.pack("<h", int(0.12 * 32767 * env * math.sin(2 * math.pi * f * t)))
                    with wave.open(str(p), "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(44100)
                        wf.writeframes(bytes(frames))
                except OSError:
                    continue
            out[name] = str(p)
        return out

    def _sound(self, name: str) -> None:
        if not self.s.get("ui.sounds", False) or name not in self._sounds:
            return
        try:
            import winsound
            winsound.PlaySound(self._sounds[name], winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except Exception:
            pass

    # --- chords -------------------------------------------------------------------------------------
    def on_action(self, a) -> None:
        k = a.kind
        if k == "captured":
            cb, self.capture_cb = self.capture_cb, None
            if cb:
                cb(a.payload)
            return
        if k == "devices_changed":
            self.recorder.refresh_devices()
            return
        if k == "paste_last":
            self.paste_last()
            return
        sess = self.session
        if k == "start":
            if sess is not None and sess.tailing:  # a new press during the stop tail ends it now
                self._stop(sess, a.t, a.perf, sound=False)
            self._start(a)
        elif sess is None or a.seq != sess.seq_hook:
            return
        elif k == "mode":
            sess.mode = "command"
            self.pill.set_mode("command")
        elif k == "handsfree":
            sess.handsfree = True
            n = int(self.state.get("handsfree_count", 0))
            hint = "Esc to cancel" if n < int(self.s.get("ui.esc_hint_sessions", 3)) else ""
            self.state.set("handsfree_count", n + 1)
            self.pill.handsfree(hint)
        elif k == "abort":
            self._drop(sess, cancelled=False)
        elif k == "cancel":
            self._drop(sess, cancelled=True)
        elif k == "stop":
            self._begin_stop(sess, a.t, a.perf)
        elif k == "interrupt":
            self._stop(sess, a.t, a.perf, force_copy="interrupted")

    def _start(self, a) -> None:
        if self.session is not None:
            return
        ctx = capture_foreground()
        prof = self.profiles.match(ctx)
        lang = self._language_for(prof, ctx)
        sess = Session(sid=new_id(), seq=self.seq_next, mode=a.mode, ctx=ctx, profile=prof, language=lang,
                       t_tick=a.t, t_perf=a.perf, lag_ms=a.lag_ms)
        sess.seq_hook = a.seq
        self.seq_next += 1
        self.session = sess
        sess.cap = self.recorder.start(sess.sid)
        self.mic_timer.stop()
        self.run_async(self.recorder.ensure_open, lambda ok, s=sess: self._mic_opened(s, ok))
        QTimer.singleShot(int(self.s.get("chords.pill_delay_ms", 45)), lambda s=sess: self._show_pill(s))
        self.pool.submit(self.stt.warm_if_idle)
        if sess.mode == "dictate":  # never on this thread: the first call imports the SDK
            self.pool.submit(self.cleaner.prewarm_if_idle, lambda job: job())
        if han_count(ctx.title) or lang != "en":
            from .cleanup import preload_opencc
            self.pool.submit(preload_opencc)
        self.tick.start()
        self._set_tray()
        log.info("start %s mode=%s app=%s profile=%s lang=%s", sess.sid, sess.mode, ctx.process, prof["name"], lang)

    def _mic_opened(self, sess: Session, ok: bool) -> None:
        if not ok and self.session is sess:
            err = self.recorder.open_error or ""
            self._drop(sess, cancelled=False)
            self.pill.error("Mic not found" if "not found" in err.lower() or not err else "Mic not available",
                            ("open_mic", "Check mic"))

    def _show_pill(self, sess: Session) -> None:
        if self.session is not sess:
            return
        sess.pill_shown = True
        self._pill_wait = sess
        self.pill.warming(sess.mode, sess.ctx.monitor, self._badge(sess.language), from_bar=sess.from_bar)
        if sess.cap and sess.cap.first_frame_at:
            self.pill.listening()
        if sess.handsfree:
            self.pill.handsfree("")
        self._sound("start")
        if self.s.get("media.pause_music", True):
            sess.media_paused = True
            self.media_pool.submit(self.media.pause)

    def _pill_painted(self, perf: float) -> None:
        sess = self._pill_wait
        self._pill_wait = None
        if sess is not None:
            sess.timings["press_to_pill"] = round((perf - sess.t_perf) * 1000 + sess.lag_ms, 1)
            log.info("pill on screen %.0f ms after the press (hook lag %d ms)", sess.timings["press_to_pill"], sess.lag_ms)

    def _drop(self, sess: Session, cancelled: bool) -> None:
        self.recorder.stop()
        self.session = None
        self.tick.stop()
        if sess.media_paused:
            self.media_pool.submit(self.media.resume)
        self.pending.delete(sess.sid)
        self._settle(sess.seq)
        if cancelled:
            self.pill.cancelled()
        elif sess.pill_shown:
            self.pill.hide_now()
        self.schedule_mic_close()
        self._set_tray()
        log.info("%s %s", "cancel" if cancelled else "abort", sess.sid)

    def _on_tick(self) -> None:
        sess = self.session
        if sess is None or sess.cap is None:
            self.tick.stop()
            return
        cap = sess.cap
        now = time.perf_counter()
        el = now - sess.t_perf
        if cap.first_frame_at and self.pill.state == "warming":
            self.pill.listening()
        if sess.handsfree:
            self.pill.set_elapsed(int(el))
        rec = self.s.get("recording") or {}
        if not cap.first_frame_at and el > 3.0:
            self._drop(sess, cancelled=False)
            self.pill.error("Mic not responding", ("open_mic", "Check mic"))
            return
        if cap.first_frame_at and cap.zero_run_ms >= float(rec.get("muted_after_s", 1.5)) * 1000 and cap.speech_frames == 0:
            self._drop(sess, cancelled=False)
            self.pill.error("Mic seems muted", ("open_mic", "Check mic"))
            return
        if cap.first_frame_at and self.recorder.stalled(1.5):
            log.warning("mic stopped delivering audio mid-recording")
            self._stop(sess, w.tick(), now)
            return
        if sess.handsfree and cap.silence_run_ms >= float(rec.get("handsfree_silence_stop_s", 60)) * 1000:
            log.info("hands-free auto-stop after silence")
            self._stop(sess, w.tick(), now)
            return
        if el >= float(rec.get("max_minutes", 10)) * 60:
            self._stop(sess, w.tick(), now)
            return
        if not sess.warned and el >= float(rec.get("warn_minutes", 9)) * 60:
            sess.warned = True
            if sess.handsfree:
                self.pill.hint = "Stops at 10:00"
                self.pill._retarget()
        if now - sess.last_flush >= 1.0:
            sess.last_flush = now
            self._flush_pending(sess)
        while True:
            try:
                sid, a, b = self.recorder.chunks.get_nowait()
            except Exception:
                break
            if sid == sess.sid:
                self._send_chunk(sess, a, b)

    def _flush_pending(self, sess: Session) -> None:
        try:
            if not sess.began_pending:
                self.pending.begin(sess.sid, self._meta(sess))
                sess.began_pending = True
            pcm = self.recorder.take_new(sess.cap)
            if len(pcm):
                self.pending.append(sess.sid, pcm.tobytes())
        except Exception as e:
            log.warning("pending flush failed: %s", e)

    def _meta(self, sess: Session) -> dict:
        return {"ts": time.time(), "mode": sess.mode, "process": sess.ctx.process, "profile": sess.profile["name"],
                "language": sess.language}

    def _send_chunk(self, sess: Session, a: int, b: int) -> None:
        prev = sess.chunk_futs[-1][2] if sess.chunk_futs else None
        pcm = self.recorder.read(sess.cap, a, b)

        def job(pcm=pcm, prev=prev, sess=sess):
            tail = ""
            if prev is not None:
                try:
                    tail = prev.result(timeout=30).text[-220:]
                except Exception:
                    tail = ""
            flac = encode_flac(pcm)
            return self.stt.transcribe(flac, len(pcm) / SR, self._whisper_lang(sess.language),
                                       self.vocab.whisper_hint(sess.profile["name"], int(self.s.get("stt.hint_chars", 700)), tail))

        sess.chunk_futs.append((a, b, self.pool.submit(job)))
        log.info("chunk %d sent (%.1f s)", len(sess.chunk_futs), (b - a) / SR)

    @staticmethod
    def _whisper_lang(lang: str) -> str | None:
        return {"en": "en", "zh": "zh"}.get(lang)

    # --- stop and process ------------------------------------------------------------------------
    def _begin_stop(self, sess: Session, t_tick: int, perf: float) -> None:
        """User stop: keep the mic recording for the stop tail so a last word said on the stop survives."""
        if sess.tailing:
            return
        tail_ms = int(self.s.get("recording.stop_tail_ms", 2000) or 0)
        if tail_ms <= 0 or sess.cap is None:
            self._stop(sess, t_tick, perf)
            return
        sess.tailing = True
        self._sound("stop")
        log.info("stop %s: recording a %d ms tail", sess.sid, tail_ms)
        QTimer.singleShot(tail_ms, lambda s=sess: self._end_tail(s))

    def _end_tail(self, sess: Session) -> None:
        if self.session is sess and sess.tailing:
            self._stop(sess, w.tick(), time.perf_counter(), sound=False)

    def _stop(self, sess: Session, t_tick: int, perf: float, force_copy: str = "", sound: bool = True) -> None:
        if sess.tailing and sound:  # an auto-stop or interrupt landed during the tail: its stop sound already played
            sound = False
        cap = self.recorder.stop()
        self.session = None
        self.tick.stop()
        sess.stop_perf = perf or time.perf_counter()
        sess.force_copy = force_copy
        if sess.media_paused:
            self.media_pool.submit(self.media.resume)
        if sound:
            self._sound("stop")
        self.schedule_mic_close()
        cap = cap or sess.cap
        if cap is None or cap.speech_ms < int(self.s.get("recording.min_speech_ms", 300)):
            self.pending.delete(sess.sid)
            self._settle(sess.seq)
            if sess.pill_shown or cap is not None:
                self.pill.error("No speech heard")
            self._set_tray()
            log.info("stop %s: no speech (%d ms)", sess.sid, cap.speech_ms if cap else 0)
            return
        sess.cap = cap
        self.processing[sess.sid] = sess
        if not sess.pill_shown:
            self.pill.warming(sess.mode, sess.ctx.monitor, self._badge(sess.language))
        self.pill.working("Transcribing" if cap.seconds > 20 else "Writing")
        if sess.mode == "command":
            sess.sel_future = self.insert_pool.submit(self._grab_selection, sess)
        self._set_tray()
        self.run_async(lambda: self._process(sess), lambda res, s=sess: self._processed(s, res),
                       lambda e, s=sess: self._processed(s, Result("error", reason=type(e).__name__)))

    def _grab_selection(self, sess: Session) -> Selection:
        try:
            sess.clip_text = self.inserter.clipboard_text()
        except Exception:
            sess.clip_text = ""
        try:
            return self.inserter.grab_selection(sess.ctx, sess.profile)
        except Exception as e:
            log.warning("selection grab failed: %s", e)
            return Selection()

    def _process(self, sess: Session) -> Result:
        """Worker thread: audio to text, text to the final result. Never touches Qt."""
        t = {}
        cap = sess.cap
        t0 = time.perf_counter()
        pcm_all = cap.pcm()
        tail_start = cap.cut_at if sess.chunk_futs else 0
        vad_tail = cap.vad[tail_start // FRAME:]
        bounds = speech_bounds(vad_tail)
        a, b = (tail_start + bounds[0], tail_start + bounds[1]) if bounds else (tail_start, len(pcm_all))
        if sess.chunk_futs:
            a = tail_start
        tail_pcm = pcm_all[a:b]
        flac = encode_flac(tail_pcm)
        t["encode"] = round((time.perf_counter() - t0) * 1000)
        t["audio_s"] = round(len(pcm_all) / SR, 1)
        try:
            whole = encode_flac(pcm_all[(speech_bounds(cap.vad) or (0, len(pcm_all)))[0]:]) if sess.chunk_futs else flac
            self.pending.finalize(sess.sid, whole, self._meta(sess))
        except Exception as e:
            log.warning("pending finalize failed: %s", e)
        lang = self._whisper_lang(sess.language)
        t1 = time.perf_counter()
        try:
            texts = []
            prev_text = detected = ""
            for _a, _b, fut in sess.chunk_futs:
                r = fut.result(timeout=60)
                texts.append(r.text)
                prev_text, detected = r.text, r.language
            floor = float(self.s.get("stt.silence_rms", 40) or 0)
            if floor and is_silent(tail_pcm, floor):
                # a dead or muted mic: Whisper would invent text (and copy vocabulary names) from nothing
                log.info("stt skipped: %.1f s of near-silence", len(tail_pcm) / SR)
            else:
                hint = self.vocab.whisper_hint(sess.profile["name"], int(self.s.get("stt.hint_chars", 700)), prev_text[-220:])
                tail_s = len(tail_pcm) / SR
                # a short tail of a long ramble is not the near-silence clip the phantom-phrase guard is for
                res = self.stt.transcribe(flac, max(tail_s, 2.5) if sess.chunk_futs else tail_s, lang, hint)
                texts.append(res.text)
                detected = res.language
        except STTError as e:
            t["stt"] = round((time.perf_counter() - t1) * 1000)
            if e.kind in ("nokey", "auth"):
                return Result("failed", reason=e.kind, timings=t)
            return Result("queued", reason=e.kind, timings=t)
        except Exception as e:
            log.exception("transcription failed")
            return Result("queued", reason=type(e).__name__, timings=t)
        t["stt"] = round((time.perf_counter() - t1) * 1000)
        joiner = "" if han_count("".join(texts)) > len("".join(texts)) / 3 else " "
        raw = joiner.join(x.strip() for x in texts if x and x.strip()).strip()
        if not raw:
            return Result("empty", timings=t)
        return self._finish_text(sess, raw, detected, t)

    def _finish_text(self, sess: Session, raw: str, detected: str, t: dict) -> Result:
        fixed, info = deterministic_fixes(raw, self.vocab)
        prof = sess.profile
        lang = sess.language if sess.language != "auto" else ("zh" if detected == "zh" else "auto")
        if sess.mode == "command":
            return self._run_command(sess, raw, fixed, t)
        t2 = time.perf_counter()
        cfg = self.s.get("cleanup") or {}
        status, reason = "shortcut", ""
        if self.cleaner.engine() in ("off", "none") or shortcut_ok(fixed, self.vocab, prof, int(cfg.get("shortcut_words", 4)),
                                                                     int(cfg.get("shortcut_cjk_chars", 8))):
            text = spoken_punctuation(fixed)
        else:
            cr = self.cleaner.clean(fixed, prof, sess.ctx, lang)
            t["cleanup"] = cr.ms
            if cr.status == "ok":
                text, status = cr.text, "ok"
            else:
                text, status, reason = spoken_punctuation(fixed), "raw", cr.reason
        text = post_fixes(text, prof)
        hits = gate.introduced(text, raw)
        if hits:
            log.info("voice gate flags on %s: %s", sess.sid, sorted({h[0] for h in hits}))
        try:
            self.vocab.learn(raw, text)
        except Exception:
            pass
        t["post"] = round((time.perf_counter() - t2) * 1000)
        return Result(status, text, raw, reason, "insert", detected, gate=hits, timings=t)

    def _run_command(self, sess: Session, raw: str, instruction: str, t: dict) -> Result:
        t2 = time.perf_counter()
        sel = Selection()
        if sess.sel_future is not None:
            try:
                sel = sess.sel_future.result(timeout=6)
            except Exception:
                sel = Selection()
        sess.selection = sel
        clip = sess.clip_text if references_clipboard(instruction) else ""
        cr = self.commander.run(instruction, sel.text, clip, sess.ctx, sess.profile)
        t["command"] = round((time.perf_counter() - t2) * 1000)
        if cr.status != "ok":
            return Result("error", raw=raw, reason=cr.reason, instruction=instruction, timings=t)
        action = cr.action
        if action in ("replace", "insert") and sel.readonly:
            action = "copy"
        if action == "replace" and not sel.text:
            action = "insert"
        return Result("ok", cr.text, raw, "", action, instruction=instruction, gate=cr.gate, timings=t)

    # --- ordered delivery ----------------------------------------------------------------------------
    def _processed(self, sess: Session, res: Result) -> None:
        self.ready[sess.seq] = (sess, res)
        self._drain()

    def _settle(self, seq: int) -> None:
        self.ready[seq] = (None, None)
        self._drain()

    def _drain(self) -> None:
        while self.insert_next in self.ready:
            sess, res = self.ready.pop(self.insert_next)
            self.insert_next += 1
            if sess is not None:
                try:
                    self._deliver(sess, res)
                except Exception:
                    log.exception("deliver failed")
                    self.processing.pop(sess.sid, None)

    def _deliver(self, sess: Session, res: Result) -> None:
        sess.timings.update(res.timings)
        if res.status == "queued":
            self._save(sess, res, "queued")
            self.processing.pop(sess.sid, None)
            self._flash("error", "Offline, saved for later")
            self.queue_backoff = 30
            self.retry_timer.start(self.queue_backoff * 1000)
            self._set_tray()
            return
        if res.status == "failed":
            self._save(sess, res, "queued")
            self.processing.pop(sess.sid, None)
            self._flash("error", "Add your free Groq key" if res.reason == "nokey" else "Groq didn't accept your key",
                        ("open_keys", "Fix it"))
            self._set_tray()
            return
        if res.status == "empty":
            self.pending.delete(sess.sid)
            self.processing.pop(sess.sid, None)
            self._flash("error", "No speech heard")
            self._set_tray()
            return
        if res.status == "error":
            self.processing.pop(sess.sid, None)
            self._save(sess, res, "failed")
            msg = {"nokey": "Add your free Groq key", "auth": "A key was rejected",
                   "offline": "Offline, saved for later", "timeout": "Command timed out"}.get(res.reason, "Command failed")
            self._flash("error", msg, ("open_keys", "Fix it") if res.reason in ("nokey", "auth") else None)
            self.pending.delete(sess.sid) if res.reason not in ("offline",) else None
            self._set_tray()
            return
        sel = sess.selection or Selection()
        collapse = res.action == "insert" and bool(sel.text) and not sel.readonly
        if res.action == "copy" or sess.force_copy:
            fut = self.insert_pool.submit(self.inserter.copy_only, res.text)
            reason = sess.force_copy or ("readonly" if sel.readonly else "")
        else:
            fut = self.insert_pool.submit(self.inserter.insert, res.text, sess.ctx, sess.profile, collapse)
            reason = ""
        fut.add_done_callback(lambda f, s=sess, r=res, why=reason: self.bridge.done.emit(
            (lambda ir, s=s, r=r, why=why: self._inserted(s, r, ir, why), None, f)))

    def _inserted(self, sess: Session, res: Result, ir: InsertResult, why: str = "") -> None:
        self.processing.pop(sess.sid, None)
        sess.timings["insert"] = ir.ms
        if ir.at:
            sess.timings["release_to_text"] = round((ir.at - sess.stop_perf) * 1000)
        status = ir.status if ir.status != "pasted" or res.status != "raw" else "raw"
        self._save(sess, res, status if ir.status != "copied" else "copied")
        self.pending.keep(sess.sid, 0 if self.private else float(self.s.get("history.keep_audio_hours", 0) or 0))
        self.last_text = res.text
        if ir.status in ("pasted", "typed"):
            if self._flash_ok():
                if res.status == "raw" and res.reason in ("timeout", "offline", "rate_limit"):
                    self.pill.info("Pasted as heard (cleanup was slow)")
                else:
                    self.pill.done(res.text)
        else:
            self._flash("copied", REASON_TEXT.get(ir.reason or why, "Copied, press Ctrl+V"))
        self._log_latency(sess, res)
        self._set_tray()
        log.info("done %s status=%s/%s timings=%s", sess.sid, res.status, ir.status + (f":{ir.reason or why}" if (ir.reason or why) else ""), sess.timings)

    def _flash(self, kind: str, msg: str, fix=None) -> None:
        if not self._flash_ok():
            self.deferred_flash = (kind, msg, fix)
            return
        if kind == "error":
            self.pill.error(msg, fix)
        else:
            getattr(self.pill, kind)(msg)

    def _save(self, sess: Session, res: Result, status: str) -> None:
        if self.private:
            return
        meta = {"reason": res.reason, "gate": res.gate[:10], "result": res.status}
        if sess.selection is not None:
            meta["selection_method"] = sess.selection.method
        item = Item(id=sess.sid, ts=time.time(), app=sess.ctx.process, profile=sess.profile["name"], mode=sess.mode,
                    language=res.language or sess.language, status=status, title=sess.ctx.title, raw=res.raw,
                    cleaned=res.text, instruction=res.instruction,
                    selection=(sess.selection.text[:4000] if sess.selection else ""), timings=sess.timings, meta=meta)
        try:
            self.history.add(item)
        except Exception as e:
            log.warning("history write failed: %s", e)
        if sess.mode == "dictate" and status in ("pasted", "typed", "copied", "raw"):
            self._count(res.text, float(sess.timings.get("audio_s") or 0))
        if self.hub is not None:
            self.hub.refresh_history()

    def _count(self, text: str, audio_s: float) -> None:
        """Running totals for the Home page: words, seconds spoken, and the days you dictated."""
        from datetime import date
        words = len((text or "").split()) + int(han_count(text or "") / 1.6)
        st = self.state
        days = list(st.get("days_used") or [])
        today = date.today().isoformat()
        if today not in days:
            days = (days + [today])[-400:]
        try:
            st.update({"words_total": int(st.get("words_total", 0) or 0) + words,
                       "audio_total_s": round(float(st.get("audio_total_s", 0) or 0) + audio_s, 1),
                       "days_used": days})
        except OSError as e:
            log.warning("stats write failed: %s", e)

    def stats(self) -> dict:
        from datetime import date, timedelta
        st = self.state
        days = set(st.get("days_used") or [])
        streak, d = 0, date.today()
        if d.isoformat() not in days:
            d -= timedelta(days=1)  # a streak survives until the end of today
        while d.isoformat() in days:
            streak += 1
            d -= timedelta(days=1)
        return {"words": int(st.get("words_total", 0) or 0), "audio_s": float(st.get("audio_total_s", 0) or 0),
                "streak": streak, "days": len(days)}

    def _log_latency(self, sess: Session, res: Result) -> None:
        rec = {"ts": time.time(), "mode": sess.mode, "status": res.status, **sess.timings}
        try:
            with open(LATENCY_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        except OSError:
            pass

    # --- pill clicks: recovery offers -----------------------------------------------------------
    def on_pill_click(self, bid: str) -> None:
        if bid == "talk":
            self.start_from_bar()
            return
        if bid == "menu":
            self._bar_menu()
            return
        if bid == "stop":
            sess = self.session
            if sess is not None and self.hook is not None:
                a = self.hook.machine.stop_free(w.tick())
                if a is not None:
                    a.perf = time.perf_counter()
                    self.on_action(a)
            return
        if bid in ("open_keys", "open_mic"):
            self.show_hub("settings", "keys" if bid == "open_keys" else "mic")
            return
        if bid in ("paste", "copy", "discard") and self.offers:
            sid = self.offers.pop(0)
            if bid == "discard":
                self.pending.delete(sid)
                QTimer.singleShot(400, self._next_offer)
                return
            ctx = capture_foreground() if bid == "paste" else None
            self.pill.working("Writing")
            self.run_async(lambda: self._recover(sid), lambda res, s=sid, c=ctx, b=bid: self._recovered(s, res, c, b),
                           lambda e: self.pill.error("Could not read that recording"))

    def _next_offer(self) -> None:
        while self.offers:
            sid = self.offers[0]
            loaded = self.pending.load(sid)
            if loaded is None or not loaded[1]:
                self.pending.delete(sid)
                self.offers.pop(0)
                continue
            meta = loaded[2]
            when = time.strftime("%H:%M", time.localtime(meta.get("ts", time.time())))
            n = len(self.offers)
            lead = f"{n} unsent dictations, first from {when}" if n > 1 else f"1 unsent dictation from {when}"
            self.pill.offer(lead, [("paste", "Paste"), ("copy", "Copy"), ("discard", "Discard")])
            return

    def _recover(self, sid: str):
        kind, data, meta = self.pending.load(sid)
        import numpy as np
        pcm = decode_audio(data) if kind == "flac" else np.frombuffer(data, dtype=np.int16)
        flac = encode_flac(pcm) if kind != "flac" else data
        prof = self.profiles.get(meta.get("profile", "general"))
        lang = meta.get("language", "en")
        res = self.stt.transcribe(flac, len(pcm) / SR, self._whisper_lang(lang), self.vocab.whisper_hint(prof["name"]))
        fixed, _ = deterministic_fixes(res.text, self.vocab)
        if not fixed:
            return meta, res.text, ""
        cr = self.cleaner.clean(fixed, prof, None, lang)
        text = post_fixes(cr.text if cr.status == "ok" else spoken_punctuation(fixed), prof)
        return meta, res.text, text

    def _recovered(self, sid: str, res, ctx, how: str) -> None:
        meta, raw, text = res
        if not text:
            self.pending.delete(sid)
            self.pill.error("No speech in that recording")
            QTimer.singleShot(1500, self._next_offer)
            return
        prof = self.profiles.match(ctx) if ctx else self.profiles.get("general")
        item = Item(id=sid, ts=meta.get("ts", time.time()), app=meta.get("process", ""), profile=meta.get("profile", ""),
                    mode="dictate", language=meta.get("language", ""), status="copied", raw=raw, cleaned=text,
                    meta={"recovered": True})
        if not self.private:
            self.history.add(item)
        self.pending.delete(sid)
        self.last_text = text
        if how == "paste" and ctx is not None:
            fut = self.insert_pool.submit(self.inserter.insert, text, ctx, prof, False)
        else:
            fut = self.insert_pool.submit(self.inserter.copy_only, text)
        fut.add_done_callback(lambda f: self.bridge.done.emit((lambda ir: (
            self.pill.done(text) if ir.status == "pasted" else self.pill.copied(),
            QTimer.singleShot(1600, self._next_offer)), None, f)))

    # --- offline queue ----------------------------------------------------------------------------
    def _net_watch(self) -> None:
        try:
            from PySide6.QtNetwork import QNetworkInformation
            if QNetworkInformation.loadDefaultBackend():
                ni = QNetworkInformation.instance()
                ni.reachabilityChanged.connect(self._reachability)
        except Exception as e:
            log.info("network information unavailable: %s", e)

    def _reachability(self, r) -> None:
        from PySide6.QtNetwork import QNetworkInformation
        if r == QNetworkInformation.Reachability.Online:
            self.retry_timer.start(2000)

    def retry_queue(self) -> None:
        queued = [it for it in self.history.recent(limit=200) if it.status == "queued"]
        if not queued:
            return
        if not has_key("groq"):
            return

        def job():
            done = []
            for it in reversed(queued):
                loaded = self.pending.load(it.id)
                if loaded is None:
                    self.history.update(it.id, status="failed")
                    continue
                kind, data, meta = loaded
                import numpy as np
                pcm = decode_audio(data) if kind == "flac" else np.frombuffer(data, dtype=np.int16)
                flac = data if kind == "flac" else encode_flac(pcm)
                prof = self.profiles.get(it.profile or "general")
                try:
                    r = self.stt.transcribe(flac, len(pcm) / SR, self._whisper_lang(it.language),
                                            self.vocab.whisper_hint(prof["name"]))
                except STTError:
                    return done, False
                fixed, _ = deterministic_fixes(r.text, self.vocab)
                if it.mode == "command":
                    text = fixed
                else:
                    cr = self.cleaner.clean(fixed, prof, None, it.language or "en") if fixed else None
                    text = post_fixes(cr.text if cr and cr.status == "ok" else spoken_punctuation(fixed), prof)
                self.history.update(it.id, raw=r.text, cleaned=text, status="copied")
                self.pending.delete(it.id)
                done.append(text)
            return done, True

        def finished(res):
            done, ok = res
            if done:
                last = done[-1]
                self.last_text = last
                self.insert_pool.submit(self.inserter.copy_only, last)
                msg = "Offline dictation ready, copied" if len(done) == 1 else f"{len(done)} offline dictations ready, last one copied"
                self._flash("info", msg)
                if self.hub is not None:
                    self.hub.refresh_history()
            if not ok:
                self.queue_backoff = min(600, self.queue_backoff * 2)
                self.retry_timer.start(self.queue_backoff * 1000)

        self.run_async(job, finished)

    # --- mic ---------------------------------------------------------------------------------------
    def schedule_mic_close(self) -> None:
        secs = float(self.s.get("recording.mic_keep_open_s", 30))
        self.mic_timer.start(int(max(0.0, secs) * 1000))

    def _close_mic(self) -> None:
        if self.session is None and not (self.hub is not None and self.hub.isVisible() and self.hub.settings.mic_active):
            self.recorder.close()

    # --- tray and windows --------------------------------------------------------------------------
    def paste_last(self) -> None:
        text = self.last_text
        if not text:
            it = self.history.last_text()
            text = it.text if it else ""
        if not text:
            self.pill.info("Nothing to paste yet")
            return
        ctx = capture_foreground()
        prof = self.profiles.match(ctx)
        fut = self.insert_pool.submit(self.inserter.insert, text, ctx, prof, False)
        fut.add_done_callback(lambda f: self.bridge.done.emit((lambda ir: (
            self.pill.done(text) if ir.status == "pasted" else self.pill.copied(REASON_TEXT.get(ir.reason, "Copied, press Ctrl+V"))), None, f)))

    def set_language(self, code: str) -> None:
        self.language = code
        self.s.set("language.override", code)
        self._sync_tray()
        if code == "zh":
            from .cleanup import preload_opencc
            self.pool.submit(preload_opencc)
        self.pill.info({"auto": "Language: per app", "en": "Language: English", "zh": "语言：中文"}[code])

    def set_paused(self, on: bool) -> None:
        self.paused = bool(on)
        if self.hook:
            self.hook.machine.paused = self.paused
        self._sync_tray()
        self._set_tray()
        self.pill.info("Myna is paused" if on else "Myna is back, hold your shortcut to talk")
        if self.hub is not None:
            self.hub.sidebar.refresh()

    def set_private(self, on: bool) -> None:
        self.private = bool(on)
        self.s.set("history.private_mode", self.private)
        self._sync_tray()
        if self.hub is not None and self.hub.isVisible():
            self.hub.settings.load_values()

    def set_show_bar(self, on: bool) -> None:
        self.s.set("ui.show_bar", bool(on))
        self.pill.set_idle_bar(bool(on))
        self._sync_tray()
        if self.hub is not None and self.hub.isVisible():
            self.hub.settings.load_values()

    def start_from_bar(self) -> None:
        """A click on the idle bar: start a hands-free dictation into whatever app has focus."""
        if self.session is not None or self.paused or self.hook is None:
            return
        if not has_key("groq"):
            self.pill.error("Add your free Groq key to start", ("open_keys", "Add key"))
            return
        a = self.hook.machine.start_free(w.tick())
        if a is None:
            return
        a.perf = time.perf_counter()
        self.on_action(a)
        if self.session is not None:
            self.session.from_bar = True
            from .hotkeys import Action
            self.on_action(Action("handsfree", a.mode, a.t, a.seq, perf=a.perf))

    def _bar_menu(self) -> None:
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QMenu
        from .ui.theme import stylesheet, tokens, ui_font
        m = QMenu()
        m.setFont(ui_font(13))
        m.setStyleSheet(stylesheet(tokens()))
        m.addAction("Hide for 1 hour").triggered.connect(lambda: self.pill.snooze(3600))
        m.addAction("Hide the bar").triggered.connect(lambda: self.set_show_bar(False))
        m.addSeparator()
        m.addAction("Open Myna").triggered.connect(lambda: self.show_hub("home"))
        m.exec(QCursor.pos())

    def show_hub(self, page: str = "home", tab: str = "") -> None:
        if self.hub is None:
            from .ui import theme
            from .ui.hub import Hub
            theme.set_theme_pref(str(self.s.get("ui.theme", "system")))
            self.hub = Hub(self)
        self.hub.go(page, tab)
        self.hub.show()
        self.hub.showNormal() if self.hub.isMinimized() else None
        self.hub.raise_()
        self.hub.activateWindow()

    def rebuild_hub(self, page: str = "home") -> None:
        """Throw the window away and build it again (after a theme change)."""
        old = self.hub
        geo = old.geometry() if old is not None else None
        self.hub = None
        if old is not None:
            old.hide()
            old.deleteLater()
        self.show_hub(page)
        if geo is not None:
            self.hub.setGeometry(geo)

    def show_history(self) -> None:
        self.show_hub("home")

    def show_settings(self) -> None:
        self.show_hub("settings")

    def begin_chord_capture(self, cb) -> None:
        self.capture_cb = cb
        if self.hook:
            self.hook.machine.begin_capture()

    def keys_changed(self, name: str) -> None:
        if name == "anthropic":
            self.cleaner._client = None
        self._set_tray()

    def test_key(self, name: str) -> tuple[bool, str]:
        try:
            if name == "groq":
                return self.stt.groq.test()
            if name == "anthropic":
                cl = self.cleaner.client()
                if cl is None:
                    return False, "Not set"
                cl.with_options(timeout=10.0).models.retrieve(self.s.get("cleanup.model", "claude-haiku-5-5"))
                return True, "Works"
            if name == "openai":
                key = get_key("openai")
                r = net.http_client(10).get("https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {key}"})
                return r.status_code == 200, "Works" if r.status_code == 200 else f"HTTP {r.status_code}"
        except Exception as e:
            from .cleanup import classify_error
            return False, {"auth": "Key rejected", "offline": "No connection"}.get(classify_error(e), type(e).__name__)
        return False, "Unknown"

    # --- history actions ------------------------------------------------------------------------------
    def rerun_cleanup(self, item_id: str) -> None:
        it = self.history.get(item_id)
        if it is None:
            return

        def job():
            prof = self.profiles.get(it.profile or "general")
            fixed, _ = deterministic_fixes(it.raw, self.vocab)
            cr = self.cleaner.clean(fixed, prof, TargetContext(process=it.app, title=it.title), it.language or "en")
            text = post_fixes(cr.text if cr.status == "ok" else fixed, prof)
            self.history.update(item_id, cleaned=text, edited=None)
            return cr.status

        def done(status):
            if self.hub is not None:
                self.hub.refresh_history()
            if status != "ok":
                self.pill.error("Cleanup failed, kept what you said")

        self.run_async(job, done, lambda e: self.hub is not None and self.hub.refresh_history())

    # --- settings helpers ----------------------------------------------------------------------------
    @staticmethod
    def startup_link() -> Path:
        return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Myna.lnk"

    def start_at_login(self) -> bool:
        return self.startup_link().exists()

    def set_start_at_login(self, on: bool) -> None:
        link = self.startup_link()
        if not on:
            try:
                link.unlink()
            except FileNotFoundError:
                pass
            return
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe") if exe.name.lower() == "python.exe" else exe
        try:
            import win32com.client
            sh = win32com.client.Dispatch("WScript.Shell")
            sc = sh.CreateShortcut(str(link))
            sc.TargetPath = str(pyw)
            sc.Arguments = f'-X utf8 -X pycache_prefix="{DATA_DIR / "pycache"}" -m myna'
            sc.WorkingDirectory = str(PROJECT_DIR)
            sc.Description = "Myna dictation"
            sc.Save()
        except Exception as e:
            log.error("could not create the Startup shortcut: %s", e)

    def latency_stats(self) -> dict:
        try:
            lines = LATENCY_FILE.read_text(encoding="utf-8").splitlines()[-100:]
        except OSError:
            return {}
        recs = []
        for line in lines:
            try:
                recs.append(json.loads(line))
            except ValueError:
                pass
        out = {}
        for k in ("press_to_pill", "stt", "cleanup", "command", "insert", "release_to_text"):
            vals = sorted(r[k] for r in recs if isinstance(r.get(k), (int, float)))
            if vals:
                p50 = vals[len(vals) // 2]
                p90 = vals[min(len(vals) - 1, int(math.ceil(len(vals) * 0.9)) - 1)]
                out[k] = (int(p50), int(p90), len(vals))
        return out

    def month_spend(self):
        return net.month_spend(self.s.get("prices") or {})

    def diagnostics(self) -> str:
        hk = self.hook
        bits = [f"Python {sys.version.split()[0]}", f"data in {DATA_DIR}"]
        if hk:
            bits.append(f"keyboard hook {'ok' if not hk.error else hk.error}, reinstalled {hk.reinstalls} times")
        bits.append(f"pill hidden from capture: {self.pill.capture_hidden}")
        return ", ".join(bits)

    # --- file watching -----------------------------------------------------------------------------
    def _watch(self) -> None:
        self.watcher = QFileSystemWatcher(self)
        self._code_files = [str(p) for p in PKG_DIR.rglob("*.py")]
        self._cfg_files = [str(p) for p in list(CONFIG_DIR.glob("*.yaml")) + list(PROMPTS_DIR.glob("*.md"))
                           + [str(DATA_DIR / "settings.yaml"), str(DATA_DIR / "dictionary.yaml")] if Path(p).exists()]
        self._stamps = {}
        for p in self._code_files + self._cfg_files:
            self.watcher.addPath(p)
            self._stamps[p] = self._stamp(p)
        for d in (PKG_DIR, PKG_DIR / "ui", CONFIG_DIR, PROMPTS_DIR):
            self.watcher.addPath(str(d))
        self.watcher.fileChanged.connect(self._file_changed)
        self.watcher.directoryChanged.connect(self._dir_changed)

    @staticmethod
    def _stamp(path: str):
        try:
            st = os.stat(path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _file_changed(self, path: str) -> None:
        if os.path.exists(path) and path not in self.watcher.files():
            self.watcher.addPath(path)
        stamp = self._stamp(path)
        if stamp == self._stamps.get(path):
            return  # a sync client touched attributes only
        self._stamps[path] = stamp
        if path.endswith(".py"):
            if stamp and stamp[0] / 1e9 > self.started + 2:
                self.tray.update_ready(True)
        else:
            self.reload_timer.start()

    def _dir_changed(self, path: str) -> None:
        changed = False
        for p in list(Path(path).glob("*.py")) + list(Path(path).glob("*.yaml")) + list(Path(path).glob("*.md")):
            sp = str(p)
            if sp not in self.watcher.files():
                self.watcher.addPath(sp)
            stamp = self._stamp(sp)
            if stamp != self._stamps.get(sp):
                self._stamps[sp] = stamp
                changed = changed or not sp.endswith(".py")
        if changed:
            self.reload_timer.start()

    def _reload_config(self) -> None:
        before = json.dumps(self.s.get("chords"), sort_keys=True)

        def work():  # YAML parsing stays off the UI thread
            self.s.reload()
            self.profiles.load()
            self.vocab.load()
            return json.dumps(self.s.get("chords"), sort_keys=True) != before

        def done(chords_changed):
            if chords_changed:
                if self.session is None:
                    self.apply_chords()
                else:
                    self.reload_timer.start()  # try again once this dictation ends
            log.info("config reloaded")

        self.run_async(work, done, lambda e: log.warning("config reload failed: %s", e))


def _done_future(value=None) -> Future:
    f: Future = Future()
    f.set_result(value)
    return f


def _com_init() -> None:
    try:
        import comtypes
        comtypes.CoInitializeEx(comtypes.COINIT_APARTMENTTHREADED)
    except Exception:
        pass
