"""Long-running loop: Telegram updates (long polling) + approval reminders."""

import time
from pathlib import Path

from mintflow.approvals import get_channel, handle_event, run_reminders
from mintflow.channels.base import ChannelError
from mintflow.channels.telegram import TelegramChannel, parse_update
from mintflow.config import Settings
from mintflow.db import session_scope
from mintflow.publish.scheduler import publish_due, refresh_insights


class LazyTranscriber:
    """Loads the speech model only when the first voice note arrives."""

    def __init__(self, model: str):
        self.model, self._t = model, None

    def __call__(self):
        if self._t is None:
            from hinglish_captions.transcribe import Transcriber

            self._t = Transcriber(self.model)
        return self._t


def _offset_file(settings: Settings) -> Path:
    return Path(settings.storage_dir) / "telegram.offset"


def telegram_once(engine, tg: TelegramChannel, settings: Settings, offset: int | None,
                  transcriber, timeout: int = 25) -> int | None:
    for upd in tg.poll(offset, timeout=timeout):
        offset = upd["update_id"] + 1
        ev = parse_update(upd)
        if ev is None:
            continue
        try:
            with session_scope(engine) as s:
                result = handle_event(s, ev, tg, settings, transcriber)
        except Exception as exc:  # one bad message must not stop the bot or loop forever
            print(f"update {upd['update_id']} failed: {type(exc).__name__}: {exc}")
            _offset_file(settings).write_text(str(offset))
            continue
        try:
            if ev.ack_ref:
                tg.acknowledge(ev)
            if result.reply:
                tg.send_text(ev.chat_id, result.reply)
        except ChannelError as exc:
            print(f"reply failed: {exc}")
        _offset_file(settings).write_text(str(offset))
    return offset


def publish_tick(engine, settings: Settings, with_insights: bool) -> None:
    with session_scope(engine) as s:
        for post in publish_due(s, settings):
            print(f"post {post.id}: {post.status} {post.permalink or post.error or ''}")
        if with_insights and settings.instagram_tokens:
            n = refresh_insights(s, settings)
            if n:
                print(f"insights refreshed for {n} post(s)")


def run(engine, settings: Settings, reminder_every_s: int = 300,
        publish_every_s: int = 60, insights_every_s: int = 6 * 3600) -> None:
    channels = {}
    tg = None
    if settings.telegram_bot_token:
        tg = get_channel(settings, "telegram")
        channels["telegram"] = tg
        print(f"Telegram bot @{tg.bot_username()} listening")
    if settings.whatsapp_token and settings.whatsapp_phone_number_id:
        channels["whatsapp"] = get_channel(settings, "whatsapp")
        print("WhatsApp configured (inbound arrives via the API webhook)")
    if settings.instagram_tokens:
        print(f"Instagram publishing on for: {', '.join(sorted(settings.instagram_tokens))}")
    if not channels and not settings.instagram_tokens:
        raise SystemExit("Nothing to run: set MINTFLOW_TELEGRAM_BOT_TOKEN (and/or "
                         "MINTFLOW_INSTAGRAM_TOKENS) in .env")

    f = _offset_file(settings)
    f.parent.mkdir(parents=True, exist_ok=True)
    offset = int(f.read_text()) if f.exists() else None
    transcriber = LazyTranscriber(settings.feedback_stt_model)
    next_reminder = next_publish = next_insights = 0.0
    while True:
        try:
            if tg:
                offset = telegram_once(engine, tg, settings, offset, transcriber)
            else:
                time.sleep(20)
            if time.monotonic() >= next_reminder:
                try:
                    with session_scope(engine) as s:
                        n = run_reminders(s, channels, settings) if channels else 0
                    if n:
                        print(f"sent {n} reminder(s)")
                except Exception as exc:  # keep approvals and publishing running
                    print(f"reminder error: {type(exc).__name__}: {exc}")
                next_reminder = time.monotonic() + reminder_every_s
            if time.monotonic() >= next_publish:
                insights = time.monotonic() >= next_insights
                try:
                    publish_tick(engine, settings, insights)
                except Exception as exc:  # keep approvals running if publishing breaks
                    print(f"publishing error: {type(exc).__name__}: {exc}")
                next_publish = time.monotonic() + publish_every_s
                if insights:
                    next_insights = time.monotonic() + insights_every_s
        except ChannelError as exc:
            print(f"channel error: {exc}; retrying in 10 s")
            time.sleep(10)
