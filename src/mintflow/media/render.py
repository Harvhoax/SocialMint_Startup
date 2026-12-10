"""Deterministic renderer: EditPlan -> 1080x1920 H.264 MP4 (Instagram Reels safe).

One FFmpeg call: trim each clip from the ORIGINAL file (not the proxy), scale/crop to 9:16,
concat, mix clip sound with music (ducked under speech), burn ASS captions and overlays.
"""

import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from hinglish_captions import CaptionLine, CaptionStyle, Word, to_ass
from mintflow.config import Settings
from mintflow.editplan import EditPlan

W, H, FPS = 1080, 1920, 30


@dataclass
class RenderResult:
    video: Path
    ass: Path
    duration_s: float
    seconds: float


def _atempo_chain(speed: float) -> str:
    """atempo accepts 0.5-2.0 per instance; chain for larger changes."""
    parts, s = [], speed
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    parts.append(f"atempo={s:.4f}")
    return ",".join(parts)


def _ass_colour(hex_rgb: str) -> str:
    h = hex_rgb.lstrip("#")
    return f"&H00{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def _ass_time(t: float) -> str:
    cs = round(t * 100)
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def build_ass(plan: EditPlan, style: CaptionStyle) -> str:
    lines = [CaptionLine(c.start_s, c.end_s,
                         [Word(w.text, w.start_s, w.end_s) for w in c.words]
                         or [Word(c.text, c.start_s, c.end_s)])
             for c in plan.captions]
    ass = to_ass(lines, style, W, H)
    if not plan.overlays:
        return ass
    card = (f"Style: card,{style.font},{int(style.size * 1.15)},{_ass_colour(style.highlight)},"
            f"{_ass_colour(style.highlight)},{_ass_colour(style.outline)},&H96000000,-1,0,0,0,"
            f"100,100,0,0,3,18,0,5,80,80,0,1\n")
    ass = ass.replace("\n\n[Events]", "\n" + card + "\n[Events]", 1)
    events = []
    for ov in plan.overlays:
        text = {"offer_code": f"Show code {ov.value} at the counter",
                "text_card": ov.value, "logo": ov.value}[ov.type]
        text = text.replace("{", "(").replace("}", ")")
        y = 760 if ov.type == "offer_code" else 620
        events.append(f"Dialogue: 1,{_ass_time(ov.at_s)},{_ass_time(ov.at_s + ov.duration_s)},"
                      f"card,,0,0,0,,{{\\pos({W // 2},{y})}}{text}")
    return ass + "\n".join(events) + "\n"


def build_command(plan: EditPlan, sources: dict[int, tuple[Path, bool]], ass_name: str,
                  out: Path, settings: Settings) -> list[str]:
    """sources: asset id -> (original file, has_audio)."""
    cmd = [settings.ffmpeg, "-y", "-v", "error"]
    for c in plan.clips:
        src, _ = sources[c.asset]
        # absolute: FFmpeg runs with cwd = output folder (see render())
        cmd += ["-ss", f"{c.in_s:.3f}", "-t", f"{c.out_s - c.in_s:.3f}", "-i",
                str(Path(src).resolve())]
    music_idx = None
    if plan.audio.track:
        music_idx = len(plan.clips)
        cmd += ["-stream_loop", "-1", "-i", str(Path(plan.audio.track).resolve())]

    f: list[str] = []
    concat_in = []
    for i, c in enumerate(plan.clips):
        fit = ("scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
               if c.crop in ("auto", "center") else
               "scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2")
        f.append(f"[{i}:v]setpts=(PTS-STARTPTS)/{c.speed},{fit.format(w=W, h=H)},"
                 f"fps={FPS},format=yuv420p,setsar=1[v{i}]")
        dur = c.duration_s
        _, has_audio = sources[c.asset]
        if has_audio and c.keep_audio:
            f.append(f"[{i}:a]asetpts=PTS-STARTPTS,{_atempo_chain(c.speed)},aresample=48000,"
                     f"aformat=channel_layouts=stereo,apad,atrim=0:{dur:.3f}[a{i}]")
        else:
            f.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{dur:.3f}[a{i}]")
        concat_in.append(f"[v{i}][a{i}]")
    n = len(plan.clips)
    f.append(f"{''.join(concat_in)}concat=n={n}:v=1:a=1[cv][ca]")
    f.append(f"[cv]ass={ass_name}:fontsdir=fonts[vout]")

    total = plan.duration_s
    if music_idx is not None:
        fade_at = max(0.0, total - 1.0)
        f.append(f"[{music_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                 f"atrim=0:{total:.3f},volume={plan.audio.music_gain_db}dB,"
                 f"afade=t=out:st={fade_at:.3f}:d=1[m]")
        if plan.audio.duck_under_speech:
            f.append("[ca]asplit=2[ca1][sc]")
            f.append("[m][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[md]")
            f.append("[ca1][md]amix=inputs=2:duration=first:normalize=0[aout]")
        else:
            f.append("[ca][m]amix=inputs=2:duration=first:normalize=0[aout]")
        audio_label = "[aout]"
    else:
        audio_label = "[ca]"

    cmd += ["-filter_complex", ";".join(f), "-map", "[vout]", "-map", audio_label,
            "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-profile:v", "high",
            "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
            "-movflags", "+faststart", "-t", f"{total:.3f}", str(out.resolve())]
    return cmd


def render(plan: EditPlan, sources: dict[int, tuple[Path, bool]], out: Path,
           style: CaptionStyle, settings: Settings) -> RenderResult:
    work = out.parent
    work.mkdir(parents=True, exist_ok=True)
    # FFmpeg filter args break on Windows drive colons, so the subtitle file and fonts are
    # referenced by relative name from a working folder.
    fonts = work / "fonts"
    fonts.mkdir(exist_ok=True)
    for ttf in Path(settings.fonts_dir).glob("*.ttf"):
        if not (fonts / ttf.name).exists():
            shutil.copy2(ttf, fonts / ttf.name)
    ass = out.with_suffix(".ass")
    ass.write_text(build_ass(plan, style), encoding="utf-8")

    t0 = time.perf_counter()
    cmd = build_command(plan, sources, ass.name, out, settings)
    proc = subprocess.run(cmd, cwd=work, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"Render failed: {proc.stderr.strip()[-1200:]}")
    return RenderResult(out, ass, round(plan.duration_s, 3), round(time.perf_counter() - t0, 2))
