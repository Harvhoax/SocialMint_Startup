import shutil
import subprocess

import pytest
from sqlalchemy import inspect

from mintflow.config import Settings
from mintflow.db import init_db, make_engine, migrate, session_scope
from mintflow.media.analyze import analyze_asset
from mintflow.media.ingest import ingest_folder
from mintflow.models import Base, Client, Shoot

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


@needs_ffmpeg
def test_dark_section_rejected(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    # 3 s of sharp moving test pattern, then 2 s of black.
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=30:duration=3",
        "-f", "lavfi", "-i", "color=black:size=720x1280:rate=30:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=300:duration=5",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
        "-map", "[v]", "-map", "2:a", "-pix_fmt", "yuv420p", str(raw / "take.mp4"),
    ], check=True)

    settings = Settings(storage_dir=tmp_path / "store")
    engine = make_engine("sqlite://")
    init_db(engine)
    with session_scope(engine) as s:
        shoot = Shoot(client=Client(name="Cafe", slug="cafe"), label="t")
        s.add(shoot)
        s.flush()
        ingest_folder(s, shoot, raw, settings)
        asset = shoot.assets[0]
        segs = analyze_asset(s, asset, settings)

        usable = [g for g in segs if g.usable]
        dark = [g for g in segs if g.reason == "too_dark"]
        assert usable and usable[0].start_s < 0.5
        assert dark and abs(dark[0].start_s - 3.0) < 0.5
        assert all(sh.thumb_path for sh in asset.shots)
        assert asset.shots[0].loudness is not None


def test_migrations_match_models(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'm.db'}")
    migrate(engine)
    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        cols = {c["name"] for c in insp.get_columns(table.name)}
        assert cols == {c.name for c in table.columns}, table.name
