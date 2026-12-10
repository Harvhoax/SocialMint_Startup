from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from mintflow.db import init_db, make_engine, session_scope
from mintflow.footfall import issue_code, redeem
from mintflow.lifecycle import ReelState
from mintflow.models import (
    Client,
    Consent,
    EditPlanRecord,
    Reel,
    ReelEvent,
    RevisionRequest,
    Shoot,
    WorkLog,
)
from mintflow.pilot import has_consent, load_baseline, pilot_report, to_markdown
from mintflow.publish.scheduler import schedule

BASELINE = (
    "reel,client,shoot_date,editing_hours,sent_for_approval,approved_on,revision_rounds,"
    "notes\n"
    """r1,brew,2026-11-01,6,2026-11-02,2026-11-08,3,
r2,brew,2026-11-05,4,2026-11-06,2026-11-10,1,
,,,,,,,
r3,brew,2026-11-09,,bad date,2026-11-12,,
""")

STEPS = [ReelState.ANALYZED, ReelState.DRAFTED, ReelState.EDITOR_REVIEW,
         ReelState.CLIENT_REVIEW, ReelState.APPROVED, ReelState.SCHEDULED,
         ReelState.PUBLISHED]


def _reel(s, client, title, approve_after_h, minutes, rounds=0):
    reel = Reel(shoot=Shoot(client=client, label="v"), title=title)
    s.add(reel)
    for st in STEPS:
        reel.transition(st, "t")
    s.flush()
    t0 = datetime(2026, 12, 1, 10, tzinfo=UTC)
    for e in reel.events:
        e.at = t0 + timedelta(hours=approve_after_h) if e.to_state in (
            "approved", "scheduled", "published") else t0
    s.add(WorkLog(reel_id=reel.id, actor="e", activity="edit", minutes=minutes))
    for i in range(rounds):
        s.add(RevisionRequest(reel_id=reel.id, round=i + 1, source="text",
                              status="confirmed", scope="included"))
    s.add(RevisionRequest(reel_id=reel.id, round=rounds + 1, source="text",
                          status="rejected"))  # misread: never counts
    s.flush()
    return reel


@pytest.fixture
def world(tmp_path):
    engine = make_engine("sqlite://")
    init_db(engine)
    base = tmp_path / "baseline.csv"
    base.write_text(BASELINE, encoding="utf-8")
    with session_scope(engine) as s:
        brew = Client(name="Brew Cafe", slug="brew")
        other = Client(name="Other Cafe", slug="other")
        r1 = _reel(s, brew, "Opening", approve_after_h=12, minutes=90, rounds=1)
        _reel(s, brew, "Menu", approve_after_h=36, minutes=150)
        _reel(s, other, "Private", approve_after_h=2, minutes=30)
        s.add(Consent(client_id=brew.id, kind="results", granted_by="Owner"))
        s.flush()
        oc = issue_code(s, brew, "BREW10", r1)
        redeem(s, brew, oc.code, "x")
        redeem(s, brew, oc.code, "x")
    return engine, base


def test_baseline_parsing_skips_blanks_and_bad_dates(world):
    _, base = world
    rows = load_baseline(base)
    assert len(rows) == 3
    assert [r.approval_days for r in rows] == [6.0, 4.0, None]
    assert [r.editing_hours for r in rows] == [6.0, 4.0, None]


def test_pilot_metrics_vs_baseline(world):
    engine, base = world
    with session_scope(engine) as s:
        rep = pilot_report(s, base, shareable=False)
    m = {x.name.split(" (")[0]: x for x in rep.metrics}
    hours = m["Editor hours per reel"]
    assert (hours.baseline, hours.pilot, hours.n_pilot) == (5.0, 1.5, 3)   # 30/90/150 min
    assert hours.change_pct == -70.0
    appr = m["Approval turnaround"]
    assert (appr.baseline, appr.pilot) == (5.0, 0.5)                         # 2/12/36 h
    rounds = m["Revision rounds per approved reel"]
    assert (rounds.baseline, rounds.pilot) == (2.0, 0.33)                    # rejected excluded
    visits = m["Counter visits per published reel"]
    assert (visits.baseline, visits.pilot) == (None, 0.67)


def test_shareable_report_needs_results_consent(world):
    engine, base = world
    with session_scope(engine) as s:
        rep = pilot_report(s, base, shareable=True)
        assert rep.clients == ["Brew Cafe"] and rep.excluded == ["Other Cafe"]
        assert {r.title for r in rep.reels} == {"Opening", "Menu"}
        c = s.scalar(select(Consent))
        c.revoked_at = datetime.now(UTC)
        s.flush()
        assert pilot_report(s, base, shareable=True).clients == []
    md = to_markdown(rep)
    assert "| Editor hours per reel (median) | 5 h | 2 h | -60% |" in md  # brew: 90/150 min
    assert "Other Cafe" in md and "early signals" in md


def test_posting_needs_footage_consent(tmp_path):
    from mintflow.config import Settings

    engine = make_engine("sqlite://")
    init_db(engine)
    with session_scope(engine) as s:
        c = Client(name="Brew", slug="brew")
        reel = Reel(shoot=Shoot(client=c, label="v"), title="t")
        s.add(reel)
        for st in STEPS[:5]:
            reel.transition(st, "t")
        s.flush()
        rec = EditPlanRecord(reel_id=reel.id, version=1, variant="A", plan={}, author="t")
        s.add(rec)
        s.flush()
        reel.approved_plan_id = rec.id
        with pytest.raises(ValueError, match="footage consent"):
            schedule(s, reel, datetime.now(UTC), "hi", Settings(), "e")
        s.add(Consent(client_id=c.id, kind="footage", granted_by="Owner"))
        s.flush()
        assert has_consent(s, c, "footage")
        with pytest.raises(ValueError, match="no rendered video"):  # consent passes now
            schedule(s, reel, datetime.now(UTC), "hi", Settings(), "e")
        assert s.scalar(select(ReelEvent).where(ReelEvent.to_state == "scheduled")) is None
