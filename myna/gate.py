"""Style checks: flags stock phrases and dashes the model introduced that the speaker never said."""
from __future__ import annotations

import collections
import logging
import re


log = logging.getLogger("myna.gate")

_FALLBACK = [
    (re.compile("—"), "em dash"),
    (re.compile(r"(?<= )--(?= )"), "double hyphen"),
    (re.compile(r" · "), "middle dot"),
    (re.compile(r"\bload-?bearing\b|\bheavy lifting\b", re.I), "stock phrase"),
    (re.compile(r"\bhere'?s the thing\b|\bthe key insight\b", re.I), "stock phrase"),
    (re.compile(r"\w, not \w|\bnot just\b|\brather than\b", re.I), "contrast phrasing"),
    (re.compile(r"\bdelv(?:e|ing|ed)\b|\bseamless(?:ly)?\b|\bpivotal\b", re.I), "AI vocabulary"),
    (re.compile(r"\bi hope this (?:e-?mail )?finds you well\b|\bkind regards\b|\bplease do not hesitate\b", re.I), "banned phrase"),
]


def hits(text: str) -> list[tuple[str, str]]:
    """(label, excerpt) for every voice-rule hit in text."""
    if not text:
        return []
    out = []
    for rx, label in _FALLBACK:
        for m in rx.finditer(text):
            out.append((label, text[max(0, m.start() - 25):m.end() + 25].replace("\n", " ")))
    return out


def introduced(cleaned: str, raw: str) -> list[tuple[str, str]]:
    """Hits in the cleaned text beyond those already in what he said (his own words stay)."""
    before = collections.Counter(label for label, _ in hits(raw))
    out = []
    for label, excerpt in hits(cleaned):
        if before[label] > 0:
            before[label] -= 1
            continue
        out.append((label, excerpt))
    return out
