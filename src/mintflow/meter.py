"""Revision meter: count every change request against the client's contract.

Each change round is sorted into:
  included        within the rounds the contract covers for this reel
  over_allowance  a revision beyond the included rounds -> draft quote for an extra round
  new_scope       not a revision at all (a new reel, a reshoot) -> draft quote for a new reel

Quotes are only drafted. A person reviews and sends them; nothing is charged automatically.
"""

import re
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mintflow.models import Client, Contract, Quote, Reel, RevisionRequest, Shoot

NEW_SCOPE = re.compile(
    r"\b(new|naya|nayi|another|ek aur|dusra|dusri|second|extra)\s+(reel|video|post|shoot)\b"
    r"|\b(re-?shoot|dobara shoot|phir se shoot|shoot again|new shoot)\b"
    r"|\b(story|stories|carousel|youtube|ad)\s+(bhi|also|too)\b", re.I)


def active_contract(session: Session, client: Client) -> Contract | None:
    return session.scalar(select(Contract).where(Contract.client_id == client.id,
                                                 Contract.active.is_(True))
                          .order_by(Contract.id.desc()))


def rounds_used(session: Session, reel: Reel, exclude_id: int | None = None) -> int:
    """Earlier rounds that counted (rejected rounds and new-scope asks do not)."""
    q = select(func.count()).select_from(RevisionRequest).where(
        RevisionRequest.reel_id == reel.id, RevisionRequest.status != "rejected",
        (RevisionRequest.scope.is_(None)) | (RevisionRequest.scope != "new_scope"))
    if exclude_id is not None:
        q = q.where(RevisionRequest.id != exclude_id)
    return session.scalar(q) or 0


def _fmt(amount: float, currency: str) -> str:
    return f"₹{amount:,.0f}" if currency == "INR" else f"{currency} {amount:,.2f}"


def classify(session: Session, req: RevisionRequest) -> Quote | None:
    """Set req.scope and draft a quote when it goes beyond the contract. Idempotent."""
    reel = req.reel
    client = reel.shoot.client
    contract = active_contract(session, client)
    text = req.raw_text or ""

    if NEW_SCOPE.search(text):
        req.scope, req.scope_reason = "new_scope", "asks for work beyond this reel"
        kind = "new_reel"
    elif contract is None:
        req.scope, req.scope_reason = "included", "no contract on file; not metered"
        return None
    else:
        n = rounds_used(session, reel, exclude_id=req.id) + 1
        if n <= contract.included_rounds:
            req.scope = "included"
            req.scope_reason = f"round {n} of {contract.included_rounds} included"
            return None
        req.scope = "over_allowance"
        req.scope_reason = f"round {n}; contract includes {contract.included_rounds}"
        kind = "extra_round"

    existing = session.scalar(select(Quote).where(Quote.revision_request_id == req.id,
                                                  Quote.status != "void"))
    if existing:
        return existing
    if contract is None:
        return None  # new scope noted, but no price list to quote from
    amount = contract.extra_round_price if kind == "extra_round" else contract.extra_reel_price
    what = (f"an extra revision round on \"{reel.title}\"" if kind == "extra_round"
            else f"a new reel (requested while reviewing \"{reel.title}\")")
    quote = Quote(client_id=client.id, reel_id=reel.id, revision_request_id=req.id, kind=kind,
                  amount=amount, currency=contract.currency,
                  text=(f"Hi {client.contact_name or client.name}, {what} is outside your "
                        f"{contract.name} plan. It would be {_fmt(amount, contract.currency)}. "
                        "Reply OK to go ahead, or we can keep the current version."))
    session.add(quote)
    session.flush()
    return quote


def decide_quote(quote: Quote, accepted: bool) -> None:
    if quote.status not in ("draft", "sent"):
        raise ValueError(f"Quote already {quote.status}")
    quote.status = "accepted" if accepted else "declined"
    quote.decided_at = datetime.now(UTC)


def month_usage(session: Session, client: Client, year: int, month: int) -> dict:
    """Reels started this month vs the contract, plus revision scope counts."""
    start = datetime(year, month, 1, tzinfo=UTC)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=UTC)
    reels = session.scalars(select(Reel).join(Shoot).where(
        Shoot.client_id == client.id, Reel.created_at >= start, Reel.created_at < end)).all()
    reqs = [r for reel in reels for r in session.scalars(
        select(RevisionRequest).where(RevisionRequest.reel_id == reel.id))]
    contract = active_contract(session, client)
    by_scope: dict[str, int] = {}
    for r in reqs:
        by_scope[r.scope or "unclassified"] = by_scope.get(r.scope or "unclassified", 0) + 1
    quotes = session.scalars(select(Quote).where(
        Quote.client_id == client.id, Quote.created_at >= start, Quote.created_at < end)).all()
    return {
        "reels": len(reels),
        "reels_allowed": contract.reels_per_month if contract else None,
        "rounds": by_scope,
        "quotes": {s: sum(1 for q in quotes if q.status == s)
                   for s in ("draft", "sent", "accepted", "declined")},
        "accepted_value": sum(q.amount for q in quotes if q.status == "accepted"),
    }
