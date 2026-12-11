import subprocess
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from mintflow.brand import BrandKit, save_kit
from mintflow.config import Settings
from mintflow.db import init_db, make_engine, session_scope
from mintflow.lifecycle import ReelState
from mintflow.models import Client, Draft, EditPlanRecord, Post, Reel, Shoot
from mintflow.publish.instagram import InstagramClient, InstagramError
from mintflow.publish.scheduler import (
    build_caption,
    cancel,
    mark_published,
    preflight,
    publish_due,
    refresh_insights,
    schedule,
)

TOKEN = "IGAAsecret-token"


class FakeGraph:
    """Minimal Instagram Graph API: containers, resumable upload, publish."""

    def __init__(self, statuses=("IN_PROGRESS", "FINISHED"), fail_publish=None):
        self.calls: list[str] = []
        self.statuses = list(statuses)
        self.fail_publish = fail_publish
        self.uploaded = 0
        self.published = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {request.url.host}{path}")
        assert TOKEN in request.headers["Authorization"]
        if path.endswith("/media") and request.method == "POST":
            return httpx.Response(200, json={"id": "C1", "uri":
                                  "https://rupload.facebook.com/ig-api-upload/v21.0/C1"})
        if request.url.host == "rupload.facebook.com":
            assert request.headers["offset"] == "0"
            self.uploaded = int(request.headers["file_size"])
            return httpx.Response(200, json={"success": True})
        if path.endswith("/C1"):
            return httpx.Response(200, json={"status_code": self.statuses.pop(0)
                                             if len(self.statuses) > 1 else self.statuses[0]})
        if path.endswith("/media_publish"):
            if self.fail_publish:
                code, body = self.fail_publish
                self.fail_publish = None
                return httpx.Response(code, json=body)
            self.published += 1
            return httpx.Response(200, json={"id": "M1"})
        if path.endswith("/M1"):
            return httpx.Response(200, json={"permalink": "https://www.instagram.com/reel/abc/"})
        if path.endswith("/M1/insights"):
            return httpx.Response(200, json={"data": [
                {"name": "reach", "values": [{"value": 812}]},
                {"name": "saved", "total_value": {"value": 31}}]})
        return httpx.Response(404, json={"error": {"message": f"unknown {path}"}})


def ig_for(graph):
    return lambda client: InstagramClient(TOKEN, "1784", http=httpx.Client(
        transport=httpx.MockTransport(graph)))


@pytest.fixture
def video(tmp_path):
    out = tmp_path / "reel.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "color=c=teal:s=1080x1920:d=4", "-f", "lavfi", "-i", "sine=duration=4",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(out)], check=True)
    return out


@pytest.fixture
def world(tmp_path, video):
    engine = make_engine("sqlite://")
    init_db(engine)
    settings = Settings(storage_dir=tmp_path, instagram_tokens={"brew": TOKEN})
    with session_scope(engine) as s:
        client = Client(name="Brew Cafe", slug="brew", instagram_user_id="1784")
        reel = Reel(shoot=Shoot(client=client, label="v", consent_on_file=True), title="Opening")
        s.add(reel)
        for st in (ReelState.ANALYZED, ReelState.DRAFTED, ReelState.EDITOR_REVIEW,
                   ReelState.CLIENT_REVIEW):
            reel.transition(st, "t")
        s.flush()
        plan = {"clips": [{"asset": 1, "in_s": 0, "out_s": 4, "role": "hook"}],
                "overlays": [{"type": "offer_code", "at_s": 3, "value": "BREW10"}]}
        rec = EditPlanRecord(reel_id=reel.id, version=1, variant="B", strategy="x", plan=plan,
                             author="t")
        s.add(rec)
        s.flush()
        s.add(Draft(edit_plan_id=rec.id, video_path=str(video), duration_s=4))
        reel.approved_plan_id = rec.id
        reel.transition(ReelState.APPROVED, "client")
        save_kit(s, client, BrandKit(words_avoid=["cheap"], prices={"Cold Coffee": 180},
                                     hashtags=["mumbaicafe", "#Chembur"],
                                     caption_footer="Open 8am-11pm"))
    return engine, settings


def test_caption_builder_dedupes_tags():
    kit = BrandKit(hashtags=["mumbaicafe", "#Chembur", "chembur"], caption_footer="Open daily")
    cap = build_caption("Naya cafe! #MumbaiCafe", kit, "BREW10")
    assert cap.endswith("#Chembur")
    assert "Show code BREW10" in cap and "Open daily" in cap
    assert cap.lower().count("#mumbaicafe") == 1


def test_preflight_catches_limits(video, tmp_path):
    kit = BrandKit(words_avoid=["cheap"])
    s = Settings()
    assert preflight(video, "ok", kit, s) == []
    errs = {c.code for c in preflight(video, "cheap " + "#t " * 31 + "x" * 2200, kit, s)}
    assert errs == {"caption_too_long", "too_many_hashtags", "word_avoided"}
    assert {c.code for c in preflight(tmp_path / "nope.mp4", "ok", None, s)} == {"video_missing"}


def test_schedule_and_publish_via_api(world):
    engine, settings = world
    graph = FakeGraph()
    with session_scope(engine) as s:
        reel = s.scalar(select(Reel))
        post = schedule(s, reel, datetime.now(UTC) + timedelta(hours=1), "Opening day!",
                        settings, "editor")
        assert (post.mode, reel.state) == ("api", "scheduled")
        assert "Show code BREW10" in post.caption and "#mumbaicafe" in post.caption
        assert publish_due(s, settings, ig_for(graph)) == []  # not due yet
        later = datetime.now(UTC) + timedelta(hours=2)
        [done] = publish_due(s, settings, ig_for(graph), now=later, sleep=lambda _: None)
        assert done.status == "published" and done.media_id == "M1"
        assert done.permalink == "https://www.instagram.com/reel/abc/"
        assert reel.state == "published" and graph.uploaded > 1000
        done.published_at = datetime.now(UTC) - timedelta(days=2)
        assert refresh_insights(s, settings, ig_for(graph)) == 1
        assert done.insights == {"reach": 812, "saved": 31}
        assert refresh_insights(s, settings, ig_for(graph)) == 0  # once a day


def test_retryable_failure_then_success_never_double_posts(world):
    engine, settings = world
    graph = FakeGraph(fail_publish=(500, {"error": {"message": "temporarily down",
                                                    "is_transient": True}}))
    with session_scope(engine) as s:
        reel = s.scalar(select(Reel))
        post = schedule(s, reel, datetime.now(UTC), "Hi", settings, "editor")
        publish_due(s, settings, ig_for(graph), sleep=lambda _: None)
        assert (post.status, post.attempts, post.container_id) == ("scheduled", 1, "C1")
        assert TOKEN not in (post.error or "")
        # Instagram actually published it despite the error: the retry must not post again
        graph.statuses = ["PUBLISHED"]
        publish_due(s, settings, ig_for(graph), now=datetime.now(UTC) + timedelta(hours=1))
        assert post.status == "published" and graph.published == 0
        assert sum(c.startswith("POST graph") and c.endswith("/media")
                   for c in graph.calls) == 1  # one container ever created


def test_crash_after_publishing_resumes_without_a_second_post(world):
    engine, settings = world
    graph = FakeGraph()
    original = graph.__call__

    def crash_on_permalink(request):
        if request.url.path.endswith("/M1"):
            raise RuntimeError("process died")  # after Instagram already published
        return original(request)

    with session_scope(engine) as s:
        schedule(s, s.scalar(select(Reel)), datetime.now(UTC), "Hi", settings, "editor")
    with session_scope(engine) as s:
        publish_due(s, settings, ig_for(crash_on_permalink), sleep=lambda _: None)
    with session_scope(engine) as s:  # the record survived: container kept, retry queued
        post = s.scalar(select(Post))
        assert (post.status, post.container_id) == ("scheduled", "C1")
        graph.statuses = ["PUBLISHED"]
        publish_due(s, settings, ig_for(graph), now=datetime.now(UTC) + timedelta(hours=1))
        assert post.status == "published"
    assert graph.published == 1   # Instagram saw exactly one publish call


def test_permanent_failure_and_bad_token_message(world):
    engine, settings = world
    graph = FakeGraph(fail_publish=(400, {"error": {"message": f"bad token {TOKEN}",
                                                    "code": 190}}))
    with session_scope(engine) as s:
        post = schedule(s, s.scalar(select(Reel)), datetime.now(UTC), "Hi", settings, "e")
        publish_due(s, settings, ig_for(graph), sleep=lambda _: None)
        assert post.status == "failed" and "***" in post.error and TOKEN not in post.error


def test_manual_mode_without_token(world):
    engine, settings = world
    settings = settings.model_copy(update={"instagram_tokens": {}})
    with session_scope(engine) as s:
        reel = s.scalar(select(Reel))
        post = schedule(s, reel, datetime.now(UTC), "Hi", settings, "editor")
        assert post.mode == "manual"
        assert publish_due(s, settings, ig_for(FakeGraph())) == []  # never auto-posted
        mark_published(s, post, "editor", "https://www.instagram.com/reel/xyz/")
        assert reel.state == "published"


def test_rules_around_scheduling(world):
    engine, settings = world
    with session_scope(engine) as s:
        reel = s.scalar(select(Reel))
        with pytest.raises(ValueError, match="cheap"):
            schedule(s, reel, datetime.now(UTC), "Sabse cheap coffee", settings, "e")
        post = schedule(s, reel, datetime.now(UTC), "Hi", settings, "e")
        with pytest.raises(ValueError, match="only approved"):
            schedule(s, reel, datetime.now(UTC), "Hi", settings, "e")
        cancel(s, post, "editor")
        assert (post.status, reel.state) == ("cancelled", "approved")
        assert len(s.scalars(select(Post)).all()) == 1


def test_ist_time_is_stored_as_utc(world):
    from datetime import timezone

    engine, settings = world
    ist = timezone(timedelta(hours=5, minutes=30))
    with session_scope(engine) as s:
        post = schedule(s, s.scalar(select(Reel)), datetime(2026, 12, 12, 18, 30, tzinfo=ist),
                        "Hi", settings, "e")
        post_id = post.id
    with session_scope(engine) as s:  # fresh read back from SQLite
        post = s.get(Post, post_id)
        assert post.scheduled_at.replace(tzinfo=None) == datetime(2026, 12, 12, 13, 0)
        assert publish_due(s, settings, ig_for(FakeGraph()),
                           now=datetime(2026, 12, 12, 12, 59, tzinfo=UTC)) == []


def test_client_requires_config():
    with pytest.raises(InstagramError):
        InstagramClient("", "1")
