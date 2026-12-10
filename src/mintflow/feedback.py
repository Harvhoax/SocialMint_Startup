"""Client feedback (Hinglish text or voice transcript) -> structured edit tasks.

Two parsers behind one function:
- rules: always available, deterministic, handles timestamps and common Hinglish asks
- ollama: optional local LLM (free) for messier messages; output is schema-validated and
  falls back to rules on any error

An editor confirms tasks before anything changes: the parser suggests, a person decides.
"""

import json
import re
from typing import Literal

from pydantic import BaseModel, Field

Action = Literal["remove_shot", "replace_shot", "trim", "reorder", "change_caption",
                 "change_music", "change_text", "colour", "speed", "other"]


class EditTask(BaseModel):
    at_s: float | None = Field(default=None, ge=0)
    action: Action
    detail: str = Field(max_length=300)
    variant: str | None = None   # A/B/C if the client named one


class ParsedFeedback(BaseModel):
    tasks: list[EditTask]
    approve: bool = False        # message is really an approval ("ok done", "perfect")
    parser: str = "rules"


APPROVE_WORDS = re.compile(
    r"^\s*(ok(ay)?|done|perfect|approved?|go ahead|post (it|kar ?do)|sahi hai|badhiya|"
    r"mast|theek hai|thik hai|chalega|👍|✅)\W*\s*$", re.I)

# (pattern, action). A sentence can carry several asks ("replace it, thoda enhance karo"),
# so every matching action becomes a task. Patterns include the sound-alike spellings that
# speech-to-text produces when English words in Hindi speech are written in Hindi script
# and romanised back ("blurry" -> "balri", "replace" -> "riphaeen", "hata do" -> "atado").
RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(music|song|gaana|gana|audio|track|bgm|myuzik|gaane)\w*", re.I),
     "change_music"),
    (re.compile(r"\b(caption|subtitle|text|spelling|likha|likhna|kaipshan)\w*", re.I),
     "change_caption"),
    (re.compile(r"\b(price|offer|code|discount|rate|₹|rs\.?)\b", re.I), "change_text"),
    (re.compile(r"\b(colou?r|bright|dark|andhera|roshni|filter|warm|enhan|enaen|inhen|"
                r"saaf|clear)\w*", re.I), "colour"),
    (re.compile(r"\b(slow|fast|speed|jaldi|dheere|tez)\w*", re.I), "speed"),
    (re.compile(r"\b(replac|riplac|riplae|riphae|ripley|swap|instead|badal|"
                r"change the (shot|clip))\w*", re.I), "replace_shot"),
    (re.compile(r"\b(cut|remove|delete|hata|hatao|atad|atao|nikal|nikalo|drop|blur|balr|"
                r"blar|shaky|shek)\w*", re.I), "remove_shot"),
    (re.compile(r"\b(short|chhota|lamba|long|trim)\w*", re.I), "trim"),
    (re.compile(r"\b(first|pehle|start with|end with|last me|order)\b", re.I), "reorder"),
]
TIME = re.compile(
    r"(?:\b(\d{1,2})\s*[:.]\s*(\d{2})\b)"            # 0:07, 0.07, "0 .07" (transcripts)
    r"|(?:(\d{1,3}(?:\.\d)?)\s*(?:s|sec|secs|second|seconds|sekend|sekan)\w*)"  # 7 sec
    r"|(?:(\d{1,3})\s*(?:th|st|nd|rd)?\s*second)", re.I)
SPLIT = re.compile(r"(?<=[.!?\n])\s+(?=\D)|[,\s]+(?:aur|and|also|phir|plus)[,\s]+", re.I)
VARIANT = re.compile(r"\b(?:option|variant|version|video)\s*([abc])\b|\b([abc])\s*(?:wala|wali)\b",
                     re.I)


def _time(s: str) -> float | None:
    m = TIME.search(s)
    if not m:
        return None
    if m.group(1):
        return int(m.group(1)) * 60 + int(m.group(2))
    return float(m.group(3) or m.group(4))


def parse_rules(text: str) -> ParsedFeedback:
    text = text.strip()
    if APPROVE_WORDS.match(text):
        return ParsedFeedback(tasks=[], approve=True)
    vm = VARIANT.search(text)
    variant = (vm.group(1) or vm.group(2)).upper() if vm else None
    tasks = []
    for sentence in SPLIT.split(text):
        sentence = sentence.strip(" .,-")
        if len(sentence) < 3:
            continue
        hits = sorted((m.start(), a) for p, a in RULES if (m := p.search(sentence)))
        actions = list(dict.fromkeys(a for _, a in hits))  # in the order the client said
        if "replace_shot" in actions and "remove_shot" in actions:
            actions.remove("remove_shot")  # "replace" implies the old shot goes
        if "change_music" in actions and "speed" in actions:
            actions.remove("speed")  # "music thoda slow karo" is one ask about the music
        for action in actions or ["other"]:
            tasks.append(EditTask(at_s=_time(sentence), action=action, detail=sentence[:300],
                                  variant=variant))
    return ParsedFeedback(tasks=tasks or [EditTask(action="other", detail=text[:300])])


SYSTEM = """You turn a cafe owner's feedback on a short video draft into edit tasks.
The feedback may be Hinglish (Hindi-English). Reply with JSON only:
{"approve": bool, "tasks": [{"at_s": number|null, "action": one of
["remove_shot","replace_shot","trim","reorder","change_caption","change_music",
"change_text","colour","speed","other"], "detail": short English instruction for the editor,
"variant": "A"|"B"|"C"|null}]}
approve is true only if the owner is approving with no changes. Timestamps like 0:07 -> 7."""


def parse_ollama(text: str, url: str, model: str, timeout: float = 60) -> ParsedFeedback:
    import httpx

    r = httpx.post(f"{url.rstrip('/')}/api/chat", timeout=timeout, json={
        "model": model, "stream": False, "format": "json", "options": {"temperature": 0},
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": text}]})
    r.raise_for_status()
    data = json.loads(r.json()["message"]["content"])
    parsed = ParsedFeedback.model_validate({**data, "parser": f"ollama:{model}"})
    if not parsed.tasks and not parsed.approve:
        raise ValueError("empty result")
    return parsed


def parse_feedback(text: str, ollama_url: str | None = None,
                   ollama_model: str | None = None) -> ParsedFeedback:
    if ollama_model and ollama_url:
        try:
            return parse_ollama(text, ollama_url, ollama_model)
        except Exception:  # model missing, slow, or off-schema: rules still work
            pass
    return parse_rules(text)
