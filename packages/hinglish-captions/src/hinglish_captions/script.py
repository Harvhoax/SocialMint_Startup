"""Devanagari to casual Roman Hinglish ("ekdum", not "ekadama").

Rule-based v0: consonant + vowel-sign mapping with schwa deletion at word end and in the
common C-a-C-V position. Good enough for captions; corrections go in the client glossary.
"""

import re

_DEV = re.compile(r"[ऀ-ॿ]")

CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j",
    "झ": "jh", "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t",
    "थ": "th", "द": "d", "ध": "dh", "न": "n", "प": "p", "फ": "ph", "ब": "b", "भ": "bh",
    "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s",
    "ह": "h", "क़": "q", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "d", "ढ़": "rh", "फ़": "f",
}
VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ए": "e", "ऐ": "ai",
    "ओ": "o", "औ": "au", "ऋ": "ri", "ऑ": "o",
}
SIGNS = {
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "े": "e", "ै": "ai", "ो": "o",
    "ौ": "au", "ृ": "ri", "ॉ": "o",
}
NASAL = {"ं": "n", "ँ": "n"}
VIRAMA = "्"
NUKTA = "़"


def has_devanagari(text: str) -> bool:
    return bool(_DEV.search(text))


def _romanize_word(word: str) -> str:
    # Pre-compose consonant + nukta
    chars: list[str] = []
    for ch in word:
        if ch == NUKTA and chars:
            chars[-1] += ch
        else:
            chars.append(ch)

    # Tokens: [roman, kind, vowel]; kind in C/V/N/O. "@" marks the inherent schwa so it can be
    # told apart from an explicit "aa" sign during deletion.
    out: list[list[str]] = []
    for ch in chars:
        if ch in CONSONANTS:
            out.append([CONSONANTS[ch], "C", "@"])
        elif ch in SIGNS and out and out[-1][1] == "C":
            out[-1][2] = SIGNS[ch]
        elif ch == VIRAMA and out and out[-1][1] == "C":
            out[-1][2] = ""
        elif ch in NASAL:
            out.append([NASAL[ch], "N", ""])
        elif ch in VOWELS:
            out.append([VOWELS[ch], "V", ""])
        elif ch == "ः":
            out.append(["h", "N", ""])
        else:
            out.append([ch, "O", ""])

    def voiced(tok: list[str]) -> bool:
        return tok[1] == "V" or (tok[1] == "C" and tok[2] != "")

    # 1. Final schwa: "kamal" not "kamala" (single-syllable words keep it).
    if len(out) > 1 and out[-1][1] == "C" and out[-1][2] == "@":
        out[-1][2] = ""
    # 2. Medial schwa, right to left: V C[@] C V -> drop it ("samajhna", "kamra", "ekdam").
    for idx in range(len(out) - 2, 0, -1):
        t, prev, nxt = out[idx], out[idx - 1], out[idx + 1]
        if t[1] == "C" and t[2] == "@" and voiced(prev) and nxt[1] == "C" and nxt[2] != "":
            t[2] = ""
    return "".join(r + v.replace("@", "a") for r, _k, v in out)


def romanize(text: str) -> str:
    return re.sub(r"[ऀ-ॿ]+", lambda m: _romanize_word(m.group(0)), text).replace(
        "।", ".")
