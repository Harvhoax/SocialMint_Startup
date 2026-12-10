import hashlib
import hmac
import json

import httpx
import pytest

from mintflow.channels.base import ChannelError, DraftRef
from mintflow.channels.telegram import TelegramChannel, parse_update
from mintflow.channels.whatsapp import WhatsAppChannel, parse_webhook, verify_signature

TOKEN = "123:SECRET"


def tg(handler) -> TelegramChannel:
    return TelegramChannel(TOKEN, http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_telegram_send_review_buttons(tmp_path):
    calls = []

    def handler(req: httpx.Request):
        method = req.url.path.rsplit("/", 1)[-1]
        calls.append((method, req.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(calls)}})

    v = tmp_path / "a.mp4"
    v.write_bytes(b"fake")
    ids = tg(handler).send_review("42", 7, "Opening", [DraftRef(11, "A", "punchy", v),
                                                       DraftRef(12, "B", "story", v)])
    assert [c[0] for c in calls] == ["sendVideo", "sendVideo", "sendMessage"]
    assert ids == ["1", "2", "3"]
    body = calls[-1][1].decode()
    assert "ap%3A7%3A11" in body and "ch%3A7" in body and "call%3A7" in body


def test_telegram_errors_never_leak_token():
    def handler(req):
        return httpx.Response(401, json={"ok": False, "description": f"bad {TOKEN}"})

    with pytest.raises(ChannelError) as e:
        tg(handler).send_text("1", "hi")
    assert "SECRET" not in str(e.value)


def test_telegram_parse_updates():
    cb = parse_update({"update_id": 1, "callback_query": {
        "id": "q1", "data": "ap:7:11", "from": {"first_name": "Riya"},
        "message": {"chat": {"id": 42}}}})
    assert (cb.kind, cb.reel_id, cb.plan_id, cb.chat_id, cb.ack_ref) == ("approve", 7, 11,
                                                                         "42", "q1")
    link = parse_update({"update_id": 2, "message": {"message_id": 5, "chat": {"id": 42},
                                                     "text": "/start cafe-abc"}})
    assert (link.kind, link.text) == ("link", "cafe-abc")
    voice = parse_update({"update_id": 3, "message": {"message_id": 6, "chat": {"id": 42},
                                                      "voice": {"file_id": "F1"}}})
    assert (voice.kind, voice.media_ref) == ("voice", "F1")


def test_whatsapp_signature():
    body = b'{"x":1}'
    sig = "sha256=" + hmac.new(b"s3", body, hashlib.sha256).hexdigest()
    assert verify_signature("s3", body, sig)
    assert not verify_signature("s3", body + b" ", sig)
    assert not verify_signature("s3", body, None)


def test_whatsapp_parse_and_send(tmp_path):
    payload = {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": "919800000000", "profile": {"name": "Riya"}}],
        "messages": [
            {"from": "919800000000", "id": "m1", "type": "interactive",
             "interactive": {"type": "list_reply", "list_reply": {"id": "ap:7:11"}}},
            {"from": "919800000000", "id": "m2", "type": "audio", "audio": {"id": "A1"}},
            {"from": "919800000000", "id": "m3", "type": "text", "text": {"body": "hi"}},
        ]}}]}]}
    evs = parse_webhook(payload)
    assert [(e.kind, e.reel_id, e.plan_id) for e in evs][0] == ("approve", 7, 11)
    assert evs[1].media_ref == "A1" and evs[2].text == "hi" and evs[0].sender_name == "Riya"

    sent = []

    def handler(req: httpx.Request):
        if req.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "MEDIA1"})
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"messages": [{"id": f"w{len(sent)}"}]})

    v = tmp_path / "a.mp4"
    v.write_bytes(b"fake")
    wa = WhatsAppChannel("tok", "PN", http=httpx.Client(transport=httpx.MockTransport(handler)))
    wa.send_review("919800000000", 7, "Opening", [DraftRef(11, "A", None, v)])
    assert sent[0]["video"]["id"] == "MEDIA1"
    rows = sent[1]["interactive"]["action"]["sections"][0]["rows"]
    assert [r["id"] for r in rows] == ["ap:7:11", "ch:7", "call:7"]
    assert all(len(r["title"]) <= 24 for r in rows)  # WhatsApp list row limit
