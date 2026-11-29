"""Mask personal data before any model call, log line or transcript export.

Layers, applied in order:
  1. exact dictionary of known names, plates and licence numbers (ops.pii_terms, case-insensitive, word-bounded)
  2. patterns: e-mail, Indian mobile/landline numbers, vehicle registration plates (with or without
     spaces/dashes), driving-licence numbers, 6-digit PIN codes, house/plot/flat numbers
  3. self-introductions in English/Hinglish ("my name is X", "this is X", "main X bol raha hoon", "X here")

Residual risk (documented): unknown names that appear without an introduction cue, landmarks that identify
a home, and numbers written in words are not caught. Route names (e.g. "Shahpura") are kept on purpose: they
are operational context, not personal data.
"""
from __future__ import annotations

import re

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("PHONE", re.compile(r"(?<!\w)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\w)")),
    ("PHONE", re.compile(r"(?<!\w)\+91[\s-]?\d{2,4}[\s-]?\d{6,8}(?!\w)")),
    ("PHONE", re.compile(r"(?<!\w)0\d{2,4}[\s-]\d{6,8}(?!\w)")),
    ("LICENCE", re.compile(r"\b[A-Z]{2}[\s-]?\d{2}[\s-]?(?:DL)?[\s-]?\d{4,11}\b", re.I)),
    ("PLATE", re.compile(r"\b[A-Z]{2}[\s-]?\d{1,2}[\s-]?[A-Z]{1,3}[\s-]?\d{3,4}\b", re.I)),
    ("PINCODE", re.compile(r"(?<![\w-])[1-9]\d{2}\s?\d{3}(?![\w-])")),
    ("ADDRESS", re.compile(r"\b(?:house|h\.?\s?no|plot|flat|ward|gali|makaan|ghar)\s*(?:no\.?|number|#)?\s*[\w/-]*\d[\w/-]*", re.I)),
]
INTRO = re.compile(
    r"(\b(?:my name is|i am|i'm|this is|naam|mera naam)\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)"
    r"|(\b(?:main|mai)\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)(\s+(?:bol raha|bol rahi|hoon|hun|hu)\b)"
    r"|\b([A-Z][a-z]+)(\s+here\b)", re.I)
TIME_LIKE = re.compile(r"^\d{1,2}[:.]\d{2}$")
NOT_NAMES = {"late", "near", "at", "the", "driver", "reaching", "stuck", "here", "there", "on", "in", "now", "going", "ok", "fine"}


class Masker:
    def __init__(self, terms: list[tuple[str, str]] | None = None):
        terms = sorted(terms or [], key=lambda t: -len(t[0]))
        self.dict_re = [(k, re.compile(r"(?<!\w)" + re.escape(t) + r"(?!\w)", re.I)) for t, k in terms]

    @staticmethod
    def load(conn) -> "Masker":
        return Masker([(r[0], r[1]) for r in conn.execute("SELECT term, kind FROM ops.pii_terms").fetchall()])

    def mask(self, text: str) -> tuple[str, dict[str, int]]:
        counts: dict[str, int] = {}

        def sub(kind):
            def f(m):
                if TIME_LIKE.match(m.group(0)):
                    return m.group(0)
                counts[kind] = counts.get(kind, 0) + 1
                return f"[{kind}]"
            return f
        for kind, rx in self.dict_re:
            text = rx.sub(sub(kind), text)
        for kind, rx in PATTERNS:
            text = rx.sub(sub(kind), text)

        def intro(m):
            if m.group(2) and m.group(2).lower() not in NOT_NAMES:
                counts["PERSON"] = counts.get("PERSON", 0) + 1
                return m.group(1) + "[PERSON]"
            if m.group(4) and m.group(4).lower() not in NOT_NAMES:
                counts["PERSON"] = counts.get("PERSON", 0) + 1
                return m.group(3) + "[PERSON]" + m.group(5)
            if m.group(6) and m.group(6).lower() not in NOT_NAMES:
                counts["PERSON"] = counts.get("PERSON", 0) + 1
                return "[PERSON]" + m.group(7)
            return m.group(0)
        text = INTRO.sub(intro, text)
        return text, counts

    def mask_obj(self, obj):
        """Mask every string inside a JSON-like structure (keys are code-defined and left alone)."""
        if isinstance(obj, str):
            return self.mask(obj)[0]
        if isinstance(obj, dict):
            return {k: self.mask_obj(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.mask_obj(v) for v in obj]
        return obj
