"""Stage 7: client approval loop, channel-agnostic.

Every inbound and outbound message is logged; every state change goes through the reel
state machine, so turnaround and revision counts come straight from the database.
"""

import secrets
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mintflow.brand import blocking
from mintflow.channels.base import Channel, ChannelError, DraftRef, InboundEvent
from mintflow.config import Settings
from mintflow.feedback import parse_feedback
from mintflow.lifecycle import ReelState
from mintflow.meter import classify
from mintflow.models import (
    Client,
    Draft,
    EditPlanRecord,
    Message,
    Reel,
    ReelEvent,
    RevisionRequest,
)
from mintflow.timeutil import IST_OFFSET

TranscriberFactory = Callable[[], object]  # returns object with .transcribe(Path)


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def get_channel(settings: Settings, name: str) -> Channel:
    if name == "telegram":
        from mintflow.channels.telegram import TelegramChannel

        return TelegramChannel(settings.telegram_bot_token or "")
    if name == "whatsapp":
        from mintflow.channels.whatsapp import WhatsAppChannel

        return WhatsAppChannel(settings.whatsapp_token or "",
                               settings.whatsapp_phone_number_id or "")
    raise ValueError(f"Unknown channel {name}")


def ensure_link_code(client: Client) -> str:
    if not client.link_code:
        client.link_code = f"{client.slug[:12]}-{secrets.token_urlsafe(6)}"
    return client.link_code


def client_chat_id(client: Client) -> str | None:
    return client.telegram_chat_id if client.approval_channel == "telegram" \
        else client.whatsapp_number


def latest_drafts(session: Session, reel: Reel) -> list[DraftRef]:
    rows = session.execute(
        select(EditPlanRecord, Draft).join(Draft, Draft.edit_plan_id == EditPlanRecord.id)
        .where(EditPlanRecord.reel_id == reel.id)
        .order_by(EditPlanRecord.variant, EditPlanRecord.version.desc(), Draft.id.desc())
    ).all()
    seen: dict[str, DraftRef] = {}
    for plan, draft in rows:
        seen.setdefault(plan.variant, DraftRef(plan.id, plan.variant, plan.strategy,
                                               Path(draft.video_path)))
    return list(seen.values())


def log(session: Session, channel: str, direction: str, kind: str, client: Client | None,
        reel: Reel | None, body: dict | None = None, external_id: str | None = None) -> None:
    session.add(Message(client_id=client.id if client else None,
                        reel_id=reel.id if reel else None, channel=channel,
                        direction=direction, kind=kind, body=body or {},
                        external_id=external_id))


class BrandCheckFailed(ValueError):
    """A draft breaks the client's brand kit; fix it or send with force."""


def failing_checks(session: Session, reel: Reel) -> dict[str, list[str]]:
    out = {}
    for d in latest_drafts(session, reel):
        errs = blocking(session.get(EditPlanRecord, d.plan_id).checks)
        if errs:
            out[d.variant] = errs
    return out


def send_for_review(session: Session, reel: Reel, channel: Channel, actor: str,
                    force: bool = False) -> int:
    client = reel.shoot.client
    failing = failing_checks(session, reel)
    if failing and not force:
        lines = [f"{v}: {e}" for v, errs in failing.items() for e in errs]
        raise BrandCheckFailed("Brand check failed:\n  " + "\n  ".join(lines))
    chat = client_chat_id(client)
    if not chat:
        raise ValueError(f"{client.name} has no {client.approval_channel} contact linked yet")
    state = ReelState(reel.state)
    if state == ReelState.DRAFTED:
        reel.transition(ReelState.EDITOR_REVIEW, actor, "editor checked drafts")
    elif state != ReelState.EDITOR_REVIEW:
        raise ValueError(f"Reel is {state}; only drafted or editor-reviewed reels can be sent")
    drafts = latest_drafts(session, reel)
    if not drafts:
        raise ValueError("No rendered drafts to send")
    if failing:
        reel.events.append(ReelEvent(from_state=reel.state, to_state=reel.state, actor=actor,
                                     reason=f"sent despite brand check: {sorted(failing)}"))
    ids = channel.send_review(chat, reel.id, reel.title, drafts)
    reel.transition(ReelState.CLIENT_REVIEW, actor, f"sent {len(drafts)} options via "
                                                    f"{channel.name}")
    reel.client_sent_at, reel.reminders_sent, reel.call_requested = _now(), 0, False
    log(session, channel.name, "out", "review", client, reel,
        {"variants": [d.variant for d in drafts], "message_ids": ids})
    session.flush()
    return len(drafts)


def _client_for(session: Session, ev: InboundEvent) -> Client | None:
    col = Client.telegram_chat_id if ev.channel == "telegram" else Client.whatsapp_number
    return session.scalar(select(Client).where(col == ev.chat_id))


def _reel_for_feedback(session: Session, client: Client) -> Reel | None:
    from mintflow.models import Shoot

    for state in (ReelState.CHANGES_REQUESTED, ReelState.CLIENT_REVIEW):
        reel = session.scalar(select(Reel).join(Shoot).where(
            Shoot.client_id == client.id, Reel.state == state.value)
            .order_by(Reel.client_sent_at.desc().nulls_last(), Reel.id.desc()))
        if reel:
            return reel
    return None


def _open_request(session: Session, reel: Reel, source: str) -> RevisionRequest:
    req = session.scalar(select(RevisionRequest).where(
        RevisionRequest.reel_id == reel.id, RevisionRequest.status == "awaiting_input"))
    if req:
        return req
    rounds = session.scalar(select(func.count()).select_from(RevisionRequest).where(
        RevisionRequest.reel_id == reel.id)) or 0
    req = RevisionRequest(reel_id=reel.id, round=rounds + 1, source=source,
                          status="awaiting_input", tasks=[])
    session.add(req)
    session.flush()
    return req


def voice_to_text(channel: Channel, ev: InboundEvent, settings: Settings,
                  transcriber_factory: TranscriberFactory | None) -> tuple[str | None, Path]:
    folder = Path(settings.storage_dir) / "feedback"
    raw = channel.download_media(ev.media_ref or "", folder / f"{ev.channel}-{ev.external_id}.ogg")
    wav = raw.with_suffix(".wav")
    proc = subprocess.run([settings.ffmpeg, "-y", "-v", "error", "-i", str(raw), "-ac", "1",
                           "-ar", "16000", str(wav)], capture_output=True, text=True)
    if proc.returncode != 0 or transcriber_factory is None:
        return None, raw
    t = transcriber_factory().transcribe(wav)  # type: ignore[attr-defined]
    return t.text, raw


ACTION_LABELS = {
    "remove_shot": "Remove shot", "replace_shot": "Replace shot", "trim": "Trim",
    "reorder": "Reorder", "change_caption": "Fix caption", "change_music": "Change music",
    "change_text": "Change text/price", "colour": "Improve look/colour",
    "speed": "Change speed", "other": "Note",
}


def summarise_tasks(tasks: list[dict]) -> str:
    lines = []
    for i, t in enumerate(tasks, 1):
        at = f" at {int(t['at_s']) // 60}:{int(t['at_s']) % 60:02d}" \
            if t.get("at_s") is not None else ""
        label = ACTION_LABELS.get(t["action"], t["action"])
        lines.append(f"{i}. {label}{at} (“{t['detail']}”)")
    return "\n".join(lines)


@dataclass
class HandleResult:
    reply: str | None
    reel_id: int | None = None


def handle_event(session: Session, ev: InboundEvent, channel: Channel, settings: Settings,
                 transcriber_factory: TranscriberFactory | None = None) -> HandleResult:
    agency = settings.agency_name
    if ev.external_id and session.scalar(select(Message.id).where(
            Message.channel == ev.channel, Message.direction == "in",
            Message.external_id == ev.external_id).limit(1)):
        return HandleResult(None)  # redelivered (webhook retry or worker restart): done already
    if ev.kind == "link":
        client = session.scalar(select(Client).where(Client.link_code == (ev.text or "")))
        log(session, ev.channel, "in", "link", client, None, {"code_ok": bool(client)},
            ev.external_id)
        if not client:
            return HandleResult(f"Hi! This is {agency}'s review bot. Please use the link "
                                f"{agency} sent you to connect.")
        if ev.channel == "telegram":
            client.telegram_chat_id = ev.chat_id
        else:
            client.whatsapp_number = ev.chat_id
        client.contact_name = client.contact_name or ev.sender_name
        return HandleResult(f"Connected to {client.name}. Drafts will arrive here for your "
                            "approval.")

    client = _client_for(session, ev)
    if client is None:
        log(session, ev.channel, "in", ev.kind, None, None, {"chat": ev.chat_id},
            ev.external_id)
        return HandleResult(f"This chat isn't connected yet. Please use the link {agency} "
                            "sent you.")

    reel = session.get(Reel, ev.reel_id) if ev.reel_id else _reel_for_feedback(session, client)
    if reel is not None and reel.shoot.client_id != client.id:
        reel = None  # never act on another client's reel
    log(session, ev.channel, "in", ev.kind, client, reel,
        {"text": ev.text, "plan_id": ev.plan_id}, ev.external_id)
    if reel is None:
        return HandleResult("Thanks! There's nothing waiting for your review right now.")
    who = f"client:{client.slug}"

    if ev.kind == "approve":
        plan = session.get(EditPlanRecord, ev.plan_id) if ev.plan_id else None
        if reel.state == ReelState.APPROVED.value:
            return HandleResult("Already approved, thank you!", reel.id)
        if plan is None or plan.reel_id != reel.id or reel.state != ReelState.CLIENT_REVIEW.value:
            return HandleResult("That option is no longer open for approval.", reel.id)
        reel.approved_plan_id = plan.id
        reel.transition(ReelState.APPROVED, who, f"approved option {plan.variant}")
        return HandleResult(f"Approved option {plan.variant}. We'll schedule it. 🙏", reel.id)

    if ev.kind == "call":
        reel.call_requested = True
        return HandleResult(f"Sure, someone from {agency} will call you shortly.", reel.id)

    if ev.kind == "change":
        if reel.state == ReelState.CLIENT_REVIEW.value:
            reel.transition(ReelState.CHANGES_REQUESTED, who, "client asked for changes")
        elif reel.state != ReelState.CHANGES_REQUESTED.value:
            return HandleResult("This reel is no longer open for changes.", reel.id)
        _open_request(session, reel, "button")
        return HandleResult("What should we change? Send a text or a voice note, e.g. "
                            "'0:07 wala blurry shot hata do, music thoda slow'.", reel.id)

    if ev.kind in ("text", "voice"):
        media_path = None
        text = ev.text
        if ev.kind == "voice":
            text, raw = voice_to_text(channel, ev, settings, transcriber_factory)
            media_path = str(raw)
            if not text:
                text = "(voice note: transcription unavailable, editor please listen)"
        parsed = parse_feedback(text or "", settings.ollama_url, settings.ollama_model)
        if parsed.approve and reel.state == ReelState.CLIENT_REVIEW.value:
            return HandleResult("Great! Please tap Approve under the option you like.",
                                reel.id)
        if reel.state == ReelState.CLIENT_REVIEW.value:
            reel.transition(ReelState.CHANGES_REQUESTED, who, "client sent feedback")
        if reel.state != ReelState.CHANGES_REQUESTED.value:
            return HandleResult("Thanks! We've noted that.", reel.id)
        req = _open_request(session, reel, ev.kind)
        req.source = ev.kind if req.source == "button" else req.source
        req.raw_text = ((req.raw_text + "\n") if req.raw_text else "") + (text or "")
        req.media_path = media_path or req.media_path
        req.tasks = [*req.tasks, *[t.model_dump() for t in parsed.tasks]]
        req.parser, req.status = parsed.parser, "pending"
        session.flush()
        classify(session, req)
        note = ""
        if req.scope in ("over_allowance", "new_scope"):
            note = ("\n\nThis goes beyond what your plan includes, so our team will confirm "
                    "with you before starting.")
        return HandleResult("Got it. Our editor will make these changes:\n"
                            + summarise_tasks(req.tasks) + note, reel.id)

    return HandleResult("Sorry, I can only read text and voice notes here.", reel.id)


def resolve_request(session: Session, req: RevisionRequest, actor: str, confirm: bool,
                    tasks: list[dict] | None = None) -> None:
    if req.status not in ("pending", "awaiting_input"):
        raise ValueError(f"Request already {req.status}")
    if tasks is not None:
        req.tasks = tasks
    req.status = "confirmed" if confirm else "rejected"
    req.resolved_by = actor
    reel = req.reel
    if reel.state == ReelState.CHANGES_REQUESTED.value:
        reel.transition(ReelState.EDITOR_REVIEW, actor,
                        f"round {req.round} {'confirmed' if confirm else 'rejected'}")


def run_reminders(session: Session, channels: dict[str, Channel], settings: Settings,
                  now: datetime | None = None) -> int:
    now = now or _now()
    sent = 0
    start_h, end_h = settings.reminder_hours
    if not start_h <= (now + IST_OFFSET).hour < end_h:
        return 0  # no reminders at night; they go out the next morning
    reels = session.scalars(select(Reel).where(Reel.state == ReelState.CLIENT_REVIEW.value,
                                               Reel.client_sent_at.is_not(None),
                                               Reel.reminders_sent < 2)).all()
    for reel in reels:
        client = reel.shoot.client
        channel = channels.get(client.approval_channel)
        chat = client_chat_id(client)
        if channel is None or not chat:
            continue
        waited = now - _aware(reel.client_sent_at)
        if reel.reminders_sent == 0 and waited >= timedelta(hours=settings.reminder_after_hours):
            text = (f"Gentle reminder: '{reel.title}' is waiting for your approval. Just tap "
                    "Approve on the option you like.")
        elif reel.reminders_sent == 1 and waited >= timedelta(
                hours=settings.escalate_after_hours):
            text = (f"We'll give you a quick call about '{reel.title}' so it can go live on "
                    "time.")
        else:
            continue
        try:
            channel.send_text(chat, text)
        except ChannelError as exc:  # one bad chat must not undo (and re-send) the others
            print(f"reminder for reel {reel.id} failed: {exc}")
            continue
        reel.reminders_sent += 1
        reel.call_requested = reel.call_requested or reel.reminders_sent == 2
        session.flush()
        log(session, channel.name, "out", f"reminder{reel.reminders_sent}", client, reel)
        sent += 1
    return sent


@dataclass
class ReelMetrics:
    reel_id: int
    title: str
    state: str
    approval_hours: float | None
    revision_rounds: int


def reel_metrics(session: Session) -> list[ReelMetrics]:
    reels = session.scalars(select(Reel).order_by(Reel.id)).all()
    first_sent: dict[int, datetime] = {}
    approved: dict[int, datetime] = {}
    for e in session.scalars(select(ReelEvent).where(
            ReelEvent.to_state.in_(("client_review", "approved"))).order_by(ReelEvent.id)):
        target = first_sent if e.to_state == "client_review" else approved
        target.setdefault(e.reel_id, e.at)
    rounds = dict(session.execute(
        select(RevisionRequest.reel_id, func.count())
        .where(RevisionRequest.status.in_(("pending", "confirmed")))
        .group_by(RevisionRequest.reel_id)).all())
    out = []
    for reel in reels:
        sent, ok = first_sent.get(reel.id), approved.get(reel.id)
        hours = round((_aware(ok) - _aware(sent)).total_seconds() / 3600, 2) \
            if sent and ok else None
        out.append(ReelMetrics(reel.id, reel.title, reel.state, hours, rounds.get(reel.id, 0)))
    return out
