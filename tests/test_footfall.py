from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from mintflow.brand import BrandKit, check_plan
from mintflow.db import init_db, make_engine, session_scope
from mintflow.editplan import Clip, EditPlan, Overlay
from mintflow.footfall import (
    PinLock,
    check_pin,
    client_report,
    device_class,
    hash_pin,
    issue_code,
    make_link,
    normalise,
    qr_png,
    record_click,
    redeem,
    whatsapp_target,
)
from mintflow.models import Client, Post, Reel, Shoot


@pytest.fixture
def world():
    engine = make_engine("sqlite://")
    init_db(engine)
    with session_scope(engine) as s:
        c = Client(name="Brew Cafe", slug="brew")
        s.add(Reel(shoot=Shoot(client=c, label="v"), title="Opening"))
        s.add(Client(name="Other Cafe", slug="other"))
    return engine


def test_codes_are_per_reel_readable_and_stable(world):
    with session_scope(world) as s:
        c, reel = s.scalar(select(Client)), s.scalar(select(Reel))
        a = issue_code(s, c, "brew10", reel)
        assert a.code.startswith("BREW10-") and len(a.code) == 10
        assert not set(a.code[7:]) & set("01OIL")
        assert issue_code(s, c, "BREW10", reel).id == a.id   # same reel, same code
        assert issue_code(s, c, "BREW10", label="table tent").id != a.id


def test_normalise_fixes_only_the_suffix():
    assert normalise(" brew10-k0q ") == "BREW10-KOQ"
    assert normalise("brew10_k1q") == "BREW10-KIQ"
    assert normalise("BREW10") == "BREW10"


def test_per_reel_code_passes_brand_check():
    kit = BrandKit(offer_codes=["BREW10"])
    plan = EditPlan(clips=[Clip(asset=1, in_s=0, out_s=5, role="hook")],
                    overlays=[Overlay(type="offer_code", at_s=4, value="BREW10-K7Q")])
    assert check_plan(plan, kit) == []
    plan.overlays[0].value = "FAKE10-K7Q"
    assert [c.code for c in check_plan(plan, kit)] == ["offer_code_unknown"]


def test_redeem_rules(world):
    with session_scope(world) as s:
        c, reel = s.scalar(select(Client).where(Client.slug == "brew")), s.scalar(select(Reel))
        other = s.scalar(select(Client).where(Client.slug == "other"))
        oc = issue_code(s, c, "BREW10", reel)
        oc.max_redemptions = 2
        r = redeem(s, c, oc.code.lower(), "staff:asha", bill_amount=540, party_size=3)
        assert r.ok and "Visit #1" in r.message and "Opening" in r.message
        assert not redeem(s, other, oc.code, "x").ok            # another cafe's code
        assert not redeem(s, c, "NOPE-123", "x").ok
        assert not redeem(s, c, oc.code, "x", bill_amount=-5).ok
        assert redeem(s, c, oc.code, "x").ok
        assert "limit" in redeem(s, c, oc.code, "x").message
        old = issue_code(s, c, "OLD5", label="flyer",
                         valid_until=datetime.now(UTC) - timedelta(days=1))
        assert "expired" in redeem(s, c, old.code, "x").message


def test_pin_hash_and_lock():
    h = hash_pin("4821")
    assert "4821" not in h and check_pin(h, "4821") and not check_pin(h, "4822")
    assert not check_pin(None, "4821")
    with pytest.raises(ValueError):
        hash_pin("12ab")
    lock = PinLock(tries=2, lock_s=60)
    lock.fail("brew", 0)
    lock.fail("brew", 1)
    assert lock.locked("brew", 2) and not lock.locked("brew", 70)


def test_links_qr_and_bot_clicks(world, tmp_path):
    assert whatsapp_target("+91 98200 12345", "Hi! Code BREW10-K7Q") == \
        "https://wa.me/919820012345?text=Hi%21%20Code%20BREW10-K7Q"
    with pytest.raises(ValueError):
        whatsapp_target("98200", "x")
    assert device_class("WhatsApp/2.23 A") == "bot"
    assert device_class("Mozilla/5.0 (Linux; Android 14) Mobile") == "mobile"
    with session_scope(world) as s:
        c = s.scalar(select(Client))
        oc = issue_code(s, c, "BREW10", s.scalar(select(Reel)))
        link = make_link(s, c, "maps", "https://maps.app.goo.gl/x", oc)
        assert make_link(s, c, "maps", "https://maps.app.goo.gl/x", oc).id == link.id
        with pytest.raises(ValueError):
            make_link(s, c, "url", "javascript:alert(1)")
        record_click(s, link, "Mozilla/5.0 (iPhone) Mobile")
        record_click(s, link, "facebookexternalhit/1.1")
    png = qr_png("https://example.test/r/abc", tmp_path / "q.png")
    assert png.read_bytes()[:4] == b"\x89PNG"


def test_report_counts_visits_not_bots(world):
    now = datetime.now(UTC)
    with session_scope(world) as s:
        c, reel = s.scalar(select(Client)), s.scalar(select(Reel))
        oc = issue_code(s, c, "BREW10", reel)
        link = make_link(s, c, "maps", "https://maps.app.goo.gl/x", oc)
        for ua in ("Mobile Android", "Mobile iPhone", "WhatsApp/2"):
            record_click(s, link, ua)
        redeem(s, c, oc.code, "x", bill_amount=400, party_size=2)
        redeem(s, c, oc.code, "x")
        s.add(Post(reel_id=reel.id, edit_plan_id=1, client_id=c.id, caption="x",
                   scheduled_at=now, status="published", created_by="t",
                   published_at=now, insights={"reach": 1000, "views": 2500}))
        s.flush()
        rep = client_report(s, c, now.year, now.month)
        [row] = rep.rows
        assert (row.visits, row.clicks, row.people, row.bill_total) == (2, 2, 3, 400)
        assert row.visits_per_1k_reach == 2.0 and rep.visits == 2
        nxt = now + timedelta(days=32)
        assert client_report(s, c, nxt.year, nxt.month).visits == 0


def test_public_app_redirect_and_redeem_page(monkeypatch, tmp_path):
    db = tmp_path / "pub.db"
    monkeypatch.setenv("MINTFLOW_DATABASE_URL", f"sqlite:///{db.as_posix()}")
    import importlib

    import mintflow.public as public

    public = importlib.reload(public)
    with session_scope(public.engine) as s:
        c = Client(name="Brew Cafe", slug="brew", redeem_pin_hash=hash_pin("4821"))
        s.add(c)
        s.flush()
        oc = issue_code(s, c, "BREW10", label="tent")
        code, slug = oc.code, make_link(s, c, "maps", "https://maps.app.goo.gl/x", oc).slug
        s.add(Client(name="No Pin", slug="nopin"))
    web = TestClient(public.app)
    r = web.get(f"/r/{slug}", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://maps.app.goo.gl/x"
    assert r.headers["x-robots-tag"].startswith("noindex")
    assert web.get("/r/zzzzzz").status_code == 404
    assert web.get("/redeem/nopin").status_code == 404     # no PIN set: page doesn't exist
    assert web.get("/docs").status_code == 404 and web.get("/reels/1").status_code == 404
    import re

    def nonce(html):
        return re.search(r'name="nonce" value="([^"]+)"', html).group(1)

    page = web.get("/redeem/brew")
    form = {"code": code.lower(), "pin": "4821", "bill": "₹1,200", "people": "4",
            "nonce": nonce(page.text)}
    ok = web.post("/redeem/brew", data=form)
    assert ok.status_code == 200 and "Visit #1" in ok.text
    again = web.post("/redeem/brew", data=form)  # browser refresh re-sends the same form
    assert again.status_code == 409 and "already sent" in again.text
    form["nonce"] = nonce(ok.text)
    for _ in range(5):
        assert web.post("/redeem/brew", data={**form, "pin": "0000"}).status_code == 403
    assert web.post("/redeem/brew", data=form).status_code == 429  # locked even with right PIN


def test_refresh_does_not_log_the_same_visit_twice(world):
    with session_scope(world) as s:
        c, reel = s.scalar(select(Client).where(Client.slug == "brew")), s.scalar(select(Reel))
        oc = issue_code(s, c, "BREW10", reel)
        assert redeem(s, c, oc.code, "x", bill_amount=640, party_size=2).ok
        again = redeem(s, c, oc.code, "x", bill_amount=640, party_size=2)
        assert not again.ok and "a moment ago" in again.message
        assert redeem(s, c, oc.code, "x", bill_amount=300, party_size=1).ok  # another table
        assert redeem(s, c, oc.code, "x").ok and redeem(s, c, oc.code, "x").ok  # no bill


def test_month_report_uses_india_time(world):
    from mintflow.models import Redemption

    with session_scope(world) as s:
        c, reel = s.scalar(select(Client).where(Client.slug == "brew")), s.scalar(select(Reel))
        oc = issue_code(s, c, "BREW10", reel)
        # 1 Dec 01:00 IST is still 30 Nov in UTC; the cafe counts it in December
        s.add(Redemption(code_id=oc.id, source="counter", recorded_by="x",
                         at=datetime(2026, 11, 30, 19, 30, tzinfo=UTC)))
        s.flush()
        assert client_report(s, c, 2026, 12).visits == 1
        assert client_report(s, c, 2026, 11).visits == 0


def test_head_requests_are_not_clicks(monkeypatch, tmp_path):
    monkeypatch.setenv("MINTFLOW_DATABASE_URL", f"sqlite:///{(tmp_path / 'h.db').as_posix()}")
    import importlib

    import mintflow.public as public
    from mintflow import config
    from mintflow.models import Click

    config.get_settings.cache_clear()
    public = importlib.reload(public)
    with session_scope(public.engine) as s:
        c = Client(name="Brew Cafe", slug="brew")
        s.add(c)
        s.flush()
        slug = make_link(s, c, "maps", "https://maps.app.goo.gl/x").slug
    web = TestClient(public.app)
    assert web.head(f"/r/{slug}", follow_redirects=False).status_code == 405
    web.get(f"/r/{slug}", headers={"user-agent": "Mobile Android"}, follow_redirects=False)
    with session_scope(public.engine) as s:
        assert len(s.scalars(select(Click)).all()) == 1
    config.get_settings.cache_clear()


def test_whatsapp_webhook_is_on_the_public_app_and_signed(monkeypatch, tmp_path):
    monkeypatch.setenv("MINTFLOW_DATABASE_URL", f"sqlite:///{(tmp_path / 'w.db').as_posix()}")
    monkeypatch.setenv("MINTFLOW_WHATSAPP_APP_SECRET", "s3cret")
    monkeypatch.setenv("MINTFLOW_WHATSAPP_VERIFY_TOKEN", "vt")
    import importlib

    from mintflow import config

    config.get_settings.cache_clear()
    import mintflow.public as public

    public = importlib.reload(public)
    web = TestClient(public.app)
    ok = web.get("/webhooks/whatsapp", params={"hub.mode": "subscribe",
                                               "hub.verify_token": "vt", "hub.challenge": "42"})
    assert ok.status_code == 200 and ok.text == "42"
    assert web.post("/webhooks/whatsapp", content=b"{}",
                    headers={"x-hub-signature-256": "sha256=bad"}).status_code == 401
    config.get_settings.cache_clear()
