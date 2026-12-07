"""Speech to text: Groq Whisper first, then an optional OpenAI or local fallback, with a hallucination guard."""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from . import net
from .config import get_key

log = logging.getLogger("myna.stt")

PHANTOMS = {
    "thank you", "thank you.", "thanks.", "thanks for watching", "thanks for watching!", "thanks for watching.",
    "thank you for watching", "thank you for watching.", "thank you for watching!", "thank you so much for watching",
    "you", "bye", "bye.", "bye!", "so", "okay.", "uh", "um", "hmm", ".", "...",
    "subtitles by the amara.org community", "please subscribe", "like and subscribe",
    "谢谢观看", "謝謝觀看", "谢谢大家", "谢谢",
    "字幕由amara.org社区提供",
    "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目",
    "請不吝點贊 訂閱 轉發 打賞支持明鏡與點點欄目",
}
LANG_CODES = {"english": "en", "chinese": "zh", "mandarin": "zh", "cantonese": "yue", "japanese": "ja",
              "thai": "th", "korean": "ko", "malay": "ms", "indonesian": "id", "vietnamese": "vi"}


@dataclass
class STTResult:
    text: str
    language: str = ""
    duration: float = 0.0
    provider: str = ""
    ms: int = 0
    dropped: int = 0
    segments: list = field(default_factory=list)


class STTError(Exception):
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind  # nokey auth rate_limit server bad_request offline error


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def filter_result(j: dict, audio_s: float, no_speech: float = 0.6, min_logprob: float = -1.0) -> tuple[str, int, list]:
    segs = j.get("segments") or []
    if segs:
        kept, dropped = [], 0
        for s in segs:
            if (s.get("no_speech_prob") or 0) > no_speech and (s.get("avg_logprob") or 0) < min_logprob:
                dropped += 1
                continue
            kept.append(s)
        text = "".join(s.get("text", "") for s in kept).strip()
    else:
        kept, dropped = [], 0
        text = (j.get("text") or "").strip()
    if audio_s < 2.0 and _norm(text).rstrip("!.") in {p.rstrip("!.") for p in PHANTOMS}:
        return "", dropped + 1, kept
    return text, dropped, kept


# --- prompt-echo guard -------------------------------------------------------------------------------------
# Whisper reads its prompt as the transcript so far and continues it. Myna's prompt is a comma list of
# vocabulary names, so on soft, trailing or near-silent audio Whisper can write a run of names in place of the
# words: "just please note that" came out "just please K'Jendapa, Nangu, Jardim, M.A." and a quiet 15 s clip came
# out as 40 looping names (both 7 Dec 2026). no_speech_prob stays near 0 on those segments, so filter_result
# can't see them. find_echo spots a name-list run in a prompted transcript; repair_echo checks each run against a
# transcription of the same audio without the prompt and keeps only what that one also heard.
_TOK = r"[A-Z](?:[\w'’-]|\.(?=\w))*"
_ITEM = rf"(?:[KP]['’]\s?)?{_TOK}(?:\s{_TOK}){{0,2}}"
_RUN = re.compile(rf"(?<![\w'’]){_ITEM}(?:,\s+{_ITEM}){{2,}}[.,…]?")
_HONORIFIC = re.compile(r"^[KP]['’]\s*")
_PHANTOM_KEYS = {p.rstrip("!.") for p in PHANTOMS}


def _key(s: str) -> str:
    return re.sub(r"[^\w]|_", "", _HONORIFIC.sub("", s.strip()).lower())


def _like(a: str, b: str, cut: float) -> bool:
    return bool(a and b) and (a == b or SequenceMatcher(None, a, b).ratio() >= cut)


def _items(run: str) -> set[str]:
    return {k for k in (_key(i) for i in re.split(r",\s+", run.rstrip(".,…"))) if k}


def find_echo(text: str, prompt: str | None) -> tuple[int, int] | None:
    """Span of the first name-list run (3+ comma-separated capitalised items) in a transcript made with a prompt."""
    if not prompt:
        return None
    m = _RUN.search(text)
    return m.span() if m else None


def _heard(items: set[str], words: list[str], cut: float = 0.67) -> bool:
    """At least half the run's names also show up among these unprompted words (or word pairs)."""
    keys = [k for k in (_key(w) for w in words) if k]
    keys += [a + b for a, b in zip(keys, keys[1:])]
    found = sum(1 for it in items if any(_like(it, k, cut) for k in keys))
    return bool(items) and found * 2 >= len(items)


def _splice(text: str, span: tuple[int, int], words: list[str]) -> str | None:
    """text with text[span] swapped for the unprompted words aligned to it, or None when those words have the names."""
    s, e = span
    pre, run, post = text[:s].split(), text[s:e].split(), text[e:].split()
    p_keys = [_key(w) or f"#p{i}" for i, w in enumerate(pre + run + post)]
    u_keys = [_key(w) or f"#u{i}" for i, w in enumerate(words)]
    r0, r1 = len(pre), len(pre) + len(run)
    u0, u1 = 0, len(words)
    for i, j, n in SequenceMatcher(None, p_keys, u_keys, autojunk=False).get_matching_blocks():
        if n and i < r0:
            u0 = max(u0, j + min(n, r0 - i))
        if n and i + n > r1:
            u1 = min(u1, j + max(0, r1 - i))
    u1 = max(u0, u1)
    if _heard(_items(text[s:e]), words[max(0, u0 - 2):u1 + 2]):
        return None
    return " ".join(x for x in (text[:s].rstrip(), " ".join(words[u0:u1]), text[e:].lstrip()) if x)


def repair_echo(text: str, plain: str) -> tuple[str, int]:
    """Replace each name run in `text` that the unprompted transcript `plain` doesn't hear; (text, runs replaced).

    When runs make up most of the text (a loop on near-silent audio) the unprompted text wins whole, and a stock
    phantom phrase there ("Thank you.") means nothing was said."""
    runs = list(_RUN.finditer(text))
    if not runs:
        return text, 0
    words = plain.split()
    if sum(m.end() - m.start() for m in runs) * 2 >= len(text.strip()):
        if _heard(set().union(*(_items(m.group(0)) for m in runs)), words):
            return text, 0
        return ("" if _norm(plain).rstrip("!.") in _PHANTOM_KEYS else plain.strip()), len(runs)
    n = 0
    for m in reversed(runs):  # from the end, so earlier spans stay valid
        new = _splice(text, m.span(), words)
        if new is not None:
            text, n = new, n + 1
    return text, n


class _Provider:
    name = ""

    def __init__(self, settings):
        self.s = settings
        self._client = None
        self._lock = threading.Lock()
        self.last_use = 0.0

    def http(self):
        with self._lock:
            if self._client is None:
                self._client = net.http_client(timeout=10.0)
            return self._client

    @staticmethod
    def check(r) -> None:
        if r.status_code in (401, 403):
            raise STTError("auth", r.text[:200])
        if r.status_code == 429:
            raise STTError("rate_limit", r.text[:200])
        if r.status_code >= 500:
            raise STTError("server", str(r.status_code))
        if r.status_code >= 400:
            raise STTError("bad_request", r.text[:300])


_GROQ = os.environ.get("MYNA_GROQ_URL", "https://api.groq.com").rstrip("/")


class GroqSTT(_Provider):
    name = "groq"
    URL = f"{_GROQ}/openai/v1/audio/transcriptions"
    MODELS = f"{_GROQ}/openai/v1/models"

    def warm_if_idle(self) -> None:
        if time.time() - self.last_use < float(self.s.get("stt.warm_after_idle_s", 120)):
            return
        key = get_key("groq")
        if not key:
            return
        self.last_use = time.time()
        try:
            self.http().get(self.MODELS, headers={"Authorization": f"Bearer {key}"}, timeout=5.0)
        except Exception as e:
            log.info("groq warm-up failed: %s", type(e).__name__)

    def test(self) -> tuple[bool, str]:
        key = get_key("groq")
        if not key:
            return False, "No key"
        try:
            r = self.http().get(self.MODELS, headers={"Authorization": f"Bearer {key}"}, timeout=8.0)
            return (r.status_code == 200, "Works" if r.status_code == 200 else f"HTTP {r.status_code}")
        except Exception as e:
            return False, type(e).__name__

    def transcribe(self, flac: bytes, audio_s: float, language: str | None, prompt: str | None, timeout: float) -> STTResult:
        key = get_key("groq")
        if not key:
            raise STTError("nokey")
        data = {"model": self.s.get("stt.model", "whisper-large-v3-turbo"), "response_format": "verbose_json",
                "temperature": "0"}
        if language:
            data["language"] = language
        if prompt:
            data["prompt"] = prompt
        t0 = time.perf_counter()
        try:
            r = self.http().post(self.URL, headers={"Authorization": f"Bearer {key}"}, data=data,
                                 files={"file": ("audio.flac", flac, "audio/flac")}, timeout=timeout)
        except Exception as e:
            raise STTError("offline" if net.is_network_error(e) else "error", type(e).__name__)
        self.last_use = time.time()
        self.check(r)
        j = r.json()
        text, dropped, segs = filter_result(j, audio_s, float(self.s.get("stt.no_speech_prob", 0.6)),
                                            float(self.s.get("stt.min_avg_logprob", -1.0)))
        lang = LANG_CODES.get(str(j.get("language", "")).lower(), str(j.get("language", ""))[:3].lower())
        return STTResult(text, lang, float(j.get("duration") or audio_s), self.name,
                         int((time.perf_counter() - t0) * 1000), dropped, segs)


class OpenAISTT(_Provider):
    name = "openai"
    URL = "https://api.openai.com/v1/audio/transcriptions"

    def available(self) -> bool:
        return bool(get_key("openai"))

    def transcribe(self, flac: bytes, audio_s: float, language: str | None, prompt: str | None, timeout: float) -> STTResult:
        key = get_key("openai")
        if not key:
            raise STTError("nokey")
        data = {"model": self.s.get("stt.openai_model", "gpt-4o-mini-transcribe"), "response_format": "json"}
        if language:
            data["language"] = language
        if prompt:
            data["prompt"] = prompt
        t0 = time.perf_counter()
        try:
            r = self.http().post(self.URL, headers={"Authorization": f"Bearer {key}"}, data=data,
                                 files={"file": ("audio.flac", flac, "audio/flac")}, timeout=timeout)
        except Exception as e:
            raise STTError("offline" if net.is_network_error(e) else "error", type(e).__name__)
        self.check(r)
        text, dropped, _ = filter_result(r.json(), audio_s)
        return STTResult(text, language or "", audio_s, self.name, int((time.perf_counter() - t0) * 1000), dropped)


class LocalSTT:
    """faster-whisper, only on machines where it was installed on purpose (Phase 4)."""
    name = "local"

    def __init__(self, settings):
        self.s = settings
        self.model = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        try:
            import importlib.util
            return importlib.util.find_spec("faster_whisper") is not None
        except Exception:
            return False

    def transcribe(self, flac: bytes, audio_s: float, language: str | None, prompt: str | None, timeout: float) -> STTResult:
        from faster_whisper import WhisperModel
        from .audio import decode_audio
        t0 = time.perf_counter()
        with self._lock:
            if self.model is None:
                name = self.s.get("stt.local_model", "large-v3-turbo")
                try:
                    self.model = WhisperModel(name, device="cuda", compute_type="float16")
                except Exception:
                    self.model = WhisperModel("small", device="cpu", compute_type="int8")
            pcm = decode_audio(flac).astype("float32") / 32768.0
            segs, info = self.model.transcribe(pcm, language=language, initial_prompt=prompt, beam_size=1)
            text = "".join(s.text for s in segs).strip()
        return STTResult(text, info.language or "", audio_s, self.name, int((time.perf_counter() - t0) * 1000))


class STT:
    def __init__(self, settings):
        self.s = settings
        self.groq = GroqSTT(settings)
        self.openai = OpenAISTT(settings)
        self.local = LocalSTT(settings)

    def warm_if_idle(self) -> None:
        self.groq.warm_if_idle()

    def _guard_echo(self, res: STTResult, provider, flac: bytes, audio_s: float, language: str | None,
                    prompt: str | None, timeout: float, model: str = "") -> STTResult:
        """Drop vocabulary names that Whisper copied out of the prompt (see find_echo). Costs one extra
        unprompted call, only when a name run shows up."""
        if not prompt or not self.s.get("stt.echo_guard", True) or not find_echo(res.text, prompt):
            return res
        try:
            plain = provider.transcribe(flac, audio_s, language, None, timeout)
        except Exception as e:
            log.info("echo check skipped: %s", getattr(e, "kind", type(e).__name__))
            return res
        if model:
            net.log_usage("stt", model, audio_s=audio_s)
        text, removed = repair_echo(res.text, plain.text)
        if removed:
            log.info("stt: replaced %d name run(s) copied from the vocabulary hint", removed)
            res.text, res.dropped = text.strip(), res.dropped + removed
        return res

    def transcribe(self, flac: bytes, audio_s: float, language: str | None = None, prompt: str | None = None) -> STTResult:
        timeout = float(self.s.get("stt.timeout_s", 6))
        retries = int(self.s.get("stt.retries", 2))
        last: STTError | None = None
        for attempt in range(retries + 1):
            try:
                t = timeout + min(6.0, audio_s / 20)
                model = self.s.get("stt.model", "whisper-large-v3-turbo")
                res = self.groq.transcribe(flac, audio_s, language, prompt, t)
                net.log_usage("stt", model, audio_s=audio_s)
                return self._guard_echo(res, self.groq, flac, audio_s, language, prompt, t, model)
            except STTError as e:
                last = e
                log.warning("groq attempt %d failed: %s", attempt + 1, e.kind)
                if e.kind in ("auth", "bad_request", "nokey"):
                    break
                if attempt < retries:
                    time.sleep(0.3 if attempt == 0 else 0.8)
        fb = self.s.get("stt.fallback", "none")
        try:
            if fb == "openai" and self.openai.available():
                model = self.s.get("stt.openai_model", "gpt-4o-mini-transcribe")
                res = self.openai.transcribe(flac, audio_s, language, prompt, timeout + 4)
                net.log_usage("stt", model, audio_s=audio_s)
                return self._guard_echo(res, self.openai, flac, audio_s, language, prompt, timeout + 4, model)
            if fb == "local" and self.local.available():
                res = self.local.transcribe(flac, audio_s, language, prompt, 60.0)
                return self._guard_echo(res, self.local, flac, audio_s, language, prompt, 60.0)
        except STTError as e:
            last = e
        except Exception as e:
            log.warning("fallback STT failed: %s", e)
        raise last or STTError("error")
