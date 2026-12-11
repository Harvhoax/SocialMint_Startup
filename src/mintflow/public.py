"""The only MintFlow pages meant for the internet: short links and the staff redeem page.

Run it on its own port and expose only this app (for example with a free Cloudflare Tunnel):
    uvicorn mintflow.public:app --port 8001
The internal dashboard (mintflow.api) stays on localhost. Nothing here lists clients, reels or
footage; the redeem page shows nothing until the staff PIN is entered. The WhatsApp webhook
lives here too, because Meta must reach it over the internet; every call is checked against
the app secret's signature.
"""

import time
from collections.abc import Iterator
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from mintflow import __version__
from mintflow.config import get_settings
from mintflow.db import make_engine, migrate, session_scope
from mintflow.footfall import OnceTokens, PinLock, check_pin, record_click, redeem
from mintflow.models import Client, ShortLink

settings = get_settings()
engine = make_engine()
migrate(engine)
app = FastAPI(title="MintFlow public", version=__version__, docs_url=None, redoc_url=None,
              openapi_url=None)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
pin_lock = PinLock()
once = OnceTokens()


def db() -> Iterator[Session]:
    with session_scope(engine) as s:
        yield s


@app.middleware("http")
async def no_index(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@app.get("/r/{slug}")
def short_link(slug: str, request: Request, s: Session = Depends(db)):
    link = s.scalar(select(ShortLink).where(ShortLink.slug == slug.lower()))
    if link is None:
        raise HTTPException(404, "Link not found")
    record_click(s, link, request.headers.get("user-agent"))
    return RedirectResponse(link.target, status_code=302)


def _client(s: Session, slug: str) -> Client:
    c = s.scalar(select(Client).where(Client.slug == slug))
    if c is None or not c.redeem_pin_hash:
        raise HTTPException(404, "Not found")
    return c


@app.get("/redeem/{slug}", response_class=HTMLResponse)
def redeem_form(slug: str, request: Request, s: Session = Depends(db)):
    c = _client(s, slug)
    return templates.TemplateResponse(request, "redeem.html", {
        "name": c.name, "msg": None, "nonce": once.issue(time.monotonic())})


@app.post("/redeem/{slug}", response_class=HTMLResponse)
def redeem_post(slug: str, request: Request, code: str = Form(...), pin: str = Form(...),
                bill: str = Form(""), people: str = Form(""), staff: str = Form(""),
                nonce: str = Form(""), s: Session = Depends(db)):
    c = _client(s, slug)
    now = time.monotonic()
    ctx = {"name": c.name, "code": code, "staff": staff, "nonce": once.issue(now)}
    if pin_lock.locked(slug, now):
        ctx["msg"], ctx["ok"] = "Too many wrong PINs. Try again in 15 minutes.", False
        return templates.TemplateResponse(request, "redeem.html", ctx, status_code=429)
    if not check_pin(c.redeem_pin_hash, pin):
        pin_lock.fail(slug, now)
        ctx["msg"], ctx["ok"] = "Wrong PIN.", False
        return templates.TemplateResponse(request, "redeem.html", ctx, status_code=403)
    pin_lock.ok(slug)
    if not once.use(nonce):
        ctx["msg"], ctx["ok"] = ("This form was already sent (refresh or double tap). "
                                 "Nothing new was logged."), False
        return templates.TemplateResponse(request, "redeem.html", ctx, status_code=409)
    try:
        bill_v = float(bill.replace(",", "").replace("₹", "")) if bill.strip() else None
        people_v = int(people) if people.strip() else None
    except ValueError:
        ctx["msg"], ctx["ok"] = "Bill and people must be numbers.", False
        return templates.TemplateResponse(request, "redeem.html", ctx, status_code=400)
    res = redeem(s, c, code, recorded_by=f"staff:{staff.strip()[:40] or 'counter'}",
                 bill_amount=bill_v, party_size=people_v)
    ctx.update(msg=res.message, ok=res.ok, code="" if res.ok else code)
    return templates.TemplateResponse(request, "redeem.html", ctx,
                                      status_code=200 if res.ok else 400)


@app.get("/webhooks/whatsapp", response_class=PlainTextResponse)
def whatsapp_verify(request: Request):
    q = request.query_params
    if (settings.whatsapp_verify_token and q.get("hub.mode") == "subscribe"
            and q.get("hub.verify_token") == settings.whatsapp_verify_token):
        return q.get("hub.challenge", "")
    raise HTTPException(403, "Verification failed")


def _handle_whatsapp(payload: dict) -> None:
    from mintflow.approvals import get_channel, handle_event
    from mintflow.channels.whatsapp import parse_webhook

    channel = get_channel(settings, "whatsapp")
    for ev in parse_webhook(payload):
        with session_scope(engine) as s:
            result = handle_event(s, ev, channel, settings)
        if result.reply:
            channel.send_text(ev.chat_id, result.reply)


@app.post("/webhooks/whatsapp")
async def whatsapp_inbound(request: Request):
    from mintflow.channels.whatsapp import verify_signature

    raw = await request.body()
    if not settings.whatsapp_app_secret or not verify_signature(
            settings.whatsapp_app_secret, raw, request.headers.get("x-hub-signature-256")):
        raise HTTPException(401, "Bad signature")
    # parsing, voice transcription and replies block: keep them off the event loop
    await run_in_threadpool(_handle_whatsapp, await request.json())
    return {"ok": True}
