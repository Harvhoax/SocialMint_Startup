from collections.abc import Iterator
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from mintflow import __version__
from mintflow.config import get_settings
from mintflow.db import make_engine, migrate, session_scope
from mintflow.editplan import EditPlan
from mintflow.models import (
    Asset,
    Draft,
    EditPlanRecord,
    Message,
    Reel,
    RevisionRequest,
    Shoot,
    Shot,
)

settings = get_settings()
settings.storage_dir.mkdir(parents=True, exist_ok=True)
engine = make_engine()
migrate(engine)

app = FastAPI(title="MintFlow", version=__version__)
app.mount("/media", StaticFiles(directory=settings.storage_dir), name="media")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def media_url(path: str | None) -> str | None:
    if not path:
        return None
    rel = Path(path).resolve().relative_to(settings.storage_dir.resolve())
    return "/media/" + rel.as_posix()


templates.env.globals["media_url"] = media_url


def db() -> Iterator[Session]:
    with session_scope(engine) as s:
        yield s


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.post("/edit-plans/validate")
def validate_edit_plan(plan: EditPlan) -> dict[str, float | int]:
    """Validates an edit plan; FastAPI returns 422 with reasons if it is invalid."""
    return {"clips": len(plan.clips), "duration_s": round(plan.duration_s, 2)}


@app.get("/", response_class=HTMLResponse)
def shoots_page(request: Request, s: Session = Depends(db)):
    shoots = s.scalars(select(Shoot).options(selectinload(Shoot.client), selectinload(
        Shoot.assets)).order_by(Shoot.id.desc())).all()
    return templates.TemplateResponse(request, "shoots.html", {"shoots": shoots})


@app.get("/shoots/{shoot_id}", response_class=HTMLResponse)
def shoot_page(request: Request, shoot_id: int, only_usable: bool = False,
               s: Session = Depends(db)):
    shoot = s.get(Shoot, shoot_id)
    if shoot is None:
        raise HTTPException(404, "Shoot not found")
    assets = s.scalars(select(Asset).where(Asset.shoot_id == shoot_id)
                       .options(selectinload(Asset.shots))).all()
    reels = s.scalars(select(Reel).where(Reel.shoot_id == shoot_id)
                      .order_by(Reel.id.desc())).all()
    return templates.TemplateResponse(request, "shoot.html", {
        "shoot": shoot, "assets": assets, "only_usable": only_usable, "reels": reels})


@app.get("/reels/{reel_id}", response_class=HTMLResponse)
def reel_page(request: Request, reel_id: int, s: Session = Depends(db)):
    reel = s.get(Reel, reel_id)
    if reel is None:
        raise HTTPException(404, "Reel not found")
    drafts = s.scalars(select(Draft).join(EditPlanRecord).where(
        EditPlanRecord.reel_id == reel_id).order_by(EditPlanRecord.variant)).all()
    revisions = s.scalars(select(RevisionRequest).where(RevisionRequest.reel_id == reel_id)
                          .order_by(RevisionRequest.round.desc())).all()
    messages = s.scalars(select(Message).where(Message.reel_id == reel_id)
                         .order_by(Message.id.desc()).limit(30)).all()
    from mintflow.meter import active_contract
    from mintflow.models import Post, Quote

    posts = s.scalars(select(Post).where(Post.reel_id == reel_id).order_by(Post.id)).all()
    quotes = {q.revision_request_id: q for q in s.scalars(
        select(Quote).where(Quote.reel_id == reel_id))}
    blocked = any(c["level"] == "error" for d in drafts for c in (d.edit_plan.checks or []))
    from mintflow.preflight import latest as latest_pf
    from mintflow.preflight import pick

    pf = {d.edit_plan_id: latest_pf(s, d.edit_plan_id) for d in drafts}
    best_variant = pick({d.edit_plan.variant: pf[d.edit_plan_id] for d in drafts
                         if pf[d.edit_plan_id] is not None})
    return templates.TemplateResponse(request, "reel.html", {
        "reel": reel, "drafts": drafts, "revisions": revisions, "messages": messages,
        "client": reel.shoot.client, "quotes": quotes, "blocked": blocked, "posts": posts,
        "pf": pf, "best_variant": best_variant,
        "contract": active_contract(s, reel.shoot.client)})


@app.post("/reels/{reel_id}/send")
def reel_send(reel_id: int, force: bool = False, s: Session = Depends(db)):
    from mintflow.approvals import get_channel, send_for_review

    reel = s.get(Reel, reel_id)
    if reel is None:
        raise HTTPException(404, "Reel not found")
    try:
        send_for_review(s, reel, get_channel(settings, reel.shoot.client.approval_channel),
                        actor="editor:web", force=force)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from None
    return RedirectResponse(f"/reels/{reel_id}", status_code=303)


@app.post("/revisions/{req_id}/{action}")
def revision_resolve(req_id: int, action: str, s: Session = Depends(db)):
    from mintflow.approvals import resolve_request

    req = s.get(RevisionRequest, req_id)
    if req is None or action not in ("confirm", "reject"):
        raise HTTPException(404, "Not found")
    try:
        resolve_request(s, req, "editor:web", confirm=action == "confirm")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return RedirectResponse(f"/reels/{req.reel_id}", status_code=303)


@app.get("/webhooks/whatsapp", response_class=PlainTextResponse)
def whatsapp_verify(request: Request):
    q = request.query_params
    if (settings.whatsapp_verify_token and q.get("hub.mode") == "subscribe"
            and q.get("hub.verify_token") == settings.whatsapp_verify_token):
        return q.get("hub.challenge", "")
    raise HTTPException(403, "Verification failed")


@app.post("/webhooks/whatsapp")
async def whatsapp_inbound(request: Request):
    from mintflow.approvals import get_channel, handle_event
    from mintflow.channels.whatsapp import parse_webhook, verify_signature

    raw = await request.body()
    if not settings.whatsapp_app_secret or not verify_signature(
            settings.whatsapp_app_secret, raw, request.headers.get("x-hub-signature-256")):
        raise HTTPException(401, "Bad signature")
    channel = get_channel(settings, "whatsapp")
    for ev in parse_webhook(await request.json()):
        with session_scope(engine) as s:
            result = handle_event(s, ev, channel, settings)
        if result.reply:
            channel.send_text(ev.chat_id, result.reply)
    return {"ok": True}


@app.post("/shots/{shot_id}/label/{value}", response_class=HTMLResponse)
def label_shot(request: Request, shot_id: int, value: str, s: Session = Depends(db)):
    """Editor keep/drop label (HTMX). value: keep | drop | clear."""
    shot = s.get(Shot, shot_id)
    if shot is None:
        raise HTTPException(404, "Shot not found")
    if value not in {"keep", "drop", "clear"}:
        raise HTTPException(400, "value must be keep, drop or clear")
    shot.editor_keep = {"keep": True, "drop": False, "clear": None}[value]
    return templates.TemplateResponse(request, "_shot.html", {"shot": shot,
                                                              "asset": shot.asset})


@app.get("/clients/{slug}/report", response_class=HTMLResponse)
def client_report_page(slug: str, request: Request, month: str | None = None,
                       s: Session = Depends(db)):
    import calendar
    from datetime import date

    from mintflow.footfall import client_report
    from mintflow.models import Client

    c = s.scalar(select(Client).where(Client.slug == slug))
    if c is None:
        raise HTTPException(404, "Client not found")
    try:
        y, m = (int(x) for x in month.split("-")) if month else (date.today().year,
                                                                date.today().month)
        rep = client_report(s, c, y, m)
    except ValueError:
        raise HTTPException(400, "month must be YYYY-MM") from None
    return templates.TemplateResponse(request, "report.html", {
        "rep": rep, "month_name": f"{calendar.month_name[m]} {y}"})


@app.get("/pilot", response_class=HTMLResponse)
def pilot_page(request: Request, share: bool = False, s: Session = Depends(db)):
    from mintflow.pilot import pilot_report

    rep = pilot_report(s, Path("eval/baseline.csv"), share)
    return templates.TemplateResponse(request, "pilot.html", {"rep": rep, "share": share})


@app.get("/briefs/{brief_id}", response_class=HTMLResponse)
def brief_page(brief_id: int, request: Request, s: Session = Depends(db)):
    from mintflow.brief import Brief
    from mintflow.models import ShootBrief

    row = s.get(ShootBrief, brief_id)
    if row is None:
        raise HTTPException(404, "Brief not found")
    b = Brief.model_validate(row.data)
    return templates.TemplateResponse(request, "brief.html", {
        "b": b, "row": row, "shots": {x.key: x for x in b.shots}})


@app.get("/campaigns/{campaign_id}", response_class=HTMLResponse)
def campaign_page(campaign_id: int, request: Request, s: Session = Depends(db)):
    from datetime import timedelta

    from mintflow.campaign import at_risk, slot_status
    from mintflow.models import Campaign

    camp = s.get(Campaign, campaign_id)
    if camp is None:
        raise HTTPException(404, "Campaign not found")
    rows = [{"s": sl, "status": slot_status(sl), "risk": at_risk(sl),
             "ist": sl.post_at + timedelta(hours=5, minutes=30)} for sl in camp.slots]
    return templates.TemplateResponse(request, "campaign.html", {"camp": camp, "rows": rows})
