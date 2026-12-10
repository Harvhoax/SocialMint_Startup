"""Compare analyzer output with hand labels in eval/shot_labels.csv.

precision: share of shots the analyzer marked usable that overlap a moment labelled keep=1
recall:    share of keep=1 moments that overlap at least one usable shot
reject_precision: share of shots marked unusable that do NOT overlap any keep=1 moment
"""

import csv
from dataclasses import dataclass
from pathlib import Path

TRUTHY = {"1", "y", "yes", "true", "keep"}


@dataclass(frozen=True)
class Label:
    asset: str
    start_s: float
    end_s: float
    keep: bool


@dataclass(frozen=True)
class Span:
    asset: str
    start_s: float
    end_s: float
    usable: bool


@dataclass
class ShotEval:
    labels: int
    shots: int
    precision: float | None
    recall: float | None
    reject_precision: float | None


def load_labels(path: Path) -> list[Label]:
    with path.open(newline="", encoding="utf-8") as f:
        return [
            Label(r["asset_original_name"].strip(), float(r["in_s"]), float(r["out_s"]),
                  r["keep"].strip().lower() in TRUTHY)
            for r in csv.DictReader(f) if r.get("asset_original_name", "").strip()
        ]


def _overlap(a_start: float, a_end: float, b_start: float, b_end: float, min_s: float) -> bool:
    return min(a_end, b_end) - max(a_start, b_start) >= min_s


def evaluate(labels: list[Label], shots: list[Span], min_overlap_s: float = 0.3) -> ShotEval:
    labelled_assets = {lb.asset for lb in labels}
    shots = [s for s in shots if s.asset in labelled_assets]
    keeps = [lb for lb in labels if lb.keep]

    def hits_keep(s: Span) -> bool:
        return any(k.asset == s.asset and _overlap(s.start_s, s.end_s, k.start_s, k.end_s,
                                                   min_overlap_s) for k in keeps)

    usable = [s for s in shots if s.usable]
    rejected = [s for s in shots if not s.usable]
    covered = [k for k in keeps if any(
        s.asset == k.asset and _overlap(s.start_s, s.end_s, k.start_s, k.end_s, min_overlap_s)
        for s in usable)]

    def ratio(n: int, d: int) -> float | None:
        return round(n / d, 3) if d else None

    return ShotEval(
        labels=len(labels), shots=len(shots),
        precision=ratio(sum(hits_keep(s) for s in usable), len(usable)),
        recall=ratio(len(covered), len(keeps)),
        reject_precision=ratio(sum(not hits_keep(s) for s in rejected), len(rejected)),
    )
