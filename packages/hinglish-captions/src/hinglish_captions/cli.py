"""hinglish-captions command line.

  hinglish-captions transcribe talk.wav --out talk.srt [--ass talk.ass] [--model ...]
  hinglish-captions fix whisper_output.srt --out fixed.srt [--glossary terms.json]
"""

import argparse
import sys
from pathlib import Path

from hinglish_captions.captions import group_words, to_ass, to_srt
from hinglish_captions.glossary import Glossary
from hinglish_captions.srt import romanize_srt_text

DEFAULT_MODEL = "Hub84/faster-whisper-hinglish-prime"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hinglish-captions", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("transcribe", help="speech file -> Roman-script captions")
    t.add_argument("audio", type=Path)
    t.add_argument("--out", type=Path, required=True, help="SRT file to write")
    t.add_argument("--ass", type=Path, help="also write karaoke ASS captions")
    t.add_argument("--model", default=DEFAULT_MODEL,
                   help="faster-whisper model name or path (default: Hinglish fine-tune)")
    t.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    t.add_argument("--glossary", type=Path, help="JSON {canonical: [misheard, ...]}")
    f = sub.add_parser("fix", help="romanise an existing SRT (e.g. from plain Whisper)")
    f.add_argument("srt", type=Path)
    f.add_argument("--out", type=Path, required=True)
    f.add_argument("--glossary", type=Path)
    a = ap.parse_args(argv)
    gl = Glossary.load(a.glossary) if a.glossary else None

    if a.cmd == "fix":
        a.out.write_text(romanize_srt_text(a.srt.read_text(encoding="utf-8"), gl),
                         encoding="utf-8")
        print(f"wrote {a.out}")
        return 0

    try:
        from hinglish_captions.transcribe import TranscribeOptions, Transcriber
    except ImportError:
        print("Speech-to-text needs: pip install 'hinglish-captions[transcribe]'",
              file=sys.stderr)
        return 2
    tr = Transcriber(a.model, TranscribeOptions(device=a.device)).transcribe(a.audio)
    if gl:
        tr = gl.apply(tr)
    lines = group_words(tr.words)
    a.out.write_text(to_srt(lines), encoding="utf-8")
    if a.ass:
        a.ass.write_text(to_ass(lines), encoding="utf-8")
    print(f"wrote {a.out} ({len(lines)} captions, model {a.model})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
