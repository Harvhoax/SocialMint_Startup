"""Pre-flight score: which of the three drafts is most likely to hold attention, and why.

Two layers, and the page always says which one produced the number:

1. Rules of thumb (always available). Measured from the rendered video and its edit plan:
   how fast something changes, whether the first second moves, is sharp and bright enough,
   pacing, length, words on screen early, an offer to act on. Each rule adds or removes
   points and gives its reason. This is a checklist, not a prediction.

2. A learned model (only once it has earned it). Ridge regression on the same features,
   trained on this agency's published reels with Instagram results (saves + shares per
   1,000 reach). It is used only with enough reels and when leave-one-out testing shows it
   ranks reels better than chance; otherwise the page says the model isn't trusted yet.

Runs on CPU with OpenCV and NumPy: no PyTorch, no paid API.
"""

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from mintflow.editplan import EditPlan
from mintflow.models import Draft, EditPlanRecord, Post, PreflightScore

VERSION = "pf-0.1"
FEATURES = ["duration_s", "first_change_s", "cuts_per_10s", "hook_motion", "hook_sharpness",
            "hook_brightness", "colorfulness", "words_in_first_s", "caption_coverage",
            "has_offer", "has_music"]
MIN_TRAIN = 12        # published reels with results before the model is considered
MIN_SPEARMAN = 0.3    # leave-one-out rank correlation it must reach to be used


# ---- features -------------------------------------------------------------------------------

def _frames(video: Path, fps: float = 4.0, width: int = 270) -> tuple[list[np.ndarray], float]:
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f"Cannot open {video}")
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, round(src_fps / fps))
    out, i = [], 0
    while True:
        if not cap.grab():  # grab() skips converting frames we don't sample
            break
        if i % step == 0:
            ok, frame = cap.retrieve()
            if not ok:
                break
            h = int(frame.shape[0] * width / frame.shape[1])
            out.append(cv2.resize(frame, (width, h), interpolation=cv2.INTER_AREA))
        i += 1
    cap.release()
    return out, src_fps / step


def _colorfulness(img: np.ndarray) -> float:
    """Hasler & Süsstrunk (2003) colourfulness metric, 0 = grey, ~100+ = vivid."""
    b, g, r = (img[..., k].astype(np.float32) for k in range(3))
    rg, yb = np.abs(r - g), np.abs(0.5 * (r + g) - b)
    return float(np.hypot(rg.std(), yb.std()) + 0.3 * np.hypot(rg.mean(), yb.mean()))


def features(video: Path, plan: EditPlan) -> dict[str, float]:
    frames, fps = _frames(video)
    if not frames:
        raise ValueError(f"No frames in {video}")
    n_hook = max(2, int(round(fps * 1.0)))           # first second
    hook = frames[:n_hook]
    grey = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in hook]
    motion = [float(np.mean(cv2.absdiff(a, b))) / 255 for a, b in zip(grey, grey[1:],
                                                                      strict=False)]
    durations = [c.duration_s for c in plan.clips]
    total = sum(durations)
    covered = sum(min(c.end_s, total) - c.start_s for c in plan.captions if c.start_s < total)
    return {
        "duration_s": round(total, 2),
        "first_change_s": round(durations[0], 2) if len(durations) > 1 else round(total, 2),
        "cuts_per_10s": round((len(durations) - 1) * 10 / total, 2) if total else 0.0,
        "hook_motion": round(float(np.mean(motion)) if motion else 0.0, 4),
        "hook_sharpness": round(float(np.mean([cv2.Laplacian(g, cv2.CV_64F).var()
                                               for g in grey])), 1),
        "hook_brightness": round(float(np.mean([g.mean() for g in grey])) / 255, 3),
        "colorfulness": round(float(np.mean([_colorfulness(f) for f in frames[::2]])), 1),
        "words_in_first_s": 1.0 if any(c.start_s < 1.0 for c in plan.captions) else 0.0,
        "caption_coverage": round(covered / total, 2) if total else 0.0,
        "has_offer": 1.0 if any(o.type == "offer_code" for o in plan.overlays) else 0.0,
        "has_music": 1.0 if plan.audio.track else 0.0,
    }


# ---- rules ----------------------------------------------------------------------------------

@dataclass
class Reason:
    points: int
    why: str


def rules(f: dict[str, float]) -> tuple[float, list[Reason]]:
    """Rules of thumb for short food/cafe reels. Each one says what it saw."""
    r: list[Reason] = []

    def add(points: int, why: str) -> None:
        r.append(Reason(points, why))

    if f["first_change_s"] <= 2.0:
        add(10, f"Something changes by {f['first_change_s']:.1f} s")
    elif f["first_change_s"] > 3.5:
        add(-10, f"First shot holds {f['first_change_s']:.1f} s; viewers may swipe first")
    if f["hook_motion"] >= 0.03:
        add(10, "The first second moves")
    elif f["hook_motion"] < 0.008:
        add(-8, "The first second is almost still")
    if f["hook_sharpness"] < 40:
        add(-10, "Opening frames look soft")
    if f["hook_brightness"] < 0.25:
        add(-8, "Opening is dark")
    elif f["hook_brightness"] > 0.85:
        add(-5, "Opening is very bright, may look washed out")
    if f["colorfulness"] >= 45:
        add(5, "Rich colour")
    elif f["colorfulness"] < 15:
        add(-5, "Colours look flat")
    if 7 <= f["duration_s"] <= 20:
        add(5, f"{f['duration_s']:.0f} s: short enough to rewatch")
    elif f["duration_s"] > 30:
        add(-5, f"{f['duration_s']:.0f} s is long for a food reel")
    if 2 <= f["cuts_per_10s"] <= 6:
        add(5, "Steady pacing")
    elif f["cuts_per_10s"] < 1:
        add(-5, "Very few cuts")
    elif f["cuts_per_10s"] > 8:
        add(-3, "Cuts may be too fast to follow")
    if f["words_in_first_s"]:
        add(5, "Words on screen from the start (watched on mute)")
    if f["has_offer"]:
        add(3, "Gives a reason to visit (offer code)")
    score = max(0.0, min(100.0, 50.0 + sum(x.points for x in r)))
    return score, r


# ---- learned model --------------------------------------------------------------------------

def _target(insights: dict) -> float | None:
    reach = insights.get("reach")
    if not reach:
        return None
    acts = (insights.get("saved") or 0) + (insights.get("shares") or 0)
    return acts * 1000 / reach


def _ridge(x: np.ndarray, y: np.ndarray, lam: float) -> tuple[np.ndarray, float]:
    xm, ym = x.mean(axis=0), y.mean()
    xc = x - xm
    w = np.linalg.solve(xc.T @ xc + lam * np.eye(x.shape[1]), xc.T @ (y - ym))
    return w, float(ym - xm @ w)


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    if ra.std() == 0 or rb.std() == 0:
        return 0.0
    return float(np.corrcoef(ra, rb)[0, 1])


@dataclass
class Model:
    n: int
    loo_spearman: float | None
    trusted: bool
    note: str
    mean: np.ndarray | None = None
    std: np.ndarray | None = None
    w: np.ndarray | None = None
    b: float = 0.0

    def predict(self, f: dict[str, float]) -> float | None:
        if not self.trusted or self.w is None:
            return None
        x = (np.array([f[k] for k in FEATURES]) - self.mean) / self.std
        return float(x @ self.w + self.b)


def training_rows(session: Session) -> list[tuple[dict, float]]:
    rows = []
    for post in session.scalars(select(Post).where(Post.status == "published",
                                                   Post.insights.is_not(None))):
        y = _target(post.insights or {})
        pf = session.scalar(select(PreflightScore).where(
            PreflightScore.edit_plan_id == post.edit_plan_id)
            .order_by(PreflightScore.id.desc()))
        if y is not None and pf is not None and all(k in pf.features for k in FEATURES):
            rows.append((pf.features, y))
    return rows


def train(rows: list[tuple[dict, float]], lam: float = 3.0) -> Model:
    n = len(rows)
    if n < MIN_TRAIN:
        return Model(n, None, False, f"Learning: {n} of {MIN_TRAIN} published reels with "
                                     "Instagram results so far; using rules of thumb")
    x = np.array([[f[k] for k in FEATURES] for f, _ in rows], dtype=float)
    y = np.array([t for _, t in rows], dtype=float)
    mean, std = x.mean(axis=0), x.std(axis=0)
    std[std == 0] = 1.0
    z = (x - mean) / std
    loo = np.empty(n)
    for i in range(n):  # leave-one-out: predict each reel from all the others
        keep = np.arange(n) != i
        w, b = _ridge(z[keep], y[keep], lam)
        loo[i] = z[i] @ w + b
    rho = _spearman(loo, y)
    w, b = _ridge(z, y, lam)
    trusted = rho >= MIN_SPEARMAN
    note = (f"Model from {n} published reels; ranks unseen reels with ρ={rho:.2f}"
            + ("" if trusted else f" (below {MIN_SPEARMAN}: not used yet)"))
    return Model(n, round(rho, 3), trusted, note, mean, std, w, b)


# ---- scoring and storage --------------------------------------------------------------------

def score_plan(session: Session, rec: EditPlanRecord, model: Model | None = None
               ) -> PreflightScore:
    draft = session.scalar(select(Draft).where(Draft.edit_plan_id == rec.id)
                           .order_by(Draft.id.desc()))
    if draft is None:
        raise ValueError(f"Plan {rec.id} has no rendered video")
    f = features(Path(draft.video_path), EditPlan.model_validate(rec.plan))
    s, reasons = rules(f)
    model = model or train(training_rows(session))
    pred = model.predict(f)
    row = PreflightScore(edit_plan_id=rec.id, version=VERSION, features=f, rules_score=s,
                         reasons=[{"points": r.points, "why": r.why} for r in reasons],
                         model_score=round(pred, 2) if pred is not None else None,
                         model_note=model.note)
    session.add(row)
    session.flush()
    return row


def latest(session: Session, plan_id: int) -> PreflightScore | None:
    return session.scalar(select(PreflightScore).where(PreflightScore.edit_plan_id == plan_id)
                          .order_by(PreflightScore.id.desc()))


def pick(scores: dict[str, PreflightScore]) -> str | None:
    """The variant to recommend: model score when trusted for all, else the rules score."""
    if not scores:
        return None
    use_model = all(s.model_score is not None for s in scores.values())
    key = (lambda v: scores[v].model_score) if use_model else (lambda v: scores[v].rules_score)
    best = max(scores, key=key)
    others = [key(v) for v in scores if v != best]
    return best if not others or key(best) > max(others) else None  # a tie picks nothing
