"""Stage 4: rules-based edit planner (HIVE-style: hook, body, closer).

Pure logic: shot facts in, EditPlan variants out. No video I/O, no AI model. An LLM step can
later re-rank candidates, but every plan it touches still goes through EditPlan validation.
"""

from dataclasses import dataclass, field

from hinglish_captions import Word, group_words
from mintflow.editplan import (
    Audio,
    Caption,
    CaptionWord,
    Clip,
    ClipRole,
    EditPlan,
    Overlay,
)


@dataclass
class ShotInfo:
    shot_id: int
    asset_id: int
    asset_order: int          # chronological position of the asset in the shoot
    start_s: float
    end_s: float
    score: float
    motion: float
    words: list[Word] = field(default_factory=list)  # asset-time words inside this shot
    # start times of words that begin a sentence (computed over the whole asset transcript)
    sentence_starts: set[float] = field(default_factory=set)

    @property
    def duration(self) -> float:
        return self.end_s - self.start_s

    @property
    def speech_words(self) -> list[Word]:
        """Words from the first sentence start onward; never open mid-sentence."""
        for i, w in enumerate(self.words):
            if w.start in self.sentence_starts:
                return self.words[i:]
        return []

    @property
    def hook_score(self) -> float:
        bonus = 0.3 * min(self.motion / 0.06, 1.0)
        sw = self.speech_words
        if sw and sw[0].start - self.start_s < 0.6:
            bonus += 0.25  # someone starts a sentence right away: strong opener
        return self.score + bonus


def sentence_starts(words: list[Word], pause_s: float = 0.35) -> set[float]:
    starts = set()
    for i, w in enumerate(words):
        if i == 0 or words[i - 1].text.rstrip().endswith((".", "?", "!")) or (
                w.start - words[i - 1].end >= pause_s):
            starts.add(w.start)
    return starts


@dataclass(frozen=True)
class Strategy:
    name: str
    clip_s: float          # preferred clip length
    chronological: bool    # keep shoot order (story) vs best-first
    prefer_speech: bool


STRATEGIES = {
    "punchy": Strategy("punchy", 1.4, chronological=True, prefer_speech=False),
    "story": Strategy("story", 2.6, chronological=True, prefer_speech=False),
    "speech": Strategy("speech", 3.2, chronological=True, prefer_speech=True),
}
MIN_CLIP_S = 0.8
SNAP_WINDOW_S = 0.25


@dataclass
class PlanRequest:
    target_s: float = 18.0
    beats: list[float] = field(default_factory=list)
    music_track: str | None = None
    offer_code: str | None = None
    closing_text: str | None = None


def _window(shot: ShotInfo, length: float) -> tuple[float, float]:
    """Choose in/out inside a shot. Speech: start at first word, end on a word boundary."""
    length = min(length, shot.duration)
    words = shot.speech_words
    if words:
        start = max(shot.start_s, words[0].start - 0.1)
        ends = [w.end + 0.05 for w in words if w.end + 0.05 <= start + max(length, 3.5)]
        end = min(max(ends) if ends else start + length, shot.end_s)
        if end - start >= MIN_CLIP_S:
            return round(start, 3), round(end, 3)
    mid = (shot.start_s + shot.end_s) / 2
    start = max(shot.start_s, mid - length / 2)
    return round(start, 3), round(min(shot.end_s, start + length), 3)


def _select(shots: list[ShotInfo], hook: ShotInfo, st: Strategy,
            target: float) -> list[tuple[ShotInfo, float, float]]:
    pool = [s for s in shots if s.shot_id != hook.shot_id and s.duration >= MIN_CLIP_S]
    if st.prefer_speech:
        pool.sort(key=lambda s: (not s.speech_words, -s.score))
    else:
        pool.sort(key=lambda s: -s.score)

    chosen = [(hook, *_window(hook, st.clip_s))]
    total = chosen[0][2] - chosen[0][1]
    used_assets: dict[int, int] = {hook.asset_id: 1}
    for s in pool:
        if total >= target:
            break
        # spread across files: at most 2 clips per asset until others are used
        if used_assets.get(s.asset_id, 0) >= 2 and len(used_assets) < len({x.asset_id
                                                                            for x in shots}):
            continue
        a, b = _window(s, st.clip_s)
        chosen.append((s, a, b))
        used_assets[s.asset_id] = used_assets.get(s.asset_id, 0) + 1
        total += b - a

    body = chosen[1:]
    if st.chronological:
        body.sort(key=lambda c: (c[0].asset_order, c[1]))
    return [chosen[0], *body]


def _fit_and_snap(clips: list[tuple[ShotInfo, float, float]], target: float,
                  beats: list[float]) -> list[tuple[ShotInfo, float, float]]:
    out: list[list] = [[s, a, b] for s, a, b in clips]
    # trim the tail to the target length
    total = sum(b - a for _, a, b in out)
    while out and total - (out[-1][2] - out[-1][1]) >= target and len(out) > 2:
        total -= out[-1][2] - out[-1][1]
        out.pop()
    if total > target:
        over = total - target
        last = out[-1]
        last[2] = round(max(last[1] + MIN_CLIP_S, last[2] - over), 3)
    # snap each cut to the nearest beat by nudging that clip's out point within its shot
    if beats:
        t = 0.0
        for c in out[:-1]:
            s, a, b = c
            cut = t + (b - a)
            nearest = min(beats, key=lambda x: abs(x - cut))
            delta = nearest - cut
            if abs(delta) <= SNAP_WINDOW_S:
                new_b = min(max(b + delta, a + MIN_CLIP_S), s.end_s)
                c[2] = round(new_b, 3)
            t += c[2] - a
    return [(s, a, b) for s, a, b in out]


def _clip_words(s: ShotInfo, a: float, b: float) -> list[Word]:
    return [w for w in s.words if w.start >= a and w.end <= b + 0.05]


def _speech_state(s: ShotInfo, a: float, b: float) -> str:
    """'speech': clip opens on a sentence, captions it; 'fragment': partial speech, mute it;
    'none': no words, keep its ambient sound."""
    inside = [w for w in s.words if w.end > a and w.start < b]
    if not inside:
        return "none"
    first = inside[0]
    return "speech" if first.start >= a and first.start in s.sentence_starts else "fragment"


def _captions(clips: list[tuple[ShotInfo, float, float]]) -> list[Caption]:
    caps = []
    offset = 0.0
    for s, a, b in clips:
        clip_end = offset + (b - a)
        if _speech_state(s, a, b) == "speech":
            remapped = [Word(w.text, round(offset + w.start - a, 3),
                             round(offset + min(w.end, b) - a, 3), w.prob)
                        for w in _clip_words(s, a, b)]
            # grouped per clip, so a caption never runs across a cut
            for ln in group_words(remapped):
                end = min(ln.end, clip_end)
                if end - ln.start < 0.2:
                    continue
                caps.append(Caption(
                    start_s=ln.start, end_s=round(end, 3), text=ln.text[:120],
                    words=[CaptionWord(text=w.text, start_s=w.start, end_s=min(w.end, end))
                           for w in ln.words]))
        offset = clip_end
    return caps


def plan_variant(shots: list[ShotInfo], hook: ShotInfo, strategy: str,
                 req: PlanRequest) -> EditPlan:
    st = STRATEGIES[strategy]
    picked = _fit_and_snap(_select(shots, hook, st, req.target_s), req.target_s, req.beats)
    clips = []
    for i, (s, a, b) in enumerate(picked):
        role = ClipRole.HOOK if i == 0 else (ClipRole.CLOSER if i == len(picked) - 1
                                             else ClipRole.BODY)
        clips.append(Clip(asset=s.asset_id, in_s=a, out_s=b, role=role,
                          keep_audio=_speech_state(s, a, b) != "fragment"))
    total = sum(c.duration_s for c in clips)
    overlays = []
    if req.offer_code:
        at = max(0.0, total - 3.0)
        overlays.append(Overlay(type="offer_code", at_s=round(at, 2),
                                duration_s=round(total - at, 2), value=req.offer_code))
    if req.closing_text:
        at = max(0.0, total - 2.5)
        overlays.append(Overlay(type="text_card", at_s=round(at, 2),
                                duration_s=round(total - at, 2), value=req.closing_text))
    return EditPlan(
        duration_target_s=req.target_s, clips=clips, captions=_captions(picked),
        overlays=overlays,
        audio=Audio(track=req.music_track, duck_under_speech=True),
    )


def plan_variants(shots: list[ShotInfo], req: PlanRequest,
                  n: int = 3) -> list[tuple[str, str, EditPlan]]:
    """Returns [(variant label, strategy, plan)]. Each variant opens on a different hook."""
    usable = [s for s in shots if s.duration >= MIN_CLIP_S]
    if not usable:
        raise ValueError("No usable shots to plan from; run analyze and check rejects")
    hooks = sorted(usable, key=lambda s: -s.hook_score)
    has_speech = any(s.speech_words for s in usable)
    order = ["punchy", "story", "speech" if has_speech else "punchy"]
    out = []
    for i in range(n):
        hook = hooks[i % len(hooks)]
        strategy = order[i % len(order)]
        out.append((chr(ord("A") + i), strategy, plan_variant(usable, hook, strategy, req)))
    return out
