from fastapi import FastAPI

from mintflow import __version__
from mintflow.editplan import EditPlan

app = FastAPI(title="MintFlow", version=__version__)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.post("/edit-plans/validate")
def validate_edit_plan(plan: EditPlan) -> dict[str, float | int]:
    """Validates an edit plan; FastAPI returns 422 with reasons if it is invalid."""
    return {"clips": len(plan.clips), "duration_s": round(plan.duration_s, 2)}
