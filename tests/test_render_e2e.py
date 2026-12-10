import json
import shutil
import subprocess
from pathlib import Path
from xml.etree.ElementTree import fromstring

import pytest

from hinglish_captions import CaptionStyle, Transcript, Word
from mintflow.config import Settings
from mintflow.db import init_db, make_engine, session_scope
from mintflow.drafting import create_drafts
from mintflow.media.analyze import analyze_asset
from mintflow.media.ingest import ingest_folder
from mintflow.models import Client, Shoot
from mintflow.planner import PlanRequest
from mintflow.speech import save_transcript

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def ffprobe(path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                          "-show_streams", str(path)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_shoot_to_three_rendered_drafts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # relative storage dir, like the default .env
    raw = tmp_path / "raw"
    raw.mkdir()
    sizes = ["720x1280", "1280x720", "1080x1080"]  # portrait, landscape, square sources
    for i, size in enumerate(sizes):
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        f"testsrc2=size={size}:rate=30:duration=6", "-f", "lavfi", "-i",
                        f"sine=frequency={300 + 100 * i}:duration=6", "-pix_fmt", "yuv420p",
                        str(raw / f"clip{i}.mp4")], check=True)
    music = tmp_path / "music.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "aevalsrc=sin(2*PI*220*t)*lt(mod(t\\,0.5)\\,0.05):s=44100:d=20",
                    str(music)], check=True)

    settings = Settings(storage_dir=Path("store"))
    engine = make_engine("sqlite://")
    init_db(engine)
    with session_scope(engine) as s:
        shoot = Shoot(client=Client(name="Cafe", slug="cafe"), label="t")
        s.add(shoot)
        s.flush()
        ingest_folder(s, shoot, raw, settings)
        for a in shoot.assets:
            analyze_asset(s, a, settings)
        a0 = shoot.assets[0]
        save_transcript(s, a0, Transcript("fake", "hi", [
            Word("ekdum", 0.2, 0.6), Word("fresh", 0.6, 1.0), Word("coffee", 1.0, 1.5)]), 0.1)

        req = PlanRequest(target_s=8, music_track=str(music), offer_code="CHMB10",
                          beats=[i * 0.5 for i in range(40)])
        reel, outs = create_drafts(s, shoot, settings, req, CaptionStyle(), "fake", "Test")
        assert reel.state == "drafted" and len(outs) == 3

        for o in outs:
            info = ffprobe(o.video)
            v = next(st for st in info["streams"] if st["codec_type"] == "video")
            assert (v["width"], v["height"]) == (1080, 1920)
            assert any(st["codec_type"] == "audio" for st in info["streams"])
            assert float(info["format"]["duration"]) == pytest.approx(o.duration_s, abs=0.15)
            xml = fromstring(o.fcpxml.read_text(encoding="utf-8").split("\n", 2)[2])
            clips = xml.findall(".//spine/asset-clip")
            assert clips and all(c.get("ref") for c in clips)
