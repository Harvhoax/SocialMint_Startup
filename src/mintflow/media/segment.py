"""Pure segmentation logic: per-sample quality metrics in, usable/unusable segments out.

Kept free of video I/O so it can be unit-tested with synthetic arrays.
Phone footage is mostly long single takes with no cuts, so scene cuts alone are not enough:
each scene is split further into runs of consistently good or bad frames.
"""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Thresholds:
    # Starting values for 360px-wide grayscale frames. Calibrate against eval/shot_labels.csv.
    min_sharpness: float = 30.0      # Laplacian variance below this = blurry
    min_exposure: float = 0.12       # mean luma (0-1) below this = too dark
    max_exposure: float = 0.92       # above this = blown out
    max_clipped: float = 0.5         # fraction of pixels crushed or blown
    max_shake: float = 0.012         # jitter as a fraction of frame width per frame
    min_run_s: float = 0.4           # runs shorter than this merge into neighbours
    min_shot_s: float = 0.8          # usable runs shorter than this are rejected
    max_shot_s: float = 6.0          # usable runs longer than this are split


@dataclass
class Metrics:
    """Per-sample arrays, all the same length, sampled at times `t` (seconds)."""

    t: np.ndarray
    sharpness: np.ndarray
    exposure: np.ndarray
    clipped: np.ndarray
    shake: np.ndarray
    motion: np.ndarray


@dataclass
class Segment:
    start_s: float
    end_s: float
    usable: bool
    reason: str | None
    sharpness: float
    exposure: float
    clipped: float
    shake: float
    motion: float
    score: float


def frame_reasons(m: Metrics, th: Thresholds) -> list[str | None]:
    reasons: list[str | None] = []
    for i in range(len(m.t)):
        if m.exposure[i] < th.min_exposure:
            reasons.append("too_dark")
        elif m.exposure[i] > th.max_exposure:
            reasons.append("too_bright")
        elif m.clipped[i] > th.max_clipped:
            reasons.append("clipped")
        elif m.sharpness[i] < th.min_sharpness:
            reasons.append("blurry")
        elif m.shake[i] > th.max_shake:
            reasons.append("shaky")
        else:
            reasons.append(None)
    return reasons


def _runs(labels: list[bool]) -> list[tuple[int, int, bool]]:
    """(start_idx, end_idx_exclusive, good) for consecutive equal labels."""
    runs: list[tuple[int, int, bool]] = []
    start = 0
    for i in range(1, len(labels) + 1):
        if i == len(labels) or labels[i] != labels[start]:
            runs.append((start, i, labels[start]))
            start = i
    return runs


def _absorb_short(runs: list[tuple[int, int, bool]], min_len: int) -> list[tuple[int, int, bool]]:
    """Flip runs shorter than min_len to their neighbours' label, then re-merge."""
    if len(runs) <= 1:
        return runs
    labels: list[bool] = []
    for i, (a, b, good) in enumerate(runs):
        if b - a < min_len and 0 < i < len(runs) - 1:
            good = runs[i - 1][2]
        labels.extend([good] * (b - a))
    return _runs(labels)


def score(sharp: float, exposure: float, shake: float, motion: float, th: Thresholds) -> float:
    """0-1 heuristic. Replaced by learned weights once editor keep/drop data exists."""
    s_sharp = float(np.clip(np.log1p(sharp / th.min_sharpness) / np.log1p(10), 0, 1))
    s_expo = float(1 - min(abs(exposure - 0.5) / 0.5, 1))
    s_steady = float(1 - min(shake / th.max_shake, 1))
    s_motion = float(np.exp(-((motion - 0.04) ** 2) / (2 * 0.03**2)))  # some motion is good
    return round(0.35 * s_sharp + 0.2 * s_expo + 0.3 * s_steady + 0.15 * s_motion, 4)


def segment_scene(
    m: Metrics, scene: tuple[float, float], th: Thresholds, sample_dt: float
) -> list[Segment]:
    lo, hi = scene
    idx = np.where((m.t >= lo) & (m.t < hi))[0]
    if len(idx) == 0:
        return []
    sub = Metrics(*(arr[idx] for arr in (m.t, m.sharpness, m.exposure, m.clipped, m.shake,
                                         m.motion)))
    reasons = frame_reasons(sub, th)
    min_run = max(1, round(th.min_run_s / sample_dt))
    runs = _absorb_short(_runs([r is None for r in reasons]), min_run)

    out: list[Segment] = []
    for a, b, good in runs:
        start = lo if a == 0 else float(sub.t[a])
        end = hi if b == len(sub.t) else float(sub.t[b])
        pieces = [(start, end)]
        if good and end - start > th.max_shot_s:
            n = int(np.ceil((end - start) / th.max_shot_s))
            edges = np.linspace(start, end, n + 1)
            pieces = list(zip(edges[:-1], edges[1:], strict=True))
        for ps, pe in pieces:
            sel = (sub.t >= ps) & (sub.t < pe)
            if not sel.any():
                sel = np.zeros(len(sub.t), bool)
                sel[a] = True
            agg = {k: float(np.mean(getattr(sub, k)[sel]))
                   for k in ("sharpness", "exposure", "clipped", "shake", "motion")}
            reason = None
            usable = good
            if not good:
                bad = [r for r, s in zip(reasons, sel, strict=True) if s and r]
                reason = max(set(bad), key=bad.count) if bad else "low_quality"
            elif pe - ps < th.min_shot_s:
                usable, reason = False, "too_short"
            out.append(Segment(float(ps), float(pe), usable, reason, **agg,
                               score=score(agg["sharpness"], agg["exposure"], agg["shake"],
                                           agg["motion"], th)))
    return out


def segment(
    m: Metrics, scenes: list[tuple[float, float]], th: Thresholds, sample_dt: float
) -> list[Segment]:
    result: list[Segment] = []
    for sc in scenes:
        result.extend(segment_scene(m, sc, th, sample_dt))
    return result
