"""Batch-only previews. Never use the results as a revision's coverage or search job."""
from typing import Literal

from fastapi import HTTPException

from markush.contracts import Strict
from markush.storage import decode, encode, fingerprint


class DesignRequest(Strict):
    goal: Literal["balanced", "single", "series"] = "balanced"
    intensity: Literal["standard", "extended"] = "standard"
    expected_head: str | None = None


ALGORITHM = 11


SLOTS = {"balanced": ("balanced", "standard"), "series": ("series", "standard"),
         "single": ("single", "standard"), "extended": ("single", "extended")}


def slot_for(request):
    for slot, spec in SLOTS.items():
        if spec == (request.goal, request.intensity):
            return slot
    raise HTTPException(422, "只有单一通式批次搜索可以延长时间。")


def identities(batch, records):
    # Deliberately independent of the draft. No project rules, personal selections
    # or locks are input to this calculation. Those apply at drawing/commit time.
    digest = fingerprint(encode(records))
    runs = {}
    for algorithm in (ALGORITHM, 10, 9, 8, 7, 6, 5, 4, 3):
        for slot, (goal, intensity) in SLOTS.items():
            identity = dict(batch=batch, inputs=digest, goal=goal, intensity=intensity,
                            constraints="raw-valid-inputs", algorithm=algorithm)
            runs["workspace:design:"+fingerprint(encode(identity))] = (slot, identity)
    runs["workspace:scaffolds:"+batch] = ("balanced", None)
    return runs


def identify(job, batch, records, runs):
    spec = runs.get(job["request_key"])
    if not spec or job["kind"]!="scaffolds" or job["target"]!=batch:
        return None
    payload = decode(job["payload"])
    if (payload.get("workspace_compare") is not True or "draft_author" in payload
            or payload.get("records")!=records or payload.get("design")!=spec[1]):
        return None
    return spec[0]


def read_runs(db, project, batch, records, job_view):
    runs = identities(batch, records)
    jobs = {}
    # New jobs take precedence over the old unversioned comparison for this batch.
    for key in runs:
        job = db.execute("SELECT * FROM jobs WHERE project_id=? AND request_key=?", (project,key)).fetchone()
        if job and (slot := identify(job, batch, records, runs)) and slot not in jobs:
            jobs[slot] = job_view(job)
            if (runs[key][1] or {}).get("algorithm") != ALGORITHM:
                jobs[slot]["legacy"] = True
    return jobs


def previous_run(store, row, payload):
    """Reuse only completed previews for these exact inputs, project and algorithm."""
    current = payload.get("design") or {}
    if current.get("algorithm") != ALGORITHM or current.get("goal") != "single":
        return None
    runs = identities(row["target"], payload["records"])
    slot = identify(row, row["target"], payload["records"], runs)
    if slot not in ("extended", "single"):
        return None
    with store.connection() as db:
        for prior in (("single", "balanced") if slot == "extended" else ("balanced",)):
            key = next(key for key, (name, spec) in runs.items() if name == prior and spec
                       and spec["algorithm"] == ALGORITHM)
            job = db.execute("""SELECT * FROM jobs WHERE project_id=? AND target=?
                AND request_key=? AND kind='scaffolds' AND status='done'""",
                             (row["project_id"], row["target"], key)).fetchone()
            if job and identify(job, row["target"], payload["records"], runs) == prior:
                result = decode(job["result"])
                if (result and result.get("design") == runs[key][1] and result.get("candidates")
                        and result.get("shelf", {}).get("status") != "incomplete"):
                    return result
    return None
