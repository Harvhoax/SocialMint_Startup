# Pilot runbook (2–3 newly opening cafes)

Goal: measure, on real reels, the four numbers in the pitch: editor hours per reel, approval
turnaround, revision rounds, and counter visits per reel, against the manual baseline.

## Before the first shoot (per cafe)

1. Signed consent forms (template: `docs/consent_form_template.md`; get it reviewed by a
   lawyer before use). Record each one:
   `mintflow consent-add --client <slug> --kind footage --by "Name, Owner" --document form.pdf`
   - `footage`: needed before anything is posted.
   - `results`: needed before the cafe's numbers appear in any shared report or pitch.
   - `people`: when identifiable staff or customers are on camera.
2. `mintflow onboard --client <slug> --name "..." --kit kit.json --reels 8 --extra-round 500 --extra-reel 2500`
   and work through the "Still to do" list it prints (approval chat link, staff PIN, ...).
3. Fill `eval/baseline.csv` with the last few reels made by hand (hours, sent and approved
   dates, revision rounds). Without it there is nothing to compare against.

## Every reel

- `mintflow log-time --reel N --minutes M --activity shoot|edit|review|revision`. Log all of
  it, including finishing in Resolve: the hours number is only as honest as this log.
- Draft, send for approval, schedule. Codes, links and redemptions are tracked automatically.

## Every day

- `scripts\start_pilot.ps1 -Tunnel` starts the dashboard, the public pages, the worker and
  the tunnel (and takes a database backup). Keep the PC on and awake while the pilot runs.
- Check `http://127.0.0.1:8000/pilot`.

## At the end

`mintflow pilot-report --share --out pilot.md` gives the before/after table for the pitch.
Only cafes with `results` consent are included. Report sample sizes with the numbers; do not
claim results the table doesn't show.
