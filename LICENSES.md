# Licence register

Every dependency, tool and model MintFlow uses, with its licence and cost. Check before each release.

| Component | Used for | Licence | Cost | Notes |
|---|---|---|---|---|
| Python | runtime | PSF | Free | |
| FastAPI, Pydantic, pydantic-settings | API, schema | MIT | Free | |
| Uvicorn | server | BSD-3 | Free | |
| SQLAlchemy | ORM | MIT | Free | |
| Typer | CLI | MIT | Free | |
| SQLite / PostgreSQL | database | Public domain / PostgreSQL | Free | |
| FFmpeg (gyan.dev full build) | media | GPL | Free | GPL build is fine for an internal service; do not redistribute binaries |
| pytest, ruff, httpx | dev | MIT / MIT / BSD | Free | |
| Alembic | migrations | MIT | Free | |
| Jinja2 | templates | BSD-3 | Free | |
| HTMX (loaded from unpkg CDN) | admin UI | 0BSD | Free | Vendor locally before any client-facing use |
| NumPy | metrics | BSD-3 | Free | |
| OpenCV (opencv-python-headless) | shot metrics, thumbnails | Apache 2.0 | Free | |
| PySceneDetect | scene cuts | BSD-3 | Free | |
| Docker Desktop (optional) | containers | Proprietary | Free if <250 staff and <$10M revenue | Podman is a free alternative |

| faster-whisper | transcription | MIT | Free | Uses CTranslate2 (MIT); no PyTorch |
| Whisper small/medium weights (Systran CT2 builds) | baseline STT | MIT | Free | Downloaded from Hugging Face on first use |
| Oriserve Whisper-Hindi2Hinglish-Prime (Hub84 CT2 build) | Hinglish STT | Apache 2.0 | Free | Community conversion; re-check card before commercial launch |
| nvidia-cublas-cu12, nvidia-cudnn-cu12 | GPU runtime | NVIDIA EULA (free redistribution in apps) | Free | Optional; CPU works without them |

| librosa | beat detection | ISC | Free | Pulls numba/scipy (BSD) |
| Poppins font (assets/fonts) | captions | SIL OFL 1.1 | Free | OFL.txt shipped alongside; redistribution allowed |

Planned (not yet added): Ollama (MIT) + Qwen (Apache 2.0, check size) or Gemma (Gemma terms), pysubs2 (MIT), qrcode (BSD).

Avoided: Remotion (paid company licence), Postiz as a dependency (AGPL), unofficial WhatsApp libraries (break WhatsApp terms).

| segno (QR codes) | BSD-3-Clause | Python dependency, unmodified |
