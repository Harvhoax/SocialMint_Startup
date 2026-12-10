"""Pilot metrics: the same reels measured the old way (baseline.csv) and with MintFlow.

The four numbers the plan promised to measure:
  hours per reel        editor time from work logs (baseline: editing_hours column)
  approval turnaround   first sent to client -> approved (baseline: sent/approved dates)
  revision rounds       change rounds that counted (rejected misreads excluded)
  visits per reel       codes redeemed at the counter for published reels

Only clients with a 'results' consent on file are included when the report is for sharing.
Every figure is computed from stored events; nothing is estimated or filled in.
"""

import csv
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, median

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mintflow.models import (
    Client,
    Consent,
    OfferCode,
    Redemption,
    Reel,
    ReelEvent,
    RevisionRequest,
    Shoot,
    WorkLog,
)

CONSENT_KINDS = ("footage", "results", "people")


def has_consent(session: Session, client: Client, kind: str) -> bool:
    return session.scalar(select(func.count()).select_from(Consent).where(
        Consent.client_id == client.id, Consent.kind == kind,
        Consent.revoked_at.is_(None))) > 0


def _aware(dt: datetime) -> datetime:
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass
class ReelRow:
    reel_id: int
    client: str
    title: str
    state: str
    editor_hours: float | None
    approval_hours: float | None
    rounds: int
    over_allowance: int
    visits: int
    published: bool


def reel_rows(session: Session, clients: list[Client]) -> list[ReelRow]:
    rows = []
    for c in clients:
        reels = session.scalars(select(Reel).join(Shoot).where(Shoot.client_id == c.id)
                                .order_by(Reel.id)).all()
        for r in reels:
            mins = session.scalar(select(func.sum(WorkLog.minutes))
                                  .where(WorkLog.reel_id == r.id))
            evs = session.scalars(select(ReelEvent).where(ReelEvent.reel_id == r.id)
                                  .order_by(ReelEvent.id)).all()
            sent = next((e.at for e in evs if e.to_state == "client_review"), None)
            ok = next((e.at for e in evs if e.to_state == "approved"), None)
            hours = round((_aware(ok) - _aware(sent)).total_seconds() / 3600, 2) \
                if sent and ok else None
            reqs = session.scalars(select(RevisionRequest).where(
                RevisionRequest.reel_id == r.id, RevisionRequest.status != "rejected")).all()
            visits = session.scalar(select(func.count()).select_from(Redemption)
                                    .join(OfferCode).where(OfferCode.reel_id == r.id)) or 0
            rows.append(ReelRow(
                r.id, c.name, r.title, r.state,
                round(mins / 60, 2) if mins else None, hours,
                sum(1 for q in reqs if q.scope != "new_scope"),
                sum(1 for q in reqs if q.scope == "over_allowance"), visits,
                any(e.to_state == "published" for e in evs)))
    return rows


@dataclass
class BaselineRow:
    editing_hours: float | None
    approval_days: float | None
    revision_rounds: int | None


def _num(v: str | None) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def load_baseline(path: Path) -> list[BaselineRow]:
    if not path.exists():
        return []
    out = []
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if not any((v or "").strip() for v in row.values()):
                continue
            days = None
            try:
                a = datetime.fromisoformat(row["sent_for_approval"].strip())
                b = datetime.fromisoformat(row["approved_on"].strip())
                days = max((b - a).total_seconds() / 86400, 0.0)
            except (KeyError, ValueError, AttributeError):
                pass
            rounds = _num(row.get("revision_rounds"))
            out.append(BaselineRow(_num(row.get("editing_hours")), days,
                                   int(rounds) if rounds is not None else None))
    return out


def _med(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None]
    return round(median(xs), 2) if xs else None


def _avg(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None]
    return round(mean(xs), 2) if xs else None


@dataclass
class Metric:
    name: str
    unit: str
    baseline: float | None
    pilot: float | None
    n_baseline: int
    n_pilot: int
    lower_is_better: bool = True

    @property
    def change_pct(self) -> float | None:
        if self.baseline in (None, 0) or self.pilot is None:
            return None
        return round((self.pilot - self.baseline) * 100 / self.baseline, 1)


@dataclass
class PilotReport:
    clients: list[str]
    excluded: list[str]
    reels: list[ReelRow]
    metrics: list[Metric] = field(default_factory=list)


def pilot_report(session: Session, baseline_csv: Path, shareable: bool) -> PilotReport:
    all_clients = session.scalars(select(Client).order_by(Client.id)).all()
    if shareable:
        clients = [c for c in all_clients if has_consent(session, c, "results")]
        excluded = [c.name for c in all_clients if c not in clients]
    else:
        clients, excluded = list(all_clients), []
    rows = reel_rows(session, clients)
    base = load_baseline(baseline_csv)
    approved = [r for r in rows if r.approval_hours is not None]
    published = [r for r in rows if r.published]

    def n(xs):
        return sum(1 for x in xs if x is not None)

    hours = [r.editor_hours for r in rows]
    appr_days = [r.approval_hours / 24 for r in approved]
    rounds = [float(r.rounds) for r in approved]
    rep = PilotReport([c.name for c in clients], excluded, rows)
    rep.metrics = [
        Metric("Editor hours per reel (median)", "h", _med([b.editing_hours for b in base]),
               _med(hours), n([b.editing_hours for b in base]), n(hours)),
        Metric("Approval turnaround (median)", "days", _med([b.approval_days for b in base]),
               _med(appr_days), n([b.approval_days for b in base]), len(appr_days)),
        Metric("Revision rounds per approved reel (mean)", "",
               _avg([b.revision_rounds for b in base]), _avg(rounds),
               n([b.revision_rounds for b in base]), len(rounds)),
        Metric("Counter visits per published reel (mean)", "", None,
               _avg([float(r.visits) for r in published]), 0, len(published),
               lower_is_better=False),
    ]
    return rep


def to_markdown(rep: PilotReport) -> str:
    def f(v, unit=""):
        return "-" if v is None else f"{v:g}{(' ' + unit) if unit else ''}"

    lines = ["# MintFlow pilot: baseline vs pilot", "",
             f"Clients: {', '.join(rep.clients) or 'none'}"]
    if rep.excluded:
        lines.append(f"Not included (no results consent on file): {', '.join(rep.excluded)}")
    lines += ["", "| Metric | Before (manual) | With MintFlow | Change | Reels (before / with) |",
              "|---|---|---|---|---|"]
    for m in rep.metrics:
        ch = "-" if m.change_pct is None else f"{m.change_pct:+g}%"
        lines.append(f"| {m.name} | {f(m.baseline, m.unit)} | {f(m.pilot, m.unit)} | {ch} | "
                     f"{m.n_baseline} / {m.n_pilot} |")
    lines += ["", "Small samples: treat these as early signals, not results. Visits count only "
              "customers who showed the reel's code.", ""]
    return "\n".join(lines)
