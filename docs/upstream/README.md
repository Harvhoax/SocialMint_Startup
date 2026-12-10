# Upstream contribution: Hinglish subtitles for MoneyPrinterTurbo

Status: **issue opened** 10 Dec 2026: https://github.com/harry0703/MoneyPrinterTurbo/issues/1901
(by Harvhoax). Waiting for a maintainer reply before the pull request.

Target: [harry0703/MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo)
(about 149k stars, MIT, default branch `main`, last push 9 Dec 2026). Its subtitle step
already runs faster-whisper (`app/services/subtitle.py`), so Hinglish support fits as two
small config options rather than a new provider.

The repo has no CONTRIBUTING file (checked 10 Dec 2026). Open the issue first and wait for a
maintainer to agree before sending the pull request.

## Files

- `moneyprinterturbo-hinglish.patch`: the change, made against `main` as of 10 Dec 2026.
  Adds two optional `[whisper]` settings, both off by default:
  - `language`: pass a language code to Whisper instead of auto-detecting.
  - `romanize_hinglish`: rewrite Devanagari in the generated SRT as Roman-script
    Hinglish, using `hinglish-captions` if installed (a warning and no change otherwise).
  It does not add a dependency, and nothing changes for existing users.
- Issue text: below.

## Not yet verified

- The patch parses and its edits are small, but it has **not been run inside
  MoneyPrinterTurbo** or against its test suite (`test/services/test_subtitle*.py`).
  Before the PR: clone the repo, apply with `git apply`, run its tests, generate one
  Hinglish video, and add a test for `_romanize_hinglish`.
- `hinglish-captions` is public at https://github.com/socialmint-studio/hinglish-captions but not on PyPI yet. The PR should wait until it is, so
  `pip install hinglish-captions` works for their users.

## Issue draft

**Title:** Hinglish (Hindi-English) subtitles come out in Devanagari and don't match the script

**Body:**

> When the video script is Hinglish written in Roman script (common for Indian creators,
> e.g. "ye cold coffee ekdam fresh hai"), the Whisper subtitle step often returns Devanagari
> or mixed script. The subtitles then don't match the script, and the correction step
> can't align them.
>
> Proposal, both optional and off by default:
>
> 1. `[whisper] language = "hi"` to skip auto-detection, which flips between Hindi and
>    English on code-switched speech. With it, a Hinglish fine-tune such as
>    `model_size = "Hub84/faster-whisper-hinglish-prime"` (CTranslate2 conversion of
>    Oriserve's Apache-2.0 Whisper-Hindi2Hinglish-Prime) works through the existing
>    `model_size` setting.
> 2. `[whisper] romanize_hinglish = true` to rewrite any Devanagari in the SRT as
>    Roman-script Hinglish, keeping timings. This calls a small MIT library
>    (`hinglish-captions`, https://github.com/socialmint-studio/hinglish-captions) only if it is installed, so there is no new required dependency.
>
> I have a patch of about 25 lines with a config example, and can add tests. Would you
> accept a PR along these lines, or prefer a different shape (e.g. a generic subtitle
> post-processing hook)?

## To submit

1. Done: the library is public under the `socialmint-studio` organisation. The issue and PR
   are opened by a member's account; mention the organisation in the text.
2. Publish it on PyPI (free; needs a PyPI account).
3. Done: issue #1901 opened. Wait for a reply.
4. Fork, apply the patch, run the tests, add a test, open the PR, and link the issue.
