import httpx
import pytest

from mintflow import feedback
from mintflow.feedback import parse_feedback, parse_rules


@pytest.mark.parametrize("text", ["ok", "Perfect!", "sahi hai", "theek hai 👍", "approved"])
def test_approval_words(text):
    assert parse_rules(text).approve


def test_hinglish_multi_task_with_timestamps_and_variant():
    p = parse_rules("Option B me 0:07 wala blurry shot hata do aur music thoda slow karo")
    assert not p.approve
    assert [t.action for t in p.tasks] == ["remove_shot", "change_music"]
    assert p.tasks[0].at_s == 7 and p.tasks[0].variant == "B"


def test_seconds_and_caption():
    p = parse_rules("At 12 sec the caption spelling is wrong. Price should be ₹149")
    assert [(t.at_s, t.action) for t in p.tasks] == [(12, "change_caption"), (None, "change_text")]


def test_real_voice_note_transcript():
    # Exact whisper-small output from the first live Telegram test (10 Dec 2026)
    heard = ("jo 0 .03 sekenvala balri shot hai, vo atado and, 0 .07 vala shot riphaeen "
             "kardo toda enaens kardo.")
    p = parse_rules(heard)
    assert [(t.at_s, t.action) for t in p.tasks] == [
        (3, "remove_shot"), (7, "replace_shot"), (7, "colour")]


def test_unknown_goes_to_other():
    p = parse_rules("hmm not sure about this vibe")
    assert p.tasks[0].action == "other"


def test_ollama_used_when_valid_and_falls_back_on_error(monkeypatch):
    def ok(url, json, timeout):  # noqa: A002
        return httpx.Response(200, request=httpx.Request("POST", url), json={"message": {
            "content": '{"approve": false, "tasks": [{"at_s": 3, "action": "trim",'
                       ' "detail": "shorten intro", "variant": null}]}'}})

    monkeypatch.setattr(httpx, "post", ok)
    p = parse_feedback("intro lamba hai", "http://x", "qwen2.5:3b")
    assert p.parser == "ollama:qwen2.5:3b" and p.tasks[0].action == "trim"

    def bad(url, json, timeout):  # noqa: A002
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"message": {"content": '{"tasks": [{"action": "explode"}]}'}})

    monkeypatch.setattr(httpx, "post", bad)
    assert parse_feedback("intro lamba hai", "http://x", "m").parser == "rules"
    assert feedback.parse_feedback("ok", None, None).approve
