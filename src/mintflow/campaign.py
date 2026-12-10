"""Opening day in a box: the posts and shoots around a new cafe's opening.

From the opening date, plan a calendar of posts (teasers, behind the scenes, launch day,
first week) and the few shoots that feed them, then a brief for each shoot. Each post is
fed by the latest shoot that leaves time to edit and approve before it goes out. Posts that
can no longer be made in time (the plan starts late) are left out, not crammed in.

Progress is read live from the reels linked to each post, so the calendar shows what is on
track and what is at risk without anyone updating it by hand.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone

from sqlalchemy.orm import Session

from mintflow.brand import BrandKit
from mintflow.brief import BriefRequest, Menu, make_brief
from mintflow.models import Campaign, CampaignSlot, Client, ShootBrief

IST = timezone(timedelta(hours=5, minutes=30))


@dataclass(frozen=True)
class PostSpec:
    offset: int          # days from opening day (negative = before)
    at: time             # local (IST) posting time
    phase: str           # tease | bts | launch | week1
    idea: str            # idea family from mintflow.brief
    title: str
    lead_days: int = 1   # days between the shoot and the post (edit + approval)


@dataclass(frozen=True)
class ShootSpec:
    key: str
    offset: int
    at: time
    title: str
    families: frozenset[str]
    needs_people: bool = False
    before_opening: bool = False   # pointless once the cafe is open (setup, empty space)


EVENING, MORNING = time(19, 0), time(9, 0)

POSTS = [
    PostSpec(-21, EVENING, "tease", "opening_countdown", "Something new is coming to {area}"),
    PostSpec(-14, EVENING, "bts", "opening_countdown", "Setting up: behind the scenes"),
    PostSpec(-10, EVENING, "bts", "owner_story", "Why we opened"),
    PostSpec(-7, EVENING, "bts", "signature", "Menu reveal: {sig1}"),
    PostSpec(-5, EVENING, "tease", "signature", "First look: {sig2}"),
    PostSpec(-3, EVENING, "tease", "opening_countdown", "3 days to go"),
    PostSpec(-1, EVENING, "tease", "opening_countdown", "Tomorrow we open"),
    PostSpec(0, MORNING, "launch", "ambience_tour", "We're open! Come in"),
    PostSpec(0, EVENING, "launch", "first_bite", "Opening day", lead_days=0),
    PostSpec(1, EVENING, "week1", "offer_push", "Show this code for your first visit"),
    PostSpec(2, EVENING, "week1", "under_price", "Everything under ₹{cap}"),
    PostSpec(4, EVENING, "week1", "signature", "Tried the {sig1} yet?"),
    PostSpec(5, EVENING, "week1", "first_bite", "Your first-week reactions"),
    PostSpec(7, EVENING, "week1", "owner_story", "Thank you for week one"),
]

SHOOTS = [
    ShootSpec("setup", -22, time(10, 0), "Setup and exterior",
              frozenset({"opening_countdown", "owner_story"}), before_opening=True),
    ShootSpec("tasting", -12, time(9, 0), "Menu tasting (food ready, place dressed)",
              frozenset({"signature", "owner_story", "opening_countdown", "ambience_tour",
                         "offer_push", "under_price"})),
    ShootSpec("launch", 0, time(10, 0), "Opening day",
              frozenset({"first_bite", "ambience_tour"}), needs_people=True),
]


def _at(d: date, t: time) -> datetime:
    return datetime.combine(d, t, tzinfo=IST).astimezone(UTC)


def _fmt(title: str, area: str | None, menu: Menu, dish: str | None = None) -> str:
    sig = [i.name for i in menu.items if i.signature] or [i.name for i in menu.items]
    if dish:  # the dish this post's idea is actually about
        sig = [dish, *[x for x in sig if x != dish]]
    priced = sorted(i.price for i in menu.items if i.price)
    cap = int(-(-priced[min(len(priced) - 1, 3)] // 50) * 50) if priced else 200
    sig2 = dish or (sig[1] if len(sig) > 1 else sig[0])
    return title.format(area=area or "the neighbourhood", sig1=sig[0], sig2=sig2, cap=cap)


@dataclass
class PlannedShoot:
    spec: ShootSpec
    day: date
    posts: list[PostSpec]


def plan_opening(opening: date, today: date, menu: Menu, people_consent: bool,
                 ) -> tuple[list[PlannedShoot], list[tuple[PostSpec, str]], list[str]]:
    """Which shoots happen when, which post each one feeds, and what had to be dropped."""
    notes: list[str] = []
    shoots: list[PlannedShoot] = []
    for spec in SHOOTS:
        day = opening + timedelta(days=spec.offset)
        if day <= today:  # too late for the planned day: move to tomorrow if still useful
            day = today + timedelta(days=1)
            if spec.before_opening and day >= opening:
                notes.append(f"Skipped the '{spec.title}' shoot: no time before opening")
                continue
            notes.append(f"'{spec.title}' shoot moved to {day:%d %b} (planned day has passed)")
        shoots.append(PlannedShoot(spec, day, []))

    kept: list[tuple[PostSpec, str]] = []
    for post in POSTS:
        idea = post.idea
        if idea == "first_bite" and not people_consent:
            idea = "ambience_tour"  # no identifiable people without releases
        post_day = opening + timedelta(days=post.offset)
        if _at(post_day, post.at) <= _at(today, time(23, 59)):
            continue  # in the past or today: not plannable
        feeders = [sh for sh in shoots
                   if idea in sh.spec.families
                   and sh.day <= post_day - timedelta(days=post.lead_days)]
        if not feeders:
            notes.append(f"Dropped '{_fmt(post.title, None, menu)}' "
                         f"({post_day:%d %b}): no shoot early enough")
            continue
        sh = feeders[-1]
        sh.posts.append(PostSpec(post.offset, post.at, post.phase, idea, post.title,
                                 post.lead_days))
        kept.append((sh.posts[-1], sh.spec.key))
    shoots = [s for s in shoots if s.posts]
    return shoots, kept, notes


def create_opening_campaign(session: Session, client: Client, opening: date, today: date,
                            menu: Menu, kit: BrandKit | None, people_consent: bool,
                            mine: dict | None = None, everyone: dict | None = None,
                            ) -> tuple[Campaign, list[str]]:
    shoots, _, notes = plan_opening(opening, today, menu, people_consent)
    camp = Campaign(client_id=client.id, kind="opening",
                    name=f"{client.name} opening {opening:%d %b %Y}",
                    anchor_date=opening.isoformat())
    session.add(camp)
    session.flush()
    seen: set[str] = set()
    for ps in shoots:
        families = {p.idea for p in ps.posts}
        brief = make_brief(
            BriefRequest(cafe=client.name, area=client.area, shoot_date=ps.day,
                         start=ps.spec.at.strftime("%H:%M"), reels=len(ps.posts),
                         opening_date=opening,
                         people_consent=people_consent and ps.spec.needs_people),
            menu, kit, mine, everyone, families=families)
        row = ShootBrief(client_id=client.id, shoot_date=ps.day.isoformat(),
                         data=brief.model_dump(mode="json"), author=brief.author)
        session.add(row)
        session.flush()
        shoot_slot = CampaignSlot(campaign_id=camp.id, kind="shoot", phase="shoot",
                                  post_at=_at(ps.day, ps.spec.at), title=ps.spec.title,
                                  brief_id=row.id,
                                  notes=f"{len(brief.shots)} shots, {len(brief.ideas)} ideas")
        session.add(shoot_slot)
        session.flush()
        for w in brief.warnings:  # menu/kit mismatches repeat per shoot: say them once
            if w not in seen:
                seen.add(w)
                notes.append(f"{ps.spec.title}: {w}")
        unused = [i.key for i in brief.ideas]
        for p in ps.posts:
            post_day = opening + timedelta(days=p.offset)
            # give each post its own idea (e.g. different signature dishes) while they last
            idea_key = next((k for k in unused if k.split(":")[0] == p.idea), None)
            if idea_key:
                unused.remove(idea_key)
            else:
                idea_key = next((i.key for i in brief.ideas
                                 if i.key.split(":")[0] == p.idea), p.idea)
            dish = next((i.title.removeprefix("Signature: ") for i in brief.ideas
                         if i.key == idea_key and i.key.startswith("signature:")), None)
            session.add(CampaignSlot(
                campaign_id=camp.id, kind="post", phase=p.phase, post_at=_at(post_day, p.at),
                idea=idea_key, title=_fmt(p.title, client.area, menu, dish),
                shoot_slot_id=shoot_slot.id, brief_id=row.id))
    session.flush()
    session.refresh(camp)
    return camp, notes


# ---- progress -------------------------------------------------------------------------------

STATUS = {  # reel state -> what the calendar shows
    None: "to draft", "ingested": "to draft", "analyzed": "to draft", "drafted": "editor",
    "editor_review": "editor", "client_review": "with client",
    "changes_requested": "changes", "approved": "approved", "scheduled": "scheduled",
    "published": "live", "measured": "live",
}


def _aware(dt: datetime) -> datetime:
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def slot_status(slot: CampaignSlot) -> str:
    if slot.skipped:
        return "skipped"
    if slot.kind == "shoot":
        return "done" if _aware(slot.post_at) < datetime.now(UTC) else "planned"
    return STATUS.get(slot.reel.state if slot.reel else None, "editor")


def at_risk(slot: CampaignSlot, now: datetime | None = None) -> str | None:
    """Plain-language warning when a post is unlikely to go out on time."""
    if slot.kind != "post" or slot.skipped:
        return None
    now = now or datetime.now(UTC)
    left = _aware(slot.post_at) - now
    st = slot_status(slot)
    if st in ("scheduled", "live"):
        return None
    if left < timedelta(0):
        return "missed: post time has passed"
    if st == "to draft" and left < timedelta(days=2):
        return "not drafted and due within 2 days"
    if st in ("editor", "changes") and left < timedelta(days=1):
        return "still in editing and due within a day"
    if st == "with client" and left < timedelta(hours=12):
        return "waiting on client approval, due within 12 hours"
    if st == "approved" and left < timedelta(hours=2):
        return "approved but not scheduled"
    return None


def to_ics(camp: Campaign) -> str:
    def esc(t: str) -> str:
        return t.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace(
            "\n", "\\n")

    def stamp(dt: datetime) -> str:
        return _aware(dt).strftime("%Y%m%dT%H%M%SZ")

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//SocialMint//MintFlow//EN",
             "CALSCALE:GREGORIAN", f"X-WR-CALNAME:{esc(camp.name)}"]
    for s in camp.slots:
        if s.skipped:
            continue
        mins = 180 if s.kind == "shoot" else 15
        what = f"Shoot: {s.title}" if s.kind == "shoot" else f"Post: {s.title}"
        lines += ["BEGIN:VEVENT", f"UID:mintflow-slot-{s.id}@socialmint",
                  f"DTSTAMP:{stamp(datetime.now(UTC))}", f"DTSTART:{stamp(s.post_at)}",
                  f"DTEND:{stamp(_aware(s.post_at) + timedelta(minutes=mins))}",
                  f"SUMMARY:{esc(what)}",
                  f"DESCRIPTION:{esc((s.notes or '') + (' idea ' + s.idea if s.idea else ''))}",
                  "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
