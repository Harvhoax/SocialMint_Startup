import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hinglish_captions import Transcript, Word

from mintflow.approvals import (
    ensure_link_code,
    handle_event,
    reel_metrics,
    resolve_request,
    run_reminders,
    send_for_review,
)
from mintflow.channels.base import ChannelError, InboundEvent
from mintflow.config import Settings
from mintflow.db import init_db, make_engine, session_scope
from mintflow.lifecycle import ReelState
from mintflow.models import Client, Draft, EditPlanRecord, Reel, RevisionRequest, Shoot


class FakeChannel:
    name = "telegram"

    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def send_text(self, chat_id, text):
        self.sent.append((chat_id, text))
        return "t"

    def send_review(self, chat_id, reel_id, title, drafts):
        self.sent.append((chat_id, f"review {reel_id} {[d.variant for d in drafts]}"))
        return ["r"]

    def acknowledge(self, event, text=None):
        pass

    def download_media(self, media_ref, dst: Path) -> Path:
        dst.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "sine=duration=1", str(dst.with_suffix(".mp3"))], check=True)
        shutil.move(dst.with_suffix(".mp3"), dst)
        return dst


class FakeTranscriber:
    def transcribe(self, wav):
        assert Path(wav).exists()
        return Transcript("fake", "hi", [Word(w, 0, 0.1) for w in
                                         "0:07 wala shot hata do".split()])


@pytest.fixture
def world(tmp_path):
    engine = make_engine("sqlite://")
    init_db(engine)
    settings = Settings(storage_dir=tmp_path / "store")
    with session_scope(engine) as s:
        client = Client(name="Brew Cafe", slug="brew")
        reel = Reel(shoot=Shoot(client=client, label="v"), title="Opening")
        s.add(reel)
        reel.transition(ReelState.ANALYZED, "system")
        reel.transition(ReelState.DRAFTED, "system")
        s.flush()
        for v in "AB":
            p = EditPlanRecord(reel_id=reel.id, version=1, variant=v, strategy="x", plan={},
                               author="t")
            s.add(p)
            s.flush()
            s.add(Draft(edit_plan_id=p.id, video_path=f"{v}.mp4", duration_s=10))
        code = ensure_link_code(client)
    return engine, settings, code


def ev(kind, **kw):
    return InboundEvent("telegram", kind, kw.pop("chat", "42"), **kw)


def test_full_approval_loop(world):
    engine, settings, code = world
    ch = FakeChannel()
    with session_scope(engine) as s:
        assert "isn't connected" in handle_event(s, ev("text", text="hi"), ch, settings).reply
        assert "Connected to Brew Cafe" in handle_event(s, ev("link", text=code), ch,
                                                        settings).reply
        reel = s.get(Reel, 1)
        assert send_for_review(s, reel, ch, "editor") == 2
        assert reel.state == "client_review" and ch.sent[-1][1] == "review 1 ['A', 'B']"

        # stranger cannot act on this reel
        r = handle_event(s, ev("approve", chat="999", reel_id=1, plan_id=1), ch, settings)
        assert "isn't connected" in r.reply and reel.state == "client_review"

        # change button, then a voice note
        handle_event(s, ev("change", reel_id=1), ch, settings)
        assert reel.state == "changes_requested"
        r = handle_event(s, ev("voice", media_ref="F1", external_id="9"), ch, settings,
                         lambda: FakeTranscriber())
        req = s.query(RevisionRequest).one()
        assert req.status == "pending" and req.source == "voice"
        assert req.tasks[0]["action"] == "remove_shot" and req.tasks[0]["at_s"] == 7
        assert "0:07" in r.reply

        resolve_request(s, req, "editor", confirm=True)
        assert reel.state == "editor_review" and req.status == "confirmed"

        send_for_review(s, reel, ch, "editor")
        r = handle_event(s, ev("approve", reel_id=1, plan_id=2), ch, settings)
        assert reel.state == "approved" and reel.approved_plan_id == 2
        assert "option B" in r.reply

        m = reel_metrics(s)[0]
        assert m.revision_rounds == 1 and m.approval_hours is not None


def test_text_feedback_without_button_and_plain_ok(world):
    engine, settings, code = world
    ch = FakeChannel()
    with session_scope(engine) as s:
        handle_event(s, ev("link", text=code), ch, settings)
        reel = s.get(Reel, 1)
        send_for_review(s, reel, ch, "editor")
        r = handle_event(s, ev("text", text="ok"), ch, settings)
        assert "tap Approve" in r.reply and reel.state == "client_review"
        handle_event(s, ev("text", text="music change karo"), ch, settings)
        assert reel.state == "changes_requested"
        assert s.query(RevisionRequest).one().tasks[0]["action"] == "change_music"


def test_reminders_then_escalation(world):
    engine, settings, code = world
    ch = FakeChannel()
    with session_scope(engine) as s:
        handle_event(s, ev("link", text=code), ch, settings)
        reel = s.get(Reel, 1)
        send_for_review(s, reel, ch, "editor")
        t0 = datetime(2026, 12, 1, 5, 30, tzinfo=UTC)  # 11:00 IST
        reel.client_sent_at = t0
        chans = {"telegram": ch}
        assert run_reminders(s, chans, settings, t0 + timedelta(hours=2)) == 0
        assert run_reminders(s, chans, settings, t0 + timedelta(hours=25)) == 1
        assert run_reminders(s, chans, settings, t0 + timedelta(hours=26)) == 0
        # 49 h later is 12:00 IST; 61 h later would be 00:00 IST, when nothing is sent
        assert run_reminders(s, chans, settings, t0 + timedelta(hours=49)) == 1
        assert reel.call_requested and reel.reminders_sent == 2


def test_no_reminders_at_night_and_failures_dont_resend(world):
    engine, settings, code = world
    ch = FakeChannel()
    with session_scope(engine) as s:
        handle_event(s, ev("link", text=code), ch, settings)
        reel = s.get(Reel, 1)
        send_for_review(s, reel, ch, "editor")
        t0 = datetime(2026, 12, 1, 5, 30, tzinfo=UTC)
        reel.client_sent_at = t0
        chans = {"telegram": ch}
        night = t0 + timedelta(hours=37)          # 00:00 IST next-but-one day
        assert run_reminders(s, chans, settings, night) == 0 and reel.reminders_sent == 0

        def broken(chat, text):
            raise ChannelError("chat blocked the bot")

        ch.send_text = broken
        assert run_reminders(s, chans, settings, t0 + timedelta(hours=25)) == 0
        assert reel.reminders_sent == 0             # not marked as sent, tried again later


def test_redelivered_message_is_handled_once(world):
    engine, settings, code = world
    ch = FakeChannel()
    with session_scope(engine) as s:
        handle_event(s, ev("link", text=code), ch, settings)
        send_for_review(s, s.get(Reel, 1), ch, "editor")
        first = ev("text", text="music change karo")
        first.external_id = "123:77"
        assert handle_event(s, first, ch, settings).reply
        again = ev("text", text="music change karo")
        again.external_id = "123:77"
        assert handle_event(s, again, ch, settings).reply is None
        assert len(s.query(RevisionRequest).one().tasks) == 1
