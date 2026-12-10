# MintFlow

Shoot-to-proof reel pipeline for local brands. **In development; not a live SocialMint service.**
Full plan: `D:\SocialMint\Linkedin Connector\MintFlow-Build-Plan.md`.

## Setup (Windows, PowerShell)

```powershell
uv venv
.venv\Scripts\activate
uv pip install -e ".[dev]"
copy .env.example .env
mintflow initdb
```

Requires FFmpeg on PATH. Development uses SQLite; `docker-compose.yml` adds Postgres later.

## Usage

```powershell
mintflow ingest "D:\Footage\cafe-visit-1" --client socialmint --label "Cafe visit 1" --consent
mintflow analyze --shoot 1            # shot detection + quality scores + thumbnails
uvicorn mintflow.api:app --reload    # shot browser at http://127.0.0.1:8000
mintflow eval-shots                   # precision/recall vs your Keep/Drop clicks
mintflow transcribe --shoot 1 --model hinglish-prime --glossary eval\glossary.example.json
mintflow bakeoff --models whisper-small,hinglish-prime
mintflow captions --asset 1 --model hinglish-prime --style eval\caption_style.example.json --burn
mintflow draft --shoot 1 --title "Opening week" --duration 18 --music track.mp3 `
  --model hinglish-prime --style eval\caption_style.example.json --offer CHMB10
pytest
```

`draft` plans three variants (A punchy, B story, C speech-led), each opening on a different
hook, cuts snapped to the music's beats, and renders 1080x1920 H.264 MP4s from the original
footage, plus an `.fcpxml` timeline (import into DaVinci Resolve) and `.srt` per variant.
Review them at `/reels/<id>` in the web UI. Speech clips always start at a sentence;
visual clips that would carry half a sentence are muted under the music.
Music must be royalty-free or licensed for commercial Instagram use.

GPU (optional): `uv pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10"`. Without them
transcription runs on CPU automatically.

`src/hinglish_captions/` is a standalone library (no MintFlow imports): transcription,
Devanagari romanisation, client glossary, caption grouping, SRT/ASS writers and Hinglish WER.
It will move to its own public repo.

## Approval channel

WhatsApp Cloud API is the target (per-message fees accepted). Until it is verified and
billed, approvals run on the Telegram Bot API (free) behind the same channel interface (Week 5).

Shot analysis (Week 2) is deterministic: PySceneDetect finds cuts, then each take is split
into runs of good or bad frames (blur, shake, dark, blown-out) using OpenCV metrics.
Thresholds live in `src/mintflow/media/segment.py` (`Thresholds`) and are calibrated
from editor Keep/Drop labels. Schema changes go through Alembic (`migrations/`).

## Layout

- `src/mintflow/editplan.py` - edit plan schema (AI output, renderer input)
- `src/mintflow/lifecycle.py` - reel state machine
- `src/mintflow/models.py` - database model
- `src/mintflow/media/` - probe, proxy, audio extraction, ingest
- `eval/` - labelling sheets and baseline metrics
