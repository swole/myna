"""Command mode: a selection plus a spoken instruction becomes replace, insert or copy."""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

from . import gate, net
from .cleanup import attr, classify_error, post_fixes, strip_wrappers
from .config import PROMPTS_DIR

log = logging.getLogger("myna.command")

CLIP_RX = re.compile(r"\b(?:clipboard|i (?:just )?copied|i've copied|what i copied|the (?:email|text|message|one) i copied)\b", re.I)
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def references_clipboard(instruction: str) -> bool:
    return bool(CLIP_RX.search(instruction or ""))


def command_schema() -> dict:
    return {"type": "object",
            "properties": {"action": {"type": "string", "enum": ["replace", "insert", "copy"]},
                           "text": {"type": "string"}},
            "required": ["action", "text"], "additionalProperties": False}


def today_str() -> str:
    return datetime.now().strftime("%a %Y-%m-%d")


@dataclass
class CommandResult:
    action: str = "copy"
    text: str = ""
    status: str = "ok"         # ok error
    reason: str = ""
    ms: int = 0
    gate: list = field(default_factory=list)


class Commander:
    def __init__(self, settings, cleaner):
        self.s = settings
        self.cleaner = cleaner
        self._cache: dict = {}

    # --- prompts ---------------------------------------------------------------------------
    def _prompt(self, name: str, shared: bool) -> str:
        p = PROMPTS_DIR / name
        key = (name, self.cleaner.vocab.version if self.cleaner.vocab else 0, p.stat().st_mtime,
               (PROMPTS_DIR / "cleanup_system.md").stat().st_mtime, self.cleaner.speaker())
        if self._cache.get(name, (None,))[0] != key:
            txt = p.read_text(encoding="utf-8")
            if shared:
                txt = txt.replace("{shared_rules}", self.cleaner.shared_rules())
            self._cache[name] = (key, self.cleaner.fill(txt).strip())
        return self._cache[name][1]

    @staticmethod
    def _text(resp) -> str:
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()

    # --- calls -------------------------------------------------------------------------------
    def _create(self, cl, kw: dict, timeout: float):
        if self.s.get("command.fallbacks", "default") and kw["model"].startswith(("claude-opus-5", "claude-fable", "claude-sonnet-5-5")):
            return cl.with_options(timeout=timeout, max_retries=1).beta.messages.create(
                betas=[FALLBACK_BETA], fallbacks=self.s.get("command.fallbacks", "default"), **kw)
        return cl.with_options(timeout=timeout, max_retries=1).messages.create(**kw)

    def run(self, instruction: str, selection: str, clipboard: str, ctx, profile: dict) -> CommandResult:
        t0 = time.perf_counter()
        cfg = self.s.get("command") or {}
        app = f'{attr(getattr(ctx, "process", ""))} | {attr(getattr(ctx, "title", ""))} | profile {profile.get("name", "general")}'
        user = f"<app>{app}</app>\n<selection>\n{selection}\n</selection>\n"
        if clipboard:
            user += f"<clipboard>\n{clipboard}\n</clipboard>\n"
        user += f"<today>{today_str()}</today>\n<instruction>\n{instruction}\n</instruction>"
        if self.cleaner.engine() != "claude":
            return self._run_groq(user, profile, t0)
        cl = self.cleaner.client()
        if cl is None:
            return CommandResult(status="error", reason="nokey")
        schema = command_schema()
        kw = dict(model=cfg.get("model", "claude-opus-5-5"), max_tokens=8000,
                  system=[{"type": "text", "text": self._prompt("command_system.md", True), "cache_control": {"type": "ephemeral"}}],
                  messages=[{"role": "user", "content": user}],
                  output_config={"effort": cfg.get("effort", "low"), "format": {"type": "json_schema", "schema": schema}})
        timeout = float(cfg.get("timeout_s", 25))
        try:
            resp = self._create(cl, kw, timeout)
        except Exception as e:
            reason = classify_error(e)
            log.warning("command failed: %s (%s)", reason, type(e).__name__)
            return CommandResult(status="error", reason=reason, ms=int((time.perf_counter() - t0) * 1000))
        net.log_usage("command", kw["model"], resp.usage)
        res = self._parse(resp, profile, t0)
        if res.status != "ok":
            return res
        hits = gate.introduced(res.text, selection + "\n" + instruction)
        if hits:
            labels = "; ".join(sorted({h[0] for h in hits}))
            log.info("command output broke voice rules, retrying once: %s", labels)
            kw["messages"] = kw["messages"] + [
                {"role": "assistant", "content": self._text(resp)},
                {"role": "user", "content": f"That draft broke these voice rules: {labels}. Rewrite it without them and return the same JSON shape."}]
            try:
                resp2 = self._create(cl, kw, timeout)
                net.log_usage("command", kw["model"], resp2.usage)
                res2 = self._parse(resp2, profile, t0)
                if res2.status == "ok":
                    res2.gate = gate.introduced(res2.text, selection + "\n" + instruction)
                    if res2.gate:
                        log.info("command output still has voice hits after retry; inserting anyway")
                    return res2
            except Exception as e:
                log.info("command retry failed: %s", classify_error(e))
            res.gate = hits
        return res

    def _run_groq(self, user: str, profile: dict, t0: float) -> CommandResult:
        """Command mode on Groq's free tier (gpt-oss-120b, strict JSON)."""
        from .cleanup import GroqError, groq_chat
        cfg = self.s.get("command") or {}
        model = str(cfg.get("groq_model", "openai/gpt-oss-120b"))
        try:
            text, finish, usage = groq_chat(self._prompt("command_system.md", True), user, model, 6000,
                                            float(cfg.get("timeout_s", 25)), schema=command_schema())
        except GroqError as e:
            log.warning("groq command failed: %s", e.kind)
            return CommandResult(status="error", reason=e.kind, ms=int((time.perf_counter() - t0) * 1000))
        net.log_usage("command", model, usage)
        ms = int((time.perf_counter() - t0) * 1000)
        if finish == "length":
            return CommandResult(status="error", reason="max_tokens", ms=ms)
        try:
            data = json.loads(text)
        except ValueError:
            return CommandResult(status="error", reason="bad_json", ms=ms)
        action = data.get("action", "copy")
        if action not in ("replace", "insert", "copy"):
            action = "copy"
        return CommandResult(action, post_fixes(strip_wrappers(str(data.get("text", ""))), profile), "ok", "", ms)

    def _parse(self, resp, profile: dict, t0: float) -> CommandResult:
        ms = int((time.perf_counter() - t0) * 1000)
        if resp.stop_reason == "refusal":
            return CommandResult(status="error", reason="refusal", ms=ms)
        if resp.stop_reason == "max_tokens":
            return CommandResult(status="error", reason="max_tokens", ms=ms)
        try:
            data = json.loads(self._text(resp))
        except ValueError:
            return CommandResult(status="error", reason="bad_json", ms=ms)
        action = data.get("action", "copy")
        text = post_fixes(strip_wrappers(str(data.get("text", ""))), profile)
        if action not in ("replace", "insert", "copy"):
            action = "copy"
        return CommandResult(action, text, "ok", "", ms)
