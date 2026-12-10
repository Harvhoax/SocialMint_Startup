"""The only MintFlow pages meant for the internet: short links and the staff redeem page.

Run it on its own port and expose only this app (for example with a free Cloudflare Tunnel):
    uvicorn mintflow.public:app --port 8001
The internal dashboard (mintflow.api) stays on localhost. Nothing here lists clients, reels or
footage; the redeem page shows nothing until the staff PIN is entered.
"""

import time
from collections.abc import Iterator
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from mintflow import __version__
from mintflow.db import make_engine, migrate, session_scope
from mintflow.footfall import PinLock, check_pin, record_click, redeem
from mintflow.models import Client, ShortLink

engine = make_engine()
migrate(engine)
app = FastAPI(title="MintFlow public", version=__version__, docs_url=None, redoc_url=None,
              openapi_url=None)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
pin_lock = PinLock()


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
    return templates.TemplateResponse(request, "redeem.html", {"name": c.name, "msg": None})


@app.post("/redeem/{slug}", response_class=HTMLResponse)
def redeem_post(slug: str, request: Request, code: str = Form(...), pin: str = Form(...),
                bill: str = Form(""), people: str = Form(""), staff: str = Form(""),
                s: Session = Depends(db)):
    c = _client(s, slug)
    now = time.monotonic()
    ctx = {"name": c.name, "code": code, "staff": staff}
    if pin_lock.locked(slug, now):
        ctx["msg"], ctx["ok"] = "Too many wrong PINs. Try again in 15 minutes.", False
        return templates.TemplateResponse(request, "redeem.html", ctx, status_code=429)
    if not check_pin(c.redeem_pin_hash, pin):
        pin_lock.fail(slug, now)
        ctx["msg"], ctx["ok"] = "Wrong PIN.", False
        return templates.TemplateResponse(request, "redeem.html", ctx, status_code=403)
    pin_lock.ok(slug)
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
