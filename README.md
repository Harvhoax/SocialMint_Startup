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
pytest
```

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
