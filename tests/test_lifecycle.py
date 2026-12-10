import pytest

from mintflow.db import init_db, make_engine, session_scope
from mintflow.lifecycle import InvalidTransition, ReelState
from mintflow.models import Client, Reel, Shoot


@pytest.fixture
def engine():
    e = make_engine("sqlite://")
    init_db(e)
    return e


def test_transition_logs_event(engine):
    with session_scope(engine) as s:
        reel = Reel(shoot=Shoot(client=Client(name="Cafe", slug="cafe"), label="v1"), title="r1")
        s.add(reel)
        reel.transition(ReelState.ANALYZED, actor="system")
        s.flush()
        assert reel.state == "analyzed"
        assert [(e.from_state, e.to_state) for e in reel.events] == [("ingested", "analyzed")]


def test_cannot_skip_client_approval(engine):
    with session_scope(engine) as s:
        reel = Reel(shoot=Shoot(client=Client(name="Cafe", slug="cafe"), label="v1"), title="r1")
        s.add(reel)
        with pytest.raises(InvalidTransition):
            reel.transition(ReelState.PUBLISHED, actor="editor")
