"""Long-running loop: Telegram updates (long polling) + approval reminders."""

import time
from pathlib import Path

from mintflow.approvals import get_channel, handle_event, run_reminders
from mintflow.channels.base import ChannelError
from mintflow.channels.telegram import TelegramChannel, parse_update
from mintflow.config import Settings
from mintflow.db import session_scope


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
        with session_scope(engine) as s:
            result = handle_event(s, ev, tg, settings, transcriber)
        try:
            if ev.ack_ref:
                tg.acknowledge(ev)
            if result.reply:
                tg.send_text(ev.chat_id, result.reply)
        except ChannelError as exc:
            print(f"reply failed: {exc}")
        _offset_file(settings).write_text(str(offset))
    return offset


def run(engine, settings: Settings, reminder_every_s: int = 300) -> None:
    channels = {}
    tg = None
    if settings.telegram_bot_token:
        tg = get_channel(settings, "telegram")
        channels["telegram"] = tg
        print(f"Telegram bot @{tg.bot_username()} listening")
    if settings.whatsapp_token and settings.whatsapp_phone_number_id:
        channels["whatsapp"] = get_channel(settings, "whatsapp")
        print("WhatsApp configured (inbound arrives via the API webhook)")
    if not channels:
        raise SystemExit("No channel configured: set MINTFLOW_TELEGRAM_BOT_TOKEN in .env")

    f = _offset_file(settings)
    f.parent.mkdir(parents=True, exist_ok=True)
    offset = int(f.read_text()) if f.exists() else None
    transcriber = LazyTranscriber(settings.feedback_stt_model)
    next_reminder = 0.0
    while True:
        try:
            if tg:
                offset = telegram_once(engine, tg, settings, offset, transcriber)
            else:
                time.sleep(20)
            if time.monotonic() >= next_reminder:
                with session_scope(engine) as s:
                    n = run_reminders(s, channels, settings)
                if n:
                    print(f"sent {n} reminder(s)")
                next_reminder = time.monotonic() + reminder_every_s
        except ChannelError as exc:
            print(f"channel error: {exc}; retrying in 10 s")
            time.sleep(10)
