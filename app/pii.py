"""Mask personal data before any model call, log line or transcript export.

Layers, applied in order:
  1. exact dictionary of known names, plates and licence numbers (ops.pii_terms, case-insensitive, word-bounded)
  2. patterns: e-mail, Indian mobile/landline numbers, vehicle registration plates (with or without
     spaces/dashes), driving-licence numbers, 6-digit PIN codes, house/plot/flat numbers
  3. self-introductions in English/Hinglish ("my name is X", "this is X", "main X bol raha hoon", "X here")
  4. Indian scripts: (a) every word in Devanagari, Gurmukhi, Gujarati, Bengali, Odia, Tamil, Telugu, Kannada or
     Malayalam is reduced to a consonant skeleton and compared with the skeletons of known names (so "मनोज शर्मा",
     "ਮਨੋਜ" and "Manoj" all match); (b) "my name is X" / "I am X speaking" cues in Hindi, Marathi, Punjabi, Gujarati,
     Bengali, Urdu, Tamil, Telugu, Kannada and Malayalam. Digits in any script are read as ASCII first, so a phone number written
     in Devanagari digits is caught by layer 2.

Residual risk (documented): unknown names that appear without an introduction cue (in any script), names whose
consonant skeleton is shorter than three letters (e.g. "Raju", "Khan" written in an Indian script), names written in
Urdu script without a cue, landmarks that identify a home, and numbers written in words are not caught. Route names (e.g. "Shahpura") are kept on purpose: they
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


# ---------------------------------------------------------------------------------------- Indian scripts
# The Brahmic Unicode blocks share the ISCII layout, so one Devanagari table serves all of them via an offset.
INDIC_BLOCKS = [0x0900, 0x0980, 0x0A00, 0x0A80, 0x0B00, 0x0B80, 0x0C00, 0x0C80, 0x0D00]
_DEVA_CONSONANT = {
    "क": "k", "ख": "k", "ग": "g", "घ": "g", "ङ": "n", "च": "c", "छ": "c", "ज": "j", "झ": "j", "ञ": "n",
    "ट": "t", "ठ": "t", "ड": "d", "ढ": "d", "ण": "n", "त": "t", "थ": "t", "द": "d", "ध": "d", "न": "n", "ऩ": "n",
    "प": "p", "फ": "f", "ब": "b", "भ": "b", "म": "m", "य": "y", "र": "r", "ऱ": "r", "ल": "l", "ळ": "l", "ऴ": "l",
    "व": "v", "श": "s", "ष": "s", "स": "s", "ह": "h", "ऋ": "r", "ृ": "r", "ं": "n", "ँ": "n", "ः": "h",
    "क़": "k", "ख़": "k", "ग़": "g", "ज़": "j", "ड़": "r", "ढ़": "r", "फ़": "f", "य़": "y",
}
INDIC_WORD = re.compile(r"[\u0900-\u0DFF]+")


def _to_deva(ch: str) -> str:
    cp = ord(ch)
    if cp == 0x0A70:                       # Gurmukhi tippi (nasal) has no Devanagari twin at the same offset
        return "ं"
    for base in INDIC_BLOCKS:
        if base <= cp < base + 0x80:
            return chr(cp - base + 0x0900)
    return ch


def indic_skeleton(word: str) -> str:
    out = []
    for ch in word:
        c = _DEVA_CONSONANT.get(_to_deva(ch))
        if c and (not out or out[-1] != c):
            out.append(c)
    return "".join(out)


_LATIN_DIGRAPHS = [("chh", "c"), ("ngh", "nh"), ("ch", "c"), ("sh", "s"), ("ph", "f"), ("kh", "k"), ("gh", "g"), ("jh", "j"),
                   ("th", "t"), ("dh", "d"), ("bh", "b"), ("ck", "k"), ("z", "j"), ("w", "v"), ("q", "k"), ("x", "ks")]


def latin_skeleton(word: str, ngh: bool = True) -> str:
    w = re.sub(r"[^a-z]", "", word.lower())
    for a, b in _LATIN_DIGRAPHS:
        if a == "ngh" and not ngh:
            continue
        w = w.replace(a, b)
    w = re.sub(r"[aeiou]", "", w)
    return re.sub(r"(.)\1+", r"\1", w)


# "My name is X" / "I am X speaking" in Indian languages (the name may be in any script, including Latin).
_STOP = {"है", "हूँ", "हूं", "हु", "हुं", "बोल", "ہے", "ہوں", "আমি", "ਹੈ", "ਹਾਂ", "છે", "છું", "hai", "hoon", "hun", "hu"}
_W = r"([^\s,.!?।|،۔]+)"
INDIC_INTRO = re.compile(
    r"(?:मेरा|मेरो|म्हारो|हमारा|हमार)\s+नाम\s+" + _W + r"(?:\s+" + _W + r")?"          # Hindi / Rajasthani / Bhojpuri
    r"|(?:माझे|माझं|माझा)\s+नाव\s+" + _W + r"(?:\s+" + _W + r")?"                     # Marathi
    r"|मैं\s+" + _W + r"(?:\s+" + _W + r")?\s+(?=बोल)"                                 # Hindi "main X bol raha"
    r"|ਮੇਰਾ\s+ਨਾਮ\s+" + _W + r"(?:\s+" + _W + r")?|ਮੈਂ\s+" + _W + r"\s+(?=ਬੋਲ)"        # Punjabi
    r"|મારું\s+નામ\s+" + _W + r"(?:\s+" + _W + r")?"                                   # Gujarati
    r"|আমার\s+নাম\s+" + _W + r"(?:\s+" + _W + r")?"                                    # Bengali
    r"|میرا\s+نام\s+" + _W + r"(?:\s+" + _W + r")?"                                    # Urdu
    r"|என்\s+பெயர்\s+" + _W + r"|నా\s+పేరు\s+" + _W + r"|ನನ್ನ\s+ಹೆಸರು\s+" + _W + r"|എന്റെ\s+പേര്\s+" + _W)


class Masker:
    def __init__(self, terms: list[tuple[str, str]] | None = None):
        terms = sorted(terms or [], key=lambda t: -len(t[0]))
        self.dict_re = [(k, re.compile(r"(?<!\w)" + re.escape(t) + r"(?!\w)", re.I)) for t, k in terms]
        # known person names as consonant skeletons, for matching the same name written in an Indian script
        self.name_skeletons = {sk for t, k in terms if k == "PERSON" for part in t.split() for ngh in (True, False)
                               if len(sk := latin_skeleton(part, ngh)) >= 3}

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
        # digits in any script → ASCII, so numbers written in Devanagari etc. meet the same patterns
        text = "".join(str(int(ch)) if ch.isdecimal() and not ch.isascii() else ch for ch in text)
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

        def indic_intro(m):
            parts, last = [], m.start()
            for i in range(1, (m.lastindex or 0) + 1):
                g = m.group(i)
                if g is None:
                    continue
                parts.append(text[last:m.start(i)])
                if g.lower() in _STOP or g.startswith("["):
                    parts.append(g)
                else:
                    counts["PERSON"] = counts.get("PERSON", 0) + 1
                    parts.append("[PERSON]")
                last = m.end(i)
            parts.append(text[last:m.end()])
            return "".join(parts)
        text = INDIC_INTRO.sub(indic_intro, text)

        def indic_name(m):
            if indic_skeleton(m.group(0)) in self.name_skeletons:
                counts["PERSON"] = counts.get("PERSON", 0) + 1
                return "[PERSON]"
            return m.group(0)
        if self.name_skeletons:
            text = INDIC_WORD.sub(indic_name, text)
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
