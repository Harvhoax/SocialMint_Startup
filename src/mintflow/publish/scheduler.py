"""Schedule approved reels and publish them when due.

Only an approved reel can be scheduled, and only the variant the client approved is posted.
Clients without Instagram API access (no token yet, or app review pending) get a manual post:
the system prepares the file and caption, a person posts it and records the link.
"""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mintflow.brand import BrandKit, Check, check_texts, get_kit
from mintflow.config import Settings
from mintflow.editplan import EditPlan
from mintflow.lifecycle import ReelState
from mintflow.media.probe import MediaError, probe
from mintflow.models import Client, Draft, EditPlanRecord, Post, Reel
from mintflow.publish.instagram import InstagramClient, InstagramError

MAX_CAPTION = 2200
MAX_HASHTAGS = 30
MAX_ATTEMPTS = 3
HASHTAG = re.compile(r"(?<!\w)#\w+")

ClientFactory = Callable[[Client], InstagramClient]


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    """Stored times are UTC; SQLite returns them without a zone."""
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def build_caption(body: str, kit: BrandKit | None, offer_code: str | None) -> str:
    parts = [body.strip()]
    if offer_code:
        parts.append(f"Show code {offer_code} at the counter.")
    if kit and kit.caption_footer:
        parts.append(kit.caption_footer.strip())
    tags = []
    for t in (kit.hashtags if kit else []):
        t = "#" + t.lstrip("#").replace(" ", "")
        if t.lower() not in {x.lower() for x in tags + HASHTAG.findall(body)}:
            tags.append(t)
    if tags:
        parts.append(" ".join(tags))
    return "\n\n".join(p for p in parts if p)


def approved_video(session: Session, reel: Reel) -> tuple[EditPlanRecord, Path]:
    if reel.approved_plan_id is None:
        raise ValueError("Reel has no approved option")
    plan = session.get(EditPlanRecord, reel.approved_plan_id)
    draft = session.scalar(select(Draft).where(Draft.edit_plan_id == plan.id)
                           .order_by(Draft.id.desc()))
    if draft is None:
        raise ValueError("Approved option has no rendered video")
    return plan, Path(draft.video_path)


def preflight(video: Path, caption: str, kit: BrandKit | None,
              settings: Settings) -> list[Check]:
    """Instagram Reels limits plus the brand rules on the post text."""
    out: list[Check] = []

    def err(code: str, msg: str) -> None:
        out.append(Check(level="error", code=code, message=msg))

    if len(caption) > MAX_CAPTION:
        err("caption_too_long", f"Caption is {len(caption)} characters (max {MAX_CAPTION})")
    if len(HASHTAG.findall(caption)) > MAX_HASHTAGS:
        err("too_many_hashtags", f"More than {MAX_HASHTAGS} hashtags")
    if kit is not None:
        out += check_texts([("post caption", caption)], kit)

    if not video.exists():
        err("video_missing", f"Video not found: {video}")
        return out
    size_mb = video.stat().st_size / 1e6
    if size_mb > 300:
        err("video_too_big", f"Video is {size_mb:.0f} MB (max 300 MB)")
    try:
        p = probe(video, settings)
    except MediaError as exc:
        err("video_unreadable", str(exc))
        return out
    if not 3 <= p.duration_s <= 900:
        err("bad_duration", f"Reels must be 3 s to 15 min; this is {p.duration_s:.1f} s")
    v = next((s for s in p.raw.get("streams", []) if s.get("codec_type") == "video"), {})
    a = next((s for s in p.raw.get("streams", []) if s.get("codec_type") == "audio"), None)
    if v.get("codec_name") not in ("h264", "hevc"):
        err("bad_codec", f"Video codec {v.get('codec_name')} (need H.264 or HEVC)")
    if a is not None and a.get("codec_name") != "aac":
        err("bad_audio", f"Audio codec {a.get('codec_name')} (need AAC)")
    if p.width and p.height and abs(p.width / p.height - 9 / 16) > 0.02:
        out.append(Check(level="warn", code="not_9x16",
                         message=f"{p.width}x{p.height} is not 9:16; Instagram will crop"))
    return out


def has_api(client: Client, settings: Settings) -> bool:
    return bool(client.instagram_user_id and settings.instagram_tokens.get(client.slug))


def schedule(session: Session, reel: Reel, when: datetime, body: str, settings: Settings,
             actor: str, share_to_feed: bool = True, force_manual: bool = False) -> Post:
    if reel.state != ReelState.APPROVED.value:
        raise ValueError(f"Reel is {reel.state}; only approved reels can be scheduled")
    client = reel.shoot.client
    from mintflow.pilot import has_consent

    if not reel.shoot.consent_on_file and not has_consent(session, client, "footage"):
        raise ValueError(f"No footage consent on file for {client.name}: record it with "
                         "mintflow consent-add before posting")
    kit = get_kit(session, client)
    plan_rec, video = approved_video(session, reel)
    offer = next((o.value for o in EditPlan.model_validate(plan_rec.plan).overlays
                  if o.type == "offer_code"), None)
    caption = build_caption(body, kit, offer)
    errors = [c.message for c in preflight(video, caption, kit, settings) if c.level == "error"]
    if errors:
        raise ValueError("Cannot schedule:\n  " + "\n  ".join(errors))
    mode = "api" if has_api(client, settings) and not force_manual else "manual"
    post = Post(reel_id=reel.id, edit_plan_id=plan_rec.id, client_id=client.id, mode=mode,
                caption=caption, share_to_feed=share_to_feed, scheduled_at=_aware(when),
                created_by=actor)
    session.add(post)
    ist = _aware(when) + timedelta(hours=5, minutes=30)
    reel.transition(ReelState.SCHEDULED, actor,
                    f"{mode} post for {ist:%d %b %H:%M} IST, option {plan_rec.variant}")
    session.flush()
    return post


def cancel(session: Session, post: Post, actor: str) -> None:
    if post.status not in ("scheduled", "failed"):
        raise ValueError(f"Post is {post.status}; it can't be cancelled")
    post.status = "cancelled"
    if post.reel.state == ReelState.SCHEDULED.value:
        post.reel.transition(ReelState.APPROVED, actor, "post cancelled")


def mark_published(session: Session, post: Post, actor: str, permalink: str | None,
                   media_id: str | None = None) -> None:
    post.status, post.permalink, post.media_id = "published", permalink, media_id
    post.published_at, post.error = _now(), None
    if post.reel.state == ReelState.SCHEDULED.value:
        post.reel.transition(ReelState.PUBLISHED, actor,
                             f"published{': ' + permalink if permalink else ''}")


def publish_one(session: Session, post: Post, ig: InstagramClient, video: Path,
                sleep=None) -> None:
    """Run (or resume) the publish steps. Safe to call again after a failure.

    Commits at each step Instagram can't take back (container made, post published), so a
    crash or a later error never rolls back the record and causes a second post.
    """
    post.attempts += 1
    session.commit()
    try:
        if post.container_id:
            status = ig.status(post.container_id)
            if status == "PUBLISHED":   # an earlier attempt went through; don't post twice
                mark_published(session, post, "system:instagram", None)
                return
            if status in ("ERROR", "EXPIRED"):
                post.container_id = None
        if not post.container_id:
            post.status = "uploading"
            post.container_id, uri = ig.create_container(post.caption, post.share_to_feed)
            session.commit()
            ig.upload(uri, video)
        post.status = "processing"
        session.commit()
        ig.wait_ready(post.container_id, **({"sleep": sleep} if sleep else {}))
        done = ig.publish(post.container_id)
        mark_published(session, post, "system:instagram", done.permalink, done.media_id)
    except OSError as exc:  # the video file is missing or unreadable: needs a person
        post.status, post.error = "failed", f"video file: {exc}"
    except InstagramError as exc:
        post.error = str(exc)
        if exc.retryable and post.attempts < MAX_ATTEMPTS:
            post.status = "scheduled"
            post.scheduled_at = _now() + timedelta(minutes=15 * post.attempts)
        else:
            post.status = "failed"
    except Exception as exc:  # unexpected (bug, network library): retry later, resume safely
        post.error = f"unexpected: {type(exc).__name__}: {exc}"[:500]
        post.status = "scheduled" if post.attempts < MAX_ATTEMPTS else "failed"
        post.scheduled_at = _now() + timedelta(minutes=15 * post.attempts)
    session.commit()


def due_posts(session: Session, now: datetime | None = None) -> list[Post]:
    now = now or _now()
    posts = session.scalars(select(Post).where(Post.status == "scheduled",
                                               Post.mode == "api")
                            .order_by(Post.scheduled_at)).all()
    return [p for p in posts if _aware(p.scheduled_at) <= now]


def default_factory(settings: Settings) -> ClientFactory:
    def make(client: Client) -> InstagramClient:
        return InstagramClient(settings.instagram_tokens.get(client.slug, ""),
                               client.instagram_user_id or "", settings.instagram_login,
                               settings.instagram_graph_version)
    return make


def publish_due(session: Session, settings: Settings, factory: ClientFactory | None = None,
                now: datetime | None = None, sleep=None) -> list[Post]:
    factory = factory or default_factory(settings)
    done = []
    for post in due_posts(session, now):
        try:
            ig = factory(post.client)
            _, video = approved_video(session, post.reel)
        except (InstagramError, ValueError) as exc:
            post.status, post.error = "failed", str(exc)
            done.append(post)
            continue
        publish_one(session, post, ig, video, sleep)
        done.append(post)
    return done


def refresh_insights(session: Session, settings: Settings, factory: ClientFactory | None = None,
                     min_age_h: float = 24, every_h: float = 24) -> int:
    """Pull reach, views, saves, shares for API posts, at most once a day each."""
    factory = factory or default_factory(settings)
    now, n = _now(), 0
    posts = session.scalars(select(Post).where(Post.status == "published",
                                               Post.media_id.is_not(None))).all()
    for post in posts:
        if post.published_at and now - _aware(post.published_at) < timedelta(hours=min_age_h):
            continue
        if post.insights_at and now - _aware(post.insights_at) < timedelta(hours=every_h):
            continue
        try:
            post.insights = factory(post.client).insights(post.media_id)
            post.insights_at = now
            n += 1
        except InstagramError as exc:
            post.error = f"insights: {exc}"
    return n
