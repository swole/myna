"""Claude cleanup: prompt assembly, cached system block, pre-warm, and the deterministic text fixes."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field

from . import net
from .config import PROMPTS_DIR, get_key

log = logging.getLogger("myna.cleanup")

HAN_RX = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
LATIN_WORD_RX = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’\-]*")
SHARED_RX = re.compile(r"<!-- shared:start -->\s*(.*?)\s*<!-- shared:end -->", re.S)
MARKER_RX = re.compile(r"^<!-- shared:(?:start|end) -->\n?", re.M)

POLISH = {
    "faithful": "Polish: faithful. Change as little as possible: remove filler and false starts, fix punctuation and mis-heard words, and keep every detail, aside and example.",
    "clean": "Polish: clean.",
    "terse": "Polish: terse. Short lines, no filler words.",
    "prompt": ("Polish: prompt. The speaker is briefing an AI assistant, so turn their thinking out loud into the clean prompt they "
               "would have typed. Write as them: first person (I, me, my), never in the third person, and output only that prompt, "
               "with no note about what you are doing. Drop every verbal tic, filler word, hedge and bit of self-talk (um, like, "
               "sort of, basically, I mean, I guess, I think when it only softens, sorry, a hey or hi opener, half-sentences and "
               "restarts). Merge points they circle back to into one. Put the ask first, then context and constraints. Rephrase "
               "freely for clarity in plain words; this overrides the rules on keeping their voice and softeners. Never drop or "
               "change a concrete detail: names, numbers, files, tools, constraints, examples, preferences. Their questions stay "
               "questions. Keep who is doing what: what they already did stays done (\"I saved the file\" stays \"I saved the "
               "file\"), and when they ask for help writing something for someone else, the output stays their request for that "
               "help. Add only what they said: no new steps, brackets or placeholders, headings, roles or closing asks. If a "
               "sentence trails off, keep what they did say and leave the gap. A numbered list only regroups asks they actually made."),
}
LISTS = {
    "allowed": "Lists: allowed where they enumerate.",
    "enumerated_only": "Lists: only when they enumerate three or more items.",
    "never": "Lists: never; write running text.",
    "eager": ("Lists: whenever they name three or more tasks, items, options or requirements, put each on its own line, even when "
              "they say them inline in one breath or in the middle of a question (\"get eggs, milk, bread and coffee\" becomes a "
              "lead-in line and four bullets). Numbered for tasks and steps, \"- \" bullets otherwise. Two or more separate asks "
              "also become a numbered list. A single ask stays a sentence."),
}
LANGS = {
    "en": "Language: English.",
    "auto": "Language: whatever they spoke. Keep it, and keep mixed languages mixed.",
    "zh": "Language: Chinese, Simplified characters. Keep any English words they used.",
}
# Style page: one tone per context. "as_spoken" adds nothing, so the profile's own instructions rule.
TONES = {
    "as_spoken": "",
    "polished": ("Style: polished. Full sentences, proper capitals and punctuation, smooth out awkward phrasing, "
                 "but keep their words where they work and never add content."),
    "casual": ("Style: casual. Relaxed and friendly: contractions, short sentences, sentence case. Keep their slang. "
               "No stiff phrasing."),
    "very_casual": ("Style: very casual, like a quick text to a friend: lowercase is fine, light punctuation, no full stop "
                    "at the end, keep their slang and emoji words."),
    "formal": ("Style: formal. Professional and precise: no slang, no contractions where they sound loose, complete "
               "sentences. Never add greetings, sign-offs or content they did not say."),
}
GROQ_CHAT = os.environ.get("MYNA_GROQ_URL", "https://api.groq.com").rstrip("/") + "/openai/v1/chat/completions"


class GroqUsage:
    """Groq's OpenAI-style usage, shaped like Anthropic's so net.log_usage can count it."""

    def __init__(self, d: dict | None):
        d = d or {}
        self.input_tokens = int(d.get("prompt_tokens") or 0)
        self.output_tokens = int(d.get("completion_tokens") or 0)
        self.cache_read_input_tokens = int(((d.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0)
        self.cache_creation_input_tokens = 0


class GroqError(Exception):
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind


_groq_http = None
_groq_lock = threading.Lock()


FALLBACK_MODEL = {"openai/gpt-oss-120b": "openai/gpt-oss-20b", "openai/gpt-oss-20b": "openai/gpt-oss-120b"}


def groq_chat(system: str, user: str, model: str, max_tokens: int, timeout: float,
              schema: dict | None = None, effort: str = "low") -> tuple[str, str, GroqUsage]:
    """Groq chat with one retry on the sibling model when the free per-model limit is hit."""
    try:
        return _groq_chat(system, user, model, max_tokens, timeout, schema, effort)
    except GroqError as e:
        other = FALLBACK_MODEL.get(model)
        if e.kind != "rate_limit" or not other:
            raise
        log.info("groq %s rate-limited; trying %s", model, other)
        return _groq_chat(system, user, other, max_tokens, timeout, schema, effort)


def _groq_chat(system: str, user: str, model: str, max_tokens: int, timeout: float,
               schema: dict | None = None, effort: str = "low") -> tuple[str, str, GroqUsage]:
    """One chat call on Groq's free tier. Returns (text, finish_reason, usage); raises GroqError."""
    key = get_key("groq")
    if not key:
        raise GroqError("nokey")
    global _groq_http
    with _groq_lock:
        if _groq_http is None:
            _groq_http = net.http_client(30)
    body = {"model": model, "temperature": 0.2, "max_completion_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if model.startswith("openai/gpt-oss"):
        body["reasoning_effort"] = effort if effort in ("low", "medium", "high") else "low"
        body["include_reasoning"] = False
    if schema is not None:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "result", "strict": True, "schema": schema}}
    try:
        r = _groq_http.post(GROQ_CHAT, headers={"Authorization": f"Bearer {key}"}, json=body, timeout=timeout)
    except Exception as e:
        name = type(e).__name__.lower()
        raise GroqError("timeout" if "timeout" in name else ("offline" if net.is_network_error(e) else "error"), str(e)[:200])
    if r.status_code in (401, 403):
        raise GroqError("auth", r.text[:200])
    if r.status_code == 429:
        raise GroqError("rate_limit", r.text[:200])
    if r.status_code >= 400:
        raise GroqError(f"http_{r.status_code}", r.text[:300])
    data = r.json()
    ch = (data.get("choices") or [{}])[0]
    text = ((ch.get("message") or {}).get("content") or "").strip()
    return text, str(ch.get("finish_reason") or ""), GroqUsage(data.get("usage"))


REFUSAL_OPENERS = ("i'm sorry", "i am sorry", "i can't", "i cannot", "as an ai", "i'm not able", "i won't")


def han_count(text: str) -> int:
    return len(HAN_RX.findall(text))


def latin_words(text: str) -> int:
    return len(LATIN_WORD_RX.findall(text))


def est_tokens(text: str) -> int:
    han = han_count(text)
    return int(han * 1.2 + (len(text) - han) / 3.8) + 1


# --- deterministic fixes --------------------------------------------------------------
_opencc = None
_opencc_lock = threading.Lock()


def t2s(text: str) -> str:
    """Traditional to Simplified Chinese; English and Simplified text pass through untouched."""
    if not HAN_RX.search(text):
        return text
    global _opencc
    with _opencc_lock:
        if _opencc is None:
            from opencc import OpenCC
            _opencc = OpenCC("t2s")
    return _opencc.convert(text)


def preload_opencc() -> None:
    try:
        t2s("車")
    except Exception as e:
        log.warning("OpenCC unavailable: %s", e)


def deterministic_fixes(text: str, vocab) -> tuple[str, dict]:
    text = re.sub(r"[ \t]+", " ", text.replace("\r\n", "\n")).strip()
    info: dict = {}
    if vocab is not None:
        text, hits = vocab.apply_forced(text)
        if hits:
            info["forced"] = hits
    if HAN_RX.search(text):
        new = t2s(text)
        if new != text:
            info["t2s"] = True
        text = new
        text = re.sub(r"(?<=[一-鿿]) +(?=[一-鿿])", "", text)
    return text, info


_SPOKEN = [
    (r"\s*[,.]?\s*\b(?:new|next) paragraph\b[,.:]?\s*", "\n\n"),
    (r"\s*[,.]?\s*\bnew line\b[,.:]?\s*", "\n"),
    (r"\s*\bfull stop\b[,.]?", "."),
    (r"\s*\bquestion mark\b[,.]?", "?"),
    (r"\s*\bexclamation (?:mark|point)\b[,.]?", "!"),
    (r"\s*\bsemi ?colon\b[,.]?", ";"),
    (r"\s*\bcolon\b[,.]?", ":"),
    (r"\s*\bcomma\b[,.]?", ","),
]


def spoken_punctuation(text: str) -> str:
    """Only for text that skips the model (short-cut, raw fallback). The model handles it in context."""
    for pat, rep in _SPOKEN:
        text = re.sub(pat, rep, text, flags=re.I)
    text = re.sub(r"([,.;:?!])(?=[A-Za-z])", r"\1 ", text)
    text = re.sub(r"(^|[.?!]\s+|\n)([a-z])", lambda m: m.group(1) + m.group(2).upper(), text)
    return text.strip()


def fix_dashes(text: str) -> str:
    text = re.sub(r"[ \t]*[—―][ \t]*", " - ", text)
    text = re.sub(r"(?m)^ - ", "- ", text)
    text = re.sub(r"(?<=\w)--(?=\w)", " - ", text)
    text = re.sub(r"(?<=\S)[ \t]+--[ \t]+(?=\S)", " - ", text)
    return text


def fix_middle_dots(text: str) -> str:
    return re.sub(r"[ \t]+·[ \t]+", ", ", text)


def strip_wrappers(text: str, raw: str = "") -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[^\n]*\n?", "", t)
        t = re.sub(r"\n?```\s*$", "", t)
    pairs = [('"', '"'), ("“", "”"), ("'", "'")]
    for a, b in pairs:
        if len(t) > 2 and t.startswith(a) and t.endswith(b) and not raw.strip().startswith(a):
            t = t[1:-1].strip()
    t = re.sub(r"^\s*<transcript>\s*|\s*</transcript>\s*$", "", t)
    return t


def suspicious(out: str, raw: str) -> str:
    """Return a reason when the output looks like an answer or an expansion, else ''."""
    if len(out) > 1.8 * len(raw) + 60:
        return "longer"
    low = out.lower().lstrip()
    if low.startswith(REFUSAL_OPENERS) and not raw.lower().lstrip().startswith(REFUSAL_OPENERS):
        return "refusal-text"
    return ""


def post_fixes(text: str, profile: dict) -> str:
    text = text.replace("\r\n", "\n")
    text = fix_dashes(fix_middle_dots(text))
    text = re.sub(r"[ \t]+$", "", text, flags=re.M)
    tp = profile.get("trailing_period", "keep")
    if tp == "drop":
        text = re.sub(r"(?m)(?<![.…])\.[ \t]*$", "", text)
    return text.rstrip()


def shortcut_ok(text: str, vocab, profile: dict, words_max: int = 4, cjk_max: int = 8) -> bool:
    if profile.get("shortcut", True) is False:
        return False
    if not text.strip():
        return False
    if vocab is not None and vocab.has_hit(text):
        return False
    if re.search(r"\b(?:new line|new paragraph|bullet|equals|scratch that)\b", text, re.I):
        return False
    han, words = han_count(text), latin_words(text)
    if han and words:
        return False
    if han:
        return han <= cjk_max
    return 0 < words <= words_max


def attr(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace("\n", " ")[:160]


# --- Claude ------------------------------------------------------------------------------
@dataclass
class CleanResult:
    text: str
    status: str            # ok | shortcut | raw
    reason: str = ""       # timeout offline refusal max_tokens auth nokey suspicious error
    ms: int = 0
    usage: object = None
    gate: list = field(default_factory=list)


def classify_error(e: BaseException) -> str:
    try:
        import anthropic
        if isinstance(e, anthropic.APITimeoutError):
            return "timeout"
        if isinstance(e, anthropic.APIConnectionError):
            return "offline"
        if isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
            return "auth"
        if isinstance(e, anthropic.RateLimitError):
            return "rate_limit"
        if isinstance(e, anthropic.APIStatusError):
            return f"http_{e.status_code}"
    except Exception:
        pass
    return "offline" if net.is_network_error(e) else "error"


class Cleaner:
    def __init__(self, settings, vocab):
        self.s = settings
        self.vocab = vocab
        self._client = None
        self._client_key = None
        self._lock = threading.Lock()
        self._sys_key = None
        self._sys = ""
        self.last_call = 0.0

    def client(self):
        key = get_key("anthropic")
        if not key:
            return None
        with self._lock:
            if self._client is None or self._client_key != key:
                import anthropic
                self._client = anthropic.Anthropic(api_key=key, http_client=net.anthropic_http_client(), max_retries=0)
                self._client_key = key
            return self._client

    # --- prompts -------------------------------------------------------------------------
    @staticmethod
    def read_prompt(name: str) -> str:
        return (PROMPTS_DIR / name).read_text(encoding="utf-8")

    def speaker(self) -> str:
        name = str((self.s.get("user.name") if self.s else "") or "").strip()
        return name or "the user"

    def fill(self, text: str) -> str:
        return (text.replace("{speaker}", self.speaker())
                    .replace("{vocabulary}", self.vocab.prompt_block() if self.vocab else "")
                    .replace("{mishearings}", self.vocab.mishearings_block() if self.vocab else ""))

    def shared_rules(self) -> str:
        m = SHARED_RX.search(self.read_prompt("cleanup_system.md"))
        return m.group(1) if m else ""

    def system_text(self) -> str:
        p = PROMPTS_DIR / "cleanup_system.md"
        key = (self.vocab.version if self.vocab else 0, p.stat().st_mtime, self.speaker())
        if key != self._sys_key:
            txt = MARKER_RX.sub("", p.read_text(encoding="utf-8"))
            self._sys = self.fill(txt).strip()
            self._sys_key = key
        return self._sys

    def tone_for(self, profile: dict) -> str:
        styles = (self.s.get("style") if self.s else None) or {}
        return str(styles.get(profile.get("name", "general"), profile.get("tone", "as_spoken")) or "as_spoken")

    def user_message(self, transcript: str, profile: dict, ctx=None, language: str = "en") -> str:
        process = getattr(ctx, "process", "") if ctx else ""
        title = getattr(ctx, "title", "") if ctx else ""
        lines = [str(profile.get("instructions", "")).strip(),
                 POLISH.get(profile.get("polish", "clean"), POLISH["clean"]),
                 LISTS.get(profile.get("lists", "allowed"), LISTS["allowed"]),
                 LANGS.get(language, LANGS["en"]),
                 TONES.get(self.tone_for(profile), "")]
        if self.s and self.s.get("language.spelling") == "uk":
            lines.append("Spelling: UK English.")
        body = "\n".join(x for x in lines if x)
        return (f'<target app="{attr(process)}" window="{attr(title)}" profile="{attr(profile.get("name", "general"))}">\n'
                f"{body}\n</target>\n<transcript>\n{transcript}\n</transcript>")

    def request_kwargs(self, user_msg: str, max_tokens: int) -> dict:
        cfg = self.s.get("cleanup") or {}
        kw = dict(model=cfg.get("model", "claude-haiku-5-5"), max_tokens=max_tokens,
                  system=[{"type": "text", "text": self.system_text(), "cache_control": {"type": "ephemeral"}}],
                  messages=[{"role": "user", "content": user_msg}],
                  output_config={"effort": cfg.get("effort", "low")})
        if cfg.get("thinking", "disabled") == "disabled":
            kw["thinking"] = {"type": "disabled"}
        return kw

    # --- calls -----------------------------------------------------------------------------
    def engine(self) -> str:
        """claude | groq | off | none. "auto" picks Claude when an Anthropic key is saved, else the free Groq engine."""
        cfg = (self.s.get("cleanup") if self.s else None) or {}
        if not cfg.get("enabled", True):
            return "off"
        eng = str(cfg.get("engine", "auto") or "auto")
        if eng == "auto":
            return "claude" if get_key("anthropic") else ("groq" if get_key("groq") else "none")
        return eng

    def _clean_groq(self, transcript: str, profile: dict, ctx, language: str, t0: float) -> CleanResult:
        cfg = self.s.get("cleanup") or {}
        expected = est_tokens(transcript)
        timeout = max(float(cfg.get("timeout_s", 4)), 2.5 + expected / 80)
        model = str(cfg.get("groq_model", "openai/gpt-oss-120b"))
        self.last_call = time.time()
        try:
            text, finish, usage = groq_chat(self.system_text(), self.user_message(transcript, profile, ctx, language),
                                            model, int(min(8000, expected * 3 + 1024)), timeout,
                                            effort=profile.get("effort") or "low")
        except GroqError as e:
            log.warning("groq cleanup failed: %s", e.kind)
            net.log_usage("cleanup", model, None, ok=False)
            return CleanResult(transcript, "raw", e.kind, int((time.perf_counter() - t0) * 1000))
        ms = int((time.perf_counter() - t0) * 1000)
        net.log_usage("cleanup", model, usage)
        if finish == "length":
            return CleanResult(transcript, "raw", "max_tokens", ms, usage)
        text = "\n".join(line.rstrip() for line in strip_wrappers(text, transcript).splitlines()).strip()
        if not text:
            return CleanResult(transcript, "raw", "empty", ms, usage)
        why = suspicious(text, transcript)
        if why:
            log.warning("cleanup output rejected: %s", why)
            return CleanResult(transcript, "raw", "suspicious", ms, usage)
        return CleanResult(text, "ok", "", ms, usage)

    def clean(self, transcript: str, profile: dict, ctx=None, language: str = "en") -> CleanResult:
        t0 = time.perf_counter()
        eng = self.engine()
        if eng == "off":
            return CleanResult(transcript, "raw", "off")
        if eng == "groq":
            return self._clean_groq(transcript, profile, ctx, language, t0)
        cl = self.client()
        if cl is None:
            return CleanResult(transcript, "raw", "nokey")
        cfg = self.s.get("cleanup") or {}
        expected = est_tokens(transcript)
        max_tokens = int(min(16000, max(2048, expected * 4 + 1536)))  # room for adaptive thinking on long rambles
        # long dictations: a 3-minute ramble (~650 tokens) needs ~6-8 s; the old 1.2 + n/110 cut it off and pasted raw
        timeout = max(float(cfg.get("timeout_s", 4)), 2.5 + expected / 45)
        kw = self.request_kwargs(self.user_message(transcript, profile, ctx, language), max_tokens)
        effort = profile.get("effort") or cfg.get("effort", "low")  # a profile may think harder (prompt: medium)
        kw["output_config"] = {"effort": effort}
        if effort not in ("low",):
            timeout *= 1.75  # medium runs ~1.8x longer; don't fall back to raw text for it
        self.last_call = time.time()
        try:
            resp = cl.with_options(timeout=timeout, max_retries=0).messages.create(**kw)
        except Exception as e:
            reason = classify_error(e)
            log.warning("cleanup failed: %s (%s)", reason, type(e).__name__)
            net.log_usage("cleanup", kw["model"], None, ok=False)
            return CleanResult(transcript, "raw", reason, int((time.perf_counter() - t0) * 1000))
        ms = int((time.perf_counter() - t0) * 1000)
        net.log_usage("cleanup", kw["model"], resp.usage)
        if resp.stop_reason == "refusal":
            return CleanResult(transcript, "raw", "refusal", ms, resp.usage)
        if resp.stop_reason == "max_tokens":
            return CleanResult(transcript, "raw", "max_tokens", ms, resp.usage)
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
        text = strip_wrappers(text, transcript)
        if not text:
            return CleanResult(transcript, "raw", "empty", ms, resp.usage)
        why = suspicious(text, transcript)
        if why:
            log.warning("cleanup output rejected: %s", why)
            return CleanResult(transcript, "raw", "suspicious", ms, resp.usage)
        return CleanResult(text, "ok", "", ms, resp.usage)

    def prewarm_if_idle(self, submit) -> bool:
        cfg = self.s.get("cleanup") or {}
        if time.time() - self.last_call < float(cfg.get("prewarm_after_idle_s", 240)):
            return False
        if self.engine() != "claude":
            return False
        cl = self.client()
        if cl is None:
            return False
        self.last_call = time.time()
        kw = self.request_kwargs("warmup", 0)

        def run():
            try:
                resp = cl.with_options(timeout=8.0, max_retries=0).messages.create(**kw)
                net.log_usage("prewarm", kw["model"], resp.usage)
            except Exception as e:
                log.info("prewarm failed: %s", classify_error(e))

        submit(run)
        return True
