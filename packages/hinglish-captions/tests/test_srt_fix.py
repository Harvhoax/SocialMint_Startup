from hinglish_captions.cli import main
from hinglish_captions.glossary import Glossary
from hinglish_captions.srt import romanize_srt_text

SRT = """1
00:00:00,000 --> 00:00:01,500
यह कोल्ड कॉफी एकदम fresh है

2
00:00:01,500 --> 00:00:03,000
Kember mein aao
"""


def test_fix_keeps_numbers_and_timings_and_romanises_text():
    out = romanize_srt_text(SRT, Glossary({"Chembur": ["Kember"]}))
    lines = out.splitlines()
    assert lines[0] == "1" and lines[1] == "00:00:00,000 --> 00:00:01,500"
    assert "ekdam fresh" in lines[2] and not any("ऀ" <= ch <= "ॿ" for ch in out)
    assert lines[6] == "Chembur mein aao"
    assert out.endswith("\n")


def test_cli_fix(tmp_path):
    src, dst = tmp_path / "in.srt", tmp_path / "out.srt"
    src.write_text(SRT, encoding="utf-8")
    assert main(["fix", str(src), "--out", str(dst)]) == 0
    assert "ekdam" in dst.read_text(encoding="utf-8")
