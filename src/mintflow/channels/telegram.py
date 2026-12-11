"""Telegram Bot API channel (free). Long polling, so no public URL or webhook is needed."""

from pathlib import Path

import httpx

from mintflow.channels.base import (
    ChannelError,
    DraftRef,
    InboundEvent,
    decode_action,
    encode_action,
)

API = "https://api.telegram.org"


class TelegramChannel:
    name = "telegram"

    def __init__(self, token: str, http: httpx.Client | None = None):
        if not token:
            raise ChannelError("MINTFLOW_TELEGRAM_BOT_TOKEN is not set in .env")
        self._token = token
        self._http = http or httpx.Client(timeout=httpx.Timeout(60, connect=10))

    # -- transport ---------------------------------------------------------------------
    def _redact(self, text: str) -> str:
        return text.replace(self._token, "<token>")

    def _call(self, method: str, data: dict | None = None, files: dict | None = None,
              timeout: float | None = None) -> dict | list | bool:
        try:
            r = self._http.post(f"{API}/bot{self._token}/{method}", data=data, files=files,
                                **({"timeout": timeout} if timeout else {}))
            body = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ChannelError(self._redact(f"Telegram {method} failed: {exc}")) from None
        if not body.get("ok"):
            raise ChannelError(self._redact(
                f"Telegram {method}: {body.get('description', 'unknown error')}"))
        return body["result"]

    # -- outbound ----------------------------------------------------------------------
    def bot_username(self) -> str:
        return self._call("getMe")["username"]  # type: ignore[index]

    def send_text(self, chat_id: str, text: str, reply_markup: str | None = None) -> str:
        data = {"chat_id": chat_id, "text": text}
        if reply_markup:
            data["reply_markup"] = reply_markup
        return str(self._call("sendMessage", data)["message_id"])  # type: ignore[index]

    def send_review(self, chat_id: str, reel_id: int, title: str,
                    drafts: list[DraftRef]) -> list[str]:
        import json

        ids = []
        for d in drafts:
            with d.video.open("rb") as f:
                res = self._call("sendVideo", {
                    "chat_id": chat_id, "supports_streaming": "true",
                    "caption": f"{title} - Option {d.variant}"}, files={"video": f},
                    timeout=300)
            ids.append(str(res["message_id"]))  # type: ignore[index]
        approve_row = [{"text": f"✅ Approve {d.variant}",
                        "callback_data": encode_action("ap", reel_id, d.plan_id)}
                       for d in drafts]
        markup = {"inline_keyboard": [
            approve_row,
            [{"text": "✏️ Request changes", "callback_data": encode_action("ch", reel_id)},
             {"text": "📞 Call me", "callback_data": encode_action("call", reel_id)}],
        ]}
        ids.append(self.send_text(
            chat_id,
            f"Which option should we post for '{title}'? Tap Approve, or Request changes "
            "and send a text or voice note (Hindi, English or Hinglish).",
            reply_markup=json.dumps(markup)))
        return ids

    def acknowledge(self, event: InboundEvent, text: str | None = None) -> None:
        if event.ack_ref:
            data = {"callback_query_id": event.ack_ref}
            if text:
                data["text"] = text
            self._call("answerCallbackQuery", data)

    def download_media(self, media_ref: str, dst: Path) -> Path:
        info = self._call("getFile", {"file_id": media_ref})
        try:
            r = self._http.get(f"{API}/file/bot{self._token}/{info['file_path']}")  # type: ignore[index]
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise ChannelError(self._redact(f"Telegram download failed: {exc}")) from None
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(r.content)
        return dst

    # -- inbound -----------------------------------------------------------------------
    def poll(self, offset: int | None, timeout: int = 25) -> list[dict]:
        data = {"timeout": str(timeout), "allowed_updates": '["message","callback_query"]'}
        if offset is not None:
            data["offset"] = str(offset)
        return self._call("getUpdates", data, timeout=timeout + 15)  # type: ignore[return-value]


def parse_update(update: dict) -> InboundEvent | None:
    if cq := update.get("callback_query"):
        msg = cq.get("message") or {}
        kind, reel, plan = decode_action(cq.get("data", ""))
        return InboundEvent("telegram", kind, str(msg.get("chat", {}).get("id")),
                            reel_id=reel, plan_id=plan, external_id=str(cq.get("id")),
                            sender_name=(cq.get("from") or {}).get("first_name"),
                            ack_ref=str(cq.get("id")))
    msg = update.get("message")
    if not msg:
        return None
    chat = str(msg["chat"]["id"])
    ext = f"{chat}:{msg.get('message_id')}"  # message ids repeat across chats
    name = (msg.get("from") or {}).get("first_name")
    if voice := (msg.get("voice") or msg.get("audio")):
        return InboundEvent("telegram", "voice", chat, media_ref=voice["file_id"],
                            external_id=ext, sender_name=name)
    text = (msg.get("text") or "").strip()
    if text.startswith("/start"):
        code = text.removeprefix("/start").strip()
        return InboundEvent("telegram", "link", chat, text=code, external_id=ext,
                            sender_name=name)
    if text:
        return InboundEvent("telegram", "text", chat, text=text, external_id=ext,
                            sender_name=name)
    return InboundEvent("telegram", "unknown", chat, external_id=ext, sender_name=name)
