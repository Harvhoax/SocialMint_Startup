import pytest

from hinglish_captions import CaptionStyle, Glossary, Transcript, Word, group_words, to_ass, to_srt
from hinglish_captions.captions import GroupRules
from hinglish_captions.script import has_devanagari, romanize
from hinglish_captions.wer import wer


def words(spec: str, gap: float = 0.0, dur: float = 0.3) -> list[Word]:
    out, t = [], 0.0
    for w in spec.split():
        out.append(Word(w, round(t, 3), round(t + dur, 3)))
        t += dur + gap
    return out


@pytest.mark.parametrize("dev, roman", [
    ("एकदम", "ekdam"), ("कॉफ़ी", "kofi"), ("नमस्ते", "namaste"), ("बहुत", "bahut"),
    ("अच्छा", "achchha"), ("है", "hai"), ("समझना", "samajhna"), ("कमरा", "kamra"),
])
def test_romanize(dev, roman):
    assert romanize(dev) == roman


def test_romanize_mixed_keeps_latin():
    out = romanize("ekdum fresh कॉफ़ी")
    assert out == "ekdum fresh kofi" and not has_devanagari(out)


def test_group_breaks_on_pause_and_length():
    ws = words("ekdum fresh cold coffee") + [Word("try", 2.0, 2.3), Word("karo", 2.3, 2.6)]
    lines = group_words(ws, GroupRules(max_words=4, max_chars=22))
    assert [ln.text for ln in lines] == ["ekdum fresh cold", "coffee", "try karo"]


def test_min_duration_never_overlaps_next():
    ws = [Word("hi", 0.0, 0.1), Word("there", 0.15, 0.2)]
    lines = group_words(ws, GroupRules(max_words=1))
    assert lines[0].end <= lines[1].start


def test_srt_format():
    srt = to_srt(group_words(words("ekdum fresh")))
    assert srt.startswith("1\n00:00:00,000 --> 00:00:00,600\nekdum fresh")


def test_ass_karaoke_and_colours():
    ass = to_ass(group_words(words("ekdum fresh")), CaptionStyle(primary="#FFFFFF",
                                                                 highlight="#FF0000"))
    assert "Style: brand,Poppins,72,&H000000FF,&H00FFFFFF" in ass  # red highlight as BGR
    assert "{\\k30}ekdum {\\k30}fresh" in ass


def test_ass_escapes_braces():
    ass = to_ass(group_words([Word("{bad}", 0, 1)]), CaptionStyle(karaoke=False))
    assert "(bad)" in ass and "{bad}" not in ass


def test_glossary_phrase_fuzzy_and_short_word_safety():
    g = Glossary({"Cold Coffee": ["kold kofi"], "Chembur": []})
    t = Transcript("m", "hi", words("kold kofi at chembure hai"))
    out = g.apply(t)
    assert [w.text for w in out.words] == ["Cold Coffee", "at", "Chembur", "hai"]
    assert out.words[0].start == 0.0 and out.words[0].end == 0.6


def test_wer_strict_vs_loose():
    ref, hyp = "ye coffee bahut acchi hai", "ye coffee bohot acchi he"
    assert wer(ref, hyp).wer == pytest.approx(0.4)
    assert wer(ref, hyp, lenient=True).wer == 0.0


def test_wer_counts_operations():
    r = wer("a b c d", "a x c d e")
    assert (r.substitutions, r.deletions, r.insertions) == (1, 0, 1)
