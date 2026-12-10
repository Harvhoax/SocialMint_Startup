"""hinglish-captions: Hindi-English (Hinglish) speech to styled SRT/ASS captions.

Standalone: no dependencies for the text tools; `pip install hinglish-captions[transcribe]`
adds speech-to-text via faster-whisper. MIT licensed.
"""

from hinglish_captions.captions import CaptionLine, CaptionStyle, group_words, to_ass, to_srt
from hinglish_captions.glossary import Glossary
from hinglish_captions.types import Transcript, Word

__all__ = [
    "CaptionLine", "CaptionStyle", "Glossary", "Transcript", "Word",
    "group_words", "to_ass", "to_srt",
]
__version__ = "0.1.0"
