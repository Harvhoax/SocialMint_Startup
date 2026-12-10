"""Per-client correction pass: dish names, cafe name, areas, brand words.

Glossary file (JSON): {"Cold Coffee": ["kold coffee", "cold kofi"], "Chembur": ["chembure"]}
Exact variant matches always apply. Fuzzy matching (difflib) applies only to words of
5+ letters, so short common words like "hai" are never "corrected".
"""

import difflib
import json
import re
from dataclasses import replace
from pathlib import Path

from hinglish_captions.types import Transcript, Word

_PUNCT = re.compile(r"^(\W*)(.*?)(\W*)$")


class Glossary:
    def __init__(self, terms: dict[str, list[str]], fuzzy_cutoff: float = 0.85):
        self.cutoff = fuzzy_cutoff
        self.phrases: list[tuple[list[str], str]] = []  # (variant tokens, canonical)
        self.single: dict[str, str] = {}
        for canonical, variants in terms.items():
            for v in [canonical, *variants]:
                toks = v.lower().split()
                self.phrases.append((toks, canonical))
                if len(toks) == 1:
                    self.single[toks[0]] = canonical
        self.phrases.sort(key=lambda p: -len(p[0]))

    @classmethod
    def load(cls, path: Path) -> "Glossary":
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def apply(self, t: Transcript) -> Transcript:
        words = t.words
        out: list[Word] = []
        i = 0
        while i < len(words):
            matched = False
            for toks, canonical in self.phrases:
                n = len(toks)
                if n > 1 and i + n <= len(words) and [
                        _core(w.text).lower() for w in words[i:i + n]] == toks:
                    out.append(Word(canonical, words[i].start, words[i + n - 1].end,
                                    min(w.prob for w in words[i:i + n])))
                    i += n
                    matched = True
                    break
            if matched:
                continue
            out.append(self._fix_word(words[i]))
            i += 1
        return Transcript(t.model, t.language, out)

    def _fix_word(self, w: Word) -> Word:
        lead, core, trail = _PUNCT.match(w.text).groups()
        key = core.lower()
        if key in self.single:
            return replace(w, text=lead + self.single[key] + trail)
        if len(key) >= 5:
            hit = difflib.get_close_matches(key, list(self.single), n=1, cutoff=self.cutoff)
            if hit:
                return replace(w, text=lead + self.single[hit[0]] + trail)
        return w


def _core(text: str) -> str:
    return _PUNCT.match(text).group(2)
