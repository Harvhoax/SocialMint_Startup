"""Thin wrappers around ffprobe/ffmpeg. Arguments are always passed as lists (no shell)."""

import json
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from mintflow.config import Settings


@dataclass(frozen=True)
class ProbeResult:
    duration_s: float
    width: int | None
    height: int | None
    fps: float | None
    has_audio: bool
    raw: dict


class MediaError(RuntimeError):
    pass


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise MediaError(f"{Path(cmd[0]).name} failed: {proc.stderr.strip()[-800:]}")
    return proc


def probe(path: Path, settings: Settings) -> ProbeResult:
    proc = run([
        settings.ffprobe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ])
    data = json.loads(proc.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise MediaError(f"No video stream in {path.name}")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    fps = None
    rate = video.get("avg_frame_rate") or video.get("r_frame_rate")
    if rate and rate != "0/0":
        fps = float(Fraction(rate))
    width, height = video.get("width"), video.get("height")
    rotation = _rotation(video)
    if rotation in (90, 270) and width and height:
        width, height = height, width
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    return ProbeResult(duration, width, height, fps, has_audio, data)


def _rotation(video: dict) -> int:
    for side in video.get("side_data_list", []) or []:
        if "rotation" in side:
            return abs(int(side["rotation"])) % 360
    tag = (video.get("tags") or {}).get("rotate")
    return abs(int(tag)) % 360 if tag else 0


def make_proxy(src: Path, dst: Path, settings: Settings) -> None:
    """Constant-frame-rate 9:16 proxy (scaled + padded, never cropped) for analysis and preview."""
    w, h = settings.proxy_width, settings.proxy_height
    vf = (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={settings.proxy_fps},format=yuv420p"
    )
    dst.parent.mkdir(parents=True, exist_ok=True)
    run([
        settings.ffmpeg, "-y", "-v", "error", "-i", str(src), "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k", str(dst),
    ])


def extract_audio(src: Path, dst: Path, settings: Settings) -> None:
    """16 kHz mono WAV: the input format speech models expect."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    run([
        settings.ffmpeg, "-y", "-v", "error", "-i", str(src),
        "-vn", "-ac", "1", "-ar", "16000", str(dst),
    ])
