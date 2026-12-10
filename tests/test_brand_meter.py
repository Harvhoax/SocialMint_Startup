import pytest
from sqlalchemy import select

from mintflow.approvals import BrandCheckFailed, handle_event, send_for_review
from mintflow.brand import BrandKit, blocking, check_plan, save_kit
from mintflow.drafting import apply_kit
from mintflow.editplan import Audio, Caption, Clip, EditPlan, Overlay
from mintflow.meter import classify, decide_quote, month_usage
from mintflow.models import Client, Contract, EditPlanRecord, Quote, Reel, RevisionRequest
from mintflow.planner import PlanRequest
from tests.test_approvals import FakeChannel, ev, world  # noqa: F401 (fixture)

KIT = BrandKit(words_avoid=["cheap"], prices={"Cold Coffee": 180}, max_discount_pct=20,
               offer_codes=["BREW10"], require_offer_code=True,
               music_licensed=["ok.mp3"], max_duration_s=30, closing_text="Brew Cafe",
               caption={"highlight": "#2EC4B6"})


def plan(captions=(), overlays=(), track=None):
    return EditPlan(clips=[Clip(asset=1, in_s=0, out_s=6, role="hook")],
                    captions=[Caption(start_s=0, end_s=1, text=t) for t in captions],
                    overlays=list(overlays), audio=Audio(track=track))


def codes(checks):
    return sorted(c.code for c in checks)


def test_clean_plan_passes():
    p = plan(["Cold coffee sirf ₹180"], [Overlay(type="offer_code", at_s=4, value="brew10")],
             track="music/ok.mp3")
    assert check_plan(p, KIT) == []


def test_brand_violations_are_caught():
    p = plan(["Sabse cheap coffee", "Only Rs 99!", "30% off today"],
             [Overlay(type="offer_code", at_s=4, value="FAKE50")], track="hit_song.mp3")
    assert codes(check_plan(p, KIT)) == ["discount_too_high", "music_unlicensed",
                                         "offer_code_unknown", "price_unknown", "word_avoided"]
    assert len(blocking(check_plan(p, KIT))) == 5


def test_missing_code_and_no_kit():
    assert codes(check_plan(plan(), KIT)) == ["offer_code_missing"]
    assert [c.level for c in check_plan(plan(), None)] == ["warn"]


def test_word_match_is_whole_word():
    assert check_plan(plan(["cheapest? no, cheaply made? no"],
                           [Overlay(type="offer_code", at_s=4, value="BREW10")]), KIT) == []


def test_kit_fills_blanks_but_not_editor_choices():
    req, style = apply_kit(PlanRequest(), None, KIT)
    assert (req.offer_code, req.closing_text, style.highlight) == ("BREW10", "Brew Cafe",
                                                                   "#2EC4B6")
    req, _ = apply_kit(PlanRequest(offer_code="OWN"), None, KIT)
    assert req.offer_code == "OWN"


def test_kit_rejects_bad_caption_keys():
    with pytest.raises(ValueError):
        BrandKit(caption={"colour": "#FFFFFF"})
    with pytest.raises(ValueError):
        BrandKit(caption={"primary": "white"})


def test_send_blocked_by_failed_check(world):  # noqa: F811
    engine, settings, code = world
    from mintflow.db import session_scope

    with session_scope(engine) as s:
        client = s.scalar(select(Client))
        client.telegram_chat_id = "42"
        rec = s.scalars(select(EditPlanRecord)).first()
        rec.checks = [{"level": "error", "code": "price_unknown", "message": "₹99 bad"}]
        reel = s.scalar(select(Reel))
        ch = FakeChannel()
        with pytest.raises(BrandCheckFailed, match="99"):
            send_for_review(s, reel, ch, "editor")
        assert ch.sent == [] and reel.state == "drafted"
        assert send_for_review(s, reel, ch, "editor", force=True) == 2
        assert any("despite brand check" in (e.reason or "") for e in reel.events)


def _reel_in_review(s, settings):
    client = s.scalar(select(Client))
    client.telegram_chat_id = "42"
    reel = s.scalar(select(Reel))
    send_for_review(s, reel, FakeChannel(), "editor")
    return client, reel


def _round(s, settings, reel, text):
    ch = FakeChannel()
    handle_event(s, ev("change", reel_id=reel.id), ch, settings)
    out = handle_event(s, ev("text", text=text, reel_id=reel.id), ch, settings)
    req = s.scalars(select(RevisionRequest).order_by(RevisionRequest.id.desc())).first()
    req.status, reel.state = "confirmed", "client_review"  # editor fixed it, re-sent
    return req, out.reply


def test_meter_counts_rounds_and_drafts_quotes(world):  # noqa: F811
    engine, settings, _ = world
    from mintflow.db import session_scope

    with session_scope(engine) as s:
        client, reel = _reel_in_review(s, settings)
        s.add(Contract(client_id=client.id, name="Starter", reels_per_month=8,
                       included_rounds=2, extra_round_price=500, extra_reel_price=2500))
        s.flush()
        r1, reply1 = _round(s, settings, reel, "music slow karo")
        r2, _ = _round(s, settings, reel, "0:03 wala shot hata do")
        r3, reply3 = _round(s, settings, reel, "caption badal do")
        assert [r.scope for r in (r1, r2, r3)] == ["included", "included", "over_allowance"]
        assert "beyond" not in reply1 and "beyond what your plan includes" in reply3
        q = s.scalar(select(Quote))
        assert (q.kind, q.amount, q.status) == ("extra_round", 500, "draft")
        assert "₹500" in q.text and "Starter" in q.text

        r4, _ = _round(s, settings, reel, "ek aur reel bana do for weekend")
        assert r4.scope == "new_scope"
        assert s.scalar(select(Quote).where(Quote.revision_request_id == r4.id)).amount == 2500
        assert classify(s, r3).id == q.id  # idempotent, no duplicate quote

        decide_quote(q, accepted=True)
        with pytest.raises(ValueError):
            decide_quote(q, accepted=False)
        u = month_usage(s, client, q.created_at.year, q.created_at.month)
        assert u["reels"] == 1 and u["reels_allowed"] == 8
        assert u["rounds"] == {"included": 2, "over_allowance": 1, "new_scope": 1}
        assert u["accepted_value"] == 500


def test_rejected_round_does_not_count(world):  # noqa: F811
    engine, settings, _ = world
    from mintflow.db import session_scope

    with session_scope(engine) as s:
        client, reel = _reel_in_review(s, settings)
        s.add(Contract(client_id=client.id, name="S", reels_per_month=4, included_rounds=1,
                       extra_round_price=500, extra_reel_price=2500))
        s.flush()
        r1, _ = _round(s, settings, reel, "music slow karo")
        r1.status = "rejected"  # parser misread; editor rejected it
        r2, _ = _round(s, settings, reel, "music slow karo")
        assert r2.scope == "included"


def test_no_contract_is_not_metered(world):  # noqa: F811
    engine, settings, _ = world
    from mintflow.db import session_scope

    with session_scope(engine) as s:
        _, reel = _reel_in_review(s, settings)
        r, reply = _round(s, settings, reel, "music slow karo")
        assert r.scope == "included" and "not metered" in r.scope_reason
        assert s.scalar(select(Quote)) is None


def test_save_kit_upserts(world):  # noqa: F811
    engine, _, _ = world
    from mintflow.brand import get_kit
    from mintflow.db import session_scope

    with session_scope(engine) as s:
        c = s.scalar(select(Client))
        save_kit(s, c, KIT)
        save_kit(s, c, BrandKit(words_avoid=["x"]))
        assert get_kit(s, c).words_avoid == ["x"]
