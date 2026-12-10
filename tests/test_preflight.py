import random
import subprocess

import pytest

from mintflow.editplan import Caption, Clip, EditPlan, Overlay
from mintflow.models import PreflightScore
from mintflow.preflight import FEATURES, MIN_TRAIN, features, pick, rules, train


def _video(path, src):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", src, "-t", "3",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", str(path)], check=True)
    return path


@pytest.fixture(scope="module")
def videos(tmp_path_factory):
    d = tmp_path_factory.mktemp("pf")
    return {
        "lively": _video(d / "lively.mp4", "testsrc2=s=540x960:r=30"),
        "still_dark": _video(d / "dark.mp4", "color=c=0x101010:s=540x960:r=30"),
    }


def plan(clips=(1.5, 2.0, 2.0), captions=True, offer=True):
    t, cs = 0.0, []
    for n, d in enumerate(clips):
        cs.append(Clip(asset=1, in_s=t, out_s=t + d, role="hook" if n == 0 else "body"))
        t += d
    return EditPlan(clips=cs,
                    captions=[Caption(start_s=0.2, end_s=2.0, text="Ekdum fresh")]
                    if captions else [],
                    overlays=[Overlay(type="offer_code", at_s=4, value="BREW10-K7Q")]
                    if offer else [])


def test_features_measure_the_opening(videos):
    lively = features(videos["lively"], plan())
    dark = features(videos["still_dark"], plan(clips=(5.5,), captions=False, offer=False))
    assert set(lively) == set(FEATURES)
    assert lively["hook_motion"] > dark["hook_motion"]
    assert lively["colorfulness"] > dark["colorfulness"]
    assert dark["hook_brightness"] < 0.1 and dark["cuts_per_10s"] == 0
    assert lively["first_change_s"] == 1.5 and lively["words_in_first_s"] == 1.0


def test_rules_reward_a_strong_opening_and_explain(videos):
    good, why_good = rules(features(videos["lively"], plan()))
    bad, why_bad = rules(features(videos["still_dark"],
                                  plan(clips=(5.5,), captions=False, offer=False)))
    assert good > bad
    assert any("changes by 1.5 s" in r.why for r in why_good)
    texts = " ".join(r.why for r in why_bad)
    assert "dark" in texts and "almost still" in texts and "holds 5.5 s" in texts
    assert all(r.points != 0 for r in why_good + why_bad)


def _rows(n, signal, seed=0):
    rng = random.Random(seed)
    rows = []
    for _ in range(n):
        f = {k: rng.random() for k in FEATURES}
        y = (8 * f["hook_motion"] - 5 * f["first_change_s"] if signal else 0) + rng.gauss(0, 1)
        rows.append((f, y))
    return rows


def test_model_waits_for_enough_reels():
    m = train(_rows(MIN_TRAIN - 1, True))
    assert not m.trusted and "Learning" in m.note
    assert m.predict({k: 0.5 for k in FEATURES}) is None


def test_model_trusted_only_when_it_beats_chance():
    real = train(_rows(40, True))
    assert real.trusted and real.loo_spearman > 0.5
    a = {k: 0.5 for k in FEATURES} | {"hook_motion": 0.9, "first_change_s": 0.1}
    b = {k: 0.5 for k in FEATURES} | {"hook_motion": 0.1, "first_change_s": 0.9}
    assert real.predict(a) > real.predict(b)
    noise = train(_rows(40, False, seed=3))
    assert not noise.trusted and "not used yet" in noise.note
    assert noise.predict(a) is None


def _pf(rules_score, model=None):
    return PreflightScore(edit_plan_id=1, version="t", features={}, rules_score=rules_score,
                          reasons=[], model_score=model)


def test_pick_uses_model_when_all_have_it_and_refuses_ties():
    assert pick({"A": _pf(60), "B": _pf(75), "C": _pf(70)}) == "B"
    assert pick({"A": _pf(60, 3.0), "B": _pf(75, 1.0)}) == "A"     # model overrides rules
    assert pick({"A": _pf(60, 3.0), "B": _pf(75)}) == "B"          # mixed: fall back
    assert pick({"A": _pf(70), "B": _pf(70)}) is None
    assert pick({}) is None
