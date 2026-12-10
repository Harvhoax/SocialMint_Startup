"""Stage 2: shot analysis. Deterministic, no AI model: OpenCV metrics + PySceneDetect cuts."""

import wave
from pathlib import Path

import cv2
import numpy as np
from scenedetect import ContentDetector, detect
from sqlalchemy.orm import Session

from mintflow.config import Settings
from mintflow.media.segment import Metrics, Segment, Thresholds, segment
from mintflow.models import Asset, Shot

ANALYZER_VERSION = "0.1.0"
SAMPLE_FPS = 5
WORK_WIDTH = 360


def content_rect(asset: Asset, settings: Settings) -> tuple[int, int, int, int]:
    """Region of the padded proxy that holds real picture (x, y, w, h)."""
    W, H = settings.proxy_width, settings.proxy_height
    if not asset.width or not asset.height:
        return 0, 0, W, H
    s = min(W / asset.width, H / asset.height)
    w, h = int(asset.width * s), int(asset.height * s)
    return (W - w) // 2, (H - h) // 2, w, h


def frame_metrics(video: Path, rect: tuple[int, int, int, int]) -> tuple[Metrics, float]:
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open {video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, round(fps / SAMPLE_FPS))
    x, y, w, h = rect
    scale = WORK_WIDTH / w
    size = (WORK_WIDTH, max(2, int(h * scale)))
    window = cv2.createHanningWindow((size[0], size[1]), cv2.CV_64F)

    shifts: list[tuple[float, float]] = []
    diffs: list[float] = []
    samples: list[tuple[float, float, float, float, int]] = []  # t, sharp, expo, clipped, frame
    prev = None
    i = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        gray = cv2.cvtColor(cv2.resize(frame[y:y + h, x:x + w], size), cv2.COLOR_BGR2GRAY)
        g64 = gray.astype(np.float64)
        if prev is None:
            shifts.append((0.0, 0.0))
            diffs.append(0.0)
        else:
            (dx, dy), _ = cv2.phaseCorrelate(prev, g64, window)
            shifts.append((dx, dy))
            diffs.append(float(np.mean(cv2.absdiff(gray, prev.astype(np.uint8)))) / 255)
        prev = g64
        if i % step == 0:
            sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            expo = float(gray.mean()) / 255
            clipped = float(np.mean((gray < 10) | (gray > 245)))
            samples.append((i / fps, sharp, expo, clipped, i))
        i += 1
    cap.release()
    if not samples:
        raise RuntimeError(f"No frames decoded from {video}")

    # Shake = high-frequency camera jitter: per-frame shift minus its 0.5 s moving average.
    path = np.cumsum(np.array(shifts), axis=0)
    k = max(3, int(fps / 2) | 1)
    kernel = np.ones(k) / k
    smooth = np.stack(
        [np.convolve(np.pad(path[:, d], k // 2, mode="edge"), kernel, "valid") for d in (0, 1)],
        axis=1,
    )
    jitter = np.linalg.norm(np.diff(path - smooth, axis=0, prepend=0), axis=1) / WORK_WIDTH
    diffs_arr = np.array(diffs)

    half = step // 2 + 1
    shake, motion = [], []
    for *_, fi in samples:
        lo, hi = max(0, fi - half), min(len(jitter), fi + half)
        shake.append(float(jitter[lo:hi].mean()))
        motion.append(float(diffs_arr[lo:hi].mean()))

    arr = np.array([s[:4] for s in samples])
    return (
        Metrics(arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3], np.array(shake), np.array(motion)),
        step / fps,
    )


def scene_cuts(video: Path, duration: float) -> list[tuple[float, float]]:
    scenes = detect(str(video), ContentDetector())
    if not scenes:
        return [(0.0, duration)]
    return [(float(a.seconds), float(b.seconds)) for a, b in scenes]


def loudness_dbfs(wav: Path, start: float, end: float) -> float | None:
    with wave.open(str(wav), "rb") as w:
        rate = w.getframerate()
        w.setpos(min(int(start * rate), w.getnframes()))
        n = max(0, int((end - start) * rate))
        data = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float64)
    if data.size == 0:
        return None
    rms = np.sqrt(np.mean(data**2)) / 32768
    return round(float(20 * np.log10(max(rms, 1e-6))), 2)


def save_thumb(video: Path, t: float, rect: tuple[int, int, int, int], dst: Path) -> bool:
    cap = cv2.VideoCapture(str(video))
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
    ok, frame = cap.read()
    cap.release()
    if not ok:
        return False
    x, y, w, h = rect
    crop = frame[y:y + h, x:x + w]
    crop = cv2.resize(crop, (270, max(2, int(h * 270 / w))))
    dst.parent.mkdir(parents=True, exist_ok=True)
    return bool(cv2.imwrite(str(dst), crop, [cv2.IMWRITE_JPEG_QUALITY, 80]))


def analyze_asset(
    session: Session, asset: Asset, settings: Settings, th: Thresholds | None = None
) -> list[Segment]:
    if not asset.proxy_path:
        raise RuntimeError(f"Asset {asset.id} has no proxy; re-ingest without --no-proxy")
    th = th or Thresholds()
    proxy = Path(asset.proxy_path)
    rect = content_rect(asset, settings)
    metrics, dt = frame_metrics(proxy, rect)
    duration = asset.duration_s or float(metrics.t[-1] + dt)
    segs = segment(metrics, scene_cuts(proxy, duration), th, dt)

    asset.shots.clear()
    session.flush()
    thumbs = proxy.parent.parent / "thumbs"
    for n, sg in enumerate(segs):
        thumb = thumbs / f"{asset.sha256[:12]}_{n:03d}.jpg"
        has_thumb = save_thumb(proxy, (sg.start_s + sg.end_s) / 2, rect, thumb)
        asset.shots.append(Shot(
            start_s=round(sg.start_s, 3), end_s=round(sg.end_s, 3),
            sharpness=round(sg.sharpness, 2), exposure=round(sg.exposure, 4),
            clipped=round(sg.clipped, 4), shake=round(sg.shake, 5), motion=round(sg.motion, 4),
            loudness=loudness_dbfs(Path(asset.audio_path), sg.start_s, sg.end_s)
            if asset.audio_path else None,
            score=sg.score, usable=sg.usable, reject_reason=sg.reason,
            thumb_path=str(thumb) if has_thumb else None, analyzer_version=ANALYZER_VERSION,
        ))
    session.flush()
    return segs
