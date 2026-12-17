"""Persist unresolved trial dispositions with their original batch and formula, never an inferred assignment."""
from .storage import decode


def _pending(summary):
    if not summary:
        return {}
    return {r["id"]: dict(line=r["line"], disposition=r["status"], reason=r.get("reason", ""),
                          code=r.get("code"), choices=r.get("choices", 0), formula=summary.get("formula"))
            for r in summary["rows"] if r["status"] in ("undecided", "unmatched", "excluded", "undo")
            and not r.get("retained")}


def deferred_for(db, project, batch, revision):
    if not revision:
        return {}
    row = db.execute("""SELECT json_extract(j.payload,'$.deferred') AS deferred,
                        json_extract(j.result,'$.drawing_summary') AS summary
                        FROM jobs j JOIN revisions r ON r.id=j.target AND r.project_id=j.project_id
                        WHERE j.project_id=? AND j.kind='coverage' AND j.target=? AND r.batch_id=? AND r.stage=1""",
                     (project, revision, batch)).fetchone()
    if not row:
        return {}
    return decode(row["deferred"]) if row["deferred"] else _pending(decode(row["summary"]))


def carry_deferred(db, project, rules, records, outcome, source):
    assigned = {k for g in rules["groups"] for k in g["assignments"]}
    missing = {r["id"]: r["line"] for r in records if not r["problems"] and r["id"] not in assigned}
    if not missing:
        return {}
    current = _pending((outcome or {}).get("drawing_summary"))
    if not missing.keys() <= current.keys():
        previous = deferred_for(db, project, rules["batch_id"], source or rules.get("parent_id"))
        current = {**previous, **current}
    if not current:
        return {}
    from .stage1_drawing import drawing_key
    signatures = {drawing_key(g) for g in rules["groups"]}
    return {key: entry for key, entry in current.items() if missing.get(key) == entry["line"] and
            (entry.get("formula") in signatures or (not entry.get("formula") and source))}


def checked_with_evidence(db, project, revision, rules, result):
    if not result.get("unassigned_ids"):
        return result
    return {**result, "deferred": deferred_for(db, project, rules["batch_id"], revision)}
