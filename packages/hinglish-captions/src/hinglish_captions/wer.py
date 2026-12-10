"""Word error rate for Hinglish, where the same word has several accepted spellings.

strict WER: exact tokens after lowercasing and stripping punctuation.
loose WER: also normalises spelling variants ("hai"/"he", "kya"/"kia", doubled vowels),
which is what matters for whether a caption reads correctly.
"""

import re
from dataclasses import dataclass

VARIANTS = {
    "he": "hai", "hain": "hai", "hei": "hai", "kia": "kya", "kyaa": "kya", "nahi": "nahin",
    "nai": "nahin", "nahee": "nahin", "mein": "me", "main": "me", "hum": "ham", "toh": "to",
    "bhot": "bahut", "bohot": "bahut", "bahot": "bahut", "accha": "acha", "achha": "acha",
    "ekdam": "ekdum", "yaar": "yar", "kar": "kar", "karo": "karo", "ok": "okay",
}


def tokens(text: str) -> list[str]:
    return re.findall(r"[\w']+", text.lower())


def loose(tok: str) -> str:
    tok = re.sub(r"(.)\1+", r"\1", tok)        # aa -> a, ee -> e, kk -> k
    tok = tok.replace("w", "v").replace("z", "j")
    return VARIANTS.get(tok, tok)


@dataclass
class WerResult:
    wer: float
    substitutions: int
    deletions: int
    insertions: int
    ref_words: int


def wer(reference: str, hypothesis: str, lenient: bool = False) -> WerResult:
    ref, hyp = tokens(reference), tokens(hypothesis)
    if lenient:
        ref, hyp = [loose(t) for t in ref], [loose(t) for t in hyp]
    n, m = len(ref), len(hyp)
    # dp[i][j] = (cost, subs, dels, ins)
    dp = [[(0, 0, 0, 0)] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = (i, 0, i, 0)
    for j in range(1, m + 1):
        dp[0][j] = (j, 0, 0, j)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            if ref[i - 1] == hyp[j - 1]:
                dp[i][j] = dp[i - 1][j - 1]
                continue
            s, d, ins = dp[i - 1][j - 1], dp[i - 1][j], dp[i][j - 1]
            dp[i][j] = min(
                (s[0] + 1, s[1] + 1, s[2], s[3]),
                (d[0] + 1, d[1], d[2] + 1, d[3]),
                (ins[0] + 1, ins[1], ins[2], ins[3] + 1),
            )
    cost, subs, dels, inss = dp[n][m]
    return WerResult(round(cost / n, 4) if n else float(m > 0), subs, dels, inss, n)
