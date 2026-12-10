from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

EventKind = Literal["link", "approve", "change", "call", "text", "voice", "unknown"]


class ChannelError(RuntimeError):
    """Raised with secrets already removed from the message."""


@dataclass
class DraftRef:
    plan_id: int
    variant: str
    strategy: str | None
    video: Path


@dataclass
class InboundEvent:
    channel: str
    kind: EventKind
    chat_id: str                 # Telegram chat id or WhatsApp phone number
    reel_id: int | None = None
    plan_id: int | None = None
    text: str | None = None      # typed text, or /start link code
    media_ref: str | None = None  # Telegram file_id or WhatsApp media id
    external_id: str | None = None
    sender_name: str | None = None
    ack_ref: str | None = None   # Telegram callback query id to acknowledge


def encode_action(kind: str, reel_id: int, plan_id: int | None = None) -> str:
    return f"{kind}:{reel_id}" + (f":{plan_id}" if plan_id is not None else "")


def decode_action(data: str) -> tuple[EventKind, int | None, int | None]:
    parts = (data or "").split(":")
    kinds = {"ap": "approve", "ch": "change", "call": "call"}
    try:
        kind = kinds[parts[0]]
        reel = int(parts[1])
        plan = int(parts[2]) if len(parts) > 2 else None
    except (KeyError, IndexError, ValueError):
        return "unknown", None, None
    return kind, reel, plan  # type: ignore[return-value]


class Channel(Protocol):
    name: str

    def send_text(self, chat_id: str, text: str) -> str | None: ...

    def send_review(self, chat_id: str, reel_id: int, title: str,
                    drafts: list[DraftRef]) -> list[str]: ...

    def download_media(self, media_ref: str, dst: Path) -> Path: ...

    def acknowledge(self, event: InboundEvent, text: str | None = None) -> None: ...
