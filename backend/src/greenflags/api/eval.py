"""
/api/eval — batch evaluation endpoints.

POST /api/eval/run   → start a batch eval job, returns job_id
GET  /api/eval/status/{job_id} → poll job status + results
"""

from __future__ import annotations

import uuid
from typing import Any

import structlog
from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel

logger = structlog.get_logger(__name__)
router = APIRouter()

# In-memory job store — replace with SQLite in Phase 3
_jobs: dict[str, dict[str, Any]] = {}


class EvalRunRequest(BaseModel):
    dataset: str = "v1"  # dataset filename stem in eval/datasets/
    query_ids: list[str] = []  # empty = run all


class EvalJobResponse(BaseModel):
    job_id: str
    status: str
    message: str


class EvalStatusResponse(BaseModel):
    job_id: str
    status: str  # pending | running | done | error
    total: int
    completed: int
    results: list[dict] = []


@router.post("/run", response_model=EvalJobResponse)
async def run_eval(request: EvalRunRequest, background_tasks: BackgroundTasks) -> EvalJobResponse:
    """Enqueue a batch evaluation job."""
    job_id = str(uuid.uuid4())
    _jobs[job_id] = {"status": "pending", "total": 0, "completed": 0, "results": []}

    background_tasks.add_task(_run_eval_job, job_id, request)

    return EvalJobResponse(job_id=job_id, status="pending", message="Eval job queued")


@router.get("/status/{job_id}", response_model=EvalStatusResponse)
async def eval_status(job_id: str) -> EvalStatusResponse:
    if job_id not in _jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    job = _jobs[job_id]
    return EvalStatusResponse(
        job_id=job_id,
        status=job["status"],
        total=job["total"],
        completed=job["completed"],
        results=job["results"],
    )


async def _run_eval_job(job_id: str, request: EvalRunRequest) -> None:
    """Background task: run eval on each query in the dataset."""
    from greenflags.eval.runner import run_dataset

    _jobs[job_id]["status"] = "running"
    try:
        results = await run_dataset(request.dataset, request.query_ids)
        _jobs[job_id].update({"status": "done", "total": len(results), "completed": len(results), "results": results})
    except Exception as exc:
        logger.error("eval_job_failed", job_id=job_id, error=str(exc))
        _jobs[job_id]["status"] = "error"
