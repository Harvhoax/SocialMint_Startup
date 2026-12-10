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

## Week 1 usage

```powershell
mintflow ingest "D:\Footage\cafe-visit-1" --client socialmint --label "Cafe visit 1" --consent
uvicorn mintflow.api:app --reload    # http://127.0.0.1:8000/docs
pytest
```

## Layout

- `src/mintflow/editplan.py` - edit plan schema (AI output, renderer input)
- `src/mintflow/lifecycle.py` - reel state machine
- `src/mintflow/models.py` - database model
- `src/mintflow/media/` - probe, proxy, audio extraction, ingest
- `eval/` - labelling sheets and baseline metrics
