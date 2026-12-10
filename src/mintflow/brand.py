"""Brand memory: one stored profile per client, and the checks every draft must pass.

A brand kit says how a client looks (caption colours, font), what it may say (words to
avoid, prices and discounts it actually offers, offer codes) and what it may use (licensed
music). Every edit plan is checked against it before the client sees a draft, so a wrong
price or an unlicensed track is caught by the system, not by the cafe owner.
"""

import re
from dataclasses import fields
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from hinglish_captions import CaptionStyle
from mintflow.editplan import EditPlan
from mintflow.models import BrandProfile, Client

HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
_STYLE_KEYS = {f.name for f in fields(CaptionStyle)}


class BrandKit(BaseModel):
    """What a client's reels may look like and say. Stored as JSON per client."""

    model_config = {"extra": "forbid"}

    name: str | None = None                     # display name used on cards
    caption: dict = Field(default_factory=dict)  # CaptionStyle overrides
    words_avoid: list[str] = []                 # never in captions or cards
    prices: dict[str, float] = {}               # item -> price in INR the client allows
    max_discount_pct: float | None = None       # e.g. 20 -> "30% off" is blocked
    offer_codes: list[str] = []                 # codes the client actually honours
    require_offer_code: bool = False            # every reel must carry a code (footfall)
    closing_text: str | None = None             # default end card text
    music_licensed: list[str] = []              # file names cleared for commercial use
    min_duration_s: float | None = None
    max_duration_s: float | None = None
    glossary: dict[str, list[str]] = {}         # canonical -> misheard forms, for captions
    hashtags: list[str] = []                    # added to every Instagram caption
    caption_footer: str | None = None           # e.g. address + timings line
    whatsapp_business: str | None = None        # cafe's own WhatsApp, for click-to-chat links
    maps_url: str | None = None                 # Google Maps link for directions

    @field_validator("caption")
    @classmethod
    def _caption_keys(cls, v: dict) -> dict:
        unknown = set(v) - _STYLE_KEYS
        if unknown:
            raise ValueError(f"unknown caption keys: {sorted(unknown)}")
        for key in ("primary", "highlight", "outline"):
            if key in v and not HEX.match(str(v[key])):
                raise ValueError(f"caption.{key} must be #RRGGBB")
        return v

    def caption_style(self) -> CaptionStyle:
        return CaptionStyle(**self.caption)


class Check(BaseModel):
    level: Literal["error", "warn"]
    code: str
    message: str


def get_kit(session: Session, client: Client) -> BrandKit | None:
    prof = session.scalar(select(BrandProfile).where(BrandProfile.client_id == client.id))
    return BrandKit.model_validate(prof.data) if prof else None


def save_kit(session: Session, client: Client, kit: BrandKit) -> None:
    prof = session.scalar(select(BrandProfile).where(BrandProfile.client_id == client.id))
    data = kit.model_dump(mode="json")
    if prof:
        prof.data = data
    else:
        session.add(BrandProfile(client_id=client.id, data=data))
    session.flush()


PRICE = re.compile(r"(?:₹|\brs\.?|\binr)\s*(\d[\d,]*)|(\d[\d,]*)\s*(?:/-|rs\b|rupees?\b)", re.I)
PERCENT = re.compile(r"(\d{1,3})\s*%")


def _texts(plan: EditPlan) -> list[tuple[str, str]]:
    out = [(f"caption {c.start_s:.1f}s", c.text) for c in plan.captions]
    out += [(f"{o.type} {o.at_s:.1f}s", o.value) for o in plan.overlays if o.type != "logo"]
    return out


def check_plan(plan: EditPlan, kit: BrandKit | None, fonts_dir: Path | None = None) -> list[Check]:
    """Brand and safety checks. Errors block sending to the client; warnings are shown."""
    checks: list[Check] = []
    if kit is None:
        return [Check(level="warn", code="no_brand_kit",
                      message="No brand kit for this client; nothing checked")]
    checks += check_texts(_texts(plan), kit)
    checks += _plan_only_checks(plan, kit, fonts_dir)
    return checks


def check_texts(texts: list[tuple[str, str]], kit: BrandKit) -> list[Check]:
    """Words, prices and discounts in any client-facing text (captions, cards, post copy)."""
    checks: list[Check] = []
    for where, text in texts:
        for word in kit.words_avoid:
            if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.I):
                checks.append(Check(level="error", code="word_avoided",
                                    message=f"'{word}' in {where}: \"{text}\""))

    allowed_prices = {round(p, 2) for p in kit.prices.values()}
    for where, text in texts:
        for m in PRICE.finditer(text):
            value = float((m.group(1) or m.group(2)).replace(",", ""))
            if value not in allowed_prices:
                checks.append(Check(
                    level="error", code="price_unknown",
                    message=f"₹{value:g} in {where} is not a price in the brand kit"))
        if kit.max_discount_pct is not None:
            for m in PERCENT.finditer(text):
                if float(m.group(1)) > kit.max_discount_pct:
                    checks.append(Check(
                        level="error", code="discount_too_high",
                        message=f"{m.group(1)}% in {where} is above the "
                                f"{kit.max_discount_pct:g}% the client allows"))
    return checks


def _plan_only_checks(plan: EditPlan, kit: BrandKit, fonts_dir: Path | None) -> list[Check]:
    checks: list[Check] = []
    codes = [o.value for o in plan.overlays if o.type == "offer_code"]
    known = {c.upper() for c in kit.offer_codes}
    for code in codes:
        base = code.upper().rsplit("-", 1)[0]  # per-reel codes look like BREW10-K7Q
        if known and code.upper() not in known and base not in known:
            checks.append(Check(level="error", code="offer_code_unknown",
                                message=f"Offer code {code} is not one the client honours"))
    if kit.require_offer_code and not codes:
        checks.append(Check(level="error", code="offer_code_missing",
                            message="This client needs an offer code on every reel"))

    if plan.audio.track:
        name = Path(plan.audio.track).name
        if kit.music_licensed and name not in kit.music_licensed:
            checks.append(Check(level="error", code="music_unlicensed",
                                message=f"Music '{name}' is not on the licensed list"))
        elif not kit.music_licensed:
            checks.append(Check(level="warn", code="music_unverified",
                                message=f"Music '{name}': no licensed list in brand kit"))

    dur = plan.duration_s
    if kit.min_duration_s and dur < kit.min_duration_s:
        checks.append(Check(level="warn", code="too_short",
                            message=f"{dur:.1f}s is under {kit.min_duration_s:g}s"))
    if kit.max_duration_s and dur > kit.max_duration_s:
        checks.append(Check(level="error", code="too_long",
                            message=f"{dur:.1f}s is over {kit.max_duration_s:g}s"))

    font = kit.caption.get("font")
    if font and fonts_dir is not None and not any(
            font.lower().replace(" ", "") in p.stem.lower().replace(" ", "")
            for p in fonts_dir.glob("*.[ot]tf")):
        checks.append(Check(level="warn", code="font_missing",
                            message=f"Font '{font}' is not in {fonts_dir}; a fallback is used"))
    return checks


def blocking(checks: list[dict] | list[Check] | None) -> list[str]:
    out = []
    for c in checks or []:
        c = c if isinstance(c, dict) else c.model_dump()
        if c["level"] == "error":
            out.append(c["message"])
    return out
