from collections import Counter
from pathlib import Path

import typer
from sqlalchemy import select

from mintflow.config import get_settings
from mintflow.db import make_engine, migrate, session_scope
from mintflow.media.ingest import ingest_folder
from mintflow.models import Asset, Client, Shoot

app = typer.Typer(help="MintFlow command line")


@app.command()
def initdb() -> None:
    """Create or upgrade the database schema (Alembic)."""
    migrate(make_engine())
    typer.echo("Database ready.")


@app.command()
def ingest(
    folder: Path = typer.Argument(..., exists=True, file_okay=False),
    client: str = typer.Option(..., help="Client slug, e.g. socialmint"),
    label: str = typer.Option(..., help="Shoot label, e.g. 'Chembur cafe visit 1'"),
    consent: bool = typer.Option(False, help="Signed consent for this footage is on file"),
    no_proxy: bool = typer.Option(False, help="Skip proxy rendering (faster)"),
) -> None:
    """Ingest a folder of raw footage as a new shoot."""
    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        c = s.scalar(select(Client).where(Client.slug == client))
        if c is None:
            c = Client(name=client, slug=client)
            s.add(c)
        shoot = Shoot(client=c, label=label, consent_on_file=consent)
        s.add(shoot)
        s.flush()
        report = ingest_folder(s, shoot, folder, settings, make_proxies=not no_proxy)
        shoot_id = shoot.id
    typer.echo(f"Shoot {shoot_id} '{label}': {len(report.added)} added, "
               f"{len(report.duplicates)} duplicates, {len(report.failed)} failed")
    for name, err in report.failed.items():
        typer.echo(f"  FAILED {name}: {err}")


@app.command()
def analyze(
    shoot: int = typer.Option(..., help="Shoot id (printed by ingest)"),
    force: bool = typer.Option(False, help="Re-analyze assets that already have shots"),
) -> None:
    """Detect shots and score quality for every asset in a shoot."""
    from mintflow.media.analyze import analyze_asset

    settings = get_settings()
    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        assets = s.scalars(select(Asset).where(Asset.shoot_id == shoot)).all()
        if not assets:
            raise typer.BadParameter(f"No assets in shoot {shoot}")
        for a in assets:
            if a.shots and not force:
                typer.echo(f"  skip {a.original_name} (already analyzed; use --force)")
                continue
            segs = analyze_asset(s, a, settings)
            reasons = Counter(sg.reason for sg in segs if not sg.usable)
            usable = sum(sg.usable for sg in segs)
            detail = ", ".join(f"{k} {v}" for k, v in reasons.most_common())
            typer.echo(f"  {a.original_name}: {usable}/{len(segs)} usable"
                       + (f" (rejected: {detail})" if detail else ""))


@app.command("eval-shots")
def eval_shots(
    source: str = typer.Option("editor", help="editor (Keep/Drop clicks in the UI) or csv"),
    labels: Path = typer.Option(Path("eval/shot_labels.csv"), dir_okay=False),
) -> None:
    """Score the analyzer against hand labels."""
    from mintflow.eval_shots import Label, Span, evaluate, load_labels

    engine = make_engine()
    migrate(engine)
    with session_scope(engine) as s:
        all_shots = [(a.original_name, sh) for a in s.scalars(select(Asset)).all()
                     for sh in a.shots]
    spans = [Span(name, sh.start_s, sh.end_s, sh.usable) for name, sh in all_shots]
    if source == "editor":
        truth = [Label(name, sh.start_s, sh.end_s, sh.editor_keep)
                 for name, sh in all_shots if sh.editor_keep is not None]
    elif source == "csv":
        if not labels.exists():
            raise typer.BadParameter(f"{labels} not found")
        truth = load_labels(labels)
    else:
        raise typer.BadParameter("source must be editor or csv")
    if not truth:
        typer.echo("No labels yet. Click Keep/Drop on shots in the UI, or fill the CSV.")
        raise typer.Exit(1)
    result = evaluate(truth, spans)
    typer.echo(f"labels {result.labels}, shots compared {result.shots}")
    typer.echo(f"precision {result.precision}  recall {result.recall}  "
               f"reject_precision {result.reject_precision}")


if __name__ == "__main__":
    app()
