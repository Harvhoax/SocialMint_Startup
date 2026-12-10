import pytest

from hinglish_captions import Word
from mintflow.editplan import ClipRole
from mintflow.planner import PlanRequest, ShotInfo, plan_variants, sentence_starts


def shots() -> list[ShotInfo]:
    out = []
    sid = 0
    for asset in range(4):
        for k in range(3):
            sid += 1
            start = k * 4.0
            out.append(ShotInfo(sid, asset_id=asset + 1, asset_order=asset, start_s=start,
                                end_s=start + 4.0, score=0.5 + 0.03 * sid, motion=0.04))
    # one shot with speech starting immediately
    out[4].words = [Word("ekdum", 4.1, 4.5), Word("fresh", 4.5, 4.9), Word("coffee", 4.9, 5.4)]
    out[4].sentence_starts = sentence_starts(out[4].words)
    return out


def test_never_opens_mid_sentence():
    ws = [Word("ten", 0.0, 0.3), Word("percent", 0.3, 0.7), Word("off.", 0.7, 1.0),
          Word("Welcome", 1.6, 2.0), Word("in", 2.0, 2.2)]
    starts = sentence_starts(ws)
    assert starts == {0.0, 1.6}
    shot = ShotInfo(1, 1, 0, start_s=0.5, end_s=4.0, score=0.5, motion=0.04,
                    words=ws[2:], sentence_starts=starts)  # shot begins at "off."
    assert [w.text for w in shot.speech_words] == ["Welcome", "in"]


def test_three_variants_distinct_hooks_and_valid():
    vs = plan_variants(shots(), PlanRequest(target_s=12))
    assert [v[0] for v in vs] == ["A", "B", "C"]
    assert [v[1] for v in vs] == ["punchy", "story", "speech"]
    hooks = {(p.clips[0].asset, p.clips[0].in_s) for _, _, p in vs}
    assert len(hooks) == 3
    for _, _, p in vs:
        assert p.clips[0].role == ClipRole.HOOK and p.clips[-1].role == ClipRole.CLOSER
        assert p.duration_s == pytest.approx(12, abs=0.9)


def test_speech_clip_keeps_whole_words_and_captions_remap():
    _, _, speech = plan_variants(shots(), PlanRequest(target_s=12))[2]
    caps = [c.text for c in speech.captions]
    assert any("ekdum" in c for c in caps)
    offset = 0.0
    for c in speech.clips:
        if c.asset == 2 and c.in_s <= 4.1:
            assert c.out_s >= 5.4  # did not cut "coffee" in half
            cap = speech.captions[0]
            assert cap.start_s == pytest.approx(offset + 4.1 - c.in_s, abs=0.01)
        offset += c.duration_s


def test_fragment_clip_muted_and_captions_break_at_cuts():
    ws = [Word("ten", 0.0, 0.3), Word("percent", 0.3, 0.7), Word("off.", 0.7, 1.0),
          Word("Welcome", 1.6, 2.0), Word("to", 2.0, 2.2), Word("Chembur", 2.2, 2.8)]
    st = sentence_starts(ws)
    a = ShotInfo(1, 1, 0, start_s=0.0, end_s=3.0, score=0.9, motion=0.04, words=ws,
                 sentence_starts=st)
    b = ShotInfo(2, 2, 1, start_s=0.0, end_s=3.0, score=0.5, motion=0.04,
                 words=[Word("Try", 0.2, 0.5), Word("it", 0.5, 0.8)],
                 sentence_starts={0.2})
    c = ShotInfo(3, 1, 0, start_s=0.4, end_s=1.4, score=0.95, motion=0.04,
                 words=ws[1:3], sentence_starts=st)  # starts mid-sentence
    from mintflow.planner import plan_variant

    p = plan_variant([a, b, c], c, "punchy", PlanRequest(target_s=4))
    assert p.clips[0].keep_audio is False  # "percent off." fragment muted
    for cap in p.captions:
        assert "off." not in cap.text or cap.text.startswith("ten")  # never a fragment
        assert not ("Chembur" in cap.text and "Try" in cap.text)


def test_cuts_snap_to_beats():
    beats = [i * 0.5 for i in range(60)]
    _, _, p = plan_variants(shots(), PlanRequest(target_s=10, beats=beats))[0]
    t = 0.0
    for c in p.clips[:-1]:
        t += c.duration_s
        assert min(abs(t - b) for b in beats) < 0.02


def test_offer_overlay_at_end():
    _, _, p = plan_variants(shots(), PlanRequest(target_s=10, offer_code="CHMB10"))[0]
    ov = p.overlays[0]
    assert ov.value == "CHMB10" and ov.at_s + ov.duration_s == pytest.approx(p.duration_s,
                                                                             abs=0.02)


def test_no_usable_shots_raises():
    with pytest.raises(ValueError, match="No usable"):
        plan_variants([], PlanRequest())
