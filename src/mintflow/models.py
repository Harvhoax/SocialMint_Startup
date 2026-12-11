"""Core data model (Phase 1 subset of plan section 2.3)."""

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from mintflow.lifecycle import ReelState, check_transition


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Client(Base):
    __tablename__ = "clients"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    area: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Approval contact. channel: telegram (free, now) | whatsapp (paid, after Meta setup)
    approval_channel: Mapped[str] = mapped_column(String(20), default="telegram",
                                                  server_default="telegram")
    contact_name: Mapped[str | None] = mapped_column(String(120))
    telegram_chat_id: Mapped[str | None] = mapped_column(String(40))
    whatsapp_number: Mapped[str | None] = mapped_column(String(20))  # E.164 digits, no +
    link_code: Mapped[str | None] = mapped_column(String(40), unique=True)
    # Instagram professional account to publish to (token lives in .env, never here)
    instagram_user_id: Mapped[str | None] = mapped_column(String(40))
    instagram_username: Mapped[str | None] = mapped_column(String(60))
    # Counter staff enter this PIN to log redemptions (PBKDF2 hash; the PIN is never stored)
    redeem_pin_hash: Mapped[str | None] = mapped_column(String(200))
    shoots: Mapped[list["Shoot"]] = relationship(back_populates="client")


class Shoot(Base):
    __tablename__ = "shoots"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"))
    label: Mapped[str] = mapped_column(String(200))
    shot_on: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_on_file: Mapped[bool] = mapped_column(Boolean, default=False)
    brief_id: Mapped[int | None] = mapped_column(
        ForeignKey("shoot_briefs.id", name="fk_shoots_brief"))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client: Mapped[Client] = relationship(back_populates="shoots")
    assets: Mapped[list["Asset"]] = relationship(back_populates="shoot")


class Asset(Base):
    """One raw file from a shoot. Originals are never modified."""

    __tablename__ = "assets"
    id: Mapped[int] = mapped_column(primary_key=True)
    shoot_id: Mapped[int] = mapped_column(ForeignKey("shoots.id"))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    original_name: Mapped[str] = mapped_column(String(400))
    original_path: Mapped[str] = mapped_column(String(800))
    proxy_path: Mapped[str | None] = mapped_column(String(800))
    audio_path: Mapped[str | None] = mapped_column(String(800))
    duration_s: Mapped[float | None] = mapped_column(Float)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    fps: Mapped[float | None] = mapped_column(Float)
    has_audio: Mapped[bool] = mapped_column(Boolean, default=False)
    probe: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    shoot: Mapped[Shoot] = relationship(back_populates="assets")
    shots: Mapped[list["Shot"]] = relationship(
        back_populates="asset", order_by="Shot.start_s", cascade="all, delete-orphan"
    )


class Shot(Base):
    """A segment of one asset with quality scores. Usable or not, with the reason."""

    __tablename__ = "shots"
    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"), index=True)
    start_s: Mapped[float] = mapped_column(Float)
    end_s: Mapped[float] = mapped_column(Float)
    sharpness: Mapped[float] = mapped_column(Float)
    exposure: Mapped[float] = mapped_column(Float)
    clipped: Mapped[float] = mapped_column(Float)
    shake: Mapped[float] = mapped_column(Float)
    motion: Mapped[float] = mapped_column(Float)
    loudness: Mapped[float | None] = mapped_column(Float)
    score: Mapped[float] = mapped_column(Float)
    usable: Mapped[bool] = mapped_column(Boolean)
    reject_reason: Mapped[str | None] = mapped_column(String(80))
    thumb_path: Mapped[str | None] = mapped_column(String(800))
    editor_keep: Mapped[bool | None] = mapped_column(Boolean)  # human label: training signal
    analyzer_version: Mapped[str] = mapped_column(String(20))
    asset: Mapped[Asset] = relationship(back_populates="shots")

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


class TranscriptRecord(Base):
    """Word-timed transcript of one asset by one model. Several models per asset in bake-offs."""

    __tablename__ = "transcripts"
    __table_args__ = (UniqueConstraint("asset_id", "model", name="uq_transcript_asset_model"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"), index=True)
    model: Mapped[str] = mapped_column(String(120))
    language: Mapped[str | None] = mapped_column(String(12))
    data: Mapped[dict] = mapped_column(JSON)  # hinglish_captions.Transcript.to_dict()
    seconds_taken: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    asset: Mapped[Asset] = relationship()


class Reel(Base):
    __tablename__ = "reels"
    id: Mapped[int] = mapped_column(primary_key=True)
    shoot_id: Mapped[int] = mapped_column(ForeignKey("shoots.id"))
    title: Mapped[str] = mapped_column(String(200))
    state: Mapped[str] = mapped_column(String(32), default=ReelState.INGESTED.value)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    approved_plan_id: Mapped[int | None] = mapped_column(
        ForeignKey("edit_plans.id", use_alter=True, name="fk_reels_approved_plan"))
    client_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminders_sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    call_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    idea: Mapped[str | None] = mapped_column(String(40))  # brief idea key, for the visit loop
    shoot: Mapped[Shoot] = relationship()
    events: Mapped[list["ReelEvent"]] = relationship(
        back_populates="reel", order_by="ReelEvent.id"
    )

    def __init__(self, **kwargs: object) -> None:
        kwargs.setdefault("state", ReelState.INGESTED.value)
        super().__init__(**kwargs)

    def transition(self, target: ReelState, actor: str, reason: str | None = None) -> "ReelEvent":
        current = ReelState(self.state)
        check_transition(current, target)
        event = ReelEvent(
            from_state=current.value, to_state=target.value, actor=actor, reason=reason
        )
        self.state = target.value
        self.events.append(event)
        return event


class ReelEvent(Base):
    """Audit log of state changes: the source of turnaround and revision metrics."""

    __tablename__ = "reel_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    reel_id: Mapped[int] = mapped_column(ForeignKey("reels.id"))
    from_state: Mapped[str] = mapped_column(String(32))
    to_state: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(120))
    reason: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reel: Mapped[Reel] = relationship(back_populates="events")


class EditPlanRecord(Base):
    __tablename__ = "edit_plans"
    id: Mapped[int] = mapped_column(primary_key=True)
    reel_id: Mapped[int] = mapped_column(ForeignKey("reels.id"))
    version: Mapped[int] = mapped_column(Integer)
    variant: Mapped[str] = mapped_column(String(20), default="A")
    strategy: Mapped[str | None] = mapped_column(String(40))
    plan: Mapped[dict] = mapped_column(JSON)
    author: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    checks: Mapped[list | None] = mapped_column(JSON)  # brand check results at render time
    reel: Mapped["Reel"] = relationship(foreign_keys=[reel_id])


class RevisionRequest(Base):
    """One round of client feedback, turned into structured edit tasks for the editor."""

    __tablename__ = "revision_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    reel_id: Mapped[int] = mapped_column(ForeignKey("reels.id"), index=True)
    round: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(20))        # text | voice | button
    raw_text: Mapped[str | None] = mapped_column(Text)      # typed text or voice transcript
    media_path: Mapped[str | None] = mapped_column(String(800))
    tasks: Mapped[list] = mapped_column(JSON, default=list)
    parser: Mapped[str | None] = mapped_column(String(60))
    # awaiting_input -> pending (tasks parsed) -> confirmed | rejected (by editor)
    status: Mapped[str] = mapped_column(String(20), default="awaiting_input")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_by: Mapped[str | None] = mapped_column(String(120))
    # Revision meter: included | over_allowance | new_scope
    scope: Mapped[str | None] = mapped_column(String(20))
    scope_reason: Mapped[str | None] = mapped_column(String(300))
    reel: Mapped["Reel"] = relationship()


class BrandProfile(Base):
    """Per-client brand memory: look, words, claims. Checked on every draft."""

    __tablename__ = "brand_profiles"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), unique=True)
    data: Mapped[dict] = mapped_column(JSON)  # mintflow.brand.BrandKit.model_dump()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow,
                                                 onupdate=utcnow)
    client: Mapped[Client] = relationship()


class Contract(Base):
    """What a client pays for; the revision meter counts against it."""

    __tablename__ = "contracts"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    reels_per_month: Mapped[int] = mapped_column(Integer)
    included_rounds: Mapped[int] = mapped_column(Integer)      # revision rounds per reel
    extra_round_price: Mapped[float] = mapped_column(Float)
    extra_reel_price: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Quote(Base):
    """Drafted automatically when a change is over allowance or new scope; a person sends it."""

    __tablename__ = "quotes"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    reel_id: Mapped[int | None] = mapped_column(ForeignKey("reels.id"))
    revision_request_id: Mapped[int | None] = mapped_column(ForeignKey("revision_requests.id"))
    kind: Mapped[str] = mapped_column(String(20))        # extra_round | new_reel
    amount: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    text: Mapped[str] = mapped_column(Text)
    # draft -> sent -> accepted / declined (or void)
    status: Mapped[str] = mapped_column(String(12), default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    client: Mapped[Client] = relationship()


class Message(Base):
    """Every message in or out on a channel: audit trail and turnaround source."""

    __tablename__ = "messages"
    __table_args__ = (Index("ix_messages_channel_external_id", "channel", "external_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("clients.id"), index=True)
    reel_id: Mapped[int | None] = mapped_column(ForeignKey("reels.id"), index=True)
    channel: Mapped[str] = mapped_column(String(20))
    direction: Mapped[str] = mapped_column(String(3))       # in | out
    kind: Mapped[str] = mapped_column(String(30))
    external_id: Mapped[str | None] = mapped_column(String(120))
    body: Mapped[dict] = mapped_column(JSON, default=dict)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Draft(Base):
    """A rendered file for one edit plan, plus the timeline the editor opens."""

    __tablename__ = "drafts"
    id: Mapped[int] = mapped_column(primary_key=True)
    edit_plan_id: Mapped[int] = mapped_column(ForeignKey("edit_plans.id"), index=True)
    video_path: Mapped[str] = mapped_column(String(800))
    fcpxml_path: Mapped[str | None] = mapped_column(String(800))
    captions_path: Mapped[str | None] = mapped_column(String(800))
    duration_s: Mapped[float] = mapped_column(Float)
    render_seconds: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    edit_plan: Mapped[EditPlanRecord] = relationship()


class Post(Base):
    """One scheduled publication of an approved reel variant.

    status: scheduled -> uploading -> processing -> published
            | failed (retried until attempts run out) | manual (posted by a person)
            | cancelled
    """

    __tablename__ = "posts"
    id: Mapped[int] = mapped_column(primary_key=True)
    reel_id: Mapped[int] = mapped_column(ForeignKey("reels.id"), index=True)
    edit_plan_id: Mapped[int] = mapped_column(ForeignKey("edit_plans.id"))
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    platform: Mapped[str] = mapped_column(String(20), default="instagram")
    mode: Mapped[str] = mapped_column(String(10), default="api")   # api | manual
    caption: Mapped[str] = mapped_column(Text)
    share_to_feed: Mapped[bool] = mapped_column(Boolean, default=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="scheduled")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    container_id: Mapped[str | None] = mapped_column(String(60))
    media_id: Mapped[str | None] = mapped_column(String(60))
    permalink: Mapped[str | None] = mapped_column(String(300))
    error: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    insights: Mapped[dict | None] = mapped_column(JSON)
    insights_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reel: Mapped[Reel] = relationship()
    client: Mapped[Client] = relationship()
    edit_plan: Mapped[EditPlanRecord] = relationship()


class OfferCode(Base):
    """A trackable code for one reel, e.g. BREW10-K7Q: the offer BREW10 plus a reel suffix."""

    __tablename__ = "offer_codes"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    offer: Mapped[str] = mapped_column(String(40))          # the brand-kit offer it belongs to
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    reel_id: Mapped[int | None] = mapped_column(ForeignKey("reels.id"), index=True)
    label: Mapped[str | None] = mapped_column(String(200))   # e.g. "table tent", if not a reel
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    max_redemptions: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client: Mapped[Client] = relationship()
    reel: Mapped["Reel | None"] = relationship()


class Redemption(Base):
    """One customer visit proven by a code. Stores no customer personal data."""

    __tablename__ = "redemptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    code_id: Mapped[int] = mapped_column(ForeignKey("offer_codes.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source: Mapped[str] = mapped_column(String(20), default="counter")  # counter|whatsapp|cli
    bill_amount: Mapped[float | None] = mapped_column(Float)
    party_size: Mapped[int | None] = mapped_column(Integer)
    recorded_by: Mapped[str] = mapped_column(String(120))
    code: Mapped[OfferCode] = relationship()


class ShortLink(Base):
    """/r/<slug> redirect (WhatsApp chat, Maps, menu) so clicks count per reel."""

    __tablename__ = "short_links"
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(16), unique=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    code_id: Mapped[int | None] = mapped_column(ForeignKey("offer_codes.id"))
    kind: Mapped[str] = mapped_column(String(20))   # whatsapp | maps | url
    target: Mapped[str] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client: Mapped[Client] = relationship()
    code: Mapped[OfferCode | None] = relationship()


class Click(Base):
    """A short-link visit: time and device class only (no IP, no identifiers)."""

    __tablename__ = "clicks"
    id: Mapped[int] = mapped_column(primary_key=True)
    link_id: Mapped[int] = mapped_column(ForeignKey("short_links.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    device: Mapped[str] = mapped_column(String(10))  # mobile | desktop | bot


class Consent(Base):
    """Written permission on file. Kinds:
    footage  - film at the premises and use the footage in the client's content
    results  - use the client's numbers (visits, turnaround) in SocialMint's pitch or reports
    people   - identifiable staff or customers appear; their consent forms are filed
    """

    __tablename__ = "consents"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    granted_by: Mapped[str] = mapped_column(String(120))      # name and role, not contact info
    document: Mapped[str | None] = mapped_column(String(800))  # path to the signed form
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    client: Mapped[Client] = relationship()


class WorkLog(Base):
    """Minutes a person spent on a reel: the 'hours per reel' pilot metric."""

    __tablename__ = "work_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    reel_id: Mapped[int] = mapped_column(ForeignKey("reels.id"), index=True)
    actor: Mapped[str] = mapped_column(String(120))
    activity: Mapped[str] = mapped_column(String(20))  # shoot|edit|review|revision|admin
    minutes: Mapped[float] = mapped_column(Float)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    note: Mapped[str | None] = mapped_column(String(300))
    reel: Mapped[Reel] = relationship()


class ShootBrief(Base):
    """A planned shoot: reel ideas, shot list and schedule (mintflow.brief.Brief as JSON)."""

    __tablename__ = "shoot_briefs"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    shoot_date: Mapped[str] = mapped_column(String(10))   # YYYY-MM-DD, local date
    data: Mapped[dict] = mapped_column(JSON)
    author: Mapped[str] = mapped_column(String(60))       # rules-v1 or ollama:<model>
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client: Mapped[Client] = relationship()


class Campaign(Base):
    """A planned run of posts, e.g. the 30 days around a cafe's opening."""

    __tablename__ = "campaigns"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="opening")
    name: Mapped[str] = mapped_column(String(200))
    anchor_date: Mapped[str] = mapped_column(String(10))   # opening day, YYYY-MM-DD
    status: Mapped[str] = mapped_column(String(12), default="draft")  # draft|approved|done
    approved_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client: Mapped[Client] = relationship()
    slots: Mapped[list["CampaignSlot"]] = relationship(
        back_populates="campaign", order_by="CampaignSlot.post_at", cascade="all, delete-orphan")


class CampaignSlot(Base):
    """One planned post (or shoot) in a campaign. Progress comes from the linked reel."""

    __tablename__ = "campaign_slots"
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="post")   # post | shoot
    phase: Mapped[str] = mapped_column(String(10))                  # tease|bts|launch|week1
    post_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # UTC
    idea: Mapped[str | None] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    shoot_slot_id: Mapped[int | None] = mapped_column(ForeignKey("campaign_slots.id"))
    brief_id: Mapped[int | None] = mapped_column(ForeignKey("shoot_briefs.id"))
    reel_id: Mapped[int | None] = mapped_column(ForeignKey("reels.id"))
    skipped: Mapped[bool] = mapped_column(Boolean, default=False)
    campaign: Mapped[Campaign] = relationship(back_populates="slots")
    reel: Mapped["Reel | None"] = relationship()


class PreflightScore(Base):
    """Pre-publish score for one rendered variant: features, score and the reasons."""

    __tablename__ = "preflight_scores"
    id: Mapped[int] = mapped_column(primary_key=True)
    edit_plan_id: Mapped[int] = mapped_column(ForeignKey("edit_plans.id"), index=True)
    version: Mapped[str] = mapped_column(String(20))       # feature/rules version
    features: Mapped[dict] = mapped_column(JSON)
    rules_score: Mapped[float] = mapped_column(Float)
    reasons: Mapped[list] = mapped_column(JSON)            # [{"points": +10, "why": "..."}]
    model_score: Mapped[float | None] = mapped_column(Float)  # only when the model is validated
    model_note: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    edit_plan: Mapped[EditPlanRecord] = relationship()
