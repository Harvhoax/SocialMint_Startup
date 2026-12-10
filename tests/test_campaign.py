import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from mintflow.brief import Menu
from mintflow.campaign import (
    IST,
    at_risk,
    create_opening_campaign,
    plan_opening,
    slot_status,
    to_ics,
)
from mintflow.db import init_db, make_engine, session_scope
from mintflow.lifecycle import ReelState
from mintflow.models import CampaignSlot, Client, Reel, Shoot, ShootBrief

MENU = Menu.model_validate(json.loads(
    (Path(__file__).parents[1] / "eval" / "menu.example.json").read_text(encoding="utf-8")))
OPEN = date(2027, 1, 30)


def test_full_plan_feeds_every_post_from_an_earlier_shoot():
    shoots, posts, notes = plan_opening(OPEN, OPEN - timedelta(days=40), MENU, True)
    assert [s.spec.key for s in shoots] == ["setup", "tasting", "launch"]
    assert len(posts) == 14 and notes == []
    day = {s.spec.key: s.day for s in shoots}
    for s in shoots:
        for p in s.posts:
            post_day = OPEN + timedelta(days=p.offset)
            assert s.day <= post_day - timedelta(days=p.lead_days)
            assert p.idea in s.spec.families
    assert day["launch"] == OPEN
    launch_posts = [p for p in shoots[2].posts]
    assert [p.idea for p in launch_posts] == ["first_bite", "first_bite"]


def test_no_people_consent_swaps_reactions_for_ambience():
    shoots, posts, _ = plan_opening(OPEN, OPEN - timedelta(days=40), MENU, False)
    assert "first_bite" not in {p.idea for p, _ in posts}
    assert len(posts) == 14


def test_late_start_drops_what_cannot_be_made_and_says_so():
    shoots, posts, notes = plan_opening(OPEN, OPEN - timedelta(days=6), MENU, True)
    keys = [s.spec.key for s in shoots]
    assert "setup" not in keys                        # setup moved, then fed nothing
    tasting = next(s for s in shoots if s.spec.key == "tasting")
    assert tasting.day == OPEN - timedelta(days=5)    # moved to tomorrow
    offsets = sorted(p.offset for p, _ in posts)
    assert offsets[0] == -3                           # -5 needs a shoot by -6: impossible
    assert any("moved" in n for n in notes) and any("Dropped" in n for n in notes)
    assert all(OPEN + timedelta(days=o) > OPEN - timedelta(days=6) for o in offsets)


def test_after_opening_only_future_week_one_posts():
    shoots, posts, _ = plan_opening(OPEN, OPEN + timedelta(days=3), MENU, True)
    # tasting and launch shoots move to tomorrow (D+4); D+4 itself needs a day to edit
    assert {s.spec.key for s in shoots} == {"tasting", "launch"}
    assert sorted(p.offset for p, _ in posts) == [5, 7]


@pytest.fixture
def camp_world():
    engine = make_engine("sqlite://")
    init_db(engine)
    with session_scope(engine) as s:
        c = Client(name="Brew Cafe", slug="brew", area="Chembur")
        s.add(c)
        s.flush()
        camp, notes = create_opening_campaign(s, c, OPEN, OPEN - timedelta(days=40), MENU,
                                              None, True)
        cid = camp.id
    return engine, cid


def test_campaign_rows_briefs_and_distinct_ideas(camp_world):
    engine, cid = camp_world
    with session_scope(engine) as s:
        slots = s.scalars(select(CampaignSlot).where(CampaignSlot.campaign_id == cid)).all()
        shoots = [x for x in slots if x.kind == "shoot"]
        posts = [x for x in slots if x.kind == "post"]
        assert len(shoots) == 3 and len(posts) == 14
        assert len(s.scalars(select(ShootBrief)).all()) == 3
        sigs = [p.idea for p in posts if (p.idea or "").startswith("signature:")]
        assert len(sigs) == 3 and len(set(sigs)) == 3      # three different dishes
        for p in posts:  # a signature post's title names the dish its idea is about
            if (p.idea or "").startswith("signature:") and ":" in p.title:
                dish = p.title.split(": ", 1)[1].lower().replace(" ", "_")
                assert p.idea == f"signature:{dish}"
        first = min(posts, key=lambda p: p.post_at)
        assert first.title == "Something new is coming to Chembur"
        local = first.post_at.replace(tzinfo=UTC).astimezone(IST)
        assert (local.date(), local.hour) == (OPEN - timedelta(days=21), 19)
        assert all(p.shoot_slot_id in {x.id for x in shoots} for p in posts)


def test_status_and_risk_follow_the_linked_reel(camp_world):
    engine, cid = camp_world
    with session_scope(engine) as s:
        slot = s.scalars(select(CampaignSlot).where(CampaignSlot.kind == "post")
                         .order_by(CampaignSlot.post_at)).first()
        due = slot.post_at.replace(tzinfo=UTC)
        assert slot_status(slot) == "to draft"
        assert at_risk(slot, due - timedelta(days=5)) is None
        assert "not drafted" in at_risk(slot, due - timedelta(days=1))
        reel = Reel(shoot=Shoot(client=slot.campaign.client, label="x"), title=slot.title)
        s.add(reel)
        for st in [ReelState.ANALYZED, ReelState.DRAFTED, ReelState.EDITOR_REVIEW,
                   ReelState.CLIENT_REVIEW]:
            reel.transition(st, "t")
        s.flush()
        slot.reel_id = reel.id
        s.flush()
        s.refresh(slot)
        assert slot_status(slot) == "with client"
        assert "client approval" in at_risk(slot, due - timedelta(hours=3))
        assert "missed" in at_risk(slot, due + timedelta(minutes=1))
        for st in [ReelState.APPROVED, ReelState.SCHEDULED]:
            reel.transition(st, "t")
        assert at_risk(slot, due + timedelta(minutes=1)) is None
        slot.skipped = True
        assert slot_status(slot) == "skipped"


def test_ics_export(camp_world):
    engine, cid = camp_world
    from mintflow.models import Campaign

    with session_scope(engine) as s:
        ics = to_ics(s.get(Campaign, cid))
    assert ics.startswith("BEGIN:VCALENDAR\r\n") and ics.endswith("END:VCALENDAR\r\n")
    assert ics.count("BEGIN:VEVENT") == 17
    assert "SUMMARY:Shoot: Setup and exterior" in ics
    assert "Everything under ₹200" in ics
    assert "Shoot: Menu tasting (food ready\\, place dressed)" in ics   # commas escaped
    start = (datetime.combine(OPEN - timedelta(days=21), datetime.min.time())
             + timedelta(hours=13, minutes=30)).strftime("%Y%m%dT%H%M%SZ")
    assert f"DTSTART:{start}" in ics                                     # 19:00 IST in UTC
