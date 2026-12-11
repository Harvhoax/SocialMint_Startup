"""Footfall proof: per-reel offer codes, short links, QR codes, redemptions and the report.

Every reel carries its own code (the client's offer plus a short suffix, e.g. BREW10-K7Q).
When a customer shows it at the counter, staff log it on a phone page. Short links (to the
cafe's WhatsApp chat or Maps) count clicks per reel. The monthly report puts reach next to
clicks and visits, so a cafe sees which reels brought people in.

Privacy: no customer names, numbers or IP addresses are stored; only time, code, optional
bill amount and party size, and a device class for clicks.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from mintflow.models import (
    Click,
    Client,
    OfferCode,
    Post,
    Redemption,
    Reel,
    Shoot,
    ShortLink,
)
from mintflow.timeutil import IST

DUPLICATE_WINDOW = timedelta(minutes=2)
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L: easy to read out loud


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _token(n: int) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(n))


def normalise(code: str) -> str:
    """What staff type: lower case, spaces, O for 0 and so on."""
    c = code.strip().upper().replace(" ", "").replace("_", "-")
    if "-" not in c:
        return c
    offer, _, suffix = c.rpartition("-")  # only the random suffix avoids 0/1
    return f"{offer}-{suffix.translate(str.maketrans({'0': 'O', '1': 'I'}))}"


def issue_code(session: Session, client: Client, offer: str, reel: Reel | None = None,
               label: str | None = None, valid_until: datetime | None = None,
               max_redemptions: int | None = None) -> OfferCode:
    """One code per reel and offer; calling again returns the same code."""
    offer = offer.strip().upper()
    if reel is not None:
        existing = session.scalar(select(OfferCode).where(
            OfferCode.reel_id == reel.id, OfferCode.offer == offer))
        if existing:
            return existing
    for _ in range(20):
        code = f"{offer}-{_token(3)}"
        row = OfferCode(code=code, offer=offer, client_id=client.id,
                        reel_id=reel.id if reel else None, label=label,
                        valid_until=valid_until, max_redemptions=max_redemptions)
        try:
            with session.begin_nested():
                session.add(row)
                session.flush()
            return row
        except IntegrityError:
            continue
    raise RuntimeError("Could not find a free code; use a longer suffix")


# ---- staff PIN -----------------------------------------------------------------------------

def hash_pin(pin: str) -> str:
    if not pin.isdigit() or not 4 <= len(pin) <= 8:
        raise ValueError("PIN must be 4 to 8 digits")
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000)
    return f"pbkdf2${salt}${dk.hex()}"


def check_pin(stored: str | None, pin: str) -> bool:
    if not stored or not pin:
        return False
    _, salt, want = stored.split("$")
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000)
    return hmac.compare_digest(dk.hex(), want)


class PinLock:
    """Slow down PIN guessing: 5 wrong tries locks a client's page for 15 minutes."""

    def __init__(self, tries: int = 5, lock_s: float = 900):
        self.tries, self.lock_s = tries, lock_s
        self._fails: dict[str, list[float]] = {}

    def locked(self, key: str, now: float) -> bool:
        recent = [t for t in self._fails.get(key, []) if now - t < self.lock_s]
        self._fails[key] = recent
        return len(recent) >= self.tries

    def fail(self, key: str, now: float) -> None:
        self._fails.setdefault(key, []).append(now)

    def ok(self, key: str) -> None:
        self._fails.pop(key, None)


# ---- redemptions ---------------------------------------------------------------------------

@dataclass
class RedeemResult:
    ok: bool
    message: str
    redemption: Redemption | None = None


def redeem(session: Session, client: Client, code: str, recorded_by: str,
           source: str = "counter", bill_amount: float | None = None,
           party_size: int | None = None) -> RedeemResult:
    oc = session.scalar(select(OfferCode).where(OfferCode.code == normalise(code)))
    if oc is None or oc.client_id != client.id:
        return RedeemResult(False, f"{code.strip().upper()} is not a {client.name} code")
    if oc.valid_until and _now() > _aware(oc.valid_until):
        return RedeemResult(False, f"{oc.code} expired on {oc.valid_until:%d %b}")
    used = session.scalar(select(func.count()).select_from(Redemption)
                          .where(Redemption.code_id == oc.id)) or 0
    if oc.max_redemptions is not None and used >= oc.max_redemptions:
        return RedeemResult(False, f"{oc.code} has been used {used} times (limit reached)")
    if bill_amount is not None and not 0 <= bill_amount <= 1_000_000:
        return RedeemResult(False, "Bill amount looks wrong")
    if party_size is not None and not 1 <= party_size <= 100:
        return RedeemResult(False, "Party size looks wrong")
    recent = bill_amount and session.scalar(select(Redemption).where(
        Redemption.code_id == oc.id, Redemption.at >= _now() - DUPLICATE_WINDOW,
        Redemption.bill_amount == bill_amount,
        Redemption.party_size.is_(None) if party_size is None
        else Redemption.party_size == party_size).limit(1))
    if recent:  # the same bill twice within minutes: a resent form, not a new table
        return RedeemResult(False, f"{oc.code} with the same bill was logged a moment ago. "
                                   "If this is another customer, wait a minute and log again.")
    r = Redemption(code_id=oc.id, source=source, bill_amount=bill_amount,
                   party_size=party_size, recorded_by=recorded_by)
    session.add(r)
    session.flush()
    what = f" ({oc.reel.title})" if oc.reel else (f" ({oc.label})" if oc.label else "")
    return RedeemResult(True, f"Logged {oc.code}{what}. Visit #{used + 1} from this code.", r)


# ---- short links and QR --------------------------------------------------------------------

def whatsapp_target(number: str, text: str) -> str:
    digits = "".join(ch for ch in number if ch.isdigit())
    if len(digits) < 11:
        raise ValueError("WhatsApp number needs the country code, e.g. 9198...")
    return f"https://wa.me/{digits}?text={quote(text)}"


def make_link(session: Session, client: Client, kind: str, target: str,
              code: OfferCode | None = None) -> ShortLink:
    if not target.startswith("https://"):
        raise ValueError("Link target must be an https:// URL")
    existing = session.scalar(select(ShortLink).where(
        ShortLink.client_id == client.id, ShortLink.kind == kind,
        ShortLink.code_id == (code.id if code else None), ShortLink.target == target))
    if existing:
        return existing
    for _ in range(20):
        link = ShortLink(slug=_token(6).lower(), client_id=client.id, kind=kind,
                         target=target, code_id=code.id if code else None)
        try:
            with session.begin_nested():
                session.add(link)
                session.flush()
            return link
        except IntegrityError:
            continue
    raise RuntimeError("Could not create a short link")


BOTS = ("bot", "crawler", "spider", "facebookexternalhit", "whatsapp", "preview", "curl")


def device_class(user_agent: str | None) -> str:
    ua = (user_agent or "").lower()
    if not ua or any(b in ua for b in BOTS):
        return "bot"  # link previews in chats are not people
    return "mobile" if any(m in ua for m in ("mobile", "android", "iphone")) else "desktop"


def record_click(session: Session, link: ShortLink, user_agent: str | None) -> None:
    session.add(Click(link_id=link.id, device=device_class(user_agent)))


def qr_png(url: str, out: Path, scale: int = 12) -> Path:
    import segno

    out.parent.mkdir(parents=True, exist_ok=True)
    segno.make(url, error="m").save(str(out), scale=scale, border=2, dark="#111111")
    return out


# ---- report --------------------------------------------------------------------------------

@dataclass
class ReelProof:
    reel_id: int | None
    title: str
    code: str
    published: datetime | None
    permalink: str | None
    reach: int | None
    views: int | None
    clicks: int
    visits: int
    bill_total: float
    people: int

    @property
    def visits_per_1k_reach(self) -> float | None:
        return round(self.visits * 1000 / self.reach, 2) if self.reach else None


@dataclass
class ClientReport:
    client: str
    year: int
    month: int
    rows: list[ReelProof] = field(default_factory=list)

    @property
    def visits(self) -> int:
        return sum(r.visits for r in self.rows)

    @property
    def clicks(self) -> int:
        return sum(r.clicks for r in self.rows)

    @property
    def bill_total(self) -> float:
        return sum(r.bill_total for r in self.rows)


def month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    """The calendar month in India (IST), as UTC times for the database."""
    start = datetime(year, month, 1, tzinfo=IST).astimezone(UTC)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=IST).astimezone(UTC)
    return start, end


def client_report(session: Session, client: Client, year: int, month: int) -> ClientReport:
    """Visits and clicks in the month, per code, with the reel's Instagram numbers."""
    start, end = month_bounds(year, month)
    rep = ClientReport(client.name, year, month)
    codes = session.scalars(select(OfferCode).where(OfferCode.client_id == client.id)
                            .order_by(OfferCode.id)).all()
    ids = [oc.id for oc in codes]
    if not ids:
        return rep
    # three grouped queries for the whole month, instead of three per code
    visits = {row.code_id: row for row in session.execute(
        select(Redemption.code_id, func.count().label("n"),
               func.coalesce(func.sum(Redemption.bill_amount), 0).label("bill"),
               func.sum(func.coalesce(Redemption.party_size, 1)).label("people"))
        .where(Redemption.code_id.in_(ids), Redemption.at >= start, Redemption.at < end)
        .group_by(Redemption.code_id))}
    clicks = dict(session.execute(
        select(ShortLink.code_id, func.count()).select_from(Click).join(ShortLink)
        .where(ShortLink.code_id.in_(ids), Click.device != "bot",
               Click.at >= start, Click.at < end)
        .group_by(ShortLink.code_id)).all())
    posts: dict[int, Post] = {}
    reel_ids = {oc.reel_id for oc in codes if oc.reel_id}
    if reel_ids:
        for post in session.scalars(select(Post).where(
                Post.reel_id.in_(reel_ids), Post.status == "published").order_by(Post.id)):
            posts[post.reel_id] = post  # the latest published post per reel wins
    for oc in codes:
        v, n_clicks = visits.get(oc.id), clicks.get(oc.id, 0)
        post = posts.get(oc.reel_id) if oc.reel_id else None
        if v is None and not n_clicks and post is None:
            continue
        ins = (post.insights or {}) if post else {}
        rep.rows.append(ReelProof(
            reel_id=oc.reel_id, title=oc.reel.title if oc.reel else (oc.label or oc.code),
            code=oc.code, published=post.published_at if post else None,
            permalink=post.permalink if post else None,
            reach=ins.get("reach"), views=ins.get("views"), clicks=n_clicks,
            visits=v.n if v else 0, bill_total=float(v.bill) if v else 0.0,
            people=int(v.people) if v else 0))
    rep.rows.sort(key=lambda r: (-r.visits, -r.clicks))
    return rep


def reels_for_client(session: Session, client: Client) -> list[Reel]:
    return session.scalars(select(Reel).join(Shoot).where(Shoot.client_id == client.id)).all()


class OnceTokens:
    """One-time form tokens, so a refresh or double tap can't log the same visit twice."""

    def __init__(self, ttl_s: float = 3600):
        self.ttl_s = ttl_s
        self._issued: dict[str, float] = {}

    def issue(self, now: float) -> str:
        self._issued = {t: at for t, at in self._issued.items() if now - at < self.ttl_s}
        token = secrets.token_urlsafe(16)
        self._issued[token] = now
        return token

    def use(self, token: str) -> bool:
        return self._issued.pop(token, None) is not None
