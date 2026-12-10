from pathlib import Path

from hinglish_captions import CaptionStyle, Transcript, Word
from mintflow.db import init_db, make_engine, session_scope
from mintflow.models import Asset, Client, Shoot
from mintflow.speech import bakeoff, load_style, transcribe_asset, write_captions


class FakeTranscriber:
    def __init__(self, name: str, text: str):
        self.name, self.text = name, text

    def transcribe(self, audio: Path) -> Transcript:
        ws = [Word(w, i * 0.4, i * 0.4 + 0.3) for i, w in enumerate(self.text.split())]
        return Transcript(self.name, "hi", ws)


def test_transcribe_store_and_bakeoff(tmp_path):
    refs = tmp_path / "refs"
    refs.mkdir()
    sha = "abc123def456" + "0" * 52
    (refs / f"{sha[:12]}.txt").write_text("ye cold coffee bahut acchi hai", encoding="utf-8")

    engine = make_engine("sqlite://")
    init_db(engine)
    with session_scope(engine) as s:
        shoot = Shoot(client=Client(name="Cafe", slug="cafe"), label="t")
        asset = Asset(shoot=shoot, sha256=sha, original_name="a.mp4", original_path="a.mp4",
                      audio_path="a.wav", duration_s=10.0)
        s.add(asset)
        s.flush()
        transcribe_asset(s, asset, FakeTranscriber("good", "ye cold coffee bohot acchi he"))
        transcribe_asset(s, asset, FakeTranscriber("bad", "the gold toffee"))
        fixed = FakeTranscriber("good", "ye cold coffee bahut acchi hai")
        rerun = transcribe_asset(s, asset, fixed)
        assert rerun.data["words"][3]["text"] == "bahut"  # re-run replaces, no duplicate row

        rows = bakeoff(s, ["bad", "good"], refs)
        assert [r.model for r in rows] == ["good", "bad"]
        assert rows[0].wer_strict == 0.0
        assert rows[0].realtime_factor is not None


def test_style_file_and_caption_files(tmp_path):
    style_file = tmp_path / "style.json"
    style_file.write_text('{"font": "Baloo 2", "highlight": "#00FF00"}', encoding="utf-8")
    st = load_style(style_file)
    assert isinstance(st, CaptionStyle) and st.font == "Baloo 2"

    t = Transcript("m", "hi", [Word("ekdum", 0, 0.4), Word("fresh", 0.4, 0.8)])
    srt, ass = write_captions(t, tmp_path / "out", "x", st)
    assert "ekdum fresh" in srt.read_text(encoding="utf-8")
    assert "Baloo 2" in ass.read_text(encoding="utf-8")


def test_unknown_style_key_rejected(tmp_path):
    f = tmp_path / "s.json"
    f.write_text('{"colour": "#fff"}', encoding="utf-8")
    try:
        load_style(f)
    except ValueError as e:
        assert "colour" in str(e)
    else:
        raise AssertionError("expected ValueError")
