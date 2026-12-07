"""Vocabulary: forced replacements, hit detection, the Whisper hint and the Claude vocabulary block."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import CONFIG_DIR, DATA_DIR, VOCAB_STATS, load_yaml, save_yaml

log = logging.getLogger("myna.vocab")

FIELDS = ("term", "kind", "scope", "honorific", "prefix", "spoken", "force", "zh", "note", "source")
HEADER = "# Myna dictionary. Edit here or on the Dictionary page; Myna reloads it on save."
WORK_SCOPES = {"work", "all"}
PROFILE_SCOPES = {"personal_chat": {"personal"}, "prompt": {"prompt", "work"}}


@dataclass
class Term:
    term: str
    kind: str = "term"
    scope: str = "all"
    honorific: str = "none"
    prefix: str = ""
    spoken: list = field(default_factory=list)
    force: list = field(default_factory=list)
    zh: str = ""
    note: str = ""
    source: str = "seed"

    @classmethod
    def from_dict(cls, d: dict) -> "Term":
        kw = {k: d.get(k) for k in FIELDS if d.get(k) is not None}
        kw["term"] = str(kw["term"]).strip()
        kw["spoken"] = [str(s) for s in (kw.get("spoken") or []) if str(s).strip()]
        kw["force"] = [str(s) for s in (kw.get("force") or []) if str(s).strip()]
        return cls(**kw)

    def display(self) -> str:
        if self.honorific == "thai" and self.prefix:
            return f"{self.prefix}{self.term}"
        if self.honorific == "japanese":
            return f"{self.term}-san"
        return self.term


def _word_rx(words) -> re.Pattern | None:
    words = sorted({w for w in words if w}, key=len, reverse=True)
    if not words:
        return None
    return re.compile(r"(?<![\w'])(?:" + "|".join(re.escape(w) for w in words) + r")(?![\w'])", re.I)


class Stats:
    """Per-machine counters: how often a term was corrected and when it was last used."""

    def __init__(self, path: Path = VOCAB_STATS):
        self.path = path
        self._lock = threading.Lock()
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            self.data = {}

    def corrected(self, term: str) -> int:
        return self.data.get(term, {}).get("c", 0)

    def used(self, term: str) -> float:
        return self.data.get(term, {}).get("u", 0.0)

    def note(self, used: list[str], corrected: list[str]) -> None:
        if not used and not corrected:
            return
        with self._lock:
            now = time.time()
            for t in used:
                self.data.setdefault(t, {})["u"] = now
            for t in corrected:
                e = self.data.setdefault(t, {})
                e["c"] = e.get("c", 0) + 1
                e["u"] = now
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self.data), encoding="utf-8")
            except OSError:
                pass


class Vocabulary:
    def __init__(self, path: Path | None = None, stats: Stats | None = None):
        self.path = path or DATA_DIR / "dictionary.yaml"
        self.stats = stats or Stats()
        self.terms: list[Term] = []
        self.version = 0
        self.load()

    # --- loading -------------------------------------------------------------------
    def load(self) -> None:
        if not self.path.exists():
            seed = CONFIG_DIR / "dictionary.example.yaml"
            if seed.exists():
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self.path.write_text(seed.read_text(encoding="utf-8"), encoding="utf-8")
                except OSError as e:
                    log.warning("could not seed the dictionary: %s", e)
        data = load_yaml(self.path) or {}
        terms = []
        for d in data.get("terms") or []:
            if isinstance(d, dict) and d.get("term"):
                try:
                    terms.append(Term.from_dict(d))
                except Exception as e:
                    log.warning("bad vocabulary entry %r: %s", d.get("term"), e)
        self.terms = terms
        self._build()
        self.version += 1
        log.info("vocabulary loaded: %d terms", len(terms))

    def _build(self) -> None:
        forced = []
        for t in self.terms:
            for heard in t.force:
                rx = re.compile(r"(?<![\w'])" + re.escape(heard) + r"(?![\w'])", re.I)
                forced.append((rx, t.term, heard))
        forced.sort(key=lambda x: -len(x[2]))
        self._forced = forced
        self._hit_rx = _word_rx([t.term for t in self.terms] + [s for t in self.terms for s in t.spoken + t.force])
        self._term_rx = {t.term: _word_rx([t.term]) for t in self.terms}

    def save(self) -> None:
        save_yaml(self.path, {"version": 1, "terms": [self._clean(asdict(t)) for t in self.terms]}, HEADER)
        self._build()
        self.version += 1

    @staticmethod
    def _clean(d: dict) -> dict:
        out = {"term": d["term"]}
        for k in FIELDS[1:]:
            v = d.get(k)
            out[k] = v if v is not None else ""
        return out

    # --- edits (History "Add word", Settings table) ------------------------------
    def find(self, term: str) -> Term | None:
        tl = term.strip().lower()
        return next((t for t in self.terms if t.term.lower() == tl), None)

    def add_spoken(self, term: str, heard: str, kind: str = "person", scope: str = "work", force: bool = False) -> Term:
        t = self.find(term)
        if t is None:
            t = Term(term=term.strip(), kind=kind, scope=scope, source="manual")
            self.terms.append(t)
        heard = heard.strip()
        if heard and heard.lower() != t.term.lower():
            if heard not in t.spoken:
                t.spoken.append(heard)
            if force and heard not in t.force:
                t.force.append(heard)
        t.source = "manual"
        self.save()
        return t

    # --- pipeline helpers ------------------------------------------------------------
    def apply_forced(self, text: str) -> tuple[str, list[tuple[str, str]]]:
        hits: list[tuple[str, str]] = []
        for rx, rep, _heard in self._forced:
            def sub(m, rep=rep):
                if m.group(0) != rep:
                    hits.append((m.group(0), rep))
                return rep
            text = rx.sub(sub, text)
        return text, hits

    def has_hit(self, text: str) -> bool:
        return bool(self._hit_rx and self._hit_rx.search(text))

    def terms_in(self, text: str) -> list[str]:
        return [term for term, rx in self._term_rx.items() if rx and rx.search(text)]

    def learn(self, raw: str, cleaned: str) -> None:
        used = self.terms_in(cleaned)
        if not used:
            return
        raw_terms = set(self.terms_in(raw))
        self.stats.note(used, [t for t in used if t not in raw_terms])

    def scopes_for(self, profile_name: str) -> set[str]:
        return PROFILE_SCOPES.get(profile_name, WORK_SCOPES)

    def whisper_hint(self, profile_name: str, budget: int = 700, tail: str = "") -> str:
        scopes = self.scopes_for(profile_name) | {"all"}
        order = {id(t): i for i, t in enumerate(self.terms)}
        cands = [t for t in self.terms if t.scope in scopes]
        cands.sort(key=lambda t: (-self.stats.corrected(t.term), -self.stats.used(t.term), order[id(t)]))
        tail = tail.strip()
        if tail:
            tail = tail[-220:]
            budget = max(200, budget - len(tail) - 2)
        parts: list[str] = []
        total = 0
        for t in cands:
            name = t.display()
            if t.zh and t.scope in ("personal", "all"):
                name = f"{name} {t.zh}"
            add = len(name) + 2
            if total + add > budget:
                continue
            parts.append(name)
            total += add
        hint = ", ".join(parts)
        if tail:
            hint = (hint + ". " if hint else "") + tail
        return hint

    def prompt_block(self) -> str:
        lines = []
        for t in self.terms:
            bits = [t.display(), t.kind]
            if t.honorific == "thai":
                bits.append("thai" + (f", writes {t.prefix}{t.term}" if t.prefix else ""))
            elif t.honorific == "japanese":
                bits.append("japanese")
            if t.zh:
                bits.append(t.zh)
            if t.note:
                bits.append(t.note)
            hints = [h for h in t.spoken if h not in t.force]
            if hints:
                bits.append("may be heard as " + ", ".join(hints))
            lines.append("- " + " | ".join(bits))
        return "\n".join(lines)

    def mishearings_block(self) -> str:
        lines = ["Already replaced before you see the transcript (shown so you recognise the context):"]
        for t in self.terms:
            if t.force:
                lines.append(f"- {', '.join(t.force)} -> {t.display()}")
        lines.append("Every other \"may be heard as\" form in <vocabulary> is a hint: use the term only when the context fits.")
        return "\n".join(lines)
