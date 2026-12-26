"""Measured job timing; progress counts completed stages, not elapsed-time percent."""

import math
import statistics
import time

from markush.chemistry import molecule
from markush.storage import decode, digest, encode


def workload(kind, payload):
    records = [row for row in payload.get("records", []) if not row["problems"]]
    structures = sorted({row["key"] for row in records})
    # Retrying the same example keeps its timing cohort but never its comparison grant.
    demo = bool(payload.get("synthetic_demo") or payload.get("demo_timing"))
    return {"records": len(records), "structures": len(structures),
            "atoms": sum(molecule(key).GetNumHeavyAtoms() for key in structures),
            "signature": digest(encode({"structures": structures, "count": len(records),
                                       "rules": payload.get("rules"),
                                       "demo": demo}).encode()),
            "demo": demo}


def timing_for_job(db, kind, payload):
    if kind not in {"scaffolds", "coverage", "total_formula", "total_formula_assisted"}:
        return None
    current = workload(kind, payload)
    exact, nearby = [], []
    for row in db.execute("""SELECT timing FROM jobs WHERE kind=? AND status='done' AND timing IS NOT NULL
                             ORDER BY created DESC,rowid DESC LIMIT 40""", (kind,)):
        previous = decode(row["timing"])
        size = previous.get("workload", {})
        duration = previous.get("elapsed_seconds")
        if not previous.get("finished_at") or not duration or size.get("demo") != current["demo"]:
            continue
        if size.get("signature") == current["signature"]:
            exact.append(duration)
        elif all(current[key] and size.get(key) and 0.75 <= size[key] / current[key] <= 1.3
                 for key in ("records", "structures", "atoms")):
            nearby.append(duration)
    samples = (exact or nearby)[:8]
    estimate = None
    if samples:
        middle = statistics.median(samples)
        estimate = [max(1, math.floor(min(min(samples), middle * 0.7))),
                    max(2, math.ceil(max(max(samples), middle * 1.5)))]
    return {"workload": current, "estimate_seconds": estimate, "estimate_samples": len(samples),
            "started_at": None, "finished_at": None, "elapsed_seconds": 0,
            "completed": 0, "total": {"scaffolds": 12, "total_formula": 3, "total_formula_assisted": 2}.get(kind, 1),
            "stage_seconds": {}}


def upper_layering_timing(db):
    samples = []
    for row in db.execute("""SELECT timing FROM jobs WHERE kind='upper_layering' AND status='done' AND timing IS NOT NULL
                             ORDER BY created DESC,rowid DESC LIMIT 20"""):
        previous = decode(row["timing"])
        duration = previous.get("elapsed_seconds")
        if previous.get("finished_at") and duration:
            samples.append(duration)
    samples = samples[:8]
    estimate = None
    if samples:
        middle = statistics.median(samples)
        estimate = [max(5, math.floor(min(min(samples), middle * 0.7))),
                    max(10, math.ceil(max(max(samples), middle * 1.5)))]
    return {"estimate_seconds": estimate, "estimate_samples": len(samples),
            "started_at": None, "finished_at": None, "elapsed_seconds": 0,
            "completed": 0, "total": 4, "stage_seconds": {}}


def start_timing(db, row, payload):
    if row["kind"] == "linked_chain_ai":
        timing = {"completed": 0, "total": 0, "stage_seconds": {}}
    elif row["kind"] == "upper_layering":
        timing = upper_layering_timing(db)
    else:
        timing = timing_for_job(db, row["kind"], payload)
    if timing:
        timing["started_at"] = time.time()
    return timing


def update_timing(timing, text, completed=None, total=None, *, finished=False):
    if not timing:
        return
    stamp = time.time()
    prior = timing.get("stage")
    if prior and prior != text:
        durations = timing["stage_seconds"]
        durations[prior] = round(durations.get(prior, 0) + stamp - timing["stage_started_at"], 3)
    if prior != text:
        timing["stage_started_at"] = stamp
    timing["stage"] = text
    if completed is not None:
        timing["completed"] = completed
    if total is not None:
        timing["total"] = total
    timing["elapsed_seconds"] = round(stamp - timing["started_at"], 3)
    if finished:
        timing["finished_at"] = stamp
        timing["completed"] = timing["total"]
