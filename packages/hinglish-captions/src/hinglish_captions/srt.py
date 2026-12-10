"""Fix an existing SRT file: romanise Devanagari, apply a glossary. No speech model needed.

This is the piece other video tools can call after their own Whisper step, e.g.
``romanize_srt_text(open("out.srt").read())``.
"""

import re

from hinglish_captions.glossary import Glossary
from hinglish_captions.script import romanize
from hinglish_captions.types import Transcript, Word

_TIME = re.compile(r"^\d{2}:\d{2}:\d{2}[,.]\d{3} --> \d{2}:\d{2}:\d{2}[,.]\d{3}")


def romanize_line(text: str, glossary: Glossary | None = None) -> str:
    out = romanize(text)
    if glossary is None:
        return out
    words = [Word(w, 0.0, 0.0, 1.0) for w in out.split()]
    return " ".join(w.text for w in glossary.apply(Transcript("", "", words)).words)


def romanize_srt_text(srt: str, glossary: Glossary | None = None) -> str:
    """Rewrite only caption text lines; numbering and timings are left untouched."""
    lines = srt.splitlines()
    out = []
    for i, line in enumerate(lines):
        is_index = line.strip().isdigit() and i + 1 < len(lines) and _TIME.match(lines[i + 1])
        if not line.strip() or is_index or _TIME.match(line):
            out.append(line)
        else:
            out.append(romanize_line(line, glossary))
    return "\n".join(out) + ("\n" if srt.endswith("\n") else "")
