"""Beat times of a music track (librosa, ISC licence)."""

from pathlib import Path


def beat_times(track: Path, max_seconds: float = 120.0) -> list[float]:
    import librosa

    y, sr = librosa.load(str(track), sr=22050, mono=True, duration=max_seconds)
    _tempo, frames = librosa.beat.beat_track(y=y, sr=sr, units="frames")
    return [round(float(t), 3) for t in librosa.frames_to_time(frames, sr=sr)]
