# hinglish-captions

Captions for Hindi-English (Hinglish) speech, written the way people actually type it:
`ye cold coffee ekdam fresh hai`, not Devanagari, and not a forced translation.

Standard speech-to-text picks one language per clip. People in Mumbai switch mid-sentence,
so auto-captions come out in the wrong script or mangle the English words. This package:

- runs an open Hinglish fine-tune of Whisper through
  [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (CPU or NVIDIA GPU);
- turns any Devanagari left in the output into casual Roman script (`एकदम` → `ekdam`);
- fixes names with a small glossary (`Kember` → `Chembur`) without touching short words;
- groups words into readable caption lines and writes SRT, or ASS with word-by-word
  karaoke highlighting, styled and placed clear of the Reels/Shorts buttons;
- scores transcripts with a Hinglish-aware WER that accepts common spellings
  (`hai`/`he`, `bahut`/`bohot`).

The text tools have no dependencies. Speech-to-text needs `faster-whisper`.

## Install

```bash
pip install "git+https://github.com/socialmint-studio/hinglish-captions#egg=hinglish-captions[transcribe]"
# PyPI release coming; from a checkout: pip install -e ".[transcribe]"
```

## Use

```bash
# speech file -> captions (downloads the model on first run)
hinglish-captions transcribe talk.wav --out talk.srt --ass talk.ass --glossary terms.json

# already have an SRT from plain Whisper? romanise it, keep the timings
hinglish-captions fix whisper.srt --out fixed.srt
```

```python
from hinglish_captions.srt import romanize_srt_text
fixed = romanize_srt_text(open("whisper.srt", encoding="utf-8").read())
```

`terms.json` maps the right spelling to what the model tends to hear:

```json
{"Chembur": ["Kember", "chembour"], "bun maska": ["bun muska"]}
```

## Models

Default: [`Hub84/faster-whisper-hinglish-prime`](https://huggingface.co/Hub84/faster-whisper-hinglish-prime),
a CTranslate2 conversion of Oriserve's
[Whisper-Hindi2Hinglish-Prime](https://huggingface.co/Oriserve/Whisper-Hindi2Hinglish-Prime)
(Apache-2.0). Any faster-whisper model name or folder works with `--model`, e.g. `small`.
Check each model's licence and card before commercial use.

## Limits

- Romanisation is rule-based, so spellings follow common usage, not a formal standard.
- Accuracy depends on the model and the audio; measure it on your own recordings with
  `hinglish_captions.wer` before trusting it.

## Licence

MIT. Built for [MintFlow](https://github.com/Harvhoax/SocialMint_Startup) by SocialMint.
