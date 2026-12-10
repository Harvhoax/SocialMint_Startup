"""Stage 3: transcription, bake-off and caption files, built on hinglish_captions."""

import json
import subprocess
import time
from dataclasses import dataclass, fields
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from hinglish_captions import CaptionStyle, Glossary, Transcript, group_words, to_ass, to_srt
from hinglish_captions.wer import wer
from mintflow.config import Settings
from mintflow.models import Asset, TranscriptRecord


def save_transcript(session: Session, asset: Asset, t: Transcript,
                    seconds: float | None) -> TranscriptRecord:
    rec = session.scalar(select(TranscriptRecord).where(
        TranscriptRecord.asset_id == asset.id, TranscriptRecord.model == t.model))
    if rec is None:
        rec = TranscriptRecord(asset=asset, model=t.model)
        session.add(rec)
    rec.language, rec.data, rec.seconds_taken = t.language, t.to_dict(), seconds
    session.flush()
    return rec


def transcribe_asset(session: Session, asset: Asset, transcriber,
                     glossary: Glossary | None = None) -> TranscriptRecord | None:
    """transcriber: anything with .transcribe(Path) -> Transcript (see hinglish_captions)."""
    if not asset.audio_path:
        return None
    t0 = time.perf_counter()
    t = transcriber.transcribe(Path(asset.audio_path))
    if glossary:
        t = glossary.apply(t)
    return save_transcript(session, asset, t, round(time.perf_counter() - t0, 2))


@dataclass
class BakeoffRow:
    model: str
    assets: int
    ref_words: int
    wer_strict: float
    wer_loose: float
    realtime_factor: float | None  # processing seconds per audio second; < 1 is faster


def bakeoff(session: Session, models: list[str], references: Path) -> list[BakeoffRow]:
    """Compare stored transcripts against hand-typed references.

    Reference files: <references>/<first 12 chars of asset sha256>.txt
    """
    rows = []
    for model in models:
        recs = session.scalars(select(TranscriptRecord).where(
            TranscriptRecord.model == model)).all()
        errs_s = errs_l = words = 0
        secs = audio = 0.0
        n = 0
        for rec in recs:
            ref_file = references / f"{rec.asset.sha256[:12]}.txt"
            if not ref_file.exists():
                continue
            ref = ref_file.read_text(encoding="utf-8")
            hyp = Transcript.from_dict(rec.data).text
            s, lz = wer(ref, hyp), wer(ref, hyp, lenient=True)
            errs_s += s.substitutions + s.deletions + s.insertions
            errs_l += lz.substitutions + lz.deletions + lz.insertions
            words += s.ref_words
            if rec.seconds_taken is not None and rec.asset.duration_s:
                secs += rec.seconds_taken
                audio += rec.asset.duration_s
            n += 1
        if n and words:
            rows.append(BakeoffRow(model, n, words, round(errs_s / words, 4),
                                   round(errs_l / words, 4),
                                   round(secs / audio, 3) if audio else None))
    return sorted(rows, key=lambda r: r.wer_loose)


def load_style(path: Path | None) -> CaptionStyle:
    if path is None:
        return CaptionStyle()
    data = json.loads(path.read_text(encoding="utf-8"))
    allowed = {f.name for f in fields(CaptionStyle)}
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f"Unknown caption style keys: {sorted(unknown)}")
    return CaptionStyle(**data)


def write_captions(t: Transcript, out_dir: Path, stem: str,
                   style: CaptionStyle) -> tuple[Path, Path]:
    lines = group_words(t.words)
    out_dir.mkdir(parents=True, exist_ok=True)
    srt, ass = out_dir / f"{stem}.srt", out_dir / f"{stem}.ass"
    srt.write_text(to_srt(lines), encoding="utf-8")
    ass.write_text(to_ass(lines, style), encoding="utf-8")
    return srt, ass


def burn_preview(video: Path, ass: Path, out: Path, settings: Settings) -> Path:
    """Burn ASS captions onto a proxy for review. ffmpeg runs inside the captions folder so
    the subtitle filter gets a bare filename (Windows drive colons break filter syntax)."""
    cmd = [settings.ffmpeg, "-y", "-v", "error", "-i", str(video.resolve()),
           "-vf", f"ass={ass.name}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
           "-c:a", "copy", str(out.resolve())]
    proc = subprocess.run(cmd, cwd=ass.parent, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg caption burn failed: {proc.stderr.strip()[-600:]}")
    return out
