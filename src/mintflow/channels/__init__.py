"""Approval channels. Same interface for Telegram (free, live now) and WhatsApp (paid)."""

from mintflow.channels.base import Channel, ChannelError, DraftRef, InboundEvent

__all__ = ["Channel", "ChannelError", "DraftRef", "InboundEvent"]
