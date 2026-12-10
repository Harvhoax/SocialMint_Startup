import shutil
import subprocess
from pathlib import Path

import pytest

from mintflow.config import Settings
from mintflow.db import init_db, make_engine, session_scope
from mintflow.media.ingest import ingest_folder
from mintflow.models import Client, Shoot

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def make_clip(path: Path, seconds: int = 2, audio: bool = True) -> None:
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
           f"testsrc=size=720x1280:rate=30:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-shortest"]
    cmd += ["-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True)


def test_ingest_adds_probes_and_dedupes(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    make_clip(raw / "pour.mp4")
    make_clip(raw / "silent.mp4", audio=False)
    shutil.copy(raw / "pour.mp4", raw / "pour_copy.mp4")

    settings = Settings(storage_dir=tmp_path / "store")
    engine = make_engine("sqlite://")
    init_db(engine)
    with session_scope(engine) as s:
        shoot = Shoot(client=Client(name="Cafe", slug="cafe"), label="test")
        s.add(shoot)
        s.flush()
        report = ingest_folder(s, shoot, raw, settings)

        assert sorted(report.added) == ["pour.mp4", "silent.mp4"]
        assert report.duplicates == ["pour_copy.mp4"]
        assert not report.failed
        by_name = {a.original_name: a for a in shoot.assets}
        pour = by_name["pour.mp4"]
        assert pour.has_audio and Path(pour.audio_path).exists()
        assert pour.width == 720 and pour.height == 1280
        assert pour.duration_s == pytest.approx(2, abs=0.1)
        assert Path(pour.proxy_path).exists()
        assert by_name["silent.mp4"].audio_path is None
