"""Stage 1: ingest a folder of raw shoot footage."""

import hashlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mintflow.config import Settings
from mintflow.media.probe import MediaError, extract_audio, make_proxy, probe
from mintflow.models import Asset, Shoot

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp", ".webm"}


@dataclass
class IngestReport:
    added: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


def ingest_folder(
    session: Session, shoot: Shoot, folder: Path, settings: Settings, make_proxies: bool = True
) -> IngestReport:
    report = IngestReport()
    files = sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
    base = settings.storage_dir / f"client-{shoot.client_id}" / f"shoot-{shoot.id}"

    for src in files:
        digest = sha256_file(src)
        if session.scalar(select(Asset.id).where(Asset.sha256 == digest)):
            report.duplicates.append(src.name)
            continue
        try:
            info = probe(src, settings)
            original = base / "original" / f"{digest[:12]}{src.suffix.lower()}"
            original.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, original)
            asset = Asset(
                shoot=shoot, sha256=digest, original_name=src.name,
                original_path=str(original), duration_s=info.duration_s,
                width=info.width, height=info.height, fps=info.fps,
                has_audio=info.has_audio, probe=info.raw,
            )
            if make_proxies:
                proxy = base / "proxy" / f"{digest[:12]}.mp4"
                make_proxy(original, proxy, settings)
                asset.proxy_path = str(proxy)
            if info.has_audio:
                wav = base / "audio" / f"{digest[:12]}.wav"
                extract_audio(original, wav, settings)
                asset.audio_path = str(wav)
            session.add(asset)
            session.flush()
            report.added.append(src.name)
        except MediaError as exc:
            report.failed[src.name] = str(exc)
    return report
