# Reference transcripts

One file per asset: `<first 12 characters of the asset's sha256>.txt` (the same prefix used in
the storage file names, e.g. `977dbb95d47a.txt`).

Type exactly what was said, in Roman script, the way a viewer would want it captioned:
`ye cold coffee ekdum fresh hai, aaj hi try karo`. No timestamps needed.

Then:

```powershell
mintflow transcribe --shoot 1 --model whisper-small
mintflow transcribe --shoot 1 --model hinglish-prime
mintflow bakeoff --models whisper-small,hinglish-prime
```

`WER` is strict; `loose` forgives accepted spelling variants (hai/he, bahut/bohot).
`RTF` below 1.0 means faster than real time.
