"""WhatsApp Cloud API channel (Meta). Paid per business-initiated template message.

Rules that shape this code:
- Outside the 24-hour customer service window, the first message must be an approved
  template (paid). Inside the window, free-form messages are free.
- Inbound messages arrive by webhook (see mintflow.api): verify the X-Hub-Signature-256.
"""

import hashlib
import hmac
from pathlib import Path

import httpx

from mintflow.channels.base import (
    ChannelError,
    DraftRef,
    InboundEvent,
    decode_action,
    encode_action,
)

GRAPH = "https://graph.facebook.com/v21.0"


def verify_signature(app_secret: str, raw_body: bytes, header: str | None) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


class WhatsAppChannel:
    name = "whatsapp"

    def __init__(self, token: str, phone_number_id: str, http: httpx.Client | None = None):
        if not token or not phone_number_id:
            raise ChannelError("WhatsApp is not configured (token / phone number id in .env)")
        self._token, self._pnid = token, phone_number_id
        self._http = http or httpx.Client(timeout=120)

    def _auth(self) -> dict:
        return {"Authorization": f"Bearer {self._token}"}

    def _post(self, path: str, json: dict | None = None, data: dict | None = None,
              files: dict | None = None) -> dict:
        try:
            r = self._http.post(f"{GRAPH}/{path}", json=json, data=data, files=files,
                                headers=self._auth())
            body = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ChannelError(f"WhatsApp {path} failed: {type(exc).__name__}") from None
        if r.status_code >= 400:
            raise ChannelError(f"WhatsApp {path}: {body.get('error', {}).get('message')}")
        return body

    def _send(self, to: str, payload: dict) -> str:
        body = self._post(f"{self._pnid}/messages",
                          json={"messaging_product": "whatsapp", "to": to, **payload})
        return body["messages"][0]["id"]

    def send_text(self, chat_id: str, text: str) -> str:
        return self._send(chat_id, {"type": "text", "text": {"body": text}})

    def send_template(self, chat_id: str, name: str, lang: str = "en",
                      params: list[str] | None = None) -> str:
        """Opens the 24 h window. Template must be approved in WhatsApp Manager first."""
        tpl: dict = {"name": name, "language": {"code": lang}}
        if params:
            tpl["components"] = [{"type": "body", "parameters": [
                {"type": "text", "text": p} for p in params]}]
        return self._send(chat_id, {"type": "template", "template": tpl})

    def send_review(self, chat_id: str, reel_id: int, title: str,
                    drafts: list[DraftRef]) -> list[str]:
        ids = []
        for d in drafts:
            with d.video.open("rb") as f:
                media = self._post(f"{self._pnid}/media",
                                   data={"messaging_product": "whatsapp", "type": "video/mp4"},
                                   files={"file": (d.video.name, f, "video/mp4")})
            ids.append(self._send(chat_id, {"type": "video", "video": {
                "id": media["id"], "caption": f"{title} - Option {d.variant}"}}))
        rows = [{"id": encode_action("ap", reel_id, d.plan_id), "title": f"Approve {d.variant}"}
                for d in drafts]
        rows += [{"id": encode_action("ch", reel_id), "title": "Request changes"},
                 {"id": encode_action("call", reel_id), "title": "Call me"}]
        ids.append(self._send(chat_id, {"type": "interactive", "interactive": {
            "type": "list",
            "body": {"text": f"Which option should we post for '{title}'? Or request changes "
                             "and send a text or voice note."},
            "action": {"button": "Choose", "sections": [{"title": "Your reel", "rows": rows}]},
        }}))
        return ids

    def acknowledge(self, event: InboundEvent, text: str | None = None) -> None:
        if text:
            self.send_text(event.chat_id, text)

    def download_media(self, media_ref: str, dst: Path) -> Path:
        try:
            meta = self._http.get(f"{GRAPH}/{media_ref}", headers=self._auth()).json()
            r = self._http.get(meta["url"], headers=self._auth())
            r.raise_for_status()
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise ChannelError(f"WhatsApp media download failed: {type(exc).__name__}") from None
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(r.content)
        return dst


def parse_webhook(payload: dict) -> list[InboundEvent]:
    events = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name")
                     for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                frm, ext, typ = m.get("from", ""), m.get("id"), m.get("type")
                base = {"channel": "whatsapp", "chat_id": frm, "external_id": ext,
                        "sender_name": names.get(frm)}
                if typ == "interactive":
                    inter = m.get("interactive", {})
                    reply = inter.get("list_reply") or inter.get("button_reply") or {}
                    kind, reel, plan = decode_action(reply.get("id", ""))
                    events.append(InboundEvent(kind=kind, reel_id=reel, plan_id=plan, **base))
                elif typ == "button":
                    kind, reel, plan = decode_action(m.get("button", {}).get("payload", ""))
                    events.append(InboundEvent(kind=kind, reel_id=reel, plan_id=plan, **base))
                elif typ == "audio":
                    events.append(InboundEvent(kind="voice", media_ref=m["audio"]["id"], **base))
                elif typ == "text":
                    events.append(InboundEvent(kind="text", text=m["text"]["body"], **base))
                else:
                    events.append(InboundEvent(kind="unknown", **base))
    return events
