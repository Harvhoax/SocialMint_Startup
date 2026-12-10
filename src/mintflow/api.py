from collections.abc import Iterator
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from mintflow import __version__
from mintflow.config import get_settings
from mintflow.db import make_engine, migrate, session_scope
from mintflow.editplan import EditPlan
from mintflow.models import Asset, Draft, EditPlanRecord, Reel, Shoot, Shot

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
    return templates.TemplateResponse(request, "reel.html", {"reel": reel, "drafts": drafts})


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
