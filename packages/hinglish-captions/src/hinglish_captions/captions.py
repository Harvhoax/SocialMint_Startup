"""Group timed words into short reel captions and write SRT or ASS (with karaoke highlight)."""

from dataclasses import dataclass, field

from hinglish_captions.types import Word


@dataclass
class CaptionStyle:
    """Brand-kit driven style. Colours are #RRGGBB."""

    name: str = "brand"
    font: str = "Poppins"
    size: int = 72                 # px at 1080x1920
    primary: str = "#FFFFFF"       # text
    highlight: str = "#FFD400"     # currently spoken word (karaoke)
    outline: str = "#000000"
    outline_px: int = 5
    shadow_px: int = 0
    bold: bool = True
    uppercase: bool = False
    margin_v: int = 420            # px from bottom; keeps clear of Reels UI
    karaoke: bool = True


@dataclass
class GroupRules:
    max_chars: int = 22       # one short line reads at a glance on a phone
    max_words: int = 4
    max_duration: float = 2.4
    pause_break: float = 0.35  # a pause this long starts a new caption
    min_duration: float = 0.6


@dataclass
class CaptionLine:
    start: float
    end: float
    words: list[Word] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


def group_words(words: list[Word], rules: GroupRules | None = None) -> list[CaptionLine]:
    r = rules or GroupRules()
    lines: list[CaptionLine] = []
    cur: list[Word] = []
    for w in words:
        if cur:
            text_len = len(" ".join(x.text for x in cur)) + 1 + len(w.text)
            if (w.start - cur[-1].end >= r.pause_break or len(cur) >= r.max_words
                    or text_len > r.max_chars or w.end - cur[0].start > r.max_duration):
                lines.append(CaptionLine(cur[0].start, cur[-1].end, cur))
                cur = []
        cur.append(w)
    if cur:
        lines.append(CaptionLine(cur[0].start, cur[-1].end, cur))

    # Enforce a readable minimum duration without overlapping the next caption.
    for i, ln in enumerate(lines):
        if ln.end - ln.start < r.min_duration:
            limit = lines[i + 1].start if i + 1 < len(lines) else ln.start + r.min_duration
            ln.end = round(min(ln.start + r.min_duration, limit), 3)
    return lines


def _srt_time(t: float) -> str:
    ms = round(t * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(lines: list[CaptionLine]) -> str:
    blocks = [f"{i}\n{_srt_time(ln.start)} --> {_srt_time(ln.end)}\n{ln.text}\n"
              for i, ln in enumerate(lines, 1)]
    return "\n".join(blocks)


def _ass_time(t: float) -> str:
    cs = round(t * 100)
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_colour(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    if len(h) != 6:
        raise ValueError(f"Colour must be #RRGGBB, got {hex_rgb}")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


def to_ass(lines: list[CaptionLine], style: CaptionStyle | None = None,
           width: int = 1080, height: int = 1920) -> str:
    st = style or CaptionStyle()
    # In karaoke (\k) mode, ASS fills from SecondaryColour to PrimaryColour as each word is
    # spoken, so the highlight goes in Primary and the resting colour in Secondary.
    primary, secondary = (st.highlight, st.primary) if st.karaoke else (st.primary, st.primary)
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: {st.name},{st.font},{st.size},{_ass_colour(primary)},{_ass_colour(secondary)},"
        f"{_ass_colour(st.outline)},&H64000000,{-1 if st.bold else 0},0,0,0,100,100,0,0,1,"
        f"{st.outline_px},{st.shadow_px},2,60,60,{st.margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events = []
    for ln in lines:
        if st.karaoke:
            parts = []
            cursor = ln.start
            for w in ln.words:
                # \k durations are centiseconds; include any gap before the word
                dur = max(1, round((w.end - cursor) * 100))
                txt = w.text.upper() if st.uppercase else w.text
                parts.append(f"{{\\k{dur}}}{_escape(txt)}")
                cursor = w.end
            text = " ".join(parts)
        else:
            text = _escape(ln.text.upper() if st.uppercase else ln.text)
        events.append(f"Dialogue: 0,{_ass_time(ln.start)},{_ass_time(ln.end)},{st.name},,0,0,0,,"
                      f"{text}")
    return header + "\n".join(events) + "\n"
