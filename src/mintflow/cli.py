from collections import Counter
from datetime import timedelta
from pathlib import Path

import typer
from sqlalchemy import select

from mintflow.config import get_settings
from mintflow.db import make_engine, migrate, session_scope
from mintflow.media.ingest import ingest_folder
from mintflow.models import Asset, Client, Shoot
from mintflow.timeutil import today_ist

app = typer.Typer(help="MintFlow command line")


@app.command()
def initdb() -> None:
    """Create or upgrade the database schema (Alembic)."""
    migrate(make_engine())
    typer.echo("Database ready.")


@app.command()
def ingest(
    folder: Path = typer.Argument(..., exists=True, file_okay=False),
    client: str = typer.Option(..., help="Client slug, e.g. socialmint"),
    label: str = typer.Option(..., help="Shoot label, e.g. 'Chembur cafe visit 1'"),
    consent: bool = typer.Option(False, help="Signed consent for this footage is on file"),
    no_proxy: bool = typer.Option(False, help="Skip proxy rendering (faster)"),
    brief: int | None = typer.Option(None, help="Shoot brief id this footage was shot for"),
) -> None:
    """Ingest a folder of raw footage as a new shoot."""
    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        c = s.scalar(select(Client).where(Client.slug == client))
        if c is None:
            c = Client(name=client, slug=client)
            s.add(c)
        shoot = Shoot(client=c, label=label, consent_on_file=consent, brief_id=brief)
        s.add(shoot)
        s.flush()
        report = ingest_folder(s, shoot, folder, settings, make_proxies=not no_proxy)
        shoot_id = shoot.id
    typer.echo(f"Shoot {shoot_id} '{label}': {len(report.added)} added, "
               f"{len(report.duplicates)} duplicates, {len(report.failed)} failed")
    for name, err in report.failed.items():
        typer.echo(f"  FAILED {name}: {err}")


@app.command()
def analyze(
    shoot: int = typer.Option(..., help="Shoot id (printed by ingest)"),
    force: bool = typer.Option(False, help="Re-analyze assets that already have shots"),
) -> None:
    """Detect shots and score quality for every asset in a shoot."""
    from mintflow.media.analyze import analyze_asset

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        assets = s.scalars(select(Asset).where(Asset.shoot_id == shoot)).all()
        if not assets:
            raise typer.BadParameter(f"No assets in shoot {shoot}")
        for a in assets:
            if a.shots and not force:
                typer.echo(f"  skip {a.original_name} (already analyzed; use --force)")
                continue
            segs = analyze_asset(s, a, settings)
            reasons = Counter(sg.reason for sg in segs if not sg.usable)
            usable = sum(sg.usable for sg in segs)
            detail = ", ".join(f"{k} {v}" for k, v in reasons.most_common())
            typer.echo(f"  {a.original_name}: {usable}/{len(segs)} usable"
                       + (f" (rejected: {detail})" if detail else ""))


@app.command("eval-shots")
def eval_shots(
    source: str = typer.Option("editor", help="editor (Keep/Drop clicks in the UI) or csv"),
    labels: Path = typer.Option(Path("eval/shot_labels.csv"), dir_okay=False),
) -> None:
    """Score the analyzer against hand labels."""
    from mintflow.eval_shots import Label, Span, evaluate, load_labels

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        all_shots = [(a.original_name, sh) for a in s.scalars(select(Asset)).all()
                     for sh in a.shots]
    spans = [Span(name, sh.start_s, sh.end_s, sh.usable) for name, sh in all_shots]
    if source == "editor":
        truth = [Label(name, sh.start_s, sh.end_s, sh.editor_keep)
                 for name, sh in all_shots if sh.editor_keep is not None]
    elif source == "csv":
        if not labels.exists():
            raise typer.BadParameter(f"{labels} not found")
        truth = load_labels(labels)
    else:
        raise typer.BadParameter("source must be editor or csv")
    if not truth:
        typer.echo("No labels yet. Click Keep/Drop on shots in the UI, or fill the CSV.")
        raise typer.Exit(1)
    result = evaluate(truth, spans)
    typer.echo(f"labels {result.labels}, shots compared {result.shots}")
    typer.echo(f"precision {result.precision}  recall {result.recall}  "
               f"reject_precision {result.reject_precision}")


@app.command()
def transcribe(
    shoot: int = typer.Option(..., help="Shoot id"),
    model: str = typer.Option("hinglish-prime", help="Candidate name or faster-whisper model id"),
    glossary: Path | None = typer.Option(None, exists=True, dir_okay=False,
                                         help="Client glossary JSON"),
    device: str = typer.Option("auto", help="auto | cuda | cpu"),
    language: str = typer.Option("hi", help="Language hint; 'auto' to detect"),
) -> None:
    """Transcribe every asset with audio in a shoot (word timestamps, romanised Hinglish)."""
    from hinglish_captions import Glossary
    from hinglish_captions.transcribe import TranscribeOptions, Transcriber

    from mintflow.speech import transcribe_asset

    engine = make_engine()
    migrate(engine)
    opts = TranscribeOptions(language=None if language == "auto" else language, device=device)
    typer.echo(f"Loading {model} (first run downloads weights from Hugging Face)...")
    tr = Transcriber(model, opts)
    typer.echo(f"Running on {tr.device}")
    gl = Glossary.load(glossary) if glossary else None
    with session_scope(engine) as s:
        for a in s.scalars(select(Asset).where(Asset.shoot_id == shoot)).all():
            rec = transcribe_asset(s, a, tr, gl)
            if rec is None:
                typer.echo(f"  {a.original_name}: no audio, skipped")
                continue
            words = len(rec.data["words"])
            typer.echo(f"  {a.original_name}: {words} words in {rec.seconds_taken}s")


@app.command()
def bakeoff(
    models: str = typer.Option(..., help="Comma-separated model names already run"),
    references: Path = typer.Option(Path("eval/transcripts"), file_okay=False),
) -> None:
    """Rank transcription models by word error rate on hand-typed references."""
    from mintflow.speech import bakeoff as run_bakeoff

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        rows = run_bakeoff(s, [m.strip() for m in models.split(",")], references)
    if not rows:
        typer.echo(f"No matches. Put references in {references}/<sha12>.txt and run transcribe.")
        raise typer.Exit(1)
    typer.echo(f"{'model':<22}{'assets':>7}{'words':>7}{'WER':>8}{'loose':>8}{'RTF':>7}")
    for r in rows:
        rtf = f"{r.realtime_factor:.2f}" if r.realtime_factor is not None else "-"
        typer.echo(f"{r.model:<22}{r.assets:>7}{r.ref_words:>7}{r.wer_strict:>8.1%}"
                   f"{r.wer_loose:>8.1%}{rtf:>7}")


@app.command()
def captions(
    asset: int = typer.Option(..., help="Asset id"),
    model: str = typer.Option("hinglish-prime"),
    style: Path | None = typer.Option(None, exists=True, dir_okay=False,
                                      help="Caption style JSON (brand kit)"),
    burn: bool = typer.Option(False, help="Also burn captions onto the proxy for review"),
) -> None:
    """Write SRT + ASS captions for an asset; optionally burn a preview MP4."""
    from hinglish_captions import Transcript

    from mintflow.models import TranscriptRecord
    from mintflow.speech import burn_preview, load_style, write_captions

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        rec = s.scalar(select(TranscriptRecord).where(
            TranscriptRecord.asset_id == asset, TranscriptRecord.model == model))
        if rec is None:
            raise typer.BadParameter(f"No {model} transcript for asset {asset}; run transcribe")
        a = rec.asset
        out_dir = Path(a.original_path).parent.parent / "captions"
        stem = f"{a.sha256[:12]}_{model}"
        srt, ass = write_captions(Transcript.from_dict(rec.data), out_dir, stem, load_style(style))
        typer.echo(f"Wrote {srt}\nWrote {ass}")
        if burn:
            if not a.proxy_path:
                raise typer.BadParameter("Asset has no proxy")
            out = burn_preview(Path(a.proxy_path), ass, out_dir / f"{stem}_preview.mp4", settings)
            typer.echo(f"Preview {out}")


@app.command()
def draft(
    shoot: int = typer.Option(..., help="Shoot id (analyzed)"),
    title: str = typer.Option("Reel", help="Reel title"),
    duration: float = typer.Option(18.0, help="Target length in seconds"),
    music: Path | None = typer.Option(None, exists=True, dir_okay=False,
                                      help="Royalty-free music file (beats are snapped)"),
    model: str | None = typer.Option(None, help="Transcript model for captions, e.g. "
                                                "hinglish-prime"),
    style: Path | None = typer.Option(None, exists=True, dir_okay=False,
                                      help="Caption style JSON"),
    offer: str | None = typer.Option(None, help="Offer code shown at the end"),
    closing: str | None = typer.Option(None, help="Closing card text"),
    variants: int = typer.Option(3, min=1, max=5),
    idea: str | None = typer.Option(None, help="Brief idea key, e.g. signature:cold_coffee "
                                               "(lets the brief learn what brings visits)"),
    slot: int | None = typer.Option(None, help="Campaign post slot this reel is for "
                                               "(sets idea and title, links progress)"),
) -> None:
    """Plan and render draft variants of a reel from an analyzed shoot."""
    from mintflow.drafting import create_drafts
    from mintflow.planner import PlanRequest
    from mintflow.speech import load_style

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    beats: list[float] = []
    if music:
        from mintflow.media.beats import beat_times

        beats = beat_times(music)
        typer.echo(f"Music: {len(beats)} beats detected")
    req = PlanRequest(target_s=duration, beats=beats, music_track=str(music) if music else None,
                      offer_code=offer, closing_text=closing)
    with session_scope(engine) as s:
        sh = s.get(Shoot, shoot)
        if sh is None:
            raise typer.BadParameter(f"Shoot {shoot} not found")
        slot_row = None
        if slot is not None:
            from mintflow.models import CampaignSlot

            slot_row = s.get(CampaignSlot, slot)
            if slot_row is None or slot_row.kind != "post":
                raise typer.BadParameter(f"No campaign post slot {slot}")
            if slot_row.campaign.client_id != sh.client_id:
                raise typer.BadParameter("That slot belongs to another client")
            idea = idea or slot_row.idea
            title = slot_row.title if title == "Reel" else title
        if not any(a.shots for a in sh.assets):
            raise typer.BadParameter(f"Shoot {shoot} not analyzed; run mintflow analyze")
        reel, outs = create_drafts(s, sh, settings, req, load_style(style) if style else None,
                                   model, title, variants, idea)
        if slot_row is not None:
            slot_row.reel_id = reel.id
        typer.echo(f"Reel {reel.id} '{title}' -> {reel.state}")
        for o in outs:
            typer.echo(f"  {o.variant} ({o.strategy}): {o.duration_s:.1f}s rendered in "
                       f"{o.render_s:.0f}s\n     {o.video}\n     {o.fcpxml}")
            for c in o.checks:
                typer.echo(f"     {'BLOCK' if c['level'] == 'error' else 'warn '} {c['message']}")


@app.command("client-set")
def client_set(
    client: str = typer.Option(..., help="Client slug"),
    name: str | None = typer.Option(None, help="Business name"),
    channel: str | None = typer.Option(None, help="telegram | whatsapp"),
    contact: str | None = typer.Option(None, help="Approver's name"),
    whatsapp_number: str | None = typer.Option(None, help="E.164 digits, e.g. 9198xxxxxxxx"),
) -> None:
    """Create or update a client's approval settings."""
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        c = s.scalar(select(Client).where(Client.slug == client))
        if c is None:
            c = Client(name=name or client, slug=client)
            s.add(c)
        if name:
            c.name = name
        if channel:
            if channel not in ("telegram", "whatsapp"):
                raise typer.BadParameter("channel must be telegram or whatsapp")
            c.approval_channel = channel
        if contact:
            c.contact_name = contact
        if whatsapp_number:
            digits = "".join(ch for ch in whatsapp_number if ch.isdigit())
            if len(digits) < 11:
                raise typer.BadParameter("Use country code, e.g. 91 followed by the number")
            c.whatsapp_number = digits
        s.flush()
        typer.echo(f"{c.slug}: channel={c.approval_channel or 'telegram'} "
                   f"telegram={'linked' if c.telegram_chat_id else 'not linked'} "
                   f"whatsapp={'set' if c.whatsapp_number else 'not set'}")


@app.command("link-client")
def link_client(client: str = typer.Option(..., help="Client slug")) -> None:
    """Print the Telegram link the approver taps once to connect their chat."""
    from mintflow.approvals import ensure_link_code
    from mintflow.channels.telegram import TelegramChannel

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        c = s.scalar(select(Client).where(Client.slug == client))
        if c is None:
            raise typer.BadParameter(f"No client {client}")
        code = ensure_link_code(c)
    bot = TelegramChannel(settings.telegram_bot_token or "").bot_username()
    typer.echo(f"Send this to the approver (opens the bot and links their chat):\n"
               f"https://t.me/{bot}?start={code}")


@app.command("send-review")
def send_review(
    reel: int = typer.Option(..., help="Reel id"),
    actor: str = typer.Option("editor", help="Who is sending"),
    force: bool = typer.Option(False, help="Send even if a brand check fails (logged)"),
) -> None:
    """Send a drafted reel's options to the client for approval."""
    from mintflow.approvals import get_channel
    from mintflow.approvals import send_for_review as do_send
    from mintflow.models import Reel

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        r = s.get(Reel, reel)
        if r is None:
            raise typer.BadParameter(f"No reel {reel}")
        ch = get_channel(settings, r.shoot.client.approval_channel)
        try:
            n = do_send(s, r, ch, actor, force=force)
        except ValueError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(1) from e
    typer.echo(f"Sent {n} options for reel {reel}")


@app.command()
def worker() -> None:
    """Run the approval bot: Telegram updates + reminders. Ctrl+C to stop."""
    from mintflow.worker import run as run_worker

    engine = make_engine()
    migrate(engine)
    run_worker(engine, get_settings())


@app.command()
def metrics() -> None:
    """Approval turnaround and revision rounds per reel."""
    from mintflow.approvals import reel_metrics

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        rows = reel_metrics(s)
    typer.echo(f"{'reel':>5}  {'state':<18}{'approval h':>11}{'rounds':>8}  title")
    for m in rows:
        h = f"{m.approval_hours:.1f}" if m.approval_hours is not None else "-"
        typer.echo(f"{m.reel_id:>5}  {m.state:<18}{h:>11}{m.revision_rounds:>8}  {m.title}")


def _client(s, slug: str) -> Client:
    c = s.scalar(select(Client).where(Client.slug == slug))
    if c is None:
        raise typer.BadParameter(f"No client {slug}")
    return c


@app.command("brand-set")
def brand_set(
    client: str = typer.Option(..., help="Client slug"),
    file: Path = typer.Option(..., exists=True, dir_okay=False,
                              help="Brand kit JSON (see eval/brand_kit.example.json)"),
) -> None:
    """Store a client's brand kit. Every new draft is checked against it."""
    import json

    from mintflow.brand import BrandKit, save_kit

    kit = BrandKit.model_validate(json.loads(file.read_text(encoding="utf-8")))
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        save_kit(s, _client(s, client), kit)
    typer.echo(f"Brand kit saved for {client}: {len(kit.words_avoid)} words to avoid, "
               f"{len(kit.prices)} prices, {len(kit.offer_codes)} offer codes, "
               f"{len(kit.music_licensed)} licensed tracks")


@app.command("brand-check")
def brand_check(reel: int = typer.Option(..., help="Reel id")) -> None:
    """Re-run brand checks on a reel's latest drafts (after editing the brand kit)."""
    from mintflow.approvals import latest_drafts
    from mintflow.brand import check_plan, get_kit
    from mintflow.editplan import EditPlan
    from mintflow.models import EditPlanRecord, Reel

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        r = s.get(Reel, reel)
        if r is None:
            raise typer.BadParameter(f"No reel {reel}")
        kit = get_kit(s, r.shoot.client)
        for d in latest_drafts(s, r):
            rec = s.get(EditPlanRecord, d.plan_id)
            checks = check_plan(EditPlan.model_validate(rec.plan), kit, settings.fonts_dir)
            rec.checks = [c.model_dump() for c in checks]
            typer.echo(f"{d.variant}: " + ("ok" if not checks else ""))
            for c in checks:
                typer.echo(f"   {'BLOCK' if c.level == 'error' else 'warn '} {c.message}")


@app.command("contract-set")
def contract_set(
    client: str = typer.Option(..., help="Client slug"),
    name: str = typer.Option("Monthly", help="Plan name shown in quotes"),
    reels: int = typer.Option(..., help="Reels per month"),
    rounds: int = typer.Option(2, help="Revision rounds included per reel"),
    extra_round: float = typer.Option(..., help="Price of one extra revision round"),
    extra_reel: float = typer.Option(..., help="Price of one extra reel"),
) -> None:
    """Set a client's active contract (older ones are kept, inactive)."""
    from mintflow.models import Contract

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        c = _client(s, client)
        for old in s.scalars(select(Contract).where(Contract.client_id == c.id)):
            old.active = False
        s.add(Contract(client_id=c.id, name=name, reels_per_month=reels,
                       included_rounds=rounds, extra_round_price=extra_round,
                       extra_reel_price=extra_reel))
    typer.echo(f"{client}: {name}, {reels} reels/month, {rounds} rounds each, "
               f"extra round {extra_round:g}, extra reel {extra_reel:g}")


@app.command()
def quotes(client: str | None = typer.Option(None, help="Client slug")) -> None:
    """List drafted and sent quotes."""
    from mintflow.models import Quote

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        q = select(Quote).order_by(Quote.id)
        if client:
            q = q.where(Quote.client_id == _client(s, client).id)
        for qt in s.scalars(q):
            typer.echo(f"#{qt.id} {qt.status:<9} {qt.kind:<12} {qt.amount:>8,.0f} "
                       f"{qt.currency}  {qt.client.slug} reel {qt.reel_id}\n    {qt.text}")


@app.command("quote-send")
def quote_send(quote: int = typer.Option(..., help="Quote id")) -> None:
    """Send a drafted quote to the client on their approval channel."""
    from mintflow.approvals import client_chat_id, get_channel, log
    from mintflow.models import Quote

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        qt = s.get(Quote, quote)
        if qt is None or qt.status != "draft":
            raise typer.BadParameter("Only draft quotes can be sent")
        chat = client_chat_id(qt.client)
        if not chat:
            raise typer.BadParameter("Client has no linked chat")
        ch = get_channel(settings, qt.client.approval_channel)
        mid = ch.send_text(chat, qt.text)
        qt.status = "sent"
        log(s, ch.name, "out", "quote", qt.client, None, {"quote_id": qt.id, "message_id": mid})
    typer.echo(f"Quote #{quote} sent")


@app.command("quote-decide")
def quote_decide(
    quote: int = typer.Option(..., help="Quote id"),
    accepted: bool = typer.Option(..., "--accepted/--declined"),
) -> None:
    """Record the client's answer to a quote."""
    from mintflow.meter import decide_quote
    from mintflow.models import Quote

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        qt = s.get(Quote, quote)
        if qt is None:
            raise typer.BadParameter(f"No quote {quote}")
        decide_quote(qt, accepted)
        typer.echo(f"Quote #{quote} {qt.status}")


@app.command()
def usage(
    client: str = typer.Option(..., help="Client slug"),
    month: str | None = typer.Option(None, help="YYYY-MM, default this month"),
) -> None:
    """Reels and revision rounds this month against the client's contract."""

    from mintflow.meter import month_usage

    y, m = (int(x) for x in month.split("-")) if month else (today_ist().year,
                                                            today_ist().month)
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        u = month_usage(s, _client(s, client), y, m)
    allowed = u["reels_allowed"] if u["reels_allowed"] is not None else "no contract"
    typer.echo(f"{client} {y}-{m:02d}: reels {u['reels']} / {allowed}")
    typer.echo(f"  rounds: {u['rounds']}")
    typer.echo(f"  quotes: {u['quotes']}  accepted value {u['accepted_value']:,.0f}")


def _when(at: str | None):
    from datetime import UTC, datetime, timedelta, timezone

    if not at:
        return datetime.now(UTC)
    dt = datetime.fromisoformat(at)
    # IST has no daylight saving; a fixed offset avoids needing tzdata on Windows
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))


@app.command("ig-connect")
def ig_connect(
    client: str = typer.Option(..., help="Client slug"),
    user_id: str = typer.Option(..., help="Instagram professional account id"),
    check: bool = typer.Option(True, help="Call the API to confirm the token works"),
) -> None:
    """Link a client's Instagram account (token goes in .env: MINTFLOW_INSTAGRAM_TOKENS)."""
    from mintflow.publish.instagram import InstagramClient, InstagramError

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    username = None
    if check:
        try:
            ig = InstagramClient(settings.instagram_tokens.get(client, ""), user_id,
                                 settings.instagram_login, settings.instagram_graph_version)
            acc = ig.account()
            username = acc.get("username")
            quota = ig.publishing_quota()
            typer.echo(f"Token OK for @{username}; publishing quota {quota}")
        except InstagramError as e:
            typer.echo(f"Not linked: {e}", err=True)
            raise typer.Exit(1) from e
    with session_scope(engine) as s:
        c = _client(s, client)
        c.instagram_user_id, c.instagram_username = user_id, username or c.instagram_username
    typer.echo(f"{client}: Instagram account {user_id} saved")


@app.command()
def schedule(
    reel: int = typer.Option(..., help="Approved reel id"),
    caption: str = typer.Option(..., help="Post text (offer line, footer and hashtags are added)"),
    at: str | None = typer.Option(None, help="When, e.g. 2026-12-12T18:30 (IST). Default: "
                                             "the campaign slot's time, else now"),
    manual: bool = typer.Option(False, help="A person posts it (no API)"),
    no_feed: bool = typer.Option(False, help="Reels tab only, not the main grid"),
) -> None:
    """Schedule the client's approved option for Instagram."""
    from mintflow.models import Reel
    from mintflow.publish.scheduler import approved_video
    from mintflow.publish.scheduler import schedule as do_schedule

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        r = s.get(Reel, reel)
        if r is None:
            raise typer.BadParameter(f"No reel {reel}")
        when = _when(at)
        if at is None:
            from mintflow.models import CampaignSlot

            planned = s.scalar(select(CampaignSlot).where(CampaignSlot.reel_id == r.id))
            if planned is not None:
                when = planned.post_at  # the campaign calendar's time
        try:
            post = do_schedule(s, r, when, caption, settings, "editor", not no_feed, manual)
        except ValueError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(1) from e
        _, video = approved_video(s, r)
        ist = post.scheduled_at + timedelta(hours=5, minutes=30)
        typer.echo(f"Post {post.id} ({post.mode}) for {ist:%d %b %H:%M} IST\n"
                   f"--- caption ---\n{post.caption}\n---------------")
        if post.mode == "manual":
            typer.echo(f"Post this file yourself, then run mintflow post-done --post {post.id} "
                       f"--link <url>:\n  {video}")


@app.command()
def posts(status: str | None = typer.Option(None, help="Filter by status")) -> None:
    """List scheduled and published posts."""
    from mintflow.models import Post

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        q = select(Post).order_by(Post.scheduled_at)
        if status:
            q = q.where(Post.status == status)
        for p in s.scalars(q):
            ins = ""
            if p.insights:
                ins = "  " + " ".join(f"{k}={v}" for k, v in p.insights.items())
            ist = p.scheduled_at + timedelta(hours=5, minutes=30)
            typer.echo(f"#{p.id} {p.status:<10} {p.mode:<6} {ist:%d %b %H:%M} IST "
                       f"{p.client.slug} reel {p.reel_id} {p.permalink or p.error or ''}{ins}")


@app.command("publish-now")
def publish_now() -> None:
    """Publish every API post that is due (the worker does this every minute)."""
    from mintflow.publish.scheduler import publish_due

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        done = publish_due(s, settings)
        for p in done:
            typer.echo(f"#{p.id} {p.status} {p.permalink or p.error or ''}")
    if not done:
        typer.echo("Nothing due")


@app.command("post-done")
def post_done(
    post: int = typer.Option(..., help="Post id"),
    link: str = typer.Option(..., help="Instagram link of the published reel"),
) -> None:
    """Record a manually posted reel."""
    from mintflow.models import Post
    from mintflow.publish.scheduler import mark_published

    if not link.startswith("https://www.instagram.com/"):
        raise typer.BadParameter("Use the https://www.instagram.com/... link")
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        p = s.get(Post, post)
        if p is None or p.status not in ("scheduled", "failed"):
            raise typer.BadParameter("Only scheduled or failed posts can be marked done")
        mark_published(s, p, "editor", link)
    typer.echo(f"Post {post} marked published")


@app.command("post-cancel")
def post_cancel(post: int = typer.Option(..., help="Post id")) -> None:
    """Cancel a scheduled post; the reel goes back to approved."""
    from mintflow.models import Post
    from mintflow.publish.scheduler import cancel

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        p = s.get(Post, post)
        if p is None:
            raise typer.BadParameter(f"No post {post}")
        try:
            cancel(s, p, "editor")
        except ValueError as e:
            raise typer.BadParameter(str(e)) from e
    typer.echo(f"Post {post} cancelled")


@app.command("redeem-pin")
def redeem_pin(
    client: str = typer.Option(..., help="Client slug"),
    pin: str = typer.Option(..., prompt=True, hide_input=True, confirmation_prompt=True,
                            help="4-8 digit PIN for counter staff"),
) -> None:
    """Set the PIN counter staff use on the redeem page (only a hash is stored)."""
    from mintflow.footfall import hash_pin

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        _client(s, client).redeem_pin_hash = hash_pin(pin)
    typer.echo(f"PIN set. Staff page: {settings.public_base_url}/redeem/{client}")


@app.command("proof-kit")
def proof_kit(
    reel: int | None = typer.Option(None, help="Reel id (uses its code)"),
    client: str | None = typer.Option(None, help="Client slug, for a code not tied to a reel"),
    offer: str | None = typer.Option(None, help="Offer from the brand kit, e.g. BREW10"),
    label: str | None = typer.Option(None, help="Where a non-reel code is used, e.g. table tent"),
) -> None:
    """Make the tracking pieces for a reel: its code, WhatsApp/Maps short links and QR codes."""
    from mintflow.brand import get_kit
    from mintflow.footfall import issue_code, make_link, qr_png, whatsapp_target
    from mintflow.models import OfferCode, Reel

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        if reel is not None:
            r = s.get(Reel, reel)
            if r is None:
                raise typer.BadParameter(f"No reel {reel}")
            c = r.shoot.client
            oc = s.scalar(select(OfferCode).where(OfferCode.reel_id == r.id))
            kit = get_kit(s, c)
            if oc is None:
                base = offer or (kit.offer_codes[0] if kit and kit.offer_codes else None)
                if not base:
                    raise typer.BadParameter("No offer: pass --offer or add one to the brand kit")
                oc = issue_code(s, c, base, r)
        else:
            if not (client and offer):
                raise typer.BadParameter("Pass --reel, or --client with --offer")
            c = _client(s, client)
            kit = get_kit(s, c)
            oc = issue_code(s, c, offer, label=label)
        out_dir = settings.storage_dir / f"client-{c.id}" / "proof"
        typer.echo(f"Code: {oc.code}" + (f"  (reel {oc.reel_id})" if oc.reel_id else ""))
        targets = []
        if kit and kit.whatsapp_business:
            targets.append(("whatsapp", whatsapp_target(
                kit.whatsapp_business, f"Hi {c.name}! I saw your reel. My code: {oc.code}")))
        if kit and kit.maps_url:
            targets.append(("maps", kit.maps_url))
        if not targets:
            typer.echo("Add whatsapp_business and/or maps_url to the brand kit for links.")
        for kind, target in targets:
            link = make_link(s, c, kind, target, oc)
            url = f"{settings.public_base_url.rstrip('/')}/r/{link.slug}"
            png = qr_png(url, out_dir / f"{oc.code}_{kind}.png")
            typer.echo(f"  {kind:<8} {url}\n           QR: {png}")
    if settings.public_base_url.startswith("http://127.0.0.1"):
        typer.echo("Note: links point at this PC. Set MINTFLOW_PUBLIC_BASE_URL to the public "
                   "address before printing QR codes.")


@app.command("redeem")
def redeem_cmd(
    client: str = typer.Option(..., help="Client slug"),
    code: str = typer.Option(..., help="Code the customer showed"),
    bill: float | None = typer.Option(None, help="Bill amount"),
    people: int | None = typer.Option(None, help="Party size"),
) -> None:
    """Log a redemption by hand (staff normally use the redeem page)."""
    from mintflow.footfall import redeem

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        res = redeem(s, _client(s, client), code, "editor:cli", "cli", bill, people)
    typer.echo(res.message)
    if not res.ok:
        raise typer.Exit(1)


@app.command()
def report(
    client: str = typer.Option(..., help="Client slug"),
    month: str | None = typer.Option(None, help="YYYY-MM, default this month"),
) -> None:
    """Monthly proof: visits and clicks per reel next to Instagram reach."""

    from mintflow.footfall import client_report

    y, m = (int(x) for x in month.split("-")) if month else (today_ist().year,
                                                            today_ist().month)
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        rep = client_report(s, _client(s, client), y, m)
    typer.echo(f"{rep.client} {y}-{m:02d}: {rep.visits} visits, {rep.clicks} clicks, "
               f"bills {rep.bill_total:,.0f}")
    typer.echo(f"{'code':<14}{'reach':>7}{'clicks':>8}{'visits':>8}{'per 1k':>8}  reel")
    for r in rep.rows:
        per = r.visits_per_1k_reach
        typer.echo(f"{r.code:<14}{r.reach if r.reach is not None else '-':>7}{r.clicks:>8}"
                   f"{r.visits:>8}{per if per is not None else '-':>8}  {r.title}")


@app.command()
def onboard(
    client: str = typer.Option(..., help="Short id, e.g. brew-chembur"),
    name: str = typer.Option(..., help="Business name"),
    contact: str | None = typer.Option(None, help="Approver's name"),
    area: str | None = typer.Option(None, help="Area, e.g. Chembur"),
    kit: Path | None = typer.Option(None, exists=True, dir_okay=False, help="Brand kit JSON"),
    reels: int | None = typer.Option(None, help="Contract: reels per month"),
    rounds: int = typer.Option(2, help="Contract: revision rounds per reel"),
    extra_round: float | None = typer.Option(None, help="Contract: price per extra round"),
    extra_reel: float | None = typer.Option(None, help="Contract: price per extra reel"),
) -> None:
    """Set up a pilot cafe in one go, then print what is still missing."""
    import json

    from mintflow.brand import BrandKit, get_kit, save_kit
    from mintflow.models import Contract
    from mintflow.pilot import CONSENT_KINDS, has_consent

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        c = s.scalar(select(Client).where(Client.slug == client))
        if c is None:
            c = Client(name=name, slug=client)
            s.add(c)
        c.name, c.contact_name = name, contact or c.contact_name
        c.area = area or c.area
        s.flush()
        if kit:
            save_kit(s, c, BrandKit.model_validate(json.loads(kit.read_text(encoding="utf-8"))))
        if reels and extra_round is not None and extra_reel is not None:
            for old in s.scalars(select(Contract).where(Contract.client_id == c.id)):
                old.active = False
            s.add(Contract(client_id=c.id, name="Pilot", reels_per_month=reels,
                           included_rounds=rounds, extra_round_price=extra_round,
                           extra_reel_price=extra_reel))
        s.flush()
        bk = get_kit(s, c)
        todo = []
        if bk is None:
            todo.append(f"brand kit: mintflow brand-set --client {client} --file kit.json")
        elif not bk.offer_codes:
            todo.append("brand kit has no offer_codes (needed for footfall codes)")
        if not s.scalar(select(Contract).where(Contract.client_id == c.id,
                                               Contract.active.is_(True))):
            todo.append("contract: pass --reels --extra-round --extra-reel")
        for kind in CONSENT_KINDS[:2]:
            if not has_consent(s, c, kind):
                todo.append(f"{kind} consent: mintflow consent-add --client {client} "
                            f"--kind {kind} --by \"Name, Owner\" --document signed.pdf")
        if not (c.telegram_chat_id or c.whatsapp_number):
            todo.append(f"approval chat: mintflow link-client --client {client}")
        if not c.redeem_pin_hash:
            todo.append(f"staff PIN: mintflow redeem-pin --client {client}")
        if not c.instagram_user_id:
            todo.append("Instagram (optional until app review): mintflow ig-connect ...")
    typer.echo(f"{name} ({client}) saved.")
    typer.echo("Still to do:\n  - " + "\n  - ".join(todo) if todo else "Ready for the pilot.")


@app.command("consent-add")
def consent_add(
    client: str = typer.Option(..., help="Client slug"),
    kind: str = typer.Option(..., help="footage | results | people"),
    by: str = typer.Option(..., help="Who signed, e.g. 'Asha Rao, Owner'"),
    document: Path | None = typer.Option(None, exists=True, dir_okay=False,
                                         help="Signed form (copied into storage)"),
    notes: str | None = typer.Option(None),
) -> None:
    """Record written consent. Posting needs footage consent; shared reports need results."""
    import shutil

    from mintflow.models import Consent
    from mintflow.pilot import CONSENT_KINDS

    if kind not in CONSENT_KINDS:
        raise typer.BadParameter(f"kind must be one of {', '.join(CONSENT_KINDS)}")
    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        c = _client(s, client)
        doc = None
        if document:
            dst = settings.storage_dir / f"client-{c.id}" / "consent" / document.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(document, dst)
            doc = str(dst)
        s.add(Consent(client_id=c.id, kind=kind, granted_by=by, document=doc, notes=notes))
    typer.echo(f"{kind} consent recorded for {client}" + ("" if doc else
               " (no signed document attached: add one before the pilot report is shared)"))


@app.command("consent-revoke")
def consent_revoke(client: str = typer.Option(...), kind: str = typer.Option(...)) -> None:
    """Withdraw consent (kept for the record, marked revoked)."""
    from datetime import UTC, datetime

    from mintflow.models import Consent

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        c = _client(s, client)
        rows = s.scalars(select(Consent).where(Consent.client_id == c.id, Consent.kind == kind,
                                               Consent.revoked_at.is_(None))).all()
        for r in rows:
            r.revoked_at = datetime.now(UTC)
    typer.echo(f"Revoked {len(rows)} {kind} consent(s) for {client}")


@app.command("log-time")
def log_time(
    reel: int = typer.Option(..., help="Reel id"),
    minutes: float = typer.Option(..., min=1, max=24 * 60),
    activity: str = typer.Option("edit", help="shoot | edit | review | revision | admin"),
    who: str = typer.Option("editor"),
    note: str | None = typer.Option(None),
) -> None:
    """Log time spent on a reel (the 'hours per reel' pilot number)."""
    from mintflow.models import Reel, WorkLog

    if activity not in ("shoot", "edit", "review", "revision", "admin"):
        raise typer.BadParameter("activity must be shoot, edit, review, revision or admin")
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        if s.get(Reel, reel) is None:
            raise typer.BadParameter(f"No reel {reel}")
        s.add(WorkLog(reel_id=reel, actor=who, activity=activity, minutes=minutes, note=note))
    typer.echo(f"Logged {minutes:g} min {activity} on reel {reel}")


@app.command("pilot-report")
def pilot_report_cmd(
    baseline: Path = typer.Option(Path("eval/baseline.csv"), help="Manual-process numbers"),
    share: bool = typer.Option(False, help="Only clients with results consent"),
    out: Path | None = typer.Option(None, help="Write Markdown here"),
) -> None:
    """Baseline vs MintFlow: hours, approval turnaround, revision rounds, visits."""
    from mintflow.pilot import pilot_report, to_markdown

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        md = to_markdown(pilot_report(s, baseline, share))
    if out:
        out.write_text(md, encoding="utf-8")
        typer.echo(f"Written {out}")
    typer.echo(md)


@app.command()
def backup(keep: int = typer.Option(14, help="How many backups to keep")) -> None:
    """Copy the database safely while the app runs (SQLite). Footage is not copied."""
    import sqlite3
    from contextlib import closing
    from datetime import datetime

    settings = get_settings()
    url = settings.database_url
    if not url.startswith("sqlite:///"):
        raise typer.BadParameter("For Postgres use pg_dump")
    src = Path(url.removeprefix("sqlite:///"))
    dst_dir = src.parent / "backups"
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / f"mintflow-{datetime.now():%Y%m%d-%H%M%S}.db"
    # sqlite3's own "with" only commits; closing() releases the files (matters on Windows)
    with closing(sqlite3.connect(src)) as a, closing(sqlite3.connect(dst)) as b:
        a.backup(b)
    old = sorted(dst_dir.glob("mintflow-*.db"))[:-keep]
    for f in old:
        f.unlink()
    typer.echo(f"Backup: {dst} ({dst.stat().st_size / 1e6:.1f} MB); removed {len(old)} old")


@app.command("brief")
def brief_cmd(
    client: str = typer.Option(..., help="Client slug"),
    menu: Path = typer.Option(..., exists=True, dir_okay=False,
                              help="Menu JSON (see eval/menu.example.json)"),
    date_: str = typer.Option(..., "--date", help="Shoot date, YYYY-MM-DD"),
    start: str = typer.Option("09:00", help="Start time, HH:MM"),
    reels: int = typer.Option(6, min=1, max=12, help="Reels to plan from this visit"),
    opening: str | None = typer.Option(None, help="Opening date, YYYY-MM-DD, if not open yet"),
    people: bool = typer.Option(False, help="Staff/customers may appear (releases signed)"),
    out: Path | None = typer.Option(None, help="Write the brief as Markdown here"),
) -> None:
    """Plan a shoot: reel ideas, shot list and a timed schedule, ranked by past visits."""
    import json
    from datetime import date

    from mintflow.brand import get_kit
    from mintflow.brief import (
        BriefRequest,
        Menu,
        idea_performance,
        make_brief,
        rewrite_hooks,
        to_markdown,
    )
    from mintflow.models import ShootBrief

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    m = Menu.model_validate(json.loads(menu.read_text(encoding="utf-8")))
    with session_scope(engine) as s:
        c = _client(s, client)
        req = BriefRequest(cafe=c.name, area=c.area, shoot_date=date.fromisoformat(date_),
                           start=start, reels=reels, people_consent=people,
                           opening_date=date.fromisoformat(opening) if opening else None)
        b = make_brief(req, m, get_kit(s, c), idea_performance(s, c.id), idea_performance(s))
        if settings.ollama_model:
            b = rewrite_hooks(b, settings.ollama_url, settings.ollama_model)
        row = ShootBrief(client_id=c.id, shoot_date=date_, data=b.model_dump(mode="json"),
                         author=b.author)
        s.add(row)
        s.flush()
        brief_id = row.id
    md = to_markdown(b)
    if out:
        out.write_text(md, encoding="utf-8")
    typer.echo(md)
    typer.echo(f"Brief {brief_id} saved. Printable: http://127.0.0.1:8000/briefs/{brief_id}\n"
               f"After the shoot: mintflow ingest <folder> --client {client} --label ... "
               f"--brief {brief_id}; draft each reel with --idea <key>.")


@app.command("opening-plan")
def opening_plan(
    client: str = typer.Option(..., help="Client slug"),
    opening: str = typer.Option(..., help="Opening day, YYYY-MM-DD"),
    menu: Path = typer.Option(..., exists=True, dir_okay=False, help="Menu JSON"),
    people: bool = typer.Option(False, help="Releases signed: people may appear on camera"),
    today: str | None = typer.Option(None, help="Plan as if today were YYYY-MM-DD"),
) -> None:
    """Opening day in a box: posts from teasers to week one, the shoots, and their briefs."""
    import json
    from datetime import date

    from mintflow.brand import get_kit
    from mintflow.brief import Menu, idea_performance
    from mintflow.campaign import create_opening_campaign

    engine = make_engine()
    migrate(engine)
    m = Menu.model_validate(json.loads(menu.read_text(encoding="utf-8")))
    with session_scope(engine) as s:
        c = _client(s, client)
        camp, notes = create_opening_campaign(
            s, c, date.fromisoformat(opening),
            date.fromisoformat(today) if today else today_ist(), m, get_kit(s, c), people,
            idea_performance(s, c.id), idea_performance(s))
        camp_id = camp.id
    for n in notes:
        typer.echo(f"note: {n}")
    _show_campaign(camp_id)


def _show_campaign(camp_id: int) -> None:
    from mintflow.campaign import at_risk, slot_status
    from mintflow.models import Campaign

    engine = make_engine()
    with session_scope(engine) as s:
        camp = s.get(Campaign, camp_id)
        if camp is None:
            raise typer.BadParameter(f"No campaign {camp_id}")
        typer.echo(f"Campaign {camp.id}: {camp.name} [{camp.status}]")
        for sl in camp.slots:
            ist = sl.post_at + timedelta(hours=5, minutes=30)
            risk = at_risk(sl)
            extra = f"brief {sl.brief_id}" if sl.kind == "shoot" else (
                f"reel {sl.reel_id}" if sl.reel_id else f"idea {sl.idea}")
            typer.echo(f"  #{sl.id:<4}{ist:%a %d %b %H:%M}  {sl.kind:<5} {sl.phase:<6} "
                       f"{slot_status(sl):<12} {sl.title}  ({extra})"
                       + (f"  !! {risk}" if risk else ""))
    typer.echo(f"Page: http://127.0.0.1:8000/campaigns/{camp_id} · calendar file: "
               f"mintflow campaign-ics --campaign {camp_id}")


@app.command()
def campaign(campaign_id: int = typer.Option(..., "--campaign", help="Campaign id")) -> None:
    """Show a campaign calendar with live status and risks."""
    _show_campaign(campaign_id)


@app.command("campaign-approve")
def campaign_approve(
    campaign_id: int = typer.Option(..., "--campaign"),
    by: str = typer.Option(..., help="Who approved the plan, e.g. 'Asha, Owner'"),
) -> None:
    """Record that the client approved the calendar."""
    from mintflow.models import Campaign

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        camp = s.get(Campaign, campaign_id)
        if camp is None:
            raise typer.BadParameter(f"No campaign {campaign_id}")
        camp.status, camp.approved_by = "approved", by
    typer.echo(f"Campaign {campaign_id} approved by {by}")


@app.command("slot-skip")
def slot_skip(slot: int = typer.Option(...), undo: bool = typer.Option(False)) -> None:
    """Drop (or restore) a planned post or shoot."""
    from mintflow.models import CampaignSlot

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        sl = s.get(CampaignSlot, slot)
        if sl is None:
            raise typer.BadParameter(f"No slot {slot}")
        sl.skipped = not undo
    typer.echo(f"Slot {slot} {'restored' if undo else 'skipped'}")


@app.command("campaign-ics")
def campaign_ics(
    campaign_id: int = typer.Option(..., "--campaign"),
    out: Path = typer.Option(Path("campaign.ics"), help="Calendar file to write"),
) -> None:
    """Export shoots and posts as a calendar file (Google Calendar, Outlook, phone)."""
    from mintflow.campaign import to_ics
    from mintflow.models import Campaign

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        camp = s.get(Campaign, campaign_id)
        if camp is None:
            raise typer.BadParameter(f"No campaign {campaign_id}")
        out.write_text(to_ics(camp), encoding="utf-8", newline="")
    typer.echo(f"Written {out}: import it into the team calendar")


@app.command()
def preflight(reel: int = typer.Option(..., help="Reel id")) -> None:
    """Score a reel's variants (first seconds, pacing, words, offer) and explain each."""
    from mintflow.approvals import latest_drafts
    from mintflow.models import EditPlanRecord, Reel
    from mintflow.preflight import pick, score_plan, train, training_rows

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        r = s.get(Reel, reel)
        if r is None:
            raise typer.BadParameter(f"No reel {reel}")
        model = train(training_rows(s))
        scores = {d.variant: score_plan(s, s.get(EditPlanRecord, d.plan_id), model)
                  for d in latest_drafts(s, r)}
        best = pick(scores)
        typer.echo(model.note)
        for v, sc in scores.items():
            mark = "  <- pick" if v == best else ""
            ms = f", model {sc.model_score:.1f}" if sc.model_score is not None else ""
            typer.echo(f"{v}: rules {sc.rules_score:.0f}/100{ms}{mark}")
            for x in sc.reasons:
                typer.echo(f"     {x['points']:+d}  {x['why']}")
        if best is None:
            typer.echo("No clear pick: the variants score the same")


@app.command("preflight-model")
def preflight_model() -> None:
    """How much the score has learned from published reels, and whether it is trusted."""
    from mintflow.preflight import FEATURES, train, training_rows

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        m = train(training_rows(s))
    typer.echo(m.note)
    if m.trusted and m.w is not None:
        typer.echo("Strongest signals (standardised weights):")
        for k, w in sorted(zip(FEATURES, m.w, strict=True), key=lambda t: -abs(t[1]))[:5]:
            typer.echo(f"  {k:<18}{w:+.2f}")


if __name__ == "__main__":
    app()
