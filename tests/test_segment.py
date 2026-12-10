import numpy as np

from mintflow.media.segment import Metrics, Thresholds, segment

DT = 0.2


def metrics(n: int, **bad: tuple[int, int, str]) -> Metrics:
    t = np.arange(n) * DT
    sharp = np.full(n, 200.0)
    expo = np.full(n, 0.5)
    clipped = np.zeros(n)
    shake = np.full(n, 0.002)
    motion = np.full(n, 0.04)
    for _, (a, b, kind) in bad.items():
        if kind == "dark":
            expo[a:b] = 0.05
        elif kind == "blur":
            sharp[a:b] = 5
        elif kind == "shake":
            shake[a:b] = 0.05
    return Metrics(t, sharp, expo, clipped, shake, motion)


def test_clean_take_is_one_usable_shot():
    m = metrics(20)  # 4 s
    segs = segment(m, [(0, 4.0)], Thresholds(), DT)
    assert len(segs) == 1 and segs[0].usable and segs[0].reason is None


def test_bad_middle_splits_take_and_names_reason():
    m = metrics(30, x=(10, 18, "blur"))  # 2.0-3.6 s blurry
    segs = segment(m, [(0, 6.0)], Thresholds(), DT)
    assert [s.usable for s in segs] == [True, False, True]
    assert segs[1].reason == "blurry"
    assert segs[1].start_s == 2.0 and segs[1].end_s == 3.6


def test_single_bad_frame_is_absorbed():
    m = metrics(20, x=(8, 9, "shake"))
    segs = segment(m, [(0, 4.0)], Thresholds(), DT)
    assert len(segs) == 1 and segs[0].usable


def test_long_take_split_into_max_length_pieces():
    m = metrics(100)  # 20 s
    segs = segment(m, [(0, 20.0)], Thresholds(max_shot_s=6.0), DT)
    assert len(segs) == 4
    assert all(s.usable and s.end_s - s.start_s <= 6.0 for s in segs)


def test_short_good_run_rejected_as_too_short():
    m = metrics(20, a=(0, 8, "dark"), b=(11, 20, "dark"))  # good only 1.6-2.2 s
    segs = segment(m, [(0, 4.0)], Thresholds(), DT)
    good = [s for s in segs if s.reason in (None, "too_short")]
    assert good and all(not s.usable for s in good)
    assert good[0].reason == "too_short"


def test_score_prefers_steady_sharp():
    m = metrics(40, x=(20, 40, "shake"))
    segs = segment(m, [(0, 4.0), (4.0, 8.0)], Thresholds(), DT)
    assert segs[0].score > segs[1].score
