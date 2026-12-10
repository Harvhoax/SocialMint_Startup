"""Shoot -> reel with 3 rendered draft variants (plans, MP4s, Resolve timelines)."""

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from hinglish_captions import CaptionStyle, Transcript
from mintflow.brand import BrandKit, check_plan, get_kit
from mintflow.config import Settings
from mintflow.footfall import issue_code
from mintflow.lifecycle import ReelState
from mintflow.media.fcpxml import plan_srt, to_fcpxml
from mintflow.media.render import render
from mintflow.models import Asset, Draft, EditPlanRecord, Reel, Shoot, TranscriptRecord
from mintflow.planner import PlanRequest, ShotInfo, plan_variants, sentence_starts


@dataclass
class DraftOutput:
    variant: str
    strategy: str
    video: Path
    fcpxml: Path
    duration_s: float
    render_s: float
    checks: list[dict]


def shot_infos(session: Session, shoot: Shoot, transcript_model: str | None) -> list[ShotInfo]:
    assets = session.scalars(select(Asset).where(Asset.shoot_id == shoot.id)
                             .order_by(Asset.id)).all()
    infos: list[ShotInfo] = []
    for order, a in enumerate(assets):
        words = []
        if transcript_model:
            rec = session.scalar(select(TranscriptRecord).where(
                TranscriptRecord.asset_id == a.id, TranscriptRecord.model == transcript_model))
            if rec:
                words = Transcript.from_dict(rec.data).words
        starts = sentence_starts(words)
        for sh in a.shots:
            # editor "drop" overrides the analyzer; editor "keep" rescues a rejected shot
            if sh.editor_keep is False or (not sh.usable and sh.editor_keep is not True):
                continue
            infos.append(ShotInfo(
                shot_id=sh.id, asset_id=a.id, asset_order=order, start_s=sh.start_s,
                end_s=sh.end_s, score=sh.score + (0.2 if sh.editor_keep else 0.0),
                motion=sh.motion,
                words=[w for w in words if w.start >= sh.start_s and w.end <= sh.end_s],
                sentence_starts=starts))
    return infos


def apply_kit(req: PlanRequest, style: CaptionStyle | None,
              kit: BrandKit | None) -> tuple[PlanRequest, CaptionStyle]:
    """Fill what the editor left blank from the client's brand kit."""
    if kit is not None:
        req.offer_code = req.offer_code or (kit.offer_codes[0] if kit.offer_codes else None)
        req.closing_text = req.closing_text or kit.closing_text
    if style is None:
        style = kit.caption_style() if kit is not None else CaptionStyle()
    return req, style


def create_drafts(session: Session, shoot: Shoot, settings: Settings, req: PlanRequest,
                  style: CaptionStyle | None, transcript_model: str | None, title: str,
                  n_variants: int = 3, idea: str | None = None
                  ) -> tuple[Reel, list[DraftOutput]]:
    kit = get_kit(session, shoot.client)
    req, style = apply_kit(req, style, kit)
    infos = shot_infos(session, shoot, transcript_model)

    reel = Reel(shoot=shoot, title=title, idea=idea)
    session.add(reel)
    reel.transition(ReelState.ANALYZED, actor="system", reason="shots analyzed")
    session.flush()
    if req.offer_code and kit is not None and req.offer_code.upper() in {
            c.upper() for c in kit.offer_codes}:
        # the kit's offer becomes this reel's own trackable code, e.g. BREW10 -> BREW10-K7Q
        req.offer_code = issue_code(session, shoot.client, req.offer_code, reel).code
    variants = plan_variants(infos, req, n_variants)

    assets = {a.id: a for a in shoot.assets}
    render_src = {aid: (Path(a.original_path), a.has_audio) for aid, a in assets.items()}
    xml_src = {aid: (Path(a.original_path), a.duration_s or 0.0) for aid, a in assets.items()}
    out_dir = Path(next(iter(assets.values())).original_path).parent.parent / "reels" / (
        f"reel-{reel.id}")

    outputs = []
    for label, strategy, plan in variants:
        rec = EditPlanRecord(reel_id=reel.id, version=1, variant=label, strategy=strategy,
                             plan=plan.model_dump(mode="json"), author="planner:rules-v1",
                             checks=[c.model_dump() for c in
                                     check_plan(plan, kit, settings.fonts_dir)])
        session.add(rec)
        session.flush()
        stem = f"v1{label}_{strategy}"
        result = render(plan, render_src, out_dir / f"{stem}.mp4", style, settings)
        used = {c.asset for c in plan.clips}
        xml = out_dir / f"{stem}.fcpxml"
        xml.write_text(to_fcpxml(plan, {k: v for k, v in xml_src.items() if k in used},
                                 f"{title} {label}"), encoding="utf-8")
        srt = out_dir / f"{stem}.srt"
        srt.write_text(plan_srt(plan), encoding="utf-8")
        session.add(Draft(edit_plan_id=rec.id, video_path=str(result.video),
                          fcpxml_path=str(xml), captions_path=str(srt),
                          duration_s=result.duration_s, render_seconds=result.seconds))
        outputs.append(DraftOutput(label, strategy, result.video, xml, result.duration_s,
                                   result.seconds, rec.checks))

    _preflight(session, reel)
    reel.transition(ReelState.DRAFTED, actor="system",
                    reason=f"{len(outputs)} variants rendered")
    session.flush()
    return reel, outputs


def _preflight(session: Session, reel: Reel) -> None:
    """Score every variant; a scoring failure never blocks the drafts themselves."""
    from mintflow.preflight import score_plan, train, training_rows

    model = train(training_rows(session))
    for rec in session.scalars(select(EditPlanRecord).where(EditPlanRecord.reel_id == reel.id)):
        try:
            score_plan(session, rec, model)
        except (ValueError, OSError) as exc:
            print(f"pre-flight skipped for plan {rec.id}: {exc}")
