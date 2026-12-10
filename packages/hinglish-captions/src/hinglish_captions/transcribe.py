"""Speech-to-text with word timestamps via faster-whisper (CTranslate2, no PyTorch needed)."""

from dataclasses import dataclass
from pathlib import Path

from hinglish_captions.script import has_devanagari, romanize
from hinglish_captions.types import Transcript, Word

# Candidates for the bake-off. All open weights; check each model card before commercial use.
CANDIDATES: dict[str, str] = {
    # OpenAI Whisper baselines (MIT). Hindi speech often comes out in Devanagari.
    "whisper-small": "small",
    "whisper-medium": "medium",
    # Oriserve Whisper-Hindi2Hinglish-Prime (Apache 2.0, large-v3 size), community CT2 build.
    # Outputs romanised Hinglish. ~1.5 GB in int8; fits a 4 GB GPU with int8_float16.
    "hinglish-prime": "Hub84/faster-whisper-hinglish-prime",
}


def _load_audio(path: Path):
    """16 kHz mono 16-bit WAV -> float32 array, without PyAV.

    faster-whisper's own decoder depends on PyAV, whose API changes have broken it before.
    Other formats fall back to that decoder.
    """
    import wave

    import numpy as np

    if path.suffix.lower() == ".wav":
        with wave.open(str(path), "rb") as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2):
                pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
                return pcm.astype(np.float32) / 32768.0
    return str(path)


@dataclass
class TranscribeOptions:
    language: str | None = "hi"   # Hinglish fine-tunes expect "hi"; None = auto-detect
    device: str = "auto"          # auto | cuda | cpu
    compute_type: str = "auto"    # auto picks int8_float16 on GPU, int8 on CPU
    beam_size: int = 5
    vad: bool = True              # skip silence (cafe B-roll is mostly silent)
    romanize_output: bool = True  # convert any Devanagari to Roman script


def _add_cuda_dll_dirs() -> None:
    """On Windows, make pip-installed NVIDIA libs (nvidia-cublas-cu12, nvidia-cudnn-cu12)
    visible to CTranslate2. Free alternative to installing the full CUDA toolkit."""
    import os
    import sys
    import sysconfig

    if sys.platform != "win32":
        return
    root = Path(sysconfig.get_paths()["purelib"]) / "nvidia"
    if not root.is_dir():
        return
    for bin_dir in root.glob("*/bin"):
        os.add_dll_directory(str(bin_dir))
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


class Transcriber:
    def __init__(self, model: str, opts: TranscribeOptions | None = None):
        _add_cuda_dll_dirs()
        self.name = model
        self.opts = opts or TranscribeOptions()
        self.model_id = CANDIDATES.get(model, model)
        self._load(self._device_order())

    def _load(self, order: list[tuple[str, str]]) -> None:
        from faster_whisper import WhisperModel

        last_err: Exception | None = None
        for device, ctype in order:
            try:
                self.model = WhisperModel(self.model_id, device=device, compute_type=ctype)
                self.device = device
                return
            except (RuntimeError, ValueError, OSError) as exc:  # missing CUDA libs, OOM
                last_err = exc
        raise RuntimeError(f"Could not load {self.model_id}: {last_err}")

    def _device_order(self) -> list[tuple[str, str]]:
        o = self.opts
        gpu = ("cuda", "int8_float16" if o.compute_type == "auto" else o.compute_type)
        cpu = ("cpu", "int8" if o.compute_type == "auto" else o.compute_type)
        return {"cuda": [gpu], "cpu": [cpu]}.get(o.device, [gpu, cpu])

    def transcribe(self, audio: Path) -> Transcript:
        try:
            return self._transcribe(audio)
        except RuntimeError as exc:
            # CUDA can load yet fail at first inference (missing DLL, out of memory).
            if self.device != "cuda" or self.opts.device == "cuda":
                raise
            print(f"GPU failed ({exc}); retrying on CPU")
            self._load([("cpu", "int8")])
            return self._transcribe(audio)

    def _transcribe(self, audio: Path) -> Transcript:
        segments, info = self.model.transcribe(
            _load_audio(audio), language=self.opts.language, beam_size=self.opts.beam_size,
            word_timestamps=True, vad_filter=self.opts.vad,
            condition_on_previous_text=False,  # reduces repetition loops on noisy audio
        )
        words: list[Word] = []
        for seg in segments:
            for w in seg.words or []:
                text = w.word.strip()
                if not text:
                    continue
                if self.opts.romanize_output and has_devanagari(text):
                    text = romanize(text)
                if words and not any(c.isalnum() for c in text):
                    # "%", "!", "?" etc. arrive as separate tokens; glue to previous word
                    prev = words[-1]
                    words[-1] = Word(prev.text + text, prev.start, round(w.end, 3), prev.prob)
                    continue
                words.append(Word(text, round(w.start, 3), round(w.end, 3),
                                  round(w.probability, 3)))
        return Transcript(self.name, info.language, words)
