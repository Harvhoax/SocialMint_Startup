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
mintflow transcribe --shoot 1 --model hinglish-prime --glossary eval\glossary.example.json
mintflow bakeoff --models whisper-small,hinglish-prime
mintflow captions --asset 1 --model hinglish-prime --style eval\caption_style.example.json --burn
mintflow draft --shoot 1 --title "Opening week" --duration 18 --music track.mp3 `
  --model hinglish-prime --style eval\caption_style.example.json --offer CHMB10
pytest
```

`draft` plans three variants (A punchy, B story, C speech-led), each opening on a different
hook, cuts snapped to the music's beats, and renders 1080x1920 H.264 MP4s from the original
footage, plus an `.fcpxml` timeline (import into DaVinci Resolve) and `.srt` per variant.
Review them at `/reels/<id>` in the web UI. Speech clips always start at a sentence;
visual clips that would carry half a sentence are muted under the music.
Music must be royalty-free or licensed for commercial Instagram use.

GPU (optional): `uv pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10"`. Without them
transcription runs on CPU automatically.

`src/hinglish_captions/` is a standalone library (no MintFlow imports): transcription,
Devanagari romanisation, client glossary, caption grouping, SRT/ASS writers and Hinglish WER.
It will move to its own public repo.

## Client approvals (Week 5)

WhatsApp Cloud API is the target (per-message fees accepted). Until it is verified and
billed, approvals run on the Telegram Bot API (free). Both sit behind one channel interface;
each client picks one (`approval_channel`).

```powershell
# once: put MINTFLOW_TELEGRAM_BOT_TOKEN in .env (from @BotFather)
mintflow client-set --client brew --name "Brew Cafe" --channel telegram --contact "Riya"
mintflow link-client --client brew      # prints a t.me link; the approver taps it once
mintflow worker                         # keep running: bot replies + reminders
mintflow send-review --reel 3           # or the "Send options to client" button at /reels/3
mintflow metrics                        # approval hours and revision rounds per reel
```

The approver gets each option as a video, then buttons: Approve A/B/C, Request changes,
Call me. Change requests can be text or a voice note in Hinglish; voice is transcribed
locally, both are turned into timestamped tasks (rules parser, or a local Ollama model if
`MINTFLOW_OLLAMA_MODEL` is set), and an editor confirms or rejects them at `/reels/<id>`.
Unanswered reviews get a reminder at 24 h and a call flag at 48 h, sent only between
09:00 and 21:00 IST (`MINTFLOW_REMINDER_HOURS`).

WhatsApp: set the `MINTFLOW_WHATSAPP_*` values. The webhook is on the public app
(`uvicorn mintflow.public:app --port 8001`, the one behind the Cloudflare Tunnel), at
`/webhooks/whatsapp`; register that HTTPS address in the Meta app. The dashboard
(`mintflow.api`) stays on this computer and refuses other host names and cross-site posts. The first message to a
client outside a 24-hour window must be an approved template (paid).

Shot analysis (Week 2) is deterministic: PySceneDetect finds cuts, then each take is split
into runs of good or bad frames (blur, shake, dark, blown-out) using OpenCV metrics.
Thresholds live in `src/mintflow/media/segment.py` (`Thresholds`) and are calibrated
from editor Keep/Drop labels. Schema changes go through Alembic (`migrations/`).

## Brand memory and revision meter (Week 6)

Each client gets a brand kit (`eval/brand_kit.example.json`): caption colours and font, words
to avoid, real prices, maximum discount, offer codes, licensed music, length limits.

```powershell
mintflow brand-set --client brew --file brew_kit.json
mintflow contract-set --client brew --name Starter --reels 8 --rounds 2 --extra-round 500 --extra-reel 2500
```

- `draft` fills the offer code, closing card and caption style from the kit, then checks every
  variant. Errors (unknown price, discount above the limit, avoided word, unknown offer code,
  unlicensed music, too long) block `send-review`; `--force` sends anyway and is logged.
  `mintflow brand-check --reel N` re-runs the checks after the kit changes.
- Every change round is metered: `included`, `over_allowance` (past the contract's rounds) or
  `new_scope` ("ek aur reel", reshoot). The last two draft a quote and the bot tells the client
  the team will confirm first. Quotes are never sent or charged automatically:
  `mintflow quotes`, `mintflow quote-send --quote N`, `mintflow quote-decide --quote N --accepted`.
- `mintflow usage --client brew` shows reels and rounds this month against the contract.

## Instagram publishing (Week 7)

Only the option the client approved is posted, through Meta's official Instagram API (free).
The video is uploaded straight from this machine; no public hosting needed.

```powershell
mintflow ig-connect --client brew --user-id 1784...        # checks the token in .env works
mintflow schedule --reel 12 --caption "Naya cafe khul gaya!" --at 2026-12-12T18:30   # IST
mintflow posts
```

- The caption gets the offer code line, the brand kit's footer and hashtags, and is checked
  against Instagram limits (2,200 characters, 30 hashtags; video H.264/AAC, 3 s to 15 min,
  under 300 MB) and the brand kit's words and prices.
- `mintflow worker` publishes due posts every minute and pulls reach, views, saves and shares
  once a day. Temporary errors are retried (3 tries); a retry never posts twice.
- No token yet (app review pending)? Posts are `manual`: post the file yourself, then
  `mintflow post-done --post N --link https://www.instagram.com/reel/...`.
- `mintflow post-cancel --post N` puts the reel back to approved.
- The API cannot add Instagram's music library: music must already be in the video and
  licensed for commercial use.

## Footfall proof (Week 8)

Every reel gets its own code: the brand kit's offer plus a short suffix (`BREW10-K7Q`). It is
burned into the reel's end card, added to the caption, and counted when a customer shows it.

```powershell
mintflow redeem-pin --client brew                 # staff PIN (only a hash is stored)
mintflow proof-kit --reel 12                       # code + WhatsApp/Maps short links + QR PNGs
mintflow proof-kit --client brew --offer BREW10 --label "table tent"   # code not tied to a reel
mintflow report --client brew --month 2026-12      # or /clients/brew/report in the dashboard
```

- Staff log codes on a phone page: `/redeem/<client>` (code, optional bill and party size, PIN).
  Five wrong PINs lock the page for 15 minutes.
- Short links `/r/<slug>` open the cafe's WhatsApp chat (code pre-filled) or Maps, and count
  clicks per reel. Link previews from chat apps are not counted as people.
- The report shows reach and views (Instagram) next to clicks, visits, people and bills, and
  visits per 1,000 reach. Visits are a floor: not every customer shows the code.
- No customer data is stored: no names, numbers or IP addresses.

**Public pages run as a separate app**, so the internal dashboard is never exposed:

```powershell
uvicorn mintflow.public:app --port 8001            # only /r/... and /redeem/...
cloudflared tunnel --url http://localhost:8001     # free; gives a public https address
```

Set `MINTFLOW_PUBLIC_BASE_URL` to that address before printing QR codes. A free quick tunnel's
address changes each run; a named tunnel on your own domain keeps it fixed.

## Pilot (Week 9)

See [PILOT.md](PILOT.md). In short: `onboard` a cafe, record consent (`consent-add`;
posting is blocked without footage consent), `log-time` on every reel, run
`scripts\start_pilot.ps1 -Tunnel`, and read `/pilot` or `mintflow pilot-report --share`
(baseline vs MintFlow; only cafes with results consent). `mintflow backup` copies the
database safely and keeps the last 14.

## Shoot-brief copilot (Week 10)

One visit, a month of reels. From the menu (`eval/menu.example.json`: items, prices,
signature dishes, the moment that looks good on camera) and the shoot date:

```powershell
mintflow brief --client brew --menu menu.json --date 2026-12-14 --start 08:30 --reels 6 --opening 2026-12-20 --out brief.md
```

- Reel ideas with a Hinglish hook, the shots each needs, lines to say and a caption draft;
  a merged shot list; and a timed schedule ordered by light (exterior first, food by the
  window, counter, seating last). Printable at `/briefs/<id>`.
- Before opening day the countdown reel comes first. People shots appear only with
  `--people` (signed releases). Menu prices that differ from the brand kit, and any hook or
  caption that would fail the brand check, are flagged before the shoot.
- **Visit loop:** ingest with `--brief <id>` and draft with `--idea <key>`. Ideas are then
  ranked by counter visits earlier published reels of the same idea brought in: this cafe
  first, other cafes as a fallback.
- With `MINTFLOW_OLLAMA_MODEL` set, a local model may rewrite hooks; output is validated
  and brand-checked, and the rules version is kept if anything looks wrong.

## Opening day in a box (Week 11)

```powershell
mintflow opening-plan --client brew --opening 2027-01-04 --menu menu.json [--people]
mintflow campaign --campaign 3            # or /campaigns/3: live status and risks
mintflow campaign-ics --campaign 3 --out opening.ics   # import into the team calendar
mintflow draft --shoot N --slot 41        # a reel for that planned post
mintflow schedule --reel R --caption "..."   # no --at: uses the planned post time
```

- 14 posts from three weeks before opening to one week after (teasers, behind the scenes,
  launch day morning and evening, week one), fed by three shoots (setup, menu tasting,
  opening day). Each shoot gets a brief limited to the ideas its posts need.
- Every post is fed by a shoot that leaves a day to edit and approve. Starting late?
  Missed shoots move to tomorrow, and posts that can't be made in time are dropped with a
  note, not squeezed in. The setup shoot is only useful before opening.
- Reaction posts need `--people` (signed releases); otherwise they become ambience reels.
- Status is read from each post's reel (to draft, editor, with client, approved, scheduled,
  live), and posts likely to miss their time are flagged ("not drafted and due within 2 days").
- `campaign-approve` records the client's sign-off on the plan; `slot-skip` drops a post.

## Pre-flight score (Week 12)

Every new draft is scored before anyone sends it, and the reel page marks "our pick".

```powershell
mintflow preflight --reel 12        # score A/B/C again and show the reasons
mintflow preflight-model            # how much it has learned, and whether it is trusted
```

- **Rules of thumb** (always): measured from the rendered video and plan: how soon
  something changes, movement, sharpness and brightness in the first second, colour,
  length, pacing, words on screen early, an offer code. Each rule shows its points and
  reason. A checklist, not a prediction.
- **Learned model** (when earned): ridge regression on the same measurements, trained on
  published reels' saves + shares per 1,000 reach. Used only from 12 reels with results
  and when leave-one-out testing ranks unseen reels with ρ ≥ 0.3; otherwise the page says
  so. CPU only (OpenCV + NumPy): no PyTorch download, no paid API.
- The client still chooses. The pick helps the editor decide what to fix or lead with.

## Hinglish captions library

`packages/hinglish-captions` is published on its own at
https://github.com/socialmint-studio/hinglish-captions (MIT). Change it here, then
mirror it: `git subtree split --prefix=packages/hinglish-captions -b hc && git push
https://github.com/socialmint-studio/hinglish-captions.git hc:main && git branch -D hc`.

## Layout

- `src/mintflow/editplan.py` - edit plan schema (AI output, renderer input)
- `src/mintflow/lifecycle.py` - reel state machine
- `src/mintflow/models.py` - database model
- `src/mintflow/media/` - probe, proxy, audio extraction, ingest
- `eval/` - labelling sheets and baseline metrics
