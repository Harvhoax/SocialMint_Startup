"""EditPlan -> FCPXML 1.9 timeline, so the editor finishes in DaVinci Resolve (free) or
Final Cut with the original files, not a flattened MP4. Captions ship alongside as SRT."""

from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, indent, tostring

from mintflow.editplan import EditPlan

FPS = 30


def _t(seconds: float) -> str:
    frames = round(seconds * FPS)
    return "0s" if frames == 0 else f"{frames}/{FPS}s"


def to_fcpxml(plan: EditPlan, sources: dict[int, tuple[Path, float]], name: str) -> str:
    """sources: asset id -> (original file, asset duration seconds)."""
    root = Element("fcpxml", version="1.9")
    res = SubElement(root, "resources")
    SubElement(res, "format", id="r1", name="MintFlow 1080x1920p30",
               frameDuration=f"1/{FPS}s", width="1080", height="1920")
    ids: dict[int, str] = {}
    for n, (asset_id, (path, dur)) in enumerate(sorted(sources.items()), start=2):
        rid = f"r{n}"
        ids[asset_id] = rid
        a = SubElement(res, "asset", id=rid, name=path.name, start="0s", duration=_t(dur),
                       hasVideo="1", hasAudio="1", format="r1")
        SubElement(a, "media-rep", kind="original-media", src=path.resolve().as_uri())

    lib = SubElement(root, "library")
    event = SubElement(lib, "event", name="MintFlow drafts")
    project = SubElement(event, "project", name=name)
    total = sum(round(c.out_s * FPS) - round(c.in_s * FPS) for c in plan.clips)
    seq = SubElement(project, "sequence", format="r1", duration=f"{total}/{FPS}s",
                     tcStart="0s", tcFormat="NDF")
    spine = SubElement(seq, "spine")
    offset = 0
    for i, c in enumerate(plan.clips):
        start, end = round(c.in_s * FPS), round(c.out_s * FPS)
        clip = SubElement(spine, "asset-clip", ref=ids[c.asset], name=f"{i + 1:02d} {c.role}",
                          offset=f"{offset}/{FPS}s", start=f"{start}/{FPS}s",
                          duration=f"{end - start}/{FPS}s", format="r1")
        if c.speed != 1.0:
            SubElement(clip, "note").text = f"Speed {c.speed}x in MintFlow draft"
        offset += end - start
    indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + tostring(
        root, encoding="unicode") + "\n"


def plan_srt(plan: EditPlan) -> str:
    from hinglish_captions import CaptionLine, Word, to_srt

    return to_srt([CaptionLine(c.start_s, c.end_s, [Word(c.text, c.start_s, c.end_s)])
                   for c in plan.captions])
