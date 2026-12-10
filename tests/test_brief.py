import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from mintflow.brand import BrandKit
from mintflow.brief import (
    BriefRequest,
    Menu,
    idea_performance,
    make_brief,
    rewrite_hooks,
    score_ideas,
    to_markdown,
)
from mintflow.db import init_db, make_engine, session_scope
from mintflow.footfall import issue_code, redeem
from mintflow.lifecycle import ReelState
from mintflow.models import Client, Reel, Shoot

MENU = Menu.model_validate(json.loads(
    (Path(__file__).parents[1] / "eval" / "menu.example.json").read_text(encoding="utf-8")))
KIT = BrandKit(prices={"Cold Coffee": 180, "Classic Bun Maska": 90, "Combo": 249,
                       "Masala Chai": 60, "Cheese Toastie": 160, "Brownie": 120},
               offer_codes=["BREW10"], words_avoid=["best"])


def req(**kw):
    return BriefRequest(cafe="Brew Cafe", area="Chembur", shoot_date=date(2026, 12, 14),
                        **kw)


def test_brief_has_ideas_shots_and_ordered_schedule():
    b = make_brief(req(reels=6), MENU, KIT)
    keys = [i.key for i in b.ideas]
    assert len(keys) == 6 and keys[0] == "signature:cold_coffee"
    assert "first_bite" not in keys          # no people consent -> no people ideas
    shot_keys = {s.key for s in b.shots}
    assert all(k in shot_keys for i in b.ideas for k in i.shots)  # every shot is planned
    assert len(shot_keys) == len(b.shots)                          # no duplicates
    times = [s.start for s in b.schedule]
    assert times == sorted(times) and times[0] == "09:00"
    locs = [s.what.split()[0] for s in b.schedule[1:-1]]
    assert locs[0] == "Exterior" or "Food" in locs[0]   # light-first ordering
    # owner story fills the 5th slot, so the brief warns about releases; nothing else
    assert b.warnings == ["Some shots show people: get signed releases first"]


def test_people_ideas_only_with_consent_and_owner_story_warns():
    b = make_brief(req(reels=12, people_consent=True), MENU, KIT)
    keys = [i.key for i in b.ideas]
    assert "first_bite" in keys and "owner_story" in keys
    b2 = make_brief(req(reels=12), MENU, KIT)
    assert "owner_story" in [i.key for i in b2.ideas]
    assert any("releases" in w for w in b2.warnings)


def test_countdown_only_before_opening_and_under_price():
    b = make_brief(req(reels=12, opening_date=date(2026, 12, 20)), MENU, KIT)
    assert b.ideas[0].key == "opening_countdown"   # only postable before opening
    cd = b.ideas[0]
    assert cd.title == "6 days to opening"
    assert "opening_countdown" not in [i.key for i in make_brief(
        req(reels=12, opening_date=date(2026, 12, 1)), MENU, KIT).ideas]
    under = next(i for i in b.ideas if i.key == "under_price")
    assert under.title == "Everything under ₹200"


def test_price_mismatch_and_brand_words_are_flagged():
    kit = KIT.model_copy(update={"prices": {**KIT.prices, "Cold Coffee": 200},
                                 "words_avoid": ["smooth"]})
    b = make_brief(req(reels=3, seed=1), MENU, kit)
    assert any("Cold Coffee: menu says ₹180, brand kit says ₹200" in w for w in b.warnings)
    md = to_markdown(b)
    assert "## Schedule" in md and "☐" in md and "Check first" in md


def test_deterministic_for_same_cafe_and_date():
    a, b = make_brief(req(), MENU, KIT), make_brief(req(), MENU, KIT)
    assert [i.hook for i in a.ideas] == [i.hook for i in b.ideas]


def test_ranking_prefers_ideas_that_brought_visits():
    b = make_brief(req(reels=12), MENU, KIT)
    ideas = b.ideas
    everyone = {"ambience_tour": (4, 20), "signature": (4, 4)}
    mine = {"ambience_tour": (2, 12)}
    score_ideas(ideas, mine, everyone)
    assert ideas[0].key == "ambience_tour" and "2 of your reels" in ideas[0].evidence
    assert ideas[1].key.startswith("signature:") and "other cafes" in ideas[1].evidence
    assert ideas[-1].evidence is None  # unproven ideas keep library order, after proven


def test_idea_performance_counts_only_published_reels():
    engine = make_engine("sqlite://")
    init_db(engine)
    with session_scope(engine) as s:
        c = Client(name="Brew", slug="brew")
        live = Reel(shoot=Shoot(client=c, label="v"), title="a", idea="signature:cold_coffee")
        draft = Reel(shoot=Shoot(client=c, label="v"), title="b", idea="owner_story")
        s.add_all([live, draft])
        for st in [ReelState.ANALYZED, ReelState.DRAFTED, ReelState.EDITOR_REVIEW,
                   ReelState.CLIENT_REVIEW, ReelState.APPROVED, ReelState.PUBLISHED]:
            live.transition(st, "t")
        draft.transition(ReelState.ANALYZED, "t")
        s.flush()
        oc = issue_code(s, c, "BREW10", live)
        for _ in range(3):
            redeem(s, c, oc.code, "x")
        oc2 = issue_code(s, c, "BREW10", draft)
        redeem(s, c, oc2.code, "x")
        assert idea_performance(s, c.id) == {"signature": (1, 3)}
        assert idea_performance(s) == {"signature": (1, 3)}


def test_ollama_rewrite_is_optional_and_validated():
    b = make_brief(req(reels=2), MENU, KIT)
    old = [i.hook for i in b.ideas]

    def ok(request):
        return httpx.Response(200, json={"message": {"content": json.dumps(
            {"hooks": ["Pehla sip, phir pyaar", "Chalo andar"]})}})

    out = rewrite_hooks(b, "http://x", "m", httpx.Client(transport=httpx.MockTransport(ok)))
    assert [i.hook for i in out.ideas] == ["Pehla sip, phir pyaar", "Chalo andar"]
    assert out.author == "ollama:m"

    b2 = make_brief(req(reels=2), MENU, KIT)

    def bad(request):
        return httpx.Response(200, json={"message": {"content": '{"hooks": ["only one"]}'}})

    out2 = rewrite_hooks(b2, "http://x", "m", httpx.Client(transport=httpx.MockTransport(bad)))
    assert [i.hook for i in out2.ideas] == old and out2.author == "rules-v1"


def test_menu_rejects_unknown_fields():
    with pytest.raises(ValueError):
        Menu.model_validate({"items": [{"name": "x", "cost": 1}]})
