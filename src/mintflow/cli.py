from pathlib import Path

import typer
from sqlalchemy import select

from mintflow.config import get_settings
from mintflow.db import init_db, make_engine, session_scope
from mintflow.media.ingest import ingest_folder
from mintflow.models import Client, Shoot

app = typer.Typer(help="MintFlow command line")


@app.command()
def initdb() -> None:
    """Create database tables."""
    init_db(make_engine())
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
    init_db(engine)
    with session_scope(engine) as s:
        c = s.scalar(select(Client).where(Client.slug == client))
        if c is None:
            c = Client(name=client, slug=client)
            s.add(c)
        shoot = Shoot(client=c, label=label, consent_on_file=consent)
        s.add(shoot)
        s.flush()
        report = ingest_folder(s, shoot, folder, settings, make_proxies=not no_proxy)
    typer.echo(f"Shoot '{label}': {len(report.added)} added, "
               f"{len(report.duplicates)} duplicates, {len(report.failed)} failed")
    for name, err in report.failed.items():
        typer.echo(f"  FAILED {name}: {err}")


if __name__ == "__main__":
    app()
