"""Shoot-brief copilot: one cafe visit planned so it yields a month of reels.

Input: the cafe's menu, the shoot date and start time, how many reels, an optional opening
date, and the brand kit. Output: reel ideas (hook, shots, lines to say, caption draft), one
merged shot list grouped by location and light, and a timed shoot-day schedule.

Ideas are ranked by what worked: the counter visits that earlier reels of each idea brought
in, for this cafe first and across all cafes second (the visit loop). Hooks come from
templates; if a local Ollama model is configured it may rewrite them, and anything it writes
is brand-checked like every other client-facing text.
"""

import json
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mintflow.brand import BrandKit, check_texts
from mintflow.models import OfferCode, Redemption, Reel, ReelEvent, Shoot

# ---- inputs ---------------------------------------------------------------------------------

Visual = str  # pour | sizzle | stretch | stack | drizzle | slice | steam | plate


class MenuItem(BaseModel):
    model_config = {"extra": "forbid"}
    name: str
    price: float | None = None
    category: str = "food"           # food | drinks | dessert
    signature: bool = False
    visual: Visual | None = None     # the moment that looks good on camera


class Menu(BaseModel):
    model_config = {"extra": "forbid"}
    items: list[MenuItem] = Field(min_length=1)


class BriefRequest(BaseModel):
    cafe: str
    area: str | None = None
    shoot_date: date
    start: str = "09:00"            # local time, HH:MM
    reels: int = Field(default=6, ge=1, le=12)
    opening_date: date | None = None
    people_consent: bool = False     # staff/customers on camera allowed
    seed: int | None = None


# ---- outputs --------------------------------------------------------------------------------

class Shot(BaseModel):
    key: str
    location: str        # exterior | counter | table_window | kitchen | seating
    what: str
    framing: str         # close | medium | wide | top-down | handheld walk
    seconds: int         # useful footage to capture
    minutes: int         # time on set, including setup and retakes
    needs_people: bool = False


class Idea(BaseModel):
    key: str
    title: str
    hook: str
    why: str
    shots: list[str]       # Shot keys
    say: list[str] = []    # lines for a talking-head or voice-over, Hinglish as spoken
    caption: str
    target_s: int
    evidence: str | None = None  # "brought 4.5 visits per reel before" etc.


class Slot(BaseModel):
    start: str
    end: str
    what: str
    shots: list[str] = []


class Brief(BaseModel):
    request: BriefRequest
    ideas: list[Idea]
    shots: list[Shot]
    schedule: list[Slot]
    warnings: list[str] = []
    author: str = "rules-v1"


# ---- idea library ---------------------------------------------------------------------------

VISUAL_LINES = {
    "pour": "the pour, slow and close", "sizzle": "the sizzle on the pan",
    "stretch": "the cheese pull", "stack": "the stack being built",
    "drizzle": "the drizzle on top", "slice": "the first cut",
    "steam": "steam rising", "plate": "plating, top-down",
}


@dataclass
class Ctx:
    req: BriefRequest
    menu: Menu
    kit: BrandKit | None
    rng: random.Random

    @property
    def sig(self) -> list[MenuItem]:
        s = [i for i in self.menu.items if i.signature] or self.menu.items
        return s

    @property
    def offer(self) -> str | None:
        return self.kit.offer_codes[0] if self.kit and self.kit.offer_codes else None

    def pick(self, options: list[str]) -> str:
        return self.rng.choice(options)


def _shot(key, location, what, framing, seconds, minutes, people=False) -> Shot:
    return Shot(key=key, location=location, what=what, framing=framing, seconds=seconds,
                minutes=minutes, needs_people=people)


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in text.lower()).strip("_")[:24]


def idea_signature(ctx: Ctx, n: int) -> tuple[Idea, list[Shot]] | None:
    sig = ctx.sig
    if n >= len(sig):
        return None
    item = sig[n]
    moment = VISUAL_LINES.get(item.visual or "plate", "plating, top-down")
    k = _slug(item.name)
    shots = [_shot(f"{k}_hero", "table_window", f"{item.name}: hero shot, finished",
                   "close", 6, 10),
             _shot(f"{k}_moment", "counter", f"{item.name}: {moment}", "close", 8, 15),
             _shot(f"{k}_detail", "table_window", f"{item.name}: texture detail, macro",
                   "close", 4, 5)]
    price = f" sirf ₹{item.price:g}" if item.price else ""
    hook = ctx.pick([f"{ctx.req.area or 'Mumbai'} ka sabse smooth {item.name}?",
                     f"Yeh {item.name} dekh ke ruk jaoge",
                     f"{item.name}{price}. Bas dekho."])
    return Idea(key=f"signature:{k}", title=f"Signature: {item.name}", hook=hook,
                why="A signature item shot close is the easiest reel to watch twice.",
                shots=[s.key for s in shots], target_s=12,
                caption=f"{item.name}{price} at {ctx.req.cafe}. Come try it."), shots


def idea_under_price(ctx: Ctx, _: int) -> tuple[Idea, list[Shot]] | None:
    priced = sorted((i for i in ctx.menu.items if i.price), key=lambda i: i.price)
    if len(priced) < 3:
        return None
    cap = priced[min(len(priced) - 1, 3)].price
    cap = int(-(-cap // 50) * 50)  # round up to a ₹50 step
    picks = [i for i in priced if i.price <= cap][:5]
    shots = [_shot(f"under_{_slug(i.name)}", "table_window", f"{i.name} with price card",
                   "top-down", 3, 5) for i in picks]
    return Idea(key="under_price", title=f"Everything under ₹{cap}", target_s=10,
                # no ₹ in the hook: a threshold is not a menu price and would fail checks
                hook=f"{cap} ke andar kya kya milta hai?",
                why="Price lists get saved and shared; saves push reach.",
                shots=[s.key for s in shots],
                caption=" · ".join(f"{i.name} ₹{i.price:g}" for i in picks)), shots


def idea_owner_story(ctx: Ctx, _: int) -> tuple[Idea, list[Shot]]:
    shots = [_shot("owner_talk", "seating", "Owner talking to camera, 3 short answers",
                   "medium", 40, 25, people=True),
             _shot("owner_broll", "counter", "Owner at work behind the counter",
                   "handheld walk", 10, 10, people=True)]
    return Idea(key="owner_story", title="Why we opened", target_s=20,
                hook=ctx.pick(["Humne yeh cafe kyun khola?", "Ek sapna, ek counter"]),
                why="Faces and a reason to care; Hinglish speech gets captioned automatically.",
                shots=[s.key for s in shots],
                say=["Main kaun hoon aur yeh jagah kyun?",
                     "Menu mein mera favourite kya hai, aur kyun?",
                     f"Aap pehli baar aao toh kya try karo? (mention code {ctx.offer})"
                     if ctx.offer else "Aap pehli baar aao toh kya try karo?"],
                caption=f"The story behind {ctx.req.cafe}."), shots


def idea_ambience(ctx: Ctx, _: int) -> tuple[Idea, list[Shot]]:
    shots = [_shot("ext_sign", "exterior", "Signboard and entrance", "wide", 5, 10),
             _shot("walk_in", "seating", "Walk in from the door to the counter, one take",
                   "handheld walk", 12, 15),
             _shot("seating_wide", "seating", "Best seating corner, empty and lit", "wide",
                   5, 5)]
    return Idea(key="ambience_tour", title="Walk-in tour", target_s=15,
                hook=ctx.pick(["Chalo andar chalte hain", "POV: naya adda mil gaya"]),
                why="Shows the place so people can picture visiting.",
                shots=[s.key for s in shots],
                caption=f"{ctx.req.cafe}" + (f", {ctx.req.area}" if ctx.req.area else "")
                + ". Save this for the weekend."), shots


def idea_first_bite(ctx: Ctx, _: int) -> tuple[Idea, list[Shot]] | None:
    if not ctx.req.people_consent:
        return None
    item = ctx.sig[0]
    shots = [_shot("first_bite", "seating", f"Someone's first bite/sip of {item.name}, "
                   "real reaction", "medium", 8, 15, people=True)]
    return Idea(key="first_bite", title="First bite", target_s=8,
                hook="Pehla bite... reaction dekho",
                why="Reactions are social proof. Only with signed consent of whoever is on camera.",
                shots=[s.key for s in shots], caption=f"{item.name}: verdict?"), shots


def idea_offer(ctx: Ctx, _: int) -> tuple[Idea, list[Shot]] | None:
    if not ctx.offer:
        return None
    shots = [_shot("offer_counter", "counter", "Code card / phone screen shown at the counter",
                   "close", 4, 5)]
    return Idea(key="offer_push", title=f"Show code {ctx.offer}", target_s=8,
                hook="Yeh code dikhao, deal pakka",
                why="Direct call to visit; every redemption is counted.",
                shots=[s.key for s in shots] + [f"{_slug(ctx.sig[0].name)}_hero"],
                caption=f"Show this reel's code at {ctx.req.cafe}."), shots


def idea_countdown(ctx: Ctx, _: int) -> tuple[Idea, list[Shot]] | None:
    od = ctx.req.opening_date
    if not od or od <= ctx.req.shoot_date:
        return None
    days = (od - ctx.req.shoot_date).days
    shots = [_shot("setup_bts", "kitchen", "Setup behind the scenes: unboxing, painting, "
                   "first test batch", "handheld walk", 10, 15)]
    return Idea(key="opening_countdown", title=f"{days} days to opening", target_s=10,
                hook=f"{days} din baaki... kuch naya aa raha hai {ctx.req.area or ''}".strip(),
                why="Builds an audience before the doors open.",
                shots=[s.key for s in shots] + ["ext_sign"],
                caption=f"Opening {od:%d %b}. Turn on notifications."), shots


# Library order = priority for ideas with no visit data yet. Before opening day, the
# countdown comes first: it is the one reel that can only be posted now.
BUILDERS = [idea_countdown, idea_signature, idea_under_price, idea_owner_story,
            idea_ambience, idea_first_bite, idea_offer]


def _family(key: str) -> str:
    return key.split(":")[0]


# ---- visit loop -----------------------------------------------------------------------------

def idea_performance(session: Session, client_id: int | None = None) -> dict[str, tuple]:
    """Per idea family: (published reels, visits). Only reels that went live count."""
    q = (select(Reel.idea, Reel.id).join(ReelEvent, ReelEvent.reel_id == Reel.id)
         .where(Reel.idea.is_not(None), ReelEvent.to_state == "published"))
    if client_id is not None:
        q = q.join(Shoot, Shoot.id == Reel.shoot_id).where(Shoot.client_id == client_id)
    out: dict[str, list[int]] = {}
    for idea, reel_id in session.execute(q.distinct()).all():
        visits = session.scalar(select(func.count()).select_from(Redemption).join(OfferCode)
                                .where(OfferCode.reel_id == reel_id)) or 0
        out.setdefault(_family(idea), []).append(visits)
    return {k: (len(v), sum(v)) for k, v in out.items()}


def score_ideas(ideas: list[Idea], mine: dict, everyone: dict, prior_n: float = 2.0) -> None:
    """Order ideas by expected visits per reel: this cafe's results, shrunk toward the
    all-cafe average when it has few reels. Unproven ideas keep library order."""
    total_n = sum(n for n, _ in everyone.values())
    overall = sum(v for _, v in everyone.values()) / total_n if total_n else 0.0

    def expected(i: Idea) -> float | None:
        fam = _family(i.key)
        n_all, v_all = everyone.get(fam, (0, 0))
        n_me, v_me = mine.get(fam, (0, 0))
        if not n_all:
            return None
        base = (v_all + prior_n * overall) / (n_all + prior_n)
        est = (v_me + prior_n * base) / (n_me + prior_n)
        who = f"{n_me} of your reels" if n_me else f"{n_all} reels at other cafes"
        i.evidence = f"{est:.1f} expected visits per reel (from {who})"
        return est

    order = {id(i): n for n, i in enumerate(ideas)}
    scored = {id(i): expected(i) for i in ideas}
    ideas.sort(key=lambda i: (scored[id(i)] is None, -(scored[id(i)] or 0), order[id(i)]))


# ---- schedule -------------------------------------------------------------------------------

# Order the day by light and by how busy the cafe gets.
LOCATION_ORDER = ["exterior", "table_window", "counter", "kitchen", "seating"]
LOCATION_NOTE = {
    "exterior": "Exterior first, soft morning light, before the street gets busy",
    "table_window": "Food by the window: daylight, no overhead lights, matte surface",
    "counter": "Counter and process shots: clean the counter, steady phone, 4K 30fps",
    "kitchen": "Kitchen / behind the scenes: ask the cook before filming",
    "seating": "Seating and people shots last, when the place looks alive",
}


def _hm(t: datetime) -> str:
    return t.strftime("%H:%M")


def build_schedule(req: BriefRequest, shots: list[Shot]) -> list[Slot]:
    t = datetime.combine(req.shoot_date, datetime.strptime(req.start, "%H:%M").time())
    slots = [Slot(start=_hm(t), end=_hm(t + timedelta(minutes=20)),
                  what="Arrive, walk-through with owner, check consent forms, "
                       "lock phone exposure and white balance")]
    t += timedelta(minutes=20)
    for loc in LOCATION_ORDER:
        group = [s for s in shots if s.location == loc]
        if not group:
            continue
        mins = sum(s.minutes for s in group)
        slots.append(Slot(start=_hm(t), end=_hm(t + timedelta(minutes=mins)),
                          what=LOCATION_NOTE[loc], shots=[s.key for s in group]))
        t += timedelta(minutes=mins + 5)
    slots.append(Slot(start=_hm(t), end=_hm(t + timedelta(minutes=15)),
                      what="Pickups: any shot that came out shaky or dark, room tone 30 s, "
                           "back up footage to two places before leaving"))
    return slots


# ---- main -----------------------------------------------------------------------------------

def make_brief(req: BriefRequest, menu: Menu, kit: BrandKit | None,
               mine: dict | None = None, everyone: dict | None = None,
               families: set[str] | None = None) -> Brief:
    """families: only plan these idea families (used by campaign shoots)."""
    rng = random.Random(req.seed if req.seed is not None else
                        f"{req.cafe}-{req.shoot_date}")
    ctx = Ctx(req, menu, kit, rng)
    candidates: list[tuple[Idea, list[Shot]]] = []
    for build in BUILDERS:
        n = 0
        while True:
            got = build(ctx, n)
            if got is None:
                break
            if families is None or _family(got[0].key) in families:
                candidates.append(got)
            if build is not idea_signature:
                break
            n += 1
    ideas = [i for i, _ in candidates]
    score_ideas(ideas, mine or {}, everyone or {})
    chosen = ideas[:req.reels]
    shot_map: dict[str, Shot] = {}
    for _, shots in candidates:
        for s in shots:
            shot_map.setdefault(s.key, s)
    needed = [shot_map[k] for i in chosen for k in i.shots if k in shot_map]
    shots = list({s.key: s for s in needed}.values())
    warnings = []
    if len(chosen) < req.reels and families is None:
        warnings.append(f"Only {len(chosen)} ideas fit this menu; add signature items or "
                        "an opening date for more")
    if any(s.needs_people for s in shots) and not req.people_consent:
        warnings.append("Some shots show people: get signed releases first")
    if kit is not None:
        menu_prices = {i.name: i.price for i in menu.items if i.price}
        for name, price in menu_prices.items():
            if kit.prices and kit.prices.get(name) not in (None, price):
                warnings.append(f"{name}: menu says ₹{price:g}, brand kit says "
                                f"₹{kit.prices[name]:g}. Fix one before drafting.")
            elif kit.prices and name not in kit.prices:
                warnings.append(f"{name} ₹{price:g} is not in the brand kit's prices; "
                                "captions with it will be blocked")
        texts = [(f"idea {i.key} hook", i.hook) for i in chosen] + \
                [(f"idea {i.key} caption", i.caption) for i in chosen]
        warnings += [c.message for c in check_texts(texts, kit)]
    sched = build_schedule(req, shots)
    if sched[-1].end < sched[0].start:
        warnings.append("The shoot runs past midnight; split it over two days")
    return Brief(request=req, ideas=chosen, shots=shots, schedule=sched, warnings=warnings)


def rewrite_hooks(brief: Brief, ollama_url: str, model: str,
                  http: httpx.Client | None = None) -> Brief:
    """Optional: a local model rewrites hooks in casual Hinglish. Falls back silently."""
    http = http or httpx.Client(timeout=60)
    prompt = ("Rewrite each Instagram Reel hook for a Mumbai cafe in casual Hinglish (Roman "
              "script), max 8 words, no prices, no claims like 'best'. Return JSON "
              '{"hooks": [..]} in the same order.\n' + json.dumps([i.hook for i in brief.ideas]))
    try:
        r = http.post(f"{ollama_url}/api/chat", json={
            "model": model, "stream": False, "format": "json",
            "messages": [{"role": "user", "content": prompt}]})
        hooks = json.loads(r.json()["message"]["content"])["hooks"]
        if len(hooks) == len(brief.ideas) and all(isinstance(h, str) and 0 < len(h) <= 80
                                                   for h in hooks):
            for idea, h in zip(brief.ideas, hooks, strict=True):
                idea.hook = h.strip()
            brief.author = f"ollama:{model}"
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        pass
    return brief


def to_markdown(b: Brief) -> str:
    req = b.request
    by_key = {s.key: s for s in b.shots}
    out = [f"# Shoot brief: {req.cafe}" + (f", {req.area}" if req.area else ""),
           f"{req.shoot_date:%A %d %b %Y}, start {req.start} · {len(b.ideas)} reels · "
           f"{len(b.shots)} shots", ""]
    if b.warnings:
        out += ["**Check first:**"] + [f"- {w}" for w in b.warnings] + [""]
    out += ["## Schedule", "", "| Time | What | Shots |", "|---|---|---|"]
    for s in b.schedule:
        out.append(f"| {s.start}–{s.end} | {s.what} | {', '.join(s.shots)} |")
    out += ["", "## Shot list", "", "| ✓ | Shot | Where | Framing | Capture | What |",
            "|---|---|---|---|---|---|"]
    for s in b.shots:
        ppl = " 👤 release needed" if s.needs_people else ""
        out.append(f"| ☐ | `{s.key}` | {s.location} | {s.framing} | {s.seconds}s | "
                   f"{s.what}{ppl} |")
    out += ["", "## Reels"]
    for n, i in enumerate(b.ideas, 1):
        out += ["", f"### {n}. {i.title} (~{i.target_s}s)", f"**Hook:** {i.hook}",
                f"*{i.why}*" + (f" {i.evidence}." if i.evidence else ""),
                f"**Shots:** {', '.join(f'`{k}`' for k in i.shots if k in by_key)}"]
        if i.say:
            out.append("**Lines to say:** " + " / ".join(f"“{x}”" for x in i.say))
        out.append(f"**Caption draft:** {i.caption}")
    out += ["", "Phone settings: 4K 30fps, exposure and focus locked, clean the lens, "
            "hold each shot 5 s longer than you think."]
    return "\n".join(out) + "\n"
